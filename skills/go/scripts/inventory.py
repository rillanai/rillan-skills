#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Mechanical inventory and function accounting for a Go audit (audit.md
PHASE 1 and PHASE 2).

Loads the module's packages with `go list -e -json ./...`, then parses every
listed .go file with a small go/parser + go/ast program that it writes to a
temporary directory, runs with `go run`, and removes. It prints a Markdown
summary (totals, entrypoints, evidence limits) to stdout and, with --out DIR,
writes sorted CSV artifacts there, split into parts of at most
--rows-per-part rows (default 500, as audit.md requires).

It does not judge: purposes, importance tags, and recommendations stay with
the auditor. Columns that cannot be derived exactly (callers, callees) are left
blank and the gap is reported as INFERENCE.

Requires `go` on PATH (exit 3 if missing). Uses `deadcode` from PATH when
present. Never touches the network: go runs with GOPROXY=off and
GOTOOLCHAIN=local.
"""

import argparse
import csv
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

ROWS_PER_PART = 500

DIR_COLUMNS = ["dir", "files", "go_files", "test_files", "package"]
FILE_COLUMNS = ["path", "dir", "kind", "package", "flags", "lines", "exported"]
SYMBOL_COLUMNS = ["package", "file", "line", "kind", "receiver", "name", "doc", "signature"]
ENTRY_COLUMNS = ["kind", "package", "file", "line", "symbol", "detail", "note"]
FUNCTION_COLUMNS = [
    "package", "file", "line", "kind", "receiver", "name", "exported", "doc",
    "signature", "lines", "flags", "callers", "callees", "deadcode",
]
PACKAGE_COLUMNS = [
    "package", "name", "dir", "kind", "go_files", "test_files", "ignored_files",
    "funcs", "methods", "tests", "exported", "doc", "imports_internal",
    "imports_external", "imports_std", "imported_by", "deadcode_unreachable", "error",
]

HELP_EPILOG = f"""\
outputs (with --out DIR; each split into NAME.partNN.csv above the row limit):
  inventory_dirs.csv     {",".join(DIR_COLUMNS)}
  inventory_files.csv    {",".join(FILE_COLUMNS)}
  inventory_symbols.csv  {",".join(SYMBOL_COLUMNS)}  (exported, non-test)
  entrypoints.csv        {",".join(ENTRY_COLUMNS)}
  function_index.csv     {",".join(FUNCTION_COLUMNS)}
  package_index.csv      {",".join(PACKAGE_COLUMNS)}

  Paths are relative to --root with '/' separators. Lists inside a cell are
  ';'-joined. External-test files belong to package '<import path>_test'.
  flags: test, generated, build-ignored (excluded for this GOOS/GOARCH/tags),
  unlisted (a .go file in no listed package, e.g. in a nested module).
  deadcode: 'unreachable' when `deadcode` reported it; blank otherwise.
  callers/callees: always blank (no precise call graph) - INFERENCE gap.

Discovery: files come from `git ls-files` (honouring .gitignore) or a
filesystem walk. On top of that, paths with any component that is hidden
('.'), a Go-ignored tree ('_'-prefixed dir, testdata), a vendored/build tree
(node_modules, vendor, target, dist, build, __pycache__), starts with '-',
matches --exclude, or is the --out directory are skipped - files and packages
alike - and listed in the summary, as are directory symlinks (not followed).

Offline and read-only: every go command (go list, go run, deadcode) runs with
GOPROXY=off GOSUMDB=off GONOPROXY= GONOSUMDB= GOPRIVATE= GOTOOLCHAIN=local
GOWORK=off and GOFLAGS=-mod=readonly, which replaces any user GOFLAGS (so user
-tags do not apply) and keeps go.mod/go.sum unchanged. Missing modules are
reported as dependency errors, not downloaded. One module per run: nested
modules are reported, not loaded. The go/ast helper is built for GOHOSTOS/
GOHOSTARCH with CGO_ENABLED=0; GOOS/GOARCH still select the package view.
`deadcode` (if on PATH) runs on the same absolute package pattern; tests are
not used as its roots.

exit status: 0 ok; 1 ran but packages, dependencies, files or directories
failed to load, parse or read (all listed under UNREVIEWED/INACCESSIBLE);
2 usage error; 3 `go` not on PATH.
"""

# Package-level calls reported as entrypoint, configuration, or shutdown
# evidence: import path -> {function: kind}.
WATCHED_CALLS = {
    "os": {"Getenv": "env", "LookupEnv": "env", "Environ": "env", "ExpandEnv": "env", "Exit": "exit"},
    "syscall": {"Getenv": "env"},
    "flag": {n: "flag" for n in (
        "Bool", "BoolFunc", "BoolVar", "Duration", "DurationVar", "Float64", "Float64Var", "Func",
        "Int", "Int64", "Int64Var", "IntVar", "NewFlagSet", "Parse", "String", "StringVar",
        "TextVar", "Uint", "Uint64", "Uint64Var", "UintVar", "Var",
    )},
    "os/signal": {"Notify": "signal", "NotifyContext": "signal"},
    "net": {"Listen": "listen", "ListenPacket": "listen"},
    "net/http": {"ListenAndServe": "listen", "ListenAndServeTLS": "listen", "Serve": "listen", "ServeTLS": "listen"},
}

# Imports that usually carry CLI or configuration handling.
CONFIG_IMPORTS = (
    "github.com/spf13/cobra", "github.com/spf13/viper", "github.com/spf13/pflag",
    "github.com/urfave/cli", "github.com/alecthomas/kong", "github.com/kelseyhightower/envconfig",
    "github.com/caarlos0/env", "github.com/joho/godotenv", "github.com/knadh/koanf",
    "github.com/peterbourgon/ff", "github.com/sethvargo/go-envconfig",
)

SECRET_NAME = re.compile(r"SECRET|TOKEN|PASSW|PASSWD|PWD|API_?KEY|PRIVATE|CREDENTIAL|AUTH", re.I)
TEST_PREFIXES = (("Benchmark", "benchmark"), ("Example", "example"), ("Fuzz", "fuzz"), ("Test", "test"))

HELPER_GO_MOD = "module inventoryhelper\n\ngo 1.21\n"

HELPER_GO = r'''
package main

import (
	"bytes"
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/printer"
	"go/token"
	"os"
	"strconv"
	"strings"
)

type fn struct {
	Line  int    `json:"line"`
	Name  string `json:"name"`
	Recv  string `json:"recv"`
	Sig   string `json:"sig"`
	Doc   bool   `json:"doc"`
	Lines int    `json:"lines"`
}

type sym struct {
	Line int    `json:"line"`
	Kind string `json:"kind"`
	Name string `json:"name"`
	Sig  string `json:"sig"`
	Doc  bool   `json:"doc"`
}

type call struct {
	Line int    `json:"line"`
	Path string `json:"path"`
	Name string `json:"name"`
	Arg  string `json:"arg"`
}

type file struct {
	Pkg       string `json:"pkg"`
	Generated bool   `json:"generated"`
	Err       string `json:"err"`
	Funcs     []fn   `json:"funcs"`
	Syms      []sym  `json:"syms"`
	Calls     []call `json:"calls"`
}

var fset = token.NewFileSet()

func text(n any) string {
	var b bytes.Buffer
	if err := printer.Fprint(&b, fset, n); err != nil {
		return ""
	}
	s := strings.Join(strings.Fields(b.String()), " ")
	for _, r := range [][2]string{{"( ", "("}, {", )", ")"}, {",)", ")"}, {"[ ", "["}, {", ]", "]"}, {",]", "]"}} {
		s = strings.ReplaceAll(s, r[0], r[1])
	}
	return s
}

func line(p token.Pos) int { return fset.Position(p).Line }

func parse(path string, watched map[string]bool) file {
	var out file
	f, err := parser.ParseFile(fset, path, nil, parser.ParseComments)
	if err != nil {
		out.Err = strings.SplitN(err.Error(), "\n", 2)[0]
	}
	if f == nil {
		return out
	}
	out.Pkg = f.Name.Name
	out.Generated = ast.IsGenerated(f)
	imports := map[string]string{}
	for _, is := range f.Imports {
		p, _ := strconv.Unquote(is.Path.Value)
		if !watched[p] {
			continue
		}
		name := p[strings.LastIndex(p, "/")+1:]
		if is.Name != nil {
			name = is.Name.Name
		}
		if name != "_" && name != "." {
			imports[name] = p
		}
	}
	for _, d := range f.Decls {
		switch d := d.(type) {
		case *ast.FuncDecl:
			r := fn{Line: line(d.Name.Pos()), Name: d.Name.Name, Doc: d.Doc != nil,
				Sig: strings.TrimPrefix(text(d.Type), "func"),
				Lines: line(d.End()) - line(d.Pos()) + 1}
			if d.Recv != nil && len(d.Recv.List) > 0 {
				r.Recv = text(d.Recv.List[0].Type)
			}
			out.Funcs = append(out.Funcs, r)
			if ast.IsExported(d.Name.Name) {
				kind := "func"
				if r.Recv != "" {
					kind = "method"
				}
				out.Syms = append(out.Syms, sym{Line: r.Line, Kind: kind, Name: r.Name, Sig: r.Sig, Doc: r.Doc})
			}
		case *ast.GenDecl:
			for _, s := range d.Specs {
				switch s := s.(type) {
				case *ast.TypeSpec:
					if !ast.IsExported(s.Name.Name) {
						continue
					}
					c := *s
					c.Doc, c.Comment = nil, nil
					switch s.Type.(type) {
					case *ast.StructType:
						c.Type = ast.NewIdent("struct")
					case *ast.InterfaceType:
						c.Type = ast.NewIdent("interface")
					}
					sig := strings.TrimSpace(strings.TrimPrefix(text(&c), s.Name.Name))
					out.Syms = append(out.Syms, sym{Line: line(s.Name.Pos()), Kind: "type", Name: s.Name.Name,
						Sig: sig, Doc: s.Doc != nil || d.Doc != nil})
				case *ast.ValueSpec:
					for _, n := range s.Names {
						if !ast.IsExported(n.Name) {
							continue
						}
						sig := ""
						if s.Type != nil {
							sig = text(s.Type)
						}
						out.Syms = append(out.Syms, sym{Line: line(n.Pos()), Kind: d.Tok.String(), Name: n.Name,
							Sig: sig, Doc: s.Doc != nil || d.Doc != nil})
					}
				}
			}
		}
	}
	ast.Inspect(f, func(n ast.Node) bool {
		ce, ok := n.(*ast.CallExpr)
		if !ok {
			return true
		}
		se, ok := ce.Fun.(*ast.SelectorExpr)
		if !ok {
			return true
		}
		x, ok := se.X.(*ast.Ident)
		// A non-nil Obj means a local declaration shadows the import name.
		if !ok || x.Obj != nil || imports[x.Name] == "" {
			return true
		}
		c := call{Line: line(ce.Pos()), Path: imports[x.Name], Name: se.Sel.Name}
		for _, a := range ce.Args {
			if bl, ok := a.(*ast.BasicLit); ok && bl.Kind == token.STRING {
				c.Arg, _ = strconv.Unquote(bl.Value)
				break
			}
		}
		out.Calls = append(out.Calls, c)
		return true
	})
	return out
}

func main() {
	var in struct {
		Files   []string `json:"files"`
		Watched []string `json:"watched"`
	}
	if err := json.NewDecoder(os.Stdin).Decode(&in); err != nil {
		os.Stderr.WriteString("inventory helper: " + err.Error() + "\n")
		os.Exit(2)
	}
	watched := map[string]bool{}
	for _, w := range in.Watched {
		watched[w] = true
	}
	out := make([]file, 0, len(in.Files))
	for _, p := range in.Files {
		out = append(out, parse(p, watched))
	}
	if err := json.NewEncoder(os.Stdout).Encode(out); err != nil {
		os.Stderr.WriteString("inventory helper: " + err.Error() + "\n")
		os.Exit(2)
	}
}
'''


class Failure(Exception):
    """The script ran but could not complete (exit 1)."""


def go_env(extra=None):
    env = dict(os.environ)
    env.update(
        # Offline: no proxy, no direct VCS fetches for private patterns, no
        # checksum database, no toolchain switching.
        GOPROXY="off", GOSUMDB="off", GONOPROXY="", GONOSUMDB="", GOPRIVATE="",
        GOTOOLCHAIN="local",
        # One module at a time: a go.work elsewhere must not widen or redirect it.
        GOWORK="off",
        # Replaces any user GOFLAGS (-mod=mod, -modfile=...): go.mod and go.sum
        # are never rewritten.
        GOFLAGS="-mod=readonly",
    )
    env.update(extra or {})
    return env


def run(cmd, cwd, env, stdin=None):
    return subprocess.run(cmd, cwd=str(cwd), env=env, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def first_line(s):
    for ln in (s or "").splitlines():
        if ln.strip():
            return ln.strip()
    return ""


def decode_stream(s):
    dec, i, out = json.JSONDecoder(), 0, []
    while True:
        while i < len(s) and s[i].isspace():
            i += 1
        if i >= len(s):
            return out
        obj, i = dec.raw_decode(s, i)
        out.append(obj)


def within(child, parent, pathmod=os.path):
    """True when resolved path string child is parent or below it. False, not
    an error, when they cannot be related (e.g. different Windows drives)."""
    c, p = pathmod.normcase(child), pathmod.normcase(parent)
    try:
        return pathmod.commonpath([c, p]) == p
    except ValueError:
        return False


def is_within(child, parent):
    return within(str(Path(child).resolve()), str(Path(parent).resolve()))


class Rel:
    """Path relative to root with '/' separators; '.' for root itself. A path
    outside root (or on another drive) comes back absolute."""

    def __init__(self, root):
        self.root = root

    def __call__(self, p):
        p = Path(p).resolve()
        if not is_within(p, self.root):
            return p.as_posix()
        s = Path(os.path.relpath(str(p), str(self.root))).as_posix()
        return "." if s in ("", ".") else s


def pattern(root):
    """`go list` pattern for every package under root, as an absolute path."""
    return str(root / "...")


SKIP_DIRS = ("node_modules", "vendor", "target", "dist", "build", "__pycache__")


def skip_reason(path, excludes=(), out_rel=None, is_dir=False):
    """(reason, skipped prefix) when the discovery rules drop a path relative
    to --root, else None. Checked component by component, so the prefix is the
    outermost directory (or file) that triggered the skip."""
    if path in ("", "."):
        return None
    parts = path.split("/")
    for i, part in enumerate(parts):
        prefix = "/".join(parts[:i + 1])
        dir_part = is_dir or i < len(parts) - 1
        if out_rel and prefix == out_rel:
            return "--out directory", prefix
        if part.startswith("-"):
            return "name starts with '-'", prefix
        if part.startswith("."):
            return "hidden", prefix
        if dir_part and part in SKIP_DIRS:
            return "vendored/build tree", prefix
        if dir_part and part == "testdata":
            return "Go-ignored (testdata)", prefix
        if dir_part and part.startswith("_"):
            return "Go-ignored ('_' prefix)", prefix
        for g in excludes:
            if fnmatch.fnmatchcase(prefix, g):
                return f"--exclude {g}", prefix
    return None


def parent(path):
    d = path.rsplit("/", 1)
    return d[0] if len(d) == 2 else "."


def list_files(root, drop, unreadable):
    """Repository files relative to root that `drop` keeps, and how they were
    found. `drop(path, is_dir)` records and rejects skipped paths."""
    files, source = None, "filesystem walk (no .gitignore)"
    git = shutil.which("git")
    if git:
        res = run([git, "ls-files", "-z", "--cached", "--others", "--exclude-standard"], root, dict(os.environ))
        if res.returncode == 0:
            files = set()
            for f in res.stdout.split("\0"):
                if not f or drop(f):
                    continue
                if (root / f).is_file():
                    files.add(f)
                elif (root / f).is_symlink():
                    drop.record("symlink", f)
            source = "git ls-files (tracked + untracked, minus .gitignore)"
    if files is None:
        files = set()
        def onerror(err):
            unreadable.append(f"directory {err.filename}: {err.strerror or err}")

        for d, dirs, names in os.walk(str(root), onerror=onerror):
            base = Path(d).relative_to(root).as_posix()
            base = "" if base == "." else base + "/"
            # Directory symlinks are not followed (os.walk default); say so.
            links = {x for x in dirs if Path(d, x).is_symlink()}
            for x in sorted(links):
                if not drop(base + x, True):
                    drop.record("symlink", base + x)
            dirs[:] = sorted(x for x in dirs if x not in links and not drop(base + x, True))
            files.update(base + n for n in names if not drop(base + n))
    return files, source


def count_lines(path, unreadable):
    try:
        data = path.read_bytes()
    except OSError as e:
        unreadable.append(f"file {path}: {e.strerror or e}")
        return ""
    if b"\0" in data[:8192]:
        return ""
    return str(data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0))


def yn(b):
    return "yes" if b else "no"


def is_std(path):
    # cmd/go's rule (search.IsStandardImportPath): no dot in the first element.
    return "." not in path.split("/", 1)[0]


def func_kind(f, name_pkg, test):
    name = f["name"]
    if f["recv"]:
        return "method"
    if name == "init":
        return "init"
    if name == "main" and name_pkg == "main":
        return "main"
    if test:
        if name == "TestMain":
            return "testmain"
        for prefix, kind in TEST_PREFIXES:
            if name.startswith(prefix):
                rest = name[len(prefix):]
                if not rest or not rest[0].islower():
                    return kind
    return "func"


def write_parts(out, base, header, rows, per):
    # Only this script's own names: <base>.csv and <base>.partNN.csv (digits).
    own = re.compile(r"^" + re.escape(base) + r"(\.part\d+)?\.csv$")
    for old in out.iterdir():
        if own.match(old.name) and old.is_file():
            old.unlink()
    chunks = [rows[i:i + per] for i in range(0, len(rows), per)] or [[]]
    written = []
    for n, chunk in enumerate(chunks, 1):
        name = f"{base}.csv" if len(chunks) == 1 else f"{base}.part{n:02d}.csv"
        with open(out / name, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(header)
            w.writerows(chunk)
        written.append((name, len(chunk)))
    return written


def run_deadcode(root, env, have_main):
    """Return ({(file, line)}, status)."""
    tool = shutil.which("deadcode")
    if not tool:
        return set(), "not run: `deadcode` not on PATH (golang.org/x/tools/cmd/deadcode) - evidence gap"
    if not have_main:
        return set(), "not run: no main package to analyze from - evidence gap"
    res = run([tool, "-json", pattern(root)], root, env)
    if res.returncode != 0:
        return set(), "failed: " + (first_line(res.stderr) or f"exit {res.returncode}") + " - evidence gap"
    try:
        pkgs = json.loads(res.stdout or "[]") or []
    except ValueError:
        return set(), "failed: unreadable -json output - evidence gap"
    dead = set()
    rel = Rel(root)
    for p in pkgs:
        for f in p.get("Funcs") or []:
            pos = f.get("Position") or {}
            if pos.get("File"):
                # deadcode prints positions relative to its working directory.
                dead.add((rel(root / pos["File"]), int(pos.get("Line") or 0)))
    return dead, f"ran `deadcode -json <root>/...`: {len(dead)} unreachable function(s) (tests not used as roots)"


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Inventory a Go module for audit.md PHASE 1 (files, packages, exported symbols, "
                    "entrypoints) and PHASE 2 (function_index.csv, package_index.csv). Prints a Markdown "
                    "summary to stdout; writes CSVs only with --out.",
        epilog=HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--root", default=".", help="Go module checkout to inventory (default: .)")
    ap.add_argument("--out", metavar="DIR", help="directory for the CSV artifacts, created if missing; in an "
                    "existing DIR only this script's outputs (and their .partNN chunks) are replaced")
    ap.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                    help="skip paths relative to --root matching GLOB (fnmatch; a matching directory skips "
                    "everything below it); repeatable")
    ap.add_argument("--rows-per-part", type=int, default=ROWS_PER_PART, metavar="N",
                    help=f"maximum data rows per CSV part (default: {ROWS_PER_PART})")
    ap.add_argument("--no-deadcode", action="store_true", help="do not run `deadcode` even if it is on PATH")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        ap.error(f"--root {args.root!r} is not a directory")
    if args.rows_per_part < 1:
        ap.error("--rows-per-part must be at least 1")

    go = shutil.which("go")
    if not go:
        print("inventory.py: `go` is not on PATH; install Go or use the manual fallback in audit.md",
              file=sys.stderr)
        return 3
    try:
        return inventory(go, root, args)
    except Failure as e:
        print(f"inventory.py: {e}", file=sys.stderr)
        return 1


def inventory(go, root, args):
    env = go_env()
    rel = Rel(root)

    res = run([go, "env", "-json", "GOVERSION", "GOOS", "GOARCH", "GOHOSTOS", "GOHOSTARCH", "GOMOD"], root, env)
    if res.returncode != 0:
        raise Failure("go env failed: " + first_line(res.stderr))
    genv = json.loads(res.stdout)
    gomod = genv.get("GOMOD", "")
    # Outside a module go reports os.devnull ("/dev/null", or "NUL" on Windows).
    if not gomod or gomod.lower() in ("nul", "/dev/null", os.devnull.lower()) or not Path(gomod).is_file():
        raise Failure(f"no go.mod at or above {root}; run from a module root")

    res = run([go, "list", "-e", "-json=Dir,ImportPath,Name,Doc,Module,GoFiles,CgoFiles,TestGoFiles,"
               "XTestGoFiles,IgnoredGoFiles,Imports,Error,DepsErrors,Incomplete", pattern(root)], root, env)
    pkgs = decode_stream(res.stdout) if res.stdout.strip() else []
    if res.returncode != 0 and not pkgs:
        raise Failure("go list failed: " + first_line(res.stderr))
    pkgs = [p for p in pkgs if p.get("Dir")]
    pkgs.sort(key=lambda p: p["ImportPath"])
    module = next((p["Module"]["Path"] for p in pkgs if p.get("Module")), "")

    out_dir = None
    out_rel = None
    if args.out:
        out_dir = Path(args.out).resolve()
        if is_within(out_dir, root):
            out_rel = rel(out_dir)

    skipped = defaultdict(set)
    unreadable = []

    def drop(path, is_dir=False):
        hit = skip_reason(path, args.exclude, out_rel, is_dir)
        if hit:
            skipped[hit[0]].add(hit[1])
        return bool(hit)

    drop.record = lambda reason, path: skipped[reason].add(path)

    files, file_source = list_files(root, drop, unreadable)

    all_ips = {p["ImportPath"] for p in pkgs}
    pkgs = [p for p in pkgs if not drop(rel(p["Dir"]), True)]

    # file -> (package column, flags, package name from go list)
    go_files = {}
    base_of = {}
    listed = set()
    for p in pkgs:
        d = Path(p["Dir"])
        ip = p["ImportPath"]
        groups = [
            (p.get("GoFiles"), ip, ()), (p.get("CgoFiles"), ip, ()),
            (p.get("TestGoFiles"), ip, ("test",)), (p.get("XTestGoFiles"), ip + "_test", ("test",)),
            (p.get("IgnoredGoFiles"), ip, ("build-ignored",)),
        ]
        for names, col, flags in groups:
            for n in names or []:
                f = rel(d / n)
                # Never hand a tool a path component that starts with "-".
                if not n.endswith(".go") or drop(f):
                    continue
                go_files[f] = (col, list(flags))
                base_of[f] = ip
                listed.add(f)
    files |= listed

    # Parse every listed Go file in one `go run` of the helper program.
    order = sorted(go_files)
    parsed = {}
    if order:
        with tempfile.TemporaryDirectory(prefix="go-inventory-") as tmp:
            Path(tmp, "go.mod").write_text(HELPER_GO_MOD, encoding="utf-8")
            Path(tmp, "main.go").write_text(HELPER_GO, encoding="utf-8")
            payload = json.dumps({"files": [str(root / f) for f in order], "watched": sorted(WATCHED_CALLS)})
            # Build the helper for this machine, whatever GOOS/GOARCH the target view uses.
            host = {"GOOS": genv.get("GOHOSTOS", ""), "GOARCH": genv.get("GOHOSTARCH", ""), "CGO_ENABLED": "0"}
            res = run([go, "run", "."], tmp, go_env({k: v for k, v in host.items() if v}), stdin=payload)
        if res.returncode != 0:
            raise Failure("go/ast helper failed: " + first_line(res.stderr))
        for f, info in zip(order, json.loads(res.stdout)):
            parsed[f] = info

    for f, info in parsed.items():
        if info.get("generated"):
            go_files[f][1].append("generated")
    for f in files:
        if f.endswith(".go") and f not in go_files:
            go_files[f] = ("", ["unlisted"])

    have_main = any(p.get("Name") == "main" for p in pkgs)
    if args.no_deadcode:
        dead, dead_status = set(), "not run: --no-deadcode - evidence gap"
    else:
        dead, dead_status = run_deadcode(root, env, have_main)

    # ---- rows ----
    function_rows, symbol_rows, entry_rows = [], [], []
    exported_per_file = Counter()
    parse_errors = []
    pkg_funcs = defaultdict(Counter)
    for f in order:
        info = parsed[f]
        col, flags = go_files[f]
        flag_s = ";".join(sorted(flags))
        test = "test" in flags
        base_pkg = base_of[f]
        if info.get("err"):
            parse_errors.append(f"{f}: {info['err']}")
        for fn in info.get("funcs") or []:
            kind = func_kind(fn, info.get("pkg", ""), test)
            dc = "unreachable" if (f, fn["line"]) in dead else ""
            function_rows.append([
                col, f, fn["line"], kind, fn["recv"], fn["name"], yn(fn["name"][:1].isupper()),
                yn(fn["doc"]), fn["sig"], fn["lines"], flag_s, "", "", dc,
            ])
            bucket = "methods" if kind == "method" else "funcs" if kind in ("func", "init", "main") else "tests"
            pkg_funcs[base_pkg][bucket] += 1
            if dc:
                pkg_funcs[base_pkg]["dead"] += 1
            if kind in ("main", "init") and not test:
                note = "build-ignored file" if "build-ignored" in flags else ""
                entry_rows.append([kind, col, f, fn["line"], fn["name"], "", note])
        if test or "build-ignored" in flags:
            continue
        for s in info.get("syms") or []:
            recv = ""
            if s["kind"] == "method":
                recv = next((x["recv"] for x in info["funcs"] if x["line"] == s["line"] and x["name"] == s["name"]), "")
            symbol_rows.append([col, f, s["line"], s["kind"], recv, s["name"], yn(s["doc"]), s["sig"]])
            exported_per_file[f] += 1
            pkg_funcs[base_pkg]["exported"] += 1
    for f in order:
        col, flags = go_files[f]
        if "test" in flags:
            continue
        for c in parsed[f].get("calls") or []:
            kind = WATCHED_CALLS.get(c["path"], {}).get(c["name"])
            if not kind:
                continue
            note = []
            if kind == "env" and c["arg"] and SECRET_NAME.search(c["arg"]):
                note.append("possible secret source (INFERENCE)")
            if "build-ignored" in flags:
                note.append("build-ignored file")
            entry_rows.append([kind, col, f, c["line"], f"{c['path']}.{c['name']}", c["arg"], "; ".join(note)])
    by_ip = {p["ImportPath"]: p for p in pkgs}
    for p in pkgs:
        for imp in p.get("Imports") or []:
            for prefix in CONFIG_IMPORTS:
                if imp == prefix or imp.startswith(prefix + "/"):
                    entry_rows.append(["config-import", p["ImportPath"], rel(p["Dir"]), "", imp, "",
                                       "known CLI/config library (INFERENCE: its role here)"])

    imported_by = defaultdict(set)
    for p in pkgs:
        for imp in p.get("Imports") or []:
            if imp in by_ip:
                imported_by[imp].add(p["ImportPath"])

    package_rows, load_errors, dep_errors = [], [], []
    for p in pkgs:
        ip = p["ImportPath"]
        imps = p.get("Imports") or []
        internal = sorted(i for i in imps if i in all_ips)
        std = [i for i in imps if i not in all_ips and is_std(i)]
        external = sorted(i for i in imps if i not in all_ips and not is_std(i))
        err = first_line((p.get("Error") or {}).get("Err", ""))
        if err:
            load_errors.append(f"{ip}: {err}")
        if p.get("DepsErrors"):
            dep_errors.append(f"{ip}: {first_line(p['DepsErrors'][0].get('Err', ''))}")
        elif p.get("Incomplete") and not err:
            dep_errors.append(f"{ip}: incomplete (go list could not load it fully)")
        c = pkg_funcs[ip]
        package_rows.append([
            ip, p.get("Name", ""), rel(p["Dir"]), "command" if p.get("Name") == "main" else "library",
            len(p.get("GoFiles") or []) + len(p.get("CgoFiles") or []),
            len(p.get("TestGoFiles") or []) + len(p.get("XTestGoFiles") or []),
            len(p.get("IgnoredGoFiles") or []),
            c["funcs"], c["methods"], c["tests"], c["exported"], yn(bool(p.get("Doc"))),
            ";".join(internal), ";".join(external), len(std), ";".join(sorted(imported_by[ip])),
            c["dead"] if dead_status.startswith("ran") else "", err,
        ])

    dir_counts = defaultdict(Counter)
    file_rows = []
    pkg_by_dir = {rel(p["Dir"]): p["ImportPath"] for p in pkgs}
    for f in sorted(files):
        d = parent(f)
        name = f.rsplit("/", 1)[-1]
        dir_counts[d]["files"] += 1
        if f.endswith(".go"):
            col, flags = go_files.get(f, ("", ["unlisted"]))
            dir_counts[d]["test" if f.endswith("_test.go") else "go"] += 1
            kind = "go"
        else:
            col, flags = "", []
            kind = name if name in ("go.mod", "go.sum", "go.work", "go.work.sum") else "other"
        file_rows.append([f, d, kind, col, ";".join(sorted(flags)), count_lines(root / f, unreadable),
                          exported_per_file[f] if f in parsed and "test" not in flags else ""])
    dir_rows = [[d, c["files"], c["go"], c["test"], pkg_by_dir.get(d, "")] for d, c in sorted(dir_counts.items())]

    function_rows.sort(key=lambda r: (r[0], r[1], r[2], r[4], r[5]))
    symbol_rows.sort(key=lambda r: (r[0], r[1], r[2], r[5]))
    entry_rows.sort(key=lambda r: (r[0], r[1], r[2], r[3] if r[3] != "" else 0, r[4], r[5]))

    written = []
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        per = args.rows_per_part
        for base, header, rows in (
            ("inventory_dirs", DIR_COLUMNS, dir_rows), ("inventory_files", FILE_COLUMNS, file_rows),
            ("inventory_symbols", SYMBOL_COLUMNS, symbol_rows), ("entrypoints", ENTRY_COLUMNS, entry_rows),
            ("function_index", FUNCTION_COLUMNS, function_rows), ("package_index", PACKAGE_COLUMNS, package_rows),
        ):
            written += write_parts(out_dir, base, header, rows, per)

    # ---- summary ----
    flag_count = Counter(fl for _, flags in go_files.values() for fl in flags)
    kinds = Counter(r[3] for r in function_rows)
    unlisted_dirs = sorted({parent(f) for f, (_, fl) in go_files.items() if "unlisted" in fl})
    nested_mods = sorted(parent(f) for f in files if f.rsplit("/", 1)[-1] == "go.mod" and parent(f) != ".")
    commands = [p for p in pkgs if p.get("Name") == "main"]
    envs = sorted({r[5] for r in entry_rows if r[0] == "env" and r[5]})
    ekinds = Counter(r[0] for r in entry_rows)

    o = []
    o.append("# Go audit inventory (scripts/inventory.py)")
    o.append("")
    o.append(f"- root: `{args.root}`; module: `{module or '(none)'}`")
    o.append(f"- toolchain: {genv.get('GOVERSION', '?')} {genv.get('GOOS', '?')}/{genv.get('GOARCH', '?')}"
             + " (GOFLAGS=-mod=readonly replaces any user GOFLAGS)")
    o.append(f"- files from: {file_source}")
    o.append("")
    o.append("## Totals")
    o.append(f"- directories: {len(dir_rows)}; files: {len(file_rows)}")
    go_total = sum(1 for f in files if f.endswith(".go"))
    o.append(f"- .go files: {go_total} (test: {flag_count['test']}, generated: {flag_count['generated']}, "
             f"build-ignored: {flag_count['build-ignored']}, unlisted: {flag_count['unlisted']})")
    o.append(f"- packages: {len(pkgs)} (command: {len(commands)}, library: {len(pkgs) - len(commands)}, "
             f"load errors: {len(load_errors)})")
    o.append(f"- functions: {len(function_rows)} ("
             + ", ".join(f"{k}: {kinds[k]}" for k in sorted(kinds)) + ")")
    o.append(f"- exported symbols (non-test): {len(symbol_rows)}")
    o.append("")
    o.append("## Entrypoints")
    for p in commands:
        mains = [r for r in entry_rows if r[0] == "main" and r[1] == p["ImportPath"] and not r[6]]
        loc = ", ".join(f"{r[2]}:{r[3]}" for r in mains) or "no func main found"
        o.append(f"- command `{p['ImportPath']}`: {loc}")
    if not commands:
        o.append("- no main packages")
    o.append(f"- init functions (non-test): {ekinds['init']}")
    o.append("- call sites: " + (", ".join(f"{k}: {ekinds[k]}" for k in sorted(ekinds) if k not in ("main", "init"))
                                 or "none"))
    if envs:
        o.append("- env vars read (literal names): " + ", ".join(f"`{e}`" for e in envs))
    o.append("")
    o.append("## Evidence limits")
    o.append("- INFERENCE: `callers`/`callees` are blank; no precise call graph was built. Use gopls "
             "(call hierarchy) or golang.org/x/tools/cmd/callgraph before filling them.")
    o.append(f"- deadcode: {dead_status}")
    o.append(f"- build configuration: one GOOS/GOARCH/tags view ({genv.get('GOOS')}/{genv.get('GOARCH')}); "
             "build-ignored files are parsed and flagged, not type-checked.")
    o.append("- entrypoint call sites are package-level calls resolved through imports (os, flag, os/signal, "
             "net, net/http, syscall); method calls such as `(*http.Server).Shutdown` and framework "
             "wiring are not detected.")
    o.append("")
    o.append("## UNREVIEWED/INACCESSIBLE")
    gaps = []
    if nested_mods:
        gaps.append("nested modules not loaded by `go list ./...`: " + ", ".join(f"`{d}`" for d in nested_mods))
    if unlisted_dirs:
        gaps.append(f"{flag_count['unlisted']} unlisted .go file(s) not parsed, in: "
                    + ", ".join(f"`{d}`" for d in unlisted_dirs[:20])
                    + (f" (+{len(unlisted_dirs) - 20} more)" if len(unlisted_dirs) > 20 else ""))
    gaps += [f"package load error: {e}" for e in load_errors]
    gaps += [f"dependency errors (offline, GOPROXY=off): {e}" for e in dep_errors[:10]]
    if len(dep_errors) > 10:
        gaps.append(f"... {len(dep_errors) - 10} more packages with dependency errors")
    gaps += [f"parse error: {e}" for e in parse_errors]
    gaps += [f"unreadable {e}" for e in unreadable]
    o += [f"- {g}" for g in gaps] or ["- none detected by the script"]
    o.append("")
    o.append("## Skipped by discovery rules")
    for reason in sorted(skipped):
        paths = sorted(skipped[reason])
        o.append(f"- {reason}: " + ", ".join(f"`{p}`" for p in paths[:20])
                 + (f" (+{len(paths) - 20} more)" if len(paths) > 20 else ""))
    if not skipped:
        o.append("- none")
    if written:
        o.append("")
        o.append(f"## Artifacts in `{args.out}`")
        o += [f"- {name}: {n} rows" for name, n in written]
    print("\n".join(o))
    return 1 if load_errors or dep_errors or parse_errors or unreadable else 0


if __name__ == "__main__":
    sys.exit(main())

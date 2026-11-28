#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Mechanical inventory for the operator audit (audit.md PHASE 1 and PHASE 2).

Lists the Go packages with `go list`, parses every non-test Go file with
go/parser + go/ast (a small helper program written to a temporary directory and
run with `go run`), reads kubebuilder markers from comments, and reads the
CustomResourceDefinition, ValidatingAdmissionPolicy(Binding) and
Validating/MutatingWebhookConfiguration manifests in the checkout. It does not
judge anything; it gives the audit exact rows to start from.

CSV files (written to --out DIR; without --out only the summary is printed):

  inventory.csv        kind,path,name,roles,go_files,generated_files,test_files,objects
                       One row per Go package (kind=package; roles from
                       api, controller, webhook, entrypoint, test) and per
                       manifest file holding one of the kinds above
                       (kind=manifest; objects=Kind/name;...).
  api_index.csv        row_type,group,version,kind,name,file,line,detail,basis
                       row_type: group_version, type (a +kubebuilder:object:root
                       type that is not a List), status, conditions, cel_rule,
                       default, validation, conversion, crd_version,
                       crd_conversion.
  controller_index.csv row_type,name,package,file,line,target,detail,basis
                       row_type: reconciler (a type with a Reconcile method),
                       registration (a NewControllerManagedBy chain), watch
                       (For/Owns/Watches* in that chain), predicate
                       (WithEventFilter), webhook_registration
                       (NewWebhookManagedBy chain), webhook_marker,
                       webhook_handler (Default/ValidateCreate/ValidateUpdate/
                       ValidateDelete methods), setup_call, manager,
                       admission_policy, admission_policy_binding,
                       webhook_config.
  rbac.csv             file,line,groups,resources,verbs,resource_names,urls,namespace
                       One row per +kubebuilder:rbac marker, values as written.
  finalizers.csv       value,usage,function,file,line,basis
                       AddFinalizer/RemoveFinalizer/ContainsFinalizer calls with
                       the finalizer string resolved lexically (a local that
                       shadows a package-level name is not replaced by it):
                       basis=exact when built from literals and consts,
                       INFERENCE when it depends on a package-level var
                       initializer (it may be reassigned), unresolved
                       otherwise (value is then the expression). Plus string
                       consts/vars whose name contains "finalizer"
                       (basis=INFERENCE: the name suggests a finalizer).
                       Builder chains split across statements are followed
                       through the variable that holds them.

basis is "exact" unless stated otherwise. Paths are relative to --root with
forward slashes; rows are sorted.

The summary (stdout) gives totals, the skipped paths, and an
UNREVIEWED/INACCESSIBLE list (files that did not parse, packages go list could
not list, unreadable directories or files, and any YAML document mentioning
one of the manifest kinds that is not plain block YAML: Helm templates, flow
mappings, nested or multi-line flow, anchors, aliases, tags).

Discovery skips hidden directories (names starting with "."; this covers .git
and agent worktrees under .claude/), node_modules, vendor, target, dist, build
and __pycache__, Go-ignored directories (testdata, names starting with "_"),
symlinks (not followed), any path component starting with "-", and every path
matching an --exclude glob (fnmatch syntax, matched against the path relative
to --root with forward slashes; "*" also matches "/").

Every go command runs offline and pinned (GOPROXY=off GOSUMDB=off
GOTOOLCHAIN=local GOWORK=off GOFLAGS=-mod=readonly, GONOPROXY/GONOSUMDB/
GOPRIVATE cleared); the parser helper is built for the host with CGO_ENABLED=0.

A CSV with more than --rows-per-part data rows (default 500, the audit's
artifact limit) is written as <name>.part01.csv, <name>.part02.csv, ... each
with the header row. Reusing an existing --out removes stale parts (and the
unsplit file) of these five outputs only; nothing else in DIR is touched.

Exit codes: 0 success; 1 ran, but something is UNREVIEWED/INACCESSIBLE or go
list failed; 2 usage error; 3 `go` is not on PATH (packages and Go syntax
cannot be read exactly without it).
"""

import argparse
import csv
import fnmatch
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HELPER_GO = r'''package main

import (
	"bytes"
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/printer"
	"go/token"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

type Pkg struct {
	ImportPath string
	Dir        string
	Name       string
	Files      []string
}

type Input struct {
	Root     string
	Packages []Pkg
}

type Marker struct {
	Line int
	Text string
}

type Field struct {
	Name    string
	Type    string
	Line    int
	Markers []Marker
}

type TypeDecl struct {
	Dir, File, Name string
	Line            int
	Struct          bool
	Markers         []Marker
	Fields          []Field
}

type Method struct {
	Dir, File, Recv, Name string
	Line                  int
}

type Call struct {
	Name   string
	Line   int
	Target string
	Args   []string
}

type Chain struct {
	Dir, File, Func, Root string
	Line                  int
	Calls                 []Call
}

type Loc struct {
	Dir, File, Func, Text string
	Line                  int
}

type Finalizer struct {
	Dir, File, Func, Call, Expr, Value string
	Line                               int
	Basis                              string // exact, INFERENCE or unresolved
}

type FileInfo struct {
	Dir, File, Error string
	Generated        bool
}

type Output struct {
	Files          []FileInfo
	PackageMarkers []Loc
	Markers        []Loc
	Types          []TypeDecl
	Methods        []Method
	Chains         []Chain
	SetupCalls     []Loc
	Managers       []Loc
	Finalizers     []Finalizer
	Consts         []Loc
}

var fset = token.NewFileSet()

func text(e ast.Node) string {
	var b bytes.Buffer
	if err := printer.Fprint(&b, fset, e); err != nil {
		return ""
	}
	return strings.Join(strings.Fields(b.String()), " ")
}

func line(p token.Pos) int { return fset.Position(p).Line }

func markers(g *ast.CommentGroup) []Marker {
	var out []Marker
	if g == nil {
		return out
	}
	for _, c := range g.List {
		var lines []string
		if strings.HasPrefix(c.Text, "//") {
			lines = []string{c.Text[2:]}
		} else {
			lines = strings.Split(strings.TrimSuffix(c.Text[2:], "*/"), "\n")
		}
		for i, l := range lines {
			t := strings.TrimSpace(l)
			if len(t) > 1 && t[0] == '+' {
				out = append(out, Marker{line(c.Pos()) + i, strings.TrimSpace(t[1:])})
			}
		}
	}
	return out
}

// typeText renders &T{} / T{} as T, anything else as written.
func typeText(e ast.Expr) string {
	if u, ok := e.(*ast.UnaryExpr); ok && u.Op == token.AND {
		e = u.X
	}
	if c, ok := e.(*ast.CompositeLit); ok && c.Type != nil {
		return text(c.Type)
	}
	return text(e)
}

func recvName(fd *ast.FuncDecl) string {
	if fd.Recv == nil || len(fd.Recv.List) == 0 {
		return ""
	}
	t := fd.Recv.List[0].Type
	if s, ok := t.(*ast.StarExpr); ok {
		t = s.X
	}
	switch x := t.(type) {
	case *ast.IndexExpr:
		t = x.X
	case *ast.IndexListExpr:
		t = x.X
	}
	if id, ok := t.(*ast.Ident); ok {
		return id.Name
	}
	return text(t)
}

// Resolution levels, worst wins when values are combined.
const (
	exact      = 0 // built only from string literals and const declarations
	inferred   = 1 // depends on a package-level var initializer (may be reassigned)
	unresolved = 2 // anything else: locals, calls, other modules, shadowed names
)

var levelName = []string{"exact", "INFERENCE", "unresolved"}

type constRef struct {
	expr    ast.Expr
	file    *ast.File
	ip      string
	spec    *ast.ValueSpec
	isConst bool
}

var (
	consts   = map[string]map[string]constRef{} // import path -> name -> expr
	pkgNames = map[string]string{}              // import path -> package name
)

func importsOf(f *ast.File) map[string]string {
	m := map[string]string{}
	for _, s := range f.Imports {
		p, _ := strconv.Unquote(s.Path.Value)
		name := ""
		if s.Name != nil {
			name = s.Name.Name
		} else if n, ok := pkgNames[p]; ok {
			name = n
		}
		if name != "" {
			m[name] = p
		}
	}
	return m
}

func worst(a, b int) int {
	if a > b {
		return a
	}
	return b
}

func fromRef(c constRef, depth int) (string, int) {
	v, lvl := valueOf(c.expr, c.file, c.ip, depth+1)
	if !c.isConst {
		lvl = worst(lvl, inferred)
	}
	return v, lvl
}

// valueOf evaluates a string expression. Identifiers are resolved lexically:
// the parser binds names declared in the same file (locals included) through
// Ident.Obj, so a local declaration shadowing a package-level one is seen and
// never replaced by the package-level value.
func valueOf(e ast.Expr, f *ast.File, ip string, depth int) (string, int) {
	if depth > 16 {
		return "", unresolved
	}
	switch x := e.(type) {
	case *ast.BasicLit:
		if x.Kind == token.STRING {
			if s, err := strconv.Unquote(x.Value); err == nil {
				return s, exact
			}
		}
	case *ast.ParenExpr:
		return valueOf(x.X, f, ip, depth+1)
	case *ast.BinaryExpr:
		if x.Op == token.ADD {
			a, la := valueOf(x.X, f, ip, depth+1)
			b, lb := valueOf(x.Y, f, ip, depth+1)
			return a + b, worst(la, lb)
		}
	case *ast.Ident:
		if x.Obj != nil {
			vs, ok := x.Obj.Decl.(*ast.ValueSpec)
			if !ok {
				return "", unresolved // :=, parameter, range variable, ...
			}
			if c, ok := consts[ip][x.Name]; ok && c.spec == vs {
				return fromRef(c, depth)
			}
			// A declaration local to the function: only a const is exact.
			if x.Obj.Kind != ast.Con {
				return "", unresolved
			}
			for i, n := range vs.Names {
				if n.Name == x.Name && i < len(vs.Values) {
					return valueOf(vs.Values[i], f, ip, depth+1)
				}
			}
			return "", unresolved
		}
		// Not bound in this file: a package-level name from another file.
		if c, ok := consts[ip][x.Name]; ok {
			return fromRef(c, depth)
		}
	case *ast.SelectorExpr:
		if id, ok := x.X.(*ast.Ident); ok && id.Obj == nil {
			if p, ok := importsOf(f)[id.Name]; ok {
				if c, ok := consts[p][x.Sel.Name]; ok {
					return fromRef(c, depth)
				}
			}
		}
	}
	return "", unresolved
}

var builderRoots = map[string]string{
	"NewControllerManagedBy": "controller",
	"ControllerManagedBy":    "controller",
	"NewWebhookManagedBy":    "webhook",
	"WebhookManagedBy":       "webhook",
}

func main() {
	var in Input
	if err := json.NewDecoder(os.Stdin).Decode(&in); err != nil {
		os.Stderr.WriteString("helper: bad input: " + err.Error() + "\n")
		os.Exit(2)
	}
	out := Output{}
	type parsed struct {
		pkg  Pkg
		rel  string
		file *ast.File
	}
	var files []parsed
	for _, p := range in.Packages {
		pkgNames[p.ImportPath] = p.Name
		if consts[p.ImportPath] == nil {
			consts[p.ImportPath] = map[string]constRef{}
		}
		for _, rel := range p.Files {
			f, err := parser.ParseFile(fset, filepath.Join(in.Root, filepath.FromSlash(rel)), nil, parser.ParseComments)
			if err != nil {
				out.Files = append(out.Files, FileInfo{Dir: p.Dir, File: rel, Error: strings.SplitN(err.Error(), "\n", 2)[0]})
				continue
			}
			out.Files = append(out.Files, FileInfo{Dir: p.Dir, File: rel, Generated: ast.IsGenerated(f)})
			files = append(files, parsed{p, rel, f})
			for _, d := range f.Decls {
				g, ok := d.(*ast.GenDecl)
				if !ok || (g.Tok != token.CONST && g.Tok != token.VAR) {
					continue
				}
				for _, s := range g.Specs {
					vs := s.(*ast.ValueSpec)
					for i, n := range vs.Names {
						if i < len(vs.Values) {
							consts[p.ImportPath][n.Name] = constRef{vs.Values[i], f, p.ImportPath, vs, g.Tok == token.CONST}
						}
					}
				}
			}
		}
	}

	for _, pf := range files {
		f, dir, rel, ip := pf.file, pf.pkg.Dir, pf.rel, pf.pkg.ImportPath
		// Comment groups above the package clause hold package markers.
		for _, g := range f.Comments {
			ms := markers(g)
			for _, m := range ms {
				loc := Loc{Dir: dir, File: rel, Line: m.Line, Text: m.Text}
				out.Markers = append(out.Markers, loc)
				if g.End() < f.Package {
					out.PackageMarkers = append(out.PackageMarkers, loc)
				}
			}
		}
		// Index comment groups by end line to find the group one blank line
		// above a type's doc comment, which controller-gen also reads.
		byEnd := map[int]*ast.CommentGroup{}
		for _, g := range f.Comments {
			byEnd[line(g.End())] = g
		}
		for _, d := range f.Decls {
			switch x := d.(type) {
			case *ast.GenDecl:
				if x.Tok == token.CONST || x.Tok == token.VAR {
					for _, s := range x.Specs {
						vs := s.(*ast.ValueSpec)
						for i, n := range vs.Names {
							if i >= len(vs.Values) || !strings.Contains(strings.ToLower(n.Name), "finalizer") {
								continue
							}
							if v, lvl := valueOf(vs.Values[i], f, ip, 0); lvl != unresolved {
								out.Consts = append(out.Consts, Loc{Dir: dir, File: rel, Line: line(n.Pos()), Func: x.Tok.String() + " " + n.Name, Text: v})
							}
						}
					}
				}
				if x.Tok != token.TYPE {
					continue
				}
				for _, s := range x.Specs {
					ts := s.(*ast.TypeSpec)
					doc := ts.Doc
					if doc == nil && !x.Lparen.IsValid() {
						doc = x.Doc
					}
					top := line(ts.Pos())
					if !x.Lparen.IsValid() {
						top = line(x.Pos())
					}
					var ms []Marker
					if doc != nil {
						top = line(doc.Pos())
					}
					if prev, ok := byEnd[top-2]; ok && prev != doc {
						ms = append(ms, markers(prev)...)
					}
					ms = append(ms, markers(doc)...)
					td := TypeDecl{Dir: dir, File: rel, Name: ts.Name.Name, Line: line(ts.Pos()), Markers: ms}
					if st, ok := ts.Type.(*ast.StructType); ok {
						td.Struct = true
						for _, fl := range st.Fields.List {
							names := []string{}
							for _, n := range fl.Names {
								names = append(names, n.Name)
							}
							if len(names) == 0 {
								names = []string{typeText(fl.Type)}
							}
							for _, n := range names {
								td.Fields = append(td.Fields, Field{Name: n, Type: text(fl.Type), Line: line(fl.Pos()), Markers: markers(fl.Doc)})
							}
						}
					}
					out.Types = append(out.Types, td)
				}
			case *ast.FuncDecl:
				recv := recvName(x)
				fn := x.Name.Name
				if recv != "" {
					fn = recv + "." + fn
					out.Methods = append(out.Methods, Method{Dir: dir, File: rel, Recv: recv, Name: x.Name.Name, Line: line(x.Pos())})
				}
				if x.Body == nil {
					continue
				}
				seen := map[*ast.CallExpr]bool{}
				// Builder variables, keyed by the parser's object for the
				// variable (its identity), mapped to the chain they hold.
				vars := map[any]int{}
				varKey := func(id *ast.Ident) any {
					if id.Obj != nil {
						return id.Obj
					}
					return id.Name
				}
				// chain records e if it is a builder chain: a call chain
				// rooted at NewControllerManagedBy/NewWebhookManagedBy (a new
				// chain), or at a variable holding one (its calls continue
				// that chain). It returns the chain index.
				chain := func(e ast.Expr) (int, bool) {
					call, ok := e.(*ast.CallExpr)
					if !ok || seen[call] {
						return 0, false
					}
					top := call
					var calls []*ast.CallExpr // outermost first
					idx := -1
					for idx < 0 {
						switch fun := call.Fun.(type) {
						case *ast.SelectorExpr:
							if _, ok := builderRoots[fun.Sel.Name]; ok {
								seen[call] = true
								out.Chains = append(out.Chains, Chain{Dir: dir, File: rel, Func: fn, Root: fun.Sel.Name, Line: line(top.Pos())})
								idx = len(out.Chains) - 1
								continue
							}
							if inner, ok := fun.X.(*ast.CallExpr); ok {
								calls = append(calls, call)
								call = inner
								continue
							}
							if id, ok := fun.X.(*ast.Ident); ok {
								if i, ok := vars[varKey(id)]; ok {
									calls = append(calls, call)
									idx = i
									continue
								}
							}
							return 0, false
						case *ast.Ident:
							if _, ok := builderRoots[fun.Name]; ok {
								seen[call] = true
								out.Chains = append(out.Chains, Chain{Dir: dir, File: rel, Func: fn, Root: fun.Name, Line: line(top.Pos())})
								idx = len(out.Chains) - 1
								continue
							}
							return 0, false
						default:
							return 0, false
						}
					}
					for i := len(calls) - 1; i >= 0; i-- {
						c := calls[i]
						seen[c] = true
						sel := c.Fun.(*ast.SelectorExpr)
						cl := Call{Name: sel.Sel.Name, Line: line(sel.Sel.Pos())}
						for j, a := range c.Args {
							cl.Args = append(cl.Args, text(a))
							if j == 0 {
								cl.Target = typeText(a)
							}
						}
						out.Chains[idx].Calls = append(out.Chains[idx].Calls, cl)
					}
					return idx, true
				}
				ast.Inspect(x.Body, func(n ast.Node) bool {
					switch n := n.(type) {
					case *ast.AssignStmt:
						for i, r := range n.Rhs {
							if idx, ok := chain(r); ok && i < len(n.Lhs) {
								if id, ok := n.Lhs[i].(*ast.Ident); ok {
									vars[varKey(id)] = idx
								}
							}
						}
					case *ast.ValueSpec:
						for i, r := range n.Values {
							if idx, ok := chain(r); ok && i < len(n.Names) {
								vars[varKey(n.Names[i])] = idx
							}
						}
					case *ast.CallExpr:
						if seen[n] {
							return true
						}
						if _, ok := chain(n); ok {
							return true
						}
						sel, ok := n.Fun.(*ast.SelectorExpr)
						if !ok {
							return true
						}
						switch sel.Sel.Name {
						case "SetupWithManager", "SetupWebhookWithManager":
							x := sel.X
							for {
								if p, ok := x.(*ast.ParenExpr); ok {
									x = p.X
									continue
								}
								break
							}
							out.SetupCalls = append(out.SetupCalls, Loc{Dir: dir, File: rel, Func: fn, Line: line(n.Pos()), Text: typeText(x) + "." + sel.Sel.Name})
						case "NewManager", "New":
							if id, ok := sel.X.(*ast.Ident); !ok || (sel.Sel.Name == "New" && id.Name != "manager") {
								return true
							}
							opts := ""
							for _, a := range n.Args {
								e := a
								if u, ok := e.(*ast.UnaryExpr); ok && u.Op == token.AND {
									e = u.X
								}
								if cl, ok := e.(*ast.CompositeLit); ok {
									keys := []string{}
									for _, el := range cl.Elts {
										if kv, ok := el.(*ast.KeyValueExpr); ok {
											keys = append(keys, text(kv.Key))
										}
									}
									opts = "options=" + strings.Join(keys, ",")
								}
							}
							if opts == "" && len(n.Args) > 1 {
								opts = "options=" + text(n.Args[1])
							}
							out.Managers = append(out.Managers, Loc{Dir: dir, File: rel, Func: fn, Line: line(n.Pos()), Text: text(n.Fun) + ";" + opts})
						case "AddFinalizer", "RemoveFinalizer", "ContainsFinalizer":
							if len(n.Args) < 2 {
								return true
							}
							v, lvl := valueOf(n.Args[1], f, ip, 0)
							out.Finalizers = append(out.Finalizers, Finalizer{Dir: dir, File: rel, Func: fn, Call: sel.Sel.Name, Expr: text(n.Args[1]), Value: v, Line: line(n.Pos()), Basis: levelName[lvl]})
						}
					}
					return true
				})
			}
		}
	}
	enc := json.NewEncoder(os.Stdout)
	if err := enc.Encode(out); err != nil {
		os.Exit(1)
	}
}
'''

MANIFEST_KINDS = {
    "CustomResourceDefinition": "crd",
    "ValidatingAdmissionPolicy": "admission_policy",
    "ValidatingAdmissionPolicyBinding": "admission_policy_binding",
    "ValidatingWebhookConfiguration": "webhook_config",
    "MutatingWebhookConfiguration": "webhook_config",
}
# Conservative: any `kind: <relevant kind>` in block or flow style, quoted or
# not, with or without a trailing comment. A document it matches is either
# parsed (and its real top-level kind used) or reported as UNREVIEWED.
KIND_HINT_RE = re.compile(
    r"""["']?\bkind["']?\s*:\s*["']?(""" + "|".join(MANIFEST_KINDS) + r")\b"
)
SKIP_DIRS = {"node_modules", "vendor", "target", "dist", "build", "__pycache__", "testdata"}
ROWS_PER_PART = 500  # audit.md: chunk artifacts to 500 rows per file part
WEBHOOK_METHODS = ("Default", "ValidateCreate", "ValidateUpdate", "ValidateDelete")
WATCH_CALLS = ("For", "Owns", "Watches", "WatchesRawSource", "WatchesMetadata")

COLUMNS = {
    "inventory.csv": ["kind", "path", "name", "roles", "go_files", "generated_files", "test_files", "objects"],
    "api_index.csv": ["row_type", "group", "version", "kind", "name", "file", "line", "detail", "basis"],
    "controller_index.csv": ["row_type", "name", "package", "file", "line", "target", "detail", "basis"],
    "rbac.csv": ["file", "line", "groups", "resources", "verbs", "resource_names", "urls", "namespace"],
    "finalizers.csv": ["value", "usage", "function", "file", "line", "basis"],
}


class Failure(Exception):
    pass


# --------------------------------------------------------------------------
# Go side


GO_ENV = {
    # Offline and pinned to the installed toolchain: nothing is downloaded.
    "GOPROXY": "off", "GOSUMDB": "off", "GONOPROXY": "", "GONOSUMDB": "", "GOPRIVATE": "",
    "GOTOOLCHAIN": "local", "GOWORK": "off",
    # Overrides any user GOFLAGS (e.g. -mod=mod) so go.mod/go.sum are never rewritten.
    "GOFLAGS": "-mod=readonly",
}


def go_env():
    return dict(os.environ, **GO_ENV)


def go_list(go, root):
    """Packages under root, as dicts from `go list -e -json ./...`."""
    fields = "ImportPath,Name,Dir,GoFiles,CgoFiles,IgnoredGoFiles,TestGoFiles,XTestGoFiles,Error"
    res = subprocess.run(
        [go, "list", "-e", "-json=" + fields, "./..."],
        cwd=root, env=go_env(), capture_output=True, text=True, encoding="utf-8",
    )
    if res.returncode != 0:
        raise Failure("go list failed: " + (res.stderr.strip().splitlines() or ["(no output)"])[0])
    dec = json.JSONDecoder()
    out, i, s = [], 0, res.stdout
    while True:
        while i < len(s) and s[i].isspace():
            i += 1
        if i >= len(s):
            break
        obj, i = dec.raw_decode(s, i)
        out.append(obj)
    return out


def run_helper(go, root, packages):
    payload = json.dumps({"Root": str(root), "Packages": packages})
    with tempfile.TemporaryDirectory(prefix="operator-inventory-") as tmp:
        Path(tmp, "go.mod").write_text("module inventoryhelper\n\ngo 1.21\n", encoding="utf-8")
        Path(tmp, "main.go").write_text(HELPER_GO, encoding="utf-8")
        env = go_env()
        # Build the helper for the host, whatever GOOS/GOARCH the user exported.
        host = subprocess.run(
            [go, "env", "GOHOSTOS", "GOHOSTARCH"], cwd=tmp, env=env,
            capture_output=True, text=True, encoding="utf-8",
        )
        hostos, _, hostarch = host.stdout.strip().partition("\n")
        if host.returncode != 0 or not hostos or not hostarch:
            raise Failure("go env GOHOSTOS GOHOSTARCH failed: " + host.stderr.strip())
        env.update(GOOS=hostos.strip(), GOARCH=hostarch.strip(), CGO_ENABLED="0")
        res = subprocess.run(
            [go, "run", "."], cwd=tmp, env=env, input=payload,
            capture_output=True, text=True, encoding="utf-8",
        )
    if res.returncode != 0:
        raise Failure("go helper failed: " + res.stderr.strip())

    def lists(v):  # Go encodes nil slices as null
        if isinstance(v, dict):
            return {k: ([] if x is None else lists(x)) for k, x in v.items()}
        if isinstance(v, list):
            return [lists(x) for x in v]
        return v

    return lists(json.loads(res.stdout))


# --------------------------------------------------------------------------
# YAML (the block subset that Kubernetes manifests use)


def _strip_comment(s):
    q = None
    for i, ch in enumerate(s):
        if q:
            if ch == q:
                q = None
        elif ch in "'\"" and (i == 0 or s[i - 1] in " :[{,-"):
            q = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s


def _split_flow(inner):
    """Split a one-line flow sequence body on commas outside quotes."""
    parts, cur, q = [], [], None
    for ch in inner:
        if q:
            if ch == q:
                q = None
        elif ch in "'\"":
            q = ch
        elif ch == ",":
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    parts.append("".join(cur))
    return parts


def _scalar(v):
    """A scalar, a one-line flow sequence of scalars, or {}. Anything else
    (flow mappings, nested or multi-line flow, anchors, aliases, tags, broken
    quoting) raises YamlError so the document is reported, not misread."""
    v = _strip_comment(v).strip()
    if not v:
        return None
    if v[0] in "|>":
        return ""  # block scalar; its lines are skipped as continuation
    if v[0] in "&*!":
        raise YamlError("anchor, alias or tag: " + v)
    if v[0] == '"':
        try:
            out = json.loads(v)
        except ValueError:
            raise YamlError("double-quoted scalar: " + v) from None
        if not isinstance(out, str):
            raise YamlError(v)
        return out
    if v[0] == "'":
        if len(v) < 2 or not v.endswith("'"):
            raise YamlError("single-quoted scalar: " + v)
        return v[1:-1].replace("''", "'")
    if v[0] == "[":
        inner = v[1:-1].strip()
        if not v.endswith("]") or any(ch in inner for ch in "[]{}"):
            raise YamlError("flow sequence: " + v)
        if not inner:
            return []
        items = [x.strip() for x in _split_flow(inner)]
        if any(not x for x in items):
            raise YamlError("flow sequence: " + v)
        return [_scalar(x) for x in items]
    if v[0] == "{":
        if v.endswith("}") and not v[1:-1].strip():
            return {}
        raise YamlError("flow mapping: " + v)
    return v


def _split_key(c):
    if c[0] in "'\"":
        end = c.find(c[0], 1)
        if end > 0 and c[end + 1:end + 2] == ":":
            return c[1:end], c[end + 2:]
        return None, None
    m = re.match(r"([^\s:][^:]*?):(?:\s+(.*))?$", c)
    if not m or c.startswith(("[", "{")):
        return None, None
    return m.group(1), m.group(2) or ""


class YamlError(Exception):
    pass


def _parse(lines):
    pos = [0]

    def ind(i):
        return lines[i][0]

    def skip_deeper(level):
        while pos[0] < len(lines) and ind(pos[0]) > level:
            pos[0] += 1

    def node(level):
        c = lines[pos[0]][1]
        if c == "-" or c.startswith("- "):
            return seq(level)
        return mapping(level)

    def child(level, same_level_seq_ok):
        if pos[0] < len(lines):
            nl, nc = lines[pos[0]]
            if nl > level:
                return node(nl)
            if same_level_seq_ok and nl == level and (nc == "-" or nc.startswith("- ")):
                return seq(level)
        return None

    def mapping(level):
        d = {}
        while pos[0] < len(lines) and ind(pos[0]) == level:
            c = lines[pos[0]][1]
            if c == "-" or c.startswith("- "):
                break
            k, rest = _split_key(c)
            if k is None:
                raise YamlError(c)
            pos[0] += 1
            if _scalar(rest) is None:
                d[k] = child(level, True)
            else:
                d[k] = _scalar(rest)
                skip_deeper(level)
        if pos[0] < len(lines) and ind(pos[0]) > level:
            raise YamlError(lines[pos[0]][1])
        return d

    def seq(level):
        out = []
        while pos[0] < len(lines) and ind(pos[0]) == level:
            c = lines[pos[0]][1]
            if not (c == "-" or c.startswith("- ")):
                break
            rest = c[1:].lstrip()
            if not rest:
                pos[0] += 1
                out.append(child(level, False))
                continue
            k, _ = _split_key(rest)
            if k is not None:
                lines[pos[0]] = (level + len(c) - len(rest), rest)
                out.append(mapping(lines[pos[0]][0]))
            else:
                pos[0] += 1
                out.append(_scalar(rest))
                skip_deeper(level)
        return out

    if not lines:
        return None
    v = node(ind(0))
    if pos[0] != len(lines):
        raise YamlError(lines[pos[0]][1])
    return v


def yaml_docs(text):
    """Yield (start_line, value) per document; value is None when the
    document is not in the supported subset (flow style, templates, ...)."""
    docs, cur, start = [], [], 1
    for n, raw in enumerate(text.splitlines(), 1):
        if raw.rstrip() == "---" or raw.startswith("--- "):
            docs.append((start, cur))
            cur, start = [], n + 1
            continue
        cur.append(raw)
    docs.append((start, cur))
    for start, raw_lines in docs:
        body = "\n".join(raw_lines)
        if not body.strip():
            continue
        first = start
        for off, l in enumerate(raw_lines):
            if l.strip() and not l.lstrip().startswith("#"):
                first = start + off
                break
        if "{{" in body or "\t" in body:
            yield first, body, None
            continue
        lines = []
        for l in raw_lines:
            s = l.rstrip()
            if not s.strip() or s.lstrip().startswith("#"):
                continue
            lines.append((len(s) - len(s.lstrip(" ")), s.strip()))
        try:
            yield first, body, _parse(lines)
        except (YamlError, IndexError):
            yield first, body, None


def get(d, *path):
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def cel_rules(v):
    """Number of x-kubernetes-validations entries anywhere under v."""
    if isinstance(v, dict):
        own = v.get("x-kubernetes-validations")
        n = len(own) if isinstance(own, list) else 0
        return n + sum(cel_rules(x) for k, x in v.items() if k != "x-kubernetes-validations")
    if isinstance(v, list):
        return sum(cel_rules(x) for x in v)
    return 0


def s(v):
    if v is None:
        return ""
    if isinstance(v, list):
        return ",".join(s(x) for x in v)
    return str(v)


def kv(pairs):
    return ";".join(f"{k}={s(v)}" for k, v in pairs if v not in (None, "", []))


# --------------------------------------------------------------------------
# Markers


def split_args(a):
    """Split kubebuilder marker arguments on commas outside quotes/braces."""
    parts, cur, q, depth = [], [], None, 0
    for ch in a:
        if q:
            cur.append(ch)
            if ch == q:
                q = None
            continue
        if ch in "\"'`":
            q = ch
        elif ch in "{[(":
            depth += 1
        elif ch in "}])":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    if cur:
        parts.append("".join(cur))
    out = {}
    for p in parts:
        k, _, v = p.partition("=")
        out[k.strip()] = v.strip()
    return out


def marker_rows(fq, owner, kind_of, gv, markers, rows):
    for m in markers:
        t = m["Text"]
        if t.startswith("kubebuilder:validation:XValidation"):
            rt, detail = "cel_rule", t[len("kubebuilder:validation:XValidation"):].lstrip(":")
        elif t.startswith("kubebuilder:validation:"):
            rt, detail = "validation", t[len("kubebuilder:validation:"):]
        elif t.startswith("kubebuilder:default") or t.startswith("default="):
            rt = "default"
            detail = t[len("kubebuilder:default"):] if t.startswith("kubebuilder:") else t[len("default"):]
            detail = detail.lstrip(":").lstrip("=")
        else:
            continue
        rows.append([rt, gv[0], gv[1], kind_of, owner, fq, m["Line"], detail, "exact"])


# --------------------------------------------------------------------------
# Inventory


def rel(root, p):
    try:
        return Path(p).resolve().relative_to(root).as_posix() or "."
    except ValueError:
        return Path(p).as_posix()


def hostile(relpath):
    """A path component starting with "-" could be read as a flag; skip it."""
    return any(part.startswith("-") for part in relpath.split("/"))


class Skips:
    """Decides which relative paths discovery skips, and remembers why."""

    def __init__(self, excludes):
        self.excludes = list(excludes)
        self.skipped = {}

    def why(self, relpath, is_dir=True):
        if relpath in ("", "."):
            return None
        parts = relpath.split("/")
        for i, part in enumerate(parts):
            prefix = "/".join(parts[: i + 1])
            # Hidden, vendored/build and Go-ignored names apply to directories.
            if is_dir or i < len(parts) - 1:
                if part.startswith("."):
                    return prefix, "hidden"
                if part in SKIP_DIRS:
                    return prefix, "default skip"
                if part.startswith("_"):
                    return prefix, "Go-ignored ('_' prefix)"
            if part.startswith("-"):
                return prefix, "name starts with '-'"
            glob = next((g for g in self.excludes if fnmatch.fnmatchcase(prefix, g)), None)
            if glob is not None:
                return prefix, f"--exclude {glob}"
        return None

    def skip(self, relpath, is_dir=True):
        r = self.why(relpath, is_dir)
        if r:
            self.skipped[r[0]] = r[1]
        return r is not None


def collect(root, go, skips):
    unreviewed = []
    pkgs = go_list(go, root)
    helper_pkgs, pkg_meta = [], {}
    for p in pkgs:
        d = rel(root, p.get("Dir", root))
        if skips.skip(d):
            continue
        files = sorted(
            path
            for path in (
                (Path(d) / f).as_posix() if d != "." else f
                for f in p.get("GoFiles", []) + p.get("CgoFiles", []) + p.get("IgnoredGoFiles", [])
            )
            if not skips.skip(path, is_dir=False)
        )
        tests = len(p.get("TestGoFiles", [])) + len(p.get("XTestGoFiles", []))
        pkg_meta[d] = {"import_path": p.get("ImportPath", ""), "name": p.get("Name", ""), "files": files, "tests": tests}
        if p.get("Error") and not files and not tests:
            unreviewed.append((d, "go list: " + p["Error"].get("Err", "").splitlines()[0]))
        if files:
            helper_pkgs.append({"ImportPath": p.get("ImportPath", ""), "Dir": d, "Name": p.get("Name", ""), "Files": files})
    facts = run_helper(go, root, helper_pkgs) if helper_pkgs else {}
    facts = {k: v or [] for k, v in facts.items()}
    for f in facts.get("Files", []):
        if f["Error"]:
            unreviewed.append((f["File"], "parse error: " + f["Error"]))
    return pkg_meta, facts, unreviewed


def scan_manifests(root, unreviewed, skips):
    docs = []

    def walk_error(err):
        where = rel(root, err.filename) if err.filename else "."
        unreviewed.append((where, f"unreadable directory: {err.strerror or err.__class__.__name__}"))

    for dirpath, dirnames, filenames in os.walk(root, onerror=walk_error):
        base = rel(root, dirpath)
        join = (lambda n: n) if base == "." else (lambda n: f"{base}/{n}")
        keep = []
        for d in sorted(dirnames):
            if Path(dirpath, d).is_symlink():
                skips.skipped[join(d)] = "symlink"
            elif not skips.skip(join(d)):
                keep.append(d)
        dirnames[:] = keep
        for fn in sorted(filenames):
            if not fn.endswith((".yaml", ".yml")) or skips.skip(join(fn), is_dir=False):
                continue
            path = Path(dirpath, fn)
            if path.is_symlink():
                skips.skipped[join(fn)] = "symlink"
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as e:
                unreviewed.append((join(fn), f"unreadable: {e.__class__.__name__}"))
                continue
            if not KIND_HINT_RE.search(text):
                continue
            for line, body, doc in yaml_docs(text):
                if not KIND_HINT_RE.search(body):
                    continue
                if doc is None or not isinstance(doc, dict):
                    unreviewed.append((f"{join(fn)}:{line}", "manifest not in plain block YAML (template, flow style, anchors)"))
                    continue
                # The parsed top-level kind decides; a v1 List carries items.
                items = doc.get("items") if doc.get("kind") == "List" else [doc]
                for item in items if isinstance(items, list) else []:
                    if isinstance(item, dict) and item.get("kind") in MANIFEST_KINDS:
                        docs.append((join(fn), line, item))
    return docs


def build(root, go, skips):
    pkg_meta, facts, unreviewed = collect(root, go, skips)
    manifests = scan_manifests(root, unreviewed, skips)

    # Package markers: group/version per API package dir.
    pkg_markers = {}
    for m in facts.get("PackageMarkers", []):
        pkg_markers.setdefault(m["Dir"], []).append(m)
    gv_of = {}
    gv_rows = []
    for d, ms in pkg_markers.items():
        group = next((m["Text"].split("=", 1)[1] for m in ms if m["Text"].startswith("groupName=")), None)
        if group is None:
            continue
        version = next((m["Text"].split("=", 1)[1] for m in ms if m["Text"].startswith("versionName=")), pkg_meta.get(d, {}).get("name", ""))
        gv_of[d] = (group, version)
        gm = next(m for m in ms if m["Text"].startswith("groupName="))
        gv_rows.append(["group_version", group, version, "", pkg_meta.get(d, {}).get("import_path", ""), gm["File"], gm["Line"], "", "exact"])

    types = {(t["Dir"], t["Name"]): t for t in facts.get("Types", [])}
    methods = {}
    for m in facts.get("Methods", []):
        methods.setdefault((m["Dir"], m["Recv"]), {})[m["Name"]] = m

    api, roles = list(gv_rows), {}

    def role(d, r):
        roles.setdefault(d, set()).add(r)

    for d in gv_of:
        role(d, "api")
    for (d, name), t in sorted(types.items()):
        gv = gv_of.get(d, ("", ""))
        mtext = [m["Text"] for m in t["Markers"]]
        is_root = "kubebuilder:object:root=true" in mtext or "kubebuilder:object:root" in mtext
        is_list = is_root and any(f["Name"] == "Items" and f["Type"].startswith("[]") for f in t["Fields"])
        kind = name if is_root and not is_list else ""
        if is_root:
            role(d, "api")
        if kind:
            subres = sorted(x.split(":", 2)[2].split(":")[0] for x in mtext if x.startswith("kubebuilder:subresource:"))
            scope = "Namespaced"
            for x in mtext:
                if x.startswith("kubebuilder:resource:"):
                    scope = split_args(x[len("kubebuilder:resource:"):]).get("scope", scope)
            storage = "yes" if "kubebuilder:storageversion" in mtext else "no"
            printcols = sum(1 for x in mtext if x.startswith("kubebuilder:printcolumn:"))
            api.append(["type", gv[0], gv[1], kind, name, t["File"], t["Line"],
                        kv([("storageversion_marker", storage), ("subresources", subres), ("scope", scope), ("printcolumns", str(printcols))]), "exact"])
            status = next((f for f in t["Fields"] if f["Name"] == "Status"), None)
            if status:
                api.append(["status", gv[0], gv[1], kind, status["Type"], t["File"], status["Line"],
                            kv([("subresource", "yes" if "status" in subres else "no")]), "exact"])
                st = types.get((d, status["Type"].lstrip("*")))
                for f in st["Fields"] if st else []:
                    if f["Name"] == "Conditions" or re.fullmatch(r"\[\]\*?(\w+\.)?Condition", f["Type"]):
                        api.append(["conditions", gv[0], gv[1], kind, f"{st['Name']}.{f['Name']}", st["File"], f["Line"],
                                    kv([("type", f["Type"])]), "exact"])
        for meth, role_name in (("Hub", "hub"), ("ConvertTo", "spoke")):
            m = methods.get((d, name), {}).get(meth)
            if m:
                api.append(["conversion", gv[0], gv[1], kind, name, m["File"], m["Line"], kv([("role", role_name), ("method", meth)]), "exact"])
        marker_rows(t["File"], name, kind, gv, t["Markers"], api)
        for f in t["Fields"]:
            marker_rows(t["File"], f"{name}.{f['Name']}", kind, gv, f["Markers"], api)

    for path, line, doc in manifests:
        if doc.get("kind") != "CustomResourceDefinition":
            continue
        name = s(get(doc, "metadata", "name"))
        for v in get(doc, "spec", "versions") or []:
            if not isinstance(v, dict):
                continue
            sub = get(v, "subresources")
            api.append(["crd_version", s(get(doc, "spec", "group")), s(v.get("name")), s(get(doc, "spec", "names", "kind")), name, path, line,
                        kv([("served", v.get("served")), ("storage", v.get("storage")), ("scope", get(doc, "spec", "scope")),
                            ("subresources", sorted(sub) if isinstance(sub, dict) else None),
                            ("cel_rules", str(cel_rules(v.get("schema"))) if cel_rules(v.get("schema")) else None)]), "exact"])
        strategy = get(doc, "spec", "conversion", "strategy")
        if strategy:
            api.append(["crd_conversion", s(get(doc, "spec", "group")), "", s(get(doc, "spec", "names", "kind")), name, path, line,
                        kv([("strategy", strategy), ("service_path", get(doc, "spec", "conversion", "webhook", "clientConfig", "service", "path"))]), "exact"])

    # Controllers.
    ctl = []
    chains = facts.get("Chains", [])
    # A reconciler's registration is a controller chain in its own
    # SetupWithManager, in the same package: key by (package dir, receiver).
    for_target = {}
    for c in chains:
        if c["Root"] in ("NewControllerManagedBy", "ControllerManagedBy"):
            fr = next((x["Target"] for x in c["Calls"] if x["Name"] == "For"), "")
            for_target.setdefault((c["Dir"], c["Func"]), fr)
    for (d, recv), ms in sorted(methods.items()):
        if "Reconcile" in ms:
            m = ms["Reconcile"]
            role(d, "controller")
            setup = f"{recv}.SetupWithManager"
            reg = setup if (d, setup) in for_target else ""
            ctl.append(["reconciler", recv, d, m["File"], m["Line"], for_target.get((d, setup), ""), kv([("registered_in", reg)]), "exact"])
        for wm in WEBHOOK_METHODS:
            if wm in ms:
                role(d, "webhook")
                ctl.append(["webhook_handler", f"{recv}.{wm}", d, ms[wm]["File"], ms[wm]["Line"], "", "", "exact"])
    for c in chains:
        d = c["Dir"]
        calls = c["Calls"]
        is_webhook = c["Root"] in ("NewWebhookManagedBy", "WebhookManagedBy")
        target = next((x["Target"] for x in calls if x["Name"] == "For"), "")
        if is_webhook:
            role(d, "webhook")
            ctl.append(["webhook_registration", c["Func"], d, c["File"], c["Line"], target,
                        kv([(x["Name"][4:].lower(), x["Target"]) for x in calls if x["Name"] in ("WithDefaulter", "WithValidator")]), "exact"])
            continue
        role(d, "controller")
        named = next((x["Args"][0] for x in calls if x["Name"] == "Named" and x["Args"]), None)
        opts = next((x["Args"][0] for x in calls if x["Name"] == "WithOptions" and x["Args"]), None)
        end = next((f"{x['Name']}({', '.join(x['Args'])})" for x in calls if x["Name"] in ("Complete", "Build")), None)
        ctl.append(["registration", c["Func"], d, c["File"], c["Line"], target, kv([("named", named), ("options", opts), ("end", end)]), "exact"])
        for x in calls:
            if x["Name"] in WATCH_CALLS:
                ctl.append(["watch", c["Func"], d, c["File"], x["Line"], x["Target"],
                            kv([("verb", x["Name"]), ("args", " | ".join(x["Args"][1:]))]), "exact"])
            elif x["Name"] == "WithEventFilter":
                ctl.append(["predicate", c["Func"], d, c["File"], x["Line"], "", kv([("filter", ", ".join(x["Args"]))]), "exact"])
    for sc in facts.get("SetupCalls", []):
        ctl.append(["setup_call", sc["Func"], sc["Dir"], sc["File"], sc["Line"], sc["Text"], "", "exact"])
    for m in facts.get("Managers", []):
        fn, _, opts = m["Text"].partition(";")
        ctl.append(["manager", m["Func"], m["Dir"], m["File"], m["Line"], fn, opts, "exact"])

    rbac = []
    for m in facts.get("Markers", []):
        t = m["Text"]
        if t.startswith("kubebuilder:rbac:"):
            a = split_args(t[len("kubebuilder:rbac:"):])
            rbac.append([m["File"], m["Line"], a.get("groups", ""), a.get("resources", ""), a.get("verbs", ""),
                         a.get("resourceNames", ""), a.get("urls", ""), a.get("namespace", "")])
        elif t.startswith("kubebuilder:webhook:"):
            role(m["Dir"], "webhook")
            a = split_args(t[len("kubebuilder:webhook:"):])
            ctl.append(["webhook_marker", a.get("name", ""), m["Dir"], m["File"], m["Line"], a.get("path", ""),
                        t[len("kubebuilder:webhook:"):], "exact"])

    for path, line, doc in manifests:
        k, name = doc.get("kind"), s(get(doc, "metadata", "name"))
        if k == "ValidatingAdmissionPolicy":
            pk = get(doc, "spec", "paramKind")
            ctl.append(["admission_policy", name, "", path, line, "",
                        kv([("failurePolicy", get(doc, "spec", "failurePolicy")),
                            ("validations", str(len(get(doc, "spec", "validations") or []))),
                            ("auditAnnotations", str(len(get(doc, "spec", "auditAnnotations") or [])) if get(doc, "spec", "auditAnnotations") else None),
                            ("paramKind", f"{s(get(pk, 'apiVersion'))}/{s(get(pk, 'kind'))}" if isinstance(pk, dict) else None)]), "exact"])
        elif k == "ValidatingAdmissionPolicyBinding":
            ctl.append(["admission_policy_binding", name, "", path, line, s(get(doc, "spec", "policyName")),
                        kv([("validationActions", get(doc, "spec", "validationActions")),
                            ("paramRef", "yes" if get(doc, "spec", "paramRef") else None)]), "exact"])
        elif k in ("ValidatingWebhookConfiguration", "MutatingWebhookConfiguration"):
            for w in doc.get("webhooks") or []:
                if not isinstance(w, dict):
                    continue
                ctl.append(["webhook_config", s(w.get("name")), "", path, line, s(get(w, "clientConfig", "service", "path")),
                            kv([("config", f"{k}/{name}"), ("failurePolicy", w.get("failurePolicy")), ("sideEffects", w.get("sideEffects")),
                                ("timeoutSeconds", w.get("timeoutSeconds"))]), "exact"])

    fin = []
    for f in facts.get("Finalizers", []):
        resolved = f["Basis"] != "unresolved"
        fin.append([f["Value"] if resolved else f["Expr"], f["Call"], f["Func"], f["File"], f["Line"], f["Basis"]])
    for c in facts.get("Consts", []):
        fin.append([c["Text"], c["Func"], "", c["File"], c["Line"], "INFERENCE"])

    # inventory.csv
    gen = {}
    for f in facts.get("Files", []):
        if f.get("Generated"):
            gen[f["Dir"]] = gen.get(f["Dir"], 0) + 1
    inv = []
    for d, p in pkg_meta.items():
        r = set(roles.get(d, set()))
        if p["name"] == "main":
            r.add("entrypoint")
        if not p["files"] and p["tests"]:
            r.add("test")
        inv.append(["package", d, p["import_path"], ";".join(sorted(r)), len(p["files"]), gen.get(d, 0), p["tests"], ""])
    by_file = {}
    for path, _, doc in manifests:
        by_file.setdefault(path, set()).add((MANIFEST_KINDS[doc["kind"]], f"{doc['kind']}/{s(get(doc, 'metadata', 'name'))}"))
    for path, objs in by_file.items():
        inv.append(["manifest", path, "", ";".join(sorted({r for r, _ in objs})), "", "", "", ";".join(sorted(o for _, o in objs))])

    key = lambda r: [(0, x, "") if isinstance(x, int) else (1, 0, str(x)) for x in r]
    tables = {
        "inventory.csv": sorted(inv, key=key),
        "api_index.csv": sorted(api, key=key),
        "controller_index.csv": sorted(ctl, key=key),
        "rbac.csv": sorted(rbac, key=key),
        "finalizers.csv": sorted(fin, key=key),
    }
    return tables, sorted(set(unreviewed))


def render(name, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(COLUMNS[name])
    w.writerows(rows)
    return buf.getvalue()


def write_tables(out, tables, per_part):
    """Write each table as <name>.csv, or as <name>.partNN.csv chunks when it
    has more than per_part rows, and drop this script's own stale outputs."""
    written = []
    for name, rows in tables.items():
        stem = name[: -len(".csv")]
        part_re = re.compile(re.escape(stem) + r"\.part\d+\.csv")
        stale = {p.name for p in out.iterdir() if p.is_file() and (p.name == name or part_re.fullmatch(p.name))}
        if len(rows) <= per_part:
            files = {name: rows}
        else:
            chunks = [rows[i:i + per_part] for i in range(0, len(rows), per_part)]
            width = max(2, len(str(len(chunks))))
            files = {f"{stem}.part{n:0{width}d}.csv": c for n, c in enumerate(chunks, 1)}
        for fn, chunk in files.items():
            (out / fn).write_text(render(name, chunk), encoding="utf-8", newline="")
            written.append(fn)
        for fn in sorted(stale - set(files)):
            (out / fn).unlink()
    return written


def summary(root, tables, unreviewed, skipped):
    def count(table, col, val):
        return sum(1 for r in tables[table] if r[col] == val)

    inv = tables["inventory.csv"]
    pk = [r for r in inv if r[0] == "package"]
    rcount = lambda role: sum(1 for r in pk if role in r[3].split(";"))
    api = lambda rt: count("api_index.csv", 0, rt)
    ctl = lambda rt: count("controller_index.csv", 0, rt)
    watches = [r for r in tables["controller_index.csv"] if r[0] == "watch"]
    verbs = {}
    for r in watches:
        v = r[6].split(";")[0].split("=", 1)[1]
        verbs[v] = verbs.get(v, 0) + 1
    fin = tables["finalizers.csv"]
    calls = [r for r in fin if not r[1].startswith(("const ", "var "))]
    lines = [
        f"operator inventory: {root.as_posix()}",
        f"packages: {len(pk)} (api {rcount('api')}, controller {rcount('controller')}, webhook {rcount('webhook')}, "
        f"entrypoint {rcount('entrypoint')}, test-only {rcount('test')}); go files {sum(r[4] for r in pk)}, "
        f"generated {sum(r[5] for r in pk)}, test files {sum(r[6] for r in pk)}",
        f"api: group/versions {api('group_version')}, kinds {api('type')}, status {api('status')}, conditions {api('conditions')}, "
        f"cel rules {api('cel_rule')}, defaults {api('default')}, validation markers {api('validation')}, conversion {api('conversion')}",
        f"crd manifests: versions {api('crd_version')}, conversion {api('crd_conversion')}",
        f"controllers: reconcilers {ctl('reconciler')}, registrations {ctl('registration')}, watches {len(watches)}"
        + (" (" + ", ".join(f"{k} {v}" for k, v in sorted(verbs.items())) + ")" if verbs else "")
        + f", predicates {ctl('predicate')}, setup calls {ctl('setup_call')}, managers {ctl('manager')}",
        f"admission: webhook markers {ctl('webhook_marker')}, webhook handlers {ctl('webhook_handler')}, "
        f"webhook registrations {ctl('webhook_registration')}, webhook configs {ctl('webhook_config')}, "
        f"policies {ctl('admission_policy')}, policy bindings {ctl('admission_policy_binding')}",
        f"rbac markers: {len(tables['rbac.csv'])}",
        f"finalizers: {len({r[0] for r in calls if r[5] == 'exact'})} distinct exact values, "
        f"{len(calls)} call sites ({sum(1 for r in calls if r[5] == 'INFERENCE')} INFERENCE, "
        f"{sum(1 for r in calls if r[5] == 'unresolved')} unresolved), "
        f"{len(fin) - len(calls)} finalizer-named declarations (INFERENCE)",
        f"skipped: {len(skipped)}",
    ]
    lines += [f"- {p} ({why})" for p, why in sorted(skipped.items())]
    lines += [f"UNREVIEWED/INACCESSIBLE: {len(unreviewed)}"]
    lines += [f"- {p}: {why}" for p, why in unreviewed]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        epilog=__doc__.split("\n\n", 1)[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--root", default=".", help="operator checkout to inventory: a Go module root (default: .)")
    ap.add_argument("--out", metavar="DIR", help="write the CSV files to DIR (created if missing; an existing "
                    "DIR is reused and only these five outputs and their .partNN chunks are replaced); without it only the summary is printed")
    ap.add_argument("--exclude", metavar="GLOB", action="append", default=[],
                    help="skip paths matching GLOB, relative to --root (repeatable), e.g. 'hack/*' or 'charts'")
    ap.add_argument("--rows-per-part", type=int, default=ROWS_PER_PART, metavar="N",
                    help=f"split a CSV with more than N rows into .partNN.csv files (default {ROWS_PER_PART})")
    args = ap.parse_args(argv)
    if args.rows_per_part < 1:
        ap.error("--rows-per-part must be at least 1")

    root = Path(args.root).resolve()
    if not root.is_dir():
        ap.error(f"--root {args.root!r} is not a directory")
    go = shutil.which("go")
    if go is None:
        print("ERROR: `go` is not on PATH; install Go or inventory by hand (see audit.md PHASE 1).", file=sys.stderr)
        return 3
    try:
        skips = Skips(args.exclude)
        tables, unreviewed = build(root, go, skips)
    except Failure as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    sys.stdout.write(summary(root, tables, unreviewed, skips.skipped))
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        written = write_tables(out, tables, args.rows_per_part)
        sys.stdout.write("wrote: " + ", ".join((out / n).as_posix() for n in written) + "\n")
    return 1 if unreviewed else 0


if __name__ == "__main__":
    sys.exit(main())

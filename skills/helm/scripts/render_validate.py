#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Lint, render and validate every Helm chart against every values profile.

Discovers each chart (a directory holding Chart.yaml) under --root and, for
every values profile of that chart, runs `helm lint` and `helm template`, then
validates the rendered stream with kubeconform when it is on PATH. The point is
coverage: every chart x every profile, not a hand-picked sample.

Profiles per chart, in order:
  default            chart defaults (no -f)
  values-<x>         every values*.yaml / values*.yml beside Chart.yaml except
                     the literal values.yaml (Helm's implicit defaults)
  ci/<x>             every .yaml / .yml file in the chart's ci/ directory
                     (the chart-testing convention)
  extra/<x>          every --values file passed on the command line

A profile is named by its file stem. When two stems collide (values-prod.yaml
and values-prod.yml, or two --values files both called values.yaml), the
colliding profiles are named by full file name instead, and if that still
collides a short hash of the resolved path is appended (name~1a2b3c4d), so
every profile, and every --out file, is distinct.

The script never contacts a cluster (no install, upgrade or --dry-run=server)
and never modifies a chart. Works with Helm 3 and Helm 4 command lines.
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_NO_TOOL = 0, 1, 2, 3
# Helm's release-name rule (DNS-1123 label, at most 53 characters).
RELEASE_NAME = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
# Vendored, build and Go-ignored trees skipped by default (plus any directory
# name starting with ".", "_" or "-").
SKIP_DIRS = {"node_modules", "vendor", "target", "dist", "build", "__pycache__", "testdata"}
YAML_SUFFIXES = (".yaml", ".yml")
SEMVER = r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"
EXACT_VERSION = re.compile(rf"^v?(?P<v>{SEMVER})$")
ARCHIVE = re.compile(rf"^(?P<name>.+?)-(?P<version>{SEMVER})\.tgz$")

EPILOG = """\
output:
  A table on stdout, one row per chart and profile, sorted by chart then
  profile: CHART PROFILE LINT RENDER RESOURCES VALIDATE. Status values are
  ok, fail, skipped. Notes (including UNREVIEWED items), skipped and
  inaccessible directories, and failure details (command and helm/kubeconform
  output) follow the table. --json prints the same data as a JSON document:
  {"helm": ..., "kubeconform": ..., "skipped": [{"path", "reason"}],
  "inaccessible": [{"path", "reason"}],
  "charts": [{"chart", "path", "schema", "dependencies", "notes",
  "profiles": [{"profile", "values", "lint", "render", "resources", "kinds",
  "validate", "out", "errors"}]}]}.

  Discovery never descends into hidden directories (".*", e.g. .git and
  agent worktrees under .claude/), directory names starting with "_" or "-"
  (a "-" path could be parsed as a flag), node_modules, vendor, target, dist,
  build, __pycache__, testdata, directory symlinks, or any --exclude match.
  Every pruned directory is listed with its reason ("skipped:" lines;
  "skipped" in --json). A directory that cannot be read is listed as
  UNREVIEWED/INACCESSIBLE and makes the run exit 1. Every path handed to helm
  is absolute.

dependencies:
  Dependencies are read from Chart.yaml (or a v1 requirements.yaml) with a
  line parser. A dependency counts as present when charts/ holds
  <name>-<version>.tgz or an unpacked chart with that name; an exact SemVer
  version must match, a range is accepted for any version (INFERENCE). A
  flow-style list (dependencies: [...]) or an entry without a name is not
  parsed: the chart is noted UNREVIEWED for the dependency check and helm
  itself reports anything missing. file:// dependencies are copied with
  their relative layout for --dependency-build; one that resolves outside
  --root is reported UNREVIEWED and the build is skipped.

network:
  The script itself never uses the network. --dependency-build runs
  `helm dependency build` on a temporary copy of the chart (the chart is not
  modified) and is the only step the script asks helm to perform over the
  network. kubeconform downloads schemas from its default remote location
  unless --schema-location points at a local mirror; pass --no-validate (or
  a local --schema-location) for a fully offline run.

exit codes:
  0  every lint, render and validation passed (skipped validation is not a failure)
  1  at least one lint, render or validation failure, missing dependencies,
     an --out collision, or an inaccessible directory
  2  usage error (including: no Chart.yaml found under --root)
  3  helm is not on PATH
"""


# --------------------------------------------------------------------------
# Discovery (no external tools needed)
# --------------------------------------------------------------------------

def skip_reason(name, rel, excludes, is_link=False):
    """Why discovery should not descend into a directory, or None."""
    if name.startswith("-"):
        return "name starts with '-' (could be read as a flag)"
    if name.startswith("."):
        return "hidden directory"
    if name.startswith("_"):
        return "name starts with '_'"
    for pattern in excludes:
        if fnmatch.fnmatchcase(rel, pattern):
            return f"--exclude {pattern}"
    if name in SKIP_DIRS:
        return "vendored/build tree"
    if is_link:
        return "symlink"
    return None


def _has_unpacked_chart(path):
    try:
        return any((path / e / "Chart.yaml").is_file() for e in os.listdir(path))
    except OSError:
        return False


def find_charts(root, include_subcharts=False, skipped=None, excludes=(), inaccessible=None):
    """Return sorted chart directories under root.

    Directories are pruned (never descended into) when skip_reason() says so:
    hidden (".*", which covers .git and agent worktrees under .claude/), names
    starting with "_" or "-", node_modules/vendor/target/dist/build/
    __pycache__/testdata, directory symlinks, and any --exclude glob matched
    against the path relative to root. Vendored charts/*.tgz archives are
    files and never charts. Unpacked subcharts under a chart's charts/
    directory are included only when include_subcharts is true. Each pruned
    directory is appended to `skipped` as (relative path, reason); each
    directory that cannot be listed is appended to `inaccessible`.
    """
    root = Path(root)

    def onerror(err):
        if inaccessible is not None:
            where = Path(err.filename) if err.filename else root
            try:
                rel = where.relative_to(root).as_posix()
            except ValueError:
                rel = where.as_posix()
            inaccessible.append((rel, f"cannot read directory: {err.strerror or err}"))

    found = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror):
        here = Path(dirpath)
        keep = []
        for d in sorted(dirnames):
            rel = (here / d).relative_to(root).as_posix()
            reason = skip_reason(d, rel, excludes, (here / d).is_symlink())
            if reason is None and d == "charts" and "Chart.yaml" in filenames and not include_subcharts:
                if _has_unpacked_chart(here / d):
                    reason = "subcharts (use --include-subcharts)"
                else:
                    continue  # only vendored archives: nothing to report
            if reason is None:
                keep.append(d)
            elif skipped is not None:
                skipped.append((rel, reason))
        dirnames[:] = keep
        if "Chart.yaml" in filenames:
            found.append(here)
    if skipped is not None:
        skipped.sort()
    if inaccessible is not None:
        inaccessible.sort()
    return sorted(found, key=lambda p: p.as_posix())


def chart_label(chart, root):
    """Stable display name: the chart path relative to root (posix)."""
    rel = Path(chart).resolve().relative_to(Path(root).resolve()).as_posix()
    return Path(root).resolve().name if rel == "." else rel


def _short_hash(path):
    return hashlib.sha1(str(Path(path).resolve()).encode("utf-8")).hexdigest()[:8]


def _dedupe_names(entries):
    """entries: [(group, path)] -> [(profile_id, path)] with ids unique
    (case-insensitively, so --out files cannot collide on Windows/macOS)."""
    levels = [
        lambda g, p: g + p.stem,
        lambda g, p: g + p.name,
        lambda g, p: g + p.name + "~" + _short_hash(p),
    ]
    ids = [levels[0](g, p) for g, p in entries]
    for level in levels[1:]:
        counts = {}
        for i in ids:
            counts[i.casefold()] = counts.get(i.casefold(), 0) + 1
        clash = {k for k, n in counts.items() if n > 1}
        if not clash:
            break
        ids = [level(g, p) if i.casefold() in clash else i for i, (g, p) in zip(ids, entries)]
    return list(zip(ids, (p for _, p in entries)))


def discover_profiles(chart, extra_values=()):
    """Return [(profile_id, values_path_or_None)] for a chart; ids are unique."""
    chart = Path(chart)
    entries = []
    entries += sorted(
        ("", f) for f in chart.iterdir()
        if f.is_file() and f.name.startswith("values") and f.suffix in YAML_SUFFIXES
        and f.name != "values.yaml"  # Helm's implicit defaults; values.yml is a real profile
    )
    ci = chart / "ci"
    if ci.is_dir():
        entries += sorted(("ci/", f) for f in ci.iterdir() if f.is_file() and f.suffix in YAML_SUFFIXES)
    seen = set()
    for v in extra_values:
        key = str(Path(v).resolve())
        if key not in seen:
            seen.add(key)
            entries.append(("extra/", Path(v)))
    return [("default", None)] + _dedupe_names(entries)


def _strip(value):
    value = value.split(" #", 1)[0].strip()
    return value.strip("'\"")


def _top_level(text, key):
    """Value of a top-level `key:` line, or None."""
    for line in text.splitlines():
        if line.startswith(key + ":"):
            return _strip(line[len(key) + 1:])
    return None


def parse_dependencies(chart):
    """Return (deps, unreviewed) for a chart.

    deps: [{"name", "version", "repository", "alias"}] from Chart.yaml or a v1
    requirements.yaml, read with a block-style line parser (no PyYAML).
    unreviewed: None, or why the list could not be read exactly (flow-style
    YAML, an entry without a name, an unreadable file). Never guesses."""
    chart = Path(chart)
    deps, problems = [], []
    for fname in ("Chart.yaml", "requirements.yaml"):
        f = chart / fname
        if not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            problems.append(f"cannot read {fname}: {e.strerror or e}")
            continue
        in_deps, item_indent, key_indent, cur = False, None, None, None
        for raw in text.splitlines():
            line = raw.rstrip()
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            indent = len(line) - len(line.lstrip(" "))
            stripped = line[indent:]
            if indent == 0 and not stripped.startswith("-"):
                key, _, rest = stripped.partition(":")
                in_deps = key.strip() == "dependencies"
                item_indent = key_indent = cur = None
                rest = _strip(rest)
                if in_deps and rest not in ("", "[]", "null", "~"):
                    problems.append(f"{fname}: flow-style dependencies list is not parsed")
                continue
            if not in_deps:
                continue
            if stripped.startswith("-") and (item_indent is None or indent == item_indent):
                item_indent = indent
                body = stripped[1:].lstrip(" ")
                cur = {"name": None, "version": None, "repository": None, "alias": None}
                deps.append(cur)
                key_indent = indent + len(stripped) - len(body) if body else None
                if body.startswith("{"):
                    problems.append(f"{fname}: flow-style dependency entry is not parsed")
                    continue
                stripped = body
            elif cur is None or indent <= item_indent:
                continue
            else:
                if key_indent is None:
                    key_indent = indent
                if indent != key_indent:
                    continue  # nested under a key (import-values, tags, ...)
            m = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", stripped)
            if m and m.group(1) in cur:
                cur[m.group(1)] = _strip(m.group(2)) or None
    for d in deps:
        if not d["name"] and not any("flow-style" in p for p in problems):
            problems.append("dependency entry without a name")
    deps = [d for d in deps if d["name"]]
    return deps, ("; ".join(problems) or None)


def installed_charts(chart):
    """[(name, version)] of charts present in <chart>/charts: archives named
    <name>-<SemVer>.tgz and unpacked charts (name/version from Chart.yaml)."""
    charts_dir = Path(chart) / "charts"
    out = []
    if not charts_dir.is_dir():
        return out
    for p in sorted(charts_dir.iterdir()):
        if p.is_file():
            m = ARCHIVE.match(p.name)
            if m:
                out.append((m.group("name"), m.group("version")))
        elif (p / "Chart.yaml").is_file():
            try:
                text = (p / "Chart.yaml").read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            out.append((_top_level(text, "name") or p.name, _top_level(text, "version")))
    return out


def missing_dependencies(chart, deps=None):
    """Declared dependencies not present in charts/, matched exactly by name,
    and by version when the declared version is an exact SemVer."""
    if deps is None:
        deps, _ = parse_dependencies(chart)
    have = installed_charts(chart)
    missing = set()
    for d in deps:
        m = EXACT_VERSION.match(d["version"] or "")
        want = m.group("v") if m else None
        if not any(n == d["name"] and (want is None or v == want) for n, v in have):
            missing.add(d["name"] + (f"@{want}" if want else ""))
    return sorted(missing)


def local_dependency_dirs(chart, root):
    """Resolved directories of file:// dependencies, transitively.
    Returns (dirs, outside) where outside lists file:// targets not under root."""
    root = Path(root).resolve()
    todo, seen, outside = [Path(chart).resolve()], set(), []
    while todo:
        cur = todo.pop()
        deps, _ = parse_dependencies(cur)
        for d in deps:
            repo = d["repository"] or ""
            if not repo.startswith("file://"):
                continue
            target = (cur / repo[len("file://"):]).resolve()
            if target != root and root not in target.parents:
                outside.append(f"{d['name']} ({repo})")
            elif target not in seen:
                seen.add(target)
                todo.append(target)
    return sorted(seen), sorted(set(outside))


def summarize_manifests(stream):
    """Split a rendered stream on '---' and return the kinds of documents that
    carry a top-level kind. Only apiVersion/kind lines are read."""
    kinds = []
    for doc in re.split(r"(?m)^---[ \t]*(?:#.*)?$", stream):
        api = kind = None
        for line in doc.splitlines():
            if line.startswith("kind:"):
                kind = _strip(line[5:])
            elif line.startswith("apiVersion:"):
                api = _strip(line[11:])
        if kind:
            kinds.append(f"{api}/{kind}" if api else kind)
    return kinds


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

def run(cmd, stdin=None):
    env = dict(os.environ, NO_COLOR="1", HELM_NO_PLUGINS="1")
    p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, env=env)
    return p.returncode, p.stdout, p.stderr


def tool_version(cmd):
    try:
        rc, out, err = run(cmd)
    except OSError:
        return None
    text = (out or err).strip().splitlines()
    return text[0] if text else None


def validate(stream, kubeconform, args):
    cmd = [kubeconform, "-strict", "-summary", "-output", "json"]
    if args.kubernetes_version:
        cmd += ["-kubernetes-version", args.kubernetes_version]
    for loc in args.schema_location or ():
        cmd += ["-schema-location", loc]
    if args.ignore_missing_schemas:
        cmd.append("-ignore-missing-schemas")
    cmd.append("-")
    rc, out, err = run(cmd, stdin=stream)
    try:
        data = json.loads(out) if out.strip() else {}
    except ValueError:
        data = {}
    bad = [
        f"{r.get('kind', '?')}/{r.get('name', '?')}: {r.get('status')}: {r.get('msg', '')}"
        for r in data.get("resources", [])
        if r.get("status") in ("statusInvalid", "statusError")
    ]
    ok = rc == 0 and not bad
    detail = None if ok else "\n".join(bad) or (err or out).strip()
    return ok, " ".join(cmd), detail


def build_dependencies(chart, root, helm, workdir, notes):
    """Run `helm dependency build` on a temporary copy of the chart (plus its
    file:// dependencies, keeping their layout relative to root). Returns
    (target, error)."""
    chart = Path(chart).resolve()
    base = Path(root).resolve()
    locals_, outside = local_dependency_dirs(chart, base)
    if outside:
        return None, ("UNREVIEWED: file:// dependencies outside --root, build skipped: "
                      + ", ".join(outside))
    tmp = Path(tempfile.mkdtemp(prefix="chart-", dir=workdir)).resolve()
    for src in [chart] + locals_:
        shutil.copytree(src, tmp / src.relative_to(base), ignore=shutil.ignore_patterns(".git"),
                        symlinks=True, dirs_exist_ok=True)
    copy = tmp / chart.relative_to(base)
    cmd = [helm, "dependency", "build", str(copy)]
    rc, out, err = run(cmd)
    if rc != 0:
        return None, f"$ {' '.join(cmd)}\n{(err or out).strip()}"
    notes.append("dependencies built on a temporary copy (network)"
                 + (f"; local file:// charts copied: {len(locals_)}" if locals_ else ""))
    return copy, None


def process_chart(chart, root, helm, kubeconform, args, workdir, written):
    label = chart_label(chart, root)
    schema = (Path(chart) / "values.schema.json").is_file()
    deps, unreviewed = parse_dependencies(chart)
    result = {
        "chart": label,
        "path": Path(chart).as_posix(),
        "schema": schema,
        "dependencies": deps,
        "notes": [],
        "profiles": [],
    }
    if schema:
        result["notes"].append("values.schema.json present: helm lint and helm template enforce it")
    if unreviewed:
        result["notes"].append(
            f"UNREVIEWED: dependency check not performed ({unreviewed}); helm reports anything missing"
        )

    # Absolute paths for every chart argument: none can then start with "-".
    target = Path(chart).resolve()
    missing = missing_dependencies(chart, deps)
    dep_error = None
    if missing or (unreviewed and args.dependency_build):
        if args.dependency_build:
            built, dep_error = build_dependencies(chart, root, helm, workdir, result["notes"])
            if built:
                target = built
        else:
            dep_error = (
                "dependencies declared but missing from charts/: " + ", ".join(missing)
                + " (run with --dependency-build to build them on a temporary copy; networked)"
            )
        if dep_error:
            result["notes"].append(dep_error)

    for name, values in discover_profiles(chart, args.values or ()):
        row = {
            "profile": name,
            "values": values.as_posix() if values else None,
            "lint": "skipped",
            "render": "skipped",
            "resources": None,
            "kinds": [],
            "validate": "skipped",
            "out": None,
            "errors": [],
        }
        result["profiles"].append(row)
        if dep_error:
            row["lint"] = row["render"] = "fail"
            row["errors"].append(dep_error)
            continue
        vflag = ["-f", str(values.resolve())] if values else []

        cmd = [helm, "lint", str(target)] + vflag + (["--strict"] if args.strict else [])
        rc, out, err = run(cmd)
        row["lint"] = "ok" if rc == 0 else "fail"
        if rc != 0:
            row["errors"].append(f"$ {' '.join(cmd)}\n{(out + err).strip()}")

        cmd = [helm, "template", args.release, str(target)] + vflag
        if args.kubernetes_version:
            cmd += ["--kube-version", args.kubernetes_version]
        rc, stream, err = run(cmd)
        if rc != 0:
            row["render"] = "fail"
            row["errors"].append(f"$ {' '.join(cmd)}\n{err.strip()}")
            continue
        row["render"] = "ok"
        row["kinds"] = summarize_manifests(stream)
        row["resources"] = len(row["kinds"])

        if args.out:
            dest = Path(args.out) / label / (name + ".yaml")
            key = str(dest.resolve()).casefold()
            if key in written:
                row["errors"].append(
                    f"--out collision: {dest.as_posix()} was already written by "
                    f"{written[key]}; not overwritten"
                )
            else:
                written[key] = f"{label} [{name}]"
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(stream, encoding="utf-8")
                row["out"] = dest.as_posix()

        if kubeconform and not args.no_validate:
            ok, vcmd, detail = validate(stream, kubeconform, args)
            row["validate"] = "ok" if ok else "fail"
            if not ok:
                row["errors"].append(f"$ helm template ... | {vcmd}\n{detail}")
    return result


def failed(report):
    return bool(report["inaccessible"]) or any(
        "fail" in (p["lint"], p["render"], p["validate"]) or p["errors"]
        for c in report["charts"]
        for p in c["profiles"]
    )


def print_table(report, out):
    header = ("CHART", "PROFILE", "LINT", "RENDER", "RESOURCES", "VALIDATE")
    rows = [
        (c["chart"], p["profile"], p["lint"], p["render"],
         "-" if p["resources"] is None else str(p["resources"]), p["validate"])
        for c in report["charts"]
        for p in c["profiles"]
    ]
    widths = [max(len(r[i]) for r in rows + [header]) for i in range(len(header))]
    for r in [header] + rows:
        out.write("  ".join(v.ljust(w) for v, w in zip(r, widths)).rstrip() + "\n")
    out.write("\n")
    out.write(f"helm: {report['helm']}\n")
    out.write(f"kubeconform: {report['kubeconform'] or 'not run (validation skipped)'}\n")
    for s in report["skipped"]:
        out.write(f"skipped: {s['path']}: {s['reason']}\n")
    for s in report["inaccessible"]:
        out.write(f"UNREVIEWED/INACCESSIBLE: {s['path']}: {s['reason']}\n")
    for c in report["charts"]:
        for n in c["notes"]:
            out.write(f"note: {c['chart']}: {n}\n")
    for c in report["charts"]:
        for p in c["profiles"]:
            for e in p["errors"]:
                out.write(f"\n== FAIL {c['chart']} [{p['profile']}]\n{e}\n")


def build_parser():
    p = argparse.ArgumentParser(
        prog="render_validate.py",
        description=__doc__,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--root", default=".", help="checkout to scan for charts (default: .)")
    p.add_argument("--include-subcharts", action="store_true",
                   help="also treat unpacked subcharts under <chart>/charts/ as charts")
    p.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                   help="skip directories (and charts) whose path relative to --root matches "
                        "GLOB, e.g. 'legacy/*' (repeatable; fnmatch syntax, '*' also matches '/')")
    p.add_argument("--values", action="append", metavar="FILE",
                   help="extra values file applied as its own profile to every chart (repeatable)")
    p.add_argument("--release", default="release",
                   help="release name for helm template; must match Helm's rule "
                        "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$, at most 53 chars (default: release)")
    p.add_argument("--strict", action="store_true", help="pass --strict to helm lint (warnings fail)")
    p.add_argument("--dependency-build", action="store_true",
                   help="when declared dependencies are missing from charts/ (or cannot be "
                        "parsed), run `helm dependency build` on a temporary copy of the chart "
                        "and its file:// dependencies. NETWORKED: the only step that is")
    p.add_argument("--kubernetes-version", metavar="X.Y.Z",
                   help="passed to kubeconform -kubernetes-version and helm template --kube-version")
    p.add_argument("--schema-location", action="append", metavar="LOC",
                   help="passed to kubeconform -schema-location (repeatable); use a local path "
                        "to keep validation offline")
    p.add_argument("--ignore-missing-schemas", action="store_true",
                   help="pass -ignore-missing-schemas to kubeconform (e.g. for CRDs)")
    p.add_argument("--no-validate", action="store_true", help="skip kubeconform even if it is on PATH")
    p.add_argument("--out", metavar="DIR",
                   help="write each rendered stream to DIR/<chart>/<profile>.yaml (created if "
                        "missing; only those files are written, nothing is deleted)")
    p.add_argument("--json", action="store_true", help="print a JSON report instead of the table")
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(args.root)
    if not root.is_dir():
        parser.error(f"--root {args.root!r} is not a directory")
    if len(args.release) > 53 or not RELEASE_NAME.match(args.release):
        parser.error(f"--release {args.release!r} is not a valid Helm release name "
                     "(lowercase alphanumerics and '-', at most 53 characters)")
    for v in args.values or ():
        if not Path(v).is_file():
            parser.error(f"--values {v!r} is not a file")

    skipped, inaccessible = [], []
    charts = find_charts(root, args.include_subcharts, skipped, args.exclude, inaccessible)
    if not charts:
        for path, reason in skipped:
            print(f"skipped: {path}: {reason}", file=sys.stderr)
        for path, reason in inaccessible:
            print(f"UNREVIEWED/INACCESSIBLE: {path}: {reason}", file=sys.stderr)
        print(f"no charts (Chart.yaml) found under {root}", file=sys.stderr)
        return EXIT_FAIL if inaccessible else EXIT_USAGE

    helm = shutil.which("helm")
    if helm is None:
        print("helm is not on PATH; install Helm 3 or 4", file=sys.stderr)
        return EXIT_NO_TOOL
    kubeconform = None if args.no_validate else shutil.which("kubeconform")

    report = {
        "helm": tool_version([helm, "version", "--short"]),
        "kubeconform": tool_version([kubeconform, "-v"]) if kubeconform else None,
        "skipped": [{"path": path, "reason": reason} for path, reason in skipped],
        "inaccessible": [{"path": path, "reason": reason} for path, reason in inaccessible],
        "charts": [],
    }
    written = {}
    with tempfile.TemporaryDirectory(prefix="render-validate-") as work:
        for chart in charts:
            try:
                report["charts"].append(
                    process_chart(chart, root, helm, kubeconform, args, work, written))
            except OSError as e:
                report["inaccessible"].append(
                    {"path": chart_label(chart, root), "reason": f"cannot read chart: {e}"})

    if args.json:
        json.dump(report, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
    else:
        print_table(report, sys.stdout)
    return EXIT_FAIL if failed(report) else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())

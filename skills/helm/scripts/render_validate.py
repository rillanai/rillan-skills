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
  values-*.yaml      every values*.yaml / values*.yml beside Chart.yaml
                     (values.yaml itself is the default and is not repeated)
  ci/<file>          every .yaml / .yml file in the chart's ci/ directory
                     (the chart-testing convention)
  extra/<file>       every --values file passed on the command line

The script never contacts a cluster (no install, upgrade or --dry-run=server)
and never modifies a chart. Works with Helm 3 and Helm 4 command lines.
"""

import argparse
import fnmatch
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
# Vendored, build and Go-ignored trees skipped by default (plus any name
# starting with ".", "_" or "-").
SKIP_DIRS = {"node_modules", "vendor", "target", "dist", "build", "__pycache__", "testdata"}
YAML_SUFFIXES = (".yaml", ".yml")

EPILOG = """\
output:
  A table on stdout, one row per chart and profile, sorted by chart then
  profile: CHART PROFILE LINT RENDER RESOURCES VALIDATE. Status values are
  ok, fail, skipped. Failure details (command and helm/kubeconform output)
  follow the table. --json prints the same data as a JSON document instead:
  {"helm": ..., "kubeconform": ..., "skipped": [{"path", "reason"}],
  "charts": [{"chart", "path", "schema", "dependencies", "notes",
  "profiles": [{"profile", "values", "lint", "render", "resources", "kinds",
  "validate", "out", "errors"}]}]}.

  Discovery never descends into hidden directories (".*", e.g. .git and
  agent worktrees under .claude/), names starting with "_" or "-" (a "-"
  path could be parsed as a flag), node_modules, vendor, target, dist,
  build, __pycache__, testdata, or any --exclude match. Every pruned
  directory is listed with its reason ("skipped:" lines; "skipped" in
  --json). Every path handed to helm is absolute.

network:
  The script itself never uses the network. --dependency-build runs
  `helm dependency build` on a temporary copy of the chart (the chart is not
  modified) and is the only step the script asks helm to perform over the
  network. kubeconform downloads schemas from its default remote location
  unless --schema-location points at a local mirror; pass --no-validate (or
  a local --schema-location) for a fully offline run.

exit codes:
  0  every lint, render and validation passed (skipped validation is not a failure)
  1  at least one lint, render or validation failure, or missing dependencies
  2  usage error (including: no Chart.yaml found under --root)
  3  helm is not on PATH
"""


# --------------------------------------------------------------------------
# Discovery (no external tools needed)
# --------------------------------------------------------------------------

def skip_reason(name, rel, excludes):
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
    return None


def find_charts(root, include_subcharts=False, skipped=None, excludes=()):
    """Return sorted chart directories under root.

    Directories are pruned (never descended into) when skip_reason() says so:
    hidden (".*", which covers .git and agent worktrees under .claude/), names
    starting with "_" or "-", node_modules/vendor/target/dist/build/
    __pycache__/testdata, and any --exclude glob matched against the path
    relative to root. Vendored charts/*.tgz archives are files and never charts.
    Unpacked subcharts under a chart's charts/ directory are included only
    when include_subcharts is true. Each pruned directory is appended to
    `skipped` as (relative path, reason).
    """
    root = Path(root)
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        keep = []
        for d in sorted(dirnames):
            rel = (here / d).relative_to(root).as_posix()
            reason = skip_reason(d, rel, excludes)
            if reason is None and d == "charts" and "Chart.yaml" in filenames and not include_subcharts:
                if any((here / d / e / "Chart.yaml").is_file() for e in os.listdir(here / d)):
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
    return sorted(found, key=lambda p: p.as_posix())


def chart_label(chart, root):
    """Stable display name: the chart path relative to root (posix)."""
    rel = Path(chart).resolve().relative_to(Path(root).resolve()).as_posix()
    return Path(root).resolve().name if rel == "." else rel


def discover_profiles(chart, extra_values=()):
    """Return [(profile_name, values_path_or_None)] for a chart."""
    chart = Path(chart)
    profiles = [("default", None)]
    beside = []
    for f in chart.iterdir():
        if not f.is_file() or not f.name.startswith("values") or f.suffix not in YAML_SUFFIXES:
            continue
        if f.stem == "values":
            continue  # the chart's own defaults
        beside.append((f.stem, f))
    profiles += sorted(beside)
    ci = chart / "ci"
    if ci.is_dir():
        profiles += sorted(
            ("ci/" + f.stem, f) for f in ci.iterdir() if f.is_file() and f.suffix in YAML_SUFFIXES
        )
    for v in extra_values:
        v = Path(v)
        profiles.append(("extra/" + v.stem, v))
    return profiles


def _strip(value):
    value = value.split(" #", 1)[0].strip()
    return value.strip("'\"")


def declared_dependencies(chart):
    """Names (alias-free) of dependencies declared in Chart.yaml or, for
    apiVersion v1 charts, requirements.yaml. Minimal line parser, no PyYAML."""
    chart = Path(chart)
    names = []
    for fname in ("Chart.yaml", "requirements.yaml"):
        f = chart / fname
        if not f.is_file():
            continue
        in_deps = False
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if not line[0].isspace() and not line.startswith("-"):
                in_deps = line.split(":", 1)[0].strip() == "dependencies"
                continue
            if in_deps:
                m = re.match(r"^\s*-?\s*name:\s*(.+)$", line)
                if m:
                    names.append(_strip(m.group(1)))
    return names


def missing_dependencies(chart):
    """Declared dependencies with neither charts/<name>-<version>.tgz nor an
    unpacked charts/<name>/ chart."""
    charts_dir = Path(chart) / "charts"
    dirs, archives = set(), []
    if charts_dir.is_dir():
        for p in charts_dir.iterdir():
            if p.is_dir() and (p / "Chart.yaml").is_file():
                dirs.add(p.name)
            elif p.is_file() and p.name.endswith(".tgz"):
                archives.append(p.name)
    return sorted({
        name for name in declared_dependencies(chart)
        if name not in dirs and not any(a.startswith(name + "-") for a in archives)
    })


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


def process_chart(chart, root, helm, kubeconform, args, workdir):
    label = chart_label(chart, root)
    schema = (Path(chart) / "values.schema.json").is_file()
    result = {
        "chart": label,
        "path": Path(chart).as_posix(),
        "schema": schema,
        "dependencies": declared_dependencies(chart),
        "notes": [],
        "profiles": [],
    }
    if schema:
        result["notes"].append("values.schema.json present: helm lint and helm template enforce it")

    # Absolute paths for every chart argument: none can then start with "-".
    target = Path(chart).resolve()
    missing = missing_dependencies(chart)
    dep_error = None
    if missing:
        if args.dependency_build:
            copy = Path(workdir).resolve() / re.sub(r"[^A-Za-z0-9_.-]", "_", label)
            shutil.copytree(chart, copy, ignore=shutil.ignore_patterns(".git"))
            cmd = [helm, "dependency", "build", str(copy)]
            rc, out, err = run(cmd)
            if rc == 0:
                target = copy
                result["notes"].append(
                    "dependencies built on a temporary copy (network): " + ", ".join(missing)
                )
            else:
                dep_error = f"$ {' '.join(cmd)}\n{(err or out).strip()}"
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
    return any(
        "fail" in (p["lint"], p["render"], p["validate"])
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
                   help="when declared dependencies are missing from charts/, run `helm dependency "
                        "build` on a temporary copy of the chart. NETWORKED: the only step that is")
    p.add_argument("--kubernetes-version", metavar="X.Y.Z",
                   help="passed to kubeconform -kubernetes-version and helm template --kube-version")
    p.add_argument("--schema-location", action="append", metavar="LOC",
                   help="passed to kubeconform -schema-location (repeatable); use a local path "
                        "to keep validation offline")
    p.add_argument("--ignore-missing-schemas", action="store_true",
                   help="pass -ignore-missing-schemas to kubeconform (e.g. for CRDs)")
    p.add_argument("--no-validate", action="store_true", help="skip kubeconform even if it is on PATH")
    p.add_argument("--out", metavar="DIR", help="write each rendered stream to DIR/<chart>/<profile>.yaml")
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

    skipped = []
    charts = find_charts(root, args.include_subcharts, skipped, args.exclude)
    if not charts:
        for path, reason in skipped:
            print(f"skipped: {path}: {reason}", file=sys.stderr)
        print(f"no charts (Chart.yaml) found under {root}", file=sys.stderr)
        return EXIT_USAGE

    helm = shutil.which("helm")
    if helm is None:
        print("helm is not on PATH; install Helm 3 or 4", file=sys.stderr)
        return EXIT_NO_TOOL
    kubeconform = None if args.no_validate else shutil.which("kubeconform")

    report = {
        "helm": tool_version([helm, "version", "--short"]),
        "kubeconform": tool_version([kubeconform, "-v"]) if kubeconform else None,
        "skipped": [{"path": path, "reason": reason} for path, reason in skipped],
        "charts": [],
    }
    with tempfile.TemporaryDirectory(prefix="render-validate-") as work:
        for chart in charts:
            report["charts"].append(process_chart(chart, root, helm, kubeconform, args, work))

    if args.json:
        json.dump(report, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
    else:
        print_table(report, sys.stdout)
    return EXIT_FAIL if failed(report) else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())

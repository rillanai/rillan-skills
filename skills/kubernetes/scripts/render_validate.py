#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Render and validate every Kustomize target under a checkout.

Finds every directory holding a kustomization file, classifies it as a base,
overlay or component, renders it with `kustomize build` (or `kubectl
kustomize`), validates each rendered stream with `kubeconform` when it is on
PATH, and flags removed or deprecated apiVersions from a built-in table.

It never contacts a cluster: no `kubectl apply`, no `--dry-run=server`. The
external tools it drives can still use the network: kubeconform downloads
schemas unless --schema-location points at a local copy, and kustomize fetches
remote resources, which is why targets with remote references are skipped
unless --allow-remote is given.

Run `render_validate.py --help` for options, output and exit codes.
"""

import argparse
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

KUSTOMIZATION_FILES = ("kustomization.yaml", "kustomization.yml", "Kustomization")

# Directory names never searched, besides hidden (".") and Go-ignored ("_")
# names: vendored and build trees, Go testdata, and the default chart cache of
# kustomize's helmCharts generator.
SKIP_DIRS = {"node_modules", "vendor", "target", "dist", "build", "__pycache__", "testdata", "venv", "charts"}

# Removed and deprecated apiVersions, as data only. Each row is
# (apiVersion, kind, removed in Kubernetes version, replacement). Source: the
# upstream deprecated API migration guide,
# https://kubernetes.io/docs/reference/using-api/deprecation-guide/ . This is a
# deliberately small table of commonly hit APIs, not a complete list; extend it
# here rather than in code.
REMOVED_APIS = (
    ("extensions/v1beta1", "DaemonSet", "1.16", "apps/v1"),
    ("extensions/v1beta1", "Deployment", "1.16", "apps/v1"),
    ("extensions/v1beta1", "NetworkPolicy", "1.16", "networking.k8s.io/v1"),
    ("extensions/v1beta1", "PodSecurityPolicy", "1.16", "policy/v1beta1 (itself removed in 1.25)"),
    ("extensions/v1beta1", "ReplicaSet", "1.16", "apps/v1"),
    ("apps/v1beta1", "Deployment", "1.16", "apps/v1"),
    ("apps/v1beta1", "StatefulSet", "1.16", "apps/v1"),
    ("apps/v1beta2", "DaemonSet", "1.16", "apps/v1"),
    ("apps/v1beta2", "Deployment", "1.16", "apps/v1"),
    ("apps/v1beta2", "ReplicaSet", "1.16", "apps/v1"),
    ("apps/v1beta2", "StatefulSet", "1.16", "apps/v1"),
    ("extensions/v1beta1", "Ingress", "1.22", "networking.k8s.io/v1"),
    ("networking.k8s.io/v1beta1", "Ingress", "1.22", "networking.k8s.io/v1"),
    ("networking.k8s.io/v1beta1", "IngressClass", "1.22", "networking.k8s.io/v1"),
    ("admissionregistration.k8s.io/v1beta1", "MutatingWebhookConfiguration", "1.22", "admissionregistration.k8s.io/v1"),
    ("admissionregistration.k8s.io/v1beta1", "ValidatingWebhookConfiguration", "1.22", "admissionregistration.k8s.io/v1"),
    ("apiextensions.k8s.io/v1beta1", "CustomResourceDefinition", "1.22", "apiextensions.k8s.io/v1"),
    ("apiregistration.k8s.io/v1beta1", "APIService", "1.22", "apiregistration.k8s.io/v1"),
    ("certificates.k8s.io/v1beta1", "CertificateSigningRequest", "1.22", "certificates.k8s.io/v1"),
    ("coordination.k8s.io/v1beta1", "Lease", "1.22", "coordination.k8s.io/v1"),
    ("rbac.authorization.k8s.io/v1beta1", "ClusterRole", "1.22", "rbac.authorization.k8s.io/v1"),
    ("rbac.authorization.k8s.io/v1beta1", "ClusterRoleBinding", "1.22", "rbac.authorization.k8s.io/v1"),
    ("rbac.authorization.k8s.io/v1beta1", "Role", "1.22", "rbac.authorization.k8s.io/v1"),
    ("rbac.authorization.k8s.io/v1beta1", "RoleBinding", "1.22", "rbac.authorization.k8s.io/v1"),
    ("scheduling.k8s.io/v1beta1", "PriorityClass", "1.22", "scheduling.k8s.io/v1"),
    ("storage.k8s.io/v1beta1", "CSIDriver", "1.22", "storage.k8s.io/v1"),
    ("storage.k8s.io/v1beta1", "CSINode", "1.22", "storage.k8s.io/v1"),
    ("storage.k8s.io/v1beta1", "StorageClass", "1.22", "storage.k8s.io/v1"),
    ("storage.k8s.io/v1beta1", "VolumeAttachment", "1.22", "storage.k8s.io/v1"),
    ("batch/v1beta1", "CronJob", "1.25", "batch/v1"),
    ("discovery.k8s.io/v1beta1", "EndpointSlice", "1.25", "discovery.k8s.io/v1"),
    ("events.k8s.io/v1beta1", "Event", "1.25", "events.k8s.io/v1"),
    ("autoscaling/v2beta1", "HorizontalPodAutoscaler", "1.25", "autoscaling/v2"),
    ("policy/v1beta1", "PodDisruptionBudget", "1.25", "policy/v1"),
    ("policy/v1beta1", "PodSecurityPolicy", "1.25", "none (Pod Security Admission)"),
    ("node.k8s.io/v1beta1", "RuntimeClass", "1.25", "node.k8s.io/v1"),
    ("autoscaling/v2beta2", "HorizontalPodAutoscaler", "1.26", "autoscaling/v2"),
    ("flowcontrol.apiserver.k8s.io/v1beta1", "FlowSchema", "1.26", "flowcontrol.apiserver.k8s.io/v1"),
    ("flowcontrol.apiserver.k8s.io/v1beta1", "PriorityLevelConfiguration", "1.26", "flowcontrol.apiserver.k8s.io/v1"),
    ("storage.k8s.io/v1beta1", "CSIStorageCapacity", "1.27", "storage.k8s.io/v1"),
    ("flowcontrol.apiserver.k8s.io/v1beta2", "FlowSchema", "1.29", "flowcontrol.apiserver.k8s.io/v1"),
    ("flowcontrol.apiserver.k8s.io/v1beta2", "PriorityLevelConfiguration", "1.29", "flowcontrol.apiserver.k8s.io/v1"),
    ("flowcontrol.apiserver.k8s.io/v1beta3", "FlowSchema", "1.32", "flowcontrol.apiserver.k8s.io/v1"),
    ("flowcontrol.apiserver.k8s.io/v1beta3", "PriorityLevelConfiguration", "1.32", "flowcontrol.apiserver.k8s.io/v1"),
)

NEXT_STEP = (
    "Next step (not run by this script): server-side validation with "
    "`kubectl apply --dry-run=server -f <rendered.yaml>` contacts a cluster; "
    "run it only with the user's consent and an agreed context."
)

REF_KEYS = ("resources", "components", "bases")
_TOP_KEY = re.compile(r"^([A-Za-z_][\w-]*)\s*:(.*)$")
_LIST_ITEM = re.compile(r"^\s*-\s+(.*)$")
_DOC_SEP = re.compile(r"^---(\s.*)?$")


class Target:
    """One directory holding a kustomization file."""

    def __init__(self, path, file):
        self.path = path  # posix path relative to --root, "." for the root
        self.file = file  # kustomization file name
        self.kind = "base"
        self.kind_basis = "parsed"  # or "INFERENCE"
        self.refs = []  # local kustomization directories referenced (posix, relative to --root when inside it)
        self.remote_refs = []
        self.transitively_remote = False
        self.render = {"status": "pending", "error": ""}
        self.resources = []
        self.validation = {"status": "skipped", "tool": None, "detail": ""}
        self.deprecated = []

    def to_dict(self):
        return {
            "path": self.path,
            "file": self.file,
            "kind": self.kind,
            "kind_basis": self.kind_basis,
            "references": self.refs,
            "remote_references": self.remote_refs,
            "render": self.render,
            "resource_count": len(self.resources),
            "resources": self.resources,
            "validation": self.validation,
            "deprecated_apis": self.deprecated,
        }


def _unquote(value):
    value = value.strip()
    if " #" in value:
        value = value.split(" #", 1)[0].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def parse_kustomization(text):
    """Return ({key: [entries]} for resources/components/bases, kind, flow_style).

    Line-based, not a YAML parser: block lists and single-line flow lists are
    read; anything else is missed (callers label the result INFERENCE when flow
    style was seen)."""
    refs = {k: [] for k in REF_KEYS}
    kind = "Kustomization"
    flow = False
    current = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        top = _TOP_KEY.match(line)
        if top and not line[0].isspace():
            key, rest = top.group(1), top.group(2).strip()
            current = key if key in REF_KEYS else None
            if key == "kind":
                kind = _unquote(rest)
            if current and rest.startswith("["):
                flow = True
                inner = rest.strip("[]")
                refs[current].extend(_unquote(v) for v in inner.split(",") if v.strip())
                current = None
            continue
        item = _LIST_ITEM.match(line)
        if current and item:
            refs[current].append(_unquote(item.group(1)))
        elif current and not line[0].isspace():
            current = None
    return refs, kind, flow


def is_remote(entry):
    return "://" in entry or entry.startswith(("github.com/", "gitlab.com/", "bitbucket.org/", "git@", "git::")) or "?ref=" in entry


def kustomization_file(directory):
    """Name of the kustomization file in directory, or None."""
    try:
        names = set(os.listdir(directory))
    except OSError:
        return None
    for name in KUSTOMIZATION_FILES:
        if name in names:
            return name
    return None


def _rel(root, path):
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        return os.path.relpath(path.resolve(), root.resolve()).replace(os.sep, "/")
    return rel.as_posix() or "."


def skip_reason(name, rel, exclude):
    """Why a directory (base name, posix path relative to root) is not searched, or None."""
    if name.startswith("."):
        return "hidden directory"
    if name.startswith("-"):
        return "name starts with '-'"
    if name.startswith("_"):
        return "name starts with '_'"
    if name in SKIP_DIRS:
        return "default skip"
    for pattern in exclude:
        if fnmatch.fnmatchcase(rel, pattern):
            return f"--exclude {pattern}"
    return None


def discover(root, exclude=(), skipped=None, skip_paths=()):
    """Every kustomization directory under root, classified, sorted by path.

    `exclude` holds fnmatch globs matched against posix paths relative to root
    (`*` also matches `/`). `skip_paths` are absolute directories to skip (the
    --out directory). Skipped directories are not descended into, so a name
    starting with "-" can never reach a tool as a flag; each is appended to
    `skipped` as (relative path, reason) when a list is given."""
    root = Path(root).resolve()
    skip_abs = {Path(e).resolve() for e in skip_paths}
    targets = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        keep = []
        for d in sorted(dirnames):
            rel = _rel(root, here / d)
            reason = skip_reason(d, rel, exclude)
            if reason is None and (here / d).resolve() in skip_abs:
                reason = "--out directory"
            if reason:
                if skipped is not None:
                    skipped.append((rel, reason))
                continue
            keep.append(d)
        dirnames[:] = sorted(keep)
        name = next((n for n in KUSTOMIZATION_FILES if n in filenames), None)
        if name:
            targets.append(Target(_rel(root, here), name))
    by_path = {t.path: t for t in targets}
    for t in targets:
        text = (root / t.path / t.file).read_text(encoding="utf-8", errors="replace")
        refs, kind, flow = parse_kustomization(text)
        for key in REF_KEYS:
            for entry in refs[key]:
                if is_remote(entry):
                    t.remote_refs.append(entry)
                    continue
                ref_dir = root / t.path / entry
                if ref_dir.is_dir() and kustomization_file(ref_dir):
                    t.refs.append(_rel(root, ref_dir))
        t.refs = sorted(set(t.refs))
        t.remote_refs = sorted(set(t.remote_refs))
        if kind == "Component":
            t.kind = "component"
        elif t.refs or t.remote_refs:
            t.kind = "overlay"
        if flow or t.remote_refs:
            t.kind_basis = "INFERENCE"
    # A target is remote if it, or anything it references locally, is.
    def remote(t, seen):
        if t.remote_refs:
            return True
        seen.add(t.path)
        return any(remote(by_path[r], seen) for r in t.refs if r in by_path and r not in seen)

    for t in targets:
        t.transitively_remote = remote(t, set())
    return sorted(targets, key=lambda t: t.path)


def split_documents(stream):
    """Split a YAML stream on `---` lines; return non-empty document texts."""
    docs, cur = [], []
    for line in stream.splitlines():
        if _DOC_SEP.match(line):
            docs.append("\n".join(cur))
            cur = []
        else:
            cur.append(line)
    docs.append("\n".join(cur))
    return [d for d in docs if any(l.strip() and not l.lstrip().startswith("#") for l in d.splitlines())]


def resource_header(doc):
    """(apiVersion, kind, metadata.name) read from top-level lines of one document.

    Reads only unindented `apiVersion:`/`kind:` lines and the first `name:` one
    level under `metadata:` (INFERENCE: not a YAML parser)."""
    api = kind = name = ""
    in_meta = False
    meta_indent = None
    for line in doc.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            in_meta = False
            m = _TOP_KEY.match(line)
            if not m:
                continue
            key, rest = m.group(1), m.group(2)
            if key == "apiVersion":
                api = _unquote(rest)
            elif key == "kind":
                kind = _unquote(rest)
            elif key == "metadata":
                in_meta, meta_indent = True, None
            continue
        if in_meta and not name:
            indent = len(line) - len(line.lstrip())
            if meta_indent is None:
                meta_indent = indent
            if indent == meta_indent:
                m = _TOP_KEY.match(line.strip())
                if m and m.group(1) == "name":
                    name = _unquote(m.group(2))
    return api, kind, name


def parse_resources(stream):
    out = []
    for doc in split_documents(stream):
        api, kind, name = resource_header(doc)
        if api or kind:
            out.append({"apiVersion": api, "kind": kind, "name": name})
    return out


def _version_tuple(v):
    m = re.match(r"^v?(\d+)\.(\d+)", v or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def check_deprecated(resources, kubernetes_version=None):
    """Match resources against REMOVED_APIS.

    Without a target version every match is `removed` (all table rows are gone
    from currently supported releases). With one, rows removed at or before it
    are `removed`; later ones are `deprecated`."""
    table = {(a, k): (r, rep) for a, k, r, rep in REMOVED_APIS}
    target = _version_tuple(kubernetes_version) if kubernetes_version else None
    hits = []
    for res in resources:
        row = table.get((res["apiVersion"], res["kind"]))
        if not row:
            continue
        removed_in, replacement = row
        status = "removed"
        if target is not None and _version_tuple(removed_in) > target:
            status = "deprecated"
        hits.append(dict(res, removed_in=removed_in, replacement=replacement, status=status))
    return sorted(hits, key=lambda h: (h["kind"], h["name"], h["apiVersion"]))


def sanitize(path):
    """File name for a target's rendered stream: overlays/prod -> overlays__prod.yaml."""
    if path in (".", ""):
        return "root.yaml"
    parts = [re.sub(r"[^A-Za-z0-9._-]", "-", p) for p in path.split("/") if p not in ("", ".")]
    parts = ["up" if p == ".." else p for p in parts]
    return "__".join(parts) + ".yaml"


def find_renderer(choice):
    if choice in ("auto", "kustomize"):
        exe = shutil.which("kustomize")
        if exe:
            return "kustomize", [exe, "build"]
    if choice in ("auto", "kubectl"):
        exe = shutil.which("kubectl")
        if exe:
            return "kubectl kustomize", [exe, "kustomize"]
    return None, None


def render(cmd, directory, timeout):
    try:
        res = subprocess.run(cmd + [str(directory)], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "", f"timed out after {timeout}s"
    if res.returncode != 0:
        return False, "", (res.stderr or res.stdout).strip()
    return True, res.stdout, ""


def validate(exe, stream, args):
    cmd = [exe, "-strict", "-summary", "-output", "json"]
    if args.kubernetes_version:
        cmd += ["-kubernetes-version", args.kubernetes_version]
    for loc in args.schema_location or ():
        cmd += ["-schema-location", loc]
    if args.ignore_missing_schemas:
        cmd.append("-ignore-missing-schemas")
    try:
        res = subprocess.run(cmd, input=stream, capture_output=True, text=True, timeout=args.timeout)
    except subprocess.TimeoutExpired:
        return {"status": "fail", "tool": "kubeconform", "detail": f"timed out after {args.timeout}s"}
    out = {"status": "pass" if res.returncode == 0 else "fail", "tool": "kubeconform", "detail": ""}
    try:
        data = json.loads(res.stdout)
    except ValueError:
        out["detail"] = (res.stderr or res.stdout).strip()
        return out
    summary = data.get("summary") or {}
    out["summary"] = {k: summary.get(k, 0) for k in ("valid", "invalid", "errors", "skipped")}
    problems = [
        f"{r.get('kind', '?')}/{r.get('name', '?')}: {r.get('msg', '')}".strip()
        for r in data.get("resources") or []
        if r.get("status") in ("statusInvalid", "statusError")
    ]
    out["errors"] = sorted(problems)
    if out["summary"]["invalid"] or out["summary"]["errors"]:
        out["status"] = "fail"
    if res.returncode != 0 and not problems:
        out["detail"] = res.stderr.strip()
    return out


def run_all(root, targets, args):
    name, cmd = find_renderer(args.renderer)
    if not cmd:
        return None
    kubeconform = None if args.skip_validation else shutil.which("kubeconform")
    root = Path(root).resolve()
    out_dir = Path(args.out).resolve() if args.out else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    for t in targets:
        if t.transitively_remote and not args.allow_remote:
            t.render = {"status": "skipped-remote", "error": "references remote resources; pass --allow-remote to fetch them"}
            t.validation = {"status": "n/a", "tool": None, "detail": "not rendered"}
            continue
        # Absolute resolved path: never starts with "-", so never read as a flag.
        ok, stream, err = render(cmd, (root / t.path).resolve(), args.timeout)
        if not ok:
            t.render = {"status": "fail", "error": err}
            t.validation = {"status": "n/a", "tool": None, "detail": "not rendered"}
            continue
        t.render = {"status": "ok", "error": ""}
        t.resources = parse_resources(stream)
        t.deprecated = check_deprecated(t.resources, args.kubernetes_version)
        if out_dir:
            (out_dir / sanitize(t.path)).write_text(stream, encoding="utf-8")
        if kubeconform:
            t.validation = validate(kubeconform, stream, args)
        else:
            reason = "--skip-validation" if args.skip_validation else "kubeconform not on PATH"
            t.validation = {"status": "skipped", "tool": None, "detail": reason}
    return name, ("kubeconform" if kubeconform else None)


def _table(rows):
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip() for r in rows)


def report_text(targets, skipped, renderer, validator, args, listing):
    lines = []
    if listing:
        rows = [("TARGET", "KIND", "BASIS", "REFERENCES")]
        for t in targets:
            rows.append((t.path, t.kind, t.kind_basis, ", ".join(t.refs + t.remote_refs) or "-"))
        lines.append(_table(rows))
    else:
        rows = [("TARGET", "KIND", "RENDER", "RESOURCES", "VALIDATION", "DEPRECATED")]
        for t in targets:
            rows.append((t.path, t.kind, t.render["status"], len(t.resources) if t.render["status"] == "ok" else "-",
                         t.validation["status"], len(t.deprecated)))
        lines.append(_table(rows))
        lines.append("")
        none = "none (--skip-validation)" if args.skip_validation else "none (kubeconform not on PATH, schema validation skipped)"
        lines.append(f"renderer: {renderer}; validator: {validator or none}")
        for t in targets:
            if t.render["status"] not in ("ok",):
                lines.append(f"[{t.render['status']}] {t.path}: {t.render['error'].splitlines()[0] if t.render['error'] else ''}")
            for e in t.validation.get("errors", []):
                lines.append(f"[invalid] {t.path}: {e}")
            if t.validation["status"] == "fail" and t.validation.get("detail"):
                lines.append(f"[invalid] {t.path}: {t.validation['detail'].splitlines()[0]}")
            for d in t.deprecated:
                lines.append(f"[{d['status']}] {t.path}: {d['apiVersion']} {d['kind']}/{d['name']} "
                             f"removed in {d['removed_in']}, use {d['replacement']}")
    for path, reason in skipped:
        lines.append(f"[skipped] {path}: {reason}; not searched")
    if any(t.kind_basis == "INFERENCE" for t in targets):
        lines.append("INFERENCE: base/overlay kind for targets marked INFERENCE comes from flow-style lists or remote references.")
    if not listing:
        lines.append("Resource counts and apiVersion checks read top-level YAML lines only (INFERENCE, not a YAML parser).")
        lines.append(NEXT_STEP)
    return "\n".join(lines)


def exit_code(targets):
    for t in targets:
        if t.render["status"] == "fail" or t.validation["status"] == "fail":
            return 1
        if any(d["status"] == "removed" for d in t.deprecated):
            return 1
    return 0


def build_parser():
    p = argparse.ArgumentParser(
        prog="render_validate.py",
        description=(
            "Render every Kustomize target under --root and validate each rendered stream. "
            "Never contacts a cluster (no kubectl apply, no --dry-run=server)."
        ),
        epilog=(
            "Output: a table on stdout with one row per target (TARGET, KIND base/overlay/component, RENDER "
            "ok/fail/skipped-remote, RESOURCES, VALIDATION pass/fail/skipped/n/a, DEPRECATED count), then one line per "
            "failure, invalid resource and removed/deprecated API, and the server-side dry-run next step. "
            "--json prints the same data as one JSON object instead. "
            "Exit codes: 0 all targets rendered, validated (or validation skipped) and use no removed API; "
            "1 a render or validation failure or a removed API; 2 usage error; 3 neither kustomize nor kubectl on PATH. "
            "Tools: kustomize (or kubectl kustomize) is required; kubeconform is optional and validation is reported "
            "as skipped without it. kubeconform downloads schemas unless --schema-location points at a local copy; "
            "--skip-validation avoids it entirely. "
            "Not searched (each listed as [skipped] in the summary): hidden directories and names starting with "
            "'.', '_' or '-', node_modules, vendor, target, dist, build, __pycache__, testdata, venv, charts, the "
            "--out directory, and --exclude matches. Every path handed to a tool is absolute."
        ),
    )
    p.add_argument("--root", default=".", help="checkout to search (default: .)")
    p.add_argument("--out", metavar="DIR", help="write each rendered stream to DIR/<sanitized-path>.yaml (created if missing)")
    p.add_argument("--json", action="store_true", help="print one JSON object instead of the table")
    p.add_argument("--list", action="store_true", help="only discover and classify targets; renders nothing and needs no tools")
    p.add_argument("--renderer", choices=("auto", "kustomize", "kubectl"), default="auto",
                   help="renderer to use (default auto: kustomize, else kubectl kustomize)")
    p.add_argument("--kubernetes-version", metavar="X.Y.Z",
                   help="passed to kubeconform -kubernetes-version; also splits the API table into removed (at or before it) "
                        "and deprecated (later). Without it every table match counts as removed")
    p.add_argument("--schema-location", action="append", metavar="LOC",
                   help="passed to kubeconform -schema-location (repeatable), e.g. default or a local path template")
    p.add_argument("--ignore-missing-schemas", action="store_true", help="pass -ignore-missing-schemas to kubeconform (e.g. for CRDs)")
    p.add_argument("--skip-validation", action="store_true",
                   help="do not run kubeconform even if installed (offline route: no schema downloads)")
    p.add_argument("--allow-remote", action="store_true",
                   help="render targets that reference remote resources (kustomize will fetch them over the network)")
    p.add_argument("--exclude", action="append", metavar="GLOB", default=[],
                   help="skip directories whose path relative to --root matches this fnmatch glob (repeatable; "
                        "'*' also matches '/', so 'overlays/*' or '*/legacy'; a plain relative path works too)")
    p.add_argument("--timeout", type=int, default=120, help="seconds allowed per render or validation (default 120)")
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(args.root)
    if not root.is_dir():
        parser.error(f"--root {args.root!r} is not a directory")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    skipped = []
    targets = discover(root, args.exclude, skipped, [args.out] if args.out else ())
    skipped.sort()

    renderer = validator = None
    if not args.list and targets:
        result = run_all(root, targets, args)
        if result is None:
            print("render_validate.py: neither kustomize nor kubectl is on PATH; install one to render targets", file=sys.stderr)
            return 3
        renderer, validator = result
    code = 0 if args.list else exit_code(targets)

    if args.json:
        doc = {
            "renderer": renderer,
            "validator": validator,
            "kubernetes_version": args.kubernetes_version,
            "mode": "list" if args.list else "render",
            "targets": [t.to_dict() for t in targets],
            "skipped_paths": [{"path": path, "reason": reason} for path, reason in skipped],
            "exit_code": code,
            "notes": [
                "kind_basis INFERENCE: classification from flow-style lists or remote references",
                "resources and apiVersions are read from top-level YAML lines only (INFERENCE)",
                NEXT_STEP,
            ],
        }
        print(json.dumps(doc, indent=2, sort_keys=True))
    elif not targets:
        print(f"no kustomization files found under {args.root}")
        for path, reason in skipped:
            print(f"[skipped] {path}: {reason}; not searched")
    else:
        print(report_text(targets, skipped, renderer, validator, args, args.list))
    return code


if __name__ == "__main__":
    sys.exit(main())

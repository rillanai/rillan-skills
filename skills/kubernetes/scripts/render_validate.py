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
schemas unless --schema-location points at a local copy (or --skip-validation),
and kustomize fetches remote resources, which is why a target is skipped unless
it is proven to reach nothing remote (fail closed) or --allow-remote is given.

Run `render_validate.py --help` for options, output and exit codes.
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

# Keys whose entries kustomize loads as paths, directories or remote targets.
REF_KEYS = ("resources", "components", "bases", "generators", "transformers", "validators")
_TOP_KEY = re.compile(r"^([A-Za-z_][\w-]*)\s*:(.*)$")
_LIST_ITEM = re.compile(r"^(\s*)-(?:\s+(.*))?$")
_DOC_SEP = re.compile(r"^---(\s.*)?$")
INACCESSIBLE = "UNREVIEWED/INACCESSIBLE"


class Target:
    """One directory holding a kustomization file."""

    def __init__(self, path, file):
        self.path = path  # posix path relative to --root, "." for the root
        self.file = file  # kustomization file name
        self.kind = "base"
        self.kind_basis = "parsed"  # or "INFERENCE"
        self.refs = []  # local kustomization directories referenced (posix, relative to --root when inside it)
        self.remote_refs = []
        self.remote_reason = ""  # why rendering could fetch over the network; "" when proven local
        self.read_error = ""
        self.output_file = None
        self.render = {"status": "pending", "error": ""}
        self.resources = []
        self.validation = {"status": "skipped", "tool": None, "detail": ""}
        self.deprecated = []

    @property
    def transitively_remote(self):
        return bool(self.remote_reason)

    def to_dict(self):
        return {
            "path": self.path,
            "file": self.file,
            "kind": self.kind,
            "kind_basis": self.kind_basis,
            "references": self.refs,
            "remote_references": self.remote_refs,
            "possibly_remote": self.remote_reason or None,
            "render": self.render,
            "output_file": self.output_file,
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


def _plain_scalar(value):
    """True when a list entry is a simple (optionally quoted) scalar we read exactly."""
    v = _unquote(value)
    if not v or v[0] in "[]{}&*!|>%@`" or v.startswith(("- ", "? ")) or ": " in v or v.endswith(":"):
        return False
    return not any(q in v for q in "'\"")


def _parse_flow(text):
    """Entries of a one-level flow list `[a, "b", 'c']`, or None if not simple."""
    inner = text.strip()
    if not (inner.startswith("[") and inner.endswith("]")):
        return None
    inner = inner[1:-1]
    if any(c in inner for c in "[]{}"):
        return None
    items = [v.strip() for v in inner.split(",")]
    if items and items[-1] == "":
        items.pop()  # trailing comma
    if any(not _plain_scalar(v) for v in items):
        return None
    return [_unquote(v) for v in items]


def parse_kustomization(text):
    """Return ({key: [entries]} for REF_KEYS, kind, flow_style, unparsed).

    Line-based, not a YAML parser. It reads block lists of plain scalars and
    flow lists (one or several lines) of plain scalars. Anything it cannot read
    exactly under a reference key, or a document that is not plain top-level
    `key:` lines, is listed in `unparsed`; callers must then assume the target
    may reference remote resources (fail closed)."""
    refs = {k: [] for k in REF_KEYS}
    kind = "Kustomization"
    flow = False
    unparsed = []
    current = None  # reference key whose block list we are reading
    flow_key, flow_buf, flow_line = None, [], 0
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        stripped = line.strip()
        if flow_key:
            flow_buf.append(line.split(" #", 1)[0] if not stripped.startswith("#") else "")
            joined = " ".join(flow_buf).strip()
            if joined.count("[") <= joined.count("]"):
                items = _parse_flow(joined)
                if items is None:
                    unparsed.append(f"line {flow_line}: {flow_key} flow list")
                else:
                    refs[flow_key].extend(items)
                flow_key, flow_buf = None, []
            continue
        if not stripped or stripped.startswith("#") or _DOC_SEP.match(line):
            continue
        if not line[0].isspace() and not line.startswith("-"):
            top = _TOP_KEY.match(line)
            if not top:
                unparsed.append(f"line {lineno}: not a plain top-level key")
                current = None
                continue
            key, rest = top.group(1), _unquote(top.group(2))
            current = None
            if key == "kind":
                kind = rest
            if key not in REF_KEYS:
                continue
            if rest == "":
                current = key
            elif rest.startswith("["):
                flow = True
                flow_key, flow_buf, flow_line = key, [], lineno
                joined = top.group(2).split(" #", 1)[0].strip()
                if joined.count("[") <= joined.count("]"):
                    items = _parse_flow(joined)
                    if items is None:
                        unparsed.append(f"line {lineno}: {key} flow list")
                    else:
                        refs[key].extend(items)
                    flow_key = None
                else:
                    flow_buf = [joined]
            elif rest not in ("null", "~"):
                unparsed.append(f"line {lineno}: {key} is not a list")
            continue
        if current is None:
            continue  # body of a key we do not read
        item = _LIST_ITEM.match(line)
        if item and item.group(2) is not None and _plain_scalar(item.group(2)):
            refs[current].append(_unquote(item.group(2)))
        else:
            unparsed.append(f"line {lineno}: {current} entry")
    if flow_key:
        unparsed.append(f"line {flow_line}: {flow_key} flow list not closed")
    return refs, kind, flow, unparsed


def is_remote(entry):
    return "://" in entry or entry.startswith(("github.com/", "gitlab.com/", "bitbucket.org/", "git@", "git::")) or "?ref=" in entry


def _may_be_repo_spec(entry):
    """A missing local path kustomize could still try as a git repo (host.tld/org/repo)."""
    first = entry.split("/", 1)[0]
    return "/" in entry and "." in first and not first.startswith(".")


def kustomization_file(directory):
    """Name of the kustomization file in directory, or None. Raises OSError if unreadable."""
    names = set(os.listdir(directory))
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


def read_kustomization(directory):
    """(file name, parse result) for a directory; file name None if it has none. Raises OSError."""
    name = kustomization_file(directory)
    if name is None:
        return None, None
    text = (Path(directory) / name).read_text(encoding="utf-8", errors="replace")
    return name, parse_kustomization(text)


def remote_reason(directory, root, cache, stack=()):
    """"" when rendering `directory` provably fetches nothing remote, else why it might.

    Follows every local directory reference, inside or outside --root and
    whether or not discovery skipped it (read-only). Fails closed: unreadable
    or unparsable kustomizations count as possibly remote."""
    key = Path(directory).resolve()
    if key in cache:
        return cache[key]
    if key in stack:
        return ""  # cycle: kustomize reports it locally
    label = _rel(root, key)
    try:
        name, parsed = read_kustomization(key)
    except OSError as e:
        cache[key] = f"cannot read {label}: {e.strerror or e}"
        return cache[key]
    if name is None:
        cache[key] = ""  # kustomize fails locally on a directory without a kustomization
        return ""
    refs, _, _, unparsed = parsed
    reason = ""
    if unparsed:
        reason = f"unparsed: {label}/{name} {unparsed[0]}"
    for k in REF_KEYS:
        for entry in refs[k]:
            if reason:
                break
            if is_remote(entry):
                reason = f"remote reference {entry} in {label}/{name}"
                continue
            ref = key / entry
            try:
                exists, is_dir = ref.exists(), ref.is_dir()
            except OSError as e:
                reason = f"cannot read {_rel(root, ref)}: {e.strerror or e}"
                continue
            if not exists and _may_be_repo_spec(entry):
                reason = f"possible remote reference {entry} in {label}/{name} (no such local path)"
            elif is_dir:
                sub = remote_reason(ref, root, cache, stack + (key,))
                if sub:
                    hop = _rel(root, ref)
                    reason = f"via {hop} -> {sub[4:]}" if sub.startswith("via ") else f"via {hop}: {sub}"
    cache[key] = reason
    return reason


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


def discover(root, exclude=(), skipped=None, skip_paths=(), inaccessible=None):
    """Every kustomization directory under root, classified, sorted by path.

    `exclude` holds fnmatch globs matched against posix paths relative to root
    (`*` also matches `/`). `skip_paths` are absolute directories to skip (the
    --out directory). Skipped directories, including directory symlinks, are not
    descended into, so a name starting with "-" can never reach a tool as a
    flag; each is appended to `skipped` as (relative path, reason) when a list
    is given. Directories that cannot be read are appended to `skipped` with an
    UNREVIEWED/INACCESSIBLE reason and to `inaccessible`."""
    root = Path(root).resolve()
    skip_abs = {Path(e).resolve() for e in skip_paths}
    targets = []

    def onerror(err):
        rel = _rel(root, Path(err.filename)) if err.filename else "?"
        if skipped is not None:
            skipped.append((rel, f"{INACCESSIBLE}: {err.strerror or err}"))
        if inaccessible is not None:
            inaccessible.append(rel)

    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror, followlinks=False):
        here = Path(dirpath)
        keep = []
        for d in sorted(dirnames):
            rel = _rel(root, here / d) if not (here / d).is_symlink() else (here / d).relative_to(root).as_posix()
            reason = skip_reason(d, rel, exclude)
            if reason is None and (here / d).is_symlink():
                reason = "symlink"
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
    cache = {}
    for t in targets:
        tdir = root / t.path
        try:
            _, (refs, kind, flow, unparsed) = read_kustomization(tdir)
        except (OSError, TypeError) as e:
            t.read_error = f"cannot read {t.path}/{t.file}: {getattr(e, 'strerror', None) or e}"
            t.kind_basis = "INFERENCE"
            continue
        for key in REF_KEYS:
            for entry in refs[key]:
                if is_remote(entry):
                    t.remote_refs.append(entry)
                    continue
                ref_dir = tdir / entry
                try:
                    if ref_dir.is_dir() and kustomization_file(ref_dir):
                        t.refs.append(_rel(root, ref_dir))
                except OSError:
                    t.refs.append(_rel(root, ref_dir))
        t.refs = sorted(set(t.refs))
        t.remote_refs = sorted(set(t.remote_refs))
        if kind == "Component":
            t.kind = "component"
        elif t.refs or t.remote_refs:
            t.kind = "overlay"
        if flow or t.remote_refs or unparsed:
            t.kind_basis = "INFERENCE"
        t.remote_reason = remote_reason(tdir, root, cache)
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


def output_names(paths):
    """Map each target path to a collision-free --out file name.

    Names that would collide (`a/b` vs `a__b`, `.` vs `root`, or names equal
    ignoring case, for case-insensitive file systems) all get a short hash of
    their path. Raises ValueError if names still collide."""
    base = {p: sanitize(p) for p in paths}
    groups = {}
    for p, n in base.items():
        groups.setdefault(n.casefold(), []).append(p)
    names = {}
    for p, n in base.items():
        if len(groups[n.casefold()]) > 1:
            digest = hashlib.sha256(p.encode("utf-8")).hexdigest()[:8]
            n = f"{n[:-len('.yaml')]}-{digest}.yaml"
        names[p] = n
    seen = {}
    for p in sorted(names):
        key = names[p].casefold()
        if key in seen:
            raise ValueError(f"output name {names[p]} would be shared by {seen[key]} and {p}")
        seen[key] = p
    return names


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
    names = output_names([t.path for t in targets]) if out_dir else {}
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    for t in targets:
        if t.read_error:
            t.render = {"status": "fail", "error": t.read_error}
            t.validation = {"status": "n/a", "tool": None, "detail": "not rendered"}
            continue
        if t.transitively_remote and not args.allow_remote:
            t.render = {"status": "skipped-remote", "error": f"{t.remote_reason}; pass --allow-remote to render anyway"}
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
            t.output_file = names[t.path]
            (out_dir / t.output_file).write_text(stream, encoding="utf-8")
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
        lines.append("INFERENCE: base/overlay kind for targets marked INFERENCE comes from flow-style lists, remote references or kustomizations the line reader could not fully parse.")
    if not listing:
        lines.append("Resource counts and apiVersion checks read top-level YAML lines only (INFERENCE, not a YAML parser).")
        lines.append(NEXT_STEP)
    return "\n".join(lines)


def exit_code(targets, inaccessible=()):
    if inaccessible:
        return 1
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
            "--out directory, directory symlinks, and --exclude matches; unreadable directories are listed as "
            "UNREVIEWED/INACCESSIBLE and make the run exit 1. Every path handed to a tool is absolute. "
            "Remote detection fails closed: a target renders without --allow-remote only when it and every local "
            "kustomization it reaches (followed even outside --root or into skipped directories) were read and "
            "parsed and reference nothing remote; otherwise it is skipped-remote with the reason. "
            "--out file names are collision-free (colliding names get a short path hash)."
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
                   help="render targets that reference, or may reference, remote resources (kustomize may fetch them "
                        "over the network)")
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
    skipped, inaccessible = [], []
    targets = discover(root, args.exclude, skipped, [args.out] if args.out else (), inaccessible)
    skipped.sort()

    renderer = validator = None
    if not args.list and targets:
        try:
            result = run_all(root, targets, args)
        except ValueError as e:
            print(f"render_validate.py: {e}", file=sys.stderr)
            return 1
        if result is None:
            print("render_validate.py: neither kustomize nor kubectl is on PATH; install one to render targets", file=sys.stderr)
            return 3
        renderer, validator = result
    code = (1 if inaccessible else 0) if args.list else exit_code(targets, inaccessible)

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
                "kind_basis INFERENCE: classification from flow-style lists, remote references or unparsed kustomizations",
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

#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Inventory and symbol accounting for a Python checkout (audit PHASE 1 + 2).

Walks the checkout, parses every ``.py`` file with the standard-library ``ast``
module (target code is never imported or executed), reads ``pyproject.toml``
and ``setup.cfg``, and writes deterministic CSVs:

  inventory.csv     every file: directory, path, type, lines, summary
  entrypoints.csv   console/gui scripts, entry-point groups, ``__main__.py``,
                    ``if __name__ == "__main__":`` blocks, framework apps,
                    test harnesses
  dependencies.csv  declared requirements (pyproject, setup.cfg, requirements*.txt)
  symbol_index.csv  one row per class, function, method, constant, and
                    ``__main__`` block
  module_index.csv  one row per module and per package, with counts
  unreviewed.csv    skipped directories and files that could not be parsed

Any CSV with more than 500 data rows is split into ``<name>.part01.csv``,
``<name>.part02.csv``, ... each with its own header. A one-screen summary goes
to stdout. Name-based guesses (framework apps, ``__all__`` that is not a
literal, module names for files outside a package) are labelled INFERENCE.

Exit codes: 0 complete; 1 complete but some files could not be read or parsed
(see unreviewed.csv); 2 usage error. No external tools are used.
"""

import argparse
import ast
import configparser
import csv
import fnmatch
import os
import re
import sys
from pathlib import Path

CHUNK_ROWS = 500

# Directory names skipped by default, on top of every hidden (".*") and
# underscore ("_*", which covers __pycache__) directory.
SKIP_DIRS = {
    "node_modules", "vendor", "target", "dist", "build", "testdata", "venv",
    "site-packages", "htmlcov",
}
TEST_DIRS = {"tests", "test"}
CONFIG_NAMES = {
    "pyproject.toml", "setup.cfg", "setup.py", "tox.ini", "pytest.ini", "mypy.ini",
    ".flake8", "noxfile.py", "Pipfile", "Pipfile.lock", "poetry.lock", "uv.lock",
    "Dockerfile", "Makefile", "Taskfile.yml", ".pre-commit-config.yaml", "MANIFEST.in",
}
CONFIG_EXTS = {".toml", ".cfg", ".ini", ".yaml", ".yml", ".json", ".lock"}
DOC_EXTS = {".md", ".rst", ".txt"}
CONSTANT_RE = re.compile(r"^_*[A-Z][A-Z0-9_]*$")
REQ_FILE_RE = re.compile(r"^(requirements|constraints)([-_.].*)?\.(txt|in)$")

# Callables whose module-level result is an application object. Name-based, so
# every hit is INFERENCE.
FRAMEWORK_APPS = {
    "FastAPI": "asgi_app", "Starlette": "asgi_app", "Quart": "asgi_app",
    "Litestar": "asgi_app", "Sanic": "asgi_app", "Flask": "wsgi_app",
    "Bottle": "wsgi_app", "get_wsgi_application": "wsgi_app",
    "get_asgi_application": "asgi_app", "Celery": "worker_app",
    "Typer": "cli_app", "Dramatiq": "worker_app", "Huey": "worker_app",
}
CLI_DECORATORS = {"click.command", "click.group", "command", "group"}

INVENTORY_COLS = ["directory", "path", "type", "lines", "summary"]
ENTRY_COLS = ["kind", "name", "target", "path", "line", "certainty", "evidence"]
DEP_COLS = ["path", "source", "group", "requirement"]
SYMBOL_COLS = [
    "path", "module", "qualname", "kind", "role", "visibility", "visibility_basis",
    "line", "end_line", "signature", "decorators", "docstring", "annotations",
    "callers", "callees",
]
MODULE_COLS = [
    "kind", "name", "path", "role", "name_basis", "parse", "lines", "items",
    "public", "private", "classes", "functions", "methods", "constants", "tests",
    "fixtures", "annotated", "annotatable", "annotated_share", "documented",
    "documentable", "has_all", "has_main_block",
]
UNREVIEWED_COLS = ["path", "reason", "detail"]


# --------------------------------------------------------------------------
# Minimal TOML reader.
#
# Scope: enough of TOML 1.0 to read pyproject.toml tables and keys this script
# uses ([project], [project.scripts], [project.gui-scripts],
# [project.entry-points.*], [project.optional-dependencies], [dependency-groups],
# [build-system], [tool.poetry*], [tool.setuptools*], [tool.hatch*],
# [tool.pytest.ini_options]). It handles comments, [tables], [[array tables]],
# bare/quoted/dotted keys, basic/literal/multi-line strings, arrays, inline
# tables, booleans and numbers. Dates and other scalars are kept as raw text.
# It is not a validator; a file it cannot read is reported, not fatal.
# --------------------------------------------------------------------------


class TomlError(ValueError):
    pass


class _Toml:
    _ESC = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}

    def __init__(self, text):
        self.s = text.replace("\r\n", "\n")
        self.i = 0

    def err(self, msg):
        raise TomlError(f"line {self.s.count(chr(10), 0, self.i) + 1}: {msg}")

    def peek(self, n=1):
        return self.s[self.i:self.i + n]

    def ws(self, newlines=False):
        while self.i < len(self.s):
            c = self.s[self.i]
            if c in " \t" or (newlines and c == "\n"):
                self.i += 1
            elif c == "#":
                while self.i < len(self.s) and self.s[self.i] != "\n":
                    self.i += 1
            else:
                break

    def eol(self):
        self.ws()
        if self.i < len(self.s) and self.s[self.i] != "\n":
            self.err("expected end of line")

    def parse(self):
        root = {}
        cur = root
        while True:
            self.ws(newlines=True)
            if self.i >= len(self.s):
                return root
            if self.peek(2) == "[[":
                self.i += 2
                keys = self.key()
                self.ws()
                if self.peek(2) != "]]":
                    self.err("expected ]]")
                self.i += 2
                parent = self._table(root, keys[:-1])
                arr = parent.setdefault(keys[-1], [])
                if not isinstance(arr, list):
                    self.err("array table redefines a key")
                cur = {}
                arr.append(cur)
            elif self.peek() == "[":
                self.i += 1
                keys = self.key()
                self.ws()
                if self.peek() != "]":
                    self.err("expected ]")
                self.i += 1
                cur = self._table(root, keys)
            else:
                keys = self.key()
                self.ws()
                if self.peek() != "=":
                    self.err("expected =")
                self.i += 1
                self.ws()
                val = self.value()
                self._table(cur, keys[:-1])[keys[-1]] = val
            self.eol()

    def _table(self, base, keys):
        t = base
        for k in keys:
            nxt = t.setdefault(k, {})
            if isinstance(nxt, list) and nxt and isinstance(nxt[-1], dict):
                nxt = nxt[-1]
            if not isinstance(nxt, dict):
                self.err(f"key {k!r} is not a table")
            t = nxt
        return t

    def key(self):
        parts = []
        while True:
            self.ws()
            c = self.peek()
            if c == '"':
                parts.append(self.basic_string())
            elif c == "'":
                parts.append(self.literal_string())
            else:
                m = re.compile(r"[A-Za-z0-9_-]+").match(self.s, self.i)
                if not m:
                    self.err("expected a key")
                parts.append(m.group(0))
                self.i = m.end()
            self.ws()
            if self.peek() != ".":
                return parts
            self.i += 1

    def basic_string(self):
        if self.peek(3) == '"""':
            self.i += 3
            if self.peek() == "\n":
                self.i += 1
            return self._basic_body('"""', multiline=True)
        self.i += 1
        return self._basic_body('"', multiline=False)

    def _basic_body(self, end, multiline):
        out = []
        while True:
            if self.i >= len(self.s):
                self.err("unterminated string")
            if self.s.startswith(end, self.i):
                # A multi-line string may end with up to two extra quotes.
                while multiline and self.s.startswith(end + '"', self.i):
                    out.append('"')
                    self.i += 1
                self.i += len(end)
                return "".join(out)
            c = self.s[self.i]
            if c == "\n" and not multiline:
                self.err("newline in string")
            if c == "\\":
                nxt = self.s[self.i + 1:self.i + 2]
                if nxt in self._ESC:
                    out.append(self._ESC[nxt])
                    self.i += 2
                elif nxt in ("u", "U"):
                    width = 4 if nxt == "u" else 8
                    hexd = self.s[self.i + 2:self.i + 2 + width]
                    try:
                        out.append(chr(int(hexd, 16)))
                    except ValueError:
                        self.err("bad unicode escape")
                    self.i += 2 + width
                elif multiline and nxt in (" ", "\t", "\n"):
                    self.i += 1
                    while self.i < len(self.s) and self.s[self.i] in " \t\n":
                        self.i += 1
                else:
                    self.err("bad escape")
                continue
            out.append(c)
            self.i += 1

    def literal_string(self):
        if self.peek(3) == "'''":
            self.i += 3
            if self.peek() == "\n":
                self.i += 1
            end = self.s.find("'''", self.i)
            if end < 0:
                self.err("unterminated string")
            while self.s.startswith("''''", end):
                end += 1
            val = self.s[self.i:end]
            self.i = end + 3
            return val
        self.i += 1
        end = self.s.find("'", self.i)
        if end < 0 or "\n" in self.s[self.i:end]:
            self.err("unterminated string")
        val = self.s[self.i:end]
        self.i = end + 1
        return val

    def value(self):
        c = self.peek()
        if c == '"':
            return self.basic_string()
        if c == "'":
            return self.literal_string()
        if c == "[":
            self.i += 1
            arr = []
            while True:
                self.ws(newlines=True)
                if self.peek() == "]":
                    self.i += 1
                    return arr
                arr.append(self.value())
                self.ws(newlines=True)
                if self.peek() == ",":
                    self.i += 1
                elif self.peek() != "]":
                    self.err("expected , or ] in array")
        if c == "{":
            self.i += 1
            tbl = {}
            self.ws()
            if self.peek() == "}":
                self.i += 1
                return tbl
            while True:
                keys = self.key()
                if self.peek() != "=":
                    self.err("expected = in inline table")
                self.i += 1
                self.ws()
                self._table(tbl, keys[:-1])[keys[-1]] = self.value()
                self.ws()
                if self.peek() == ",":
                    self.i += 1
                elif self.peek() == "}":
                    self.i += 1
                    return tbl
                else:
                    self.err("expected , or } in inline table")
        m = re.compile(r"[^\s,\]}#]+(?:[ T][0-9:.+Z-]+)?").match(self.s, self.i)
        if not m:
            self.err("expected a value")
        self.i = m.end()
        raw = m.group(0)
        if raw == "true":
            return True
        if raw == "false":
            return False
        try:
            return int(raw.replace("_", ""), 0)
        except ValueError:
            pass
        try:
            return float(raw.replace("_", ""))
        except ValueError:
            return raw


def parse_toml(text):
    """Parse TOML text into nested dicts (see the scope note above)."""
    return _Toml(text).parse()


def dig(data, *keys):
    for k in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(k)
    return data


# --------------------------------------------------------------------------
# Walking the checkout
# --------------------------------------------------------------------------


def rel(path, root):
    return path.relative_to(root).as_posix()


def is_file(path):
    """Path.is_file() that treats an unreadable parent as "no" on every Python
    version (3.10 raises PermissionError where later versions return False)."""
    try:
        return path.is_file()
    except OSError:
        return False


def is_dir(path):
    try:
        return path.is_dir()
    except OSError:
        return False


def is_venv(path):
    return is_file(path / "pyvenv.cfg")


def walk(root, excludes, out_dir):
    """Yield (files, skipped) for the checkout, both sorted by path."""
    files, skipped = [], []

    def onerror(exc):
        where = Path(exc.filename) if exc.filename else root
        try:
            rp = rel(where.resolve(), root) if where.resolve() != root else "."
        except (OSError, ValueError):
            rp = str(exc.filename)  # outside root as spelled (e.g. 8.3 names): keep raw
        skipped.append((rp, "unreadable", f"directory: {exc.strerror or exc}"))

    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror):
        here = Path(dirpath)
        keep = []
        for d in sorted(dirnames):
            p = here / d
            rp = rel(p, root)
            if d == "__pycache__":
                continue  # bytecode cache: skipped silently, it is never evidence
            if d.startswith("."):
                skipped.append((rp, "skipped directory", "hidden directory"))
            elif d.startswith("_"):
                skipped.append((rp, "skipped directory", "name starts with _"))
            elif d in SKIP_DIRS or d.endswith(".egg-info"):
                skipped.append((rp, "skipped directory", "vendored, build or virtualenv tree"))
            elif p.is_symlink():
                skipped.append((rp, "symlink", "directory symlink not followed"))
            elif is_venv(p):
                skipped.append((rp, "skipped directory", "virtualenv (pyvenv.cfg)"))
            elif out_dir is not None and p.resolve() == out_dir:
                skipped.append((rp, "skipped directory", "--out directory"))
            elif any(fnmatch.fnmatch(rp, pat) for pat in excludes):
                skipped.append((rp, "excluded", "--exclude"))
            else:
                keep.append(d)
        dirnames[:] = keep
        for f in sorted(filenames):
            p = here / f
            rp = rel(p, root)
            if any(fnmatch.fnmatch(rp, pat) for pat in excludes):
                skipped.append((rp, "excluded", "--exclude"))
            elif p.is_symlink():
                skipped.append((rp, "symlink", "file symlink not followed"))
            else:
                files.append(p)
    files.sort(key=lambda p: rel(p, root))
    skipped.sort()
    return files, skipped


def count_lines(data):
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def is_test_path(rp):
    parts = rp.split("/")
    name = parts[-1]
    return (
        name == "conftest.py"
        or (name.startswith("test") and name.endswith(".py"))
        or name.endswith("_test.py")
        or any(p in TEST_DIRS for p in parts[:-1])
    )


def file_type(rp):
    name = rp.rsplit("/", 1)[-1]
    ext = os.path.splitext(name)[1].lower()
    if ext == ".py":
        return "python-test" if is_test_path(rp) else "python"
    if ext == ".pyi":
        return "python-stub"
    if name in CONFIG_NAMES or REQ_FILE_RE.match(name) or ext in CONFIG_EXTS:
        return "config"
    if ext in DOC_EXTS:
        return "docs"
    return "other"


# --------------------------------------------------------------------------
# Project metadata (pyproject.toml / setup.cfg / setup.py / requirements)
# --------------------------------------------------------------------------


class Project:
    def __init__(self):
        self.meta = []          # (path, key, value) for the summary
        self.source_roots = {}  # root-relative dir -> evidence
        self.entrypoints = []
        self.dependencies = []
        self.unreviewed = []


def line_of(text, needle):
    for n, line in enumerate(text.splitlines(), 1):
        if needle in line:
            return n
    return ""


def key_line(text, header, key):
    """Line of `key = ...` inside the `header` table, else the first line that
    mentions the key, else blank."""
    pat = re.compile(r"""^\s*["']?""" + re.escape(key) + r"""["']?\s*=""")
    inside = False
    for n, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("["):
            inside = stripped == header
        elif inside and pat.match(line):
            return n
    return line_of(text, key)


def add_scripts(proj, rp, text, kind, table, evidence):
    if not isinstance(table, dict):
        return
    for name in sorted(table):
        target = table[name]
        if isinstance(target, dict):  # poetry: {reference = "...", type = "console"}
            target = target.get("reference") or target.get("callable") or ""
        proj.entrypoints.append({
            "kind": kind, "name": name, "target": str(target), "path": rp,
            "line": key_line(text, evidence, name), "certainty": "exact", "evidence": evidence,
        })


def add_deps(proj, rp, source, group, reqs):
    if isinstance(reqs, str):
        reqs = [r for r in reqs.splitlines()]
    if not isinstance(reqs, list):
        return
    for r in reqs:
        if isinstance(r, dict):  # PEP 735 {include-group = "..."}
            r = "include-group " + str(r.get("include-group", ""))
        r = str(r).strip()
        if r:
            proj.dependencies.append({"path": rp, "source": source, "group": group, "requirement": r})


def read_pyproject(proj, path, root):
    rp = rel(path, root)
    base = path.parent
    text = path.read_text(encoding="utf-8-sig")
    try:
        data = parse_toml(text)
    except TomlError as exc:
        proj.unreviewed.append((rp, "unparsed config", f"TOML: {exc}"))
        return
    for key in ("name", "version", "requires-python"):
        val = dig(data, "project", key)
        if val is not None:
            proj.meta.append((rp, f"project.{key}", str(val)))
    backend = dig(data, "build-system", "build-backend")
    if backend:
        proj.meta.append((rp, "build-system.build-backend", str(backend)))
    if dig(data, "project", "version") is None and "version" in (dig(data, "project", "dynamic") or []):
        proj.meta.append((rp, "project.version", "dynamic"))

    add_scripts(proj, rp, text, "console_script", dig(data, "project", "scripts"), "[project.scripts]")
    add_scripts(proj, rp, text, "gui_script", dig(data, "project", "gui-scripts"), "[project.gui-scripts]")
    groups = dig(data, "project", "entry-points") or {}
    if isinstance(groups, dict):
        for group in sorted(groups):
            add_scripts(proj, rp, text, f"entry_point:{group}", groups[group], f"[project.entry-points.{group}]")
    add_scripts(proj, rp, text, "console_script", dig(data, "tool", "poetry", "scripts"), "[tool.poetry.scripts]")
    if isinstance(dig(data, "tool", "pytest", "ini_options"), dict):
        proj.entrypoints.append({
            "kind": "test_harness", "name": "pytest", "target": "", "path": rp,
            "line": line_of(text, "[tool.pytest.ini_options]"), "certainty": "exact",
            "evidence": "[tool.pytest.ini_options]",
        })

    add_deps(proj, rp, "project.dependencies", "main", dig(data, "project", "dependencies"))
    extras = dig(data, "project", "optional-dependencies") or {}
    if isinstance(extras, dict):
        for extra in sorted(extras):
            add_deps(proj, rp, "project.optional-dependencies", extra, extras[extra])
    dgroups = data.get("dependency-groups") or {}
    if isinstance(dgroups, dict):
        for g in sorted(dgroups):
            add_deps(proj, rp, "dependency-groups", g, dgroups[g])
    poetry_sets = [("main", dig(data, "tool", "poetry", "dependencies"))]
    pgroups = dig(data, "tool", "poetry", "group") or {}
    if isinstance(pgroups, dict):
        poetry_sets += [(g, dig(pgroups, g, "dependencies")) for g in sorted(pgroups)]
    for group, deps in poetry_sets:
        if isinstance(deps, dict):
            for name in sorted(deps):
                spec = deps[name]
                if isinstance(spec, dict):
                    spec = spec.get("version", ", ".join(f"{k}={spec[k]}" for k in sorted(spec)))
                add_deps(proj, rp, "tool.poetry", group, [f"{name} {spec}".strip()])

    def root_dir(d, evidence):
        p = (base / d).resolve()
        if is_dir(p) and (p == root or root in p.parents):
            proj.source_roots.setdefault(rel(p, root) if p != root else ".", evidence)

    pkg_dir = dig(data, "tool", "setuptools", "package-dir")
    if isinstance(pkg_dir, dict) and isinstance(pkg_dir.get(""), str):
        root_dir(pkg_dir[""], f"{rp} [tool.setuptools] package-dir")
    where = dig(data, "tool", "setuptools", "packages", "find", "where")
    if isinstance(where, list):
        for w in where:
            if isinstance(w, str):
                root_dir(w, f"{rp} [tool.setuptools.packages.find] where")
    for pkg in dig(data, "tool", "poetry", "packages") or []:
        if isinstance(pkg, dict) and isinstance(pkg.get("from"), str):
            root_dir(pkg["from"], f"{rp} [tool.poetry] packages from")
    hatch = dig(data, "tool", "hatch", "build", "targets", "wheel", "packages")
    if isinstance(hatch, list):
        for pkg in hatch:
            if isinstance(pkg, str) and "/" in pkg.strip("/"):
                root_dir(pkg.strip("/").rsplit("/", 1)[0], f"{rp} [tool.hatch.build.targets.wheel] packages")


def read_setup_cfg(proj, path, root):
    rp = rel(path, root)
    text = path.read_text(encoding="utf-8-sig")
    cfg = configparser.ConfigParser(interpolation=None)
    try:
        cfg.read_string(text, source=rp)
    except configparser.Error as exc:
        proj.unreviewed.append((rp, "unparsed config", f"setup.cfg: {str(exc).splitlines()[0]}"))
        return
    if cfg.has_option("metadata", "name"):
        proj.meta.append((rp, "metadata.name", cfg.get("metadata", "name")))
    if cfg.has_option("options", "python_requires"):
        proj.meta.append((rp, "options.python_requires", cfg.get("options", "python_requires")))
    if cfg.has_option("options", "package_dir"):
        for line in cfg.get("options", "package_dir").splitlines():
            k, _, v = line.partition("=")
            if k.strip() == "" and v.strip():
                d = (path.parent / v.strip()).resolve()
                if is_dir(d) and (d == root or root in d.parents):
                    proj.source_roots.setdefault(rel(d, root), f"{rp} [options] package_dir")
    if cfg.has_section("options.entry_points"):
        for group in sorted(cfg.options("options.entry_points")):
            kind = {"console_scripts": "console_script", "gui_scripts": "gui_script"}.get(group, f"entry_point:{group}")
            entries = {}
            for line in cfg.get("options.entry_points", group).splitlines():
                name, sep, target = line.partition("=")
                if sep:
                    entries[name.strip()] = target.strip()
            add_scripts(proj, rp, text, kind, entries, "[options.entry_points]")
    if cfg.has_option("options", "install_requires"):
        add_deps(proj, rp, "setup.cfg install_requires", "main", cfg.get("options", "install_requires"))
    if cfg.has_section("options.extras_require"):
        for extra in sorted(cfg.options("options.extras_require")):
            add_deps(proj, rp, "setup.cfg extras_require", extra, cfg.get("options.extras_require", extra))
    if cfg.has_section("tool:pytest"):
        proj.entrypoints.append({
            "kind": "test_harness", "name": "pytest", "target": "", "path": rp,
            "line": line_of(text, "[tool:pytest]"), "certainty": "exact", "evidence": "[tool:pytest]",
        })


def read_ini_harness(proj, path, root):
    rp = rel(path, root)
    text = path.read_text(encoding="utf-8-sig")
    for section, name in (("[pytest]", "pytest"), ("[tox]", "tox"), ("[tool:pytest]", "pytest")):
        n = line_of(text, section)
        if n:
            proj.entrypoints.append({
                "kind": "test_harness", "name": name, "target": "", "path": rp,
                "line": n, "certainty": "exact", "evidence": section,
            })


def read_requirements(proj, path, root):
    rp = rel(path, root)
    text = path.read_text(encoding="utf-8-sig")
    reqs = []
    for line in text.splitlines():
        line = line.split(" #", 1)[0].strip()
        if line and not line.startswith("#"):
            reqs.append(line)
    add_deps(proj, rp, "requirements file", path.stem, reqs)


def setup_py_entrypoints(proj, rp, tree):
    """setup(entry_points=...) when the argument is a literal."""
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and dotted(node.func).split(".")[-1] == "setup"):
            continue
        for kw in node.keywords:
            if kw.arg != "entry_points":
                continue
            try:
                value = ast.literal_eval(kw.value)
            except (ValueError, SyntaxError):
                proj.entrypoints.append({
                    "kind": "entry_point:setup.py", "name": "", "target": "", "path": rp,
                    "line": kw.value.lineno, "certainty": "INFERENCE",
                    "evidence": "setup(entry_points=...) is not a literal",
                })
                continue
            if not isinstance(value, dict):
                continue
            for group in sorted(value):
                kind = {"console_scripts": "console_script", "gui_scripts": "gui_script"}.get(group, f"entry_point:{group}")
                items = value[group]
                if isinstance(items, str):
                    items = items.splitlines()
                for item in sorted(str(i) for i in items):
                    name, sep, target = item.partition("=")
                    if sep:
                        proj.entrypoints.append({
                            "kind": kind, "name": name.strip(), "target": target.strip(), "path": rp,
                            "line": kw.value.lineno, "certainty": "exact", "evidence": "setup(entry_points=...)",
                        })


# --------------------------------------------------------------------------
# Module naming
# --------------------------------------------------------------------------


def module_name(path, root, source_roots):
    """Dotted import name and how it was derived (source_root/package/file)."""
    stem_parts = list(path.relative_to(root).with_suffix("").parts)
    # Configured or conventional source roots (deepest match wins).
    for sr in sorted(source_roots, key=lambda s: -len(s)):
        sr_parts = [] if sr == "." else sr.split("/")
        if stem_parts[:len(sr_parts)] == sr_parts and len(stem_parts) > len(sr_parts):
            parts = stem_parts[len(sr_parts):]
            return _dotted(parts), "source_root"
    # Walk up while the parent directory is a regular package.
    parts = [path.stem]
    for d in package_dirs(path, root):
        parts.insert(0, d.name)
    return _dotted(parts), ("package" if len(parts) > 1 or path.name == "__init__.py" else "file")


def package_dirs(path, root):
    """Enclosing regular packages (dirs with __init__.py), innermost first,
    stopping at root (root itself counts when it is a package)."""
    d = path.parent
    out = []
    while is_file(d / "__init__.py"):
        out.append(d)
        if d == root:
            break
        d = d.parent
    return out


def _dotted(parts):
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def is_private_name(name):
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


# --------------------------------------------------------------------------
# AST accounting
# --------------------------------------------------------------------------


def dotted(node):
    try:
        return ast.unparse(node)
    except Exception:  # pragma: no cover - unparse handles every expression node
        return ""


def short(text, limit):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def signature(fn):
    a = fn.args
    parts = []

    def one(arg, default=None):
        s = arg.arg
        if arg.annotation is not None:
            s += ": " + short(dotted(arg.annotation), 60)
        if default is not None:
            s += (" = " if arg.annotation is not None else "=") + short(dotted(default), 40)
        return s

    positional = list(a.posonlyargs) + list(a.args)
    defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
    for idx, (arg, d) in enumerate(zip(positional, defaults)):
        parts.append(one(arg, d))
        if a.posonlyargs and idx == len(a.posonlyargs) - 1:
            parts.append("/")
    if a.vararg is not None:
        parts.append("*" + one(a.vararg))
    elif a.kwonlyargs:
        parts.append("*")
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        parts.append(one(arg, d))
    if a.kwarg is not None:
        parts.append("**" + one(a.kwarg))
    sig = "(" + ", ".join(parts) + ")"
    if fn.returns is not None:
        sig += " -> " + short(dotted(fn.returns), 60)
    return sig


def annotation_status(fn, is_method, decorators):
    a = fn.args
    args = list(a.posonlyargs) + list(a.args)
    if is_method and "staticmethod" not in decorators and args:
        args = args[1:]  # self / cls
    args += list(a.kwonlyargs)
    args += [x for x in (a.vararg, a.kwarg) if x is not None]
    need = [x.annotation is not None for x in args]
    if not (is_method and fn.name == "__init__"):
        need.append(fn.returns is not None)
    if not need or all(need):
        return "full"
    return "partial" if any(need) else "none"


def is_main_guard(node):
    t = node.test
    if not (isinstance(t, ast.Compare) and len(t.ops) == 1 and isinstance(t.ops[0], ast.Eq)):
        return False
    sides = [t.left, t.comparators[0]]
    names = [s for s in sides if isinstance(s, ast.Name) and s.id == "__name__"]
    consts = [s for s in sides if isinstance(s, ast.Constant) and s.value == "__main__"]
    return bool(names and consts)


ALL_MUTATORS = {"append", "extend", "insert", "remove", "pop", "clear", "sort", "reverse", "__iadd__"}


def _names_all(target):
    elts = target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]
    return any(isinstance(e, ast.Name) and e.id == "__all__" for e in elts)


def literal_all(tree):
    """Names in a module's __all__: (set, status) where status is 'none',
    'literal' or 'dynamic'. It is 'literal' only when every write is a plain
    top-level assignment of a list/tuple of strings (the last one wins); any
    other write (non-literal value, +=, .append/.extend/..., item assignment,
    del, or an assignment nested in if/try/for/def) makes it 'dynamic'."""
    names, status = set(), "none"
    top = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
            continue
        top.add(id(node))
        if len(targets) == 1 and isinstance(value, (ast.List, ast.Tuple)) and all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in value.elts
        ):
            names = {e.value for e in value.elts}
            if status == "none":
                status = "literal"
        else:
            status = "dynamic"
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and id(node) not in top:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(_names_all(t) for t in targets):
                status = "dynamic"
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.With, ast.AsyncWith)):
            tgts = [node.target] if isinstance(node, (ast.For, ast.AsyncFor)) else [
                i.optional_vars for i in node.items if i.optional_vars is not None]
            if any(_names_all(t) for t in tgts):
                status = "dynamic"
        elif isinstance(node, ast.NamedExpr) and node.target.id == "__all__":
            status = "dynamic"
        elif isinstance(node, ast.Delete) and any(
            _names_all(t) or (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id == "__all__")
            for t in node.targets
        ):
            status = "dynamic"
        elif (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
              and isinstance(node.value, ast.Name) and node.value.id == "__all__"):
            status = "dynamic"
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr in ALL_MUTATORS and isinstance(node.func.value, ast.Name)
              and node.func.value.id == "__all__"):
            status = "dynamic"
    return names, status


# Compound statements whose suites can hold definitions. ast.Match (3.10) and
# ast.TryStar (3.11) are looked up so older interpreters still import this.
COMPOUND = tuple(
    t for t in (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try,
                getattr(ast, "TryStar", None), getattr(ast, "Match", None))
    if t is not None
)


class Accountant:
    def __init__(self, rp, module, module_private, is_test_module, tree):
        self.rp = rp
        self.module = module
        self.module_private = module_private
        self.is_test_module = is_test_module
        self.all_names, self.all_status = literal_all(tree)
        self.rows = []
        self.entrypoints = []
        self.has_main = False

    # Visibility --------------------------------------------------------
    def visibility(self, name, top_level, parent_private, local):
        if local:
            return "local", "local"
        if self.module_private:
            return "private", "module"
        if top_level and self.all_status == "literal":
            return ("public" if name in self.all_names else "private"), "__all__"
        priv = parent_private or is_private_name(name)
        basis = "INFERENCE: dynamic __all__" if top_level and self.all_status == "dynamic" else "naming"
        return ("private" if priv else "public"), basis

    # Rows --------------------------------------------------------------
    def add(self, node, qualname, kind, role, vis, signature_text, decorators, doc, ann):
        self.rows.append({
            "path": self.rp, "module": self.module, "qualname": qualname, "kind": kind,
            "role": role, "visibility": vis[0], "visibility_basis": vis[1],
            "line": node.lineno, "end_line": getattr(node, "end_lineno", "") or "",
            "signature": signature_text, "decorators": ";".join(decorators),
            "docstring": doc, "annotations": ann, "callers": "", "callees": "",
            "_col": node.col_offset,
        })

    def run(self, tree):
        self.body(tree.body, prefix="", scope="module", parent_private=False, test_class=False, local=False)

    def body(self, stmts, prefix, scope, parent_private, test_class, local):
        for node in stmts:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.function(node, prefix, scope, parent_private, test_class, local)
            elif isinstance(node, ast.ClassDef):
                self.klass(node, prefix, scope, parent_private, local)
            elif scope == "module" and isinstance(node, ast.If) and is_main_guard(node):
                self.has_main = True
                self.add(node, "__main__", "main_block", "entrypoint", ("", ""),
                         "", [], "n/a", "")
                self.entrypoints.append({
                    "kind": "main_block", "name": self.module, "target": f"python {self.rp}",
                    "path": self.rp, "line": node.lineno, "certainty": "exact",
                    "evidence": 'if __name__ == "__main__":',
                })
                self.suites(node, prefix, scope, parent_private, test_class, local)
            elif isinstance(node, COMPOUND):
                self.suites(node, prefix, scope, parent_private, test_class, local)
            elif scope == "module" and isinstance(node, (ast.Assign, ast.AnnAssign)):
                self.assignment(node)

    def suites(self, node, prefix, scope, parent_private, test_class, local):
        """Visit every statement suite of a compound statement in the same scope."""
        for field in ("body", "orelse", "handlers", "finalbody", "cases"):
            for sub in getattr(node, field, None) or []:
                if isinstance(sub, ast.stmt):
                    self.body([sub], prefix, scope, parent_private, test_class, local)
                else:  # ExceptHandler / match_case
                    self.body(sub.body, prefix, scope, parent_private, test_class, local)

    def assignment(self, node):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names = []
        for t in targets:
            elts = t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]
            names += [e.id for e in elts if isinstance(e, ast.Name)]
        for name in names:
            if CONSTANT_RE.match(name):
                sig = ""
                if isinstance(node, ast.AnnAssign):
                    sig = ": " + short(dotted(node.annotation), 60)
                if node.value is not None:
                    sig += " = " + short(dotted(node.value), 60)
                self.add(node, name, "constant", "", self.visibility(name, True, False, False),
                         sig.strip(), [], "n/a", "yes" if isinstance(node, ast.AnnAssign) else "no")
        self.framework_app(node, names)

    def framework_app(self, node, names):
        value = node.value
        if not isinstance(value, ast.Call) or not names:
            return
        callee = dotted(value.func).split(".")[-1]
        kind = FRAMEWORK_APPS.get(callee)
        if kind:
            self.entrypoints.append({
                "kind": kind, "name": names[0], "target": f"{self.module}:{names[0]}",
                "path": self.rp, "line": node.lineno, "certainty": "INFERENCE",
                "evidence": f"{names[0]} = {short(dotted(value), 60)}",
            })

    def function(self, node, prefix, scope, parent_private, test_class, local):
        decorators = [dotted(d) for d in node.decorator_list]
        bare = [d.split("(", 1)[0] for d in decorators]
        is_async = isinstance(node, ast.AsyncFunctionDef)
        is_method = scope == "class"
        if scope == "function":
            kind = "async_function" if is_async else "function"
        elif is_method:
            kind = "async_method" if is_async else "method"
        else:
            kind = "async_function" if is_async else "function"
        role = ""
        if self.is_test_module and node.name.startswith("test") and (scope == "module" or (is_method and test_class)):
            role = "test"
        elif any(b.split(".")[-1] == "fixture" for b in bare):
            role = "fixture"
        elif any(b.split(".")[-1] in ("property", "cached_property") or b.endswith((".setter", ".getter", ".deleter")) for b in bare):
            role = "property"
        elif "classmethod" in bare:
            role = "classmethod"
        elif "staticmethod" in bare:
            role = "staticmethod"
        if scope == "module" and any(b in CLI_DECORATORS or b.endswith((".command", ".group")) for b in bare):
            self.entrypoints.append({
                "kind": "cli_command", "name": node.name, "target": f"{self.module}:{node.name}",
                "path": self.rp, "line": node.lineno, "certainty": "INFERENCE",
                "evidence": "@" + next(d for d, b in zip(decorators, bare) if b in CLI_DECORATORS or b.endswith((".command", ".group"))),
            })
        qual = prefix + node.name
        vis = self.visibility(node.name, scope == "module", parent_private, local)
        doc = "present" if ast.get_docstring(node) else "missing"
        self.add(node, qual, kind, role, vis, signature(node), decorators, doc,
                 annotation_status(node, is_method, bare))
        self.body(node.body, qual + ".<locals>.", "function", True, False, True)

    def klass(self, node, prefix, scope, parent_private, local):
        decorators = [dotted(d) for d in node.decorator_list]
        bases = [dotted(b) for b in node.bases] + [f"{k.arg}={dotted(k.value)}" if k.arg else "**" + dotted(k.value) for k in node.keywords]
        is_test_class = self.is_test_module and (
            node.name.startswith("Test") or any(b.split(".")[-1].endswith("TestCase") for b in bases)
        )
        qual = prefix + node.name
        vis = self.visibility(node.name, scope == "module", parent_private, local)
        doc = "present" if ast.get_docstring(node) else "missing"
        self.add(node, qual, "class", "test_class" if is_test_class else "", vis,
                 "(" + ", ".join(short(b, 60) for b in bases) + ")", decorators, doc, "")
        self.body(node.body, qual + ".", "class", vis[0] != "public", is_test_class, local)


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

OUTPUT_BASES = ["inventory", "entrypoints", "dependencies", "symbol_index", "module_index", "unreviewed"]


def write_csv(out, base, cols, rows):
    """Write rows to <base>.csv, or to <base>.partNN.csv when over the limit.
    Returns the file names written."""
    own = re.compile(r"^" + re.escape(base) + r"(\.part\d+)?\.csv$")
    for old in sorted(out.iterdir()):
        if own.match(old.name) and old.is_file():
            old.unlink()
    chunks = [rows[i:i + CHUNK_ROWS] for i in range(0, len(rows), CHUNK_ROWS)] or [[]]
    names = []
    for n, chunk in enumerate(chunks, 1):
        name = f"{base}.csv" if len(chunks) == 1 else f"{base}.part{n:02d}.csv"
        with open(out / name, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
            w.writeheader()
            w.writerows(chunk)
        names.append(name)
    return names


def share(n, d):
    return f"{n / d:.2f}" if d else ""


def module_counts(rows):
    c = {k: 0 for k in ("items", "public", "private", "classes", "functions", "methods",
                        "constants", "tests", "fixtures", "annotated", "annotatable",
                        "documented", "documentable")}
    for r in rows:
        if r["kind"] == "main_block":
            continue
        c["items"] += 1
        c["public" if r["visibility"] == "public" else "private"] += 1
        k = r["kind"]
        if k == "class":
            c["classes"] += 1
        elif k in ("function", "async_function"):
            c["functions"] += 1
        elif k in ("method", "async_method"):
            c["methods"] += 1
        elif k == "constant":
            c["constants"] += 1
        if r["role"] == "test":
            c["tests"] += 1
        if r["role"] == "fixture":
            c["fixtures"] += 1
        if k in ("function", "async_function", "method", "async_method"):
            c["annotatable"] += 1
            c["annotated"] += r["annotations"] == "full"
        if r["docstring"] in ("present", "missing"):
            c["documentable"] += 1
            c["documented"] += r["docstring"] == "present"
    return c


def register_packages(packages, path, root, mrow, rows):
    """Attach a module to every enclosing regular package (dir with __init__.py)."""
    for d in package_dirs(path, root):
        packages.setdefault(rel(d, root) if d != root else ".", []).append((mrow, rows))


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="inventory.py",
        description=__doc__.split("\n\n", 1)[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--root", default=".", help="checkout to inventory (default: .)")
    ap.add_argument("--out", metavar="DIR",
                    help="directory to write the CSVs into (created if missing; this "
                         "script's own earlier CSVs there are replaced). Without it only "
                         "the summary is printed.")
    ap.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                    help="skip files/directories whose path relative to --root matches GLOB "
                         "(fnmatch, repeatable), e.g. 'gen' or 'src/*/generated'. Skipped by "
                         "default: hidden (.*) and _* directories, node_modules, vendor, "
                         "target, dist, build, testdata, venv, site-packages, htmlcov, "
                         "*.egg-info, and any directory holding pyvenv.cfg")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        ap.error(f"--root {args.root!r} is not a directory")
    out = None
    if args.out:
        out = Path(args.out).resolve()
        if out.exists() and not out.is_dir():
            ap.error(f"--out {args.out!r} exists and is not a directory")

    files, skipped = walk(root, args.exclude, out)
    proj = Project()
    for rp, reason, detail in skipped:
        proj.unreviewed.append((rp, reason, detail))

    # Config first so source roots are known before naming modules.
    for p in files:
        rp = rel(p, root)
        name = p.name
        reader = None
        if name == "pyproject.toml":
            reader = read_pyproject
        elif name == "setup.cfg":
            reader = read_setup_cfg
        elif name in ("tox.ini", "pytest.ini"):
            reader = read_ini_harness
        elif REQ_FILE_RE.match(name):
            reader = read_requirements
        if reader is None:
            continue
        try:
            reader(proj, p, root)
        except UnicodeDecodeError as exc:
            proj.unreviewed.append((rp, "unreadable", f"not UTF-8 ({exc.reason} at byte {exc.start})"))
        except OSError as exc:
            proj.unreviewed.append((rp, "unreadable", exc.strerror or str(exc)))
    if is_dir(root / "src") and not is_file(root / "src" / "__init__.py"):
        proj.source_roots.setdefault("src", "src/ layout (convention)")

    inventory, symbols, modules, packages = [], [], [], {}
    for p in files:
        rp = rel(p, root)
        try:
            data = p.read_bytes()
        except OSError as exc:
            proj.unreviewed.append((rp, "unreadable", exc.strerror or str(exc)))
            continue
        ftype = file_type(rp)
        binary = b"\0" in data[:8192]
        row = {"directory": rel(p.parent, root) if p.parent != root else ".", "path": rp,
               "type": ftype, "lines": "" if binary else count_lines(data), "summary": ""}
        inventory.append(row)
        if not rp.endswith(".py"):
            continue

        mod, basis = module_name(p, root, proj.source_roots)
        is_test = is_test_path(rp)
        mrow = {"kind": "module", "name": mod, "path": rp, "role": "test" if is_test else "source",
                "name_basis": basis if basis != "file" else "file (INFERENCE)",
                "lines": row["lines"], "parse": "ok", "has_all": "", "has_main_block": ""}
        try:
            tree = ast.parse(data, filename=rp)
        except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
            line = getattr(exc, "lineno", None)
            detail = f"{type(exc).__name__}: {getattr(exc, 'msg', None) or exc}" + (f" (line {line})" if line else "")
            proj.unreviewed.append((rp, "parse error", detail))
            mrow["parse"] = "error"
            mrow.update({k: "" for k in MODULE_COLS if k not in mrow})
            modules.append(mrow)
            register_packages(packages, p, root, mrow, [])
            continue
        doc = ast.get_docstring(tree)
        row["summary"] = short(doc.strip().splitlines()[0], 120) if doc and doc.strip() else ""
        if p.name == "setup.py":
            setup_py_entrypoints(proj, rp, tree)
        if p.name == "__main__.py" and mod:
            pkg = mod.rsplit(".", 1)[0] if mod.endswith(".__main__") else mod
            proj.entrypoints.append({
                "kind": "module_main", "name": pkg, "target": f"python -m {pkg}", "path": rp,
                "line": 1, "certainty": "exact" if basis != "file" else "INFERENCE",
                "evidence": "__main__.py",
            })
        if p.name == "conftest.py":
            proj.entrypoints.append({
                "kind": "test_harness", "name": "conftest", "target": "", "path": rp, "line": 1,
                "certainty": "exact", "evidence": "conftest.py",
            })
        if p.name == "manage.py" and "DJANGO_SETTINGS_MODULE" in data.decode("utf-8", "replace"):
            proj.entrypoints.append({
                "kind": "cli_app", "name": "django manage.py", "target": f"python {rp}",
                "path": rp, "line": 1, "certainty": "INFERENCE", "evidence": "DJANGO_SETTINGS_MODULE",
            })
        private_mod = any(is_private_name(part) for part in mod.split("."))
        acct = Accountant(rp, mod, private_mod, is_test, tree)
        acct.run(tree)
        proj.entrypoints += acct.entrypoints
        symbols += acct.rows
        c = module_counts(acct.rows)
        mrow.update(c)
        mrow["annotated_share"] = share(c["annotated"], c["annotatable"])
        mrow["has_all"] = {"none": "no", "literal": "yes", "dynamic": "dynamic (INFERENCE)"}[acct.all_status]
        mrow["has_main_block"] = "yes" if acct.has_main else "no"
        modules.append(mrow)

        register_packages(packages, p, root, mrow, acct.rows)

    for pdir, members in packages.items():
        pkg_name, pkg_basis = module_name(root / pdir / "__init__.py", root, proj.source_roots)
        rows = [r for _, rs in members for r in rs]
        c = module_counts(rows)
        roles = {m["role"] for m, _ in members}
        failed = sum(1 for m, _ in members if m["parse"] == "error")
        prow = {"kind": "package", "name": pkg_name, "path": pdir,
                "role": roles.pop() if len(roles) == 1 else "mixed", "name_basis": pkg_basis,
                "parse": f"errors:{failed}" if failed else "ok",
                "lines": sum(m["lines"] or 0 for m, _ in members if m["lines"] != ""),
                "has_all": "", "has_main_block": "", **c}
        prow["annotated_share"] = share(c["annotated"], c["annotatable"])
        modules.append(prow)
    symbols.sort(key=lambda r: (r["path"], r["line"], r["_col"], r["qualname"]))
    modules.sort(key=lambda r: (r["path"], r["kind"]))
    entrypoints = sorted(proj.entrypoints, key=lambda r: (r["kind"], r["path"], str(r["line"]), r["name"]))
    dependencies = sorted(proj.dependencies, key=lambda r: (r["path"], r["source"], r["group"], r["requirement"]))
    unreviewed = [dict(zip(UNREVIEWED_COLS, u)) for u in sorted(set(proj.unreviewed))]
    parse_failures = [u for u in unreviewed if u["reason"] in ("parse error", "unparsed config", "unreadable")]

    written = []
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        for base, cols, rows in (
            ("inventory", INVENTORY_COLS, inventory),
            ("entrypoints", ENTRY_COLS, entrypoints),
            ("dependencies", DEP_COLS, dependencies),
            ("symbol_index", SYMBOL_COLS, symbols),
            ("module_index", MODULE_COLS, modules),
            ("unreviewed", UNREVIEWED_COLS, unreviewed),
        ):
            written += write_csv(out, base, cols, rows)

    # Summary ---------------------------------------------------------------
    p = print
    p(f"# Python inventory: {args.root}")
    p()
    for path, key, val in sorted(set(proj.meta)):
        p(f"- {path}: {key} = {val}")
    if proj.source_roots:
        p("- source roots: " + "; ".join(f"{k} ({v})" for k, v in sorted(proj.source_roots.items())))
    types = {}
    for r in inventory:
        types[r["type"]] = types.get(r["type"], 0) + 1
    p(f"- files: {len(inventory)} (" + ", ".join(f"{k} {v}" for k, v in sorted(types.items())) + ")")
    tops = {}
    for r in inventory:
        top = r["path"].split("/", 1)[0] if "/" in r["path"] else "."
        tops[top] = tops.get(top, 0) + 1
    p("- files by top-level directory: " + ", ".join(f"{k} {v}" for k, v in sorted(tops.items())))
    mods = [m for m in modules if m["kind"] == "module"]
    p(f"- python modules: {len(mods)} ({sum(1 for m in mods if m['role'] == 'test')} test), "
      f"packages: {sum(1 for m in modules if m['kind'] == 'package')}")
    ek = {}
    for e in entrypoints:
        ek[e["kind"]] = ek.get(e["kind"], 0) + 1
    p(f"- entrypoints: {len(entrypoints)}" + (" (" + ", ".join(f"{k} {v}" for k, v in sorted(ek.items())) + ")" if ek else ""))
    p(f"- dependencies declared: {len(dependencies)}")
    c = module_counts(symbols)
    p(f"- symbols: {c['items']} (public {c['public']}, private/local {c['private']}; classes {c['classes']}, "
      f"functions {c['functions']}, methods {c['methods']}, constants {c['constants']}, tests {c['tests']}, "
      f"fixtures {c['fixtures']}); fully annotated {c['annotated']}/{c['annotatable']}; "
      f"docstrings {c['documented']}/{c['documentable']}")
    p(f"- unreviewed: {len(unreviewed)} ({len(parse_failures)} unreadable/unparsed)")
    for u in unreviewed:
        p(f"  - {u['path']}: {u['reason']}: {u['detail']}")
    p("- callers/callees: left blank (not derivable from a per-file AST; INFERENCE if filled)")
    if written:
        p(f"- wrote to {args.out}: " + ", ".join(written))
    else:
        p("- no CSVs written (pass --out DIR)")
    return 1 if parse_failures else 0


if __name__ == "__main__":
    sys.exit(main())

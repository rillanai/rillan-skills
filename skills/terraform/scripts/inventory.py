#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Mechanical inventory of a Terraform/OpenTofu checkout for terraform/audit.md.

Walks --root (see "Discovery" below), lexes every `.tf`
file with a block-level HCL lexer (comments, quoted strings with escapes and
${...}/%{...} templates, heredocs, nested braces), and extracts top-level block
headers plus the specific attributes an audit inventory needs. It does not
evaluate expressions: values are reported as their literal source text.

Directories that contain `.tf` files are modules. A module is a root when it
declares a backend or `cloud` block (EVIDENCE), a child when a local `module`
source in the checkout resolves to it (EVIDENCE), and otherwise a root by
INFERENCE (nothing in the checkout calls it). Remote module sources are never
fetched; their internals are not counted.

Writes a summary to stdout. With --out DIR it also writes these CSVs:

  files.csv         path,kind  (every file; kind tf, tf_json, tfvars,
                    tfvars_json, tftest, tfbackend, lock, tfstate, hcl, other,
                    or skipped:<default|exclude|dash|symlink> for a skipped
                    path)
  modules.csv       one row per module directory: role, role_basis,
                    role_confidence, module addresses, callers, backend,
                    required_version, lock file, parse_complete, block
                    counts (blank when parse_complete is false: a file in
                    the directory could not be read or parsed)
  backends.csv      dir,type,file,line,settings  (one row per backend/cloud
                    block, plus `none_declared` for roots without one;
                    credential and key settings are redacted)
  providers.csv     dir,kind,name,source,constraint,alias,locked_version,file,line
                    kind: required (required_providers), config (provider
                    block), lock (.terraform.lock.hcl entry)
  blocks.csv        dir,file,line,block,type,name,details  (every top-level
                    block; details are sorted key=value pairs)
  module_calls.csv  caller_dir,name,source,source_type,version,pin,
                    resolved_dir,count_or_for_each,file,line  (call graph)
  resource_index.csv  the Phase 2 artifact, header exactly as audit.md
                      (ending root_module,file,line evidence columns)
  module_index.csv    the Phase 2 artifact, header exactly as audit.md
                      (`purpose` is left blank for the auditor; root_module
                      names the root the address is relative to, and
                      file,line locate the module block)
  errors.csv        file,line,message  (files that could not be read or
                    parsed, unreadable directories, and blocks in a form the
                    script does not parse; all UNREVIEWED)
  fmt_check.csv     path  (only with --validate: files `fmt -check` flags)

A CSV with more than 500 rows is split into `<name>.partNN.csv` chunks
(part01, part02, ...), each with the header. An existing --out is reused: the
files above and their chunks are replaced (fmt_check is removed when
--validate is not given) and nothing else there is touched.

resource_index.csv has one row per block per module address it is reachable
at (a child module called twice yields two rows); module_path is `root` for
blocks in a root module and blank when no root reaches the module.
dependencies_top lists only references that resolve to a resource or data
block declared in the same module directory.

Discovery skips hidden directories (any name starting with `.`, which covers
.git, .terraform and agent worktrees under .claude/), node_modules, vendor,
target, dist, build and __pycache__, Go's ignored trees (testdata and names
starting with `_`), every path matching an --exclude glob, names starting
with `-` (a name like that could be taken for a tool flag), and directory
symlinks (not followed; reported as UNREVIEWED).
Hidden files such as .terraform.lock.hcl are still read. Skipped paths are
listed in files.csv and summarized on stdout.

--validate runs `terraform fmt -check` (or `tofu` when terraform is absent)
on exactly the discovered .tf, .tfvars and .tftest.hcl files, one invocation
per directory with absolute paths, so skipped paths are never read. It is
read-only and offline and writes nothing;
`terraform validate` (which needs init), init, plan and apply are never run.

Exit codes: 0 success; 1 inventory written but something is UNREVIEWED (see
errors.csv) or `fmt -check` flagged files; 2 usage error; 3 --validate given and neither
terraform nor tofu is on PATH.
"""

import argparse
import csv
import fnmatch
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

# Default discovery skips (AGENTS.md): hidden directories plus vendored and
# build trees.
SKIP_DIRS = {"node_modules", "vendor", "target", "dist", "build", "__pycache__", "testdata"}
# HCL identifiers are Unicode ID_Start/ID_Continue plus `-`; \w approximates it.
IDENT_START = re.compile(r"[^\W\d]")
IDENT = re.compile(r"[^\W\d][\w-]*")
ASCII_PUNCT = set("!%&*+-./:<=>?[]()^|,~@;'`\\$")
NUMBER = re.compile(r"[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?")
HEREDOC = re.compile(r"<<(-?)([A-Za-z_][A-Za-z0-9_-]*)[ \t]*\r?\n")
OPERATORS = ("...", "==", "!=", "<=", ">=", "=>", "&&", "||", "::")
# Backend settings whose value is a credential or key material: exact names
# (encryption_key and sse_customer_key are raw keys; conn_str and http_auth
# embed credentials), then name fragments. Non-secret settings such as S3
# `key`, `kms_key_id` and GCS `kms_encryption_key` match neither.
SECRET_NAMES = {
    "access_key", "secret_key", "token", "password", "secret", "sas_token", "client_secret",
    "client_certificate", "client_certificate_password", "private_key", "client_private_key",
    "encryption_key", "sse_customer_key", "conn_str", "http_auth", "credentials", "access_token",
    "session_token",
}
SECRET_FRAGMENT = re.compile(r"(password|secret|token|private_key|credentials$|sas_token)", re.I)
EXACT_VERSION = re.compile(r"^\s*=?\s*v?\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?\s*$")
GIT_SHA = re.compile(r"^[0-9a-f]{40}$")
REGISTRY_PART = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]*$")
PUBLIC_REGISTRIES = {"registry.terraform.io", "registry.opentofu.org"}
MODULE_META = {"source", "version", "count", "for_each", "providers", "depends_on"}
LIFECYCLE_RULES = ("create_before_destroy", "prevent_destroy", "ignore_changes", "replace_triggered_by")

OPENERS = {"(": ")", "[": "]", "{": "}", "TPL_OPEN": "TPL_CLOSE", "STR_START": "STR_END"}
CLOSERS = {")", "]", "}", "TPL_CLOSE", "STR_END"}


class ParseError(Exception):
    def __init__(self, line, message):
        super().__init__(message)
        self.line = line
        self.message = message


class Tok:
    __slots__ = ("kind", "value", "line", "start", "end")

    def __init__(self, kind, value, line, start, end):
        self.kind = kind
        self.value = value
        self.line = line
        self.start = start
        self.end = end

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"Tok({self.kind!r}, {self.value!r}, {self.line})"


# ---------------------------------------------------------------------------
# Lexer


def lex(text):
    """Tokenize HCL native syntax.

    Kinds: NL, IDENT, NUMBER, OP (punctuation/operators; value is the text),
    STR_START (`"` or heredoc opener), STR_LIT (literal template text),
    STR_END, TPL_OPEN (`${` or `%{`), TPL_CLOSE. Braces inside a template
    interpolation are ordinary OP tokens, so nesting stays balanced.
    """
    toks = []
    n = len(text)
    i = 0
    line = 1
    # Mode stack entries: ("expr",) | ("interp", depth) | ("quoted", start_line)
    # | ("heredoc", marker, start_line).
    stack = [("expr",)]
    lit = []
    lit_start = 0
    at_line_start = False

    def flush_lit(pos):
        nonlocal lit
        if lit:
            toks.append(Tok("STR_LIT", "".join(lit), line, lit_start, pos))
            lit = []

    while i < n:
        mode = stack[-1]
        kind = mode[0]
        c = text[i]
        if kind in ("expr", "interp"):
            if c == "\n":
                toks.append(Tok("NL", "\n", line, i, i + 1))
                line += 1
                i += 1
            elif c in " \t\r\f﻿":
                i += 1
            elif c == "#" or text.startswith("//", i):
                j = text.find("\n", i)
                i = n if j < 0 else j
            elif text.startswith("/*", i):
                j = text.find("*/", i + 2)
                if j < 0:
                    raise ParseError(line, "unterminated /* comment")
                line += text.count("\n", i, j)
                i = j + 2
            elif c == '"':
                toks.append(Tok("STR_START", '"', line, i, i + 1))
                stack.append(("quoted", line))
                i += 1
                lit_start = i
            elif text.startswith("<<", i):
                m = HEREDOC.match(text, i)
                if not m:
                    raise ParseError(line, "malformed heredoc opener")
                toks.append(Tok("STR_START", m.group(0).strip(), line, i, m.end()))
                stack.append(("heredoc", m.group(2), line))
                line += 1
                i = m.end()
                lit_start = i
                at_line_start = True
            elif c == "{":
                toks.append(Tok("OP", "{", line, i, i + 1))
                if kind == "interp":
                    stack[-1] = ("interp", mode[1] + 1)
                i += 1
            elif c == "}":
                if kind == "interp" and mode[1] == 0:
                    toks.append(Tok("TPL_CLOSE", "}", line, i, i + 1))
                    stack.pop()
                    i += 1
                    lit_start = i
                    at_line_start = False
                else:
                    toks.append(Tok("OP", "}", line, i, i + 1))
                    if kind == "interp":
                        stack[-1] = ("interp", mode[1] - 1)
                    i += 1
            elif IDENT_START.match(c):
                m = IDENT.match(text, i)
                toks.append(Tok("IDENT", m.group(0), line, i, m.end()))
                i = m.end()
            elif "0" <= c <= "9":
                m = NUMBER.match(text, i)
                toks.append(Tok("NUMBER", m.group(0), line, i, m.end()))
                i = m.end()
            elif c not in ASCII_PUNCT:
                raise ParseError(line, f"unexpected character {c!r} (U+{ord(c):04X})")
            else:
                for op in OPERATORS:
                    if text.startswith(op, i):
                        break
                else:
                    op = c
                toks.append(Tok("OP", op, line, i, i + len(op)))
                i += len(op)
            continue

        # Template text: quoted string or heredoc body.
        if kind == "heredoc" and at_line_start:
            j = text.find("\n", i)
            row = text[i:] if j < 0 else text[i:j]
            if row.strip() == mode[1]:
                flush_lit(i)
                end = n if j < 0 else j
                toks.append(Tok("STR_END", mode[1], line, i, end))
                stack.pop()
                i = end
                continue
            at_line_start = False
        if text.startswith("$${", i) or text.startswith("%%{", i):
            lit.append(text[i + 1 : i + 3])
            i += 3
        elif text.startswith("${", i) or text.startswith("%{", i):
            flush_lit(i)
            toks.append(Tok("TPL_OPEN", text[i : i + 2], line, i, i + 2))
            stack.append(("interp", 0))
            i += 2
        elif kind == "quoted" and c == "\\":
            esc = text[i + 1 : i + 2]
            lit.append({"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}.get(esc, "\\" + esc))
            i += 2
        elif kind == "quoted" and c == '"':
            flush_lit(i)
            toks.append(Tok("STR_END", '"', line, i, i + 1))
            stack.pop()
            i += 1
        elif kind == "quoted" and c == "\n":
            raise ParseError(mode[1], "unterminated quoted string")
        else:
            if not lit:
                lit_start = i
            lit.append(c)
            if c == "\n":
                line += 1
                at_line_start = True
            i += 1

    mode = stack[-1]
    if mode[0] == "quoted":
        raise ParseError(mode[1], "unterminated quoted string")
    if mode[0] == "heredoc":
        raise ParseError(mode[2], f"unterminated heredoc <<{mode[1]}")
    if mode[0] == "interp":
        raise ParseError(line, "unterminated template interpolation")
    return toks


# ---------------------------------------------------------------------------
# Parser (structure only; expressions stay as token spans)


class Attr:
    __slots__ = ("name", "toks", "line")

    def __init__(self, name, toks, line):
        self.name = name
        self.toks = toks
        self.line = line


class Block:
    __slots__ = ("type", "labels", "attrs", "blocks", "line", "toks")

    def __init__(self, type_, labels, line):
        self.type = type_
        self.labels = labels
        self.attrs = {}
        self.blocks = []
        self.line = line
        self.toks = []

    def sub(self, type_):
        return [b for b in self.blocks if b.type == type_]


def parse_body(toks, i, closing):
    """Parse body items from toks[i]; stop at a `}` when closing is true.
    Returns (attrs, blocks, index-after)."""
    attrs = {}
    blocks = []
    n = len(toks)
    while True:
        while i < n and toks[i].kind == "NL":
            i += 1
        if i >= n:
            if closing:
                raise ParseError(toks[-1].line if toks else 1, "unexpected end of file: missing }")
            return attrs, blocks, i
        t = toks[i]
        if t.kind == "OP" and t.value == "}":
            if closing:
                return attrs, blocks, i + 1
            raise ParseError(t.line, "unexpected }")
        if t.kind != "IDENT":
            raise ParseError(t.line, f"expected attribute or block name, found {t.value!r}")
        name = t.value
        i += 1
        if i < n and toks[i].kind == "OP" and toks[i].value == "=":
            i += 1
            start = i
            depth = []
            while i < n:
                k = toks[i]
                key = k.kind if k.kind != "OP" else k.value
                if not depth and (k.kind == "NL" or key == "}"):
                    break
                if key in OPENERS:
                    depth.append(OPENERS[key])
                elif key in CLOSERS:
                    if not depth or depth[-1] != key:
                        raise ParseError(k.line, f"unbalanced {k.value!r}")
                    depth.pop()
                i += 1
            if depth:
                raise ParseError(t.line, f"unterminated expression for {name}")
            if start == i:
                raise ParseError(t.line, f"missing value for {name}")
            attrs[name] = Attr(name, toks[start:i], t.line)
            continue
        labels = []
        while i < n:
            k = toks[i]
            if k.kind == "IDENT":
                labels.append(k.value)
                i += 1
            elif k.kind == "STR_START" and k.value == '"':
                j = i + 1
                parts = []
                while j < n and toks[j].kind == "STR_LIT":
                    parts.append(toks[j].value)
                    j += 1
                if j >= n or toks[j].kind != "STR_END":
                    raise ParseError(k.line, "block label must be a literal string")
                labels.append("".join(parts))
                i = j + 1
            else:
                break
        if i >= n or not (toks[i].kind == "OP" and toks[i].value == "{"):
            raise ParseError(t.line, f"expected {{ after block {name}")
        blk = Block(name, labels, t.line)
        body_start = i + 1
        blk.attrs, blk.blocks, i = parse_body(toks, i + 1, True)
        blk.toks = toks[body_start : i - 1]
        blocks.append(blk)


def parse_file(text):
    toks = lex(text)
    _, blocks, _ = parse_body(toks, 0, False)
    return blocks


# ---------------------------------------------------------------------------
# Expression helpers


def raw(attr, text):
    """Literal source text of an attribute value, line breaks collapsed."""
    if attr is None or not attr.toks:
        return ""
    s = text[attr.toks[0].start : attr.toks[-1].end]
    return re.sub(r"\s*\n\s*", " ", s).strip()


def literal(attr):
    """The value of a plain string or bare-word expression, else None."""
    if attr is None:
        return None
    ts = attr.toks
    if len(ts) >= 2 and ts[0].kind == "STR_START" and ts[0].value == '"' and ts[-1].kind == "STR_END":
        mid = ts[1:-1]
        if all(t.kind == "STR_LIT" for t in mid):
            return "".join(t.value for t in mid)
        return None
    if len(ts) == 1 and ts[0].kind in ("IDENT", "NUMBER"):
        return ts[0].value
    return None


def value(attr, text):
    lit = literal(attr)
    return lit if lit is not None else raw(attr, text)


def is_object(attr):
    return attr is not None and bool(attr.toks) and attr.toks[0].kind == "OP" and attr.toks[0].value == "{"


def object_items(attr):
    """Shallow parse of an object constructor `{ key = value, "key": value }`.

    Keys may be identifiers or literal strings, separated from values by `=`
    or `:`, and items by newlines or commas. Returns {key: Attr}, or None when
    the value is not an object or uses a form this parser does not handle
    (computed keys such as `(var.k) = ...`)."""
    if not is_object(attr):
        return None
    ts = attr.toks
    if ts[-1].kind != "OP" or ts[-1].value != "}":
        return None
    items = {}
    i = 1
    end = len(ts) - 1
    while True:
        while i < end and (ts[i].kind == "NL" or (ts[i].kind == "OP" and ts[i].value == ",")):
            i += 1
        if i >= end:
            return items
        t = ts[i]
        if t.kind == "IDENT":
            key = t.value
            i += 1
        elif t.kind == "STR_START" and t.value == '"':
            j = i + 1
            parts = []
            while j < end and ts[j].kind == "STR_LIT":
                parts.append(ts[j].value)
                j += 1
            if j >= end or ts[j].kind != "STR_END":
                return None
            key = "".join(parts)
            i = j + 1
        else:
            return None
        if i >= end or ts[i].kind != "OP" or ts[i].value not in ("=", ":"):
            return None
        i += 1
        first = i
        depth = []
        while i < end:
            k = ts[i]
            sym = k.kind if k.kind != "OP" else k.value
            if not depth and (k.kind == "NL" or sym == ","):
                break
            if sym in OPENERS:
                depth.append(OPENERS[sym])
            elif sym in CLOSERS:
                if not depth or depth[-1] != sym:
                    return None
                depth.pop()
            i += 1
        if depth or first == i:
            return None
        items[key] = Attr(key, ts[first:i], t.line)


def traversals(toks):
    """Yield root traversals as tuples of names, e.g. ('data','aws_ami','x')."""
    n = len(toks)
    for i, t in enumerate(toks):
        if t.kind != "IDENT":
            continue
        if i > 0 and toks[i - 1].kind == "OP" and toks[i - 1].value in (".", "::"):
            continue
        parts = [t.value]
        j = i + 1
        while j + 1 < n and toks[j].kind == "OP" and toks[j].value == "." and toks[j + 1].kind == "IDENT":
            parts.append(toks[j + 1].value)
            j += 2
        if len(parts) > 1:
            yield tuple(parts)


def implied_provider(rtype):
    return rtype.split("_", 1)[0]


def classify_source(src):
    """Return (source_type, registry_host) for a module source string."""
    s = src.strip()
    if s in (".", "..") or s.startswith(("./", "../", ".\\", "..\\")):
        return "local"
    if s.startswith(("git::", "git@")) or re.match(r"^(github\.com|bitbucket\.org)/", s):
        return "git"
    if re.match(r"^[a-z0-9]+::", s) or s.startswith(("http://", "https://", "/")):
        if re.match(r"^https?://", s) and re.search(r"\.git($|[/?])", s):
            return "git"
        return "other"
    base = s.split("//", 1)[0].split("?", 1)[0]
    parts = base.split("/")
    if len(parts) == 3 and all(REGISTRY_PART.match(p) for p in parts):
        return "public_registry"
    if len(parts) == 4 and all(REGISTRY_PART.match(p) for p in parts[1:]) and re.match(r"^[A-Za-z0-9.-]+(:\d+)?$", parts[0]):
        return "public_registry" if parts[0].lower() in PUBLIC_REGISTRIES else "private_registry"
    return "other"


def pin_of(source_type, src, version):
    if source_type == "local":
        return ""
    if source_type in ("public_registry", "private_registry"):
        if not version:
            return "none"
        return "exact" if EXACT_VERSION.match(version) else "constraint"
    m = re.search(r"[?&]ref=([^&]+)", src)
    if m:
        return "exact" if GIT_SHA.match(m.group(1)) else "ref"
    return "none"


# ---------------------------------------------------------------------------
# Inventory


def file_kind(name):
    low = name.lower()
    if low == ".terraform.lock.hcl":
        return "lock"
    for suffix, kind in (
        (".tf.json", "tf_json"),
        (".tfvars.json", "tfvars_json"),
        (".tftest.hcl", "tftest"),
        (".tftest.json", "tftest"),
        (".tfstate.backup", "tfstate"),
        (".tfstate", "tfstate"),
        (".tfbackend", "tfbackend"),
        (".tfvars", "tfvars"),
        (".tf", "tf"),
        (".hcl", "hcl"),
    ):
        if low.endswith(suffix):
            return kind
    return "other"


def rel(path, root):
    r = path.relative_to(root).as_posix()
    return r or "."


def walk(root, skip, excludes):
    """Every file under root, sorted, plus what discovery skipped.

    Skipped, as (path, reason): hidden directories and SKIP_DIRS (`default`),
    paths matching an --exclude glob relative to root (`exclude`), the --out
    directory (`out`), names starting with `-` (`dash`; a name like that
    could be taken for a tool flag), and directory symlinks (`symlink`; they
    are not followed). Directories that cannot be listed are returned as
    (path, message) errors."""
    out, skipped, errors = [], [], []

    def excluded(r):
        return any(fnmatch.fnmatchcase(r, g) for g in excludes)

    def onerror(exc):
        where = Path(exc.filename) if exc.filename else root
        try:
            r = rel(where, root)
        except ValueError:
            r = str(where)
        errors.append((r if r.endswith("/") else r + "/", f"UNREVIEWED: unreadable directory: {exc.strerror or exc}"))

    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror):
        d = Path(dirpath)
        keep = []
        for x in sorted(dirnames):
            r = rel(d / x, root)
            if (d / x).resolve() in skip:
                skipped.append((r + "/", "out"))
            elif x.startswith((".", "_")) or x in SKIP_DIRS:
                skipped.append((r + "/", "default"))
            elif excluded(r):
                skipped.append((r + "/", "exclude"))
            elif x.startswith("-"):
                skipped.append((r + "/", "dash"))
            elif (d / x).is_symlink():
                skipped.append((r + "/", "symlink"))
            else:
                keep.append(x)
        dirnames[:] = keep
        for f in filenames:
            r = rel(d / f, root)
            if excluded(r):
                skipped.append((r, "exclude"))
            elif f.startswith("-"):
                skipped.append((r, "dash"))
            else:
                out.append(d / f)
    return sorted(out, key=lambda p: rel(p, root)), sorted(skipped), sorted(errors)


class Module:
    def __init__(self, d):
        self.dir = d
        self.tf_files = 0
        self.required_version = []
        self.backends = []  # (type, file, line, settings)
        self.required = []  # provider rows
        self.configs = []
        self.locks = []
        self.blocks = []  # (file, line, block, type, name, details)
        self.resources = []  # (kind, type, name, provider, count_or_for_each, lifecycle, refs, file, line)
        self.calls = []  # dicts
        self.counts = defaultdict(int)
        self.lock_file = False
        self.callers = set()
        self.role = ""
        self.basis = ""
        self.confidence = ""
        self.addresses = []
        self.reach = set()  # (root dir, module address)
        self.notes = []  # (file, line, message): block-level UNREVIEWED notes
        self.complete = True  # every .tf file in the directory was read and parsed


def is_secret(name):
    return name.lower() in SECRET_NAMES or bool(SECRET_FRAGMENT.search(name))


def settings_of(block, text, prefix=""):
    out = []
    for k in sorted(block.attrs):
        v = "<redacted>" if is_secret(k) else value(block.attrs[k], text)
        out.append(f"{prefix}{k}={v}")
    for sub in block.blocks:
        out.extend(settings_of(sub, text, f"{prefix}{sub.type}."))
    return out


def details(pairs):
    return "; ".join(f"{k}={v}" for k, v in pairs if v != "")


def flag(b):
    return "true" if b else "false"


def inventory_file(mod, fpath, frel, text):
    blocks = parse_file(text)
    for b in blocks:
        name0 = b.labels[0] if b.labels else ""
        name1 = b.labels[1] if len(b.labels) > 1 else ""
        typ, name, det = "", "", []
        mod.counts[b.type] += 1
        if b.type in ("resource", "data") or (b.type == "ephemeral"):
            typ, name = name0, name1
            cfe = ""
            for meta in ("count", "for_each"):
                if meta in b.attrs:
                    cfe = f"{meta} = {raw(b.attrs[meta], text)}"
            lc = b.sub("lifecycle")
            rules = []
            for l in lc:
                for r in LIFECYCLE_RULES:
                    if r in l.attrs:
                        v = raw(l.attrs[r], text)
                        if v != "false":
                            rules.append(f"{r}={v}")
            prov = value(b.attrs.get("provider"), text) if "provider" in b.attrs else implied_provider(typ)
            det = [
                ("count_or_for_each", cfe),
                ("lifecycle", flag(bool(lc))),
                ("prevent_destroy", flag(any(r.startswith("prevent_destroy=") for r in rules))),
                ("provider", prov),
            ]
            mod.resources.append((b.type, typ, name, prov, cfe, "; ".join(rules), b.toks, frel, b.line))
        elif b.type == "module":
            name = name0
            src = value(b.attrs.get("source"), text)
            ver = value(b.attrs.get("version"), text) if "version" in b.attrs else ""
            st = classify_source(src) if src else "other"
            cfe = ""
            for meta in ("count", "for_each"):
                if meta in b.attrs:
                    cfe = f"{meta} = {raw(b.attrs[meta], text)}"
            inputs = len([k for k in b.attrs if k not in MODULE_META])
            pin = pin_of(st, src, ver)
            mod.calls.append(dict(name=name, source=src, source_type=st, version=ver, pin=pin, cfe=cfe,
                                  inputs=inputs, file=frel, line=b.line, resolved=""))
            det = [("source", src), ("source_type", st), ("version", ver), ("pin", pin), ("count_or_for_each", cfe),
                   ("providers", flag("providers" in b.attrs))]
        elif b.type == "variable":
            name = name0
            det = [
                ("type", raw(b.attrs.get("type"), text)),
                ("default", flag("default" in b.attrs)),
                ("sensitive", value(b.attrs.get("sensitive"), text) if "sensitive" in b.attrs else "false"),
                ("validation", str(len(b.sub("validation")))),
            ]
            if "nullable" in b.attrs:
                det.append(("nullable", value(b.attrs["nullable"], text)))
            if "ephemeral" in b.attrs:
                det.append(("ephemeral", value(b.attrs["ephemeral"], text)))
        elif b.type == "output":
            name = name0
            det = [("sensitive", value(b.attrs.get("sensitive"), text) if "sensitive" in b.attrs else "false")]
            if "ephemeral" in b.attrs:
                det.append(("ephemeral", value(b.attrs["ephemeral"], text)))
        elif b.type == "locals":
            det = [("names", ";".join(sorted(b.attrs)))]
            mod.counts["local_values"] += len(b.attrs)
        elif b.type == "provider":
            name = name0
            alias = value(b.attrs.get("alias"), text) if "alias" in b.attrs else ""
            det = [("alias", alias)]
            mod.configs.append((name, alias, frel, b.line))
        elif b.type == "moved":
            det = [("from", raw(b.attrs.get("from"), text)), ("to", raw(b.attrs.get("to"), text))]
        elif b.type == "import":
            det = [("to", raw(b.attrs.get("to"), text)), ("id", raw(b.attrs.get("id"), text)),
                   ("for_each", raw(b.attrs.get("for_each"), text))]
        elif b.type == "removed":
            lc = b.sub("lifecycle")
            det = [("from", raw(b.attrs.get("from"), text)),
                   ("destroy", raw(lc[0].attrs.get("destroy"), text) if lc else "")]
        elif b.type == "terraform":
            if "required_version" in b.attrs:
                rv = value(b.attrs["required_version"], text)
                mod.required_version.append(rv)
                det.append(("required_version", rv))
            for be in b.sub("backend"):
                btype = be.labels[0] if be.labels else ""
                mod.backends.append((btype, frel, be.line, "; ".join(settings_of(be, text))))
                det.append(("backend", btype))
            for cl in b.sub("cloud"):
                mod.backends.append(("cloud", frel, cl.line, "; ".join(settings_of(cl, text))))
                det.append(("backend", "cloud"))
            names = []
            for rp in b.sub("required_providers"):
                for pname in sorted(rp.attrs):
                    a = rp.attrs[pname]
                    obj = object_items(a)
                    src, ver, aliases = "", "", ""
                    if obj is not None:
                        src = value(obj.get("source"), text) if "source" in obj else ""
                        ver = value(obj.get("version"), text) if "version" in obj else ""
                        aliases = raw(obj.get("configuration_aliases"), text) if "configuration_aliases" in obj else ""
                    elif not is_object(a) and literal(a) is not None:
                        ver = literal(a)  # legacy `name = "constraint"` form
                    else:
                        mod.notes.append((frel, str(a.line), f"UNREVIEWED: required_providers.{pname} uses a form "
                                          "this script does not parse; read it by hand"))
                    mod.required.append((pname, src, ver, aliases, frel, a.line))
                    names.append(pname)
            if names:
                det.append(("required_providers", ";".join(names)))
        else:
            name = name0
            if len(b.labels) > 1:
                typ, name = name0, name1
        mod.blocks.append((frel, b.line, b.type, typ, name, details(det)))


def inventory_lock(mod, frel, text):
    for b in parse_file(text):
        if b.type == "provider" and b.labels:
            mod.locks.append((b.labels[0], value(b.attrs.get("constraints"), text) if "constraints" in b.attrs else "",
                              value(b.attrs.get("version"), text) if "version" in b.attrs else "", frel, b.line))


def build(root, skip, excludes):
    files, skipped, walk_errors = walk(root, skip, excludes)
    file_rows = []
    modules = {}
    errors = [(path, "", msg) for path, msg in walk_errors]
    locks = defaultdict(list)  # dir -> [(file, text)]; applied once modules are known
    for p in files:
        frel = rel(p, root)
        kind = file_kind(p.name)
        file_rows.append((frel, kind))
        if kind not in ("tf", "lock", "tf_json"):
            continue
        d = rel(p.parent, root)
        if kind == "tf_json":
            errors.append((frel, "", "UNREVIEWED: JSON configuration syntax is not inventoried; review by hand"))
            modules.setdefault(d, Module(d)).complete = False
            continue
        try:
            text = p.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as e:
            errors.append((frel, "", f"UNREVIEWED: unreadable: {e}"))
            if kind == "tf":
                mod = modules.setdefault(d, Module(d))
                mod.tf_files += 1
                mod.complete = False
            continue
        if kind == "lock":
            locks[d].append((frel, text))
            continue
        mod = modules.setdefault(d, Module(d))
        mod.tf_files += 1
        try:
            inventory_file(mod, p, frel, text)
        except ParseError as e:
            errors.append((frel, str(e.line), e.message))
            mod.complete = False
    for mod in modules.values():
        errors.extend(mod.notes)
    for d, items in sorted(locks.items()):
        if d not in modules:
            continue
        mod = modules[d]
        mod.lock_file = True
        for frel, text in items:
            try:
                inventory_lock(mod, frel, text)
            except ParseError as e:
                errors.append((frel, str(e.line), e.message))
    return file_rows, modules, errors, skipped


def resolve_calls(modules, root):
    edges = defaultdict(list)  # caller dir -> [(name, callee dir)]
    for d in sorted(modules):
        mod = modules[d]
        for c in mod.calls:
            if c["source_type"] != "local":
                continue
            base = Path(root) / (d if d != "." else "") / c["source"].replace("\\", "/")
            target = os.path.normpath(str(base))
            try:
                tr = Path(target).relative_to(Path(root)).as_posix() or "."
            except ValueError:
                continue
            if tr == "..":
                continue
            if tr in modules:
                c["resolved"] = tr
                modules[tr].callers.add(d)
                edges[d].append((c["name"], tr))
    return edges


def find_cycles(modules, edges):
    cycles = set()
    color = {}

    def dfs(node, stack):
        color[node] = 1
        stack.append(node)
        for _, nxt in edges.get(node, []):
            if color.get(nxt) == 1:
                cyc = stack[stack.index(nxt):]
                k = cyc.index(min(cyc))
                cycles.add(tuple(cyc[k:] + cyc[:k]))
            elif nxt not in color:
                dfs(nxt, stack)
        stack.pop()
        color[node] = 2

    for d in sorted(modules):
        if d not in color:
            dfs(d, [])
    return sorted(cycles)


def classify(modules, edges):
    for d, mod in modules.items():
        if mod.backends:
            mod.role, mod.confidence = "root", "EVIDENCE"
            mod.basis = "declares " + ", ".join(sorted({b[0] if b[0] == "cloud" else f"backend {b[0]}" for b in mod.backends}))
            if mod.callers:
                mod.basis += "; also called as a module by " + ", ".join(sorted(mod.callers))
        elif mod.callers:
            mod.role, mod.confidence = "child", "EVIDENCE"
            mod.basis = "local module source from " + ", ".join(sorted(mod.callers))
        else:
            mod.role, mod.confidence = "root", "INFERENCE"
            mod.basis = "no backend/cloud block and no local module call in the checkout"
        if not mod.complete:
            # A backend block or module call may sit in a file that did not parse.
            mod.confidence = "INFERENCE"
            mod.basis += "; some files not parsed (UNREVIEWED)"

    def visit(top, d, addr, path):
        for name, callee in sorted(edges.get(d, [])):
            if callee in path:
                continue
            a = f"{addr}.module.{name}" if addr else f"module.{name}"
            modules[callee].reach.add((top, a))
            visit(top, callee, a, path | {callee})

    for d in sorted(modules):
        if modules[d].role == "root":
            visit(d, d, "", {d})
    for mod in modules.values():
        mod.addresses = sorted({a for _, a in mod.reach})


def module_prefixes(mod):
    """(root dir, module address) pairs a directory is instantiated at; the
    address "" is the root module itself and None means no root reaches it."""
    reach = sorted(mod.reach)
    if mod.role == "root":
        return [(mod.dir, "")] + reach
    return reach or [("", None)]


def deps_of(mod, toks):
    declared = {(r[1], r[2]) for r in mod.resources if r[0] == "resource"}
    declared_data = {(r[1], r[2]) for r in mod.resources if r[0] == "data"}
    out = set()
    for parts in traversals(toks):
        if parts[0] == "data" and len(parts) >= 3 and (parts[1], parts[2]) in declared_data:
            out.add(f"data.{parts[1]}.{parts[2]}")
        elif len(parts) >= 2 and (parts[0], parts[1]) in declared:
            out.add(f"{parts[0]}.{parts[1]}")
    return sorted(out)


FMT_KINDS = ("tf", "tfvars", "tftest")


def find_fmt_tool():
    return shutil.which("terraform") or shutil.which("tofu")


def run_fmt(tool, root, file_rows):
    """`fmt -check` on exactly the discovered .tf/.tfvars/.tftest.hcl files.

    One invocation per directory, each file passed as an absolute resolved
    path (no -recursive), so excluded and skipped paths are never read.
    Returns (flagged relative paths, note, failed)."""
    by_dir = defaultdict(list)
    for frel, kind in file_rows:
        if kind in FMT_KINDS and not frel.endswith(".tftest.json"):
            by_dir[frel.rsplit("/", 1)[0] if "/" in frel else "."].append(frel)
    paths, problems = set(), []
    for d in sorted(by_dir):
        targets = [str((root / f).resolve()) for f in sorted(by_dir[d])]
        res = subprocess.run([tool, "fmt", "-check", "-no-color", *targets], cwd=str(root),
                             capture_output=True, text=True)
        flagged = 0
        for ln in res.stdout.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            q = Path(ln)
            try:
                paths.add((q if q.is_absolute() else root / q).resolve().relative_to(root).as_posix())
            except ValueError:
                paths.add(ln.replace("\\", "/"))
            flagged += 1
        if (res.returncode != 0 and not flagged) or res.stderr.strip():
            problems.append(f"{d}: exited {res.returncode}: " + " ".join(res.stderr.split())[:200])
    note = Path(tool).name + (" (" + "; ".join(problems) + ")" if problems else "")
    return sorted(paths), note, bool(problems)


def brief(items, where, limit=10):
    """Join at most `limit` items for the summary; the CSV holds the rest."""
    head = ", ".join(items[:limit])
    return head + (f", ... (+{len(items) - limit} more; see {where})" if len(items) > limit else "")


MAX_ROWS = 500  # AGENTS.md / audit.md artifact row limit


def clear_csv(out, name):
    """Remove this script's own `name` output and its `.partNN` chunks."""
    stem = name[: -len(".csv")]
    part = re.compile(r"^" + re.escape(stem) + r"\.part\d+\.csv$")
    for f in out.iterdir():
        if f.is_file() and (f.name == name or part.fullmatch(f.name)):
            f.unlink()


def write_csv(out, name, header, rows):
    """Write `name`, or `<stem>.partNN.csv` chunks of at most MAX_ROWS rows
    (each with the header) when there are more. Returns the files written."""
    rows = list(rows)
    clear_csv(out, name)
    if len(rows) <= MAX_ROWS:
        chunks = [(name, rows)]
    else:
        stem = name[: -len(".csv")]
        chunks = [(f"{stem}.part{i // MAX_ROWS + 1:02d}.csv", rows[i : i + MAX_ROWS])
                  for i in range(0, len(rows), MAX_ROWS)]
    for fname, chunk in chunks:
        with open(out / fname, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(header)
            w.writerows(chunk)
    return [fname for fname, _ in chunks]


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="inventory.py",
        description=__doc__.split("\n\n", 1)[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--root", default=".", help="checkout to inventory (default: .)")
    ap.add_argument("--out", metavar="DIR", help="directory to create and write the CSVs into; "
                    "without it only the summary is printed")
    ap.add_argument("--validate", action="store_true",
                    help="also run `terraform fmt -check -recursive` (read-only); exit 3 if no terraform/tofu")
    ap.add_argument("--exclude", metavar="GLOB", action="append", default=[],
                    help="skip paths matching GLOB, relative to --root (e.g. 'examples/*'); repeatable. "
                         "Hidden and `_`-prefixed directories and node_modules, vendor, target, "
                         "dist, build, __pycache__ and testdata are always skipped")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        ap.error(f"--root {args.root!r} is not a directory")
    out = None
    skip = set()
    if args.out:
        out = Path(args.out).resolve()
        if out.exists() and not out.is_dir():
            ap.error(f"--out {args.out!r} exists and is not a directory")
        skip.add(out)

    fmt_tool = None
    if args.validate:
        fmt_tool = find_fmt_tool()
        if fmt_tool is None:
            print("error: --validate needs terraform or tofu on PATH; neither was found", file=sys.stderr)
            return 3

    excludes = [g.replace("\\", "/").strip("/") for g in args.exclude]
    file_rows, modules, errors, skipped = build(root, skip, excludes)
    fmt_paths, fmt_note, fmt_failed = None, None, False
    if fmt_tool is not None:
        fmt_paths, fmt_note, fmt_failed = run_fmt(fmt_tool, root, file_rows)
    edges = resolve_calls(modules, root)
    cycles = find_cycles(modules, edges)
    classify(modules, edges)

    module_rows, backend_rows, provider_rows, block_rows, call_rows = [], [], [], [], []
    resource_index, module_index = [], []
    res_by_provider, data_by_provider = defaultdict(int), defaultdict(int)
    cross_state = defaultdict(int)
    for d in sorted(modules):
        m = modules[d]
        c = m.counts
        counts = [c[k] for k in ("resource", "data", "module", "variable", "output", "local_values", "provider",
                                  "moved", "import", "removed")]
        if not m.complete:
            counts = [""] * len(counts)  # unknown: some files were not parsed
        module_rows.append((d, m.role, m.basis, m.confidence, ";".join(m.addresses), len(m.callers),
                            ";".join(sorted(b[0] for b in m.backends)), ";".join(m.required_version),
                            flag(m.lock_file), m.tf_files, flag(m.complete), *counts))
        for b in m.backends:
            backend_rows.append((d, *b))
        if m.role == "root" and not m.backends:
            backend_rows.append((d, "none_declared", "", "", ""))
        for name, src, ver, aliases, f, ln in m.required:
            provider_rows.append((d, "required", name, src, ver, aliases, "", f, ln))
        for name, alias, f, ln in m.configs:
            provider_rows.append((d, "config", name, "", "", alias, "", f, ln))
        for addr, cons, ver, f, ln in m.locks:
            provider_rows.append((d, "lock", "", addr, cons, "", ver, f, ln))
        for f, ln, blk, typ, name, det in m.blocks:
            block_rows.append((d, f, ln, blk, typ, name, det))
        for r in m.resources:
            kind, typ, name, prov, cfe, rules, toks, f, ln = r
            if kind == "resource":
                res_by_provider[prov.split(".")[0]] += 1
            elif kind == "data":
                data_by_provider[prov.split(".")[0]] += 1
                if typ in ("terraform_remote_state", "tfe_outputs"):
                    cross_state[typ] += 1
            else:
                continue
            rt = f"data.{typ}" if kind == "data" else typ
            deps = ";".join(deps_of(m, toks))
            for root_dir, pre in module_prefixes(m):
                mp = "root" if pre == "" else (pre or "")
                resource_index.append((rt, name, mp, prov, cfe, rules, deps, root_dir, f, ln))
        for call in m.calls:
            call_rows.append((d, call["name"], call["source"], call["source_type"], call["version"], call["pin"],
                              call["resolved"], call["cfe"], call["file"], call["line"]))
            callee = modules.get(call["resolved"]) if call["resolved"] else None
            for root_dir, pre in module_prefixes(m):
                addr = f"{pre}.module.{call['name']}" if pre else f"module.{call['name']}"
                module_index.append((
                    addr, call["resolved"], call["source"], call["source_type"],
                    "" if call["source_type"] == "local" else call["version"], call["inputs"],
                    callee.counts["output"] if callee and callee.complete else "",
                    callee.counts["resource"] + callee.counts["data"] if callee and callee.complete else "",
                    "", root_dir, call["file"], call["line"],
                ))

    resource_index.sort(key=lambda r: (r[7], r[2] != "root", r[2], r[0], r[1], r[8], r[9]))
    module_index.sort(key=lambda r: (r[9], r[0], r[10], r[11]))
    summary = []
    kinds = defaultdict(int)
    for _, k in file_rows:
        kinds[k] += 1
    roots = [m for m in modules.values() if m.role == "root"]
    children = [m for m in modules.values() if m.role == "child"]
    calls_by_type = defaultdict(int)
    unpinned = 0
    for r in call_rows:
        calls_by_type[r[3]] += 1
        if r[5] == "none":
            unpinned += 1

    def fmt_counts(dct):
        return ", ".join(f"{k}={dct[k]}" for k in sorted(dct)) or "none"

    summary.append(f"terraform inventory of {root.as_posix()}")
    summary.append(f"files: {len(file_rows)} ({fmt_counts(kinds)})")
    summary.append(f"module directories: {len(modules)} (roots: {len(roots)}, of which INFERENCE: "
                   f"{sum(1 for m in roots if m.confidence == 'INFERENCE')}; children: {len(children)})")
    states = defaultdict(int)
    for b in backend_rows:
        if b[1] != "none_declared":
            states[b[1]] += 1
    summary.append(f"state units (backend/cloud blocks): {sum(states.values())} ({fmt_counts(states)}); "
                   f"roots without one: {sum(1 for m in roots if not m.backends)}")
    no_lock = sorted(m.dir for m in roots if not m.lock_file)
    summary.append(f"lock files: {len(roots) - len(no_lock)} of {len(roots)} roots have .terraform.lock.hcl"
                   + (f" (missing: {brief(no_lock, 'modules.csv')})" if no_lock else "")
                   if roots else "lock files: no roots")
    summary.append(f"cross-state references: {fmt_counts(cross_state)}")
    summary.append(f"resources by provider: {fmt_counts(res_by_provider)}")
    summary.append(f"data sources by provider: {fmt_counts(data_by_provider)}")
    summary.append(f"module calls: {len(call_rows)} ({fmt_counts(calls_by_type)}); remote calls without a pin: {unpinned}")
    if cycles:
        summary.append("module call cycles: " + " | ".join(" -> ".join(c + (c[0],)) for c in cycles))
    else:
        summary.append("module call cycles: none")
    fan_out = sorted(((len(m.calls), m.dir) for m in modules.values() if m.calls), key=lambda x: (-x[0], x[1]))
    fan_in = sorted(((len(m.callers), m.dir) for m in modules.values() if m.callers), key=lambda x: (-x[0], x[1]))
    summary.append("largest fan-out (calls per dir): " + (", ".join(f"{d}={n}" for n, d in fan_out[:5]) or "none"))
    summary.append("largest fan-in (callers per dir): " + (", ".join(f"{d}={n}" for n, d in fan_in[:5]) or "none"))
    by_reason = defaultdict(list)
    for p, why in skipped:
        by_reason[why].append(p)
    for why, label in (("default", "skipped by default (hidden, vendored, build or Go-ignored dirs)"),
                       ("exclude", "skipped by --exclude"),
                       ("dash", "UNREVIEWED (name starts with '-', not read)")):
        if by_reason[why]:
            summary.append(f"{label}: {len(by_reason[why])}: " + brief(by_reason[why], "files.csv"))
    partial = sorted(m.dir for m in modules.values() if not m.complete)
    if partial:
        summary.append("UNREVIEWED modules with unparsed files (counts blank): " + brief(partial, "modules.csv"))
    symlinks = by_reason["symlink"]
    if symlinks:
        summary.append(f"UNREVIEWED directory symlinks (not followed): {len(symlinks)}: "
                       + brief(symlinks, "files.csv"))
    orphans = sorted(m.dir for m in children if not m.addresses)
    if orphans:
        summary.append("children no root reaches (module_path blank): " + brief(orphans, "modules.csv"))
    err_lines = [f"{f}:{ln} {msg}" if ln else f"{f} {msg}" for f, ln, msg in sorted(errors)]
    summary.append(f"unparsed or unreadable (UNREVIEWED): {len(errors)}" + "".join(f"\n  {e}" for e in err_lines[:20])
                   + (f"\n  ... (+{len(err_lines) - 20} more; see errors.csv)" if len(err_lines) > 20 else ""))
    if fmt_paths is not None:
        summary.append(f"fmt -check ({fmt_note}): {len(fmt_paths)} file(s) need formatting"
                       + "".join(f"\n  {p}" for p in fmt_paths[:20])
                       + (f"\n  ... (+{len(fmt_paths) - 20} more; see fmt_check.csv)" if len(fmt_paths) > 20 else ""))

    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        written = []
        written += write_csv(out, "files.csv", ["path", "kind"],
                  sorted(file_rows + [(p, f"skipped:{why}") for p, why in skipped if why != "out"]))
        written += write_csv(out, "modules.csv", ["dir", "role", "role_basis", "role_confidence", "addresses", "callers",
                                       "backend", "required_version", "lock_file", "tf_files", "parse_complete", "resources",
                                       "data_sources", "module_calls", "variables", "outputs", "locals",
                                       "provider_configs", "moved", "import", "removed"], module_rows)
        written += write_csv(out, "backends.csv", ["dir", "type", "file", "line", "settings"], sorted(backend_rows))
        written += write_csv(out, "providers.csv", ["dir", "kind", "name", "source", "constraint", "alias", "locked_version",
                                         "file", "line"],
                  sorted(provider_rows, key=lambda r: (r[0], r[1], r[2], r[3], r[5], r[7], r[8])))
        written += write_csv(out, "blocks.csv", ["dir", "file", "line", "block", "type", "name", "details"],
                  sorted(block_rows, key=lambda r: (r[0], r[1], r[2])))
        written += write_csv(out, "module_calls.csv", ["caller_dir", "name", "source", "source_type", "version", "pin",
                                            "resolved_dir", "count_or_for_each", "file", "line"],
                  sorted(call_rows, key=lambda r: (r[0], r[1], r[8], r[9])))
        written += write_csv(out, "resource_index.csv", ["resource_type", "logical_name", "module_path", "provider",
                                              "count_or_for_each", "lifecycle_rules", "dependencies_top", "root_module",
                                              "file", "line"],
                  resource_index)
        written += write_csv(out, "module_index.csv", ["module", "path", "source", "source_type", "version", "inputs",
                                            "outputs", "resources_managed", "purpose", "root_module", "file",
                                            "line"],
                  module_index)
        written += write_csv(out, "errors.csv", ["file", "line", "message"], sorted(errors))
        if fmt_paths is not None:
            written += write_csv(out, "fmt_check.csv", ["path"], [(p,) for p in fmt_paths])
        else:
            # This script's own output from an earlier --validate run; a stale
            # copy would misreport formatting. Nothing else in --out is touched.
            clear_csv(out, "fmt_check.csv")
        summary.append(f"CSVs written to {out.as_posix()}: " + ", ".join(written))
    else:
        summary.append("pass --out DIR to write the CSVs")

    print("\n".join(summary))
    return 1 if errors or fmt_paths or fmt_failed else 0


if __name__ == "__main__":
    sys.exit(main())

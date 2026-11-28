#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Rust audit inventory: the mechanical parts of audit.md PHASE 1 and PHASE 2,
plus raw PHASE 3 tallies (unsafe, detached spawns, locks held across .await).

Workspace and crate facts come from `cargo metadata --format-version 1
--no-deps --offline`. If cargo is missing (or --no-cargo is given) the crate
list is read from Cargo.toml files with a minimal reader and labelled
INFERENCE. Public items, unsafe sites, spawns and lock guards come from a
lexical scan of the .rs files (comments and string/char/raw-string literals
are stripped first); everything from that scan is labelled INFERENCE.
rustdoc JSON would be exact but needs nightly, so it is not used.

With --out DIR the script writes (each split into NAME.partN.csv files of at
most --chunk rows when larger; an existing DIR is reused and only these
files and their earlier .partNN chunks are replaced):

  workspace.csv    crate, version, kind, edition, msrv, default_features,
                   features, deps_normal, deps_dev, deps_build, build_rs,
                   targets, manifest, basis
  crate_index.csv  crate, kind, edition, msrv, dep_count, public_items,
                   unsafe_blocks, unsafe_fns, tests, doctests, basis
  item_index.csv   crate, module_path, kind, name, signature, doc_status,
                   feature_gate, file, line, basis
  files.csv        crate, file, module_path, context, lines, pub_items,
                   unsafe_blocks, unsafe_fns, tests, module_doc
  tallies.csv      crate, file, line, category, enclosing_fn, safety_comment,
                   detail, context, basis

A Markdown summary always goes to stdout. Without --clippy the script only
reads the checkout and runs nothing from it.

--clippy (off by default) compiles the workspace, which EXECUTES REPOSITORY
CODE: build.rs scripts and proc macros run with your privileges and may touch
the network or the filesystem, including the checkout. It is not sandboxed;
use it only on code you trust. Cargo itself runs --offline --locked against an
existing Cargo.lock (skipped when there is none) and builds into a temporary
target directory that is removed afterwards.

Exit codes: 0 success; 1 cargo metadata or the requested clippy run failed,
or a directory or file could not be read (outputs are still written from what
was scanned, and the gaps are listed under UNREVIEWED/INACCESSIBLE); 2 usage error or no Cargo
package under --root; 3 cargo is not on PATH and no Cargo.toml package could
be read.
"""

import argparse
import bisect
import csv
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

LEXICAL = "INFERENCE (lexical)"
CLIPPY_CMD = "cargo clippy -- -W clippy::await_holding_lock -W clippy::undocumented_unsafe_blocks"
CLIPPY_LINTS = {
    "clippy::await_holding_lock",
    "clippy::await_holding_refcell_ref",
    "clippy::undocumented_unsafe_blocks",
    "clippy::missing_safety_doc",
}
SKIP_DIRS = {"node_modules", "vendor", "target", "dist", "build", "__pycache__", "testdata"}
TEST_ATTRS = {"test", "rstest", "test_case", "quickcheck"}
LIB_KINDS = {"lib", "rlib", "dylib", "cdylib", "staticlib"}
DOCTEST_INFO = {"", "rust", "ignore", "no_run", "should_panic", "compile_fail", "test_harness"}

# ---------------------------------------------------------------------------
# Lexing


def _is_ident(c):
    return c.isalnum() or c == "_"


def mask_source(src):
    """Return (masked, nocomment, comments).

    masked: comments and literal contents replaced by spaces (newlines kept,
    so offsets and lines are unchanged); a string literal becomes `"  "` and a
    char literal `'  '`. nocomment: only comments blanked. comments: list of
    (start, end, text, is_doc)."""
    n = len(src)
    masked = list(src)
    nocom = list(src)
    comments = []

    def blank(arr, a, b):
        for k in range(a, b):
            if arr[k] != "\n":
                arr[k] = " "

    def literal(a, b, quote):
        blank(masked, a, b)
        masked[a] = quote
        masked[b - 1] = quote

    def string_end(j):
        while j < n:
            if src[j] == "\\":
                j += 2
            elif src[j] == '"':
                return j + 1
            else:
                j += 1
        return n

    i = 0
    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = src.find("\n", i)
            j = n if j == -1 else j
            text = src[i:j]
            doc = (text.startswith("///") and not text.startswith("////")) or text.startswith("//!")
            comments.append((i, j, text, doc))
            blank(masked, i, j)
            blank(nocom, i, j)
            i = j
            continue
        if c == "/" and nxt == "*":
            depth, j = 1, i + 2
            while j < n and depth:
                if src.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif src.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            text = src[i:j]
            doc = (text.startswith("/**") and not text.startswith("/***") and text != "/**/") or text.startswith("/*!")
            comments.append((i, j, text, doc))
            blank(masked, i, j)
            blank(nocom, i, j)
            i = j
            continue
        if c == '"':
            j = string_end(i + 1)
            literal(i, j, '"')
            i = j
            continue
        if c == "'":
            j = _char_literal_end(src, i)
            if j:
                literal(i, j, "'")
                i = j
            else:
                i += 1  # lifetime or label
            continue
        if _is_ident(c):
            j = i
            while j < n and _is_ident(src[j]):
                j += 1
            word = src[i:j]
            rest = src[j] if j < n else ""
            if word in ("r", "br", "cr") and rest in ('"', "#"):
                m = re.compile(r'(#*)"').match(src, j)
                if m:
                    close = '"' + m.group(1)
                    k = src.find(close, m.end())
                    k = n if k == -1 else k + len(close)
                    literal(i, k, '"')
                    i = k
                    continue
            if word in ("b", "c") and rest == '"':
                k = string_end(j + 1)
                literal(i, k, '"')
                i = k
                continue
            if word == "b" and rest == "'":
                k = _char_literal_end(src, j)
                if k:
                    literal(i, k, "'")
                    i = k
                    continue
            i = j
            continue
        i += 1
    return "".join(masked), "".join(nocom), comments


def _char_literal_end(src, k):
    """End offset of a char literal starting at src[k] == "'", or 0 if this is
    a lifetime/label."""
    n = len(src)
    if k + 1 >= n:
        return 0
    if src[k + 1] == "\\":
        j = k + 2
        if j < n and src[j] == "u" and j + 1 < n and src[j + 1] == "{":
            j = src.find("}", j)
            if j == -1:
                return 0
            j += 1
        else:
            j += 1
        return j + 1 if j < n and src[j] == "'" else 0
    if src[k + 1] not in "'\n" and k + 2 < n and src[k + 2] == "'":
        return k + 3
    return 0


TOKEN_RE = re.compile(
    r"""(?P<str>"[^"]*")|(?P<chr>'[ \n]*')|(?P<life>'[^\W\d]\w*)|(?P<id>[^\W\d]\w*)|(?P<num>\d\w*)|(?P<p>::|->|=>|\S)"""
)


class Tok:
    __slots__ = ("kind", "text", "start", "end")

    def __init__(self, kind, text, start, end):
        self.kind, self.text, self.start, self.end = kind, text, start, end

    def __repr__(self):
        return f"Tok({self.text!r}@{self.start})"


def tokenize(masked):
    toks = [Tok(m.lastgroup, m.group(), m.start(), m.end()) for m in TOKEN_RE.finditer(masked)]
    match = {}
    parent = [-1] * len(toks)  # innermost enclosing `{` token index
    stack, braces = [], []
    pairs = {")": "(", "]": "[", "}": "{"}
    for idx, t in enumerate(toks):
        parent[idx] = braces[-1] if braces else -1
        if t.kind != "p":
            continue
        if t.text in "([{":
            stack.append(idx)
            if t.text == "{":
                braces.append(idx)
        elif t.text in pairs:
            # pop to the matching opener; tolerate stray closers
            while stack and toks[stack[-1]].text != pairs[t.text]:
                stack.pop()
            if stack:
                o = stack.pop()
                match[o], match[idx] = idx, o
                if t.text == "}" and braces and braces[-1] == o:
                    braces.pop()
    return toks, match, parent


# ---------------------------------------------------------------------------
# Item parsing


def norm_ws(s):
    return " ".join(s.split())


def clip(s, width=200):
    s = norm_ws(s)
    return s if len(s) <= width else s[: width - 3] + "..."


def cfg_preds(attrs):
    """cfg(...) predicates from a list of attribute inner texts."""
    out = []
    for a in attrs:
        a = norm_ws(a)
        if a.startswith("cfg(") and a.endswith(")"):
            out.append(a[4:-1].strip())
    return out


def is_test_pred(pred):
    p = pred.replace(" ", "")
    return bool(re.search(r"(?<!not\()\btest\b", p))


def feature_preds(preds):
    return [p for p in preds if re.search(r"\bfeature\s*=", p)]


def attr_path(a):
    m = re.match(r"\s*([\w:]+)", a)
    return m.group(1) if m else ""


class FileScan:
    """Lexical scan of one .rs file."""

    def __init__(self, src):
        self.src = src
        self.masked, self.nocom, self.comments = mask_source(src)
        self.toks, self.match, self.parent = tokenize(self.masked)
        self.line_starts = [0] + [m.end() for m in re.finditer("\n", src)]
        self.mlines = self.masked.split("\n")
        self.comments_by_line = {}
        for c in self.comments:
            for ln in range(self.line(c[0]), self.line(max(c[0], c[1] - 1)) + 1):
                self.comments_by_line.setdefault(ln, []).append(c)
        self.doc_starts = sorted(c[0] for c in self.comments if c[3])
        self.items = []  # dicts
        self.mod_decls = {}  # module path relative to this file -> (feature preds, is_test)
        self.fns = []  # (open_idx, close_idx, qualname, attrs)
        self.inner_attrs = []
        self.tests = 0
        self.entrypoints = []  # (line, detail, fn)
        self.test_spans = []  # (start_off, end_off)
        self.parse_scope(0, len(self.toks), {"kind": "mod", "path": [], "feat": [], "test": False, "self": None})

    # -- helpers
    def line(self, off):
        return bisect.bisect_right(self.line_starts, off)  # 1-based

    def t(self, i):
        return self.toks[i].text if 0 <= i < len(self.toks) else ""

    def skip_group(self, i):
        return self.match.get(i, len(self.toks) - 1) + 1

    def has_doc(self, a, b):
        k = bisect.bisect_left(self.doc_starts, a)
        return k < len(self.doc_starts) and self.doc_starts[k] < b

    def find_end(self, i, end, stop_at_brace):
        """Index of the first `{` (if stop_at_brace) or `;` at depth 0, skipping
        bracket groups; stops before a scope-closing `}`."""
        while i < end:
            x = self.t(i)
            if x == ";" or (stop_at_brace and x == "{"):
                return i
            if x in ("(", "[", "{"):
                i = self.skip_group(i)
                continue
            if x == "}":
                return i
            i += 1
        return end

    # -- main parser
    def parse_scope(self, i, end, scope):
        attrs, seg_begin = [], None
        while i < end:
            x = self.t(i)
            if x == "#" and self.t(i + 1) == "[":
                seg_begin = i if seg_begin is None else seg_begin
                o = i + 1
                c = self.match.get(o, end - 1)
                attrs.append(self.nocom[self.toks[o].end : self.toks[c].start])
                i = c + 1
                continue
            if x == "#" and self.t(i + 1) == "!" and self.t(i + 2) == "[":
                o = i + 2
                c = self.match.get(o, end - 1)
                if not scope["path"] and scope["kind"] == "mod" and scope.get("root", True):
                    self.inner_attrs.append(self.nocom[self.toks[o].end : self.toks[c].start])
                i = c + 1
                continue
            if x in (";", "}"):
                attrs, seg_begin = [], None
                i += 1
                continue
            seg_begin = i if seg_begin is None else seg_begin
            i = self.parse_item(i, end, scope, attrs, seg_begin)
            attrs, seg_begin = [], None

    def parse_item(self, i, end, scope, attrs, seg_begin):
        prev_end = self.toks[seg_begin - 1].end if seg_begin > 0 else 0
        preds = cfg_preds(attrs)
        feat = scope["feat"] + feature_preds(preds)
        test = scope["test"] or any(is_test_pred(p) for p in preds) or any(
            attr_path(a).split("::")[-1] in TEST_ATTRS for a in attrs
        )
        vis_tok = i
        vis = None
        if self.t(i) == "pub":
            vis = "pub"
            i += 1
            if self.t(i) == "(":
                vis = "pub(restricted)"
                i = self.skip_group(i)
        quals = []
        while True:
            x = self.t(i)
            if x in ("default", "async", "safe") and i + 1 < end and self.toks[i + 1].kind == "id":
                quals.append(x)
                i += 1
            elif x == "unsafe" and self.t(i + 1) != "(":
                quals.append(x)
                i += 1
            elif x == "const" and self.t(i + 1) in ("fn", "async", "unsafe", "extern"):
                quals.append(x)
                i += 1
            elif x == "extern" and self.t(i + 1) != "crate":
                if i + 1 < end and self.toks[i + 1].kind == "str":
                    i += 1
                if self.t(i + 1) == "{":
                    o = i + 1
                    sub = dict(scope, kind="extern", feat=feat, test=test, root=False)
                    self.parse_scope(o + 1, self.match.get(o, end), sub)
                    return self.skip_group(o)
                quals.append("extern")
                i += 1
            else:
                break
        kw = self.t(i)
        kw_tok = i
        documented = self.has_doc(prev_end, self.toks[vis_tok].start) or any(
            attr_path(a) == "doc" and "hidden" not in a for a in attrs
        )
        hidden = any(norm_ws(a).replace(" ", "") == "doc(hidden)" for a in attrs)
        doc_status = "hidden" if hidden else ("documented" if documented else "undocumented")

        def record(kind, name, sig_end, at_root=False):
            if test:
                kind = "test:" + kind
            self.items.append(
                {
                    "module": list(scope["path"]),
                    "at_root": at_root,
                    "kind": kind,
                    "name": name,
                    "signature": clip(self.nocom[self.toks[vis_tok].start : self.toks[sig_end - 1].end]),
                    "doc_status": doc_status,
                    "feature": list(feat),
                    "line": self.line(self.toks[kw_tok].start),
                }
            )

        in_items = scope["kind"] in ("mod", "extern")
        name = self.t(i + 1)
        if kw == "fn":
            hdr = self.find_end(i + 1, end, True)
            qual = f"{scope['self']}::{name}" if scope["self"] else name
            if self.t(hdr) == "{":
                close = self.match.get(hdr, end - 1)
                self.fns.append((hdr, close, qual, attrs))
                nxt = close + 1
            else:
                nxt = hdr + 1
            is_test_fn = any(attr_path(a).split("::")[-1] in TEST_ATTRS for a in attrs)
            if is_test_fn:
                self.tests += 1
            if is_test_fn or test:
                self.test_spans.append((self.toks[i].start, self.toks[min(nxt, len(self.toks)) - 1].end))
            for a in attrs:
                p = attr_path(a)
                if p.endswith("::main") or p == "main":
                    self.entrypoints.append((self.line(self.toks[i].start), f"#[{norm_ws(a)}] fn {name}", qual))
            if name == "main" and scope["kind"] == "mod" and not scope["path"] and not any(
                attr_path(a).endswith("::main") for a in attrs
            ):
                self.entrypoints.append((self.line(self.toks[i].start), "fn main", qual))
            if vis == "pub" and (in_items or scope["kind"] == "impl"):
                procs = [a for a in attrs if attr_path(a) in ("proc_macro", "proc_macro_derive", "proc_macro_attribute")]
                if procs and in_items:
                    m = re.match(r"\s*proc_macro_derive\s*\(\s*(\w+)", procs[0])
                    record("macro", m.group(1) if m else name, hdr)
                elif scope["kind"] == "impl":
                    record("method", qual, hdr)
                else:
                    record("fn", name, hdr)
            return nxt
        if kw in ("struct", "enum", "union", "trait", "mod") and i + 1 < end and self.toks[i + 1].kind == "id":
            hdr = self.find_end(i + 2, end, True)
            if vis == "pub" and in_items:
                record(kw, name, hdr)
            if self.t(hdr) == "{":
                close = self.match.get(hdr, end - 1)
                if kw == "mod":
                    sub = dict(scope, kind="mod", path=scope["path"] + [name], feat=feat, test=test, root=False)
                    self.parse_scope(hdr + 1, close, sub)
                elif kw == "trait":
                    sub = dict(scope, kind="trait", feat=feat, test=test, self=name, root=False)
                    self.parse_scope(hdr + 1, close, sub)
                return close + 1
            if kw == "mod":
                self.mod_decls[tuple(scope["path"]) + (name,)] = (feat, test)
            return hdr + 1
        if kw == "impl":
            hdr = self.find_end(i + 1, end, True)
            self_ty, is_trait_impl = self.impl_self(i + 1, hdr)
            if self.t(hdr) == "{":
                close = self.match.get(hdr, end - 1)
                kind = "trait_impl" if is_trait_impl else "impl"
                sub = dict(scope, kind=kind, feat=feat, test=test, self=self_ty, root=False)
                self.parse_scope(hdr + 1, close, sub)
                return close + 1
            return hdr + 1
        if kw in ("const", "static", "type"):
            j = i + 1
            if self.t(j) == "mut":
                j += 1
            nm = self.t(j)
            stop = self.find_end(j, end, False)
            sig_end = stop
            for k in range(j, stop):
                if self.t(k) == "=":
                    sig_end = k
                    break
            if vis == "pub" and (in_items or scope["kind"] == "impl"):
                record(kw, f"{scope['self']}::{nm}" if scope["kind"] == "impl" else nm, sig_end)
            return stop + 1
        if kw == "use":
            stop = self.find_end(i + 1, end, False)
            if vis == "pub" and in_items:
                path = "".join(self.nocom[self.toks[i + 1].start : self.toks[stop - 1].end].split())
                record("use", path, stop)
            return stop + 1
        if kw == "macro_rules" and self.t(i + 1) == "!":
            nm = self.t(i + 2)
            j = i + 3
            nxt = self.skip_group(j) if self.t(j) in ("(", "[", "{") else j
            if self.t(j) in ("(", "[") and self.t(nxt) == ";":
                nxt += 1
            if any(attr_path(a) == "macro_export" for a in attrs):
                record("macro", nm, i + 3, at_root=True)
            return nxt
        if kw == "extern" and self.t(i + 1) == "crate":
            return self.find_end(i, end, False) + 1
        # macro invocation or anything else: skip to `;` or past a `{}` group
        j = i
        while j < end:
            x = self.t(j)
            if x == ";":
                return j + 1
            if x == "}":
                return j if j > i else j + 1
            if x == "{":
                nxt = self.skip_group(j)
                return nxt + 1 if self.t(nxt) == ";" else nxt
            if x in ("(", "["):
                j = self.skip_group(j)
                continue
            j += 1
        return end

    def impl_self(self, i, hdr):
        """(self type name, is trait impl) from the tokens of an impl header."""
        if self.t(i) == "<":
            depth = 0
            while i < hdr:
                if self.t(i) == "<":
                    depth += 1
                elif self.t(i) == ">":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                i += 1
        toks = []
        depth = 0
        for k in range(i, hdr):
            x = self.t(k)
            if x == "where" and depth == 0:
                break
            if x == "<":
                depth += 1
            elif x == ">":
                depth -= 1
            toks.append((x, depth, self.toks[k].kind))
        is_trait = any(x == "for" and d == 0 for x, d, _ in toks)
        if is_trait:
            toks = toks[[x for x, d, _ in toks].index("for") + 1 :]
        name = None
        for x, d, kind in toks:
            if d != 0:
                continue
            if kind == "id" and x not in ("dyn", "mut", "const", "impl", "for"):
                name = x
            elif x == "<":
                break
        return name or "?", is_trait

    # -- queries
    def enclosing_fn(self, tok_idx):
        best = None
        for o, c, name, _ in self.fns:
            if o < tok_idx < c and (best is None or o > best[0]):
                best = (o, name)
        return best[1] if best else ""

    def in_test_span(self, off):
        return any(a <= off < b for a, b in self.test_spans)

    def preceding_comment_text(self, tok_idx):
        """Text of comments on the same line before the token, plus the run of
        comment-only / attribute-only lines directly above it."""
        off = self.toks[tok_idx].start
        ln = self.line(off)
        texts = [c[2] for c in self.comments_by_line.get(ln, []) if c[0] < off]
        k = ln - 1
        while k >= 1:
            code = self.mlines[k - 1].strip()
            if code == "":
                cs = self.comments_by_line.get(k)
                if not cs:
                    break
                texts.extend(c[2] for c in cs)
            elif not (code.startswith("#[") or code.startswith("#![")):
                break
            k -= 1
        return "\n".join(texts)

    def tallies(self):
        """Lexical PHASE 3 evidence rows: (line, category, enclosing_fn,
        safety_comment, detail, tok_offset)."""
        rows = []
        toks = self.toks
        uses_tokio_spawn = bool(re.search(r"\buse\s+tokio::[^;]*\bspawn", self.masked))
        for i, tk in enumerate(toks):
            x = tk.text
            if x == "unsafe" and tk.kind == "id" and self.t(i - 1) != "[":
                nx = self.t(i + 1)
                cat = name = None
                if nx == "{":
                    cat = "unsafe_block"
                elif nx in ("impl", "trait"):
                    cat = "unsafe_" + nx
                else:
                    j = i + 1
                    if nx == "extern":
                        j += 1
                        if j < len(toks) and toks[j].kind == "str":
                            j += 1
                        if self.t(j) == "{":
                            cat = "unsafe_extern"
                    if cat is None and self.t(j) == "fn" and j + 1 < len(toks) and toks[j + 1].kind == "id":
                        cat, name = "unsafe_fn", self.t(j + 1)
                if cat is None:
                    continue
                text = self.preceding_comment_text(i)
                has_safety = "SAFETY:" in text
                detail = ""
                if cat in ("unsafe_impl", "unsafe_trait"):
                    stop = self.find_end(i + 1, len(toks), True)
                    detail = clip(self.nocom[toks[i + 1].start : toks[stop - 1].end], 120)
                if cat == "unsafe_fn":
                    safety_doc = bool(re.search(r"#\s*Safety\b", text, re.IGNORECASE))
                    detail = "safety_doc=" + ("yes" if safety_doc else "no")
                    has_safety = has_safety or safety_doc
                    enc = self.fn_name_at(i) or name
                else:
                    enc = self.enclosing_fn(i)
                rows.append((self.line(tk.start), cat, enc, "yes" if has_safety else "no", detail, tk.start))
            elif x in ("spawn", "spawn_blocking", "spawn_local") and self.t(i + 1) == "(":
                s = i
                while self.t(s - 1) == "::" and toks[s - 2].kind == "id":
                    s -= 2
                path = [toks[k].text for k in range(s, i + 1, 2)]
                if self.t(s - 1) in (".", "fn") or "thread" in path:
                    continue
                if not ("tokio" in path or path[-2:-1] == ["task"] or (len(path) == 1 and uses_tokio_spawn)):
                    continue
                close = self.match.get(i + 1)
                if close is None:
                    continue
                prev, nxt = self.t(s - 1), self.t(close + 1)
                if nxt == ".":
                    handle = "awaited" if self.t(close + 2) == "await" else "chained"
                elif prev == "=" and self.t(s - 2) == "_" and self.t(s - 3) == "let":
                    handle = "let_underscore"
                elif prev in ("=", "(", ",", "return"):
                    handle = "bound" if prev == "=" else ("returned" if prev == "return" else "argument")
                elif prev in (";", "{", "}") or s == 0:
                    handle = "discarded" if nxt == ";" else ("tail" if nxt == "}" else "other")
                else:
                    handle = "other"
                if handle in ("discarded", "let_underscore"):
                    detached = "yes"
                elif handle == "awaited":
                    detached = "no"
                else:
                    detached = "unknown"
                detail = f"call={'::'.join(path)};handle={handle};detached={detached}"
                if handle == "bound":
                    detail += ";" + self.binding_use(s, close)
                rows.append((self.line(tk.start), "spawn", self.enclosing_fn(i), "", detail, tk.start))
            elif x == "let" and tk.kind == "id":
                row = self.lock_guard(i)
                if row:
                    rows.append(row)
        return rows

    def binding_use(self, s, close):
        """Evidence for a `let h = spawn(..)` / `h = spawn(..)` handle: its name
        and its next use in the enclosing block (drop, another use, or none)."""
        name = self.t(s - 2)
        if self.toks[s - 2].kind != "id" or name in ("mut", "let"):
            return "binding=?"
        block = self.parent[s]
        bclose = self.match.get(block, len(self.toks) - 1) if block >= 0 else len(self.toks) - 1
        for m in range(close + 1, bclose):
            if self.t(m) == name and self.toks[m].kind == "id" and self.t(m - 1) not in (".", "::"):
                line = self.line(self.toks[m].start)
                if self.t(m - 2) == "drop" and self.t(m - 1) == "(" and self.t(m + 1) == ")":
                    return f"binding={name};next_use=drop@{line}"
                return f"binding={name};next_use={line}"
        return f"binding={name};next_use=none"

    def fn_name_at(self, unsafe_idx):
        for o, c, name, _ in self.fns:
            # the fn's header starts after the unsafe token and before the body
            if o > unsafe_idx and all(self.t(k) not in (";", "{", "}") for k in range(unsafe_idx, o)):
                return name
        return ""

    def lock_guard(self, i):
        """A `let guard = x.lock()...;` whose guard is alive at a later `.await`
        in the same block (heuristic)."""
        toks = self.toks
        j = i + 1
        if self.t(j) == "mut":
            j += 1
        if j >= len(toks) or toks[j].kind != "id" or self.t(j) == "_":
            return None
        name = self.t(j)
        # find `=` and the statement end
        k = j + 1
        while k < len(toks) and self.t(k) not in ("=", ";", "{", "}"):
            if self.t(k) in ("(", "["):
                k = self.skip_group(k)
                continue
            k += 1
        if self.t(k) != "=":
            return None
        stop = self.find_end(k + 1, len(toks), False)
        if self.t(stop) != ";":
            return None
        tail = [toks[m].text for m in range(k + 1, stop)]
        if tail and tail[-1] == "?":
            tail = tail[:-1]
        if tail[-4:] == [".", "unwrap", "(", ")"]:
            tail = tail[:-4]
        elif len(tail) >= 4 and tail[-1] == ")" and "expect" in tail[-5:]:
            idx = len(tail) - 1 - tail[::-1].index("expect")
            if tail[idx - 1] == ".":
                tail = tail[: idx - 1]
        if len(tail) < 4 or tail[-1] != ")" or tail[-2] != "(" or tail[-4] != ".":
            return None
        method = tail[-3]
        if method not in ("lock", "read", "write", "try_lock", "borrow_mut", "borrow"):
            return None
        block = self.parent[i]
        if block < 0:
            return None
        bclose = self.match.get(block, len(toks) - 1)
        m = stop + 1
        while m < bclose:
            if self.t(m) == "drop" and self.t(m + 1) == "(" and self.t(m + 2) == name and self.t(m + 3) == ")":
                return None
            if self.t(m) == "." and self.t(m + 1) == "await":
                return (
                    self.line(toks[i].start),
                    "lock_across_await",
                    self.enclosing_fn(i),
                    "",
                    f"guard={name};method={method};await_line={self.line(toks[m].start)}",
                    toks[i].start,
                )
            m += 1
        return None

    def doctests(self):
        count, in_fence, last_line = 0, None, -2
        for start, _end, text, doc in self.comments:
            if not doc:
                continue
            ln = self.line(start)
            if ln != last_line + 1 and not text.startswith("/*"):
                in_fence = None
            for raw in text.splitlines() if text.startswith("/*") else [text]:
                body = re.sub(r"^\s*(///|//!|/\*\*|/\*!|\*/|\*)?", "", raw).strip()
                body = re.sub(r"\*/\s*$", "", body).strip()
                m = re.match(r"(```|~~~)\s*(.*)$", body)
                if not m:
                    continue
                if in_fence is None:
                    in_fence = m.group(1)
                    info = [p.strip() for p in m.group(2).split(",")]
                    if all(p in DOCTEST_INFO or re.fullmatch(r"edition\d{4}", p) for p in info):
                        count += 1
                elif m.group(1) == in_fence and not m.group(2).strip():
                    in_fence = None
            last_line = self.line(max(start, _end - 1))
        return count

    def module_doc(self):
        for start, _end, text, doc in self.comments:
            if doc and text.startswith(("//!", "/*!")):
                line = re.sub(r"^(//!|/\*!)", "", text.splitlines()[0]).strip()
                line = re.sub(r"\*/$", "", line).strip()
                if line:
                    return clip(line, 120)
        return ""


# ---------------------------------------------------------------------------
# Manifests


def strip_toml_comment(line):
    out, q = [], None
    for c in line:
        if q:
            out.append(c)
            if c == q:
                q = None
        elif c in "\"'":
            q = c
            out.append(c)
        elif c == "#":
            break
        else:
            out.append(c)
    return "".join(out).strip()


def split_top(s, sep=","):
    parts, depth, q, cur = [], 0, None, []
    for c in s:
        if q:
            cur.append(c)
            if c == q:
                q = None
            continue
        if c in "\"'":
            q = c
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        elif c == sep and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
            continue
        cur.append(c)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def toml_value(v):
    v = v.strip()
    if v[:1] in "\"'":
        return v[1:-1]
    if v.startswith("["):
        return [toml_value(p) for p in split_top(v[1:-1])]
    if v.startswith("{"):
        out = {}
        for p in split_top(v[1:-1]):
            if "=" in p:
                k, val = p.split("=", 1)
                out[k.strip().strip("\"'")] = toml_value(val)
        return out
    if v in ("true", "false"):
        return v == "true"
    return v


def read_toml_min(text):
    """Minimal Cargo.toml reader: {section: {key: value}}; [[x]] tables are
    stored as lists under "[[x]]". Enough for package/features/deps only."""
    data = {}
    cur = data.setdefault("", {})
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = strip_toml_comment(lines[i])
        i += 1
        if not line:
            continue
        if line.startswith("[["):
            name = line[2:].split("]]")[0].strip()
            cur = {}
            data.setdefault("[[" + name + "]]", []).append(cur)
            continue
        if line.startswith("["):
            name = line[1:].split("]")[0].strip()
            cur = data.setdefault(name, {})
            continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if v.startswith('"""') or v.startswith("'''"):
            delim = v[:3]
            while v.count(delim) < 2 and i < len(lines):
                v += "\n" + lines[i]
                i += 1
            cur[k.strip()] = ""
            continue
        depth = v.count("[") + v.count("{") - v.count("]") - v.count("}")
        while depth > 0 and i < len(lines):
            more = strip_toml_comment(lines[i])
            i += 1
            v += " " + more
            depth += more.count("[") + more.count("{") - more.count("]") - more.count("}")
        cur[k.strip().strip("\"'")] = toml_value(v)
    return data


def manifest_packages(root, manifests):
    """Package records from Cargo.toml files (no cargo)."""
    ws_pkg = {}
    top = root / "Cargo.toml"
    if top.is_file():
        ws_pkg = read_toml_min(top.read_text(encoding="utf-8", errors="replace")).get("workspace.package", {})
    out = []
    for mf in manifests:
        try:
            data = read_toml_min(mf.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        pkg = data.get("package")
        if not pkg or "name" not in pkg:
            continue

        def inherit(key):
            if key in pkg:
                return str(pkg[key])
            if pkg.get(key + ".workspace") is True:
                return str(ws_pkg.get(key, ""))
            return ""

        deps = {"normal": set(), "dev": set(), "build": set()}
        for sec, table in data.items():
            if not isinstance(table, dict):
                continue
            parts = sec.split(".")
            for kind, label in (("dependencies", "normal"), ("dev-dependencies", "dev"), ("build-dependencies", "build")):
                if parts[-1] == kind and (len(parts) == 1 or parts[0] == "target"):
                    deps[label].update(k.split(".")[0] for k in table)
                elif kind in parts[:-1] and (parts[0] == kind or parts[0] == "target"):
                    deps[label].add(parts[parts.index(kind) + 1])
        features = data.get("features", {})
        d = mf.parent
        lib = data.get("lib", {})
        targets = []
        lib_path = d / lib.get("path", "src/lib.rs")
        if lib_path.is_file() or "lib" in data:
            kind = "proc-macro" if lib.get("proc-macro") is True or lib.get("proc_macro") is True else "lib"
            targets.append((kind, lib.get("name", pkg["name"].replace("-", "_")), lib_path))
        bins = [(b.get("name", ""), d / b["path"]) for b in data.get("[[bin]]", []) if "path" in b]
        if (d / "src/main.rs").is_file() and not any(p == d / "src/main.rs" for _, p in bins):
            bins.append((pkg["name"], d / "src/main.rs"))
        for sub in sorted((d / "src/bin").glob("*.rs")) if (d / "src/bin").is_dir() else []:
            bins.append((sub.stem, sub))
        for sub in sorted((d / "src/bin").glob("*/main.rs")) if (d / "src/bin").is_dir() else []:
            bins.append((sub.parent.name, sub))
        targets += [("bin", n, p) for n, p in bins]
        for dirname, kind in (("tests", "test"), ("examples", "example"), ("benches", "bench")):
            base = d / dirname
            if base.is_dir():
                targets += [(kind, p.stem, p) for p in sorted(base.glob("*.rs"))]
                targets += [(kind, p.parent.name, p) for p in sorted(base.glob("*/main.rs"))]
        build = d / str(pkg.get("build", "build.rs"))
        if pkg.get("build") is not False and build.is_file():
            targets.append(("custom-build", "build-script-build", build))
        out.append(
            {
                "name": pkg["name"],
                "version": inherit("version"),
                "edition": inherit("edition") or "2015",
                "msrv": inherit("rust-version"),
                "features": features,
                "deps": {k: len(v) for k, v in deps.items()},
                "targets": targets,
                "dir": d,
                "manifest": mf,
            }
        )
    return out


def metadata_packages(root, cargo):
    """(packages, error) from cargo metadata."""
    cmd = [cargo, "metadata", "--format-version", "1", "--no-deps", "--offline"]
    if (root / "Cargo.toml").is_file():
        cmd += ["--manifest-path", str(root / "Cargo.toml")]
    try:
        res = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, None, str(exc)
    if res.returncode != 0:
        err = res.stderr.strip().splitlines()
        return None, None, (err[0] if err else f"exit {res.returncode}")
    meta = json.loads(res.stdout)
    out = []
    for p in meta.get("packages", []):
        mf = Path(p["manifest_path"]).resolve()
        if not is_under(mf, root):
            continue
        deps = {"normal": 0, "dev": 0, "build": 0}
        for dep in p.get("dependencies", []):
            deps[dep.get("kind") or "normal"] = deps.get(dep.get("kind") or "normal", 0) + 1
        targets = []
        for t in p.get("targets", []):
            kinds = set(t.get("kind", []))
            if "proc-macro" in kinds:
                k = "proc-macro"
            elif kinds & LIB_KINDS:
                k = "lib"
            else:
                k = sorted(kinds)[0] if kinds else "?"
            targets.append((k, t["name"], Path(t["src_path"]).resolve()))
        out.append(
            {
                "id": p["id"],
                "name": p["name"],
                "version": p.get("version", ""),
                "edition": p.get("edition", ""),
                "msrv": p.get("rust_version") or "",
                "features": p.get("features", {}),
                "deps": deps,
                "targets": targets,
                "dir": mf.parent,
                "manifest": mf,
            }
        )
    return out, meta.get("workspace_root"), None


def is_under(p, root):
    try:
        p.relative_to(root)
        return True
    except ValueError:
        return False


def skip_reason(name, rel, excludes, is_dir):
    if name.startswith("-"):
        return "name starts with '-'"
    if is_dir and name.startswith("."):
        return "hidden"
    if is_dir and (name in SKIP_DIRS or name.startswith("_")):
        return "default skip"
    if excluded(rel, excludes):
        return "--exclude"
    return None


def walk(root, excludes):
    """(manifests, rust files, skipped, errors) under root. Hidden dirs, SKIP_DIRS,
    names starting with '-' and --exclude matches are skipped; skipped is a
    list of (relative path, reason)."""
    manifests, rs, skipped, errors = [], [], [], []

    def onerror(exc):
        where = Path(exc.filename) if getattr(exc, "filename", None) else root
        rel_err = where.relative_to(root).as_posix() if is_under(where, root) else str(where)
        errors.append(f"{rel_err}/ ({exc.__class__.__name__}: unreadable directory)")

    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror, followlinks=False):
        d = Path(dirpath)
        rel = d.relative_to(root).as_posix()
        keep = []
        for n in sorted(dirnames):
            reln = f"{rel}/{n}" if rel != "." else n
            why = "symlink" if (d / n).is_symlink() else skip_reason(n, reln, excludes, True)
            if why:
                skipped.append((reln + "/", why))
            else:
                keep.append(n)
        dirnames[:] = keep
        for f in sorted(filenames):
            if f != "Cargo.toml" and not f.endswith(".rs"):
                continue
            relf = f"{rel}/{f}" if rel != "." else f
            why = skip_reason(f, relf, excludes, False)
            if why:
                skipped.append((relf, why))
            elif f == "Cargo.toml":
                manifests.append(d / f)
            else:
                rs.append(d / f)
    return manifests, rs, skipped, errors


def excluded(rel, excludes):
    """--exclude GLOB matches the relative path itself or one of its parents."""
    parts = rel.split("/")
    prefixes = ["/".join(parts[: k + 1]) for k in range(len(parts))]
    return any(fnmatch.fnmatchcase(x, g) for g in excludes for x in prefixes)


# ---------------------------------------------------------------------------
# Module layout


def target_prefix(pkg, kind, name, path):
    has_lib = any(k in ("lib", "proc-macro") for k, _, _ in pkg["targets"])
    if kind in ("lib", "proc-macro"):
        return ["crate"], "lib"
    if kind == "bin":
        if not has_lib and path == pkg["dir"] / "src/main.rs":
            return ["crate"], "bin"
        return ["bin", name], "bin"
    if kind == "test":
        return ["tests", name], "test"
    if kind == "example":
        return ["examples", name], "example"
    if kind == "bench":
        return ["benches", name], "bench"
    if kind == "custom-build":
        return ["build"], "build"
    return [kind, name], kind


def root_prefix(segs):
    """The target-root part of a module path: crate, bin::x, tests::x, ..."""
    return segs[:1] if segs[:1] in (["crate"], ["build"]) else segs[:2]


def module_of(pkg, path):
    """(module path segments, context, is_root) for a file of a package."""
    roots = [(p, *target_prefix(pkg, k, n, p)) for k, n, p in pkg["targets"]]
    for p, prefix, ctx in roots:
        if p == path:
            return prefix, ctx, True
    cands = [(p, prefix, ctx) for p, prefix, ctx in roots if is_under(path, p.parent)]
    if not cands:
        return [], "other", False
    depth = max(len(p.parent.parts) for p, _, _ in cands)
    cands = [c for c in cands if len(c[0].parent.parts) == depth]
    order = {"lib": 0, "bin": 1}
    cands.sort(key=lambda c: (order.get(c[2], 2), c[1]))
    p, prefix, ctx = cands[0]
    if len(cands) > 1 and cands[0][1] != ["crate"] and not (p.name in ("main.rs", "lib.rs")):
        prefix = prefix[:1]  # shared module beside several single-file roots
    rel = path.relative_to(p.parent).with_suffix("").parts
    segs = list(rel)
    if segs and segs[-1] == "mod":
        segs = segs[:-1]
    return prefix + segs, ctx, False


# ---------------------------------------------------------------------------
# Clippy


def run_clippy(ws_root, cargo, pkg_ids):
    """(rows, note, failed). rows: (crate, abs path, line, col, lint, message)."""
    probe = subprocess.run([cargo, "clippy", "--version"], capture_output=True, text=True)
    if probe.returncode != 0:
        return [], "cargo clippy is not installed; skipped", False
    ws = Path(ws_root).resolve()
    if not (ws / "Cargo.lock").is_file():
        return [], "no Cargo.lock at the workspace root; skipped (clippy would create one; run it yourself)", False
    try:
        with tempfile.TemporaryDirectory(prefix="rust-inventory-") as tmp:
            env = dict(os.environ, CARGO_TARGET_DIR=tmp)
            cmd = [
                cargo, "clippy", "--workspace", "--all-targets", "--offline", "--locked", "--quiet",
                "--message-format=json", "--manifest-path", str(ws / "Cargo.toml"),
                "--", "-W", "clippy::await_holding_lock", "-W", "clippy::undocumented_unsafe_blocks",
            ]
            res = subprocess.run(cmd, cwd=str(ws), capture_output=True, text=True, env=env, timeout=3600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"clippy did not run: {exc}", True
    rows, errors = set(), []
    for line in res.stdout.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("reason") != "compiler-message":
            continue
        m = msg.get("message", {})
        code = (m.get("code") or {}).get("code") or ""
        if m.get("level") == "error" and not errors:
            errors.append(m.get("message", ""))
        if code not in CLIPPY_LINTS:
            continue
        spans = [s for s in m.get("spans", []) if s.get("is_primary")] or m.get("spans", [])
        if not spans:
            continue
        s = spans[0]
        fpath = Path(s["file_name"])
        if not fpath.is_absolute():
            fpath = ws / fpath
        rows.add((pkg_ids.get(msg.get("package_id"), ""), fpath.resolve(), s["line_start"], s["column_start"], code, m.get("message", "")))
    if res.returncode != 0:
        why = errors[0] if errors else (res.stderr.strip().splitlines() or [f"exit {res.returncode}"])[-1]
        return sorted(rows), f"clippy failed (exit {res.returncode}): {clip(why, 160)}", True
    return sorted(rows), "ran", False


# ---------------------------------------------------------------------------
# Output


def write_csv(out, name, header, rows, chunk):
    """Write NAME.csv, or NAME.partNN.csv chunks of at most `chunk` rows. Stale
    copies of this output from an earlier run (and nothing else) are removed."""
    rows = list(rows)
    own = re.compile(re.escape(name) + r"(\.part\d+)?\.csv")
    for old in out.iterdir():
        if old.is_file() and own.fullmatch(old.name):
            old.unlink()
    written = []
    parts = [rows[i : i + chunk] for i in range(0, len(rows), chunk)] or [[]]
    for n, part in enumerate(parts, 1):
        fname = f"{name}.csv" if len(parts) == 1 else f"{name}.part{n:02d}.csv"
        with open(out / fname, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(header)
            w.writerows(part)
        written.append(fname)
    return written


def md_cell(v):
    return str(v).replace("|", "\\|") if v != "" else "-"


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        epilog=__doc__.split("\n\n", 1)[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--root", default=".", help="Cargo workspace or crate to inventory (default: .)")
    ap.add_argument("--out", metavar="DIR", help="directory to create and write the CSVs into (summary still goes to stdout)")
    ap.add_argument("--chunk", type=int, default=500, help="max data rows per CSV part (default: 500, per audit.md)")
    ap.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                    help="glob matched against paths relative to --root to skip (repeatable), e.g. 'gen/*' or "
                         "'crates/legacy'; hidden dirs, dirs starting with '_', node_modules, vendor, target, "
                         "dist, build, __pycache__ and testdata are always skipped")
    ap.add_argument("--no-cargo", action="store_true", help="do not run cargo even if present; read Cargo.toml files instead")
    ap.add_argument("--clippy", action="store_true",
                    help=f"also run `{CLIPPY_CMD}` and add its findings. WARNING: this compiles the workspace, "
                         "so build.rs scripts and proc macros from the repository execute (not sandboxed; they may "
                         "touch the network or filesystem). Use only on code you trust. Runs --offline --locked into "
                         "a temporary target dir; skipped without a Cargo.lock")
    args = ap.parse_args(argv)
    if args.chunk < 1:
        ap.error("--chunk must be at least 1")
    root = Path(args.root).resolve()
    if not root.is_dir():
        ap.error(f"--root {args.root!r} is not a directory")

    excludes = [e.strip("/").replace("\\", "/") for e in args.exclude]
    manifests, rs_files, skipped, walk_errors = walk(root, excludes)
    cargo = None if args.no_cargo else shutil.which("cargo")
    notes, failed = [], False
    pkgs, ws_root, pkg_ids = None, None, {}
    meta_basis = "Cargo.toml (INFERENCE)"
    if cargo:
        pkgs, ws_root, err = metadata_packages(root, cargo)
        if err:
            notes.append(f"cargo metadata failed: {err}; crate list read from Cargo.toml files (INFERENCE)")
            failed = True
            pkgs = None
        else:
            pkg_ids = {p["id"]: p["name"] for p in pkgs}
            meta_basis = "cargo-metadata"
            # apply the same discovery skips / --exclude as the lexical scan
            found = {m.resolve() for m in manifests}
            for pk in pkgs:
                if pk["manifest"] not in found:
                    notes.append(f"workspace member {pk['name']} ({pk['manifest'].relative_to(root).as_posix()}) "
                                 "skipped by discovery rules / --exclude")
            pkgs = [pk for pk in pkgs if pk["manifest"] in found]
    elif not args.no_cargo:
        notes.append("cargo metadata unavailable: cargo not found on PATH; crate list read from Cargo.toml files (INFERENCE)")
    else:
        notes.append("cargo metadata skipped (--no-cargo); crate list read from Cargo.toml files (INFERENCE)")
    if pkgs is None:
        pkgs = manifest_packages(root, manifests)
    if not pkgs:
        msg = f"no Cargo package found under {root}"
        if not cargo and not args.no_cargo:
            print(f"error: cargo not found on PATH and {msg}", file=sys.stderr)
            return 3
        print(f"error: {msg}", file=sys.stderr)
        return 2
    pkgs.sort(key=lambda p: p["name"])

    # assign files to the deepest package dir; files under a non-package manifest are unreviewed
    pkg_dirs = {p["dir"]: p for p in pkgs}
    manifest_dirs = sorted({m.parent for m in manifests}, key=lambda d: -len(d.parts))
    unreviewed = list(walk_errors)
    failed = failed or bool(walk_errors)
    per_file = []  # (pkg, path, scan, module, ctx)
    for f in rs_files:
        owner = next((d for d in manifest_dirs if is_under(f, d)), None)
        pkg = pkg_dirs.get(owner) if owner else None
        rel = f.relative_to(root).as_posix()
        if pkg is None:
            unreviewed.append(f"{rel} (not inside a scanned Cargo package)")
            continue
        try:
            scan = FileScan(f.read_text(encoding="utf-8", errors="replace"))
        except (OSError, RecursionError) as exc:
            unreviewed.append(f"{rel} ({exc.__class__.__name__}: unreadable or unparseable)")
            failed = True
            continue
        segs, ctx, _ = module_of(pkg, f)
        per_file.append((pkg, f, scan, segs, ctx))

    # file-level gates: inner #![cfg] plus the cfg on the parent's `mod x;`
    by_mod = {(p["name"], tuple(s)): (scan, s) for p, _, scan, s, _ in per_file}
    gates = {}

    def file_gate(pname, segs):
        key = (pname, tuple(segs))
        if key in gates:
            return gates[key]
        gates[key] = ([], False)
        scan = by_mod.get(key, (None,))[0]
        feat, test = [], False
        if scan is not None:
            preds = cfg_preds(scan.inner_attrs)
            feat, test = feature_preds(preds), any(is_test_pred(p) for p in preds)
        # the nearest ancestor *file* declares this one, possibly inside inline mods
        for k in range(len(segs) - 1, 0, -1):
            parent = by_mod.get((pname, tuple(segs[:k])))
            if parent:
                pf, pt = file_gate(pname, segs[:k])
                df, dt = parent[0].mod_decls.get(tuple(segs[k:]), ([], False))
                feat, test = pf + df + feat, pt or dt or test
                break
        gates[key] = (feat, test)
        return gates[key]

    items, files_rows, tallies = [], [], []
    stats = {p["name"]: {"items": 0, "ub": 0, "uf": 0, "tests": 0, "doctests": 0} for p in pkgs}
    for pkg, f, scan, segs, ctx in per_file:
        rel = f.relative_to(root).as_posix()
        gfeat, gtest = file_gate(pkg["name"], segs)
        gtest = gtest or ctx == "test"
        name = pkg["name"]
        n_items = 0
        for it in scan.items:
            kind = it["kind"]
            if gtest and not kind.startswith("test:"):
                kind = "test:" + kind
            # #[macro_export] macros live at the root of their target
            mod = (root_prefix(segs) if it["at_root"] else segs) + it["module"]
            feat = sorted(set(gfeat + it["feature"]), key=(gfeat + it["feature"]).index)
            items.append([name, "::".join(mod) or "crate", kind, it["name"], it["signature"], it["doc_status"],
                          "; ".join(feat), rel, it["line"], LEXICAL])
            n_items += 1
        ub = uf = 0
        for line, cat, enc, safety, detail, off in scan.tallies():
            tctx = "test" if (gtest or scan.in_test_span(off)) else ctx
            tallies.append([name, rel, line, cat, enc, safety, detail, tctx, LEXICAL])
            ub += cat == "unsafe_block"
            uf += cat == "unsafe_fn"
        for line, detail, fn in scan.entrypoints:
            tallies.append([name, rel, line, "entrypoint", fn, "", detail, ctx, LEXICAL])
        dt = scan.doctests() if ctx == "lib" else 0
        st = stats[name]
        st["items"] += n_items
        st["ub"] += ub
        st["uf"] += uf
        st["tests"] += scan.tests
        st["doctests"] += dt
        files_rows.append([name, rel, "::".join(segs), ctx, scan.src.count("\n") + (0 if scan.src.endswith("\n") or not scan.src else 1),
                           n_items, ub, uf, scan.tests, scan.module_doc()])

    clippy_note = None
    if args.clippy:
        if not cargo:
            clippy_note = "requested but cargo is unavailable" + (" (--no-cargo)" if args.no_cargo else " (not on PATH)")
        else:
            rows, clippy_note, cfail = run_clippy(ws_root or root, cargo, pkg_ids)
            failed = failed or cfail
            scans = {f: scan for _, f, scan, _, _ in per_file}
            for crate, fpath, line, col, code, message in rows:
                rel = fpath.relative_to(root).as_posix() if is_under(fpath, root) else fpath.as_posix()
                enc = ""
                scan = scans.get(fpath)
                if scan and line - 1 < len(scan.line_starts):
                    off = scan.line_starts[line - 1] + col - 1
                    idx = bisect.bisect_left([t.start for t in scan.toks], off)
                    enc = scan.enclosing_fn(idx)
                tallies.append([crate, rel, line, "clippy:" + code.split("::")[-1], enc, "", clip(message, 160), "", "clippy"])

    items.sort(key=lambda r: (r[0], r[1], r[3], r[2], r[7], r[8]))
    files_rows.sort(key=lambda r: (r[0], r[1]))
    tallies.sort(key=lambda r: (r[0], r[1], r[2], r[3], r[6]))

    ws_rows, crate_rows = [], []
    for p in pkgs:
        kinds = sorted({k for k, _, _ in p["targets"] if k in ("lib", "proc-macro", "bin")})
        kind = ";".join(kinds) or "?"
        feats = p["features"]
        default = feats.get("default", []) if isinstance(feats.get("default", []), list) else []
        build_rs = "yes" if any(k == "custom-build" for k, _, _ in p["targets"]) else "no"
        targets = ";".join(sorted(f"{k}:{n}" for k, n, _ in p["targets"]))
        d = p["deps"]
        ws_rows.append([p["name"], p["version"], kind, p["edition"], p["msrv"], ";".join(sorted(default)),
                        ";".join(sorted(k for k in feats if k != "default")), d.get("normal", 0), d.get("dev", 0),
                        d.get("build", 0), build_rs, targets, p["manifest"].relative_to(root).as_posix(), meta_basis])
        st = stats[p["name"]]
        crate_rows.append([p["name"], kind, p["edition"], p["msrv"], d.get("normal", 0), st["items"], st["ub"], st["uf"],
                           st["tests"], st["doctests"], f"{meta_basis}; counts {LEXICAL}"])

    written = []
    if args.out:
        out = Path(args.out)
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(f"error: cannot create --out {args.out}: {exc}", file=sys.stderr)
            return 2
        written += write_csv(out, "workspace", ["crate", "version", "kind", "edition", "msrv", "default_features", "features",
                                                "deps_normal", "deps_dev", "deps_build", "build_rs", "targets", "manifest", "basis"], ws_rows, args.chunk)
        written += write_csv(out, "crate_index", ["crate", "kind", "edition", "msrv", "dep_count", "public_items", "unsafe_blocks",
                                                  "unsafe_fns", "tests", "doctests", "basis"], crate_rows, args.chunk)
        written += write_csv(out, "item_index", ["crate", "module_path", "kind", "name", "signature", "doc_status", "feature_gate",
                                                 "file", "line", "basis"], items, args.chunk)
        written += write_csv(out, "files", ["crate", "file", "module_path", "context", "lines", "pub_items", "unsafe_blocks",
                                            "unsafe_fns", "tests", "module_doc"], files_rows, args.chunk)
        written += write_csv(out, "tallies", ["crate", "file", "line", "category", "enclosing_fn", "safety_comment", "detail",
                                              "context", "basis"], tallies, args.chunk)

    # summary
    def count(cat, pred=lambda r: True):
        return sum(1 for r in tallies if r[3] == cat and r[8] == LEXICAL and pred(r))

    p = print
    p("# Rust audit inventory")
    p()
    p(f"- metadata: {meta_basis}" + (f" ({len(pkgs)} packages)"))
    for n in notes:
        p(f"- {n}")
    p(f"- source files scanned: {len(per_file)}; public items: {len(items)}")
    p(f"- item_index, unsafe/spawn/lock counts and tallies are {LEXICAL}: comments and literals stripped, "
      "`pub` reachability and macro-generated items not resolved (rustdoc JSON needs nightly)")
    p()
    p("## Workspace")
    p()
    p("| crate | kind | edition | msrv | default features | features | deps n/d/b | build.rs |")
    p("|---|---|---|---|---|---|---|---|")
    for r in ws_rows:
        p("| " + " | ".join(md_cell(v) for v in (r[0], r[2], r[3], r[4], r[5], r[6], f"{r[7]}/{r[8]}/{r[9]}", r[10])) + " |")
    p()
    p("## crate_index")
    p()
    p("| crate | public items | unsafe blocks | unsafe fns | tests | doctests |")
    p("|---|---|---|---|---|---|")
    for r in crate_rows:
        p("| " + " | ".join(md_cell(v) for v in (r[0], r[5], r[6], r[7], r[8], r[9])) + " |")
    p()
    p(f"## Tallies ({LEXICAL}, evidence not verdicts)")
    p()
    p(f"- unsafe blocks: {count('unsafe_block')} ({count('unsafe_block', lambda r: r[5] == 'no')} without a preceding `// SAFETY:`)")
    p(f"- unsafe fns: {count('unsafe_fn')} ({count('unsafe_fn', lambda r: r[5] == 'no')} without `# Safety` doc or `// SAFETY:`)")
    p(f"- unsafe impl/trait/extern: {count('unsafe_impl') + count('unsafe_trait') + count('unsafe_extern')}")
    p(f"- spawn call sites: {count('spawn')} ({count('spawn', lambda r: 'detached=yes' in r[6])} with the JoinHandle discarded)")
    p(f"- lock guards alive at a later `.await`: {count('lock_across_await')} candidates")
    p(f"- entrypoints: {count('entrypoint')}")
    if clippy_note is not None:
        p("- clippy executed repository code (build.rs, proc macros) without a sandbox; use --clippy only on trusted code")
        n_clippy = sum(1 for r in tallies if r[8] == "clippy")
        p(f"- clippy: {clippy_note}; {n_clippy} findings (basis `clippy`)")
    p(f"- exact answer for unsafe docs and locks across `.await`: `{CLIPPY_CMD}`" + ("" if args.clippy else " (or rerun with --clippy)"))
    p()
    p("## UNREVIEWED/INACCESSIBLE")
    p()
    if unreviewed:
        for u in sorted(unreviewed):
            p(f"- {u}")
    else:
        p("- none")
    p()
    p("## Skipped during discovery")
    p()
    if skipped:
        for path, why in skipped:
            p(f"- {path} ({why})")
    else:
        p("- none")
    if written:
        p()
        p("## Files")
        p()
        p(f"Written to {args.out}: " + ", ".join(written))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

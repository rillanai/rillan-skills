# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Tests for skills/rust/scripts/inventory.py."""

import csv
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.skills._util import require_tools, require_working_tool, run_script, script_path

WS = Path(__file__).resolve().parent / "fixtures" / "ws"
LEX = "INFERENCE (lexical)"


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.reader(fh))


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


class InventoryLexical(unittest.TestCase):
    """Runs without cargo (--no-cargo)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name) / "out"
        cls.res = run_script("rust", "inventory.py", "--root", WS, "--out", cls.out, "--no-cargo")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def csv(self, name):
        return read_csv(self.out / name)

    def test_exit_and_files(self):
        self.assertEqual(self.res.returncode, 0, self.res.stderr)
        self.assertEqual(
            sorted(os.listdir(self.out)),
            ["crate_index.csv", "files.csv", "item_index.csv", "tallies.csv", "workspace.csv"],
        )
        self.assertIn("cargo metadata skipped (--no-cargo)", self.res.stdout)
        self.assertIn("cargo clippy -- -W clippy::await_holding_lock -W clippy::undocumented_unsafe_blocks", self.res.stdout)

    def test_workspace_from_manifests(self):
        self.assertEqual(
            self.csv("workspace.csv"),
            [
                ["crate", "version", "kind", "edition", "msrv", "default_features", "features", "deps_normal",
                 "deps_dev", "deps_build", "build_rs", "targets", "manifest", "basis"],
                ["fixture-cli", "0.2.0", "bin", "2024", "", "", "", "2", "0", "0", "no", "bin:fixture-cli",
                 "crates/cli/Cargo.toml", "Cargo.toml (INFERENCE)"],
                ["fixture-core", "0.1.0", "lib", "2021", "1.75", "std", "fancy;std", "1", "0", "0", "yes",
                 "custom-build:build-script-build;lib:fixture_core;test:smoke", "crates/core/Cargo.toml",
                 "Cargo.toml (INFERENCE)"],
            ],
        )

    def test_crate_index(self):
        basis = "Cargo.toml (INFERENCE); counts " + LEX
        self.assertEqual(
            self.csv("crate_index.csv"),
            [
                ["crate", "kind", "edition", "msrv", "dep_count", "public_items", "unsafe_blocks", "unsafe_fns",
                 "tests", "doctests", "basis"],
                ["fixture-cli", "bin", "2024", "", "2", "1", "0", "0", "0", "0", basis],
                ["fixture-core", "lib", "2021", "1.75", "1", "19", "3", "1", "2", "1", basis],
            ],
        )

    def test_item_index(self):
        rows = self.csv("item_index.csv")
        self.assertEqual(
            rows[0],
            ["crate", "module_path", "kind", "name", "signature", "doc_status", "feature_gate", "file", "line", "basis"],
        )
        got = [r[:9] for r in rows[1:]]
        lib, raw = "crates/core/src/lib.rs", "crates/core/src/raw.rs"
        self.assertEqual(
            got,
            [
                ["fixture-cli", "crate", "fn", "shown", "pub fn shown()", "undocumented", "", "crates/cli/src/main.rs", "9"],
                ["fixture-core", "crate", "trait", "Shape", "pub trait Shape", "documented", "", lib, "21"],
                ["fixture-core", "crate", "struct", "Widget", "pub struct Widget", "undocumented", "", lib, "16"],
                ["fixture-core", "crate", "method", "Widget::new", "pub fn new(id: u32) -> Self", "documented", "", lib, "27"],
                ["fixture-core", "crate", "fn", "add", "pub fn add(a: u32, b: u32) -> u32", "documented", "", lib, "12"],
                ["fixture-core", "crate", "fn", "deref", "pub unsafe fn deref(p: *const u8) -> u8", "documented", "", lib, "66"],
                ["fixture-core", "crate", "fn", "fancy", "pub fn fancy() -> &'static str", "undocumented", 'feature = "fancy"', lib, "42"],
                ["fixture-core", "crate", "fn", "label", "pub fn label() -> usize", "undocumented", "", lib, "71"],
                ["fixture-core", "crate", "mod", "raw", "pub mod raw", "undocumented", "", lib, "46"],
                ["fixture-core", "crate", "fn", "read_first", "pub fn read_first(v: &[u8]) -> u8", "undocumented", "", lib, "53"],
                ["fixture-core", "crate", "fn", "read_unchecked", "pub fn read_unchecked(v: &[u8]) -> u8", "undocumented", "", lib, "58"],
                ["fixture-core", "crate", "macro", "square", "macro_rules! square", "undocumented", "", lib, "35"],
                ["fixture-core", "crate::raw", "static", "COUNTER", "pub static COUNTER: Mutex<u32>", "undocumented", "", raw, "4"],
                ["fixture-core", "crate::raw", "const", "LIMIT", "pub const LIMIT: usize", "undocumented", "", raw, "6"],
                ["fixture-core", "crate::raw", "enum", "Mode", "pub enum Mode", "undocumented", "", raw, "8"],
                ["fixture-core", "crate::raw", "struct", "Wrapper", "pub struct Wrapper(pub *mut u8)", "undocumented", "", raw, "13"],
                ["fixture-core", "crate::raw", "fn", "bump", "pub async fn bump()", "undocumented", "", raw, "18"],
                ["fixture-core", "crate::raw", "fn", "bump_scoped", "pub async fn bump_scoped()", "undocumented", "", raw, "24"],
                ["fixture-core", "crate::raw", "fn", "start", "pub fn start()", "undocumented", "", raw, "34"],
                ["fixture-core", "tests::smoke", "test:fn", "helper", "pub fn helper() -> u32", "undocumented", "",
                 "crates/core/tests/smoke.rs", "1"],
            ],
        )
        self.assertTrue(all(r[9] == LEX for r in rows[1:]))
        names = {r[3] for r in rows}
        for fake in ("not_an_item", "commented_out", "fake", "hidden_helper", "private"):
            self.assertNotIn(fake, names)

    def test_tallies(self):
        rows = self.csv("tallies.csv")
        self.assertEqual(
            rows[0], ["crate", "file", "line", "category", "enclosing_fn", "safety_comment", "detail", "context", "basis"]
        )
        lib, raw = "crates/core/src/lib.rs", "crates/core/src/raw.rs"
        self.assertEqual(
            [r[:8] for r in rows[1:]],
            [
                ["fixture-cli", "crates/cli/src/main.rs", "5", "entrypoint", "main", "", "#[tokio::main] fn main", "bin"],
                ["fixture-core", "crates/core/build.rs", "1", "entrypoint", "main", "", "fn main", "build"],
                ["fixture-core", lib, "55", "unsafe_block", "read_first", "yes", "", "lib"],
                ["fixture-core", lib, "59", "unsafe_block", "read_unchecked", "no", "", "lib"],
                ["fixture-core", lib, "66", "unsafe_fn", "deref", "yes", "safety_doc=yes", "lib"],
                ["fixture-core", lib, "68", "unsafe_block", "deref", "yes", "", "lib"],
                ["fixture-core", raw, "16", "unsafe_impl", "", "yes", "impl Send for Wrapper", "lib"],
                ["fixture-core", raw, "19", "lock_across_await", "bump", "", "guard=guard;method=lock;await_line=20", "lib"],
                ["fixture-core", raw, "35", "spawn", "start", "", "call=tokio::spawn;handle=discarded;detached=yes", "lib"],
                ["fixture-core", raw, "36", "spawn", "start", "", "call=tokio::spawn;handle=bound;detached=unknown;binding=handle;next_use=drop@37", "lib"],
            ],
        )
        self.assertTrue(all(r[8] == LEX for r in rows[1:]))

    def test_files(self):
        rows = self.csv("files.csv")
        self.assertEqual(
            rows,
            [
                ["crate", "file", "module_path", "context", "lines", "pub_items", "unsafe_blocks", "unsafe_fns", "tests", "module_doc"],
                ["fixture-cli", "crates/cli/src/main.rs", "crate", "bin", "9", "1", "0", "0", "0", "Command-line entry point."],
                ["fixture-core", "crates/core/build.rs", "build", "build", "1", "0", "0", "0", "0", ""],
                ["fixture-core", "crates/core/src/lib.rs", "crate", "lib", "85", "11", "3", "1", "1", "Core library for the fixture workspace."],
                ["fixture-core", "crates/core/src/raw.rs", "crate::raw", "lib", "38", "7", "0", "0", "0", "Shared state and async helpers."],
                ["fixture-core", "crates/core/tests/smoke.rs", "tests::smoke", "test", "8", "1", "0", "0", "1", ""],
            ],
        )

    def test_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            again = run_script("rust", "inventory.py", "--root", WS, "--out", tmp, "--no-cargo")
            self.assertEqual(again.returncode, 0, again.stderr)
            for name in os.listdir(self.out):
                self.assertEqual((Path(tmp) / name).read_bytes(), (self.out / name).read_bytes(), name)


class InventoryEdgeCases(unittest.TestCase):
    def test_literals_comments_and_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "Cargo.toml", '[package]\nname = "edge"\nversion = "0.1.0"\nedition = "2021"\n')
            write(tmp, "src/lib.rs", "\n".join([
                "/* outer /* nested unsafe {} */ pub fn nope() {} */",
                'pub const RAW: &str = r##"unsafe { "# pub fn nope2() }"##;',
                "pub const B: &[u8] = b\"unsafe {\";",
                "pub const Q: char = '\\'';",
                "pub fn life<'a>(x: &'a str) -> &'a str { x }",
                '#[cfg(all(feature = "a", unix))]',
                "pub mod gated {",
                "    pub struct Inner;",
                "}",
                '#[cfg(feature = "b")]',
                "mod file_gated;",
                "#[cfg(test)]",
                "mod t { pub fn in_test() { unsafe { } } }",
                "#[test]",
                "pub fn check() {}",
                '#[cfg(feature = "a")]',
                "#[cfg(test)]",
                "mod outer { mod leaf; }",
                "",
            ]))
            write(tmp, "src/file_gated.rs", "pub fn deep() {}\n")
            write(tmp, "src/outer/leaf.rs", "pub fn leafy() { unsafe { } }\n")
            out = Path(tmp) / "out"
            res = run_script("rust", "inventory.py", "--root", tmp, "--out", out, "--no-cargo")
            self.assertEqual(res.returncode, 0, res.stderr)
            items = {r[3]: r for r in read_csv(out / "item_index.csv")[1:]}
            self.assertEqual(sorted(items), ["B", "Inner", "Q", "RAW", "check", "deep", "gated", "in_test", "leafy", "life"])
            self.assertEqual(items["check"][1:3], ["crate", "test:fn"])
            # inherited through an inline module into a file module
            self.assertEqual(items["leafy"][1:3], ["crate::outer::leaf", "test:fn"])
            self.assertEqual(items["leafy"][6], 'feature = "a"')
            self.assertEqual(items["Inner"][1], "crate::gated")
            self.assertEqual(items["Inner"][6], 'all(feature = "a", unix)')
            self.assertEqual(items["deep"][1:3], ["crate::file_gated", "fn"])
            self.assertEqual(items["deep"][6], 'feature = "b"')
            self.assertEqual(items["in_test"][1:3], ["crate::t", "test:fn"])
            tallies = read_csv(out / "tallies.csv")[1:]
            self.assertEqual([(r[1], r[2], r[3], r[4], r[7]) for r in tallies], [
                ("src/lib.rs", "13", "unsafe_block", "in_test", "test"),
                ("src/outer/leaf.rs", "1", "unsafe_block", "leafy", "test"),
            ])

    def test_spawn_handles(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "Cargo.toml", '[package]\nname = "sp"\nversion = "0.1.0"\nedition = "2021"\n')
            write(tmp, "src/lib.rs", "\n".join([
                "use tokio::spawn;",
                "pub async fn go() {",
                "    let unused = spawn(async {});",
                "    let kept = tokio::spawn(async {});",
                "    kept.abort();",
                "    let _ = tokio::task::spawn_blocking(|| ());",
                "    tokio::spawn(async {}).await.ok();",
                "    std::thread::spawn(|| ());",
                "}",
                "",
            ]))
            out = Path(tmp) / "out"
            res = run_script("rust", "inventory.py", "--root", tmp, "--out", out, "--no-cargo")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual([(r[2], r[6]) for r in read_csv(out / "tallies.csv")[1:]], [
                ("3", "call=spawn;handle=bound;detached=unknown;binding=unused;next_use=none"),
                ("4", "call=tokio::spawn;handle=bound;detached=unknown;binding=kept;next_use=5"),
                ("6", "call=tokio::task::spawn_blocking;handle=let_underscore;detached=yes"),
                ("7", "call=tokio::spawn;handle=awaited;detached=no"),
            ])

    def test_chunking(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            res = run_script("rust", "inventory.py", "--root", WS, "--out", out, "--no-cargo", "--chunk", "8")
            self.assertEqual(res.returncode, 0, res.stderr)
            parts = sorted(p for p in os.listdir(out) if p.startswith("item_index"))
            self.assertEqual(parts, ["item_index.part01.csv", "item_index.part02.csv", "item_index.part03.csv"])
            sizes = [len(read_csv(out / p)) - 1 for p in parts]
            self.assertEqual(sizes, [8, 8, 4])
            # rerun into the same --out: stale parts go, unrelated files stay
            (out / "notes.txt").write_text("keep", encoding="utf-8")
            res = run_script("rust", "inventory.py", "--root", WS, "--out", out, "--no-cargo")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(sorted(p for p in os.listdir(out) if p.startswith("item_index")), ["item_index.csv"])
            self.assertEqual((out / "notes.txt").read_text(encoding="utf-8"), "keep")
            # cleanup is exact: only NAME.csv and NAME.partNN.csv (digits) are ours
            for keep in ("item_index.part01.backup.csv", "item_index.part-notes.csv"):
                (out / keep).write_text("keep", encoding="utf-8")
            res = run_script("rust", "inventory.py", "--root", WS, "--out", out, "--no-cargo", "--chunk", "8")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(sorted(p for p in os.listdir(out) if p.startswith("item_index")), [
                "item_index.part-notes.csv", "item_index.part01.backup.csv", "item_index.part01.csv",
                "item_index.part02.csv", "item_index.part03.csv",
            ])

    def test_hostile_names_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "Cargo.toml", '[package]\nname = "h"\nversion = "0.1.0"\nedition = "2021"\n')
            write(tmp, "src/lib.rs", "pub fn ok() {}\n")
            write(tmp, "src/-rf/mod.rs", "pub fn bad() {}\n")
            write(tmp, "src/--x.rs", "pub fn bad2() {}\n")
            out = Path(tmp) / "out"
            res = run_script("rust", "inventory.py", "--root", tmp, "--out", out, "--no-cargo")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual([r[3] for r in read_csv(out / "item_index.csv")[1:]], ["ok"])

    def test_hidden_and_excluded_copies_not_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = "pub fn one() { unsafe { } }\n"
            manifest = '[package]\nname = "w"\nversion = "0.1.0"\nedition = "2021"\n'
            write(tmp, "Cargo.toml", manifest)
            write(tmp, "src/lib.rs", src)
            for copy in (".claude/worktrees/agent-x", "vendor/dep", "target/debug/build/x", "gen/dup",
                         "testdata/case", "_old/copy"):
                write(tmp, f"{copy}/Cargo.toml", manifest.replace('"w"', '"copy"'))
                write(tmp, f"{copy}/src/lib.rs", src)
            out = Path(tmp) / "out"
            res = run_script("rust", "inventory.py", "--root", tmp, "--out", out, "--no-cargo", "--exclude", "gen/*")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual([r[0] for r in read_csv(out / "crate_index.csv")[1:]], ["w"])
            self.assertEqual([r[3] for r in read_csv(out / "item_index.csv")[1:]], ["one"])
            self.assertEqual(len(read_csv(out / "tallies.csv")), 2)
            for line in ("- .claude/ (hidden)", "- gen/dup/ (--exclude)", "- target/ (default skip)",
                         "- testdata/ (default skip)", "- _old/ (default skip)",
                         "- vendor/ (default skip)"):
                self.assertIn(line, res.stdout)

    def test_summary_only_without_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = run_script("rust", "inventory.py", "--root", WS, "--no-cargo", cwd=tmp)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("# Rust audit inventory", res.stdout)
            self.assertEqual(os.listdir(tmp), [])

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs POSIX permissions")
    def test_unreadable_dir_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "Cargo.toml", '[package]\nname = "u"\nversion = "0.1.0"\nedition = "2021"\n')
            write(tmp, "src/lib.rs", "pub fn ok() {}\n")
            locked = Path(tmp) / "src" / "locked"
            locked.mkdir()
            locked.chmod(0)
            try:
                res = run_script("rust", "inventory.py", "--root", tmp, "--no-cargo")
            finally:
                locked.chmod(0o755)
            self.assertEqual(res.returncode, 1, res.stderr)
            self.assertNotIn("Traceback", res.stderr)
            self.assertIn("- src/locked/ (PermissionError: unreadable directory)", res.stdout)

    def test_symlinked_dir_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "Cargo.toml", '[package]\nname = "s"\nversion = "0.1.0"\nedition = "2021"\n')
            write(tmp, "src/lib.rs", "pub fn ok() {}\n")
            write(tmp, "elsewhere/x.rs", "pub fn dup() {}\n")
            try:
                os.symlink(Path(tmp) / "elsewhere", Path(tmp) / "src" / "linked", target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"cannot create symlinks: {exc}")
            out = Path(tmp) / "out"
            res = run_script("rust", "inventory.py", "--root", tmp, "--out", out, "--no-cargo")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("- src/linked/ (symlink)", res.stdout)
            self.assertNotIn("src/linked", (out / "item_index.csv").read_text(encoding="utf-8"))

    def test_clippy_help_warns_about_code_execution(self):
        res = run_script("rust", "inventory.py", "--help")
        self.assertEqual(res.returncode, 0, res.stderr)
        flat = " ".join(res.stdout.split())
        self.assertIn("build.rs scripts and proc macros", flat)
        self.assertIn("Use only on code you trust", flat)

    def test_usage_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(run_script("rust", "inventory.py", "--root", Path(tmp) / "missing").returncode, 2)
            self.assertEqual(run_script("rust", "inventory.py", "--root", tmp, "--no-cargo").returncode, 2)
            self.assertEqual(run_script("rust", "inventory.py", "--chunk", "0").returncode, 2)

    def run_without_cargo(self, root, *args):
        with tempfile.TemporaryDirectory() as empty:
            env = dict(os.environ, PATH=empty, PYTHONDONTWRITEBYTECODE="1")
            return subprocess.run(
                [sys.executable, str(script_path("rust", "inventory.py")), "--root", str(root), *map(str, args)],
                env=env, capture_output=True, text=True, timeout=300,
            )

    def test_cargo_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = self.run_without_cargo(tmp)
            self.assertEqual(res.returncode, 3, res.stderr)
            self.assertIn("cargo not found", res.stderr)
            out = Path(tmp) / "out"
            res = self.run_without_cargo(WS, "--out", out, "--clippy")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("cargo metadata unavailable: cargo not found on PATH", res.stdout)
            self.assertIn("clippy: requested but cargo is unavailable", res.stdout)
            self.assertEqual(len(read_csv(out / "item_index.csv")), 21)


class InventoryCargo(unittest.TestCase):
    def setUp(self):
        require_tools("cargo")

    def test_metadata_matches_manifest_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "meta", Path(tmp) / "lex"
            res = run_script("rust", "inventory.py", "--root", WS, "--out", a)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("- metadata: cargo-metadata (2 packages)", res.stdout)
            self.assertEqual(run_script("rust", "inventory.py", "--root", WS, "--out", b, "--no-cargo").returncode, 0)
            ws = read_csv(a / "workspace.csv")
            self.assertEqual([r[-1] for r in ws[1:]], ["cargo-metadata", "cargo-metadata"])
            strip = lambda rows: [r[:-1] for r in rows]  # noqa: E731
            self.assertEqual(strip(ws), strip(read_csv(b / "workspace.csv")))
            for name in ("item_index.csv", "tallies.csv", "files.csv"):
                self.assertEqual(read_csv(a / name), read_csv(b / name), name)
            self.assertFalse((WS / "Cargo.lock").exists(), "metadata must not write a lockfile")

    def test_metadata_respects_exclude(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "meta", Path(tmp) / "lex"
            res = run_script("rust", "inventory.py", "--root", WS, "--out", a, "--exclude", "crates/cli")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("workspace member fixture-cli (crates/cli/Cargo.toml) skipped", res.stdout)
            run_script("rust", "inventory.py", "--root", WS, "--out", b, "--exclude", "crates/cli", "--no-cargo")
            for name in ("workspace.csv", "crate_index.csv"):
                meta, lex = read_csv(a / name), read_csv(b / name)
                self.assertEqual([r[0] for r in meta[1:]], ["fixture-core"], name)
                self.assertEqual([r[:-1] for r in meta], [r[:-1] for r in lex], name)

    def test_clippy_without_lockfile_is_skipped(self):
        res = run_script("rust", "inventory.py", "--root", WS, "--clippy")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue("no Cargo.lock" in res.stdout or "not installed" in res.stdout, res.stdout)

    def test_clippy_findings(self):
        require_working_tool("cargo", "clippy", "--version")
        with tempfile.TemporaryDirectory() as tmp:
            crate = Path(tmp) / "crate"
            write(crate, "Cargo.toml", '[package]\nname = "clt"\nversion = "0.1.0"\nedition = "2021"\n')
            write(crate, "src/lib.rs", "\n".join([
                "use std::sync::Mutex;",
                "",
                "pub fn first(v: &[u8]) -> u8 {",
                "    unsafe { *v.as_ptr() }",
                "}",
                "",
                "pub async fn hold(m: &Mutex<u32>) {",
                "    let g = m.lock().unwrap();",
                "    std::future::ready(()).await;",
                "    drop(g);",
                "}",
                "",
            ]))
            gen = subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=crate, capture_output=True, text=True)
            self.assertEqual(gen.returncode, 0, gen.stderr)
            out = Path(tmp) / "out"
            res = run_script("rust", "inventory.py", "--root", crate, "--out", out, "--clippy", timeout=900)
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            self.assertIn("- clippy: ran; 2 findings", res.stdout)
            rows = [(r[2], r[3], r[4], r[8]) for r in read_csv(out / "tallies.csv")[1:]]
            self.assertEqual(rows, [
                ("4", "clippy:undocumented_unsafe_blocks", "first", "clippy"),
                ("4", "unsafe_block", "first", LEX),
                ("8", "clippy:await_holding_lock", "hold", "clippy"),
                ("8", "lock_across_await", "hold", LEX),
            ])
            self.assertFalse((crate / "target").exists(), "clippy must build into a temporary target dir")


if __name__ == "__main__":
    unittest.main()

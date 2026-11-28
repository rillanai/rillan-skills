# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Tests for skills/go/scripts/inventory.py against the fixture module in
fixtures/basic (see audit.md PHASE 1 and PHASE 2)."""

import csv
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.skills._util import load_script, require_tools, run_script, script_path

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "basic"
SCRIPT = "inventory.py"


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.reader(fh))


class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="go-inventory-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def inventory(self, *extra, root=FIXTURE):
        out = self.tmp / "out"
        res = run_script("go", SCRIPT, "--root", root, "--out", out, "--no-deadcode", *extra)
        return res, out

    def test_function_index(self):
        require_tools("go")
        res, out = self.inventory()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(read_csv(out / "function_index.csv"), [
            ["package", "file", "line", "kind", "receiver", "name", "exported", "doc",
             "signature", "lines", "flags", "callers", "callees", "deadcode"],
            ["example.com/fixture/cmd/app", "cmd/app/main.go", "13", "init", "", "init", "no", "no", "()", "1", "", "", "", ""],
            ["example.com/fixture/cmd/app", "cmd/app/main.go", "15", "main", "", "main", "no", "no", "()", "6", "", "", "", ""],
            ["example.com/fixture/greet", "greet/greet.go", "17", "method", "*Greeter", "Greet", "yes", "yes", "(name string) string", "3", "", "", "", ""],
            ["example.com/fixture/greet", "greet/greet.go", "22", "func", "", "Hello", "yes", "yes", "(name string) string", "3", "", "", "", ""],
            ["example.com/fixture/greet", "greet/greet.go", "26", "func", "", "normalize", "no", "no", "(s string) string", "6", "", "", "", ""],
            ["example.com/fixture/greet", "greet/greet_test.go", "5", "test", "", "TestHello", "yes", "no", "(t *testing.T)", "5", "test", "", "", ""],
            ["example.com/fixture/greet", "greet/tool.go", "5", "main", "", "main", "no", "no", "()", "1", "build-ignored", "", "", ""],
            ["example.com/fixture/greet", "greet/zz_generated.go", "5", "func", "", "generatedHelper", "no", "no", "() int", "1", "generated", "", "", ""],
            ["example.com/fixture/greet_test", "greet/example_test.go", "9", "example", "", "ExampleHello", "yes", "no", "()", "4", "test", "", "", ""],
            ["example.com/fixture/internal/util", "internal/util/util.go", "12", "method", "Set[T]", "Add", "yes", "yes", "(v T)", "1", "", "", "", ""],
            ["example.com/fixture/internal/util", "internal/util/util.go", "15", "func", "", "Trim", "yes", "yes", "(s string) string", "1", "", "", "", ""],
            ["example.com/fixture/internal/util", "internal/util/util.go", "18", "func", "", "Unused", "yes", "yes", "(a int, b int) int", "6", "", "", "", ""],
        ])

    def test_package_index(self):
        require_tools("go")
        res, out = self.inventory()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(read_csv(out / "package_index.csv"), [
            ["package", "name", "dir", "kind", "go_files", "test_files", "ignored_files", "funcs", "methods",
             "tests", "exported", "doc", "imports_internal", "imports_external", "imports_std", "imported_by",
             "deadcode_unreachable", "error"],
            ["example.com/fixture/cmd/app", "main", "cmd/app", "command", "1", "0", "0", "2", "0", "0", "0", "yes",
             "example.com/fixture/greet", "", "4", "", "", ""],
            ["example.com/fixture/greet", "greet", "greet", "library", "2", "2", "1", "4", "1", "2", "5", "yes",
             "example.com/fixture/internal/util", "", "0", "example.com/fixture/cmd/app", "", ""],
            ["example.com/fixture/internal/util", "util", "internal/util", "library", "1", "0", "0", "2", "1", "0", "5", "no",
             "", "", "1", "example.com/fixture/greet", "", ""],
        ])

    def test_phase1_artifacts(self):
        require_tools("go")
        res, out = self.inventory()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(read_csv(out / "entrypoints.csv"), [
            ["kind", "package", "file", "line", "symbol", "detail", "note"],
            ["env", "example.com/fixture/cmd/app", "cmd/app/main.go", "18", "os.LookupEnv", "APP_TOKEN", "possible secret source (INFERENCE)"],
            ["env", "example.com/fixture/cmd/app", "cmd/app/main.go", "19", "os.Getenv", "APP_NAME", ""],
            ["init", "example.com/fixture/cmd/app", "cmd/app/main.go", "13", "init", "", ""],
            ["main", "example.com/fixture/cmd/app", "cmd/app/main.go", "15", "main", "", ""],
            ["main", "example.com/fixture/greet", "greet/tool.go", "5", "main", "", "build-ignored file"],
            ["signal", "example.com/fixture/cmd/app", "cmd/app/main.go", "16", "os/signal.NotifyContext", "", ""],
        ])
        self.assertEqual(read_csv(out / "inventory_symbols.csv"), [
            ["package", "file", "line", "kind", "receiver", "name", "doc", "signature"],
            ["example.com/fixture/greet", "greet/greet.go", "7", "const", "", "DefaultName", "yes", ""],
            ["example.com/fixture/greet", "greet/greet.go", "9", "var", "", "Version", "no", ""],
            ["example.com/fixture/greet", "greet/greet.go", "12", "type", "", "Greeter", "yes", "struct"],
            ["example.com/fixture/greet", "greet/greet.go", "17", "method", "*Greeter", "Greet", "yes", "(name string) string"],
            ["example.com/fixture/greet", "greet/greet.go", "22", "func", "", "Hello", "yes", "(name string) string"],
            ["example.com/fixture/internal/util", "internal/util/util.go", "6", "type", "", "ID", "yes", "= string"],
            ["example.com/fixture/internal/util", "internal/util/util.go", "9", "type", "", "Set", "yes", "[T comparable] map[T]struct{}"],
            ["example.com/fixture/internal/util", "internal/util/util.go", "12", "method", "Set[T]", "Add", "yes", "(v T)"],
            ["example.com/fixture/internal/util", "internal/util/util.go", "15", "func", "", "Trim", "yes", "(s string) string"],
            ["example.com/fixture/internal/util", "internal/util/util.go", "18", "func", "", "Unused", "yes", "(a int, b int) int"],
        ])
        self.assertEqual(read_csv(out / "inventory_files.csv"), [
            ["path", "dir", "kind", "package", "flags", "lines", "exported"],
            ["README.md", ".", "other", "", "", "1", ""],
            ["cmd/app/main.go", "cmd/app", "go", "example.com/fixture/cmd/app", "", "20", "0"],
            ["go.mod", ".", "go.mod", "", "", "3", ""],
            ["greet/example_test.go", "greet", "go", "example.com/fixture/greet_test", "test", "12", ""],
            ["greet/greet.go", "greet", "go", "example.com/fixture/greet", "", "31", "5"],
            ["greet/greet_test.go", "greet", "go", "example.com/fixture/greet", "test", "9", ""],
            ["greet/tool.go", "greet", "go", "example.com/fixture/greet", "build-ignored", "5", "0"],
            ["greet/zz_generated.go", "greet", "go", "example.com/fixture/greet", "generated", "5", "0"],
            ["internal/util/util.go", "internal/util", "go", "example.com/fixture/internal/util", "", "23", "5"],
        ])
        self.assertEqual(read_csv(out / "inventory_dirs.csv"), [
            ["dir", "files", "go_files", "test_files", "package"],
            [".", "2", "0", "0", ""],
            ["cmd/app", "1", "1", "0", "example.com/fixture/cmd/app"],
            ["greet", "5", "3", "2", "example.com/fixture/greet"],
            ["internal/util", "1", "1", "0", "example.com/fixture/internal/util"],
        ])

    def test_summary(self):
        require_tools("go")
        res, _ = self.inventory()
        self.assertEqual(res.returncode, 0, res.stderr)
        for line in (
            "- .go files: 7 (test: 2, generated: 1, build-ignored: 1, unlisted: 0)",
            "- packages: 3 (command: 1, library: 2, load errors: 0)",
            "- functions: 12 (example: 1, func: 5, init: 1, main: 2, method: 2, test: 1)",
            "- exported symbols (non-test): 10",
            "- command `example.com/fixture/cmd/app`: cmd/app/main.go:15",
            "- env vars read (literal names): `APP_NAME`, `APP_TOKEN`",
            "- deadcode: not run: --no-deadcode - evidence gap",
            "- function_index.csv: 12 rows",
        ):
            self.assertIn(line, res.stdout.splitlines())
        self.assertIn("INFERENCE: `callers`/`callees` are blank", res.stdout)

    def test_deterministic(self):
        require_tools("go")
        first, out = self.inventory()
        a = {p.name: p.read_bytes() for p in out.iterdir()}
        second, _ = self.inventory()
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(a, {p.name: p.read_bytes() for p in out.iterdir()})

    def test_parts(self):
        require_tools("go")
        out = self.tmp / "out"
        out.mkdir()
        (out / "function_index.csv").write_text("stale\n", encoding="utf-8")
        (out / "notes.txt").write_text("keep\n", encoding="utf-8")
        (out / "function_index_notes.csv").write_text("keep\n", encoding="utf-8")
        res, _ = self.inventory()
        whole = read_csv(out / "function_index.csv")
        res, _ = self.inventory("--rows-per-part", "5")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse((out / "function_index.csv").exists())
        names = sorted(p.name for p in out.glob("function_index.part*.csv"))
        self.assertEqual(names, ["function_index.part01.csv", "function_index.part02.csv", "function_index.part03.csv"])
        parts = [read_csv(out / n) for n in names]
        self.assertEqual([len(p) - 1 for p in parts], [5, 5, 2])
        for p in parts:
            self.assertEqual(p[0], whole[0])
        self.assertEqual([r for p in parts for r in p[1:]], whole[1:])
        self.assertIn("- function_index.part03.csv: 2 rows", res.stdout.splitlines())
        # Only the script's own outputs are replaced in an existing --out.
        self.assertEqual((out / "notes.txt").read_text(encoding="utf-8"), "keep\n")
        self.assertEqual((out / "function_index_notes.csv").read_text(encoding="utf-8"), "keep\n")

    def noisy_copy(self):
        """The fixture plus copies of a package where discovery must not look:
        an agent worktree under a hidden dir, vendor/, build/ (which `go list
        ./...` would load), docs/ (for --exclude), and a flag-like file."""
        root = self.tmp / "mod"
        shutil.copytree(FIXTURE, root)
        for extra in (".claude/worktrees/x/greet", "vendor/example.com/dep", "build/greet", "docs/greet"):
            shutil.copytree(FIXTURE / "greet", root / extra)
        (root / "-notes.txt").write_text("x\n", encoding="utf-8")
        return root

    def assert_discovery(self, root, git):
        res, out = self.inventory("--exclude", "docs", root=root)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        clean, clean_out = self.inventory()
        self.assertEqual(read_csv(out / "inventory_files.csv"), read_csv(clean_out / "inventory_files.csv"))
        self.assertEqual(read_csv(out / "function_index.csv"), read_csv(clean_out / "function_index.csv"))
        self.assertEqual(read_csv(out / "package_index.csv"), read_csv(clean_out / "package_index.csv"))
        lines = res.stdout.splitlines()
        for line in (
            "- hidden: `.claude`",
            "- vendored/build tree: `build`, `vendor`",
            "- name starts with '-': `-notes.txt`",
            "- --exclude docs: `docs`",
            "- .go files: 7 (test: 2, generated: 1, build-ignored: 1, unlisted: 0)",
        ):
            self.assertIn(line, lines)
        self.assertIn("- files from: " + ("git ls-files" if git else "filesystem walk"), res.stdout)

    def test_discovery_skips_walk(self):
        require_tools("go")
        root = self.noisy_copy()
        res = subprocess.run(["git", "-C", str(root), "rev-parse"], capture_output=True) if shutil.which("git") else None
        if res is not None and res.returncode == 0:
            self.skipTest("temporary directory is inside a git work tree")
        self.assert_discovery(root, git=False)

    def test_discovery_skips_git_untracked(self):
        require_tools("go", "git")
        root = self.noisy_copy()
        subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
        self.assert_discovery(root, git=True)

    def test_deadcode(self):
        require_tools("go", "deadcode")
        res = run_script("go", SCRIPT, "--root", FIXTURE, "--out", self.tmp / "out")
        self.assertEqual(res.returncode, 0, res.stderr)
        status = [ln for ln in res.stdout.splitlines() if ln.startswith("- deadcode: ")]
        self.assertEqual(len(status), 1, res.stdout)
        if not status[0].startswith("- deadcode: ran"):
            self.skipTest("deadcode on PATH could not analyze the fixture: " + status[0])
        rows = read_csv(self.tmp / "out" / "function_index.csv")[1:]
        dead = sorted(r[5] for r in rows if r[13] == "unreachable")
        self.assertEqual(dead, ["Add", "Greet", "Unused"])

    def test_no_module_exits_1(self):
        require_tools("go")
        bare = self.tmp / "no-module"
        bare.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in ("GOFLAGS", "GOWORK", "GO111MODULE")}
        env.update(GOWORK="off", PYTHONDONTWRITEBYTECODE="1")
        res = subprocess.run([sys.executable, str(script_path("go", SCRIPT)), "--root", str(bare)],
                             env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("go.mod", res.stderr)

    def test_bad_root_exits_2(self):
        res = run_script("go", SCRIPT, "--root", self.tmp / "missing")
        self.assertEqual(res.returncode, 2)

    def test_missing_go_exits_3(self):
        empty = self.tmp / "empty-path"
        empty.mkdir()
        env = dict(os.environ, PATH=str(empty), PYTHONDONTWRITEBYTECODE="1")
        res = subprocess.run([sys.executable, str(script_path("go", SCRIPT)), "--root", str(FIXTURE)],
                             env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 3, res.stderr)
        self.assertIn("`go` is not on PATH", res.stderr)


class HelperTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_script("go", SCRIPT)

    def test_skip_reason(self):
        skip = self.mod.skip_reason
        self.assertEqual(skip("-x/a.go"), ("name starts with '-'", "-x"))
        self.assertEqual(skip("a/--b/c.go"), ("name starts with '-'", "a/--b"))
        self.assertIsNone(skip("a/b-c/d.go"))
        self.assertEqual(skip(".github/workflows/ci.yml"), ("hidden", ".github"))
        self.assertEqual(skip("web/node_modules/x/y.js"), ("vendored/build tree", "web/node_modules"))
        self.assertIsNone(skip("cmd/build.go"))
        self.assertEqual(skip("pkg/build", is_dir=True), ("vendored/build tree", "pkg/build"))
        self.assertEqual(skip("pkg/testdata/in.txt"), ("Go-ignored (testdata)", "pkg/testdata"))
        self.assertEqual(skip("pkg/_old/x.go"), ("Go-ignored ('_' prefix)", "pkg/_old"))
        self.assertEqual(skip("gen/api/x.go", ["gen/*"]), ("--exclude gen/*", "gen/api"))
        self.assertEqual(skip("out/a.csv", out_rel="out"), ("--out directory", "out"))
        self.assertIsNone(skip("tests/__init__.py"))  # only '_' directories are Go-ignored trees
        self.assertIsNone(skip("."))

    def test_func_kind(self):
        kind = self.mod.func_kind
        self.assertEqual(kind({"name": "Testify", "recv": ""}, "x", True), "func")
        self.assertEqual(kind({"name": "Test_x", "recv": ""}, "x", True), "test")
        self.assertEqual(kind({"name": "TestMain", "recv": ""}, "x", True), "testmain")
        self.assertEqual(kind({"name": "FuzzParse", "recv": ""}, "x", True), "fuzz")
        self.assertEqual(kind({"name": "TestX", "recv": ""}, "x", False), "func")
        self.assertEqual(kind({"name": "main", "recv": ""}, "lib", False), "func")
        self.assertEqual(kind({"name": "main", "recv": "T"}, "main", False), "method")

    def test_within_across_drives(self):
        import ntpath
        import posixpath
        within = self.mod.within
        # ntpath.commonpath raises ValueError for different drives; within() must not.
        self.assertFalse(within("C:\\Users\\r\\Temp\\out", "D:\\a\\repo", ntpath))
        self.assertTrue(within("D:\\A\\Repo\\out", "d:\\a\\repo", ntpath))
        self.assertTrue(within("D:\\a\\repo", "D:\\a\\repo", ntpath))
        self.assertFalse(within("D:\\a\\repo2", "D:\\a\\repo", ntpath))
        self.assertFalse(within("relative\\out", "D:\\a\\repo", ntpath))
        self.assertTrue(within("/a/repo/out", "/a/repo", posixpath))
        self.assertFalse(within("/a/repository", "/a/repo", posixpath))

    def test_rel_outside_root(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            rel = self.mod.Rel(Path(a).resolve())
            self.assertEqual(rel(Path(a) / "x" / "y.go"), "x/y.go")
            self.assertEqual(rel(a), ".")
            self.assertEqual(rel(b), Path(b).resolve().as_posix())
            self.assertFalse(self.mod.is_within(b, a))

    def test_is_std(self):
        self.assertTrue(self.mod.is_std("net/http"))
        self.assertFalse(self.mod.is_std("example.com/x"))


if __name__ == "__main__":
    unittest.main()

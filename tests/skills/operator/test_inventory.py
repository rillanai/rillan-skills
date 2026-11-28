# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Tests for skills/operator/scripts/inventory.py against a small kubebuilder-style
fixture operator in fixtures/memcached."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.skills._util import load_script, require_working_tool, run_script, script_path

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "memcached"

EXPECTED_DIR = Path(__file__).resolve().parent / "fixtures" / "expected"
NAMES = ("inventory.csv", "api_index.csv", "controller_index.csv", "rbac.csv", "finalizers.csv")
# Normalize line endings so a CRLF checkout (Windows) compares equal.
EXPECTED = {n: (EXPECTED_DIR / n).read_text(encoding="utf-8").replace("\r\n", "\n") for n in NAMES}


class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def run_out(self, root):
        out = self.dir / "out"
        res = run_script("operator", "inventory.py", "--root", root, "--out", out)
        return res, out

    def test_fixture_rows(self):
        require_working_tool("go", "version")
        res, out = self.run_out(FIXTURE)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(sorted(p.name for p in out.iterdir()), sorted(EXPECTED))
        for name, want in EXPECTED.items():
            with self.subTest(csv=name):
                self.assertEqual((out / name).read_text(encoding="utf-8"), want)
        self.assertIn("controllers: reconcilers 1, registrations 1, watches 3 (For 1, Owns 2)", res.stdout)
        self.assertIn("UNREVIEWED/INACCESSIBLE: 0", res.stdout)

    def test_stdout_mode_is_summary_only_and_deterministic(self):
        require_working_tool("go", "version")
        a = run_script("operator", "inventory.py", "--root", FIXTURE)
        b = run_script("operator", "inventory.py", "--root", FIXTURE)
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(a.stdout, b.stdout)
        self.assertIn("rbac markers: 3", a.stdout)
        self.assertNotIn("```", a.stdout)
        self.assertNotIn("row_type", a.stdout)

    def test_skips_hidden_build_and_excluded_paths(self):
        require_working_tool("go", "version")
        root = self.dir / "op"
        shutil.copytree(FIXTURE, root)
        # An agent worktree holding a whole copy of the repo must not double counts.
        shutil.copytree(FIXTURE, root / ".claude" / "worktrees" / "agent-x", ignore=shutil.ignore_patterns("go.mod"))
        (root / "build" / "gen").mkdir(parents=True)
        (root / "build" / "gen" / "gen.go").write_text(
            "package gen\n\ntype R struct{}\n\nfunc (R) Reconcile() {}\n", encoding="utf-8")
        (root / "hack").mkdir()
        crd = FIXTURE / "config" / "crd" / "bases" / "cache.example.com_memcacheds.yaml"
        shutil.copy(crd, root / "hack" / "crd.yaml")
        # Go-ignored trees hold fixtures, not the operator's manifests.
        for d in ("config/testdata", "_tools"):
            (root / d).mkdir(parents=True)
            shutil.copy(crd, root / d / "crd.yaml")
        out = self.dir / "out"
        res = run_script("operator", "inventory.py", "--root", root, "--out", out, "--exclude", "hack")
        self.assertEqual(res.returncode, 0, res.stderr)
        for name, want in EXPECTED.items():
            with self.subTest(csv=name):
                self.assertEqual((out / name).read_text(encoding="utf-8"), want)
        self.assertIn(
            "skipped: 5\n- .claude (hidden)\n- _tools (Go-ignored ('_' prefix))\n- build (default skip)\n"
            "- config/testdata (default skip)\n- hack (--exclude hack)\n",
            res.stdout,
        )

    def test_large_csvs_are_chunked_and_stale_parts_removed(self):
        require_working_tool("go", "version")
        out = self.dir / "out"
        out.mkdir()
        (out / "controller_index.csv").write_text("stale\n", encoding="utf-8")
        (out / "controller_index.part09.csv").write_text("stale\n", encoding="utf-8")
        (out / "controller_index.notes.csv").write_text("keep\n", encoding="utf-8")
        res = run_script("operator", "inventory.py", "--root", FIXTURE, "--out", out, "--rows-per-part", "4")
        self.assertEqual(res.returncode, 0, res.stderr)
        header, *rows = EXPECTED["controller_index.csv"].splitlines(keepends=True)
        parts = sorted(p.name for p in out.glob("controller_index.part*.csv"))
        self.assertEqual(parts, [f"controller_index.part0{n}.csv" for n in range(1, 5)])
        got = []
        for p in parts:
            first, *chunk = (out / p).read_text(encoding="utf-8").splitlines(keepends=True)
            self.assertEqual(first, header)
            self.assertLessEqual(len(chunk), 4)
            got += chunk
        self.assertEqual(got, rows)
        self.assertFalse((out / "controller_index.csv").exists())
        self.assertEqual((out / "rbac.csv").read_text(encoding="utf-8"), EXPECTED["rbac.csv"])  # 3 rows: unsplit

        # Back to the default limit: the parts go, the single file returns.
        res = run_script("operator", "inventory.py", "--root", FIXTURE, "--out", out)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(list(out.glob("controller_index.part*.csv")), [])
        self.assertEqual((out / "controller_index.csv").read_text(encoding="utf-8"), EXPECTED["controller_index.csv"])
        self.assertEqual((out / "controller_index.notes.csv").read_text(encoding="utf-8"), "keep\n")

    def test_rows_per_part_must_be_positive(self):
        res = run_script("operator", "inventory.py", "--root", FIXTURE, "--rows-per-part", "0")
        self.assertEqual(res.returncode, 2)

    def test_unreviewed_exits_1(self):
        require_working_tool("go", "version")
        root = self.dir / "op"
        shutil.copytree(FIXTURE, root)
        (root / "config" / "policy" / "template.yaml").write_text(
            "apiVersion: admissionregistration.k8s.io/v1\nkind: ValidatingAdmissionPolicy\n"
            "metadata:\n  name: {{ .Values.name }}\n",
            encoding="utf-8",
        )
        (root / "internal" / "controller" / "broken.go").write_text("package controller\n\nfunc {\n", encoding="utf-8")
        res, out = self.run_out(root)
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertIn("UNREVIEWED/INACCESSIBLE: 2", res.stdout)
        self.assertIn("- config/policy/template.yaml:1: manifest not in plain block YAML", res.stdout)
        self.assertIn("- internal/controller/broken.go: parse error:", res.stdout)
        # Everything else is still reported.
        self.assertEqual((out / "rbac.csv").read_text(encoding="utf-8"), EXPECTED["rbac.csv"])

    def test_existing_out_is_reused(self):
        require_working_tool("go", "version")
        out = self.dir / "out"
        out.mkdir()
        (out / "notes.md").write_text("keep me\n", encoding="utf-8")
        (out / "rbac.csv").write_text("stale\n", encoding="utf-8")
        res, _ = self.run_out(FIXTURE)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((out / "notes.md").read_text(encoding="utf-8"), "keep me\n")
        self.assertEqual((out / "rbac.csv").read_text(encoding="utf-8"), EXPECTED["rbac.csv"])

    def test_bad_root_is_usage_error(self):
        res = run_script("operator", "inventory.py", "--root", self.dir / "missing")
        self.assertEqual(res.returncode, 2)

    def test_missing_go_exits_3(self):
        env = dict(os.environ, PATH=str(self.dir), PYTHONDONTWRITEBYTECODE="1")
        res = subprocess.run(
            [sys.executable, str(script_path("operator", "inventory.py")), "--root", str(FIXTURE)],
            env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(res.returncode, 3)
        self.assertIn("`go` is not on PATH", res.stderr)


class HelpersTest(unittest.TestCase):
    """Pure-Python pieces, no `go` needed."""

    @classmethod
    def setUpClass(cls):
        cls.m = load_script("operator", "inventory.py")

    def test_yaml_subset(self):
        text = (
            "# comment\n"
            "kind: ValidatingAdmissionPolicyBinding\n"
            "metadata:\n"
            "  name: b # trailing\n"
            "  annotations:\n"
            "    note: a plain scalar wrapped\n"
            "      onto a continuation line\n"
            "spec:\n"
            "  validationActions: [Deny, Warn]\n"
            "  desc: |-\n"
            "    block: text that looks like a key\n"
            "  items:\n"
            "  - name: one\n"
            "    served: true\n"
            "  - two\n"
            "---\n"
            "kind: X\n"
            "metadata: {{ template }}\n"
        )
        docs = list(self.m.yaml_docs(text))
        self.assertEqual(len(docs), 2)
        line, _, doc = docs[0]
        self.assertEqual(line, 2)
        self.assertEqual(doc["metadata"]["name"], "b")
        self.assertEqual(doc["spec"]["validationActions"], ["Deny", "Warn"])
        self.assertEqual(doc["spec"]["desc"], "")
        self.assertEqual(doc["spec"]["items"], [{"name": "one", "served": "true"}, "two"])
        self.assertIsNone(docs[1][2])

    def test_split_args_respects_quotes(self):
        self.assertEqual(
            self.m.split_args('rule="a, b",message="x=y"'),
            {"rule": '"a, b"', "message": '"x=y"'},
        )

    def test_hostile_paths(self):
        self.assertTrue(self.m.hostile("api/-rf/v1"))
        self.assertFalse(self.m.hostile("api/v1"))


if __name__ == "__main__":
    unittest.main()

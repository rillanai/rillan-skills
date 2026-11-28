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

# Edge cases from review, written to a temp module per test.
EDGE_GO = {
    "a/a.go": """package a

const fin = "old"

var varFin = "var-old"

type R struct{}

func (R) Reconcile() {}

func (r R) SetupWithManager(mgr int) error {
	b := ctrl.NewControllerManagedBy(mgr)
	b = b.For(&X{})
	b.Owns(&Y{})
	return b.Complete(r)
}

func shadowed(o int) {
	fin := "new"
	controllerutil.AddFinalizer(o, fin)
	controllerutil.RemoveFinalizer(o, varFin)
	const local = "local"
	controllerutil.ContainsFinalizer(o, local)
}

func pkgConst(o int) { controllerutil.AddFinalizer(o, fin) }

func SetupWebhook(mgr int) error {
	w := ctrl.NewWebhookManagedBy(mgr)
	w = w.For(&X{}).WithDefaulter(&D{})
	return w.Complete()
}
""",
    # Same receiver name as a/, but never registered.
    "b/b.go": "package b\n\ntype R struct{}\n\nfunc (R) Reconcile() {}\n",
}
EDGE_YAML = {
    "commented.yaml": (
        "apiVersion: admissionregistration.k8s.io/v1\n"
        "kind: ValidatingWebhookConfiguration # admission control\n"
        "metadata:\n  name: vwc\n"
        "webhooks:\n- name: v.example.com\n  failurePolicy: Fail\n"
    ),
    "flow.yaml": '{"apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition", "metadata": {"name": "x"}}\n',
    "flowmap.yaml": (
        "apiVersion: admissionregistration.k8s.io/v1\n"
        "kind: ValidatingAdmissionPolicy\n"
        "metadata:\n  name: p\n"
        'spec: {failurePolicy: Fail, validations: [{expression: "true"}]}\n'
    ),
    "list.yaml": (
        "apiVersion: v1\nkind: List\nitems:\n"
        "- apiVersion: admissionregistration.k8s.io/v1\n"
        "  kind: ValidatingAdmissionPolicyBinding\n"
        "  metadata:\n    name: listed\n"
        "  spec:\n    policyName: p\n"
    ),
}


def read_rows(path):
    import csv

    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh))[1:]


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
        survivors = ("controller_index.notes.csv", "controller_index.part01.backup.csv", "controller_index.part-notes.csv")
        for name in survivors:
            (out / name).write_text("keep\n", encoding="utf-8")
        res = run_script("operator", "inventory.py", "--root", FIXTURE, "--out", out, "--rows-per-part", "4")
        self.assertEqual(res.returncode, 0, res.stderr)
        header, *rows = EXPECTED["controller_index.csv"].splitlines(keepends=True)
        parts = sorted(p.name for p in out.glob("controller_index.part*.csv") if p.name not in survivors)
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
        self.assertEqual([p for p in out.glob("controller_index.part*.csv") if p.name not in survivors], [])
        self.assertEqual((out / "controller_index.csv").read_text(encoding="utf-8"), EXPECTED["controller_index.csv"])
        for name in survivors:  # only <name>.csv and <name>.partNN.csv are ours
            self.assertEqual((out / name).read_text(encoding="utf-8"), "keep\n", name)

    def write_edge(self):
        root = self.dir / "edge"
        for rel, body in {"go.mod": "module example.com/edge\n\ngo 1.21\n", **EDGE_GO}.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(body, encoding="utf-8")
        for name, body in EDGE_YAML.items():
            (root / "config" / name).parent.mkdir(parents=True, exist_ok=True)
            (root / "config" / name).write_text(body, encoding="utf-8")
        return root

    def test_review_edge_cases(self):
        require_working_tool("go", "version")
        res, out = self.run_out(self.write_edge())
        self.assertEqual(res.returncode, 1, res.stderr)
        # Flow-style documents with a relevant kind are reported, not dropped.
        self.assertIn("UNREVIEWED/INACCESSIBLE: 2\n", res.stdout)
        self.assertIn("- config/flow.yaml:1: manifest not in plain block YAML", res.stdout)
        self.assertIn("- config/flowmap.yaml:1: manifest not in plain block YAML", res.stdout)

        # Lexical scope: a shadowing local is unresolved, a var is INFERENCE,
        # consts (package-level or local) are exact.
        self.assertEqual(sorted(read_rows(out / "finalizers.csv")), sorted([
            ["fin", "AddFinalizer", "shadowed", "a/a.go", "20", "unresolved"],
            ["var-old", "RemoveFinalizer", "shadowed", "a/a.go", "21", "INFERENCE"],
            ["local", "ContainsFinalizer", "shadowed", "a/a.go", "23", "exact"],
            ["old", "AddFinalizer", "pkgConst", "a/a.go", "26", "exact"],
        ]))

        ctl = read_rows(out / "controller_index.csv")
        by_type = {}
        for r in ctl:
            by_type.setdefault(r[0], []).append(r)
        # Split builders keep their kind and identity.
        self.assertEqual(by_type["registration"], [
            ["registration", "R.SetupWithManager", "a", "a/a.go", "12", "X", "end=Complete(r)", "exact"]])
        self.assertEqual([(r[5], r[6]) for r in by_type["watch"]], [("X", "verb=For"), ("Y", "verb=Owns")])
        self.assertEqual(by_type["webhook_registration"], [
            ["webhook_registration", "SetupWebhook", "a", "a/a.go", "29", "X", "defaulter=D", "exact"]])
        # Reconcilers are matched to registrations within their own package.
        self.assertEqual(by_type["reconciler"], [
            ["reconciler", "R", "a", "a/a.go", "9", "X", "registered_in=R.SetupWithManager", "exact"],
            ["reconciler", "R", "b", "b/b.go", "5", "", "", "exact"],
        ])
        # A trailing comment on the kind line and a v1 List are both read.
        self.assertEqual([r[1] for r in by_type["webhook_config"]], ["v.example.com"])
        self.assertEqual([r[1] for r in by_type["admission_policy_binding"]], ["listed"])

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "needs POSIX permissions and a non-root user")
    def test_unreadable_directory_is_unreviewed(self):
        require_working_tool("go", "version")
        root = self.dir / "op"
        shutil.copytree(FIXTURE, root)
        locked = root / "config" / "locked"
        locked.mkdir()
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        res, _ = self.run_out(root)
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertIn("- config/locked: unreadable directory:", res.stdout)

    def test_symlinked_directory_is_skipped(self):
        require_working_tool("go", "version")
        root = self.dir / "op"
        shutil.copytree(FIXTURE, root)
        try:
            (root / "linked").symlink_to(root / "config", target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"cannot create symlinks: {exc}")
        res, out = self.run_out(root)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("- linked (symlink)\n", res.stdout)
        self.assertEqual((out / "inventory.csv").read_text(encoding="utf-8"), EXPECTED["inventory.csv"])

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

    def test_unsupported_flow_yaml_is_rejected(self):
        for doc in (
            "spec: {failurePolicy: Fail}\n",
            "spec:\n  validations: [{expression: x}]\n",
            "spec: {\n  a: b }\n",
            "a: &anchor x\n",
            'a: "unterminated\n',
        ):
            with self.subTest(doc=doc):
                self.assertIsNone(list(self.m.yaml_docs(doc))[0][2])
        _, _, ok = list(self.m.yaml_docs('a: {}\nb: ["x, y", z]\n'))[0]
        self.assertEqual(ok, {"a": {}, "b": ["x, y", "z"]})

    def test_kind_hint_tolerates_comments_quotes_and_flow(self):
        for line in (
            "kind: ValidatingWebhookConfiguration # admission control",
            'kind: "CustomResourceDefinition"',
            '{"kind": "CustomResourceDefinition"}',
            "- {kind: MutatingWebhookConfiguration}",
        ):
            with self.subTest(line=line):
                self.assertIsNotNone(self.m.KIND_HINT_RE.search(line))
        self.assertIsNone(self.m.KIND_HINT_RE.search("kind: Deployment"))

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

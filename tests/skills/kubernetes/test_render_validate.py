# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Tests for skills/kubernetes/scripts/render_validate.py."""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.skills._util import require_tools, run_script, script_path

PACK, SCRIPT = "kubernetes", "render_validate.py"
REPO_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "repo"


def load_module():
    spec = importlib.util.spec_from_file_location("render_validate", script_path(PACK, SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rv = load_module()


def run_json(*args):
    res = run_script(PACK, SCRIPT, "--json", *args)
    return res, json.loads(res.stdout) if res.stdout.strip() else None


def by_path(doc):
    return {t["path"]: t for t in doc["targets"]}


class Discovery(unittest.TestCase):
    def test_finds_and_classifies_every_target(self):
        targets = {t.path: t for t in rv.discover(REPO_FIXTURE)}
        self.assertEqual(
            sorted(targets),
            ["base", "components/probes", "overlays/broken", "overlays/dev", "overlays/prod", "overlays/remote"],
        )  # node_modules is skipped
        self.assertEqual(targets["base"].kind, "base")
        self.assertEqual(targets["components/probes"].kind, "component")
        self.assertEqual(targets["overlays/dev"].kind, "overlay")
        self.assertEqual(targets["overlays/dev"].refs, ["base", "components/probes"])
        self.assertEqual(targets["overlays/dev"].kind_basis, "parsed")
        # Flow-style list: still classified, but labelled as heuristic.
        self.assertEqual(targets["overlays/prod"].refs, ["base"])
        self.assertEqual(targets["overlays/prod"].kind_basis, "INFERENCE")
        self.assertTrue(targets["overlays/remote"].transitively_remote)
        self.assertFalse(targets["overlays/dev"].transitively_remote)

    def test_list_needs_no_tools(self):
        with tempfile.TemporaryDirectory() as empty:
            env = dict(os.environ, PATH=empty)
            res = subprocess.run(
                [sys.executable, str(script_path(PACK, SCRIPT)), "--list", "--json", "--root", str(REPO_FIXTURE)],
                env=env, capture_output=True, text=True,
            )
        self.assertEqual(res.returncode, 0, res.stderr)
        doc = json.loads(res.stdout)
        self.assertEqual(doc["mode"], "list")
        self.assertEqual(by_path(doc)["overlays/remote"]["remote_references"],
                         ["https://github.com/example/does-not-exist//deploy?ref=v1.0.0"])

    def test_alternate_kustomization_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            for d, name in (("a", "kustomization.yml"), ("b", "Kustomization"), (".git/x", "kustomization.yaml")):
                (Path(tmp) / d).mkdir(parents=True)
                (Path(tmp) / d / name).write_text("resources:\n- ../a\n" if d == "b" else "resources: []\n")
            targets = {t.path: t for t in rv.discover(tmp)}
        self.assertEqual(sorted(targets), ["a", "b"])
        self.assertEqual(targets["b"].kind, "overlay")

    def test_default_skips_and_exclude_globs(self):
        dirs = ("apps/web", "apps/legacy", "envs/legacy", "envs/prod", "testdata/x", "_old", "build/k", "keep/build-tools")
        with tempfile.TemporaryDirectory() as tmp:
            for d in dirs:
                (Path(tmp) / d).mkdir(parents=True)
                (Path(tmp) / d / "kustomization.yaml").write_text("resources: []\n")
            skipped = []
            targets = rv.discover(tmp, exclude=["*/legacy", "envs/prod"], skipped=skipped)
            res, doc = run_json("--root", tmp, "--list", "--exclude", "apps/*")
        self.assertEqual([t.path for t in targets], ["apps/web", "keep/build-tools"])
        self.assertEqual(sorted(skipped), [
            ("_old", "name starts with '_'"),
            ("apps/legacy", "--exclude */legacy"),
            ("build", "default skip"),
            ("envs/legacy", "--exclude */legacy"),
            ("envs/prod", "--exclude envs/prod"),
            ("testdata", "default skip"),
        ])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual([t["path"] for t in doc["targets"]], ["envs/legacy", "envs/prod", "keep/build-tools"])
        self.assertIn({"path": "apps/web", "reason": "--exclude apps/*"}, doc["skipped_paths"])


class DashPaths(unittest.TestCase):
    """A directory named like a flag must never reach a tool's argv."""

    def make_tree(self, tmp):
        for d in ("ok", "-evil", "-evil/nested"):
            (Path(tmp) / d).mkdir(parents=True)
            (Path(tmp) / d / "kustomization.yaml").write_text("resources: []\n")

    def test_dash_dir_skipped_and_never_rendered(self):
        calls = []

        def fake_render(cmd, directory, timeout):
            calls.append(cmd + [str(directory)])
            return True, "", ""

        saved = rv.render, rv.find_renderer
        rv.render = fake_render
        rv.find_renderer = lambda choice: ("fake", ["fake-kustomize", "build"])
        try:
            with tempfile.TemporaryDirectory() as tmp:
                self.make_tree(tmp)
                skipped = []
                targets = rv.discover(tmp, skipped=skipped)
                with contextlib.redirect_stdout(io.StringIO()):
                    code = rv.main(["--root", tmp, "--skip-validation", "--json"])
        finally:
            rv.render, rv.find_renderer = saved
        self.assertEqual([t.path for t in targets], ["ok"])
        self.assertEqual(skipped, [("-evil", "name starts with '-'")])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        for arg in calls[0][2:]:
            self.assertTrue(Path(arg).is_absolute(), arg)
            self.assertFalse(arg.startswith("-"), arg)
        self.assertFalse(any("-evil" in a for c in calls for a in c))

    def test_dash_dir_reported_in_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_tree(tmp)
            res, doc = run_json("--root", tmp, "--list")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual([t["path"] for t in doc["targets"]], ["ok"])
        self.assertEqual(doc["skipped_paths"], [{"path": "-evil", "reason": "name starts with '-'"}])


class Parsing(unittest.TestCase):
    def test_split_and_headers(self):
        stream = (
            "apiVersion: v1\nkind: Service\nmetadata:\n  labels:\n    name: not-this\n  name: svc\n"
            "---\n# comment only\n---\napiVersion: \"batch/v1beta1\"\nkind: CronJob\nmetadata:\n  name: 'job'\n"
        )
        self.assertEqual(
            rv.parse_resources(stream),
            [{"apiVersion": "v1", "kind": "Service", "name": "svc"},
             {"apiVersion": "batch/v1beta1", "kind": "CronJob", "name": "job"}],
        )

    def test_kustomization_lists(self):
        refs, kind, flow = rv.parse_kustomization(
            "resources:\n- a.yaml  # comment\n  - \"../base\"\ncomponents: [../c]\nkind: Kustomization\n"
        )
        self.assertEqual(refs["resources"], ["a.yaml", "../base"])
        self.assertEqual(refs["components"], ["../c"])
        self.assertTrue(flow)
        self.assertEqual(kind, "Kustomization")

    def test_sanitize(self):
        self.assertEqual(rv.sanitize("."), "root.yaml")
        self.assertEqual(rv.sanitize("overlays/prod"), "overlays__prod.yaml")
        self.assertEqual(rv.sanitize("apps/my app"), "apps__my-app.yaml")


class DeprecatedAPIs(unittest.TestCase):
    res = [
        {"apiVersion": "networking.k8s.io/v1beta1", "kind": "Ingress", "name": "i"},
        {"apiVersion": "flowcontrol.apiserver.k8s.io/v1beta3", "kind": "FlowSchema", "name": "f"},
        {"apiVersion": "apps/v1", "kind": "Deployment", "name": "d"},
    ]

    def test_without_version_all_matches_are_removed(self):
        hits = rv.check_deprecated(self.res)
        self.assertEqual([(h["kind"], h["status"]) for h in hits], [("FlowSchema", "removed"), ("Ingress", "removed")])

    def test_version_splits_removed_and_deprecated(self):
        hits = {h["kind"]: h for h in rv.check_deprecated(self.res, "1.29.0")}
        self.assertEqual(hits["Ingress"]["status"], "removed")
        self.assertEqual(hits["FlowSchema"]["status"], "deprecated")
        self.assertEqual(hits["FlowSchema"]["removed_in"], "1.32")

    def test_table_is_data_only(self):
        for row in rv.REMOVED_APIS:
            self.assertEqual(len(row), 4)
            self.assertRegex(row[2], r"^1\.\d+$")


class ExitCodes(unittest.TestCase):
    def test_no_renderer_exits_3(self):
        with tempfile.TemporaryDirectory() as empty:
            env = dict(os.environ, PATH=empty)
            res = subprocess.run(
                [sys.executable, str(script_path(PACK, SCRIPT)), "--root", str(REPO_FIXTURE)],
                env=env, capture_output=True, text=True,
            )
        self.assertEqual(res.returncode, 3)
        self.assertIn("kustomize", res.stderr)

    def test_usage_error_exits_2(self):
        res = run_script(PACK, SCRIPT, "--root", str(REPO_FIXTURE / "does-not-exist"))
        self.assertEqual(res.returncode, 2)

    def test_empty_root_exits_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = run_script(PACK, SCRIPT, "--root", tmp)
        self.assertEqual(res.returncode, 0)
        self.assertIn("no kustomization files", res.stdout)


class Render(unittest.TestCase):
    def setUp(self):
        require_tools("kustomize")

    def test_full_tree(self):
        with tempfile.TemporaryDirectory() as out:
            res, doc = run_json("--root", REPO_FIXTURE, "--out", out)
            written = sorted(os.listdir(out))
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertEqual(doc["renderer"], "kustomize")
        t = by_path(doc)
        self.assertEqual(t["base"]["render"]["status"], "ok")
        self.assertEqual(t["base"]["resource_count"], 2)
        self.assertEqual(t["overlays/dev"]["resource_count"], 2)
        self.assertEqual(t["overlays/broken"]["render"]["status"], "fail")
        self.assertIn("missing.yaml", t["overlays/broken"]["render"]["error"])
        self.assertEqual(t["overlays/remote"]["render"]["status"], "skipped-remote")
        dep = t["overlays/prod"]["deprecated_apis"]
        self.assertEqual([(d["apiVersion"], d["kind"], d["name"], d["status"]) for d in dep],
                         [("networking.k8s.io/v1beta1", "Ingress", "prod-web", "removed")])
        self.assertIn("overlays__prod.yaml", written)
        self.assertNotIn("overlays__broken.yaml", written)

    def test_clean_overlay_exits_0_and_prints_table(self):
        res = run_script(PACK, SCRIPT, "--root", REPO_FIXTURE / "overlays" / "dev")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("TARGET", res.stdout)
        self.assertIn("--dry-run=server", res.stdout)

    def test_validation_skipped_without_kubeconform(self):
        if shutil.which("kubeconform"):
            self.skipTest("kubeconform is on PATH")
        res, doc = run_json("--root", REPO_FIXTURE / "base")
        self.assertEqual(res.returncode, 0)
        self.assertIsNone(doc["validator"])
        self.assertEqual(by_path(doc)["."]["validation"]["status"], "skipped")


class RenderKubectl(unittest.TestCase):
    def test_kubectl_kustomize_fallback(self):
        require_tools("kubectl")
        res, doc = run_json("--root", REPO_FIXTURE / "base", "--renderer", "kubectl")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(doc["renderer"], "kubectl kustomize")
        self.assertEqual(by_path(doc)["."]["resource_count"], 2)


class Validate(unittest.TestCase):
    def setUp(self):
        require_tools("kustomize", "kubeconform")

    def test_base_validates(self):
        res, doc = run_json("--root", REPO_FIXTURE / "base")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(doc["validator"], "kubeconform")
        self.assertEqual(by_path(doc)["."]["validation"]["status"], "pass")


if __name__ == "__main__":
    unittest.main()

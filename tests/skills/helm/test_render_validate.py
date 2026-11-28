# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Tests for skills/helm/scripts/render_validate.py."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from tests.skills._util import load_script, require_tools, run_script

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCRIPT = "render_validate.py"

rv = load_script("helm", SCRIPT)


def write(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def rows(report):
    return {(c["chart"], p["profile"]): p for c in report["charts"] for p in c["profiles"]}


class Discovery(unittest.TestCase):
    """Chart and profile selection; no external tools needed."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_finds_fixture_charts(self):
        names = [rv.chart_label(c, FIXTURES) for c in rv.find_charts(FIXTURES)]
        self.assertEqual(names, ["good", "profile-fail", "schema"])

    def test_skips_git_node_modules_and_subcharts(self):
        write(self.tmp / "app/Chart.yaml", "name: app\n")
        write(self.tmp / "app/charts/sub/Chart.yaml", "name: sub\n")
        write(self.tmp / "app/charts/vendored-1.0.0.tgz")
        write(self.tmp / ".git/x/Chart.yaml", "name: x\n")
        write(self.tmp / "web/node_modules/y/Chart.yaml", "name: y\n")
        for d in ("vendor", "target", "dist", "build", "__pycache__", "testdata", "_old"):
            write(self.tmp / d / "c/Chart.yaml", "name: c\n")
        labels = lambda cs: [rv.chart_label(c, self.tmp) for c in cs]
        skipped = []
        self.assertEqual(labels(rv.find_charts(self.tmp, skipped=skipped)), ["app"])
        self.assertEqual(dict(skipped), {
            ".git": "hidden directory",
            "_old": "name starts with '_'",
            "app/charts": "subcharts (use --include-subcharts)",
            "build": "vendored/build tree",
            "dist": "vendored/build tree",
            "target": "vendored/build tree",
            "testdata": "vendored/build tree",
            "vendor": "vendored/build tree",
            "__pycache__": "name starts with '_'",
            "web/node_modules": "vendored/build tree",
        })
        self.assertEqual(skipped, sorted(skipped))
        self.assertEqual(labels(rv.find_charts(self.tmp, include_subcharts=True)), ["app", "app/charts/sub"])

    def test_vendored_archives_only_not_reported(self):
        write(self.tmp / "app/Chart.yaml", "name: app\n")
        write(self.tmp / "app/charts/redis-1.0.0.tgz")
        skipped = []
        self.assertEqual(len(rv.find_charts(self.tmp, skipped=skipped)), 1)
        self.assertEqual(skipped, [])

    def test_hidden_worktree_copy_not_discovered(self):
        write(self.tmp / "deploy/app/Chart.yaml", "name: app\n")
        write(self.tmp / ".claude/worktrees/agent-1/deploy/app/Chart.yaml", "name: app\n")
        skipped = []
        charts = rv.find_charts(self.tmp, skipped=skipped)
        self.assertEqual([rv.chart_label(c, self.tmp) for c in charts], ["deploy/app"])
        self.assertEqual(skipped, [(".claude", "hidden directory")])

    def test_exclude_glob(self):
        for c in ("deploy/app", "legacy/old", "legacy/older", "deploy/scratch-x"):
            write(self.tmp / c / "Chart.yaml", "name: c\n")
        skipped = []
        charts = rv.find_charts(self.tmp, skipped=skipped, excludes=["legacy", "deploy/scratch-*"])
        self.assertEqual([rv.chart_label(c, self.tmp) for c in charts], ["deploy/app"])
        self.assertEqual(skipped, [("deploy/scratch-x", "--exclude deploy/scratch-*"), ("legacy", "--exclude legacy")])

    def test_exclude_cli_lists_skipped(self):
        require_tools("helm")
        root = self.tmp / "repo"
        shutil.copytree(FIXTURES / "good", root / "keep")
        shutil.copytree(FIXTURES / "good", root / "drop")
        res = run_script("helm", SCRIPT, "--root", root, "--exclude", "drop", "--no-validate", "--json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        report = json.loads(res.stdout)
        self.assertEqual([c["chart"] for c in report["charts"]], ["keep"])
        self.assertEqual(report["skipped"], [{"path": "drop", "reason": "--exclude drop"}])
        table = run_script("helm", SCRIPT, "--root", root, "--exclude", "drop", "--no-validate")
        self.assertIn("skipped: drop: --exclude drop", table.stdout)

    def test_profiles(self):
        chart = self.tmp / "c"
        for f in ("Chart.yaml", "values.yaml", "values-prod.yaml", "values.dev.yml",
                  "values.schema.json", "other.yaml", "ci/a-values.yaml", "ci/b.yml", "ci/README.md"):
            write(chart / f)
        extra = self.tmp / "extra.yaml"
        write(extra)
        names = [n for n, _ in rv.discover_profiles(chart, [extra, extra])]
        self.assertEqual(names, ["default", "values-prod", "values.dev", "ci/a-values", "ci/b", "extra/extra"])
        self.assertIsNone(rv.discover_profiles(chart)[0][1])

    def test_values_yml_is_a_profile(self):
        # Only the literal values.yaml is Helm's implicit defaults file.
        chart = self.tmp / "c"
        for f in ("Chart.yaml", "values.yaml", "values.yml"):
            write(chart / f)
        self.assertEqual([n for n, _ in rv.discover_profiles(chart)], ["default", "values"])

    def test_profile_ids_never_collide(self):
        chart = self.tmp / "c"
        for f in ("Chart.yaml", "values-prod.yaml", "values-prod.yml", "values-dev.yaml"):
            write(chart / f)
        dev, prod = self.tmp / "env/dev/values.yaml", self.tmp / "env/prod/values.yaml"
        write(dev)
        write(prod)
        profiles = rv.discover_profiles(chart, [dev, prod])
        names = [n for n, _ in profiles]
        self.assertEqual(names[:4], ["default", "values-dev", "values-prod.yaml", "values-prod.yml"])
        self.assertTrue(names[4].startswith("extra/values.yaml~"), names)
        self.assertTrue(names[5].startswith("extra/values.yaml~"), names)
        self.assertEqual(len({n.casefold() for n in names}), len(names))
        self.assertEqual(profiles[4][1], dev)

    def test_dependencies(self):
        chart = self.tmp / "c"
        write(chart / "Chart.yaml", (
            "apiVersion: v2\nname: c\nversion: 0.1.0\n"
            "dependencies:\n"
            "  - name: redis\n    version: 1.x\n    repository: oci://example.invalid/charts\n"
            "    import-values:\n      - name: nested-not-a-dependency\n"
            "  - name: common\n    version: 2.x\n"
            "  - version: 3.x\n    name: \"postgresql\"  # comment\n"
            "maintainers:\n  - name: someone\n"
        ))
        deps, unreviewed = rv.parse_dependencies(chart)
        self.assertIsNone(unreviewed)
        self.assertEqual([d["name"] for d in deps], ["redis", "common", "postgresql"])
        write(chart / "charts/redis-1.2.3.tgz")
        write(chart / "charts/common/Chart.yaml", "name: common\nversion: 2.0.0\n")
        self.assertEqual(rv.missing_dependencies(chart), ["postgresql"])

    def test_flow_style_dependencies_unreviewed(self):
        chart = self.tmp / "c"
        write(chart / "Chart.yaml", (
            "apiVersion: v2\nname: c\nversion: 0.1.0\n"
            'dependencies: [{name: redis, version: "1.0.0", repository: "file://../redis"}]\n'
        ))
        deps, unreviewed = rv.parse_dependencies(chart)
        self.assertEqual(deps, [])
        self.assertIn("flow-style", unreviewed)
        write(chart / "Chart.yaml", "apiVersion: v2\nname: c\ndependencies:\n  - {name: redis}\n")
        self.assertIn("flow-style", rv.parse_dependencies(chart)[1])
        write(chart / "Chart.yaml", "apiVersion: v2\nname: c\ndependencies: []\n")
        self.assertEqual(rv.parse_dependencies(chart), ([], None))

    def test_archive_matching_is_exact(self):
        chart = self.tmp / "c"
        write(chart / "Chart.yaml", (
            "apiVersion: v2\nname: c\nversion: 0.1.0\ndependencies:\n"
            "  - name: redis\n    version: 1.0.0\n"
            "  - name: pg\n    version: \"2.0.0\"\n"
            "  - name: kafka\n    version: ^3.0.0\n"
        ))
        write(chart / "charts/redis-ha-1.0.0.tgz")   # different chart, same prefix
        write(chart / "charts/pg-2.1.0.tgz")         # wrong exact version
        write(chart / "charts/kafka-3.4.1-rc.1.tgz")  # range: any version accepted
        self.assertEqual(rv.installed_charts(chart),
                         [("kafka", "3.4.1-rc.1"), ("pg", "2.1.0"), ("redis-ha", "1.0.0")])
        self.assertEqual(rv.missing_dependencies(chart), ["pg@2.0.0", "redis@1.0.0"])

    def test_local_dependency_dirs(self):
        root = self.tmp
        write(root / "libs/common/Chart.yaml", (
            "apiVersion: v2\nname: common\nversion: 0.1.0\ndependencies:\n"
            "  - name: base\n    version: 0.1.0\n    repository: file://../base\n"))
        write(root / "libs/base/Chart.yaml", "apiVersion: v2\nname: base\nversion: 0.1.0\n")
        write(root / "apps/web/Chart.yaml", (
            "apiVersion: v2\nname: web\nversion: 0.1.0\ndependencies:\n"
            "  - name: common\n    version: 0.1.0\n    repository: file://../../libs/common\n"
            "  - name: ext\n    version: 0.1.0\n    repository: file://../../../outside\n"))
        dirs, outside = rv.local_dependency_dirs(root / "apps/web", root)
        self.assertEqual(dirs, sorted([(root / "libs/base").resolve(), (root / "libs/common").resolve()]))
        self.assertEqual(outside, ["ext (file://../../../outside)"])

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "needs POSIX permissions and a non-root user")
    def test_unreadable_directory_reported(self):
        write(self.tmp / "ok/Chart.yaml", "name: ok\n")
        locked = self.tmp / "locked"
        write(locked / "inner/Chart.yaml", "name: hidden\n")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        inaccessible = []
        charts = rv.find_charts(self.tmp, inaccessible=inaccessible)
        self.assertEqual([rv.chart_label(c, self.tmp) for c in charts], ["ok"])
        self.assertEqual([p for p, _ in inaccessible], ["locked"])

    def test_symlinked_directory_skipped(self):
        write(self.tmp / "real/app/Chart.yaml", "name: app\n")
        try:
            (self.tmp / "link").symlink_to(self.tmp / "real", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("cannot create directory symlinks here")
        skipped = []
        charts = rv.find_charts(self.tmp, skipped=skipped)
        self.assertEqual([rv.chart_label(c, self.tmp) for c in charts], ["real/app"])
        self.assertEqual(skipped, [("link", "symlink")])

    def test_summarize_manifests(self):
        stream = (
            "---\n# Source: x/templates/a.yaml\napiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: a\n"
            "---\n# Source: x/templates/empty.yaml\n"
            "---\napiVersion: apps/v1\nkind: Deployment\nspec:\n  template:\n    kind: notTopLevel\n"
        )
        self.assertEqual(rv.summarize_manifests(stream), ["v1/ConfigMap", "apps/v1/Deployment"])

    def test_usage_errors(self):
        self.assertEqual(run_script("helm", SCRIPT, "--root", self.tmp / "missing").returncode, 2)
        self.assertEqual(run_script("helm", SCRIPT, "--bogus").returncode, 2)
        self.assertEqual(run_script("helm", SCRIPT, "--root", self.tmp).returncode, 2)  # no charts
        write(self.tmp / "c/Chart.yaml", "apiVersion: v2\nname: c\nversion: 0.1.0\n")
        for bad in ("-x", "Upper", "trailing-", "a" * 54, "has_underscore"):
            with self.subTest(release=bad):
                res = run_script("helm", SCRIPT, "--root", self.tmp, "--release=" + bad)
                self.assertEqual(res.returncode, 2, res.stderr)
        self.assertIsNotNone(rv.RELEASE_NAME.match("my-release-1"))

    def test_dash_prefixed_dirs_skipped(self):
        write(self.tmp / "ok/Chart.yaml", "name: ok\n")
        write(self.tmp / "-evil/Chart.yaml", "name: evil\n")
        write(self.tmp / "nested/--also/deep/Chart.yaml", "name: deep\n")
        write(self.tmp / "-empty/readme.txt")
        skipped = []
        charts = rv.find_charts(self.tmp, include_subcharts=True, skipped=skipped)
        self.assertEqual([rv.chart_label(c, self.tmp) for c in charts], ["ok"])
        self.assertEqual([p for p, _ in skipped], ["-empty", "-evil", "nested/--also"])
        self.assertTrue(all("'-'" in r for _, r in skipped))

    @unittest.skipIf(os.name == "nt", "stub helm is a POSIX shebang script")
    def test_dash_chart_never_reaches_helm(self):
        """With a stub helm that logs its argv: the "-evil" chart is reported
        as skipped, never passed to helm, and every chart argument is absolute."""
        bin_dir, log = self.tmp / "bin", self.tmp / "helm-argv.log"
        write(bin_dir / "helm", (
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "if sys.argv[1] == 'template':\n"
            "    print('---\\napiVersion: v1\\nkind: ConfigMap\\nmetadata:\\n  name: x')\n"
            "elif sys.argv[1] == 'version':\n"
            "    print('v0.0.0-stub')\n"
        ))
        (bin_dir / "helm").chmod(0o755)
        root = self.tmp / "repo"
        write(root / "ok/Chart.yaml", "apiVersion: v2\nname: ok\nversion: 0.1.0\n")
        write(root / "-evil/Chart.yaml", "apiVersion: v2\nname: evil\nversion: 0.1.0\n")
        env_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(bin_dir) + os.pathsep + env_path
        try:
            res = run_script("helm", SCRIPT, "--root", root, "--json", "--no-validate", cwd=root)
        finally:
            os.environ["PATH"] = env_path
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        report = json.loads(res.stdout)
        self.assertEqual([c["chart"] for c in report["charts"]], ["ok"])
        self.assertEqual([s["path"] for s in report["skipped"]], ["-evil"])
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        chart_args = [c[1] for c in calls if c[0] == "lint"] + [c[2] for c in calls if c[0] == "template"]
        self.assertTrue(chart_args)
        for arg in chart_args:
            self.assertTrue(Path(arg).is_absolute(), arg)
        self.assertFalse(any("evil" in a for c in calls for a in c), calls)

    def test_helm_missing(self):
        write(self.tmp / "c/Chart.yaml", "apiVersion: v2\nname: c\nversion: 0.1.0\n")
        env_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(self.tmp / "empty-bin")
        try:
            res = run_script("helm", SCRIPT, "--root", self.tmp)
        finally:
            os.environ["PATH"] = env_path
        self.assertEqual(res.returncode, 3, res.stderr)
        self.assertIn("helm", res.stderr)


class Render(unittest.TestCase):
    """Lint and render the fixtures with the local helm (3 or 4)."""

    def setUp(self):
        require_tools("helm")

    def run_json(self, *args):
        res = run_script("helm", SCRIPT, "--json", "--no-validate", *args)
        return res, json.loads(res.stdout)

    def test_good_chart_all_profiles(self):
        with tempfile.TemporaryDirectory() as out:
            res, report = self.run_json("--root", FIXTURES / "good", "--strict", "--out", out)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            r = rows(report)
            self.assertEqual(sorted(r), [("good", "ci/prod-values"), ("good", "default")])
            for p in r.values():
                self.assertEqual((p["lint"], p["render"], p["validate"]), ("ok", "ok", "skipped"))
                self.assertEqual(p["kinds"], ["v1/ConfigMap", "v1/Service"])
            prod = (Path(out) / "good/ci/prod-values.yaml").read_text(encoding="utf-8")
            self.assertIn("port: 9090", prod)
            self.assertTrue((Path(out) / "good/default.yaml").is_file())
        # Fixture is untouched (no charts/ or Chart.lock created).
        self.assertFalse((FIXTURES / "good/charts").exists())

    def test_profile_specific_failure(self):
        res, report = self.run_json("--root", FIXTURES / "profile-fail")
        self.assertEqual(res.returncode, 1)
        r = rows(report)
        self.assertEqual(r[("profile-fail", "default")]["render"], "ok")
        self.assertEqual(r[("profile-fail", "values-staging")]["render"], "ok")
        broken = r[("profile-fail", "ci/broken-values")]
        self.assertEqual(broken["render"], "fail")
        self.assertIn("not supported", "\n".join(broken["errors"]))

    def test_schema_violation(self):
        res, report = self.run_json("--root", FIXTURES / "schema")
        self.assertEqual(res.returncode, 1)
        chart = report["charts"][0]
        self.assertTrue(chart["schema"])
        self.assertTrue(any("values.schema.json" in n for n in chart["notes"]))
        r = rows(report)
        self.assertEqual((r[("schema", "default")]["lint"], r[("schema", "default")]["render"]), ("ok", "ok"))
        bad = r[("schema", "ci/bad-values")]
        self.assertEqual((bad["lint"], bad["render"]), ("fail", "fail"))

    def test_table_output(self):
        res = run_script("helm", SCRIPT, "--root", FIXTURES, "--no-validate")
        self.assertEqual(res.returncode, 1)
        lines = res.stdout.splitlines()
        self.assertEqual(lines[0].split(), ["CHART", "PROFILE", "LINT", "RENDER", "RESOURCES", "VALIDATE"])
        self.assertEqual(lines[1].split(), ["good", "default", "ok", "ok", "2", "skipped"])
        self.assertIn("== FAIL profile-fail [ci/broken-values]", res.stdout)

    def test_missing_dependency_reported_not_built(self):
        with tempfile.TemporaryDirectory() as tmp:
            chart = Path(tmp) / "app"
            shutil.copytree(FIXTURES / "good", chart)
            with open(chart / "Chart.yaml", "a", encoding="utf-8") as f:
                f.write("dependencies:\n  - name: redis\n    version: 1.x\n    repository: oci://example.invalid/c\n")
            res, report = self.run_json("--root", tmp)
            self.assertEqual(res.returncode, 1)
            self.assertTrue(any("redis" in n and "--dependency-build" in n for n in report["charts"][0]["notes"]))
            self.assertFalse((chart / "charts").exists())

    def _local_dep_repo(self, tmp):
        """common/ library-ish chart plus two consumers whose sanitized labels
        would clash (deploy/app vs deploy_app), both depending on it via file://."""
        root = Path(tmp) / "repo"
        shutil.copytree(FIXTURES / "good", root / "common")
        for rel, ref in (("deploy/app", "file://../../common"), ("deploy_app", "file://../common")):
            shutil.copytree(FIXTURES / "good", root / rel)
            with open(root / rel / "Chart.yaml", "a", encoding="utf-8") as f:
                f.write(f"dependencies:\n  - name: good\n    version: 0.1.0\n    repository: {ref}\n    alias: common\n")
        return root

    def test_dependency_build_file_deps_per_chart_tempdir(self):
        # file:// dependencies build offline, so this exercises --dependency-build safely.
        with tempfile.TemporaryDirectory() as tmp:
            root = self._local_dep_repo(tmp)
            res, report = self.run_json("--root", root, "--dependency-build")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            r = rows(report)
            for chart in ("deploy/app", "deploy_app"):
                self.assertEqual(r[(chart, "default")]["render"], "ok")
                # good (2 resources) + the aliased dependency (2 resources)
                self.assertEqual(r[(chart, "default")]["resources"], 4)
            for chart in ("deploy/app", "deploy_app"):
                self.assertFalse((root / chart / "charts").exists(), "chart was modified")
                self.assertFalse((root / chart / "Chart.lock").exists(), "chart was modified")

    def test_dependency_outside_root_unreviewed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            shutil.copytree(FIXTURES / "good", Path(tmp) / "outside")
            shutil.copytree(FIXTURES / "good", root / "app")
            with open(root / "app/Chart.yaml", "a", encoding="utf-8") as f:
                f.write("dependencies:\n  - name: good\n    version: 0.1.0\n    repository: file://../../outside\n")
            res, report = self.run_json("--root", root, "--dependency-build")
            self.assertEqual(res.returncode, 1)
            notes = report["charts"][0]["notes"]
            self.assertTrue(any(n.startswith("UNREVIEWED: file:// dependencies outside --root") for n in notes), notes)

    def test_flow_style_dependencies_noted(self):
        with tempfile.TemporaryDirectory() as tmp:
            chart = Path(tmp) / "app"
            shutil.copytree(FIXTURES / "good", chart)
            with open(chart / "Chart.yaml", "a", encoding="utf-8") as f:
                f.write('dependencies: [{name: redis, version: "1.0.0", repository: "oci://example.invalid/c"}]\n')
            res, report = self.run_json("--root", tmp)
            self.assertEqual(res.returncode, 1)  # helm itself reports redis missing
            self.assertTrue(any(n.startswith("UNREVIEWED: dependency check") for n in report["charts"][0]["notes"]))

    def test_out_files_distinct_for_colliding_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            chart = Path(tmp) / "repo/app"
            shutil.copytree(FIXTURES / "good", chart)
            (chart / "values-prod.yaml").write_text("port: 1111\n", encoding="utf-8")
            (chart / "values-prod.yml").write_text("port: 2222\n", encoding="utf-8")
            dev, prod = Path(tmp) / "env/dev/values.yaml", Path(tmp) / "env/prod/values.yaml"
            write(dev, "port: 3333\n")
            write(prod, "port: 4444\n")
            out = Path(tmp) / "out"
            res, report = self.run_json("--root", chart.parent, "--out", out, "--values", dev, "--values", prod)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            outs = [p["out"] for p in report["charts"][0]["profiles"]]
            self.assertEqual(len(outs), 6)
            self.assertEqual(len(set(outs)), 6, outs)
            by_id = {p["profile"]: p["out"] for p in report["charts"][0]["profiles"]}
            extras = sorted(k for k in by_id if k.startswith("extra/values.yaml~"))
            self.assertEqual(len(extras), 2, list(by_id))
            expect = {"values-prod.yaml": 1111, "values-prod.yml": 2222}
            expect.update({k: n for k, n in zip(
                sorted(extras, key=lambda k: [p["values"] for p in report["charts"][0]["profiles"]
                                              if p["profile"] == k][0]), (3333, 4444))})
            for pid, port in expect.items():
                self.assertIn(f"port: {port}", Path(by_id[pid]).read_text(encoding="utf-8"), pid)


class Validate(unittest.TestCase):
    """kubeconform validation; skipped when kubeconform is not on PATH."""

    def setUp(self):
        require_tools("helm", "kubeconform")

    def test_good_chart_validates(self):
        res = run_script("helm", SCRIPT, "--json", "--root", FIXTURES / "good", "--ignore-missing-schemas")
        report = json.loads(res.stdout)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        for p in rows(report).values():
            self.assertEqual(p["validate"], "ok")


if __name__ == "__main__":
    unittest.main()

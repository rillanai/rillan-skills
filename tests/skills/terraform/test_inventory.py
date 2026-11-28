# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Tests for skills/terraform/scripts/inventory.py."""

import csv
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.skills._util import require_working_tool, run_script, script_path

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.reader(fh))


class InventoryBasic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)
        # Copy the fixture so the test can add paths that should not be
        # committed: a .terraform/ download cache, an agent worktree copy under
        # a hidden dir, node_modules, and a dash-prefixed dir. None is counted.
        cls.root = tmp / "repo"
        shutil.copytree(FIXTURES / "basic", cls.root)
        dl = cls.root / "envs" / "prod" / ".terraform" / "modules" / "vpc"
        dl.mkdir(parents=True)
        (dl / "main.tf").write_text('resource "aws_vpc" "downloaded" {}\n', encoding="utf-8")
        for extra in (".claude/worktrees/copy/envs/prod", "node_modules/pkg", "modules/testdata/case",
                      "_archive/old"):
            d = cls.root / extra
            d.mkdir(parents=True)
            (d / "main.tf").write_text('resource "aws_vpc" "copy" {}\n', encoding="utf-8")
        evil = cls.root / "-evil"
        evil.mkdir()
        (evil / "main.tf").write_text('resource "aws_vpc" "evil" {}\n', encoding="utf-8")
        cls.out = tmp / "out"
        cls.res = run_script("terraform", "inventory.py", "--root", cls.root, "--out", cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def rows(self, name):
        return read_csv(self.out / name)

    def test_exit_and_summary(self):
        self.assertEqual(self.res.returncode, 0, self.res.stderr)
        s = self.res.stdout
        self.assertIn("module directories: 2 (roots: 1, of which INFERENCE: 0; children: 1)", s)
        self.assertIn("state units (backend/cloud blocks): 1 (s3=1); roots without one: 0", s)
        self.assertIn("lock files: 1 of 1 roots have .terraform.lock.hcl", s)
        self.assertIn("cross-state references: terraform_remote_state=1", s)
        self.assertIn("resources by provider: aws=4", s)
        self.assertIn("module calls: 2 (local=1, public_registry=1); remote calls without a pin: 0", s)
        self.assertIn("module call cycles: none", s)
        self.assertIn("UNREVIEWED (name starts with '-', not read): 1: -evil/", s)
        self.assertIn("skipped by default (hidden, vendored, build or Go-ignored dirs): 5: "
                      ".claude/, _archive/, envs/prod/.terraform/, modules/testdata/, node_modules/", s)
        self.assertIn("unparsed files: 0", s)

    def test_files_skip_terraform_dir_and_dash_paths(self):
        self.assertEqual(self.rows("files.csv"), [
            ["path", "kind"],
            ["-evil/", "skipped:dash"],
            [".claude/", "skipped:default"],
            ["_archive/", "skipped:default"],
            ["envs/prod/.terraform.lock.hcl", "lock"],
            ["envs/prod/.terraform/", "skipped:default"],
            ["envs/prod/main.tf", "tf"],
            ["envs/prod/outputs.tf", "tf"],
            ["envs/prod/prod.tfvars", "tfvars"],
            ["envs/prod/variables.tf", "tf"],
            ["modules/network/main.tf", "tf"],
            ["modules/testdata/", "skipped:default"],
            ["node_modules/", "skipped:default"],
        ])

    def test_resource_index(self):
        # Comments, heredocs and strings containing braces or the word
        # `resource` add no rows; .terraform/ and -evil/ are not read.
        self.assertEqual(self.rows("resource_index.csv"), [
            ["resource_type", "logical_name", "module_path", "provider", "count_or_for_each",
             "lifecycle_rules", "dependencies_top", "root_module", "file", "line"],
            ["aws_s3_bucket", "logs", "root", "aws", "count = var.n",
             "prevent_destroy=true; ignore_changes=[tags]", "", "envs/prod", "envs/prod/main.tf", "44"],
            ["aws_s3_bucket_policy", "logs", "root", "aws.west", "", "",
             "aws_s3_bucket.logs;data.terraform_remote_state.core", "envs/prod", "envs/prod/main.tf", "57"],
            ["data.terraform_remote_state", "core", "root", "terraform", "", "", "", "envs/prod",
             "envs/prod/main.tf", "69"],
            ["aws_subnet", "this", "module.network", "aws", "for_each = var.subnets",
             "create_before_destroy=true", "aws_vpc.this", "envs/prod", "modules/network/main.tf", "11"],
            ["aws_vpc", "this", "module.network", "aws", "", "", "", "envs/prod", "modules/network/main.tf", "7"],
        ])

    def test_module_index_and_calls(self):
        self.assertEqual(self.rows("module_index.csv"), [
            ["module", "path", "source", "source_type", "version", "inputs", "outputs",
             "resources_managed", "purpose", "root_module", "file", "line"],
            ["module.network", "modules/network", "../../modules/network", "local", "", "1", "1", "2", "",
             "envs/prod", "envs/prod/main.tf", "33"],
            ["module.vpc", "", "terraform-aws-modules/vpc/aws", "public_registry", "5.1.0", "1", "", "", "",
             "envs/prod", "envs/prod/main.tf", "38"],
        ])
        self.assertEqual(self.rows("module_calls.csv")[1:], [
            ["envs/prod", "network", "../../modules/network", "local", "", "", "modules/network", "",
             "envs/prod/main.tf", "33"],
            ["envs/prod", "vpc", "terraform-aws-modules/vpc/aws", "public_registry", "5.1.0", "exact", "", "",
             "envs/prod/main.tf", "38"],
        ])

    def test_modules(self):
        self.assertEqual(self.rows("modules.csv")[1:], [
            ["envs/prod", "root", "declares backend s3", "EVIDENCE", "", "0", "s3", ">= 1.6.0", "true",
             "3", "2", "1", "2", "3", "2", "0", "2", "1", "0", "0"],
            ["modules/network", "child", "local module source from envs/prod", "EVIDENCE", "module.network",
             "1", "", "", "false", "1", "2", "0", "0", "2", "1", "2", "0", "0", "0", "0"],
        ])

    def test_backends_redact_secrets(self):
        self.assertEqual(self.rows("backends.csv")[1:], [
            ["envs/prod", "s3", "envs/prod/main.tf", "4",
             "access_key=<redacted>; bucket=acme-state; encrypt=true; key=prod/terraform.tfstate"],
        ])

    def test_providers(self):
        self.assertEqual(self.rows("providers.csv")[1:], [
            ["envs/prod", "config", "aws", "", "", "", "", "envs/prod/main.tf", "20"],
            ["envs/prod", "config", "aws", "", "", "west", "", "envs/prod/main.tf", "24"],
            ["envs/prod", "lock", "", "registry.terraform.io/hashicorp/aws", "~> 5.0", "", "5.1.0",
             "envs/prod/.terraform.lock.hcl", "1"],
            ["envs/prod", "required", "aws", "hashicorp/aws", "~> 5.0", "", "", "envs/prod/main.tf", "12"],
            ["envs/prod", "required", "random", "hashicorp/random", ">= 3.5", "", "", "envs/prod/main.tf", "16"],
        ])

    def test_blocks(self):
        rows = {(r[1], r[2]): r[3:] for r in self.rows("blocks.csv")[1:]}
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[("envs/prod/main.tf", "77")],
                         ["moved", "", "", "from=aws_s3_bucket.old_logs; to=aws_s3_bucket.logs"])
        self.assertEqual(rows[("envs/prod/variables.tf", "1")],
                         ["variable", "", "cidr", "type=string; default=false; sensitive=false; validation=1"])
        self.assertEqual(rows[("envs/prod/variables.tf", "9")],
                         ["variable", "", "db_password", "type=string; default=false; sensitive=true; validation=0"])
        self.assertEqual(rows[("envs/prod/outputs.tf", "5")], ["output", "", "db_password", "sensitive=true"])
        self.assertEqual(rows[("envs/prod/main.tf", "44")],
                         ["resource", "aws_s3_bucket", "logs",
                          "count_or_for_each=count = var.n; lifecycle=true; prevent_destroy=true; provider=aws"])
        self.assertEqual(rows[("modules/network/main.tf", "2")], ["locals", "", "", "names=az_count;name"])

    def test_deterministic(self):
        with tempfile.TemporaryDirectory() as t:
            again = run_script("terraform", "inventory.py", "--root", self.root, "--out", t)
            self.assertEqual(again.returncode, 0)
            for name in sorted(os.listdir(self.out)):
                self.assertEqual((Path(t) / name).read_bytes(), (self.out / name).read_bytes(), name)


class InventoryEdgeCases(unittest.TestCase):
    def inventory(self, files, *args):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "repo"
        for rel, body in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(body.encode("utf-8"))
        out = Path(tmp.name) / "out"
        res = run_script("terraform", "inventory.py", "--root", root, "--out", out, *args)
        return res, out

    def test_unparsable_file_is_reported_not_fatal(self):
        res, out = self.inventory({
            "bad/main.tf": (FIXTURES / "broken" / "main.tf").read_text(encoding="utf-8"),
            "good/main.tf": 'resource "null_resource" "a" {}\n',
        })
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertEqual(read_csv(out / "errors.csv"), [
            ["file", "line", "message"],
            ["bad/main.tf", "6", "unexpected end of file: missing }"],
        ])
        self.assertEqual(read_csv(out / "resource_index.csv")[1:], [
            ["null_resource", "a", "root", "null", "", "", "", "good", "good/main.tf", "1"],
        ])

    def test_crlf_inference_nesting_cloud_and_git(self):
        res, out = self.inventory({
            "live/main.tf": (
                'terraform {\r\n  cloud {\r\n    organization = "acme"\r\n'
                '    workspaces { name = "live" }\r\n  }\r\n}\r\n'
                'module "app" {\r\n  source = "../mods/app"\r\n}\r\n'
            ),
            "mods/app/main.tf": (
                'module "db" { source = "../db" }\n'
                'module "lib" {\n  source = "git::https://example.com/lib.git?ref=v1.2.0"\n}\n'
            ),
            "mods/db/main.tf": 'resource "aws_db_instance" "x" { lifecycle { prevent_destroy = true } }\n',
            "examples/demo/main.tf": 'module "app" {\n  source = "../../mods/app"\n}\n',
        })
        self.assertEqual(res.returncode, 0, res.stderr)
        mods = {r[0]: r[1:5] for r in read_csv(out / "modules.csv")[1:]}
        self.assertEqual(mods["live"], ["root", "declares cloud", "EVIDENCE", ""])
        self.assertEqual(mods["examples/demo"][0::2], ["root", "INFERENCE"])
        self.assertEqual(mods["mods/db"], ["child", "local module source from mods/app", "EVIDENCE",
                                           "module.app.module.db"])
        # mods/app is reached from two roots, so its blocks appear once per root.
        self.assertEqual(read_csv(out / "resource_index.csv")[1:], [
            ["aws_db_instance", "x", "module.app.module.db", "aws", "", "prevent_destroy=true", "",
             "examples/demo", "mods/db/main.tf", "1"],
            ["aws_db_instance", "x", "module.app.module.db", "aws", "", "prevent_destroy=true", "",
             "live", "mods/db/main.tf", "1"],
        ])
        self.assertEqual([(r[0], r[9], r[10]) for r in read_csv(out / "module_index.csv")[1:]], [
            ("module.app", "examples/demo", "examples/demo/main.tf"),
            ("module.app.module.db", "examples/demo", "mods/app/main.tf"),
            ("module.app.module.lib", "examples/demo", "mods/app/main.tf"),
            ("module.app", "live", "live/main.tf"),
            ("module.app.module.db", "live", "mods/app/main.tf"),
            ("module.app.module.lib", "live", "mods/app/main.tf"),
        ])
        calls = {r[1]: (r[3], r[5]) for r in read_csv(out / "module_calls.csv")[1:]}
        self.assertEqual(calls["lib"], ("git", "ref"))
        self.assertEqual(read_csv(out / "backends.csv")[1:], [
            ["examples/demo", "none_declared", "", "", ""],
            ["live", "cloud", "live/main.tf", "2", "organization=acme; workspaces.name=live"],
        ])

    def test_exclude_globs(self):
        res, out = self.inventory({
            "live/main.tf": 'resource "null_resource" "a" {}\n',
            "examples/one/main.tf": 'resource "null_resource" "b" {}\n',
            "live/scratch.tf": 'resource "null_resource" "c" {}\n',
        }, "--exclude", "examples/*", "--exclude", "*/scratch.tf")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("skipped by --exclude: 2: examples/one/, live/scratch.tf", res.stdout)
        self.assertEqual([r[:3] for r in read_csv(out / "resource_index.csv")[1:]], [["null_resource", "a", "root"]])
        self.assertEqual(read_csv(out / "files.csv")[1:], [
            ["examples/one/", "skipped:exclude"],
            ["live/main.tf", "tf"],
            ["live/scratch.tf", "skipped:exclude"],
        ])

    def test_large_csv_is_chunked_and_stale_outputs_replaced(self):
        body = "".join(f'resource "null_resource" "r{i:03d}" {{}}\n' for i in range(501))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "out"
        out.mkdir()
        (out / "resource_index.csv").write_text("stale\n", encoding="utf-8")
        (out / "resource_index.part03.csv").write_text("stale\n", encoding="utf-8")
        (out / "resource_index.part01.csv.bak").write_text("keep\n", encoding="utf-8")
        root = Path(tmp.name) / "repo"
        root.mkdir()
        (root / "main.tf").write_text(body, encoding="utf-8")
        res = run_script("terraform", "inventory.py", "--root", root, "--out", out)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(sorted(f.name for f in out.glob("resource_index*")), [
            "resource_index.part01.csv", "resource_index.part01.csv.bak", "resource_index.part02.csv",
        ])
        p1 = read_csv(out / "resource_index.part01.csv")
        p2 = read_csv(out / "resource_index.part02.csv")
        self.assertEqual((len(p1), len(p2)), (501, 2))
        self.assertEqual(p1[0], p2[0])
        self.assertEqual((p1[1][1], p2[1][1]), ("r000", "r500"))
        self.assertEqual(len(read_csv(out / "blocks.part02.csv")), 2)
        self.assertIn("resource_index.part01.csv, resource_index.part02.csv", res.stdout)

    def test_cycle_is_reported(self):
        res, _ = self.inventory({
            "a/main.tf": 'module "b" { source = "../b" }\n',
            "b/main.tf": 'module "a" { source = "../a" }\n',
        })
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("module call cycles: a -> b -> a", res.stdout)
        self.assertIn("children no root reaches (module_path blank): a, b", res.stdout)


class InventoryInterface(unittest.TestCase):
    def test_existing_out_is_reused_and_foreign_files_kept(self):
        with tempfile.TemporaryDirectory() as t:
            out = Path(t)
            (out / "notes.txt").write_text("keep me\n", encoding="utf-8")
            (out / "fmt_check.csv").write_text("path\nstale.tf\n", encoding="utf-8")
            res = run_script("terraform", "inventory.py", "--root", FIXTURES / "basic", "--out", out)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((out / "notes.txt").read_text(encoding="utf-8"), "keep me\n")
            self.assertFalse((out / "fmt_check.csv").exists())
            self.assertTrue((out / "resource_index.csv").is_file())

    def test_bad_root_is_usage_error(self):
        res = run_script("terraform", "inventory.py", "--root", FIXTURES / "does-not-exist")
        self.assertEqual(res.returncode, 2)

    def test_validate_without_terraform_exits_3(self):
        with tempfile.TemporaryDirectory() as empty:
            env = dict(os.environ, PATH=empty, PYTHONDONTWRITEBYTECODE="1")
            res = subprocess.run(
                [sys.executable, str(script_path("terraform", "inventory.py")), "--root", str(FIXTURES / "basic"),
                 "--validate"],
                env=env, capture_output=True, text=True, timeout=120,
            )
        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        self.assertIn("terraform or tofu", res.stderr)

    def test_validate_fmt_clean_fixture(self):
        require_working_tool("terraform", "version")
        res = run_script("terraform", "inventory.py", "--root", FIXTURES / "basic", "--validate")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("fmt -check (terraform): 0 file(s) need formatting", res.stdout)


if __name__ == "__main__":
    unittest.main()

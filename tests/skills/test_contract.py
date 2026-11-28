# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""The contract every bundled helper script must meet (see AGENTS.md,
"Pack helper scripts"). Runs over whatever skills/*/scripts/*.py exist."""

import ast
import sys
import unittest

from tests.skills._util import all_scripts, run_script

# Imports that would let a helper reach the network. Helpers inspect the local
# checkout only.
NETWORK_MODULES = {"socket", "ssl", "http", "urllib", "ftplib", "smtplib", "imaplib", "poplib", "xmlrpc", "telnetlib"}


def imported_modules(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module.split(".")[0]


class ScriptContract(unittest.TestCase):
    def test_scripts_meet_contract(self):
        scripts = all_scripts()
        if not scripts:
            self.skipTest("no bundled scripts yet")
        for pack, path in scripts:
            with self.subTest(script=f"{pack}/{path.name}"):
                src = path.read_text(encoding="utf-8")
                lines = src.splitlines()
                self.assertEqual(lines[0], "#!/usr/bin/env python3", "first line must be the python3 shebang")
                self.assertIn("SPDX-License-Identifier: Apache-2.0", src, "missing SPDX header")

                tree = ast.parse(src, filename=str(path))
                self.assertIsNotNone(ast.get_docstring(tree), "module docstring describing the script is required")
                mods = set(imported_modules(tree))
                non_stdlib = sorted(m for m in mods if m not in sys.stdlib_module_names)
                self.assertEqual(non_stdlib, [], "helpers must use the Python standard library only")
                self.assertEqual(sorted(mods & NETWORK_MODULES), [], "helpers must not use the network")
                for node in ast.walk(tree):
                    if isinstance(node, ast.keyword) and node.arg == "shell":
                        self.assertFalse(
                            isinstance(node.value, ast.Constant) and node.value.value is True,
                            "subprocess shell=True is not portable or safe; pass an argument list",
                        )

                res = run_script(pack, path.name, "--help")
                self.assertEqual(res.returncode, 0, f"--help failed: {res.stderr}")
                self.assertTrue(res.stdout.strip(), "--help printed nothing")


if __name__ == "__main__":
    unittest.main()

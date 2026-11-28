# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Tests for skills/python/scripts/inventory.py against fixtures/proj.

The fixture directory has no __init__.py and no test*.py names, so unittest
discovery never imports it; the script itself only parses it with ast."""

import csv
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from tests.skills._util import load_script, run_script

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "proj"


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.reader(fh))


def rows(text):
    return list(csv.reader(text.strip().splitlines()))


EXPECTED = {
    "inventory.csv": """
directory,path,type,lines,summary
.,README.md,docs,3,
.,pyproject.toml,config,25,
src/demo,src/demo/__init__.py,python,18,Demo package.
src/demo,src/demo/__main__.py,python,3,
src/demo,src/demo/broken.py,python,2,
src/demo,src/demo/cli.py,python,6,Command-line interface.
src/demo,src/demo/core.py,python,44,Core logic.
tests,tests/core_test.py,python-test,20,Tests for demo.core (named *_test.py so unittest discovery skips it).
""",
    "entrypoints.csv": """
kind,name,target,path,line,certainty,evidence
console_script,demo,demo.cli:main,pyproject.toml,19,exact,[project.scripts]
main_block,demo.core,python src/demo/core.py,src/demo/core.py,43,exact,"if __name__ == ""__main__"":"
module_main,demo,python -m demo,src/demo/__main__.py,1,exact,__main__.py
test_harness,pytest,,pyproject.toml,24,exact,[tool.pytest.ini_options]
""",
    "dependencies.csv": """
path,source,group,requirement
pyproject.toml,project.dependencies,main,click
pyproject.toml,project.dependencies,main,requests>=2.31
pyproject.toml,project.optional-dependencies,dev,pytest>=8
""",
    "symbol_index.csv": """
path,module,qualname,kind,role,visibility,visibility_basis,line,end_line,signature,decorators,docstring,annotations,callers,callees
src/demo/__init__.py,demo,VERSION,constant,,public,__all__,5,5,= '0.1.0',,n/a,no,,
src/demo/__init__.py,demo,greet,function,,public,__all__,8,10,(name: str) -> str,,present,full,,
src/demo/__init__.py,demo,helper,function,,private,__all__,13,14,(x),,missing,none,,
src/demo/__init__.py,demo,_secret,function,,private,__all__,17,18,(),,missing,none,,
src/demo/cli.py,demo.cli,main,function,,public,naming,4,6,(argv=None) -> int,,present,partial,,
src/demo/core.py,demo.core,MAX_RETRIES,constant,,public,naming,5,5,: int = 3,,n/a,yes,,
src/demo/core.py,demo.core,Greeter,class,,public,naming,9,28,(),,present,,,
src/demo/core.py,demo.core,Greeter.__init__,method,,public,naming,12,13,"(self, name: str)",,missing,full,,
src/demo/core.py,demo.core,Greeter.name,method,property,public,naming,16,17,(self) -> str,property,missing,full,,
src/demo/core.py,demo.core,Greeter._reset,method,,private,naming,19,20,(self) -> None,,missing,full,,
src/demo/core.py,demo.core,Greeter.make,method,staticmethod,public,naming,23,24,(name),staticmethod,missing,none,,
src/demo/core.py,demo.core,Greeter.fetch,async_method,,public,naming,26,28,"(self, url: str, *, timeout: float = 1.0) -> bytes",,present,full,,
src/demo/core.py,demo.core,ping,async_function,,public,naming,31,32,"(host, port: int = 80) -> bool",,missing,partial,,
src/demo/core.py,demo.core,_cached,function,,private,naming,36,40,"(*args, **kwargs)",functools.lru_cache(maxsize=None),missing,none,,
src/demo/core.py,demo.core,_cached.<locals>.inner,function,,local,local,37,38,(),,missing,none,,
src/demo/core.py,demo.core,__main__,main_block,entrypoint,,,43,44,,,n/a,,,
tests/core_test.py,core_test,greeter,function,fixture,public,naming,7,8,(),pytest.fixture,missing,none,,
tests/core_test.py,core_test,test_greet,function,test,public,naming,11,12,(greeter),,missing,none,,
tests/core_test.py,core_test,TestGreeter,class,test_class,public,naming,15,20,(),,missing,,,
tests/core_test.py,core_test,TestGreeter.test_name,method,test,public,naming,16,17,(self),,missing,none,,
tests/core_test.py,core_test,TestGreeter.helper,method,,public,naming,19,20,(self),,missing,none,,
""",
    "module_index.csv": """
kind,name,path,role,name_basis,parse,lines,items,public,private,classes,functions,methods,constants,tests,fixtures,annotated,annotatable,annotated_share,documented,documentable,has_all,has_main_block
package,demo,src/demo,source,source_root,errors:1,73,15,10,5,1,7,5,2,0,0,5,12,0.42,4,13,,
module,demo,src/demo/__init__.py,source,source_root,ok,18,4,2,2,0,3,0,1,0,0,1,3,0.33,1,3,yes,no
module,demo.__main__,src/demo/__main__.py,source,source_root,ok,3,0,0,0,0,0,0,0,0,0,0,0,,0,0,no,no
module,demo.broken,src/demo/broken.py,source,source_root,error,2,,,,,,,,,,,,,,,,
module,demo.cli,src/demo/cli.py,source,source_root,ok,6,1,1,0,0,1,0,0,0,0,0,1,0.00,1,1,no,no
module,demo.core,src/demo/core.py,source,source_root,ok,44,10,7,3,1,3,5,1,0,0,4,8,0.50,2,9,no,yes
module,core_test,tests/core_test.py,test,file (INFERENCE),ok,20,5,5,0,1,2,2,0,2,1,0,4,0.00,0,5,no,no
""",
}


class InventoryFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.root = cls.tmp / "proj"
        shutil.copytree(FIXTURE, cls.root)
        # Directories the walk must skip; created here so the repo stays clean.
        for d, name, body in (
            (".venv", "pyvenv.cfg", "home = /usr\n"),
            (".venv/lib", "junk.py", "def nope(:\n"),
            ("node_modules/pkg", "index.py", "x = 1\n"),
            ("src/demo/__pycache__", "core.cpython-310.pyc", ""),
            ("env", "pyvenv.cfg", "home = /usr\n"),
            ("vendor/lib", "dep.py", "def vendored(): pass\n"),
            ("_scratch", "tmp.py", "def scratch(): pass\n"),
        ):
            (cls.root / d).mkdir(parents=True, exist_ok=True)
            (cls.root / d / name).write_text(body, encoding="utf-8")
        # A hidden copy of the whole package (as under .claude/worktrees/)
        # must not be counted twice.
        shutil.copytree(FIXTURE / "src", cls.root / ".claude" / "worktrees" / "copy" / "src")
        cls.out = cls.tmp / "out"
        cls.res = run_script("python", "inventory.py", "--root", cls.root, "--out", cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_exit_code_flags_parse_failure(self):
        self.assertEqual(self.res.returncode, 1, self.res.stderr)
        self.assertIn("src/demo/broken.py: parse error", self.res.stdout)

    def test_outputs(self):
        names = sorted(p.name for p in self.out.iterdir())
        self.assertEqual(names, sorted(list(EXPECTED) + ["unreviewed.csv"]))
        for name, text in EXPECTED.items():
            with self.subTest(csv=name):
                self.assertEqual(read_csv(self.out / name), rows(text))

    def test_unreviewed(self):
        got = read_csv(self.out / "unreviewed.csv")
        self.assertEqual(got[0], ["path", "reason", "detail"])
        # The SyntaxError message wording varies across Python versions.
        broken = [r for r in got if r[0] == "src/demo/broken.py"]
        self.assertEqual(len(broken), 1)
        self.assertEqual(broken[0][1], "parse error")
        self.assertRegex(broken[0][2], r"^SyntaxError: .+ \(line 1\)$")
        others = [r for r in got[1:] if r[0] != "src/demo/broken.py"]
        self.assertEqual(others, [
            [".claude", "skipped directory", "hidden directory"],
            [".venv", "skipped directory", "hidden directory"],
            ["_scratch", "skipped directory", "name starts with _"],
            ["env", "skipped directory", "virtualenv (pyvenv.cfg)"],
            ["node_modules", "skipped directory", "vendored, build or virtualenv tree"],
            ["vendor", "skipped directory", "vendored, build or virtualenv tree"],
        ])

    def test_hidden_copy_not_counted(self):
        for name in ("inventory.csv", "symbol_index.csv", "module_index.csv"):
            with self.subTest(csv=name):
                paths = [r[1] if name == "inventory.csv" else (r[2] if name == "module_index.csv" else r[0])
                         for r in read_csv(self.out / name)[1:]]
                self.assertFalse([x for x in paths if x.startswith(".claude")], paths)
        self.assertIn("symbols: 20 ", self.res.stdout)
        self.assertIn("- .claude: skipped directory: hidden directory", self.res.stdout)

    def test_deterministic(self):
        out2 = self.tmp / "out2"
        res = run_script("python", "inventory.py", "--root", self.root, "--out", out2)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout.replace(str(out2), "OUT"), self.res.stdout.replace(str(self.out), "OUT"))
        for p in sorted(self.out.iterdir()):
            self.assertEqual((out2 / p.name).read_bytes(), p.read_bytes(), p.name)


class InventoryBehaviour(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_clean_project_exits_zero_and_chunks(self):
        root = self.tmp / "big"
        root.mkdir()
        (root / "consts.py").write_text("".join(f"C{i:03d} = {i}\n" for i in range(501)), encoding="utf-8")
        out = self.tmp / "out"
        out.mkdir()
        (out / "symbol_index.csv").write_text("stale\n", encoding="utf-8")
        (out / "symbol_index.part07.csv").write_text("stale\n", encoding="utf-8")
        (out / "notes.txt").write_text("keep\n", encoding="utf-8")
        res = run_script("python", "inventory.py", "--root", root, "--out", out)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        names = sorted(p.name for p in out.iterdir())
        self.assertIn("symbol_index.part01.csv", names)
        self.assertIn("symbol_index.part02.csv", names)
        self.assertNotIn("symbol_index.csv", names)
        self.assertNotIn("symbol_index.part07.csv", names)
        self.assertIn("notes.txt", names)
        p1 = read_csv(out / "symbol_index.part01.csv")
        p2 = read_csv(out / "symbol_index.part02.csv")
        self.assertEqual(len(p1), 501)  # header + 500
        self.assertEqual(p1[0], p2[0])
        self.assertEqual(p2[1][2], "C500")

    def test_exclude_and_no_out(self):
        root = self.tmp / "r"
        (root / "gen").mkdir(parents=True)
        (root / "gen" / "bad.py").write_text("def x(:\n", encoding="utf-8")
        (root / "app.py").write_text(
            "from fastapi import FastAPI\napp = FastAPI()\n__all__ = ['app'] + []\n", encoding="utf-8"
        )
        res = run_script("python", "inventory.py", "--root", root, "--exclude", "gen")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("no CSVs written", res.stdout)
        self.assertIn("asgi_app 1", res.stdout)

    def test_usage_error(self):
        res = run_script("python", "inventory.py", "--root", self.tmp / "missing")
        self.assertEqual(res.returncode, 2)
        res = run_script("python", "inventory.py", "--bogus")
        self.assertEqual(res.returncode, 2)

    def test_newer_syntax_is_reported_not_fatal(self):
        # PEP 695 syntax: parses on 3.12+, is a reported parse error before.
        (self.tmp / "new.py").write_text("type Alias = int\ndef ok(): pass\n", encoding="utf-8")
        res = run_script("python", "inventory.py", "--root", self.tmp)
        if sys.version_info >= (3, 12):
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        else:
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("new.py: parse error: SyntaxError", res.stdout)


class TomlReader(unittest.TestCase):
    def setUp(self):
        self.mod = load_script("python", "inventory.py")

    def test_subset(self):
        data = self.mod.parse_toml(
            '# c\n[project]\nname = "x"  # trailing\n'
            "dependencies = [\n  'a>=1',\n  \"b\\u0021\",\n]\n"
            'dynamic = ["version"]\n'
            '[project.entry-points."pkg.plugins"]\nfoo = "m:f"\n'
            "[tool.poetry]\npackages = [{ include = \"x\", from = \"src\" }]\n"
            '[tool.x]\nmulti = """\nline1\nline2"""\nlit = \'\'\'raw\\n\'\'\'\n'
            "n = 1_000\nf = 1.5\nb = true\nd = 1979-05-27T07:32:00Z\n"
            "a.b.c = 'dotted'\n[[tool.list]]\nk = 1\n[[tool.list]]\nk = 2\n"
        )
        self.assertEqual(data["project"]["name"], "x")
        self.assertEqual(data["project"]["dependencies"], ["a>=1", "b!"])
        self.assertEqual(data["project"]["entry-points"]["pkg.plugins"], {"foo": "m:f"})
        self.assertEqual(data["tool"]["poetry"]["packages"], [{"include": "x", "from": "src"}])
        x = data["tool"]["x"]
        self.assertEqual(x["multi"], "line1\nline2")
        self.assertEqual(x["lit"], "raw\\n")
        self.assertEqual((x["n"], x["f"], x["b"], x["d"]), (1000, 1.5, True, "1979-05-27T07:32:00Z"))
        self.assertEqual(x["a"], {"b": {"c": "dotted"}})
        self.assertEqual(data["tool"]["list"], [{"k": 1}, {"k": 2}])

    def test_errors(self):
        for bad in ('[project\nname = "x"\n', 'name = "unterminated\n', "k = [1, 2\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(self.mod.TomlError):
                    self.mod.parse_toml(bad)


if __name__ == "__main__":
    unittest.main()

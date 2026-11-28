# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Tests for skills/python/scripts/inventory.py against fixtures/proj.

The fixture directory has no __init__.py and no test*.py names, so unittest
discovery never imports it; the script itself only parses it with ast."""

import csv
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from unittest import mock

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
        # Look-alikes of chunk names that the script never writes must survive.
        (out / "symbol_index.part01.backup.csv").write_text("keep\n", encoding="utf-8")
        (out / "symbol_index.part-notes.csv").write_text("keep\n", encoding="utf-8")
        res = run_script("python", "inventory.py", "--root", root, "--out", out)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        names = sorted(p.name for p in out.iterdir())
        self.assertIn("symbol_index.part01.csv", names)
        self.assertIn("symbol_index.part02.csv", names)
        self.assertNotIn("symbol_index.csv", names)
        self.assertNotIn("symbol_index.part07.csv", names)
        self.assertIn("notes.txt", names)
        self.assertIn("symbol_index.part01.backup.csv", names)
        self.assertIn("symbol_index.part-notes.csv", names)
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


def symbols_of(testcase, source, name="m.py"):
    """Run the script on a one-file checkout; return (result, symbol rows by qualname)."""
    root = testcase.tmp / "one"
    root.mkdir(exist_ok=True)
    (root / name).write_text(source, encoding="utf-8")
    out = testcase.tmp / "one-out"
    res = run_script("python", "inventory.py", "--root", root, "--out", out)
    got = read_csv(out / "symbol_index.csv")
    head = got[0]
    return res, {r[head.index("qualname")]: dict(zip(head, r)) for r in got[1:]}


class InventoryRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_all_mutations_make_visibility_inference(self):
        cases = {
            "append": "__all__ = ['a']\n__all__.append('b')\n",
            "extend": "__all__ = ['a']\n__all__.extend(['b'])\n",
            "augassign": "__all__ = ['a']\n__all__ += ['b']\n",
            "conditional": "import sys\n__all__ = ['a']\nif sys.platform:\n    __all__ = ['a', 'b']\n",
        }
        for label, head in cases.items():
            with self.subTest(case=label):
                res, rows = symbols_of(self, head + "def a(): pass\ndef b(): pass\n")
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                for q in ("a", "b"):
                    self.assertEqual(rows[q]["visibility"], "public")
                    self.assertEqual(rows[q]["visibility_basis"], "INFERENCE: dynamic __all__")
        res, rows = symbols_of(self, "__all__ = ['a']\ndef a(): pass\ndef b(): pass\n")
        self.assertEqual((rows["b"]["visibility"], rows["b"]["visibility_basis"]), ("private", "__all__"))

    def test_definitions_in_compound_statements(self):
        src = (
            "import contextlib\n"
            "for _i in range(1):\n    def in_for(): pass\nelse:\n    def in_for_else(): pass\n"
            "async def outer():\n    async for _x in y():\n        def in_async_for(): pass\n"
            "while False:\n    def in_while(): pass\n"
            "with contextlib.suppress(Exception):\n    def in_with(): pass\n"
            "try:\n    def in_try(): pass\nexcept Exception:\n    def in_except(): pass\n"
            "finally:\n    def in_finally(): pass\n"
            "match 1:\n    case 1:\n        def in_match(): pass\n    case _:\n        CONST_IN_MATCH = 2\n"
            "if __name__ == '__main__':\n    def in_main(): pass\nelse:\n    def in_main_else(): pass\n"
        )
        res, rows = symbols_of(self, src)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        for q in ("in_for", "in_for_else", "outer.<locals>.in_async_for", "in_while", "in_with",
                  "in_try", "in_except", "in_finally", "in_match", "CONST_IN_MATCH",
                  "in_main", "in_main_else", "__main__"):
            self.assertIn(q, rows)
        self.assertEqual(rows["in_main"]["kind"], "function")

    def test_unreadable_metadata_is_reported(self):
        root = self.tmp / "meta"
        root.mkdir()
        (root / "pyproject.toml").write_bytes(b'[project]\nname = "caf\xe9"\n')
        (root / "requirements.txt").write_text("ok>=1\n", encoding="utf-8")
        (root / "m.py").write_text("def f(): pass\n", encoding="utf-8")
        out = self.tmp / "meta-out"
        res = run_script("python", "inventory.py", "--root", root, "--out", out)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertNotIn("Traceback", res.stderr)
        unrev = read_csv(out / "unreviewed.csv")
        self.assertEqual([r[:2] for r in unrev[1:]], [["pyproject.toml", "unreadable"]])
        self.assertIn("not UTF-8", unrev[1][2])
        self.assertEqual(read_csv(out / "dependencies.csv")[1], ["requirements.txt", "requirements file", "requirements", "ok>=1"])
        self.assertEqual(len(read_csv(out / "symbol_index.csv")), 2)

    def test_metadata_oserror_is_reported(self):
        mod = load_script("python", "inventory.py")
        root = self.tmp / "os"
        root.mkdir()
        (root / "setup.cfg").write_text("[metadata]\nname = x\n", encoding="utf-8")
        real = Path.read_text

        def boom(self, *a, **k):
            if self.name == "setup.cfg":
                raise PermissionError(13, "Permission denied")
            return real(self, *a, **k)

        with mock.patch.object(Path, "read_text", boom), mock.patch("sys.stdout"):
            code = mod.main(["--root", str(root), "--out", str(self.tmp / "os-out")])
        self.assertEqual(code, 1)
        unrev = read_csv(self.tmp / "os-out" / "unreviewed.csv")
        self.assertEqual(unrev[1:], [["setup.cfg", "unreadable", "Permission denied"]])

    def test_walk_errors_are_reported(self):
        mod = load_script("python", "inventory.py")
        root = (self.tmp / "w").resolve()  # resolved, as the script resolves --root
        (root / "pkg").mkdir(parents=True)
        (root / "ok.py").write_text("def f(): pass\n", encoding="utf-8")
        real_walk = os.walk

        def walk(top, onerror=None, **kw):
            onerror(PermissionError(13, "Permission denied", str(root / "locked")))
            yield from real_walk(top, onerror=onerror, **kw)

        with mock.patch.object(mod.os, "walk", walk), mock.patch("sys.stdout"):
            code = mod.main(["--root", str(root), "--out", str(self.tmp / "w-out")])
        self.assertEqual(code, 1)
        unrev = read_csv(self.tmp / "w-out" / "unreviewed.csv")
        self.assertEqual(unrev[1:], [["locked", "unreadable", "directory: Permission denied"]])

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "needs POSIX permissions as a non-root user")
    def test_unlistable_directory_real(self):
        root = self.tmp / "perm"
        locked = root / "locked"
        locked.mkdir(parents=True)
        (locked / "hidden.py").write_text("x = 1\n", encoding="utf-8")
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o755)
        res = run_script("python", "inventory.py", "--root", root, "--out", self.tmp / "perm-out")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("locked: unreadable", res.stdout)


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

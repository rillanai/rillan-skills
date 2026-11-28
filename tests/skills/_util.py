# SPDX-FileCopyrightText: 2026 Rillan AI LLC
# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for tests of the helper scripts bundled in skill packs."""

import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILLS = REPO / "skills"
FIXTURES = Path(__file__).resolve().parent


def script_path(pack: str, name: str) -> Path:
    """Path of skills/<pack>/scripts/<name>."""
    return SKILLS / pack / "scripts" / name


def all_scripts():
    """Every bundled helper script, as (pack, path) pairs."""
    return sorted(
        (p.parent.parent.name, p)
        for p in SKILLS.glob("*/scripts/*.py")
        if not p.name.startswith(("_", "."))
    )


def run_script(pack: str, name: str, *args, cwd=None, timeout=300):
    """Run a bundled script with the current interpreter and return the
    CompletedProcess (text mode, output captured, never raises on exit code)."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, str(script_path(pack, name)), *map(str, args)],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def load_script(pack: str, name: str):
    """Import a bundled script as a module, for unit-testing its functions.

    Bytecode writing is turned off while importing so no __pycache__ lands
    inside skills/<pack>/scripts/."""
    import importlib.util

    path = script_path(pack, name)
    spec = importlib.util.spec_from_file_location(f"skill_{pack}_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def require_tools(*tools):
    """Skip the calling test unless every named executable is on PATH."""
    missing = [t for t in tools if shutil.which(t) is None]
    if missing:
        raise unittest.SkipTest("tool(s) not on PATH: " + ", ".join(missing))


def require_working_tool(*argv, timeout=60):
    """Skip the calling test unless argv (e.g. ("deadcode", "-h") or
    ("cargo", "clippy", "--version")) is on PATH and exits 0. Catches stale or
    mismatched binaries that require_tools would accept."""
    require_tools(argv[0])
    try:
        res = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise unittest.SkipTest(f"{argv[0]} cannot run: {exc}")
    if res.returncode != 0:
        raise unittest.SkipTest(f"{' '.join(argv)} exited {res.returncode}: {res.stderr.strip()[:200]}")

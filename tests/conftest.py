import subprocess
from pathlib import Path

import pytest

# Git runs for real, on repos in tmp_path. Ruff is how test_conventions.py lints.
REAL_PROGRAMS = {"git", "ruff"}


class _GuardedPopen(subprocess.Popen):
    def __init__(self, args, *rest, **kwargs):
        program = args if isinstance(args, (str, Path)) else args[0]
        if Path(program).name not in REAL_PROGRAMS:
            pytest.fail(
                f"This test tried to run {program!r} for real. Patch the call instead, "
                "as test_autopkg_commands.py does: AutoPkg isn't installed where the "
                "tests run, and on a Mac that has it, it would change real recipes."
            )
        super().__init__(args, *rest, **kwargs)


@pytest.fixture(autouse=True)
def no_external_programs(monkeypatch):
    """Every subprocess function starts its program with Popen, so guard that."""
    monkeypatch.setattr(subprocess, "Popen", _GuardedPopen)

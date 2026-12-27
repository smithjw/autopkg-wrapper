"""Tests for finding the overrides repo and what gets logged about it."""

import json
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

from autopkg_wrapper.autopkg_wrapper import get_override_repo_info


def _args(**overrides) -> SimpleNamespace:
    base = {
        "overrides_repo_path": None,
        "autopkg_prefs": None,
        "branch_name": "trust",
        "github_token": None,
        "create_pr": False,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(
        ["git", "-C", str(path), "remote", "add", "origin"]
        + ["https://github.com/example/overrides.git"],
        check=True,
    )
    return path


def _prefs(tmp_path: Path, **values) -> Path:
    prefs = tmp_path / "prefs.json"
    prefs.write_text(json.dumps(values))
    return prefs


class TestDebugLogging:
    def test_secrets_are_not_logged(self, tmp_path, caplog):
        repo = _git_repo(tmp_path / "repo")
        prefs = _prefs(
            tmp_path, RECIPE_OVERRIDE_DIRS=str(repo), API_PASSWORD="prefs-secret"
        )

        with caplog.at_level(logging.DEBUG):
            info = get_override_repo_info(
                _args(autopkg_prefs=prefs, github_token="token-secret")
            )

        assert info["github_token"] == "token-secret"
        assert "token-secret" not in caplog.text
        assert "prefs-secret" not in caplog.text
        assert "API_PASSWORD" in caplog.text

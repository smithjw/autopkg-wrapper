"""Tests for finding the overrides repo and what gets logged about it."""

import json
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from autopkg_wrapper.autopkg_wrapper import get_override_repo_info
from autopkg_wrapper.models.recipe import Recipe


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


class TestFindOverrideRepo:
    def test_overrides_folder_inside_repo(self, tmp_path):
        repo = _git_repo(tmp_path / "repo")
        (repo / "overrides").mkdir()
        for path in (repo, repo / "overrides"):
            info = get_override_repo_info(_args(overrides_repo_path=path))
            assert info["override_repo_path"] == repo
            assert info["override_repo_remote_ref"] == "example/overrides"

    def test_prefs_with_a_list_of_folders(self, tmp_path):
        repo = _git_repo(tmp_path / "repo")
        prefs = _prefs(
            tmp_path, RECIPE_OVERRIDE_DIRS=[str(tmp_path / "a" / "b"), str(repo)]
        )
        info = get_override_repo_info(_args(autopkg_prefs=prefs))
        assert info["override_repo_path"] == repo

    def test_home_folder_and_autopkg_default(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        custom = _git_repo(tmp_path / "custom")
        prefs = _prefs(tmp_path, RECIPE_OVERRIDE_DIRS="~/custom")
        info = get_override_repo_info(_args(autopkg_prefs=prefs))
        assert info["override_repo_path"] == custom

        # No preferences at all: AutoPkg uses this folder
        default = _git_repo(tmp_path / "Library/AutoPkg/RecipeOverrides")
        assert get_override_repo_info(_args())["override_repo_path"] == default

    def test_git_worktree(self, tmp_path):
        (tmp_path / "wt").mkdir()
        (tmp_path / "wt" / ".git").write_text("gitdir: elsewhere\n")
        with pytest.raises(ValueError, match="Unsupported Git remote URL"):
            # Found the worktree; there is just no real repo behind this one
            get_override_repo_info(_args(overrides_repo_path=tmp_path / "wt"))

    def test_no_repo_says_what_to_do(self, tmp_path):
        folder = tmp_path / "a" / "b"
        folder.mkdir(parents=True)
        with pytest.raises(ValueError, match="--overrides-repo-path"):
            get_override_repo_info(_args(overrides_repo_path=folder))

    def test_unreadable_prefs(self, tmp_path):
        prefs = tmp_path / "prefs.plist"
        prefs.write_text("not a plist")
        with pytest.raises(ValueError, match="not a valid plist or JSON"):
            get_override_repo_info(_args(autopkg_prefs=prefs))


class TestFindRecipeFile:
    def test_searches_every_override_folder(self, tmp_path):
        nested = tmp_path / "two" / "nested"
        nested.mkdir(parents=True)
        (nested / "Foo.download.recipe.yaml").touch()
        prefs = _prefs(
            tmp_path,
            RECIPE_OVERRIDE_DIRS=[str(tmp_path / "one"), str(tmp_path / "two")],
        )
        found = Recipe("Foo.download")._find_recipe_file_path(
            _args(autopkg_prefs=prefs)
        )
        assert found == nested / "Foo.download.recipe.yaml"
        missing = Recipe("Bar.download")._find_recipe_file_path(
            _args(autopkg_prefs=prefs)
        )
        assert missing is None

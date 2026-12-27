"""Tests for committing and pushing trust updates, against real local Git repos."""

import subprocess
from types import SimpleNamespace

import pytest

from autopkg_wrapper.autopkg_wrapper import publish_trust_updates
from autopkg_wrapper.models.recipe import Recipe


def _git(path, *args) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, text=True, capture_output=True
    ).stdout.strip()


class Repo:
    def __init__(self, tmp_path):
        self.remote = tmp_path / "remote.git"
        self.path = tmp_path / "repo"
        self.path.mkdir()
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        _git(self.path, "init", "-q", "-b", "main")
        _git(self.path, "config", "user.name", "Test")
        _git(self.path, "config", "user.email", "test@example.com")
        _git(self.path, "config", "commit.gpgsign", "false")
        _git(self.path, "remote", "add", "origin", str(self.remote))
        (self.path / "overrides").mkdir()
        for name in ("A.download", "B.download", "My App [1].download"):
            self.recipe_file(name).write_text("old\n")
        (self.path / "notes.txt").write_text("old\n")
        _git(self.path, "add", "-A")
        _git(self.path, "commit", "-q", "-m", "init")
        _git(self.path, "push", "-q", "origin", "main")
        self.git_info = {
            "__git_dir": f"--git-dir={self.path / '.git'}",
            "__work_tree": f"--work-tree={self.path}",
            "override_trust_branch": "trust",
        }

    def recipe_file(self, name):
        return self.path / "overrides" / f"{name}.recipe.yaml"

    def publish(self, *names, change=True):
        recipes = []
        for name in names:
            recipe = Recipe(name)
            recipe.verified = False
            recipes.append(recipe)
            if change:
                self.recipe_file(name).write_text("new\n")
        args = SimpleNamespace(
            dry_run=False,
            disable_git_commands=False,
            disable_recipe_trust_check=False,
        )
        return publish_trust_updates(recipes, self.git_info, args)

    def pushed(self, branch="trust"):
        return _git(self.remote, "log", "--reverse", "--format=%s", branch).split("\n")


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


class TestPublishTrustUpdates:
    def test_one_commit_per_recipe(self, repo):
        assert repo.publish("A.download", "B.download", "My App [1].download") is True
        assert repo.pushed() == [
            "init",
            "Updating Trust Info for A.download",
            "Updating Trust Info for B.download",
            "Updating Trust Info for My App [1].download",
        ]
        changed = _git(repo.path, "show", "--format=", "--name-only", "HEAD~1")
        assert changed == "overrides/B.download.recipe.yaml"
        assert _git(repo.path, "status", "--short") == ""

    def test_other_tracked_changes_are_still_included(self, repo):
        (repo.path / "notes.txt").write_text("new\n")
        assert repo.publish("A.download") is True
        assert _git(repo.remote, "show", "trust:notes.txt") == "new"

    def test_keeps_commits_already_on_the_remote_branch(self, repo):
        _git(repo.path, "checkout", "-q", "-b", "trust")
        (repo.path / "notes.txt").write_text("earlier\n")
        _git(repo.path, "commit", "-q", "-am", "earlier")
        _git(repo.path, "push", "-q", "origin", "trust")
        _git(repo.path, "checkout", "-q", "main")
        _git(repo.path, "branch", "-D", "trust")

        assert repo.publish("A.download") is True
        assert repo.pushed() == [
            "init",
            "earlier",
            "Updating Trust Info for A.download",
        ]

    def test_reuses_a_local_branch_from_an_earlier_run(self, repo):
        _git(repo.path, "branch", "trust")
        assert repo.publish("A.download") is True
        assert repo.pushed() == ["init", "Updating Trust Info for A.download"]

    def test_never_commits_to_another_branch(self, repo, caplog):
        assert repo.publish("A.download") is True
        _git(repo.path, "checkout", "-q", "main")
        # The local trust branch changed the same file, so Git won't switch to it
        repo.recipe_file("A.download").write_text("newer\n")
        assert repo.publish("A.download", change=False) is False
        assert _git(repo.path, "log", "--format=%s", "main") == "init"
        assert "Git could not switch to branch trust" in caplog.text

    def test_nothing_changed_pushes_nothing(self, repo):
        assert repo.publish("A.download", change=False) is True
        assert _git(repo.remote, "branch", "--list", "trust") == ""

    def test_rejected_push_is_reported(self, repo, caplog):
        hook = repo.remote / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho 'branch is protected' >&2\nexit 1\n")
        hook.chmod(0o755)
        assert repo.publish("A.download") is False
        assert "Git could not push branch trust" in caplog.text
        assert "branch is protected" in caplog.text

    def test_conflicting_pull_does_not_leave_a_rebase_open(self, repo):
        assert repo.publish("A.download") is True
        _git(repo.path, "checkout", "-q", "main")
        _git(repo.path, "branch", "-D", "trust")
        repo.recipe_file("A.download").write_text("different\n")
        assert repo.publish("A.download", change=False) is False
        assert not (repo.path / ".git" / "rebase-merge").exists()

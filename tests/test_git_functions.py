from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from autopkg_wrapper.utils import git_functions as gf


class DummyRecipe:
    def __init__(self, name, results):
        self.name = name  # Changed to match refactored Recipe class
        self.results = results

    @property
    def identifier(self):
        return self.name


class TestGitFunctions:
    def test_get_repo_info_parses_url(self):
        with patch.object(gf, "git_run") as git_run:
            git_run.return_value = SimpleNamespace(
                stdout="https://github.com/example-org/example-repo.git\n"
            )
            url, ref = gf.get_repo_info("--git-dir=/tmp/repo/.git")

        assert url == "https://github.com/example-org/example-repo"
        assert ref == "example-org/example-repo"

    def test_get_repo_info_parses_ssh_remote(self):
        with patch.object(gf, "git_run") as git_run:
            git_run.return_value = SimpleNamespace(
                stdout="git@github.com:Example-Org/Example-Repo.git\n"
            )
            url, ref = gf.get_repo_info("--git-dir=/tmp/repo/.git")

        assert url == "https://github.com/Example-Org/Example-Repo"
        assert ref == "Example-Org/Example-Repo"

    def test_get_repo_info_accepts_trailing_slash(self):
        with patch.object(gf, "git_run") as git_run:
            git_run.return_value = SimpleNamespace(stdout="https://github.com/o/r/\n")
            assert gf.get_repo_info("--git-dir=/tmp/repo/.git") == (
                "https://github.com/o/r",
                "o/r",
            )

    def test_get_repo_info_error_hides_credentials(self):
        with patch.object(gf, "git_run") as git_run:
            git_run.return_value = SimpleNamespace(
                stdout="https://user:secret@git.example.com/o/r.git\n"
            )
            with pytest.raises(ValueError, match="git.example.com") as exc:
                gf.get_repo_info("--git-dir=/tmp/repo/.git")
        assert "secret" not in str(exc.value)

    def test_create_issue_for_failed_recipes_none_when_empty(self):
        git_info = {
            "github_token": "t",
            "override_repo_remote_ref": "o/r",
            "override_repo_url": "https://github.com/o/r",
        }
        assert gf.create_issue_for_failed_recipes(git_info, []) is None

    def test_create_issue_for_failed_recipes_creates_issue(self):
        git_info = {
            "github_token": "t",
            "override_repo_remote_ref": "o/r",
            "override_repo_url": "https://github.com/o/r",
        }
        failed = [
            DummyRecipe(
                "BadRecipe",
                {
                    "failed": [
                        {"message": "trust error", "traceback": "tb"},
                    ]
                },
            )
        ]

        mock_issue = SimpleNamespace(number=123)
        mock_repo = MagicMock()
        mock_repo.create_issue.return_value = mock_issue
        mock_github = MagicMock()
        mock_github.get_repo.return_value = mock_repo

        with patch.object(gf, "Github", return_value=mock_github):
            url = gf.create_issue_for_failed_recipes(git_info, failed)

        assert url == "https://github.com/o/r/issues/123"
        args, kwargs = mock_repo.create_issue.call_args
        assert "AutoPkg Recipe Failures" in kwargs["title"]
        assert "BadRecipe" in kwargs["body"]
        assert kwargs["labels"] == ["autopkg-failure"]

    def test_create_issue_with_trust_verification_failure(self):
        """Test that trust verification failures are properly formatted in issues."""
        git_info = {
            "github_token": "t",
            "override_repo_remote_ref": "o/r",
            "override_repo_url": "https://github.com/o/r",
        }
        failed = [
            DummyRecipe(
                "TrustFailedRecipe",
                {
                    "failed": [
                        {"message": "Trust verification failed"},
                    ]
                },
            )
        ]

        mock_issue = SimpleNamespace(number=456)
        mock_repo = MagicMock()
        mock_repo.create_issue.return_value = mock_issue
        mock_github = MagicMock()
        mock_github.get_repo.return_value = mock_repo

        with patch.object(gf, "Github", return_value=mock_github):
            url = gf.create_issue_for_failed_recipes(git_info, failed)

        assert url == "https://github.com/o/r/issues/456"
        args, kwargs = mock_repo.create_issue.call_args
        assert "TrustFailedRecipe" in kwargs["body"]
        assert "Trust verification failed" in kwargs["body"]

"""Tests for a whole run of main(), with AutoPkg, Git, GitHub and Slack replaced.

The recipe name decides what the fake AutoPkg does:
 - BadTrust*  fails verification, and its trust info can be updated
 - NoUpdate*  fails verification, and updating its trust info fails too
 - Fails*     fails when it runs
 - any other  runs fine
"""

import plistlib
import subprocess
from unittest.mock import MagicMock

import pytest

from autopkg_wrapper import autopkg_wrapper as wrapper
from autopkg_wrapper.models.recipe import Recipe


@pytest.fixture
def run(monkeypatch, tmp_path):
    calls = MagicMock()
    calls.ran = []
    calls.git.get_current_branch.return_value = "trust"
    calls.publish.return_value = True
    calls.git.create_pull_request.return_value = "https://github.com/o/r/pull/1"
    calls.slack.return_value = []
    calls.reports.return_value = 0

    def verify(self, args):
        self.verified = not self.name.startswith(("BadTrust", "NoUpdate"))
        if not self.verified:
            self.results["message"] = f"{self.name}: FAILED"

    def update(self, args):
        if self.name.startswith("NoUpdate"):
            raise subprocess.CalledProcessError(1, "autopkg")

    def run_recipe(self, args):
        calls.ran.append(self.name)
        if self.name.startswith("Fails"):
            self.error = True
            self.results["failed"] = [{"message": "failed"}]

    monkeypatch.setattr(Recipe, "verify_trust_info", verify)
    monkeypatch.setattr(Recipe, "update_trust_info", update)
    monkeypatch.setattr(Recipe, "run", run_recipe)
    monkeypatch.setattr(wrapper, "git", calls.git)
    monkeypatch.setattr(wrapper, "get_override_repo_info", calls.repo_info)
    monkeypatch.setattr(wrapper, "publish_trust_updates", calls.publish)
    monkeypatch.setattr(wrapper.slack, "send_notifications", calls.slack)
    monkeypatch.setattr(wrapper, "process_reports", calls.reports)
    monkeypatch.chdir(tmp_path)
    for name in ("AW_RECIPES", "AW_RECIPE_FILE", "AW_CREATE_PR", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    def _run(*argv):
        monkeypatch.setattr("sys.argv", ["autopkg_wrapper", *argv])
        try:
            wrapper.main()
        except SystemExit as e:
            calls.exit_code = e.code
        else:
            calls.exit_code = 0
        return calls

    return _run


EVERYTHING = (
    "--slack-token=x",
    "--github-token=x",
    "--create-pr",
    "--create-issues",
    "--process-reports",
)


class TestExitCodes:
    def test_clean_run(self, run):
        calls = run("--recipes", "A.download", "B.download")
        assert calls.exit_code == 0
        assert sorted(calls.ran) == ["A.download", "B.download"]
        # Nothing to commit, so the overrides repo isn't needed at all
        calls.repo_info.assert_not_called()

    def test_failed_recipe_still_exits_with_0(self, run):
        assert run("--recipes", "Fails.download").exit_code == 0

    def test_strict_reports_exit_code_is_kept(self, run):
        calls = run("--recipes", "A.download")  # set up the shared mocks
        calls.reports.return_value = 1
        assert run("--recipes", "A.download", "--process-reports").exit_code == 1


class TestOneFailureDoesNotStopTheRest:
    def _assert_rest_happened(self, calls):
        assert calls.slack.called
        assert calls.git.create_pull_request.called
        assert calls.git.create_issue_for_failed_recipes.called
        assert calls.reports.called

    def test_failed_trust_update(self, run):
        calls = run("--recipes", "NoUpdate.x", "BadTrust.x", "A.x", *EVERYTHING)
        assert calls.exit_code == 1
        assert calls.ran == ["A.x"]
        assert calls.publish.called
        self._assert_rest_happened(calls)
        failed = calls.git.create_issue_for_failed_recipes.call_args.kwargs
        assert [r.name for r in failed["failed_recipes"]] == ["NoUpdate.x"]
        assert failed["failed_recipes"][0].results["failed"] == [
            {"message": "NoUpdate.x: FAILED"}
        ]

    @pytest.mark.parametrize("step", ["publish", "slack", "pull", "issue"])
    def test_failed_step(self, run, step):
        calls = run("--recipes", "A.x")
        {
            "publish": calls.publish,
            "slack": calls.slack,
            "pull": calls.git.create_pull_request,
            "issue": calls.git.create_issue_for_failed_recipes,
        }[step].configure_mock(
            **(
                {"return_value": ["A.x"]}
                if step == "slack"
                else {"side_effect": RuntimeError("no")}
            )
        )
        calls = run("--recipes", "BadTrust.x", "Fails.x", *EVERYTHING)
        assert calls.exit_code == 1
        self._assert_rest_happened(calls)


class TestPullRequestStep:
    def test_clean_run_has_nothing_to_open(self, run, caplog):
        calls = run("--recipes", "A.x")
        calls.git.create_pull_request.return_value = None
        with caplog.at_level("INFO"):
            assert run("--recipes", "A.x", "--create-pr").exit_code == 0
        assert "No trust updates to open a Pull Request for" in caplog.text

    def test_updates_that_never_got_pushed_are_a_failure(self, run):
        calls = run("--recipes", "A.x")
        calls.publish.return_value = False
        calls.git.create_pull_request.return_value = None
        assert run("--recipes", "BadTrust.x", "--create-pr").exit_code == 1


class TestReportsOnly:
    def test_existing_reports_need_no_recipes(self, run):
        for option in ("--reports-zip", "--reports-dir"):
            calls = run("--process-reports", option, "somewhere")
            assert calls.exit_code == 0
            assert calls.ran == []
            assert calls.reports.called
            calls.reports.reset_mock()

    def test_reports_work_without_an_overrides_repo(self, run, caplog):
        calls = run("--recipes", "A.x")
        calls.repo_info.side_effect = ValueError("No Git repository found")
        assert run("--process-reports", "--reports-zip", "x.zip").exit_code == 0
        assert calls.reports.call_args.kwargs["repo_url"] is None
        assert "Reports will not link to recipe files" in caplog.text

    @pytest.mark.parametrize(
        "argv",
        [
            [],
            ["--process-reports"],
            ["--reports-zip", "x.zip"],
            ["--recipes", "--process-reports", "--reports-zip", "x.zip"],
            ["--update-trust-only", "--process-reports", "--reports-zip", "x.zip"],
        ],
    )
    def test_missing_recipes_are_still_an_error(self, run, argv):
        calls = run(*argv)
        assert calls.exit_code == 1
        calls.reports.assert_not_called()


def test_readme_report_example(monkeypatch, tmp_path):
    """The README's "Process a reports zip explicitly" example, for real."""
    import zipfile

    report = {
        "failures": [],
        "summary_results": {
            "jamfpackageuploader_summary_result": {
                "data_rows": [{"name": "Foo", "version": "1.0", "pkg_name": "Foo.pkg"}]
            }
        },
    }
    with zipfile.ZipFile(tmp_path / "autopkg_report-1.zip", "w") as zf:
        zf.writestr("autopkg_report-1/Foo.upload.plist", plistlib.dumps(report))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("AW_RECIPES", raising=False)
    monkeypatch.setattr(
        "sys.argv",
        [
            "autopkg_wrapper",
            "--process-reports",
            "--reports-zip",
            str(tmp_path / "autopkg_report-1.zip"),
            "--reports-extract-dir",
            str(tmp_path / "reports"),
            "--reports-out-dir",
            str(tmp_path / "summary"),
        ],
    )
    wrapper.main()
    summary = (tmp_path / "summary" / "job_summary.md").read_text()
    assert "| Foo | Foo.upload | Foo.pkg | 1.0 |" in summary

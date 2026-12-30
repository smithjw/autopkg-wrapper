import plistlib
import subprocess
import tempfile
from pathlib import Path as RealPath
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from autopkg_wrapper.models.recipe import Recipe
from autopkg_wrapper.utils.recipe_batching import (
    build_recipe_batches,
    describe_recipe_batches,
)


class TestAutopkgCommands:
    def test_verify_trust_info_uses_autopkg_bin_and_sets_verified_true(self):
        r = Recipe("Foo.download")
        args = SimpleNamespace(
            debug=False,
            autopkg_prefs=None,
            autopkg_bin="/custom/autopkg",
            dry_run=False,
        )

        with patch("autopkg_wrapper.models.recipe.subprocess.run") as run:
            run.return_value = SimpleNamespace(returncode=0, stderr="", stdout="")
            ok = r.verify_trust_info(args)

        assert ok is True
        called_cmd = run.call_args.args[0]
        assert called_cmd[0] == "/custom/autopkg"
        assert called_cmd[1] == "verify-trust-info"
        assert called_cmd[2] == "Foo.download"

    def test_verify_trust_info_failure_sets_message(self):
        r = Recipe("Foo.download")
        args = SimpleNamespace(
            debug=True,
            autopkg_prefs=None,
            autopkg_bin="/usr/local/bin/autopkg",
            dry_run=False,
        )

        with patch("autopkg_wrapper.models.recipe.subprocess.run") as run:
            run.return_value = SimpleNamespace(
                returncode=1, stderr="bad trust", stdout=""
            )
            ok = r.verify_trust_info(args)

        assert ok is False
        assert r.results["message"] == "bad trust"

    def test_update_trust_info_uses_autopkg_bin(self):
        r = Recipe("Foo.download")
        args = SimpleNamespace(
            autopkg_prefs=None, autopkg_bin="/custom/autopkg", dry_run=False
        )

        with patch("autopkg_wrapper.models.recipe.subprocess.check_call") as cc:
            r.update_trust_info(args)

        called_cmd = cc.call_args.args[0]
        assert called_cmd[0] == "/custom/autopkg"
        assert called_cmd[1] == "update-trust-info"
        assert called_cmd[2] == "Foo.download"

    def test_recipe_identifier_matches_filename(self):
        r = Recipe("Foo.upload.jamf")
        assert r.identifier == "Foo.upload.jamf"

    def test_run_uses_autopkg_bin_and_report_plist(self):
        r = Recipe("Foo.download")
        args = SimpleNamespace(
            debug=False,
            autopkg_prefs=None,
            autopkg_bin="/custom/autopkg",
            dry_run=False,
        )

        with tempfile.TemporaryDirectory() as td:

            def fake_path(arg):
                if arg == "/private/tmp/autopkg":
                    return RealPath(td)
                return RealPath(arg)

            with (
                patch("autopkg_wrapper.models.recipe.Path", side_effect=fake_path),
                patch("autopkg_wrapper.models.recipe.subprocess.run") as run,
                patch.object(
                    r,
                    "_parse_report",
                    return_value={"imported": [], "failed": []},
                ),
            ):
                run.return_value = SimpleNamespace(returncode=0, stderr="", stdout="")
                r.verified = True
                r.run(args)

        called_cmd = run.call_args.args[0]
        assert called_cmd[0] == "/custom/autopkg"
        assert called_cmd[1] == "run"
        assert "--report-plist" in called_cmd

    def _run(
        self,
        tmp_path,
        returncode=0,
        stderr="",
        debug=False,
        report=None,
        **recipe_options,
    ):
        r = Recipe("Foo.download", **recipe_options)
        r.verified = True
        args = SimpleNamespace(
            debug=debug,
            autopkg_prefs=RealPath("/prefs.plist"),
            autopkg_bin="autopkg",
            dry_run=False,
        )
        with (
            patch.object(r, "_report_path", return_value=tmp_path / "Foo.plist"),
            patch("autopkg_wrapper.models.recipe.subprocess.run") as run,
        ):
            run.return_value = SimpleNamespace(
                returncode=returncode, stderr=stderr, stdout=""
            )
            if report is not None:
                # AutoPkg writes the report while it runs
                run.side_effect = lambda cmd, **_: (
                    (tmp_path / "Foo.plist").write_bytes(plistlib.dumps(report)),
                    run.return_value,
                )[1]
            r.run(args)
        return r, run.call_args.args[0]

    def test_upload_to_jamf_is_noticed(self, tmp_path):
        for key, uploaded in (
            ("jamfpackageuploader_summary_result", True),
            ("jamfpolicyuploader_summary_result", True),
            ("jss_importer_summary_result", True),
            ("jamfpackagecleaner_summary_result", False),
            ("dry_run_summary_result", False),
            ("url_downloader_summary_result", False),
        ):
            results = {key: {"data_rows": [{"name": "Foo"}]}}
            report = {"failures": [], "summary_results": results}
            r, _ = self._run(tmp_path, report=report)
            assert r.uploaded is uploaded, key
            # Only trust updates count as "updated"; those lead to Git commits
            assert r.updated is False

    def test_run_with_nothing_new_uploads_nothing(self, tmp_path):
        r, _ = self._run(tmp_path, report={"failures": [], "summary_results": {}})
        assert r.error is False
        assert r.uploaded is False

    def test_failed_run_is_not_an_upload(self, tmp_path):
        results = {"jamfpackageuploader_summary_result": {"data_rows": []}}
        report = {"failures": [{"message": "x"}], "summary_results": results}
        r, _ = self._run(tmp_path, returncode=70, report=report)
        assert r.error is True
        assert r.uploaded is False

    def test_run_command_options_and_order(self, tmp_path):
        _, cmd = self._run(tmp_path, debug=True, post_processors=["x/One", "x/Two"])
        assert cmd == [
            "autopkg",
            "run",
            "Foo.download",
            "--report-plist",
            tmp_path / "Foo.plist",
            "-vvvv",
            "--prefs",
            "/prefs.plist",
            "--post",
            "x/One",
            "--post",
            "x/Two",
        ]

    def test_failed_run_keeps_autopkgs_own_message(self, tmp_path):
        r, _ = self._run(tmp_path, returncode=70, stderr="Download failed\n")
        assert r.error is True
        assert r.results["failed"] == [{"message": "Download failed"}]

    def test_failed_run_includes_the_traceback_from_the_report(self, tmp_path):
        failure = {"recipe": "Foo", "message": "x", "traceback": "Traceback: here\n"}
        report = {"failures": [failure], "summary_results": {}}
        r, _ = self._run(tmp_path, returncode=70, stderr="Failed.\n", report=report)
        assert r.results["failed"] == [
            {"message": "Failed.", "traceback": "Traceback: here"}
        ]

    def test_failure_message_is_never_blank(self, tmp_path):
        r, _ = self._run(tmp_path, returncode=70)
        assert r.results["failed"] == [{"message": "AutoPkg exited with code 70"}]

        # AutoPkg said it succeeded but left an empty report
        r, _ = self._run(tmp_path)
        assert r.error is True
        assert r.results["failed"] == [{"message": "Invalid file"}]

    def test_build_recipe_batches_without_processing_order(self):
        recipes = [Recipe("Foo.upload.jamf"), Recipe("Foo.auto_install.jamf")]
        batches = build_recipe_batches(
            recipe_list=recipes, recipe_processing_order=None
        )
        assert len(batches) == 1
        assert [r.name for r in batches[0]] == [r.name for r in recipes]

    def test_build_recipe_batches_groups_by_type(self):
        recipes = [
            Recipe("Foo.upload.jamf"),
            Recipe("Bar.upload.jamf"),
            Recipe("Foo.auto_install.jamf"),
            Recipe("Foo.self_service.jamf"),
        ]
        batches = build_recipe_batches(
            recipe_list=recipes, recipe_processing_order=["upload", "auto_install"]
        )
        assert len(batches) == 3
        assert [r.name for r in batches[0]] == [
            "Foo.upload.jamf",
            "Bar.upload.jamf",
        ]
        assert [r.name for r in batches[1]] == ["Foo.auto_install.jamf"]
        assert [r.name for r in batches[2]] == ["Foo.self_service.jamf"]

    def test_describe_recipe_batches_uses_identifiers(self):
        recipes = [
            Recipe("Foo.upload.jamf"),
            Recipe("Bar.auto_install.jamf"),
        ]
        batches = build_recipe_batches(
            recipe_list=recipes, recipe_processing_order=["upload", "auto_install"]
        )
        descriptions = describe_recipe_batches(batches)
        assert descriptions == [
            {
                "type": "upload.jamf",
                "count": 1,
                "recipes": ["Foo.upload.jamf"],
            },
            {
                "type": "auto_install.jamf",
                "count": 1,
                "recipes": ["Bar.auto_install.jamf"],
            },
        ]


class TestTidyAfterTrustUpdate:
    def _update(self, tmp_path, file_name, text="Process: []\nIdentifier: a\n"):
        recipe_file = tmp_path / file_name
        recipe_file.write_text(text)
        args = SimpleNamespace(
            autopkg_prefs=None,
            autopkg_bin="autopkg",
            dry_run=False,
            overrides_repo_path=tmp_path,
        )
        with patch("autopkg_wrapper.models.recipe.subprocess.check_call"):
            Recipe("Foo.download").update_trust_info(args)
        return recipe_file.read_text()

    def test_yaml_override_is_tidied(self, tmp_path):
        tidied = self._update(tmp_path, "Foo.download.recipe.yaml")
        assert tidied == "Identifier: a\n\nProcess: []\n"

    def test_plist_override_is_left_alone(self, tmp_path):
        text = "<plist><dict/></plist>"
        assert self._update(tmp_path, "Foo.download.recipe", text) == text

    def test_override_that_cannot_be_tidied_is_left_alone(self, tmp_path, caplog):
        text = "a: 1\na: 2\n"
        assert self._update(tmp_path, "Foo.download.recipe.yaml", text) == text
        assert "Failed to tidy recipe: Foo.download" in caplog.text

    def test_failed_update_is_raised(self):
        args = SimpleNamespace(autopkg_prefs=None, autopkg_bin="autopkg", dry_run=False)
        error = subprocess.CalledProcessError(1, "autopkg")
        with (
            patch(
                "autopkg_wrapper.models.recipe.subprocess.check_call", side_effect=error
            ),
            pytest.raises(subprocess.CalledProcessError),
        ):
            Recipe("Foo.download").update_trust_info(args)


def test_recipe_with_bad_trust_info_does_not_run():
    recipe = Recipe("Foo.download")
    recipe.verified = False
    recipe.results["message"] = "bad trust"
    with patch("autopkg_wrapper.models.recipe.subprocess.run") as run:
        recipe.run(SimpleNamespace(dry_run=False))
    run.assert_not_called()
    assert recipe.error is True
    assert recipe.results["failed"] == [{"message": "bad trust"}]

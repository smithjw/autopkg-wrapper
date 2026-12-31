"""What `recipe.identifier` has to do once it reads the Identifier in the recipe file.

Today it is the recipe's name, such as Firefox.upload.jamf. The first test describes
what is wanted instead, and is expected to fail until that is built. The others already
pass, and have to stay that way when it is.
"""

import logging
import plistlib
import subprocess
from pathlib import Path

import pytest

from autopkg_wrapper import autopkg_wrapper as wrapper

IDENTIFIER = "local.jamf.upload.Firefox"


@pytest.fixture
def run_log(monkeypatch, tmp_path, caplog):
    def run(*argv):
        monkeypatch.setattr(
            "sys.argv",
            ["autopkg_wrapper", "--recipes", "Firefox.upload.jamf", *argv]
            + ["--overrides-repo-path", str(tmp_path)],
        )
        monkeypatch.delenv("AW_RECIPE_PROCESSING_ORDER", raising=False)
        with caplog.at_level(logging.DEBUG):
            try:
                wrapper.main()
            except SystemExit as e:
                assert e.code == 0
        return caplog.text

    return run


@pytest.fixture(params=[".recipe.yaml", ".recipe", ".recipe.plist"])
def recipe_file(request, tmp_path):
    path = tmp_path / "Firefox" / f"Firefox.upload.jamf{request.param}"
    path.parent.mkdir()
    if request.param == ".recipe.yaml":
        path.write_text(f"Identifier: {IDENTIFIER}\n")
    else:
        path.write_bytes(plistlib.dumps({"Identifier": IDENTIFIER}))


@pytest.mark.xfail(strict=True, reason="Not built yet: identifier is still the name")
@pytest.mark.parametrize(
    ("option", "message"),
    [
        ("--update-trust-only", "Checking trust info for: "),
        ("--debug", "Processing Recipe: "),
    ],
)
def test_log_shows_the_identifier_from_the_file(run_log, recipe_file, option, message):
    assert f"{message}{IDENTIFIER}\n" in run_log("--dry-run", option)


def test_name_is_used_when_there_is_no_file(run_log):
    assert "Processing Recipe: Firefox.upload.jamf\n" in run_log("--dry-run")


def test_autopkg_and_the_report_still_get_the_name(run_log, recipe_file, monkeypatch):
    commands = []

    def autopkg(cmd, **_kwargs):
        commands.append([str(part) for part in cmd])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("autopkg_wrapper.models.recipe.subprocess.run", autopkg)
    monkeypatch.setattr(Path, "mkdir", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(Path, "touch", lambda *_args, **_kwargs: None)
    run_log("--disable-git-commands")

    verify, run = commands
    assert verify[1:] == ["verify-trust-info", "Firefox.upload.jamf"]
    assert run[1:4] == ["run", "Firefox.upload.jamf", "--report-plist"]
    # report_processor.py reads the recipe's name back out of this file name
    assert run[4].startswith("/private/tmp/autopkg/Firefox.upload.jamf-")

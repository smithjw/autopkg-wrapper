"""Tests for environment variable handling with blank strings."""

import os
from unittest.mock import patch

import pytest

from autopkg_wrapper.utils.args import getenv_with_default, setup_args


class TestGetenvWithDefault:
    """Test getenv_with_default helper function."""

    def test_returns_value_when_set(self):
        """Test that actual values are returned."""
        with patch.dict(os.environ, {"TEST_VAR": "actual_value"}):
            result = getenv_with_default("TEST_VAR", "default")
            assert result == "actual_value"

    def test_returns_default_when_unset(self):
        """Test that default is returned when variable is unset."""
        with patch.dict(os.environ, {}, clear=True):
            result = getenv_with_default("TEST_VAR", "default")
            assert result == "default"

    def test_returns_default_when_blank(self):
        """Test that default is returned when variable is blank string."""
        with patch.dict(os.environ, {"TEST_VAR": ""}):
            result = getenv_with_default("TEST_VAR", "default")
            assert result == "default"

    def test_handles_none_default(self):
        """Test that None can be used as default."""
        with patch.dict(os.environ, {"TEST_VAR": ""}):
            result = getenv_with_default("TEST_VAR", None)
            assert result is None


class TestArgsWithBlankEnvVars:
    """Test that argument parsing handles blank env vars correctly."""

    def test_blank_autopkg_bin_uses_default(self):
        """Test that blank AW_AUTOPKG_BIN uses default."""
        with (
            patch.dict(os.environ, {"AW_AUTOPKG_BIN": ""}, clear=False),
            patch("sys.argv", ["autopkg_wrapper", "--recipes", "test.recipe"]),
        ):
            args = setup_args()
            assert args.autopkg_bin == "/usr/local/bin/autopkg"

    def test_blank_concurrency_uses_default(self):
        """Test that blank AW_CONCURRENCY uses default."""
        with (
            patch.dict(os.environ, {"AW_CONCURRENCY": ""}, clear=False),
            patch("sys.argv", ["autopkg_wrapper", "--recipes", "test.recipe"]),
        ):
            args = setup_args()
            assert args.concurrency == 10

    def test_blank_reports_extract_dir_uses_default(self):
        """Test that blank AW_REPORTS_EXTRACT_DIR uses default."""
        with (
            patch.dict(os.environ, {"AW_REPORTS_EXTRACT_DIR": ""}, clear=False),
            patch("sys.argv", ["autopkg_wrapper", "--recipes", "test.recipe"]),
        ):
            args = setup_args()
            assert args.reports_extract_dir == "autopkg_reports_summary/reports"

    def test_blank_reports_out_dir_uses_default(self):
        """Test that blank AW_REPORTS_OUT_DIR uses default."""
        with (
            patch.dict(os.environ, {"AW_REPORTS_OUT_DIR": ""}, clear=False),
            patch("sys.argv", ["autopkg_wrapper", "--recipes", "test.recipe"]),
        ):
            args = setup_args()
            assert args.reports_out_dir == "autopkg_reports_summary/summary"

    def test_set_autopkg_bin_overrides_default(self):
        """Test that non-blank AW_AUTOPKG_BIN overrides default."""
        with (
            patch.dict(
                os.environ, {"AW_AUTOPKG_BIN": "/custom/path/autopkg"}, clear=False
            ),
            patch("sys.argv", ["autopkg_wrapper", "--recipes", "test.recipe"]),
        ):
            args = setup_args()
            assert args.autopkg_bin == "/custom/path/autopkg"

    def test_set_concurrency_overrides_default(self):
        """Test that non-blank AW_CONCURRENCY overrides default."""
        with (
            patch.dict(os.environ, {"AW_CONCURRENCY": "5"}, clear=False),
            patch("sys.argv", ["autopkg_wrapper", "--recipes", "test.recipe"]),
        ):
            args = setup_args()
            assert args.concurrency == 5

    def test_blank_paths_and_branch_use_defaults(self):
        """Blank path variables must not turn into the current directory."""
        blank = {
            "AW_RECIPE_FILE": "",
            "AW_OVERRIDES_REPO_PATH": "",
            "AW_AUTOPKG_PREFS_FILE": "",
            "AW_TRUST_BRANCH": "",
        }
        with (
            patch.dict(os.environ, blank, clear=True),
            patch("sys.argv", ["autopkg_wrapper", "--recipes", "test.recipe"]),
        ):
            args = setup_args()
        assert args.recipe_file is None
        assert args.overrides_repo_path is None
        assert args.autopkg_prefs is None
        assert args.branch_name.startswith("fix/update_trust_information/")


class TestCreatePrEnvVar:
    """AW_CREATE_PR follows the same yes/no values as AW_DEBUG."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("false", False),
            ("0", False),
            ("No", False),
            ("", False),
            ("true", True),
            ("1", True),
            # Any other value has always switched it on
            ("on", True),
        ],
    )
    def test_value(self, value, expected):
        with (
            patch.dict(os.environ, {"AW_CREATE_PR": value}, clear=True),
            patch("sys.argv", ["autopkg_wrapper"]),
        ):
            assert setup_args().create_pr is expected


class TestRecipeSourcePrecedence:
    """A recipe option on the command line wins over the environment."""

    def _setup(self, tmp_path, argv, env):
        flag_file = tmp_path / "flag.txt"
        env_file = tmp_path / "env.txt"
        flag_file.write_text("FromFlagFile.download\n")
        env_file.write_text("FromEnvFile.download\n")
        paths = {"FLAG_FILE": str(flag_file), "ENV_FILE": str(env_file)}
        env = {k: paths.get(v, v) for k, v in env.items()}
        argv = [paths.get(a, a) for a in argv]
        with (
            patch.dict(os.environ, env, clear=True),
            patch("sys.argv", ["autopkg_wrapper", *argv]),
        ):
            return setup_args()

    def test_recipe_file_flag_beats_recipes_env(self, tmp_path):
        args = self._setup(
            tmp_path,
            ["--recipe-file", "FLAG_FILE"],
            {"AW_RECIPES": "FromEnv.download", "AW_RECIPE_FILE": "ENV_FILE"},
        )
        assert args.recipes is None
        assert args.recipe_file.name == "flag.txt"

    def test_recipes_flag_beats_env(self, tmp_path):
        args = self._setup(
            tmp_path, ["--recipes", "Flag.download"], {"AW_RECIPES": "Env.download"}
        )
        assert args.recipes == ["Flag.download"]

    def test_env_vars_still_apply_without_flags(self, tmp_path):
        args = self._setup(
            tmp_path, [], {"AW_RECIPES": "Env.download", "AW_RECIPE_FILE": "ENV_FILE"}
        )
        assert args.recipes == "Env.download"
        assert args.recipe_file.name == "env.txt"

    def test_missing_env_recipe_file_is_a_usage_error(self, tmp_path, capsys):
        with pytest.raises(SystemExit) as exc:
            self._setup(tmp_path, [], {"AW_RECIPE_FILE": "/does/not/exist.txt"})
        assert exc.value.code == 2
        assert "argument --recipe-file" in capsys.readouterr().err

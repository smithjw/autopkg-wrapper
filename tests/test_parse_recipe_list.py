from pathlib import Path
from types import SimpleNamespace

import pytest

from autopkg_wrapper.autopkg_wrapper import parse_post_processors, parse_recipe_list


class TestParsePostProcessors:
    def test_parse_post_processors_none_and_empty(self):
        assert parse_post_processors(None) is None
        assert parse_post_processors([]) is None

    def test_parse_post_processors_list(self):
        assert parse_post_processors(["A", "B"]) == ["A", "B"]

    def test_parse_post_processors_comma_string(self):
        assert parse_post_processors("A,B") == ["A", "B"]

    def test_parse_post_processors_space_string(self):
        assert parse_post_processors("A B") == ["A", "B"]


class TestParseRecipeList:
    def _fixture_path(self, name: str) -> Path:
        return Path(__file__).resolve().parent / name

    def test_recipe_file_json(self):
        args = SimpleNamespace(recipe_processing_order=None)
        recipe_map = parse_recipe_list(
            recipes=None,
            recipe_file=self._fixture_path("recipe_list.json"),
            post_processors=None,
            args=args,
        )
        assert [r.name for r in recipe_map] == [
            "Google_Chrome.download",
            "Microsoft_Edge.download",
            "Mozilla_Firefox.download",
        ]

    def test_recipe_file_txt(self):
        args = SimpleNamespace(recipe_processing_order=None)
        recipe_map = parse_recipe_list(
            recipes=None,
            recipe_file=self._fixture_path("recipe_list.txt"),
            post_processors=None,
            args=args,
        )
        assert [r.name for r in recipe_map] == [
            "Google_Chrome.download",
            "Microsoft_Edge.download",
            "Mozilla_Firefox.download",
        ]

    def test_recipe_file_yaml(self):
        args = SimpleNamespace(recipe_processing_order=None)
        recipe_map = parse_recipe_list(
            recipes=None,
            recipe_file=self._fixture_path("recipe_list.yaml"),
            post_processors=None,
            args=args,
        )
        assert [r.name for r in recipe_map] == [
            "Google_Chrome.download",
            "Microsoft_Edge.download",
            "Mozilla_Firefox.download",
        ]

    def test_recipes_string_comma(self):
        args = SimpleNamespace(recipe_processing_order=None)
        recipe_map = parse_recipe_list(
            recipes="A.download,B.download",
            recipe_file=None,
            post_processors=None,
            args=args,
        )
        assert [r.name for r in recipe_map] == ["A.download", "B.download"]

    def test_recipes_string_space(self):
        args = SimpleNamespace(recipe_processing_order=None)
        recipe_map = parse_recipe_list(
            recipes="A.download B.download",
            recipe_file=None,
            post_processors=None,
            args=args,
        )
        assert [r.name for r in recipe_map] == ["A.download", "B.download"]

    def test_recipes_reorders_when_order_present(self):
        args = SimpleNamespace(recipe_processing_order=["upload", "auto_install"])
        recipe_map = parse_recipe_list(
            recipes=["Foo.auto_install.jamf", "Foo.upload.jamf"],
            recipe_file=None,
            post_processors=None,
            args=args,
        )
        assert [r.name for r in recipe_map] == [
            "Foo.upload.jamf",
            "Foo.auto_install.jamf",
        ]

    def test_recipes_reorders_and_logs_processing_count(self, caplog):
        args = SimpleNamespace(recipe_processing_order=["upload", "auto_install"])
        with caplog.at_level("INFO"):
            recipe_map = parse_recipe_list(
                recipes=["Foo.auto_install.jamf", "Foo.upload.jamf"],
                recipe_file=None,
                post_processors=None,
                args=args,
            )
        assert [r.name for r in recipe_map] == [
            "Foo.upload.jamf",
            "Foo.auto_install.jamf",
        ]
        assert "Processing 2 recipes." in caplog.text

    def test_missing_recipes_raises_system_exit(self):
        args = SimpleNamespace(recipe_processing_order=None)
        with pytest.raises(SystemExit):
            parse_recipe_list(
                recipes=None, recipe_file=None, post_processors=None, args=args
            )

    def _names(self, recipes=None, recipe_file=None, order=None):
        recipe_map = parse_recipe_list(
            recipes=recipes,
            recipe_file=recipe_file,
            post_processors=None,
            args=SimpleNamespace(recipe_processing_order=order),
        )
        return [r.name for r in recipe_map]

    def test_recipe_file_skips_blank_lines_and_spaces(self, tmp_path):
        recipe_file = tmp_path / "list.txt"
        recipe_file.write_text("A.download \n\n  \nB.download\n")
        assert self._names(recipe_file=recipe_file) == ["A.download", "B.download"]

    def test_recipes_string_line_breaks(self):
        assert self._names("A.download\nB.download\n") == ["A.download", "B.download"]
        assert self._names("A.download,\nB.download") == ["A.download", "B.download"]

    def test_recipes_string_comma_keeps_spaces_in_names(self):
        assert self._names("My App.download, B.download") == [
            "My App.download",
            "B.download",
        ]

    def test_recipes_string_with_several_patterns(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        for name in ("A.download", "B.download"):
            (tmp_path / f"{name}.recipe.yaml").touch()
        for separator in (",", " "):
            recipes = separator.join(["A*.recipe.yaml", "C.download", "B*.recipe.yaml"])
            assert self._names(recipes) == ["C.download", "A.download", "B.download"]

    def test_recipes_string_pattern_with_space_in_path(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "my overrides").mkdir()
        (tmp_path / "my overrides" / "A.download.recipe").touch()
        assert self._names("my overrides/*.recipe") == ["A.download"]
        # No match: still one pattern, never a recipe called "my"
        assert self._names("my overrides/*.recipe.yaml") == []

    def test_ordering_ignores_dots_in_folder_names(self):
        assert self._names(
            [
                "jamf.upload/A.auto_install.jamf.recipe",
                "jamf.upload/A.upload.jamf.recipe",
            ],
            order=["upload", "auto_install"],
        ) == ["A.upload.jamf", "A.auto_install.jamf"]

    def test_unsupported_recipe_file_says_why(self, tmp_path, caplog):
        recipe_file = tmp_path / "list.csv"
        recipe_file.write_text("A.download\n")
        with pytest.raises(SystemExit) as exc:
            self._names(recipe_file=recipe_file)
        assert exc.value.code == 1
        assert ".json, .yaml, .yml or .txt" in caplog.text

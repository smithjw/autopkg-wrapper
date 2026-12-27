"""Tests for tidying YAML recipes after a trust update.

Tidying rewrites the user's own override file, so the rule every test here checks is
that the tidied file still loads to exactly the same data.
"""

import pytest
from ruamel.yaml import YAML

from autopkg_wrapper.utils.autopkg_recipe_tidy import tidy_yaml_recipe


def _load(text: str):
    return YAML(typ="safe").load(text)


def _tidy(tmp_path, text: str) -> str:
    recipe = tmp_path / "Foo.download.recipe.yaml"
    recipe.write_text(text, encoding="utf-8")
    assert tidy_yaml_recipe(recipe) is True
    return recipe.read_text(encoding="utf-8")


class TestTidyKeepsData:
    @pytest.mark.parametrize(
        "body",
        [
            # Top-level key the tidy step doesn't know about
            "Identifier: a\nSupportedPlatform: mac\nInput:\n  NAME: Foo\n",
            # Section names inside other keys and values
            "Identifier: a\nInput:\n  NAME: Foo\n  USER_Input: y\n",
            'Identifier: a\nDescription: "The Process: step"\nInput:\n  NAME: Foo\n',
            # A backslash and an n that are not a line break
            "Identifier: a\nInput:\n  NAME: Foo\n  RE: 'v(.*)\\n'\n  RE2: a\\nb\n",
            'Identifier: a\nInput:\n  NAME: Foo\n  PATH: "C:\\\\new"\n',
            # Scripts: closing quote, tab, no trailing newline, leading space
            'Identifier: a\nInput:\n  NAME: Foo\n  S: "echo \\"a\\"\\necho \\"b\\""\n',
            'Identifier: a\nInput:\n  NAME: Foo\n  S: "if a\\n\\tb\\nfi\\n"\n',
            'Identifier: a\nInput:\n  NAME: Foo\n  S: "one\\ntwo"\n',
            'Identifier: a\nInput:\n  NAME: Foo\n  S: "  one\\ntwo\\n\\n"\n',
            'Identifier: a\nInput:\n  NAME: Foo\n  S: "bell\\a\\ntwo"\n',
            'Identifier: a\nInput:\n  NAME: Foo\n  L:\n  - "one\\ntwo"\n',
            # Empty sections
            "Identifier: a\nInput:\nProcess:\n",
            "Identifier: a\nDescription: Café\nInput:\n  NAME: Foo\n  X: null\n",
        ],
    )
    def test_same_data_after_tidy(self, tmp_path, body):
        assert _load(_tidy(tmp_path, body)) == _load(body)

    def test_file_is_left_alone_when_the_result_would_differ(
        self, tmp_path, monkeypatch
    ):
        recipe = tmp_path / "Foo.download.recipe.yaml"
        recipe.write_text("Identifier: a\n", encoding="utf-8")
        monkeypatch.setattr(
            "autopkg_wrapper.utils.autopkg_recipe_tidy.format_autopkg_recipes",
            lambda output: "Identifier: b\n",
        )

        assert tidy_yaml_recipe(recipe) is False
        assert recipe.read_text(encoding="utf-8") == "Identifier: a\n"


class TestTidyLayout:
    def test_orders_and_spaces_sections(self, tmp_path):
        tidied = _tidy(
            tmp_path,
            "ParentRecipeTrustInfo:\n"
            "    parent_recipes: {}\n"
            "Process:\n"
            "-   Arguments:\n"
            "        x: null\n"
            "    Processor: One\n"
            "-   Processor: Two\n"
            "Input:\n"
            "    B: '1'\n"
            "    NAME: Foo\n"
            "ParentRecipe: p\n"
            "Identifier: a\n",
        )
        assert tidied == (
            "Identifier: a\n"
            "ParentRecipe: p\n"
            "\n"
            "Input:\n"
            "  NAME: Foo\n"
            "  B: '1'\n"
            "\n"
            "Process:\n"
            "- Processor: One\n"
            "  Arguments:\n"
            "    x: null\n"
            "\n"
            "- Processor: Two\n"
            "\n"
            "ParentRecipeTrustInfo:\n"
            "  parent_recipes: {}\n"
        )

    def test_multi_line_string_becomes_a_block(self, tmp_path):
        tidied = _tidy(
            tmp_path,
            'Identifier: a\nInput:\n  NAME: Foo\n  S: "#!/bin/sh\\necho \\"hi\\"\\n"\n',
        )
        assert '  S: |\n    #!/bin/sh\n    echo "hi"\n' in tidied

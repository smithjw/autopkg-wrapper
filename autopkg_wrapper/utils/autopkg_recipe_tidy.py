#!/usr/bin/env python3
"""AutoPkg recipe YAML tidying utilities.

This module provides functionality to reformat AutoPkg recipe YAML files
for improved readability and consistency. It reorders keys, formats processors,
and adds appropriate spacing.
"""

import logging
import re
from pathlib import Path

try:
    from ruamel.yaml import YAML
    from ruamel.yaml.constructor import DuplicateKeyError
    from ruamel.yaml.error import YAMLError
    from ruamel.yaml.scalarstring import DoubleQuotedScalarString, LiteralScalarString
except ImportError as err:
    raise ImportError(
        "ruamel.yaml is required for recipe tidying. "
        "Install with: pip install ruamel.yaml"
    ) from err


def optimise_autopkg_recipes(recipe: dict) -> dict:
    """Optimize AutoPkg recipe structure for human readability.

    This function performs three optimizations:
    1. Adjusts Processor dictionaries so Comment and Arguments keys are
       moved to the end, ensuring the Processor key is first.
    2. Ensures the NAME key is the first item in the Input dictionary.
    3. Orders the items so that Input and Process dictionaries are at the end.

    Args:
        recipe: The recipe dictionary to optimize

    Returns:
        A dict with optimized key ordering
    """
    # Convert to regular dict to avoid OrderedDict issues
    recipe = dict(recipe)

    if isinstance(recipe.get("Process"), list):
        process = recipe["Process"]
        new_process = []
        for processor in process:
            processor = dict(processor)
            # Reorder processor keys: Processor first, then others, Comment and Arguments last
            keys = list(processor.keys())
            ordered_keys = []

            # Processor key first
            if "Processor" in keys:
                ordered_keys.append("Processor")

            # Other keys (excluding Processor, Comment, Arguments)
            for key in keys:
                if key not in ["Processor", "Comment", "Arguments"]:
                    ordered_keys.append(key)

            # Comment and Arguments last
            if "Comment" in keys:
                ordered_keys.append("Comment")
            if "Arguments" in keys:
                ordered_keys.append("Arguments")

            new_processor = {k: processor[k] for k in ordered_keys}
            new_process.append(new_processor)
        recipe["Process"] = new_process

    if isinstance(recipe.get("Input"), dict):
        input_dict = dict(recipe["Input"])
        # Reorder Input keys: NAME and SOFTWARE_TITLE first, then others
        keys = list(input_dict.keys())
        ordered_keys = []

        if "NAME" in keys:
            ordered_keys.append("NAME")
        if "SOFTWARE_TITLE" in keys:
            ordered_keys.append("SOFTWARE_TITLE")

        for key in keys:
            if key not in ["NAME", "SOFTWARE_TITLE"]:
                ordered_keys.append(key)

        recipe["Input"] = {k: input_dict[k] for k in ordered_keys}

    first_keys = [
        "Comment",
        "Description",
        "Identifier",
        "ParentRecipe",
        "MinimumVersion",
    ]
    last_keys = ["Input", "Process", "ParentRecipeTrustInfo"]
    # Keep any key we don't know about, so tidying never removes data
    other_keys = [k for k in recipe if k not in first_keys + last_keys]
    desired_list = [k for k in first_keys + other_keys + last_keys if k in recipe]
    reordered_recipe = {k: recipe[k] for k in desired_list}
    return reordered_recipe


def use_literal_blocks(value):
    """Show double-quoted strings that span several lines as literal blocks.

    A script stored as "line one\\nline two" is much easier to read as a block.
    Working on the loaded value rather than on the YAML text means the string itself
    never changes: quotes, tabs, backslashes and the trailing newline all survive.

    Args:
        value: Any value loaded from a recipe

    Returns:
        The same value, with suitable strings marked to be written as blocks
    """
    if isinstance(value, dict):
        for key, item in value.items():
            value[key] = use_literal_blocks(item)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            value[index] = use_literal_blocks(item)
    elif (
        isinstance(value, DoubleQuotedScalarString)
        and "\n" in value
        # Control characters can only be written inside a quoted string
        and all(char in "\n\t" or char.isprintable() for char in value)
    ):
        return LiteralScalarString(value)
    return value


def format_autopkg_recipes(output: str) -> str:
    """Add lines between Input and Process, and between multiple processes.

    This aids readability of YAML recipes by adding blank lines in strategic places.
    Only top-level lines are matched, so the same words inside a value are left alone.

    Args:
        output: The YAML string to format

    Returns:
        Formatted YAML string with improved spacing
    """
    # Add line before specific processors
    output = re.sub(
        r"^(?=(?:Input|Process|- Processor|ParentRecipeTrustInfo):)",
        "\n",
        output,
        flags=re.MULTILINE,
    )

    # Remove line before first process
    output = output.replace("\nProcess:\n\n-", "\nProcess:\n-")

    return output.rstrip("\n") + "\n"


def convert_to_yaml(recipe_dict: dict) -> str:
    """Convert recipe dictionary to YAML string.

    Args:
        recipe_dict: The recipe dictionary to convert

    Returns:
        YAML string representation
    """
    from io import StringIO

    yaml = YAML()
    yaml.default_flow_style = False
    yaml.width = 4096  # Large width to prevent wrapping
    yaml.preserve_quotes = True
    yaml.map_indent = 2
    yaml.sequence_indent = 2
    yaml.sequence_dash_offset = 0

    # Explicitly represent None as 'null' instead of empty
    yaml.representer.add_representer(
        type(None),
        lambda dumper, value: dumper.represent_scalar("tag:yaml.org,2002:null", "null"),
    )

    stream = StringIO()
    yaml.dump(recipe_dict, stream)
    return stream.getvalue()


def has_same_data(first: str, second: str) -> bool:
    """Whether two YAML documents hold the same data, whatever their key order."""
    try:
        return YAML(typ="safe").load(first) == YAML(typ="safe").load(second)
    except YAMLError:
        return False


def tidy_yaml_recipe(in_path: Path | str, out_path: Path | str | None = None) -> bool:
    """Tidy up AutoPkg YAML recipe file.

    Args:
        in_path: Path to input YAML file
        out_path: Path to output file (if None, overwrites input file)

    Returns:
        True if successful, False otherwise
    """
    in_path = Path(in_path)
    out_path = in_path if out_path is None else Path(out_path)

    if not str(in_path).endswith(".yaml"):
        logging.debug(f"Not processing {in_path} (not a .yaml file)")
        return False

    try:
        original = in_path.read_text(encoding="utf-8")
        yaml = YAML()
        yaml.preserve_quotes = True
        input_data = yaml.load(original)
    except FileNotFoundError:
        logging.error(f"ERROR: {in_path} not found")
        return False
    except DuplicateKeyError:
        logging.error(f"ERROR: Duplicate key found in {in_path}")
        return False
    except Exception as e:
        logging.error(f"ERROR: Failed to load {in_path}: {e}")
        return False

    # Handle conversion of AutoPkg recipes
    if str(in_path).endswith(".recipe.yaml"):
        tidied_data = use_literal_blocks(optimise_autopkg_recipes(input_data))
        output = format_autopkg_recipes(convert_to_yaml(tidied_data))
    else:
        output = convert_to_yaml(input_data)

    # Tidying is cosmetic, so never replace a recipe with one that means something else
    if not has_same_data(original, output):
        logging.error(f"ERROR: Tidying would change the contents of {in_path}")
        return False

    try:
        with open(out_path, "w", encoding="utf-8") as out_file:
            out_file.write(output)
        logging.debug(f"Tidied recipe: {out_path}")
        return True
    except OSError:
        logging.error(f"ERROR: could not write to {out_path}")
        return False

import json
import plistlib
from pathlib import Path

# AutoPkg's own defaults
DEFAULT_PREFS_PATH = "~/Library/Preferences/com.github.autopkg.plist"
DEFAULT_OVERRIDE_DIR = "~/Library/AutoPkg/RecipeOverrides"


def load_autopkg_prefs(prefs_path: Path | str | None = None) -> dict:
    """Load AutoPkg's preferences.

    Args:
        prefs_path: Preferences file, or None for the current user's own preferences

    Returns:
        The preferences, or an empty dict if no file was given and the user has none

    Raises:
        ValueError: If the file is neither a plist nor JSON
    """
    if prefs_path is None:
        path = Path(DEFAULT_PREFS_PATH).expanduser()
        if not path.is_file():
            return {}
    else:
        path = Path(prefs_path).resolve()

    # Same order as AutoPkg, which doesn't look at the file extension either
    data = path.read_bytes()
    for parse in (plistlib.loads, json.loads):
        try:
            prefs = parse(data)
        except Exception:  # each parser has its own set of errors
            continue
        if isinstance(prefs, dict):
            return prefs
    raise ValueError(f"AutoPkg preferences are not a valid plist or JSON file: {path}")


def get_override_dirs(prefs: dict) -> list[Path]:
    """Get the override folders from preferences, or AutoPkg's default folder.

    Like AutoPkg, this accepts one path or a list of paths, with ~ for the home folder.
    """
    dirs = prefs.get("RECIPE_OVERRIDE_DIRS") or DEFAULT_OVERRIDE_DIR
    if isinstance(dirs, str):
        dirs = [dirs]
    return [Path(d).expanduser().resolve() for d in dirs]

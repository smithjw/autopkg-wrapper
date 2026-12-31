"""The project's conventions, as tests. Each failure says what to do instead.

These cover what .ruff.toml can't: rules that old code still breaks, and rules about
this project that no linter knows. Lists of old cases may only get shorter.
"""

import ast
import io
import json
import re
import subprocess
import sys
import tokenize
from collections import Counter
from pathlib import Path

import pytest
from ruff import find_ruff_bin

from autopkg_wrapper.utils.args import setup_args

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "autopkg_wrapper"
README = (ROOT / "README.md").read_text(encoding="utf-8")
SOURCES = {
    path.relative_to(PACKAGE).as_posix(): path.read_text(encoding="utf-8")
    for path in sorted(PACKAGE.rglob("*.py"))
}


def _functions(tree):
    """Every node in the tree, with the name of the function it is in."""

    def walk(node, name):
        for child in ast.iter_child_nodes(node):
            inner = (
                child.name
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                else name
            )
            yield child, name
            yield from walk(child, inner)

    yield from walk(tree, "<module>")


def test_the_package_was_found():
    assert "autopkg_wrapper.py" in SOURCES


# --- Ruff rules that older code still breaks ------------------------------------------

RATCHETED_RULES = {
    "ANN": "Add type hints to the function.",
    "PLC0415": "Import at the top of the file, unless the package is optional.",
    "PTH": "Use pathlib.Path instead of os.path and os functions.",
}
# PTH123 and PTH207: open() and glob.glob() are fine with a Path
RATCHET_IGNORE = "PTH123,PTH207"

OLD_CASES = {
    ("autopkg_wrapper.py", "ANN"): 31,
    ("autopkg_wrapper.py", "PLC0415"): 1,
    ("models/recipe.py", "ANN"): 18,
    ("models/recipe.py", "PLC0415"): 1,
    ("notifier/slack.py", "ANN"): 5,
    ("utils/args.py", "ANN"): 10,
    ("utils/autopkg_recipe_tidy.py", "ANN"): 2,
    ("utils/autopkg_recipe_tidy.py", "PLC0415"): 1,
    ("utils/git_functions.py", "ANN"): 35,
    ("utils/logging.py", "ANN"): 2,
    ("utils/recipe_batching.py", "ANN"): 1,
    ("utils/recipe_ordering.py", "ANN"): 5,
    ("utils/report_processor.py", "ANN"): 5,
    ("utils/report_processor.py", "PLC0415"): 1,
    ("utils/report_processor.py", "PTH"): 14,
}


def _ruff_findings(root):
    result = subprocess.run(
        [
            find_ruff_bin(),
            "check",
            "--isolated",
            "--no-cache",
            "--target-version=py314",
            f"--select={','.join(RATCHETED_RULES)}",
            f"--ignore={RATCHET_IGNORE}",
            "--output-format=json",
            str(root),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode in (0, 1), result.stderr
    findings = {}
    for item in json.loads(result.stdout):
        file = Path(item["filename"]).relative_to(root.resolve()).as_posix()
        rule = next(r for r in RATCHETED_RULES if item["code"].startswith(r))
        findings.setdefault((file, rule), []).append(
            f"  {file}:{item['location']['row']} {item['code']} {item['message']}"
        )
    return findings


def _ratchet_problems(findings, allowed):
    problems = []
    for key in sorted(findings.keys() | allowed.keys()):
        found, limit = findings.get(key, []), allowed.get(key, 0)
        if len(found) > limit:
            problems.append(
                f"{key[0]} has {len(found)} {key[1]} problems, {len(found) - limit} "
                f"more than before. {RATCHETED_RULES[key[1]]} Don't raise the number "
                "in OLD_CASES. One of these is new:\n" + "\n".join(found)
            )
        elif len(found) < limit:
            problems.append(
                f"{key[0]} is down to {len(found)} {key[1]} problems. Set its number "
                f"in OLD_CASES to {len(found)}, so they can't come back."
            )
    return problems


def test_no_new_ruff_problems():
    problems = _ratchet_problems(_ruff_findings(PACKAGE), OLD_CASES)
    assert not problems, "\n\n".join(problems)


def test_ratchet_notices_changes(tmp_path):
    (tmp_path / "new.py").write_text("def f(a):\n    import os\n")
    findings = _ruff_findings(tmp_path)
    assert set(findings) == {("new.py", "ANN"), ("new.py", "PLC0415")}
    assert len(_ratchet_problems(findings, {})) == 2
    assert "down to 0" in _ratchet_problems({}, {("new.py", "ANN"): 1})[0]


# --- Broad exceptions -----------------------------------------------------------------

# Handlers that hide an error without a word: file and function, with how many
OLD_SILENT_HANDLERS = Counter(
    {
        ("utils/report_processor.py", "_extract_classic_policy_items"): 1,
        ("utils/report_processor.py", "build_policy_map"): 1,
        ("utils/report_processor.py", "parse_json_file"): 1,
        ("utils/report_processor.py", "parse_plist_file"): 1,
        ("utils/report_processor.py", "parse_text_file"): 1,
        ("utils/report_processor.py", "process_reports"): 2,
    }
)


def _silent_handlers(file, source):
    comment_lines = {
        token.start[0]
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
        and not re.match(r"#\s*(noqa|type:|pylint:)", token.string)
    }
    for node, function in _functions(ast.parse(source)):
        if not isinstance(node, ast.ExceptHandler):
            continue
        caught = {n.id for n in ast.walk(node.type) if isinstance(n, ast.Name)}
        if not caught & {"Exception", "BaseException"}:
            continue
        explained = comment_lines & set(range(node.lineno, node.end_lineno + 1))
        handled = any(
            isinstance(n, ast.Raise)
            or (isinstance(n, ast.Name) and n.id in ("logging", "logger"))
            for statement in node.body
            for n in ast.walk(statement)
        )
        if not explained and not handled:
            yield file, function


def test_broad_exceptions_are_explained():
    found = Counter(
        handler
        for file, source in SOURCES.items()
        for handler in _silent_handlers(file, source)
    )
    new = found - OLD_SILENT_HANDLERS
    assert not new, (
        f"{dict(new)}: `except Exception` hides the error. Catch the specific error, "
        "log it, or say in a comment why any error is fine here. A failure nobody can "
        "see looks like a run that had nothing to do."
    )
    gone = OLD_SILENT_HANDLERS - found
    assert not gone, f"Fixed, so take them out of OLD_SILENT_HANDLERS: {dict(gone)}"


@pytest.mark.parametrize(
    ("handler", "silent"),
    [
        ("except Exception:\n        pass", True),
        ("except (ValueError, Exception) as e:  # noqa: BLE001\n        x = e", True),
        ("except Exception:  # any parser error means no prefs\n        pass", False),
        ("except Exception as e:\n        logging.debug(e)", False),
        ("except Exception:\n        raise", False),
        ("except ValueError:\n        pass", False),
    ],
)
def test_silent_handler_check(handler, silent):
    source = f"def f():\n    try:\n        g()\n    {handler}\n"
    assert bool(list(_silent_handlers("x.py", source))) is silent


# --- Subprocesses ---------------------------------------------------------------------

# update-trust-info prints straight to the run's log
UNCAPTURED_CALLS = {("models/recipe.py", "update_trust_info", "check_call")}


def _uncaptured_calls(file, source):
    names = {
        "Popen",
        "call",
        "check_call",
        "check_output",
        "getoutput",
        "getstatusoutput",
        "run",
    }
    for node, function in _functions(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            for alias in node.names:
                if alias.name in names:
                    yield file, function, f"from subprocess import {alias.name}"
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "subprocess"
            and node.func.attr in names
        ):
            continue
        given = {k.arg: ast.unparse(k.value) for k in node.keywords}
        captured = given.get("capture_output") == "True" or (
            {"stdout", "stderr"} <= given.keys()
        )
        if node.func.attr in ("check_call", "call") or not captured:
            yield file, function, node.func.attr


def test_subprocess_output_is_captured():
    found = {
        call
        for file, source in SOURCES.items()
        for call in _uncaptured_calls(file, source)
    }
    assert found == UNCAPTURED_CALLS, (
        "Capture the output, with subprocess.run(..., capture_output=True, text=True) "
        "or with stdout= and stderr= for Popen, and log what matters. Recipes run at "
        "the same time, so output that isn't captured gets mixed up in the run's log."
    )


@pytest.mark.parametrize(
    ("line", "count"),
    [
        ("subprocess.run(cmd)", 1),
        ("subprocess.run(cmd, capture_output=False)", 1),
        ("subprocess.Popen(cmd)", 1),
        ("subprocess.Popen(cmd, stdout=PIPE)", 1),
        ("subprocess.Popen(cmd, stdout=PIPE, stderr=PIPE)", 0),
        ("subprocess.check_output(cmd)", 1),
        ("from subprocess import run", 1),
        ("subprocess.run(cmd, capture_output=True, text=True)", 0),
    ],
)
def test_uncaptured_call_check(line, count):
    assert len(list(_uncaptured_calls("x.py", line))) == count


# --- Packages from PyPI ---------------------------------------------------------------

# Dependabot's updates merge by themselves when the tests pass, so each package needs a
# test that would fail if an update broke it. That test can't use a stand-in.
REAL_PACKAGE_TESTS = {
    "github": "test_real_packages.py::TestGitHub",
    "jamf_pro_sdk": "test_real_packages.py::TestJamf",
    "requests": "test_real_packages.py::TestSlack",
    "ruamel": "test_recipe_tidy.py::TestTidyKeepsData",
}


def _third_party_imports(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            modules = [node.module]
        else:
            continue
        for module in modules:
            top = module.split(".")[0]
            if top not in sys.stdlib_module_names and top != "autopkg_wrapper":
                yield top


def test_every_package_is_tested_for_real():
    imported = {m for source in SOURCES.values() for m in _third_party_imports(source)}
    untested = imported - REAL_PACKAGE_TESTS.keys()
    assert not untested, (
        f"No test runs the real {', '.join(sorted(untested))}. Add one that calls the "
        "installed package instead of a mock, in tests/test_real_packages.py, and name "
        "it in REAL_PACKAGE_TESTS. Dependabot's updates merge by themselves when the "
        "tests pass, so a mock would let a broken update through."
    )
    unused = REAL_PACKAGE_TESTS.keys() - imported
    assert not unused, (
        f"No longer imported, so remove from REAL_PACKAGE_TESTS: {unused}"
    )


@pytest.mark.parametrize("test", REAL_PACKAGE_TESTS.values())
def test_real_package_tests_exist(test):
    file, name = test.split("::")
    tree = ast.parse((ROOT / "tests" / file).read_text(encoding="utf-8"))
    defined = {
        n.name for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef))
    }
    assert name in defined, f"{test} is gone, but REAL_PACKAGE_TESTS still names it"


# --- README ---------------------------------------------------------------------------


@pytest.fixture
def parse(monkeypatch):
    """Parse a command line with no environment variables but the ones given."""

    def parse(*argv, **env):
        for name in ENV_VARS:
            monkeypatch.delenv(name, raising=False)
        for name, value in {"COLUMNS": "80", "PYTHON_COLORS": "0", **env}.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(sys, "argv", ["autopkg_wrapper", *argv])
        return setup_args()

    return parse


def _env_vars_read(source):
    """Names in getenv("X"), environ.get("X"), environ["X"] and our own helpers."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and node.args:
            reader, name = ast.unparse(node.func), node.args[0]
        elif isinstance(node, ast.Subscript):
            reader, name = ast.unparse(node.value), node.slice
        else:
            continue
        if re.search(r"(getenv\w*|environ(\.get)?)$", reader) and isinstance(
            name, ast.Constant
        ):
            yield name.value


ENV_VARS = set().union(*map(_env_vars_read, SOURCES.values()))
ENV_TABLE = re.findall(
    r"^\| (`[A-Z_`or ]+?`) +\| `(--[\w-]+)` +\| (.+?) +\|", README, flags=re.MULTILINE
)


def test_readme_shows_the_current_help(parse, capsys):
    with pytest.raises(SystemExit):
        parse("--help")
    assert f"```shell\n{capsys.readouterr().out.rstrip()}\n```" in README, (
        "README.md doesn't match `autopkg_wrapper --help`. Run `mise run docs-cli`, or "
        "`uv run --script scripts/generate_cli_docs.py`."
    )


def test_readme_lists_every_environment_variable():
    missing = {name for name in ENV_VARS if f"`{name}`" not in README}
    assert not missing, f"Add to the environment variables in README.md: {missing}"
    gone = set(re.findall(r"\bAW_[A-Z_]+\b", README)) - ENV_VARS
    assert not gone, f"README.md names variables that nothing reads: {gone}"


def test_readme_table_was_found():
    assert len(ENV_TABLE) >= 18


@pytest.mark.parametrize(("names", "option", "default"), ENV_TABLE)
def test_readme_defaults_are_right(parse, names, option, default):
    dest = option.removeprefix("--").replace("-", "_")
    actual = str(getattr(parse(), dest))
    expected = default.strip("`").replace('""', "")
    if "<timestamp>" in expected:
        assert actual.startswith(expected.removesuffix("<timestamp>"))
    else:
        assert actual == expected, f"README.md has the wrong default for {option}"


# --- Test files -----------------------------------------------------------------------


def test_every_test_file_is_collected():
    ignored = [
        path.name
        for path in (ROOT / "tests").rglob("*.py")
        if not path.name.startswith("test_")
        and re.search(r"^\s*def test_", path.read_text(encoding="utf-8"), re.MULTILINE)
    ]
    assert not ignored, f"Rename to test_*.py, or pytest never runs them: {ignored}"

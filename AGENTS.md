# autopkg-wrapper

A command-line tool that runs AutoPkg recipes in CI.

- Before you finish, run `mise run lint` and `mise run test`. Without mise, the commands
  are in `mise.toml`.
- The project's rules are in `.ruff.toml` and `tests/test_conventions.py`. Each failure
  says what to do. Fix the code rather than adding an exception, unless the rule is wrong
  for that case, and then say so.
- To add a rule, add a check there, not a line here.
- Changes to `autopkg_wrapper/`, `pyproject.toml` or `uv.lock` publish a pre-release from
  the pull request and a release when merged. Keep other work out of those paths.
- Describe changes in behaviour in `README.md`. The tests only check its options,
  variables and defaults.

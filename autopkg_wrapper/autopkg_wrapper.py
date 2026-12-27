#!/usr/bin/env python3
import glob as glob_module
import json
import logging
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path

import autopkg_wrapper.utils.git_functions as git
from autopkg_wrapper.models.recipe import Recipe
from autopkg_wrapper.notifier import slack
from autopkg_wrapper.utils.args import setup_args
from autopkg_wrapper.utils.autopkg_prefs import get_override_dirs, load_autopkg_prefs
from autopkg_wrapper.utils.logging import setup_logger
from autopkg_wrapper.utils.recipe_batching import (
    build_recipe_batches,
    describe_recipe_batches,
)
from autopkg_wrapper.utils.recipe_ordering import order_recipe_list
from autopkg_wrapper.utils.report_processor import process_reports


def normalize_recipe_identifier(recipe_input: str) -> str:
    """Normalize a recipe input to just the identifier.

    Handles both recipe identifiers and file paths, stripping path components
    and recipe file extensions.

    Args:
        recipe_input: Recipe identifier or file path

    Returns:
        Normalized recipe identifier (e.g., "Firefox.upload.jamf")

    Examples:
        >>> normalize_recipe_identifier("Firefox.upload.jamf")
        "Firefox.upload.jamf"
        >>> normalize_recipe_identifier("overrides/Firefox/Firefox.upload.jamf.recipe.yaml")
        "Firefox.upload.jamf"
        >>> normalize_recipe_identifier("/path/to/Chrome.download.recipe")
        "Chrome.download"
    """
    # Get just the filename if it's a path
    file_name = Path(recipe_input).name

    # Strip common recipe extensions
    for ext in [".recipe.yaml", ".recipe.plist", ".recipe"]:
        if file_name.endswith(ext):
            return file_name[: -len(ext)]

    # If no extension matched, return the filename as-is
    # (assumes it's already a recipe identifier)
    return file_name


def has_glob_pattern(text: str) -> bool:
    """Check if a string contains glob pattern characters.

    Args:
        text: String to check for glob patterns

    Returns:
        True if the string contains glob pattern characters (*, ?, [, ], **)
    """
    glob_chars = ["*", "?", "[", "]"]
    return any(char in text for char in glob_chars)


def discover_recipes_from_glob(
    pattern: str, base_path: Path | None = None
) -> list[str]:
    """Discover recipe files using glob patterns and extract their identifiers.

    Args:
        pattern: Glob pattern to match recipe files (e.g., "overrides/**/*.recipe.yaml")
        base_path: Base directory to resolve relative patterns (defaults to cwd)

    Returns:
        List of recipe identifiers (e.g., ["Firefox.upload.jamf", "Chrome.download"])
    """
    if base_path:
        pattern = str(Path(base_path) / pattern)

    # Use glob to find matching files
    matched_files = glob_module.glob(pattern, recursive=True)

    if not matched_files:
        logging.warning(f"No recipe files found matching pattern: {pattern}")
        return []

    recipe_identifiers = []
    for file_path in matched_files:
        file_name = Path(file_path).name

        # Strip common recipe extensions to get the identifier
        for ext in [".recipe.yaml", ".recipe.plist", ".recipe"]:
            if file_name.endswith(ext):
                identifier = file_name[: -len(ext)]
                recipe_identifiers.append(identifier)
                break

    logging.info(
        f"Discovered {len(recipe_identifiers)} recipes from pattern: {pattern}"
    )
    logging.debug(f"Recipe identifiers: {recipe_identifiers}")

    return recipe_identifiers


def get_override_repo_info(args):
    if args.overrides_repo_path:
        recipe_override_dirs = [Path(args.overrides_repo_path)]

    else:
        logging.debug("Trying to determine overrides dir from AutoPkg preferences")
        autopkg_prefs = load_autopkg_prefs(args.autopkg_prefs)
        # Only log the names: prefs often hold passwords and API tokens
        logging.debug(f"autopkg prefs keys: {sorted(autopkg_prefs)}")
        recipe_override_dirs = get_override_dirs(autopkg_prefs)

    # The repo is an overrides folder or the folder right above it. In a worktree or
    # submodule .git is a file, so only check that it exists.
    override_repo_path = next(
        (
            path
            for override_dir in recipe_override_dirs
            for path in (override_dir, override_dir.parent)
            if (path / ".git").exists()
        ),
        None,
    )
    if override_repo_path is None:
        looked_in = ", ".join(str(d) for d in recipe_override_dirs)
        raise ValueError(
            f"No Git repository found for the recipe overrides (looked in {looked_in}). "
            "Set --overrides-repo-path, or use --disable-git-commands."
        )

    logging.debug(f"Override Repo Path: {override_repo_path}")

    override_repo_git_work_tree = f"--work-tree={override_repo_path}"
    override_repo_git_git_dir = f"--git-dir={override_repo_path / '.git'}"
    override_repo_url, override_repo_remote_ref = git.get_repo_info(
        override_repo_git_git_dir
    )

    git_info = {
        "override_repo_path": override_repo_path,
        "override_repo_url": override_repo_url,
        "override_repo_remote_ref": override_repo_remote_ref,
        "__work_tree": override_repo_git_work_tree,
        "__git_dir": override_repo_git_git_dir,
        "override_trust_branch": args.branch_name,
        "create_pr": args.create_pr,
    }
    logging.debug(git_info)

    # Added last, to keep it out of the log
    git_info["github_token"] = args.github_token
    return git_info


def update_recipe_repo(recipe, git_info, disable_recipe_trust_check, args) -> bool:
    """Commit one recipe's updated trust info to the trust branch.

    Returns:
        True if something was committed
    """
    if getattr(args, "dry_run", False):
        logging.info(
            "Dry run: would update trust info in override repo for %s",
            recipe.identifier,
        )
        return False
    logging.debug(f"recipe.verified: {recipe.verified}")
    logging.debug(f"disable_recipe_trust_check: {disable_recipe_trust_check}")

    match recipe.verified:
        case True:
            logging.debug("Not updating repo as recipe has been verified")
            return False
        case False | None if disable_recipe_trust_check:
            logging.debug("Not updating repo as recipe verification has been disabled")
            return False
        case False:
            logging.debug("Updating repo as recipe verification failed")
            current_branch = git.get_current_branch(git_info)

            if args.disable_git_commands:
                logging.info(
                    "Not runing git commands as --disable-git-commands has been set"
                )
                return False

            if current_branch != git_info["override_trust_branch"]:
                logging.debug(
                    f"override_trust_branch: {git_info['override_trust_branch']}"
                )
                if git.create_branch(git_info).returncode != 0:
                    # Never commit to whichever branch happens to be checked out
                    return False

            git.stage_recipe(git_info, recipe_name=recipe.name)
            return _commit_staged(
                git_info, message=f"Updating Trust Info for {recipe.identifier}"
            )

    return False


def _commit_staged(git_info, message) -> bool:
    if not git.has_staged_changes(git_info):
        logging.debug(f"Nothing staged for commit: {message}")
        return False
    return git.commit_recipe(git_info, message=message).returncode == 0


def publish_trust_updates(recipe_list, git_info, args) -> bool:
    """Commit every recipe's updated trust info, then pull and push once.

    Args:
        recipe_list: All recipes of this run
        git_info: Details of the overrides repo
        args: Parsed command-line arguments

    Returns:
        False if the updates did not reach the remote
    """
    failed_trust = [r for r in recipe_list if r.verified is False]
    if not failed_trust:
        return True

    trust_branch = git_info["override_trust_branch"]
    started_on_branch = git.get_current_branch(git_info) == trust_branch
    committed = [
        update_recipe_repo(
            git_info=git_info,
            recipe=r,
            disable_recipe_trust_check=args.disable_recipe_trust_check,
            args=args,
        )
        for r in failed_trust
    ]
    if git.get_current_branch(git_info) != trust_branch:
        logging.error("Trust updates were not committed; see the Git error above")
        return False

    # Other changes to tracked files have always gone along with the trust updates
    git.stage_recipe(git_info)
    committed.append(_commit_staged(git_info, message="Updating other changed files"))

    # Someone already on the trust branch may have commits of their own to push
    if not any(committed) and not started_on_branch:
        uncommitted = git.has_staged_changes(git_info)
        if not uncommitted:
            logging.info("Trust info did not change; nothing to push")
        return not uncommitted

    git.pull_branch(git_info)
    return git.push_branch(git_info).returncode == 0


def _needs_git_updates(recipe_list) -> bool:
    """Whether any recipe in the batch has state the git-update pass would act on.

    A recipe triggers git work if either:
      * recipe.updated is True  — the recipe produced committable changes
      * recipe.verified is False — trust verification failed and
        process_recipe took the update_trust_info arm, leaving a
        modified recipe file to commit

    If neither holds for any recipe in the batch, the 'Skipping git
    updates' / 'Dry run: skipping git updates' log line is misleading:
    there would have been nothing to do even with git enabled. Callers
    use this predicate to downgrade that log to DEBUG on no-op runs.
    """
    return any(r.updated is True or r.verified is False for r in recipe_list)


def split_recipe_string(recipes: str) -> list[str]:
    """Split a recipe string, usually from AW_RECIPES, into recipes and patterns.

    Commas and line breaks separate recipes when there is a comma, otherwise any
    whitespace does. A pattern that matches files as it stands is kept whole, because
    its path may hold a space or a comma.
    """

    def matches_files(pattern: str) -> bool:
        return has_glob_pattern(pattern) and bool(
            glob_module.glob(pattern, recursive=True)
        )

    if matches_files(recipes):
        return [recipes]
    if "," in recipes:
        return re.split(r"[,\n]", recipes)

    parts = recipes.split()
    if has_glob_pattern(recipes) and not any(matches_files(part) for part in parts):
        return [recipes]
    return parts


def parse_recipe_list(recipes, recipe_file, post_processors, args):
    """Parse recipe inputs into a common list of recipe names.

    The arguments assume that `recipes` and `recipe_file` are mutually exclusive.
    If `args.recipe_processing_order` is provided, the list is re-ordered before
    creating `Recipe` objects.
    Supports glob patterns in the recipes argument (e.g., "overrides/**/*.recipe.yaml").
    """
    recipe_list = None

    logging.debug(f"Recipes: {recipes}") if recipes else None
    logging.debug(f"Recipe List: {recipe_file}") if recipe_file else None

    if recipe_file:
        if recipe_file.suffix == ".json":
            with open(recipe_file) as f:
                recipe_list = json.load(f)
        elif recipe_file.suffix in {".yaml", ".yml"}:
            from ruamel.yaml import YAML

            yaml = YAML(typ="safe")
            with open(recipe_file, encoding="utf-8") as f:
                recipe_list = yaml.load(f)
        elif recipe_file.suffix == ".txt":
            with open(recipe_file) as f:
                recipe_list = f.read().splitlines()
    if recipes:
        if isinstance(recipes, str):
            recipes = split_recipe_string(recipes)

        # Named recipes come first, then the ones found by each pattern
        recipe_list = [r for r in recipes if not has_glob_pattern(r)]
        for pattern in filter(has_glob_pattern, recipes):
            recipe_list.extend(discover_recipes_from_glob(pattern.strip()))

    if recipe_list is None:
        if recipe_file:
            logging.error(
                f"No recipes read from {recipe_file}. "
                "Recipe lists can be .json, .yaml, .yml or .txt files."
            )
        logging.error(
            """Please provide recipes to run via the following methods:
    --recipes recipe_one.download recipe_two.download
    --recipes "overrides/**/*.recipe.yaml"
    --recipe-file path/to/recipe_list.json
    Comma separated list in the AW_RECIPES env variable"""
        )
        sys.exit(1)

    # Drop blank entries, such as an empty line in a recipe list
    recipe_list = [
        name.strip() for name in map(str, filter(None, recipe_list)) if name.strip()
    ]

    # Normalize all recipe identifiers (strip paths and extensions). This has to come
    # before ordering, so that a dot in a folder name isn't read as a recipe type.
    recipe_list = [normalize_recipe_identifier(name) for name in recipe_list]

    if args.recipe_processing_order:
        recipe_list = order_recipe_list(
            recipe_list=recipe_list, order=args.recipe_processing_order
        )

    logging.info(f"Processing {len(recipe_list)} recipes.")
    recipe_map = [Recipe(name, post_processors=post_processors) for name in recipe_list]

    return recipe_map


def parse_post_processors(post_processors):
    """Parsing list of post_processors"""
    logging.debug("Parsing post processors")

    post_processors_list = None

    match post_processors:
        case None:
            logging.debug("No post processors defined")
        case []:
            logging.debug("Found an empty list for post processors")
        case list():
            post_processors_list = post_processors
        case str() if post_processors.find(",") != -1:
            post_processors_list = [
                post_processor.strip()
                for post_processor in post_processors.split(",")
                if post_processor.strip()
            ]
        case str():
            post_processors_list = [
                post_processor.strip()
                for post_processor in post_processors.split(" ")
                if post_processor.strip()
            ]

    logging.info(
        f"Post Processors List: {post_processors_list}"
    ) if post_processors_list else None

    return post_processors_list


def process_recipe(recipe, disable_recipe_trust_check, args):
    if getattr(args, "dry_run", False):
        logging.info("Dry run: processing recipe %s", recipe.identifier)
        if disable_recipe_trust_check:
            logging.info(
                "Dry run: trust verification disabled for %s", recipe.identifier
            )
            recipe.verified = None
        else:
            logging.info("Dry run: would verify trust info for %s", recipe.identifier)
        logging.info("Dry run: would run recipe %s", recipe.identifier)
        logging.info(
            "Dry run: would evaluate trust update flow for %s",
            recipe.identifier,
        )
        return recipe
    if disable_recipe_trust_check:
        logging.debug("Setting Recipe verification to None")
        recipe.verified = None
    else:
        logging.debug("Checking Recipe verification")
        recipe.verify_trust_info(args)

    match recipe.verified:
        case False | None if disable_recipe_trust_check:
            logging.debug("Running Recipe without verification")
            recipe.run(args)
        case True:
            logging.debug("Running Recipe after successful verification")
            recipe.run(args)
        case False:
            # When trust verification fails we update trust info and stop
            # without running the recipe. Operators reading the log would
            # otherwise have no signal that the recipe didn't actually
            # execute — they'd just see 'Processed 0 recipes' at the end
            # and have to infer the two-phase behaviour.
            logging.info(
                "Trust verification failed for %s; updating trust info. "
                "The recipe will NOT run on this invocation — re-run the "
                "wrapper with the updated recipe file in place to execute "
                "it (commit and push in CI; re-run in the same working "
                "directory locally).",
                recipe.identifier,
            )
            recipe.update_trust_info(args)
        case _:
            # Catch-all for any combination not matched above (in practice:
            # verified is None with trust-check enabled). This branch
            # previously silently returned; log a warning so operators can
            # tell from the log alone that the recipe was skipped without
            # running. If this ever fires, the root cause is that
            # verify_trust_info didn't populate recipe.verified with a
            # boolean — treat it as a wrapper bug worth reporting.
            logging.warning(
                "Recipe %s has unexpected verified=%r with trust-check "
                "enabled; skipping without running or updating trust. "
                "This is likely a bug — please report it at "
                "https://github.com/smithjw/autopkg-wrapper/issues",
                recipe.identifier,
                recipe.verified,
            )

    return recipe


def update_trust_only_workflow(recipe_list, args):
    """Update trust information for recipes without running them.

    This workflow:
    - Verifies trust info for each recipe
    - Updates trust info for recipes that fail verification
    - Formats updated recipe files automatically
    - Skips recipes that already pass verification
    - Does not run recipes or perform git operations

    Args:
        recipe_list: List of Recipe objects to process
        args: Parsed command-line arguments

    Returns:
        Tuple of (updated_recipes, skipped_recipes, failed_recipes)
    """
    updated_recipes = []
    skipped_recipes = []
    failed_recipes = []

    max_workers = max(1, args.concurrency)
    logging.info(
        f"Update-trust-only mode: checking {len(recipe_list)} recipes with concurrency={max_workers}"
    )

    def update_trust_for_recipe(recipe: Recipe):
        """Process a single recipe for trust update."""
        logging.info(f"Checking trust info for: {recipe.identifier}")

        if getattr(args, "dry_run", False):
            logging.info("Dry run: would verify trust info for %s", recipe.identifier)
            # Simulate verification for dry run
            logging.info(
                "Dry run: would update trust info if verification fails for %s",
                recipe.identifier,
            )
            return recipe

        # Verify trust info
        try:
            recipe.verify_trust_info(args)
        except Exception as e:
            logging.error(f"Failed to verify trust info for {recipe.identifier}: {e}")
            recipe.error = True
            return recipe

        # Update trust if verification failed
        if recipe.verified is False:
            logging.info(
                f"Trust verification failed for {recipe.identifier}, updating..."
            )
            try:
                recipe.update_trust_info(args)
                recipe.updated = True
                logging.info(f"Successfully updated trust info for {recipe.identifier}")
            except Exception as e:
                logging.error(
                    f"Failed to update trust info for {recipe.identifier}: {e}"
                )
                recipe.error = True
        elif recipe.verified is True:
            logging.debug(
                f"Trust verification passed for {recipe.identifier}, skipping"
            )
        else:
            logging.warning(
                f"Trust verification returned None for {recipe.identifier}, skipping"
            )

        return recipe

    # Process recipes concurrently
    if getattr(args, "dry_run", False):
        # Sequential processing for dry run to keep logs clean
        for r in recipe_list:
            update_trust_for_recipe(r)
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(update_trust_for_recipe, r) for r in recipe_list]
            for fut in as_completed(futures):
                try:
                    fut.result()
                except Exception as e:
                    logging.error(f"Unexpected error processing recipe: {e}")

    # Categorize results
    for recipe in recipe_list:
        if recipe.error:
            failed_recipes.append(recipe)
        elif recipe.updated:
            updated_recipes.append(recipe)
        else:
            skipped_recipes.append(recipe)

    # Log summary
    logging.info("\n" + "=" * 60)
    logging.info("Trust Update Summary:")
    logging.info(f"  Updated: {len(updated_recipes)} recipes")
    logging.info(f"  Skipped (already trusted): {len(skipped_recipes)} recipes")
    logging.info(f"  Failed: {len(failed_recipes)} recipes")
    logging.info("=" * 60)

    if updated_recipes:
        logging.info("\nUpdated recipes:")
        for r in updated_recipes:
            logging.info(f"  - {r.identifier}")

    if failed_recipes:
        logging.warning("\nFailed recipes:")
        for r in failed_recipes:
            logging.warning(f"  - {r.identifier}")

    return updated_recipes, skipped_recipes, failed_recipes


def _is_report_only_run(args) -> bool:
    """Whether to process existing reports without running any recipes.

    Only when reports were named explicitly. A plain --process-reports with no recipes
    stays an error, so a recipe list that is empty by accident doesn't go unnoticed.
    """
    return bool(
        args.process_reports
        and (args.reports_zip or args.reports_dir)
        and args.recipes is None
        and args.recipe_file is None
        and not args.update_trust_only
    )


def main():
    args = setup_args()
    setup_logger(args.debug if args.debug else False)
    logging.info("Running autopkg_wrapper")

    override_repo_info = None

    post_processors_list = parse_post_processors(post_processors=args.post_processors)
    if _is_report_only_run(args):
        logging.info("No recipes given; only processing the existing reports")
        recipe_list = []
    else:
        recipe_list = parse_recipe_list(
            recipes=args.recipes,
            recipe_file=args.recipe_file,
            post_processors=post_processors_list,
            args=args,
        )

    # Branch into trust-only workflow if --update-trust-only is set
    if getattr(args, "update_trust_only", False):
        logging.info("Update-trust-only mode enabled")
        if getattr(args, "dry_run", False):
            logging.info("Dry run enabled: no trust updates will be executed")

        updated_recipes, skipped_recipes, failed_recipes = update_trust_only_workflow(
            recipe_list=recipe_list, args=args
        )

        # Exit with appropriate code
        if failed_recipes:
            logging.error(f"Trust update failed for {len(failed_recipes)} recipes")
            sys.exit(1)
        else:
            logging.info("Trust update workflow completed successfully")
            sys.exit(0)

    failed_recipes = []

    # Problems that make the run exit with 1. They are collected rather than raised, so
    # that one failure doesn't cost the other recipes their trust updates,
    # notifications and reports.
    run_failures = []

    @contextmanager
    def keep_going(step: str):
        try:
            yield
        except Exception as e:
            logging.exception(f"{step} failed: {e}")
            run_failures.append(step)

    if getattr(args, "dry_run", False):
        logging.info("Dry run enabled: no external commands will be executed")
        if args.disable_git_commands:
            logging.info("Dry run: git commands already disabled")

    # Run recipes concurrently using a thread pool to parallelize subprocess calls
    max_workers = max(1, args.concurrency)
    logging.info(f"Running recipes with concurrency={max_workers}")

    def run_one(r: Recipe):
        logging.info(f"Processing Recipe: {r.identifier}")
        if args.dry_run:
            logging.info(
                "Dry run: would process recipe %s with trust checks and run",
                r.identifier,
            )
        try:
            process_recipe(
                recipe=r,
                disable_recipe_trust_check=args.disable_recipe_trust_check,
                args=args,
            )
        except subprocess.CalledProcessError as e:
            # AutoPkg could not update this recipe's trust info
            r.error = True
            r.results["failed"] = [{"message": r.results.get("message") or str(e)}]
            run_failures.append(f"Trust update for {r.identifier}")
        # Git updates and notifications are applied serially after all recipes finish
        return r

    if args.recipe_processing_order:
        batches = build_recipe_batches(
            recipe_list=recipe_list,
            recipe_processing_order=args.recipe_processing_order,
        )
        if args.debug:
            logging.info("Recipe processing batches:")
            batch_descriptions = describe_recipe_batches(batches)
            for batch_desc in batch_descriptions:
                batch_type = batch_desc.get("type") or "unknown"
                logging.info(
                    f"Batch type={batch_type} count={batch_desc.get('count', 0)}"
                )
        else:
            batch_descriptions = describe_recipe_batches(batches)
        for batch, batch_desc in zip(batches, batch_descriptions, strict=False):
            batch_type = batch_desc.get("type") or "unknown"
            if args.debug:
                logging.info(f"Beginning {batch_type} batch")
                logging.info(f"Batch recipes: {batch_desc.get('recipes', [])}")
            if args.dry_run:
                for r in batch:
                    run_one(r)
                continue
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = [executor.submit(run_one, r) for r in batch]
                for fut in as_completed(futures):
                    r = fut.result()
                    if r.error or r.results.get("failed"):
                        failed_recipes.append(r)
    elif recipe_list:
        if args.debug:
            logging.info("Recipe processing batches:")
            logging.info("Batch type=all count=%d", len(recipe_list))
            logging.info("Batch recipes: %s", [r.identifier for r in recipe_list])
        if args.dry_run:
            for r in recipe_list:
                run_one(r)
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = [executor.submit(run_one, r) for r in recipe_list]
                for fut in as_completed(futures):
                    r = fut.result()
                    if r.error or r.results.get("failed"):
                        failed_recipes.append(r)

    trust_updates_pushed = True

    # Apply git updates serially to avoid branch/commit conflicts when
    # concurrency > 1.
    #
    # Avoid emitting the 'Skipping git updates' / 'Dry run: skipping git
    # updates' INFO line on runs where every recipe ran cleanly and the
    # git-update pass would have had literally nothing to do. Historic
    # behaviour logged the skip unconditionally, which confused
    # operators investigating why a CI pipeline produced no commits
    # (it was correct, there was just nothing to skip).
    if args.dry_run:
        if _needs_git_updates(recipe_list):
            logging.info("Dry run: skipping git updates")
        else:
            logging.debug("Dry run: no git updates needed")
    elif args.disable_git_commands:
        if _needs_git_updates(recipe_list):
            logging.info("Skipping git updates (disabled)")
        else:
            logging.debug("No git updates required; --disable-git-commands is a no-op")
    elif _needs_git_updates(recipe_list):
        with keep_going("Git update"):
            trust_updates_pushed = False
            override_repo_info = get_override_repo_info(args)
            trust_updates_pushed = publish_trust_updates(
                recipe_list, override_repo_info, args
            )

    # Send notifications serially to simplify rate limiting and ordering
    if args.slack_token:
        if args.dry_run:
            logging.info("Dry run: skipping Slack notifications")
        else:
            failed_notifications = slack.send_notifications(
                recipe_list, token=args.slack_token
            )
            if failed_notifications:
                run_failures.append("Slack notifications")

    # Optionally open a PR for updated trust information
    if args.create_pr and recipe_list:
        if args.dry_run:
            logging.info("Dry run: skipping PR creation")
        elif args.disable_git_commands:
            logging.info("Skipping PR creation (disabled git commands)")
        else:
            with keep_going("Pull request"):
                if override_repo_info is None:
                    override_repo_info = get_override_repo_info(args)
                # Choose a representative recipe for the PR title/body
                rep_recipe = next(
                    (
                        r
                        for r in recipe_list
                        if r.updated is True or r.verified is False
                    ),
                    recipe_list[0],
                )
                pr_url = git.create_pull_request(
                    git_info=override_repo_info, recipe=rep_recipe
                )
                if pr_url:
                    logging.info(
                        f"Created Pull Request for trust info updates: {pr_url}"
                    )
                elif not trust_updates_pushed:
                    raise RuntimeError(
                        "No pull request opened because the trust updates were not pushed"
                    )
                else:
                    logging.info("No trust updates to open a Pull Request for")

    # Create GitHub issue for failed recipes
    if args.create_issues and failed_recipes and args.github_token:
        if args.dry_run:
            logging.info("Dry run: skipping issue creation")
        elif args.disable_git_commands:
            logging.info("Skipping issue creation (disabled git commands)")
        else:
            with keep_going("GitHub issue"):
                if override_repo_info is None:
                    override_repo_info = get_override_repo_info(args)
                issue_url = git.create_issue_for_failed_recipes(
                    git_info=override_repo_info, failed_recipes=failed_recipes
                )
                logging.info(f"Created GitHub issue for failed recipes: {issue_url}")

    # Optionally process reports after running recipes
    if getattr(args, "process_reports", False):
        if args.dry_run:
            logging.info("Dry run: skipping report processing")
            return
        repo_branch = ""
        repo_url = None
        repo_path = None
        if override_repo_info is None and not args.disable_git_commands:
            try:
                override_repo_info = get_override_repo_info(args)
            except (OSError, ValueError) as e:
                # The repo is only used to link each recipe to its file
                logging.warning(f"Reports will not link to recipe files: {e}")
        if override_repo_info is not None:
            repo_url = override_repo_info.get("override_repo_url")
            repo_path = str(override_repo_info.get("override_repo_path"))
            if not args.disable_git_commands:
                repo_branch = git.get_current_branch(override_repo_info)
        rc = process_reports(
            zip_file=args.reports_zip,
            extract_dir=args.reports_extract_dir,
            reports_dir=(args.reports_dir or "/private/tmp/autopkg"),
            environment="",
            run_date=args.reports_run_date,
            out_dir=args.reports_out_dir,
            debug=args.debug,
            strict=args.reports_strict,
            repo_url=repo_url,
            repo_branch=repo_branch,
            repo_path=repo_path,
        )
        if rc:
            sys.exit(rc)

    if run_failures:
        logging.error(f"Finished with failures: {', '.join(run_failures)}")
        sys.exit(1)

import logging
import re
import subprocess
from datetime import datetime

from github import Auth, Github, GithubException

# git_info = {
#         "override_repo_path": override_repo_path,
#         "override_repo_url": override_repo_url,
#         "override_repo_remote_ref": override_repo_remote_ref,
#         "__work_tree": override_repo_git_work_tree,
#         "__git_dir": override_repo_git_git_dir,
#         "override_trust_branch": args.branch_name,
#         "github_token": args.github_token,
#         "create_pr": args.create_pr,
#     }


def git_run(*args):
    return subprocess.run(["git"] + list(args), text=True, capture_output=True)


def _hide_credentials(text):
    """Remove credentials from any URL in the text (https://user:token@host/...)."""
    return re.sub(r"//[^/@\s]*@", "//", text)


def _log_failure(action, result, level=logging.ERROR):
    details = _hide_credentials((result.stderr or result.stdout or "").strip())
    logging.log(level, f"Git could not {action}: {details}")


def get_repo_info(override_repo_git_git_dir):
    remote = git_run(
        override_repo_git_git_dir, "config", "--get", "remote.origin.url"
    ).stdout.strip()

    # Supports:
    # - https://github.com/<owner>/<repo>.git
    # - git@github.com:<owner>/<repo>.git
    # - ssh://git@github.com/<owner>/<repo>.git
    # with or without the .git and a trailing slash
    m = re.search(
        r"github\.com[:/](?P<owner>[^/]+)/(?P<repo>[^\s/]+?)(?:\.git)?/?$",
        remote,
        flags=re.IGNORECASE,
    )
    if not m:
        raise ValueError(f"Unsupported Git remote URL: {_hide_credentials(remote)}")

    owner = m.group("owner")
    repo = m.group("repo")
    remote_repo_ref = f"{owner}/{repo}"
    repo_url = f"https://github.com/{remote_repo_ref}"

    logging.debug(f"Repo URL: {repo_url}")
    logging.debug(f"Remote Repo Ref: {remote_repo_ref}")
    return repo_url, remote_repo_ref


def get_current_branch(git_info):
    current_branch = git_run(git_info["__git_dir"], "rev-parse", "--abbrev-ref", "HEAD")
    current_branch = current_branch.stdout.strip()

    logging.debug(f"Current Branch: {current_branch}")
    return current_branch


def create_branch(git_info):
    """Switch to the trust branch, creating it if it doesn't exist here yet."""
    branch = git_info["override_trust_branch"]
    new_branch = git_run(git_info["__git_dir"], "checkout", "-b", branch)
    logging.debug(f"Git Branch: {new_branch}")

    if new_branch.returncode != 0:
        # The branch can be left over from an earlier run
        new_branch = git_run(
            git_info["__git_dir"], git_info["__work_tree"], "checkout", branch
        )
        logging.debug(f"Git Checkout: {new_branch}")
        if new_branch.returncode != 0:
            _log_failure(f"switch to branch {branch}", new_branch)
    return new_branch


def stage_recipe(git_info, recipe_name=None):
    """Stage changes to tracked files: one recipe's file, or everything."""
    paths = []
    if recipe_name:
        # Match the file by name in any folder, taking the name itself literally
        name = re.sub(r"([\\*?\[\]])", r"\\\1", recipe_name)
        paths = ["--", f":(top,glob)**/{name}.recipe*"]
    add = git_run(git_info["__git_dir"], git_info["__work_tree"], "add", "-u", *paths)

    logging.debug(f"Git Add: {add}")
    return add


def has_staged_changes(git_info):
    diff = git_run(
        git_info["__git_dir"], git_info["__work_tree"], "diff", "--cached", "--quiet"
    )
    return diff.returncode != 0


def commit_recipe(git_info, message):
    commit = git_run(
        git_info["__git_dir"], git_info["__work_tree"], "commit", "-m", message
    )

    logging.debug(f"Git Commit: {commit}")
    if commit.returncode != 0:
        _log_failure("commit the updated trust info", commit)
    return commit


def pull_branch(git_info):
    pull = git_run(
        git_info["__git_dir"],
        git_info["__work_tree"],
        "pull",
        "--rebase",
        "origin",
        git_info["override_trust_branch"],
    )

    logging.debug(f"Git Pull: {pull}")
    # A new branch isn't on the remote yet, so there is nothing to pull
    if pull.returncode != 0 and "couldn't find remote ref" not in pull.stderr:
        _log_failure(
            f"pull branch {git_info['override_trust_branch']}", pull, logging.WARNING
        )
        # Don't leave the repo in the middle of a conflicting rebase
        git_run(git_info["__git_dir"], git_info["__work_tree"], "rebase", "--abort")
    return pull


def push_branch(git_info):
    push = git_run(
        git_info["__git_dir"],
        git_info["__work_tree"],
        "push",
        "-u",
        "origin",
        git_info["override_trust_branch"],
    )

    logging.debug(f"Git Push: {push}")
    if push.returncode != 0:
        _log_failure(f"push branch {git_info['override_trust_branch']}", push)
    return push


def _get_github_repo(git_info):
    token = git_info["github_token"]
    g = Github(auth=Auth.Token(token) if token else None)
    return g.get_repo(git_info["override_repo_remote_ref"])


def _validation_errors(error) -> list[dict]:
    """The details of a GitHub "Validation Failed" response, or an empty list."""
    if error.status != 422 or not isinstance(error.data, dict):
        return []
    return [e for e in error.data.get("errors") or [] if isinstance(e, dict)]


def create_pull_request(git_info, recipe):
    """Open a pull request for the trust branch.

    Returns:
        str: URL of the pull request, new or already open, or None if the trust branch
        has nothing to merge
    """
    title = f"Update Trust Information: {recipe.identifier}"
    body = f"""
Recipe Verification information is out-of-date for {recipe.identifier}.
Please review and merge the updated trust information for this override.
    """

    repo = _get_github_repo(git_info)
    head = git_info["override_trust_branch"]
    pr = None

    # "main" where there is one, otherwise whatever the repo uses instead
    for base in dict.fromkeys(["main", repo.default_branch]):
        try:
            pr = repo.create_pull(title=title, body=body, head=head, base=base)
            break
        except GithubException as e:
            errors = _validation_errors(e)
            invalid_fields = {
                err.get("field") for err in errors if err.get("code") == "invalid"
            }
            messages = " ".join(str(err.get("message", "")) for err in errors)

            if "head" in invalid_fields:
                logging.debug(f"Branch {head} is not on GitHub")
                return None
            if "No commits between" in messages:
                logging.debug(f"Branch {head} has nothing that {base} doesn't have")
                return None
            if "pull request already exists" in messages:
                owner = git_info["override_repo_remote_ref"].split("/")[0]
                open_prs = repo.get_pulls(state="open", head=f"{owner}:{head}")
                pr = next(iter(open_prs), None)
                if pr is None:
                    raise
                logging.info(f"A pull request for {head} is already open")
                break
            if "base" in invalid_fields and base != repo.default_branch:
                logging.debug(f"No {base} branch on GitHub")
                continue
            raise

    pr_url = f"{git_info['override_repo_url']}/pull/{pr.number}"

    logging.debug(f"PR URL: {pr_url}")
    return pr_url


def create_issue_for_failed_recipes(git_info, failed_recipes):
    """
    Creates a GitHub issue listing all recipes that failed during the run.

    Args:
        git_info (dict): Dictionary containing Git repository information
        failed_recipes (list): List of Recipe objects that failed during processing

    Returns:
        str: URL of the created GitHub issue, or None if no issue was created
    """

    if not failed_recipes:
        logging.debug("No failed recipes to report")
        return None

    repo = _get_github_repo(git_info)

    # Create issue title and body
    current_date = datetime.now().strftime("%Y-%m-%d")
    title = f"AutoPkg Recipe Failures - {current_date}"

    body = "## Recipe Failure Details:\n\n"
    for recipe in failed_recipes:
        identifier = getattr(recipe, "identifier", None) or recipe.name
        body += f"#### {identifier}\n"

        if recipe.results.get("failed"):
            for failure in recipe.results.get("failed", []):
                body += f"- {failure.get('message', 'Unknown error')}\n"

        body += "\n"

    body += "\nThis issue was automatically generated by autopkg-wrapper."

    # Create the issue
    issue = repo.create_issue(
        title=title,
        body=body,
        labels=["autopkg-failure"],
    )

    issue_url = f"{git_info['override_repo_url']}/issues/{issue.number}"
    logging.debug(f"Issue URL: {issue_url}")

    return issue_url

"""playbook start / finish: the life of one change, from issue to merged PR.

start creates the change's worktree and branch from the latest main. finish
waits for the required checks, squash-merges, and cleans up the merged branch.
"""

from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from pathlib import Path

from .config import ConfigError, load
from .util import Failure, capitalized, commit_subject, gh, gh_json, git, repository, run, say, warn

WORKTREES = Path(os.environ.get("PLAYBOOK_WORKTREES", Path.home() / "Developer" / ".worktrees"))


def slugify(title: str, limit: int = 40) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    ascii_title = re.sub(r"['’]", "", ascii_title)  # "doesn't" -> "doesnt", not "doesn-t"
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")
    if len(slug) > limit:
        slug = slug[:limit].rsplit("-", 1)[0] or slug[:limit]
    return slug or "change"


def primary_checkout(start: Path | None = None) -> Path:
    """The repo's main working tree, even when called from inside a linked worktree."""
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=start)
    return Path(common).parent


def in_linked_worktree(path: Path) -> bool:
    git_dir = git("rev-parse", "--path-format=absolute", "--git-dir", cwd=path)
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=path)
    return Path(git_dir) != Path(common)


def checkout_of(root: Path, branch: str) -> Path | None:
    """The working tree that has ``branch`` checked out: a linked worktree, the primary checkout, or None."""
    path = None
    for line in git("worktree", "list", "--porcelain", cwd=root).splitlines():
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree "))
        elif line == f"branch refs/heads/{branch}":
            return path
    return None


def github_user() -> str:
    return gh("api", "user", "--jq", ".login")


def ensure_hooks(root: Path) -> None:
    if (root / ".githooks").is_dir() and run(
        ["git", "config", "core.hooksPath"], cwd=root, check=False, capture=True
    ).stdout.strip() != ".githooks":
        git("config", "core.hooksPath", ".githooks", cwd=root)
        say("turned on the repo's git hooks (core.hooksPath=.githooks)")


def repo_name(root: Path) -> str:
    """The name worktrees are grouped under: playbook.toml's, else the repo's own."""
    try:
        return load(root).name
    except ConfigError:
        return repository(root).split("/")[1]


def start(issue: int) -> Path:
    root = primary_checkout()
    name = repo_name(root)
    ensure_hooks(root)
    data = gh_json("issue", "view", str(issue), "--json", "title,state,url", cwd=root)
    if data["state"] != "OPEN":
        raise Failure(f"issue #{issue} is {data['state'].lower()}; reopen it or pick an open one")
    if not capitalized(data["title"]):
        raise Failure(
            f"issue #{issue}'s title must start with a capital letter: {data['title']}\n"
            f'fix it with `gh issue edit {issue} --title "..."`, then run this again'
        )
    slug = f"{issue}-{slugify(data['title'])}"
    branch = f"dev/{github_user()}/{slug}"
    path = WORKTREES / name / slug
    if path.exists():
        say(f"{path} already exists; continue there")
        print(path)
        return path

    git("fetch", "--quiet", "origin", cwd=root)
    local = run(["git", "rev-parse", "--verify", "-q", f"refs/heads/{branch}"], cwd=root, check=False, capture=True)
    remote = run(
        ["git", "rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}"], cwd=root, check=False, capture=True
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    if local.returncode == 0:
        git("worktree", "add", str(path), branch, cwd=root)
        say(f"resumed {branch}")
    elif remote.returncode == 0:
        git("worktree", "add", "--track", "-b", branch, str(path), f"origin/{branch}", cwd=root)
        say(f"resumed {branch} from GitHub")
    else:
        git("worktree", "add", "--no-track", "-b", branch, str(path), "origin/main", cwd=root)
        say(f"started {branch} from the latest main for {data['url']}")
    print(path)
    return path


def wait_for_checks(url: str, timeout: int = 3600) -> None:
    """Wait until the playbook's two checks have passed on the PR's latest commit.

    They're waited for by name: the summary check only appears once the jobs
    it waits for are done, so "every reported check passed" can be true while
    it doesn't exist yet. Repos without a ruleset (private ones before GitHub
    Pro) get the same wait.
    """
    from .settings import REQUIRED_CHECKS

    deadline = time.monotonic() + timeout
    shown = None
    while True:
        rollup = gh_json("pr", "view", url, "--json", "statusCheckRollup")["statusCheckRollup"] or []
        latest: dict[str, dict] = {}
        for item in rollup:  # a re-run leaves several entries; the newest counts
            name = item.get("name") or item.get("context")
            if name not in latest or (item.get("startedAt") or "") >= (latest[name].get("startedAt") or ""):
                latest[name] = item
        states = {}
        for name in REQUIRED_CHECKS:
            item = latest.get(name)
            if item is None:
                states[name] = "not started"
            elif item.get("status", "COMPLETED") != "COMPLETED":
                states[name] = "running"
            else:
                states[name] = (item.get("conclusion") or item.get("state") or "").lower()
        failed = {n: s for n, s in states.items() if s not in ("success", "running", "not started")}
        if failed:
            details = ", ".join(f"{n}: {s}" for n, s in failed.items())
            raise Failure(f"{details}; fix it on the branch, push, and run finish again")
        if all(state == "success" for state in states.values()):
            say("checks passed: " + ", ".join(REQUIRED_CHECKS))
            return
        summary = ", ".join(f"{n}: {s}" for n, s in states.items())
        if summary != shown:
            say(f"waiting: {summary}")
            shown = summary
        if time.monotonic() > deadline:
            raise Failure(f"the checks didn't finish within {timeout // 60} minutes")
        time.sleep(15)


def _pr(cwd: Path, pr: str | None) -> dict:
    fields = "number,url,state,isDraft,headRefName,headRefOid,isCrossRepository,closingIssuesReferences,title"
    args = ["pr", "view", *([pr] if pr else []), "--json", fields]
    result = run(["gh", *args], cwd=cwd, check=False, capture=True)
    if result.returncode != 0:
        raise Failure("this branch has no PR yet; open one with: gh pr create --base main")
    return json.loads(result.stdout)


def catch_up(checkout: Path) -> None:
    """Push the branch from its own checkout, merging main into it first if main has moved on."""
    if git("status", "--porcelain", cwd=checkout):
        raise Failure(f"{checkout} has uncommitted changes; commit them (or drop them) and run finish again")
    git("push", "--quiet", "-u", "origin", "HEAD", cwd=checkout)

    git("fetch", "--quiet", "origin", "main", cwd=checkout)
    behind = run(["git", "merge-base", "--is-ancestor", "origin/main", "HEAD"], cwd=checkout, check=False)
    if behind.returncode != 0:
        merged = run(["git", "merge", "--no-edit", "origin/main"], cwd=checkout, check=False, capture=True)
        if merged.returncode != 0:
            raise Failure(
                f"merging main into the branch hit conflicts in {checkout}; resolve them, commit, and run finish again"
            )
        git("push", "--quiet", "origin", "HEAD", cwd=checkout)
        say("merged the latest main into the branch; checks start again")
        time.sleep(5)


def finish(pr: str | None = None) -> None:
    cwd = Path.cwd()
    root = primary_checkout(cwd)
    if pr is None and git("rev-parse", "--abbrev-ref", "HEAD", cwd=cwd) == "main":
        raise Failure("you're on main; run finish from the change's worktree, or pass the PR number")
    data = _pr(cwd, pr)
    branch = data["headRefName"]
    url = data["url"]
    here = repository(root)
    if not url.lower().startswith(f"https://github.com/{here.lower()}/pull/"):
        raise Failure(f"{url} isn't a PR of {here}; run finish from that repo's checkout")
    same_repo = not data["isCrossRepository"]
    if same_repo and branch == "main":
        raise Failure(f"{url} uses main as its head branch")

    if data["state"] == "OPEN":
        if data["isDraft"]:
            raise Failure(f"{url} is a draft; mark it ready for review first")
        # A fork's branch name can also exist in this repo.
        checkout = checkout_of(root, branch) if same_repo else None
        if not same_repo:
            say(f"{url} uses a fork branch, so it lands as GitHub has it")
        elif checkout is None:
            say(f"{branch} isn't checked out here, so it lands as GitHub has it")
        else:
            catch_up(checkout)

        wait_for_checks(url)
        # Read the title again: it may have been fixed while the checks ran.
        subject = commit_subject(_pr(cwd, url)["title"], data["number"])
        for attempt in range(1, 6):
            merged = run(["gh", "pr", "merge", url, "--squash", "--subject", subject], check=False, capture=True)
            if merged.returncode == 0:
                break
            if attempt == 5:
                raise Failure(f"GitHub refused to merge {url}: {merged.stderr.strip()}")
            time.sleep(10)
        for _ in range(30):
            data = _pr(cwd, url)
            if data["state"] == "MERGED":
                break
            time.sleep(2)
        else:
            raise Failure(f"{url} didn't show as merged; check it on GitHub")
        say(f"squash-merged {url}")
    elif data["state"] == "MERGED":
        say(f"{url} is already merged; cleaning up")
    else:
        raise Failure(f"{url} is closed without merging; nothing to land")

    if same_repo:
        cleanup(root, branch, data["headRefOid"], url)
    pull_main(root)
    for issue in data.get("closingIssuesReferences") or []:
        state = gh("issue", "view", str(issue["number"]), "--json", "state", "--jq", ".state", cwd=root)
        if state != "CLOSED":
            warn(f"issue #{issue['number']} is still open; close it if the work is done")
        else:
            say(f"issue #{issue['number']} is closed")
    say(f"done; the primary checkout is {root}")


def remove_empty_folders(folder: Path, worktrees: Path) -> None:
    """Remove a repo's folder under worktrees, then worktrees itself, once empty.

    git worktree remove only deletes the worktree; the folder start created
    above it would otherwise stay behind. Only folders inside worktrees are
    touched, and a lone .DS_Store (Finder's) counts as empty.
    """
    candidates = [folder, worktrees] if folder.parent == worktrees else [worktrees]
    for directory in candidates:
        if not directory.is_dir():
            continue
        entries = list(directory.iterdir())
        if any(entry.name != ".DS_Store" for entry in entries):
            return
        for entry in entries:
            entry.unlink()
        directory.rmdir()


def remote_branch_tip(root: Path, ref: str) -> str:
    for line in git("ls-remote", "--refs", "origin", ref, cwd=root).splitlines():
        tip, _, name = line.partition("\t")
        if name == ref:
            return tip
    return ""


def cleanup(root: Path, branch: str, head: str, url: str) -> None:
    if not head:
        raise Failure(f"GitHub didn't report a merged head for {url}; kept {branch}")

    ref = f"refs/heads/{branch}"
    local = run(["git", "rev-parse", "--verify", "-q", ref], cwd=root, check=False, capture=True)
    if local.returncode not in (0, 1):
        raise Failure(f"couldn't read the local branch {branch}: {local.stderr.strip()}")
    remote_head = remote_branch_tip(root, ref)
    for location, tip in (("local", local.stdout.strip()), ("remote", remote_head)):
        if tip and tip != head:
            raise Failure(
                f"the {location} branch {branch} at {tip[:12]} differs from the merged head {head[:12]} of {url}; "
                "kept the branch and worktree. Pass the current PR number, or open a PR for the new work"
            )

    checkout = checkout_of(root, branch)
    if checkout is not None and in_linked_worktree(checkout):
        git("worktree", "remove", str(checkout), cwd=root)
        say(f"removed the worktree {checkout}")
        remove_empty_folders(checkout.parent, WORKTREES)
    elif checkout is not None:  # the branch was checked out in the primary checkout itself
        git("checkout", "--quiet", "main", cwd=root)
    if local.returncode == 0:
        # Squash merges don't leave the PR head in main's history. Require the
        # merged SHA at deletion time in case another session moved the ref.
        if checkout_of(root, branch) is not None:
            raise Failure(f"{branch} is checked out again; kept the branch")
        git("update-ref", "--no-deref", "-d", ref, head, cwd=root)
        run(["git", "config", "--remove-section", f"branch.{branch}"], cwd=root, check=False, capture=True)
    if remote_head:
        try:
            git("push", "--quiet", f"--force-with-lease={ref}:{head}", "origin", f":{ref}", cwd=root)
        except Failure:
            # GitHub can delete the merged branch between the lookup and push.
            if remote_branch_tip(root, ref):
                raise
    if local.returncode == 0 or remote_head:
        say(f"deleted {branch}")


def pull_main(root: Path) -> None:
    if git("rev-parse", "--abbrev-ref", "HEAD", cwd=root) == "main":
        git("pull", "--quiet", "--ff-only", "origin", "main", cwd=root)
        say("pulled main")
    else:
        warn("the primary checkout isn't on main, so it wasn't pulled")
    git("fetch", "--quiet", "--prune", "origin", cwd=root)

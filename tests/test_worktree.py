import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from playbook.util import Failure, capitalized, commit_subject, git, pr_title
from playbook.worktree import checkout_of, finish, remove_empty_folders, slugify, start

ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull,
}


class SlugTest(unittest.TestCase):
    def test_titles_become_short_lowercase_slugs(self):
        self.assertEqual(
            slugify('Rename "master password" to "vault password"'), "rename-master-password-to-vault-password"
        )
        self.assertEqual(slugify("Ünïcode & symbols!!"), "unicode-symbols")
        self.assertEqual(slugify("!!!"), "change")
        self.assertEqual(slugify("pipeline doesn't start"), "pipeline-doesnt-start")

    def test_long_titles_are_cut_at_a_word_boundary(self):
        slug = slugify("Accept Binance Transfer rows and keep their Send dedup identity forever")
        self.assertLessEqual(len(slug), 40)
        self.assertFalse(slug.endswith("-"))
        self.assertTrue("accept-binance-transfer-rows".startswith(slug[:20]))


class RemoveEmptyFoldersTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.worktrees = Path(self.temp.name) / ".worktrees"

    def tearDown(self):
        self.temp.cleanup()

    def test_an_empty_repo_folder_and_root_are_removed(self):
        repo = self.worktrees / "dbird"
        repo.mkdir(parents=True)
        (self.worktrees / ".DS_Store").write_text("finder")
        remove_empty_folders(repo, self.worktrees)
        self.assertFalse(self.worktrees.exists())

    def test_folders_with_other_worktrees_stay(self):
        repo = self.worktrees / "dbird"
        (repo / "7-other-change").mkdir(parents=True)
        (self.worktrees / "monad").mkdir()
        remove_empty_folders(repo, self.worktrees)
        self.assertTrue((repo / "7-other-change").is_dir())
        remove_empty_folders(self.worktrees / "monad", self.worktrees)
        self.assertFalse((self.worktrees / "monad").exists())
        self.assertTrue(self.worktrees.is_dir())

    def test_nothing_outside_the_worktrees_folder_is_touched(self):
        elsewhere = Path(self.temp.name) / "elsewhere"
        elsewhere.mkdir()
        remove_empty_folders(elsewhere, self.worktrees)
        self.assertTrue(elsewhere.is_dir())


class CommitSubjectTest(unittest.TestCase):
    def test_a_pr_lands_in_the_commit_style(self):
        self.assertEqual(
            commit_subject("Fix Windows installer replacement", 12),
            "fix Windows installer replacement (#12)",
        )

    def test_a_pr_title_is_its_commit_with_a_capital(self):
        self.assertEqual(pr_title("release 1.4.0"), "Release 1.4.0")
        self.assertEqual(pr_title("fix Windows installer"), "Fix Windows installer")


class CapitalizedTest(unittest.TestCase):
    def test_only_a_lowercase_letter_breaks_the_rule(self):
        self.assertTrue(capitalized("Fix the installer"))
        self.assertTrue(capitalized("2FA codes expire"))
        self.assertTrue(capitalized("`playbook audit` misses a repo"))
        self.assertFalse(capitalized("fix the installer"))


class StartTest(unittest.TestCase):
    def start(self, title, worktrees):
        issue = {"title": title, "state": "OPEN", "url": "https://github.com/o/r/issues/12"}
        with (
            mock.patch("playbook.worktree.primary_checkout", return_value=Path(".")),
            mock.patch("playbook.worktree.repo_name", return_value="r"),
            mock.patch("playbook.worktree.ensure_hooks"),
            mock.patch("playbook.worktree.github_user", return_value="test"),
            mock.patch("playbook.worktree.WORKTREES", worktrees),
            mock.patch("playbook.worktree.gh_json", return_value=issue),
            mock.patch("playbook.worktree.run", return_value=subprocess.CompletedProcess([], 1)),
            mock.patch("playbook.worktree.git") as git,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return start(12), git

    def test_a_title_without_a_capital_stops_before_anything_is_created(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(Failure) as caught:
                self.start("fix the installer", Path(temp))
            self.assertIn("issue #12's title must start with a capital letter", str(caught.exception))
            self.assertIn("gh issue edit 12", str(caught.exception))
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_a_capitalized_title_gets_its_worktree(self):
        with tempfile.TemporaryDirectory() as temp:
            path, git = self.start("Fix the installer", Path(temp))
            self.assertEqual(path, Path(temp) / "r" / "12-fix-the-installer")
            git.assert_called_with(
                "worktree",
                "add",
                "--no-track",
                "-b",
                "dev/test/12-fix-the-installer",
                str(path),
                "origin/main",
                cwd=Path("."),
            )


class FinishTest(unittest.TestCase):
    def test_the_commit_comes_from_the_title_at_merge_time(self):
        url = "https://github.com/o/r/pull/12"
        pr = {
            "number": 12,
            "url": url,
            "state": "OPEN",
            "isDraft": False,
            "headRefName": "dev/test/12-fix",
            "headRefOid": "1234",
            "isCrossRepository": False,
            "closingIssuesReferences": [],
            "title": "fix the title",
        }
        states = [pr, {**pr, "title": "Fix the installer"}, {**pr, "state": "MERGED", "headRefOid": "5678"}]
        with (
            mock.patch("playbook.worktree.primary_checkout", return_value=Path(".")),
            mock.patch("playbook.worktree.repository", return_value="o/r"),
            mock.patch("playbook.worktree.checkout_of", return_value=None),
            mock.patch("playbook.worktree.wait_for_checks"),
            mock.patch("playbook.worktree.cleanup") as cleanup,
            mock.patch("playbook.worktree.pull_main"),
            mock.patch("playbook.worktree._pr", side_effect=states),
            mock.patch("playbook.worktree.run", return_value=subprocess.CompletedProcess([], 0)) as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            finish("12")
        run.assert_called_once_with(
            ["gh", "pr", "merge", url, "--squash", "--subject", "fix the installer (#12)"],
            check=False,
            capture=True,
        )
        cleanup.assert_called_once_with(Path("."), pr["headRefName"], "5678", url)


class CheckoutTest(unittest.TestCase):
    """finish finds the PR's branch by name, whichever checkout it was started from."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name).resolve()
        self.root = base / "repo"
        self.worktrees = base / ".worktrees"
        self.enterContext(mock.patch.dict(os.environ, ENV))
        self.enterContext(mock.patch("playbook.worktree.WORKTREES", self.worktrees))
        self.git("init", "-q", "--bare", str(base / "origin.git"), cwd=base)
        self.git("init", "-q", "-b", "main", str(self.root), cwd=base)
        self.git("commit", "-q", "--allow-empty", "-m", "start")
        self.git("remote", "add", "origin", str(base / "origin.git"))
        self.git("push", "-q", "-u", "origin", "main")
        self.change = self.start("dev/test/1-change")
        self.other = self.start("dev/test/2-other")
        self.merged_pr = {
            "url": "https://github.com/o/r/pull/12",
            "state": "MERGED",
            "headRefName": "dev/test/1-change",
            "headRefOid": self.git("rev-parse", "HEAD", cwd=self.change),
            "isCrossRepository": False,
        }

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args, cwd=None):
        result = subprocess.run(["git", *args], cwd=cwd or self.root, capture_output=True, text=True, check=True)
        return result.stdout.strip()

    def start(self, branch):
        """A pushed branch in its own worktree, the way playbook start leaves it."""
        path = self.worktrees / "repo" / branch.rsplit("/", 1)[1]
        self.git("worktree", "add", "-q", "-b", branch, str(path))
        self.git("push", "-q", "origin", branch, cwd=path)
        return path

    def test_a_branch_is_found_wherever_it_is_checked_out(self):
        self.assertEqual(checkout_of(self.root, "dev/test/1-change"), self.change)
        self.assertEqual(checkout_of(self.root, "main"), self.root)
        self.git("branch", "dev/test/3-not-checked-out")
        self.assertIsNone(checkout_of(self.root, "dev/test/3-not-checked-out"))

    def finish_merged_pr(self, pr="12", cwd=None):
        with (
            mock.patch("playbook.worktree.Path.cwd", return_value=cwd or self.root),
            mock.patch("playbook.worktree.repository", return_value="o/r"),
            mock.patch("playbook.worktree._pr", return_value=self.merged_pr),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            finish(pr)

    def test_cleanup_from_the_primary_checkout_removes_only_the_finished_change(self):
        self.finish_merged_pr()
        self.assertFalse(self.change.exists())
        self.assertEqual(self.git("branch", "--list", "dev/test/1-change"), "")
        self.assertEqual(self.git("ls-remote", "--heads", "origin", "dev/test/1-change"), "")
        self.assertEqual(checkout_of(self.root, "dev/test/2-other"), self.other)

    def test_an_old_pr_cannot_delete_a_reused_branch_with_unpushed_commits(self):
        # GitHub deleted the old remote branch on merge. The issue now has local work again.
        branch = self.merged_pr["headRefName"]
        self.git("push", "-q", "origin", "--delete", branch)
        self.git("commit", "-q", "--allow-empty", "-m", "new change", cwd=self.change)
        new_head = self.git("rev-parse", "HEAD", cwd=self.change)

        with self.assertRaisesRegex(Failure, "local branch.*differs from the merged head"):
            self.finish_merged_pr(pr=None, cwd=self.change)

        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.change), new_head)
        self.assertEqual(self.git("rev-parse", branch), new_head)

    def test_an_old_pr_cannot_delete_a_reused_remote_branch(self):
        branch = self.merged_pr["headRefName"]
        self.git("commit", "-q", "--allow-empty", "-m", "new remote change", cwd=self.other)
        new_head = self.git("rev-parse", "HEAD", cwd=self.other)
        self.git("push", "-q", "origin", f"{new_head}:refs/heads/{branch}")

        with self.assertRaisesRegex(Failure, "remote branch.*differs from the merged head"):
            self.finish_merged_pr()

        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.change), self.merged_pr["headRefOid"])
        self.assertEqual(self.git("ls-remote", "--heads", "origin", branch).split()[0], new_head)

    def test_cleanup_works_when_github_has_already_deleted_the_remote_branch(self):
        branch = self.merged_pr["headRefName"]
        self.git("push", "-q", "origin", "--delete", branch)
        self.finish_merged_pr()
        self.assertFalse(self.change.exists())
        self.assertEqual(self.git("branch", "--list", branch), "")

    def test_cleanup_cannot_delete_a_branch_from_a_fork_by_name(self):
        self.merged_pr["isCrossRepository"] = True
        self.finish_merged_pr()
        self.assertTrue(self.change.exists())
        self.assertTrue(self.git("ls-remote", "--heads", "origin", self.merged_pr["headRefName"]))

    def test_cleanup_cannot_delete_a_local_ref_that_moves_during_cleanup(self):
        branch = self.merged_pr["headRefName"]
        self.git("commit", "-q", "--allow-empty", "-m", "new change", cwd=self.other)
        new_head = self.git("rev-parse", "HEAD", cwd=self.other)

        def advance_before_delete(*args, **kwargs):
            if args[:3] == ("update-ref", "--no-deref", "-d"):
                self.git("update-ref", f"refs/heads/{branch}", new_head)
            return git(*args, **kwargs)

        with mock.patch("playbook.worktree.git", side_effect=advance_before_delete), self.assertRaises(Failure):
            self.finish_merged_pr()

        self.assertEqual(self.git("rev-parse", branch), new_head)

    def test_cleanup_cannot_delete_a_remote_ref_that_moves_during_cleanup(self):
        branch = self.merged_pr["headRefName"]
        self.git("commit", "-q", "--allow-empty", "-m", "new change", cwd=self.other)
        new_head = self.git("rev-parse", "HEAD", cwd=self.other)

        def advance_before_delete(*args, **kwargs):
            if args[0] == "push":
                self.git("push", "-q", "origin", f"{new_head}:refs/heads/{branch}")
            return git(*args, **kwargs)

        with mock.patch("playbook.worktree.git", side_effect=advance_before_delete), self.assertRaises(Failure):
            self.finish_merged_pr()

        self.assertEqual(self.git("ls-remote", "--heads", "origin", branch).split()[0], new_head)

    def test_cleanup_finishes_if_github_deletes_the_remote_ref_during_cleanup(self):
        branch = self.merged_pr["headRefName"]

        def remove_before_delete(*args, **kwargs):
            if args[0] == "push":
                self.git("push", "-q", "origin", "--delete", branch)
            return git(*args, **kwargs)

        with mock.patch("playbook.worktree.git", side_effect=remove_before_delete):
            self.finish_merged_pr()

        self.assertFalse(self.change.exists())
        self.assertEqual(self.git("ls-remote", "--heads", "origin", branch), "")


if __name__ == "__main__":
    unittest.main()

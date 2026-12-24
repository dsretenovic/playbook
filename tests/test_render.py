import re
import tempfile
import unittest
from pathlib import Path

from playbook import ROOT, major_ref, render
from tests.fixtures import DBIRD, LOCAL, MONAD, SUBTITLER, config


class ManagedFilesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_local_repo_gets_checks_but_no_release_parts(self):
        files = render.managed_files(self.root, config(LOCAL))
        workflow = files[".github/workflows/playbook.yml"]
        self.assertIn(f"dsretenovic/playbook/.github/workflows/pipeline.yml@{major_ref()}", workflow)
        self.assertIn(f"playbook-ref: {major_ref()}", workflow)
        self.assertNotIn("registry:", workflow)
        self.assertNotIn(".github/release.yml", files)
        self.assertNotIn("@@", "".join(files.values()))

    def test_callers_grant_everything_their_workflow_asks_for(self):
        # GitHub refuses to start a run when the called workflow, or any job in
        # it, asks for more than the caller grants, even a job that's skipped.
        levels = {"none": 0, "read": 1, "write": 2}

        def permissions(text):
            # Only `permissions:` blocks count: an action input such as
            # create-github-app-token's `permission-contents: write` asks the caller for nothing.
            found = {}
            for _, block in re.findall(r"^( *)permissions:\n((?:\1 +[a-z-]+: [a-z-]+(?:\n|\Z))+)", text, re.M):
                for scope, level in re.findall(r"([a-z-]+): (read|write)$", block, re.M):
                    found[scope] = max(found.get(scope, 0), levels[level])
            return found

        files = render.managed_files(self.root, config(DBIRD))
        pairs = {
            ".github/workflows/playbook.yml": "pipeline.yml",
            ".github/workflows/playbook-title.yml": "title.yml",
        }
        for caller, called in pairs.items():
            with self.subTest(caller=caller):
                wanted = permissions((ROOT / ".github" / "workflows" / called).read_text())
                job = files[caller].split("    uses: ", 1)[1]
                granted = permissions(job.split("\n  registry:", 1)[0])
                self.assertTrue(wanted)
                for scope, level in wanted.items():
                    self.assertGreaterEqual(granted.get(scope, 0), level, f"{caller} must grant {scope}")

    def test_jobs_after_skippable_jobs_check_results_themselves(self):
        # Without a status function a job runs only when nothing upstream was
        # skipped; the builds are skipped on ordinary PRs and channel reruns.
        pipeline = (ROOT / ".github" / "workflows" / "pipeline.yml").read_text()
        for job in re.split(r"\n(?=  [a-z-]+:\n)", pipeline):
            needs = re.search(r"^    needs: \[?([^\]\n]*)", job, re.M)
            if needs and re.search(r"\b(checks|publish)\b", needs.group(1)):
                with self.subTest(job=job.split(":", 1)[0].strip()):
                    self.assertIn("!cancelled()", job)

    def test_the_caller_passes_secrets_the_pipeline_reads(self):
        # A called workflow sees no secrets unless the caller passes them, and
        # dry runs use none, so a missing line only shows on a real release.
        pipeline = (ROOT / ".github" / "workflows" / "pipeline.yml").read_text()
        self.assertIn("secrets.HOMEBREW_TAP_APP_PRIVATE_KEY", pipeline)
        workflow = render.managed_files(self.root, config(DBIRD))[".github/workflows/playbook.yml"]
        job = workflow.split("    uses: ", 1)[1].split("\n  registry:", 1)[0]
        self.assertIn("secrets: inherit", job)

    def test_published_repo_with_a_registry_gets_the_registry_job(self):
        files = render.managed_files(self.root, config(DBIRD))
        workflow = files[".github/workflows/playbook.yml"]
        self.assertIn("id-token: write", workflow)
        self.assertIn("attestations: write", workflow)
        self.assertIn(f"dsretenovic/playbook/.github/actions/registry@{major_ref()}", workflow)
        self.assertIn(".github/release.yml", files)

    def test_nuget_uploads_run_on_a_mac_and_the_others_on_linux(self):
        for repo, runner in ((MONAD, "macos-15"), (DBIRD, "ubuntu-24.04"), (SUBTITLER, "ubuntu-24.04")):
            with self.subTest(runner=runner):
                workflow = render.managed_files(self.root, config(repo))[".github/workflows/playbook.yml"]
                job = workflow.split("\n  registry:", 1)[1]
                self.assertIn(f"runs-on: {runner}", job)

    def test_the_jobs_that_build_python_have_what_they_need(self):
        pipeline = (ROOT / ".github" / "workflows" / "pipeline.yml").read_text()
        build = pipeline.split("\n  build:", 1)[1].split("\n  homebrew-dry-run:", 1)[0]
        self.assertIn("if: matrix.stack == 'python'", build)
        self.assertLess(build.index("Set up the Python to bundle"), build.index("Build and package"))
        channels = pipeline.split("\n  channels-dry-run:", 1)[1].split("\n  checks:", 1)[0]
        self.assertIn("if: needs.plan.outputs.registry == 'pypi'", channels)
        action = (ROOT / ".github" / "actions" / "registry" / "action.yml").read_text()
        self.assertIn("if: steps.settings.outputs.registry == 'pypi'", action)

    def test_the_channels_dry_run_packs_where_the_upload_will(self):
        pipeline = (ROOT / ".github" / "workflows" / "pipeline.yml").read_text()
        job = pipeline.split("\n  channels-dry-run:", 1)[1].split("\n  checks:", 1)[0]
        self.assertIn("runs-on: ${{ needs.plan.outputs.registry_runner }}", job)

    def test_the_playbook_calls_its_own_workflows_from_the_same_commit(self):
        files = render.managed_files(self.root, config(LOCAL), self_repo=True)
        workflow = files[".github/workflows/playbook.yml"]
        self.assertIn("uses: ./.github/workflows/pipeline.yml", workflow)
        self.assertIn("github.event.pull_request.head.sha || github.sha", workflow)

    def test_the_workflow_shows_as_ci(self):
        files = render.managed_files(self.root, config(DBIRD))
        self.assertEqual(files[".github/workflows/playbook.yml"].splitlines()[2], "name: CI")

    def test_title_workflow_runs_on_title_edits(self):
        files = render.managed_files(self.root, config(LOCAL))
        self.assertIn("types: [opened, edited, reopened, synchronize]", files[".github/workflows/playbook-title.yml"])

    def test_dependabot_covers_each_stack_and_ignores_the_playbook(self):
        (self.root / "leaderboard").mkdir()
        text = render.dependabot(self.root, config(DBIRD))
        self.assertIn("package-ecosystem: cargo", text)
        self.assertIn('package-ecosystem: npm\n    directory: "/leaderboard"', text)
        self.assertIn("versioning-strategy: increase", text)
        self.assertIn("package-ecosystem: github-actions", text)
        self.assertIn('dependency-name: "dsretenovic/playbook*"', text)

    def test_python_without_dependencies_has_no_pip_updates(self):
        text = render.dependabot(self.root, config(LOCAL))
        self.assertNotIn("pip", text)
        (self.root / "requirements.txt").write_text("requests\n")
        self.assertIn("package-ecosystem: pip", render.dependabot(self.root, config(LOCAL)))


class AgentsTest(unittest.TestCase):
    def test_section_is_appended_once_and_replaced_in_place(self):
        local = config(LOCAL)
        original = "# media-library\n\nRepo-specific notes.\n"
        first = render.agents_md(original, local)
        self.assertTrue(first.startswith(original.rstrip("\n")))
        self.assertEqual(first.count(render.BEGIN), 1)
        again = render.agents_md(first, local)
        self.assertEqual(again, first)

        edited = first.replace("## How work lands here", "## Stale heading") + "\nMore notes after.\n"
        restored = render.agents_md(edited, local)
        self.assertIn("## How work lands here", restored)
        self.assertNotIn("Stale heading", restored)
        self.assertTrue(restored.endswith("More notes after.\n"))

    def test_published_section_explains_releasing(self):
        section = render.agents_section(config(MONAD))
        self.assertIn("### Releasing", section)
        self.assertIn("the Homebrew tap, WinGet, the one-line installers and NuGet", section)
        self.assertNotIn("### Publishing", section)

    def test_a_release_also_updates_this_machines_copy(self):
        self.assertIn("run `brew upgrade dsretenovic/tap/monad`", render.agents_section(config(MONAD)))
        self.assertNotIn("dsretenovic/tap", render.agents_section(config(LOCAL)))

    def test_python_channels_are_named(self):
        section = render.agents_section(config(SUBTITLER))
        self.assertIn("the Homebrew tap, WinGet, the one-line installers and PyPI", section)
        self.assertIn("`uv tool upgrade`", section)

    def test_no_tool_is_excused_from_the_help_and_version_words(self):
        section = render.agents_section(config(LOCAL))
        self.assertIn("Every tool also takes `help [<command>]` and `version`", section)
        self.assertIn("`./help` reaches a file with that name", section)

    def test_local_section_says_nothing_is_released(self):
        section = render.agents_section(config(LOCAL))
        self.assertIn("This repo is local", section)
        self.assertIn("~/Developer/.worktrees/media-library/", section)

    def test_every_section_states_the_command_line_rules(self):
        for repo in (MONAD, LOCAL):
            with self.subTest(repo=repo):
                section = render.agents_section(config(repo))
                self.assertIn("### Command-line tools", section)
                self.assertIn("https://clig.dev", section)
                self.assertIn("exits 2", section)

    def test_only_published_tools_have_update(self):
        self.assertIn("`update` (alias `upgrade`)", render.agents_section(config(MONAD)))
        self.assertIn("`dotnet tool update`", render.agents_section(config(MONAD)))
        self.assertNotIn("`update`", render.agents_section(config(LOCAL)))

    def test_published_tools_hear_that_release_prs_check_the_rules(self):
        self.assertIn("Every release PR checks these rules", render.agents_section(config(MONAD)))
        self.assertNotIn("Every release PR checks these rules", render.agents_section(config(LOCAL)))


if __name__ == "__main__":
    unittest.main()

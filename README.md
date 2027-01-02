# playbook

One standard for how my repos are worked on, checked and released.
Repos differ in what they do. Everything around the code is the same, it lives
here, and changing it here changes it everywhere.

A repo follows the playbook when it has `.github/playbook.toml`: a short file of
facts about the repo (its name, how its code is checked, and for a published
repo what a release contains). Everything else comes from this repo.

## What every repo gets

- **`main` is the default branch, and nothing lands on it except through a PR.**
  A GitHub ruleset requires a PR whose checks pass, and the repo's git hooks
  refuse commits and pushes to `main` locally.
- **One worktree per change.** `playbook start <issue>` creates
  `~/Developer/.worktrees/<repo>/<issue>-<slug>` on branch
  `dev/dsretenovic/<issue>-<slug>`. The primary checkout stays on `main`.
- **Every change starts from an issue** and lands as a PR that links it. An
  issue's title starts with a capital letter: `playbook start` refuses one that
  doesn't, and `playbook audit` reports open ones.
- **`playbook finish` lands it:** waits for the checks, merges `main` in if it
  moved, squash-merges, cleans up the merged worktree and branch, pulls `main`,
  and confirms the issue closed. If a local or remote branch tip differs from
  the commit on the merged PR, it stops before cleanup.
- **Squash is the only merge method.** Each PR lands on `main` as one commit,
  written in one style: a lowercase verb first, plain words, no `feat:`-style
  prefix, no full stop (`fix Windows installer replacement (#12)`).
- **PR titles start with a capital:** the same words as the commit, with a
  capital first letter (`Fix Windows installer replacement`). The
  `playbook / title` check enforces it. A title doesn't become the commit:
  `playbook finish` and the automatic merges set the commit's subject
  themselves, so PRs don't land through GitHub's merge button.
- **The same checks everywhere:** formatting, lint with warnings as errors, and
  tests. Published repos run them on macOS, Linux and Windows; local repos on
  Linux unless their code depends on the OS. A step can only be skipped with a
  written reason in `playbook.toml`. They run in a workflow called `CI`, whose
  file is `playbook.yml`.
- **Every README opens the same way:** `# <name>`, then the repo's GitHub
  description written as a sentence. What follows belongs to the repo.
  `playbook new` writes that opening, and `playbook audit` reports a README
  that's missing or opens differently.
- **`AGENTS.md` and `CLAUDE.md` are identical**, so Codex and Claude Code read
  the same instructions. Part of them is the playbook's section, kept in sync
  from here; the rest belongs to the repo.
- **Dependabot** opens grouped updates weekly; minor and patch updates merge
  themselves once green, major ones wait for an agent session. Actions are
  pinned to exact commits.

## What published repos also get

A published repo is one other people install. Today that's
[dbird](https://github.com/dsretenovic/dbird), [monad](https://github.com/dsretenovic/monad),
[subtitler](https://github.com/dsretenovic/subtitler) and
[turbofuck](https://github.com/dsretenovic/turbofuck).

- **Releasing is one command.** `playbook release patch|minor|major` opens a PR
  that only bumps the version. Nobody types a version number: the first release
  is always 1.0.0, and each later one must be exactly the next patch, minor or
  major. The check refuses anything else, so a project can't start at 2.0.0 or
  skip from 1.2.0 to 1.4.0.
- **The release PR proves the release** before anything is published: it builds
  every file for six platforms (macOS, Linux and Windows, each on Apple/ARM and
  Intel/AMD chips), opens each archive and checks its files, CPU type, linking
  and reported version, checks the main binary against the
  [command-line rules](#how-command-line-tools-behave), runs the installers
  against it, installs the Homebrew formula from a scratch tap, and dry-runs
  the registry upload. A .NET tool is packed for NuGet on a Mac, so its macOS
  packages can carry Mac-only binaries, and each platform's package gets the
  archive checks. The playbook signs an archive's unsigned macOS binaries
  itself but can't reach inside a package, so a tool's build signs its own
  Mac-only binaries (ad hoc is enough). The tool is then installed from those
  packages and held to the same checks as the main binary. A Python tool is
  bundled into a standalone program for each platform with PyInstaller, which
  runs only on the build machine, so nobody needs Python to run it and it gets
  every check above. The program keeps Python and its libraries in a
  `<name>-runtime-<version>` folder beside it, which every channel installs with
  it, and it's also run through a link, the way Homebrew and WinGet start it. Its
  archives carry Python's licence and notices for its bundled libraries. Its
  PyPI wheel is built once, checked with `twine`,
  installed with `uv tool install` and held to the same checks.
- **Merging it publishes:** a draft release gets every file, `SHA256SUMS` and a
  signed provenance record, then is published, which creates the tag. Releases
  are locked once published, so a broken one is fixed by shipping the next
  patch. Then the channels update:
  - the Homebrew tap: `brew install dsretenovic/tap/<name>`
  - WinGet: `winget install <id>`, where the ID is `dsretenovic.<name>` unless
    `playbook.toml` sets `[release.winget] id`, as a package published under
    an earlier ID does
  - one-line installers:
    `curl -fsSL https://github.com/dsretenovic/<name>/releases/latest/download/<name>-installer.sh | sh`
    and `irm https://github.com/dsretenovic/<name>/releases/latest/download/<name>-installer.ps1 | iex`
  - the language registry through trusted publishing, so no registry token is
    stored anywhere: crates.io (`cargo install <name> --locked`), NuGet
    (`dotnet tool install -g <package id>`) or PyPI (`uv tool install <package>`)
- **This machine gets the new version too:** a tool that's installed here, which
  macbook-setup's `Brewfile` lists, is updated once the tap has the release
  (`brew upgrade dsretenovic/tap/<name>`), so the copy in daily use never lags
  behind it.
- **A failed channel is retried without a new release:** once the cause is
  fixed (an expired token, say), `gh workflow run playbook.yml --ref main`
  updates the channels of the latest release from its published files. Each
  channel runs on its own, so one failing never holds back the others.
- **Topics say what it is, so strangers can find it:** 5–10 of them covering
  what the program is, its language, and the platforms it runs on. Platform
  topics (`macos`, `windows`, `linux`) are all of the release's platforms or
  none, never a subset, which would read as "only runs here". Local repos need
  no topics: nobody searches for them.
- **The README has what people look for:** the CI and latest-release badges
  sit between the title and the description, and the sections `Install`,
  `Usage`, `Development` and `License` come in that order, with anything else
  the tool needs in between. `playbook audit` reports what's missing. Local
  repos need neither: nobody installs them.
- **Release files have stable names:** `<name>-<os>-<arch>.zip` (macOS, Windows)
  or `.tar.gz` (Linux), such as `dbird-macos-arm64.zip`. The version is in the
  release's address, not the file name, so `releases/latest/download/...`
  always points at the newest one.

## How command-line tools behave

A command-line tool in any of these repos behaves like the others, whatever its
language. The general approach comes from the
[Command Line Interface Guidelines](https://clig.dev), so read them before
designing a tool's commands and options. These rules settle what they leave
open:

- **Help:** `-h`, `--help` and `help` print the help to stdout and exit 0, and
  `help <command>` shows one command's. The help describes the tool with the
  repo's GitHub description written as a sentence: the same words with a capital
  first letter and a full stop, so `subtitles for any video` on GitHub is
  `Subtitles for any video.` in the help.
- **Version:** `-V`, `--version` and `version` print exactly `<name> <version>`,
  such as `dbird 1.3.0`, and exit 0. The name is the command's, even when the
  repo has another. `-v` is left for `--verbose`.
- **Mistakes:** an unknown command or option, or a missing or wrong value,
  prints a message to stderr and exits 2. A command that ran and failed exits 1.
  That tells a script its own mistake (2: retrying never helps) from a failure
  (1: retrying might).
- **No arguments:** a tool started with no arguments at all does its default
  job when it can, such as a game starting a round. If something the job needs
  isn't set up yet, such as a token or a terminal, it prints the help plus one
  line saying what's missing, and exits 0. WinGet's validation starts every new
  version this way. An explicit command that can't run (`monad run` without a
  token) still exits 1, and a config file that exists but can't be read is an
  error either way.
- **Colors:** the palette of Python 3.14's `argparse`: the `usage:` label and
  headings in bold blue, the program's name, subcommand included
  (`playbook start`), in bold magenta, commands, arguments and short options
  (`-h`) in bold green, long options (`--help`) in bold cyan, and option values
  in bold yellow. Inside the usage line, arguments, options and values take the
  same colors without bold. These are the terminal's basic colors, so they
  follow its theme. Colors appear only when the output goes to a terminal, and
  `NO_COLOR`, `TERM=dumb` or `--no-color` (anywhere on the command line) turn
  them off.
- **Words and dashes:** actions are subcommands, without dashes (`update`,
  `run`); settings are options, with dashes (`--mute`, `--token`). Only help and
  version come in both forms. A tool whose arguments are data, such as a file
  to read, has these words too, so one check covers every tool: `subtitler help`
  shows the help, and `subtitler ./help` reads a file called `help`.
- **Parsing:** each language's standard parser, never a hand-written one, so
  the help comes from the same definitions the parser uses: `argparse` in
  Python, `clap` in Rust and `System.CommandLine` in .NET. In .NET the library
  only parses: the tool prints its own help, version and errors, because the
  library's defaults break these rules.

A published tool also has `update`, with `upgrade` as an alias. It asks GitHub
for the latest release and, if that's newer than itself, updates through the
channel that installed it. It finds the channel from where its own file is,
after following links: `/opt/homebrew/bin/<name>` is only Homebrew's link into
its `Cellar`.

| Installed with | Recognized by | `update` runs |
| --- | --- | --- |
| Homebrew | `/Cellar/<name>/` in the path | `brew upgrade dsretenovic/tap/<name>` |
| WinGet | a folder named `<id>_Microsoft.Winget.Source_8wekyb3d8bbwe` in the path, where `<id>` is its WinGet ID, which WinGet uses for one user, for the whole machine and under a root set in its settings | `winget upgrade --id <id>` |
| crates.io | Cargo's `bin` folder | `cargo install <name> --locked` |
| NuGet | `.store/<package id>/` in the path | `dotnet tool update --tool-path <folder> <package id>`, for the folder holding that `.store` |
| PyPI, with uv | `uv-receipt.toml` in the Python environment running it | `uv tool upgrade <package>` |
| PyPI, with pipx | `pipx_metadata.json` in the Python environment running it | `pipx upgrade <package>` |
| PyPI, with pip | `site-packages` in the path | `python -m pip install --upgrade <package>`, with the same Python |
| A local build | `target/` or `bin/Debug` in the path, or Python code that isn't installed | nothing: it refuses |
| The one-line installer | anywhere else | the release's installer, into the same folder |

`winget install --location` and `--manifest` don't use WinGet's folder, so those
installs count as the one-line installer's.

If it's already the latest version, `update` says so and exits 0. A release
reaches WinGet only after Microsoft reviews it, which can take days, and NuGet
and PyPI a few minutes after it's published. When the newest version isn't there
yet, `update` says that instead of calling itself current. Windows can't replace
a running program, so there `update` starts the update and exits.

Every release PR checks a published tool's behavior against these rules, on
all six platforms, with its real binary: `-h`, `--help` and `help` print the
same help to stdout, using the repo's description as a sentence; `-V`,
`--version` and `version` print exactly
`<name> <version>`; an unknown option exits 2 with a message on stderr only;
`update --help` and `upgrade --help` show the same command, with help of its
own; and a bare run with
no terminal and no credentials exits 0, as WinGet's validation does. None of it
may print color codes, even with `FORCE_COLOR`, `CLICOLOR_FORCE` or
`PYTHON_COLORS` set, since the output goes to a pipe. The layout of the help is
the tool's own.

## How a change here reaches every repo

Each repo's workflow is a few lines that call this repo's shared pipeline,
pinned to a major version:

```yaml
uses: dsretenovic/playbook/.github/workflows/pipeline.yml@v1
```

`v1` is a tag that always points at the newest 1.x release of the playbook.
A fix or a compatible improvement is released as 1.x and reaches every repo on
its next run, without touching the repo. A change that needs repos to change is
released as 2.0.0; repos keep running v1 until a PR moves each one to `v2`.

Files that have to live inside each repo (the hooks, the two small workflow
files, the Dependabot settings and the playbook's section of `AGENTS.md`) are
rendered from `templates/` and kept current by `playbook sync`, which proposes
the update to each repo as a PR that merges itself once its checks pass.
`playbook audit` reports any repo that has drifted.

## Commands

Put `bin/` on `PATH` (macbook-setup does this). Every command except `help` and
`version` needs `gh` signed in. `playbook`, `playbook help` and `--help` list
the commands, `playbook help <command>` shows one command's options, and
`playbook version` or `-V` prints the version.

| Command | What it does |
| --- | --- |
| `playbook start <issue>` | Creates the worktree and branch for an issue |
| `playbook finish` | Waits for checks, squash-merges, cleans up |
| `playbook release patch\|minor\|major` | Opens the PR that releases the next version |
| `playbook new <name> --published\|--local --stack <stack> --description "..." [--topics "..."]` | Starts a repo that follows the playbook |
| `playbook sync [--here \| <repo>... \| --all]` | Brings the playbook's files in a repo up to date |
| `playbook settings [<repo>... \| --all]` | Applies the shared GitHub settings |
| `playbook audit [--here \| <repo>... \| --all]` | Reports anything that differs from the playbook, including missing or misleading topics, a README that doesn't follow the standard, README badges that point at removed workflows, open issues whose title has no capital, and Dependabot PRs waiting more than a week |

## Starting a repo

The first question for any new repo is whether it's **published** (other people
install it) or **local** (it stays on my machines). `playbook new` won't guess:

```sh
playbook new mytool --published --stack rust --description "a tool that does one thing well" \
  --topics "cli,rust,macos,windows,linux"
playbook new notes --local --private --stack python --description "scripts for my notes"
```

It creates the project, the playbook's files, the GitHub repo with its
settings, and lists what's left for a human. A local repo can be published
later by adding `published = true` and a `[release]` table to its
`playbook.toml`. Publishing rules exist for command-line tools in Rust, .NET and
Python; rules for desktop apps and services get written the first time one
ships.

## One-time steps that need a human

- **GitHub Pro** for private repos: GitHub Free can't protect `main` in a
  private repo, so until then those repos rely on their local hooks.
- **Registry trusted publishing**, once per published repo: on crates.io, NuGet
  or PyPI, add a trusted publisher with repository `dsretenovic/<name>`, workflow
  `playbook.yml` and environment `release`. On crates.io, also turn on "Require
  trusted publishing for all new versions", so nobody can publish with an API
  token. PyPI takes the publisher before a package's first upload, as a pending
  one for the name in `pyproject.toml`. NuGet's policy pushes new packages and
  package versions for `<package-id>*`, which covers the per-platform packages, so
  a new package ID needs its own pattern. The registries match the repository by
  name, so renaming the GitHub account or the repo means updating the publisher on
  each registry before the next release.
- **WinGet**: one classic GitHub token with the `public_repo` and `workflow`
  scopes, stored in each published repo's release environment
  (`gh secret set WINGET_TOKEN --env release --repo dsretenovic/<name>`), and a
  manual submission of each new package once its first release is out
  (`wingetcreate new <url>`). That first release only warns that the package
  isn't on WinGet yet, and its run prints the exact command.
  Each release first brings the token owner's fork of winget-pkgs up to date
  and submits from it, and GitHub needs the `workflow` scope for that update
  whenever winget-pkgs has changed its own workflows.
  WinGet's validation starts the program with no arguments, which the
  [command-line rules](#how-command-line-tools-behave) make exit 0 and every
  release PR checks, so no submission needs a comment explaining how to run it.
- **Homebrew**: releases commit their formula to `dsretenovic/homebrew-tap` as the
  `dsretenovic-tap` GitHub App, which is installed only on the tap, with Contents
  read and write. GitHub signs what an app commits through its API, so the tap
  shows those commits as Verified.
  Each published repo's release environment holds one of the app's private keys
  as `HOMEBREW_TAP_APP_PRIVATE_KEY`. For a new repo, generate a key at
  <https://github.com/settings/apps/dsretenovic-tap>, run
  `playbook settings <name> --tap-key <file>`, then delete the file.

`playbook settings` does everything else.

## Checking a download

Each release lists the SHA-256 fingerprint of every file in `SHA256SUMS`, and
the installers, Homebrew and WinGet check it automatically. Each file also has a
provenance record signed by GitHub during the build. Because the playbook's
pipeline does the building, verify it like this:

```sh
gh attestation verify dbird-macos-arm64.zip --repo dsretenovic/dbird --signer-repo dsretenovic/playbook
```

A provenance record names the account the build ran under, which was `leduftw`
until it was renamed on 2026-12-13. Verify a release published before then with
`--repo leduftw/<name> --signer-repo leduftw/playbook`.

## Working on the playbook

It's plain Python 3.11+ with no dependencies, plus shell and PowerShell
templates.

```sh
python3 -m unittest discover -s tests -t .
uvx ruff@0.17.0 check . && uvx ruff@0.17.0 format --check .
actionlint
```

The playbook follows itself: its own changes go through issues, worktrees and
PRs, and its own checks run through `pipeline.yml` from the same commit.
`playbook release` bumps `VERSION`; merging that PR publishes the release and
moves the major tag.

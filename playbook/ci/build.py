"""Builds one release target, packages it, and smoke-tests the finished archive.

The archive is what people download, so the smoke test opens the archive itself
rather than the build output: it must contain exactly the expected files, its
binaries must be for the right CPU and portable, and the main binary must
report the version being released.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

from .. import stacks
from ..config import Config, Release
from ..util import Failure, gh, output, repository, run, say
from . import command_line

EXECUTABLE = 0o755
REGULAR = 0o644
LINK = 0o777
FROZEN_RUNTIME = Path(__file__).with_name("frozen_runtime.py")


def executable_names(release: Release, target: str) -> list[str]:
    os_name = stacks.TARGETS[target]["os"]
    names = release.binaries + (release.macos_binaries if os_name == "macos" else [])
    suffix = ".exe" if os_name == "windows" else ""
    return [f"{name}{suffix}" for name in names]


def expected_files(release: Release, target: str) -> list[str]:
    files = executable_names(release, target) + [Path(f).name for f in release.files]
    if release.stack == "dotnet":
        files += list(stacks.DOTNET_NOTICES.values())
    elif release.stack == "python":
        files += [*stacks.PYTHON_NOTICES.values(), stacks.PYTHON_THIRD_PARTY_NOTICES]
    return sorted(files)


# --- build ----------------------------------------------------------------


def build(root: Path, config: Config, target: str, version: str, out: Path) -> Path:
    release = config.release
    if release is None:
        raise Failure("this repo isn't published; there is nothing to build")
    recorded = stacks.read_version(root, release)
    if recorded != version:
        raise Failure(f"the project file says {recorded}, but this run releases {version}")

    with tempfile.TemporaryDirectory(prefix="playbook-build-") as temp:
        work = Path(temp)
        if release.stack == "rust":
            built = _build_rust(root, release, target)
        elif release.stack == "python":
            built = _build_python(root, release, version, work / "python")
        else:
            built = _build_dotnet(root, release, target, work / "publish")

        stage = work / "stage"
        stage.mkdir()
        modes: dict[str, int] = {}
        for name in executable_names(release, target):
            source = built / name
            if not source.is_file():
                raise Failure(f"the build didn't produce {name} (looked in {built})")
            shutil.copyfile(source, stage / name)
            modes[name] = EXECUTABLE
        if stacks.TARGETS[target]["os"] == "macos":
            _seal_macos(stage, list(modes))
        for folder in stacks.runtime_folders(release, version):
            if not (built / folder).is_dir():
                raise Failure(f"the build didn't produce {folder} (looked in {built})")
            shutil.copytree(built / folder, stage / folder, symlinks=True)
            modes |= _modes_inside(stage, folder)
        for file in release.files:
            source = root / file
            if not source.is_file():
                raise Failure(f"{file}, listed in release.files, doesn't exist")
            shutil.copyfile(source, stage / source.name)
            modes[source.name] = REGULAR
        notices = {"dotnet": _dotnet_notices, "python": _python_notices}.get(release.stack)
        for source, name in (notices() if notices else {}).items():
            shutil.copyfile(source, stage / name)
            modes[name] = REGULAR
        if release.stack == "python":
            name = stacks.PYTHON_THIRD_PARTY_NOTICES
            (stage / name).write_text(_python_third_party_notices(), encoding="utf-8")
            modes[name] = REGULAR

        out.mkdir(parents=True, exist_ok=True)
        archive = out / stacks.archive_name(config.name, target)
        write_archive(stage, modes, archive, source_date(root))
    say(f"packaged {archive}")
    return archive


def _modes_inside(stage: Path, folder: str) -> dict[str, int]:
    """The archive mode of each file and link in a folder of the stage."""
    modes = {}
    for path in (stage / folder).rglob("*"):
        name = path.relative_to(stage).as_posix()
        if path.is_symlink():
            modes[name] = LINK
        elif path.is_file():
            modes[name] = EXECUTABLE if path.stat().st_mode & stat.S_IXUSR else REGULAR
    return modes


def _build_rust(root: Path, release: Release, target: str) -> Path:
    triple = stacks.TARGETS[target]["rust"]
    directory = root / release.dir
    run(
        ["cargo", "build", "--release", "--locked", "--target", triple],
        cwd=directory,
        env=_build_variables(release),
    )
    metadata = json.loads(output(["cargo", "metadata", "--format-version", "1", "--no-deps"], cwd=directory))
    return Path(metadata["target_directory"]) / triple / "release"


def _build_dotnet(root: Path, release: Release, target: str, publish: Path) -> Path:
    rid = stacks.TARGETS[target]["dotnet"]
    os_name = stacks.TARGETS[target]["os"]
    properties = [
        "-p:PublishSingleFile=true",
        "-p:SelfContained=true",
        "-p:IncludeNativeLibrariesForSelfExtract=true",
        # The archive already compresses; an uncompressed bundle starts faster.
        "-p:EnableCompressionInSingleFile=false",
        "-p:PublishTrimmed=false",
        "-p:DebugSymbols=false",
        "-p:DebugType=None",
        "-p:IncludeSourceRevisionInInformationalVersion=false",
        "-p:ContinuousIntegrationBuild=true",
    ]
    if any(root.rglob("packages.lock.json")):
        properties.append("-p:RestoreLockedMode=true")
    properties += release.publish_properties
    properties += release.macos_publish_properties if os_name == "macos" else release.other_publish_properties
    run(
        [
            "dotnet",
            "publish",
            str(root / (release.project or "")),
            "--configuration",
            "Release",
            "--runtime",
            rid,
            "--output",
            str(publish),
            *properties,
        ],
        cwd=root,
        env=_build_variables(release),
    )
    return publish


def _build_python(root: Path, release: Release, version: str, work: Path) -> Path:
    """One standalone program per binary, each holding the project.

    Python and its libraries go in a folder beside the program, not inside it. A
    single file would unpack them into a new temporary folder on every start,
    and macOS checks each new file, which costs seconds every time; files that
    stay put are checked once. The bundler is installed beside the project in a
    throwaway environment, so it's never a dependency of the project, and it
    collects whatever that environment holds, so the project's own dependencies
    come along.
    """
    entries = stacks.python_entry_points(root, release)
    environment = work / "environment"
    run([sys.executable, "-m", "venv", str(environment)])
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--quiet",
            "--disable-pip-version-check",
            stacks.PYINSTALLER,
            str(root / release.dir),
        ]
    )
    bundled = work / "dist"
    built = work / "built"
    built.mkdir()
    for binary, (module, function) in entries.items():
        script = work / f"start_{binary.replace('-', '_')}.py"
        script.write_text(f"import sys\n\nimport {module}\n\nsys.exit({module}.{function}())\n", encoding="utf-8")
        package = module.partition(".")[0]
        run(
            [
                str(python),
                "-m",
                "PyInstaller",
                "--onedir",
                "--contents-directory",
                stacks.python_runtime(binary, version),
                "--noconfirm",
                # Packed programs look like malware to antivirus scanners.
                "--noupx",
                "--log-level",
                "WARN",
                "--name",
                binary,
                "--distpath",
                str(bundled),
                "--workpath",
                str(work / "build" / binary),
                "--specpath",
                str(work / "build"),
                "--runtime-hook",
                str(FROZEN_RUNTIME),
                # Imports the bundler can't see, and files that aren't code.
                "--collect-submodules",
                package,
                "--collect-data",
                package,
                str(script),
            ],
            cwd=work,
            env=_build_variables(release),
        )
        for item in (bundled / binary).iterdir():
            shutil.move(item, built / item.name)
    return built


def _build_variables(release: Release) -> dict[str, str]:
    """Repository variables named in release.build-variables, for the build to read."""
    available = json.loads(os.environ.get("PLAYBOOK_VARS") or "{}")
    missing = [name for name in release.build_variables if name not in available]
    if missing:
        raise Failure(f"repository variable(s) {', '.join(missing)} aren't set (release.build-variables)")
    return {name: available[name] for name in release.build_variables}


def _dotnet_notices() -> dict[Path, str]:
    """The .NET licence files a self-contained app must ship, from the SDK in use."""
    candidates = []
    if os.environ.get("DOTNET_ROOT"):
        candidates.append(Path(os.environ["DOTNET_ROOT"]))
    dotnet = shutil.which("dotnet")
    if dotnet:
        candidates.append(Path(dotnet).resolve().parent)
    info = output(["dotnet", "--info"], env={"DOTNET_CLI_UI_LANGUAGE": "en"})
    match = re.search(r"Base Path:\s*(.+)", info)
    if match:
        candidates.append(Path(match.group(1).strip()).parent.parent)
    for directory in candidates:
        if all((directory / name).is_file() for name in stacks.DOTNET_NOTICES):
            return {directory / name: target for name, target in stacks.DOTNET_NOTICES.items()}
    raise Failure("the .NET SDK in use doesn't provide LICENSE.txt and ThirdPartyNotices.txt")


def _python_notices() -> dict[Path, str]:
    """The licence of the Python a standalone program carries, from the Python in use."""
    candidates = [Path(sysconfig.get_path("stdlib")), Path(sys.base_prefix)]
    for directory in candidates:
        if all((directory / name).is_file() for name in stacks.PYTHON_NOTICES):
            return {directory / name: target for name, target in stacks.PYTHON_NOTICES.items()}
    raise Failure(f"the Python in use doesn't provide its licence (looked in {candidates})")


def _python_third_party_notices() -> str:
    """Notices for CPython and common libraries its standard library may carry.

    CPython's list is explicitly incomplete: supplement the omitted compression
    libraries. Project dependencies can require additional notices of their own.
    Fetches are part of the build, so a missing notice stops the release.
    """
    version = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info.releaselevel != "final":
        version += {"alpha": "a", "beta": "b", "candidate": "rc"}[sys.version_info.releaselevel]
        version += str(sys.version_info.serial)
    sources = (
        (
            "CPython and incorporated software",
            f"https://raw.githubusercontent.com/python/cpython/v{version}/Doc/license.rst",
        ),
        ("bzip2 / libbzip2", "https://raw.githubusercontent.com/libarchive/bzip2/bzip2-1.0.8/LICENSE"),
        (
            "XZ Utils / liblzma licensing overview",
            "https://raw.githubusercontent.com/tukaani-project/xz/v5.8.1/COPYING",
        ),
        ("liblzma (0BSD license)", "https://raw.githubusercontent.com/tukaani-project/xz/v5.8.1/COPYING.0BSD"),
        ("Zstandard / libzstd", "https://raw.githubusercontent.com/facebook/zstd/v1.5.7/LICENSE"),
        (
            "XZ Utils / older public-domain liblzma releases",
            "https://raw.githubusercontent.com/tukaani-project/xz/v5.2.5/COPYING",
        ),
        ("Zstandard / older libzstd releases", "https://raw.githubusercontent.com/facebook/zstd/v1.4.8/LICENSE"),
    )
    sections = [
        f"Notices for CPython {version} and common libraries its standard library may bundle.\n"
        "The libraries included depend on the build platform. XZ's command-line tools\n"
        "and scripts are not included by bundling liblzma. Additional project\n"
        "dependencies can require notices beyond those collected here.\n"
    ]
    for title, url in sources:
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                text = response.read().decode("utf-8")
        except (OSError, UnicodeError) as error:
            raise Failure(f"couldn't fetch the Python release's notice from {url}: {error}") from error
        if not text.strip():
            raise Failure(f"the Python release's notice from {url} is empty")
        sections.append(f"{title}\nSource: {url}\n\n{text.rstrip()}\n")
    return "\n".join(sections)


def _seal_macos(stage: Path, names: list[str]) -> None:
    """Ad-hoc sign any binary that isn't signed yet; never re-sign a signed one.

    Apple Silicon refuses to run unsigned code. Re-signing a binary that already
    carries a signature (such as a .NET single-file host) can break it, so only
    unsigned binaries are touched.
    """
    for name in names:
        binary = stage / name
        verified = subprocess.run(["codesign", "--verify", "--strict", str(binary)], capture_output=True)
        if verified.returncode != 0:
            run(["codesign", "--force", "--sign", "-", str(binary)])
            run(["codesign", "--verify", "--strict", str(binary)])


def source_date(root: Path) -> int:
    """Timestamp for archive entries: the commit's, so rebuilding gives the same bytes."""
    if os.environ.get("SOURCE_DATE_EPOCH"):
        return int(os.environ["SOURCE_DATE_EPOCH"])
    try:
        return int(output(["git", "log", "-1", "--format=%ct"], cwd=root))
    except Failure:
        return int(time.time())


def write_archive(stage: Path, modes: dict[str, int], archive: Path, mtime: int) -> None:
    names = sorted(modes)
    mtime = max(mtime, 315532800)  # zip can't store dates before 1980
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
            for name in names:
                path = stage / name
                link = path.is_symlink()
                info = zipfile.ZipInfo(name, date_time=time.gmtime(mtime)[:6])
                info.create_system = 3  # Unix, so unzip and Homebrew honour the mode
                info.external_attr = ((stat.S_IFLNK if link else stat.S_IFREG) | modes[name]) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                bundle.writestr(info, os.readlink(path) if link else path.read_bytes())
    else:
        with (
            open(archive, "wb") as raw,
            gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=mtime) as compressed,
            tarfile.open(fileobj=compressed, mode="w") as bundle,
        ):
            for name in names:
                path = stage / name
                info = tarfile.TarInfo(name)
                info.mode = modes[name]
                info.mtime = mtime
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                if path.is_symlink():
                    info.type = tarfile.SYMTYPE
                    info.linkname = os.readlink(path)
                    bundle.addfile(info)
                else:
                    info.size = path.stat().st_size
                    with open(path, "rb") as handle:
                        bundle.addfile(info, handle)


def extract(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as bundle:
            for info in bundle.infolist():
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    link = destination / info.filename
                    link.parent.mkdir(parents=True, exist_ok=True)
                    link.symlink_to(bundle.read(info).decode("utf-8"))
                    continue
                path = bundle.extract(info, destination)
                if mode & 0o777:
                    os.chmod(path, mode & 0o777)
    else:
        with tarfile.open(archive) as bundle:
            bundle.extractall(destination, filter="data")


# --- smoke ----------------------------------------------------------------


def smoke(root: Path, config: Config, target: str, version: str, dist: Path) -> None:
    release = config.release
    if release is None:
        raise Failure("this repo isn't published; there is nothing to smoke-test")
    archive = dist / stacks.archive_name(config.name, target)
    if not archive.is_file():
        raise Failure(f"{archive} doesn't exist")
    os_name = stacks.TARGETS[target]["os"]

    with tempfile.TemporaryDirectory(prefix="playbook-smoke-") as temp:
        payload = Path(temp) / "payload"
        extract(archive, payload)
        # A runtime folder's contents depend on the tool; running the program
        # below is what proves they're right.
        actual = sorted({p.relative_to(payload).parts[0] for p in payload.rglob("*") if p.is_file()})
        expected = sorted(expected_files(release, target) + stacks.runtime_folders(release, version))
        if actual != expected:
            raise Failure(f"{archive.name} holds the wrong files\n  expected: {expected}\n  actual:   {actual}")
        binaries = [payload / name for name in executable_names(release, target)]
        for binary in binaries:
            check_binary(binary, target)
        say(f"{archive.name}: files, CPU and linking are right")
        check_main_binary(binaries[0], config, version)
        if stacks.runtime_folders(release, version):
            check_found_through_a_link(binaries[0], config, version, Path(temp) / "links")

        groups = ["all"] + (["unix"] if os_name != "windows" else []) + [os_name]
        for group in groups:
            for command in release.smoke.get(group, []):
                filled = (
                    command.replace("{bin}", binaries[0].as_posix())
                    .replace("{dir}", payload.as_posix())
                    .replace("{version}", version)
                )
                say(f"smoke ({group}): {filled}")
                run([_bash(), "-c", filled], cwd=root)
    say(f"{archive.name} passed its smoke test")


def check_main_binary(binary: Path, config: Config, version: str) -> None:
    """The main binary reports the release's version and follows the command-line rules."""
    release = config.release
    assert release is not None
    reported = _run_binary([str(binary), *release.version_command])
    if release.version_output is not None:
        wanted = release.version_output.replace("{version}", version)
        if reported != wanted:
            raise Failure(f"{binary.name} reported {reported!r}; expected {wanted!r}")
    elif version not in reported:
        raise Failure(f"{binary.name} reported {reported!r}, without {version}")
    say(f"{binary.name} reports {reported!r}")

    # The tool goes by its binary's name, which can differ from the repo's.
    problems = command_line.check(binary, release.binaries[0], version, repo_description())
    if problems:
        raise Failure(f"{binary.name} breaks the playbook's command-line rules:\n  - " + "\n  - ".join(problems))
    say(f"{binary.name} follows the command-line rules")


def check_found_through_a_link(binary: Path, config: Config, version: str, links: Path) -> None:
    """A program started through a link in another folder still finds its runtime.

    That's how Homebrew and WinGet start it: both put a link on the PATH.
    """
    release = config.release
    assert release is not None
    links.mkdir()
    link = links / binary.name
    link.symlink_to(binary)
    reported = _run_binary([str(link), *release.version_command])
    if version not in reported:
        raise Failure(f"{binary.name} reported {reported!r} through a link, without {version}")
    say(f"{binary.name} finds its runtime through a link")


def repo_description() -> str:
    """The repo's GitHub description, which the tool's help must use."""
    description = gh("api", f"repos/{repository()}", "--jq", ".description")
    if not description:
        raise Failure("the repo has no GitHub description for the help to use")
    return description


def _run_binary(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise Failure(f"`{' '.join(command)}` exited {result.returncode}:\n{result.stdout}{result.stderr}")
    return result.stdout.strip()


def _bash() -> str:
    bash = shutil.which("bash")
    if not bash:
        raise Failure("bash is needed to run release.smoke commands")
    return bash


_PE_MACHINES = {"windows-x64": 0x8664, "windows-arm64": 0xAA64}
_ELF_MACHINES = {"linux-x64": 0x3E, "linux-arm64": 0xB7}
_MACHO_ARCHS = {"macos-arm64": "arm64", "macos-x64": "x86_64"}


def check_binary(binary: Path, target: str) -> None:
    """The binary is for the target's CPU and runs without anything a fresh machine lacks."""
    os_name = stacks.TARGETS[target]["os"]
    with open(binary, "rb") as handle:
        data = handle.read(4096)
        if os_name == "windows" and data[:2] == b"MZ":
            handle.seek(struct.unpack_from("<I", data, 0x3C)[0])
            header = handle.read(6)
    if os_name == "windows":
        if data[:2] != b"MZ":
            raise Failure(f"{binary.name} isn't a Windows executable")
        if header[:4] != b"PE\0\0":
            raise Failure(f"{binary.name} has no PE signature")
        machine = struct.unpack_from("<H", header, 4)[0]
        if machine != _PE_MACHINES[target]:
            raise Failure(f"{binary.name} is built for machine {machine:#06x}, not {target}")
    elif os_name == "linux":
        if data[:4] != b"\x7fELF":
            raise Failure(f"{binary.name} isn't a Linux executable")
        machine = struct.unpack_from("<H", data, 18)[0]
        if machine != _ELF_MACHINES[target]:
            raise Failure(f"{binary.name} is built for machine {machine:#x}, not {target}")
        # Only Linux can resolve a Linux binary's libraries; a NuGet package's
        # Linux binaries are checked from a Mac.
        if sys.platform.startswith("linux"):
            linked = subprocess.run(["ldd", str(binary)], capture_output=True, text=True)
            if "not found" in linked.stdout:
                raise Failure(f"{binary.name} needs libraries this system lacks:\n{linked.stdout}")
    else:
        archs = output(["lipo", "-archs", str(binary)]).split()
        if _MACHO_ARCHS[target] not in archs:
            raise Failure(f"{binary.name} contains {archs}, not {_MACHO_ARCHS[target]}")
        libraries = output(["otool", "-L", str(binary)])
        if re.search(r"/opt/homebrew/|/usr/local/(Cellar|opt)/", libraries):
            raise Failure(f"{binary.name} links to Homebrew paths, so it won't run elsewhere:\n{libraries}")
        output(["codesign", "--verify", "--strict", str(binary)])

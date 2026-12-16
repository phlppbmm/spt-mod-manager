"""Tests for ``sptmod.core.services.init_game_dir``.

Covers the initial commit content (whitelist + tracked profile, ignored
dummies absent), the ``Spt-Version`` trailer, refusing a second ``init`` on a
repo with commits, and reporting pre-existing mod content instead of
silently ignoring it.

CONTRACT CHANGE (spt-mod-manager init-deadlock fix): an undetectable SPT
version no longer falls back to ``UNKNOWN_SPT_VERSION``; ``init_game_dir``
now raises ``SptVersionUnknownError`` before writing anything, so the caller
can ask for a version and retry via the ``spt_version`` argument.
"""

import os
import shutil
from pathlib import Path

import pytest

from sptmod.core import services
from sptmod.core.errors import GitError, SptVersionUnknownError
from sptmod.core.game_dir import detect_layout
from sptmod.core.repo import Repo

# Paths the whitelist must keep out of every commit: the logs, caches and
# backups the game writes next to the files sptmod tracks.
_IGNORED_DUMMIES = {
    Path("SPT/user/logs/x.log"),
    Path("SPT/user/cache/entry.bin"),
    Path("SPT/user/certs/cert.pem"),
    Path("SPT/SPT_Data/cache/entry.bin"),
    Path("SPT/SPT_Data/database/logs/server.log"),
    Path("BepInEx/cache/chainloader.dat"),
    Path("Logs/launcher.log"),
    Path("EscapeFromTarkov_Data/foo"),
    Path("SPT/user/profiles/backups/old.json"),
}


def _write_file(path: Path) -> None:
    """Create ``path`` with placeholder content, including its parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"content")


def test_init_commits_whitelist_profile_and_program_files_only(fake_game_dir: Path) -> None:
    """init_game_dir commits .gitignore, the profile and the SPT program files.

    The initial commit includes exactly these files -- ``fake_game_dir``'s only
    program file is SPT/SPT_Data/configs/core.json -- and no ignored dummies or
    other tracked content.
    """
    result = services.init_game_dir(fake_game_dir)

    committed = {f.path for f in Repo(fake_game_dir).show_files(result.commit)}
    assert committed == {
        Path(".gitignore"),
        Path("SPT/user/profiles/abc.json"),
        Path("SPT/SPT_Data/configs/core.json"),
    }


def test_init_commits_the_spt_program_set(fake_game_dir: Path) -> None:
    """init_game_dir puts the SPT program set into the baseline commit.

    The executables, libraries and JSON files directly in the runtime directory
    and the whole SPT_Data tree are written before init and must all appear in
    the initial commit, so that a later SPT update is one commit and its
    rollback one revert.
    """
    program_files = [
        Path("SPT/SPT.Server.exe"),
        Path("SPT/SPT.Server.Linux"),
        Path("SPT/SPTarkov.Server.Core.dll"),
        Path("SPT/libargon2_sharp_core.so"),
        Path("SPT/sptLogger.json"),
        Path("SPT/SPTarkov.Common.xml"),
        Path("SPT/SPT_Data/checks.dat"),
        Path("SPT/SPT_Data/database/locales/en.json"),
    ]
    for relative in program_files:
        _write_file(fake_game_dir / relative)

    result = services.init_game_dir(fake_game_dir)

    committed = {f.path for f in Repo(fake_game_dir).show_files(result.commit)}
    assert set(program_files) <= committed


def test_init_ignored_dummies_are_absent_from_the_commit(fake_game_dir: Path) -> None:
    """init_game_dir excludes ignored paths from the initial commit.

    Logs, profile backups, game client data and the caches next to the program
    files do not appear in the commit.
    """
    for relative in _IGNORED_DUMMIES:
        _write_file(fake_game_dir / relative)

    result = services.init_game_dir(fake_game_dir)

    committed = {f.path for f in Repo(fake_game_dir).show_files(result.commit)}
    assert committed.isdisjoint(_IGNORED_DUMMIES)


def test_init_reports_the_spt_version_read_from_core_json(fake_game_dir: Path) -> None:
    """init_game_dir returns result.spt_version matching the version in core.json.

    The seeded core.json contains version "4.1.0" which is returned in the result.
    """
    result = services.init_game_dir(fake_game_dir)

    assert result.spt_version == "4.1.0"


def test_init_commit_subject_and_trailer_carry_the_spt_version(
    fake_game_dir: Path,
) -> None:
    """The commit subject and Spt-Version trailer encode the detected SPT version."""
    services.init_game_dir(fake_game_dir)

    commit = Repo(fake_game_dir).log()[0]
    assert commit.subject == "chore: clean SPT 4.1.0"
    assert commit.trailers.get("Spt-Version") == "4.1.0"


def test_init_raises_spt_version_unknown_and_leaves_no_git_when_core_json_is_missing(
    fake_game_dir: Path,
) -> None:
    """init_game_dir raises SptVersionUnknownError before creating .git when core.json is missing.

    After deleting SPT/SPT_Data/configs/core.json, init_game_dir raises
    SptVersionUnknownError and leaves no .git directory behind.
    """
    (fake_game_dir / "SPT" / "SPT_Data" / "configs" / "core.json").unlink()

    with pytest.raises(SptVersionUnknownError):
        services.init_game_dir(fake_game_dir)

    assert not (fake_game_dir / ".git").exists()


def test_init_with_an_explicit_spt_version_succeeds_when_core_json_is_missing(
    fake_game_dir: Path,
) -> None:
    """init_game_dir with spt_version parameter skips the core.json check.

    Passing spt_version="4.1.2" allows init to succeed even when core.json is
    missing, and the result includes the provided version.
    """
    (fake_game_dir / "SPT" / "SPT_Data" / "configs" / "core.json").unlink()

    result = services.init_game_dir(fake_game_dir, spt_version="4.1.2")

    assert result.spt_version == "4.1.2"
    commit = Repo(fake_game_dir).log()[0]
    assert commit.subject == "chore: clean SPT 4.1.2"
    assert commit.trailers.get("Spt-Version") == "4.1.2"


def test_init_returns_the_given_game_dir(fake_game_dir: Path) -> None:
    """init_game_dir returns result.game_dir matching the input path.

    The returned InitResult includes game_dir == fake_game_dir.
    """
    result = services.init_game_dir(fake_game_dir)

    assert result.game_dir == fake_game_dir


def test_init_on_clean_dir_reports_no_pre_existing_mods(fake_game_dir: Path) -> None:
    """init_game_dir returns pre_existing_mods=[] for a clean directory.

    A directory with no mod content returns an empty list.
    """
    result = services.init_game_dir(fake_game_dir)

    assert not result.pre_existing_mods


def test_init_twice_raises_git_error(fake_game_dir: Path) -> None:
    """Calling init_game_dir twice raises GitError.

    After a successful init, a second call to init_game_dir raises GitError
    because the repository already exists.
    """
    services.init_game_dir(fake_game_dir)

    with pytest.raises(GitError):
        services.init_game_dir(fake_game_dir)


def test_init_reports_pre_existing_mod_folder_and_loose_plugin(
    fake_game_dir: Path,
) -> None:
    """init_game_dir detects and reports pre-existing mod folders and DLL files.

    A mod folder (SPT/user/mods/OldServerMod with package.json) and a loose
    plugin DLL (BepInEx/plugins/OldPlugin.dll) are both reported in
    pre_existing_mods.
    """
    mod_dir = fake_game_dir / "SPT" / "user" / "mods" / "OldServerMod"
    mod_dir.mkdir(parents=True)
    (mod_dir / "package.json").write_text('{"name": "OldServerMod"}', encoding="utf-8")
    (mod_dir / "src.js").write_text("// old code", encoding="utf-8")
    (fake_game_dir / "BepInEx" / "plugins" / "OldPlugin.dll").write_bytes(b"old-dll")

    result = services.init_game_dir(fake_game_dir)

    assert set(result.pre_existing_mods) == {
        Path("SPT/user/mods/OldServerMod"),
        Path("BepInEx/plugins/OldPlugin.dll"),
    }


def test_init_with_pre_existing_mods_leaves_the_tree_dirty(
    fake_game_dir: Path,
) -> None:
    """init_game_dir leaves the repository dirty when pre-existing mods are detected.

    After installing a pre-existing mod folder, init creates a commit but
    leaves the repo dirty because the mod files remain untracked.
    """
    mod_dir = fake_game_dir / "SPT" / "user" / "mods" / "OldServerMod"
    mod_dir.mkdir(parents=True)
    (mod_dir / "package.json").write_text('{"name": "OldServerMod"}', encoding="utf-8")

    services.init_game_dir(fake_game_dir)

    assert Repo(fake_game_dir).is_clean() is False


def test_init_with_pre_existing_mods_does_not_commit_them(
    fake_game_dir: Path,
) -> None:
    """init_game_dir excludes pre-existing mods from the initial commit.

    A pre-existing mod folder's files do not appear in the first commit,
    even though the mod is reported in pre_existing_mods.
    """
    mod_dir = fake_game_dir / "SPT" / "user" / "mods" / "OldServerMod"
    mod_dir.mkdir(parents=True)
    (mod_dir / "package.json").write_text('{"name": "OldServerMod"}', encoding="utf-8")

    result = services.init_game_dir(fake_game_dir)

    committed = {f.path for f in Repo(fake_game_dir).show_files(result.commit)}
    assert Path("SPT/user/mods/OldServerMod/package.json") not in committed


def _git_that_cannot_record(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a git on ``PATH`` that does everything except making a commit."""
    folder.mkdir()
    stub = folder / "git"
    stub.write_text(
        '#!/bin/sh\nfor word in "$@"; do\n'
        '    case "$word" in commit|commit-tree) echo "fatal: refused by the test" >&2; exit 128;; esac\n'
        f'done\nexec {shutil.which("git")} "$@"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


def test_init_adopt_true_adopts_a_mod_without_usable_metadata(fake_game_dir: Path) -> None:
    """An empty package.json does not abort the setup: the mod goes by its folder name.

    The folder name and version 0.0.0 stand in for what the metadata lacks, so
    one odd mod costs the player neither the setup nor that mod.
    """
    mod_dir = fake_game_dir / "SPT" / "user" / "mods" / "BadMod"
    mod_dir.mkdir(parents=True)
    (mod_dir / "package.json").write_text("{}", encoding="utf-8")

    result = services.init_game_dir(fake_game_dir, adopt=True)

    assert [(mod.name, mod.version) for mod in result.adopted] == [("BadMod", "0.0.0")]
    assert [mod.name for mod in services.list_mods(fake_game_dir)] == ["BadMod"]


def test_init_rolls_back_the_created_repo_when_setup_fails(
    fake_game_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A setup that cannot record anything leaves neither .git nor .gitignore behind.

    git refuses every commit here, which is after the repository was created.
    Without the rollback the folder would stay half set up.
    """
    _git_that_cannot_record(tmp_path / "bin", monkeypatch)

    with pytest.raises(GitError):
        services.init_game_dir(fake_game_dir, adopt=True)

    assert not (fake_game_dir / ".git").exists()
    assert not (fake_game_dir / ".gitignore").exists()


def test_init_keeps_a_pre_existing_git_dir_it_did_not_create(
    fake_game_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository an interrupted init left behind survives another failed attempt.

    It has no commit yet, so init completes it instead of refusing. When that
    fails as well, the rollback removes only what this call created, and the
    next attempt still succeeds.
    """
    Repo.init(detect_layout(fake_game_dir))
    with monkeypatch.context() as broken:
        _git_that_cannot_record(tmp_path / "bin", broken)
        with pytest.raises(GitError):
            services.init_game_dir(fake_game_dir, adopt=True)

    assert (fake_game_dir / ".git").exists()
    assert services.init_game_dir(fake_game_dir).spt_version == "4.1.0"

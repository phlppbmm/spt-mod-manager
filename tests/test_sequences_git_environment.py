"""The player's own git settings and a mod's git files must not change anything.

Many players have git configured for other work, and mods are regularly
published with the ``.gitignore`` and ``.gitattributes`` of their source
repository. Each test runs a mod through its whole life under such conditions
and compares the bytes in the game folder with the bytes of the archive.

The ``excludes`` and ``display`` settings never did harm on their own; they guard
against regressions in how the folder is listed.
"""

from pathlib import Path

import pytest
import respx

from conftest import clean_repo_at
from fixture_types import ClientFactory
from game_sequences import MODS, PLUGINS, ForgeShelf, capture, managed_files, package_json
from sptmod.core import services

# Line endings of every kind, an ``$Id$`` git may expand, and bytes that are no
# text: what git's conversions would touch first.
FIRST = {
    f"{MODS}/CoolMod/unix.txt": b"one\ntwo\n",
    f"{MODS}/CoolMod/windows.txt": b"one\r\ntwo\r\n",
    f"{MODS}/CoolMod/mixed.txt": b"one\r\ntwo\nthree\r\n",
    f"{MODS}/CoolMod/id.txt": b"$Id$\n",
    f"{MODS}/CoolMod/logs/kept.log": b"shipped log\n",
    f"{PLUGINS}/CoolMod/cool.dll": b"MZ\x00\r\n\n\xff first",
}
SECOND = {
    **{path: content + b"more\n" for path, content in FIRST.items()},
    f"{MODS}/CoolMod/new.txt": b"new\r\nfile\n",
}


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that recommends whatever release a test published last."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


def _cool_files(root: Path) -> dict[str, bytes]:
    """Return every file of CoolMod that lies in the game folder."""
    return {path: entry[0] for path, entry in managed_files(root).items() if "CoolMod" in path}


def _assert_whole_life(forge: ForgeShelf, root: Path, extra: dict[str, bytes]) -> None:
    """Run CoolMod through its life and compare the folder with the archives.

    ``extra`` are files both releases ship besides the fixed ones. The folder
    is set up here, so the setup runs under the same conditions.
    """
    clean_repo_at(root)
    untouched = managed_files(root)
    first = {f"{MODS}/CoolMod/package.json": package_json("CoolMod", "1.0.0").encode(), **FIRST, **extra}
    second = {f"{MODS}/CoolMod/package.json": package_json("CoolMod", "2.0.0").encode(), **SECOND, **extra}

    forge.install(root, "CoolMod", "1.0.0", {**FIRST, **extra})
    assert _cool_files(root) == first
    services.disable_mod(root, "CoolMod")
    assert managed_files(root) == untouched
    services.enable_mod(root, "CoolMod")
    assert _cool_files(root) == first

    forge.upgrade(root, "CoolMod", "2.0.0", {**SECOND, **extra})
    assert _cool_files(root) == second
    services.disable_mod(root, "CoolMod")
    services.enable_mod(root, "CoolMod")
    assert _cool_files(root) == second
    report = services.status(root)
    assert (report.modified_mod_settings, report.manual_mods, report.other_modified) == ([], [], [])
    assert not capture(root).unrecorded

    services.remove_mod(root, "CoolMod")
    assert managed_files(root) == untouched


@pytest.mark.parametrize(
    "setting",
    [
        "[core]\n\tautocrlf = true\n",
        "[core]\n\tautocrlf = input\n\tsafecrlf = true\n",
        "[commit]\n\tgpgSign = true\n[tag]\n\tgpgSign = true\n[gpg]\n\tprogram = /bin/false\n",
        "[core]\n\thooksPath = {home}/hooks\n",
        "[core]\n\texcludesFile = {home}/excludes\n",
        "[core]\n\tattributesFile = {home}/attributes\n",
        "[log]\n\tshowRoot = false\n\tshowSignature = true\n[status]\n\tshowUntrackedFiles = no\n",
    ],
    ids=["auto-crlf", "crlf-to-lf", "signing", "hooks", "excludes", "attributes", "display"],
)
def test_the_players_git_settings_do_not_affect_a_mod(
    fake_game_dir: Path, shelf: ForgeShelf, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    """Install, update, disable, enable and remove work the same under each setting.

    The signing program and the hooks refuse everything, the excludes hide
    every file of the mod, and the attributes ask for other line endings.
    """
    home = tmp_path / "player"
    (home / "hooks").mkdir(parents=True)
    for hook in ("pre-commit", "commit-msg", "prepare-commit-msg", "post-checkout", "reference-transaction"):
        script = home / "hooks" / hook
        script.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        script.chmod(0o755)
    (home / "excludes").write_text("*.dll\n*.txt\n*.log\npackage.json\n", encoding="utf-8")
    (home / "attributes").write_text("* text eol=crlf ident\n", encoding="utf-8")
    config = home / "gitconfig"
    config.write_text(setting.format(home=home), encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))

    _assert_whole_life(shelf, fake_game_dir, {})


@pytest.mark.parametrize("variable", ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"])
def test_a_git_location_inherited_from_the_shell_is_ignored(
    fake_game_dir: Path, shelf: ForgeShelf, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    """Started from a git hook or alias, sptmod still works on the game folder only.

    git hands those variables to everything it starts. Following one would
    record the game folder in a foreign repository.
    """
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    monkeypatch.setenv(variable, str(foreign / "somewhere"))

    _assert_whole_life(shelf, fake_game_dir, {})

    assert not list(foreign.iterdir())


@pytest.mark.parametrize(
    ("name", "content"),
    [
        (".gitignore", b"*\n"),
        (".gitignore", b"*.dll\nlogs/\n*.txt\n"),
        (".gitattributes", b"* text eol=crlf\n"),
        (".gitattributes", b"* text=auto\n*.txt ident\n"),
        (".gitattributes", b"*.txt working-tree-encoding=UTF-16\n*.dll filter=lfs diff=lfs merge=lfs -text\n"),
    ],
    ids=["ignores-all", "ignores-some", "asks-for-crlf", "asks-for-ident", "asks-for-other-encoding"],
)
def test_git_files_a_mod_ships_hide_and_change_nothing(
    fake_game_dir: Path, shelf: ForgeShelf, name: str, content: bytes
) -> None:
    """Every file of the archive is installed, recorded and taken out unchanged.

    A hidden file would stay behind when the mod is removed, and a converted
    one would come back from disabling with other bytes than the mod shipped.
    """
    _assert_whole_life(shelf, fake_game_dir, {f"{MODS}/CoolMod/{name}": content})


def test_a_file_a_mod_ignores_is_still_seen_when_added_by_hand(
    fake_game_dir: Path, shelf: ForgeShelf
) -> None:
    """A mod folder copied in by hand with a ``.gitignore`` is offered for adoption whole.

    The folder's own rules would otherwise hide the files from the player, and
    adopting the mod would record only part of it.
    """
    clean_repo_at(fake_game_dir)
    shelf.install(fake_game_dir, "Neighbour", "1.0.0", {f"{MODS}/Neighbour/mod.js": "x"})
    manual = fake_game_dir / MODS / "ByHand"
    manual.mkdir()
    (manual / "package.json").write_text(package_json("ByHand", "1.0.0"), encoding="utf-8")
    (manual / ".gitignore").write_text("*.dll\n", encoding="utf-8")
    (manual / "hidden.dll").write_bytes(b"MZ")

    (found,) = services.status(fake_game_dir).manual_mods
    adopted = services.adopt_mod(fake_game_dir, manual)
    services.disable_mod(fake_game_dir, "ByHand")

    names = [".gitignore", "hidden.dll", "package.json"]
    assert sorted(path.name for path in found.files) == names
    assert sorted(path.name for path in adopted.files) == names
    assert not manual.exists()

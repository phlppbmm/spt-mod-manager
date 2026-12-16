"""What happens between a crash and the next thing the player does.

A plain import module, not a pytest plugin. ``build_game`` prepares one folder
for every test about recovering, ``settle`` plays the player who tries again
after being told something, and ``lose`` leaves a recorded piece of data the way
a power cut does: the name is there, the content is not.
"""

import dataclasses
import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from fixture_types import JsonDict, MakeArchive
from game_sequences import MODS, PLUGINS, ForgeShelf, GameState, capture, git, write_files
from introduction import is_plain, set_up
from sptmod.core import services
from sptmod.core.errors import ModFileWriteError, SptmodError

COOL_DLL = f"{PLUGINS}/CoolMod/cool.dll"
DROPPED = f"{MODS}/CoolMod/old/dropped.txt"
LOOSE = f"{PLUGINS}/Loose.dll"
SETTINGS = "BepInEx/config/cool.cfg"
NEW_PROFILE = "SPT/user/profiles/second.json"
FIRST = {f"{MODS}/CoolMod/mod.js": "code of 1.0.0", DROPPED: "only in 1.0.0", COOL_DLL: "MZ 1.0.0"}
SECOND = {
    f"{MODS}/CoolMod/mod.js": "code of 2.0.0",
    f"{MODS}/CoolMod/new/added.txt": "only in 2.0.0",
    COOL_DLL: "MZ 2.0.0",
}


def build_game(root: Path, shelf: ForgeShelf, make_archive: MakeArchive) -> Path:
    """Set the folder up, install three mods, play once and secure all of it.

    ``CoolMod`` has files on both sides and a newer release on the Forge,
    ``Loose`` is a single plugin outside any folder, and ``Neighbour`` is the
    mod the next operation disables.
    """
    set_up(root, adopt=False)
    shelf.install(root, "CoolMod", "1.0.0", FIRST)
    shelf.install(root, "Neighbour", "1.0.0", {f"{PLUGINS}/Neighbour/neighbour.dll": "MZ neighbour"})
    services.install_from_archive(root, make_archive({LOOSE: "MZ loose"}, "zip"), "Loose", "1.0.0")
    write_files(root, {SETTINGS: "first settings", NEW_PROFILE: '{"raids": 1}'})
    services.snapshot(root)
    shelf.publish("CoolMod", "2.0.0", SECOND)
    return root


def disable_neighbour(root: Path) -> None:
    """Do what the player does next."""
    services.disable_mod(root, "Neighbour")


def settle(root: Path, follow_up: Callable[[Path], object]) -> tuple[str, list[str]]:
    """Do the next thing, once more when the player was told something.

    Returns what the player was told, empty for nothing, and what is wrong
    with that: words nobody understands, a second attempt that fails too, or a
    history that cannot be read afterwards.
    """
    told, problems = _attempts(root, follow_up)
    try:
        services.history(root)
    except SptmodError as error:
        problems.append(f"the history is unreadable: {error}")
    return told, problems


def _attempts(root: Path, follow_up: Callable[[Path], object]) -> tuple[str, list[str]]:
    """Do the next thing and repeat it when it was refused with a message for the player."""
    try:
        follow_up(root)
    except ModFileWriteError as told:
        problems = [] if is_plain(str(told)) else [f"not worded for a player: {told}"]
        try:
            follow_up(root)
        except SptmodError as again:
            problems.append(f"the second attempt is blocked: {again}")
        return str(told), problems
    except SptmodError as error:
        return "", [f"the next operation is blocked: {error}"]
    return "", []


def is_kept(path: str) -> bool:
    """Return whether ``path`` is a file put aside, or lies in such a folder."""
    return any(part.endswith((".kept", ".kept2")) for part in Path(path).parts)


def without_kept(state: GameState) -> GameState:
    """Return ``state`` without the files that were put aside."""
    return dataclasses.replace(state, files={path: file for path, file in state.files.items() if not is_kept(path)})


def fail_at_the_last_moment(monkeypatch: pytest.MonkeyPatch, folder: Path, meanwhile: str) -> None:
    """Let git run the shell command ``meanwhile`` and fail where it makes a change the newest one.

    All files of the operation are in place then. ``$real`` is the git that works.
    """
    folder.mkdir()
    stub = folder / "git"
    stub.write_text(
        f'#!/bin/sh\nreal="{shutil.which("git")}"\ncase " $* " in\n'
        f'*" update-ref HEAD "*)\n    {meanwhile}\n    echo "fatal: refused by the test" >&2\n    exit 128\n    ;;\n'
        'esac\nexec "$real" "$@"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


def marker(root: Path) -> Path:
    """Return where the note about an unfinished operation lies."""
    return root / ".git/sptmod/operation.json"


def noted(root: Path) -> JsonDict:
    """Return what the note about the unfinished operation says."""
    note: JsonDict = json.loads(marker(root).read_text(encoding="utf-8"))
    return note


def lose(root: Path, name: str) -> None:
    """Empty the recorded piece of data ``name``, as a power cut leaves it.

    The file is made anew, because copies of a prepared folder share it.
    """
    number = git(root, "rev-parse", name).strip()
    piece = root / ".git/objects" / number[:2] / number[2:]
    piece.unlink()
    piece.touch()


def complete_state(root: Path) -> GameState:
    """Return what the player sees in the folder, files put aside left out."""
    return without_kept(capture(root))

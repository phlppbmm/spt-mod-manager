"""Going back to setup after mods covered each other, and after whatever else happened.

A file several mods shipped has a history of its own, and every layer of it has
to be gone after the return. The last test leaves the sequence to chance, with
fixed seeds, because most findings about the return were combinations nobody
had written down.
"""

import os
import random
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
import respx

from fixture_types import ClientFactory
from game_sequences import PLUGINS, Files, ForgeShelf, write_files
from introduced_game import (
    GOOD,
    LEFT_ALONE,
    PROFILES,
    SETTINGS,
    build_game,
    install_by_force,
    recorded_steps,
    set_up_partly,
)
from introduction import active_mods, return_to_setup
from modded_installations import CONFIGS, Entry, changed_by_setup, changes_between, everything, without
from sptmod.core import services
from sptmod.core.errors import SptmodError

pytestmark = pytest.mark.timeout(120)


@pytest.fixture
def game(tmp_path: Path) -> Path:
    """An untouched installation with two mods to adopt and one nobody adopts."""
    return build_game(tmp_path)


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that recommends whatever release a test published last."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


def _assert_every_mod_works(root: Path, before: dict[str, Entry], scratch: Path, did: str = "") -> None:
    """Disable, enable and remove every active mod in a copy of the folder.

    Each has to leave completely and to come back as it was at setup. ``did``
    says what happened before, for the message of a failure.
    """
    copy = shutil.copytree(root, scratch, symlinks=True)
    mods = {path: name for path, (name, _) in active_mods(copy).items()}
    for path, name in mods.items():
        services.disable_mod(copy, name)
        assert not changed_by_setup(without(before, path), copy), f"after disabling {name}; {did}"
        services.enable_mod(copy, name)
        assert not changed_by_setup(before, copy), f"after enabling {name}; {did}"
    for name in mods.values():
        services.remove_mod(copy, name, force=True)
    assert not changed_by_setup(without(before, *mods), copy), did


# --- V3: covered files --------------------------------------------------------


def _cover_twice(root: Path, work: Path) -> None:
    """Put two mods over the same file of an adopted one."""
    install_by_force(root, work, "First", {SETTINGS: "of First"})
    install_by_force(root, work, "Second", {SETTINGS: "of Second"})


def _cover_with_the_same_content(root: Path, work: Path) -> None:
    """Install a mod that ships a file exactly as the adopted one has it."""
    install_by_force(root, work, "First", {SETTINGS: "settings at setup"})


def _cover_a_mod_that_is_gone(root: Path, work: Path) -> None:
    """Take the adopted mod out, put another one into its place and adopt nothing."""
    services.remove_mod(root, "Good", force=True)
    install_by_force(root, work, "First", {SETTINGS: "of First"})


def _cover_each_other(root: Path, work: Path) -> None:
    """Let two later mods and a new release of the adopted one share a file."""
    _cover_twice(root, work)
    release = {SETTINGS: "of Good 2", f"{PLUGINS}/Plugin/plugin.dll": "MZ 2"}
    install_by_force(root, work, "Good", release, version="2.0.0")


def _cover_again_after_a_return(root: Path, work: Path) -> None:
    """Go back once already, then install a release that reaches into the other mod."""
    install_by_force(root, work, "Good", {f"{PLUGINS}/Good/extra.dll": "MZ"}, version="2.0.0")
    return_to_setup(root)
    install_by_force(root, work, "Good", {f"{PLUGINS}/Plugin/plugin.dll": "of Good 3"}, version="3.0.0")


@pytest.mark.parametrize(
    "cover",
    [
        _cover_twice,
        _cover_with_the_same_content,
        _cover_a_mod_that_is_gone,
        _cover_each_other,
        _cover_again_after_a_return,
    ],
)
def test_no_covered_file_is_left_behind_by_the_return(
    game: Path, tmp_path: Path, cover: Callable[[Path, Path], None]
) -> None:
    """After the return every mod can be switched and removed as right after setup.

    A mod that went must not come back through a file it had below another one.
    """
    before = everything(game)
    set_up_partly(game)
    listed = active_mods(game)
    cover(game, tmp_path)

    return_to_setup(game)

    assert not changed_by_setup(before, game)
    assert active_mods(game) == listed
    _assert_every_mod_works(game, before, tmp_path / "copy")


# --- everything together ------------------------------------------------------


class _Player:
    """Somebody who does one thing after the other with a folder, by the dice.

    A refusal is a fine answer as long as it changes nothing and is no raw
    failure of a tool.
    """

    def __init__(self, root: Path, forge: ForgeShelf, dice: random.Random) -> None:
        """Take over the folder at ``root`` that was just set up."""
        self._root = root
        self._forge = forge
        self._dice = dice
        self._count = 0
        self.did: list[str] = []

    def act(self) -> None:
        """Do one random thing and check that a refusal changed nothing."""
        self._count += 1
        action = self._dice.choice(
            [self._install_one, self._install_one, self._update, self._switch, self._switch, self._adopt, self._edit]
        )
        before = everything(self._root)
        try:
            action()
        except SptmodError as error:
            assert not re.match(r"git \S+ .*failed", str(error)), f"{error} after {self.did}"
            assert not changes_between(before, everything(self._root)), f"{error} after {self.did}"
            self.did.append("(refused)")

    def _files(self, name: str) -> Files:
        """Return a release of ``name`` that may reach into the folders of others."""
        shared = [SETTINGS, f"{GOOD}/mod.js", f"{PLUGINS}/Plugin/plugin.dll", f"{LEFT_ALONE}/left.dll"]
        files = {path: self._content() for path in self._dice.sample(shared, self._dice.randint(0, 2))}
        return {f"{PLUGINS}/{name}/{self._dice.choice('abc')}.dll": self._content(), **files}

    def _content(self) -> str:
        return self._dice.choice(["settings at setup", "MZ plugin", "MZ left", f"content {self._count}"])

    def _install_one(self) -> None:
        name, force = self._dice.choice(["One", "Two", "Good"]), self._dice.random() < 0.7
        self.did.append(f"install {name}{' by force' if force else ''}")
        self._forge.install(self._root, name, f"1.0.{self._count}", self._files(name), force=force)

    def _update(self) -> None:
        installed = [mod.name for mod in services.list_mods(self._root) if mod.forge_id]
        if installed:
            name = self._dice.choice(installed)
            self.did.append(f"update {name}")
            self._forge.publish(name, f"1.0.{self._count}", self._files(name))
            self._forge.update(self._root, name, force=self._dice.random() < 0.5)

    def _switch(self) -> None:
        mod = self._dice.choice(services.list_mods(self._root, include_all=True))
        operation = self._dice.choice(["disable", "disable", "enable", "enable", "remove"])
        self.did.append(f"{operation} {mod.name}")
        if operation == "disable":
            services.disable_mod(self._root, mod.name)
        elif operation == "enable":
            services.enable_mod(self._root, mod.name)
        else:
            services.remove_mod(self._root, mod.name, force=True)

    def _adopt(self) -> None:
        target = self._dice.choice([LEFT_ALONE, GOOD, f"{PLUGINS}/Plugin"])
        self.did.append(f"adopt {target}")
        services.adopt_mod(self._root, Path(target))

    def _edit(self) -> None:
        paths = [path for path, entry in everything(self._root).items() if entry[0] == "file" and "/user/" in path]
        path = self._dice.choice([*paths, f"{CONFIGS}/good.cfg", f"{PROFILES}/new.json"])
        self.did.append(f"edit {path}")
        if self._dice.random() < 0.2 and os.path.lexists(self._root / path):
            (self._root / path).unlink()
        else:
            write_files(self._root, {path: self._content()})


@pytest.mark.parametrize("seed", range(4))
def test_whatever_happened_the_return_restores_a_folder_that_works(
    game: Path, tmp_path: Path, shelf: ForgeShelf, seed: int
) -> None:
    """Dozens of random operations later the day of setup comes back exactly.

    After each return the files and the mod list are those of setup, a second
    return finds nothing to do, and every mod can be disabled, enabled and removed. The message of a failure lists
    what was done, and the seed repeats it.
    """
    before = everything(game)
    set_up_partly(game)
    listed = active_mods(game)
    player = _Player(game, shelf, random.Random(seed))

    for part in range(3):
        for _ in range(12):
            player.act()
        return_to_setup(game)
        player.did.append("return")
        history = recorded_steps(game)
        assert "nothing has changed" in return_to_setup(game).lower(), player.did
        assert recorded_steps(game) == history, player.did
        assert not changed_by_setup(before, game), player.did
        # A mod adopted since was there at setup too, so it stays adopted.
        assert {path: mod for path, mod in active_mods(game).items() if path != LEFT_ALONE} == listed, player.did
        _assert_every_mod_works(game, before, tmp_path / f"copy-{part}", "; ".join(player.did))

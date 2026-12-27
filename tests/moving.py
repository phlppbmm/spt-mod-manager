"""An old installation with mods and profiles, a new one of SPT 5, and the Forge between them.

A plain import module, not a pytest plugin; the fixtures are in
:mod:`fixtures_moving`.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from assembly_builder import client_dll
from game_sequences import write_files
from link_forge import FITS, LinkForge, Listing, adopt, plugin_files
from spt_installation import SERIES_5_0, Series, build_installation, start_spt5_once
from sptmod.core import services

NEW = SERIES_5_0
OLD = Series("SPT_Runtime", "4.1.7", "4.1.8", "4.1.9")
FITS_NEW = "^5.0.0"
PLAYED, STARTED, THIRD = "a1" * 12, "b2" * 12, "c3" * 12


def profile_text(nickname: str = "Nikita", version: str = "4.1.7 - ABCDEF") -> str:
    """Return a profile last used with ``version``, not formatted the way sptmod would write it."""
    return json.dumps(
        {
            "characters": {"pmc": {"Info": {"Nickname": nickname, "Level": 42, "Side": "Bear"}}},
            "spt": {"version": version},
        },
        indent="\t",
    )


@dataclass(frozen=True)
class Moving:
    """The two installations and the Forge; ``store`` is where moves are remembered by default."""

    old: Path
    new: Path
    forge: LinkForge
    series: Series
    store: Path

    def profile(self, root: Path, profile_id: str) -> Path:
        """Return the file of a profile in one of the installations."""
        return root / (NEW if root == self.new else self.series).runtime / "user/profiles" / f"{profile_id}.json"

    def write_profile(self, root: Path, profile_id: str, text: str) -> None:
        """Let the player have a profile."""
        write_files(root, {self.profile(root, profile_id).relative_to(root).as_posix(): text})

    def list_mod(
        self, mod_id: int, name: str, *versions: tuple[str, str], needs: Sequence[Listing] = ()
    ) -> Listing:
        """Publish a client mod in ``versions``, each with the SPT versions it is for."""
        listing = self.forge.list_mod(mod_id, name, guid=f"com.acme.{name.lower()}", needs=needs)
        for version, spt in versions:
            self.forge.publish(listing, version, mod_files(name, version), spt=spt)
        return listing

    def port(self, listing: Listing) -> None:
        """Publish a version of ``listing`` for the new SPT and let the player see it."""
        self.forge.publish(listing, "2.0.0", mod_files(listing.name, "2.0.0"), spt=FITS_NEW)
        self.sync()

    def play_with(self, *listings: Listing, is_linked: bool = True) -> None:
        """Put version 1.0.0 of every mod into the old installation."""
        self.sync()
        for listing in listings:
            adopt(self.old, mod_files(listing.name, "1.0.0"), version="1.0.0")
            if is_linked:
                self.forge.link(self.old, listing.name, listing)

    def sync(self) -> None:
        """Bring the cached mod list up to date."""
        self.forge.sync(self.new)

    def plan(self) -> services.MovePlan:
        """Ask what can be moved."""
        return services.plan_move(self.new, self.old, client=self.forge.client)

    def apply(
        self, *mods: Listing | int, profiles: tuple[str, ...] = (), replace: tuple[str, ...] = ()
    ) -> services.MoveResult:
        """Move ``mods`` and ``profiles``."""
        ids = [mod if isinstance(mod, int) else mod.mod_id for mod in mods]
        return services.apply_move(self.new, self.old, profiles, ids, replace, client=self.forge.client)

    def states(self) -> dict[str, str]:
        """Return the state of every mod of the plan by its names."""
        return {"+".join(mod.names): mod.state for mod in self.plan().mods}

    def waiting(self) -> dict[str, str]:
        """Return the state of every mod that is not in the new installation yet."""
        return {"+".join(mod.names): mod.state for mod in services.list_waiting_mods(self.new).mods}

    def mods(self) -> dict[str, str]:
        """Return the version of every active mod of the new installation."""
        return {mod.name: mod.version for mod in services.list_mods(self.new)}


BOTH = (("1.0.0", FITS), ("2.0.0", FITS_NEW))
ONLY_OLD = (("1.0.0", FITS),)


def mod_files(name: str, version: str) -> dict[str, str | bytes]:
    """Return the files of a client mod."""
    return plugin_files(name, client_dll(f"com.acme.{name.lower()}", name, version))


def set_up_old(root: Path, series: Series) -> Path:
    """Build an old installation with one profile and set it up."""
    build_installation(root, series)
    profiles = root / series.runtime / "user/profiles"
    (profiles / "abc.json").unlink()
    (profiles / f"{PLAYED}.json").write_text(profile_text(), encoding="utf-8")
    services.init_game_dir(root)
    return root


def set_up_new(root: Path) -> Path:
    """Build a new installation the way the official installer leaves it, start it once and set it up."""
    build_installation(root, NEW)
    (root / NEW.runtime / "user/profiles/abc.json").unlink()
    start_spt5_once(root)
    services.init_game_dir(root)
    return root

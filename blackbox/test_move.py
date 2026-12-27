"""Moving from a played SPT 4.1 installation into a new SPT 5.0 one.

The new installation is a folder as the official installer leaves it, set up
in sptmod. The mods of the old one are on the Forge in versions for either
SPT, but for one that has none for SPT 5 yet and one that is not there at all.
"""

import json
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import pytest

from blackbox.archives import ModBuild, client_mod, combined_mod, library, server_mod
from blackbox.client_files import ORIGINALS
from blackbox.conftest import Connect
from blackbox.driver import CliResult, RpcResult, RunningCall, Sptmod
from blackbox.errors import HarnessError
from blackbox.forge import FakeForge
from blackbox.forge_catalog import PublishedMod
from blackbox.game import DEFAULT_PROFILE_ID, GameFolder, build_game, game_client_files, spt_program_files
from blackbox.http_server import Fault
from blackbox.json_values import Json, as_list, as_object, as_text
from blackbox.layouts import SPT_41, SPT_50
from blackbox.live_game import assert_untouched, fingerprint
from blackbox.played_profiles import Content, played_profile
from blackbox.snapshot import Tree

_ITEMS = Content(0)
_SECOND_PROFILE_ID = "68a1f0c2d4e5b6a7c8d9e0f2"
_PROFILES = {
    DEFAULT_PROFILE_ID: played_profile("Nikita", DEFAULT_PROFILE_ID, _ITEMS),
    _SECOND_PROFILE_ID: played_profile("Zoë", _SECOND_PROFILE_ID),
}
_CONVERTED = played_profile("Nikita converted", DEFAULT_PROFILE_ID, _ITEMS)

_ARMORY = combined_mod("Armory", server_files=_ITEMS.database(), client_files={"old.bundle": b"for SPT 4"})
_ARMORY_5 = _ARMORY.evolve(
    "2.0.0",
    write={
        _ARMORY.server("Armory.Server.dll"): library("Armory server 2.0.0"),
        _ARMORY.client("Armory.dll"): library("Armory client 2.0.0"),
        _ARMORY.client("new.bundle"): b"for SPT 5",
    },
    drop=[_ARMORY.client("old.bundle")],
)
_LIBRARY, _LIBRARY_5 = server_mod("Library"), server_mod("Library", "2.0.0")
_MAPS, _MAPS_5 = server_mod("Maps"), server_mod("Maps", "2.0.0")
_RADAR, _RADAR_5 = client_mod("Radar"), client_mod("Radar", "2.0.0")
_HANDMADE = server_mod("Handmade")
_PORTED = (_ARMORY_5, _LIBRARY_5, _RADAR_5)

_SETTINGS = SPT_41.installed_path(_ARMORY.server("config/config.json"))

type Running = RunningCall[CliResult] | RunningCall[RpcResult]


@dataclass(frozen=True)
class Plan:
    """What a plan says: the state of every profile, and new version and state of every mod."""

    profiles: dict[str, str]
    mods: dict[str, tuple[str, str]]


@dataclass(frozen=True)
class Moved:
    """What a finished move reports; ``settings`` are the files the player has to redo."""

    profiles: set[str]
    kept: set[str]
    mods: set[tuple[str, str]]
    backups: list[str] = field(default_factory=list[str])
    settings: list[str] = field(default_factory=list[str])


class Move(Protocol):
    """The move from an old installation into the one ``new`` is bound to."""

    new: Sptmod

    def plan(self) -> Plan:
        """Ask what can be moved."""
        raise NotImplementedError

    def start(self, replace: Sequence[str] = ()) -> Running:
        """Start moving everything there is, replacing the profiles ``replace``."""
        raise NotImplementedError

    def run(self, replace: Sequence[str] = ()) -> Moved:
        """Move everything there is and return the report."""
        raise NotImplementedError

    def waiting(self) -> dict[str, str]:
        """Return the state of every mod that is not in the new installation yet."""
        raise NotImplementedError

    def restore_setup(self) -> None:
        """Go back to the state at setup in the new installation."""
        raise NotImplementedError


class CliMove:
    """The move as a player types it."""

    def __init__(self, new: Sptmod, source: Path) -> None:
        """Move from ``source`` into the game folder of ``new``."""
        self.new = new
        self._old = source

    def plan(self) -> Plan:
        """Run ``move plan``."""
        rows = _rows(self._output("move", "plan", str(self._old)))
        return Plan(
            {row[0]: row[4] for row in rows if row[0] in _PROFILES},
            {row[0]: (row[3], row[4]) for row in rows if row[0] not in _PROFILES},
        )

    def start(self, replace: Sequence[str] = ()) -> RunningCall[CliResult]:
        """Start ``move start``, with ``--yes`` or agreeing to every question."""
        options = [part for profile_id in replace for part in ("--replace-profile", profile_id)]
        if not replace:
            options.append("--yes")
        return self.new.start_cli("move", "start", str(self._old), *options, answers="y\n" * (len(replace) + 1))

    def run(self, replace: Sequence[str] = ()) -> Moved:
        """Run ``move start --yes`` to its end."""
        result = self.start(replace).wait()
        assert result.exit_code == 0, result.describe()

        def said(pattern: str) -> list[str]:
            return [str(match[1]) for match in re.finditer(rf"^{pattern}$", result.output, re.MULTILINE)]

        return Moved(
            profiles=set(said(r"moved profile (\S+)")),
            kept=set(said(r"left profile (\S+) alone, .*")),
            mods={(line.split()[0], line.split()[1]) for line in said(r"moved (\w+ [\d.]+)")},
            backups=said(r"kept a copy of the replaced profile in (\S+)"),
            settings=said(r"  (\S+)"),
        )

    def waiting(self) -> dict[str, str]:
        """Run ``move waiting``."""
        output = self._output("move", "waiting")
        rows = {row[0]: row[4] for row in _rows(output)}
        assert rows or "every mod of the old installation is here" in output, output
        return rows

    def restore_setup(self) -> None:
        """Run ``restore-setup --yes``."""
        self._output("restore-setup", "--yes")

    def _output(self, *arguments: str) -> str:
        result = self.new.cli(*arguments)
        assert result.exit_code == 0, result.describe()
        return result.output


class RpcMove:
    """The move as the desktop app calls it."""

    def __init__(self, new: Sptmod, source: Path) -> None:
        """Move from ``source`` into the game folder of ``new``."""
        self.new = new
        self._old = str(source)

    def plan(self) -> Plan:
        """Call ``plan_move``."""
        plan = self._document()
        profiles = [as_object(entry) for entry in as_list(plan["profiles"])]
        return Plan(
            {as_text(profile["profile_id"]): as_text(profile["state"]) for profile in profiles},
            {_name(mod): (as_text(mod["new_version"]), as_text(mod["state"])) for mod in _entries(plan)},
        )

    def start(self, replace: Sequence[str] = ()) -> RunningCall[RpcResult]:
        """Plan, then start ``apply_move`` with every profile and every mod that is ready."""
        ready: list[Json] = [mod["forge_id"] for mod in _entries(self._document()) if mod["state"] == "ready"]
        return self.new.start_rpc(
            "apply_move", source=self._old, profiles=list(_PROFILES), mods=ready, replace_profiles=list(replace)
        )

    def run(self, replace: Sequence[str] = ()) -> Moved:
        """Call ``apply_move`` and add the settings the plan has listed for what was moved."""
        settings = {_name(mod): _texts(mod["settings"]) for mod in _entries(self._document())}
        result = as_object(self.start(replace).wait().data)
        assert result["failed"] == [], result
        mods = {(as_text(mod["name"]), as_text(mod["version"])) for mod in _entries(result)}
        return Moved(
            profiles=set(_texts(result["profiles"])),
            kept=set(_texts(result["profiles_kept"])),
            mods=mods,
            backups=_texts(result["backups"]),
            settings=[file for name, _ in sorted(mods) for file in settings[name]],
        )

    def waiting(self) -> dict[str, str]:
        """Call ``list_waiting_mods``."""
        report = as_object(self.new.rpc("list_waiting_mods").data)
        assert report["source"] == self._old
        return {_name(mod): as_text(mod["state"]) for mod in _entries(report)}

    def restore_setup(self) -> None:
        """Call ``restore_setup``."""
        result = self.new.rpc("restore_setup")
        assert result.succeeded, result.describe()

    def _document(self) -> dict[str, Json]:
        return as_object(self.new.rpc("plan_move", source=self._old).data)


def _rows(output: str) -> list[list[str]]:
    """Return the cells of every table row in ``output``, the lines a long cell goes on in left out."""
    lines = [[cell.strip() for cell in line.split("│")[1:-1]] for line in output.splitlines()]
    return [cells for cells in lines if cells and cells[0]]


def _entries(document: dict[str, Json]) -> list[dict[str, Json]]:
    return [as_object(mod) for mod in as_list(document["mods"])]


def _name(mod: dict[str, Json]) -> str:
    return " + ".join(_texts(mod["names"]))


def _texts(value: Json) -> list[str]:
    return [as_text(entry) for entry in as_list(value)]


@pytest.fixture
def listings(forge: FakeForge) -> dict[str, PublishedMod]:
    """Publish four mods for SPT 4.1, and all but Maps for SPT 5.0 too; both of Armory need the Library.

    The new version of Radar has a second file, for SPT 4.0.
    """
    published: dict[str, PublishedMod] = {}
    for first, second in ((_LIBRARY, _LIBRARY_5), (_ARMORY, _ARMORY_5), (_MAPS, None), (_RADAR, _RADAR_5)):
        listing = published[first.name] = forge.publish_mod(first.name)
        for build, spt, needs in ((first, "~4.1.0", "^1.0.0"), (second, "~5.0.0", "^2.0.0")):
            if build is not None:
                needed = {"Library": needs} if first is _ARMORY else None
                others = {"~4.0.0": _RADAR.archive()} if build is _RADAR_5 else None
                forge.publish_version(
                    listing, build.version, build.archive(), spt=spt, needs=needed, older_builds=others
                )
    return published


@pytest.fixture
def old(tmp_path: Path, connect: Connect, listings: dict[str, PublishedMod]) -> Iterator[Sptmod]:
    """Return the played old installation; the scenario fails when it changed the smallest thing in it.

    The player has two profiles, a mod from somewhere else than the Forge and
    a changed setting of Armory.
    """
    sptmod = connect(build_game(tmp_path / "old", SPT_41))
    sptmod.arrange_rpc("sync_catalog")
    sptmod.arrange_rpc("init_game_dir")
    for name in ("Armory", "Maps", "Radar"):
        sptmod.arrange_rpc("install_mod", mod_id_or_name=listings[name].mod_id)
    sptmod.arrange_rpc("install_from_archive", archive=str(_HANDMADE.write_archive(tmp_path)))
    sptmod.game.write({f"{SPT_41.profiles}/{name}.json": content for name, content in _PROFILES.items()})
    sptmod.game.write({_SETTINGS: b'{"enabled": true, "multiplier": 3}'})
    if {line.name for line in sptmod.mods()} != {"Armory", "Handmade", "Library", "Maps", "Radar"}:
        raise HarnessError(f"the old installation is not as it should be: {sptmod.mods()}")
    before = fingerprint(sptmod.game.root)
    yield sptmod
    assert_untouched(sptmod.game.root, before)


@pytest.fixture(params=[pytest.param(CliMove, id="cli"), pytest.param(RpcMove, id="rpc")])
def move(request: pytest.FixtureRequest, tmp_path: Path, connect: Connect, old: Sptmod) -> Move:
    """Return the move from the old installation into a new one that was never started."""
    game = GameFolder(tmp_path / "new", SPT_50)
    game.write(spt_program_files(SPT_50), executable=[f"{SPT_50.runtime}/SPT.Server.Linux"])
    game.write(game_client_files(SPT_50) | ORIGINALS)
    new = connect(game)
    new.arrange_rpc("init_game_dir")
    factory: Callable[[Sptmod, Path], Move] = request.param
    return factory(new, old.game.root)


def _with_profiles(tree: Tree, profiles: Mapping[str, bytes]) -> Tree:
    return tree.with_files({f"{SPT_50.profiles}/{name}.json": content for name, content in profiles.items()})


def _with_launcher_settings(tree: Tree, game: GameFolder) -> Tree:
    """Return ``tree`` with the settings of the SPT launcher, once they are the old ones for the new folder."""
    name = f"{SPT_50.runtime}/user/Launcher/LauncherSettings.json"
    content = game.path(name).read_bytes()
    settings = {"Server": {"Url": "https://127.0.0.1:6969"}, "GamePath": str(game.root)}
    assert json.loads(content) == {**settings, "EnableGamePath": False}
    return tree.with_files({name: content})


def _with_mods(tree: Tree, *mods: ModBuild) -> Tree:
    for mod in mods:
        tree = tree.with_files(mod.installed(SPT_50), executable=mod.programs(SPT_50))
    return tree


def _lines(*mods: ModBuild, state: str = "installed") -> list[tuple[str, str, str]]:
    return [(mod.name, mod.version, state) for mod in mods]


def test_a_whole_move_and_the_way_back(move: Move) -> None:
    """Plan, move everything and go back to the state at setup.

    The new installation gets the profiles byte for byte and nothing but the
    SPT 5.0 files of the mods that have them; the others are waiting, and the
    changed setting is named. Going back leaves the folder of the setup,
    the settings of the SPT launcher, which sptmod does not manage, and copies
    of the profiles in the backups folder.
    """
    empty = move.new.game.tree()

    plan = move.plan()

    assert plan.profiles == dict.fromkeys(_PROFILES, "ready")
    assert plan.mods == {
        "Armory": ("2.0.0", "ready"),
        "Handmade": ("", "unlinked"),
        "Library": ("2.0.0", "ready"),
        "Maps": ("", "waiting"),
        "Radar": ("2.0.0", "ready"),
    }
    move.new.check(empty, [], exact_modes=True)

    moved = move.run()

    assert moved == Moved(
        profiles=set(_PROFILES), kept=set(), mods={(mod.name, mod.version) for mod in _PORTED}, settings=[_SETTINGS]
    )
    started = _with_launcher_settings(empty, move.new.game)
    move.new.check(_with_mods(_with_profiles(started, _PROFILES), *_PORTED), _lines(*_PORTED))
    assert move.waiting() == {"Handmade": "unlinked", "Maps": "waiting"}

    move.restore_setup()

    (backups,) = move.new.game.path(f"{SPT_50.profiles}/backups").iterdir()
    folder = backups.relative_to(move.new.game.root).as_posix()
    copies = {f"{folder}/{name}.json": content for name, content in _PROFILES.items()}
    move.new.check(started.with_files(copies), _lines(*_PORTED, state="removed"))


@pytest.mark.parametrize(
    "name", [pytest.param("Armory", id="before-the-first-mod"), pytest.param("Radar", id="before-the-last-mod")]
)
def test_killed_while_a_mod_is_downloaded(
    move: Move, forge: FakeForge, listings: dict[str, PublishedMod], name: str
) -> None:
    """Kill the move while a mod is arriving and move again.

    The profiles are there by then. The same command reaches the state of a
    move nobody interrupted, and reports all of it as moved.
    """
    empty = move.new.game.tree()
    path = listings[name].versions[-1].file_path
    download = forge.inject(path, Fault(hold_after=100))
    call = move.start()
    download.wait_until_held()

    call.kill()
    forge.heal(path)

    interrupted = move.new.game.tree().below(SPT_50.profiles)
    assert not _with_profiles(Tree({}), _PROFILES).differences(interrupted)
    moved = move.run()
    assert (moved.profiles, moved.kept) == (set(_PROFILES), set())
    started = _with_launcher_settings(empty, move.new.game)
    move.new.check(_with_mods(_with_profiles(started, _PROFILES), *_PORTED), _lines(*_PORTED))
    assert move.waiting() == {"Handmade": "unlinked", "Maps": "waiting"}


def test_a_second_move_once_the_waiting_mod_is_ported(
    move: Move, tmp_path: Path, forge: FakeForge, listings: dict[str, PublishedMod]
) -> None:
    """Move, let the server convert a profile and the author port the waiting mod, then move twice more.

    The first one installs the mod and leaves the converted profile alone. The
    second one is told to replace it and keeps a copy in the backups folder.
    The mod without a link is installed by hand, so in the end nothing waits.
    """
    empty = move.new.game.tree()
    move.run()
    started = _with_launcher_settings(empty, move.new.game)
    move.new.arrange_rpc("install_from_archive", archive=str(_HANDMADE.write_archive(tmp_path)))
    assert move.waiting() == {"Maps": "waiting"}
    move.new.game.write({f"{SPT_50.profiles}/{DEFAULT_PROFILE_ID}.json": _CONVERTED})
    forge.publish_version(listings["Maps"], "2.0.0", _MAPS_5.archive(), spt="~5.0.0")
    move.new.arrange_rpc("sync_catalog")
    assert move.waiting() == {"Maps": "ready"}
    plan = move.plan()
    assert plan.profiles == {DEFAULT_PROFILE_ID: "there", _SECOND_PROFILE_ID: "same"}
    assert plan.mods["Maps"] == ("2.0.0", "ready")

    second = move.run()

    mods = (*_PORTED, _HANDMADE, _MAPS_5)
    assert (second.kept, second.backups) == ({DEFAULT_PROFILE_ID}, [])
    assert ("Maps", "2.0.0") in second.mods
    converted = _with_profiles(started, {**_PROFILES, DEFAULT_PROFILE_ID: _CONVERTED})
    move.new.check(_with_mods(converted, *mods), _lines(*mods))
    assert not move.waiting()

    third = move.run(replace=[DEFAULT_PROFILE_ID])

    assert (third.profiles, third.kept) == (set(_PROFILES), set())
    (backup,) = third.backups
    assert backup.startswith(f"{SPT_50.profiles}/backups/")
    replaced = _with_profiles(started, _PROFILES).with_files({backup: _CONVERTED})
    move.new.check(_with_mods(replaced, *mods), _lines(*mods))

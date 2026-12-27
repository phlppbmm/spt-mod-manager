"""Changing the SPT version of a played, modded game, and going back again."""

import re
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from blackbox.archives import client_mod, combined_mod, server_mod, zip_archive
from blackbox.conftest import Connect
from blackbox.driver import Sptmod
from blackbox.forge import FakeForge
from blackbox.game import build_game, profile_document
from blackbox.http_server import Fault
from blackbox.json_values import Json, as_list, as_object, as_text
from blackbox.layouts import CONFIG_ROOT, SPT_40, SPT_41, SPT_50
from blackbox.operations import CliOperations, Operations, RpcOperations
from blackbox.snapshot import Tree
from blackbox.spt_releases import (
    NOTHING_TO_UNDO,
    downgrade,
    other_version,
    programs,
    publish,
    release_archive,
    undo,
    update,
    with_version,
)

_MODS = [("BigMap", "1.4.0", "installed"), ("Looter", "3.0.0", "installed"), ("Realism", "2.1.0", "disabled")]

# Nothing is older than the first release of a series, so SPT 5 is one further here.
_SPT_50_PATCHED = replace(SPT_50, spt_version=other_version(SPT_50, 1))
_games_with_an_older_release = pytest.mark.parametrize(
    "game",
    [
        pytest.param(SPT_40, id="spt-4.0"),
        pytest.param(SPT_41, id="spt-4.1"),
        pytest.param(_SPT_50_PATCHED, id="spt-5.0"),
    ],
    indirect=True,
)


@dataclass(frozen=True)
class Played:
    """A modded game after a session, with changes sptmod has not recorded yet."""

    operations: Operations
    tree: Tree

    @property
    def installed(self) -> str:
        """The SPT version the game was built with."""
        return self.operations.sptmod.game.layout.spt_version

    def check(self, version: str, tree: Tree | None = None) -> None:
        """Assert that SPT is ``version`` and everything else is as after the session."""
        sptmod = self.operations.sptmod
        expected = with_version(tree or self.tree, sptmod.game.layout, self.installed, version)
        sptmod.check(expected, _MODS)
        assert _reported_version(sptmod) == version


def _reported_version(sptmod: Sptmod) -> Json:
    return as_object(sptmod.rpc("status").data)["spt_version"]


@pytest.fixture
def played(managed: Operations, tmp_path: Path) -> Played:
    """Install three mods, disable one, then play: settings, profile, caches and logs change."""
    game = managed.sptmod.game
    combined = combined_mod("BigMap", "1.4.0", client_files={"map.bundle": b"UnityFS"})
    managed.install_archive(combined.write_archive(tmp_path)).arranged()
    managed.install_archive(client_mod("Looter").write_archive(tmp_path), version="3.0.0").arranged()
    managed.install_archive(server_mod("Realism", "2.1.0").write_archive(tmp_path)).arranged()
    managed.disable("Realism").arranged()
    static = f"{game.layout.runtime}/SPT_Data"
    game.write(
        {
            game.layout.installed_path(combined.server("config/config.json")): b'{\r\n  "enabled": false\r\n}\r\n',
            f"{CONFIG_ROOT}/BepInEx.cfg": b"[Caching]\r\nEnableAssemblyCache = false\r\n",
            f"{CONFIG_ROOT}/com.looter.cfg": b"Range = 42\n",
            f"{static}/cache/compiled.bin": b"\x00cache",
            f"{static}/database/logs/server.log": b"log\n",
        }
    )
    game.write_profile(profile_document("Никита"))
    return Played(managed, game.tree())


def test_updates_are_undone_one_by_one(played: Played, forge: FakeForge) -> None:
    """Update SPT twice, play in between, then undo until nothing is left.

    Each release changes, adds and drops program files and ships configs,
    profiles, caches, logs and mods of its own. After every step exactly the
    program files of that version are in place, the player's files and mods are
    untouched, and the last undo is refused without changing anything.
    """
    operations, game = played.operations, played.operations.sptmod.game
    first, second = other_version(game.layout, 1), other_version(game.layout, 2)
    publish(forge, game.layout, first)
    publish(forge, game.layout, second)

    update(operations, first).expect_success()
    played.check(first)

    game.write_profile(profile_document("Leveled"))
    profile = game.tree().below(game.layout.profiles)
    after_playing = Tree({**played.tree.entries, **profile.entries})

    update(operations, second).expect_success()
    played.check(second, after_playing)
    undo(operations).expect_success()
    played.check(first, after_playing)
    undo(operations).expect_success()
    played.check(played.installed, after_playing)
    undo(operations).expect_refusal(NOTHING_TO_UNDO)
    played.check(played.installed, after_playing)


@pytest.mark.parametrize(
    "managed",
    [
        pytest.param((CliOperations, SPT_40), id="cli-on-spt-4.0"),
        pytest.param((RpcOperations, SPT_41), id="rpc-on-spt-4.1"),
        pytest.param((RpcOperations, _SPT_50_PATCHED), id="rpc-on-spt-5.0"),
    ],
    indirect=True,
)
def test_a_downgrade_is_a_change_like_any_other(played: Played, forge: FakeForge) -> None:
    """Go to an older release by download, undo that, and go there once more.

    The undo has to bring back the newer files, and an undone change must not
    stand in the way of making it again and undoing it again.
    """
    operations = played.operations
    older = other_version(operations.sptmod.game.layout, -1)
    publish(forge, operations.sptmod.game.layout, older)

    for _ in range(2):
        downgrade(operations, older).expect_success()
        played.check(older)
        undo(operations).expect_success()
        played.check(played.installed)


def test_mods_stay_usable_across_a_change(played: Played, forge: FakeForge) -> None:
    """Remove one mod and enable another between an update and its undo.

    The undo is about SPT only: it must neither bring the removed mod back nor
    take the enabled one away.
    """
    operations, layout = played.operations, played.operations.sptmod.game.layout
    newer = other_version(layout, 1)
    publish(forge, layout, newer)
    update(operations, newer).arranged()
    operations.remove("Looter").arranged()
    operations.enable("Realism").arranged()

    undo(operations).expect_success()

    realism = server_mod("Realism", "2.1.0")
    expected = played.tree.without(["BepInEx/plugins/Looter"]).with_files(realism.installed(layout))
    operations.sptmod.check(
        expected, [("BigMap", "1.4.0", "installed"), ("Looter", "3.0.0", "removed"), ("Realism", "2.1.0", "enabled")]
    )


def test_a_release_naming_the_newer_server_folder_fits_the_older_layout(
    tmp_path: Path, connect: Connect, forge: FakeForge
) -> None:
    """Update a 4.0 game with a release whose server folder is called ``SPT_Runtime``.

    The files belong into the server folder the game really has; a second
    server folder next to it would leave two half installations.
    """
    sptmod = connect(build_game(tmp_path / "game", SPT_40))
    sptmod.arrange_rpc("init_game_dir")
    before = sptmod.game.tree()
    newer = other_version(SPT_40, 1)
    renamed = {path.replace("SPT/", "SPT_Runtime/", 1): content for path, content in programs(SPT_40, newer).items()}
    forge.publish_release(newer, SPT_40.client_build, zip_archive(renamed))

    update(CliOperations(sptmod), newer).expect_success()

    sptmod.check(with_version(before, SPT_40, SPT_40.spt_version, newer), [])


@_games_with_an_older_release
def test_the_release_in_place_is_left_alone(sptmod: Sptmod, forge: FakeForge) -> None:
    """Apply the installed release, and ask the command line for a wrong direction.

    Neither way of installing the same version again changes a whole
    installation or leaves something to undo. The command line refuses to
    update to an older version, to downgrade to a newer one, and to change
    anything when nobody can confirm.
    """
    layout = sptmod.game.layout
    sptmod.arrange_rpc("init_game_dir")
    before = sptmod.game.tree()
    older, newer = other_version(layout, -1), other_version(layout, 1)
    archive = release_archive(layout, layout.spt_version)
    forge.publish_release(layout.spt_version, layout.client_build, archive)
    publish(forge, layout, older)
    publish(forge, layout, newer)

    applied = as_object(sptmod.rpc("apply_spt_release", version=layout.spt_version).data)
    assert (applied["version"], applied["files"]) == (layout.spt_version, [])
    assert sptmod.rpc("revert_spt_update").error.code == NOTHING_TO_UNDO.rpc_code

    again = sptmod.cli("spt", "update", layout.spt_version, "--yes")
    assert again.exit_code == 0, again.describe()
    assert sptmod.rpc("revert_spt_update").error.code == NOTHING_TO_UNDO.rpc_code

    for command, version, code in [
        ("update", older, 2),
        ("downgrade", newer, 2),
        ("update", newer, 1),
    ]:
        options = [] if code == 1 else ["--yes"]
        refused = sptmod.cli("spt", command, version, *options)
        assert refused.exit_code == code, refused.describe()
    sptmod.check(before, [], exact_modes=True)


def _summary(listing: dict[str, Json]) -> list[tuple[Json, ...]]:
    """Return the listed releases as version, build, download, installed and newer."""
    fields = ("version", "client_build", "downloadable", "installed", "newer")
    return [tuple(as_object(entry)[name] for name in fields) for entry in as_list(listing["releases"])]


@_games_with_an_older_release
def test_the_release_list(sptmod: Sptmod, forge: FakeForge) -> None:
    """List the releases through RPC and CLI, refresh, and list with the source down.

    Only the installed series is listed, newest first, with what the player
    needs to choose. The source is asked once and then only on refresh, and a
    failing source leaves the stored list and the facts about the game on show.
    """
    layout = sptmod.game.layout
    build = layout.client_build
    sptmod.arrange_rpc("init_game_dir")
    before = sptmod.game.tree()
    older, first, second = (other_version(layout, patches) for patches in (-1, 1, 2))
    publish(forge, layout, first)
    forge.publish_release(older, "39999", b"", downloadable=False)
    forge.publish_release(layout.spt_version, build, b"x")
    forge.publish_release("3.11.4", "35392", b"x")
    forge.publish_release("4.2.0", "45000", b"x")
    source = urlsplit(forge.releases_url).path
    rows = [
        (first, build, True, False, True),
        (layout.spt_version, build, True, True, False),
        (older, "39999", False, False, False),
    ]

    listing = as_object(sptmod.rpc("list_spt_releases").data)
    assert _summary(listing) == rows
    assert (listing["current_version"], listing["client_build"]) == (layout.spt_version, build)
    assert (listing["latest"], listing["source_ok"], listing["notice"]) == (first, True, "")

    publish(forge, layout, second)
    table = sptmod.cli("spt", "list")
    assert table.exit_code == 0, table.describe()
    lines = [set(re.findall(r"[\w.]+", line)) for line in table.output.splitlines()]
    for version, client_build, state, download in [
        (first, build, "newer", "yes"),
        (layout.spt_version, build, "installed", "yes"),
        (older, "39999", "older", "no"),
    ]:
        assert any({version, client_build, state, download} <= line for line in lines), table.describe()
    assert second not in table.output
    assert forge.paths().count(source) == 1

    refreshed = as_object(sptmod.rpc("list_spt_releases", refresh=True).data)
    assert _summary(refreshed) == [(second, build, True, False, True), *rows]

    forge.inject(source, Fault(status=503))
    stored = as_object(sptmod.rpc("list_spt_releases", refresh=True).data)
    assert _summary(stored) == _summary(refreshed)
    assert stored["source_ok"] is False
    assert as_text(stored["notice"])
    sptmod.check(before, [], exact_modes=True)


def test_a_change_made_outside_sptmod_can_be_undone(played: Played) -> None:
    """Let the official installer change SPT, do something in sptmod, then undo.

    The next operation records the new program files, so they count as an SPT
    change the player can go back from.
    """
    operations, game = played.operations, played.operations.sptmod.game
    newer = other_version(game.layout, 1)
    old, new = programs(game.layout, played.installed), programs(game.layout, newer)
    for path in old.keys() - new.keys():
        game.path(path).unlink()
    game.write(new, executable=[f"{game.layout.runtime}/SPT.Server.Linux"])
    operations.enable("Realism").arranged()
    operations.disable("Realism").arranged()
    played.check(newer)

    undo(operations).expect_success()

    played.check(played.installed)

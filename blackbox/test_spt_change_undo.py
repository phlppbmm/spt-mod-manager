"""Undoing an SPT change where there is none, or where it is hard to tell."""

from pathlib import Path

import pytest

from blackbox.archives import server_mod
from blackbox.driver import Sptmod
from blackbox.forge import FakeForge
from blackbox.known_bugs import known_bug
from blackbox.layouts import SPT_40
from blackbox.older_setup import WITHOUT_LOADER, WITHOUT_PROGRAMS, OlderVersion, record_untracked_programs, set_up
from blackbox.operations import CliOperations, Operations, RpcOperations
from blackbox.snapshot import assert_same_tree
from blackbox.spt_releases import (
    NOTHING_TO_UNDO,
    other_version,
    programs,
    publish,
    undo,
    update,
    with_version,
)


@pytest.fixture(
    params=[
        pytest.param(WITHOUT_PROGRAMS, id="nothing-of-spt-tracked"),
        pytest.param(WITHOUT_LOADER, id="client-loader-not-tracked"),
    ]
)
def older(request: pytest.FixtureRequest, sptmod: Sptmod) -> Operations:
    """Return the operations on a game set up by an older sptmod, the CLI on 4.0 and RPC on 4.1."""
    version: OlderVersion = request.param
    set_up(sptmod, version)
    return CliOperations(sptmod) if sptmod.game.layout == SPT_40 else RpcOperations(sptmod)


def test_undo_without_any_change_is_refused(managed: Operations, tmp_path: Path) -> None:
    """Install a mod, change a profile and undo although SPT never changed.

    The refusal may record the profile, but neither the mod nor any other
    file may go.
    """
    sptmod = managed.sptmod
    managed.install_archive(server_mod("Realism").write_archive(tmp_path)).arranged()
    before = sptmod.game.tree()

    undo(managed).expect_refusal(NOTHING_TO_UNDO)

    sptmod.check(before, [("Realism", "1.0.0", "installed")], exact_modes=True)


def test_undo_right_after_an_older_setup_is_refused(older: Operations) -> None:
    """Undo as the very first thing in a folder an older sptmod has set up.

    There has never been an SPT change, so nothing may happen to the files.
    Whether the program files are recorded by then is left open.
    """
    before = older.sptmod.game.tree()

    undo(older).expect_refusal(NOTHING_TO_UNDO)

    assert_same_tree(before, older.sptmod.game.tree(), exact_modes=True)
    assert older.sptmod.mods() == []


@known_bug("d6g", "undo deletes the program files the older version did not track and reports success")
def test_undo_after_an_older_setup_never_deletes_spt(older: Operations, tmp_path: Path) -> None:
    """Install a mod in a folder an older sptmod has set up, then undo.

    Installing records the program files for the first time. That is no SPT
    change, so there is nothing to undo, and above all SPT must stay.
    """
    sptmod = older.sptmod
    older.install_archive(server_mod("Realism").write_archive(tmp_path)).arranged()
    before = sptmod.game.tree()

    attempt = undo(older)

    sptmod.check(before, [("Realism", "1.0.0", "installed")])
    attempt.expect_refusal(NOTHING_TO_UNDO)


def test_an_update_after_an_older_setup_can_be_undone(older: Operations, forge: FakeForge) -> None:
    """Update SPT as the first operation after an older setup, then undo it.

    The undo reaches exactly the release that was there before the update,
    including the files the older version had never tracked.
    """
    sptmod = older.sptmod
    layout = sptmod.game.layout
    before = sptmod.game.tree()
    newer = other_version(layout, 1)
    publish(forge, layout, newer)

    update(older, newer).expect_success()
    sptmod.check(with_version(before, layout, layout.spt_version, newer), [])
    undo(older).expect_success()
    sptmod.check(before, [])


@known_bug("d6g", "the second undo deletes the program files the older version did not track")
def test_a_second_undo_after_an_older_setup_never_deletes_spt(older: Operations, forge: FakeForge) -> None:
    """Undo once more after the only update since an older setup was undone.

    A player who clicks twice must end up with the release they started with.
    """
    sptmod = older.sptmod
    newer = other_version(sptmod.game.layout, 1)
    publish(forge, sptmod.game.layout, newer)
    before = sptmod.game.tree()
    update(older, newer).arranged()
    undo(older).arranged()

    attempt = undo(older)

    sptmod.check(before, [])
    attempt.expect_refusal(NOTHING_TO_UNDO)


@pytest.fixture
def recorded(older: Operations) -> Operations:
    """Return the operations on a game whose program files an older sptmod has recorded since."""
    record_untracked_programs(older.sptmod)
    return older


@known_bug("d6g", "undo takes the recording of the program files for an SPT change and deletes them")
def test_undo_never_takes_back_the_recording_of_spt(recorded: Operations, tmp_path: Path) -> None:
    """Undo where an older sptmod has already recorded the program files.

    Such folders exist, whatever a newer sptmod does differently. The
    recording looks like an SPT change made outside sptmod, but it only adds
    what was there before, so there is nothing to undo and SPT must stay.
    """
    sptmod = recorded.sptmod
    recorded.install_archive(server_mod("Realism").write_archive(tmp_path)).arranged()
    before = sptmod.game.tree()

    attempt = undo(recorded)

    sptmod.check(before, [("Realism", "1.0.0", "installed")])
    attempt.expect_refusal(NOTHING_TO_UNDO)


def test_an_update_on_top_of_the_recording_can_be_undone(recorded: Operations, forge: FakeForge) -> None:
    """Update SPT where an older sptmod has already recorded the program files, then undo it.

    Leaving the recording alone must not cost the undo of a real change.
    """
    sptmod = recorded.sptmod
    layout = sptmod.game.layout
    before = sptmod.game.tree()
    newer = other_version(layout, 1)
    publish(forge, layout, newer)

    update(recorded, newer).expect_success()
    sptmod.check(with_version(before, layout, layout.spt_version, newer), [])
    undo(recorded).expect_success()
    sptmod.check(before, [])


@known_bug("d6g", "undo looks for a change before it has recorded the pending one, and finds none")
def test_undo_takes_back_a_change_not_recorded_yet(managed: Operations) -> None:
    """Let the official installer change SPT, then undo as the first operation.

    The latest SPT change is the one just made, recorded or not, so the undo
    has to bring the former release back.
    """
    sptmod = managed.sptmod
    game, layout = sptmod.game, sptmod.game.layout
    before = game.tree()
    new = programs(layout, other_version(layout, 1))
    for path in programs(layout, layout.spt_version).keys() - new.keys():
        game.path(path).unlink()
    game.write(new, executable=[f"{layout.runtime}/SPT.Server.Linux"])

    undo(managed).expect_success()

    sptmod.check(before, [])


def _declined_undo(sptmod: Sptmod, forge: FakeForge) -> tuple[str, str]:
    """Update SPT, answer no to the question of the undo, and return that question and the version."""
    layout = sptmod.game.layout
    newer = other_version(layout, 1)
    publish(forge, layout, newer)
    sptmod.arrange_rpc("init_game_dir")
    before = with_version(sptmod.game.tree(), layout, layout.spt_version, newer)
    sptmod.arrange_rpc("apply_spt_release", version=newer)

    declined = sptmod.cli("spt", "downgrade", answers="n\n")

    assert declined.exit_code == 1, declined.describe()
    sptmod.check(before, [])
    return declined.output, newer


def test_a_declined_undo_changes_nothing(sptmod: Sptmod, forge: FakeForge) -> None:
    """Answer no when the command line asks about the undo; the update stays."""
    question, _ = _declined_undo(sptmod, forge)
    assert question


@known_bug("d6g", "the question does not say which SPT change it is about")
def test_the_undo_says_what_it_takes_back(sptmod: Sptmod, forge: FakeForge) -> None:
    """Read the question asked before the undo; it has to name the version being left."""
    question, newer = _declined_undo(sptmod, forge)
    assert newer in question

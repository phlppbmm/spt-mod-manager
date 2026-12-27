"""Creations that are killed, disturbed by others, or overtaken by an update of the game."""

import contextlib
import shutil
import subprocess
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path

import pytest

from blackbox.archives import bulk, library
from blackbox.conftest import Prepare
from blackbox.driver import RpcResult, RunningCall, SptmodBinary
from blackbox.errors import HarnessError
from blackbox.forge import FakeForge
from blackbox.http_server import Fault
from blackbox.interruption_sweep import Sweep
from blackbox.json_values import as_object
from blackbox.layouts import SPT_41
from blackbox.live_game import BUNDLES, LiveGame, build_live_game, fingerprint, folder_elsewhere
from blackbox.new_installation import UNFINISHED, Creation, Moment, Offer, appears, frozen, in_place

_SERVER = SPT_41.runtime
_PART = 1024 * 1024

# Moments in the order they come, each with where it hits.
_MOMENTS = [
    pytest.param(appears("customs.bundle", at_least=_PART), id="in-the-first-big-file"),
    pytest.param(appears("shoreline.bundle", at_least=_PART), id="in-a-later-big-file"),
    pytest.param(appears("UnityPlayer.dll"), id="copy-almost-done"),
    pytest.param(appears("maps.bin"), id="unpacking"),
    pytest.param(appears("winhttp.dll"), id="unpacked"),
    pytest.param(in_place(), id="first-entry-in-its-place"),
    pytest.param(in_place("EscapeFromTarkov.exe"), id="game-program-in-its-place"),
    pytest.param(in_place(_SERVER), id="server-in-its-place"),
    pytest.param(in_place(".git"), id="setup-has-begun"),
]


@pytest.mark.parametrize("moment", _MOMENTS)
def test_killed_at_a_moment(creation: Creation, moment: Moment) -> None:
    """Kill the creation as soon as something can be seen in the folder.

    The folder is then unfinished for everybody who asks, or complete, and
    creating again leads to exactly the content of an undisturbed run.
    """
    call = creation.start()
    creation.wait_until(call, moment)

    call.kill()

    creation.assert_recoverable()


@pytest.mark.parametrize(
    "arrived", [pytest.param(0, id="before-the-first-byte"), pytest.param(3_000_000, id="half-way")]
)
def test_killed_during_the_download(creation: Creation, forge: FakeForge, arrived: int) -> None:
    """Kill the creation while the release is arriving.

    The copy is complete by then, so the repeated creation must not need the
    time for it again: its plan has nothing left to copy.
    """
    path = creation.offered.release.file_path
    download = forge.inject(path, Fault(hold_after=arrived))
    call = creation.start()
    download.wait_until_held()

    call.kill()
    forge.heal(path)

    plan = as_object(creation.plan().data)
    assert (plan["continues"], plan["ready"], plan["copy_size"]) == (True, True, 0)
    creation.assert_recoverable()


def test_killed_again_and_again(creation: Creation) -> None:
    """Kill one creation at every moment in turn, continuing it each time.

    What an earlier attempt left behind must not mislead a later one.
    """
    for moment in (param.values[0] for param in _MOMENTS):
        call = creation.start()
        with contextlib.suppress(HarnessError):
            creation.wait_until(call, _as_moment(moment))
        call.kill()

    creation.assert_recoverable()


def _as_moment(value: object) -> Moment:
    if not callable(value):
        raise HarnessError(f"{value!r} is no moment")
    return lambda target: bool(value(target))


class CreationTrial:
    """A creation as a sweep interrupts it at the steps of git."""

    def __init__(self, creation: Creation) -> None:
        """Interrupt ``creation``, which has not started."""
        self._creation = creation
        self.git = creation.git

    def start(self) -> RunningCall[RpcResult]:
        """Start the creation."""
        return self._creation.start()

    def require_complete(self, result: RpcResult) -> None:
        """Make sure the undisturbed creation came to its end.

        Raises:
            HarnessError: it did not.
        """
        if not result.succeeded:
            raise HarnessError(f"undisturbed, the creation fails: {result.describe()}")

    def assert_recovered(self, result: RpcResult | None) -> None:
        """Assert the contract of an interrupted creation."""
        del result
        self._creation.assert_recoverable()

    def close(self) -> None:
        """End what still runs."""
        self._creation.close()


@pytest.fixture
def sweep(prepare: Prepare, known_steps: dict[str, list[str]]) -> Sweep:
    """Return the sweep over the git steps of a creation."""
    return Sweep(lambda: CreationTrial(prepare()), known_steps, "new-installation")


def test_killed_before_any_step_of_git(sweep: Sweep) -> None:
    """Kill the creation before each step that records something; the same contract holds."""
    sweep.kill_before_every_step()


def test_killed_after_the_last_step_of_git(sweep: Sweep) -> None:
    """Kill the creation once everything is recorded, but before it can clean up and report."""
    sweep.kill_after_the_last_step()


@pytest.mark.parametrize("function", ["status", "init_game_dir"])
def test_an_installation_that_waits_for_its_setup_is_unfinished(creation: Creation, function: str) -> None:
    """Kill the creation when every file is in its place but nothing is recorded yet, and ask about the folder.

    ``sptmod-unfinished`` is still there, so neither the status nor a setup
    may take the folder for a finished installation.
    """
    creation.git.hold_before(2)
    call = creation.start()
    creation.git.wait_until_held(call.process)
    call.kill()

    result = creation.installation.rpc(function)

    assert not result.succeeded, f"it passes for a finished installation: {result.describe()}"


def test_a_setup_by_hand_does_not_block_the_creation(creation: Creation) -> None:
    """Kill the creation right after the server folder came to its place, then set the folder up by hand.

    A player who finds what looks like an installation does that. Whether the
    setup is refused or not, creating again has to complete the installation
    and take the folder of the unfinished one away.
    """
    _kill_at(creation, in_place(_SERVER))
    creation.installation.rpc("init_game_dir")

    creation.assert_continues()


def _foreign_history(target: Path) -> Path:
    """Make a history of the player's own in ``target`` and return its folder."""
    # Without upkeep in the background, which would still change the folder while it is compared.
    identity = ["-c", "user.name=Ada", "-c", "user.email=ada@example.com", "-c", "maintenance.auto=false"]
    for arguments in (["init", "--quiet"], [*identity, "commit", "--quiet", "--allow-empty", "-m", "mine"]):
        subprocess.run(["git", "-C", str(target), *arguments], check=True)
    return target / ".git"


def _kill_at(creation: Creation, moment: Moment) -> None:
    call = creation.start()
    creation.wait_until(call, moment)
    call.kill()


def _kill_before_first_step(creation: Creation) -> None:
    creation.git.hold_before(1)
    call = creation.start()
    creation.git.wait_until_held(call.process)
    call.kill()
    if (creation.target / ".git").exists():
        raise HarnessError("the setup makes its folder before the first step; there is no room for another one")


@pytest.mark.parametrize(
    "stop",
    [
        pytest.param(partial(_kill_at, moment=appears("factory.bundle")), id="during-the-copy"),
        pytest.param(partial(_kill_at, moment=in_place("EscapeFromTarkov.exe")), id="while-moving-up"),
        pytest.param(_kill_before_first_step, id="before-the-setup"),
    ],
)
def test_a_history_of_the_player_is_never_touched(creation: Creation, stop: Callable[[Creation], None]) -> None:
    """Interrupt a creation and make a history of one's own in its folder before going on.

    Creating again is refused and changes nothing in that history. Once the
    player has moved it away, the installation can be completed.
    """
    stop(creation)
    history = _foreign_history(creation.target)
    before = fingerprint(history)

    refused = creation.run()

    assert not refused.succeeded, "the history of the player was taken for its own"
    assert fingerprint(history) == before, "the history of the player was changed"
    history.rename(creation.target.parent / "my-history")
    creation.assert_continues()


@pytest.fixture
def own_game(tmp_path: Path, sptmod_binary: SptmodBinary, forge: FakeForge, offered: Offer) -> Iterator[Creation]:
    """Return a creation from a live game of this scenario alone, which it may update."""
    with folder_elsewhere(tmp_path) as folder:
        yield Creation(tmp_path / "new", sptmod_binary, forge, build_live_game(folder / "live"), offered)


def _changed_files(game: LiveGame) -> None:
    """Bring a repaired bundle, another one of the same size and a new file, and take one away."""
    woods = game.root / BUNDLES / "woods.bundle"
    game.update(
        SPT_41.client_build,
        {
            f"{BUNDLES}/customs.bundle": library("customs, repaired"),
            f"{BUNDLES}/woods.bundle": bulk(woods.stat().st_size, seed=99),
            f"{BUNDLES}/labyrinth.bundle": library("labyrinth"),
        },
    )
    (game.root / BUNDLES / "factory.bundle").unlink()


def test_the_game_changes_between_two_attempts(own_game: Creation) -> None:
    """Kill a copy, let the game change without a new build, and create again.

    The installation has to hold the game as it is now, without a file of
    before: a mixture of two states is a broken game nobody can explain.
    """
    _kill_at(own_game, appears("woods.bundle", at_least=_PART))
    _changed_files(own_game.game)
    before = fingerprint(own_game.game.root)

    own_game.assert_unfinished()
    own_game.assert_continues()

    assert fingerprint(own_game.game.root) == before


def test_the_game_is_updated_to_a_build_that_does_not_fit(own_game: Creation) -> None:
    """Kill a copy and let the game be updated beyond what SPT needs.

    The copy cannot be completed any more. That is said in terms of the
    builds, and what there is stays as it is.
    """
    _kill_at(own_game, appears("factory.bundle"))
    own_game.game.update("41999", {f"{BUNDLES}/customs.bundle": library("new customs")})
    before = fingerprint(own_game.target / UNFINISHED / "client")

    refused = own_game.run()

    assert refused.error.code == "CLIENT_BUILD_MISMATCH", refused.describe()
    assert "41999" in refused.error.message
    assert fingerprint(own_game.target / UNFINISHED / "client") == before
    own_game.assert_unfinished()


def test_the_game_is_updated_after_it_was_copied(own_game: Creation, forge: FakeForge) -> None:
    """Kill the download and let the game be updated beyond what SPT needs.

    The complete copy of the build that fits is there already, so the
    installation can still be finished, with the files of that build.
    """
    path = own_game.offered.release.file_path
    download = forge.inject(path, Fault(hold_after=100))
    call = own_game.start()
    download.wait_until_held()
    call.kill()
    forge.heal(path)
    expected = own_game.expected()
    own_game.game.update("41999", {f"{BUNDLES}/customs.bundle": library("new customs")})

    result = own_game.run()

    assert result.succeeded, result.describe()
    own_game.installation.check(expected, [])


def test_the_game_changes_during_the_copy(own_game: Creation) -> None:
    """Let an update rewrite the game while it is being copied.

    The creation notices and asks to let the update finish; afterwards it
    completes the installation from the updated game.
    """
    call = own_game.start()
    own_game.wait_until(call, appears("factory.bundle"))
    with frozen(call):
        _changed_files(own_game.game)

    failed = call.wait()

    assert failed.error.code == "INSTALLATION_FAILED", failed.describe()
    assert "Let its update finish" in failed.error.message
    own_game.assert_unfinished()
    own_game.assert_continues()


def test_a_second_creation_in_the_same_folder(creation: Creation) -> None:
    """Start another creation in the folder while the first one works.

    The second one is refused through RPC and CLI, and the first one comes to
    its end as if nothing had happened.
    """
    first = creation.start()
    creation.wait_until(first, appears("factory.bundle"))
    with frozen(first):
        before = fingerprint(creation.target / UNFINISHED / "client")
        second = creation.run()
        typed = creation.start_cli().wait()
        assert fingerprint(creation.target / UNFINISHED / "client") == before

    assert second.error.code == "OPERATION_IN_PROGRESS", second.describe()
    assert typed.exit_code != 0, typed.describe()
    result = first.wait()
    assert result.succeeded, result.describe()
    creation.assert_complete()


def test_the_unfinished_folder_is_damaged(creation: Creation) -> None:
    """Kill a creation and let what is written down about it get lost.

    It cannot be continued. That is said with a way out, and following it --
    emptying the folder -- works.
    """
    _kill_at(creation, appears("factory.bundle"))
    for note in (creation.target / UNFINISHED).glob("*.json"):
        note.write_bytes(b"\0" * 40)

    refused = creation.run()

    assert refused.error.code == "INSTALLATION_TARGET_UNUSABLE"
    assert "Empty the folder" in refused.error.message
    shutil.rmtree(creation.target)
    creation.assert_continues()

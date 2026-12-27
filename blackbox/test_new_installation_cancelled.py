"""Creations the player stops, through the desktop app or with Ctrl+C."""

import shlex
import signal
import time
from urllib.parse import urlsplit

import psutil
import pytest

from blackbox.driver import CliResult, RunningCall
from blackbox.forge import FakeForge
from blackbox.http_server import Fault
from blackbox.json_values import as_object, as_text
from blackbox.new_installation import UNFINISHED, Creation, Moment, appears, frozen, in_place

# Far more than the work between two looks at the request takes, far less than a player waits.
_PATIENCE_SECONDS = 20.0
_INTERRUPTED = 130

_WORKING = [
    pytest.param(appears("customs.bundle"), id="copy"),
    pytest.param(appears("maps.bin"), id="unpacking"),
]


@pytest.mark.parametrize("moment", _WORKING)
def test_cancelled_while_working(creation: Creation, moment: Moment) -> None:
    """Ask the creation to stop while it copies or unpacks.

    It ends soon with the code the app knows a wish of the player by, the
    folder is unfinished, and creating again completes it.
    """
    call = creation.start()
    creation.wait_until(call, moment)
    with frozen(call):
        asked = as_object(creation.cancel().data)

    result = call.wait(_PATIENCE_SECONDS)

    assert as_text(asked["message"])
    assert result.error.code == "INSTALLATION_CANCELLED", result.describe()
    creation.assert_unfinished()
    creation.assert_continues()


def test_cancelled_while_planning(creation: Creation, forge: FakeForge) -> None:
    """Ask the creation to stop while it still waits for the list of releases.

    The request counts although nothing has been written down yet, and the
    folder is as new as before for the next attempt.
    """
    path = urlsplit(forge.releases_url).path
    listing = forge.inject(path, Fault(hold_after=0))
    call = creation.start()
    listing.wait_until_held()

    asked = creation.cancel()
    forge.heal(path)
    result = call.wait(_PATIENCE_SECONDS)

    assert asked.succeeded, asked.describe()
    assert result.error.code == "INSTALLATION_CANCELLED", result.describe()
    creation.assert_continues()


def test_cancelled_during_the_download(creation: Creation, forge: FakeForge) -> None:
    """Ask the creation to stop while the release arrives slowly; the part that arrived is used later."""
    release = creation.offered.release
    download = Fault(chunk_size=20_000, chunk_delay=0.05)
    forge.inject(release.file_path, download)
    call = creation.start()
    call.wait_for_output("SPT-4.1.2-40743.7z")

    assert creation.cancel().succeeded
    result = call.wait(_PATIENCE_SECONDS)
    forge.heal(release.file_path)

    assert result.error.code == "INSTALLATION_CANCELLED", result.describe()
    creation.assert_unfinished()
    creation.assert_continues()
    assert "range" in [request for request in forge.requests if request.path == release.file_path][-1].headers


def test_cancelled_while_the_download_stalls(creation: Creation, forge: FakeForge) -> None:
    """Ask the creation to stop while the server sends nothing any more and then drops the connection.

    A player presses cancel just then. The answer has to be the cancellation
    that was asked for and not an error of the connection.
    """
    path = creation.offered.release.file_path
    download = forge.inject(path, Fault(hold_after=2_000_000, cut_after=2_000_000))
    call = creation.start()
    download.wait_until_held()

    assert creation.cancel().succeeded
    download.release()
    result = call.wait(_PATIENCE_SECONDS)
    forge.heal(path)

    assert result.error.code == "INSTALLATION_CANCELLED", result.describe()
    creation.assert_continues()


def test_cancelled_when_almost_done(creation: Creation) -> None:
    """Ask the creation to stop while its files move to their place.

    It may stop or come to its end, but has to say which, and the folder has
    to be what it says.
    """
    call = creation.start()
    creation.wait_until(call, in_place())
    with frozen(call):
        creation.cancel()

    result = call.wait(_PATIENCE_SECONDS)

    if result.succeeded:
        creation.assert_complete()
    else:
        assert result.error.code == "INSTALLATION_CANCELLED", result.describe()
        creation.assert_recoverable()


def test_cancelling_when_nobody_works(creation: Creation) -> None:
    """Ask to stop where no installation is, and where one was interrupted before.

    The first request is refused and makes no folder; the second must not
    stop the creation that is started later.
    """
    assert creation.cancel().error.code == "INSTALLATION_TARGET_UNUSABLE"
    assert creation.player.cli("new", "cancel", str(creation.target)).exit_code == 24
    assert not creation.target.exists()

    call = creation.start()
    creation.wait_until(call, appears("customs.bundle"))
    call.kill()
    creation.player.cli("new", "cancel", str(creation.target))

    creation.assert_continues()


def test_cancelled_from_another_terminal(creation: Creation) -> None:
    """Run ``new cancel`` while ``new create`` works in another terminal.

    Both say what happened in plain words, and the first one ends with the
    exit code of a cancelled creation.
    """
    call = creation.start_cli()
    creation.wait_until(call, appears("customs.bundle"))
    with frozen(call):
        asked = creation.player.cli("new", "cancel", str(creation.target))

    result = call.wait(_PATIENCE_SECONDS)

    assert asked.exit_code == 0, asked.describe()
    assert "stops" in asked.output
    assert result.exit_code == 25, result.describe()
    assert "You can continue it later" in " ".join(result.errors.split())
    creation.assert_continues()


def _press_ctrl_c(call: RunningCall[CliResult]) -> CliResult:
    """Interrupt ``call`` and all it has started, as a terminal does, and wait for its end."""
    for process in (*psutil.Process(call.process.pid).children(recursive=True), call.process):
        process.send_signal(signal.SIGINT)
    started = time.monotonic()
    result = call.wait(_PATIENCE_SECONDS)
    assert time.monotonic() - started < _PATIENCE_SECONDS
    assert "Traceback" not in result.output + result.errors, result.describe()
    return result


@pytest.mark.parametrize(
    "moment", [*_WORKING, pytest.param(in_place(), id="moving-up"), pytest.param(in_place(".git"), id="setup")]
)
def test_ctrl_c(creation: Creation, moment: Moment) -> None:
    """Press Ctrl+C at different moments and enter the command it names.

    There is a sentence instead of a traceback, the exit code is the usual
    one, and the command completes the installation as it stands there.
    """
    call = creation.start_cli()
    creation.wait_until(call, moment)

    result = _press_ctrl_c(call)

    _continue_as_told(creation, result)


def test_ctrl_c_during_the_download(creation: Creation, forge: FakeForge) -> None:
    """Press Ctrl+C while the server sends nothing any more; it ends at once all the same."""
    path = creation.offered.release.file_path
    download = forge.inject(path, Fault(hold_after=2_000_000))
    call = creation.start_cli()
    download.wait_until_held()

    result = _press_ctrl_c(call)
    forge.heal(path)

    _continue_as_told(creation, result)


def _continue_as_told(creation: Creation, result: CliResult) -> None:
    assert result.exit_code == _INTERRUPTED, result.describe()
    told = [line for line in result.errors.splitlines() if "continue with:" in line]
    assert len(told) == 1, result.describe()
    assert (creation.target / UNFINISHED).is_dir()
    program, *arguments = shlex.split(told[0].partition("continue with:")[2])
    assert program == "sptmod"
    continued = creation.player.cli(*arguments, answers="y\n")
    assert continued.exit_code == 0, continued.describe()
    creation.assert_complete()


def test_ctrl_c_while_planning(creation: Creation, forge: FakeForge) -> None:
    """Press Ctrl+C before the plan is there; nothing is written and nothing has to be continued."""
    path = urlsplit(forge.releases_url).path
    listing = forge.inject(path, Fault(hold_after=0))
    call = creation.start_cli()
    listing.wait_until_held()

    result = _press_ctrl_c(call)
    forge.heal(path)

    assert result.exit_code != 0, result.describe()
    assert not creation.target.exists()
    creation.assert_continues()


def test_the_player_says_no(creation: Creation) -> None:
    """Answer the question of ``new create`` with no; the plan was shown and nothing was written."""
    arguments = ["new", "create", str(creation.target), "--game", str(creation.game.root)]

    result = creation.player.cli(*arguments, answers="n\n")

    assert result.exit_code != 0, result.describe()
    assert "GB needed" in result.output
    assert not creation.target.exists()

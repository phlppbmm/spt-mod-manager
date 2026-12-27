"""The folder a new installation is built in until it is complete.

Creating an installation takes long, so it is interrupted: the player cancels,
the computer loses power, the disk fills up. Whatever happens, choosing the
same folder again has to continue, nothing the player owns is overwritten or
deleted, and the chosen folder never looks like a finished installation before
it is one. ``fault_injection`` disturbs every step in turn.
"""

import errno
import fcntl
import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from fault_injection import Fault, Scenario, problems_after_every_step
from sptmod.core.errors import (
    InstallationCancelledError,
    InstallationFailedError,
    InstallationTargetError,
    OperationInProgressError,
)
from sptmod.core.game_dir import is_game_dir
from sptmod.core.installation.copying import copy_client, plan_copy
from sptmod.core.installation.unfinished import InstallationState, Unfinished
from sptmod.core.workspace import LOCK_FILE_NAME, UNFINISHED_DIR_NAME

STATE = InstallationState(
    source="/games/live", source_build=48982, spt_version="5.0.0", client_build=46911, done=("copy",)
)
SERVER = "SPT"
CLIENT = {
    "EscapeFromTarkov.exe": b"the game",
    "BepInEx/core/BepInEx.dll": b"loader",
    "SPT/SPT.Server.exe": b"server",
    "SPT/user/readme.txt": b"yours",
    "WinPixEventRuntime.dll": b"sorted after the server",
}
# What setting the folder up in sptmod puts next to the installation.
SETUP = {".git/config": b"[core]", ".gitignore": b"*", ".sptmod-lock": b"{}"}


@pytest.fixture
def target(tmp_path: Path) -> Path:
    """The folder the player chose; it does not exist yet."""
    return tmp_path / "games/SPT5"


def _write(root: Path, files: dict[str, bytes]) -> None:
    """Write ``files`` below ``root``."""
    for name, content in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(content)


def _contents(root: Path) -> dict[str, bytes]:
    """Return every file below ``root``."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _begun(place: Path) -> Unfinished:
    """Return an unfinished installation whose client is complete."""
    unfinished = Unfinished(place)
    unfinished.write(STATE)
    _write(unfinished.client, CLIENT)
    return unfinished


def _state_file(place: Path) -> Path:
    """Return the file the state is kept in: the only one after writing it."""
    [file] = [path for path in (place / UNFINISHED_DIR_NAME).iterdir() if path.is_file()]
    return file


@pytest.mark.parametrize("existing", ["", "games", "games/SPT5"], ids=["nothing-yet", "parent", "empty-folder"])
def test_an_empty_or_new_folder_can_be_chosen(tmp_path: Path, target: Path, existing: str) -> None:
    """Folders on the way are created later, and looking changes nothing."""
    (tmp_path / existing).mkdir(parents=True, exist_ok=True)

    Unfinished(target).ensure_usable()

    assert target.exists() == (existing == "games/SPT5")
    assert Unfinished(target).read() is None


def _with_a_file(place: Path) -> None:
    """Put a file of the player into the folder."""
    place.mkdir(parents=True)
    (place / "holiday.jpg").write_bytes(b"photo")


def _is_a_file(place: Path) -> None:
    """Put a file in the place of the folder."""
    place.parent.mkdir()
    place.write_bytes(b"photo")


def _below_a_file(place: Path) -> None:
    """Put a file in the place of the parent folder."""
    place.parent.write_bytes(b"photo")


def _is_a_link(place: Path) -> None:
    """Let the folder be a link to another one."""
    (place.parent / "real").mkdir(parents=True)
    place.symlink_to("real")


def _begun_next_to_a_file(place: Path) -> None:
    """Put a file of the player next to an unfinished installation."""
    _begun(place)
    (place / "holiday.jpg").write_bytes(b"photo")


def _files_without_a_state(place: Path) -> None:
    """Leave files in our folder that nothing is written down about."""
    _write(place / UNFINISHED_DIR_NAME, {"client/EscapeFromTarkov.exe": b"whose?"})


def _our_folder_is_a_link(place: Path) -> None:
    """Let our folder lead to the unfinished installation of another folder."""
    _begun(place.parent / "other")
    place.mkdir()
    (place / UNFINISHED_DIR_NAME).symlink_to(place.parent / "other" / UNFINISHED_DIR_NAME)


def _our_folder_is_a_file(place: Path) -> None:
    """Put a file in the place of our folder."""
    place.mkdir(parents=True)
    (place / UNFINISHED_DIR_NAME).write_bytes(b"photo")


def _nothing(place: Path) -> None:
    """Leave the folder as it is: not there."""
    del place


@pytest.mark.parametrize(
    ("prepare", "words"),
    [
        pytest.param(_with_a_file, "not empty", id="holds-a-file"),
        pytest.param(_is_a_file, "no folder", id="is-a-file"),
        pytest.param(_below_a_file, "cannot be created", id="below-a-file"),
        pytest.param(_is_a_link, "link", id="is-a-link"),
        pytest.param(_begun_next_to_a_file, "not empty", id="unfinished-next-to-a-file"),
        pytest.param(_files_without_a_state, "Empty the folder", id="unfinished-without-state"),
        pytest.param(_our_folder_is_a_link, "link", id="unfinished-is-a-link"),
        pytest.param(_our_folder_is_a_file, "SPT5", id="unfinished-is-a-file"),
    ],
)
def test_any_other_folder_is_refused_and_left_alone(
    tmp_path: Path, target: Path, prepare: Callable[[Path], None], words: str
) -> None:
    """Only an empty folder or one of our own is built in.

    Neither looking at the folder nor trying to work in it changes anything.
    """
    prepare(target)
    before = _contents(tmp_path)

    with pytest.raises(InstallationTargetError, match=words):
        Unfinished(target).ensure_usable()
    with pytest.raises(InstallationTargetError, match=words), Unfinished(target).hold():
        pytest.fail("the folder must not be worked in")

    assert _contents(tmp_path) == before


@pytest.mark.parametrize(
    "place", ["state.json", "cancel", "client", "client/BepInEx", "client/BepInEx/core/BepInEx.dll", "release"]
)
def test_a_link_in_our_folder_is_refused_by_name(tmp_path: Path, target: Path, place: str) -> None:
    """Going on behind a link would change something outside, the player's own game for example.

    Setup: a part of the unfinished installation was moved away and a link
    left in its place, or one was added. Nothing is changed here or there.
    """
    _begun(target)
    link = target / UNFINISHED_DIR_NAME / place
    moved = tmp_path / "moved"
    if link.exists():
        link.rename(moved)
    link.symlink_to(moved)
    before = _contents(tmp_path)

    for use in (Unfinished(target).ensure_usable, Unfinished(target).request_cancel):
        with pytest.raises(InstallationTargetError, match=f"{place} is a link"):
            use()
    with pytest.raises(InstallationTargetError, match=f"{place} is a link"), Unfinished(target).hold():
        pytest.fail("the folder must not be worked in")

    assert _contents(tmp_path) == before
    assert link.is_symlink()


def test_a_folder_that_cannot_be_looked_at_is_refused(target: Path) -> None:
    """A missing permission is explained instead of taken for an empty folder."""
    target.mkdir(parents=True)
    target.chmod(0o000)

    try:
        with pytest.raises(InstallationTargetError, match="not allowed"):
            Unfinished(target).ensure_usable()
    finally:
        target.chmod(0o755)


def test_the_state_is_read_back_and_makes_the_folder_usable(target: Path) -> None:
    """Another call sees what the first one wrote last, and the player may choose the folder again."""
    Unfinished(target).write(InstallationState("/old", 1, "4.1.0", 2, ()))
    Unfinished(target).write(STATE)

    assert Unfinished(target).read() == STATE
    Unfinished(target).ensure_usable()


def _damages() -> list[str]:
    """Return state files that are not what was written."""
    whole = {
        "source": "/games/live",
        "source_build": 1,
        "spt_version": "5.0.0",
        "client_build": 2,
        "done": ["copy"],
        "moving": [],
    }
    wrong = [
        {**whole, "source": 1},
        {**whole, "source_build": "1"},
        {**whole, "spt_version": None},
        {**whole, "client_build": 1.5},
        {**whole, "done": "copy"},
        {**whole, "done": [1]},
        {**whole, "moving": None},
        {"source": "/games/live"},
        ["copy"],
    ]
    return ["", "{", "\udcff", *map(json.dumps, wrong)]


@pytest.mark.parametrize("damage", _damages())
def test_a_damaged_state_asks_for_another_or_an_emptied_folder(target: Path, damage: str) -> None:
    """Guessing could mix two installations, so every use of a damaged state says what to do."""
    unfinished = _begun(target)
    _state_file(target).write_bytes(damage.encode("utf-8", "surrogateescape"))

    for use in (unfinished.read, unfinished.ensure_usable, unfinished.request_cancel):
        with pytest.raises(InstallationTargetError, match=r"Empty the folder or choose another one"):
            use()


def test_a_state_that_cannot_be_opened_counts_as_damaged(target: Path) -> None:
    """A state nobody may read is no reason to start over in the same folder."""
    unfinished = _begun(target)
    _state_file(target).chmod(0o000)

    with pytest.raises(InstallationTargetError, match="Empty the folder"):
        unfinished.read()


def test_only_one_creation_works_in_a_folder(target: Path) -> None:
    """A second one is refused at once instead of waiting; afterwards the folder is free again.

    Setup: nothing was written yet, so an attempt that ended this early must
    not block the folder either.
    """
    with Unfinished(target).hold(), pytest.raises(OperationInProgressError), Unfinished(target).hold():
        pytest.fail("two creations at once")

    Unfinished(target).ensure_usable()
    with Unfinished(target).hold():
        pass


def test_giving_up_the_folder_never_lets_two_in(target: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lock file goes before the lock does, so whoever comes next takes a new one.

    Setup: a creation ends without having written anything, and at that very
    moment another one begins; a third one has to find the folder taken.
    """
    target.mkdir(parents=True)
    really = fcntl.flock
    second = Unfinished(target).hold()
    began: list[str] = []

    def release_and_begin(handle: int, operation: int) -> None:
        really(handle, operation)
        if operation == fcntl.LOCK_UN and not began:
            began.append("second")
            second.__enter__()

    monkeypatch.setattr(fcntl, "flock", release_and_begin)
    with Unfinished(target).hold():
        pass

    assert began
    with pytest.raises(OperationInProgressError), Unfinished(target).hold():
        pytest.fail("two creations at once")
    second.__exit__(None, None, None)


@pytest.mark.parametrize("is_replaced", [False, True], ids=["gone", "another-file"])
def test_a_lock_on_a_file_that_was_removed_does_not_count(
    target: Path, monkeypatch: pytest.MonkeyPatch, is_replaced: bool
) -> None:
    """Whoever opened the lock file just before it was removed holds nothing and has to try again.

    Setup: the file goes between opening and locking it, as it does when
    another creation ends right then.
    """
    really = fcntl.flock
    lock = target / UNFINISHED_DIR_NAME / LOCK_FILE_NAME

    def remove_and_lock(handle: int, operation: int) -> None:
        if operation != fcntl.LOCK_UN:
            lock.unlink()
            if is_replaced:
                lock.touch()
        really(handle, operation)

    with monkeypatch.context() as patch:
        patch.setattr(fcntl, "flock", remove_and_lock)
        with pytest.raises(OperationInProgressError), Unfinished(target).hold():
            pytest.fail("the lock file was gone")

    with Unfinished(target).hold():
        pass


def test_a_cancellation_is_noticed_once_and_forgotten_on_continuing(target: Path) -> None:
    """The next look raises with a sentence about continuing; holding the folder again starts afresh.

    Setup: the request comes from another call, as it does when the player
    presses the button.
    """
    unfinished = Unfinished(target)
    with unfinished.hold():
        unfinished.write(STATE)
        unfinished.check()
        Unfinished(target).request_cancel()
        with pytest.raises(InstallationCancelledError, match="continue.*same folder"):
            unfinished.check()

    unfinished.ensure_usable()
    with unfinished.hold():
        unfinished.check()
    assert unfinished.read() == STATE


@pytest.mark.parametrize("existing", ["", "games/SPT5"], ids=["new", "empty-folder"])
def test_a_creation_that_wrote_nothing_down_can_be_cancelled_and_leaves_nothing(
    tmp_path: Path, target: Path, existing: str
) -> None:
    """The first moments count too, and folders made for nothing go again; the player's own stays."""
    (tmp_path / existing).mkdir(parents=True, exist_ok=True)
    before = sorted(tmp_path.rglob("*"))
    unfinished = Unfinished(target)

    with pytest.raises(InstallationCancelledError), unfinished.hold():
        Unfinished(target).request_cancel()
        unfinished.check()

    assert sorted(tmp_path.rglob("*")) == before


@pytest.mark.parametrize("prepare", [_nothing, _with_a_file], ids=["no-folder", "other-folder"])
def test_there_is_nothing_to_cancel_or_publish_elsewhere(
    tmp_path: Path, target: Path, prepare: Callable[[Path], None]
) -> None:
    """A folder without an unfinished installation gets no file from either."""
    prepare(target)
    before = _contents(tmp_path)

    with pytest.raises(InstallationTargetError, match="no unfinished installation"):
        Unfinished(target).request_cancel()
    with pytest.raises(InstallationTargetError, match="no unfinished installation"):
        Unfinished(target).publish(SERVER)

    assert _contents(tmp_path) == before


def test_publishing_and_finishing_leave_only_the_installation(target: Path) -> None:
    """The entries arrive as they were built, and our own folder is gone, also when asked twice.

    Finishing happens while the folder is held, because the lock guards it to the end.
    """
    unfinished = _begun(target)
    assert not is_game_dir(target)

    with unfinished.hold():
        unfinished.publish(SERVER)
        assert is_game_dir(target)
        unfinished.finish()

    assert _contents(target) == CLIENT
    assert not (target / UNFINISHED_DIR_NAME).exists()
    unfinished.finish()
    assert _contents(target) == CLIENT


def test_publishing_overwrites_nothing(target: Path) -> None:
    """A name that appeared in the folder meanwhile stops the move before it begins.

    Setup: publishing stopped once, so the folder may hold our entries; the
    player then put something of the same name there.
    """
    unfinished = _begun(target)
    (target / "EscapeFromTarkov.exe").write_bytes(b"mine")

    with pytest.raises(InstallationTargetError, match=r"EscapeFromTarkov\.exe"):
        unfinished.publish(SERVER)

    assert _contents(unfinished.client) == CLIENT
    assert (target / "EscapeFromTarkov.exe").read_bytes() == b"mine"


def test_an_installation_without_its_server_is_not_published(target: Path) -> None:
    """The server folder marks the end; without it nothing moves."""
    unfinished = Unfinished(target)
    unfinished.write(STATE)

    with pytest.raises(InstallationFailedError, match=SERVER):
        unfinished.publish(SERVER)


@pytest.mark.parametrize("name", list(SETUP))
def test_setup_does_not_begin_over_what_somebody_else_put_there(target: Path, name: str) -> None:
    """Such a file is not from sptmod, so it is named and stays, and the folder is no longer ours to use."""
    unfinished = _begun(target)
    unfinished.publish(SERVER)
    _write(target, {name: b"mine"})

    with pytest.raises(InstallationTargetError, match=name.split("/", maxsplit=1)[0]):
        unfinished.begin_setup()

    assert (target / name).read_bytes() == b"mine"
    with pytest.raises(InstallationTargetError, match="not empty"):
        unfinished.ensure_usable()


def test_an_installation_interrupted_during_setup_can_be_continued(target: Path) -> None:
    """What setup creates belongs to us once setup has begun, and nothing else does.

    Setup: the folder is chosen again with setup half done and with it
    complete; every step may be repeated, and the state stays what it was.
    """
    unfinished = _begun(target)
    unfinished.publish(SERVER)
    unfinished.begin_setup()

    for name, content in SETUP.items():
        _write(target, {name: content})
        again = Unfinished(target)
        with again.hold():
            again.write(STATE)
            again.publish(SERVER)
            again.begin_setup()

    assert unfinished.read() == STATE
    assert {name: _contents(target)[name] for name in SETUP} == SETUP
    (target / ".gitattributes").write_bytes(b"mine")
    with pytest.raises(InstallationTargetError, match="not empty"):
        unfinished.ensure_usable()


def test_setup_begins_only_after_everything_moved(target: Path) -> None:
    """Without an unfinished installation, or with entries still waiting, there is nothing to set up."""
    with pytest.raises(InstallationTargetError, match="no unfinished installation"):
        Unfinished(target).begin_setup()
    unfinished = _begun(target)

    with pytest.raises(InstallationFailedError, match="incomplete"):
        unfinished.begin_setup()

    unfinished.publish(SERVER)
    unfinished.begin_setup()


def test_finishing_never_follows_a_link(tmp_path: Path, target: Path) -> None:
    """Links inside our folder go, what they lead to stays; a link in its place is refused."""
    _write(tmp_path / "photos", {"holiday.jpg": b"photo"})
    unfinished = _begun(target)
    (target / UNFINISHED_DIR_NAME / "link").symlink_to(tmp_path / "photos")
    (unfinished.client / "link").symlink_to(tmp_path / "photos")

    unfinished.finish()

    assert not list(target.iterdir())
    (target / UNFINISHED_DIR_NAME).symlink_to(tmp_path / "photos")
    with pytest.raises(InstallationTargetError, match="link"):
        unfinished.finish()
    assert _contents(tmp_path / "photos") == {"holiday.jpg": b"photo"}


@pytest.mark.parametrize("use", ["write", "hold", "publish", "finish", "request_cancel"])
def test_a_folder_that_refuses_changes_is_explained(target: Path, use: str) -> None:
    """Every change that is refused ends in plain words, and it works once the folder allows it.

    Finishing without having published gives the installation up, so then nothing is left.
    """
    unfinished = _begun(target)
    uses: dict[str, Callable[[], object]] = {
        "write": lambda: unfinished.write(STATE),
        "hold": lambda: unfinished.hold().__enter__(),
        "publish": lambda: unfinished.publish(SERVER),
        "finish": unfinished.finish,
        "request_cancel": unfinished.request_cancel,
    }
    folder = target / UNFINISHED_DIR_NAME
    folder.chmod(0o555)

    try:
        with pytest.raises(InstallationFailedError, match=r"SPT5.*not allowed"):
            uses[use]()
    finally:
        folder.chmod(0o755)

    if use != "finish":
        unfinished.publish(SERVER)
    unfinished.finish()
    assert _contents(target) == ({} if use == "finish" else CLIENT)


def test_the_server_folder_moves_only_after_everything_else_is_on_the_disk(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disk that cannot save the other entries keeps the installation unfinished.

    Setup: opening the folder to flush it fails once the first entry has moved.
    """
    unfinished = _begun(target)
    really_open = os.open

    def refuse(path: str | Path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if Path(path) == target:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return really_open(path, flags, mode, dir_fd=dir_fd)

    with monkeypatch.context() as patch, pytest.raises(InstallationFailedError):
        patch.setattr(os, "open", refuse)
        unfinished.publish(SERVER)

    assert not is_game_dir(target)
    assert (target / "BepInEx").is_dir()
    unfinished.ensure_usable()
    unfinished.publish(SERVER)
    assert is_game_dir(target)


def _create(root: Path) -> None:
    """Create an installation in ``root/new`` from ``root/live``, or continue doing so."""
    unfinished = Unfinished(root / "new")
    unfinished.ensure_usable()
    with unfinished.hold():
        state = unfinished.read()
        if state is None:
            state = InstallationState(str(root / "live"), 48982, "5.0.0", 46911, ())
            unfinished.write(state)
        if not state.done:
            copy_client(plan_copy(root / "live"), unfinished.client, None, unfinished.check)
            unfinished.write(STATE)
        unfinished.publish(SERVER)
        unfinished.begin_setup()
        _write(root / "new", SETUP)
        unfinished.finish()


@pytest.mark.timeout(180)
@pytest.mark.parametrize("fault", [Fault.KILLED, Fault.REFUSED, Fault.DISK_FULL])
def test_a_creation_disturbed_at_any_step_can_be_continued(tmp_path: Path, fault: Fault) -> None:
    """Choosing the same folder again ends with the complete installation.

    Setup: the whole creation from a small game, setting it up included, ended
    or hindered at each of its steps. In between the folder looks finished only when every file is
    there, and the live game stays as it was. After the last note about the
    installation is gone, only a folder of ours without any file of the game
    may be left, and then the installation is complete.
    """
    template = tmp_path / "template"
    _write(template / "live", CLIENT)
    complete = {**CLIENT, **SETUP}

    def judge(root: Path, ended: int) -> list[str]:
        new = root / "new"
        found: list[str] = []
        published = {
            name: content
            for name, content in _contents(new).items()
            if not name.startswith(UNFINISHED_DIR_NAME)
        }
        if is_game_dir(new) and not CLIENT.items() <= published.items():
            found.append("the folder looked finished too early")
        if ended == 0 and published != complete:
            found.append("success was reported for an incomplete installation")
        is_only_left = published == complete and not any((new / UNFINISHED_DIR_NAME).glob("*"))
        if not is_only_left:
            try:
                _create(root)
            except (InstallationTargetError, InstallationFailedError) as error:
                return [*found, f"it cannot be continued: {error}"]
            if _contents(new) != complete or (new / UNFINISHED_DIR_NAME).exists():
                found.append("the installation is not complete")
        if _contents(root / "live") != CLIENT:
            found.append("the live game was changed")
        return found

    (tmp_path / "scratch").mkdir()
    scenario = Scenario(template=template, operation=_create, follow_up=_create, scratch=tmp_path / "scratch")

    assert not problems_after_every_step(scenario, fault, judge)

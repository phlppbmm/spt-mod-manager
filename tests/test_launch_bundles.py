"""Tests for fetching the mod files ("bundles") a server has and this machine lacks.

The client of SPT 5.0 no longer does that itself. The list comes from another
player's machine, so most tests here are about lists and answers that must not
do any harm. Answers of the server come from respx; no test sleeps.
"""

import gzip
import json
import os
import shutil
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest
import respx

from launch_helpers import capture_progress
from sptmod.core.errors import LaunchError
from sptmod.core.game_dir import detect_layout
from sptmod.core.launch.bundles import fetch_bundles
from sptmod.core.sptserver import BUNDLE_FILE_PATH, BUNDLES_PATH

pytestmark = pytest.mark.timeout(5)

HOST = "https://10.0.0.5:6969"
CONTENT = bytes(range(256)) * 20
NAME = "weapons/rifle one.bundle"
CRC = f"{zlib.crc32(CONTENT):08X}"
CACHE = "SPT_Runtime/user/cache/bundles"
# .NET counts write times in steps of 100 ns since the year 1.
EPOCH_TICKS = 621_355_968_000_000_000


class Usage(NamedTuple):
    """How full a disk is, as the system reports it."""

    total: int
    used: int
    free: int


def _entry(name: object = NAME, content: bytes = CONTENT, **changes: object) -> dict[str, Any]:
    """One entry of the server's list, as it describes ``content``."""
    entry: dict[str, Any] = {
        "FileName": name,
        "ModPath": "./user/mods/Guns",
        "Crc": zlib.crc32(content),
        "Size": len(content),
        "ModifiedUtcTicks": 1,
        "Dependencies": [],
    }
    return entry | changes


@pytest.fixture(name="root")
def fixture_root(tmp_path: Path) -> Path:
    """A game folder that never loaded a mod file, with a file outside it nobody may touch."""
    root = tmp_path / "outer" / "game"
    for folder in ("BepInEx", "SPT_Runtime/user/mods"):
        (root / folder).mkdir(parents=True)
    return root


@pytest.fixture(name="server")
def fixture_server() -> Iterator[respx.MockRouter]:
    """The server of another player."""
    with respx.mock(base_url=HOST, assert_all_called=False) as router:
        yield router


def _offer(server: respx.MockRouter, *entries: object) -> respx.Route:
    """Let the server list ``entries`` and answer every file with ``CONTENT``."""
    server.get(BUNDLES_PATH).respond(200, content=json.dumps(entries).encode())
    return server.get(path__startswith=BUNDLE_FILE_PATH).respond(200, content=CONTENT)


def _files(folder: Path) -> dict[str, bytes]:
    """Every file below ``folder`` with its content, the launch log left out."""
    found = {path.relative_to(folder).as_posix(): path for path in folder.rglob("*") if path.is_file()}
    return {name: path.read_bytes() for name, path in found.items() if ".sptmod-launch" not in name}


def _fetch(root: Path) -> list[tuple[str, int, str]]:
    """Fetch what is missing and return the reported progress."""
    events, progress = capture_progress()
    fetch_bundles(detect_layout(root), HOST, progress)
    return events


def _refusal(root: Path) -> str:
    """The message of a fetch that must fail without leaving a file anywhere."""
    before = _files(root.parent)
    with pytest.raises(LaunchError) as caught:
        _fetch(root)
    assert _files(root.parent) == before
    return str(caught.value)


# --------------------------------------------------------------------------
# what is fetched
# --------------------------------------------------------------------------


def test_a_missing_file_is_stored_where_the_client_looks_for_it(root: Path, server: respx.MockRouter) -> None:
    """The cache path is made of checksum and name, and the next launch asks for no file."""
    files = _offer(server, _entry())

    _fetch(root)
    _fetch(root)

    assert _files(root) == {f"{CACHE}/{CRC}/{NAME}": CONTENT}
    assert files.call_count == 1


@pytest.mark.parametrize(
    ("name", "requested"),
    [
        pytest.param("a b.bundle", b"a%20b.bundle", id="space"),
        pytest.param("a#b%41.bundle", b"a%23b%2541.bundle", id="characters-with-a-meaning-in-addresses"),
        pytest.param("mod/gewähr.bundle", b"mod/gew%C3%A4hr.bundle", id="folder-and-other-alphabet"),
    ],
)
def test_the_address_names_exactly_that_file(
    root: Path, server: respx.MockRouter, name: str, requested: bytes
) -> None:
    """Whatever has a meaning in an address is quoted, folders stay folders."""
    files = _offer(server, _entry(name))

    _fetch(root)

    assert files.calls.last.request.url.raw_path == BUNDLE_FILE_PATH.encode() + requested
    assert (root / CACHE / CRC / name).read_bytes() == CONTENT


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(httpx.Response(200, json=[]), id="empty-list"),
        pytest.param(httpx.Response(200, content=b"null"), id="null"),
        pytest.param(httpx.Response(200, content=zlib.compress(b"[]")), id="packed-empty-list"),
        pytest.param(httpx.Response(404), id="no-such-page"),
    ],
)
def test_a_server_without_mod_files_leaves_nothing_to_do(
    root: Path, server: respx.MockRouter, answer: httpx.Response
) -> None:
    """Most servers have none, and the launch goes on."""
    server.get(BUNDLES_PATH).mock(return_value=answer)

    _fetch(root)

    assert not _files(root)


@pytest.mark.parametrize(
    ("place", "content", "ticks", "is_fetched"),
    [
        pytest.param(f"{CACHE}/{CRC}/{NAME}", CONTENT, 0, False, id="in-the-cache"),
        pytest.param(f"{CACHE}/{CRC}/{NAME}", b"short", 0, True, id="cut-short-in-the-cache"),
        pytest.param(f"SPT_Runtime/user/mods/Guns/bundles/{NAME}", CONTENT, 0, False, id="same-content-in-the-mod"),
        pytest.param(f"SPT_Runtime/user/mods/Guns/bundles/{NAME}", b"short", 0, True, id="other-size-in-the-mod"),
        pytest.param(f"SPT_Runtime/user/mods/Guns/bundles/{NAME}", CONTENT[::-1], 0, True, id="other-content"),
        pytest.param(
            f"SPT_Runtime/user/mods/Guns/bundles/{NAME}", CONTENT[::-1], 1234, False, id="same-write-time-in-the-mod"
        ),
    ],
)
def test_only_what_is_not_here_is_fetched(
    root: Path, server: respx.MockRouter, place: str, content: bytes, ticks: int, is_fetched: bool
) -> None:
    """The rules are the ones of the official launcher: size in the cache; size and time or checksum in a mod."""
    file = root / place
    file.parent.mkdir(parents=True)
    file.write_bytes(content)
    os.utime(file, ns=(0, 1234 * 100))
    files = _offer(server, _entry(ModifiedUtcTicks=EPOCH_TICKS + ticks if ticks else 1))

    _fetch(root)

    assert files.called is is_fetched
    if is_fetched:
        assert (root / CACHE / CRC / NAME).read_bytes() == CONTENT


@pytest.mark.parametrize("mod_path", ["user/mods/Guns", "user\\mods\\Guns", "./user/mods/Guns/"])
def test_the_folder_of_a_mod_is_found_however_the_server_writes_it(
    root: Path, server: respx.MockRouter, mod_path: str
) -> None:
    """A server on Windows may write the folder its own way."""
    file = root / "SPT_Runtime/user/mods/Guns/bundles" / NAME
    file.parent.mkdir(parents=True)
    file.write_bytes(CONTENT)
    files = _offer(server, _entry(ModPath=mod_path))

    _fetch(root)

    assert not files.called


def test_progress_names_count_and_file_and_never_goes_back(root: Path, server: respx.MockRouter) -> None:
    """A long file shows how much of it is here, and a second attempt does not turn the progress back."""
    big = bytes(3_000_000)
    server.get(BUNDLES_PATH).respond(200, json=[_entry("big.bundle", big), _entry("small.bundle")])
    server.get(f"{BUNDLE_FILE_PATH}big.bundle").mock(
        side_effect=[httpx.Response(200, content=big[:-1]), httpx.Response(200, content=big)]
    )
    server.get(f"{BUNDLE_FILE_PATH}small.bundle").respond(200, content=CONTENT)

    events = _fetch(root)

    percents = [percent for _, percent, _ in events]
    assert percents == sorted(percents)
    assert (percents[0], percents[-1]) == (0, 100)
    messages = [message for _, _, message in events]
    assert "Loading mod file 1 of 2 from the server: big.bundle (2 of 3 MB)" in messages
    assert any("2 of 2" in message and "small.bundle" in message for message in messages)


# --------------------------------------------------------------------------
# lists that must not do any harm
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("", id="empty"),
        pytest.param("../escape.bundle", id="parent"),
        pytest.param("a/../../../escape.bundle", id="parent-inside"),
        pytest.param("a/./b.bundle", id="dot"),
        pytest.param("a//b.bundle", id="empty-folder"),
        pytest.param("a/", id="folder"),
        pytest.param("/etc/escape.bundle", id="absolute"),
        pytest.param("C:/escape.bundle", id="drive"),
        pytest.param("C:escape.bundle", id="relative-to-a-drive"),
        pytest.param("a.bundle:stream", id="stream-of-a-file"),
        pytest.param("a\\b.bundle", id="backslash"),
        pytest.param("..\\escape.bundle", id="parent-with-backslash"),
        pytest.param("\\\\host\\share\\a.bundle", id="network-share"),
        pytest.param("con", id="device"),
        pytest.param("a/NUL.bundle", id="device-with-extension"),
        pytest.param("COM1 .bundle", id="device-with-a-space"),
        pytest.param("lpt\u00b9.x", id="device-with-a-raised-digit"),
        pytest.param("a.bundle.", id="dot-at-the-end"),
        pytest.param("a /b.bundle", id="space-at-the-end-of-a-folder"),
        pytest.param("a\x00b", id="zero-byte"),
        pytest.param("a\nb", id="line-break"),
        pytest.param("a\ud800b", id="half-a-character"),
        pytest.param("what?.bundle", id="placeholder"),
        pytest.param(7, id="no-text"),
        pytest.param(None, id="null"),
    ],
)
def test_a_name_that_could_lead_elsewhere_is_refused(root: Path, server: respx.MockRouter, name: object) -> None:
    """One such entry refuses the whole list before the first file is fetched."""
    files = _offer(server, _entry("good.bundle"), _entry(name))

    assert "mod files" in _refusal(root)

    assert not files.called


@pytest.mark.parametrize(
    "mod_path", ["../../outside", "/etc", "C:\\mods", "user/mods/NUL", "user/mods/a\x00", 7, None, ["user"]]
)
def test_a_mod_folder_that_could_lead_elsewhere_is_refused(
    root: Path, server: respx.MockRouter, mod_path: object
) -> None:
    """The folder is only read from, but the answer would tell the server what lies outside the game."""
    files = _offer(server, _entry(ModPath=mod_path))

    assert "mod files" in _refusal(root)

    assert not files.called


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param("text", id="no-object"),
        pytest.param({}, id="empty-object"),
        pytest.param(_entry(Crc=-1), id="negative-checksum"),
        pytest.param(_entry(Crc=2**32), id="checksum-too-large"),
        pytest.param(_entry(Crc="00"), id="checksum-as-text"),
        pytest.param(_entry(Crc=True), id="checksum-as-truth-value"),
        pytest.param(_entry(Size=-1), id="negative-size"),
        pytest.param(_entry(Size=1.5), id="broken-size"),
        pytest.param(_entry(Size=None), id="no-size"),
        pytest.param(_entry(ModifiedUtcTicks="now"), id="time-as-text"),
    ],
)
def test_a_malformed_entry_is_refused(root: Path, server: respx.MockRouter, entry: object) -> None:
    """An entry without usable numbers is a plain refusal, not a crash."""
    _offer(server, entry)

    assert "mod files" in _refusal(root)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(httpx.Response(200, json={"err": 404}), id="no-list"),
        pytest.param(httpx.Response(200, content=b"<html>"), id="no-json"),
        pytest.param(httpx.Response(200, content=b""), id="nothing"),
        pytest.param(httpx.Response(200, content=b"[" * 200_000), id="nested-without-end"),
        pytest.param(httpx.Response(200, content=zlib.compress(b"[]")[:-5]), id="cut-short"),
        pytest.param(httpx.Response(200, content=zlib.compress(bytes(80 << 20))), id="unpacks-to-far-too-much"),
        pytest.param(httpx.Response(200, content=b" " * (70 << 20)), id="far-too-long"),
        pytest.param(httpx.Response(500), id="failing-server"),
        pytest.param(httpx.Response(302, headers={"Location": "https://example.invalid/"}), id="sent-elsewhere"),
        pytest.param(httpx.ConnectError("gone"), id="gone"),
        pytest.param(httpx.ReadTimeout("slow"), id="silent"),
    ],
)
def test_a_list_that_cannot_be_read_fails_the_launch(
    root: Path, server: respx.MockRouter, answer: httpx.Response | Exception
) -> None:
    """The game would hang on files it lacks, so the launch says what is wrong instead."""
    server.get(BUNDLES_PATH).mock(side_effect=[answer])

    assert "mod files" in _refusal(root)


def test_a_link_in_the_cache_is_not_followed(root: Path, server: respx.MockRouter) -> None:
    """Nothing is written behind a link that leads out of the cache."""
    outside = root.parent / "outside"
    outside.mkdir()
    (root / CACHE).mkdir(parents=True)
    (root / CACHE / CRC).symlink_to(outside)
    files = _offer(server, _entry())

    assert "lies outside" in _refusal(root)

    assert not files.called


def test_a_link_out_of_a_mod_is_not_read(root: Path, server: respx.MockRouter) -> None:
    """A file behind such a link counts as missing, and is fetched into the cache."""
    outside = root.parent / "outside"
    (outside / "weapons").mkdir(parents=True)
    (outside / NAME).write_bytes(CONTENT)
    bundles = root / "SPT_Runtime/user/mods/Guns/bundles"
    bundles.mkdir(parents=True)
    (bundles / "weapons").symlink_to(outside / "weapons")
    files = _offer(server, _entry())

    _fetch(root)

    assert files.called


def test_a_cache_that_was_moved_to_another_disk_is_used(root: Path, server: respx.MockRouter) -> None:
    """The player may have replaced the cache folder itself by a link."""
    elsewhere = root.parent / "elsewhere"
    elsewhere.mkdir()
    (root / "SPT_Runtime/user/cache").symlink_to(elsewhere)
    _offer(server, _entry())

    _fetch(root)

    assert (elsewhere / "bundles" / CRC / NAME).read_bytes() == CONTENT


def test_packed_answers_are_never_unpacked_unseen(root: Path, server: respx.MockRouter) -> None:
    """Send list and file packed twice, although plain ones were asked for.

    A few hundred bytes could fill the memory before a limit sees the first
    piece, so what arrives is judged as it is: such a list cannot be read and
    such a file is damaged.
    """
    packing = {"Content-Encoding": "gzip, gzip"}
    listed = json.dumps([_entry()]).encode()
    lists = server.get(BUNDLES_PATH)
    lists.respond(200, content=gzip.compress(gzip.compress(listed)), headers=packing)
    assert "cannot be read" in _refusal(root)

    lists.respond(200, content=listed)
    files = server.get(path__startswith=BUNDLE_FILE_PATH)
    files.respond(200, content=gzip.compress(gzip.compress(CONTENT)), headers=packing)
    assert NAME in _refusal(root)

    for route in (lists, files):
        request: httpx.Request = route.calls.last.request
        assert request.headers["Accept-Encoding"] == "identity"


# --------------------------------------------------------------------------
# downloads that fail
# --------------------------------------------------------------------------


class Stream(httpx.SyncByteStream):
    """A body that sends one good piece and then breaks off with ``error``."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    def __iter__(self) -> Iterator[bytes]:
        """Send the piece, then fail."""
        yield CONTENT[:100]
        raise self._error


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(httpx.Response(200, content=CONTENT[:-1]), id="cut-short"),
        pytest.param(httpx.Response(200, content=CONTENT + b"x"), id="too-long"),
        pytest.param(httpx.Response(200, content=CONTENT[::-1]), id="damaged"),
        pytest.param(httpx.Response(500, content=CONTENT), id="failing-server"),
        pytest.param(httpx.Response(404), id="unknown-file"),
        pytest.param(httpx.ConnectError("gone"), id="gone"),
        pytest.param(httpx.Response(200, stream=Stream(httpx.ReadError("reset"))), id="breaks-off"),
    ],
)
def test_a_failed_download_is_tried_again_twice(
    root: Path, server: respx.MockRouter, answer: httpx.Response | Exception
) -> None:
    """The third attempt still counts; a file that never arrives whole fails the launch and is not kept."""
    good = httpx.Response(200, content=CONTENT)
    server.get(BUNDLES_PATH).respond(200, json=[_entry()])
    files = server.get(path__startswith=BUNDLE_FILE_PATH)
    files.mock(side_effect=[answer, answer, answer])

    assert NAME in _refusal(root)
    assert files.call_count == 3

    files.mock(side_effect=[answer, answer, good])
    _fetch(root)
    assert _files(root) == {f"{CACHE}/{CRC}/{NAME}": CONTENT}


def test_an_interrupt_leaves_no_partial_file(root: Path, server: respx.MockRouter) -> None:
    """An interrupt is not tried again, and what had arrived is deleted."""
    files = _offer(server, _entry())
    files.mock(return_value=httpx.Response(200, stream=Stream(KeyboardInterrupt())))

    with pytest.raises(KeyboardInterrupt):
        _fetch(root)

    assert files.call_count == 1
    assert not _files(root)


def test_what_a_killed_download_left_is_replaced(root: Path, server: respx.MockRouter) -> None:
    """A partial file of an earlier launch neither counts nor stays, even when it is a link."""
    outside = root.parent / "outside"
    outside.write_bytes(b"mine")
    folder = (root / CACHE / CRC / NAME).parent
    folder.mkdir(parents=True)
    (folder / ".sptmod-part").symlink_to(outside)
    _offer(server, _entry())

    _fetch(root)

    assert _files(root) == {f"{CACHE}/{CRC}/{NAME}": CONTENT}
    assert outside.read_bytes() == b"mine"


def test_too_little_space_is_said_before_anything_is_fetched(
    root: Path, server: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sizes of all missing files count together."""

    def _usage(_path: Path) -> Usage:
        return Usage(0, 0, 2 * len(CONTENT) - 1)

    monkeypatch.setattr(shutil, "disk_usage", _usage)
    files = _offer(server, _entry("one.bundle"), _entry("two.bundle"))

    assert "free space" in _refusal(root)

    assert not files.called


def test_a_cache_that_cannot_be_written_fails_the_launch(root: Path, server: respx.MockRouter) -> None:
    """A file in the way of a folder is named, and the download is not repeated for it."""
    (root / "SPT_Runtime/user/cache").mkdir()
    (root / CACHE).write_text("in the way", encoding="utf-8")
    files = _offer(server, _entry())

    assert "cannot be stored" in _refusal(root)

    assert not files.called


def test_the_launch_log_names_what_went_wrong_in_each_attempt(root: Path, server: respx.MockRouter) -> None:
    """A player who asks for help can show why a file did not arrive."""
    server.get(BUNDLES_PATH).respond(200, content=json.dumps([_entry()]).encode())
    server.get(path__startswith=BUNDLE_FILE_PATH).respond(503)

    _refusal(root)

    log = (root / ".sptmod-launch.log").read_text(encoding="utf-8")
    assert log.count(NAME) == 3
    assert "503" in log

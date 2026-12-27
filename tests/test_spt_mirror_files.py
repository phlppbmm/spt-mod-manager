"""``download_mirror_file``: any file from SPT's mirrors, checked before it is in place.

Covers the order of the addresses, the kinds of checksum, a file that is there
already, stopping and continuing, and the repair of single damaged chunks,
also with servers that ignore the asked-for range or answer it wrongly.
"""

import hashlib
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import respx

from fixtures_forge import recorded_requests
from sptmod.core.errors import ArchiveError, ForgeUnavailableError
from sptmod.core.sptrelease.download import MirrorFile, download_mirror_file

MAIN = "https://main.example/blobs/abc"
OTHER = "https://other.example/blobs/abc"

# A chunk of the file, and how much of a download arrives at a time.
CHUNK = 100_000
ARRIVING = 64 * 1024

CONTENT = hashlib.shake_256(b"blob").digest(3 * CHUNK + 5)
PLAIN = MirrorFile(addresses=(MAIN, OTHER), checksum=hashlib.sha256(CONTENT).hexdigest())
CHUNKED = replace(
    PLAIN,
    size=len(CONTENT),
    chunk_size=CHUNK,
    chunk_checksums=tuple(
        hashlib.sha256(CONTENT[start : start + CHUNK]).hexdigest() for start in range(0, len(CONTENT), CHUNK)
    ),
)


def damaged(*chunks: int) -> bytes:
    """Return the content with the first byte of every chunk in ``chunks`` changed."""
    content = bytearray(CONTENT)
    for chunk in chunks:
        content[chunk * CHUNK] ^= 0xFF
    return bytes(content)


def serving(content: bytes, *, ranged: bool = True) -> Callable[[httpx.Request], httpx.Response]:
    """Return a server with ``content`` that honours ranges, or ignores them."""

    def answer(request: httpx.Request) -> httpx.Response:
        wanted = request.headers.get("Range")
        if wanted is None or not ranged:
            return httpx.Response(200, content=content)
        first, _, last = wanted.removeprefix("bytes=").partition("-")
        start, stop = int(first), int(last) + 1 if last else len(content)
        if start >= len(content):
            return httpx.Response(416)
        return httpx.Response(
            206,
            content=content[start:stop],
            headers={"Content-Range": f"bytes {start}-{min(stop, len(content)) - 1}/{len(content)}"},
        )

    return answer


def down(_request: httpx.Request) -> httpx.Response:
    """Answer as a server that is out of order."""
    return httpx.Response(503)


def leading_nowhere(_request: httpx.Request) -> httpx.Response:
    """Redirect to a host whose name cannot exist."""
    return httpx.Response(302, headers={"Location": "https://xn--zz--a.test/abc"})


def in_turn(*answers: Callable[[httpx.Request], httpx.Response]) -> Callable[[httpx.Request], httpx.Response]:
    """Return a server that answers each request with the next of ``answers``, and then with the last."""
    left = list(answers)

    def answer(request: httpx.Request) -> httpx.Response:
        return (left.pop(0) if len(left) > 1 else left[0])(request)

    return answer


def ranges(route: respx.Route) -> list[str | None]:
    """Return the ``Range`` of every request ``route`` got."""
    return [request.headers.get("Range") for request in recorded_requests(route)]


class Mirrors:
    """The two addresses of the file; both have it unless a test says otherwise."""

    def __init__(self, router: respx.MockRouter) -> None:
        """Serve the right content at both."""
        self.main = router.get(MAIN).mock(side_effect=serving(CONTENT))
        self.other = router.get(OTHER).mock(side_effect=serving(CONTENT))


@pytest.fixture
def mirrors() -> Iterator[Mirrors]:
    """Two mirrors that have the file, and nothing else on the network."""
    with respx.mock(assert_all_called=False) as router:
        yield Mirrors(router)


@pytest.fixture
def target(tmp_path: Path) -> Path:
    """The place for the file, in a folder that does not exist yet."""
    return tmp_path / "patch" / "blob"


@pytest.mark.parametrize(
    "file",
    [
        pytest.param(PLAIN, id="sha256"),
        pytest.param(replace(PLAIN, checksum=PLAIN.checksum.upper()), id="upper-case"),
        pytest.param(
            replace(PLAIN, checksum=hashlib.md5(CONTENT, usedforsecurity=False).hexdigest()), id="md5"
        ),
        pytest.param(replace(PLAIN, size=len(CONTENT)), id="with-size"),
        pytest.param(CHUNKED, id="with-chunks"),
        pytest.param(replace(CHUNKED, chunk_checksums=("0" * 64,)), id="with-chunks-that-do-not-add-up"),
    ],
)
def test_the_file_is_fetched_once_and_nothing_else_is_left(mirrors: Mirrors, target: Path, file: MirrorFile) -> None:
    """One request to the first address is enough, and a second call needs none.

    Only the finished file lies in the folder, because the caller reads it.
    """
    download_mirror_file(file, target)
    download_mirror_file(file, target)

    assert target.read_bytes() == CONTENT
    assert [entry.name for entry in target.parent.iterdir()] == ["blob"]
    assert (ranges(mirrors.main), mirrors.other.call_count) == ([None], 0)


def test_another_file_in_the_place_is_replaced(mirrors: Mirrors, target: Path) -> None:
    """What lies in the place counts only when it has the checksum."""
    target.parent.mkdir()
    target.write_bytes(damaged(1))

    download_mirror_file(PLAIN, target)

    assert target.read_bytes() == CONTENT
    assert mirrors.main.call_count == 1


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(down, id="down"),
        pytest.param(serving(damaged(0)), id="wrong-file"),
        pytest.param(leading_nowhere, id="redirecting-to-an-impossible-host"),
    ],
)
def test_the_next_address_helps_out(
    mirrors: Mirrors, target: Path, answer: Callable[[httpx.Request], httpx.Response]
) -> None:
    """An address that is down or has another file leads to the next one."""
    mirrors.main.mock(side_effect=answer)

    download_mirror_file(PLAIN, target)

    assert target.read_bytes() == CONTENT
    assert mirrors.other.call_count == 1


@pytest.mark.parametrize("address", ["https://xn--zz--a.test/abc", "https://999.1.1.1/abc"])
def test_an_impossible_address_leads_to_the_next(mirrors: Mirrors, target: Path, address: str) -> None:
    """An address no request can be made for counts as one that is down."""
    download_mirror_file(replace(PLAIN, addresses=(address, OTHER)), target)

    assert target.read_bytes() == CONTENT
    assert mirrors.other.call_count == 1


@pytest.mark.parametrize("file", [pytest.param(PLAIN, id="plain"), pytest.param(CHUNKED, id="chunked")])
def test_a_wrong_file_everywhere_is_refused(mirrors: Mirrors, target: Path, file: MirrorFile) -> None:
    """With no address having the right file nothing is put in place, and the attempts end."""
    mirrors.main.mock(side_effect=serving(damaged(1)))
    mirrors.other.mock(side_effect=serving(damaged(1)))

    with pytest.raises(ArchiveError) as error:
        download_mirror_file(file, target)

    assert str(error.value) == (
        "The download of blob is not the file SPT published, so it was not used. Try again later."
    )
    assert not target.exists()

    mirrors.main.mock(side_effect=serving(CONTENT))
    download_mirror_file(file, target)
    assert target.read_bytes() == CONTENT


def test_no_reachable_address_is_an_error_of_its_own(mirrors: Mirrors, target: Path) -> None:
    """With every address down the error says that, not that the file is wrong."""
    for route in (mirrors.main, mirrors.other):
        route.mock(return_value=httpx.Response(503))

    with pytest.raises(ForgeUnavailableError) as error:
        download_mirror_file(PLAIN, target)

    assert str(error.value) == (
        "blob cannot be downloaded right now, because no server that has it could be reached. Try again later."
    )


# --- stopping and continuing -----------------------------------------------


@pytest.mark.parametrize("file", [pytest.param(PLAIN, id="plain"), pytest.param(CHUNKED, id="chunked")])
@pytest.mark.parametrize(
    ("stop_at", "requests"),
    [
        pytest.param(("download", 1), [None, f"bytes={ARRIVING}-"], id="while-downloading"),
        pytest.param(("download", 5), [None], id="with-the-last-bytes"),
        pytest.param(("check", 1), [None], id="while-checking"),
    ],
)
def test_a_stopped_download_goes_on_where_it_was(
    mirrors: Mirrors, target: Path, file: MirrorFile, stop_at: tuple[str, int], requests: list[str | None]
) -> None:
    """What the callback raises comes out unchanged, and nothing is fetched twice.

    The error looks like a failed connection, which would otherwise lead to
    the second address.
    """
    reason = httpx.ReadError("stopped by the player")
    seen: list[str] = []

    def stop(step: str, percent: int, message: str) -> None:
        assert message and 0 <= percent <= 100
        seen.append(step)
        if (step, seen.count(step)) == stop_at:
            raise reason

    with pytest.raises(httpx.ReadError) as stopped:
        download_mirror_file(file, target, stop)
    assert not target.exists()
    download_mirror_file(file, target)

    assert stopped.value is reason
    assert target.read_bytes() == CONTENT
    assert (ranges(mirrors.main), mirrors.other.call_count) == (requests, 0)


# --- repairing damaged chunks ----------------------------------------------


def test_only_the_damaged_chunks_are_fetched_again(mirrors: Mirrors, target: Path) -> None:
    """Two damaged chunks cost two small requests; the shorter last one is one of them."""
    mirrors.main.mock(side_effect=in_turn(serving(damaged(1, 3)), serving(CONTENT)))
    steps: list[str] = []

    def look(step: str, percent: int, message: str) -> None:
        assert message and 0 <= percent <= 100
        steps.append(step)

    download_mirror_file(CHUNKED, target, look)

    assert target.read_bytes() == CONTENT
    assert ranges(mirrors.main) == [
        None,
        f"bytes={CHUNK}-{2 * CHUNK - 1}",
        f"bytes={3 * CHUNK}-{len(CONTENT) - 1}",
    ]
    assert steps[-1] == "check"
    assert mirrors.other.call_count == 0


def test_a_chunk_that_stays_damaged_is_taken_from_the_next_address(mirrors: Mirrors, target: Path) -> None:
    """After three tries at one address the next one supplies that chunk alone."""
    mirrors.main.mock(side_effect=serving(damaged(1)))
    chunk = f"bytes={CHUNK}-{2 * CHUNK - 1}"

    download_mirror_file(CHUNKED, target)

    assert target.read_bytes() == CONTENT
    assert ranges(mirrors.main) == [None, chunk, chunk, chunk]
    assert ranges(mirrors.other) == [chunk]


def test_a_server_that_goes_down_during_the_repair_leads_to_the_next(mirrors: Mirrors, target: Path) -> None:
    """The good chunks stay when the first address stops answering."""
    mirrors.main.mock(side_effect=in_turn(serving(damaged(2)), down))

    download_mirror_file(CHUNKED, target)

    assert target.read_bytes() == CONTENT
    assert ranges(mirrors.other) == [f"bytes={2 * CHUNK}-{3 * CHUNK - 1}"]


def test_a_server_ignoring_ranges_sends_the_whole_file_once(mirrors: Mirrors, target: Path) -> None:
    """One whole answer repairs every damaged chunk, although only a part was asked for."""
    mirrors.main.mock(side_effect=in_turn(serving(damaged(0, 2)), serving(CONTENT, ranged=False)))

    download_mirror_file(CHUNKED, target)

    assert target.read_bytes() == CONTENT
    assert mirrors.main.call_count == 2


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"<html>login</html>", id="web-page"),
        pytest.param(damaged(0) + b"more", id="longer-file"),
        pytest.param(CONTENT[: CHUNK + 7], id="shorter-file"),
        pytest.param(b"", id="empty-file"),
    ],
)
@pytest.mark.parametrize("ranged", [pytest.param(True, id="with-ranges"), pytest.param(False, id="without-ranges")])
def test_a_wrong_server_does_not_spoil_the_file(
    mirrors: Mirrors, target: Path, content: bytes, ranged: bool
) -> None:
    """Whatever length the first server sends, the second one still leads to the right file."""
    mirrors.main.mock(side_effect=serving(content, ranged=ranged))

    download_mirror_file(CHUNKED, target)

    assert target.read_bytes() == CONTENT
    assert mirrors.main.call_count <= 4


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({"Content-Range": f"bytes 0-{CHUNK - 1}/{len(CONTENT)}"}, id="other-part"),
        pytest.param({}, id="unnamed-part"),
    ],
)
def test_a_wrong_part_is_not_written(mirrors: Mirrors, target: Path, headers: dict[str, str]) -> None:
    """A server that answers with another part than asked for changes nothing in the file."""
    mirrors.main.mock(
        side_effect=in_turn(
            serving(damaged(1)), lambda request: httpx.Response(206, content=CONTENT[:CHUNK], headers=headers)
        )
    )

    download_mirror_file(CHUNKED, target)

    assert target.read_bytes() == CONTENT
    assert ranges(mirrors.other) == [f"bytes={CHUNK}-{2 * CHUNK - 1}"]


def test_chunks_that_contradict_the_whole_file_are_refused(mirrors: Mirrors, target: Path) -> None:
    """With every chunk right but the whole file wrong there is nothing to repair."""
    contradicting = replace(CHUNKED, checksum="0" * 64)

    with pytest.raises(ArchiveError, match="not the file SPT published"):
        download_mirror_file(contradicting, target)

    assert (mirrors.main.call_count, mirrors.other.call_count) == (1, 1)
    assert not list(target.parent.iterdir())

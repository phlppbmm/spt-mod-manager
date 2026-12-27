"""The SPT releases a new installation is made with: which are offered, how they arrive, and what is refused.

The game is a small synthetic one. The releases come from a mocked list, whose
entries have a download of their own or, like 5.0, only one on SPT's mirrors.
"""

import base64
import hashlib
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import py7zr
import pytest
import respx

from fixture_types import MakeArchive
from fixtures_spt import SPT_MIRROR_URL_ENV, SPT_RELEASE_LIST_URL, SPT_RELEASE_URL_ENV, SptReleaseSource
from new_installations import (
    BUILD,
    LEFTOVERS,
    OLDER_BUILD,
    SERVER,
    SPT,
    contents,
    finished_installation,
    make_game,
    offer_release,
    release_files,
)
from sptmod.core import services
from sptmod.core.errors import (
    ArchiveError,
    ForgeUnavailableError,
    InstallationCancelledError,
    SptmodError,
    SptReleaseUnavailableError,
)
from sptmod.core.game_dir import is_game_dir

# Every creation waits several times until the disk has written everything.
pytestmark = pytest.mark.timeout(60)

UNFINISHED = "sptmod-unfinished"
MIRROR_HOST = "http://localhost"
MIRRORED = f"SPT-{SPT}-{BUILD}-6f2bddd.7z"


@pytest.fixture
def live(tmp_path: Path) -> Path:
    """The player's own game."""
    return make_game(tmp_path / "live")


@pytest.fixture
def target(tmp_path: Path) -> Path:
    """The folder for the new installation; it does not exist yet."""
    return tmp_path / "games/SPT5"


@pytest.fixture
def source(spt_release_source: SptReleaseSource, make_archive: MakeArchive) -> SptReleaseSource:
    """A release source that offers the release for the game."""
    offer_release(spt_release_source, make_archive)
    return spt_release_source


def _without(*names: str) -> dict[str, str | bytes]:
    return {name: content for name, content in release_files().items() if name not in names}


@pytest.mark.parametrize(
    ("files", "words"),
    [
        pytest.param(_without("winhttp.dll"), "winhttp.dll", id="without-the-loader"),
        pytest.param(_without(f"{SERVER}/SPT.Server.dll"), "SPT.Server.dll", id="without-the-server-code"),
        pytest.param({**release_files(), "winhttp.dll": ""}, "winhttp.dll", id="empty-file"),
        pytest.param({"readme.txt": "hello"}, "not a complete SPT", id="no-release"),
        pytest.param({**release_files(), "SPT/SPT.Server.exe": "x"}, "more than one", id="two-servers"),
        pytest.param(release_files(build=OLDER_BUILD), f"made for build {OLDER_BUILD}", id="for-another-game"),
        pytest.param({**release_files(), ".git/config": "[core]"}, "no SPT release has: .git", id="brings-records"),
        pytest.param({**release_files(), "dotnet/.GIT/config": "x"}, "no SPT release has", id="records-below"),
        pytest.param({**release_files(), f"{UNFINISHED}/state.json": "{}"}, "no SPT release has", id="our-folder"),
        pytest.param({**release_files(), "../evil.txt": "x"}, "unsafe path", id="leaves-the-folder"),
    ],
)
def test_a_release_that_is_not_one_is_refused_and_fetched_again(
    live: Path,
    target: Path,
    spt_release_source: SptReleaseSource,
    make_archive: MakeArchive,
    files: dict[str, str | bytes],
    words: str,
) -> None:
    """Nothing of it reaches the copy, and a corrected download is fetched afresh."""
    spt_release_source.offer(
        make_archive(files, "zip"), version=SPT, client_build=str(BUILD), size_published=False
    )

    with pytest.raises(ArchiveError, match=words):
        services.create_new_installation(live, target, SPT)

    assert not is_game_dir(target)
    assert not (target.parent / "evil.txt").exists()
    offer_release(spt_release_source, make_archive)
    services.create_new_installation(live, target, SPT)
    assert contents(target) == finished_installation(live)


def test_a_release_that_names_no_build_inside_is_taken_by_its_listing(
    live: Path, target: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """The listing said which game it needs, so a configuration without one is no reason to refuse it."""
    files = {**release_files(), f"{SERVER}/SPT_Data/configs/core.json": "{}"}
    spt_release_source.offer(make_archive(files, "7z"), version=SPT, client_build=str(BUILD))

    services.create_new_installation(live, target, SPT)

    assert services.status(target).spt_version == SPT


def _with_a_link(folder: Path) -> Path:
    """Pack a 7z that holds a link."""
    (folder / "real").write_text("text", encoding="utf-8")
    (folder / "link").symlink_to("real")
    with py7zr.SevenZipFile(folder / "with-link.7z", "w") as packed:
        packed.write(folder / "real", "real")
        packed.write(folder / "link", "link")
    return folder / "with-link.7z"


def _absurdly_large(folder: Path) -> Path:
    """Write a small zip whose list of contents announces more than 20 GB."""
    path = folder / "large.zip"
    with zipfile.ZipFile(path, "w") as packed:
        for number in range(6):
            packed.writestr(f"{number}.bin", b"x")
    raw = path.read_bytes()
    pieces = raw.split(b"PK\x01\x02")
    path.write_bytes(
        b"PK\x01\x02".join([pieces[0], *(piece[:20] + b"\xf0\xff\xff\xff" + piece[24:] for piece in pieces[1:])])
    )
    return path


def _not_an_archive(folder: Path) -> Path:
    path = folder / "page.html"
    path.write_text("<html>not found</html>", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("build", "words"),
    [
        pytest.param(_with_a_link, "no SPT release has: link", id="link"),
        pytest.param(_absurdly_large, "far too large", id="absurd-size"),
        pytest.param(_not_an_archive, "cannot be read", id="no-archive"),
    ],
)
def test_a_hostile_or_broken_archive_changes_nothing(
    tmp_path: Path,
    live: Path,
    target: Path,
    spt_release_source: SptReleaseSource,
    build: Callable[[Path], Path],
    words: str,
) -> None:
    """The copy stays as it was and the folder never looks finished."""
    spt_release_source.offer(build(tmp_path), version=SPT, client_build=str(BUILD))

    with pytest.raises(ArchiveError, match=words):
        services.create_new_installation(live, target, SPT)

    assert contents(target / UNFINISHED / "client").keys() == contents(live).keys() - set(LEFTOVERS)
    # What was unpacked is gone, so nothing of it stands in the way of the next attempt.
    assert not (target / UNFINISHED / "release").exists()


def test_only_releases_that_can_be_installed_are_offered(
    spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """The highest version is first; one without download, build or a supported layout is left out."""
    archive = make_archive({"a": "b"}, "zip")
    for version, build in (("4.1.5", "40743"), (SPT, str(BUILD)), ("4.1.6", ""), ("3.11.4", "35392")):
        spt_release_source.offer(archive, version=version, client_build=build)
    spt_release_source.announce("5.0.1", client_build=str(BUILD))

    offered = services.list_installable_releases()

    assert [(entry.spt_version, entry.client_build) for entry in offered] == [(SPT, BUILD), ("4.1.5", 40743)]
    assert offered[0].download_size == archive.stat().st_size


def test_an_outage_without_a_stored_listing_is_explained(live: Path, spt_release_source: SptReleaseSource) -> None:
    """There is nothing to plan with, so the failure of the source reaches the player."""
    spt_release_source.unavailable()

    with pytest.raises(SptReleaseUnavailableError, match="not available right now"):
        services.plan_new_installation(live)


@pytest.mark.parametrize("wanted", [None, "9.9.9"], ids=["newest", "unknown"])
@pytest.mark.usefixtures("spt_release_source")
def test_a_version_nobody_offers_is_refused(live: Path, wanted: str | None) -> None:
    """The plan names the version, or says that there is none at all."""
    with pytest.raises(SptReleaseUnavailableError, match=wanted or "No SPT version"):
        services.plan_new_installation(live, spt_version=wanted)


def test_listing_always_asks_and_an_outage_hides_nothing(source: SptReleaseSource, make_archive: MakeArchive) -> None:
    """A release published a moment ago appears, and while the source is down the stored listing answers."""
    assert len(services.list_installable_releases()) == 1
    offer_release(source, make_archive, "5.0.1")
    assert [entry.spt_version for entry in services.list_installable_releases()] == ["5.0.1", SPT]

    source.unavailable()

    assert [entry.spt_version for entry in services.list_installable_releases()] == ["5.0.1", SPT]


def test_planning_again_asks_the_source_only_for_what_is_new(
    live: Path, target: Path, source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """The app plans with every change of the choices, and the source allows few requests an hour.

    Setup: a version from the stored listing, then one that was published
    after it, then no version at all, which means the newest one there is.
    """
    services.list_installable_releases()
    for _ in range(3):
        services.plan_new_installation(live, target, SPT)
    assert source.list_calls == 1

    offer_release(source, make_archive, "5.0.1")
    assert services.plan_new_installation(live, target, "5.0.1").spt_version == "5.0.1"
    assert source.list_calls == 2

    offer_release(source, make_archive, "5.0.2")
    assert services.plan_new_installation(live, target).spt_version == "5.0.2"


class Mirrors:
    """SPT 5.0 as it is published: listed without a download, which two mirrors have."""

    def __init__(self, router: respx.MockRouter, archive: Path) -> None:
        """Publish the release and serve ``archive`` on both mirrors."""
        self.body = archive.read_bytes()
        SptReleaseSource(router, SPT_RELEASE_LIST_URL).announce(SPT, client_build=str(BUILD))
        # The mirrors do not say how big the file is.
        router.head().mock(return_value=httpx.Response(405))
        self.routes = [router.get(f"{MIRROR_HOST}/{name}/{MIRRORED}") for name in ("first", "second")]
        checksum = base64.b64encode(hashlib.md5(self.body, usedforsecurity=False).digest()).decode()
        addresses = [
            {"DownloadUrl": f"{MIRROR_HOST}/{name}/{MIRRORED}", "Hash": checksum} for name in ("first", "second")
        ]
        entry = {"SPTVersion": "5.0", "ClientVersion": str(BUILD), "Mirrors": addresses}
        router.get(f"{MIRROR_HOST}/release.json").mock(return_value=httpx.Response(200, json={"Releases": [entry]}))
        self.serve(self.body, self.body)

    def serve(self, *bodies: bytes | None) -> None:
        """Let each mirror send its body, and be down for ``None``."""
        for route, body in zip(self.routes, bodies, strict=True):
            route.mock(return_value=httpx.Response(503) if body is None else httpx.Response(200, content=body))


@pytest.fixture
def mirrors(monkeypatch: pytest.MonkeyPatch, make_archive: MakeArchive) -> Iterator[Mirrors]:
    """The mirrors with the complete release."""
    monkeypatch.setenv(SPT_RELEASE_URL_ENV, SPT_RELEASE_LIST_URL)
    monkeypatch.setenv(SPT_MIRROR_URL_ENV, MIRROR_HOST)
    with respx.mock(assert_all_called=False) as router:
        yield Mirrors(router, make_archive(release_files(), "7z"))


@pytest.mark.usefixtures("mirrors")
def test_a_release_from_a_mirror_is_installed_and_no_step_comes_back(live: Path, target: Path) -> None:
    """The reported steps follow the plan, though the download is checked after it arrived.

    Setup: nobody says how big the download is, so the plan estimates it
    instead of saying that there is none.
    """
    steps: list[str] = []
    messages: list[str] = []

    def note(step: str, percent: int, message: str) -> None:
        del percent
        steps.append(step)
        messages.append(message)

    assert services.list_installable_releases()[0].download_size is None
    plan = services.plan_new_installation(live, target, SPT)
    services.create_new_installation(live, target, SPT, note)

    assert plan.download_size == 1_000_000_000
    planned = [step.name for step in plan.steps]
    assert [planned.index(step) for step in steps] == sorted(planned.index(step) for step in steps)
    assert any("checking the download" in message for message in messages)
    assert contents(target) == finished_installation(live)


def test_a_wrong_file_on_the_first_mirror_leads_to_the_second(live: Path, target: Path, mirrors: Mirrors) -> None:
    """Only the file SPT published is used, whoever has it."""
    mirrors.serve(b"something else", mirrors.body)

    services.create_new_installation(live, target, SPT)

    assert [route.called for route in mirrors.routes] == [True, True]
    assert contents(target) == finished_installation(live)


@pytest.mark.parametrize(
    ("bodies", "error", "words"),
    [
        pytest.param((b"wrong", b"wrong"), ArchiveError, "not the file SPT published", id="wrong-files"),
        pytest.param((None, None), ForgeUnavailableError, "no server that has it", id="unreachable"),
    ],
)
def test_without_a_mirror_that_has_the_release_the_creation_waits(
    live: Path,
    target: Path,
    mirrors: Mirrors,
    bodies: tuple[bytes | None, bytes | None],
    error: type[SptmodError],
    words: str,
) -> None:
    """The reason names SPT and not the Forge, which has nothing to do with it, and a later call completes it."""
    mirrors.serve(*bodies)

    with pytest.raises(error, match=words) as refused:
        services.create_new_installation(live, target, SPT)

    assert "forge" not in str(refused.value).lower()
    assert not is_game_dir(target)
    mirrors.serve(mirrors.body, mirrors.body)
    services.create_new_installation(live, target, SPT)
    assert contents(target) == finished_installation(live)


def test_cancelling_works_while_the_download_is_checked(live: Path, target: Path, mirrors: Mirrors) -> None:
    """The check takes seconds for a real release; what arrived is kept, so nothing is fetched again."""

    def cancel(step: str, percent: int, message: str) -> None:
        del step, percent
        if "checking the download" in message:
            services.cancel_new_installation(target)

    with pytest.raises(InstallationCancelledError):
        services.create_new_installation(live, target, SPT, cancel)

    mirrors.serve(None, None)
    services.create_new_installation(live, target, SPT)
    assert contents(target) == finished_installation(live)

"""SPT releases whose archive lies on SPT's mirrors only.

Covers how the release client completes the published releases with the mirror
manifest -- which hosts are asked, which addresses, checksums and sizes count,
and that nothing about it can fail the list -- and how the archive is
downloaded: from the mirrors in their order, checked against the published
checksum before anything is unpacked, also when it was downloaded earlier, and
continued after a stop. The last part is about stored listings that lack such
a download.
"""

import base64
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from typer.testing import CliRunner

from fixture_types import JsonDict, MakeArchive
from fixtures_forge import recorded_requests
from fixtures_spt import (
    BUILD,
    INSTALLED,
    NEW,
    NEWEST,
    SPT_MIRROR_URL_ENV,
    SPT_RELEASE_LIST_URL,
    SPT_RELEASE_URL_ENV,
    SptReleaseSource,
    release_subjects,
    spt_release_members,
)
from github_json import asset_json, release_json, release_without_asset_json
from sptmod.cli import app
from sptmod.core import services
from sptmod.core.errors import ArchiveError, ForgeUnavailableError, SptReleaseUnavailableError
from sptmod.core.sptrelease.client import (
    DEFAULT_MIRROR_HOSTS,
    DEFAULT_RELEASES_URLS,
    MANIFEST_MAX_BYTES,
    SptMirror,
    SptRelease,
    SptReleaseClient,
)
from sptmod.core.sptrelease.download import download_release
from sptmod.core.sptrelease.listing import installable_releases
from sptmod.core.workspace import download_cache_dir, spt_release_cache_dir

MIRROR_HOST = "http://localhost"
MANIFEST_URL = f"{MIRROR_HOST}/release.json"
DEFAULT_MANIFEST_URLS = [f"{host}/release.json" for host in DEFAULT_MIRROR_HOSTS]
ARCHIVE_NAME = f"SPT-{NEW}-40743-6f2bddd.7z"
FIRST = f"http://localhost/first/{ARCHIVE_NAME}"
SECOND = f"http://localhost/second/{ARCHIVE_NAME}"
UNTOUCHED = [f"chore: clean SPT {INSTALLED}"]

# How much of a download arrives at a time, and so the smallest part that is kept.
PART = 64 * 1024

MD5 = hashlib.md5(b"release", usedforsecurity=False)
SHA256 = hashlib.sha256(b"release")
MD5_TEXT = base64.b64encode(MD5.digest()).decode()


def mirror_json(url: str, body: bytes = b"release", **overrides: Any) -> JsonDict:
    """Build a mirror entry for ``body`` at ``url``, with the base64 MD5 SPT publishes."""
    digest = hashlib.md5(body, usedforsecurity=False).digest()
    return {"Name": "Main", "DownloadUrl": url, "Hash": base64.b64encode(digest).decode(), **overrides}


def manifest_json(*mirrors: JsonDict) -> JsonDict:
    """Build a manifest whose only release has ``mirrors``."""
    return {"Releases": [{"SPTVersion": "4.1", "ClientVersion": "40743", "Mirrors": list(mirrors)}]}


@pytest.fixture
def router(monkeypatch: pytest.MonkeyPatch) -> Iterator[respx.MockRouter]:
    """A router every request lands on, with no release source or mirror named.

    Its route ``sizes`` takes every question for the size of a file, and by
    itself knows none.
    """
    monkeypatch.delenv(SPT_RELEASE_URL_ENV, raising=False)
    monkeypatch.delenv(SPT_MIRROR_URL_ENV, raising=False)
    with respx.mock(assert_all_called=False) as mocked:
        mocked.head(name="sizes").mock(return_value=httpx.Response(405))
        yield mocked


class _Chunks(httpx.SyncByteStream):
    """A response body without an announced size."""

    def __init__(self, body: bytes) -> None:
        """Serve ``body``."""
        self._body = body

    def __iter__(self) -> Iterator[bytes]:
        """Send the body in parts."""
        for start in range(0, len(self._body), PART):
            yield self._body[start : start + PART]


class _Interrupted(_Chunks):
    """A response body that breaks off."""

    def __iter__(self) -> Iterator[bytes]:
        """Send the body, then lose the connection."""
        yield from super().__iter__()
        raise httpx.ReadError("cut")


def ranges(route: respx.Route) -> list[str | None]:
    """Return the ``Range`` of every request ``route`` got."""
    return [request.headers.get("Range") for request in recorded_requests(route)]


class Mirrored:
    """A release source listing 4.1.1 without a download, and two mirrors that have it."""

    def __init__(self, routes: respx.MockRouter, archive: bytes) -> None:
        """Publish the release and serve ``archive`` on both mirrors."""
        self.router = routes
        self.archive = archive
        self.source = SptReleaseSource(routes, SPT_RELEASE_LIST_URL)
        self.source.announce(NEW)
        self.manifest = routes.get(MANIFEST_URL)
        self.first = routes.get(FIRST)
        self.second = routes.get(SECOND)
        self.name(mirror_json(FIRST, archive), mirror_json(SECOND, archive))
        for route in (self.first, self.second):
            route.mock(return_value=httpx.Response(200, content=archive))

    def name(self, *mirrors: JsonDict) -> None:
        """Let the manifest name ``mirrors``."""
        self.manifest.mock(return_value=httpx.Response(200, json=manifest_json(*mirrors)))

    def serve_ranges(self, request: httpx.Request) -> httpx.Response:
        """Answer with the archive, or with the rest of it from the asked-for byte on."""
        start = int(request.headers.get("Range", "bytes=0-")[len("bytes=") : -1])
        size = len(self.archive)
        return httpx.Response(
            206 if start else 200,
            content=self.archive[start:],
            headers={"Content-Range": f"bytes {start}-{size - 1}/{size}"} if start else {},
        )

    def downloads(self) -> tuple[int, int]:
        """Return how often each mirror was asked for the archive."""
        return self.first.call_count, self.second.call_count


@pytest.fixture
def mirrored(
    router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, make_archive: MakeArchive
) -> Mirrored:
    """SPT 4.1.1 on two mirrors, with the source and the mirror host named by the environment.

    The archive is larger than the 64 KiB a download arrives in, because no
    smaller part is ever kept.
    """
    monkeypatch.setenv(SPT_RELEASE_URL_ENV, SPT_RELEASE_LIST_URL)
    monkeypatch.setenv(SPT_MIRROR_URL_ENV, MIRROR_HOST)
    large = {"SPT_Runtime/SPT_Data/images/large.png": hashlib.shake_256(b"large").digest(200_000)}
    return Mirrored(router, make_archive({**spt_release_members(NEW, BUILD), **large}, "zip").read_bytes())


def publish(routes: respx.MockRouter, *releases: JsonDict) -> None:
    """Let the first default release source list ``releases`` and the others nothing."""
    current, *others = DEFAULT_RELEASES_URLS
    routes.get(current).mock(return_value=httpx.Response(200, json=list(releases)))
    for url in others:
        routes.get(url).mock(return_value=httpx.Response(200, json=[]))


def unassisted(version: str) -> JsonDict:
    """Build the release entry of ``version`` without an asset."""
    return release_without_asset_json(tag_name=version, name=f"SPT {version} (48982)")


def read_releases() -> dict[str, SptRelease]:
    """Return what a default client reads, by version."""
    with SptReleaseClient() as client:
        return {release.version: release for release in client.releases()}


# --- what the manifest adds to the published releases ----------------------


def test_the_manifest_supplies_the_download_a_release_lacks(router: respx.MockRouter) -> None:
    """A listed release without an asset gets the mirrors, everything else stays as it was.

    The manifest names 5.0.0, which GitHub lists without an asset, 4.1.2, which
    has one there, and 6.0.0, which GitHub does not list. Only 5.0.0 may change:
    the older release keeps its address, and the unlisted one has no date.
    """
    publish(router, unassisted("5.0.0"), release_json())
    main, other = (f"https://{host}.example/releases/SPT-5.0.0-48982-6f2bddd.7z" for host in ("main", "other"))
    listed_elsewhere = [f"https://main.example/releases/SPT-{version}-1-abc.7z" for version in ("4.1.2", "6.0.0")]
    manifest = manifest_json(*(mirror_json(url) for url in (main, other, *listed_elsewhere)))
    router.get(DEFAULT_MANIFEST_URLS[0]).mock(return_value=httpx.Response(200, json=manifest))

    releases = read_releases()

    assert set(releases) == {"5.0.0", "4.1.2"}
    assert releases["4.1.2"].download_url.startswith("https://github.com/")
    assert releases["4.1.2"].content_length == 123456789
    assert not releases["4.1.2"].mirrors
    added = releases["5.0.0"]
    assert added.client_build == "48982"
    assert added.download_url == main
    assert added.archive_name == "SPT-5.0.0-48982-6f2bddd.7z"
    assert added.content_length is None
    assert added.mirrors == (SptMirror(main, MD5.hexdigest()), SptMirror(other, MD5.hexdigest()))


def test_the_manifest_is_not_asked_when_every_release_has_a_download(router: respx.MockRouter) -> None:
    """Releases that all have an asset are listed without a request to the mirrors."""
    publish(router, release_json())
    manifests = [router.get(url) for url in DEFAULT_MANIFEST_URLS]

    assert set(read_releases()) == {"4.1.2"}
    assert [route.call_count for route in manifests] == [0] * len(manifests)


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param({"side_effect": httpx.ConnectError("boom")}, id="unreachable"),
        pytest.param({"return_value": httpx.Response(503)}, id="error-status"),
        pytest.param({"return_value": httpx.Response(200, content=b"<html>")}, id="no-json"),
        pytest.param({"return_value": httpx.Response(200, json=[])}, id="not-an-object"),
        pytest.param({"return_value": httpx.Response(200, json={"Releases": None})}, id="without-releases"),
        pytest.param({"return_value": httpx.Response(200, json={"Releases": []})}, id="naming-none"),
        pytest.param(
            {"return_value": httpx.Response(302, headers={"Location": "http://plain.example/release.json"})},
            id="redirecting-to-plain-http",
        ),
    ],
)
def test_the_next_host_is_asked_when_one_has_no_manifest(router: respx.MockRouter, broken: dict[str, Any]) -> None:
    """A host that gives no manifest leads to the next, and the first good answer ends the search."""
    publish(router, unassisted("5.0.0"))
    url = "https://main.example/SPT-5.0.0-48982-6f2bddd.7z"
    first, second, *rest = [router.get(manifest) for manifest in DEFAULT_MANIFEST_URLS]
    first.mock(**broken)
    unsafe = manifest_json(mirror_json("https://unsafe.example/SPT-5.0.0-48982-6f2bddd.7z"))
    router.get("http://plain.example/release.json").mock(return_value=httpx.Response(200, json=unsafe))
    second.mock(return_value=httpx.Response(200, json=manifest_json(mirror_json(url))))

    assert read_releases()["5.0.0"].download_url == url
    assert (first.call_count, second.call_count) == (1, 1)
    assert [route.call_count for route in rest] == [0] * len(rest)


def test_the_list_works_when_no_host_has_a_manifest(router: respx.MockRouter) -> None:
    """With every mirror down the releases are listed, only without the missing download."""
    publish(router, unassisted("5.0.0"), release_json())
    for url in DEFAULT_MANIFEST_URLS:
        router.get(url).mock(side_effect=httpx.ConnectTimeout("slow"))

    releases = read_releases()

    assert releases["5.0.0"].download_url == ""
    assert releases["4.1.2"].download_url


@pytest.mark.parametrize(
    ("hashes", "checksum"),
    [
        pytest.param({}, MD5.hexdigest(), id="md5"),
        pytest.param({"Sha256": SHA256.hexdigest().upper()}, SHA256.hexdigest(), id="sha256-preferred"),
        pytest.param({"Sha256": "abc"}, MD5.hexdigest(), id="unusable-sha256"),
        pytest.param({"Hash": None, "Sha256": SHA256.hexdigest()}, SHA256.hexdigest(), id="sha256-alone"),
        pytest.param({"Hash": None}, None, id="none"),
        pytest.param({"Hash": "tdxP"}, None, id="too-short"),
        pytest.param({"Hash": "no base64 é"}, None, id="unreadable"),
    ],
)
def test_a_mirror_counts_only_with_a_checksum(
    router: respx.MockRouter, hashes: JsonDict, checksum: str | None
) -> None:
    """The SHA-256 wins over the MD5, and a mirror with neither is not offered.

    Nothing else tells a wrong archive from the right one, so a download
    nobody can check must not appear.
    """
    publish(router, unassisted("5.0.0"))
    entry = mirror_json("https://main.example/SPT-5.0.0-48982-6f2bddd.7z", **hashes)
    router.get(DEFAULT_MANIFEST_URLS[0]).mock(return_value=httpx.Response(200, json=manifest_json(entry)))

    release = read_releases()["5.0.0"]

    assert [mirror.checksum for mirror in release.mirrors] == ([] if checksum is None else [checksum])
    assert bool(release.download_url) == (checksum is not None)


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("http://main.example/SPT-5.0.0-48982-6f2bddd.7z", id="not-encrypted"),
        pytest.param("ftp://main.example/SPT-5.0.0-48982-6f2bddd.7z", id="other-scheme"),
        pytest.param("https://main.example/SPT-latest.7z", id="without-a-version"),
        pytest.param("https://main.example/SPT-5.0.0-48982.exe", id="no-archive"),
        pytest.param("https://[main/SPT-5.0.0-48982-6f2bddd.7z", id="malformed"),
        pytest.param("https://999.1.1.1/SPT-5.0.0-48982-6f2bddd.7z", id="impossible-ip-address"),
        pytest.param("https://xn--zz--a.test/SPT-5.0.0-48982-6f2bddd.7z", id="impossible-host-name"),
        pytest.param(f"https://main.example/{'a/' * 40_000}SPT-5.0.0-48982-6f2bddd.7z", id="too-long"),
        pytest.param(None, id="missing"),
    ],
)
def test_an_unusable_address_in_the_official_manifest_is_ignored(router: respx.MockRouter, url: str) -> None:
    """Only https addresses of a versioned archive are taken from SPT's own manifest."""
    publish(router, unassisted("5.0.0"))
    router.get(DEFAULT_MANIFEST_URLS[0]).mock(return_value=httpx.Response(200, json=manifest_json(mirror_json(url))))

    assert read_releases()["5.0.0"].download_url == ""


@pytest.mark.parametrize("named", [pytest.param(False, id="none-named"), pytest.param(True, id="one-named")])
def test_a_named_release_source_leaves_the_official_manifests_alone(
    router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    """With SPTMOD_SPT_RELEASE_URL set, only a manifest that is named too is asked.

    A test or a private source must not reach SPT's servers. The named
    manifest may use plain http, because it is one the user picked.
    """
    monkeypatch.setenv(SPT_RELEASE_URL_ENV, SPT_RELEASE_LIST_URL)
    if named:
        monkeypatch.setenv(SPT_MIRROR_URL_ENV, MIRROR_HOST)
    SptReleaseSource(router, SPT_RELEASE_LIST_URL).announce(NEW)
    official = [router.get(url) for url in DEFAULT_MANIFEST_URLS]
    own = router.get(MANIFEST_URL).mock(return_value=httpx.Response(200, json=manifest_json(mirror_json(FIRST))))

    assert read_releases()[NEW].download_url == (FIRST if named else "")
    assert own.call_count == int(named)
    assert [route.call_count for route in official] == [0] * len(official)


# --- downloading from the mirrors ------------------------------------------


def test_a_release_is_installed_from_the_first_mirror(spt_game_dir: Path, mirrored: Mirrored) -> None:
    """The release is listed as downloadable without a size and installed from the first mirror.

    Installing it again uses the downloaded file, because its checksum fits.
    """
    listed = services.list_spt_releases(spt_game_dir)
    applied = services.apply_spt_release(spt_game_dir, NEW)
    again = services.apply_spt_release(spt_game_dir, NEW)

    assert [(entry.downloadable, entry.content_length) for entry in listed.releases] == [(True, None)]
    assert (applied.previous_version, applied.version, again.commit) == (INSTALLED, NEW, "")
    assert release_subjects(spt_game_dir)[0] == f"spt: {NEW}"
    assert mirrored.downloads() == (1, 0)


def test_the_command_line_lists_and_installs_a_mirrored_release(
    spt_game_dir: Path, monkeypatch: pytest.MonkeyPatch, mirrored: Mirrored
) -> None:
    """``spt list`` offers a release of unknown size, and ``spt update`` installs it."""
    monkeypatch.chdir(spt_game_dir)

    listed = CliRunner().invoke(app, ["spt", "list"])
    updated = CliRunner().invoke(app, ["spt", "update", NEW, "--yes"])

    assert listed.exit_code == 0, listed.output
    assert "yes" in next(line for line in listed.output.splitlines() if NEW in line)
    assert updated.exit_code == 0, updated.output
    assert mirrored.downloads() == (1, 0)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({"side_effect": httpx.ConnectError("boom")}, id="unreachable"),
        pytest.param({"return_value": httpx.Response(404)}, id="gone"),
        pytest.param({"return_value": httpx.Response(200, content=b"<html>login</html>")}, id="wrong-file"),
    ],
)
def test_the_second_mirror_helps_out(spt_game_dir: Path, mirrored: Mirrored, answer: dict[str, Any]) -> None:
    """A mirror that is unreachable or has the wrong file leads to the next one."""
    mirrored.first.mock(**answer)

    services.apply_spt_release(spt_game_dir, NEW)

    assert release_subjects(spt_game_dir)[0] == f"spt: {NEW}"
    assert mirrored.downloads() == (1, 1)


@pytest.mark.parametrize("other", [pytest.param(200, id="both-wrong"), pytest.param(503, id="other-unreachable")])
def test_a_release_no_mirror_has_right_is_refused(spt_game_dir: Path, mirrored: Mirrored, other: int) -> None:
    """Wrong archives everywhere change nothing and are not kept.

    The served file is a complete, installable SPT, only not the published
    one, so nothing but the checksum can refuse it. Once the mirrors are right
    again the next attempt works.
    """
    services.list_spt_releases(spt_game_dir)
    right = mirrored.archive
    mirrored.first.mock(return_value=httpx.Response(200, content=right + b"\0"))
    mirrored.second.mock(return_value=httpx.Response(other, content=right + b"\0"))

    with pytest.raises(ArchiveError) as error:
        services.apply_spt_release(spt_game_dir, NEW)

    assert str(error.value) == (
        f"The download of SPT {NEW} is not the file SPT published, so it was not used. "
        "Nothing was changed. Try again later."
    )
    assert release_subjects(spt_game_dir) == UNTOUCHED
    assert not list(download_cache_dir().rglob("*.7z"))

    mirrored.first.mock(return_value=httpx.Response(200, content=right))
    services.apply_spt_release(spt_game_dir, NEW)
    assert release_subjects(spt_game_dir)[0] == f"spt: {NEW}"


def test_unreachable_mirrors_are_named_as_the_reason(spt_game_dir: Path, mirrored: Mirrored) -> None:
    """With no mirror answering, the refusal says so and nothing is changed."""
    mirrored.first.mock(side_effect=httpx.ConnectError("boom"))
    mirrored.second.mock(return_value=httpx.Response(503))

    with pytest.raises(ForgeUnavailableError) as error:
        services.apply_spt_release(spt_game_dir, NEW)

    assert str(error.value) == (
        f"SPT {NEW} cannot be downloaded right now, because no server that has it could be reached. "
        "Nothing was changed. Try again later."
    )
    assert release_subjects(spt_game_dir) == UNTOUCHED


def test_a_damaged_earlier_download_is_fetched_again(spt_game_dir: Path, mirrored: Mirrored) -> None:
    """An archive kept from before is checked too, and replaced from the same mirror.

    The file changed on the disk after the first installation, so the first
    mirror has to be asked again although nothing is wrong with it.
    """
    services.apply_spt_release(spt_game_dir, NEW)
    services.revert_spt_update(spt_game_dir)
    (kept,) = download_cache_dir().rglob("*.7z")
    kept.write_bytes(b"damaged")

    services.apply_spt_release(spt_game_dir, NEW)

    assert release_subjects(spt_game_dir)[0] == f"spt: {NEW}"
    assert mirrored.downloads() == (2, 0)


def test_an_interrupted_wrong_file_does_not_spoil_the_right_one(spt_game_dir: Path, mirrored: Mirrored) -> None:
    """A part left by a wrong file is given up once the finished download does not fit.

    The first mirror sends the start of another upload and breaks off. The
    second continues that part, which cannot fit, so it is asked again for the
    whole file.
    """
    mirrored.first.mock(return_value=httpx.Response(200, stream=_Interrupted(b"x" * PART)))
    mirrored.second.mock(side_effect=mirrored.serve_ranges)

    services.apply_spt_release(spt_game_dir, NEW)

    assert release_subjects(spt_game_dir)[0] == f"spt: {NEW}"
    assert ranges(mirrored.second) == [f"bytes={PART}-", None]


def test_a_damaged_earlier_download_is_not_blamed_on_silent_mirrors(spt_game_dir: Path, mirrored: Mirrored) -> None:
    """With a damaged kept archive and no mirror answering, the refusal names the mirrors."""
    services.apply_spt_release(spt_game_dir, NEW)
    services.revert_spt_update(spt_game_dir)
    (kept,) = download_cache_dir().rglob("*.7z")
    kept.write_bytes(b"damaged")
    for route in (mirrored.first, mirrored.second):
        route.mock(return_value=httpx.Response(503))

    with pytest.raises(ForgeUnavailableError, match="no server that has it could be reached"):
        services.apply_spt_release(spt_game_dir, NEW)


def test_a_wrong_archive_never_replaces_a_checked_one(mirrored: Mirrored) -> None:
    """A second download that turns out wrong leaves the archive of the first in place.

    While the first mirror sends a wrong file, another sptmod finishes the
    right one. What that one was told is checked has to stay so.
    """
    (release,) = installable_releases()
    mirrored.first.mock(return_value=httpx.Response(200, content=mirrored.archive + b"\0"))
    checked: list[Path] = []
    seen: list[bool] = []

    def look(step: str, percent: int, message: str) -> None:
        assert step and message and 0 <= percent <= 100
        if not checked:
            checked.append(download_release(release))
        seen.append(checked[0].read_bytes() == mirrored.archive)

    download_release(release, look)

    assert len(seen) > 1
    assert all(seen)


def test_a_mirror_with_an_outdated_checksum_costs_one_download(mirrored: Mirrored) -> None:
    """An archive kept from the second mirror is used although the first one names another checksum.

    The second call checks it, says that it uses it, and downloads nothing.
    """
    outdated = mirror_json(FIRST, b"an older upload")
    mirrored.name(outdated, mirror_json(SECOND, mirrored.archive))
    (release,) = installable_releases()

    reports: list[tuple[str, int, str]] = []

    def look(step: str, percent: int, message: str) -> None:
        reports.append((step, percent, message))

    first = download_release(release)
    again = download_release(release, look)

    assert first == again
    assert reports == [("check", 100, "checking the download"), ("download", 100, "Using the downloaded file")]
    assert first.read_bytes() == mirrored.archive
    assert mirrored.downloads() == (1, 1)


# --- the calls other parts of the core build on ----------------------------


@pytest.mark.parametrize("kept", [pytest.param(False, id="fresh-download"), pytest.param(True, id="kept-archive")])
def test_a_stopped_check_keeps_the_download(mirrored: Mirrored, kept: bool) -> None:
    """The check reports its progress, and stopping it loses nothing.

    The archive is there already, so the next call only has to check it again,
    without asking any mirror.
    """
    (release,) = installable_releases()
    if kept:
        download_release(release)
    reason = KeyboardInterrupt()
    checks: list[int] = []

    def stop(step: str, percent: int, message: str) -> None:
        if step == "check":
            assert message == "checking the download"
            checks.append(percent)
            raise reason

    with pytest.raises(KeyboardInterrupt) as stopped:
        download_release(release, stop)
    archive = download_release(release)

    assert stopped.value is reason
    assert checks == [100]
    assert archive.read_bytes() == mirrored.archive
    assert mirrored.downloads() == (1, 0)


def test_a_refresh_without_the_mirrors_keeps_the_known_download(mirrored: Mirrored) -> None:
    """What the mirrors said before stays valid while none of them answers.

    A version they never named stays without a download.
    """
    (known,) = installable_releases()
    mirrored.manifest.mock(return_value=httpx.Response(503))
    mirrored.source.announce(NEWEST)

    assert installable_releases(refresh=True) == [known]
    assert installable_releases() == [known]


def test_installable_releases_ask_again_after_a_listing_without_the_mirrors(mirrored: Mirrored) -> None:
    """A listing stored while the mirrors were down is completed by the next call.

    4.1.2 never gets a download, as most old releases, which must not cost a
    request on every call once the mirrors have answered.
    """
    mirrored.source.announce(NEWEST)
    mirrored.manifest.mock(return_value=httpx.Response(503))
    before = installable_releases()
    mirrored.name(mirror_json(FIRST, mirrored.archive))

    after = [release.version for release in installable_releases()]
    asked = mirrored.source.list_calls
    again = [release.version for release in installable_releases()]

    assert (before, after, again) == ([], [NEW], [NEW])
    assert mirrored.source.list_calls == asked == 2


def test_a_stopped_download_is_kept_and_continued(mirrored: Mirrored) -> None:
    """What the progress callback raises ends the download at once and comes out as it is.

    The error looks like a failed connection, which would otherwise lead to
    the second mirror. The next call continues the kept part.
    """
    mirrored.first.mock(side_effect=mirrored.serve_ranges)
    (release,) = installable_releases()
    reason = httpx.ReadError("stopped by the player")

    def stop(step: str, percent: int, message: str) -> None:
        reason.add_note(f"{step} {percent} {message}")
        raise reason

    with pytest.raises(httpx.ReadError) as stopped:
        download_release(release, stop)
    archive = download_release(release)

    assert stopped.value is reason
    assert archive.read_bytes() == mirrored.archive
    assert ranges(mirrored.first) == [None, f"bytes={PART}-"]
    assert mirrored.second.call_count == 0


def test_a_release_with_a_published_digest_is_checked_against_it(
    router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SHA-256 of an asset is its checksum, so a wrong file of the right size is refused."""
    monkeypatch.setenv(SPT_RELEASE_URL_ENV, SPT_RELEASE_LIST_URL)
    asset = asset_json(browser_download_url=FIRST, size=7, digest=f"sha256:{SHA256.hexdigest()}")
    router.get(SPT_RELEASE_LIST_URL).mock(return_value=httpx.Response(200, json=[release_json(assets=[asset])]))
    download = router.get(FIRST).mock(return_value=httpx.Response(200, content=b"another"))

    (release,) = installable_releases()

    assert (release.checksum, release.addresses, release.content_length) == (SHA256.hexdigest(), (FIRST,), 7)
    with pytest.raises(ArchiveError, match="not the file SPT published"):
        download_release(release)
    download.mock(return_value=httpx.Response(200, content=b"release"))
    assert download_release(release).read_bytes() == b"release"


def test_installable_releases_of_every_series_are_offered(router: respx.MockRouter) -> None:
    """Every release with a download is offered with what a new installation needs.

    4.1.2 has an asset without a checksum, 5.0.0 lies on the mirrors, and
    5.0.1 has no download at all and is left out.
    """
    publish(router, unassisted("5.0.1"), unassisted("5.0.0"), release_json())
    url = "https://main.example/SPT-5.0.0-48982-6f2bddd.7z"
    router.get(DEFAULT_MANIFEST_URLS[0]).mock(return_value=httpx.Response(200, json=manifest_json(mirror_json(url))))

    offered = {release.version: release for release in installable_releases()}

    assert set(offered) == {"5.0.0", "4.1.2"}
    assert (offered["5.0.0"].client_build, offered["5.0.0"].addresses) == ("48982", (url,))
    assert offered["5.0.0"].checksum == MD5.hexdigest()
    assert offered["4.1.2"].addresses == (offered["4.1.2"].download_url,)
    assert offered["4.1.2"].checksum == ""
    assert read_releases()["5.0.1"].addresses == ()


def test_installable_releases_say_why_there_are_none(mirrored: Mirrored) -> None:
    """Without any listing the failure of the source is raised; a stored one answers instead."""
    mirrored.source.unavailable(503)
    with pytest.raises(SptReleaseUnavailableError, match="not available right now"):
        installable_releases()

    recovered = SptReleaseSource(mirrored.router, SPT_RELEASE_LIST_URL)
    recovered.announce(NEW)
    assert [release.version for release in installable_releases()] == [NEW]
    recovered.unavailable(503)
    assert [release.version for release in installable_releases(refresh=True)] == [NEW]


@pytest.mark.parametrize(
    ("answers", "size"),
    [
        pytest.param([httpx.Response(200, headers={"Content-Length": "700773544"})], 700773544, id="known"),
        pytest.param(
            [httpx.ConnectError("boom"), httpx.Response(200, headers={"Content-Length": "5"})], 5, id="second-mirror"
        ),
        pytest.param(
            [httpx.Response(302, headers={"Location": "https://xn--zz--a.test/a"}), httpx.ConnectError("boom")],
            None,
            id="redirecting-to-an-impossible-host",
        ),
        pytest.param([httpx.Response(200), httpx.Response(404, headers={"Content-Length": "9"})], None, id="unknown"),
        pytest.param([httpx.Response(200, headers={"Content-Length": "0"})] * 2, None, id="empty"),
    ],
)
def test_the_mirrors_are_asked_for_the_size(
    router: respx.MockRouter, answers: list[httpx.Response | Exception], size: int | None
) -> None:
    """The size of a mirrored archive comes from the first mirror that tells it, or stays unknown."""
    publish(router, unassisted("5.0.0"))
    mirrors = [mirror_json(f"https://{host}.example/SPT-5.0.0-48982-6f2bddd.7z") for host in ("main", "other")]
    router.get(DEFAULT_MANIFEST_URLS[0]).mock(return_value=httpx.Response(200, json=manifest_json(*mirrors)))
    router["sizes"].mock(side_effect=answers)

    assert read_releases()["5.0.0"].content_length == size


def test_a_silent_mirror_is_asked_for_a_size_only_once(router: respx.MockRouter) -> None:
    """A host that does not answer holds the list up once, not once per release."""
    publish(router, unassisted("5.0.0"), unassisted("4.0.14"))
    mirrors = [mirror_json(f"https://main.example/SPT-{version}-1-abc.7z") for version in ("5.0.0", "4.0.14")]
    router.get(DEFAULT_MANIFEST_URLS[0]).mock(return_value=httpx.Response(200, json=manifest_json(*mirrors)))
    router["sizes"].mock(side_effect=httpx.ConnectTimeout("slow"))

    assert [release.content_length for release in read_releases().values()] == [None, None]
    assert router["sizes"].call_count == 1


def test_a_manifest_is_read_by_its_name(router: respx.MockRouter) -> None:
    """manifest() returns the document of the first host that has it, whatever it holds."""
    first, second, _third = DEFAULT_MIRROR_HOSTS
    router.get(f"{first}/mirrors.json").mock(return_value=httpx.Response(404))
    router.get(f"{second}/mirrors.json").mock(return_value=httpx.Response(200, json={"Patches": [1]}))

    with SptReleaseClient() as client:
        assert client.manifest("mirrors.json") == {"Patches": [1]}


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b'{"a": "' + b"x" * MANIFEST_MAX_BYTES + b'"}', id="too-large"),
        pytest.param(b"[" * 200_000, id="nested-too-deep"),
        pytest.param(b"[]", id="not-an-object"),
    ],
)
def test_a_manifest_no_host_has_readable_is_an_error(router: respx.MockRouter, body: bytes) -> None:
    """manifest() gives up in plain language when every host sends something unusable.

    The body announces no size, so its length has to be watched while it arrives.
    """
    routes = [
        router.get(f"{host}/mirrors.json").mock(return_value=httpx.Response(200, stream=_Chunks(body)))
        for host in DEFAULT_MIRROR_HOSTS
    ]

    with SptReleaseClient() as client, pytest.raises(SptReleaseUnavailableError, match="download servers cannot"):
        client.manifest("mirrors.json")

    assert [route.call_count for route in routes] == [1, 1, 1]


# --- stored listings without the download ----------------------------------


def test_a_download_missing_from_the_stored_listing_is_looked_for_again(
    spt_game_dir: Path, mirrored: Mirrored
) -> None:
    """A listing stored while the mirrors were down does not hide the download.

    The version is in the stored listing, only without an archive; applying it
    asks the sources once more and then installs it.
    """
    mirrored.manifest.mock(return_value=httpx.Response(503))
    listed = services.list_spt_releases(spt_game_dir)
    mirrored.name(mirror_json(FIRST, mirrored.archive))

    services.apply_spt_release(spt_game_dir, NEW)

    assert [entry.downloadable for entry in listed.releases] == [False]
    assert release_subjects(spt_game_dir)[0] == f"spt: {NEW}"
    assert mirrored.source.list_calls == 2


def test_mirrors_that_are_down_are_named_instead_of_a_missing_download(spt_game_dir: Path, mirrored: Mirrored) -> None:
    """Whether 4.1.1 has a download is unknown while no mirror answers, so that is what is said."""
    mirrored.manifest.mock(return_value=httpx.Response(503))

    with pytest.raises(SptReleaseUnavailableError) as error:
        services.apply_spt_release(spt_game_dir, NEW)

    assert str(error.value) == (
        f"SPT {NEW} cannot be downloaded right now, because SPT's download servers cannot be reached. Try again later."
    )


def test_a_missing_download_names_the_failed_source(spt_game_dir: Path, mirrored: Mirrored) -> None:
    """When the second look fails, the refusal names that instead of "no download"."""
    mirrored.manifest.mock(return_value=httpx.Response(503))
    services.list_spt_releases(spt_game_dir)
    mirrored.source.unavailable(503)

    with pytest.raises(SptReleaseUnavailableError, match="not available right now.*downloaded on"):
        services.apply_spt_release(spt_game_dir, NEW)

    assert release_subjects(spt_game_dir) == UNTOUCHED


@pytest.mark.parametrize(
    "stored",
    [
        pytest.param({"download_url": "", "archive_name": ""}, id="older-sptmod"),
        pytest.param({"mirrors": "none"}, id="not-a-list"),
        pytest.param({"mirrors": ["x"]}, id="no-entries"),
        pytest.param({"mirrors": [{"url": FIRST}]}, id="without-checksum"),
        pytest.param({"mirrors": [{"url": 7, "checksum": MD5_TEXT}]}, id="without-address"),
    ],
)
def test_a_stored_release_with_unusable_mirrors_is_read_from_the_source_again(
    spt_game_dir: Path, mirrored: Mirrored, stored: JsonDict
) -> None:
    """A stored release without usable mirrors is never downloaded unchecked.

    Such a file was written by an sptmod that knew no mirrors, or is damaged.
    The first mirror serves a wrong archive, so an unchecked download would
    show up as an installation from it.
    """
    services.list_spt_releases(spt_game_dir)
    (path,) = spt_release_cache_dir().glob("*.json")
    listing = json.loads(path.read_text(encoding="utf-8"))
    del listing["releases"][0]["mirrors"]
    listing["releases"][0].update(stored)
    path.write_text(json.dumps(listing), encoding="utf-8")
    mirrored.first.mock(return_value=httpx.Response(200, content=mirrored.archive + b"\0"))

    services.apply_spt_release(spt_game_dir, NEW)

    assert mirrored.source.list_calls == 2
    assert mirrored.downloads() == (1, 1)


def test_a_listing_is_stored_per_manifest(
    spt_game_dir: Path, mirrored: Mirrored, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listing made without a manifest does not answer once one is named."""
    monkeypatch.delenv(SPT_MIRROR_URL_ENV)
    mirrored.source.announce(NEWEST)
    without = services.list_spt_releases(spt_game_dir)
    monkeypatch.setenv(SPT_MIRROR_URL_ENV, MIRROR_HOST)

    named = services.list_spt_releases(spt_game_dir)

    assert [entry.downloadable for entry in without.releases] == [False, False]
    assert [entry.downloadable for entry in named.releases] == [False, True]

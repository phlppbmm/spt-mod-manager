"""SPT changes that must not happen, and leave no trace of the attempt."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from blackbox.archives import bulk, server_mod, zip_archive
from blackbox.forge import FakeForge
from blackbox.http_server import Fault
from blackbox.json_values import as_object
from blackbox.layouts import Layout
from blackbox.operations import Operations, Refusal
from blackbox.spt_releases import (
    RELEASE_UNAVAILABLE,
    downgrade,
    other_version,
    programs,
    publish,
    release_archive,
    update,
    with_version,
)

_ARCHIVE_ERROR = Refusal(9, "ARCHIVE_ERROR")
_DOWNLOAD_FAILED = Refusal(14, "FORGE_UNAVAILABLE")
_WRONG_BUILD = Refusal(19, "CLIENT_BUILD_MISMATCH")
_MODS_INCOMPATIBLE = Refusal(22, "SPT_MODS_INCOMPATIBLE")


def _check_unchanged(operations: Operations, attempt: Callable[[], None]) -> None:
    """Run ``attempt`` and assert that files, mods and SPT version are as before it."""
    sptmod = operations.sptmod
    before, mods = sptmod.game.tree(), sptmod.mods()
    attempt()
    sptmod.check(before, mods, exact_modes=True)
    assert as_object(sptmod.rpc("status").data)["spt_version"] == sptmod.game.layout.spt_version


def _other_series(forge: FakeForge, layout: Layout) -> str:
    forge.publish_release("4.2.0", layout.client_build, release_archive(layout, "4.2.0"))
    return "4.2.0"


def _no_download(forge: FakeForge, layout: Layout) -> str:
    version = other_version(layout, 1)
    forge.publish_release(version, layout.client_build, release_archive(layout, version), downloadable=False)
    return version


def _unknown(_forge: FakeForge, layout: Layout) -> str:
    return other_version(layout, 7)


def _wrong_build(forge: FakeForge, layout: Layout) -> str:
    version = other_version(layout, 1)
    forge.publish_release(version, "41999", release_archive(layout, version))
    return version


def _source_down(forge: FakeForge, layout: Layout) -> str:
    forge.inject(urlsplit(forge.releases_url).path, Fault(status=503))
    return other_version(layout, 1)


def _damaged(forge: FakeForge, layout: Layout) -> str:
    version = other_version(layout, 1)
    archive = release_archive(layout, version)
    forge.publish_release(version, layout.client_build, archive[: len(archive) // 2])
    return version


def _download_gone(forge: FakeForge, layout: Layout) -> str:
    version = other_version(layout, 1)
    forge.inject(publish(forge, layout, version).file_path, Fault(status=404))
    return version


@pytest.mark.parametrize(
    ("offer", "refusal"),
    [
        pytest.param(_other_series, RELEASE_UNAVAILABLE, id="another-series"),
        pytest.param(_no_download, RELEASE_UNAVAILABLE, id="release-without-download"),
        pytest.param(_unknown, RELEASE_UNAVAILABLE, id="version-never-published"),
        pytest.param(_wrong_build, _WRONG_BUILD, id="release-for-another-game-build"),
        pytest.param(_source_down, RELEASE_UNAVAILABLE, id="release-source-down"),
        pytest.param(_damaged, _ARCHIVE_ERROR, id="damaged-archive"),
        pytest.param(_download_gone, _DOWNLOAD_FAILED, id="download-gone"),
    ],
)
def test_an_impossible_change_is_refused(
    managed: Operations, forge: FakeForge, offer: Callable[[FakeForge, Layout], str], refusal: Refusal
) -> None:
    """Ask for a version that cannot be put in place.

    Each reason has its own code, and no file, permission bit, mod or version
    may have changed, because a half-changed SPT does not start.
    """
    layout = managed.sptmod.game.layout
    publish(forge, layout, other_version(layout, 2))
    wanted = offer(forge, layout)

    _check_unchanged(managed, lambda: update(managed, wanted).expect_refusal(refusal))


def test_another_major_version_is_never_put_in_place(managed: Operations, forge: FakeForge) -> None:
    """Ask for the next and for an earlier major version while an update of the line is out.

    Both releases fit the game build and incompatible mods are allowed, so only
    the major version stands against them. The refusal names both versions and
    comes before any download, and the update within the line still works.
    """
    layout = managed.sptmod.game.layout
    installed, newer = layout.spt_version, other_version(layout, 1)
    next_major = f"{int(installed.partition('.')[0]) + 1}.0.0"
    published = {version: publish(forge, layout, version) for version in (next_major, "3.11.4", newer)}
    before = managed.sptmod.game.tree()

    for version, attempt in (
        (next_major, lambda: update(managed, next_major, allow_incompatible=True)),
        ("3.11.4", lambda: downgrade(managed, "3.11.4")),
    ):
        outcome = attempt()
        outcome.expect_refusal(RELEASE_UNAVAILABLE)
        assert f"SPT {version} needs a new installation" in outcome.report
        assert f"your SPT {installed}" in outcome.report
        assert published[version].file_path not in forge.paths()
        managed.sptmod.check(before, [], exact_modes=True)

    listed = as_object(managed.sptmod.rpc("list_spt_releases").data)
    assert listed["latest"] == newer
    update(managed, newer).expect_success()
    managed.sptmod.check(with_version(before, layout, installed, newer), [])


def test_a_truncated_download_is_refused_and_can_be_repeated(managed: Operations, forge: FakeForge) -> None:
    """Let the download end early while claiming to be complete, then try again.

    The short file is refused before anything is written, and it must not be
    kept as if it were the release: the second attempt has to succeed.
    """
    layout = managed.sptmod.game.layout
    newer = other_version(layout, 1)
    release = publish(forge, layout, newer)
    forge.inject(release.file_path, Fault(short_body=len(release.archive) // 2))
    before = managed.sptmod.game.tree()

    _check_unchanged(managed, lambda: update(managed, newer).expect_refusal(_ARCHIVE_ERROR))

    forge.heal(release.file_path)
    update(managed, newer).expect_success()
    managed.sptmod.check(with_version(before, layout, layout.spt_version, newer), [])


def test_a_wrong_file_is_cut_off_and_continued_with_the_release(managed: Operations, forge: FakeForge) -> None:
    """Let the server start on a wrong file, drop the connection and then work again.

    Nothing tells the next attempt that the part it continues belongs to
    another file, so it may fail on a mixture of both. The one after it has to
    succeed without the player clearing anything. The release is large,
    because sptmod keeps no part smaller than 64 KiB.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    newer = other_version(layout, 1)
    large = {f"{layout.runtime}/SPT_Data/database/large.json": bulk(200_000)}
    archive = zip_archive({**programs(layout, newer), **large})
    release = forge.publish_release(newer, layout.client_build, archive)
    before = sptmod.game.tree()
    forge.inject(release.file_path, Fault(other_body=bulk(len(archive), seed=2), cut_after=100_000))

    _check_unchanged(managed, lambda: update(managed, newer).expect_refusal(_DOWNLOAD_FAILED))
    forge.heal(release.file_path)
    if update(managed, newer).refusal:
        sptmod.check(before, [], exact_modes=True)
        update(managed, newer).expect_success()

    sptmod.check(with_version(before, layout, layout.spt_version, newer).with_files(large), [])
    ranges = [request.headers.get("range") for request in forge.requests if request.path == release.file_path]
    assert ranges[1] is not None, "the part was not continued, so the scenario tested nothing"


def test_incompatible_mods_stop_the_change_unless_allowed(
    managed: Operations, forge: FakeForge, tmp_path: Path
) -> None:
    """Update SPT with one mod made for the installed version only.

    The refusal names that mod and not the one that fits or the one nobody
    knows, and nothing is downloaded. Told to go ahead, the change happens and
    the mod keeps its files.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    newer = other_version(layout, 1)
    release = publish(forge, layout, newer)
    for name, spt in [("Pinned", layout.spt_version), ("Fitting", ">=4.0.0")]:
        forge.publish_version(forge.publish_mod(name), "1.0.0", server_mod(name).archive(), spt=spt)
    sptmod.arrange_rpc("sync_catalog")
    managed.install_from_forge("Pinned").arranged()
    managed.install_from_forge("Fitting").arranged()
    managed.install_archive(server_mod("Private").write_archive(tmp_path)).arranged()
    before, mods = sptmod.game.tree(), sptmod.mods()

    def attempt() -> None:
        refused = update(managed, newer)
        refused.expect_refusal(_MODS_INCOMPATIBLE)
        assert "Pinned" in refused.report

    _check_unchanged(managed, attempt)
    verdict = as_object(sptmod.rpc("check_spt_compatibility", version=newer).data)
    assert [verdict[group] for group in ("incompatible", "compatible", "skipped")] == [
        ["Pinned"],
        ["Fitting"],
        ["Private"],
    ]
    assert release.file_path not in forge.paths()

    update(managed, newer, allow_incompatible=True).expect_success()
    sptmod.check(with_version(before, layout, layout.spt_version, newer), mods)


@dataclass(frozen=True)
class Defect:
    """How a release archive is incomplete: below which paths files are missing, or a wrapper."""

    missing: tuple[str, ...] = ()
    wrapper: str = ""

    def archive(self, layout: Layout, version: str) -> bytes:
        """Return the archive of SPT ``version`` with this defect."""
        missing = tuple(path.replace("{runtime}", layout.runtime) for path in self.missing)
        files = {path: content for path, content in programs(layout, version).items() if not path.startswith(missing)}
        return zip_archive({f"{self.wrapper}{path}": content for path, content in files.items()})


@pytest.mark.parametrize(
    "defect",
    [
        pytest.param(Defect(wrapper="SPT-release/"), id="inside-a-wrapper-folder"),
        pytest.param(Defect(missing=("{runtime}/SPT.Server.",)), id="without-the-server"),
        pytest.param(Defect(missing=("{runtime}/SPT_Data/",)), id="without-the-server-data"),
        pytest.param(Defect(missing=("BepInEx/core/",)), id="without-the-client-loader"),
    ],
)
def test_an_incomplete_release_is_refused(managed: Operations, forge: FakeForge, defect: Defect) -> None:
    """Update to a release whose archive is no complete SPT.

    It has to be refused before any file is deleted, because the installed
    program files are all the player has. Which code the refusal carries is
    not fixed yet, so only the refusal itself counts.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    newer = other_version(layout, 1)
    forge.publish_release(newer, layout.client_build, defect.archive(layout, newer))
    before = sptmod.game.tree()

    attempt = update(managed, newer)

    sptmod.check(before, [], exact_modes=True)
    assert attempt.refusal, attempt.report

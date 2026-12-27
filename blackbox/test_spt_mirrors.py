"""SPT releases that only SPT's mirrors have, as it is with 5.0."""

import pytest

from blackbox.forge import FakeForge
from blackbox.http_server import Fault
from blackbox.json_values import as_list, as_object
from blackbox.operations import Operations, Refusal
from blackbox.spt_releases import other_version, publish_on_mirrors, release_archive, update, with_version

_ARCHIVE_ERROR = Refusal(9, "ARCHIVE_ERROR")
_DOWNLOAD_FAILED = Refusal(14, "FORGE_UNAVAILABLE")


def _downloads(forge: FakeForge) -> list[str]:
    """Return the mirrors an archive was fetched from, in order."""
    return [
        request.path.split("/")[3]
        for request in forge.requests
        if request.method == "GET" and request.path.startswith("/spt/mirror/") and request.path.endswith(".7z")
    ]


def test_a_release_without_an_asset_is_installed_from_a_mirror(managed: Operations, forge: FakeForge) -> None:
    """Update to a release the list has no download for.

    It is offered with the size the mirror tells, and only the first mirror is
    needed.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    newer = other_version(layout, 1)
    release = publish_on_mirrors(forge, layout, newer)
    before = sptmod.game.tree()

    listed = as_list(as_object(sptmod.rpc("list_spt_releases").data)["releases"])
    update(managed, newer).expect_success()

    sptmod.check(with_version(before, layout, layout.spt_version, newer), [])
    offered = [(as_object(entry)["downloadable"], as_object(entry)["content_length"]) for entry in listed]
    assert offered == [(True, len(release.archive))]
    assert _downloads(forge) == ["main"]


@pytest.mark.parametrize(
    "fault",
    [
        pytest.param(Fault(status=503), id="down"),
        pytest.param(Fault(cut_after=1000), id="breaking-off"),
        pytest.param(Fault(other_body=b"<html>maintenance</html>"), id="wrong-file"),
    ],
)
def test_the_second_mirror_steps_in(managed: Operations, forge: FakeForge, fault: Fault) -> None:
    """Update while the first mirror is broken; the second one has the release."""
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    newer = other_version(layout, 1)
    release = publish_on_mirrors(forge, layout, newer)
    forge.inject(release.mirror_paths[0], fault)
    before = sptmod.game.tree()

    update(managed, newer).expect_success()

    sptmod.check(with_version(before, layout, layout.spt_version, newer), [])
    assert _downloads(forge) == ["main", "other"]


@pytest.mark.parametrize("wrong", [pytest.param(True, id="wrong-files"), pytest.param(False, id="down")])
def test_no_mirror_with_the_release_changes_nothing(managed: Operations, forge: FakeForge, wrong: bool) -> None:
    """Update while both mirrors are broken, then again once they work.

    The wrong file is a complete SPT of another version, so only the checksum
    tells it apart. It must neither be installed nor kept.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    newer = other_version(layout, 1)
    release = publish_on_mirrors(forge, layout, newer)
    other = release_archive(layout, other_version(layout, 2))
    for path in release.mirror_paths:
        forge.inject(path, Fault(other_body=other) if wrong else Fault(status=503))
    before = sptmod.game.tree()

    refused = update(managed, newer)

    refused.expect_refusal(_ARCHIVE_ERROR if wrong else _DOWNLOAD_FAILED)
    assert "Nothing was changed" in refused.report
    sptmod.check(before, [], exact_modes=True)

    for path in release.mirror_paths:
        forge.heal(path)
    update(managed, newer).expect_success()
    sptmod.check(with_version(before, layout, layout.spt_version, newer), [])

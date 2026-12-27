"""Installations made from a game that is newer than SPT needs, with patches from a fake mirror."""

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from blackbox.driver import SptmodBinary
from blackbox.forge import FakeForge
from blackbox.http_server import Fault
from blackbox.json_values import as_object, as_text
from blackbox.layouts import SPT_41
from blackbox.live_game import LiveGame, assert_untouched, build_live_game, fingerprint, folder_elsewhere
from blackbox.new_installation import UNFINISHED, Creation, Moment, Offer, appears, frozen
from blackbox.patches import BROUGHT, CHANGED, REWRITTEN, GamePatch, make_bundle, make_newer, patch_between

_PATIENCE_SECONDS = 20.0
_STEPS = ["check", "copy", "patch-download", "patch", "download", "extract", "setup"]


@pytest.fixture
def newer_game(tmp_path: Path) -> Iterator[LiveGame]:
    """Return a live game of a later build; the scenario fails when it changed the smallest thing in it."""
    with folder_elsewhere(tmp_path) as folder:
        game = build_live_game(folder / "live")
        make_newer(game)
        before = fingerprint(game.root)
        yield game
        assert_untouched(game.root, before)


@pytest.fixture
def patch(newer_game: LiveGame, live_game: LiveGame) -> GamePatch:
    """Return the patch back to the build SPT 4.1 needs, not published yet."""
    return patch_between(newer_game, live_game)


@pytest.fixture
def turning(
    tmp_path: Path,
    sptmod_binary: SptmodBinary,
    forge: FakeForge,
    offered: Offer,
    newer_game: LiveGame,
    live_game: LiveGame,
) -> Iterator[Creation]:
    """Return a creation from the newer game."""
    creation = Creation(tmp_path / "new", sptmod_binary, forge, newer_game, offered, live_game)
    yield creation
    creation.close()


def test_a_newer_game_through_the_app(turning: Creation, patch: GamePatch, forge: FakeForge) -> None:
    """Plan and create as the app does.

    The plan says what happens to the copy and is ready, the steps come as
    planned, and the installation holds the older game, byte for byte.
    """
    patch.publish(forge)

    plan = as_object(turning.plan().data)
    result = turning.run()

    assert (plan["verdict"], plan["ready"], plan["problem"]) == ("newer", True, "")
    assert "your own game stays as it is" in as_text(plan["message"])
    assert result.succeeded, result.describe()
    assert list(dict.fromkeys(event.step for event in result.progress)) == _STEPS
    turning.assert_complete()


def test_a_newer_game_typed(turning: Creation, patch: GamePatch, forge: FakeForge) -> None:
    """Create as a player types it."""
    patch.publish(forge)

    result = turning.start_cli().wait()

    assert result.exit_code == 0, result.describe()
    assert f"build {SPT_41.client_build}" in result.output
    turning.assert_complete()


def _brought(target: Path) -> bool:
    """Tell when the file only the older game has is in its place."""
    return (target / UNFINISHED / "client" / BROUGHT).exists()


_PATCHING = [
    pytest.param(appears("result", at_least=1_000_000), id="making-a-file"),
    pytest.param(_brought, id="files-in-their-place"),
]


@pytest.mark.parametrize("moment", _PATCHING)
def test_killed_while_patching(turning: Creation, patch: GamePatch, forge: FakeForge, moment: Moment) -> None:
    """Kill the creation while the copy is turned back; creating again completes it."""
    patch.publish(forge)
    call = turning.start()
    turning.wait_until(call, moment)

    call.kill()

    turning.assert_recoverable()


@pytest.mark.parametrize("moment", _PATCHING)
def test_cancelled_while_patching(turning: Creation, patch: GamePatch, forge: FakeForge, moment: Moment) -> None:
    """Ask the creation to stop while the copy is turned back; it ends soon and can be continued."""
    patch.publish(forge)
    call = turning.start()
    turning.wait_until(call, moment)
    with frozen(call):
        assert turning.cancel().succeeded

    result = call.wait(_PATIENCE_SECONDS)

    assert result.error.code == "INSTALLATION_CANCELLED", result.describe()
    turning.assert_unfinished()
    turning.assert_continues()


def _download_of(published: GamePatch, document: str, path: str) -> str:
    name = next(entry["Blob"] for entry in published.entries if entry.get("Path") == path)
    return f"{document.rpartition('/')[0]}/blobs/{name}"


def test_killed_while_a_patch_arrives(turning: Creation, patch: GamePatch, forge: FakeForge) -> None:
    """Kill the creation half-way through a large patch file; the part that arrived is used later."""
    path = _download_of(patch, patch.publish(forge), REWRITTEN)
    download = forge.inject(path, Fault(hold_after=3_000_000))
    call = turning.start()
    download.wait_until_held()

    call.kill()
    forge.heal(path)

    turning.assert_recoverable()
    assert "range" in [request for request in forge.requests if request.path == path][-1].headers


def test_cancelled_while_a_patch_arrives(turning: Creation, patch: GamePatch, forge: FakeForge) -> None:
    """Ask the creation to stop while a patch file arrives slowly."""
    path = _download_of(patch, patch.publish(forge), REWRITTEN)
    forge.inject(path, Fault(chunk_size=20_000, chunk_delay=0.05))
    call = turning.start()
    call.wait_for_output("patch-download")

    assert turning.cancel().succeeded
    result = call.wait(_PATIENCE_SECONDS)
    forge.heal(path)

    assert result.error.code == "INSTALLATION_CANCELLED", result.describe()
    turning.assert_unfinished()
    turning.assert_continues()


def test_a_damaged_patch_file(turning: Creation, patch: GamePatch, forge: FakeForge) -> None:
    """Let the mirror have another file than SPT published.

    It is not used, the message speaks of the patch, and with the right file
    the creation goes on.
    """
    path = _download_of(patch, patch.publish(forge), REWRITTEN)
    forge.inject(path, Fault(other_body=b"another file"))

    refused = turning.run()
    forge.heal(path)

    assert refused.error.code == "ARCHIVE_ERROR", refused.describe()
    assert "patch that turns the game back" in refused.error.message
    turning.assert_unfinished()
    turning.assert_continues()


def test_a_document_that_was_changed_on_the_way(turning: Creation, patch: GamePatch, forge: FakeForge) -> None:
    """Let the mirror send another document than its list names; nothing is written for it."""
    path = patch.publish(forge)
    forge.inject(path, Fault(other_body=b'{"Entries": []}'))

    refused = turning.run()

    assert refused.error.code == "ARCHIVE_ERROR", refused.describe()
    assert not turning.target.exists()


def _escape_in_the_document(spoiled: GamePatch) -> None:
    spoiled.entries.append({"Path": "../../../escaped.txt", "Kind": "del"})


def _unknown_kind(spoiled: GamePatch) -> None:
    spoiled.entries.append({"Path": "a.dll", "Kind": "run"})


def _escape_in_a_bundle(spoiled: GamePatch) -> None:
    spoiled.add("bundle", make_bundle({"../../../escaped.txt.new": b"escaped"}))


def _no_bundle(spoiled: GamePatch) -> None:
    spoiled.add("bundle", b"no zip file")


def _too_much(spoiled: GamePatch) -> None:
    spoiled.entries = [entry for entry in spoiled.entries if entry.get("Path") != BROUGHT]
    spoiled.add("bundle", make_bundle({f"{BROUGHT}.new": bytes(60_000_000)}))


@pytest.mark.parametrize(
    "spoil",
    [
        pytest.param(_escape_in_the_document, id="document-leads-outside"),
        pytest.param(_unknown_kind, id="document-with-something-unknown"),
        pytest.param(_escape_in_a_bundle, id="bundle-leads-outside"),
        pytest.param(_no_bundle, id="no-bundle"),
        pytest.param(_too_much, id="bundle-unpacks-to-too-much"),
    ],
)
def test_a_hostile_patch(
    tmp_path: Path, turning: Creation, patch: GamePatch, forge: FakeForge, spoil: Callable[[GamePatch], None]
) -> None:
    """Publish a patch with right checksums that is up to no good.

    It is refused in plain words, nothing leaves the folder of the
    installation, and that never passes for a finished one.
    """
    (tmp_path / "escaped.txt").write_text("mine", encoding="utf-8")
    spoil(patch)
    patch.publish(forge)

    refused = turning.run()

    assert refused.error.code == "INSTALLATION_FAILED", refused.describe()
    assert "patch" in refused.error.message
    assert [path.read_text(encoding="utf-8") for path in tmp_path.rglob("escaped.txt*")] == ["mine"]
    if turning.target.exists():
        turning.assert_unfinished()


def test_a_modified_game(turning: Creation, patch: GamePatch, forge: FakeForge, newer_game: LiveGame) -> None:
    """Change a byte of a file the patch needs, keeping its size.

    The player is told which file it is and what to do; no patched file ever
    stands in for it.
    """
    patch.publish(forge)
    place = newer_game.root / CHANGED
    content = place.read_bytes()
    state = place.stat()
    place.write_bytes(bytes([content[0] ^ 1]) + content[1:])

    refused = turning.run()
    place.write_bytes(content)
    os.utime(place, ns=(state.st_atime_ns, state.st_mtime_ns))

    assert refused.error.code == "INSTALLATION_FAILED", refused.describe()
    assert f"{CHANGED} is damaged or was modified" in refused.error.message
    turning.assert_unfinished()

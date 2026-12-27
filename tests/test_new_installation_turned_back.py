"""Creating an installation from a game that is newer than SPT needs.

The copy is turned back with the patches SPT publishes. The mirrors, the games
and the patches are synthetic. What counts is that the installation holds the
older game, that the player's own game is only read, and that a creation
stopped or refused anywhere goes on when it is called again.
"""

import errno
import fcntl
import json
import os
import shutil
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

import httpx
import pytest
import respx

from client_patches import ClientPatch, make_client_patch, ship
from fault_injection import Fault, Scenario, problems_after_every_step
from fixture_types import MakeArchive
from fixtures_spt import SPT_MIRROR_URL_ENV, SPT_RELEASE_LIST_URL, SPT_RELEASE_URL_ENV, SptReleaseSource
from live_clients import make_live_client
from moving import BOTH, PLAYED, Moving
from new_installations import (
    BUILD,
    MIRROR_HOST,
    NEWER_BUILD,
    SPT,
    PatchMirrors,
    contents,
    fingerprint,
    finished_installation,
    make_game,
    offer_release,
)
from sptmod.core import services
from sptmod.core.errors import (
    ArchiveError,
    ClientBuildMismatchError,
    ForgeUnavailableError,
    InstallationCancelledError,
    InstallationFailedError,
    InstallationTargetError,
    LiveClientError,
    SptmodError,
    SptReleaseUnavailableError,
)
from sptmod.core.game_dir import is_game_dir
from sptmod.core.installation.route import published_route
from sptmod.core.installation.unfinished import Unfinished
from sptmod.core.models import Progress

# Every creation waits several times until the disk has written everything.
pytestmark = pytest.mark.timeout(60)

NEWEST_BUILD = 49800
METADATA = "EscapeFromTarkov_Data/il2cpp_data/Metadata/global-metadata.dat"
BROUGHT = "EscapeFromTarkov_Data/brought.bin"
REMOVED = "EscapeFromTarkov_Data/removed.bin"
EXTRA = "EscapeFromTarkov_Data/extra.bin"
CHANGED = "EscapeFromTarkov_Data/changed.bin"
OWN_DOWNLOADS = ("GameAssembly.dll", BROUGHT, REMOVED)
DOWN = httpx.Response(503)
ALL_STEPS = ["check", "copy", "patch-download", "patch", "download", "extract", "setup"]


class Usage(NamedTuple):
    """What the system says about a disk."""

    total: int
    used: int
    free: int


class World:
    """The player's newer game, the older games, the patches between them, and the mirrors."""

    def __init__(self, root: Path, mirrors: PatchMirrors) -> None:
        self.root = root
        self.mirrors = mirrors
        self.target = root / "games/SPT5"
        self.newest = make_live_client(root / "newest", f"1.4.1.0.{NEWEST_BUILD}")
        self.newer = make_live_client(root / "newer", f"1.4.0.0.{NEWER_BUILD}")
        self.wanted = make_game(root / "wanted")
        ship(self.newer, {REMOVED: b"gone in the older game", EXTRA: b"same in both"})
        ship(self.wanted, {BROUGHT: b"a map of the older game" * 200, EXTRA: b"same in both"})
        self.live = self.newer
        self.patch = make_client_patch(self.newer, self.wanted, root / "blobs", OWN_DOWNLOADS)
        self.first_patch = make_client_patch(self.newest, self.newer, root / "blobs", OWN_DOWNLOADS)

    def create(self, progress: Progress | None = None) -> services.NewInstallationResult:
        """Create the installation, or go on."""
        return services.create_new_installation(self.live, self.target, SPT, progress)

    def plan(self) -> services.NewInstallationPlan:
        """Plan the installation."""
        return services.plan_new_installation(self.live, self.target, SPT)

    def begin(self, until: str) -> None:
        """Create the installation and end the call at the first report of the step ``until``."""

        def stop(step: str, percent: int, message: str) -> None:
            del percent, message
            if step == until:
                raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            self.create(stop)

    def is_complete(self) -> bool:
        """Return whether the target is the whole installation of the older game and nothing else."""
        return contents(self.target) == finished_installation(self.wanted)

    def blob(self, path: str, patch: ClientPatch | None = None) -> str:
        """Return the name of the download for one file."""
        entries = (patch or self.patch).entries
        return next(str(entry["Blob"]) for entry in entries if entry.get("Path") == path)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_archive: MakeArchive) -> Iterator[World]:
    """A newer game and one published patch to the build the release needs."""
    monkeypatch.setenv(SPT_RELEASE_URL_ENV, SPT_RELEASE_LIST_URL)
    monkeypatch.setenv(SPT_MIRROR_URL_ENV, MIRROR_HOST)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    with respx.mock(assert_all_called=False) as router:
        offer_release(SptReleaseSource(router, SPT_RELEASE_LIST_URL), make_archive)
        made = World(tmp_path, PatchMirrors(router))
        made.mirrors.publish([made.patch])
        yield made


@pytest.fixture
def chain(world: World) -> World:
    """An even newer game that takes two patches."""
    world.live = world.newest
    world.mirrors.publish([world.patch, world.first_patch])
    return world


def _downloads(used: World) -> list[str]:
    """Return the patch files that were asked for, documents and lists aside."""
    return [path for path in used.mirrors.requests if "/blobs/" in path]


@pytest.mark.parametrize("name", ["world", "chain"], ids=["one-patch", "two-patches"])
def test_a_newer_game_becomes_the_version_spt_needs(name: str, request: pytest.FixtureRequest) -> None:
    """The copy ends as the older game, the own game keeps every byte, and progress never goes back.

    Every planned step is reported in its order, and the percentage grows
    within each, also over two patches.
    """
    used: World = request.getfixturevalue(name)
    before = fingerprint(used.live)
    plan = used.plan()
    told: dict[str, list[int]] = {}

    def note(step: str, percent: int, message: str) -> None:
        assert message
        told.setdefault(step, []).append(percent)

    result = used.create(note)

    assert (plan.verdict, plan.ready, plan.problem) == ("newer", True, "")
    assert "turned back to that build; your own game stays as it is" in plan.message
    assert [step.name for step in plan.steps] == list(told) == ALL_STEPS
    assert all(percents == sorted(percents) and percents[-1] <= 100 for percents in told.values())
    assert (result.client_build, result.warnings) == (BUILD, [])
    assert used.is_complete()
    assert not (used.target / "sptmod-unfinished").exists()
    assert services.status(used.target).spt_version == SPT
    assert fingerprint(used.live) == before


def test_the_player_moves_into_an_installation_made_from_a_newer_game(world: World, moving: Moving) -> None:
    """Nothing the patches left behind is in the way of the profiles and mods, and going back works as well."""
    world.create()
    moving = replace(moving, new=world.target)
    listing = moving.list_mod(1, "First", *BOTH)
    moving.play_with(listing)

    result = moving.apply(listing, profiles=(PLAYED,))

    assert (result.profiles, moving.mods(), result.failed) == ([PLAYED], {"First": "2.0.0"}, [])
    assert services.status(world.target) == services.StatusReport(spt_version=SPT)
    services.restore_setup(world.target)
    assert (world.target / "GameAssembly.dll").read_bytes() == (world.wanted / "GameAssembly.dll").read_bytes()
    assert not moving.mods()


def test_messages_name_which_of_several_patches_is_applied(chain: World) -> None:
    """With one patch that would say nothing, with two the player sees how far it is."""
    messages: list[str] = []
    chain.create(lambda step, percent, message: messages.append(f"{step} {percent} {message}"))

    applied = [message for message in messages if message.startswith("patch ")]
    assert any("(patch 1 of 2)" in message for message in applied)
    assert "(patch 2 of 2)" in applied[-1]


def test_the_plan_counts_the_patches_as_download_and_needs_them_once(world: World) -> None:
    """The size of the patches is known before anything is downloaded, and planning again asks for no document."""
    size = sum(len(content) for content in world.patch.contents.values())
    [release] = services.list_installable_releases()

    plan = world.plan()
    world.plan()

    assert plan.download_size == size + (release.download_size or 0)
    assert next(step.size for step in plan.steps if step.name == "patch-download") == size
    assert services.plan_new_installation(world.live, spt_version=SPT).download_size == plan.download_size
    assert sum(path.endswith("_48982.json") for path in world.mirrors.requests) == 1
    assert not _downloads(world)
    assert not world.target.exists()


def test_files_the_patch_replaces_are_not_copied(world: World) -> None:
    """They would be deleted right away, so the time and the space for them are saved."""
    world.begin("patch-download")

    assert REMOVED in contents(world.live)
    assert REMOVED not in contents(Unfinished(world.target).client)
    assert not world.plan().copy_size
    world.create()
    assert world.is_complete()


@pytest.mark.parametrize(
    ("published", "words"),
    [
        pytest.param((NEWEST_BUILD, BUILD), "Update the game first", id="only-from-a-newer-game"),
        pytest.param((BUILD, 40000), "has not published the patch", id="not-published-yet"),
    ],
)
def test_without_a_way_back_the_player_learns_what_to_do(
    world: World, published: tuple[int, int], words: str
) -> None:
    """The plan and the creation say the same with both builds, and nothing is written."""
    world.patch.source_build, world.patch.target_build = published
    world.mirrors.publish([world.patch])

    plan = world.plan()

    assert (plan.verdict, plan.ready) == ("newer", False)
    assert plan.problem == plan.message
    assert all(text in plan.problem for text in (words, str(NEWER_BUILD), str(BUILD)))
    with pytest.raises(ClientBuildMismatchError, match=words):
        world.create()
    assert not world.target.exists()


@pytest.mark.parametrize(
    ("path", "answer", "error", "words"),
    [
        pytest.param("/mirrors.json", DOWN, SptReleaseUnavailableError, "cannot be reached", id="list"),
        pytest.param("/mirrors.json", b'{"Patches": 5}', InstallationFailedError, "damaged", id="bad-list"),
        pytest.param("document", DOWN, ForgeUnavailableError, "description of the patch", id="document"),
        pytest.param("document", b"{}", ArchiveError, "not the one SPT published", id="wrong-document"),
        pytest.param("document", b" " * 33 * 1024 * 1024, InstallationFailedError, "far too large", id="bomb"),
    ],
)
def test_a_list_or_document_that_cannot_be_used_is_a_problem_of_the_plan(
    world: World, path: str, answer: httpx.Response | bytes, error: type[SptmodError], words: str
) -> None:
    """The verdict on the game stays, no internal name shows, and later the same plan is ready."""
    names = [f"/{mirror}/49581_to_48982.json" for mirror in ("first", "second")] if path == "document" else [path]
    world.mirrors.broken = dict.fromkeys(names, answer)

    plan = world.plan()

    assert (plan.verdict, plan.ready) == ("newer", False)
    assert words in plan.problem
    assert "Forge" not in plan.problem
    with pytest.raises(error, match=words):
        world.create()
    world.mirrors.broken = {}
    assert world.plan().ready


def test_plain_http_is_refused_unless_the_player_named_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """An official list that leads to plain http is not followed; the other tests name their host themselves."""
    monkeypatch.delenv(SPT_MIRROR_URL_ENV, raising=False)
    monkeypatch.delenv(SPT_RELEASE_URL_ENV, raising=False)
    entry = {
        "SourceClientVersion": NEWER_BUILD,
        "TargetClientVersion": BUILD,
        "Document": "1" * 64,
        "Mirrors": [{"Document": "http://mirror.example/patches/a.json"}],
    }
    with respx.mock() as router:
        router.get(path="/mirrors.json").mock(return_value=httpx.Response(200, json={"Patches": [entry]}))
        with pytest.raises(InstallationFailedError, match="address that is not allowed"):
            published_route(NEWER_BUILD, BUILD)


def test_a_game_without_its_list_cannot_be_turned_back(world: World) -> None:
    """Nothing could prove its files, and that is said before hours of copying."""
    (world.live / "ConsistencyInfo").write_text("nonsense", encoding="utf-8")

    plan = world.plan()

    assert not plan.ready
    assert "ConsistencyInfo" in plan.problem
    with pytest.raises(LiveClientError, match="check the game files"):
        world.create()
    assert not world.target.exists()


def test_one_damaged_piece_is_fetched_again_alone(world: World) -> None:
    """The checksums of the pieces reach the download, so a large file does not start over.

    Setup: what is there from an earlier call has one wrong byte.
    """
    world.patch = make_client_patch(world.newer, world.wanted, world.root / "blobs", OWN_DOWNLOADS)
    world.patch.chunk_size = 100
    world.mirrors.publish([world.patch])
    blob = world.patch.entries[-1]["Blob"]
    content = bytearray(world.patch.contents[str(blob)])
    assert len(content) > 300
    content[150] ^= 1
    world.begin("patch-download")
    part = Unfinished(world.target).patches / f"{blob}.{blob}.part"
    part.write_bytes(content)

    world.create()

    assert world.is_complete()
    assert _downloads(world).count(f"/first/blobs/{blob}") == 1


@pytest.mark.parametrize(
    ("answer", "error", "words"),
    [
        pytest.param(b"another file", ArchiveError, "not the one SPT published", id="wrong"),
        pytest.param(httpx.Response(503), ForgeUnavailableError, "no longer have it", id="unreachable"),
    ],
)
def test_a_patch_file_no_mirror_has_stops_before_anything_is_changed(
    world: World, answer: httpx.Response | bytes, error: type[SptmodError], words: str
) -> None:
    """The message speaks of the patch and not of checksums, and the next call goes on."""
    blob = world.blob("GameAssembly.dll")
    world.mirrors.broken = {f"/{mirror}/blobs/{blob}": answer for mirror in ("first", "second")}

    with pytest.raises(error, match=words) as failure:
        world.create()

    assert "patch that turns the game back" in str(failure.value)
    assert blob not in str(failure.value)
    assert "Forge" not in str(failure.value)
    copied, own = contents(Unfinished(world.target).client), contents(world.live)
    assert all(own[name] == content for name, content in copied.items())
    world.mirrors.broken = {}
    world.create()
    assert world.is_complete()


def test_the_second_mirror_steps_in(world: World) -> None:
    """A file only one mirror still has is enough."""
    blob = world.blob("GameAssembly.dll")
    world.mirrors.broken = {f"/first/blobs/{blob}": httpx.Response(404)}

    world.create()

    assert world.is_complete()


def test_a_modified_game_is_not_turned_back(world: World) -> None:
    """Its size is right, so only the check before the first patch finds it; nothing passes for an installation."""
    (world.live / METADATA).write_bytes((world.live / METADATA).read_bytes()[::-1].replace(b"m", b"n", 1))

    with pytest.raises(InstallationFailedError, match="global-metadata.dat is damaged or was modified"):
        world.create()

    assert not is_game_dir(world.target)


def test_a_missing_file_the_player_accepted_stays_a_warning(world: World) -> None:
    """The patch has nothing to do with it, so the copy is turned back without it."""
    (world.live / EXTRA).unlink()

    plan = world.plan()
    result = world.create()

    assert plan.ready
    assert EXTRA in plan.warnings[0]
    assert result.warnings == plan.warnings
    expected = finished_installation(world.wanted)
    del expected[EXTRA]
    assert contents(world.target) == expected


def test_a_stop_at_any_report_can_be_continued(chain: World) -> None:
    """Every call is cancelled one report of the new steps later than the one before, until one comes through.

    What each call leaves is no installation yet, and downloads of a patch
    that is applied do not stay.
    """
    is_complete = False
    stops = 0
    while not is_complete:
        seen = 0

        def cancel(step: str, percent: int, message: str, last: int = stops) -> None:
            nonlocal seen
            del percent, message
            seen += step.startswith("patch")
            if seen > last and step.startswith("patch"):
                services.cancel_new_installation(chain.target)

        try:
            chain.create(cancel)
            is_complete = True
        except InstallationCancelledError:
            stops += 1
            assert not is_game_dir(chain.target)
            assert chain.plan().ready

    assert stops > 5
    assert chain.is_complete()


@pytest.mark.parametrize("until", ["patch-download", "patch", "download"])
def test_continuing_does_only_what_is_left(chain: World, until: str) -> None:
    """The plan names the steps that remain, and what was downloaded is not downloaded again."""
    chain.begin(until)
    asked = _downloads(chain)

    plan = chain.plan()

    is_patched = until == "download"
    assert (plan.continues, plan.ready) == (True, True)
    left = [name for name in ALL_STEPS if name != "copy" and not (is_patched and name.startswith("patch"))]
    assert [step.name for step in plan.steps] == left
    if until != "patch-download":
        assert not any(step.size for step in plan.steps if step.name == "patch-download")
        assert not is_patched or not any(file.name in asked[0] for file in _kept(chain))
    chain.create()
    assert chain.is_complete()
    assert until == "patch-download" or _downloads(chain) == asked


def _kept(used: World) -> list[Path]:
    """Return the files kept for the patches."""
    return [path for path in Unfinished(used.target).patches.rglob("*") if path.is_file()]


def test_the_downloads_of_an_applied_patch_go_and_those_of_the_next_stay(chain: World) -> None:
    """The space of the first patch is free again while the second one is applied, and the chain goes on there.

    Setup: the call ends in the second patch. The mirrors have nothing any more.
    """

    def stop(step: str, percent: int, message: str) -> None:
        del percent
        if step == "patch" and "patch 2 of 2" in message:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        chain.create(stop)
    kept = {file.name for file in _kept(chain)}
    assert not kept & chain.first_patch.contents.keys() - chain.patch.contents.keys()
    assert chain.patch.contents.keys() <= kept
    state = Unfinished(chain.target).read()
    assert state is not None
    assert state.patched == 1
    asked = len(chain.mirrors.requests)

    first: list[tuple[str, int]] = []
    chain.create(lambda step, percent, message: first.append((step, percent)))

    assert min(percent for step, percent in first if step == "patch") == 50
    assert len(chain.mirrors.requests) == asked
    assert chain.is_complete()


def test_downloaded_patches_stay_chosen_when_spt_withdraws_them(world: World) -> None:
    """Everything needed is there, so the list does not matter any more, not even an empty one.

    Setup: the documents in the cache are gone as well.
    """
    world.begin("patch")
    world.mirrors.publish([])
    for document in (world.root / "cache").rglob("patch-documents/*"):
        document.unlink()

    world.create()

    assert world.is_complete()


def _withdraw(used: World, patch: ClientPatch) -> None:
    """Let the mirrors lose the downloads of ``patch``."""
    for mirror in ("first", "second"):
        used.mirrors.broken |= {f"/{mirror}/blobs/{blob}": httpx.Response(404) for blob in patch.contents}


@pytest.mark.parametrize("until", ["copy", "patch-download"], ids=["while-copying", "after-the-copy"])
@pytest.mark.parametrize("is_document_lost", [False, True], ids=["document-kept", "document-lost"])
def test_a_withdrawn_patch_is_replaced_by_the_one_published_now(
    world: World, until: str, is_document_lost: bool
) -> None:
    """SPT repairs a patch and takes the old one away while the player has not downloaded all of it.

    Setup: the new patch needs an original the old one brought as a whole, so
    the copy lacks it. The rest of the copy is not made again.
    """
    ship(world.newer, {BROUGHT: b"another map" * 200})
    world.patch = make_client_patch(world.newer, world.wanted, world.root / "blobs")
    old = make_client_patch(world.newer, world.wanted, world.root / "blobs")
    del old.members[f"{BROUGHT}.delta"]
    old.add("new", BROUGHT, (world.wanted / BROUGHT).read_bytes())
    world.mirrors.publish([old])
    world.begin(until)
    assert not (Unfinished(world.target).client / BROUGHT).exists()
    _withdraw(world, old)
    world.mirrors.publish([world.patch])
    world.mirrors.broken = {
        path: answer for path, answer in world.mirrors.broken.items()
        if path.rpartition("/")[2] not in world.patch.contents
    }
    if is_document_lost:
        for place in (Unfinished(world.target).patches, world.root / "cache/sptmod/patch-documents"):
            for file in place.iterdir():
                file.unlink()

    plan = world.plan()

    assert (plan.ready, plan.continues) == (True, True)
    assert "copy" in [step.name for step in plan.steps]
    world.create()
    assert world.is_complete()


def test_a_withdrawn_patch_without_another_one_is_named_as_that(world: World) -> None:
    """The connection is fine, so the advice is the one for a patch that is not published; what is there stays."""
    world.begin("patch-download")
    state = (world.target / "sptmod-unfinished/state.json").read_bytes()
    world.mirrors.publish([])
    _withdraw(world, world.patch)

    plan = world.plan()

    assert not plan.ready
    assert "has not published the patch" in plan.problem
    assert "connection" not in plan.problem
    with pytest.raises(ClientBuildMismatchError, match="has not published the patch"):
        world.create()
    assert (world.target / "sptmod-unfinished/state.json").read_bytes() == state


def test_a_list_that_cannot_be_reached_changes_nothing_about_the_chosen_patches(world: World) -> None:
    """The stored patches may still be there, and here they are."""
    world.begin("patch-download")
    world.mirrors.broken = {"/mirrors.json": DOWN}

    plan = world.plan()

    assert plan.ready
    assert "copy" not in [step.name for step in plan.steps]
    world.create()
    assert world.is_complete()


def test_after_the_first_patch_the_others_stay_chosen(chain: World) -> None:
    """The copy fits no other patch any more, and the message for a lost file does not blame the connection alone.

    Setup: the call ends in the second patch, whose downloads are lost here
    and gone from the mirrors.
    """

    def stop(step: str, percent: int, message: str) -> None:
        del percent
        if step == "patch" and "patch 2 of 2" in message:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        chain.create(stop)
    for file in _kept(chain):
        if file.name in chain.patch.contents:
            file.unlink()
    chain.mirrors.publish([])
    _withdraw(chain, chain.patch)

    assert chain.plan().ready
    with pytest.raises(ForgeUnavailableError, match="no longer have it.*empty folder"):
        chain.create()


@pytest.mark.parametrize("is_missing", [True, False], ids=["missing", "incomplete"])
def test_a_file_the_patch_changes_has_to_be_whole_before_anything_is_copied(world: World, is_missing: bool) -> None:
    """The game could do without the file, but the patch cannot, and the document says so before hours of work.

    Setup: only its casing differs between the list of the game and the patch.
    """
    ship(world.newer, {CHANGED: b"one state" * 50})
    ship(world.wanted, {CHANGED: b"other state" * 50})
    world.patch = make_client_patch(world.newer, world.wanted, world.root / "blobs", (CHANGED,))
    for entry in world.patch.entries:
        entry["Path"] = str(entry["Path"]).upper()
    world.mirrors.publish([world.patch])
    assert world.plan().ready
    place = world.live / CHANGED
    place.write_bytes(b"short")
    if is_missing:
        place.unlink()

    for use in (world.plan, world.create):
        with pytest.raises(LiveClientError, match=f"is damaged: {CHANGED} is missing.*check the game files"):
            use()

    assert not world.target.exists()


@pytest.mark.parametrize("is_lost", [True, False], ids=["lost", "damaged"])
def test_a_document_that_is_gone_or_damaged_is_fetched_again(world: World, is_lost: bool) -> None:
    """The state names it by its checksum, so nothing has to begin anew."""
    world.begin("patch-download")
    for place in (Unfinished(world.target).patches, world.root / "cache"):
        for file in place.rglob("*"):
            if file.is_file() and file.read_bytes().startswith(b'{"SourceClientVersion"'):
                file.write_bytes(b"\0" * 9)
                if is_lost:
                    file.unlink()

    world.create()

    assert world.is_complete()


@pytest.mark.parametrize("until", ["copy", "patch-download"], ids=["while-copying", "after-the-copy"])
def test_an_update_of_the_game_between_two_calls(world: World, until: str) -> None:
    """A finished copy stays the base, an unfinished one is made and planned anew from the updated game."""
    world.begin(until)
    world.mirrors.publish([world.patch, world.first_patch])
    shutil.rmtree(world.newer)
    world.newest.rename(world.newer)

    world.create()

    assert world.is_complete()


@pytest.mark.parametrize("is_shared", [True, False], ids=["shared", "full-copy"])
def test_the_space_for_the_patches_is_planned_and_looked_at_again(
    world: World, monkeypatch: pytest.MonkeyPatch, is_shared: bool
) -> None:
    """Before the download it is an estimate; afterwards the patches say what they rewrite.

    Setup: the disk has what the plan asks for until the patches are there,
    then almost nothing. Nothing of the copy is changed, and with room again
    the creation goes on.
    """

    def share(target: int, request: int, source: int) -> int:
        del request
        if not is_shared:
            raise OSError(errno.EOPNOTSUPP, os.strerror(errno.EOPNOTSUPP))
        os.pwrite(target, os.pread(source, 10**7, 0), 0)
        return 0

    monkeypatch.setattr(fcntl, "ioctl", share)
    whole = 10**12
    free = whole

    def usage(path: Path) -> Usage:
        del path
        return Usage(whole, 0, free)

    monkeypatch.setattr(shutil, "disk_usage", usage)
    [release] = services.list_installable_releases()
    download = 5 * (release.download_size or 0)
    plan = world.plan()
    patches = sum(len(content) for content in world.patch.contents.values())
    largest = max(len(content) for content in contents(world.live).values())
    extra = plan.source.size // 2 if is_shared else plan.copy_size + largest
    assert plan.needed_space == download + patches + extra

    def fill(step: str, percent: int, message: str) -> None:
        nonlocal free
        del percent, message
        if step == "patch-download":
            free = 10

    with pytest.raises(InstallationTargetError, match="not enough space"):
        world.create(fill)
    copied = contents(Unfinished(world.target).client)
    assert all(contents(world.live)[name] == content for name, content in copied.items())
    refused = world.plan()
    assert not refused.ready

    free = refused.needed_space
    world.create()
    assert world.is_complete()


def test_files_that_are_turned_back_already_take_no_space_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disk that is nearly full because most of the work is done must not keep the player from going on."""

    def share(target: int, request: int, source: int) -> int:
        del request
        os.pwrite(target, os.pread(source, 10**7, 0), 0)
        return 0

    monkeypatch.setattr(fcntl, "ioctl", share)
    world.begin("patch")
    whole = world.plan().needed_space

    def stop(step: str, percent: int, message: str) -> None:
        del message
        if step == "patch" and percent > 90:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        world.create(stop)

    assert world.plan().needed_space < whole


def test_a_patch_that_cannot_be_read_is_refused_when_it_is_applied(world: World) -> None:
    """The bytes are the published ones but no usable patch; planning still works, and the copy stays the original."""
    world.patch.add_bundle(b"no zip file")
    world.mirrors.publish([world.patch])

    with pytest.raises(InstallationFailedError, match="is damaged"):
        world.create()

    assert world.plan().continues
    copied = contents(Unfinished(world.target).client)
    assert all(contents(world.live)[name] == content for name, content in copied.items())


def test_a_copy_of_another_version_is_never_joined_with_the_release(world: World) -> None:
    """Whatever happened to the copy meanwhile, SPT is only added to the build it needs."""
    world.begin("download")
    (Unfinished(world.target).client / "ConsistencyInfo").unlink()

    with pytest.raises(InstallationFailedError, match="not the version SPT needs.*empty folder"):
        world.create()

    assert not is_game_dir(world.target)


@pytest.mark.parametrize(
    "change",
    [
        {"route": 5},
        {"route": [5]},
        {"route": [{"source_build": 1}]},
        {"patched": "1"},
        {"patched": 9},
        {"patched": -1},
    ],
    ids=["no-list", "no-patch", "half-a-patch", "no-number", "too-many", "negative"],
)
def test_a_damaged_note_about_the_patches_is_refused(world: World, change: dict[str, object]) -> None:
    """Going on with a wrong patch would ruin the copy, so the player is told to begin again."""
    world.begin("patch")
    state = world.target / "sptmod-unfinished/state.json"
    state.write_text(json.dumps(json.loads(state.read_text(encoding="utf-8")) | change), encoding="utf-8")

    with pytest.raises(InstallationTargetError, match="damaged and cannot be continued"):
        world.create()


def test_a_note_from_before_there_were_patches_is_still_understood(world: World) -> None:
    """An installation begun with an earlier sptmod goes on."""
    world.live = world.wanted
    world.begin("download")
    state = world.target / "sptmod-unfinished/state.json"
    written = json.loads(state.read_text(encoding="utf-8"))
    del written["route"], written["patched"]
    state.write_text(json.dumps(written), encoding="utf-8")

    world.create()

    assert world.is_complete()


@pytest.mark.timeout(600)
@pytest.mark.parametrize("fault", [Fault.KILLED, Fault.REFUSED, Fault.DISK_FULL])
def test_turning_back_disturbed_at_any_step_can_be_continued(
    chain: World, fault: Fault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wherever two patches are interrupted, the next call leads to the same complete installation.

    Setup: the creation is killed or hindered at each change of a file. What
    follows the patches is the same as for a game that fits, so a creation
    that comes that far ends there.
    """
    template = chain.root / "template"
    shutil.copytree(chain.live, template / "live")
    before = fingerprint(template / "live")
    expected = finished_installation(chain.wanted)

    def create(root: Path, until: str = "") -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(root / "cache"))

        def stop(step: str, percent: int, message: str) -> None:
            del percent, message
            if step == until:
                raise InstallationCancelledError("far enough")

        services.create_new_installation(root / "live", root / "new", SPT, stop)

    def turn_back(root: Path) -> None:
        with suppress(InstallationCancelledError):
            create(root, "download")

    def judge(root: Path, ended: int) -> list[str]:
        del ended
        found = ["it looks finished"] if is_game_dir(root / "new") else []
        try:
            create(root)
        except (SptmodError, OSError) as error:
            return [*found, f"it cannot be continued: {error}"]
        if contents(root / "new") != expected or (root / "new/sptmod-unfinished").exists():
            found.append("the installation is not complete")
        if fingerprint(root / "live") != before:
            found.append("the live game was changed")
        return found

    (chain.root / "scratch").mkdir()
    scenario = Scenario(
        template=template, operation=turn_back, follow_up=create, scratch=chain.root / "scratch"
    )

    assert not problems_after_every_step(scenario, fault, judge)

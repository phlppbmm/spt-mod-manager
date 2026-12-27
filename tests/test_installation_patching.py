"""Turning a copy of a newer client back with published patches.

Two small synthetic clients and the patch between them stand for the real ones.
The rule every test here comes back to: a file of the copy is either the
original or the proven result, so a call that failed or was cut off leaves
nothing the next call cannot go on from, and nothing outside the copy changes.
"""

import ctypes
import errno
import io
import json
import os
import shutil
import stat
import sys
import zipfile
import zlib
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import pytest

from client_patches import ClientPatch, client_contents, make_bundle, make_client_patch, ship
from hdiff_builder import PatchParts, build_patch
from live_clients import make_live_client
from sptmod.core.errors import InstallationCancelledError, InstallationFailedError
from sptmod.core.hdiff import TEMP_PREFIX
from sptmod.core.installation.patches import PatchDocument
from sptmod.core.installation.patching import apply_step

ASSEMBLY = "GameAssembly.dll"
SHUFFLED = "EscapeFromTarkov_Data/shuffled.bin"
BROUGHT = "EscapeFromTarkov_Data/Brought/map.bin"
REMOVED = "EscapeFromTarkov_Data/removed.bin"
GROWING = "EscapeFromTarkov_Data/growing.bin"
LISTED = "ConsistencyInfo"
# Same size and same sum. The change lies in the middle of what a delta makes
# from the old file, so applying the delta twice gives a third content.
STRAIGHT = b"abcdefgh" * 40 + b"abcd12gh" + b"abcdefgh" * 40
SWAPPED = b"abcdefgh" * 40 + b"abcd21gh" + b"abcdefgh" * 40
OTHER_LIST = b'{"Version": "1.0.0.0.5", "Entries": []}'


def _nothing() -> None:
    """Stand for a player who does not cancel."""


class Scene:
    """A copy of the newest client, the older clients it should become, and the patches between them."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.newest = make_live_client(root / "newest", "1.4.0.0.49581")
        ship(self.newest, {SHUFFLED: STRAIGHT, REMOVED: b"gone", GROWING: b"\xff" * 3000})
        self.middle = make_live_client(root / "middle", "1.3.5.1.48982")
        ship(self.middle, {SHUFFLED: SWAPPED, BROUGHT: b"a map", GROWING: b"\xff" * 3001})
        self.oldest = make_live_client(root / "oldest", "0.16.9.5.40743", "md5")
        ship(self.oldest, {SHUFFLED: STRAIGHT, REMOVED: b"back", GROWING: b"\xff" * 3001}, "md5")
        self.copy = root / "copy"
        shutil.copytree(self.newest, self.copy)
        self.work = root / "work"
        self.patch = self.between(self.newest, self.middle)

    def between(self, source: Path, target: Path) -> ClientPatch:
        """Return the patch between two clients with one entry of every kind outside of the bundle."""
        folder = self.root / f"blobs-{target.name}"
        return make_client_patch(source, target, folder, own_entries=(ASSEMBLY, BROUGHT, REMOVED))

    def replace_member(self, name: str, content: bytes) -> None:
        """Set one member of the bundle."""
        self.patch.members[name] = content

    def finish_all_but_the_assembly(self) -> None:
        """Bring the copy to where only one file is still the original."""
        for name, content in client_contents(self.middle).items():
            if name not in (ASSEMBLY, LISTED):
                (self.copy / name).parent.mkdir(parents=True, exist_ok=True)
                (self.copy / name).write_bytes(content)

    def apply(self, document: PatchDocument | None = None, check: Callable[[], None] = _nothing) -> None:
        """Apply the first patch, or its already published ``document``, to the copy."""
        document = document or self.patch.publish()
        apply_step(self.copy, document, self.patch.blob, self.work, None, check)

    def refuse(self, match: str) -> None:
        """Make sure the patch is refused with words that match, before anything in the copy changes."""
        before = _everything(self.copy)
        with pytest.raises(InstallationFailedError, match=match):
            self.apply()
        assert _everything(self.copy) == before


def _everything(folder: Path) -> dict[str, bytes]:
    """Return every file below ``folder``, whatever it is called."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def _rewrite_list(folder: Path, change: Callable[[dict[str, dict[str, object]]], None]) -> bytes:
    """Change the entries of a ``ConsistencyInfo`` by their path and return its new content."""
    place = folder / LISTED
    content = json.loads(place.read_bytes())
    entries = {entry["Path"].replace("\\", "/"): entry for entry in content["Entries"]}
    change(entries)
    place.write_text(json.dumps({**content, "Entries": list(entries.values())}), encoding="utf-8")
    return place.read_bytes()


class Disk:
    """The C library of a system that flushes at once, so no test waits for what others wrote.

    ``watch`` is called at every flush; the disk fails when it raises.
    """

    def __init__(self) -> None:
        self.watch: Callable[[], None] = _nothing

    def load(self, name: str | None, **options: bool) -> "Disk":
        """Take the place of loading the library."""
        del name, options
        return self

    def syncfs(self, handle: int) -> int:
        """Answer like the system call."""
        del handle
        try:
            self.watch()
        except OSError as error:
            ctypes.set_errno(error.errno or 0)
            return -1
        return 0


@pytest.fixture(autouse=True)
def disk(monkeypatch: pytest.MonkeyPatch) -> Disk:
    """The disk every test here writes to."""
    replaced = Disk()
    monkeypatch.setattr(ctypes, "CDLL", replaced.load)
    return replaced


@pytest.fixture
def scene(tmp_path: Path) -> Scene:
    """The copy and its patch, not yet published, so a test can damage them."""
    return Scene(tmp_path)


def test_two_patches_lead_to_exactly_the_oldest_client(scene: Scene) -> None:
    """Every file ends as the target client ships it, first proven by sums and then by MD5.

    Logs and backups belong to nobody's patch and stay. Nothing of ours is
    left, neither in the copy nor in the working folder.
    """
    scene.apply()
    assert client_contents(scene.copy) == client_contents(scene.middle)

    second = scene.between(scene.middle, scene.oldest)
    apply_step(scene.copy, second.publish(), second.blob, scene.work, None, _nothing)

    assert _everything(scene.copy) == _everything(scene.oldest)
    assert not list(scene.work.iterdir())


def test_a_stop_at_every_single_step_can_be_continued(scene: Scene) -> None:
    """The player cancels at the first, second, ... possible moment, and the last call completes the client.

    Every call gets one step further than the one before, on the same copy.
    One file has the same size and sum before and after, so its state shows
    only in what was noted down. After every stop each file is an original
    or a result.
    """
    document = scene.patch.publish()
    before, after = client_contents(scene.newest), client_contents(scene.middle)
    stops = 0
    is_complete = False
    while not is_complete:
        calls = 0

        def check(limit: int = stops) -> None:
            nonlocal calls
            calls += 1
            if calls > limit:
                raise InstallationCancelledError("stopped")

        try:
            scene.apply(document, check)
            is_complete = True
        except InstallationCancelledError:
            stops += 1
            now = client_contents(scene.copy)
            assert all(data in (before.get(name), after.get(name)) for name, data in now.items())

    assert stops > 20
    assert client_contents(scene.copy) == after


def _killed_at(change: int, work: Callable[[], None]) -> bool:
    """Run ``work`` in a child process that dies right before its ``change``-th change to the disk.

    Returns whether it died; it cleans nothing up then, as after a crash.
    """
    child = os.fork()
    if child == 0:
        changes = 0

        def count(event: str, args: tuple[object, ...]) -> None:
            nonlocal changes
            is_change = event in ("os.rename", "os.remove", "os.rmdir", "os.mkdir")
            if is_change or (event == "open" and args[1] in ("wb", "xb", "a")):
                changes += 1
                if changes == change:
                    os._exit(7)

        sys.addaudithook(count)
        work()
        os._exit(0)
    code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    assert code in (0, 7)
    return code == 7


@pytest.mark.parametrize("first", range(1, 31))
def test_a_process_killed_before_any_change_to_the_disk_can_be_continued(scene: Scene, first: int) -> None:
    """A crash can come between any two steps, also between noting a result down and moving it into place.

    Each round starts with a fresh copy, kills the work thirty changes later
    than the round before, and goes on in this process. The leftovers of the
    killed one neither harm the result nor stay. The parameter shifts the
    rounds, so together they cover every change.
    """
    document = scene.patch.publish()
    changes = first
    was_killed = True
    while was_killed:
        scene.copy = scene.root / f"copy-{changes}"
        shutil.copytree(scene.newest, scene.copy)
        was_killed = _killed_at(changes, lambda: scene.apply(document))

        scene.apply(document)

        assert client_contents(scene.copy) == client_contents(scene.middle)
        assert not list(scene.work.iterdir())
        changes += 30
    assert changes > 30


def test_everything_is_on_the_disk_before_the_client_counts_as_the_older_one(scene: Scene, disk: Disk) -> None:
    """After a power cut the list of the target client must not stand next to files that were never saved.

    At the flush every other file is final and the list is still the old one.
    """
    seen: list[dict[str, bytes]] = []
    disk.watch = lambda: seen.append(client_contents(scene.copy))

    scene.apply()

    assert seen == [{**client_contents(scene.middle), LISTED: (scene.newest / LISTED).read_bytes()}]


def test_a_disk_that_fails_to_save_is_reported_and_can_be_continued(scene: Scene, disk: Disk) -> None:
    """The client keeps its old list, so the next call looks at every file again."""

    def fail() -> None:
        raise OSError(errno.ENOSPC, "")

    disk.watch = fail
    with pytest.raises(InstallationFailedError, match="disk is full"):
        scene.apply()
    assert (scene.copy / LISTED).read_bytes() == (scene.newest / LISTED).read_bytes()

    disk.watch = _nothing
    scene.apply()
    assert client_contents(scene.copy) == client_contents(scene.middle)


def test_the_sum_of_a_large_file_is_compared_as_the_list_writes_it(scene: Scene) -> None:
    """The list keeps the sum in 32 bits with a sign, so a file of nine million high bytes has a negative one."""
    ship(scene.middle, {"EscapeFromTarkov_Data/large.bin": b"\xff" * 9_000_000})
    scene.patch = scene.between(scene.newest, scene.middle)

    scene.apply()

    assert client_contents(scene.copy) == client_contents(scene.middle)


def test_a_finished_client_is_left_alone(scene: Scene) -> None:
    """Calling again after the end changes nothing and needs no download, which may be gone by then."""
    document = scene.patch.publish()
    scene.apply(document)
    before = {path: path.stat().st_mtime_ns for path in scene.copy.rglob("*")}
    for blob in scene.patch.folder.iterdir():
        blob.unlink()

    scene.apply(document)

    assert {path: path.stat().st_mtime_ns for path in scene.copy.rglob("*")} == before


def test_a_finished_client_with_a_missing_file_is_reported(scene: Scene) -> None:
    """The list of the target client alone does not make a complete client."""
    scene.apply()
    (scene.copy / "UnityPlayer.dll").unlink()

    scene.refuse("UnityPlayer.dll.*missing")


def test_files_the_patch_replaces_need_not_have_been_copied(scene: Scene) -> None:
    """What the document lists as replaced can be left out of the copy to save time and space."""
    document = scene.patch.publish()
    assert set(document.replaced) == {BROUGHT, REMOVED}
    (scene.copy / REMOVED).unlink()

    scene.apply(document)

    assert client_contents(scene.copy) == client_contents(scene.middle)


def test_paths_are_found_whatever_their_casing(scene: Scene) -> None:
    """The game was written for Windows, where casing does not count.

    On Linux a second folder in other casing would hide the result from the
    game, so changed and new files go to the folder that is there.
    """
    (scene.copy / "EscapeFromTarkov_Data").rename(scene.copy / "escapefromtarkov_data")
    (scene.copy / ASSEMBLY).rename(scene.copy / ASSEMBLY.upper())

    scene.apply()

    found = client_contents(scene.copy)
    assert ASSEMBLY.upper() in found
    lowered = {name.lower(): data for name, data in found.items()}
    assert lowered == {name.lower(): data for name, data in client_contents(scene.middle).items()}
    assert len(found) == len(lowered)


@pytest.mark.parametrize("path", [ASSEMBLY, SHUFFLED], ids=["listed-differently", "listed-alike"])
@pytest.mark.parametrize("how", ["changed", "other-size", "missing"])
def test_a_modified_original_is_found_before_the_first_change(scene: Scene, path: str, how: str) -> None:
    """A delta applied to a modified file gives garbage, so nothing begins and the player learns what to do."""
    place = scene.copy / path
    content = place.read_bytes()
    if how == "missing":
        place.unlink()
    else:
        place.write_bytes(content + b"!" if how == "other-size" else b"\x00" + content[1:])

    scene.refuse(f"{Path(path).name} is damaged or was modified.*Steam check the game files")


def test_an_original_nobody_can_prove_is_accepted_when_its_result_is_right(scene: Scene) -> None:
    """The list of the source client may not know a file; what counts is the proven result."""

    def forget(entries: dict[str, dict[str, object]]) -> None:
        del entries[ASSEMBLY], entries[SHUFFLED]

    _rewrite_list(scene.copy, forget)

    scene.apply()

    assert client_contents(scene.copy) == client_contents(scene.middle)


def test_an_untouched_file_with_the_wrong_size_is_found_before_the_first_change(scene: Scene) -> None:
    """The patch says nothing about it, but the finished client would be incomplete after hours of work."""
    (scene.copy / "UnityPlayer.dll").write_bytes(b"short")

    scene.refuse("UnityPlayer.dll.*wrong size")


def test_files_the_game_can_do_without_may_be_missing(scene: Scene) -> None:
    """The player accepted that as a warning before the copy, so it is no reason to refuse the patch.

    Setup: both clients list a file the patch does not touch and a backup in
    the folder of the game; the copy has neither.
    """
    absent = {"EscapeFromTarkov_Data/video.bin": b"unchanged", "old.bak": b"left by an update"}
    ship(scene.newest, absent)
    ship(scene.middle, absent)
    shutil.copy(scene.newest / LISTED, scene.copy)
    scene.patch = scene.between(scene.newest, scene.middle)

    scene.apply()

    expected = client_contents(scene.middle)
    del expected["EscapeFromTarkov_Data/video.bin"]
    assert client_contents(scene.copy) == expected


@pytest.mark.parametrize("content", [None, b"{", OTHER_LIST], ids=["missing", "damaged", "other-build"])
def test_a_copy_without_its_own_list_is_refused(scene: Scene, content: bytes | None) -> None:
    """Without the list of the source client the originals cannot be proven."""
    (scene.copy / LISTED).unlink()
    if content is not None:
        (scene.copy / LISTED).write_bytes(content)

    scene.refuse("ConsistencyInfo is missing, damaged or of another version")


def test_a_list_that_names_files_outside_is_refused(scene: Scene) -> None:
    """The error of reading the list reaches the player as one of the installation."""
    _rewrite_list(scene.copy, lambda entries: entries[ASSEMBLY].update(Path="..\\outside.dll"))

    scene.refuse("outside the game folder")


def test_a_damaged_delta_changes_nothing_in_its_file(scene: Scene) -> None:
    """The file stays the original, and a repaired download completes the client."""
    good = scene.patch.members[f"{SHUFFLED}.delta"]
    members = dict(scene.patch.members)
    entries = list(scene.patch.entries)
    scene.replace_member(f"{SHUFFLED}.delta", good[:-1])

    with pytest.raises(InstallationFailedError, match=f"{SHUFFLED} is damaged"):
        scene.apply()
    assert (scene.copy / SHUFFLED).read_bytes() == (scene.newest / SHUFFLED).read_bytes()

    scene.patch.members, scene.patch.entries = members, entries
    scene.apply()
    assert client_contents(scene.copy) == client_contents(scene.middle)


@pytest.mark.parametrize("result", ["other-content", "other-size"])
def test_a_delta_with_a_wrong_result_never_reaches_the_copy(scene: Scene, result: str) -> None:
    """A delta holds no checksum, so only the list of the target client shows that its result is wrong."""
    old, new = ((folder / ASSEMBLY).read_bytes() for folder in (scene.newest, scene.middle))
    wrong = new + b"!" if result == "other-size" else b"\x00" + new[1:]
    scene.patch.entries = [entry for entry in scene.patch.entries if entry.get("Path") != ASSEMBLY]
    scene.patch.add("delta", ASSEMBLY, build_patch(old, wrong))

    with pytest.raises(InstallationFailedError, match=ASSEMBLY):
        scene.apply()

    assert (scene.copy / ASSEMBLY).read_bytes() == old


def _begins_a_result(work: Callable[[], None]) -> bool:
    """Run ``work`` in a child process and return whether it ever opened a file for the result of a delta."""
    child = os.fork()
    if child == 0:

        def watch(event: str, args: tuple[object, ...]) -> None:
            if event == "open" and TEMP_PREFIX in str(args[0]):
                os._exit(7)

        sys.addaudithook(watch)
        with suppress(InstallationFailedError):
            work()
        os._exit(0)
    return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 7


@pytest.mark.parametrize("wrong", ["result", "original"])
def test_a_tiny_delta_that_claims_wrong_sizes_writes_nothing(scene: Scene, wrong: str) -> None:
    """A few bytes can claim a result that fills the disk, so the sizes are compared before anything is made.

    The honest patch shows that the watch notices the file of a result.
    """
    honest = scene.patch.publish()
    sizes = [(folder / ASSEMBLY).stat().st_size for folder in (scene.newest, scene.middle)]
    old_size, new_size = (sizes[0], 2**40) if wrong == "result" else (2**40, sizes[1])
    tiny = PatchParts(old_size, new_size, claimed={"supplied": new_size}, packed=frozenset({"supplied"})).encode()
    scene.patch.entries = [entry for entry in scene.patch.entries if entry.get("Path") == LISTED]
    scene.patch.add("delta", ASSEMBLY, tiny)
    scene.patch.members = {f"{LISTED}.new": (scene.middle / LISTED).read_bytes()}
    scene.patch.add("new", BROUGHT, b"a map")
    scene.finish_all_but_the_assembly()
    hostile = scene.patch.publish()

    assert len(tiny) < 70
    assert not _begins_a_result(lambda: scene.apply(hostile))
    scene.refuse(f"{ASSEMBLY} is damaged: it is made for files of other sizes")
    assert _begins_a_result(lambda: scene.apply(honest))


@pytest.mark.parametrize(
    ("content", "match"),
    [(b"a mop", "right file"), (b"a ma", "right file"), (b"a map" * 500_000, "more than it should")],
    ids=["other-content", "too-short", "bomb"],
)
@pytest.mark.parametrize("is_member", [False, True], ids=["own-download", "in-bundle"])
def test_a_wrong_new_file_never_reaches_the_copy(scene: Scene, content: bytes, match: str, is_member: bool) -> None:
    """A new file is proven like a changed one, and unpacking ends at the size the list names."""
    scene.patch.entries = [entry for entry in scene.patch.entries if entry.get("Path") != BROUGHT]
    if is_member:
        scene.replace_member(f"{BROUGHT}.new", content)
    else:
        scene.patch.add("new", BROUGHT, content)

    with pytest.raises(InstallationFailedError, match=match):
        scene.apply()

    assert not (scene.copy / BROUGHT).exists()
    assert sum(path.stat().st_size for path in scene.work.rglob("*") if path.is_file()) < 1_000_000


def test_a_delta_that_unpacks_to_far_more_than_its_result_is_refused(scene: Scene) -> None:
    """A small member can unpack to gigabytes; writing stops soon after the size of the result."""
    scene.replace_member(f"{SHUFFLED}.delta", b"\0" * 5_000_000)

    with pytest.raises(InstallationFailedError, match="more than it should"):
        scene.apply()


def test_bundles_that_claim_more_than_any_patch_holds_are_refused(scene: Scene) -> None:
    """The announced sizes are added up before anything is unpacked."""
    for number in range(24):
        name = f"{number}.new"
        bundle = bytearray(make_bundle({name: b""}))
        # The size a member unpacks to, in the list at the end of the zip file.
        entry = bundle.rindex(name.encode()) - 46
        bundle[entry + 24 : entry + 28] = b"\xfe\xff\xff\xff"
        scene.patch.add_bundle(bytes(bundle))

    scene.refuse("too large")


@pytest.mark.parametrize(
    "name",
    ["../outside.new", "/outside.new", "C:\\outside.new", "a\0b.new", "nul.new", ".new", "a/", "a.txt", "plain"],
    ids=["climbing", "absolute", "drive", "nul", "device", "no-name", "folder", "unknown-suffix", "no-suffix"],
)
def test_a_bundle_with_a_hostile_member_is_refused(scene: Scene, name: str) -> None:
    """Names in a bundle are checked like those in the document, before the first change."""
    bundle = make_bundle({**scene.patch.members, name.replace("\0", "#"): b""})
    scene.patch.members = {}
    scene.patch.add_bundle(bundle.replace(b"a#b.new", name.encode()) if "\0" in name else bundle)

    scene.refuse("cannot be used")


def _special_member(change: Callable[[zipfile.ZipInfo], None]) -> bytes:
    """Return a bundle with one member that ``change`` made unusual."""
    target = io.BytesIO()
    member = zipfile.ZipInfo("odd.del")
    change(member)
    with zipfile.ZipFile(target, "w") as bundle:
        bundle.writestr(member, b"elsewhere")
    return target.getvalue()


def _as_link(member: zipfile.ZipInfo) -> None:
    """Turn a member into a symbolic link."""
    member.external_attr = (stat.S_IFLNK | 0o777) << 16


def _as_lzma(member: zipfile.ZipInfo) -> None:
    """Pack a member in a way SPT does not use."""
    member.compress_type = zipfile.ZIP_LZMA


@pytest.mark.parametrize("change", [_as_link, _as_lzma], ids=["link", "other-compression"])
def test_a_bundle_with_an_unusual_member_is_refused(scene: Scene, change: Callable[[zipfile.ZipInfo], None]) -> None:
    """Links and rare packing methods have no place in a patch."""
    scene.patch.add_bundle(_special_member(change))

    scene.refuse("not allowed")


@pytest.mark.parametrize(
    "name",
    [f"{ASSEMBLY}.new", f"{ASSEMBLY.upper()}.del", f"{REMOVED.upper()}.new"],
    ids=["changed-twice", "changed-and-removed", "removed-and-brought"],
)
def test_a_file_named_twice_by_document_and_bundle_is_refused(scene: Scene, name: str) -> None:
    """Which of the two counts would be a guess, also when only the casing differs."""
    scene.replace_member(name, b"")

    scene.refuse("twice")


@pytest.mark.parametrize("content", [b"no zip file", b""], ids=["text", "cut-off"])
def test_a_download_that_is_no_bundle_is_refused(scene: Scene, content: bytes) -> None:
    """A broken bundle is found while it is listed, before the first change."""
    scene.patch.add_bundle(content or make_bundle({"x.del": b""})[:-4])

    scene.refuse("damaged")


def test_a_new_file_that_is_not_packed_is_refused(scene: Scene) -> None:
    """New files of their own are packed with gzip; anything else is a damaged download."""
    scene.patch.entries = [entry for entry in scene.patch.entries if entry.get("Path") != BROUGHT]
    scene.patch.entries.append({"Path": BROUGHT, "Kind": "new", **scene.patch.store(zlib.compress(b"a map"))})

    with pytest.raises(InstallationFailedError, match=f"{BROUGHT} is damaged"):
        scene.apply()


def test_a_missing_download_is_reported_and_can_be_continued(scene: Scene) -> None:
    """The disk refusing something is said in plain words with the way to go on."""
    document = scene.patch.publish()
    place = scene.patch.blob(next(entry.blob for entry in document.entries if entry.path == ASSEMBLY))
    content = place.read_bytes()
    place.unlink()

    with pytest.raises(InstallationFailedError, match="No such file.*continue it"):
        scene.apply(document)

    place.write_bytes(content)
    scene.apply(document)
    assert client_contents(scene.copy) == client_contents(scene.middle)


def test_a_patch_without_the_list_of_its_target_is_refused(scene: Scene) -> None:
    """Without that list no result can be proven."""
    del scene.patch.members[f"{LISTED}.new"]

    scene.refuse("does not say how to check")


def test_a_patch_that_changes_the_list_by_a_delta_is_refused(scene: Scene) -> None:
    """The list has to come complete, because it is needed before anything is applied."""
    scene.patch.members[f"{LISTED}.delta"] = scene.patch.members.pop(f"{LISTED}.new")

    scene.refuse("does not say how to check")


@pytest.mark.parametrize("content", [b"{}", OTHER_LIST], ids=["damaged", "other-build"])
def test_a_patch_with_an_unusable_list_is_refused(scene: Scene, content: bytes) -> None:
    """The list has to be readable and belong to the client the patch leads to."""
    scene.replace_member(f"{LISTED}.new", content)

    scene.refuse("list to check its result with is damaged")


def _forget(entries: dict[str, dict[str, object]]) -> None:
    """Leave the changed file out of a list."""
    del entries[ASSEMBLY]


def _forget_checksum(entries: dict[str, dict[str, object]]) -> None:
    """Leave only the size of the changed file in a list."""
    del entries[ASSEMBLY]["Checksum"]


@pytest.mark.parametrize("change", [_forget, _forget_checksum], ids=["not-listed", "no-checksum"])
def test_a_result_the_list_cannot_prove_is_refused(
    scene: Scene, change: Callable[[dict[str, dict[str, object]]], None]
) -> None:
    """A result nobody can check never replaces an original."""
    scene.replace_member(f"{LISTED}.new", _rewrite_list(scene.middle, change))

    scene.refuse(f"{ASSEMBLY} cannot be checked")


def test_a_patch_that_removes_a_file_its_target_needs_is_not_completed(scene: Scene) -> None:
    """The last look at the whole client finds it, and the client never counts as the older one."""
    scene.replace_member("UnityPlayer.dll.del", b"")

    with pytest.raises(InstallationFailedError, match="UnityPlayer.dll.*missing"):
        scene.apply()

    assert (scene.copy / LISTED).read_bytes() == (scene.newest / LISTED).read_bytes()


@pytest.mark.parametrize("target", [ASSEMBLY, "EscapeFromTarkov_Data"], ids=["file", "folder"])
def test_a_link_in_the_copy_is_refused(scene: Scene, target: str) -> None:
    """Writing through a link would change files elsewhere, perhaps the player's own game."""
    moved = scene.root / "elsewhere"
    (scene.copy / target).rename(moved)
    (scene.copy / target).symlink_to(moved)

    scene.refuse("link to another place")


def test_a_copy_that_is_a_link_is_refused(scene: Scene) -> None:
    """The folder of the copy itself could lead to the player's own game."""
    moved = scene.root / "elsewhere"
    scene.copy.rename(moved)
    scene.copy.symlink_to(moved)

    scene.refuse("link to another place")


def test_a_file_that_is_there_in_two_casings_is_refused(scene: Scene) -> None:
    """Which of the two the game would load is unknown."""
    (scene.copy / ASSEMBLY.lower()).write_bytes(b"another one")

    scene.refuse("twice, in different casing")


def test_progress_grows_to_the_end_and_names_the_amount(scene: Scene) -> None:
    """Checking and changing share one scale, so the bar of the player never jumps back."""
    told: list[tuple[int, str]] = []

    def progress(step: str, percent: int, message: str) -> None:
        assert step == "patch"
        told.append((percent, message))

    apply_step(scene.copy, scene.patch.publish(), scene.patch.blob, scene.work, progress, _nothing)

    percents = [percent for percent, _ in told]
    assert percents == sorted(percents)
    assert percents[0] == 0
    assert percents[-1] == 100
    assert told[0][1] == "Checking the game: 0.0 of 0.0 GB"
    assert told[-1][1] == "Turning the game back: 0.0 of 0.0 GB"

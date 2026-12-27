"""Reading the published patch lists, which come from the internet and are never trusted.

Everything goes through the public functions with bytes the tests write. A list
is either used as it is or refused as a whole with the error a player sees.
"""

import pytest

from client_patches import EntryJson, document_json, patch_for
from sptmod.core.errors import InstallationFailedError
from sptmod.core.installation.patches import (
    Download,
    Patch,
    PatchDocument,
    PatchEntry,
    blob_urls,
    find_route,
    parse_document,
    parse_manifest,
    safe_path,
)
from sptmod.core.models import Json

ONE = "1" * 64
TWO = "2" * 64
THREE = "3" * 64
MAIN = "https://main.example/patches/Patcher_2_to_1.json"
MIRROR = "https://mirror.example:8443/patches/Patcher_2_to_1.json"


def _manifest(**changes: Json) -> dict[str, Json]:
    """Return a manifest with one patch in which ``changes`` replace fields."""
    entry: dict[str, Json] = {
        "SourceClientVersion": 2,
        "TargetClientVersion": 1,
        "SourceVersion": "1.0.0.0.2",
        "Document": ONE,
        "Mirrors": [{"Name": "Main", "Document": MAIN}, {"Name": "Mirror", "Document": MIRROR}],
    }
    return {"Patches": [entry | changes]}


def _mirrors(url: Json) -> dict[str, Json]:
    """Return a manifest whose patch has one mirror at ``url``."""
    return _manifest(Mirrors=[{"Document": url}])


def _parse(*entries: object) -> PatchDocument:
    """Read a genuine document with ``entries``."""
    raw = document_json(2, 1, entries)
    return parse_document(raw, patch_for(raw, 2, 1))


def _delta(**changes: object) -> dict[str, object]:
    """Return the entry of a delta in which ``changes`` replace fields."""
    return {"Path": "a.dll", "Kind": "delta", "Blob": ONE, "Size": 10, **changes}


def _link(source: int, target: int, name: str = "") -> Patch:
    """Return a patch between two builds; ``name`` tells equal ones apart."""
    return Patch(source, target, name or ONE, (MAIN,))


def test_a_manifest_names_every_patch_with_its_mirrors() -> None:
    """Builds, hash and addresses are read; fields sptmod does not know are no reason to refuse."""
    assert parse_manifest(_manifest()) == (Patch(2, 1, ONE, (MAIN, MIRROR)),)


@pytest.mark.parametrize(
    "manifest",
    [_manifest(Document=None), _manifest(Mirrors=[]), _manifest(Mirrors=[{"Link": "https://main.example/a.7z"}])],
    ids=["no-document", "no-mirror", "archive-only-mirror"],
)
def test_patches_only_older_installers_can_use_are_left_out(manifest: dict[str, Json]) -> None:
    """The published list still carries single archives, which must not make the rest unusable."""
    assert not parse_manifest(manifest)


@pytest.mark.parametrize(
    "manifest",
    [
        {},
        {"Patches": {}},
        {"Patches": [1]},
        _manifest(Mirrors=None),
        _manifest(Mirrors=["https://main.example/a.json"]),
        _manifest(Document="A" * 64),
        _manifest(Document=ONE[1:]),
        _manifest(Document=5),
        _manifest(SourceClientVersion=0),
        _manifest(SourceClientVersion=True),
        _manifest(SourceClientVersion="2"),
        _manifest(TargetClientVersion=10**10),
    ],
    ids=[
        "no-patches",
        "patches-no-list",
        "patch-no-object",
        "mirrors-missing",
        "mirror-no-object",
        "hash-upper-case",
        "hash-too-short",
        "hash-no-text",
        "build-zero",
        "build-boolean",
        "build-text",
        "build-too-large",
    ],
)
def test_a_damaged_manifest_is_refused(manifest: dict[str, Json]) -> None:
    """Whatever is wrong ends in the error a player sees, never in another one."""
    with pytest.raises(InstallationFailedError, match="published list of patches"):
        parse_manifest(manifest)


@pytest.mark.parametrize(
    "url",
    [
        "http://main.example/a.json",
        "file:///etc/passwd",
        "https:///a.json",
        "https://main.example",
        "https://user@main.example/a.json",
        "https://main.example/a.json?x=/b",
        "https://main.example/a.json#/b",
        "https://main.example/a\n.json",
        "https://main.example/a b.json",
        "https://m\u00e4in.example/a.json",
        "https://main.example:99999/a.json",
        "https://[main.example/a.json",
        5,
    ],
    ids=[
        "http",
        "file",
        "no-host",
        "no-path",
        "user",
        "query",
        "fragment",
        "line-break",
        "space",
        "non-ascii",
        "bad-port",
        "bad-host",
        "no-text",
    ],
)
def test_an_address_that_is_not_plain_https_is_refused(url: Json) -> None:
    """Downloads go nowhere but to an ordinary address with https."""
    with pytest.raises(InstallationFailedError, match="address"):
        parse_manifest(_mirrors(url))


@pytest.mark.parametrize(
    ("patches", "expected"),
    [
        ([(5, 3), (3, 1)], [(5, 3), (3, 1)]),
        ([(5, 4), (4, 3), (3, 1), (5, 2), (2, 1)], [(5, 2), (2, 1)]),
        ([(5, 3), (5, 1), (3, 1)], [(5, 1)]),
        ([(5, 6), (6, 1)], None),
        ([(5, 3)], None),
        ([(4, 1)], None),
        ([], None),
    ],
    ids=["chain", "shorter-chain", "direct", "over-a-newer-build", "dead-end", "other-source", "no-patches"],
)
def test_the_route_uses_the_fewest_patches_and_never_goes_forward(
    patches: list[tuple[int, int]], expected: list[tuple[int, int]] | None
) -> None:
    """Every patch costs a download and time; one to a newer build is not followed even if it would lead there."""
    route = find_route([_link(*builds) for builds in patches], 5, 1)

    assert (route and [(patch.source_build, patch.target_build) for patch in route]) == expected


def test_the_right_version_needs_no_patch() -> None:
    """The route from a build to itself is empty, which is different from there being none."""
    assert find_route([_link(5, 3)], 5, 5) == ()


def test_an_older_game_has_no_route_to_a_newer_version() -> None:
    """A patch that claims to lead forward in time is not used."""
    assert find_route([_link(1, 5)], 1, 5) is None


def test_of_two_equal_patches_the_first_is_used() -> None:
    """The order of the manifest decides, so the route is the same every time."""
    assert find_route([_link(5, 1, TWO), _link(5, 1, THREE)], 5, 1) == (_link(5, 1, TWO),)


def test_a_document_says_what_happens_to_every_file() -> None:
    """All four kinds are read, and paths get one spelling of the separator."""
    chunks: EntryJson = {"ChunkSize": 4, "ChunkHashes": [ONE, TWO, THREE]}

    document = _parse(
        _delta(Path="Data\\a.dll", **chunks),
        _delta(Path="b.dll", Kind="new", Blob=TWO),
        {"Path": "c.dll", "Kind": "del"},
        {"Kind": "bundle", "Blob": THREE, "Size": 7, "Path": None},
    )

    assert document == PatchDocument(
        2,
        1,
        (
            PatchEntry("delta", "Data/a.dll", ONE, 10, 4, (ONE, TWO, THREE)),
            PatchEntry("new", "b.dll", TWO, 10),
            PatchEntry("del", "c.dll"),
            PatchEntry("bundle", "", THREE, 7),
        ),
    )


def test_a_file_needed_twice_is_downloaded_once() -> None:
    """Two new files with the same content share their blob."""
    document = _parse(_delta(Path="a", Kind="new"), _delta(Path="b", Kind="new"), {"Path": "c", "Kind": "del"})

    assert document.downloads == (Download(ONE, 10, 0, ()),)


def test_what_a_patch_removes_or_brings_need_not_be_copied() -> None:
    """The original of a delta is needed, and so is ConsistencyInfo: it proves the originals."""
    document = _parse(
        _delta(),
        _delta(Path="b.dll", Kind="new"),
        {"Path": "c.dll", "Kind": "del"},
        _delta(Path="consistencyinfo", Kind="new"),
    )

    assert document.replaced == ("b.dll", "c.dll")


def test_blobs_lie_next_to_the_document_on_every_mirror() -> None:
    """The address of a blob replaces the name of the document, in the order of the mirrors."""
    assert blob_urls(Patch(2, 1, ONE, (MAIN, MIRROR)), TWO) == (
        f"https://main.example/patches/blobs/{TWO}",
        f"https://mirror.example:8443/patches/blobs/{TWO}",
    )


def test_a_document_with_another_hash_is_refused() -> None:
    """A document that was changed on the way or on the mirror is not read at all."""
    raw = document_json(2, 1, [])

    with pytest.raises(InstallationFailedError, match="not the published one"):
        parse_document(raw + b" ", patch_for(raw, 2, 1))


@pytest.mark.parametrize(
    "raw",
    [b"", b"\xff\xfe\xfd", b"[" * 100_000, b"[]", b"{}"],
    ids=["empty", "no-text", "nested", "list", "no-builds"],
)
def test_a_document_that_is_no_document_is_refused(raw: bytes) -> None:
    """Even the published bytes can be nonsense, which ends in the error a player sees."""
    with pytest.raises(InstallationFailedError, match="published list of patches"):
        parse_document(raw, patch_for(raw, 2, 1))


def test_a_document_for_other_builds_is_refused() -> None:
    """Applying it would ruin the copy, so the builds have to be those of the manifest."""
    raw = document_json(3, 1, [])

    with pytest.raises(InstallationFailedError, match="other versions"):
        parse_document(raw, patch_for(raw, 2, 1))


def test_a_document_that_is_too_large_is_refused() -> None:
    """The size is looked at before anything else, however genuine the document is."""
    raw = b" " * (32 * 1024 * 1024 + 1)

    with pytest.raises(InstallationFailedError, match="too large"):
        parse_document(raw, patch_for(raw, 2, 1))


@pytest.mark.parametrize(
    "entries",
    [
        [5],
        [_delta(Kind="move")],
        [_delta(Kind=None)],
        [_delta(Path=None)],
        [_delta(Path=5)],
        [{"Kind": "del"}],
        [_delta(Kind="bundle")],
        [_delta(Blob="../" + ONE[3:])],
        [_delta(Size=0)],
        [_delta(Size=-1)],
        [_delta(Size=1.5)],
        [_delta(Size=10**11 + 1)],
        [_delta(ChunkSize=4)],
        [_delta(ChunkHashes=[ONE])],
        [_delta(ChunkSize=4, ChunkHashes=[ONE, TWO])],
        [_delta(ChunkSize=4, ChunkHashes=[ONE, TWO, "x"])],
        [_delta(), _delta(Path="b.dll", Size=11)],
        [_delta(), {"Path": "A.DLL", "Kind": "del"}],
        [_delta(Size=6 * 10**10), _delta(Path="b.dll", Blob=TWO, Size=6 * 10**10)],
    ],
    ids=[
        "no-object",
        "unknown-kind",
        "no-kind",
        "no-path",
        "path-no-text",
        "removal-without-path",
        "bundle-with-path",
        "blob-no-hash",
        "size-zero",
        "size-negative",
        "size-fraction",
        "size-too-large",
        "chunks-without-hashes",
        "hashes-without-size",
        "too-few-chunk-hashes",
        "chunk-hash-no-hash",
        "one-blob-with-two-sizes",
        "one-file-twice",
        "together-too-large",
    ],
)
def test_a_document_that_cannot_be_true_is_refused(entries: list[object]) -> None:
    """One bad entry is enough: a patch applied in part leaves a game that does not run."""
    with pytest.raises(InstallationFailedError, match="published list of patches"):
        _parse(*entries)


BAD_PATHS = {
    "empty": "",
    "absolute": "/etc/passwd",
    "network": "\\\\server\\share",
    "drive": "C:\\Windows\\a.dll",
    "drive-relative": "C:a.dll",
    "stream": "a.dll:hidden",
    "climbing": "a/../../b",
    "climbing-backslash": "..\\b",
    "climbing-with-space": "a/.. /b",
    "current": "./a",
    "double-separator": "a//b",
    "folder": "a/",
    "nul": "a\0.dll",
    "line-break": "a\n.dll",
    "half-character": "a\ud800",
    "wildcard": "a*.dll",
    "trailing-dot": "a.dll.",
    "device": "data/NUL",
    "device-with-suffix": "com1.txt",
    "device-with-two-suffixes": "aux.tar.gz",
    "device-with-space": "con .txt",
    "device-with-superscript": "LPT\u00b2",
}


@pytest.mark.parametrize("path", BAD_PATHS.values(), ids=BAD_PATHS.keys())
def test_a_path_that_could_lead_elsewhere_is_refused(path: str) -> None:
    """A document must not reach outside the copy, on Windows as little as on Linux."""
    with pytest.raises(InstallationFailedError, match="not allowed"):
        _parse(_delta(Path=path))


@pytest.mark.parametrize("path", ["con/a", "a/lpt1/b.dll"], ids=["first", "inside"])
def test_a_folder_named_like_a_device_is_refused(path: str) -> None:
    """Windows refuses the device names for folders, too."""
    with pytest.raises(InstallationFailedError, match="not allowed"):
        safe_path(path)


@pytest.mark.parametrize(
    "path",
    ["EscapeFromTarkov_Data/a b (1).bundle", "console.log", "com10.txt", ".hidden", "a..b", "\u041a\u0430"],
    ids=["spaces", "device-as-prefix", "no-device-number", "hidden", "dots-inside", "other-script"],
)
def test_ordinary_paths_are_kept_as_they_are(path: str) -> None:
    """The checks must not refuse what the game really ships."""
    assert safe_path(path) == path


def test_errors_tell_the_player_what_to_do() -> None:
    """A player can only wait for a repaired list, so that is what the message says."""
    with pytest.raises(InstallationFailedError, match="Try again later"):
        parse_manifest({})

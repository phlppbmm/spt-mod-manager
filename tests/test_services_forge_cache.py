"""Tests for ``clear_catalog_cache`` and for the download cache the Forge installs share.

Covers what clearing the catalog removes and reports, with and without the
cached archives, and the reuse of a cached archive across a reinstall, a
re-download when the cached size no longer matches, an update to a cached and
to an uncached version, the staging directories an install leaves behind, the
vocabulary of a cache-hit message and a new attempt after a download that
could not be unpacked.
"""

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import respx

from conftest import forge_trailers
from fixture_types import InstallCommit, MakeArchive
from fixtures_forge import no_space_to_unpack
from forge_install_env import (
    SPT_VERSION,
    echo_dependencies,
    mock_download,
    mock_download_route,
    package_archive,
    seed_download_cache_entry,
    seed_target,
)
from forge_json import current_version_json, recommended_version_json, success_envelope, updates_payload
from game_sequences import capture
from sptmod.core import services
from sptmod.core.errors import ArchiveError
from sptmod.core.forge.catalog import Catalog
from sptmod.core.forge.client import ForgeClient
from sptmod.core.forge.download import CACHE_HIT_MESSAGE
from sptmod.core.repo import Repo
from sptmod.core.workspace import download_cache_dir, staging_dir

# --- clear_catalog_cache --------------------------------------------------


def test_clear_catalog_cache_removes_the_db_file_and_reports_removed(
    tmp_path: Path,
) -> None:
    """If clear_catalog_cache's body is `pass`, this fails: the file survives
    and the return value is None instead of ClearCacheResult(removed=True)."""
    db = tmp_path / "forge-cache.db"
    with Catalog(db):
        pass
    assert db.exists()

    result = services.clear_catalog_cache(db_path=db)

    assert result == services.ClearCacheResult(db_path=db, removed=True)
    assert not db.exists()


def test_clear_catalog_cache_second_call_reports_not_removed(tmp_path: Path) -> None:
    """clear_catalog_cache on already-deleted cache returns ClearCacheResult(removed=False).

    After the first clear_catalog_cache call deletes db_path, calling it again
    returns removed=False (no file to remove).
    """
    db = tmp_path / "forge-cache.db"
    with Catalog(db):
        pass
    services.clear_catalog_cache(db_path=db)

    result = services.clear_catalog_cache(db_path=db)

    assert result == services.ClearCacheResult(db_path=db, removed=False)


def test_clear_catalog_cache_with_downloads_clears_cached_archives_and_reports_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If ``downloads=True`` still behaved like the default, this fails: the
    cached archive would survive and ``downloads_freed_bytes`` would stay 0.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    db = tmp_path / "forge-cache.db"
    with Catalog(db):
        pass
    cache_dir = download_cache_dir()
    payload = b"cached archive bytes"
    entry = seed_download_cache_entry(cache_dir, 555, "mod.zip", payload)
    meta_size = (entry / "meta.json").stat().st_size
    expected_freed = len(payload) + meta_size

    result = services.clear_catalog_cache(db_path=db, downloads=True)

    assert result.db_path == db
    assert result.removed is True
    assert result.downloads_path == cache_dir
    assert result.downloads_freed_bytes == expected_freed
    assert not entry.exists()


def test_clear_catalog_cache_without_downloads_leaves_cached_archives_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``downloads=False`` default must not touch the archive cache at
    all -- if it did, the seeded archive below would disappear and
    ``downloads_freed_bytes`` would report the freed bytes instead of 0.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    db = tmp_path / "forge-cache.db"
    with Catalog(db):
        pass
    cache_dir = download_cache_dir()
    entry = seed_download_cache_entry(cache_dir, 556, "mod.zip", b"cached bytes")

    result = services.clear_catalog_cache(db_path=db)

    assert result.downloads_path is None
    assert result.downloads_freed_bytes == 0
    assert (entry / "mod.zip").is_file()



# --- download cache: install_mod / update_mod reuse and staging cleanup ----


def test_reinstalling_a_removed_mod_reuses_the_cached_archive_and_skips_the_download(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
    make_archive: MakeArchive,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """If ``_download_entry`` re-downloaded even when a matching archive is
    already cached, this fails: the download route would be hit twice
    instead of once, and no progress message would report the cache hit.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    archive = package_archive(make_archive, "CacheMod", "Cache Mod", "1.0.0")
    link = "https://dl.example/cache-mod-1.0.0.zip"
    content_length = len(archive.read_bytes())
    client = seed_target(
        client_factory,
        respx_router,
        db_path,
        mod_id=701,
        name="Cache Mod",
        version="1.0.0",
        version_id=7010,
        link=link,
        content_length=content_length,
    )
    echo_dependencies(respx_router, [])
    route = mock_download_route(respx_router, link, archive)

    first = services.install_mod(clean_repo.path, "Cache Mod", "1.0.0", db_path=db_path, client=client)
    assert route.call_count == 1
    services.remove_mod(clean_repo.path, "Cache Mod")

    messages: list[str] = []
    second = services.install_mod(
        clean_repo.path,
        "Cache Mod",
        "1.0.0",
        db_path=db_path,
        client=client,
        progress=lambda step, percent, message: messages.append(message),
    )

    assert route.call_count == 1
    assert any(message.endswith(CACHE_HIT_MESSAGE) for message in messages)
    assert [entry.mod.name for entry in second.installed] == ["Cache Mod"]
    assert second.installed[0].mod.version == first.installed[0].mod.version
    assert (clean_repo.path / "SPT/user/mods/CacheMod/package.json").is_file()


def test_install_mod_redownloads_when_the_cached_archive_size_does_not_match(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
    make_archive: MakeArchive,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A cache entry whose stored size differs from the plan's
    ``content_length`` must not be trusted: install_mod must still fetch a
    fresh copy over HTTP -- exactly once -- rather than installing the stale
    bytes, and the install must still succeed.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    archive = package_archive(make_archive, "StaleCacheMod", "Stale Cache Mod", "1.0.0")
    link = "https://dl.example/stale-cache-mod-1.0.0.zip"
    content_length = len(archive.read_bytes())
    client = seed_target(
        client_factory,
        respx_router,
        db_path,
        mod_id=702,
        name="Stale Cache Mod",
        version="1.0.0",
        version_id=7020,
        link=link,
        content_length=content_length,
    )
    echo_dependencies(respx_router, [])
    route = mock_download_route(respx_router, link, archive)
    stale_payload = b"not the real archive; deliberately the wrong size"
    assert len(stale_payload) != content_length
    seed_download_cache_entry(download_cache_dir(), 7020, "stale.zip", stale_payload)

    result = services.install_mod(clean_repo.path, "Stale Cache Mod", "1.0.0", db_path=db_path, client=client)

    assert route.call_count == 1
    assert result.installed[0].mod.name == "Stale Cache Mod"
    assert (clean_repo.path / "SPT/user/mods/StaleCacheMod/package.json").is_file()


def _mock_updates_single(
    respx_router: respx.MockRouter,
    *,
    current_id: int,
    mod_id: int,
    name: str,
    slug: str,
    current_version: str,
    new_version_id: int,
    new_version: str,
    link: str,
    content_length: int | None,
) -> None:
    """Mock a Forge update check response with a single update available."""
    payload = updates_payload(
        SPT_VERSION,
        updates=[
            {
                "current_version": current_version_json(
                    version_id=current_id,
                    mod_id=mod_id,
                    name=name,
                    version=current_version,
                    slug=slug,
                ),
                "recommended_version": recommended_version_json(
                    version_id=new_version_id,
                    version=new_version,
                    link=link,
                    content_length=content_length,
                    spt_version=SPT_VERSION,
                ),
                "update_reason": "newer version available",
            }
        ],
    )
    respx_router.get("/mods/updates").mock(return_value=httpx.Response(200, json=success_envelope(payload)))


def test_update_mod_to_a_cached_version_skips_the_download(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
    install_commit: InstallCommit,
    make_archive: MakeArchive,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """If update_mod always downloaded the recommended version, this fails:
    the download route would be called even though a matching archive is
    already cached for the recommended version id.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    install_commit(
        clean_repo,
        "UpdateCacheMod",
        "1.0.0",
        mod_type="server",
        files={
            "SPT/user/mods/UpdateCacheMod/package.json": json.dumps(
                {"name": "UpdateCacheMod", "version": "1.0.0", "author": "Acme"}
            )
        },
        **forge_trailers("10", "100"),
    )
    new_archive = make_archive(
        {
            "SPT/user/mods/UpdateCacheMod/package.json": json.dumps(
                {"name": "UpdateCacheMod", "version": "2.0.0", "author": "Acme"}
            )
        },
        "zip",
    )
    body = new_archive.read_bytes()
    link = "https://dl.example/update-cache-mod-2.0.0.zip"
    _mock_updates_single(
        respx_router,
        current_id=100,
        mod_id=10,
        name="UpdateCacheMod",
        slug="update-cache-mod",
        current_version="1.0.0",
        new_version_id=200,
        new_version="2.0.0",
        link=link,
        content_length=len(body),
    )
    route = mock_download_route(respx_router, link, new_archive)
    seed_download_cache_entry(download_cache_dir(), 200, "cached.zip", body)
    client = client_factory()

    result = services.update_mod(clean_repo.path, "UpdateCacheMod", db_path=db_path, client=client)

    assert route.call_count == 0
    assert result.version == "2.0.0"
    assert result.notice == ""


def test_update_mod_to_an_uncached_version_downloads_once_and_caches_it(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
    install_commit: InstallCommit,
    make_archive: MakeArchive,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """If update_mod's download were not cached afterwards, this fails: no
    archive would be left under the recommended version id in the download
    cache directory.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    install_commit(
        clean_repo,
        "FreshCacheMod",
        "1.0.0",
        mod_type="server",
        files={
            "SPT/user/mods/FreshCacheMod/package.json": json.dumps(
                {"name": "FreshCacheMod", "version": "1.0.0", "author": "Acme"}
            )
        },
        **forge_trailers("11", "110"),
    )
    new_archive = make_archive(
        {
            "SPT/user/mods/FreshCacheMod/package.json": json.dumps(
                {"name": "FreshCacheMod", "version": "2.0.0", "author": "Acme"}
            )
        },
        "zip",
    )
    body = new_archive.read_bytes()
    link = "https://dl.example/fresh-cache-mod-2.0.0.zip"
    _mock_updates_single(
        respx_router,
        current_id=110,
        mod_id=11,
        name="FreshCacheMod",
        slug="fresh-cache-mod",
        current_version="1.0.0",
        new_version_id=210,
        new_version="2.0.0",
        link=link,
        content_length=len(body),
    )
    route = mock_download_route(respx_router, link, new_archive)
    client = client_factory()

    result = services.update_mod(clean_repo.path, "FreshCacheMod", db_path=db_path, client=client)

    assert route.call_count == 1
    assert result.version == "2.0.0"
    cached_entry = download_cache_dir() / "210"
    cached_files = [path for path in cached_entry.iterdir() if path.name != "meta.json"]
    assert len(cached_files) == 1
    assert cached_files[0].read_bytes() == body


def test_install_mod_leaves_no_leftover_staging_directories(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
    make_archive: MakeArchive,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """If ``install_mod`` no longer cleaned up its per-entry temp directory
    (dropped when the plan-level wrapper was replaced with a per-entry one),
    this fails: a ``sptmod-*`` directory would be left behind in the shared
    staging area.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    archive = package_archive(make_archive, "StagingMod", "Staging Mod", "1.0.0")
    link = "https://dl.example/staging-mod-1.0.0.zip"
    content_length = len(archive.read_bytes())
    client = seed_target(
        client_factory,
        respx_router,
        db_path,
        mod_id=703,
        name="Staging Mod",
        version="1.0.0",
        version_id=7030,
        link=link,
        content_length=content_length,
    )
    echo_dependencies(respx_router, [])
    mock_download(respx_router, link, archive)

    services.install_mod(clean_repo.path, "Staging Mod", "1.0.0", db_path=db_path, client=client)

    assert not list(staging_dir().glob("sptmod-*"))


def test_no_download_progress_message_during_a_cache_hit_mentions_git_vocabulary(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
    make_archive: MakeArchive,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The download-cache path must speak about files, not about the git
    internals it happens to sit next to: a cache hit is not a "commit" and
    the cache is not a "repository". Scoped to the ``download`` step's own
    messages, which is what the caching feature actually touched -- the
    unrelated ``commit`` install step ("committing X Y") is untouched by
    this feature and out of scope here.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    archive = package_archive(make_archive, "PlainWordsMod", "Plain Words Mod", "1.0.0")
    link = "https://dl.example/plain-words-mod-1.0.0.zip"
    content_length = len(archive.read_bytes())
    client = seed_target(
        client_factory,
        respx_router,
        db_path,
        mod_id=704,
        name="Plain Words Mod",
        version="1.0.0",
        version_id=7040,
        link=link,
        content_length=content_length,
    )
    echo_dependencies(respx_router, [])
    mock_download(respx_router, link, archive)
    services.install_mod(clean_repo.path, "Plain Words Mod", "1.0.0", db_path=db_path, client=client)
    services.remove_mod(clean_repo.path, "Plain Words Mod")

    download_messages: list[str] = []

    def _progress(step: str, percent: int, message: str) -> None:
        # The parameter names are part of the Progress protocol.
        del percent
        if step == "download":
            download_messages.append(message)

    services.install_mod(
        clean_repo.path,
        "Plain Words Mod",
        "1.0.0",
        db_path=db_path,
        client=client,
        progress=_progress,
    )

    assert download_messages  # sanity: the cache-hit path did report progress
    forbidden = ("git", "commit", "repository", "revert", "cherry")
    for message in download_messages:
        lowered = message.lower()
        for word in forbidden:
            assert word not in lowered, f"{word!r} leaked into {message!r}"


# --- unusable downloads -----------------------------------------------------


def _another_file(archive: bytes) -> bytes:
    """Return a file of the same size that is no archive."""
    return b"#" * len(archive)


def _damaged_inside(archive: bytes) -> bytes:
    """Return the 7z archive with intact headers and its packed content, behind 32 bytes of header, damaged."""
    return archive[:32] + bytes(byte ^ 0x5A for byte in archive[32:62]) + archive[62:]


_unusable_downloads = pytest.mark.parametrize(
    ("archive_format", "spoil", "size_published"),
    [
        pytest.param("zip", _another_file, True, id="another-file-of-the-published-size"),
        pytest.param("zip", _another_file, False, id="another-file-without-a-published-size"),
        pytest.param("7z", _damaged_inside, True, id="damaged-inside"),
    ],
)


def _serve_first_then(respx_router: respx.MockRouter, link: str, first: bytes, then: bytes) -> respx.Route:
    """Serve ``first`` to the first download of ``link`` and ``then`` to the second."""
    return respx_router.get(link).mock(
        side_effect=[httpx.Response(200, content=first), httpx.Response(200, content=then)]
    )


@_unusable_downloads
def test_install_mod_downloads_again_after_an_unusable_download(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
    make_archive: MakeArchive,
    archive_format: str,
    spoil: Callable[[bytes], bytes],
    size_published: bool,
) -> None:
    """A download that cannot be unpacked fails one install, not every later one.

    Its size gives nothing away, so it has joined the cache. Were it kept
    there, each attempt would unpack the same broken file until the player
    clears the cache. The next attempt has to fetch the archive again.
    """
    package = json.dumps({"name": "Retry Mod", "version": "1.0.0", "author": "Acme"})
    archive = make_archive({"SPT/user/mods/RetryMod/package.json": package}, archive_format).read_bytes()
    link = f"https://dl.example/retry-mod-1.0.0.{archive_format}"
    client = seed_target(
        client_factory,
        respx_router,
        db_path,
        mod_id=705,
        name="Retry Mod",
        version="1.0.0",
        version_id=7050,
        link=link,
        content_length=len(archive) if size_published else None,
    )
    echo_dependencies(respx_router, [])
    route = _serve_first_then(respx_router, link, spoil(archive), archive)
    before = capture(clean_repo.path)

    with pytest.raises(ArchiveError):
        services.install_mod(clean_repo.path, "Retry Mod", "1.0.0", db_path=db_path, client=client)
    assert not capture(clean_repo.path).differences(before)
    services.install_mod(clean_repo.path, "Retry Mod", "1.0.0", db_path=db_path, client=client)

    assert route.call_count == 2
    assert (clean_repo.path / "SPT/user/mods/RetryMod/package.json").read_text(encoding="utf-8") == package


@_unusable_downloads
def test_update_mod_downloads_again_after_an_unusable_download(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
    install_commit: InstallCommit,
    make_archive: MakeArchive,
    archive_format: str,
    spoil: Callable[[bytes], bytes],
    size_published: bool,
) -> None:
    """The same for an update: one failure that leaves the old version, then the new one."""
    installed_file = "SPT/user/mods/RetryMod/package.json"
    old = json.dumps({"name": "RetryMod", "version": "1.0.0", "author": "Acme"})
    new = json.dumps({"name": "RetryMod", "version": "2.0.0", "author": "Acme"})
    install_commit(
        clean_repo, "RetryMod", "1.0.0", mod_type="server", files={installed_file: old}, **forge_trailers("12", "120")
    )
    archive = make_archive({installed_file: new}, archive_format).read_bytes()
    link = f"https://dl.example/retry-mod-2.0.0.{archive_format}"
    _mock_updates_single(
        respx_router,
        current_id=120,
        mod_id=12,
        name="RetryMod",
        slug="retry-mod",
        current_version="1.0.0",
        new_version_id=220,
        new_version="2.0.0",
        link=link,
        content_length=len(archive) if size_published else None,
    )
    route = _serve_first_then(respx_router, link, spoil(archive), archive)
    client = client_factory()
    before = capture(clean_repo.path)

    with pytest.raises(ArchiveError):
        services.update_mod(clean_repo.path, "RetryMod", db_path=db_path, client=client)
    assert not capture(clean_repo.path).differences(before)
    result = services.update_mod(clean_repo.path, "RetryMod", db_path=db_path, client=client)

    assert route.call_count == 2
    assert result.version == "2.0.0"
    assert (clean_repo.path / installed_file).read_text(encoding="utf-8") == new


@pytest.mark.usefixtures("no_rar_tool")
def test_a_download_only_a_missing_tool_cannot_unpack_is_kept(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
) -> None:
    """Without a tool for rar archives the file itself is fine, so it is not fetched twice."""
    archive = Path(__file__).parent / "data" / "rar5-subdirs.rar"
    link = "https://dl.example/rar-mod-1.0.0.rar"
    client = seed_target(
        client_factory,
        respx_router,
        db_path,
        mod_id=706,
        name="Rar Mod",
        version="1.0.0",
        version_id=7060,
        link=link,
        content_length=archive.stat().st_size,
    )
    echo_dependencies(respx_router, [])
    route = mock_download_route(respx_router, link, archive)

    for _attempt in range(2):
        with pytest.raises(ArchiveError, match="no rar backend found"):
            services.install_mod(clean_repo.path, "Rar Mod", "1.0.0", db_path=db_path, client=client)

    assert route.call_count == 1


def _bcj2_archive(make_archive: MakeArchive) -> Path:
    """Return a 7z archive with the filter only libarchive can read."""
    del make_archive
    return Path(__file__).parent / "data" / "bcj2-mod.7z"


def _archive_in(archive_format: str) -> Callable[[MakeArchive], Path]:
    """Return what builds an archive of the mod in ``archive_format``."""
    return lambda make_archive: make_archive({"BepInEx/plugins/Full/Full.dll": "code"}, archive_format)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(_archive_in("zip"), id="zip"),
        pytest.param(_archive_in("7z"), id="7z"),
        pytest.param(_bcj2_archive, id="7z-read-by-libarchive"),
    ],
)
def test_a_download_is_kept_when_the_disk_is_full(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
    make_archive: MakeArchive,
    build: Callable[[MakeArchive], Path],
) -> None:
    """There is no room to unpack the mod, which says nothing about the file.

    Fetching it again would not help either, so a second attempt on the full
    disk needs no download.
    """
    archive = build(make_archive)
    link = f"https://dl.example/{archive.name}"
    client = seed_target(
        client_factory,
        respx_router,
        db_path,
        mod_id=707,
        name="Full Mod",
        version="1.0.0",
        version_id=7070,
        link=link,
        content_length=archive.stat().st_size,
    )
    echo_dependencies(respx_router, [])
    route = mock_download_route(respx_router, link, archive)

    for _attempt in range(2):
        with no_space_to_unpack(), pytest.raises(ArchiveError, match="No space left on device"):
            services.install_mod(clean_repo.path, "Full Mod", "1.0.0", db_path=db_path, client=client)

    assert route.call_count == 1


def test_an_update_goes_through_with_the_first_download_once_there_is_room(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
    install_commit: InstallCommit,
    make_archive: MakeArchive,
) -> None:
    """An update stopped by a full disk succeeds after making room, without another download."""
    install_commit(clean_repo, "FullMod", "1.0.0", **forge_trailers("13", "130"))
    archive = make_archive({"BepInEx/plugins/FullMod.dll": "code of 2.0.0"}, "zip")
    link = "https://dl.example/full-mod-2.0.0.zip"
    _mock_updates_single(
        respx_router,
        current_id=130,
        mod_id=13,
        name="FullMod",
        slug="full-mod",
        current_version="1.0.0",
        new_version_id=230,
        new_version="2.0.0",
        link=link,
        content_length=archive.stat().st_size,
    )
    route = mock_download_route(respx_router, link, archive)
    client = client_factory()

    with no_space_to_unpack(), pytest.raises(ArchiveError, match="No space left on device"):
        services.update_mod(clean_repo.path, "FullMod", db_path=db_path, client=client)
    result = services.update_mod(clean_repo.path, "FullMod", db_path=db_path, client=client)

    assert result.version == "2.0.0"
    assert route.call_count == 1


def test_an_unusable_archive_of_the_player_is_not_deleted(clean_repo: Repo, tmp_path: Path) -> None:
    """Only a download is dropped; a file the player picked stays where it is."""
    archive = tmp_path / "my-mod.zip"
    archive.write_bytes(b"no archive at all")

    with pytest.raises(ArchiveError):
        services.install_from_archive(clean_repo.path, archive)

    assert archive.read_bytes() == b"no archive at all"

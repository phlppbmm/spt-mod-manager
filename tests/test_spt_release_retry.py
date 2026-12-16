"""What happens to the downloaded SPT release when a version change fails.

A wrong file can get into the download cache where its size gives nothing
away. It must not fail every later attempt, so it goes with the attempt that
found out. A file that is fine stays, because a release is large: it is not
downloaded again after a refusal that has another reason.
"""

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from conftest import forge_trailers
from fixture_types import InstallCommit, MakeArchive, MakeSptRelease
from fixtures_forge import no_space_to_unpack, seed_catalog
from fixtures_spt import BUILD, INSTALLED, NEW, OTHER_BUILD, SptReleaseSource, offer, spt_release_members
from forge_json import mod_json_with_versions
from game_sequences import capture
from sptmod.core import game_dir, services
from sptmod.core.errors import ArchiveError, ClientBuildMismatchError, GameRunningError, SptModsIncompatibleError
from sptmod.core.repo import Repo

type Spoil = Callable[[Path, MakeArchive], bytes]


def _another_file(release: Path, make_archive: MakeArchive) -> bytes:
    """Return a file of the same size that is no archive."""
    del make_archive
    return b"#" * release.stat().st_size


def _no_complete_spt(release: Path, make_archive: MakeArchive) -> bytes:
    """Return a readable archive that holds the release without its server."""
    del release
    members = spt_release_members(NEW, BUILD).items()
    return make_archive(
        {name: content for name, content in members if "SPT.Server" not in name}, "zip"
    ).read_bytes()


@pytest.mark.parametrize(
    ("spoil", "size_published"),
    [
        pytest.param(_another_file, True, id="another-file-of-the-published-size"),
        pytest.param(_another_file, False, id="another-file-without-a-published-size"),
        pytest.param(_no_complete_spt, False, id="no-complete-spt"),
    ],
)
def test_the_next_attempt_after_an_unusable_release_downloads_it_again(
    spt_game_dir: Path,
    spt_release_source: SptReleaseSource,
    make_spt_release: MakeSptRelease,
    make_archive: MakeArchive,
    spoil: Spoil,
    size_published: bool,
) -> None:
    """The server sends a wrong file first and the release afterwards.

    The first attempt fails and changes nothing in the game folder. The second
    has to fetch the release and put it in place: were the wrong file kept,
    every attempt would fail on it until the player clears the cache.
    """
    release = make_spt_release(version=NEW, client_build=BUILD)
    route = spt_release_source.offer(release, version=NEW, client_build=BUILD, size_published=size_published)
    route.mock(
        side_effect=[
            httpx.Response(200, content=spoil(release, make_archive)),
            httpx.Response(200, content=release.read_bytes()),
        ]
    )
    before = capture(spt_game_dir)

    with pytest.raises(ArchiveError):
        services.apply_spt_release(spt_game_dir, NEW)
    assert not capture(spt_game_dir).differences(before)
    result = services.apply_spt_release(spt_game_dir, NEW)

    assert route.call_count == 2
    assert (result.previous_version, result.version) == (INSTALLED, NEW)
    assert (spt_game_dir / "winhttp.dll").read_text(encoding="utf-8") == f"doorstop of {NEW}"


@pytest.mark.usefixtures("no_rar_tool")
def test_a_release_only_a_missing_tool_cannot_unpack_is_kept(
    spt_game_dir: Path, spt_release_source: SptReleaseSource
) -> None:
    """Without a tool for the archive the file itself is fine, so it is not fetched twice."""
    archive = Path(__file__).parent / "data" / "rar5-subdirs.rar"
    route = spt_release_source.offer(archive, version=NEW, client_build=BUILD)

    for _attempt in range(2):
        with pytest.raises(ArchiveError, match="no rar backend found"):
            services.apply_spt_release(spt_game_dir, NEW)

    assert route.call_count == 1


def test_a_release_is_kept_when_the_disk_is_full(
    spt_game_dir: Path, spt_release_source: SptReleaseSource, make_spt_release: MakeSptRelease
) -> None:
    """There was no room to unpack the release; with room, the same download goes into place."""
    route = offer(spt_release_source, make_spt_release, NEW)
    before = capture(spt_game_dir)

    with no_space_to_unpack(), pytest.raises(ArchiveError, match="No space left on device"):
        services.apply_spt_release(spt_game_dir, NEW)
    assert not capture(spt_game_dir).differences(before)
    result = services.apply_spt_release(spt_game_dir, NEW)

    assert result.version == NEW
    assert route.call_count == 1


def test_a_release_for_another_game_build_is_kept(
    spt_game_dir: Path, spt_release_source: SptReleaseSource, make_spt_release: MakeSptRelease
) -> None:
    """The game has the wrong build, not the download, so asking again does not fetch it again."""
    route = offer(spt_release_source, make_spt_release, NEW, client_build=OTHER_BUILD)

    for _attempt in range(2):
        with pytest.raises(ClientBuildMismatchError):
            services.apply_spt_release(spt_game_dir, NEW)

    assert route.call_count == 1


def test_a_release_refused_for_the_running_game_or_the_mods_is_kept(
    spt_game_dir: Path,
    spt_release_source: SptReleaseSource,
    make_spt_release: MakeSptRelease,
    install_commit: InstallCommit,
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The player starts the game during the download, then a mod does not fit.

    Neither refusal says anything about the file. Once the game is closed and
    the mod is accepted, the change goes through with the first download.
    """
    install_commit(Repo(spt_game_dir), "Pinned", **forge_trailers("11"))
    seed_catalog(db_path, [mod_json_with_versions(mod_id=11, name="Pinned", constraints=[INSTALLED])])
    route = offer(spt_release_source, make_spt_release, NEW)
    running: list[str] = []
    monkeypatch.setattr(game_dir, "running_game_processes", lambda: list(running))

    def start_the_game(step: str, percent: int, message: str) -> None:
        """Let the game run as soon as the release is being unpacked."""
        del percent, message
        if step == "extract":
            running[:] = ["EscapeFromTarkov.exe"]

    with pytest.raises(GameRunningError):
        services.apply_spt_release(
            spt_game_dir, NEW, start_the_game, db_path=db_path, allow_incompatible_mods=True
        )
    running.clear()
    with pytest.raises(SptModsIncompatibleError):
        services.apply_spt_release(spt_game_dir, NEW, db_path=db_path)
    result = services.apply_spt_release(spt_game_dir, NEW, db_path=db_path, allow_incompatible_mods=True)

    assert result.version == NEW
    assert route.call_count == 1

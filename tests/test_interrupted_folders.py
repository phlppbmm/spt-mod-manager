"""Folders an interruption left behind, and operations that meet each other.

``test_faults_at_every_step`` ends operations wherever they can end. Here are
the situations around it: a lock file a dead git left, another sptmod working
on the folder at the same moment, a mod that changed its own files, and a
player who went on playing before opening sptmod again.

Four cases already worked and guard against regressions: the lock file of git's
settings, installing an archive next to another operation, a deleted file the
update ships again, and the profile changed after a crash.
"""

import json
import os
import shutil
import signal
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import respx

from conftest import clean_repo_at
from fault_injection import Fault, Operation, Scenario, interrupt_halfway, problems_after_every_step, settled_states
from fixture_types import ClientFactory, MakeSptRelease
from fixtures_launch import LaunchableGameDir
from fixtures_spt import SptReleaseSource, write_client_exe
from game_sequences import (
    MODS,
    PLUGINS,
    ForgeShelf,
    capture,
    files_below,
    git,
    managed_files,
    mod_archive,
    mod_states,
    write_files,
)
from launch_helpers import login_ok
from pe_builder import build_synthetic_exe
from profile_cleanup_corpus import MOD_ITEM_ID
from spt_database import write_vanilla_database
from sptmod.core import game_dir, services
from sptmod.core.errors import GameRunningError, ModNotFoundError
from sptmod.core.models import Progress
from sptmod.core.repo import Repo
from sptmod.core.sptserver import PING_PATH
from sptmod.core.workspace import game_lock

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)

FIRST = {f"{MODS}/CoolMod/mod.js": "code of 1.0.0", f"{MODS}/CoolMod/setup/once.txt": "read once, then deleted"}
SECOND = {f"{MODS}/CoolMod/mod.js": "code of 2.0.0", f"{PLUGINS}/CoolMod/cool.dll": "MZ 2.0.0"}
NEIGHBOUR_DLL = f"{PLUGINS}/Neighbour/neighbour.dll"


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that recommends whatever release a test published last."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


@pytest.fixture
def game(fake_game_dir: Path, shelf: ForgeShelf) -> Path:
    """A game folder with the first release of CoolMod and a neighbouring mod."""
    write_vanilla_database(fake_game_dir)
    clean_repo_at(fake_game_dir)
    shelf.install(fake_game_dir, "Neighbour", "1.0.0", {NEIGHBOUR_DLL: "MZ neighbour"})
    shelf.install(fake_game_dir, "CoolMod", "1.0.0", FIRST)
    return fake_game_dir


@pytest.mark.parametrize("lock", ["index.lock", "HEAD.lock", "config.lock", "refs/heads/{branch}.lock"])
def test_a_lock_a_dead_git_left_does_not_block_anything(game: Path, shelf: ForgeShelf, lock: str) -> None:
    """Update, disable and enable work although a killed git never removed its lock.

    Without clearing it every operation fails from then on, and the player is
    told to delete a file in a folder they were never told about.
    """
    branch = git(game, "symbolic-ref", "--short", "HEAD").strip()
    leftover = game / ".git" / lock.format(branch=branch)

    installed = managed_files(game)

    leftover.touch()
    services.disable_mod(game, "CoolMod")
    assert files_below(game, "CoolMod") == set()
    leftover.touch()
    services.enable_mod(game, "CoolMod")
    assert managed_files(game) == installed
    leftover.touch()
    shelf.upgrade(game, "CoolMod", "2.0.0", SECOND)

    assert files_below(game, "CoolMod") == {f"{MODS}/CoolMod/package.json", *SECOND}
    assert not capture(game).unrecorded


def test_work_git_staged_but_never_recorded_is_not_taken_along(game: Path) -> None:
    """What a killed operation had staged does not become part of the next one.

    The folder itself is whole; only git's list of prepared changes still
    holds the interrupted work, here the deletion of a neighbouring mod.
    """
    before = capture(game)
    git(game, "rm", "--cached", "-r", "--quiet", "--", f"{MODS}/Neighbour", f"{PLUGINS}/Neighbour")

    services.disable_mod(game, "CoolMod")

    after = capture(game)
    assert not after.unrecorded
    assert after.mods["Neighbour"] == before.mods["Neighbour"]
    assert len(after.history) == len(before.history) + 1
    assert files_below(game, "Neighbour") == {path for path in before.files if "Neighbour" in path}


# --- another operation at the same moment -------------------------------------


def _while_another_operation_writes(root: Path, half_written: Path, act: Callable[[Progress], object]) -> None:
    """Run ``act`` while another operation holds the folder with one file half written.

    The other operation finishes its file as soon as ``act`` reports that it
    waits, or at the latest when it ends. ``act`` gets the progress callback to
    pass on.
    """
    complete = half_written.read_bytes()
    writing, go_on = threading.Event(), threading.Event()

    def other_operation() -> None:
        with game_lock(root, "installing something else"):
            half_written.write_bytes(complete[:3])
            writing.set()
            go_on.wait(timeout=4)
            half_written.write_bytes(complete)

    def progress(step: str, percent: int, message: str) -> None:
        del step, percent
        if "waiting for another operation" in message:
            go_on.set()

    other = threading.Thread(target=other_operation)
    other.start()
    try:
        assert writing.wait(timeout=2)
        act(progress)
    finally:
        go_on.set()
        other.join()


def test_an_update_does_not_record_what_another_operation_is_writing(game: Path, shelf: ForgeShelf) -> None:
    """The check before the download leaves the other operation's files alone.

    Looking at the folder without holding it takes the half-written file for
    settings the neighbouring mod changed, and records it as that.
    """
    shelf.publish("CoolMod", "2.0.0", SECOND)
    history = capture(game).history

    _while_another_operation_writes(
        game,
        game / NEIGHBOUR_DLL,
        lambda progress: services.update_mod(
            game, "CoolMod", progress=progress, db_path=shelf.db_path, client=shelf.client
        ),
    )

    after = capture(game)
    assert after.history == [*history, "mod: CoolMod 1.0.0 → 2.0.0"]
    assert after.files[NEIGHBOUR_DLL] == (b"MZ neighbour", False)


def test_an_install_does_not_record_what_another_operation_is_writing(game: Path, tmp_path: Path) -> None:
    """Installing an archive waits its turn before it looks at the folder."""
    archive = mod_archive(tmp_path / "more", "Third", "1.0.0", {f"{MODS}/Third/mod.js": "x"})
    history = capture(game).history

    _while_another_operation_writes(
        game,
        game / NEIGHBOUR_DLL,
        lambda progress: services.install_from_archive(game, archive, progress=progress),
    )

    assert capture(game).history == [*history, "mod: Third 1.0.0"]


def test_an_spt_change_does_not_record_what_another_operation_is_writing(
    fake_game_dir_runtime: Path,
    tmp_path: Path,
    db_path: Path,
    spt_release_source: SptReleaseSource,
    make_spt_release: MakeSptRelease,
) -> None:
    """Changing the SPT version leaves a half-written mod file out of the history, too."""
    root = fake_game_dir_runtime
    write_files(root, {"SPT_Runtime/SPT.Server.exe": build_synthetic_exe("4.1.0")})
    write_client_exe(root)
    clean_repo_at(root)
    archive = mod_archive(tmp_path / "more", "Neighbour", "1.0.0", {NEIGHBOUR_DLL: "MZ neighbour"})
    services.install_from_archive(root, archive)
    spt_release_source.offer(make_spt_release(version="4.1.1"), version="4.1.1")
    history = capture(root).history

    _while_another_operation_writes(
        root,
        root / NEIGHBOUR_DLL,
        lambda progress: services.apply_spt_release(root, "4.1.1", progress, db_path=db_path),
    )

    assert capture(root).history == [*history, "spt: 4.1.1"]


@pytest.mark.parametrize("operation", ["remove", "disable"])
def test_a_mod_taken_out_during_its_update_stays_out(game: Path, shelf: ForgeShelf, operation: str) -> None:
    """The update ends with the mod not being there, and installs nothing.

    The player decides while the download runs, from another window. The
    update knows the mod from before and would otherwise put it back.
    """
    newer = {**FIRST, **SECOND}
    body = mod_archive(shelf.archives, "CoolMod", "2.0.0", newer).read_bytes()

    def taken_out_meanwhile(request: httpx.Request) -> httpx.Response:
        del request
        take_out = services.remove_mod if operation == "remove" else services.disable_mod
        take_out(game, "CoolMod")
        return httpx.Response(200, content=body, headers={"Content-Length": str(len(body))})

    shelf.publish("CoolMod", "2.0.0", newer).mock(side_effect=taken_out_meanwhile)

    with pytest.raises(ModNotFoundError):
        shelf.update(game, "CoolMod")

    assert files_below(game, "CoolMod") == set()
    assert mod_states(game)["CoolMod"] == ("1.0.0", "removed" if operation == "remove" else "disabled")


# --- recovering at the wrong moment -------------------------------------------


def _disable_neighbour(root: Path) -> None:
    """Disable the neighbouring mod, the operation that follows an interruption."""
    services.disable_mod(root, "Neighbour")


@pytest.mark.timeout(120)
@pytest.mark.parametrize(
    "refused", [_disable_neighbour, services.snapshot], ids=["changing-a-mod", "securing-a-profile"]
)
def test_nothing_is_recovered_while_the_game_runs(
    game: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: Operation
) -> None:
    """With the game open the mixed folder is left exactly as it is, then settled.

    Files cannot be swapped under a running game. The refusal must neither
    touch them nor record the mixed state as the player's own, and once the
    game is closed the next operation finds the complete old folder.
    """
    scenario = Scenario(
        template=game,
        operation=lambda root: services.disable_mod(root, "CoolMod"),
        follow_up=_disable_neighbour,
        scratch=tmp_path / "scratch",
    )
    old, _ = settled_states(scenario)
    interrupt_halfway(scenario)
    mixed = capture(game)
    running = ["EscapeFromTarkov.exe"]
    monkeypatch.setattr(game_dir, "running_game_processes", lambda: running)

    with pytest.raises(GameRunningError):
        refused(game)

    assert not capture(game).differences(mixed)
    running.clear()
    scenario.follow_up(game)
    assert not capture(game).differences(old)


@pytest.mark.timeout(120)
def test_launching_recovers_before_anything_is_started(
    launchable_repo: tuple[LaunchableGameDir, Repo], tmp_path: Path, fika_store: Path, mod_set_store: Path
) -> None:
    """The server is first contacted when the folder is whole again.

    A player who only wants to play never triggers another operation. Starting
    the server on the mixed folder would load half a mod.
    """
    launchable, _ = launchable_repo
    root = launchable.root
    files = {f"{PLUGINS}/CoolMod/{name}.dll": f"MZ {name}" for name in ("one", "two", "three")}
    services.install_from_archive(root, mod_archive(tmp_path / "more", "CoolMod", "1.0.0", files))
    whole = {path: entry for path, entry in managed_files(root).items() if "CoolMod" in path}
    scenario = Scenario(
        template=root,
        operation=lambda path: services.disable_mod(path, "CoolMod"),
        follow_up=services.list_mods,
        scratch=tmp_path / "scratch",
    )
    interrupt_halfway(scenario)
    assert files_below(root, "CoolMod") != set(whole)
    found: list[dict[str, tuple[bytes, bool]]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        del request
        found.append({path: entry for path, entry in managed_files(root).items() if "CoolMod" in path})
        return httpx.Response(200, json={"Response": "Pong!"})

    with respx.mock(base_url=launchable.base_url, assert_all_called=False) as router:
        router.get(PING_PATH).mock(side_effect=answer)
        login_ok(router)
        services.launch_profile(root, launchable.profile_id, fika_path=fika_store, store_path=mod_set_store)

    assert found[0] == whole
    assert mod_states(root) == {"CoolMod": ("1.0.0", "installed")}


# --- files that changed on their own ------------------------------------------


@pytest.mark.parametrize("shipped_again", [False, True], ids=["dropped-by-the-update", "shipped-again"])
def test_a_mod_that_deleted_a_file_of_its_own_can_be_updated(
    game: Path, shelf: ForgeShelf, shipped_again: bool
) -> None:
    """A file the mod cleaned up itself does not stop its update.

    It belongs to the old release and is already gone, so there is nothing
    left to delete; where the new release ships it, it simply comes back.
    """
    once = f"{MODS}/CoolMod/setup/once.txt"
    (game / once).unlink()

    shelf.upgrade(game, "CoolMod", "2.0.0", {**SECOND, once: "again"} if shipped_again else SECOND)

    assert files_below(game, "CoolMod") == {
        f"{MODS}/CoolMod/package.json",
        *SECOND,
        *([once] if shipped_again else []),
    }
    assert not capture(game).unrecorded


@pytest.mark.timeout(120)
def test_a_profile_played_on_after_a_crash_is_not_put_back(game: Path, tmp_path: Path) -> None:
    """Whatever step the crash hit, the profile the game saved since then stays.

    Settling an interrupted cleanup restores profiles, but the one the player
    has played on with is newer than anything sptmod could restore.
    """
    items = {f"{MODS}/Trader/db/templates/items.json": json.dumps({MOD_ITEM_ID: {"_id": MOD_ITEM_ID}})}
    services.install_from_archive(game, mod_archive(tmp_path / "more", "Trader", "1.0.0", items))
    profile = Path("SPT/user/profiles/abc.json")
    seen = {"characters": {"pmc": {"Encyclopedia": {MOD_ITEM_ID: True}}}}
    write_files(game, {profile.as_posix(): json.dumps(seen)})
    services.snapshot(game)
    played_on = json.dumps({**seen, "raids": 1})
    assert services.plan_profile_cleanup(game, "Trader").removals

    def play_on_and_settle(root: Path, _: int) -> list[str]:
        (root / profile).write_text(played_on, encoding="utf-8")
        services.disable_mod(root, "Neighbour")
        return [] if (root / profile).read_text(encoding="utf-8") == played_on else ["the progress is lost"]

    crash = Scenario(
        template=game,
        operation=lambda root: services.clean_profile(root, "Trader"),
        follow_up=lambda root: services.disable_mod(root, "Neighbour"),
        scratch=tmp_path / "crashes",
    )
    assert problems_after_every_step(crash, Fault.KILLED, play_on_and_settle) == []


@pytest.mark.timeout(120)
@pytest.mark.skipif(shutil.which("sptmod") is None, reason="sptmod is not on PATH; run under 'uv run pytest'")
def test_a_killed_sptmod_process_is_made_good_by_the_next_one(game: Path, tmp_path: Path) -> None:
    """The real program, killed from outside while it works, recovers as a new program.

    A git on ``PATH`` kills the sptmod that called it at its third call, its
    sixth and so on, until the install gets through. A new ``sptmod rpc`` then
    disables an unrelated mod. Nothing lives on in memory here, so all that
    helps is what the folder itself holds.
    """
    archive = mod_archive(tmp_path / "more", "Third", "1.0.0", {f"{MODS}/Third/mod.js": "x"})
    old, new = (shutil.copytree(game, tmp_path / name) for name in ("old", "new"))
    services.install_from_archive(new, archive)
    for settled in (old, new):
        services.disable_mod(settled, "Neighbour")
    complete = [capture(old), capture(new)]
    stub = tmp_path / "bin" / "git"
    stub.parent.mkdir()
    stub.write_text(
        '#!/bin/sh\necho x >> "$CALLS"\n'
        '[ "$(wc -l < "$CALLS")" -eq "$DEADLY" ] && kill -9 "$PPID" && exit 137\n'
        f'exec {shutil.which("git")} "$@"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)

    def run(name: str, deadly: int, request: dict[str, str]) -> int:
        calls = tmp_path / "calls"
        calls.write_text("", encoding="utf-8")
        path = f"{stub.parent}{os.pathsep}{os.environ['PATH']}"
        return subprocess.run(
            ["sptmod", "rpc", name],
            input=json.dumps(request),
            env={**os.environ, "PATH": path, "CALLS": str(calls), "DEADLY": str(deadly)},
            capture_output=True,
            text=True,
            check=False,
        ).returncode

    ended, deadly = -signal.SIGKILL, 0
    while ended == -signal.SIGKILL:
        deadly += 3
        root = shutil.copytree(game, tmp_path / f"killed-{deadly}")
        ended = run("install_from_archive", deadly, {"path": str(root), "archive": str(archive)})
        assert run("disable_mod", 0, {"path": str(root), "name": "Neighbour"}) == 0
        assert capture(root) in complete, f"killed at git call {deadly}"

    assert ended == 0
    assert deadly > 3

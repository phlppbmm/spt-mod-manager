"""Tests for launching, watching and reporting an SPT 5.0 game as a whole.

``test_launch_spt5.py`` covers the pieces; here ``launch_profile``,
``launch_status`` and ``watch_game`` run on a folder of SPT 5.0. Server and
game are the stubs of ``fake_launchable_dir``, answers of the server come from
respx, and the files BepInEx generates are written by the tests.
"""

import json
import os
import subprocess
import zlib
from collections.abc import Callable
from pathlib import Path

import httpx
import psutil
import pytest
import respx

from client_folder import ASSEMBLY, CLIENT, FIRST_SPT, NEXT_BUILD, NEXT_CLIENT, ClientFolder
from fixture_types import SpawnSleeper
from fixtures_launch import LaunchableGameDir, kill_launchable_processes, process_ref, stub_dump, write_launch_state
from launch_helpers import capture_progress, login_ok, pong_route, running_in, ticking, wait_until
from sptmod.core import game_dir
from sptmod.core.errors import GameRunningError, LaunchError, LauncherSettingsError, OperationInProgressError
from sptmod.core.game_dir import GameProcess
from sptmod.core.launch import (
    LAUNCH_LOCK_FILE_NAME,
    LAUNCH_LOG_FILE_NAME,
    LAUNCH_STATE_FILE_NAME,
    launch_profile,
    launch_status,
    watch_game,
)
from sptmod.core.sptserver import BUNDLE_FILE_PATH, BUNDLES_PATH, PING_PATH, PROFILES_PATH
from sptmod.core.workspace import LOCK_FILE_NAME, acquire_lock, release_lock

pytestmark = pytest.mark.timeout(5)

HOST = "https://10.0.0.5:6969"
LONG_START = (
    "The game is starting. The first start after setting up or updating SPT takes several minutes. "
    "Do not close the game."
)


def _write(root: Path, name: str, modified: float | None = None) -> None:
    """Write the file ``name`` below ``root``, last changed at ``modified`` or now."""
    file = root / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("x", encoding="utf-8")
    if modified is not None:
        os.utime(file, (modified, modified))


def _finish_files(root: Path) -> None:
    """Leave behind what BepInEx writes last when it has generated its files."""
    _write(root, "BepInEx/interop/assembly-hash.txt")


def _free_then_answering(router: respx.MockRouter) -> None:
    """Let nothing answer at first and an SPT server that accepts the sign-in afterwards."""
    pong = httpx.Response(200, json={"Response": "Pong!"})
    router.get(PING_PATH).mock(side_effect=[httpx.ConnectError("refused"), pong, pong])
    login_ok(router)
    router.get(BUNDLES_PATH).respond(200, json=[])


def _host_answers(router: respx.MockRouter, d: LaunchableGameDir) -> None:
    """Let the host answer as an SPT server that knows the profile of ``d``."""
    pong_route(router)
    login_ok(router)
    profile = {"profileId": d.profile_id, "username": d.username, "nickname": d.nickname}
    router.get(PROFILES_PATH).respond(200, json={"Response": [profile]})
    router.get(BUNDLES_PATH).respond(200, json=[])


@pytest.fixture(name="spt5")
def spt5_fixture(fake_launchable_dir: LaunchableGameDir) -> LaunchableGameDir:
    """The launchable folder with SPT 5.0 and an untouched client, never started so far."""
    root = fake_launchable_dir.root
    for name in ("BepInEx/core/BepInEx.Unity.IL2CPP.dll", "version.dll", "winhttp.dll"):
        _write(root, name)
    folder = ClientFolder(root)
    folder.install_client(CLIENT)
    folder.install_spt(CLIENT, FIRST_SPT)
    return fake_launchable_dir


def _overrides_seen(d: LaunchableGameDir) -> str:
    """Return the DLL overrides the stub game got, once it has written them down."""
    dump = Path(f"{d.umu_path}.dump.json")
    wait_until(lambda: dump.exists() and dump.read_text(encoding="utf-8").endswith("}"))
    value: str = stub_dump(d.umu_path)["env"]["WINEDLLOVERRIDES"]
    return value


# --------------------------------------------------------------------------
# launch_profile
# --------------------------------------------------------------------------


@pytest.mark.parametrize("on_host", [False, True], ids=["local-server", "fika-host"])
def test_spt5_is_started_with_the_overrides_its_loader_needs(spt5: LaunchableGameDir, on_host: bool) -> None:
    """Both ways to launch recognise the folder; without ``version.dll`` the game would refuse to run."""
    with respx.mock(base_url=HOST if on_host else spt5.base_url) as router:
        if on_host:
            _host_answers(router, spt5)
        else:
            _free_then_answering(router)
        launch_profile(spt5.root, spt5.profile_id, fika_host=HOST if on_host else "", poll_seconds=0.01)

    assert _overrides_seen(spt5) == "winhttp=n,b;version=n,b"


def _require_dotnet(d: LaunchableGameDir) -> None:
    """Let the server ask for the .NET runtime SPT 5.0 needs."""
    config = {"runtimeOptions": {"framework": {"name": "Microsoft.NETCore.App", "version": "10.0.0"}}}
    d.server_binary.with_name(f"{d.server_binary.name}.runtimeconfig.json").write_text(json.dumps(config), "utf-8")


def test_missing_dotnet_refuses_the_launch_before_the_server_is_started(
    spt5: LaunchableGameDir, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal names the runtime, and neither a program nor a note of one is left."""
    _require_dotnet(spt5)
    monkeypatch.setenv("DOTNET_ROOT", str(tmp_path))

    with respx.mock(base_url=spt5.base_url) as router:
        router.get(PING_PATH).mock(side_effect=httpx.ConnectError("refused"))
        with pytest.raises(LaunchError, match="Microsoft.NETCore.App 10.0.0"):
            launch_profile(spt5.root, spt5.profile_id)

    assert not Path(f"{spt5.server_binary}.dump.json").exists()
    assert not (spt5.root / LAUNCH_STATE_FILE_NAME).exists()


@pytest.mark.parametrize("on_host", [False, True], ids=["running-server", "fika-host"])
def test_missing_dotnet_does_not_matter_when_no_server_is_started(
    spt5: LaunchableGameDir, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on_host: bool
) -> None:
    """A server that already answers, here or at a host, needs no .NET from this launch."""
    _require_dotnet(spt5)
    monkeypatch.setenv("DOTNET_ROOT", str(tmp_path))

    with respx.mock(base_url=HOST if on_host else spt5.base_url, assert_all_called=False) as router:
        _host_answers(router, spt5)
        result = launch_profile(spt5.root, spt5.profile_id, fika_host=HOST if on_host else "")

    assert (result.server_started, result.client_pid > 0) == (False, True)


@pytest.mark.parametrize("on_host", [False, True], ids=["local-server", "fika-host"])
def test_unusable_linux_settings_refuse_the_launch_before_anything_starts(
    spt5: LaunchableGameDir, on_host: bool
) -> None:
    """The settings only the game needs are looked at first, so no server is started for nothing."""
    spt5.launcher_settings_file.write_text("not json", encoding="utf-8")

    with respx.mock(base_url=HOST if on_host else spt5.base_url, assert_all_called=False) as router:
        if on_host:
            _host_answers(router, spt5)
        else:
            _free_then_answering(router)
        with pytest.raises(LauncherSettingsError):
            launch_profile(spt5.root, spt5.profile_id, fika_host=HOST if on_host else "", poll_seconds=0.01)

    assert not Path(f"{spt5.server_binary}.dump.json").exists()
    assert not (spt5.root / LAUNCH_STATE_FILE_NAME).exists()


# --------------------------------------------------------------------------
# the game files
# --------------------------------------------------------------------------


def _launch(d: LaunchableGameDir, *, on_host: bool = False) -> list[tuple[str, int, str]]:
    """Launch ``d``, here or on a host, and return the reported progress."""
    events, progress = capture_progress()
    with respx.mock(base_url=HOST if on_host else d.base_url, assert_all_called=False) as router:
        if on_host:
            _host_answers(router, d)
        else:
            _free_then_answering(router)
        launch_profile(d.root, d.profile_id, True, progress, fika_host=HOST if on_host else "", poll_seconds=0.01)
    return events


@pytest.mark.parametrize(
    ("on_host", "before", "after", "between"),
    [
        pytest.param(False, None, "server", (4, 5), id="local-server"),
        pytest.param(True, "host", "login", (40, 80), id="fika-host"),
    ],
)
def test_the_game_files_are_patched_before_anything_is_started(
    spt5: LaunchableGameDir, on_host: bool, before: str | None, after: str, between: tuple[int, int]
) -> None:
    """Patching is a step of its own, in its slice of the progress, which never goes back.

    The server is started, or the sign-in at the host begins, only afterwards.
    """
    events = _launch(spt5, on_host=on_host)

    assert ClientFolder(spt5.root).files() == FIRST_SPT
    steps = list(dict.fromkeys(step for step, _, _ in events))
    at = steps.index("client-files")
    assert (steps[at - 1] if at else None, steps[at + 1]) == (before, after)
    percents = [percent for _, percent, _ in events]
    assert percents == sorted(percents)
    own = [(percent, message) for step, percent, message in events if step == "client-files"]
    assert (own[0][0], own[-1][0]) == between
    assert f"Patching {ASSEMBLY}" in [message for _, message in own]


@pytest.mark.parametrize("on_host", [False, True], ids=["local-server", "fika-host"])
def test_a_client_of_the_wrong_version_starts_nothing(spt5: LaunchableGameDir, on_host: bool) -> None:
    """The refusal names both versions, and neither the server nor the game is started."""
    ClientFolder(spt5.root).install_client(NEXT_CLIENT, NEXT_BUILD)

    with pytest.raises(LaunchError, match=NEXT_BUILD):
        _launch(spt5, on_host=on_host)

    assert ClientFolder(spt5.root).files() == NEXT_CLIENT
    assert not Path(f"{spt5.server_binary}.dump.json").exists()
    assert not Path(f"{spt5.umu_path}.dump.json").exists()
    assert not (spt5.root / LAUNCH_STATE_FILE_NAME).exists()


def test_nothing_is_patched_for_a_host_that_does_not_know_the_profile(spt5: LaunchableGameDir) -> None:
    """A launch that cannot work anyway leaves the game files alone."""
    with respx.mock(base_url=HOST, assert_all_called=False) as router:
        pong_route(router)
        router.get(PROFILES_PATH).respond(200, json={"Response": []})
        with pytest.raises(LaunchError, match="no profile with this id"):
            launch_profile(spt5.root, spt5.profile_id, fika_host=HOST)

    assert ClientFolder(spt5.root).files() == CLIENT


def test_nothing_is_patched_under_a_running_game(spt5: LaunchableGameDir, monkeypatch: pytest.MonkeyPatch) -> None:
    """A game that already runs uses these files, so the launch is refused before they are touched."""
    running = [GameProcess(pid=1, name="EscapeFromTarkov.exe", kind="client", started_at=1.0)]
    monkeypatch.setattr(game_dir, "game_processes", lambda: running)

    with pytest.raises(GameRunningError):
        launch_profile(spt5.root, spt5.profile_id)

    assert ClientFolder(spt5.root).files() == CLIENT


def test_the_folder_is_held_while_the_game_files_are_patched(spt5: LaunchableGameDir) -> None:
    """No change of SPT may swap the patch files meanwhile, and the folder is free again for the server."""
    free: dict[str, bool] = {}

    def _look(step: str, percent: int, message: str) -> None:
        del percent
        if message.startswith("Patching") or step == "server":
            try:
                release_lock(acquire_lock(spt5.root / LOCK_FILE_NAME, "a test", None, 0.0, 0.0))
                free[step] = True
            except OperationInProgressError:
                free[step] = False

    with respx.mock(base_url=spt5.base_url) as router:
        _free_then_answering(router)
        launch_profile(spt5.root, spt5.profile_id, True, _look, poll_seconds=0.01)

    assert free == {"client-files": False, "server": True}


def test_a_launch_waits_for_another_operation_before_it_patches(spt5: LaunchableGameDir) -> None:
    """An operation in progress is named in the launch's own step, and patching begins after it."""
    handle = acquire_lock(spt5.root / LOCK_FILE_NAME, "installing SAIN", None, 0.0, 0.0)
    seen: list[tuple[str, int, str]] = []

    def _finish(step: str, percent: int, message: str) -> None:
        if "installing SAIN" in message:
            assert ClientFolder(spt5.root).files() == CLIENT
            release_lock(handle)
            seen.append((step, percent, message))

    with respx.mock(base_url=spt5.base_url) as router:
        _free_then_answering(router)
        launch_profile(spt5.root, spt5.profile_id, True, _finish, poll_seconds=0.01)

    assert seen == [("client-files", 4, "waiting for another operation to finish (installing SAIN)")]
    assert ClientFolder(spt5.root).files() == FIRST_SPT


def test_a_launch_during_the_return_to_the_setup_is_refused(spt5: LaunchableGameDir) -> None:
    """The return may be putting the originals back, so the launch says what it would have to wait for."""
    handle = acquire_lock(spt5.root / LAUNCH_LOCK_FILE_NAME, "going back to the state at setup", None, 0.0, 0.0)
    try:
        with pytest.raises(LaunchError, match="put back to its state at setup"):
            _launch(spt5)
    finally:
        release_lock(handle)

    assert ClientFolder(spt5.root).files() == CLIENT


def test_a_folder_that_cannot_be_held_is_refused(spt5: LaunchableGameDir) -> None:
    """Without the hold on the folder nothing is patched, and the launch says that it cannot write there."""
    (spt5.root / LOCK_FILE_NAME).mkdir()

    with pytest.raises(LaunchError, match="cannot be written"):
        _launch(spt5)

    assert ClientFolder(spt5.root).files() == CLIENT


def test_a_folder_of_an_older_spt_is_neither_patched_nor_cleaned_up(fake_launchable_dir: LaunchableGameDir) -> None:
    """SPT 4.1 has patches at the same place, which stay the business of its own launcher."""
    d = fake_launchable_dir
    folder = ClientFolder(d.root)
    folder.install_spt(CLIENT, FIRST_SPT)
    names = ("BattlEye/BEService.exe", "ConsistencyInfo", "UnityCrashHandler64.exe")
    for name in names:
        folder.write(name, b"client")
    before = folder.contents()

    events = _launch(d)

    after = folder.contents()
    assert {name: after.get(name) for name in before} == before
    assert "client-files" not in [step for step, _, _ in events]


# --------------------------------------------------------------------------
# the mod files of the server
# --------------------------------------------------------------------------


@pytest.mark.parametrize("on_host", [False, True], ids=["local-server", "fika-host"])
def test_missing_mod_files_are_fetched_between_sign_in_and_game(spt5: LaunchableGameDir, on_host: bool) -> None:
    """The step lies between 80 and 95 percent, and the file is there before the game is started."""
    content = b"a rifle"
    entry = {"FileName": "rifle.bundle", "ModPath": "user/mods/Guns", "Crc": zlib.crc32(content), "Size": 7}
    stored = spt5.root / f"SPT_Runtime/user/cache/bundles/{entry['Crc']:08X}/rifle.bundle"
    events: list[tuple[str, int]] = []
    ready: list[bool] = []

    def _look(step: str, percent: int, message: str) -> None:
        del message
        events.append((step, percent))
        if step == "client":
            ready.append(stored.exists())

    with respx.mock(base_url=HOST if on_host else spt5.base_url) as router:
        if on_host:
            _host_answers(router, spt5)
        else:
            _free_then_answering(router)
        router.get(BUNDLES_PATH).respond(200, json=[entry])
        router.get(f"{BUNDLE_FILE_PATH}rifle.bundle").respond(200, content=content)
        launch_profile(
            spt5.root, spt5.profile_id, True, _look, fika_host=HOST if on_host else "", poll_seconds=0.01
        )

    assert ready == [True]
    assert list(dict.fromkeys(step for step, _ in events))[-4:] == ["login", "bundles", "client", "done"]
    percents = [percent for _, percent in events]
    assert percents == sorted(percents)
    assert {percent for step, percent in events if step == "bundles"} >= {80, 95}


@pytest.mark.parametrize("on_host", [False, True], ids=["local-server", "fika-host"])
def test_mod_files_that_cannot_be_fetched_undo_the_launch(spt5: LaunchableGameDir, on_host: bool) -> None:
    """No game is started, the server of this launch is closed again and nothing is remembered."""
    with respx.mock(base_url=HOST if on_host else spt5.base_url) as router:
        if on_host:
            _host_answers(router, spt5)
        else:
            _free_then_answering(router)
        router.get(BUNDLES_PATH).respond(500)
        with pytest.raises(LaunchError, match="mod files"):
            launch_profile(spt5.root, spt5.profile_id, fika_host=HOST if on_host else "", poll_seconds=0.01)

    assert not running_in(spt5.root)
    assert not Path(f"{spt5.umu_path}.dump.json").exists()
    assert not (spt5.root / LAUNCH_STATE_FILE_NAME).exists()


def test_the_server_of_an_older_spt_is_not_asked_for_mod_files(fake_launchable_dir: LaunchableGameDir) -> None:
    """The client of SPT 4.1 fetches them itself, and the launch goes from the sign-in to the game."""
    d = fake_launchable_dir
    events, progress = capture_progress()

    with respx.mock(base_url=HOST, assert_all_called=False) as router:
        _host_answers(router, d)
        question = router.get(BUNDLES_PATH).respond(500)
        launch_profile(d.root, d.profile_id, True, progress, fika_host=HOST)

    assert not question.called
    assert [(step, percent) for step, percent, _ in events][-3:] == [("login", 80), ("client", 95), ("done", 100)]


# --------------------------------------------------------------------------
# the long first start
# --------------------------------------------------------------------------


@pytest.mark.parametrize("on_host", [False, True], ids=["local-server", "fika-host"])
@pytest.mark.parametrize("finished", [False, True], ids=["files-missing", "files-ready"])
def test_the_player_is_told_about_the_long_first_start(
    spt5: LaunchableGameDir, on_host: bool, finished: bool
) -> None:
    """The closing progress message warns only while BepInEx still has to generate its files."""
    if finished:
        ClientFolder(spt5.root).prepare()
        _finish_files(spt5.root)
    events, progress = capture_progress()

    with respx.mock(base_url=HOST if on_host else spt5.base_url, assert_all_called=False) as router:
        _host_answers(router, spt5)
        launch_profile(spt5.root, spt5.profile_id, True, progress, fika_host=HOST if on_host else "")

    assert events[-1] == ("done", 100, "The game is starting" if finished else LONG_START)


def test_the_status_says_so_until_the_files_are_ready(spt5: LaunchableGameDir) -> None:
    """``preparing_files`` holds from the start of the game until the hash file is written, and ends with the game."""
    with respx.mock(base_url=HOST) as router:
        _host_answers(router, spt5)
        before = launch_status(spt5.root)
        launch_profile(spt5.root, spt5.profile_id, fika_host=HOST)

    _write(spt5.root, "BepInEx/interop/Assembly-CSharp.dll")
    during = launch_status(spt5.root)
    _finish_files(spt5.root)
    ready = launch_status(spt5.root)
    (spt5.root / "BepInEx/interop/assembly-hash.txt").unlink()
    kill_launchable_processes(spt5.root)
    closed = launch_status(spt5.root)

    assert [status.preparing_files for status in (before, during, ready, closed)] == [False, True, False, False]
    assert (during.client_running, during.client_stoppable) == (True, True)


def test_the_status_of_an_older_spt_never_says_so(fake_launchable_dir: LaunchableGameDir) -> None:
    """SPT 4.1 generates no such files, so their absence means nothing there."""
    d = fake_launchable_dir
    with respx.mock(base_url=HOST, assert_all_called=False) as router:
        _host_answers(router, d)
        launch_profile(d.root, d.profile_id, fika_host=HOST)

    status = launch_status(d.root)

    assert (status.client_running, status.preparing_files) == (True, False)


# --------------------------------------------------------------------------
# how far a game got
# --------------------------------------------------------------------------


def _log_after_the_game(root: Path, spawn: SpawnSleeper, play: Callable[[float], None]) -> str:
    """Watch a game that ends on the second look and return the launch log.

    ``play`` gets the time the game was started and writes the files it leaves.
    """
    client: subprocess.Popen[bytes] = spawn()
    started_at = psutil.Process(client.pid).create_time()
    write_launch_state(root, profile_id="p", client=process_ref(client.pid, started_at))
    play(started_at)

    def _on_tick(tick: int) -> None:
        if tick == 2:
            client.kill()
            client.wait(timeout=4)

    sleep, clock = ticking(_on_tick)
    watch_game(root, sleep=sleep, clock=clock)
    return (root / LAUNCH_LOG_FILE_NAME).read_text(encoding="utf-8")


@pytest.mark.usefixtures("own_processes_only")
@pytest.mark.parametrize(
    ("ages", "expected"),
    [
        pytest.param({}, "no new tushonka.log, so version.dll was not loaded", id="no-logs"),
        pytest.param(
            {"tushonka.log": -60, "BepInEx/LogOutput.log": -60},
            "no new tushonka.log, so version.dll was not loaded",
            id="logs-of-an-earlier-game",
        ),
        pytest.param(
            {"tushonka.log": 1, "BepInEx/LogOutput.log": -60},
            "stopped after version.dll was loaded and before BepInEx started",
            id="only-the-loader",
        ),
        pytest.param({"tushonka.log": 1, "BepInEx/LogOutput.log": 1}, "The game got as far as BepInEx.", id="bepinex"),
    ],
)
def test_the_launch_log_says_how_far_an_spt5_game_got(
    spt5: LaunchableGameDir, spawn_sleeper: SpawnSleeper, ages: dict[str, int], expected: str
) -> None:
    """Which log files are newer than the launch tells where a game that ended early stopped."""

    def _play(started_at: float) -> None:
        for name, seconds in ages.items():
            _write(spt5.root, name, started_at + seconds)

    assert expected in _log_after_the_game(spt5.root, spawn_sleeper, _play)


@pytest.mark.usefixtures("own_processes_only")
def test_the_launch_log_of_an_older_spt_says_nothing_about_it(
    fake_launchable_dir: LaunchableGameDir, spawn_sleeper: SpawnSleeper
) -> None:
    """SPT 4.1 has no such loader, so its launch log stays free of it."""
    text = _log_after_the_game(fake_launchable_dir.root, spawn_sleeper, lambda _started_at: None)

    assert "both gone" in text
    assert "tushonka" not in text
    assert "BepInEx" not in text

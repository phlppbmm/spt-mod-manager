"""Tests for starting the SPT 5.0 game on Linux without the official launcher:
the DLL overrides its loader needs, the settings sptmod works out when the
launcher wrote none, and the refusals before anything starts.

The game is always the stub program of ``fake_launchable_dir``, which writes
down the environment it got; home folders and Proton builds are synthetic.
"""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fixtures_launch import LaunchableGameDir, kill_launchable_processes, stub_dump
from launch_helpers import wait_until
from sptmod.core.errors import LaunchError, LauncherSettingsError
from sptmod.core.game_dir import detect_layout
from sptmod.core.launch import LAUNCH_LOG_FILE_NAME
from sptmod.core.launch.linux import proton_builds
from sptmod.core.launch.spawn import check_spt5_ready, spawn_client

pytestmark = pytest.mark.timeout(5)

_BOTH = "winhttp=n,b;version=n,b"


def _set(d: LaunchableGameDir, **linux_settings: Any) -> None:
    """Replace the whole Linux section of the launcher settings."""
    d.launcher_settings_file.write_text(json.dumps({"LinuxSettings": linux_settings}), encoding="utf-8")


def _started(d: LaunchableGameDir, program: Path, *, spt5: bool = True) -> dict[str, str]:
    """Start the game and return the environment its stub ``program`` got."""
    spawn_client(detect_layout(d.root), d.profile_id, d.base_url, spt5=spt5)
    wait_until(lambda: Path(f"{program}.dump.json").exists())
    wait_until(lambda: Path(f"{program}.dump.json").read_text(encoding="utf-8").endswith("}"))
    environment: dict[str, str] = stub_dump(program)["env"]
    kill_launchable_processes(d.root)
    return environment


def _proton(folder: Path, name: str) -> Path:
    """Create a Proton build called ``name`` in ``folder``."""
    build = folder / name
    build.mkdir(parents=True)
    for file in ("compatibilitytool.vdf", "toolmanifest.vdf", "proton"):
        (build / file).touch()
    return build


def _program(folder: Path, d: LaunchableGameDir) -> Path:
    """Put the stub program into ``folder`` as ``umu-run``."""
    folder.mkdir(parents=True)
    program = folder / "umu-run"
    program.write_text(d.umu_path.read_text(encoding="utf-8"), encoding="utf-8")
    program.chmod(0o755)
    return program


@pytest.fixture(name="in_prefix")
def in_prefix_fixture(fake_launchable_dir: LaunchableGameDir, tmp_path: Path) -> LaunchableGameDir:
    """The launchable folder, reached through a path inside a Wine prefix."""
    d = fake_launchable_dir
    inside = tmp_path / "prefix" / "drive_c" / "SPT"
    inside.parent.mkdir(parents=True)
    d.root.rename(inside)
    return LaunchableGameDir(
        root=inside,
        profile_id=d.profile_id,
        username=d.username,
        nickname=d.nickname,
        base_url=d.base_url,
        server_binary=inside / d.server_binary.relative_to(d.root),
        umu_path=inside / d.umu_path.relative_to(d.root),
        client_exe=inside / d.client_exe.relative_to(d.root),
        http_config_file=inside / d.http_config_file.relative_to(d.root),
        launcher_settings_file=inside / d.launcher_settings_file.relative_to(d.root),
    )


# --------------------------------------------------------------------------
# DLL overrides
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("player", "expected"),
    [
        pytest.param("winhttp=n,b", _BOTH, id="launcher-default"),
        pytest.param("", _BOTH, id="empty"),
        pytest.param("dxgi=n", f"dxgi=n;{_BOTH}", id="another-dll"),
        pytest.param("winhttp=b;version=b", "winhttp=b;version=b", id="both-set-by-the-player"),
        pytest.param("winhttp,version=n,b", "winhttp,version=n,b", id="both-in-one-entry"),
        pytest.param("winhttp version=n", "winhttp version=n", id="separated-by-a-space"),
        pytest.param("conversion=n", f"conversion=n;{_BOTH}", id="name-that-ends-alike"),
        pytest.param("WinHTTP=b", "WinHTTP=b;version=n,b", id="other-case"),
        pytest.param("*version=b", "*version=b;winhttp=n,b", id="any-folder"),
        pytest.param("version.DLL=b", "version.DLL=b;winhttp=n,b", id="with-extension"),
        pytest.param("dxgi=n;", f"dxgi=n;{_BOTH}", id="trailing-semicolon"),
        pytest.param("version", f"version;{_BOTH}", id="name-without-a-mode-is-ignored-by-wine"),
        pytest.param("version=", "version=;winhttp=n,b", id="switched-off"),
    ],
)
def test_spt5_gets_both_dll_overrides_and_keeps_the_players(
    fake_launchable_dir: LaunchableGameDir, player: str, expected: str
) -> None:
    """Whichever of the two DLLs the player did not name is added behind the player's own overrides.

    Names count the way Wine reads them. An entry added for a DLL the player
    named already would win over the player's, because Wine takes the last one.
    """
    d = fake_launchable_dir
    _set(
        d,
        PrefixPath="/prefix",
        UmuPath=str(d.umu_path),
        ProtonVersion="/proton",
        DefaultEnv='WINEDLLOVERRIDES="winhttp=n,b"',
        LaunchSettings=f'WINEDLLOVERRIDES="{player}"',
    )

    assert _started(d, d.umu_path)["WINEDLLOVERRIDES"] == expected


def test_spt5_adds_to_an_inherited_override(
    fake_launchable_dir: LaunchableGameDir, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Overrides the player set outside the launcher settings are kept as well."""
    d = fake_launchable_dir
    monkeypatch.setenv("WINEDLLOVERRIDES", "version=b")
    _set(d, PrefixPath="/prefix", UmuPath=str(d.umu_path), ProtonVersion="/proton")

    assert _started(d, d.umu_path)["WINEDLLOVERRIDES"] == "version=b;winhttp=n,b"


def test_older_spt_gets_the_overrides_unchanged(fake_launchable_dir: LaunchableGameDir) -> None:
    """Without the 5.0 switch the game gets exactly what the launcher settings say."""
    d = fake_launchable_dir

    assert _started(d, d.umu_path, spt5=False)["WINEDLLOVERRIDES"] == "winhttp=n,b"


# --------------------------------------------------------------------------
# settings the launcher did not write
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param(None, id="no-file"),
        pytest.param("{}", id="no-linux-section"),
        pytest.param('{"LinuxSettings": {"PrefixPath": "", "UmuPath": "", "ProtonVersion": ""}}', id="empty-values"),
    ],
)
def test_spt5_works_out_missing_linux_settings(
    in_prefix: LaunchableGameDir, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: str | None
) -> None:
    """Prefix, umu-run and Proton build are found without the launcher, and its file stays as it was.

    The prefix is the folder that holds the game's drive_c, umu-run comes from
    PATH, and of two builds the newest is taken and named in the launch log.
    """
    d = in_prefix
    if settings is None:
        d.launcher_settings_file.unlink()
    else:
        d.launcher_settings_file.write_text(settings, encoding="utf-8")
    program = _program(tmp_path / "bin", d)
    monkeypatch.setenv("PATH", f"{program.parent}:/usr/bin:/bin")
    data = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    _proton(data / "Steam" / "compatibilitytools.d", "ZZ-Proton9-27")
    newest = _proton(data / "umu" / "compatibilitytools", "ZZ-Proton10-4")

    environment = _started(d, program)

    assert environment["WINEPREFIX"] == str(tmp_path / "prefix")
    assert environment["PROTONPATH"] == str(newest)
    assert environment["WINEDLLOVERRIDES"] == _BOTH
    assert f"sptmod uses {newest}. To use another one, choose it" in (d.root / LAUNCH_LOG_FILE_NAME).read_text("utf-8")
    if settings is None:
        assert not d.launcher_settings_file.exists()
    else:
        assert d.launcher_settings_file.read_text(encoding="utf-8") == settings


@pytest.mark.parametrize("link_name", ["SPT", "drive_c"])
def test_spt5_finds_the_prefix_behind_a_linked_game_folder(
    in_prefix: LaunchableGameDir, tmp_path: Path, link_name: str
) -> None:
    """The path as given names the prefix when it can, and the folder a link leads to does otherwise.

    A link that is itself inside another prefix belongs to that one, because
    the player opened the game there.
    """
    d = in_prefix
    folder = tmp_path / "other" / link_name
    folder.mkdir(parents=True)
    link = folder / "game"
    link.symlink_to(d.root)
    _set(d, UmuPath=str(d.umu_path), ProtonVersion="/proton")

    prefix = _started(replace(d, root=link), d.umu_path)["WINEPREFIX"]

    assert prefix == str(tmp_path / ("other" if link_name == "drive_c" else "prefix"))


def test_spt5_uses_the_proton_folders_of_the_launcher_settings(
    fake_launchable_dir: LaunchableGameDir, tmp_path: Path
) -> None:
    """A build in a folder the player added in the launcher counts, and set values are kept."""
    d = fake_launchable_dir
    build = _proton(tmp_path / "mine", "ZZ-Proton99-1")
    _set(d, PrefixPath="/prefix", UmuPath=str(d.umu_path), ProtonVersion="", ProtonPaths=[str(tmp_path / "mine"), 7])

    environment = _started(d, d.umu_path)

    assert environment["PROTONPATH"] == str(build)
    assert environment["WINEPREFIX"] == "/prefix"


@pytest.mark.parametrize("own", [False, True], ids=["none-named", "named-by-the-player"])
def test_spt5_outside_of_any_prefix_uses_the_one_umu_would(
    fake_launchable_dir: LaunchableGameDir, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    """A new installation lies in any folder and has no launcher settings, and still has to start.

    umu takes the prefix the player's environment names and its own default
    otherwise, which it creates when it is not there.
    """
    d = fake_launchable_dir
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("WINEPREFIX", raising=False)
    if own:
        monkeypatch.setenv("WINEPREFIX", "/games/mine")
    _set(d, UmuPath=str(d.umu_path), ProtonVersion="/proton")

    prefix = _started(d, d.umu_path)["WINEPREFIX"]

    assert prefix == ("/games/mine" if own else str(tmp_path / "home" / "Games" / "umu" / "umu-default"))


def test_spt5_names_everything_that_cannot_be_found(
    fake_launchable_dir: LaunchableGameDir, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One refusal before anything starts names umu-run and Proton, and what to do about each."""
    d = fake_launchable_dir
    d.launcher_settings_file.unlink()
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))

    with pytest.raises(LauncherSettingsError) as caught:
        check_spt5_ready(detect_layout(d.root), starts_server=False, proton_roots=[tmp_path / "none"])

    text = str(caught.value)
    assert "Install umu-launcher" in text
    assert "Install a Proton build" in text
    assert str(d.launcher_settings_file) in text
    assert not Path(f"{d.umu_path}.dump.json").exists()


def test_spt5_refuses_damaged_launcher_settings(fake_launchable_dir: LaunchableGameDir) -> None:
    """A settings file that cannot be read is refused, because it may hold values the player chose."""
    d = fake_launchable_dir
    d.launcher_settings_file.write_text("not json", encoding="utf-8")

    with pytest.raises(LauncherSettingsError, match="cannot be read"):
        check_spt5_ready(detect_layout(d.root), starts_server=False)


# --------------------------------------------------------------------------
# the .NET check before a local server
# --------------------------------------------------------------------------


@pytest.mark.parametrize("starts_server", [True, False])
def test_spt5_needs_dotnet_only_for_a_server_started_here(
    fake_launchable_dir: LaunchableGameDir, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, starts_server: bool
) -> None:
    """Missing .NET refuses a launch that starts the server, and none that uses a running one."""
    d = fake_launchable_dir
    config = {"runtimeOptions": {"framework": {"name": "Microsoft.NETCore.App", "version": "10.0.0"}}}
    d.server_binary.with_name(f"{d.server_binary.name}.runtimeconfig.json").write_text(json.dumps(config), "utf-8")
    monkeypatch.setenv("DOTNET_ROOT", str(tmp_path))
    layout = detect_layout(d.root)

    if starts_server:
        with pytest.raises(LaunchError, match="Microsoft.NETCore.App 10.0.0"):
            check_spt5_ready(layout, starts_server=True)
    else:
        check_spt5_ready(layout, starts_server=False)


# --------------------------------------------------------------------------
# Proton builds
# --------------------------------------------------------------------------


def test_proton_builds_are_listed_by_version_with_ge_proton_first(tmp_path: Path) -> None:
    """GE-Proton comes first, newest version first, then every other build by its version.

    Numbers count by value and case does not matter; the first letter of a
    name says nothing about a build. A build without a version comes last, and
    a folder reached twice through a link lists its builds once.
    """
    root = tmp_path / "tools"
    expected = [
        "ge-proton11-5",
        "GE-Proton10-12",
        "GE-Proton10-4",
        "GE-Proton9-27",
        "proton-cachyos-10.0-20251222",
        "UMU-Proton-9.0-4",
        "UMU-Proton-9.0-3",
        "UMU-Latest",
    ]
    for name in sorted(expected):
        _proton(root, name)
    (tmp_path / "link").symlink_to(root)

    found = proton_builds([str(tmp_path / "link")], roots=[root, tmp_path / "missing"])

    assert [build.name for build in found] == expected
    assert {build.parent for build in found} == {root}


@pytest.mark.parametrize("missing", ["compatibilitytool.vdf", "toolmanifest.vdf", "proton"])
def test_proton_builds_leave_out_what_umu_cannot_run(tmp_path: Path, missing: str) -> None:
    """A Steam tool without the files umu needs, such as SteamTinkerLaunch, is no Proton build."""
    (_proton(tmp_path, "SteamTinkerLaunch") / missing).unlink()
    _proton(tmp_path, "LegacyRuntime")

    assert not proton_builds([], roots=[tmp_path])

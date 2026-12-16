"""Tests for the environment of the programs sptmod starts.

The packaged Linux app runs with variables its own launchers set: PyInstaller
puts the bundled libraries on the library path, and the AppImage launcher puts
folders of the mounted image in front of a dozen search paths. A program of the
player that inherits them loads the wrong libraries and dies, so git, the SPT
server, the client wrapper and the watcher have to see what the player had.
From source nothing was added, so nothing may be taken away.

Every program is a ``/bin/sh`` stub that records its environment: a Python stub
would itself break under the ``PYTHONHOME`` of an AppImage. Being packaged is
simulated through ``sys.frozen``, the attribute PyInstaller sets, and through
``sys.executable``, which is sptmod itself then.
"""

import os
import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import respx

from fixtures_launch import LaunchableGameDir
from launch_helpers import login_ok, wait_until
from sptmod.core.game_dir import detect_layout
from sptmod.core.launch import launch_profile
from sptmod.core.repo import Repo, ensure_git_available
from sptmod.core.sptserver import PING_PATH

# What one variable holds for sptmod and what the started program has to get;
# ``None`` is a variable that is not set. ``{app}`` stands for the folder
# ``APPDIR`` names, ``{path}`` for the player's own ``PATH``.
type Change = tuple[str | None, str | None]


def _recording_stub(program: Path, record: str, then: str) -> None:
    """Write a program that saves its environment to ``record`` and then runs ``then``."""
    program.write_text(
        f"""#!/bin/sh
'{shutil.which("env")}' -0 > "{record}.part"
'{shutil.which("mv")}' "{record}.part" "{record}"
exec {then}
""",
        encoding="utf-8",
    )
    program.chmod(0o755)


@pytest.fixture
def recording_game(
    fake_launchable_dir: LaunchableGameDir, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> LaunchableGameDir:
    """A launchable game whose server, client wrapper, git and watcher record their environment.

    The records are files in ``tmp_path``. Git is found through ``PATH``, keeps
    a record of its own for the question for its version, and does its real work.
    The watcher is sptmod itself, ``mounted/usr/bin/sptmod`` as in an AppImage;
    ``link`` is another way to the folder ``mounted``.
    """
    sleep = f"'{shutil.which('sleep')}' 30"
    _recording_stub(fake_launchable_dir.server_binary, f"{tmp_path}/server", sleep)
    _recording_stub(fake_launchable_dir.umu_path, f"{tmp_path}/umu", sleep)
    programs = tmp_path / "bin"
    programs.mkdir()
    _recording_stub(programs / "git", f"{tmp_path}/git$1", f"'{shutil.which('git')}' \"$@\"")
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    sptmod = tmp_path / "mounted" / "usr" / "bin" / "sptmod"
    sptmod.parent.mkdir(parents=True)
    _recording_stub(sptmod, f"{tmp_path}/watcher", sleep)
    (tmp_path / "link").symlink_to(tmp_path / "mounted")
    monkeypatch.setattr(sys, "executable", str(sptmod))
    return fake_launchable_dir


def _ask_for_git(_game: LaunchableGameDir) -> None:
    """Let sptmod check whether git is installed."""
    ensure_git_available(recheck=True)


def _use_git(game: LaunchableGameDir) -> None:
    """Let sptmod do real work with git."""
    Repo.init(detect_layout(game.root))


def _launch(game: LaunchableGameDir) -> None:
    """Launch the game: the address is free first, then the started server answers."""
    with respx.mock(base_url=game.base_url) as router:
        pong = httpx.Response(200, json={"Response": "Pong!"})
        router.get(PING_PATH).mock(side_effect=[httpx.ConnectError("refused"), pong])
        login_ok(router)
        launch_profile(game.root, game.profile_id, poll_seconds=0.0)


@dataclass(frozen=True)
class Program:
    """A program sptmod starts.

    Attributes:
        start: The public call that makes sptmod start it.
        record: The file in ``tmp_path`` its stub saves the environment to.
    """

    start: Callable[[LaunchableGameDir], None]
    record: str


each_program = pytest.mark.parametrize(
    "program",
    [
        pytest.param(Program(_ask_for_git, "git--version"), id="git-version"),
        pytest.param(Program(_use_git, "git-C"), id="git-call"),
        pytest.param(Program(_launch, "server"), id="server"),
        pytest.param(Program(_launch, "umu"), id="client-wrapper"),
        pytest.param(Program(_launch, "watcher"), id="watcher"),
    ],
)


def _assert_child_gets(
    changes: Mapping[str, Change], program: Program, game: LaunchableGameDir, directory: Path, app_dir: str = "mounted"
) -> None:
    """Set the variables of ``changes``, start ``program`` and compare what it got.

    ``APPDIR`` names the folder ``app_dir`` when one of the variables does.
    """
    known = {"app": str(directory / app_dir), "path": os.environ["PATH"]}
    wanted: dict[str, str | None] = {}
    with pytest.MonkeyPatch.context() as environment:
        environment.delenv("APPDIR", raising=False)
        if any("{app}" in given for given, _ in changes.values() if given is not None):
            environment.setenv("APPDIR", known["app"])
        for name, (given, expected) in changes.items():
            if given is None:
                environment.delenv(name, raising=False)
            else:
                environment.setenv(name, given.format_map(known))
            wanted[name] = None if expected is None else expected.format_map(known)
        program.start(game)
    record = directory / program.record
    wait_until(record.is_file)
    entries = record.read_text(encoding="utf-8").split("\0")
    received = {name: value for name, _, value in (entry.partition("=") for entry in entries)}

    assert {name: received.get(name) for name in wanted} == wanted


_PYINSTALLER: dict[str, Change] = {
    "LD_LIBRARY_PATH": ("/tmp/_MEIx7Qa/lib:/opt/player/lib", "/opt/player/lib"),
    "LD_LIBRARY_PATH_ORIG": ("/opt/player/lib", None),
    "_PYI_ARCHIVE_FILE": ("/opt/sptmod/sptmod", None),
    "_PYI_PARENT_PROCESS_LEVEL": ("1", None),
    "_MEIPASS2": ("/tmp/_MEIx7Qa", None),
    "PYINSTALLER_RESET_ENVIRONMENT": ("0", None),
    "MY_PYINSTALLER_NOTE": ("mine", "mine"),
    "PYTHONHOME": ("/opt/player/python", "/opt/player/python"),
    "XDG_DATA_DIRS": ("/opt/player/share:/usr/share", "/opt/player/share:/usr/share"),
}

_NO_LIBRARY_PATH: dict[str, Change] = {
    "LD_LIBRARY_PATH": ("/tmp/_MEIx7Qa", None),
    "LD_LIBRARY_PATH_ORIG": (None, None),
}

# PyInstaller starts after the AppImage launcher, so the library path it saved
# as the original one already names folders of the image.
_APPIMAGE: dict[str, Change] = {
    "LD_LIBRARY_PATH": ("/tmp/_MEIx7Qa:{app}/usr/lib/:/opt/player/lib", "/opt/player/lib"),
    "LD_LIBRARY_PATH_ORIG": ("{app}/usr/lib/:/opt/player/lib", None),
    "PATH": ("{app}/usr/bin/:{app}/usr/sbin/:{path}", "{path}"),
    "PYTHONPATH": ("{app}/usr/share/pyshared/:/opt/z:/opt/a", "/opt/z:/opt/a"),
    "XDG_DATA_DIRS": ("/opt/z:{app}/usr/share/:/usr/share", "/opt/z:/usr/share"),
    "PERLLIB": ("{app}/usr/share/perl5/:{app}/usr/lib/perl5/:/opt/perl", "/opt/perl"),
    "GSETTINGS_SCHEMA_DIR": ("{app}/usr/share/glib-2.0/schemas/:/opt/schemas", "/opt/schemas"),
    "QT_PLUGIN_PATH": ("{app}/usr/lib/qt5/plugins/:/opt/qt", "/opt/qt"),
    "GST_PLUGIN_SYSTEM_PATH": ("{app}/usr/lib/gstreamer:/opt/gst", "/opt/gst"),
    "GST_PLUGIN_SYSTEM_PATH_1_0": ("{app}/usr/lib/gstreamer-1.0:/opt/gst1", "/opt/gst1"),
    "PYTHONHOME": ("{app}/usr/", None),
    "GIO_MODULE_DIR": ("{app}//usr/lib/gio/modules", None),
    "GTK_PATH": ("{app}//usr/lib/gtk-3.0", None),
}

# The launcher joins its folders and the player's value with a colon, so a
# variable the player never had ends in one.
_APPIMAGE_ALONE: dict[str, Change] = {
    "LD_LIBRARY_PATH": ("/tmp/_MEIx7Qa:{app}/usr/lib/:", None),
    "LD_LIBRARY_PATH_ORIG": ("{app}/usr/lib/:{app}/usr/lib64/:", None),
    "PYTHONPATH": ("{app}/usr/share/pyshared/:", None),
    "XDG_DATA_DIRS": ("{app}/usr/local/share/:{app}/usr/share/", None),
}

_NOT_OF_THE_APPIMAGE: dict[str, Change] = {
    "GTK_PATH": ("{app}-other/gtk", "{app}-other/gtk"),
    "QT_PLUGIN_PATH": ("{app}-other/qt:/opt/qt", "{app}-other/qt:/opt/qt"),
    "PYTHONHOME": ("/opt/player/python", "/opt/player/python"),
    "XDG_DATA_DIRS": ("/opt/z::/opt/a:", "/opt/z::/opt/a:"),
    "PLAYER_NOTE": ("a:b", "a:b"),
}

# The player uses APPDIR for a folder of programs; sptmod is installed elsewhere.
_APPDIR_OF_THE_PLAYER: dict[str, Change] = {
    "APPDIR": ("{app}", "{app}"),
    "PATH": ("{app}/bin:{path}", "{app}/bin:{path}"),
    "JAVA_HOME": ("{app}/java", "{app}/java"),
    "LD_LIBRARY_PATH": ("/tmp/_MEIx7Qa:{app}/lib", "{app}/lib"),
    "LD_LIBRARY_PATH_ORIG": ("{app}/lib", None),
    "_PYI_ARCHIVE_FILE": ("/opt/sptmod/sptmod", None),
}


@each_program
@pytest.mark.parametrize(
    ("changes", "app_dir"),
    [
        pytest.param(_PYINSTALLER, "mounted", id="pyinstaller"),
        pytest.param(_NO_LIBRARY_PATH, "mounted", id="player-has-no-library-path"),
        pytest.param(_APPIMAGE, "mounted", id="appimage"),
        pytest.param(_APPIMAGE, "link", id="appimage-behind-a-symlink"),
        pytest.param(_APPIMAGE_ALONE, "mounted", id="appimage-and-nothing-of-the-player"),
        pytest.param(_NOT_OF_THE_APPIMAGE, "mounted", id="variables-outside-the-appimage"),
        pytest.param(_APPDIR_OF_THE_PLAYER, "player", id="appdir-of-the-player"),
    ],
)
def test_the_packaged_app_starts_programs_with_the_environment_of_the_player(
    changes: Mapping[str, Change],
    app_dir: str,
    program: Program,
    recording_game: LaunchableGameDir,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Start each program from a packaged sptmod and compare what it was given.

    The library path is the one saved before PyInstaller changed it, and the
    variables of PyInstaller are gone. Of an AppImage no entry below its mount
    folder is left, while the player's own entries keep their order and a
    variable without any is not set at all. Everything else arrives untouched,
    also a path that only begins with the same characters, and all that lies
    below an ``APPDIR`` sptmod does not run from.
    """
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    _assert_child_gets(changes, program, recording_game, tmp_path, app_dir)


@each_program
@pytest.mark.parametrize(
    "changes",
    [pytest.param(_PYINSTALLER, id="pyinstaller"), pytest.param(_APPIMAGE, id="appimage")],
)
def test_sptmod_from_source_passes_its_environment_on_unchanged(
    changes: Mapping[str, Change], program: Program, recording_game: LaunchableGameDir, tmp_path: Path
) -> None:
    """Start each program from source with the variables of a packaged app set.

    They cannot come from sptmod itself then: the player, or a packaged
    terminal sptmod was started in, set them, so each one arrives as it is.
    """
    unchanged: dict[str, Change] = {name: (given, given) for name, (given, _) in changes.items()}

    _assert_child_gets(unchanged, program, recording_game, tmp_path)

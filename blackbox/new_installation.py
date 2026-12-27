"""Creating a new SPT installation from a live game, and interrupting that.

A :class:`Creation` is one target folder with a home of its own. It starts the
creation, waits for moments that can be seen from outside, and states the
contract of an interrupted one: the folder never passes for an installation
before it is one, and creating again completes it to the content an
undisturbed run leads to.
"""

import contextlib
import json
import os
import signal
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import psutil

from blackbox.archives import ModBuild, bulk, library, zip_archive
from blackbox.driver import CliResult, RpcResult, RunningCall, Sptmod, SptmodBinary
from blackbox.errors import HarnessError
from blackbox.forge import FakeForge, PublishedRelease
from blackbox.game import GameFolder, spt_program_files
from blackbox.isolation import IsolatedEnvironment
from blackbox.layouts import CONFIG_ROOT, Layout
from blackbox.live_game import SPT_50, LiveGame
from blackbox.scenario_processes import ScenarioProcesses
from blackbox.snapshot import Tree, assert_same_tree
from blackbox.stub_git import InterruptingGit

UNFINISHED = "sptmod-unfinished"
_MOMENT_SECONDS = 60.0
_POLL_SECONDS = 0.0005

# What only SPT 4 and what only SPT 5 ships for the client.
_ONLY_SPT_4 = ("BepInEx/plugins/spt/", "BepInEx/patchers/spt-prepatch.dll")


def release_files(layout: Layout) -> dict[str, bytes]:
    """Return what the SPT release of ``layout`` ships, for a folder that has no SPT yet."""
    version, runtime = layout.spt_version, layout.runtime
    core = f"{runtime}/SPT_Data/configs/core.json"
    files = spt_program_files(layout) | {
        f"{runtime}/SPT.Server.dll": library(f"server {version}"),
        f"{runtime}/SPT.Launcher.Linux": b"\x7fELF\x02\x01\x01\x00" + f"launcher {version}".encode(),
        # Big enough that unpacking takes a moment.
        f"{runtime}/SPT_Data/images/maps.bin": bulk(6 * 1024 * 1024, seed=77),
        f"{CONFIG_ROOT}/BepInEx.cfg": b"[Caching]\r\nEnableAssemblyCache = true\r\n",
    }
    if layout != SPT_50:
        return files
    kept = {path: content for path, content in files.items() if not path.startswith(_ONLY_SPT_4)}
    configuration = {**json.loads(files[core]), "compatibleTarkovVersion": f"1.3.5.1.{layout.client_build}"}
    return kept | {
        core: json.dumps(configuration).encode(),
        "version.dll": library(f"loader {version}"),
        "dotnet/.version": b"10.0.1\n",
        "dotnet/coreclr.dll": library("coreclr"),
        "BepInEx/core/BepInEx.Unity.IL2CPP.dll": library("BepInEx 6"),
        "BepInEx/unity-libs/6000.5.7.zip": zip_archive({"UnityEngine.dll": b"unity"}),
        "BepInEx/plugins/sptushonka/SPTushonka.Core.dll": library(f"sptushonka {version}"),
        "BepInEx/patchers/sptushonka-prepatch.dll": library(f"sptushonka-prepatch {version}"),
    }


@dataclass(frozen=True)
class Offer:
    """A published SPT release with its content."""

    layout: Layout
    files: Mapping[str, bytes]
    release: PublishedRelease


def offer(forge: FakeForge, layout: Layout) -> Offer:
    """Publish the complete SPT release of ``layout`` the way SPT does: 5.0 is on two mirrors only."""
    files = release_files(layout)
    on_mirrors = layout == SPT_50
    release = forge.publish_release(
        layout.spt_version,
        layout.client_build,
        zip_archive(files),
        downloadable=not on_mirrors,
        mirrors=("main", "other") if on_mirrors else (),
    )
    return Offer(layout, files, release)


class Creation:
    """One new installation in a folder and an environment of its own.

    Args:
        directory: A new folder for the home and the installation.
        binary: The program under test.
        forge: The fake release source.
        game: The live game to copy.
        offered: The release to install.

    Attributes:
        game: The live game.
        offered: The release.
        git: The git the creation uses.
        target: The folder of the new installation, which does not exist yet.
        player: The binary started outside of any installation.
        installation: The binary bound to the new installation.
    """

    def __init__(
        self, directory: Path, binary: SptmodBinary, forge: FakeForge, game: LiveGame, offered: Offer
    ) -> None:
        """Prepare everything; nothing runs yet."""
        environment = IsolatedEnvironment(directory, forge)
        self._processes = ScenarioProcesses(environment)
        self.git = InterruptingGit(directory / "git", environment)
        self.game = game
        self.offered = offered
        self.target = directory / "SPT"
        self.player = Sptmod(binary, environment, GameFolder(environment.home, offered.layout))
        self.installation = Sptmod(binary, environment, GameFolder(self.target, offered.layout))

    @property
    def request(self) -> dict[str, str]:
        """The parameters of planning and creating."""
        return {
            "source": str(self.game.root),
            "target": str(self.target),
            "spt_version": self.offered.layout.spt_version,
        }

    def start(self) -> RunningCall[RpcResult]:
        """Start the creation as the desktop app does."""
        return self.player.start_rpc("create_new_installation", path=None, **self.request)

    def start_cli(self) -> RunningCall[CliResult]:
        """Start the creation as a player types it."""
        return self.player.start_cli("new", "create", str(self.target), "--game", str(self.game.root), "--yes")

    def run(self) -> RpcResult:
        """Run the creation to its end."""
        return self.start().wait()

    def plan(self) -> RpcResult:
        """Ask what the creation would do."""
        return self.player.rpc("plan_new_installation", path=None, **self.request)

    def cancel(self) -> RpcResult:
        """Ask a running creation to stop, as the desktop app does."""
        return self.player.rpc("cancel_new_installation", path=None, target=str(self.target))

    def expected(self) -> Tree:
        """Return the complete installation: the game with the release over it."""
        programs = [path for path in self.offered.files if path.endswith(".Linux")]
        return Tree({}).with_files(self.game.files()).with_files(self.offered.files, executable=programs)

    def assert_complete(self) -> None:
        """Assert that the target is the whole, managed installation and nothing of the work is left."""
        assert not (self.target / UNFINISHED).exists(), "the folder of the unfinished installation is still there"
        assert (self.target / ".git").is_dir(), "the installation is not set up in sptmod"
        self.installation.check(self.expected(), [])

    def assert_unfinished(self) -> None:
        """Assert that nothing takes the target for an installation: it can be neither read nor set up."""
        assert (self.target / UNFINISHED).is_dir(), "nothing says that the installation is unfinished"
        for function in ("status", "init_game_dir"):
            result = self.installation.rpc(function)
            assert not result.succeeded, f"{function} takes an unfinished installation for a finished one"

    def assert_continues(self) -> None:
        """Assert that creating again completes the installation."""
        result = self.run()
        assert result.succeeded, f"it cannot be continued: {result.describe()}"
        self.assert_complete()

    def assert_recoverable(self) -> None:
        """Assert the contract after an interruption at any moment.

        The server folder is what makes the target look like an installation,
        so with it every other file has to be in its place already.
        """
        if (self.target / ".git").is_dir() and not (self.target / UNFINISHED).exists():
            self.assert_complete()
            return
        if (self.target / self.offered.layout.runtime).exists():
            present = Tree.capture(self.target).entries
            whole = {path: entry for path, entry in present.items() if not path.startswith(f"{UNFINISHED}/")}
            assert_same_tree(self.expected(), Tree(whole))
        elif self.target.exists() and any(self.target.iterdir()):
            self.assert_unfinished()
        self.assert_continues()

    def wait_until(self, call: RunningCall[RpcResult] | RunningCall[CliResult], moment: "Moment") -> None:
        """Wait until ``moment`` can be seen while ``call`` works.

        Raises:
            HarnessError: the call ended or the time ran out before.
        """
        deadline = time.monotonic() + _MOMENT_SECONDS
        while not moment(self.target):
            if call.process.poll() is not None or time.monotonic() > deadline:
                raise HarnessError(f"the moment never came: {call.wait().describe()}")
            time.sleep(_POLL_SECONDS)

    def close(self) -> None:
        """End everything this creation has started."""
        self._processes.kill_all()


type Moment = Callable[[Path], bool]
"""Whether something can be seen in the target folder."""


def appears(name: str, *, at_least: int = 0) -> Moment:
    """Return the moment a file called ``name``, or a draft of it, has more than ``at_least`` bytes somewhere."""

    def moment(target: Path) -> bool:
        for directory, _, names in os.walk(target):
            for found in names:
                with contextlib.suppress(FileNotFoundError):
                    if found.startswith(name) and os.stat(os.path.join(directory, found)).st_size > at_least:
                        return True
        return False

    return moment


def in_place(name: str = "") -> Moment:
    """Return the moment ``name``, by default anything, lies in the target itself."""

    def moment(target: Path) -> bool:
        with contextlib.suppress(FileNotFoundError):
            found = {entry.name for entry in os.scandir(target)} - {UNFINISHED}
            return name in found if name else bool(found)
        return False

    return moment


@contextmanager
def frozen(call: RunningCall[RpcResult] | RunningCall[CliResult]) -> Generator[None]:
    """Let ``call`` stand still during the block, so that others certainly act in between."""
    call.process.send_signal(signal.SIGSTOP)
    process = psutil.Process(call.process.pid)
    deadline = time.monotonic() + _MOMENT_SECONDS
    while process.status() != psutil.STATUS_STOPPED:
        if time.monotonic() > deadline or not process.is_running():
            raise HarnessError("the creation cannot be paused")
        time.sleep(_POLL_SECONDS)
    try:
        yield
    finally:
        call.process.send_signal(signal.SIGCONT)


def install_mod(sptmod: Sptmod, mod: ModBuild, directory: Path) -> None:
    """Install ``mod`` from a local archive and assert that it was installed completely."""
    before = sptmod.game.tree()
    archive = mod.write_archive(directory)
    result = sptmod.rpc("install_from_archive", archive=str(archive))
    assert result.succeeded, result.describe()
    layout = sptmod.game.layout
    after = before.with_files(mod.installed(layout), executable=mod.programs(layout))
    sptmod.check(after, [(mod.name, mod.version, "installed")])

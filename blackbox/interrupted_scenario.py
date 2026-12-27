"""One played game, the operations that change it, and the state they may leave.

Every scenario about an interrupted operation starts from the same game, so it
is built once per run and copied for each scenario. After the interruption
:meth:`PlayedGame.assert_recovered` states the contract all of them share.
"""

import json
import os
import shutil
import stat
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from itertools import count
from pathlib import Path

from blackbox.archives import ModBuild, client_mod, combined_mod, library, server_mod
from blackbox.driver import ModLine, RpcResult, RunningCall, Sptmod, SptmodBinary
from blackbox.errors import HarnessError
from blackbox.forge import FakeForge, PublishedRelease
from blackbox.forge_catalog import PublishedVersion
from blackbox.game import (
    DEFAULT_PROFILE_ID,
    GameFolder,
    build_game,
    profile_document,
    release_archive,
    spt_program_files,
)
from blackbox.isolation import IsolatedEnvironment
from blackbox.json_values import Json, as_object
from blackbox.layouts import ARCHIVE_PREPATCHER_ROOT, CONFIG_ROOT, SPT_41, Layout
from blackbox.scenario_processes import ScenarioProcesses
from blackbox.snapshot import Tree, describe_differences
from blackbox.spt_releases import other_version
from blackbox.stub_git import InterruptingGit

# The folders are the same in every layout these scenarios run on.
PROFILE = f"{SPT_41.profiles}/{DEFAULT_PROFILE_ID}.json"
_GUN = "68a1f0c2d4e5b6a7c8d9bbbb"

KEEPER = server_mod("Keeper")
REALISM = combined_mod(
    "Realism", server_files={"old/rules.json": b"{}"}, client_files={"old.bundle": b"old"}
).with_prepatcher("com.acme.realism")
REALISM_2 = REALISM.evolve(
    "2.0.0",
    write={
        REALISM.server("Realism.Server.dll"): library("Realism server 2.0.0"),
        REALISM.client("Realism.dll"): library("Realism client 2.0.0"),
        REALISM.server("new/rules.json"): b'{"new": true}',
        REALISM.client("new.bundle"): b"new",
        f"{ARCHIVE_PREPATCHER_ROOT}/com.acme.realism/enums.json": b"[2]",
    },
    drop=[REALISM.server("old/rules.json"), REALISM.client("old.bundle")],
)
PARKED = combined_mod("Parked").with_prepatcher("com.acme.parked")
GUNSMITH = server_mod("Gunsmith", files={"db/items/gun.json": json.dumps({_GUN: {"_id": _GUN}}).encode()})
WANTED = combined_mod("Wanted").with_prepatcher("com.acme.wanted")
BYSTANDER = client_mod("Bystander")
FORK = combined_mod("Fork", client_files={"old.bundle": b"old"})
FORK_2 = FORK.evolve(
    "2.0.0",
    write={FORK.client("Fork.dll"): library("Fork client 2.0.0"), FORK.client("new.bundle"): b"new"},
    drop=[FORK.client("old.bundle")],
)


@dataclass(frozen=True)
class Published:
    """What the Forge and the SPT release source offer in these scenarios."""

    realism_2: PublishedVersion
    wanted: PublishedVersion
    release: PublishedRelease


def next_release(layout: Layout) -> Layout:
    """Return ``layout`` with the release after its own installed."""
    return replace(layout, spt_version=other_version(layout, 1))


def publish(forge: FakeForge, layout: Layout) -> Published:
    """Publish everything, in an order that gives every mod the same ID in each scenario."""
    for mod in (KEEPER, PARKED, GUNSMITH):
        forge.publish_version(forge.publish_mod(mod.name), mod.version, mod.archive())
    realism = forge.publish_mod("Realism")
    forge.publish_version(realism, "1.0.0", REALISM.archive())
    wanted = forge.publish_mod("Wanted")
    newer = next_release(layout)
    return Published(
        realism_2=forge.publish_version(realism, "2.0.0", REALISM_2.archive()),
        wanted=forge.publish_version(wanted, "1.0.0", WANTED.archive()),
        release=forge.publish_release(newer.spt_version, newer.client_build, release_archive(newer)),
    )


def build_played_game(root: Path, binary: SptmodBinary, layout: Layout = SPT_41) -> Path:
    """Install the mods below ``root``, play with them, and return the game folder.

    The player has edited a config of a mod, a BepInEx config and the profile,
    which uses content of one mod. All of that is already recorded, so the
    first thing an operation records is its own work. One mod comes from a
    project folder of the player, next to the game, which has been built again
    since.
    """
    build = root / "project" / "build"
    build.mkdir(parents=True)
    local_source: dict[str, Json] = {"folder": str(build.parent), "store_path": str(root / "local-sources.json")}
    with FakeForge() as forge:
        publish(forge, layout)
        game = build_game(root / "game", layout)
        sptmod = Sptmod(binary, IsolatedEnvironment(root, forge), game)
        sptmod.arrange_rpc("init_game_dir")
        sptmod.arrange_rpc("sync_catalog")
        for mod in (KEEPER, REALISM, PARKED, GUNSMITH):
            sptmod.arrange_rpc("install_mod", mod_id_or_name=mod.name, version=mod.version)
        FORK.write_archive(build)
        sptmod.arrange_rpc("add_local_source", **local_source)
        sptmod.arrange_rpc("install_local_source", mod="Fork", **local_source)
        FORK.write_archive(build).unlink()
        FORK_2.write_archive(build)
        sptmod.arrange_rpc("disable_mod", name="Parked")
        game.write({game.layout.installed_path(KEEPER.server("config/config.json")): b'{"enabled": false}\r\n'})
        game.write({f"{CONFIG_ROOT}/com.keeper.cfg": b"[General]\r\nRange = 42\r\n"})
        game.write_profile(profile_document("Nikita", extra_items=[_GUN]))
        sptmod.arrange_rpc("snapshot")
    return game.root


@dataclass(frozen=True)
class State:
    """Everything an operation may change: files, mod list and SPT version; ``layout`` is the game's."""

    files: Tree
    mods: frozenset[ModLine]
    spt_version: str
    layout: Layout = SPT_41

    def with_mod(self, name: str, version: str, state: str) -> "State":
        """Return this state with the line of one mod added or replaced."""
        others = {line for line in self.mods if line.name != name}
        return replace(self, mods=frozenset({*others, ModLine(name, version, state)}))

    def with_files(self, files: Tree) -> "State":
        """Return this state with other files."""
        return replace(self, files=files)

    def differences(self, actual: "State") -> list[str]:
        """Describe how ``actual`` differs from this expected state."""
        found = _comparable(self.files).differences(_comparable(actual.files))
        found += [f"missing mod: {line}" for line in sorted(self.mods - actual.mods)]
        found += [f"unexpected mod: {line}" for line in sorted(actual.mods - self.mods)]
        if self.spt_version != actual.spt_version:
            found.append(f"SPT version {actual.spt_version} instead of {self.spt_version}")
        return found


@dataclass(frozen=True)
class Operation:
    """One operation and the complete state it leads to.

    Attributes:
        function: The RPC function.
        new_state: Derives the state after it from the one before.
        request: The parameters besides the game folder.
        edits: Files the player changes right before the operation.
    """

    function: str
    new_state: Callable[[State], State]
    request: Mapping[str, Json] = field(default_factory=dict[str, Json])
    edits: Mapping[str, bytes] = field(default_factory=dict[str, bytes])


def _files(mod: ModBuild, state: State) -> dict[str, bytes]:
    return mod.installed(state.layout)


def _cleaned(old: State) -> State:
    """Return ``old`` with the content of the mod Gunsmith gone from the profile."""
    document = json.dumps(profile_document("Nikita")).encode()
    return old.with_files(old.files.with_files({PROFILE: document}))


def _changed_spt(old: State) -> State:
    newer = next_release(old.layout)
    files = old.files.with_files(spt_program_files(newer), executable=[f"{newer.runtime}/SPT.Server.Linux"])
    return replace(old, files=files, spt_version=newer.spt_version)


INSTALL = Operation(
    "install_mod",
    lambda old: old.with_files(old.files.with_files(_files(WANTED, old))).with_mod("Wanted", "1.0.0", "installed"),
    {"mod_id_or_name": "Wanted"},
)
UPDATE = Operation(
    "update_mod",
    lambda old: old.with_files(old.files.without(_files(REALISM, old)).with_files(_files(REALISM_2, old))).with_mod(
        "Realism", "2.0.0", "updated"
    ),
    {"name": "Realism"},
)
REMOVE = Operation(
    "remove_mod",
    lambda old: old.with_files(old.files.without(_files(REALISM, old))).with_mod("Realism", "1.0.0", "removed"),
    {"name": "Realism"},
)
DISABLE = Operation(
    "disable_mod",
    lambda old: old.with_files(old.files.without(_files(REALISM, old))).with_mod("Realism", "1.0.0", "disabled"),
    {"name": "Realism"},
)
ENABLE = Operation(
    "enable_mod",
    lambda old: old.with_files(old.files.with_files(_files(PARKED, old))).with_mod("Parked", "1.0.0", "enabled"),
    {"name": "Parked"},
)
CHANGE_SPT = Operation("apply_spt_release", _changed_spt, {"version": next_release(SPT_41).spt_version})
CHANGE_SPT_AFTER_PLAYING = replace(
    CHANGE_SPT, edits={f"{CONFIG_ROOT}/com.keeper.cfg": b"[General]\r\nRange = 7\r\n"}
)
CLEAN_PROFILE = Operation("clean_profile", _cleaned, {"mod_name": "Gunsmith"})
REMOVE_AND_CLEAN = Operation(
    "remove_mod",
    lambda old: _cleaned(old)
    .with_files(_cleaned(old).files.without(_files(GUNSMITH, old)))
    .with_mod("Gunsmith", "1.0.0", "removed"),
    {"name": "Gunsmith", "clean_profiles": True},
)


@contextmanager
def write_protected(path: Path) -> Generator[None]:
    """Refuse changes to ``path`` during the block: to a file, or to the entries of a folder.

    Raises:
        HarnessError: this user may write everything, as root does.
    """
    mode = stat.S_IMODE(path.stat().st_mode)
    path.chmod(mode & ~0o222)
    try:
        if os.access(path, os.W_OK):
            raise HarnessError("nothing can be write-protected for this user; do not run as root")
        yield
    finally:
        path.chmod(mode)


class PlayedGame:
    """A copy of the played game in an environment of its own.

    Attributes:
        processes: Everything started in that environment.
        sptmod: The binary bound to the copy.
        git: The git its operations use.
        forge: The fake Forge of this scenario.
        published: What it offers.
        old: The state before the operation.
    """

    def __init__(
        self,
        directory: Path,
        binary: SptmodBinary,
        forge: FakeForge,
        published: Published,
        layout: Layout,
    ) -> None:
        """Bind the game and the home already lying below ``directory``."""
        environment = IsolatedEnvironment(directory, forge)
        self.processes = ScenarioProcesses(environment)
        self.git = InterruptingGit(directory / "git", environment)
        self.sptmod = Sptmod(binary, environment, GameFolder(directory / "game", layout))
        self.forge = forge
        self.published = published
        self.old = State(Tree({}), frozenset(), "", layout)
        self._directory = directory

    @property
    def game(self) -> GameFolder:
        """The game folder."""
        return self.sptmod.game

    def state(self) -> State:
        """Read the current state."""
        status = as_object(self.sptmod.rpc("status").data)
        return State(
            self.game.tree(), frozenset(self.sptmod.mods()), str(status["spt_version"]), self.game.layout
        )

    def download_path(self, operation: Operation) -> str:
        """Return the server path of the file ``operation`` downloads."""
        return {
            INSTALL.function: self.published.wanted.file_path,
            UPDATE.function: self.published.realism_2.file_path,
            CHANGE_SPT.function: self.published.release.file_path,
        }[operation.function]

    def start(self, operation: Operation) -> RunningCall[RpcResult]:
        """Start ``operation``."""
        return self.sptmod.start_rpc(operation.function, **operation.request)

    def run(self, operation: Operation) -> RpcResult:
        """Run ``operation`` to its end."""
        return self.start(operation).wait()

    def assert_recovered(self, operation: Operation) -> str:
        """Assert the contract for an ``operation`` that was killed or failed.

        An unrelated mod can be installed. After that files, mod list and SPT
        version are completely as before the operation or completely as after
        it, with every edit of the player, and nothing is left pending. From
        the old state the same operation then succeeds and leads to the new
        one.

        Returns:
            ``"old"`` or ``"new"``, the state found before repeating.
        """
        archive = BYSTANDER.write_archive(self._directory)
        following = self.sptmod.rpc("install_from_archive", archive=str(archive), version_override="1.0.0")
        assert following.succeeded, f"the next operation is blocked: {following.describe()}"
        old = self._with_bystander(self.old)
        new = self._with_bystander(operation.new_state(self.old))
        found = self.state()
        from_old, from_new = old.differences(found), new.differences(found)
        assert not from_old or not from_new, (
            f"neither the old nor the new state\ncompared with the old one:\n{describe_differences(from_old)}\n"
            f"compared with the new one:\n{describe_differences(from_new)}"
        )
        pending = self.sptmod.pending()
        assert not pending, f"something is left pending: {pending}"
        if not from_new:
            return "new"
        repeated = self.run(operation)
        assert repeated.succeeded, f"the operation cannot be repeated: {repeated.describe()}"
        remaining = new.differences(self.state())
        assert not remaining, f"repeated, it leads elsewhere:\n{describe_differences(remaining)}"
        return "old"

    def close(self) -> None:
        """End what still runs in this copy and delete it; it holds hundreds of files."""
        self.processes.kill_all()
        shutil.rmtree(self._directory, ignore_errors=True)

    def _with_bystander(self, state: State) -> State:
        files = state.files.with_files(_files(BYSTANDER, state))
        return state.with_files(files).with_mod("Bystander", "1.0.0", "installed")


class PlayedGames:
    """Hands out copies of the played game, one for every interruption.

    Args:
        template: The game folder to copy.
        directory: An empty folder for the copies.
        binary: The program under test.
        forge: The fake Forge all copies use.
        layout: The layout the template was built with.
    """

    def __init__(
        self,
        template: Path,
        directory: Path,
        binary: SptmodBinary,
        forge: FakeForge,
        layout: Layout = SPT_41,
    ) -> None:
        """Publish the mods, and read the state all copies start from."""
        self._template = template
        self._directory = directory
        self._binary = binary
        self._forge = forge
        self._layout = layout
        self._published = publish(forge, layout)
        self._numbers = count()
        self._copies: list[PlayedGame] = []
        self._original = self._bind(directory / "original")
        self._original.sptmod.arrange_rpc("sync_catalog")
        self._old = self._original.state()

    @property
    def rebuild(self) -> Operation:
        """Install the newer build of the project folder :func:`build_played_game` has registered."""
        root = self._template.parent
        return Operation(
            "install_local_source",
            lambda old: old.with_files(old.files.without(_files(FORK, old)).with_files(_files(FORK_2, old))).with_mod(
                "Fork", "2.0.0", "installed"
            ),
            {"mod": "Fork", "folder": str(root / "project"), "store_path": str(root / "local-sources.json")},
        )

    def copy(self) -> PlayedGame:
        """Return a new copy with the catalog already downloaded."""
        directory = self._directory / f"copy-{next(self._numbers)}"
        shutil.copytree(self._original.sptmod.environment.home, directory / "home", symlinks=True)
        game = self._bind(directory)
        game.old = self._old
        return game

    def trial(self, operation: Operation) -> "PlayedTrial":
        """Return ``operation`` on a new copy, with what the player does before it already done."""
        game = self.copy()
        game.game.write(operation.edits)
        game.old = game.old.with_files(game.old.files.with_files(operation.edits))
        return PlayedTrial(game, operation)

    def close(self) -> None:
        """End every process any of the copies has left running, and delete the copies."""
        for game in self._copies:
            game.close()

    def _bind(self, directory: Path) -> PlayedGame:
        shutil.copytree(self._template, directory / "game", symlinks=True)
        game = PlayedGame(directory, self._binary, self._forge, self._published, self._layout)
        self._copies.append(game)
        return game


@dataclass(frozen=True)
class PlayedTrial:
    """One operation on a copy of the played game, as a sweep interrupts it."""

    game: PlayedGame
    operation: Operation

    @property
    def git(self) -> InterruptingGit:
        """The git the operation uses."""
        return self.game.git

    def start(self) -> RunningCall[RpcResult]:
        """Start the operation."""
        return self.game.start(self.operation)

    def require_complete(self, result: RpcResult) -> None:
        """Make sure the undisturbed operation led to the new state.

        Raises:
            HarnessError: it did not.
        """
        differences = self.operation.new_state(self.game.old).differences(self.game.state())
        if not result.succeeded or differences:
            raise HarnessError(f"undisturbed, the operation fails: {differences}\n{result.describe()}")

    def assert_recovered(self, result: RpcResult | None) -> None:
        """Assert the contract of :meth:`PlayedGame.assert_recovered`, and that a reported success was one."""
        reached = self.game.assert_recovered(self.operation)
        assert reached == "new" or result is None or not result.succeeded, "success was reported, nothing has changed"

    def close(self) -> None:
        """Delete the copy."""
        self.game.close()


def _comparable(tree: Tree) -> Tree:
    """Return ``tree`` with the profile as canonical JSON and without profile backups.

    A cleaned profile is written anew, so only its content is defined, and it
    is backed up under a name made of the current time.
    """
    document = json.loads(tree.entries[PROFILE].content) if PROFILE in tree.entries else None
    kept = {path: entry for path, entry in tree.entries.items() if not path.startswith(f"{SPT_41.profiles}/backups/")}
    return Tree(kept).with_files({PROFILE: json.dumps(document, indent=1, sort_keys=True).encode()})

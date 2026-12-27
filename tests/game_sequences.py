"""Builders and whole-state comparison for the tests that run operation sequences.

A plain import module, not a pytest plugin. ``capture`` reads everything a
player can notice about a game folder in one go -- every managed file with its
bytes and whether it may be run, the mod list, the recorded history and whether
the record and the folder agree -- so a sequence test compares complete states
instead of a few hand-picked files. ``ForgeShelf`` plays the Forge for as many
releases of a mod as a sequence needs, and the ``legacy_*`` functions record
what older versions of sptmod did, with git itself instead of sptmod.
"""

import contextlib
import itertools
import json
import os
import re
import subprocess
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import respx
from typer.testing import CliRunner

from conftest import invoke_rpc
from forge_json import current_version_json, recommended_version_json, success_envelope
from sptmod.cli import app
from sptmod.core import services
from sptmod.core.forge.client import ForgeClient

SPT_VERSION = "4.1.0"
MODS = "SPT/user/mods"
PLUGINS = "BepInEx/plugins"
PROFILE = "SPT/user/profiles/abc.json"

type Files = Mapping[str, str | bytes]
type Surface = Callable[[Path, str, str], None]

# The identity and the dates older versions of sptmod recorded do not matter to
# any test, but raw git refuses to record anything without an identity.
_GIT_IDENTITY = ("-c", "user.name=sptmod", "-c", "user.email=sptmod@localhost")


def git(root: Path, *args: str, stdin: str | None = None) -> str:
    """Run raw git in ``root`` without any inherited setting and return its output.

    The calls bring their own environment, so a test that breaks the user's git
    settings on purpose breaks them for sptmod only, not for what the test
    itself reads or writes.
    """
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    environment |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0"}
    command = ["git", f"--git-dir={root / '.git'}", f"--work-tree={root}", *_GIT_IDENTITY, *args]
    result = subprocess.run(
        command, cwd=root, env=environment, input=stdin, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout


@dataclass(frozen=True)
class GameState:
    """Everything a player can notice about a game folder.

    ``files`` maps every managed file to its bytes and whether it may be run,
    ``mods`` names each known mod with version and state, ``history`` holds the
    recorded steps, oldest first, ``unrecorded`` the managed files whose content
    the record does not have, and ``empty_folders`` the mod folders without any
    file, which the SPT server takes for broken mods.
    """

    files: dict[str, tuple[bytes, bool]]
    mods: dict[str, tuple[str, str]]
    history: list[str]
    unrecorded: list[str]
    empty_folders: list[str]

    def differences(self, expected: "GameState") -> list[str]:
        """Name every aspect in which this state is not ``expected``."""
        found = [
            f"{path} is {_described(self.files.get(path))}, expected {_described(expected.files.get(path))}"
            for path in sorted(self.files.keys() | expected.files.keys())
            if self.files.get(path) != expected.files.get(path)
        ]
        if self.mods != expected.mods:
            found.append(f"mods are {self.mods}, expected {expected.mods}")
        if self.history != expected.history:
            found.append(f"history is {self.history}, expected {expected.history}")
        if self.unrecorded != expected.unrecorded:
            found.append(f"unrecorded changes {self.unrecorded}, expected {expected.unrecorded}")
        if self.empty_folders != expected.empty_folders:
            found.append(f"empty mod folders {self.empty_folders}, expected {expected.empty_folders}")
        return found


def _described(entry: tuple[bytes, bool] | None) -> str:
    """Describe one file of a state briefly."""
    if entry is None:
        return "absent"
    return repr(entry[0][:40]) + (" (runnable)" if entry[1] else "")


def managed_files(root: Path) -> dict[str, tuple[bytes, bool]]:
    """Read every file of the game folder sptmod looks after.

    Left out are its own bookkeeping, the copies of profiles the game keeps,
    and the two folders of the synthetic game nothing ever touches.
    """
    own = (".git/", ".sptmod-lock", ".sptmod-launch.lock")
    ignored = (*own, "SPT/user/profiles/backups/", "SPT_Runtime/user/profiles/backups/")
    found: dict[str, tuple[bytes, bool]] = {}
    for folder, names, files in os.walk(root):
        if ".git" in names and Path(folder) == root:
            names.remove(".git")
        for name in files:
            path = Path(folder, name)
            relative = path.relative_to(root).as_posix()
            if not relative.startswith(ignored):
                found[relative] = (path.read_bytes(), os.access(path, os.X_OK))
    return found


def mod_states(root: Path) -> dict[str, tuple[str, str]]:
    """Return version and state of every mod the game folder knows, by name."""
    return {mod.name: (mod.version, str(mod.state)) for mod in services.list_mods(root, include_all=True)}


def capture(root: Path) -> GameState:
    """Read the complete state of the game folder at ``root``."""
    return GameState(
        files=managed_files(root),
        mods=mod_states(root),
        history=[commit.subject for commit in reversed(services.history(root))],
        unrecorded=git(root, "status", "--porcelain", "--untracked-files=no").splitlines(),
        empty_folders=sorted(
            folder.relative_to(root).as_posix()
            for mod_path in (MODS, "SPT_Runtime/user/mods", PLUGINS)
            for folder in (root / mod_path).rglob("*")
            if folder.is_dir() and not any(folder.iterdir())
        ),
    )


def through_services(root: Path, operation: str, name: str) -> None:
    """Run ``disable``, ``enable`` or ``remove`` for ``name`` as a service call."""
    functions: dict[str, Callable[[Path, str], object]] = {
        "disable": services.disable_mod,
        "enable": services.enable_mod,
        "remove": services.remove_mod,
    }
    functions[operation](root, name)


def through_rpc(root: Path, operation: str, name: str) -> None:
    """Run ``disable``, ``enable`` or ``remove`` for ``name`` the way the desktop app does."""
    exit_code, lines = invoke_rpc(f"{operation}_mod", {"path": str(root), "name": name})
    assert exit_code == 0, lines


def through_cli(root: Path, operation: str, name: str) -> None:
    """Run ``disable``, ``enable`` or ``remove`` for ``name`` as a command in the game folder."""
    confirmed = ["--yes"] if operation == "remove" else []
    with contextlib.chdir(root):
        result = CliRunner().invoke(app, [operation, name, *confirmed])
    assert result.exit_code == 0, result.output


def files_below(root: Path, *parts: str) -> set[str]:
    """Return the managed files whose path contains one of ``parts``."""
    return {path for path in managed_files(root) if any(part in path for part in parts)}


def write_files(root: Path, files: Files) -> None:
    """Write ``files`` below ``root`` the way a game or a player would."""
    for relative, content in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode() if isinstance(content, str) else content)


def package_json(name: str, version: str) -> str:
    """Return the ``package.json`` of a server mod."""
    return json.dumps({"name": name, "version": version, "author": "Acme"})


def mod_archive(folder: Path, name: str, version: str, files: Files) -> Path:
    """Write the release archive of a server mod into ``folder``.

    ``files`` are paths below the game directory; the ``package.json`` naming
    the mod and its version is added.
    """
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / f"{name}-{version}.zip"
    members: Files = {f"{MODS}/{name}/package.json": package_json(name, version), **files}
    with zipfile.ZipFile(archive, "w") as target:
        for member, content in members.items():
            target.writestr(member, content)
    return archive


@dataclass
class ForgeShelf:
    """The Forge as a sequence of updates sees it.

    ``install`` puts the first release of a mod into a game folder under a
    Forge ID; every later ``publish`` makes a newer release the one the Forge
    recommends, whatever version asks for it.
    """

    router: respx.MockRouter
    client: ForgeClient
    db_path: Path
    archives: Path
    _ids: dict[str, int] = field(default_factory=dict[str, int])
    _newest: dict[int, tuple[str, int, str, int]] = field(default_factory=dict[int, tuple[str, int, str, int]])
    _version_ids: "itertools.count[int]" = field(default_factory=lambda: itertools.count(1000))

    def __post_init__(self) -> None:
        """Answer every update query from what has been published so far."""
        self.router.get("/mods/updates").mock(side_effect=self._updates)

    def register(self, name: str) -> int:
        """Return the Forge ID of the mod ``name``, giving it one when it has none."""
        return self._ids.setdefault(name, len(self._ids) + 1)

    def install(self, root: Path, name: str, version: str, files: Files, *, force: bool = False) -> None:
        """Install the release ``version`` of ``name`` as one that came from the Forge."""
        mod_id = self.register(name)
        archive = mod_archive(self.archives, name, version, files)
        services.install_from_archive(
            root, archive, force=force, forge_id=str(mod_id), forge_version_id=str(next(self._version_ids))
        )

    def publish(self, name: str, version: str, files: Files) -> respx.Route:
        """Publish a release and return the route its archive is downloaded from."""
        archive = mod_archive(self.archives, name, version, files).read_bytes()
        link = f"https://dl.example/{name}-{version}.zip"
        self._newest[self._ids[name]] = (version, next(self._version_ids), link, len(archive))
        return self.router.get(link).mock(
            return_value=httpx.Response(200, content=archive, headers={"Content-Length": str(len(archive))})
        )

    def update(self, root: Path, name: str, *, force: bool = False) -> services.UpdateResult:
        """Update ``name`` in ``root`` to the newest published release."""
        return services.update_mod(root, name, force=force, db_path=self.db_path, client=self.client)

    def upgrade(self, root: Path, name: str, version: str, files: Files) -> services.UpdateResult:
        """Publish a release and update the installed mod to it, without force."""
        self.publish(name, version, files)
        result = self.update(root, name)
        assert result.version == version
        return result

    def _updates(self, request: httpx.Request) -> httpx.Response:
        """Recommend the newest release to every mod of the query that is older.

        A mod nothing was published for is in none of the lists.
        """
        updates: list[object] = []
        for pair in request.url.params["mods"].split(","):
            mod_id, _, installed = pair.partition(":")
            newest = self._newest.get(int(mod_id))
            if newest is None or newest[0] == installed:
                continue
            version, version_id, link, size = newest
            updates.append(
                {
                    "current_version": current_version_json(
                        version_id=1, mod_id=int(mod_id), name="as the Forge calls it", version=installed
                    ),
                    "recommended_version": recommended_version_json(
                        version_id=version_id,
                        version=version,
                        link=link,
                        content_length=size,
                        spt_version=SPT_VERSION,
                    ),
                    "update_reason": "newer version available",
                }
            )
        data = {
            "spt_version": SPT_VERSION,
            "updates": updates,
            "blocked_updates": [],
            "up_to_date": [],
            "incompatible_with_spt": [],
        }
        return httpx.Response(200, json=success_envelope(data))


def legacy_take_out(root: Path, name: str, state: str) -> None:
    """Disable or remove ``name`` the way versions before the fix recorded it.

    They took back only the youngest step of the mod, so after an update the
    files of the version before returned, and marked the result with ``state``.
    """
    _legacy_step(root, name, state, "revert")


def legacy_enable(root: Path, name: str) -> None:
    """Enable ``name`` the way versions before the fix recorded it.

    They repeated the youngest step that described the mod in full, message
    included, and added the new state below it.
    """
    _legacy_step(root, name, "enabled", "cherry-pick")


def _legacy_step(root: Path, name: str, state: str, command: str) -> None:
    """Repeat or take back one step of ``name`` and mark it with ``state``.

    Repeating goes by the youngest step that carries the mod's type, taking
    back by the youngest step of the mod at all.
    """
    records = git(root, "log", "--format=%H%x00%(trailers:only,unfold)%x1e").split("\x1e")
    wanted = re.compile(rf"^Mod: {re.escape(name)}$", re.MULTILINE)
    entries = [record.strip().split("\0") for record in records if "\0" in record]
    steps = [(commit, trailers) for commit, trailers in entries if wanted.search(trailers)]
    described = [commit for commit, trailers in steps if command == "revert" or "Mod-Type:" in trailers]
    git(root, command, "--no-edit", described[0])
    message = git(root, "log", "-1", "--format=%B")
    marked = git(
        root,
        "interpret-trailers",
        "--if-exists",
        "add",
        "--trailer",
        f"Mod: {name}",
        "--trailer",
        f"Mod-State: {state}",
        stdin=message,
    )
    git(root, "commit", "--amend", "--cleanup=whitespace", "--file=-", stdin=marked)

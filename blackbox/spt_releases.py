"""SPT releases that differ from each other, and changing between them.

Every release ships the program files of :func:`blackbox.game.spt_program_files`
with its version inside, some files no other release has, and player content
an installation must never take over. The release a synthetic game is built
with is the plain one; :data:`DROPPED` names what only that one ships.
"""

from dataclasses import replace

from blackbox.archives import library, zip_archive
from blackbox.forge import FakeForge, PublishedRelease
from blackbox.game import DEFAULT_PROFILE_ID, spt_program_files
from blackbox.layouts import CONFIG_ROOT, PLUGINS_ROOT, Layout
from blackbox.operations import Operations, Outcome, Refusal, either
from blackbox.snapshot import Tree

NOTHING_TO_UNDO = Refusal(10, "GIT_ERROR")
RELEASE_UNAVAILABLE = Refusal(18, "SPT_RELEASE_UNAVAILABLE")

# The last one is alone in its folder, which has to go with it.
DROPPED = ("sptLogger.json", "SPT_Data/configs/http.json", "SPT_Data/images/launcher/bg.png")


def other_version(layout: Layout, patches: int) -> str:
    """Return the version ``patches`` above (or below) the one ``layout`` is built with."""
    line, _, patch = layout.spt_version.rpartition(".")
    return f"{line}.{int(patch) + patches}"


def programs(layout: Layout, version: str) -> dict[str, bytes]:
    """Return the program files of SPT ``version``, keyed by game-relative path."""
    files = spt_program_files(replace(layout, spt_version=version))
    if version == layout.spt_version:
        return files
    runtime = layout.runtime
    for dropped in DROPPED:
        del files[f"{runtime}/{dropped}"]
    return files | {
        f"{runtime}/Module-{version}.dll": library(f"module {version}"),
        f"{runtime}/SPT_Data/database/only-{version}/deep/new.json": b'{"new": true}',
        f"BepInEx/core/Core-{version}.dll": library(f"core {version}"),
        f"{layout.own_plugins}/only-{version}.dll": library(f"spt plugin {version}"),
        **({f"dotnet/only-{version}.dll": library(f"runtime {version}")} if layout.is_il2cpp else {}),
        f"LICENSE-{version}.txt": b"MIT\n",
    }


def player_content(layout: Layout) -> dict[str, bytes]:
    """Return files a release ships although they belong to the player, the game or a mod."""
    user = f"{layout.runtime}/user"
    paths = [
        f"{CONFIG_ROOT}/BepInEx.cfg",
        f"{CONFIG_ROOT}/shipped.cfg",
        "BepInEx/LogOutput.log",
        "BepInEx/cache/chainloader_typeloader.dat",
        f"{PLUGINS_ROOT}/Looter/Looter.dll",
        f"{PLUGINS_ROOT}/Shipped/Shipped.dll",
        f"{user}/mods/Shipped/package.json",
        f"{user}/profiles/{DEFAULT_PROFILE_ID}.json",
        f"{user}/profiles/shipped.json",
        f"{user}/cache/bundleHashCache.json",
        f"{user}/logs/shipped.log",
        f"{layout.runtime}/SPT_Data/cache/shipped.bin",
        f"{layout.runtime}/SPT_Data/database/logs/shipped.log",
        "Logs/shipped.log",
        "EscapeFromTarkov.exe",
        "README.md",
    ]
    return {path: f"shipped {path}".encode() for path in paths}


def release_archive(layout: Layout, version: str) -> bytes:
    """Return the archive SPT ``version`` is published as, player content included."""
    return zip_archive({**programs(layout, version), **player_content(layout)})


def publish(forge: FakeForge, layout: Layout, version: str) -> PublishedRelease:
    """Publish SPT ``version`` for the game build ``layout`` is made for."""
    return forge.publish_release(version, layout.client_build, release_archive(layout, version))


def publish_on_mirrors(forge: FakeForge, layout: Layout, version: str) -> PublishedRelease:
    """Publish SPT ``version`` the way 5.0 is: listed without a download, which two mirrors have."""
    archive = release_archive(layout, version)
    return forge.publish_release(
        version, layout.client_build, archive, downloadable=False, mirrors=("main", "other")
    )


def with_version(tree: Tree, layout: Layout, old: str, new: str) -> Tree:
    """Return the game folder ``tree`` after its SPT went from ``old`` to ``new``."""
    server = f"{layout.runtime}/SPT.Server.Linux"
    return tree.without(programs(layout, old)).with_files(programs(layout, new), executable=[server])


def update(operations: Operations, version: str, *, allow_incompatible: bool = False) -> Outcome:
    """Change to the newer SPT ``version``."""
    return _change(operations, "update", version, allow_incompatible)


def downgrade(operations: Operations, version: str) -> Outcome:
    """Change to the older SPT ``version`` by downloading it."""
    return _change(operations, "downgrade", version, False)


def undo(operations: Operations) -> Outcome:
    """Take back the last SPT change."""
    return either(operations, ["spt", "downgrade", "--yes"], "revert_spt_update")


def _change(operations: Operations, command: str, version: str, allow_incompatible: bool) -> Outcome:
    allowed = ["--allow-incompatible-mods"] if allow_incompatible else []
    return either(
        operations,
        ["spt", command, version, "--yes", *allowed],
        "apply_spt_release",
        version=version,
        allow_incompatible_mods=allow_incompatible,
    )

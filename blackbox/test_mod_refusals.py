"""Operations that cannot be done leave everything as it was."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from blackbox.archives import bulk, client_mod, library, server_mod, zip_archive
from blackbox.driver import Sptmod
from blackbox.forge import FakeForge
from blackbox.http_server import Fault
from blackbox.json_values import Json
from blackbox.layouts import PLUGINS_ROOT
from blackbox.operations import Operations, Outcome, Refusal

_ARCHIVE_ERROR = Refusal(9, "ARCHIVE_ERROR")
_CONFLICT = Refusal(6, "CONFLICT")
_NOT_FOUND = Refusal(11, "MOD_NOT_FOUND")
_FORGE_UNAVAILABLE = Refusal(14, "FORGE_UNAVAILABLE")
_INSTALLED = server_mod("Realism", "2.1.0")
# One of the two is a file of SPT, depending on the layout.
_LIKE_SPT = client_mod("spt-core", folder="spt").evolve(
    "1.0.0", write={f"{PLUGINS_ROOT}/sptushonka/SPTushonka.Core.dll": library("not SPT's")}
)
_LARGER_MOD = server_mod("Larger", files={"map.bin": bulk(400_000)}).archive()


@pytest.mark.parametrize(
    ("archive", "refusal"),
    [
        pytest.param(_INSTALLED.archive(), _CONFLICT, id="mod-that-is-installed-already"),
        pytest.param(server_mod("Other", folder="Realism").archive(), _CONFLICT, id="file-of-another-mod"),
        pytest.param(
            _LIKE_SPT.archive(), _CONFLICT, id="file-of-spt-itself"
        ),
        pytest.param(
            server_mod("Needy", dependencies={"Absent": "^1.0.0"}).archive(),
            Refusal(7, "DEPENDENCY"),
            id="missing-dependency",
        ),
        pytest.param(
            server_mod("Needy", dependencies={"Realism": "^3.0.0"}).archive(),
            Refusal(7, "DEPENDENCY"),
            id="dependency-too-old",
        ),
        pytest.param(zip_archive({"readme.txt": b"hello"}), _ARCHIVE_ERROR, id="archive-without-a-mod"),
        pytest.param(
            zip_archive({**server_mod("Evil").files, "../../evil.dll": library("evil")}),
            _ARCHIVE_ERROR,
            id="archive-writing-outside-the-game",
        ),
        pytest.param(server_mod("Cut").archive()[:200], _ARCHIVE_ERROR, id="damaged-archive"),
        pytest.param(b"", _ARCHIVE_ERROR, id="empty-file"),
        pytest.param(
            zip_archive({"SPT/user/mods/Bad/package.json": b"{ nonsense", "SPT/user/mods/Bad/a.dll": library("a")}),
            Refusal(13, "INVALID_METADATA"),
            id="unreadable-package-json",
        ),
    ],
)
def test_a_refused_archive_changes_nothing(
    managed: Operations, tmp_path: Path, archive: bytes, refusal: Refusal
) -> None:
    """Install an archive that clashes, lacks something or is broken.

    It is refused for the right reason, no file and no mod changes, nothing
    is left pending that could block the next operation, and nothing was
    written next to the game folder either.
    """
    sptmod = managed.sptmod
    managed.install_archive(_INSTALLED.write_archive(tmp_path)).arranged()
    before, around = sptmod.game.tree(), sorted(entry.name for entry in tmp_path.iterdir())
    target = tmp_path / "Refused-1.0.0.zip"
    target.write_bytes(archive)

    managed.install_archive(target, version="1.0.0").expect_refusal(refusal)

    sptmod.check(before, [("Realism", "2.1.0", "installed")])
    assert sorted(entry.name for entry in tmp_path.iterdir()) == sorted([*around, target.name])


def _disable_nobody(operations: Operations) -> Outcome:
    return operations.disable("Nobody")


def _enable_nobody(operations: Operations) -> Outcome:
    return operations.enable("Nobody")


def _remove_nobody(operations: Operations) -> Outcome:
    return operations.remove("Nobody")


def _update_nobody(operations: Operations) -> Outcome:
    return operations.update("Nobody")


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(_disable_nobody, id="disable"),
        pytest.param(_enable_nobody, id="enable"),
        pytest.param(_remove_nobody, id="remove"),
        pytest.param(_update_nobody, id="update"),
    ],
)
def test_an_unknown_mod_is_refused(managed: Operations, operation: Callable[[Operations], Outcome]) -> None:
    """Name a mod that was never installed; the operation says so and changes nothing."""
    before = managed.sptmod.game.tree()

    operation(managed).expect_refusal(_NOT_FOUND)

    managed.sptmod.check(before, [])


def test_files_copied_in_by_hand_block_until_they_are_adopted(managed: Operations, tmp_path: Path) -> None:
    """Copy a mod in by hand, then try to install, disable and remove others.

    Each is refused, so the copied files can never end up inside another mod's
    record. Adopting the mod clears the way.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    managed.install_archive(_INSTALLED.write_archive(tmp_path)).arranged()
    copied, follower = server_mod("Copied"), server_mod("Follower")
    sptmod.game.place(copied)
    before = sptmod.game.tree()
    files: list[Json] = [*sorted(copied.installed(layout))]
    pending: Mapping[str, Json] = {"manual_mods": [{"path": f"{layout.mods}/Copied", "files": files}]}
    blocked = Refusal(4, "DIRTY_TREE")

    managed.install_archive(follower.write_archive(tmp_path)).expect_refusal(blocked)
    managed.disable("Realism").expect_refusal(blocked)
    managed.remove("Realism").expect_refusal(blocked)
    sptmod.check(before, [("Realism", "2.1.0", "installed")], pending)

    assert sptmod.rpc("adopt_mod", target=f"{layout.mods}/Copied").succeeded
    managed.disable("Realism").expect_success()
    sptmod.check(
        before.without(_INSTALLED.installed(layout)),
        [("Realism", "2.1.0", "disabled"), ("Copied", "1.0.0", "installed")],
    )


def test_a_forced_install_never_writes_through_a_linked_mod_folder(sptmod: Sptmod, tmp_path: Path) -> None:
    """Force a mod into a folder that is a link to the player's own build of it.

    The install is refused and names the link. The build behind it is in no
    backup, so overwriting it could not be undone.
    """
    own_build = tmp_path / "project" / "Dev.dll"
    own_build.parent.mkdir()
    own_build.write_bytes(library("my own build"))
    folder = f"{PLUGINS_ROOT}/Dev"
    sptmod.game.path(folder).symlink_to(own_build.parent)
    sptmod.arrange_rpc("init_game_dir")
    before = sptmod.game.tree()
    archive = client_mod("Dev").write_archive(tmp_path)

    result = sptmod.rpc("install_from_archive", archive=str(archive), version_override="1.0.0", force=True)

    assert own_build.read_bytes() == library("my own build")
    assert result.error.code == _CONFLICT.rpc_code, result.describe()
    assert f"{folder} is a link" in result.error.message
    assert not before.differences(sptmod.game.tree())
    assert not sptmod.mods()


@dataclass(frozen=True)
class BadDownload:
    """A way a download goes wrong and how it has to be reported."""

    fault: Callable[[], Fault]
    refusal: Refusal


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(BadDownload(lambda: Fault(status=500), _FORGE_UNAVAILABLE), id="server-error"),
        pytest.param(BadDownload(lambda: Fault(status=404), _FORGE_UNAVAILABLE), id="file-is-gone"),
        pytest.param(BadDownload(lambda: Fault(cut_after=150_000), _FORGE_UNAVAILABLE), id="connection-lost"),
        pytest.param(BadDownload(lambda: Fault(short_body=150_000), _ARCHIVE_ERROR), id="shorter-than-announced"),
        pytest.param(BadDownload(lambda: Fault(other_body=_LARGER_MOD), _ARCHIVE_ERROR), id="another-larger-mod"),
    ],
)
def test_a_failed_download_changes_nothing_and_can_be_repeated(
    managed: Operations, forge: FakeForge, bad: BadDownload
) -> None:
    """Let the download of an install and then of an update fail, then heal it.

    The failed install leaves no mod, the failed update leaves the old
    version, and once the Forge works again the same request succeeds with
    the complete file, also where a part of it was already there.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    first = server_mod("BigMap", files={"map.bin": bulk(300_000)})
    second = first.evolve("1.1.0", write={first.server("map.bin"): bulk(300_000, seed=2)})
    listing = forge.publish_mod("BigMap")
    bare = sptmod.game.tree()

    version = forge.publish_version(listing, "1.0.0", first.archive())
    sptmod.arrange_rpc("sync_catalog")
    forge.inject(version.file_path, bad.fault())
    managed.install_from_forge("BigMap").expect_refusal(bad.refusal)
    sptmod.check(bare, [])
    forge.heal(version.file_path)
    managed.install_from_forge("BigMap").expect_success()
    sptmod.check(bare.with_files(first.installed(layout)), [("BigMap", "1.0.0", "installed")])

    version = forge.publish_version(listing, "1.1.0", second.archive())
    forge.inject(version.file_path, bad.fault())
    managed.update("BigMap").expect_refusal(bad.refusal)
    sptmod.check(bare.with_files(first.installed(layout)), [("BigMap", "1.0.0", "installed")])
    forge.heal(version.file_path)
    managed.update("BigMap").expect_success()
    sptmod.check(bare.with_files(second.installed(layout)), [("BigMap", "1.1.0", "updated")])


def test_an_update_that_clashes_with_another_mod_keeps_the_old_version(
    managed: Operations, forge: FakeForge, tmp_path: Path
) -> None:
    """Publish an update that ships a file another installed mod already provides.

    It is refused, and neither the old version nor the other mod changes.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    first = server_mod("BigMap")
    clash = first.evolve("1.1.0", write={_INSTALLED.server("Realism.Server.dll"): library("stolen")})
    listing = forge.publish_mod("BigMap")
    forge.publish_version(listing, "1.0.0", first.archive())
    sptmod.arrange_rpc("sync_catalog")
    managed.install_from_forge("BigMap").arranged()
    managed.install_archive(_INSTALLED.write_archive(tmp_path)).arranged()
    forge.publish_version(listing, "1.1.0", clash.archive())
    before = sptmod.game.tree()
    assert _INSTALLED.installed(layout).keys() <= before.entries.keys()

    managed.update("BigMap").expect_refusal(_CONFLICT)

    sptmod.check(before, [("BigMap", "1.0.0", "installed"), ("Realism", "2.1.0", "installed")])


@pytest.mark.parametrize(
    ("name", "refusal"),
    [
        pytest.param("Nobody", Refusal(1, "NO_COMPATIBLE_VERSION"), id="mod-the-forge-does-not-list"),
        pytest.param("Ancient", Refusal(1, "NO_COMPATIBLE_VERSION"), id="no-version-for-this-spt"),
        pytest.param("Needs Ancient", Refusal(7, "UNRESOLVABLE_DEPENDENCY"), id="dependency-without-a-version"),
    ],
)
def test_a_forge_mod_that_cannot_be_planned_is_refused(
    managed: Operations, forge: FakeForge, name: str, refusal: Refusal
) -> None:
    """Ask for mods the Forge has no usable version of, or of their dependency.

    The refusal comes before any download, and nothing changes.
    """
    forge.publish_version(forge.publish_mod("Ancient"), "1.0.0", b"never downloaded", spt="~3.11.0")
    forge.publish_version(forge.publish_mod("Needs Ancient"), "1.0.0", b"neither", needs={"Ancient": "^1.0.0"})
    managed.sptmod.arrange_rpc("sync_catalog")
    before = managed.sptmod.game.tree()

    managed.install_from_forge(name).expect_refusal(refusal)

    managed.sptmod.check(before, [])
    assert not [path for path in forge.paths() if path.startswith("/cdn/")]


def test_a_dependency_does_not_replace_a_disabled_fork(
    managed: Operations, forge: FakeForge, tmp_path: Path
) -> None:
    """Install a mod that needs the Forge's "Core" while the player's own "Core" is disabled.

    There can be only one mod of that name, so the fork would be lost. The
    install is refused before anything changes, and the fork can be enabled.
    """
    sptmod = managed.sptmod
    fork = server_mod("Core", "0.9.0", files={"mine.js": b"my own work"})
    forge.publish_version(forge.publish_mod("Core"), "1.0.0", server_mod("Core").archive())
    forge.publish_version(
        forge.publish_mod("BigMap"), "1.0.0", server_mod("BigMap").archive(), needs={"Core": "^1.0.0"}
    )
    sptmod.arrange_rpc("sync_catalog")
    without_fork = sptmod.game.tree()
    managed.install_archive(fork.write_archive(tmp_path)).arranged()
    managed.disable("Core").arranged()

    refused = managed.install_from_forge("BigMap")

    sptmod.check(without_fork, [("Core", "0.9.0", "disabled")])
    refused.expect_refusal(_CONFLICT)
    managed.enable("Core").expect_success()
    sptmod.check(without_fork.with_files(fork.installed(sptmod.game.layout)), [("Core", "0.9.0", "enabled")])


def test_a_failure_after_the_dependency_keeps_only_the_dependency(managed: Operations, forge: FakeForge) -> None:
    """Let the mod's own download fail after its dependency was installed.

    The finished dependency stays, complete and listed, the mod itself leaves
    no trace, and repeating the install completes it.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    needed, mod = server_mod("Core"), server_mod("BigMap")
    forge.publish_version(forge.publish_mod("Core"), "1.0.0", needed.archive())
    version = forge.publish_version(forge.publish_mod("BigMap"), "1.0.0", mod.archive(), needs={"Core": "^1.0.0"})
    sptmod.arrange_rpc("sync_catalog")
    with_dependency = sptmod.game.tree().with_files(needed.installed(layout))
    forge.inject(version.file_path, Fault(status=500))

    managed.install_from_forge("BigMap").expect_refusal(Refusal(1, "PARTIAL_INSTALL"))

    sptmod.check(with_dependency, [("Core", "1.0.0", "installed")])
    forge.heal(version.file_path)
    managed.install_from_forge("BigMap").expect_success()
    sptmod.check(
        with_dependency.with_files(mod.installed(layout)),
        [("Core", "1.0.0", "installed"), ("BigMap", "1.0.0", "installed")],
    )

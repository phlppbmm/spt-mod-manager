"""What is new in a game folder of SPT 5.

Its client files have other names, the first start of the game writes a lot
next to them, and server mods can bring a prepatcher of their own. The
scenarios every layout shares run on SPT 5 through the fixtures of
:mod:`blackbox.conftest`.
"""

from pathlib import Path

import pytest

from blackbox.archives import ModBuild, client_mod, library, server_mod, zip_archive
from blackbox.conftest import Connect
from blackbox.driver import Sptmod
from blackbox.forge import FakeForge
from blackbox.game import build_game, first_start_files
from blackbox.json_values import Json, as_list, as_object, as_text
from blackbox.layouts import ARCHIVE_PREPATCHER_ROOT, ARCHIVE_SERVER_ROOT, PLUGINS_ROOT, SPT_41, SPT_50, Layout
from blackbox.older_setup import SPT_AS_MODS, set_up_unaware_of_spt5
from blackbox.operations import Operations, Refusal
from blackbox.spt_releases import other_version, programs

_GUID = "com.acme.traders"
_PLACE = f"{SPT_50.prepatchers}/{_GUID}"
_CONFLICT = Refusal(6, "CONFLICT")
_MOD = server_mod("Traders").with_prepatcher(_GUID)


@pytest.fixture
def unmanaged(tmp_path: Path, connect: Connect) -> Sptmod:
    """Return the binary bound to a played SPT 5 game sptmod has not seen yet."""
    return connect(build_game(tmp_path / "game", SPT_50))


@pytest.fixture
def older(unmanaged: Sptmod) -> Sptmod:
    """Return the binary bound to an SPT 5 game an sptmod that did not know SPT 5 has set up."""
    set_up_unaware_of_spt5(unmanaged)
    return unmanaged


def _install(sptmod: Sptmod, mod: ModBuild, directory: Path) -> None:
    """Install ``mod`` from its archive, as the ordinary next operation."""
    archive = str(mod.write_archive(directory))
    result = sptmod.rpc("install_from_archive", archive=archive, version_override=mod.version)
    assert result.succeeded, result.describe()


def _history(sptmod: Sptmod) -> list[str]:
    """Return what was recorded, newest first."""
    return [as_text(as_object(entry)["subject"]) for entry in as_list(sptmod.arrange_rpc("history"))]


def test_nothing_of_spt_is_a_mod(unmanaged: Sptmod) -> None:
    """Set up with adoption, then try to adopt what lies around in a played game.

    SPT's own client files are where mods are, and the rest is new in SPT 5.
    The setup lists none of it, no place can be adopted, and no file changes.
    """
    before = unmanaged.game.tree()

    setup = as_object(unmanaged.rpc("init_game_dir", adopt=True).data)

    assert (setup["pre_existing_mods"], setup["adopted"], setup["not_adopted"]) == ([], [], [])
    for place in [SPT_50.own_plugins, f"{SPT_50.own_plugins}/SPTushonka.Core.dll", SPT_50.own_patcher]:
        assert unmanaged.rpc("adopt_mod", target=place).error.code == "CONFLICT"
    for place in ["dotnet", "version.dll", "GameAssembly.dll", "BepInEx/interop", "tushonka.log"]:
        assert unmanaged.rpc("adopt_mod", target=place).error.code == "NOT_A_GAME_DIR"
    unmanaged.check(before, [], exact_modes=True)


def test_the_first_start_of_the_game_is_nothing_to_record(unmanaged: Sptmod, tmp_path: Path) -> None:
    """Set up and install a mod before the game ever ran, start it, then go on.

    The start patches the game and unpacks and makes libraries. None of that
    is pending, the next operation records nothing but itself, and going back
    to the setup leaves it alone.
    """
    game = unmanaged.game
    for path in first_start_files():
        game.path(path).unlink()
    first, second = client_mod("Looter"), _MOD
    unmanaged.arrange_rpc("init_game_dir")
    never_started = game.tree()
    _install(unmanaged, first, tmp_path)
    recorded = _history(unmanaged)

    game.write({**first_start_files(), "GameAssembly.dll": library("patched by the start")})
    started = game.tree()
    unmanaged.check(started, [("Looter", "1.0.0", "installed")])
    _install(unmanaged, second, tmp_path)

    assert _history(unmanaged) == ["mod: Traders 1.0.0", *recorded]
    unmanaged.check(
        started.with_files(second.installed(SPT_50)),
        [("Looter", "1.0.0", "installed"), ("Traders", "1.0.0", "installed")],
    )
    unmanaged.arrange_rpc("restore_setup")
    unmanaged.check(
        never_started.with_files({**first_start_files(), "GameAssembly.dll": library("patched by the start")}),
        [("Looter", "1.0.0", "removed"), ("Traders", "1.0.0", "removed")],
    )


def test_a_folder_an_older_version_set_up_loses_nothing(older: Sptmod, tmp_path: Path) -> None:
    """Use a folder in which an older sptmod has adopted SPT's own client files.

    They are no mods any more, so nobody can switch SPT off. The first
    operation records what is new in SPT 5 as having been there, which is no
    SPT change to undo, and going back to the setup keeps SPT whole.
    """
    before = older.game.tree()
    assert older.mods() == []
    for name in SPT_AS_MODS:
        for operation in ("disable_mod", "remove_mod"):
            assert older.rpc(operation, name=name).error.code == "MOD_NOT_FOUND"

    _install(older, _MOD, tmp_path)

    older.check(before.with_files(_MOD.installed(SPT_50)), [("Traders", "1.0.0", "installed")])
    assert older.rpc("revert_spt_update").error.code == "GIT_ERROR"
    assert older.rpc("restore_setup").succeeded
    older.check(before, [("Traders", "1.0.0", "removed")])


def test_a_prepatcher_in_a_folder_set_up_before_is_reported_and_kept(older: Sptmod, tmp_path: Path) -> None:
    """Let a prepatcher lie in a folder whose setup did not look for any.

    It is listed as a mod copied in by hand. Operations refuse and name it
    until it is adopted, and going back to the setup leaves it in place,
    because nobody knows whether it was there.
    """
    file = f"{_PLACE}/enums.json"
    older.game.write({file: b"[1]"})
    before = older.game.tree()
    manual: list[Json] = [{"path": _PLACE, "files": [file]}]

    assert older.pending()["manual_mods"] == manual
    refused = older.rpc("install_from_archive", archive=str(server_mod("Other").write_archive(tmp_path)))
    assert refused.error.code == "DIRTY_TREE"
    assert _PLACE in refused.error.message
    assert not before.differences(older.game.tree(), exact_modes=True)

    assert older.rpc("adopt_mod", target=_PLACE).succeeded
    _install(older, server_mod("Other"), tmp_path)
    assert older.rpc("restore_setup").succeeded

    older.check(before, [(_GUID, "0.0.0", "installed"), ("Other", "1.0.0", "removed")])


def test_a_prepatcher_put_there_by_hand_can_be_switched_off(unmanaged: Sptmod) -> None:
    """Set up with a server mod and its prepatcher in place, both installed by hand.

    Like the two halves of a combined mod they are adopted as two. The server
    applies every prepatcher it finds, so disabling has to take the file away.
    """
    unmanaged.game.place(_MOD)
    before = unmanaged.game.tree()

    unmanaged.arrange_rpc("init_game_dir", adopt=True)

    installed = ("Traders", "1.0.0", "installed")
    unmanaged.check(before, [installed, (_GUID, "0.0.0", "installed")], exact_modes=True)
    assert unmanaged.rpc("disable_mod", name=_GUID).succeeded
    unmanaged.check(before.without([_PLACE]), [installed, (_GUID, "0.0.0", "disabled")])
    assert unmanaged.rpc("enable_mod", name=_GUID).succeeded
    unmanaged.check(before, [installed, (_GUID, "0.0.0", "enabled")])


def test_two_mods_cannot_bring_the_same_prepatcher(managed: Operations, tmp_path: Path) -> None:
    """Install two mods with a prepatcher in the same folder.

    On SPT 5 the second is refused without a trace. Older layouts get no
    prepatcher at all, so nothing is in the way there.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    other = server_mod("Other").with_prepatcher(_GUID, b"[2]")
    managed.install_archive(_MOD.write_archive(tmp_path)).expect_success()
    first = sptmod.game.tree()

    second = managed.install_archive(other.write_archive(tmp_path))

    if layout.is_il2cpp:
        second.expect_refusal(_CONFLICT)
        sptmod.check(first, [("Traders", "1.0.0", "installed")], exact_modes=True)
    else:
        second.expect_success()
        sptmod.check(
            first.with_files(other.installed(layout)),
            [("Traders", "1.0.0", "installed"), ("Other", "1.0.0", "installed")],
        )


@pytest.mark.parametrize("layout", [pytest.param(SPT_41, id="spt-4.1"), pytest.param(SPT_50, id="spt-5.0")])
def test_an_archive_with_only_a_prepatcher(tmp_path: Path, connect: Connect, layout: Layout) -> None:
    """Install an archive with nothing else, which SPT 5 only takes with a name and SPT 4 never."""
    sptmod = connect(build_game(tmp_path / "game", layout))
    sptmod.arrange_rpc("init_game_dir")
    before = sptmod.game.tree()
    archive = tmp_path / "enums.zip"
    archive.write_bytes(zip_archive({f"{ARCHIVE_PREPATCHER_ROOT}/{_GUID}/enums.json": b"[1]"}))

    unnamed = sptmod.rpc("install_from_archive", archive=str(archive))
    assert not unnamed.succeeded
    named = sptmod.rpc("install_from_archive", archive=str(archive), name_override="Enums", version_override="1.0.0")

    if layout.is_il2cpp:
        assert named.succeeded, named.describe()
        expected = before.with_files({f"{_PLACE}/enums.json": b"[1]"})
        sptmod.check(expected, [("Enums", "1.0.0", "installed")])
    else:
        assert named.error.code == "ARCHIVE_ERROR"
        sptmod.check(before, [], exact_modes=True)


_LOOSE = {
    f"{PLUGINS_ROOT}/Acme-BigBrain.dll": library("BigBrain"),
    f"{PLUGINS_ROOT}/Acme-BigBrain-LICENSE.txt": b"MIT\n",
}
_BRACKETS = "[SVM] Server Value Modifier"
_SERVER = {
    "Greed.exe": library("settings editor"),
    f"SPT_Runtime/user/mods/{_BRACKETS}/ServerValueModifier.dll": library("svm"),
    f"SPT_Runtime/user/mods/{_BRACKETS}/Languages/Chinese/faqCN.rtf": b"{\\rtf1}",
    f"SPT_Runtime/user/mods/{_BRACKETS}/Loader/loader.json": b"{}",
}


@pytest.mark.parametrize(
    ("files", "archive_name", "name"),
    [
        pytest.param(_LOOSE, "Acme-BigBrain-2.0.0.zip", "Acme-BigBrain", id="loose-plugin-with-its-licence"),
        pytest.param(_SERVER, "ServerValueModifier-2.3.0.zip", "ServerValueModifier", id="brackets-and-a-program"),
    ],
)
def test_archives_shaped_like_real_mods_for_spt5(
    managed: Operations, tmp_path: Path, files: dict[str, bytes], archive_name: str, name: str
) -> None:
    """Install, disable, enable and remove a mod packed the way two popular ones are.

    One is a library and its licence right in the plugins folder, the other
    has a folder with brackets and spaces. A program in the root of the archive
    belongs to no place the game loads mods from, so it is not installed.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    archive = tmp_path / archive_name
    archive.write_bytes(zip_archive(files))
    bare = sptmod.game.tree()
    placed = {
        layout.installed_path(path.replace("SPT_Runtime/user/mods", ARCHIVE_SERVER_ROOT)): content
        for path, content in files.items()
        if path != "Greed.exe"
    }
    complete = bare.with_files(placed)

    managed.install_archive(archive, version="2.0.0").expect_success()
    sptmod.check(complete, [(name, "2.0.0", "installed")])
    managed.disable(name).expect_success()
    sptmod.check(bare, [(name, "2.0.0", "disabled")])
    managed.enable(name).expect_success()
    sptmod.check(complete, [(name, "2.0.0", "enabled")])
    managed.remove(name).expect_success()
    sptmod.check(bare, [(name, "2.0.0", "removed")])


@pytest.mark.parametrize(
    "missing",
    [
        pytest.param("version.dll", id="without-the-loader"),
        pytest.param("dotnet/", id="without-the-runtime"),
        pytest.param("BepInEx/unity-libs/", id="without-the-unity-libraries"),
        pytest.param(f"{SPT_50.own_plugins}/", id="without-the-client-plugins"),
    ],
)
def test_a_release_without_a_part_new_in_spt5_is_refused(unmanaged: Sptmod, forge: FakeForge, missing: str) -> None:
    """Update to a release that lacks something the game does not start without.

    It has to be refused before a file changes, like a release of any layout
    that is no complete SPT.
    """
    unmanaged.arrange_rpc("init_game_dir")
    before = unmanaged.game.tree()
    newer = other_version(SPT_50, 1)
    files = {path: content for path, content in programs(SPT_50, newer).items() if not path.startswith(missing)}
    forge.publish_release(newer, SPT_50.client_build, zip_archive(files))

    attempt = unmanaged.rpc("apply_spt_release", version=newer)

    unmanaged.check(before, [], exact_modes=True)
    assert not attempt.succeeded, attempt.describe()

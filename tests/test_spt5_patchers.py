"""Server prepatchers of mods, which live in ``user/patchers/<ModGuid>`` in a folder of SPT 5.

The server applies every folder there at its start, whether the mod it belongs
to is there or not, so sptmod has to treat them like the server mods next to
them. In a folder of SPT 4 it leaves that place alone, as it always did.
"""

import zipfile
from pathlib import Path

import pytest
import respx

from assembly_builder import client_dll, server_dll
from fixture_types import ClientFactory
from game_sequences import MODS, PLUGINS, Files, ForgeShelf, git, managed_files, mod_archive, package_json, write_files
from introduction import RefusedError, active_mods, adopt_one, plan_return, return_to_setup, set_up
from link_forge import LinkForge
from modded_installations import reopen_folders
from spt_installation import (
    BOTH_LAYOUTS,
    SERIES_4_1,
    SERIES_5_0,
    Series,
    build_installation,
    record_before_spt5,
    start_spt5_once,
)
from sptmod.core import services
from sptmod.core.errors import ArchiveError, ConflictError, DirtyTreeError
from sptmod.core.models import ModType
from sptmod.core.modmeta import InvalidMetadataError

pytestmark = pytest.mark.timeout(90)

GUID = "com.acme.traders"
PATCHERS = "SPT_Runtime/user/patchers"
SERVER_MODS = "SPT_Runtime/user/mods"
DEFINITION = f"{PATCHERS}/{GUID}/enums.json"
SHIPPED: Files = {f"SPT/user/patchers/{GUID}/enums.json": '[{"Enum": "Traders"}]'}


@pytest.fixture(name="game")
def fixture_game(tmp_path: Path) -> Path:
    """An SPT 5 installation that was started once and is not set up yet."""
    root = build_installation(tmp_path / "game", SERIES_5_0)
    start_spt5_once(root)
    return root


@pytest.fixture(name="shelf")
def fixture_shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that recommends whatever release a test published last."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


def _install(root: Path, work: Path, name: str = "Traders", files: Files | None = None) -> services.InstallResult:
    """Install the server mod ``name`` with ``files``, by default a prepatcher, from an archive."""
    shipped = SHIPPED if files is None else files
    return services.install_from_archive(root, mod_archive(work / "archives", name, "1.0.0", shipped))


@pytest.mark.parametrize("prefix", ["SPT", "SPT_Runtime"])
def test_a_mod_with_a_server_part_and_a_prepatcher_is_one_mod(game: Path, tmp_path: Path, prefix: str) -> None:
    """Disabling and removing takes the prepatcher out, enabling brings it back.

    The server would go on applying one that stayed. The folder itself stays
    when it is empty, like the one of the server mods.
    """
    set_up(game, adopt=True)
    before = managed_files(game)
    archive = tmp_path / "Traders.zip"
    with zipfile.ZipFile(archive, "w") as target:
        target.writestr(f"{prefix}/user/mods/Traders/package.json", package_json("Traders", "1.0.0"))
        target.writestr(f"{prefix}/user/patchers/{GUID}/enums.json", "[1]")

    result = services.install_from_archive(game, archive)

    assert (result.mod.name, result.mod.mod_type) == ("Traders", ModType.SERVER)
    assert set(result.files) == {Path(DEFINITION), Path(f"{SERVER_MODS}/Traders/package.json")}
    installed = managed_files(game)
    assert installed[DEFINITION][0] == b"[1]"
    services.disable_mod(game, "Traders")
    assert managed_files(game) == before
    services.enable_mod(game, "Traders")
    assert managed_files(game) == installed
    services.remove_mod(game, "Traders")
    assert managed_files(game) == before
    assert (game / PATCHERS).is_dir()
    assert not any((game / PATCHERS).iterdir())


def test_an_archive_with_nothing_but_a_prepatcher_needs_a_name(game: Path, tmp_path: Path) -> None:
    """It says neither what it is called nor which version it is, so the player does."""
    set_up(game, adopt=True)
    archive = tmp_path / "patcher.zip"
    with zipfile.ZipFile(archive, "w") as target:
        target.writestr(f"SPT_Runtime/user/patchers/{GUID}/enums.json", "[1]")

    with pytest.raises(InvalidMetadataError):
        services.install_from_archive(game, archive)
    services.install_from_archive(game, archive, name_override="Enums", version_override="1.2.0")

    assert [(mod.name, mod.version) for mod in services.list_mods(game)] == [("Enums", "1.2.0")]
    assert (game / DEFINITION).is_file()


@pytest.mark.parametrize("series", BOTH_LAYOUTS)
def test_a_folder_of_spt4_never_gets_a_prepatcher_and_keeps_its_own(tmp_path: Path, series: Series) -> None:
    """Only the server mod is installed, and what lies there is nobody's business.

    Files somebody put there are no mod, block nothing and stay; an archive
    with nothing else is refused.
    """
    root = build_installation(tmp_path / "game", series)
    own = f"{series.runtime}/user/patchers/{GUID}/mine.json"
    write_files(root, {own: "mine"})
    assert not set_up(root, adopt=True).found

    result = _install(root, tmp_path)
    only_patcher = tmp_path / "patcher.zip"
    with zipfile.ZipFile(only_patcher, "w") as target:
        target.writestr(f"SPT/user/patchers/{GUID}/enums.json", "[1]")
    with pytest.raises(ArchiveError):
        services.install_from_archive(root, only_patcher, name_override="Enums", version_override="1.0.0")

    assert result.files == [Path(f"{series.runtime}/user/mods/Traders/package.json")]
    assert not services.status(root).manual_mods
    services.remove_mod(root, "Traders")
    assert [file.name for file in (root / own).parent.iterdir()] == ["mine.json"]
    with pytest.raises(RefusedError):
        adopt_one(root, f"{series.runtime}/user/patchers/{GUID}")


def test_a_prepatcher_that_was_there_can_be_adopted(game: Path) -> None:
    """Setup finds it like a server mod, by the name of its folder."""
    write_files(game, {DEFINITION: "[1]"})

    found = set_up(game, adopt=True).found

    assert found == [f"{PATCHERS}/{GUID}"]
    [mod] = services.list_mods(game)
    assert (mod.name, mod.mod_type, mod.source) == (GUID, ModType.SERVER, f"{PATCHERS}/{GUID}")
    services.disable_mod(game, GUID)
    assert not (game / DEFINITION).exists()
    services.enable_mod(game, GUID)
    assert (game / DEFINITION).read_text(encoding="utf-8") == "[1]"


def test_the_place_for_prepatchers_is_named_where_one_can_adopt(game: Path) -> None:
    """The refusal of something elsewhere lists every folder mods are in."""
    set_up(game, adopt=True)

    with pytest.raises(RefusedError) as refusal:
        adopt_one(game, "dotnet")

    assert all(folder in str(refusal.value) for folder in (SERVER_MODS, PATCHERS, PLUGINS, "BepInEx/patchers"))


def test_two_mods_with_the_same_prepatcher_conflict(game: Path, tmp_path: Path) -> None:
    """The second one is refused, and forced over it the first one's comes back."""
    set_up(game, adopt=True)
    _install(game, tmp_path)
    other: Files = {f"SPT/user/patchers/{GUID}/enums.json": "of the other"}
    archive = mod_archive(tmp_path / "archives", "Other", "1.0.0", other)

    with pytest.raises(ConflictError) as refusal:
        services.install_from_archive(game, archive)
    services.install_from_archive(game, archive, force=True)
    assert (game / DEFINITION).read_text(encoding="utf-8") == "of the other"
    services.remove_mod(game, "Other")

    assert "provided by mod Traders" in str(refusal.value)
    assert (game / DEFINITION).read_text(encoding="utf-8") == '[{"Enum": "Traders"}]'


def test_an_update_replaces_and_drops_prepatchers(game: Path, shelf: ForgeShelf) -> None:
    """What the new version does not ship any more goes, folder included."""
    set_up(game, adopt=True)
    shelf.install(game, "Traders", "1.0.0", SHIPPED)

    shelf.upgrade(game, "Traders", "1.1.0", {f"SPT/user/patchers/{GUID}/enums.json": "[2]"})
    assert (game / DEFINITION).read_text(encoding="utf-8") == "[2]"
    shelf.upgrade(game, "Traders", "1.2.0", {})

    assert not (game / DEFINITION).parent.exists()


def test_the_prepatcher_of_a_mod_in_two_halves_goes_to_the_server_half(game: Path, link_forge: LinkForge) -> None:
    """Two adopted halves of one Forge mod share an update, each getting its part."""
    server, client = server_dll(stored=[GUID]), client_dll(GUID, "Traders", "1.0.0")
    write_files(game, {f"{SERVER_MODS}/Traders/Traders.dll": server, f"{PLUGINS}/Traders/Traders.dll": client})
    set_up(game, adopt=True)
    listing = link_forge.list_mod(7, "Traders", guid=GUID)
    link_forge.publish(listing, "1.0.0")
    parts: Files = {f"{MODS}/Traders/Traders.dll": server, f"{PLUGINS}/Traders/Traders.dll": b"MZ new"}
    link_forge.publish(listing, "2.0.0", {**parts, **SHIPPED})
    link_forge.sync(game)
    halves = {mod.mod_type: mod.name for mod in services.list_mods(game)}
    for name in halves.values():
        link_forge.link(game, name, listing)

    link_forge.update(game, halves[ModType.CLIENT])
    assert (game / DEFINITION).is_file()
    services.remove_mod(game, halves[ModType.SERVER])

    assert not (game / DEFINITION).exists()
    assert (game / PLUGINS / "Traders/Traders.dll").read_bytes() == b"MZ new"


def _adopted_apart(game: Path, forge: LinkForge, shipped: Files) -> dict[str, tuple[bytes, bool]]:
    """Adopt a server mod and its prepatcher as two entries, and publish a version with ``shipped`` of the mod.

    Returns the files of the game as they were adopted.
    """
    write_files(game, {f"{SERVER_MODS}/Traders/package.json": package_json("Traders", "1.0.0"), DEFINITION: "[1]"})
    set_up(game, adopt=True)
    listing = forge.list_mod(7, "Traders", guid=GUID)
    forge.publish(listing, "1.0.0")
    forge.publish(listing, "2.0.0", {f"{MODS}/Traders/package.json": package_json("Traders", "2.0.0"), **shipped})
    forge.sync(game)
    forge.link(game, "Traders", listing)
    return managed_files(game)


@pytest.mark.parametrize(
    ("name", "content"),
    [
        pytest.param("enums.json", "[1]", id="the-same-file"),
        pytest.param("enums.json", "[2]", id="other-content"),
        pytest.param("renamed.json", "[1]", id="other-name"),
    ],
)
def test_an_update_takes_over_the_prepatcher_adopted_apart(
    game: Path, link_forge: LinkForge, name: str, content: str
) -> None:
    """The new version brings the prepatcher of an entry adopted from that folder, so the entry becomes part of it.

    Exactly one file is there afterwards, because the server refuses to start
    with two, and a warning names the entry. The prepatcher goes with the mod
    from then on, and going back to the setup brings both entries back.
    """
    before = _adopted_apart(game, link_forge, {f"SPT/user/patchers/{GUID}/{name}": content})

    result = link_forge.update(game, "Traders")

    assert {file.name: file.read_text(encoding="utf-8") for file in (game / DEFINITION).parent.iterdir()} == {
        name: content
    }
    assert [mod.name for mod in services.list_mods(game)] == ["Traders"]
    assert [warning.mod for warning in result.warnings] == [GUID]
    assert f"{PATCHERS}/{GUID}" in result.warnings[0].message
    is_same = (name, content) == ("enums.json", "[1]")
    assert ("replaced enums.json, with any changes of yours" in result.warnings[0].message) == (not is_same)
    assert not git(game, "status", "--porcelain")
    services.disable_mod(game, "Traders")
    assert not (game / DEFINITION).parent.exists()
    services.enable_mod(game, "Traders")
    assert (game / PATCHERS / GUID / name).read_text(encoding="utf-8") == content
    return_to_setup(game)
    assert managed_files(game) == before
    assert set(active_mods(game)) == {f"{SERVER_MODS}/Traders", f"{PATCHERS}/{GUID}"}


def test_a_file_nobody_recorded_is_kept_when_its_folder_is_taken_over(game: Path, link_forge: LinkForge) -> None:
    """Replacing it needs force, and its content is recorded before it goes."""
    _adopted_apart(game, link_forge, {f"SPT/user/patchers/{GUID}/new.json": "[2]"})
    write_files(game, {f"{PATCHERS}/{GUID}/new.json": "mine"})

    with pytest.raises(ConflictError):
        link_forge.update(game, "Traders")
    assert (game / PATCHERS / GUID / "new.json").read_text(encoding="utf-8") == "mine"
    link_forge.update(game, "Traders", force=True)

    assert [file.name for file in (game / PATCHERS / GUID).iterdir()] == ["new.json"]
    assert (game / PATCHERS / GUID / "new.json").read_text(encoding="utf-8") == "[2]"
    [kept] = [commit for commit in services.history(game) if commit.subject == f"snapshot: files kept of {GUID}"]
    assert git(game, "show", f"{kept.hash}:{PATCHERS}/{GUID}/new.json") == "mine"


def test_an_update_never_takes_a_prepatcher_another_mod_came_with(
    game: Path, tmp_path: Path, link_forge: LinkForge
) -> None:
    """Another mod is on top of the adopted prepatcher, so the update is refused and nothing changes."""
    _adopted_apart(game, link_forge, {f"SPT/user/patchers/{GUID}/enums.json": "[2]"})
    other = mod_archive(tmp_path / "archives", "Other", "1.0.0", {f"SPT/user/patchers/{GUID}/enums.json": "[3]"})
    services.install_from_archive(game, other, force=True)
    before = managed_files(game)

    with pytest.raises(ConflictError) as refusal:
        link_forge.update(game, "Traders", force=True)

    assert "provided by mod Other" in str(refusal.value)
    assert managed_files(game) == before


def test_a_disabled_prepatcher_is_not_taken_over(game: Path, link_forge: LinkForge) -> None:
    """The player switched it off, so the update is refused until the entry is removed, as the refusal advises."""
    _adopted_apart(game, link_forge, {f"SPT/user/patchers/{GUID}/enums.json": "[2]"})
    services.disable_mod(game, GUID)

    with pytest.raises(ConflictError) as refusal:
        link_forge.update(game, "Traders")
    services.enable_mod(game, GUID)
    services.remove_mod(game, GUID)
    link_forge.update(game, "Traders")

    assert "remove it first" in str(refusal.value)
    assert (game / DEFINITION).read_text(encoding="utf-8") == "[2]"


@pytest.mark.parametrize("wrapper", ["", "Traders-1.0.0/"], ids=["at-the-root", "in-a-folder"])
@pytest.mark.parametrize("series", [SERIES_4_1, SERIES_5_0], ids=["spt-4.1", "spt-5.0"])
def test_a_prepatcher_next_to_mods_without_the_server_folder(
    tmp_path: Path, series: Series, wrapper: str
) -> None:
    """An archive starting at ``user`` brings its prepatcher along on SPT 5 and never on SPT 4."""
    root = build_installation(tmp_path / "game", series)
    set_up(root, adopt=True)
    archive = tmp_path / "Traders.zip"
    with zipfile.ZipFile(archive, "w") as target:
        target.writestr(f"{wrapper}user/mods/Traders/package.json", package_json("Traders", "1.0.0"))
        target.writestr(f"{wrapper}user/patchers/{GUID}/enums.json", "[1]")

    result = services.install_from_archive(root, archive)

    assert Path(f"{SERVER_MODS}/Traders/package.json") in result.files
    assert (Path(DEFINITION) in result.files) is series.is_il2cpp
    assert (root / DEFINITION).is_file() is series.is_il2cpp


def test_going_back_to_setup_treats_prepatchers_like_server_mods(game: Path, tmp_path: Path) -> None:
    """An installed one goes, one that was there comes back, adopted or not."""
    write_files(game, {DEFINITION: "[1]", f"{PATCHERS}/com.left.alone/enums.json": "[2]"})
    set_up(game, adopt=[f"{PATCHERS}/{GUID}"])
    before = managed_files(game)
    services.remove_mod(game, GUID)
    (game / PATCHERS / "com.left.alone/enums.json").unlink()
    _install(game, tmp_path, "Later", {"SPT/user/patchers/com.later/enums.json": "[3]"})
    write_files(game, {f"{PATCHERS}/com.by.hand/enums.json": "[4]"})

    plan = plan_return(game)
    return_to_setup(game)

    assert plan.going == ["Later", f"{PATCHERS}/com.by.hand"]
    assert plan.coming_back == [f"{PATCHERS}/com.left.alone", GUID]
    assert managed_files(game) == before


@pytest.mark.parametrize("fault", ["link", "history"])
@pytest.mark.parametrize("series", [SERIES_4_1, SERIES_5_0], ids=["spt-4.1", "spt-5.0"])
def test_setup_refuses_a_folder_of_prepatchers_it_cannot_record(tmp_path: Path, series: Series, fault: str) -> None:
    """A link or a history of its own there ends the setup of SPT 5 only."""
    root = build_installation(tmp_path / "game", series)
    if fault == "link":
        (tmp_path / "elsewhere").mkdir()
        (root / PATCHERS).symlink_to(tmp_path / "elsewhere")
    else:
        write_files(root, {f"{PATCHERS}/.git/HEAD": "ref: refs/heads/main\n"})

    if not series.is_il2cpp:
        set_up(root, adopt=True)
        return
    with pytest.raises(RefusedError) as refusal:
        set_up(root, adopt=True)
    assert PATCHERS in str(refusal.value)
    assert not (root / ".git").exists()


def test_a_prepatcher_nobody_can_open_is_named_and_left_out(game: Path) -> None:
    """One closed folder of a mod does not end the setup."""
    write_files(game, {DEFINITION: "[1]"})
    (game / PATCHERS / GUID).chmod(0)

    refused = set_up(game, adopt=True).refused
    reopen_folders(game)

    assert list(refused) == [f"{PATCHERS}/{GUID}"]


def test_a_folder_set_up_before_reports_the_prepatchers_that_are_there(game: Path, tmp_path: Path) -> None:
    """They show up as a mod copied in by hand, and nothing happens until it is adopted.

    The next operation refuses, names the folder and changes nothing.
    """
    write_files(game, {DEFINITION: "[1]"})
    record_before_spt5(game)
    before = managed_files(game)

    report = services.status(game)
    with pytest.raises(DirtyTreeError) as refusal:
        _install(game, tmp_path, files={})
    assert [mod.path for mod in report.manual_mods] == [Path(f"{PATCHERS}/{GUID}")]
    assert f"{PATCHERS}/{GUID}" in str(refusal.value)
    assert {path for path, content in managed_files(game).items() if before.get(path) != content} == {".gitignore"}
    adopt_one(game, f"{PATCHERS}/{GUID}")
    _install(game, tmp_path, files={})

    assert GUID in {mod.name for mod in services.list_mods(game)}
    assert (game / DEFINITION).read_text(encoding="utf-8") == "[1]"


@pytest.mark.parametrize("is_adopted", [True, False], ids=["adopted", "by-hand"])
def test_going_back_leaves_prepatchers_the_setup_did_not_look_for(
    game: Path, tmp_path: Path, is_adopted: bool
) -> None:
    """Nobody knows whether they were there, so they stay; one an archive brought goes."""
    write_files(game, {DEFINITION: "[1]"})
    record_before_spt5(game)
    adopt_one(game, f"{PATCHERS}/{GUID}")
    _install(game, tmp_path, "Later", {"SPT/user/patchers/com.later/enums.json": "[3]"})
    if not is_adopted:
        write_files(game, {f"{PATCHERS}/com.by.hand/enums.json": "[4]"})
    kept = {path for path in managed_files(game) if path.startswith(PATCHERS) and "com.later" not in path}

    plan = plan_return(game)
    return_to_setup(game)

    assert plan.going == ["Later"]
    assert {path for path in managed_files(game) if path.startswith(PATCHERS)} == kept
    assert f"{PATCHERS}/{GUID}" in active_mods(game)


def test_the_wider_rules_are_no_update_of_spt(game: Path, tmp_path: Path) -> None:
    """Rewriting sptmod's own ignore file in a folder set up before is no new SPT version."""
    set_up(game, adopt=True)
    rules = (game / ".gitignore").read_text(encoding="utf-8")
    kept = [line for line in rules.splitlines(keepends=True) if "user/patchers" not in line]
    (game / ".gitignore").write_text("".join(kept), encoding="utf-8")
    git(game, "commit", "--quiet", "--all", "-m", "chore: the rules from before")

    _install(game, tmp_path)

    assert (game / ".gitignore").read_text(encoding="utf-8") == rules
    subjects = [commit.subject for commit in services.history(game)]
    assert subjects[:2] == ["mod: Traders 1.0.0", "snapshot: program files recorded"]
    assert MODS not in rules

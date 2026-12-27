"""Tests for finding and reading the player's own live Escape from Tarkov.

Every search runs below a home folder of the test: the player's folders are
reached only through ``HOME``, ``XDG_*`` and ``WINEPREFIX``.
"""

import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from live_clients import LIVE_VERSION, live_client_files, make_live_client, write_consistency
from pe_builder import build_synthetic_exe, build_synthetic_exe_multi
from sptmod.core.errors import LiveClientError
from sptmod.core.installation.live_client import (
    ConsistencyEntry,
    find_live_clients,
    read_consistency,
    read_live_client,
)

STEAM = ".local/share/Steam"
REGISTRY_KEY = r"Software\\Wow6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\EscapeFromTarkov"


@pytest.fixture(name="home")
def fixture_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give the test an empty home folder and no variables that point elsewhere."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "WINEPREFIX"):
        monkeypatch.delenv(name, raising=False)
    return home


def _add_library(steam: Path, *libraries: Path) -> None:
    """Write the list of library folders of the Steam installation ``steam``."""
    (steam / "steamapps").mkdir(parents=True, exist_ok=True)
    blocks = "".join(f'\t"{number}"\n\t{{\n\t\t"path"\t\t"{path}"\n\t}}\n' for number, path in enumerate(libraries))
    (steam / "steamapps/libraryfolders.vdf").write_text(f'"libraryfolders"\n{{\n{blocks}}}\n', encoding="utf-8")


def _add_steam_game(library: Path) -> Path:
    """Install the live game into the Steam library ``library``."""
    (library / "steamapps").mkdir(parents=True, exist_ok=True)
    (library / "steamapps/appmanifest_3932890.acf").write_text(
        '"AppState"\n{\n\t"appid"\t\t"3932890"\n\t"installdir"\t\t"Escape from Tarkov"\n}\n', encoding="utf-8"
    )
    return make_live_client(library / "steamapps/common/Escape from Tarkov/build")


def _add_prefix(prefix: Path, location: str = r"C:\\Games\\EFT", key: str = REGISTRY_KEY) -> Path:
    """Create a Wine prefix whose registry names ``location`` (as written in the file) as the game folder."""
    (prefix / "drive_c").mkdir(parents=True)
    (prefix / "dosdevices").mkdir()
    (prefix / "dosdevices/c:").symlink_to("../drive_c")
    (prefix / "system.reg").write_text(
        "WINE REGISTRY Version 2\n;; All keys relative to \\\\Machine\n\n#arch=win64\n\n"
        '[Software\\\\Other] 1700000000\n"InstallLocation"="C:\\\\Other"\n\n'
        f'[{key}] 1700000000\n#time=1da0000\n"DisplayName"="Escape from Tarkov"\n'
        f'"InstallLocation"="{location}"\n\n'
        '[Software\\\\Zlast] 1700000000\n"InstallLocation"="C:\\\\Last"\n',
        encoding="utf-8",
    )
    return prefix


def _add_prefix_with_game(prefix: Path) -> Path:
    """Create a Wine prefix with the live game on its drive C: and return the game folder."""
    _add_prefix(prefix)
    return make_live_client(prefix / "drive_c/Games/EFT")


def _found() -> list[tuple[Path, str]]:
    """Return folder and origin of every game the search finds."""
    return [(client.path, client.origin) for client in find_live_clients()]


# --- read_live_client -------------------------------------------------------


def test_read_live_client_reports_version_build_and_size(tmp_path: Path) -> None:
    """An untouched live client is read completely.

    The size is that of the shipped files and ConsistencyInfo; Logs and the
    .bak file of the folder stay out because no copy contains them.
    """
    folder = make_live_client(tmp_path / "EFT")
    shipped = sum(len(content) for content in live_client_files().values())

    client = read_live_client(folder)

    assert (client.path, client.version, client.build, client.origin) == (folder, LIVE_VERSION, 48982, "chosen")
    assert client.size == shipped + (folder / "ConsistencyInfo").stat().st_size


def test_read_live_client_keeps_the_given_origin(tmp_path: Path) -> None:
    """The origin handed in is reported, so a list can say where a game was found."""
    assert read_live_client(make_live_client(tmp_path / "EFT"), "Steam").origin == "Steam"


def test_size_counts_a_logs_folder_that_is_not_the_games_own(tmp_path: Path) -> None:
    """Only the Logs folder at the top is left out; one deeper down belongs to the game's data."""
    folder = make_live_client(tmp_path / "EFT")
    before = read_live_client(folder).size
    (folder / "EscapeFromTarkov_Data/Logs").mkdir()
    (folder / "EscapeFromTarkov_Data/Logs/data.bin").write_bytes(b"12345")

    assert read_live_client(folder).size == before + 5


def test_a_game_with_a_link_inside_is_refused(tmp_path: Path) -> None:
    """A link could lead anywhere, so such a game is refused here and not only when it is copied."""
    folder = make_live_client(tmp_path / "EFT")
    (folder / "videos").symlink_to(tmp_path)

    with pytest.raises(LiveClientError, match="videos is a link"):
        read_live_client(folder)


def _cut(file: Path) -> None:
    """Cut the end of a file off."""
    file.write_bytes(file.read_bytes()[:-1])


@pytest.mark.parametrize("damage", [Path.unlink, _cut], ids=["missing", "cut-off"])
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("GameAssembly.dll", id="in-the-folder-itself"),
        pytest.param("EscapeFromTarkov_Data/il2cpp_data/Metadata/global-metadata.dat", id="code-of-the-game"),
        pytest.param("EscapeFromTarkov_Data/globalgamemanagers", id="marked-as-critical"),
    ],
)
def test_a_game_without_a_file_it_needs_is_refused(home: Path, name: str, damage: Callable[[Path], None]) -> None:
    """The first such file is named with what to do, and the search does not offer that game."""
    folder = _add_steam_game(home / ".local/share/Steam")
    _mark_as_critical(folder, "EscapeFromTarkov_Data/globalgamemanagers")
    assert _found()
    damage(folder / name)

    with pytest.raises(LiveClientError, match=f"{name}.*(launcher|Steam).*check the game files"):
        read_live_client(folder)
    assert not _found()


def _mark_as_critical(folder: Path, name: str) -> None:
    """Let the ``ConsistencyInfo`` in ``folder`` call the file ``name`` critical."""
    listed = folder / "ConsistencyInfo"
    content = json.loads(listed.read_text(encoding="utf-8"))
    for entry in content["Entries"]:
        entry["IsCritical"] = entry["IsCritical"] or entry["Path"] == name.replace("/", "\\")
    listed.write_text(json.dumps(content), encoding="utf-8")


def test_names_in_another_casing_are_the_same_files(tmp_path: Path) -> None:
    """Windows does not tell casings apart, so a game copied to Linux may spell its files differently."""
    folder = make_live_client(tmp_path / "EFT")
    (folder / "GameAssembly.dll").rename(folder / "gameassembly.DLL")
    (folder / "EscapeFromTarkov_Data/il2cpp_data").rename(folder / "EscapeFromTarkov_Data/IL2CPP_data")

    assert read_live_client(folder).build == 48982


def test_the_steam_app_folder_leads_to_the_game_inside_it(tmp_path: Path) -> None:
    """Choosing the folder Steam shows is accepted: the game lies in its subfolder build."""
    folder = make_live_client(tmp_path / "Escape from Tarkov/build")

    assert read_live_client(tmp_path / "Escape from Tarkov").path == folder


@pytest.mark.parametrize(
    ("exe_version", "expected"),
    [
        pytest.param([("ProductVersion", "0.16.9.5-40743.36018")], "0.16.9.5.40743", id="product-version"),
        pytest.param(
            [("FileVersion", "2022.3.43.1"), ("ProductVersion", "0.16.9.5-40743.36018")], "40743", id="engine-version"
        ),
    ],
)
def test_without_consistency_info_the_exe_names_the_version(
    tmp_path: Path, exe_version: list[tuple[str, str]], expected: str
) -> None:
    """A client that lost its ConsistencyInfo is still readable from its executable.

    When the file version is about something else than the build, the build
    alone is reported instead of a wrong version.
    """
    folder = make_live_client(tmp_path / "EFT")
    (folder / "ConsistencyInfo").unlink()
    (folder / "EscapeFromTarkov.exe").write_bytes(build_synthetic_exe_multi(exe_version))

    client = read_live_client(folder)

    assert (client.version, client.build) == (expected, 40743)


def test_an_exe_without_a_version_leaves_it_to_consistency_info(tmp_path: Path) -> None:
    """An executable without version details does not stop a client whose ConsistencyInfo names it."""
    folder = make_live_client(tmp_path / "EFT")
    (folder / "EscapeFromTarkov.exe").write_bytes(b"MZ")
    write_consistency(folder)

    assert read_live_client(folder).build == 48982


def _no_folder(folder: Path) -> None:
    """Leave a file where the folder should be."""
    folder.write_bytes(b"")


def _no_game(folder: Path) -> None:
    """Leave a folder without the game."""
    folder.mkdir()


def _spt(name: str) -> Callable[[Path], None]:
    """Return a setup that turns the game into an SPT installation by the folder ``name``."""

    def prepare(folder: Path) -> None:
        (make_live_client(folder) / name).mkdir()

    return prepare


def _no_version(folder: Path) -> None:
    """Take the version from both places that name it."""
    make_live_client(folder)
    (folder / "ConsistencyInfo").unlink()
    (folder / "EscapeFromTarkov.exe").write_bytes(b"MZ")


def _absurd_version(folder: Path) -> None:
    """Name a build in the executable that is no usable number."""
    make_live_client(folder)
    (folder / "ConsistencyInfo").unlink()
    (folder / "EscapeFromTarkov.exe").write_bytes(build_synthetic_exe(f"1.0-{'9' * 5000}.1", "ProductVersion"))


def _half_updated(folder: Path) -> None:
    """Replace only the executable, as an update does halfway."""
    make_live_client(folder)
    (folder / "EscapeFromTarkov.exe").write_bytes(build_synthetic_exe("1.3.5.2-49001.1", "ProductVersion"))


@pytest.mark.parametrize(
    ("prepare", "message"),
    [
        pytest.param(_no_folder, "is not a folder", id="not-a-folder"),
        pytest.param(_no_game, "does not contain Escape from Tarkov", id="no-game"),
        pytest.param(_spt("SPT_Runtime"), "SPT installation", id="spt-4.1"),
        pytest.param(_spt("SPT"), "SPT installation", id="spt-4.0"),
        pytest.param(_spt("BepInEx"), "SPT installation", id="modded"),
        pytest.param(_no_version, "version", id="no-version"),
        pytest.param(_absurd_version, "version", id="absurd-version"),
        pytest.param(_half_updated, "update", id="half-updated"),
    ],
)
def test_read_live_client_refuses_what_is_no_live_client(
    tmp_path: Path, prepare: Callable[[Path], None], message: str
) -> None:
    """Each folder a new installation cannot be made from is refused with its own reason."""
    folder = tmp_path / "EFT"
    prepare(folder)

    with pytest.raises(LiveClientError, match=message):
        read_live_client(folder)


@pytest.mark.parametrize("name", ["EscapeFromTarkov_Data", "ConsistencyInfo"])
def test_a_part_of_the_game_that_cannot_be_read_is_an_error(tmp_path: Path, name: str) -> None:
    """A folder or file without read permission is reported, not left out: the copy would lack it."""
    folder = make_live_client(tmp_path / "EFT")
    mode = (folder / name).stat().st_mode
    (folder / name).chmod(0)
    try:
        with pytest.raises(LiveClientError, match="cannot be read"):
            read_live_client(folder)
    finally:
        (folder / name).chmod(mode)


# --- read_consistency -------------------------------------------------------


def test_read_consistency_lists_the_shipped_files_with_true_checksums(tmp_path: Path) -> None:
    """Version, build and every entry come out with '/' paths, sizes and byte sums.

    The file lists itself, with a size it does not have; that entry is no use to anybody and left out.
    """
    consistency = read_consistency(make_live_client(tmp_path / "EFT"))

    assert consistency is not None
    assert (consistency.version, consistency.build) == (LIVE_VERSION, 48982)
    assert consistency.entries == tuple(
        ConsistencyEntry(name, size=len(content), checksum=sum(content), md5="", is_critical=name.endswith(".exe"))
        for name, content in live_client_files().items()
    )


def test_read_consistency_reads_the_hashes_of_older_clients(tmp_path: Path) -> None:
    """Clients before 1.0 carry an MD5 per file instead of a byte sum."""
    consistency = read_consistency(make_live_client(tmp_path / "EFT", "0.16.9.5.40743", "md5"))

    assert consistency is not None
    assert [(entry.checksum, entry.md5) for entry in consistency.entries] == [
        (None, hashlib.md5(content, usedforsecurity=False).hexdigest())
        for content in live_client_files("0.16.9.5.40743").values()
    ]


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(None, id="missing"),
        pytest.param(b"\xff\xfe\x00 no json", id="no-json"),
        pytest.param(b"[" * 200_000, id="endless-nesting"),
        pytest.param(b"[]", id="no-object"),
        pytest.param(b'{"Version": 5, "Entries": []}', id="version-is-a-number"),
        pytest.param(b'{"Version": "soon", "Entries": []}', id="version-is-a-word"),
        pytest.param(b'{"Version": "1.0.48982", "Entries": {}}', id="entries-are-no-list"),
    ],
)
def test_a_useless_consistency_info_counts_as_none(tmp_path: Path, content: bytes | None) -> None:
    """Without a usable ConsistencyInfo there is nothing to check against, which is no error."""
    if content is not None:
        (tmp_path / "ConsistencyInfo").write_bytes(content)

    assert read_consistency(tmp_path) is None


def test_junk_entries_are_left_out(tmp_path: Path) -> None:
    """Entries without a usable path or size are skipped; a useless checksum or hash only drops itself.

    So is the file's entry for itself, but not one for a file of that name elsewhere.
    """
    entries: list[object] = [
        "text",
        {"Size": 1},
        {"Path": 7, "Size": 1},
        {"Path": ".\\", "Size": 1},
        {"Path": "a.dll"},
        {"Path": "a.dll", "Size": -1},
        {"Path": "a.dll", "Size": True},
        {"Path": ".\\b\\\\c.dll", "Size": 3, "Checksum": "x", "Hash": "zz"},
        {"Path": "d.dll", "Size": 4, "Checksum": -5, "IsCritical": True},
        {"Path": "CONSISTENCYINFO", "Size": 5},
        {"Path": "Data\\ConsistencyInfo", "Size": 6, "IsCritical": 1},
    ]
    (tmp_path / "ConsistencyInfo").write_text(json.dumps({"Version": "1.0.5", "Entries": entries}), encoding="utf-8")

    consistency = read_consistency(tmp_path)

    assert consistency is not None
    assert consistency.entries == (
        ConsistencyEntry(path="b/c.dll", size=3, checksum=None, md5="", is_critical=False),
        ConsistencyEntry(path="d.dll", size=4, checksum=-5, md5="", is_critical=True),
        ConsistencyEntry(path="Data/ConsistencyInfo", size=6, checksum=None, md5="", is_critical=False),
    )


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/etc/passwd", id="absolute"),
        pytest.param("\\Windows\\a.dll", id="absolute-windows"),
        pytest.param("\\\\server\\share\\a.dll", id="network"),
        pytest.param("C:\\Windows\\a.dll", id="drive"),
        pytest.param("C:a.dll", id="drive-relative"),
        pytest.param("a\\..\\..\\b.dll", id="parent"),
        pytest.param("a/.. /b.dll", id="parent-with-space"),
        pytest.param("a\0.dll", id="null-character"),
    ],
)
def test_an_entry_that_leaves_the_folder_is_refused(tmp_path: Path, path: str) -> None:
    """No path of the file may lead a copy or patch out of the game folder."""
    (tmp_path / "ConsistencyInfo").write_text(
        json.dumps({"Version": "1.0.5", "Entries": [{"Path": path, "Size": 1}]}), encoding="utf-8"
    )

    with pytest.raises(LiveClientError, match="outside"):
        read_consistency(tmp_path)


def test_an_oversized_consistency_info_is_refused(tmp_path: Path) -> None:
    """A file over 32 MiB is not read; a real one has under 2 MiB."""
    with (tmp_path / "ConsistencyInfo").open("wb") as stream:
        stream.truncate(32 * 1024 * 1024 + 1)

    with pytest.raises(LiveClientError, match="too large"):
        read_consistency(tmp_path)


# --- find_live_clients ------------------------------------------------------


@pytest.mark.usefixtures("home")
def test_nothing_is_found_on_an_empty_machine() -> None:
    """Without Steam, Wine or Lutris the search ends with an empty list."""
    assert not find_live_clients()


@pytest.mark.parametrize(
    "steam",
    [
        STEAM,
        ".steam/steam",
        ".var/app/com.valvesoftware.Steam/.local/share/Steam",
        "snap/steam/common/.local/share/Steam",
    ],
)
def test_the_game_is_found_in_steams_own_folder(home: Path, steam: str) -> None:
    """Native, Flatpak and Snap Steam are searched, even without a list of libraries."""
    folder = _add_steam_game(home / steam)

    assert _found() == [(folder, "Steam")]


def test_the_game_is_found_in_any_steam_library(home: Path, tmp_path: Path) -> None:
    """Every library Steam lists is searched, past one whose drive is not there."""
    library = tmp_path / 'disk "2"'
    folder = _add_steam_game(library)
    escaped = Path(str(library).replace('"', '\\"'))
    _add_library(home / STEAM, tmp_path / "unplugged", escaped)

    assert _found() == [(folder, "Steam")]


def test_steam_follows_the_data_folder_of_the_player(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """XDG_DATA_HOME moves Steam's folder, so it is searched there."""
    del home
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    folder = _add_steam_game(tmp_path / "data/Steam")

    assert _found() == [(folder, "Steam")]


@pytest.mark.parametrize("damage", ["manifest", "game", "spt"])
def test_a_steam_game_that_cannot_be_used_is_skipped(home: Path, damage: str) -> None:
    """A useless manifest, a removed game and a folder turned into SPT are passed over without an error."""
    folder = _add_steam_game(home / STEAM)
    if damage == "manifest":
        (home / STEAM / "steamapps/appmanifest_3932890.acf").write_bytes(b"\xff\0junk")
    elif damage == "game":
        (folder / "EscapeFromTarkov.exe").unlink()
    else:
        (folder / "BepInEx").mkdir()

    assert not find_live_clients()


def test_a_folder_in_place_of_a_file_is_skipped(home: Path) -> None:
    """Places that cannot be read as files do not stop the search: the default prefix is still found."""
    (home / STEAM / "steamapps/libraryfolders.vdf").mkdir(parents=True)
    (home / STEAM / "steamapps/appmanifest_3932890.acf").mkdir()
    (home / ".config/lutris/games/eft.yml").mkdir(parents=True)
    folder = _add_prefix_with_game(home / ".wine")

    assert _found() == [(folder, "Wine")]


def test_a_file_without_read_permission_is_skipped(home: Path) -> None:
    """A library list the player may not read does not stop the search in Steam's own folder."""
    folder = _add_steam_game(home / STEAM)
    _add_library(home / STEAM, home)
    (home / STEAM / "steamapps/libraryfolders.vdf").chmod(0)

    assert _found() == [(folder, "Steam")]


@pytest.mark.parametrize(
    "prefix",
    [
        ".wine",
        f"{STEAM}/steamapps/compatdata/4012345678/pfx",
        "Games/umu/umu-default",
        "Games/umu/tarkov",
    ],
)
def test_the_game_is_found_in_the_usual_prefixes(home: Path, prefix: str) -> None:
    """The registry of each usual Wine prefix leads to the game on its drive C:."""
    folder = _add_prefix_with_game(home / prefix)

    assert _found() == [(folder, "Wine")]


def test_the_game_is_found_in_the_prefix_of_the_environment(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WINEPREFIX comes before the default prefix."""
    second = _add_prefix_with_game(home / ".wine")
    first = _add_prefix_with_game(tmp_path / "prefix")
    monkeypatch.setenv("WINEPREFIX", str(tmp_path / "prefix"))

    assert _found() == [(first, "Wine"), (second, "Wine")]


def test_another_drive_letter_is_followed(home: Path, tmp_path: Path) -> None:
    """The game on a second drive is found through the drive's link in the prefix."""
    prefix = _add_prefix(home / ".wine", r"D:\\EFT \"live\" \x00fcber\x4e00")
    (prefix / "dosdevices/d:").symlink_to(tmp_path / "disk")
    folder = make_live_client(tmp_path / 'disk/EFT "live" \u00fcber\u4e00')

    assert _found() == [(folder, "Wine")]


@pytest.mark.parametrize(
    ("location", "key"),
    [
        pytest.param(r"E:\\EFT", REGISTRY_KEY, id="unknown-drive"),
        pytest.param(r"\\\\server\\EFT", REGISTRY_KEY, id="network"),
        pytest.param("", REGISTRY_KEY, id="empty"),
        pytest.param(r"C:\\Games\\EFT\x0", REGISTRY_KEY, id="null-character"),
        pytest.param(r"C:\\Games\\EFT", r"Software\\EscapeFromTarkov", id="other-key"),
    ],
)
def test_a_registry_that_leads_nowhere_is_skipped(home: Path, location: str, key: str) -> None:
    """Only a usable InstallLocation of the launcher's own entry counts, though the game is there."""
    make_live_client(_add_prefix(home / ".wine", location, key) / "drive_c/Games/EFT")

    assert not find_live_clients()


@pytest.mark.parametrize(
    "games",
    [
        ".config/lutris/games",
        ".local/share/lutris/games",
        ".var/app/net.lutris.Lutris/config/lutris/games",
        ".var/app/net.lutris.Lutris/data/lutris/games",
    ],
)
def test_the_game_is_found_in_the_prefixes_of_lutris(home: Path, tmp_path: Path, games: str) -> None:
    """The prefix each Lutris game file names is searched."""
    folder = _add_prefix_with_game(tmp_path / "eft prefix")
    (home / games).mkdir(parents=True)
    (home / games / "escape-from-tarkov-1700000000.yml").write_text(
        f"game:\n  exe: x.exe\n  prefix: {tmp_path / 'eft prefix'}\nwine: {{}}\n", encoding="utf-8"
    )

    assert _found() == [(folder, "Wine")]


@pytest.mark.parametrize(
    "written",
    [
        pytest.param("'{home}/pr\u00e4fix''s'", id="single-quotes"),
        pytest.param('"{home}/pr\\xE4fix\'s"', id="double-quotes"),
        pytest.param("~/pr\u00e4fix's", id="home-sign"),
    ],
)
def test_lutris_prefixes_are_read_in_every_notation(home: Path, written: str) -> None:
    """Quoted paths, escaped letters and '~' mean the same folder."""
    folder = _add_prefix_with_game(home / "pr\u00e4fix's")
    (home / ".config/lutris/games").mkdir(parents=True)
    (home / ".config/lutris/games/eft.yml").write_text(
        f"game:\n  prefix: {written.format(home=home)}\n", encoding="utf-8"
    )

    assert _found() == [(folder, "Wine")]


@pytest.mark.parametrize("written", ['"\\q"', '"open', "", "relative/prefix", "|"])
def test_a_malformed_lutris_prefix_is_skipped(home: Path, written: str) -> None:
    """A line that names no folder is passed over and the next game file is still read."""
    folder = _add_prefix_with_game(home / "prefix")
    (home / ".config/lutris/games").mkdir(parents=True)
    (home / ".config/lutris/games/a.yml").write_text(f"game:\n  prefix: {written}\n", encoding="utf-8")
    (home / ".config/lutris/games/b.yml").write_text(f"game:\n  prefix: {home / 'prefix'}\n", encoding="utf-8")

    assert _found() == [(folder, "Wine")]


def test_each_real_folder_is_reported_once_under_its_first_origin(home: Path) -> None:
    """Steam's folder reached by a link, and again from a prefix, is one game, and Steam names it."""
    folder = _add_steam_game(home / STEAM)
    (home / ".steam").mkdir()
    (home / ".steam/steam").symlink_to(home / STEAM)
    _add_library(home / STEAM, home / STEAM, home / ".steam/steam")
    prefix = _add_prefix(home / ".wine", r"D:\\Escape from Tarkov")
    (prefix / "dosdevices/d:").symlink_to(home / STEAM / "steamapps/common")

    assert _found() == [(folder, "Steam")]


def test_steam_is_listed_before_other_games(home: Path) -> None:
    """Two different installations are both offered, Steam's first."""
    wine = _add_prefix_with_game(home / ".wine")
    steam = _add_steam_game(home / STEAM)
    write_consistency(steam)

    assert _found() == [(steam, "Steam"), (wine, "Wine")]

"""What a move takes from the settings of the old installation, and what it only names.

The old folder is read and nothing else: the settings of its mods are listed so
the player can redo them, and the settings of the official launcher are written
into the new folder without anything that still points into the old one.
"""

import json
import os
import sys
from pathlib import Path

import pytest

from assembly_builder import client_dll
from fixture_types import InstallCommit
from new_installations import fingerprint
from sptmod.core import services
from sptmod.core.errors import ModFileWriteError
from sptmod.core.models import Json
from sptmod.core.old_settings import carry_launcher_settings, changed_settings
from sptmod.core.repo import Repo

SETTINGS = Path("SPT_Runtime/user/Launcher/LauncherSettings.json")
PLUGIN = "BepInEx/plugins/Cool/Cool.dll"
GENERATED = "BepInEx/config/Com.Acme.Cool.cfg"
SECRET = "hunter2"
UNTOUCHED_CFG = """## Settings file was created by plugin Cool v1.0.0
## Plugin GUID: com.acme.cool

[General]

## Speed = how fast it is
# Setting type: Single
# Default value: 1.5
Speed = 1.5

# Setting type: String
# Default value:
Name =

left over = without a comment
"""


def _write(root: Path, files: dict[str, str | bytes]) -> None:
    for name, content in files.items():
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content.encode() if isinstance(content, str) else content)


def _installation(root: Path) -> Path:
    """Create an empty installation of the layout SPT 4.1 and 5.0 share."""
    for folder in ("SPT_Runtime", "BepInEx"):
        (root / folder).mkdir(parents=True)
    return root


def _launcher(root: Path, **settings: Json) -> None:
    """Write the launcher settings of ``root``."""
    _write(root, {SETTINGS.as_posix(): json.dumps(settings)})


def _carried(root: Path) -> dict[str, Json]:
    """Return the launcher settings of ``root``."""
    settings: dict[str, Json] = json.loads((root / SETTINGS).read_text(encoding="utf-8"))
    return settings


@pytest.fixture
def old(tmp_path: Path) -> Path:
    """The old installation; its name is the start of other folder names."""
    return _installation(tmp_path / "games" / "SPT")


@pytest.fixture
def new(tmp_path: Path) -> Path:
    """The new installation beside the old one."""
    return _installation(tmp_path / "games" / "SPT5")


def test_edited_files_are_listed_for_the_mod_that_shipped_them(
    clean_repo: Repo, install_commit: InstallCommit
) -> None:
    """Settings count whether the edit is recorded or not, against what was shipped.

    A file as it was shipped, code, a deleted file and the settings of a mod
    that was removed are nothing to redo.
    """
    files: dict[str, str | bytes] = {
        f"SPT/user/mods/Cool/{name}": "shipped"
        for name in ("config/recorded.json", "config/now.json", "config/same.json", "gone.json", "mod.js")
    }
    install_commit(clean_repo, "Cool", files={**files, "BepInEx/config/cool.cfg": "a = 1"}, minute=1)
    install_commit(clean_repo, "Calm", files={"SPT/user/mods/Calm/config.json": "shipped"}, minute=2)
    install_commit(clean_repo, "Away", files={"SPT/user/mods/Away/config.json": "shipped"}, minute=3)
    mods = clean_repo.path / "SPT/user/mods"
    (mods / "Cool/config/recorded.json").write_text("edited", encoding="utf-8")
    clean_repo.commit("snapshot: mod settings changed")
    (mods / "Away/config.json").unlink()
    clean_repo.commit("disable", {"Mod": "Away", "Mod-State": "disabled"}, [Path("SPT/user/mods/Away/config.json")])
    for name in ("Cool/config/now.json", "Cool/mod.js", "Away/config.json"):
        (mods / name).write_text("edited", encoding="utf-8")
    (mods / "Cool/gone.json").unlink()
    (clean_repo.path / "BepInEx/config/cool.cfg").write_text("a = 2", encoding="utf-8")

    assert changed_settings(clean_repo.path) == {
        "Cool": [
            Path("BepInEx/config/cool.cfg"),
            Path("SPT/user/mods/Cool/config/now.json"),
            Path("SPT/user/mods/Cool/config/recorded.json"),
        ]
    }


def test_every_settings_file_of_an_adopted_mod_is_listed(clean_repo: Repo) -> None:
    """What an adopted mod came with is unknown, so its files count by name and place, as in an update."""
    folder = "SPT/user/mods/Cool"
    _write(clean_repo.path, {f"{folder}/config.json": "{}", f"{folder}/data.json": "{}"})
    services.adopt_mod(clean_repo.path, Path(folder))

    assert changed_settings(clean_repo.path) == {"Cool": [Path(folder, "config.json")]}


@pytest.mark.parametrize(
    ("content", "is_listed"),
    [
        pytest.param(UNTOUCHED_CFG, False, id="defaults"),
        pytest.param(UNTOUCHED_CFG.replace("Speed = 1.5", "Speed = 2"), True, id="changed"),
        pytest.param(UNTOUCHED_CFG.replace("Name =", "Name = Bob").replace("\n", "\r\n"), True, id="set-from-empty"),
        pytest.param("[General]\nSpeed = 1.5\n", True, id="without-defaults"),
        pytest.param("## Plugin GUID: com.acme.cool\n[General]\n", False, id="without-entries"),
        pytest.param(b"\xff\xfe\n# Default value: 1\nSpeed = 2\n", True, id="not-utf-8"),
    ],
)
def test_a_generated_cfg_counts_when_it_differs_from_its_defaults(
    clean_repo: Repo, install_commit: InstallCommit, content: str | bytes, is_listed: bool
) -> None:
    """The plugin identifier attributes the file in any casing, the comments tell the defaults."""
    install_commit(clean_repo, "Cool", files={PLUGIN: client_dll("com.acme.cool")})
    _write(clean_repo.path, {GENERATED: content})

    assert changed_settings(clean_repo.path) == ({"Cool": [Path(GENERATED)]} if is_listed else {})


def test_a_cfg_of_no_mod_is_not_listed(clean_repo: Repo, install_commit: InstallCommit) -> None:
    """The files of BepInEx itself belong to no mod, even when one ships or declares them."""
    menu = "com.bepis.bepinex.configurationmanager"
    install_commit(clean_repo, "Cool", files={PLUGIN: client_dll(menu), "BepInEx/config/BepInEx.cfg": "a = 1"})
    _write(clean_repo.path, {f"BepInEx/config/{name}.cfg": "a = 2" for name in ("BepInEx", menu, "com.acme.unknown")})

    assert not changed_settings(clean_repo.path)


def test_files_that_cannot_be_read_are_skipped(clean_repo: Repo, install_commit: InstallCommit) -> None:
    """A closed file, a closed link target and a folder in place of a file leave the others listed."""
    names = ("closed", "folder", "link", "open")
    configs = {name: f"SPT/user/mods/Cool/{name}.json" for name in names}
    install_commit(
        clean_repo, "Cool", files={PLUGIN: client_dll("com.acme.cool"), **dict.fromkeys(configs.values(), "shipped")}
    )
    _write(clean_repo.path, {**dict.fromkeys(configs.values(), "edited"), GENERATED: "Speed = 1"})
    for name in (configs["closed"], GENERATED):
        (clean_repo.path / name).chmod(0)
    for name in ("folder", "link"):
        (clean_repo.path / configs[name]).unlink()
    (clean_repo.path / configs["folder"]).mkdir()
    (clean_repo.path / configs["link"]).symlink_to(clean_repo.path / configs["closed"])

    assert changed_settings(clean_repo.path) == {"Cool": [Path(configs["open"])]}


def test_a_config_folder_that_cannot_be_opened_is_skipped(clean_repo: Repo, install_commit: InstallCommit) -> None:
    """Nothing is known about a closed folder, and the rest is still listed."""
    config = "SPT/user/mods/Cool/config.json"
    install_commit(clean_repo, "Cool", files={config: "shipped"})
    _write(clean_repo.path, {config: "edited"})
    folder = clean_repo.path / "BepInEx/config"
    folder.chmod(0)
    try:
        assert changed_settings(clean_repo.path) == {"Cool": [Path(config)]}
    finally:
        folder.chmod(0o755)


def test_a_folder_sptmod_does_not_know_has_no_changed_settings(old: Path) -> None:
    """Without a history there are no mods, and none is started."""
    assert not changed_settings(old)
    assert not (old / ".git").exists()


@pytest.mark.parametrize("is_read_only", [False, True])
def test_the_old_folder_is_only_read(
    clean_repo: Repo, install_commit: InstallCommit, new: Path, is_read_only: bool
) -> None:
    """Content, mode and time of everything stay, .git included, also in a folder nothing can be written to.

    The recorded file was written again with the same content, which is what
    makes git refresh its index.
    """
    config = "SPT/user/mods/Cool/config.json"
    root = clean_repo.path
    install_commit(clean_repo, "Cool", files={PLUGIN: client_dll("com.acme.cool"), config: "shipped"})
    _write(root, {config: "edited", PLUGIN: client_dll("com.acme.cool"), GENERATED: "Speed = 1"})
    _write(root, {"SPT/user/Launcher/LauncherSettings.json": json.dumps({"GamePath": str(root), "Language": "en"})})
    modes = {path: path.stat().st_mode for path in (root, *root.rglob("*"))}
    if is_read_only:
        for path, mode in modes.items():
            path.chmod(mode & 0o555)
    before = fingerprint(root)
    try:
        assert changed_settings(root) == {"Cool": [Path(GENERATED), Path(config)]}
        carry_launcher_settings(root, new)
        assert fingerprint(root) == before
    finally:
        for path, mode in modes.items():
            path.chmod(mode)
    assert _carried(new) == {"Language": "en", "GamePath": str(new), "EnableGamePath": False}


def test_the_launcher_settings_point_to_the_new_folder(old: Path, new: Path) -> None:
    """Everything is kept except the game folder, which becomes the new one, and the prefix, which is its own."""
    linux: dict[str, Json] = {"UmuPath": "/usr/bin/umu-run", "LaunchSettings": f"TOKEN={SECRET}", "GameMode": True}
    kept: dict[str, Json] = {"Language": "en", "Servers": [{"Port": 6969}, None], "Folder": f"{old}-other"}
    _launcher(
        old, **kept, GamePath=str(old), EnableGamePath=True, LinuxSettings={**linux, "PrefixPath": "/old/prefix"}
    )

    notes = carry_launcher_settings(old, new)

    prefix = new.with_name("SPT5-prefix")
    assert _carried(new) == {
        **kept,
        "GamePath": str(new),
        "EnableGamePath": False,
        "LinuxSettings": {**linux, "PrefixPath": str(prefix)},
    }
    assert not prefix.exists()
    assert [path.name for path in (new / SETTINGS).parent.iterdir()] == [SETTINGS.name]
    (note,) = notes
    assert str(prefix) in note


def _spelled(template: str, folder: Path) -> str:
    """Fill ``template`` with spellings of ``folder``, among them links to it and one that lies in it."""
    links = {"link": folder.parent / "link", "spaced": folder.parent / "my link"}
    for link in links.values():
        link.symlink_to(folder)
    (folder / "tools").symlink_to(folder.parent)
    wine = f"Z:{folder}".replace("/", "\\")
    return template.format(
        old=folder, parent=folder.parent, wine=wine, loud=wine.upper(), escaped=wine.replace("\\", "\\\\"), **links
    )


@pytest.mark.parametrize(
    "template",
    [
        pytest.param("{old}", id="folder"),
        pytest.param("{old}/umu/umu-run", id="inside"),
        pytest.param("{parent}//SPT/x", id="doubled-separator"),
        pytest.param("{parent}/other/../SPT/x", id="detour"),
        pytest.param(f'TOKEN={SECRET} LOG="{{old}}/log" -flag', id="in-a-text"),
        pytest.param("PATH=/usr/bin:{old}:/bin", id="in-a-list-of-folders"),
        pytest.param("{wine}", id="wine"),
        pytest.param("{loud}\\LOG", id="wine-in-another-casing"),
        pytest.param("DIR={escaped}\\\\log", id="wine-escaped"),
        pytest.param("{spaced}/umu-run", id="through-a-link"),
        pytest.param(f"TOKEN={SECRET} LOG={{link}}/log", id="through-a-link-in-a-text"),
        pytest.param("{old}/tools", id="link-in-the-old-folder"),
    ],
)
def test_a_setting_naming_the_old_folder_is_dropped_and_named(
    old: Path, new: Path, template: str
) -> None:
    """However the folder is spelled and wherever it is, the player learns the setting but never its value."""
    value = _spelled(template, old)
    _launcher(
        old,
        Tool=value,
        Kept="en",
        LinuxSettings={"LaunchSettings": value, "ProtonPaths": ["/opt/proton", value, value]},
        Servers=[{"Port": 1, "Log": value}],
        ByFolder={value: SECRET, "other": 2},
    )

    notes = carry_launcher_settings(old, new)

    settings = _carried(new)
    linux = settings.pop("LinuxSettings")
    assert isinstance(linux, dict)
    assert linux.keys() == {"ProtonPaths", "PrefixPath"}
    assert linux["ProtonPaths"] == ["/opt/proton"]
    assert settings == {
        "Kept": "en",
        "Servers": [{"Port": 1}],
        "ByFolder": {"other": 2},
        "GamePath": str(new),
        "EnableGamePath": False,
    }
    text = "\n".join(notes)
    names = ("Tool", "LinuxSettings.LaunchSettings", "LinuxSettings.ProtonPaths", "Servers.Log", "ByFolder")
    assert [text.count(f"{name} ") for name in names] == [1] * len(names)
    assert value not in text.replace(str(new), "")
    assert SECRET not in text


@pytest.mark.parametrize(
    "template",
    [
        pytest.param("{old}5/umu-run", id="longer-name"),
        pytest.param("{old}-tools", id="name-with-a-dash"),
        pytest.param("{old}.bak/x", id="name-with-a-dot"),
        pytest.param("{wine}5\\log", id="wine"),
        pytest.param("LOG=/mnt{old}/log", id="deeper"),
        pytest.param("{parent}/spt", id="other-casing"),
        pytest.param("{parent}", id="folder-above"),
        pytest.param("SPT", id="name-only"),
        pytest.param("{parent}/\0", id="no-possible-path"),
    ],
)
def test_a_setting_naming_another_folder_is_kept(old: Path, new: Path, template: str) -> None:
    """A name that only starts or ends like the old folder is a different one."""
    value = _spelled(template, old)
    _launcher(old, Tool=value)

    assert not carry_launcher_settings(old, new)

    assert _carried(new)["Tool"] == value


def test_folders_named_like_the_old_one_and_more_words_are_told_apart(old: Path) -> None:
    """A program in ``SPT tools`` and a new folder ``SPT 5.0`` are not in ``SPT``, although a text could end there."""
    target = _installation(old.with_name("SPT 5.0"))
    tool = old.with_name("SPT tools") / "umu-run"
    tool.parent.mkdir()
    tool.touch()
    _launcher(old, LinuxSettings={"UmuPath": str(tool)})

    carry_launcher_settings(old, target)

    assert _carried(target) == {
        "GamePath": str(target),
        "EnableGamePath": False,
        "LinuxSettings": {"UmuPath": str(tool), "PrefixPath": str(old.with_name("SPT 5.0-prefix"))},
    }


def test_the_old_folder_is_known_by_its_wine_drive(tmp_path: Path, new: Path) -> None:
    """Inside a prefix the old folder is also ``C:`` and its place below ``drive_c``."""
    source = _installation(tmp_path / "prefix" / "drive_c" / "Games" / "SPT")
    _launcher(source, Tool="c:\\games\\spt\\tool.exe", Other="C:\\Games\\Other")

    carry_launcher_settings(source, new)

    assert _carried(new) == {"Other": "C:\\Games\\Other", "GamePath": str(new), "EnableGamePath": False}


def test_settings_in_the_new_installation_stay(old: Path, new: Path) -> None:
    """The player may have started the new launcher already."""
    _launcher(old, Language="en")
    _launcher(new, Language="fr")
    before = fingerprint(new)

    assert len(carry_launcher_settings(old, new)) == 1

    assert fingerprint(new) == before


@pytest.mark.parametrize(
    "content",
    [None, "", f'{{"Token": "{SECRET}"', "[]", b"\xff"],
    ids=["missing", "empty", "cut-off", "no-object", "not-utf-8"],
)
def test_unusable_old_settings_write_nothing(old: Path, new: Path, content: str | bytes | None) -> None:
    """The player is told, and the new launcher starts with settings of its own."""
    if content is not None:
        _write(old, {SETTINGS.as_posix(): content})
    before = fingerprint(new)

    (note,) = carry_launcher_settings(old, new)

    assert SECRET not in note
    assert fingerprint(new) == before


def test_settings_with_a_byte_order_mark_are_read(old: Path, new: Path) -> None:
    """An editor on Windows puts one in front."""
    _write(old, {SETTINGS.as_posix(): "\ufeff{}"})

    carry_launcher_settings(old, new)

    assert _carried(new) == {"GamePath": str(new), "EnableGamePath": False}


def _linux(root: Path) -> dict[str, Json]:
    linux = _carried(root)["LinuxSettings"]
    assert isinstance(linux, dict)
    return linux


def _prefix(root: Path) -> Json:
    return _linux(root)["PrefixPath"]


def test_the_own_prefix_takes_a_free_name(old: Path, new: Path) -> None:
    """Whatever has the name already, a dangling link included, is not used."""
    new.with_name("SPT5-prefix").mkdir()
    new.with_name("SPT5-prefix-2").symlink_to("nowhere")
    _launcher(old, LinuxSettings={})

    carry_launcher_settings(old, new)

    assert _prefix(new) == str(new.with_name("SPT5-prefix-3"))


@pytest.mark.parametrize("place", ["SPT-prefix", "SPT/prefix"], ids=["beside", "in-the-old-folder"])
def test_a_shared_prefix_is_kept(old: Path, new: Path, place: str) -> None:
    """On request both use one prefix, and one in the old folder comes with the advice to keep that folder."""
    prefix = str(old.parent / place)
    _launcher(old, LinuxSettings={"PrefixPath": prefix})

    (note,) = carry_launcher_settings(old, new, share_prefix=True)

    assert _prefix(new) == prefix
    assert prefix not in note
    assert ("keep the old folder" in note) == (place == "SPT/prefix")


@pytest.mark.parametrize("linux", [{}, {"PrefixPath": None}, {"PrefixPath": ""}], ids=["absent", "null", "empty"])
def test_without_a_prefix_to_share_the_new_one_gets_its_own(old: Path, new: Path, linux: dict[str, Json]) -> None:
    """The player asked for something that is not there, so the notes say so."""
    _launcher(old, LinuxSettings=linux)

    notes = carry_launcher_settings(old, new, share_prefix=True)

    assert _prefix(new) == str(new.with_name("SPT5-prefix"))
    assert "no prefix to share" in notes[0]


@pytest.mark.parametrize(
    ("old_folder", "old_prefix", "is_shared"),
    [
        pytest.param("games/SPT", "wine", True, id="set-in-the-launcher"),
        pytest.param("games/SPT", "", False, id="none"),
        pytest.param("games/SPT", "other", False, id="another"),
        pytest.param("wine/drive_c/SPT", "", True, id="old-folder-in-it"),
    ],
)
def test_a_new_folder_inside_a_prefix_uses_that_one(
    tmp_path: Path, old_folder: str, old_prefix: str, is_shared: bool
) -> None:
    """The prefix around the folder is the one, and the player hears when the old installation has the same."""
    source = _installation(tmp_path / old_folder)
    target = _installation(tmp_path / "wine/drive_c/Games/SPT5")
    _launcher(source, LinuxSettings={"PrefixPath": old_prefix and str(tmp_path / old_prefix)})

    notes = carry_launcher_settings(source, target)

    assert _prefix(target) == str(tmp_path / "wine")
    assert ("also the prefix of the old installation" in notes[0]) == is_shared


def test_a_prefix_reached_through_the_folder_of_its_launcher_is_the_same(tmp_path: Path, old: Path) -> None:
    """Proton keeps the real prefix in ``pfx`` below the folder the setting names."""
    target = _installation(tmp_path / "wine/pfx/drive_c/SPT5")
    _launcher(old, LinuxSettings={"PrefixPath": str(tmp_path / "wine")})

    (note,) = carry_launcher_settings(old, target)

    assert "also the prefix of the old installation" in note


def test_there_is_no_prefix_on_windows(monkeypatch: pytest.MonkeyPatch, old: Path, new: Path) -> None:
    """The Linux part is kept like every other setting there."""
    monkeypatch.setattr(sys, "platform", "win32")
    _launcher(old, LinuxSettings={"PrefixPath": "/some/prefix"})

    assert not carry_launcher_settings(old, new)

    assert _prefix(new) == "/some/prefix"


def test_relative_folders_are_written_out(monkeypatch: pytest.MonkeyPatch, old: Path, new: Path) -> None:
    """The launcher runs somewhere else, so it gets the whole path."""
    monkeypatch.chdir(new)
    _launcher(old, Tool=str(old), LinuxSettings={})

    carry_launcher_settings(Path("../SPT"), Path("."))

    assert _carried(new) == {
        "GamePath": str(new),
        "EnableGamePath": False,
        "LinuxSettings": {"PrefixPath": str(new.with_name("SPT5-prefix"))},
    }


def test_a_failed_write_leaves_nothing_behind(monkeypatch: pytest.MonkeyPatch, old: Path, new: Path) -> None:
    """When the disk refuses the finished file, neither it nor its draft is there, and no value is in the error."""

    def refuse(source: Path, target: Path) -> None:
        raise OSError(28, "No space left on device", str(source), None, str(target))

    _launcher(old, Token=SECRET)
    monkeypatch.setattr(os, "replace", refuse)

    with pytest.raises(ModFileWriteError, match="No space left") as caught:
        carry_launcher_settings(old, new)

    assert SECRET not in str(caught.value)
    assert not any((new / SETTINGS).parent.iterdir())


@pytest.mark.parametrize(
    ("setting", "template"),
    [
        pytest.param("DefaultEnv", 'WINEPREFIX="{prefix}"', id="default-environment"),
        pytest.param("LaunchSettings", f"TOKEN={SECRET} WINEPREFIX={{prefix}} -flag", id="launch-settings"),
        pytest.param("LaunchSettings", '"WINEPREFIX={other} 2"', id="another-prefix-in-quotes"),
        pytest.param("LaunchSettings", "WINEPREFIX=", id="emptied"),
        pytest.param("LaunchSettings", "STEAM_COMPAT_DATA_PATH={prefix}/pfx", id="another-variable"),
    ],
)
def test_a_text_that_would_bring_the_old_prefix_back_is_dropped(
    old: Path, new: Path, setting: str, template: str
) -> None:
    """At a start these texts win over the prefix that is set, so the new installation would use the old one."""
    value = template.format(prefix="/wine/old", other="/wine/other")
    _launcher(old, LinuxSettings={"PrefixPath": "/wine/old", "UmuPath": "/usr/bin/umu-run", setting: value})

    notes = carry_launcher_settings(old, new)

    prefix = new.with_name("SPT5-prefix")
    assert _linux(new) == {"UmuPath": "/usr/bin/umu-run", "PrefixPath": str(prefix)}
    own, dropped = notes
    assert str(prefix) in own
    assert f"LinuxSettings.{setting} " in dropped
    assert "prefix of the old installation" in dropped
    assert value not in dropped
    assert SECRET not in dropped


@pytest.mark.parametrize("prefix", ["", "wine", "/wine/\0"], ids=["empty", "relative", "no-possible-path"])
def test_an_unusable_old_prefix_drops_no_other_setting(old: Path, new: Path, prefix: str) -> None:
    """Only the name of a real folder says that a text belongs to the old prefix."""
    _launcher(old, LinuxSettings={"PrefixPath": prefix, "LaunchSettings": "DEBUG=wine . x"})

    assert len(carry_launcher_settings(old, new)) == 1

    assert _linux(new)["LaunchSettings"] == "DEBUG=wine . x"


@pytest.mark.parametrize(
    ("settings", "shared"),
    [
        pytest.param({"LaunchSettings": "A=1 WINEPREFIX={old}/wine"}, "{old}/wine", id="only-one-in-the-old-folder"),
        pytest.param({"DefaultEnv": "WINEPREFIX='/my wine'"}, "/my wine", id="only-one-in-the-default-environment"),
        pytest.param(
            {
                "PrefixPath": "/wine/set",
                "DefaultEnv": "WINEPREFIX=/wine/default",
                "LaunchSettings": "WINEPREFIX=/wine/first WINEPREFIX=/wine/last",
            },
            "/wine/last",
            id="the-last-one-wins",
        ),
    ],
)
def test_the_shared_prefix_is_the_one_a_start_really_uses(
    old: Path, new: Path, settings: dict[str, str], shared: str
) -> None:
    """The texts stay as they are, and the prefix they name is the one that is set."""
    texts: dict[str, Json] = {name: text.format(old=old) for name, text in settings.items()}
    _launcher(old, LinuxSettings=texts)

    (note,) = carry_launcher_settings(old, new, share_prefix=True)

    assert "same prefix" in note
    assert _linux(new) == {**texts, "PrefixPath": shared.format(old=old)}


def test_sharing_the_prefix_keeps_no_other_way_into_the_old_folder(old: Path, new: Path) -> None:
    """Only the prefix is shared, so a text that also names something else in the old folder goes."""
    _launcher(old, LinuxSettings={"LaunchSettings": f"WINEPREFIX={old}/wine LOG={old}/log"})

    notes = carry_launcher_settings(old, new, share_prefix=True)

    assert _linux(new) == {"PrefixPath": f"{old}/wine"}
    assert len(notes) == 2


def test_a_prefix_only_set_in_a_text_is_known_as_the_old_one(tmp_path: Path, old: Path) -> None:
    """The player hears that the new installation lies inside the prefix the old one really uses."""
    target = _installation(tmp_path / "wine/drive_c/SPT5")
    _launcher(old, LinuxSettings={"LaunchSettings": f"WINEPREFIX={tmp_path / 'wine'}"})

    assert "also the prefix of the old installation" in carry_launcher_settings(old, target)[0]

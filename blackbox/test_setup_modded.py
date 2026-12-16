"""Introducing sptmod on an installation that already has mods.

The corpus below is what players really have on disk: mods without readable
metadata, mods cloned with git, files edited by hand. Setting up must not
change a byte of it, and every mod has to end up either managed or reported.
"""

import json
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from blackbox.archives import ModBuild, client_mod, combined_mod, library, server_mod
from blackbox.conftest import Connect
from blackbox.driver import Sptmod
from blackbox.errors import HarnessError
from blackbox.game import GameFolder, build_game, profile_document
from blackbox.isolation import IsolatedEnvironment
from blackbox.json_values import Json, as_list, as_object, as_text
from blackbox.layouts import PATCHERS_ROOT, PLUGINS_ROOT, SPT_41
from blackbox.snapshot import Tree, assert_same_tree

_MODDED_ITEM = "68a1f0c2d4e5b6a7c8d9aaaa"


def _modded(game: GameFolder) -> tuple[ModBuild, ModBuild, ModBuild]:
    """Put a server, a combined and a client mod into ``game`` and play with them."""
    item_database = json.dumps({_MODDED_ITEM: {"_id": _MODDED_ITEM}}).encode()
    server = server_mod("Realism", "2.1.0", files={"db/items/new.json": item_database})
    combined = combined_mod("BigMap", "1.4.0", client_files={"assets/map.bundle": b"UnityFS\x00map"})
    client = client_mod("Looter", "3.0.0")
    game.place(server, combined, client)
    game.mod_file(server.server("config/config.json")).write_bytes(b'{\r\n  "enabled": false\r\n}\r\n')
    game.write({"BepInEx/config/com.looter.cfg": b"[General]\r\nRange = 42\r\n"})
    game.write_profile(profile_document("Nikita", extra_items=[_MODDED_ITEM]))
    return server, combined, client


def _folders(mods: tuple[ModBuild, ...], game: GameFolder) -> list[str]:
    """Return the installed folders of ``mods``, server and client parts apart."""
    return sorted({folder for mod in mods for folder in _mod_folders(mod.installed(game.layout))})


def _mod_folders(files: Mapping[str, bytes]) -> set[str]:
    """Return the folders, or loose plugin files, directly below the mod paths."""
    return {"/".join(path.split("/")[: 3 if path.startswith(f"{PLUGINS_ROOT}/") else 4]) for path in files}


def test_setup_without_adoption_reports_every_mod(sptmod: Sptmod) -> None:
    """Set up a modded game without adopting anything.

    Every mod folder is named, server and client parts alike, SPT's own
    plugins are not, no file changes, and the mods stay visible as installed
    by hand, so the player can still adopt them later.
    """
    game = sptmod.game
    folders = _folders(_modded(game), game)
    before = game.tree()

    setup = as_object(sptmod.rpc("init_game_dir").data)

    assert sorted(as_text(path) for path in as_list(setup["pre_existing_mods"])) == folders
    assert setup["adopted"] == []
    pending = sptmod.pending()
    assert list(pending) == ["manual_mods"]
    assert _manual_mods(pending) == {folder: sorted(before.below(folder).entries) for folder in folders}
    assert sptmod.mods() == []
    assert not before.differences(game.tree(), exact_modes=True)


def _manual_mods(pending: Mapping[str, Json]) -> dict[str, list[str]]:
    """Return the files of every manual mod of a status report, keyed by its folder."""
    groups = [as_object(group) for group in as_list(pending["manual_mods"])]
    return {as_text(group["path"]): sorted(as_text(path) for path in as_list(group["files"])) for group in groups}


def test_adopted_mods_can_be_disabled_enabled_and_removed(sptmod: Sptmod) -> None:
    """Set up a modded game, adopt each mod, then toggle and remove them.

    Adopting changes no file. Disabling takes away exactly the files of that
    mod, the edited config included, enabling brings the same bytes back, and
    removing leaves the other mods alone.
    """
    game = sptmod.game
    server, combined, client = _modded(game)
    map_files = {path for path in combined.installed(game.layout) if path.startswith(f"{PLUGINS_ROOT}/")}
    before = game.tree()
    sptmod.arrange_rpc("init_game_dir")

    for target in (f"{game.layout.mods}/Realism", f"{game.layout.mods}/BigMap"):
        assert sptmod.rpc("adopt_mod", target=target).succeeded
    looter = sptmod.cli("adopt", f"{PLUGINS_ROOT}/Looter", "--version", "3.0.0")
    assert looter.exit_code == 0, looter.describe()
    assert sptmod.rpc(
        "adopt_mod", target=f"{PLUGINS_ROOT}/BigMap", name_override="BigMap Client", version_override="1.4.0"
    ).succeeded
    others = [("BigMap", "1.4.0", "installed"), ("BigMap Client", "1.4.0", "installed")]
    sptmod.check(
        before, [*others, ("Realism", "2.1.0", "installed"), ("Looter", "3.0.0", "installed")], exact_modes=True
    )

    for name in ("Realism", "Looter"):
        sptmod.arrange_rpc("disable_mod", name=name)
    without = before.without([*server.installed(game.layout), *client.installed(game.layout)])
    sptmod.check(without, [*others, ("Realism", "2.1.0", "disabled"), ("Looter", "3.0.0", "disabled")])

    for name in ("Realism", "Looter"):
        sptmod.arrange_rpc("enable_mod", name=name)
    sptmod.check(before, [*others, ("Realism", "2.1.0", "enabled"), ("Looter", "3.0.0", "enabled")])

    sptmod.arrange_rpc("remove_mod", name="BigMap Client")
    assert map_files
    sptmod.check(
        before.without(map_files),
        [
            ("BigMap", "1.4.0", "installed"),
            ("BigMap Client", "1.4.0", "removed"),
            ("Realism", "2.1.0", "enabled"),
            ("Looter", "3.0.0", "enabled"),
        ],
    )


def test_enabling_a_mod_never_overwrites_the_one_adopted_in_its_place(sptmod: Sptmod, tmp_path: Path) -> None:
    """Force a mod over a hand-made one, disable it, adopt the hand-made one, then enable.

    The files that came back belong to an active mod since their adoption, so
    enabling is refused, names that mod and changes nothing.
    """
    game = sptmod.game
    by_hand = server_mod("Realism", "2.1.0", files={"mine.json": b"{}"})
    game.place(by_hand)
    before = game.tree()
    sptmod.arrange_rpc("init_game_dir")
    archive = server_mod("Realism", "2.2.0").write_archive(tmp_path)
    sptmod.arrange_rpc("install_from_archive", archive=str(archive), force=True)
    sptmod.arrange_rpc("disable_mod", name="Realism")
    sptmod.arrange_rpc("adopt_mod", target=f"{game.layout.mods}/Realism")
    mods = [("Realism", "2.2.0", "disabled"), ("Realism (server)", "2.1.0", "installed")]
    sptmod.check(before, mods)

    error = sptmod.rpc("enable_mod", name="Realism").error

    assert error.code == "CONFLICT"
    assert "Realism (server)" in error.message
    sptmod.check(before, mods)


def test_command_line_setup_adopts_a_modded_installation(sptmod: Sptmod) -> None:
    """Run ``init --yes`` on an installation with server, combined and client mods.

    A client mod never has a ``package.json``, so practically every modded
    installation has one without; that must not stop the setup.
    """
    _modded(sptmod.game)
    before = sptmod.game.tree()

    result = sptmod.cli("init", "--yes")

    assert result.exit_code == 0, result.describe()
    assert ("Realism", "2.1.0", "installed") in sptmod.mods()
    assert not before.differences(sptmod.game.tree(), exact_modes=True)


@dataclass(frozen=True)
class OddMod:
    """One mod as it may lie in a game folder, keyed by archive-style paths.

    Attributes:
        files: The files of the mod.
        executable: The archive paths of files a player made runnable.
        repositories: Archive paths of folders that are git clones.
    """

    files: Mapping[str, bytes]
    executable: tuple[str, ...] = ()
    repositories: tuple[str, ...] = field(default=())


def _server(files: Mapping[str, bytes], *, package: bytes | None = None, folder: str = "Odd") -> OddMod:
    """Return a server mod ``folder`` with ``files`` and the ``package.json`` content given."""
    root = f"SPT/user/mods/{folder}"
    metadata = {} if package is None else {f"{root}/package.json": package}
    return OddMod(metadata | {f"{root}/{path}": content for path, content in files.items()})


_PACKAGE = b'{"name": "Odd", "version": "0.9.0"}'
_SOURCES = {"Odd.Server.dll": library("odd"), "src/mod.js": b"exports.mod = 1;\n"}
_PLAIN = _server(_SOURCES, package=_PACKAGE)


def _clone(environment: IsolatedEnvironment, game: GameFolder, folder: str) -> None:
    """Turn the mod folder ``folder`` into a git clone with everything committed."""
    identity = ["-c", "user.name=Author", "-c", "user.email=author@example.invalid"]
    for arguments in (["init", "--quiet"], ["add", "--all"], [*identity, "commit", "--quiet", "--message", "Mod"]):
        done = subprocess.run(
            ["git", "-C", str(game.mod_file(folder)), *arguments],
            env=environment.variables(),
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode:
            raise HarnessError(done.stderr)


@pytest.mark.parametrize(
    "odd",
    [
        pytest.param(_PLAIN, id="plain-server-mod"),
        pytest.param(
            _server({**_SOURCES, "config/config.jsonc": b"{\r\n  // mine\r\n  \"a\": 1\r\n}\r\n"}, package=_PACKAGE),
            id="crlf-files",
        ),
        pytest.param(
            replace(
                _server({**_SOURCES, "tools/run.py": b"print()\n"}, package=_PACKAGE),
                executable=("SPT/user/mods/Odd/tools/run.py", "SPT/user/mods/Odd/Odd.Server.dll"),
            ),
            id="executable-bits",
        ),
        pytest.param(
            _server(
                {**_SOURCES, "db/Предметы/пистолет 手枪.json": b"{}", "Überschall käse.txt": b"\xfcber"},
                package='{"name": "Ödd Мод", "version": "0.9.0"}'.encode(),
                folder="Ödd Мод",
            ),
            id="non-ascii-names",
        ),
        pytest.param(_server(_SOURCES, package=b"\xef\xbb\xbf" + _PACKAGE), id="package-json-with-byte-order-mark"),
        pytest.param(
            _server(_SOURCES),
            id="server-mod-without-package-json",
        ),
        pytest.param(
            _server(_SOURCES, package=b'{"name": "Odd", "version": '),
            id="malformed-package-json",
        ),
        pytest.param(
            _server(_SOURCES, package=b'{"name": "Odd"}'),
            id="package-json-without-version",
        ),
        pytest.param(
            OddMod({f"{PLUGINS_ROOT}/Odd/Odd.dll": library("odd")}),
            id="client-mod-without-package-json",
        ),
        pytest.param(
            OddMod({f"{PLUGINS_ROOT}/Odd.dll": library("odd")}),
            id="loose-client-library",
        ),
        pytest.param(
            replace(_PLAIN, repositories=("SPT/user/mods/Odd",)),
            id="git-clone",
        ),
        pytest.param(
            _server({**_SOURCES, ".gitignore": b"src/\n*.log\n", "run.log": b"log\n"}, package=_PACKAGE),
            id="own-gitignore-hiding-some-files",
        ),
        pytest.param(
            _server({**_SOURCES, ".gitignore": b"*\n"}, package=_PACKAGE),
            id="own-gitignore-hiding-everything",
        ),
        pytest.param(
            OddMod({**_PLAIN.files, **_server({"other.js": b"1"}, package=_PACKAGE, folder="Odd-copy").files}),
            id="two-mods-of-the-same-name",
        ),
    ],
)
def test_setup_adopts_or_reports_every_mod(
    sptmod: Sptmod, environment: IsolatedEnvironment, odd: OddMod
) -> None:
    """Set up with adoption on an installation holding one odd and one ordinary mod.

    The setup succeeds and changes nothing, the ordinary mod is managed, and
    every folder of the odd one is either managed or named as not managed.
    What was adopted really is under control: disabling takes its folder away,
    enabling brings back the same bytes and bits, removing leaves only the
    rest.
    """
    game = sptmod.game
    ordinary = server_mod("Ordinary", "1.0.0")
    game.place(ordinary)
    installed = {game.layout.installed_path(path): content for path, content in odd.files.items()}
    game.write(installed, executable=[game.layout.installed_path(path) for path in odd.executable])
    for folder in odd.repositories:
        _clone(environment, game, folder)
    before = game.tree()
    folders = _mod_folders(installed)

    setup = as_object(sptmod.rpc("init_game_dir", adopt=True).data)

    assert not before.differences(game.tree(), exact_modes=True)
    managed = {as_text(mod["source"]): as_text(mod["name"]) for mod in sptmod.mod_details()}
    assert managed.pop(f"{game.layout.mods}/Ordinary") == "Ordinary"
    reports = json.dumps([setup["warnings"], sptmod.pending()], ensure_ascii=False)
    unaccounted = {
        folder for folder in folders - set(managed) if not re.search(rf"{re.escape(folder)}(?![\w-])", reports)
    }
    assert not unaccounted, f"neither managed nor reported: {unaccounted}"

    files = _without_clones(before)
    for folder, name in managed.items():
        assert sptmod.rpc("disable_mod", name=name).succeeded
        assert_same_tree(files.without([folder]), _without_clones(game.tree()))
        assert sptmod.rpc("enable_mod", name=name).succeeded
        assert_same_tree(files, _without_clones(game.tree()))
    for name in managed.values():
        assert sptmod.rpc("remove_mod", name=name).succeeded
    assert_same_tree(files.without(managed), _without_clones(game.tree()))


def _without_clones(tree: Tree) -> Tree:
    """Return ``tree`` without the history of mods that are git clones.

    The game loads none of it, so whether it goes with a disabled mod or stays
    is left open.
    """
    return Tree({path: entry for path, entry in tree.entries.items() if "/.git/" not in path})


def test_a_library_below_the_patchers_folder_is_adopted_like_any_mod(sptmod: Sptmod) -> None:
    """Set up with adoption where a mod has put a library below ``BepInEx/patchers``.

    The game loads patchers as it loads plugins, so the player has to be able
    to switch one off. It is adopted under its file name without being
    changed; disabling takes only that file away and enabling brings it back.
    The patcher SPT ships there is no mod and stays.
    """
    patcher = f"{PATCHERS_ROOT}/Prepatch.dll"
    sptmod.game.write({patcher: library("prepatch")})
    before = sptmod.game.tree()

    assert sptmod.rpc("init_game_dir", adopt=True).succeeded

    sptmod.check(before, [("Prepatch", "0.0.0", "installed")], exact_modes=True)
    assert sptmod.rpc("disable_mod", name="Prepatch").succeeded
    sptmod.check(before.without([patcher]), [("Prepatch", "0.0.0", "disabled")])
    assert sptmod.rpc("enable_mod", name="Prepatch").succeeded
    sptmod.check(before, [("Prepatch", "0.0.0", "enabled")], exact_modes=True)


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param("[user]\n\tname = Player\n\temail = player@example.invalid\n", id="only-an-identity"),
        pytest.param(
            "[core]\n\tautocrlf = true\n",
            id="line-ending-conversion",
        ),
        pytest.param(
            "[commit]\n\tgpgSign = true\n[gpg]\n\tprogram = false\n",
            id="signed-commits",
        ),
        pytest.param(
            "[core]\n\thooksPath = {home}/hooks\n",
            id="own-hooks",
        ),
        pytest.param(
            "[core]\n\texcludesFile = {home}/ignored\n",
            id="globally-ignored-files",
        ),
    ],
)
def test_global_git_settings_of_the_user_have_no_effect(
    tmp_path: Path, connect: Connect, environment: IsolatedEnvironment, settings: str
) -> None:
    """Set up, adopt, disable and enable for a user with global git settings.

    Those settings are for the user's own work; here they must neither stop an
    operation nor change a byte of a file.
    """
    game = build_game(tmp_path / "game", SPT_41)
    sptmod = connect(game)
    mod = server_mod("Realism", "2.1.0", files={"unix.txt": b"a\nb\n", "windows.txt": b"a\r\nb\r\n"})
    game.place(mod)
    before = game.tree()
    hook = environment.home / "hooks" / "pre-commit"
    hook.parent.mkdir()
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    (environment.home / "ignored").write_text("*.txt\n", encoding="utf-8")
    environment.write_git_config(settings.replace("{home}", str(environment.home)))

    setup = sptmod.rpc("init_game_dir", adopt=True)

    assert setup.succeeded, setup.describe()
    sptmod.check(before, [("Realism", "2.1.0", "installed")], exact_modes=True)
    assert sptmod.rpc("disable_mod", name="Realism").succeeded
    sptmod.check(before.without(mod.installed(game.layout)), [("Realism", "2.1.0", "disabled")])
    assert sptmod.rpc("enable_mod", name="Realism").succeeded
    sptmod.check(before, [("Realism", "2.1.0", "enabled")])

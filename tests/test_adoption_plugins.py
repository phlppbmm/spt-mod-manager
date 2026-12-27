"""What adopting a mod records from the plugin its DLL declares.

A client mod has no ``package.json``. Its DLL names identifier and version in
the plugin attribute, which the Forge knows as well, while the version resource
of the file is often a default nobody set.
"""

from pathlib import Path

import pytest

from assembly_builder import client_dll, server_dll
from game_sequences import MODS, PLUGINS, Files, package_json, write_files
from pe_builder import build_synthetic_exe
from sptmod.core import services

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)


def _recorded(root: Path, files: Files, target: str) -> tuple[str, str, str]:
    """Adopt ``target`` and return the name, version and GUID it is listed with."""
    write_files(root, files)
    services.adopt_mod(root, Path(target))
    (mod,) = services.list_mods(root)
    return mod.name, mod.version, mod.guid


MAIN = client_dll("com.acme.cool", "Cool", "6.0.2.0", file_version="1.0.0.0")
HELPER = client_dll("com.acme.helper", "Helper", "9.9.9")
FOLDER = f"{PLUGINS}/Cool"


@pytest.mark.parametrize(
    ("files", "target", "expected"),
    [
        pytest.param({f"{FOLDER}/Cool.dll": MAIN}, FOLDER, ("Cool", "6.0.2.0", "com.acme.cool"), id="plugin"),
        pytest.param(
            {f"{PLUGINS}/Cool.dll": MAIN}, f"{PLUGINS}/Cool.dll", ("Cool", "6.0.2.0", "com.acme.cool"), id="loose-dll"
        ),
        pytest.param(
            {f"{FOLDER}/Aid.dll": HELPER, f"{FOLDER}/Cool.dll": MAIN},
            FOLDER,
            ("Cool", "6.0.2.0", "com.acme.cool"),
            id="main-dll-before-helper",
        ),
        pytest.param(
            {f"{FOLDER}/Cool.dll": build_synthetic_exe("2.3.4"), f"{FOLDER}/Aid.dll": HELPER},
            FOLDER,
            ("Cool", "2.3.4", "com.acme.helper"),
            id="only-plugin-in-another-dll",
        ),
        pytest.param(
            {
                f"{FOLDER}/Cool.dll": build_synthetic_exe("2.3.4"),
                f"{FOLDER}/Aid.dll": HELPER,
                f"{FOLDER}/More.dll": client_dll("com.acme.more"),
            },
            FOLDER,
            ("Cool", "2.3.4", ""),
            id="two-plugins-in-other-dlls",
        ),
        pytest.param({f"{FOLDER}/Cool.dll": build_synthetic_exe("2.3.4")}, FOLDER, ("Cool", "2.3.4", ""), id="file"),
        pytest.param({f"{FOLDER}/Cool.dll": b"MZ"}, FOLDER, ("Cool", "0.0.0", ""), id="nothing-readable"),
        pytest.param({f"{FOLDER}/readme.txt": "no DLL"}, FOLDER, ("Cool", "0.0.0", ""), id="no-dll"),
    ],
)
def test_a_client_mod_is_recorded_as_its_plugin_says(
    link_game: Path, files: Files, target: str, expected: tuple[str, str, str]
) -> None:
    """The plugin attribute goes first, then the version of the file, then nothing.

    A GUID of another DLL counts only when it is the only one, because a
    second one leaves open which of them is the mod.
    """
    assert _recorded(link_game, files, target) == expected


@pytest.mark.parametrize(
    ("package", "expected"),
    [
        pytest.param(
            '{"name": "Named", "version": "3.1.0", "guid": "com.acme.package"}',
            ("Named", "3.1.0", "com.acme.package"),
            id="complete",
        ),
        pytest.param(package_json("Named", "3.1.0"), ("Named", "3.1.0", "com.acme.cool"), id="without-guid"),
        pytest.param(
            '{"name": "Named", "guid": "com.acme.package"}', ("Named", "6.0.2.0", "com.acme.package"), id="no-version"
        ),
        pytest.param('{"name": ', ("Cool", "6.0.2.0", "com.acme.cool"), id="malformed"),
    ],
)
def test_what_the_package_json_says_goes_before_the_dll(
    link_game: Path, package: str, expected: tuple[str, str, str]
) -> None:
    """The DLL only fills in what the ``package.json`` leaves open."""
    files: Files = {f"{MODS}/Cool/package.json": package, f"{MODS}/Cool/Cool.dll": MAIN}

    assert _recorded(link_game, files, f"{MODS}/Cool") == expected


def test_the_literals_of_a_server_dll_are_not_recorded(link_game: Path) -> None:
    """A literal that looks like an identifier is only a hint, so none is written down.

    What is recorded is taken for the mod's own word later.
    """
    files = {f"{MODS}/Cool/Cool.dll": server_dll(stored=["com.acme.server"])}

    assert _recorded(link_game, files, f"{MODS}/Cool") == ("Cool", "0.0.0", "")


def test_adopting_with_a_version_of_the_players_own_keeps_the_guid(link_game: Path) -> None:
    """A version given by hand wins over the DLL, and the identifier is still recorded."""
    write_files(link_game, {f"{FOLDER}/Cool.dll": MAIN})

    mod = services.adopt_mod(link_game, Path(FOLDER), "Mine", "7.0.0").mod

    assert (mod.name, mod.version, mod.guid) == ("Mine", "7.0.0", "com.acme.cool")

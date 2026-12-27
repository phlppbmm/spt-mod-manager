"""Server mods the server of SPT 5 would reject are not installed.

The server of SPT 5 loads no server mod at all when a single one declares a
range of SPT versions it is not in. The range is in the DLL, so it is known as
soon as the archive is there, whatever the Forge says about the mod. SPT 4
judges its mods one by one, and nothing changes in its folders.
"""

from pathlib import Path

import pytest

from assembly_builder import client_dll, ranged_dll
from game_sequences import Files, managed_files, mod_archive
from link_forge import LinkForge, plugin_files, server_files
from spt_installation import SERIES_4_1, SERIES_5_0, Series, build_installation, record_everything
from sptmod.core import services
from sptmod.core.errors import ConflictError

pytestmark = pytest.mark.timeout(90)

FOR_SPT4 = ranged_dll("~4.1.3")
FOR_SPT5 = ranged_dll("~5.0.0")
REFUSED = r"Cool\.dll.*~4\.1\.3.*5\.0\.0.*load none of the server mods"


def _set_up(root: Path, series: Series) -> Path:
    """Return a managed folder of ``series``."""
    build_installation(root, series)
    record_everything(root)
    return root


@pytest.fixture(name="game")
def fixture_game(tmp_path: Path) -> Path:
    """A managed folder of SPT 5.0.0 without mods."""
    return _set_up(tmp_path / "game", SERIES_5_0)


def _install(root: Path, files: Files, *, force: bool = False) -> services.InstallResult:
    """Install ``files`` from an archive."""
    archive = mod_archive(root.parent / "archives", "Cool", "1.0.0", files)
    return services.install_from_archive(root, archive, force=force)


def test_a_server_mod_for_spt4_is_refused_in_spt5(game: Path) -> None:
    """The message names the DLL, both versions and what the server would do; the folder stays as it was."""
    before = managed_files(game)

    with pytest.raises(ConflictError, match=REFUSED) as refusal:
        _install(game, server_files("Cool", FOR_SPT4))

    assert [(finding.kind, finding.severity) for finding in refusal.value.conflicts] == [("spt-version", "error")]
    assert managed_files(game) == before


def test_force_installs_it_with_the_same_warning(game: Path) -> None:
    """The player can insist, as with any other finding, and is told once more what it means."""
    result = _install(game, server_files("Cool", FOR_SPT4), force=True)

    (warning,) = result.warnings
    assert warning.severity == "warning"
    assert "load none of the server mods" in warning.message
    assert [mod.name for mod in services.list_mods(game)] == ["Cool"]


@pytest.mark.parametrize(
    ("files", "warnings"),
    [
        pytest.param(server_files("Cool", FOR_SPT5), [], id="fitting"),
        pytest.param(server_files("Cool", b"MZ"), [], id="unknown"),
        pytest.param(server_files("Cool", ranged_dll("~4.1.0 || ~5.0.0")), ["cannot check"], id="not-understood"),
        pytest.param(plugin_files("Cool", client_dll("com.acme.cool") + FOR_SPT4), [], id="client-mod"),
    ],
)
def test_a_mod_nothing_speaks_against_is_installed(game: Path, files: Files, warnings: list[str]) -> None:
    """Only a range that certainly excludes the installed SPT refuses a mod.

    One sptmod cannot judge is a warning, and the server never looks at client mods.
    """
    result = _install(game, files)

    assert [finding.message[: len("cannot check")] for finding in result.warnings] == warnings


def test_a_folder_of_spt4_takes_any_server_mod_without_a_word(tmp_path: Path) -> None:
    """The range in the DLL is not judged for SPT 4, not even as a warning."""
    root = _set_up(tmp_path / "game", SERIES_4_1)

    assert not _install(root, server_files("Cool", FOR_SPT5)).warnings


@pytest.mark.parametrize("is_dependency", [False, True], ids=["mod", "dependency"])
def test_a_mod_the_forge_calls_fitting_is_refused_just_the_same(
    game: Path, link_forge: LinkForge, is_dependency: bool
) -> None:
    """A mod from the Forge and one another mod needs are judged by their DLL."""
    cool = link_forge.list_mod(7, "Cool")
    link_forge.publish(cool, "1.0.0", server_files("Cool", FOR_SPT4), spt="^5.0.0")
    wanted = cool
    if is_dependency:
        wanted = link_forge.list_mod(8, "Needy", needs=[cool])
        link_forge.publish(wanted, "1.0.0", server_files("Needy", FOR_SPT5), spt="^5.0.0")
    link_forge.sync(game)

    with pytest.raises(ConflictError, match=REFUSED):
        link_forge.install(game, wanted)

    assert not services.list_mods(game)


def test_an_update_to_a_version_the_server_rejects_is_refused(game: Path, link_forge: LinkForge) -> None:
    """The installed version stays; with ``force`` the new one comes with a warning."""
    cool = link_forge.list_mod(7, "Cool")
    link_forge.publish(cool, "1.0.0", server_files("Cool", FOR_SPT5))
    link_forge.publish(cool, "2.0.0", server_files("Cool", FOR_SPT4))
    link_forge.sync(game)
    _install(game, server_files("Cool", FOR_SPT5))
    link_forge.link(game, "Cool", cool)
    before = managed_files(game)

    with pytest.raises(ConflictError, match=REFUSED):
        link_forge.update(game, "Cool")

    assert managed_files(game) == before
    result = link_forge.update(game, "Cool", force=True)
    assert (result.version, [finding.kind for finding in result.warnings]) == ("2.0.0", ["spt-version"])

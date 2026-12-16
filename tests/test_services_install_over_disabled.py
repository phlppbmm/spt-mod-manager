"""Installing a mod whose name a disabled mod has already.

A disabled mod has no files in the game folder, so nothing there stands in the
way. Its name does: two mods of one name are one mod to sptmod, and the one
installed last is the only one that can be enabled again. A fork the player
turned off would be gone, so installing over it needs ``force``.
"""

import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest
import respx

from fixture_types import ClientFactory, MakeArchive
from forge_install_env import dep_node, echo_dependencies, mock_download, package_archive, seed_target
from game_sequences import capture
from sptmod.core import services
from sptmod.core.errors import ConflictError
from sptmod.core.repo import Repo

_NAME = "Dep Mod"
_FORGE_ID = "202"
_FORK_FILE = "SPT/user/mods/DepFork/mine.js"

type InstallFromForge = Callable[[bool], None]


def _install_disabled(
    root: Path, make_archive: MakeArchive, name: str = _NAME, forge_id: str = ""
) -> None:
    """Install a mod with a file of its own from an archive and disable it."""
    package = json.dumps({"name": name, "version": "1.0.0", "author": "Me"})
    archive = make_archive({"SPT/user/mods/DepFork/package.json": package, _FORK_FILE: "my own work"}, "zip")
    services.install_from_archive(root, archive, forge_id=forge_id)
    services.disable_mod(root, name)


def _states(root: Path) -> dict[str, tuple[str, str]]:
    """Return the state and the Forge id of every mod the game folder knows."""
    return {mod.name: (mod.state, mod.forge_id) for mod in services.list_mods(root, include_all=True)}


@pytest.fixture(params=["as-a-dependency", "directly"])
def install_from_forge(
    request: pytest.FixtureRequest,
    clean_repo: Repo,
    client_factory: ClientFactory,
    respx_router: respx.MockRouter,
    db_path: Path,
    make_archive: MakeArchive,
) -> InstallFromForge:
    """Install the Forge's "Dep Mod" on request, with or without force, on both ways it gets installed.

    Either the player asks for it, or for a "Target Mod" that depends on it.
    """
    link, target_link = "https://dl.example/dep-mod.zip", "https://dl.example/target-mod.zip"
    size = mock_download(respx_router, link, package_archive(make_archive, "DepMod", _NAME, "1.0.0"))
    if request.param == "directly":
        wanted = _NAME
        echo_dependencies(respx_router, [])
        client = seed_target(
            client_factory,
            respx_router,
            db_path,
            mod_id=int(_FORGE_ID),
            name=_NAME,
            version="1.0.0",
            version_id=2020,
            link=link,
            content_length=size,
        )
    else:
        wanted = "Target Mod"
        echo_dependencies(
            respx_router,
            [
                dep_node(
                    mod_id=int(_FORGE_ID),
                    name=_NAME,
                    version="1.0.0",
                    version_id=2020,
                    link=link,
                    content_length=size,
                )
            ],
        )
        target = package_archive(make_archive, "TargetMod", wanted, "1.0.0")
        client = seed_target(
            client_factory,
            respx_router,
            db_path,
            mod_id=201,
            name=wanted,
            version="1.0.0",
            version_id=2010,
            link=target_link,
            content_length=mock_download(respx_router, target_link, target),
        )

    def _install(force: bool) -> None:
        services.install_mod(clean_repo.path, wanted, force=force, db_path=db_path, client=client)

    return _install


@pytest.mark.parametrize(
    ("name", "forge_id"),
    [
        pytest.param(_NAME, "", id="fork"),
        pytest.param("dep mod", "", id="fork-in-other-casing"),
        pytest.param(_NAME, "999", id="another-forge-mod"),
    ],
)
def test_a_forge_mod_does_not_replace_a_disabled_mod_of_its_name(
    clean_repo: Repo, make_archive: MakeArchive, install_from_forge: InstallFromForge, name: str, forge_id: str
) -> None:
    """The install is refused as for an active mod, and the disabled one can be enabled again.

    The refusal names the disabled mod and the way out, which is to enable and
    remove it first, and it comes before any file or mod changes. Were the
    Forge mod installed, the fork would be listed no more and its files would
    be out of the player's reach.
    """
    _install_disabled(clean_repo.path, make_archive, name, forge_id)
    before = capture(clean_repo.path)

    with pytest.raises(ConflictError) as refusal:
        install_from_forge(False)

    assert re.search(rf"{name}.*\benable\b.*\bremove\b", str(refusal.value))
    assert [finding.mod for finding in refusal.value.conflicts if finding.severity == "error"] == [name]
    assert not capture(clean_repo.path).differences(before)
    services.enable_mod(clean_repo.path, name)
    assert _states(clean_repo.path) == {name: ("enabled", forge_id)}
    assert (clean_repo.path / _FORK_FILE).read_text(encoding="utf-8") == "my own work"


@pytest.mark.parametrize("install_from_forge", ["directly"], indirect=True)
def test_force_installs_over_a_disabled_fork(
    clean_repo: Repo, make_archive: MakeArchive, install_from_forge: InstallFromForge
) -> None:
    """A player who insists on this very mod gets it, as with every other conflict."""
    _install_disabled(clean_repo.path, make_archive)

    install_from_forge(True)

    assert _states(clean_repo.path)[_NAME] == ("installed", _FORGE_ID)


@pytest.mark.parametrize("install_from_forge", ["as-a-dependency"], indirect=True)
def test_force_never_lets_a_dependency_replace_a_disabled_fork(
    clean_repo: Repo, make_archive: MakeArchive, install_from_forge: InstallFromForge
) -> None:
    """Insisting on one mod says nothing about the fork of another, which can still be enabled."""
    _install_disabled(clean_repo.path, make_archive)
    before = capture(clean_repo.path)

    with pytest.raises(ConflictError, match=_NAME):
        install_from_forge(True)

    assert not capture(clean_repo.path).differences(before)
    services.enable_mod(clean_repo.path, _NAME)
    assert _states(clean_repo.path) == {_NAME: ("enabled", "")}
    assert (clean_repo.path / _FORK_FILE).read_text(encoding="utf-8") == "my own work"


def test_a_disabled_mod_is_installed_again_from_the_forge(
    clean_repo: Repo, make_archive: MakeArchive, install_from_forge: InstallFromForge
) -> None:
    """The disabled mod has the same Forge id, so it is that mod and nothing is lost."""
    _install_disabled(clean_repo.path, make_archive, forge_id=_FORGE_ID)

    install_from_forge(False)

    assert _states(clean_repo.path)[_NAME] == ("installed", _FORGE_ID)


def test_a_removed_fork_does_not_stand_in_the_way(
    clean_repo: Repo, make_archive: MakeArchive, install_from_forge: InstallFromForge
) -> None:
    """The player gave the fork up, so its name is free again."""
    _install_disabled(clean_repo.path, make_archive)
    services.enable_mod(clean_repo.path, _NAME)
    services.remove_mod(clean_repo.path, _NAME)

    install_from_forge(False)

    assert _states(clean_repo.path)[_NAME] == ("installed", _FORGE_ID)


@pytest.mark.parametrize(
    "forge_id", [pytest.param("", id="fork"), pytest.param(_FORGE_ID, id="forge-mod")]
)
def test_an_archive_of_the_player_installs_over_a_disabled_mod(
    clean_repo: Repo, make_archive: MakeArchive, forge_id: str
) -> None:
    """The player picked this very file to take the place of the mod they turned off."""
    _install_disabled(clean_repo.path, make_archive, forge_id=forge_id)

    services.install_from_archive(clean_repo.path, package_archive(make_archive, "DepMod", _NAME, "2.0.0"))

    assert _states(clean_repo.path) == {_NAME: ("installed", "")}

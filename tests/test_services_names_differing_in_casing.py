"""Two mods whose names differ only in casing.

Such a pair comes about when the player turns their "Dep Mod" off and installs
an archive whose mod is called "dep mod". Names are matched in any casing, so
only the exact spelling tells the two apart, and every operation and the mod
list have to go by it: otherwise one of them can be neither used nor removed.
"""

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import respx

from fixture_types import ClientFactory, MakeArchive
from fixtures_forge import seed_catalog
from forge_json import (
    current_version_json,
    mod_json_with_versions,
    recommended_version_json,
    success_envelope,
    updates_payload,
)
from game_sequences import GameState, capture
from localsource_builds import write_build
from sptmod.core import services
from sptmod.core.errors import AmbiguousModError, ModNotFoundError
from sptmod.core.forge.client import ForgeClient
from sptmod.core.repo import Repo

_VERSIONS = {"Dep Mod": "1.0.0", "dep mod": "2.0.0"}
_FILES = {"Dep Mod": "SPT/user/mods/First/package.json", "dep mod": "SPT/user/mods/Second/package.json"}

PAIR = pytest.mark.parametrize(("name", "other"), [("Dep Mod", "dep mod"), ("dep mod", "Dep Mod")])


@pytest.fixture
def game(clean_repo: Repo, make_archive: MakeArchive) -> Path:
    """A game folder in which "Dep Mod" is disabled and "dep mod" installed, neither from the Forge."""
    root = clean_repo.path
    for name, file in _FILES.items():
        package = json.dumps({"name": name, "version": _VERSIONS[name], "author": "Me"})
        services.install_from_archive(root, make_archive({file: package}, "zip"))
        if name == "Dep Mod":
            services.disable_mod(root, name)
    return root


def _states(root: Path) -> dict[str, str]:
    """Return the state of each of the two mods."""
    return {mod.name: mod.state for mod in services.list_mods(root, include_all=True)}


def _only_active(root: Path, name: str, other: str) -> None:
    """Turn ``other`` off where it is on and ``name`` on where it is off."""
    services.disable_mod(root, other)
    services.enable_mod(root, name)


@PAIR
def test_each_of_the_two_is_enabled_and_disabled_by_its_exact_name(game: Path, name: str, other: str) -> None:
    """The other one keeps its state, and only the files of the named one come and go."""
    _only_active(game, name, other)

    states = _states(game)
    assert states[name] in ("installed", "enabled")
    assert states[other] == "disabled"
    assert (game / _FILES[name]).is_file()
    assert not (game / _FILES[other]).exists()

    services.disable_mod(game, name)

    assert _states(game) == {name: "disabled", other: "disabled"}
    assert not (game / _FILES[name]).exists()


@PAIR
def test_one_is_removed_by_its_exact_name_and_the_other_stays_usable(game: Path, name: str, other: str) -> None:
    """The player cleans the pair up; the mod they keep still comes back with its files."""
    _only_active(game, name, other)

    services.remove_mod(game, name)
    services.enable_mod(game, other)

    assert _states(game) == {name: "removed", other: "enabled"}
    assert (game / _FILES[other]).is_file()
    assert not (game / _FILES[name]).exists()


def _check_updates(root: Path, name: str, client: ForgeClient) -> object:
    """Ask for updates of the one mod ``name``."""
    return services.check_updates(root, [name], client=client)


def _update(root: Path, name: str, client: ForgeClient) -> object:
    """Update the mod ``name``."""
    return services.update_mod(root, name, client=client)


def _update_by_name(root: Path, name: str, client: ForgeClient) -> str:
    """Update the mod ``name`` and return the name of the mod that was looked at."""
    return services.update_mod(root, name, client=client).name


def _remove_by_name(root: Path, name: str, client: ForgeClient) -> str:
    """Remove the mod ``name`` and return the name of the mod that went."""
    del client
    return services.remove_mod(root, name).name


def _disable_by_name(root: Path, name: str, client: ForgeClient) -> str:
    """Disable the mod ``name`` and return the name of the mod it was about."""
    del client
    return services.disable_mod(root, name).name


def _remove(root: Path, name: str, client: ForgeClient) -> object:
    """Remove the mod ``name``; nothing is asked of the Forge for that."""
    del client
    return services.remove_mod(root, name)


@pytest.mark.parametrize("operation", [_remove, _update, _check_updates], ids=["remove", "update", "check-updates"])
def test_the_disabled_one_never_stands_for_the_active_one(
    game: Path, client_factory: ClientFactory, operation: Callable[[Path, str, ForgeClient], object]
) -> None:
    """These take active mods only, and "Dep Mod" names the disabled one exactly.

    Taking the active "dep mod" for it would change a mod nobody asked about.
    """
    before = capture(game)

    with pytest.raises(ModNotFoundError):
        operation(game, "Dep Mod", client_factory())

    assert not capture(game).differences(before)


def test_disabling_the_disabled_one_never_takes_the_active_one(game: Path) -> None:
    """"Dep Mod" is off already, which is what the answer is about; "dep mod" stays on."""
    before = capture(game)

    result = services.disable_mod(game, "Dep Mod")

    assert (result.name, result.state, result.commit) == ("Dep Mod", "disabled", "")
    assert not capture(game).differences(before)


@pytest.mark.parametrize(
    ("operation", "state"),
    [
        pytest.param(_remove_by_name, "removed", id="remove"),
        pytest.param(_disable_by_name, "disabled", id="disable"),
        pytest.param(_update_by_name, "enabled", id="update"),
    ],
)
@PAIR
def test_the_name_of_a_removed_mod_stands_for_the_installed_one(
    game: Path,
    client_factory: ClientFactory,
    name: str,
    other: str,
    operation: Callable[[Path, str, ForgeClient], str],
    state: str,
) -> None:
    """A removed mod is gone, so its spelling is just another casing of the mod that is there.

    Were the exact spelling of the removed one to win, the player would be told
    that the mod they see in their list is not installed.
    """
    _only_active(game, name, other)
    services.remove_mod(game, name)
    services.enable_mod(game, other)

    assert operation(game, name, client_factory()) == other

    assert _states(game) == {name: "removed", other: state}


def test_the_name_of_a_mod_that_is_only_removed_finds_nothing_to_change(
    game: Path, client_factory: ClientFactory
) -> None:
    """With both gone, removing and updating know no such mod, and disabling says it is removed."""
    services.remove_mod(game, "dep mod")
    services.enable_mod(game, "Dep Mod")
    services.remove_mod(game, "Dep Mod")
    before = capture(game)

    for operation in (_remove, _update, _check_updates):
        with pytest.raises(ModNotFoundError):
            operation(game, "Dep Mod", client_factory())
    disabled = services.disable_mod(game, "Dep Mod")

    assert (disabled.name, disabled.state, disabled.commit) == ("Dep Mod", "removed", "")
    assert "already removed" in disabled.notice
    assert not capture(game).differences(before)


@PAIR
def test_a_mod_set_brings_back_which_of_the_two_was_active(
    game: Path, mod_set_store: Path, name: str, other: str
) -> None:
    """A set saved with one of the two on finds nothing to do, and undoes turning them around.

    Were the names compared in any casing, both entries of the set would mean
    the same mod, and applying it would leave the player with the wrong one.
    """
    _only_active(game, name, other)
    services.save_mod_set(game, "Mine", store_path=mod_set_store)

    plan = services.plan_mod_set(game, "Mine", store_path=mod_set_store)
    assert (plan.enable, plan.disable, plan.missing, plan.different) == ([], [], [], [])
    assert sorted(plan.unchanged) == sorted([name, other])

    _only_active(game, other, name)
    services.apply_mod_set(game, "Mine", store_path=mod_set_store)

    assert _states(game) == {name: "enabled", other: "disabled"}
    assert (game / _FILES[name]).is_file()
    assert not (game / _FILES[other]).exists()


@pytest.mark.parametrize("operation", [services.enable_mod, services.disable_mod], ids=["enable", "disable"])
def test_a_spelling_that_is_neither_name_stays_ambiguous(
    game: Path, operation: Callable[[Path, str], services.ToggleResult]
) -> None:
    """The refusal lists both names, so the player can pick one, and changes nothing."""
    before = capture(game)

    with pytest.raises(AmbiguousModError) as refusal:
        operation(game, "DEP MOD")

    assert set(refusal.value.candidates) == {"Dep Mod", "dep mod"}
    assert not capture(game).differences(before)


@pytest.mark.parametrize(
    ("cached", "active", "cached_row", "local_rows"),
    [
        pytest.param("", "dep mod", None, {"Dep Mod", "dep mod"}, id="no-cached-row"),
        pytest.param("Dep Mod", "dep mod", ("available", None), {"dep mod"}, id="exact-spelling-disabled"),
        pytest.param("Dep Mod", "Dep Mod", ("installed", "1.0.0"), {"dep mod"}, id="exact-spelling-active"),
        pytest.param("DEP MOD", "dep mod", ("installed", "2.0.0"), {"Dep Mod"}, id="neither-spelling-second-active"),
        pytest.param("DEP MOD", "Dep Mod", ("installed", "1.0.0"), {"dep mod"}, id="neither-spelling-first-active"),
    ],
)
def test_each_of_the_two_has_a_row_of_its_own(
    game: Path,
    db_path: Path,
    cached: str,
    active: str,
    cached_row: tuple[str, str | None] | None,
    local_rows: set[str],
) -> None:
    """A cached row stands for one of the two, and the other one gets a local row.

    The exact spelling decides, then which one is active. A disabled mod leaves
    its cached row as ``available``, as every disabled mod does. Without a row
    of its own the player could not reach a mod in the app.
    """
    _only_active(game, active, next(name for name in _FILES if name != active))
    if cached:
        seed_catalog(db_path, [mod_json_with_versions(mod_id=11, name=cached, constraints=["~4.1.0"])])

    entries = services.browse_catalog(game, db_path=db_path)

    assert [(entry.state, entry.installed_version) for entry in entries if not entry.local] == (
        [cached_row] if cached_row else []
    )
    assert sorted((entry.mod.name, entry.installed_version) for entry in entries if entry.local) == sorted(
        (name, _VERSIONS[name]) for name in local_rows
    )
    assert len({entry.mod.id for entry in entries}) == 2


TAKE_OUT = pytest.mark.parametrize(
    "take_out", [services.disable_mod, services.remove_mod], ids=["disabled", "removed"]
)


def _install_dep_mod_beside(root: Path, make_archive: MakeArchive) -> None:
    """Add "Dep Mod" to a game folder with an active "dep mod", so that both are active."""
    services.disable_mod(root, "dep mod")
    package = json.dumps({"name": "Dep Mod", "version": "1.0.0", "author": "Me"})
    services.install_from_archive(root, make_archive({_FILES["Dep Mod"]: package}, "zip"))
    services.enable_mod(root, "dep mod")
    assert _states(root) == {"Dep Mod": "installed", "dep mod": "enabled"}


@TAKE_OUT
def test_an_update_never_goes_to_the_other_one_when_its_mod_is_taken_out_meanwhile(
    clean_repo: Repo,
    client_factory: ClientFactory,
    respx_router: respx.MockRouter,
    make_archive: MakeArchive,
    take_out: Callable[[Path, str], object],
) -> None:
    """"dep mod" is turned off or removed while its update is still downloading.

    Nothing is left to update then. "Dep Mod" has the same name but for the
    casing, and the download must not be written over it.
    """
    root = clean_repo.path
    old, new = (
        make_archive({_FILES["dep mod"]: json.dumps({"name": "dep mod", "version": version, "author": "Me"})}, "zip")
        for version in ("2.0.0", "3.0.0")
    )
    services.install_from_archive(root, old, forge_id="12", forge_version_id="120")
    _install_dep_mod_beside(root, make_archive)
    link = "https://dl.example/dep-mod-3.0.0.zip"
    update = {
        "current_version": current_version_json(version_id=120, mod_id=12, name="dep mod", version="2.0.0"),
        "recommended_version": recommended_version_json(
            version_id=121, version="3.0.0", link=link, content_length=new.stat().st_size, spt_version="4.1.0"
        ),
        "update_reason": "newer version available",
    }
    respx_router.get("/mods/updates").mock(
        return_value=httpx.Response(200, json=success_envelope(updates_payload("4.1.0", updates=[update])))
    )
    taken_out: list[GameState] = []

    def _download(request: httpx.Request) -> httpx.Response:
        """Serve the new version, but only after the player has taken the mod out."""
        del request
        take_out(root, "dep mod")
        taken_out.append(capture(root))
        return httpx.Response(200, content=new.read_bytes())

    respx_router.get(link).mock(side_effect=_download)

    with pytest.raises(ModNotFoundError):
        services.update_mod(root, "dep mod", client=client_factory())

    assert [capture(root).differences(state) for state in taken_out] == [[]]
    assert _states(root)["Dep Mod"] == "installed"


@TAKE_OUT
def test_a_local_build_never_replaces_the_other_one_when_its_mod_is_taken_out_meanwhile(
    clean_repo: Repo,
    local_source_store: Path,
    tmp_path: Path,
    make_archive: MakeArchive,
    take_out: Callable[[Path, str], object],
) -> None:
    """"dep mod" is turned off or removed while a newer build of it is being unpacked.

    The build was to replace that mod. "Dep Mod" comes from elsewhere and must
    not be taken out in its place.
    """
    root = clean_repo.path
    folder = tmp_path / "project"
    folder.mkdir()
    services.add_local_source(root, folder, store_path=local_source_store)
    write_build(folder, "dep-mod.zip", mod_name="dep mod", version="2.0.0")
    services.install_local_source(root, folder, "dep mod", store_path=local_source_store)
    _install_dep_mod_beside(root, make_archive)
    write_build(folder, "dep-mod.zip", mod_name="dep mod", version="3.0.0")
    taken_out: list[GameState] = []

    def _take_out_while_unpacking(step: str, percent: int, message: str) -> None:
        """Take the mod out as soon as the build is being unpacked."""
        del percent, message
        if step == "extract":
            take_out(root, "dep mod")
            taken_out.append(capture(root))

    with pytest.raises(ModNotFoundError):
        services.install_local_source(
            root, folder, "dep mod", _take_out_while_unpacking, store_path=local_source_store
        )

    assert [capture(root).differences(state) for state in taken_out] == [[]]
    assert _states(root)["Dep Mod"] == "installed"

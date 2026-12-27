"""The commands ``links``, ``link`` and ``unlink``, and the RPC calls behind the app."""

from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from assembly_builder import client_dll
from conftest import invoke_rpc
from fixture_types import JsonDict
from link_forge import LinkForge, adopt, links, plugin_files
from sptmod.cli import app
from sptmod.core import services

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)


def _run(*arguments: str, answer: str = "") -> Result:
    """Run the command line in the current folder, wide enough for every table."""
    return CliRunner().invoke(app, list(arguments), input=answer, env={"COLUMNS": "250"})


@pytest.fixture
def game(link_game: Path, link_forge: LinkForge, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder with one clear mod, one almost equal by name, one with two candidates and an unknown one."""
    clear = link_forge.list_mod(1, "Clear", guid="com.acme.clear", author="Ada")
    link_forge.publish(clear, "2.0.0")
    link_forge.list_mod(2, "Nearly Equal")
    link_forge.list_mod(3, "Twin")
    link_forge.list_mod(4, "Twin")
    link_forge.sync(link_game)
    adopt(link_game, plugin_files("Clear", client_dll("com.acme.clear", "Clear", "1.0.0")))
    for name in ("NearlyEqual", "Twin", "Homemade"):
        adopt(link_game, plugin_files(name, b"MZ"))
    monkeypatch.chdir(link_game)
    return link_game


UNLINKED = {"Clear": "", "NearlyEqual": "", "Twin": "", "Homemade": ""}


def _rows(output: str) -> list[list[str]]:
    """Return the cells of every row of the printed table, without its heading."""
    rows = [[cell.strip() for cell in line.strip("│").split("│")] for line in output.splitlines() if "│" in line]
    return [row for row in rows if len(row) > 1]


@pytest.mark.usefixtures("game")
def test_links_shows_every_suggestion() -> None:
    """One row per candidate, with the reason, the ID to pass on and whether it is clear."""
    result = _run("links")

    assert result.exit_code == 0
    assert _rows(result.output) == [
        ["Clear", "1.0.0", "Clear", "Ada", "2.0.0", "same identifier", "1", "yes"],
        ["NearlyEqual", "0.0.0", "Nearly Equal", "", "", "similar name", "2", "no"],
        ["Twin", "0.0.0", "Twin", "", "", "similar name", "3", "no"],
        ["Twin", "0.0.0", "Twin", "", "", "similar name", "4", "no"],
    ]


@pytest.mark.parametrize(
    ("arguments", "linked"),
    [
        pytest.param(["link", "Clear"], {"Clear": "1"}, id="only-candidate"),
        pytest.param(["link", "nearlyequal"], {"NearlyEqual": "2"}, id="other-casing"),
        pytest.param(["link", "Twin", "4"], {"Twin": "4"}, id="named-id"),
        pytest.param(["link", "Homemade", "2"], {"Homemade": "2"}, id="not-suggested"),
        pytest.param(["link", "--all", "--yes"], {"Clear": "1"}, id="all"),
    ],
)
def test_link_records_what_was_named(game: Path, arguments: list[str], linked: dict[str, str]) -> None:
    """A single candidate needs no ID, and ``--all`` takes nothing but the clear ones."""
    result = _run(*arguments)

    ((name, forge_id),) = linked.items()
    assert result.exit_code == 0, result.output
    assert f"linked {name} to Forge mod {forge_id}" in result.output
    assert links(game) == {**UNLINKED, **linked}


@pytest.mark.parametrize(("answer", "is_linked"), [("y\n", True), ("n\n", False), ("", False)])
def test_link_all_asks_first(game: Path, answer: str, is_linked: bool) -> None:
    """The table is shown before the question, and without a yes nothing is linked."""
    result = _run("link", "--all", answer=answer)

    assert result.exit_code == 0
    assert [row[0] for row in _rows(result.output)] == ["Clear"]
    assert ("cancelled" in result.output) != is_linked
    assert links(game) == {**UNLINKED, "Clear": "1" if is_linked else ""}


@pytest.mark.parametrize(
    ("arguments", "exit_code", "message"),
    [
        pytest.param(["link"], 2, "pass either a mod name or --all", id="neither-name-nor-all"),
        pytest.param(["link", "Clear", "--all"], 2, "pass either a mod name or --all", id="name-and-all"),
        pytest.param(["link", "Twin"], 1, "Twin could be several mods of the Forge", id="several-candidates"),
        pytest.param(["link", "Homemade"], 1, "there is no suggestion for Homemade", id="no-candidate"),
        pytest.param(["link", "Clear", "999"], 1, "999 is not in the mod catalog", id="unknown-forge-id"),
        pytest.param(["link", "Nobody", "1"], 11, "Nobody", id="unknown-mod"),
        pytest.param(["unlink", "Nobody"], 11, "Nobody", id="unlink-unknown-mod"),
    ],
)
def test_a_refused_command_links_nothing(game: Path, arguments: list[str], exit_code: int, message: str) -> None:
    """Every refusal says why and ends with an exit code of its own kind."""
    result = _run(*arguments)

    assert result.exit_code == exit_code
    assert message in " ".join(result.output.replace("│", " ").split())
    assert links(game) == UNLINKED


@pytest.mark.usefixtures("game")
def test_several_candidates_are_shown_with_the_command_to_pick_one() -> None:
    """The player sees the IDs and how to pass one."""
    result = _run("link", "Twin")

    assert [row[6] for row in _rows(result.output)] == ["3", "4"]
    assert 'sptmod link "Twin" FORGE_ID' in result.output


def test_the_exact_spelling_goes_before_another_casing(
    link_game: Path, link_forge: LinkForge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of two mods that differ in casing the one spelled like the request is linked."""
    link_forge.list_mod(1, "Cool")
    link_forge.sync(link_game)
    adopt(link_game, plugin_files("One", b"MZ"), "COOL")
    adopt(link_game, plugin_files("Two", b"MZ"), "Cool!")
    monkeypatch.chdir(link_game)

    assert _run("link", "Cool!").exit_code == 0

    assert links(link_game) == {"COOL": "", "Cool!": "1"}


@pytest.mark.parametrize("is_linked", [True, False], ids=["linked", "never-linked"])
def test_unlink_stops_the_suggestion(game: Path, is_linked: bool) -> None:
    """After taking a link away, or declining one, the mod is not listed any more."""
    if is_linked:
        assert _run("link", "Clear").exit_code == 0

    result = _run("unlink", "clear")

    assert result.exit_code == 0
    assert "Clear is not linked to the Forge and gets no updates" in result.output
    assert "Clear" not in {row[0] for row in _rows(_run("links").output)}
    assert links(game) == UNLINKED


@pytest.mark.parametrize(
    ("arguments", "message"),
    [(["links"], "no suggestions"), (["link", "--all"], "no mod has a clear suggestion, see: sptmod links")],
    ids=["links", "link-all"],
)
@pytest.mark.parametrize("has_catalog", [True, False], ids=["nothing-fits", "no-catalog"])
def test_nothing_to_suggest_is_no_error(
    link_game: Path, link_forge: LinkForge, monkeypatch: pytest.MonkeyPatch,
    arguments: list[str], message: str, has_catalog: bool,
) -> None:
    """Without a mod list the notice says so; with one there is simply no suggestion."""
    if has_catalog:
        link_forge.list_mod(1, "Unrelated")
        link_forge.sync(link_game)
    adopt(link_game, plugin_files("Homemade", b"MZ"))
    monkeypatch.chdir(link_game)

    result = _run(*arguments)

    assert result.exit_code == 0
    assert (message if has_catalog else "sync the catalog") in result.output


def test_linking_by_name_without_a_catalog_is_refused_with_the_reason(
    link_game: Path, link_forge: LinkForge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command cannot guess then, and names the mod list as the reason."""
    del link_forge
    adopt(link_game, plugin_files("Homemade", b"MZ"))
    monkeypatch.chdir(link_game)

    result = _run("link", "Homemade")

    assert result.exit_code == 1
    assert "Connect to the internet and sync the catalog" in result.output


def test_the_app_links_and_unlinks(game: Path) -> None:
    """Both RPC calls answer with the mods as they are afterwards."""
    wanted: list[JsonDict] = [{"name": "Clear", "mod_id": 1}, {"name": "Twin", "mod_id": 4}]

    _, linked = invoke_rpc("link_mods", {"path": str(game), "links": wanted})
    recorded = links(game)
    _, unlinked = invoke_rpc("unlink_mod", {"path": str(game), "name": "Twin"})

    assert [(mod["name"], mod["forge_id"]) for mod in linked[-1]["data"]] == [("Clear", "1"), ("Twin", "4")]
    assert recorded == {**UNLINKED, "Clear": "1", "Twin": "4"}
    assert (unlinked[-1]["data"]["name"], unlinked[-1]["data"]["forge_id"]) == ("Twin", "")
    assert links(game) == {**UNLINKED, "Clear": "1"}


@pytest.mark.parametrize(
    ("function", "request_fields", "code"),
    [
        pytest.param("link_mods", {"links": [{"name": "Clear", "mod_id": 999}]}, "NO_COMPATIBLE_VERSION", id="id"),
        pytest.param("link_mods", {"links": [{"name": "Nobody", "mod_id": 1}]}, "MOD_NOT_FOUND", id="mod"),
        pytest.param(
            "link_mods",
            {"links": [{"name": "Clear", "mod_id": 1}, {"name": "Twin", "mod_id": 1}]},
            "CONFLICT",
            id="no-halves",
        ),
        pytest.param("unlink_mod", {"name": "Nobody"}, "MOD_NOT_FOUND", id="unlink-mod"),
    ],
)
def test_the_app_is_told_why_a_link_is_refused(
    game: Path, function: str, request_fields: JsonDict, code: str
) -> None:
    """Every refusal has a code of its own, and nothing is linked."""
    exit_code, lines = invoke_rpc(function, {"path": str(game), **request_fields})

    assert exit_code != 0
    assert lines[-1]["data"]["code"] == code
    assert links(game) == UNLINKED


@pytest.mark.parametrize(
    ("function", "request_fields"),
    [("suggest_links", {}), ("link_mods", {"links": []}), ("unlink_mod", {"name": "Any"})],
    ids=["suggest_links", "link_mods", "unlink_mod"],
)
def test_a_folder_without_the_game_is_refused(tmp_path: Path, function: str, request_fields: JsonDict) -> None:
    """All three calls say that the folder is none of SPT's."""
    exit_code, lines = invoke_rpc(function, {"path": str(tmp_path), **request_fields})

    assert exit_code != 0
    assert lines[-1]["data"]["code"] == "NOT_A_GAME_DIR"


def test_an_unopenable_catalog_has_its_own_code(link_game: Path, link_forge: LinkForge) -> None:
    """The app can tell a broken mod list from a wrong link."""
    adopt(link_game, plugin_files("Homemade", b"MZ"))
    link_forge.db_path.mkdir()

    _, lines = invoke_rpc("link_mods", {"path": str(link_game), "links": [{"name": "Homemade", "mod_id": 1}]})

    assert lines[-1]["data"]["code"] == "CATALOG_UNAVAILABLE"
    assert not services.suggest_links(link_game, db_path=link_forge.db_path).suggestions

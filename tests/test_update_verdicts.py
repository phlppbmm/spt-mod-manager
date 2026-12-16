"""Updating one mod heeds the mods that stand in the way of its new version.

The Forge judges the mods of one query against each other: a newer version is
blocked when another mod of the query depends on the old one. Asking about the
mod to update alone hides that mod, so the update went through although the
check had just called it blocked.
"""

from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from conftest import clean_repo_at, invoke_rpc
from fixture_types import ClientFactory
from forge_json import current_version_json, recommended_version_json, success_envelope
from game_sequences import MODS, SPT_VERSION, capture, mod_archive
from sptmod.cli import app
from sptmod.core import services
from sptmod.core.forge.client import ForgeClient

LINK = "https://dl.example/Library-2.0.0.zip"
LIBRARY, DEPENDENT, PAUSED = "10:1.0.0", "20:3.1.0", "30:1.0.0"


class JudgingForge:
    """A Forge that blocks the new Library while the mod depending on the old one is asked about.

    ``queries`` holds the mods of every question it was asked.
    """

    def __init__(self, router: respx.MockRouter, archive: Path) -> None:
        """Offer ``archive`` as the new version of Library."""
        self.queries: list[set[str]] = []
        self._size = len(archive.read_bytes())
        router.get("/mods/updates").mock(side_effect=self._judge)
        self.download = router.get(LINK).mock(return_value=httpx.Response(200, content=archive.read_bytes()))

    def _judge(self, request: httpx.Request) -> httpx.Response:
        """Answer one question the way the Forge does."""
        asked = set(request.url.params["mods"].split(","))
        self.queries.append(asked)
        current = current_version_json(version_id=100, mod_id=10, name="Library", version="1.0.0")
        blocked = {
            "current_version": current,
            "latest_version": {"id": 200, "version": "2.0.0", "spt_versions": [SPT_VERSION]},
            "block_reason": "Another mod needs the installed version.",
            "blocking_mods": [
                {
                    "mod_id": 20,
                    "mod_guid": None,
                    "mod_name": "Dependent",
                    "current_version": "3.1.0",
                    "constraint": "<2.0.0",
                    "incompatible_with": "2.0.0",
                }
            ],
        }
        available = {
            "current_version": current,
            "recommended_version": recommended_version_json(
                version_id=200, version="2.0.0", link=LINK, content_length=self._size, spt_version=SPT_VERSION
            ),
            "update_reason": "newer version available",
        }
        is_blocked = DEPENDENT in asked
        data = {
            "spt_version": SPT_VERSION,
            "updates": [] if is_blocked else [available],
            "blocked_updates": [blocked] if is_blocked else [],
            "up_to_date": [],
            "incompatible_with_spt": [],
        }
        return httpx.Response(200, json=success_envelope(data))


@pytest.fixture
def forge(respx_router: respx.MockRouter, tmp_path: Path) -> JudgingForge:
    """The judging Forge, offering Library 2.0.0."""
    archive = mod_archive(tmp_path / "offered", "Library", "2.0.0", {f"{MODS}/Library/lib.js": "2"})
    return JudgingForge(respx_router, archive)


@pytest.fixture
def game(fake_game_dir: Path, tmp_path: Path) -> Path:
    """A game folder with Library, a mod depending on it, a disabled one and one no Forge knows."""
    clean_repo_at(fake_game_dir)
    for name, version, forge_id in (
        ("Library", "1.0.0", "10"),
        ("Dependent", "3.1.0", "20"),
        ("Paused", "1.0.0", "30"),
        ("Homemade", "1.0.0", ""),
    ):
        archive = mod_archive(tmp_path / "installed", name, version, {f"{MODS}/{name}/lib.js": "1"})
        services.install_from_archive(fake_game_dir, archive, forge_id=forge_id)
    services.disable_mod(fake_game_dir, "Paused")
    return fake_game_dir


@pytest.mark.parametrize("force", [False, True], ids=["plain", "forced"])
def test_a_blocked_update_changes_nothing_and_names_the_mod_in_the_way(
    game: Path, forge: JudgingForge, client: ForgeClient, db_path: Path, force: bool
) -> None:
    """The update gives the verdict of the check, with the mod it comes from.

    Nothing is downloaded and the folder stays as it is. Force is about
    conflicts in the folder; a version the Forge does not offer is not there to
    be forced.
    """
    before = capture(game)
    (verdict,) = services.check_updates(game, db_path=db_path, client=client).blocked

    result = services.update_mod(game, "Library", force=force, db_path=db_path, client=client)

    assert verdict.blocking_mods == ["Dependent"]
    assert (result.version, result.commit, result.files) == ("", "", [])
    assert result.previous_version == "1.0.0"
    assert verdict.new_version in result.notice
    assert verdict.reason in result.notice
    assert "Dependent" in result.notice
    assert forge.download.call_count == 0
    assert not capture(game).differences(before)


def test_the_forge_is_asked_about_every_active_mod_it_knows(
    game: Path, forge: JudgingForge, client: ForgeClient, db_path: Path
) -> None:
    """Whether checking or updating one mod, all active ones are part of the question.

    A disabled mod blocks nothing, and one without a Forge ID is nothing the
    Forge could judge. The answer still speaks of the mod asked for only.
    """
    report = services.check_updates(game, ["Library"], db_path=db_path, client=client)
    services.update_mod(game, "Library", db_path=db_path, client=client)

    assert PAUSED not in forge.queries[0]
    assert forge.queries == [{LIBRARY, DEPENDENT}] * 2
    assert [entry.name for entry in report.blocked] == ["Library"]
    assert (report.available, report.up_to_date, report.incompatible) == ([], [], [])


def test_the_update_goes_through_once_the_mod_in_the_way_is_disabled(
    game: Path, forge: JudgingForge, client: ForgeClient, db_path: Path
) -> None:
    """The verdict is asked for anew each time, so taking the mod out helps."""
    services.disable_mod(game, "Dependent")

    result = services.update_mod(game, "Library", db_path=db_path, client=client)

    assert result.version == "2.0.0"
    assert (game / MODS / "Library/lib.js").read_bytes() == b"2"
    assert forge.queries == [{LIBRARY}]


@pytest.mark.usefixtures("forge")
def test_the_app_is_told_which_mod_is_in_the_way(game: Path, db_path: Path) -> None:
    """The desktop app gets the same notice, as a result and not as an error."""
    exit_code, lines = invoke_rpc("update_mod", {"path": str(game), "name": "Library", "db_path": str(db_path)})

    assert exit_code == 0
    assert "Dependent" in lines[-1]["data"]["notice"]


def test_the_command_shows_the_mod_in_the_way_and_updates_nothing(
    game: Path, forge: JudgingForge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``sptmod update Library`` ends with the blocked entry of the check."""
    monkeypatch.chdir(game)
    before = capture(game)

    result = CliRunner().invoke(app, ["update", "Library", "--yes"], env={"COLUMNS": "200"})

    assert result.exit_code == 0
    assert "Dependent" in result.output
    assert forge.download.call_count == 0
    assert not capture(game).differences(before)


@pytest.fixture
def client(client_factory: ClientFactory) -> ForgeClient:
    """A Forge client that never waits."""
    return client_factory()

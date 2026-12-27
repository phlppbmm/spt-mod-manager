"""Updates of linked mods, above all in versions the Forge never published.

An adopted mod has the version its DLL says, such as ``6.0.2.0`` where the
Forge calls it ``6.0.2``. Asked about that, the Forge says nothing at all, so
the question has to be put in a version it knows, and the answer translated
back to what is installed.
"""

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from assembly_builder import client_dll
from game_sequences import PLUGINS, capture, write_files
from link_forge import TOO_NEW, LinkForge, Listing, adopt, links, plugin_files
from sptmod.cli import app
from sptmod.core import services
from sptmod.core.errors import ConflictError

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)

type Publish = Callable[..., Listing]


@pytest.fixture
def linked(link_game: Path, link_forge: LinkForge) -> Publish:
    """Return how to adopt the mod Cool in one version and link it to one published in others."""

    def _linked(installed: str, *published: str, spt: str = "^4.0.0") -> Listing:
        listing = link_forge.list_mod(7, "Cool", guid="com.acme.cool")
        for version in published:
            link_forge.publish(listing, version, plugin_files("Cool", b"MZ", new=version), spt=spt)
        link_forge.sync(link_game)
        adopt(link_game, plugin_files("Cool", client_dll("com.acme.cool", "Cool", installed)), version=installed)
        link_forge.link(link_game, "Cool", listing)
        return listing

    return _linked


@pytest.mark.parametrize(
    ("installed", "published", "offered", "asked"),
    [
        pytest.param("1.0.0", ["1.0.0", "2.0.0"], "2.0.0", ["1.0.0"], id="published"),
        pytest.param("6.0.2.0", ["6.0.2", "6.1.0"], "6.1.0", ["6.0.2.0", "6.0.2"], id="four-numbers"),
        pytest.param("6.0.5", ["6.0.2", "6.1.0"], "6.1.0", ["6.0.5", "6.0.2"], id="between-two"),
        pytest.param("0.0.0", ["1.0.0"], "1.0.0", ["0.0.0", "1.0.0"], id="older-than-the-only-one"),
        pytest.param("0.9.0", ["1.0.0", "2.0.0"], "2.0.0", ["0.9.0", "1.0.0"], id="older-than-all"),
        pytest.param("1.10.0.0", ["1.2.0", "1.10.0", "1.11.0"], "1.11.0", ["1.10.0.0", "1.10.0"], id="by-number"),
    ],
)
def test_every_version_leads_to_the_right_offer(
    link_game: Path, link_forge: LinkForge, linked: Publish, installed: str, published: list[str], offered: str,
    asked: list[str],
) -> None:
    """The offer names the installed version and can be applied as it is.

    The second question, in the closest published version, is asked only where
    the first one was not answered.
    """
    linked(installed, *published)

    report = link_forge.check(link_game)

    (entry,) = report.available
    assert (entry.name, entry.installed_version, entry.new_version) == ("Cool", installed, offered)
    assert (report.up_to_date, report.blocked, report.incompatible, report.skipped) == ([], [], [], [])
    assert link_forge.queries == [{"7": version} for version in asked]

    result = link_forge.update(link_game, "Cool")

    assert (result.previous_version, result.version) == (installed, offered)
    assert (link_game / PLUGINS / "Cool/new.txt").read_text() == offered
    assert link_forge.check(link_game).up_to_date == ["Cool"]


@pytest.mark.parametrize(
    ("installed", "published"),
    [
        pytest.param("2.0.0", ["1.0.0", "2.0.0"], id="published"),
        pytest.param("2.0.0.0", ["1.0.0", "2.0.0"], id="written-differently"),
        pytest.param("2.0.1", ["1.0.0", "2.0.0"], id="newer-than-all"),
    ],
)
def test_the_newest_version_is_up_to_date(
    link_game: Path, link_forge: LinkForge, linked: Publish, installed: str, published: list[str]
) -> None:
    """No offer leads back to the same or an older version."""
    linked(installed, *published)

    report = link_forge.check(link_game)

    assert (report.up_to_date, report.available) == (["Cool"], [])


@pytest.mark.parametrize("is_held_back", [False, True], ids=["available", "blocked"])
def test_a_mod_list_behind_the_forge_offers_no_version_that_is_there(
    link_game: Path, link_forge: LinkForge, linked: Publish, is_held_back: bool
) -> None:
    """The Forge is asked in an older version than the installed one when the list lacks the newest.

    Its answer is then the version that is installed already, which is no update.
    """
    listing = linked("2.0.0.0", "1.0.0")
    link_forge.publish(listing, "2.0.0")
    listing.is_held_back = is_held_back

    report = link_forge.check(link_game)

    assert link_forge.queries == [{"7": "2.0.0.0"}, {"7": "1.0.0"}]
    assert (report.up_to_date, report.available, report.blocked) == (["Cool"], [], [])


def test_a_blocked_update_names_the_installed_version(
    link_game: Path, link_forge: LinkForge, linked: Publish
) -> None:
    """The verdict about the version asked in place of the installed one is about the installed one."""
    linked("1.0.0.0", "1.0.0", "2.0.0").is_held_back = True

    (entry,) = link_forge.check(link_game).blocked

    assert (entry.name, entry.installed_version, entry.new_version) == ("Cool", "1.0.0.0", "2.0.0")


def test_a_mod_for_another_spt_names_the_installed_version(
    link_game: Path, link_forge: LinkForge, linked: Publish
) -> None:
    """The same holds for a mod without any version for this SPT."""
    linked("1.0.0.0", "1.0.0", spt=TOO_NEW)

    (entry,) = link_forge.check(link_game).incompatible

    assert (entry.name, entry.installed_version) == ("Cool", "1.0.0.0")


@pytest.mark.parametrize(
    ("installed", "published"),
    [
        pytest.param("nightly", ["1.0.0"], id="no-number-installed"),
        pytest.param("1.0.0", ["nightly"], id="no-number-published"),
        pytest.param("1.0.0", [], id="nothing-published"),
    ],
)
def test_a_version_that_cannot_be_compared_gets_no_offer(
    link_game: Path, link_forge: LinkForge, linked: Publish, installed: str, published: list[str]
) -> None:
    """Guessing could replace a mod by an older one, so the Forge is not asked again."""
    linked(installed, *published)

    report = link_forge.check(link_game)

    assert link_forge.queries == [{"7": installed}]
    assert report == services.UpdatesReport(spt_version="4.1.0")
    assert link_forge.update(link_game, "Cool").version == ""


def test_a_version_the_forge_took_back_is_not_asked_about_twice(
    link_game: Path, link_forge: LinkForge, linked: Publish
) -> None:
    """The mod list still has the version the Forge is silent about, so there is nothing better to ask."""
    linked("1.0.0", "1.0.0").releases.clear()

    assert link_forge.check(link_game) == services.UpdatesReport(spt_version="4.1.0")
    assert link_forge.queries == [{"7": "1.0.0"}]


@pytest.mark.parametrize("state", ["missing", "unopenable"])
@pytest.mark.parametrize(("installed", "offers"), [("1.0.0", ["2.0.0"]), ("1.0.0.0", [])], ids=["known", "unknown"])
def test_without_a_mod_list_the_forge_is_asked_once(
    link_game: Path, link_forge: LinkForge, linked: Publish, state: str, installed: str, offers: list[str]
) -> None:
    """Checking works without the cached list; only an unpublished version stays without an answer."""
    linked(installed, "1.0.0", "2.0.0")
    link_forge.db_path.unlink()
    if state == "unopenable":
        link_forge.db_path.mkdir()

    report = link_forge.check(link_game)

    assert [entry.new_version for entry in report.available] == offers
    assert link_forge.queries == [{"7": installed}]


def test_a_forge_id_that_is_no_number_is_no_obstacle(link_game: Path, link_forge: LinkForge, linked: Publish) -> None:
    """Whatever an older version or a list recorded as ID, the other mods are still checked."""
    linked("1.0.0.0", "1.0.0", "2.0.0")
    archive = link_game.parent / "odd.zip"
    link_forge.publish(link_forge.list_mod(8, "Odd"), "1.0.0", plugin_files("Odd", b"MZ"))
    archive.write_bytes((link_game.parent / "published/odd-1.0.0.zip").read_bytes())
    services.install_from_archive(link_game, archive, forge_id="hub-8", version_override="1.0.0")

    report = link_forge.check(link_game)

    assert [entry.name for entry in report.available] == ["Cool"]


def test_only_linked_mods_get_offers(link_game: Path, link_forge: LinkForge, linked: Publish) -> None:
    """The mods next to the linked one are named as not identified, and the Forge never hears of them."""
    linked("1.0.0", "1.0.0", "2.0.0")
    other = link_forge.list_mod(8, "Other")
    link_forge.publish(other, "1.0.0")
    link_forge.publish(other, "2.0.0")
    link_forge.sync(link_game)
    adopt(link_game, plugin_files("Other", b"MZ"), version="1.0.0")
    adopt(link_game, plugin_files("Declined", b"MZ"), version="1.0.0")
    services.unlink_mod(link_game, "Declined")

    report = link_forge.check(link_game)

    assert [entry.name for entry in report.available] == ["Cool"]
    assert sorted(report.skipped) == ["Declined", "Other"]
    assert link_forge.queries == [{"7": "1.0.0"}]


def test_unlinking_stops_the_updates(link_game: Path, link_forge: LinkForge, linked: Publish) -> None:
    """The offer is gone and an update changes nothing."""
    linked("1.0.0", "1.0.0", "2.0.0")
    services.unlink_mod(link_game, "Cool")
    before = capture(link_game)

    report, result = link_forge.check(link_game), link_forge.update(link_game, "Cool")

    assert (report.available, report.skipped, result.version) == ([], ["Cool"], "")
    assert link_forge.queries == []
    assert not capture(link_game).differences(before)


@pytest.mark.parametrize("new_link", [None, 8], ids=["unlinked", "linked-to-another"])
def test_a_link_changed_during_the_download_stops_the_update(
    link_game: Path, link_forge: LinkForge, linked: Publish, new_link: int | None
) -> None:
    """The download belongs to a mod this one is not any more, so it is not put in its place.

    The link changes the moment the archive is asked for, as it would from a
    second window.
    """
    listing = linked("1.0.0", "1.0.0")
    link_forge.list_mod(8, "Other")
    link_forge.sync(link_game)
    route = link_forge.publish(listing, "2.0.0", plugin_files("Cool", b"MZ", new="2.0.0"))
    body = (link_game.parent / "published/cool-2.0.0.zip").read_bytes()

    def _download(_: httpx.Request) -> httpx.Response:
        if new_link is None:
            services.unlink_mod(link_game, "Cool")
        else:
            services.link_mods(link_game, [services.ModLink("Cool", new_link)], db_path=link_forge.db_path)
        return httpx.Response(200, content=body)

    route.mock(side_effect=_download)
    files = capture(link_game).files

    with pytest.raises(ConflictError, match="not linked to the same Forge mod any more"):
        link_forge.update(link_game, "Cool")

    assert capture(link_game).files == files
    assert links(link_game) == {"Cool": "" if new_link is None else str(new_link)}


def test_settings_edited_before_adoption_survive_the_update(link_game: Path, link_forge: LinkForge) -> None:
    """Nobody knows what an adopted mod came with, so its settings count as the player's.

    Settings edited after linking are kept just the same, and the player is
    told about both.
    """
    listing = link_forge.list_mod(7, "Cool")
    link_forge.publish(listing, "1.0.0")
    settings = {"config": "new default", "settings": "new default", "data": "new"}
    link_forge.publish(listing, "2.0.0", plugin_files("Cool", b"MZ 2", **settings))
    link_forge.sync(link_game)
    adopt(
        link_game, plugin_files("Cool", b"MZ 1", config="edited long ago", settings="old", data="old"), version="1.0.0"
    )
    link_forge.link(link_game, "Cool", listing)
    write_files(link_game, {f"{PLUGINS}/Cool/settings.txt": "edited since"})

    result = link_forge.update(link_game, "Cool")

    folder = link_game / PLUGINS / "Cool"
    kept = {name: (folder / f"{name}.txt").read_text() for name in ("config", "settings", "data")}
    assert kept == {"config": "edited long ago", "settings": "edited since", "data": "new"}
    assert (folder / "Cool.dll").read_bytes() == b"MZ 2"
    assert sorted(str(warning.path) for warning in result.warnings) == [
        f"{PLUGINS}/Cool/config.txt",
        f"{PLUGINS}/Cool/settings.txt",
    ]


def test_the_command_says_how_an_unidentified_mod_gets_updates(
    link_game: Path, link_forge: LinkForge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``sptmod update`` names the command that links the mod, instead of only passing it over."""
    del link_forge
    adopt(link_game, plugin_files("Cool Mod", b"MZ"))
    monkeypatch.chdir(link_game)

    result = CliRunner().invoke(app, ["update"], env={"COLUMNS": "200"})

    assert result.exit_code == 0
    assert 'not identified on Forge: Cool Mod (link it for updates: sptmod link "Cool Mod")' in result.output

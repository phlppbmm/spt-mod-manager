"""What can be moved from an old installation into a new one, asked without changing either."""

import shutil
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import respx

from assembly_builder import client_dll, server_dll
from fault_injection import Scenario, interrupt_halfway
from fixture_types import JsonDict
from fixtures_forge import recorded_requests
from game_sequences import git, mod_archive, write_files
from introduction import is_plain
from link_forge import adopt, plugin_files
from moving import BOTH, FITS_NEW, ONLY_OLD, PLAYED, STARTED, THIRD, Moving, mod_files, profile_text, set_up_old
from new_installations import fingerprint
from spt_installation import SERIES_4_0, SERIES_4_1
from sptmod.core import services
from sptmod.core.errors import InstallationTargetError, ModFileWriteError, NotAGameDirError, SptmodError
from sptmod.core.modmeta import InvalidMetadataError
from sptmod.core.services.spt import CATALOG_MISSING_NOTICE, CATALOG_UNREADABLE_NOTICE

pytestmark = pytest.mark.timeout(120)

UNKNOWN_NEED = "Library"


def _answer_needs(router: respx.MockRouter, nodes: dict[str, JsonDict]) -> respx.Route:
    """Let the Forge say that a mod, given by its ID, needs one that has no version for the new SPT."""

    def answer(request: httpx.Request) -> httpx.Response:
        pair = request.url.params["mods"]
        needed = nodes.get(pair.split(":")[0])
        return httpx.Response(200, json={"success": True, "data": {pair: [needed] if needed else []}})

    return router.get("/mods/dependencies").mock(side_effect=answer)


def _missing(name: str = UNKNOWN_NEED) -> JsonDict:
    return {
        "id": 99,
        "guid": None,
        "name": name,
        "slug": name.lower(),
        "latest_compatible_version": None,
        "conflict": False,
        "dependencies": [],
    }


def test_every_mod_is_judged_and_nothing_changes(moving: Moving, respx_router: respx.MockRouter) -> None:
    """One mod of every kind, in one plan; both folders are only read.

    ``Cool`` consists of two parts with one link, so it is one entry. ``Off`` is
    switched off in the old installation. ``Same`` was installed in the new one.
    """
    ready, there, waiting, blocked, off, halves = (
        moving.list_mod(1, "Ready", *BOTH),
        moving.list_mod(2, "Same", *BOTH),
        moving.list_mod(3, "Waiting", *ONLY_OLD),
        moving.list_mod(4, "Blocked", *BOTH),
        moving.list_mod(5, "Off", *BOTH),
        moving.forge.list_mod(7, "Cool", guid="com.acme.cool"),
    )
    moving.forge.publish(halves, "1.0.0", {})
    moving.forge.publish(halves, "3.0.0", {}, spt=FITS_NEW)
    moving.play_with(ready, there, waiting, blocked, off)
    server = {f"{moving.series.runtime}/user/mods/Cool/Cool.dll": server_dll(stored=["com.acme.cool"])}
    write_files(moving.old, server)
    services.adopt_mod(moving.old, Path(moving.series.runtime, "user/mods/Cool"), None, "1.0.0")
    adopt(moving.old, plugin_files("Cool", client_dll("com.acme.cool", "Cool", "1.0.0")), version="1.0.0")
    for name in ("Cool", "Cool (client)"):
        moving.forge.link(moving.old, name, halves)
    services.disable_mod(moving.old, "Off")
    write_files(moving.new, mod_files("Same", "2.0.0"))
    services.adopt_mod(moving.new, Path("BepInEx/plugins/Same"))
    _answer_needs(respx_router, {"4": _missing()})
    before = fingerprint(moving.old), fingerprint(moving.new)

    plan = moving.plan()

    assert (fingerprint(moving.old), fingerprint(moving.new)) == before
    assert (plan.source, plan.source_version, plan.spt_version) == (moving.old, "4.1.7", "5.0.0")
    assert (plan.checked, plan.notice) == (True, "")
    assert [(mod.names, mod.forge_id, mod.version, mod.enabled, mod.state, mod.new_version) for mod in plan.mods] == [
        (["Blocked"], 4, "1.0.0", True, "blocked", "2.0.0"),
        (["Cool", "Cool (client)"], 7, "1.0.0", True, "ready", "3.0.0"),
        (["Off"], 5, "1.0.0", False, "ready", "2.0.0"),
        (["Ready"], 1, "1.0.0", True, "ready", "2.0.0"),
        (["Same"], 2, "1.0.0", True, "installed", ""),
        (["Waiting"], 3, "1.0.0", True, "waiting", ""),
    ]
    reasons = {mod.names[0]: mod.reason for mod in plan.mods if mod.reason}
    assert UNKNOWN_NEED in reasons.pop("Blocked")
    assert reasons == {"Waiting": "There is no version for SPT 5.0.0 yet."}


def test_an_unlinked_mod_brings_the_likely_ones_that_fit(moving: Moving) -> None:
    """Only candidates that can be installed are offered, with the version for the new SPT."""
    twins = [moving.list_mod(number, "Twin", *versions) for number, versions in ((1, BOTH), (2, ONLY_OLD))]
    moving.play_with(twins[0], is_linked=False)
    adopt(moving.old, plugin_files("Homemade", b"MZ"))

    homemade, twin = moving.plan().mods

    assert (twin.names, twin.state, twin.forge_id, twin.enabled) == (["Twin"], "unlinked", None, True)
    assert [(found.mod_id, found.latest_version) for found in twin.candidates] == [(1, "2.0.0")]
    assert (homemade.names, homemade.state, homemade.candidates) == (["Homemade"], "unlinked", [])
    assert "not linked" in twin.reason


def test_a_mod_names_the_settings_the_player_changed(moving: Moving) -> None:
    """The files come from what the mod shipped and what it holds now, relative to the old folder."""
    listing = moving.list_mod(1, "Tuned", *BOTH)
    files = {**mod_files("Tuned", "1.0.0"), "BepInEx/plugins/Tuned/config.json": '{"a": 1}'}
    services.install_from_archive(moving.old, mod_archive(moving.old.parent / "archives", "Tuned", "1.0.0", files))
    moving.sync()
    for mod in services.list_mods(moving.old):
        moving.forge.link(moving.old, mod.name, listing)
    (moving.old / "BepInEx/plugins/Tuned/config.json").write_text('{"a": 2}', encoding="utf-8")

    (mod,) = moving.plan().mods

    assert mod.settings == [Path("BepInEx/plugins/Tuned/config.json")]


def test_every_ready_mod_is_asked_about_once_and_reported(moving: Moving, respx_router: respx.MockRouter) -> None:
    """The Forge gets one question per mod with a version, none for the others."""
    listings = [
        moving.list_mod(1, "First", *BOTH),
        moving.list_mod(2, "Second", *BOTH),
        moving.list_mod(3, "Old", *ONLY_OLD),
    ]
    moving.play_with(*listings)
    route = _answer_needs(respx_router, {})
    reports: list[tuple[str, int, str]] = []

    services.plan_move(
        moving.new,
        moving.old,
        lambda step, percent, message: reports.append((step, percent, message)),
        client=moving.forge.client,
    )

    assert [request.url.params["mods"] for request in recorded_requests(route)] == ["1:2.0.0", "2:2.0.0"]
    assert [(step, percent) for step, percent, _ in reports] == [("check", 0), ("check", 50)]
    assert "First" in reports[0][2]


def test_a_forge_that_does_not_answer_is_asked_only_once(moving: Moving, respx_router: respx.MockRouter) -> None:
    """Every question would wait as long again, for each of many mods."""
    moving.play_with(*(moving.list_mod(number, f"Mod{number}", *BOTH) for number in (1, 2)))
    route = respx_router.get("/mods/dependencies").mock(side_effect=httpx.ReadTimeout("no answer"))

    plan = services.plan_move(moving.new, moving.old)

    assert (route.call_count, plan.checked) == (1, False)
    assert [mod.state for mod in plan.mods] == ["ready", "ready"]


def test_a_forge_out_of_reach_leaves_what_is_known(moving: Moving, respx_router: respx.MockRouter) -> None:
    """The mods stay ready, and the notice says what was not checked.

    The client is the one the service builds itself, as the app and the
    command line use it.
    """
    moving.play_with(moving.list_mod(1, "First", *BOTH))
    respx_router.get("/mods/dependencies").mock(return_value=httpx.Response(404, json={"success": False}))
    refused = services.plan_move(moving.new, moving.old)
    respx_router.get("/mods/dependencies").mock(side_effect=httpx.ConnectError("no network"))

    plan = moving.plan()

    assert [mod.state for mod in refused.mods] == ["blocked"]
    assert [mod.state for mod in plan.mods] == ["ready"]
    assert not plan.checked
    assert "cannot be reached" in plan.notice


@pytest.mark.parametrize(
    ("content", "notice"),
    [
        pytest.param(None, CATALOG_MISSING_NOTICE, id="missing"),
        pytest.param(b"x" * 999, CATALOG_UNREADABLE_NOTICE, id="broken"),
    ],
)
def test_without_a_mod_list_nothing_is_claimed(moving: Moving, content: bytes | None, notice: str) -> None:
    """The profiles can still be moved, and no mod is said to have no version."""
    moving.play_with(moving.list_mod(1, "First", *BOTH))
    moving.forge.db_path.unlink()
    if content is not None:
        moving.forge.db_path.write_bytes(content)

    plan = moving.plan()

    assert (plan.checked, plan.notice) == (False, notice)
    assert [(mod.state, mod.reason) for mod in plan.mods] == [
        ("waiting", "It is not known whether there is a version for SPT 5.0.0.")
    ]
    assert [profile.state for profile in plan.profiles] == ["ready"]


def test_every_profile_is_judged(moving: Moving) -> None:
    """Ready, the same, other content, half-written, no object, closed, and a name the server never loads.

    What the game keeps in its backups folder is no profile.
    """
    for profile_id in (STARTED, THIRD):
        moving.write_profile(moving.old, profile_id, profile_text("Old"))
    moving.write_profile(moving.old, "d4" * 12, profile_text()[:40])
    moving.write_profile(moving.old, "e5" * 12, "[]")
    moving.write_profile(moving.old, "f6" * 12, profile_text())
    moving.profile(moving.old, "f6" * 12).chmod(0)
    moving.write_profile(moving.old, "copy", profile_text())
    moving.write_profile(moving.old, "backups/f6", profile_text())
    moving.write_profile(moving.new, STARTED, profile_text("Old"))
    moving.write_profile(moving.new, THIRD, profile_text("New"))

    profiles = moving.plan().profiles

    assert {profile.profile_id: profile.state for profile in profiles} == {
        PLAYED: "ready",
        STARTED: "same",
        THIRD: "there",
        "d4" * 12: "unreadable",
        "e5" * 12: "unreadable",
        "f6" * 12: "unreadable",
        "copy": "unreadable",
    }
    assert profiles[0] == services.MoveProfile(f"{PLAYED}.json", PLAYED, "Nikita", 42, "Bear", "ready")
    assert {profile.profile_id for profile in profiles if profile.reason} == {
        THIRD,
        "d4" * 12,
        "e5" * 12,
        "f6" * 12,
        "copy",
    }


@pytest.mark.parametrize(
    ("text", "is_unproven"),
    [
        (profile_text(version="4.1.7 - ABCDEF"), False),
        (profile_text(version="4.1.10"), False),
        (profile_text(version="4.1.6 - ABCDEF"), True),
        (profile_text(version="4.0.13"), True),
        (profile_text(version="nightly"), True),
        ('{"spt": {"version": 4}}', True),
        ("{}", True),
    ],
)
def test_a_profile_from_before_the_safekeeping_is_marked(moving: Moving, text: str, is_unproven: bool) -> None:
    """Keeping the items of missing mods is only known to work from SPT 4.1.7 on."""
    moving.write_profile(moving.old, PLAYED, text)

    plan = moving.plan()

    assert [profile.unproven for profile in plan.profiles] == [is_unproven]
    assert any("unproven" in note for note in plan.notes) == is_unproven


def test_an_older_installation_makes_every_profile_unproven(moving: Moving) -> None:
    """Also one that says it was used with 4.1.7: this server never kept items aside."""
    older = set_up_old(moving.old.parent / "older", SERIES_4_1)

    plan = services.plan_move(moving.new, older)

    assert [profile.unproven for profile in plan.profiles] == [True]


def test_only_notes_that_apply_are_shown(moving: Moving) -> None:
    """Nothing about profiles without one, nothing about mods without one, and SPT 5 only for SPT 5."""
    only_profiles = moving.plan().notes
    newer = set_up_old(moving.old.parent / "newer", SERIES_4_1)
    from_4_0 = set_up_old(moving.old.parent / "4.0", SERIES_4_0)
    within_4 = services.plan_move(newer, from_4_0).notes
    moving.play_with(moving.list_mod(1, "First", *BOTH))
    moving.profile(moving.old, PLAYED).unlink()
    only_mods = moving.plan().notes

    assert [word in " ".join(only_profiles) for word in ("cannot go back", "prestige", "scav", "mod sets")] == [
        True,
        True,
        True,
        False,
    ]
    assert len(within_4) == 1
    assert [note for note in only_mods if "not carried over" in note] == only_mods
    assert all(is_plain(note) and note.count(". ") == 0 for note in [*only_profiles, *only_mods])


def _same(moving: Moving) -> tuple[Path, Path]:
    return moving.new, moving.new


def _linked(moving: Moving) -> tuple[Path, Path]:
    link = moving.old.parent / "link"
    link.symlink_to(moving.new)
    return moving.new, link


def _inside(moving: Moving) -> tuple[Path, Path]:
    return moving.new, set_up_old(moving.new / "old", SERIES_4_1)


def _backwards(moving: Moving) -> tuple[Path, Path]:
    return moving.old, moving.new


def _as_old(moving: Moving) -> tuple[Path, Path]:
    return moving.old, set_up_old(moving.old.parent / "twin", moving.series)


@pytest.mark.parametrize("folders", [_same, _linked, _inside, _backwards, _as_old])
def test_folders_that_cannot_follow_each_other_are_refused(
    moving: Moving, folders: Callable[[Moving], tuple[Path, Path]]
) -> None:
    """One and the same, one in the other, or a new SPT that is not newer: a profile cannot go back."""
    path, source = folders(moving)
    before = fingerprint(source)

    for refuse in (services.plan_move, services.apply_move):
        with pytest.raises(InstallationTargetError) as refused:
            refuse(path, source)
        assert is_plain(str(refused.value))

    assert fingerprint(source) == before


@pytest.mark.parametrize("which", ["new", "old"])
def test_a_folder_that_is_not_set_up_is_refused_and_told_how(moving: Moving, which: str) -> None:
    """The message leads to the setup; the folder itself stays untouched, lock file included."""
    folder = getattr(moving, which)
    shutil.move(folder / ".git", moving.old.parent / "elsewhere")
    before = fingerprint(folder)

    for refuse in (services.plan_move, services.apply_move):
        with pytest.raises(NotAGameDirError, match="sptmod init") as refused:
            refuse(moving.new, moving.old)
        assert is_plain(str(refused.value))

    assert fingerprint(folder) == before


def test_a_setup_that_never_finished_counts_as_none(moving: Moving) -> None:
    """There is a repository of sptmod, but nothing recorded in it."""
    shutil.rmtree(moving.old / ".git")
    git(moving.old, "init", "--quiet")
    git(moving.old, "config", "user.email", "sptmod@localhost")

    with pytest.raises(NotAGameDirError, match="not set up"):
        moving.plan()


def _interrupt(moving: Moving) -> None:
    work = moving.old.parent / "work"
    files = {f"BepInEx/plugins/New/{number}.dll": "MZ" for number in range(3)}
    archive = mod_archive(work / "archives", "New", "1.0.0", files)

    def install(root: Path) -> None:
        services.install_from_archive(root, archive)

    interrupt_halfway(Scenario(moving.old, install, install, work))


def _lose_newest_record(moving: Moving) -> None:
    adopt(moving.old, plugin_files("Homemade", b"MZ"))
    newest = git(moving.old, "rev-parse", "HEAD").strip()
    (moving.old / ".git/objects" / newest[:2] / newest[2:]).unlink()


@pytest.mark.parametrize("damage", [_interrupt, _lose_newest_record])
def test_an_old_installation_with_something_to_settle_is_left_alone(
    moving: Moving, damage: Callable[[Moving], None]
) -> None:
    """Settling it would change it, so the player is asked to open it in sptmod first."""
    damage(moving)
    before = fingerprint(moving.old)

    for refuse in (services.plan_move, services.apply_move):
        with pytest.raises(ModFileWriteError, match="Open it in sptmod once") as refused:
            refuse(moving.new, moving.old)
        assert is_plain(str(refused.value))

    assert fingerprint(moving.old) == before


def test_an_old_installation_of_unknown_version_is_older_than_spt_5(moving: Moving) -> None:
    """The files of the client tell the two apart, but only between SPT 4 and SPT 5."""
    for folder in ("unknown", "4.1"):
        set_up_old(moving.old.parent / folder, SERIES_4_1)
    unknown = moving.old.parent / "unknown"
    (unknown / SERIES_4_1.server).unlink()

    plan = services.plan_move(moving.new, unknown)

    assert (plan.source_version, [profile.unproven for profile in plan.profiles]) == ("", [True])
    with pytest.raises(InstallationTargetError, match="unknown version"):
        services.plan_move(moving.old.parent / "4.1", unknown)


def test_a_damaged_record_of_earlier_moves_is_reported(moving: Moving) -> None:
    """Going on without it would forget what the player chose."""
    moving.store.write_text("half", encoding="utf-8")

    for call in (moving.plan, moving.apply, moving.waiting):
        with pytest.raises(InvalidMetadataError):
            call()


def test_nothing_waits_where_nothing_was_moved(moving: Moving) -> None:
    """An installation nobody moved into has no old one; a folder that is none is refused."""
    assert services.list_waiting_mods(moving.new) == services.WaitingMods()
    with pytest.raises(SptmodError):
        services.list_waiting_mods(moving.store)


def test_the_plan_reads_an_old_folder_that_cannot_be_written(moving: Moving) -> None:
    """A read-only disk is no obstacle, because nothing is ever written there."""
    moving.play_with(moving.list_mod(1, "First", *BOTH))
    folders = [moving.old, *(folder for folder in moving.old.rglob("*") if folder.is_dir())]
    for folder in folders:
        folder.chmod(0o555)
    try:
        plan = moving.plan()
        result = moving.apply(1, profiles=(PLAYED,))
    finally:
        for folder in folders:
            folder.chmod(0o755)

    assert [mod.state for mod in plan.mods] == ["ready"]
    assert (result.profiles, [mod.name for mod in result.mods]) == ([PLAYED], ["First"])
    assert moving.profile(moving.new, PLAYED).read_text(encoding="utf-8") == profile_text()

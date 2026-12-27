"""The ``sptmod move`` commands and the RPC functions behind the app's screen."""

import shlex
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner, Result

from conftest import invoke_rpc
from fault_injection import Fault, Scenario, problems_after_every_step
from fixtures_rpc import assert_progress_then_result
from game_sequences import mod_archive
from introduction import is_plain
from link_forge import adopt, plugin_files
from moving import BOTH, FITS_NEW, ONLY_OLD, PLAYED, STARTED, THIRD, Moving, mod_files, profile_text
from sptmod.cli import app
from sptmod.core import services

pytestmark = pytest.mark.timeout(120)

CONFIG = "BepInEx/plugins/Tuned/config.json"


@pytest.fixture
def player(moving: Moving, monkeypatch: pytest.MonkeyPatch) -> Moving:
    """A player in the new folder, with a mod of every kind and a changed setting in the old one.

    The two mods called ``Twin`` on the Forge are what the unlinked one could be.
    """
    listings = [
        moving.list_mod(1, "First", *BOTH),
        moving.list_mod(2, "Late", *ONLY_OLD),
        moving.list_mod(3, "Off", *BOTH),
        moving.list_mod(4, "Tuned", *BOTH),
    ]
    moving.play_with(*listings[:3])
    files = {**mod_files("Tuned", "1.0.0"), CONFIG: "{}"}
    services.install_from_archive(moving.old, mod_archive(moving.old.parent / "archives", "Tuned", "1.0.0", files))
    moving.forge.link(moving.old, "Tuned", listings[3])
    (moving.old / CONFIG).write_text('{"a": 2}', encoding="utf-8")
    services.disable_mod(moving.old, "Off")
    moving.forge.list_mod(6, "Twin", author="Ada")
    moving.play_with(moving.list_mod(5, "Twin", *BOTH), is_linked=False)
    monkeypatch.chdir(moving.new)
    monkeypatch.setenv("COLUMNS", "300")
    return moving


def _move(*arguments: str | Path, answer: str = "") -> Result:
    """Run ``sptmod move`` with ``arguments``."""
    result = CliRunner().invoke(app, ["move", *map(str, arguments)], input=answer)
    assert is_plain(result.output)
    return result


def _start(moving: Moving, *arguments: str, answer: str = "") -> Result:
    return _move("start", moving.old, *arguments, answer=answer)


def _arrived(moving: Moving) -> tuple[set[str], set[str]]:
    """Return the profiles and the mods of the new installation."""
    return {profile.profile_id for profile in services.list_profiles(moving.new)}, set(moving.mods())


def test_plan_shows_everything_with_its_reason(player: Moving) -> None:
    """States, versions, what an unlinked mod could be and both ways to take it along."""
    author = player.forge.list_mod(7, "Homemade", author="Ada", guid="com.acme.other")
    player.forge.publish(author, "3.0.0", {}, spt=FITS_NEW)
    player.sync()
    adopt(player.old, plugin_files("Homemade", b"MZ"))

    result = _move("plan", player.old)

    assert result.exit_code == 0
    for expected in (
        PLAYED,
        "Nikita",
        "4.1.7",
        "5.0.0",
        "There is no version for SPT 5.0.0 yet.",
        "It is switched off.",
        "Twin could be Twin 2.0.0: --with-mod 5",
        "Homemade could be Homemade by Ada 3.0.0: --with-mod 7",
        "sptmod link NAME FORGE_ID",
        "note: The server converts a profile",
    ):
        assert expected in result.output
    assert _arrived(player) == (set(), set())


def test_a_plan_without_anything_to_move_says_so(player: Moving) -> None:
    """An installation that was just set up has neither mods nor, here, a profile."""
    player.profile(player.old, PLAYED).unlink()
    for name in ("First", "Late", "Tuned", "Twin"):
        services.remove_mod(player.old, name)
    services.enable_mod(player.old, "Off")
    services.remove_mod(player.old, "Off")

    result = _move("plan", player.old)

    assert result.exit_code == 0
    assert "no mods" in result.output
    assert "note:" not in result.output


def test_start_asks_and_reports_what_happened(player: Moving) -> None:
    """Declining changes nothing. Agreeing moves what is ready and says what is left to do."""
    declined = _start(player, answer="n\n")
    nothing = _arrived(player)
    accepted = _start(player, answer="y\n")

    assert (declined.exit_code, nothing) == (1, (set(), set()))
    assert "move 1 profile(s) and 2 mod(s)?" in declined.output
    assert accepted.exit_code == 0
    assert _arrived(player) == ({PLAYED}, {"First", "Tuned"})
    assert accepted.output.count("no settings of the SPT launcher") == 1
    for expected in (f"moved profile {PLAYED}", "moved First 2.0.0", "set Tuned up again", CONFIG, "not here yet"):
        assert expected in accepted.output
    after = accepted.output[accepted.output.index("not here yet") :]
    assert "Late" in after
    assert "Twin" in after


@pytest.mark.parametrize(
    ("options", "profiles", "mods"),
    [
        pytest.param([], {PLAYED, STARTED}, {"First", "Tuned"}, id="everything-ready"),
        pytest.param(["--no-profiles"], set[str](), {"First", "Tuned"}, id="no-profiles"),
        pytest.param(["--no-mods"], {PLAYED, STARTED}, set[str](), id="no-mods"),
        pytest.param(["--without-profile", STARTED], {PLAYED}, {"First", "Tuned"}, id="without-profile"),
        pytest.param(["--without-mod", "first"], {PLAYED, STARTED}, {"Tuned"}, id="without-mod-by-name"),
        pytest.param(["--without-mod", "4"], {PLAYED, STARTED}, {"First"}, id="without-mod-by-id"),
        pytest.param(
            ["--no-mods", "--with-mod", "3", "--with-mod", "5"], {PLAYED, STARTED}, {"Off", "Twin"}, id="with-mod"
        ),
    ],
)
def test_the_options_choose_what_is_moved(
    player: Moving, options: list[str], profiles: set[str], mods: set[str]
) -> None:
    """A mod that is switched off or not linked comes along only when it is named."""
    player.write_profile(player.old, STARTED, profile_text("Second"))

    result = _start(player, *options, "--yes")

    assert result.exit_code == 0, result.output
    assert _arrived(player) == (profiles, mods)


@pytest.mark.parametrize(
    ("option", "value", "exit_code"),
    [("--without-profile", THIRD, 1), ("--replace-profile", THIRD, 1), ("--without-mod", "Nope", 11)],
)
def test_a_name_nobody_has_is_refused(player: Moving, option: str, value: str, exit_code: int) -> None:
    """A typo would move exactly what the player wanted to leave out."""
    result = _start(player, option, value, "--yes")

    assert result.exit_code == exit_code
    assert value.casefold() in result.output.casefold()
    assert _arrived(player) == (set(), set())


@pytest.mark.parametrize(
    ("options", "answer", "is_replaced"),
    [
        pytest.param(["--yes"], "", False, id="yes-alone"),
        pytest.param([], "n\ny\n", False, id="declined"),
        pytest.param([], "\ny\n", False, id="just-enter"),
        pytest.param([], "y\ny\n", True, id="agreed"),
        pytest.param(["--yes", "--replace-profile", PLAYED], "", True, id="named"),
    ],
)
def test_a_profile_the_new_installation_has_is_asked_about_on_its_own(
    player: Moving, options: list[str], answer: str, is_replaced: bool
) -> None:
    """``--yes`` alone never replaces one, and neither does leaving the question open."""
    player.write_profile(player.new, PLAYED, profile_text("Newer"))

    result = _start(player, "--no-mods", *options, answer=answer)

    assert result.exit_code == 0, result.output
    text = player.profile(player.new, PLAYED).read_text(encoding="utf-8")
    assert text == profile_text("Nikita" if is_replaced else "Newer")
    assert ("kept a copy of the replaced profile" in result.output) == is_replaced
    assert (f"left profile {PLAYED} alone" in result.output) != is_replaced
    assert "--yes" in options or f"move {int(is_replaced)} profile(s)" in result.output


def test_the_settings_of_a_mod_taken_by_its_id_are_named_too(player: Moving) -> None:
    """A mod without a link is recognised by the suggestion the player followed."""
    config = "BepInEx/plugins/Loose/config.json"
    player.list_mod(9, "Loose", *BOTH)
    player.sync()
    adopt(player.old, {**mod_files("Loose", "1.0.0"), config: "{}"})
    (player.old / config).write_text('{"a": 2}', encoding="utf-8")

    result = _start(player, "--no-mods", "--with-mod", "9", "--yes")

    assert "set Loose up again" in result.output
    assert config in result.output
    assert "set Tuned up again" not in result.output


def test_a_mod_that_fails_is_named(player: Moving) -> None:
    """The command still ends well, because everything else was moved."""
    route = player.forge.publish(player.forge.list_mod(8, "Broken"), "2.0.0", {}, spt=FITS_NEW)
    route.mock(return_value=httpx.Response(200, content=b"no archive"))
    player.sync()

    result = _start(player, "--with-mod", "8", "--yes")

    assert result.exit_code == 0
    assert "not moved: Broken: " in result.output
    assert _arrived(player) == ({PLAYED}, {"First", "Tuned"})


def test_stopping_names_the_command_that_goes_on(player: Moving) -> None:
    """The command carries every choice and completes the move.

    The profile was replaced before the stop, so the command does not do that
    again: the player has played it in between.
    """
    player.write_profile(player.old, STARTED, profile_text("Second"))
    player.write_profile(player.new, PLAYED, profile_text("Newer"))

    def interrupt(_: httpx.Request) -> httpx.Response:
        raise KeyboardInterrupt

    route = player.forge.publish(player.forge.list_mod(8, "Extra"), "2.0.0", mod_files("Extra", "2.0.0"), spt=FITS_NEW)
    working = route.return_value
    route.mock(side_effect=interrupt)
    player.sync()
    options = ["--without-profile", STARTED, "--without-mod", "First", "--with-mod", "8", "--share-prefix"]

    stopped = _start(player, *options, answer="y\ny\n")

    assert stopped.exit_code == 130
    command = shlex.split(stopped.output.split("continue with: ")[1])
    assert command == ["sptmod", "move", "start", str(player.old), *options, "--yes"]
    route.mock(return_value=working)
    assert player.profile(player.new, PLAYED).read_text(encoding="utf-8") == profile_text()
    player.write_profile(player.new, PLAYED, profile_text("Played on"))
    assert CliRunner().invoke(app, command[1:]).exit_code == 0
    assert _arrived(player) == ({PLAYED}, {"Tuned", "Extra"})
    assert player.profile(player.new, PLAYED).read_text(encoding="utf-8") == profile_text("Played on")


def test_stopping_carries_the_general_choices_too(player: Moving, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without them the command would move what the player wanted to leave."""

    def interrupt(*_: object, **__: object) -> services.MoveResult:
        raise KeyboardInterrupt

    monkeypatch.setattr(services, "apply_move", interrupt)

    stopped = _start(player, "--no-profiles", "--no-mods", "--yes")

    assert stopped.output.strip().endswith("--no-profiles --no-mods --yes")


def test_a_stop_before_the_profiles_are_done_keeps_the_answer_about_them(
    player: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The player agreed to replace the profile, and that has not happened yet."""
    player.write_profile(player.new, PLAYED, profile_text("Newer"))

    def interrupt(*_: object, **__: object) -> services.MoveResult:
        raise KeyboardInterrupt

    monkeypatch.setattr(services, "apply_move", interrupt)

    stopped = _start(player, "--yes", "--replace-profile", PLAYED)

    assert stopped.output.strip().endswith(f"--replace-profile {PLAYED} --yes")


@pytest.mark.parametrize("options", [[], ["--replace-profile", PLAYED]], ids=["new", "replaced"])
def test_a_killed_move_is_completed_by_the_same_command(
    moving: Moving, monkeypatch: pytest.MonkeyPatch, options: list[str]
) -> None:
    """Killed at any step, the profile is there after the next run.

    Just before the end the profile already lies in the folder, but that
    change is undone first, so the command has to copy it once more.
    """
    if options:
        moving.write_profile(moving.new, PLAYED, profile_text("Newer"))
    moving.sync()

    def move(root: Path) -> services.MoveResult:
        return replace(moving, new=root).apply(profiles=(PLAYED,), replace=(PLAYED,) if options else ())

    def judge(root: Path, _: int) -> list[str]:
        monkeypatch.chdir(root)
        result = _start(moving, *options, "--yes")
        there = replace(moving, new=root).profile(root, PLAYED)
        is_complete = there.is_file() and there.read_text(encoding="utf-8") == profile_text()
        return [] if is_complete and result.exit_code == 0 else [result.output]

    scenario = Scenario(moving.new, move, move, moving.old.parent / "scratch")
    assert not problems_after_every_step(scenario, Fault.KILLED, judge)


def test_a_profile_played_since_the_move_is_only_replaced_after_asking(player: Moving) -> None:
    """The same command must not throw away what the player played in between, but the player can want it."""
    command = ("--no-mods", "--replace-profile", PLAYED)
    player.write_profile(player.new, PLAYED, profile_text("Newer"))
    first = _start(player, *command, "--yes")
    player.write_profile(player.new, PLAYED, profile_text("Played on"))

    second = _start(player, *command, "--yes")
    kept = player.profile(player.new, PLAYED).read_text(encoding="utf-8")
    third = _start(player, *command, answer="y\ny\n")

    assert "kept a copy of the replaced profile" in first.output
    assert kept == profile_text("Played on")
    assert "has changed since" in second.output
    assert "run the command without --yes" in second.output
    assert "kept a copy of the replaced profile" in third.output
    assert player.profile(player.new, PLAYED).read_text(encoding="utf-8") == profile_text()


def test_an_outage_says_what_was_moved_and_how_to_go_on(player: Moving, respx_router: respx.MockRouter) -> None:
    """The plan still reached the Forge, and the first download does not any more."""
    player.write_profile(player.new, PLAYED, profile_text("Newer"))
    route = player.forge.publish(player.forge.list_mod(8, "Extra"), "2.0.0", {}, spt=FITS_NEW)
    route.mock(side_effect=httpx.ConnectError("no network"))
    respx_router.get(url__regex=r".*/ping").mock(side_effect=httpx.ConnectError("no network"))
    player.sync()

    result = _start(player, "--with-mod", "8", "--replace-profile", PLAYED, "--yes")

    assert result.exit_code not in (0, 130)
    for expected in (f"moved profile {PLAYED}", "kept a copy of the replaced profile", "moved First 2.0.0"):
        assert expected in result.output
    (command,) = (line for line in result.output.splitlines() if "continue with: " in line)
    assert command.endswith("--with-mod 8 --yes")


def test_without_the_forge_the_profiles_are_moved_nevertheless(
    player: Moving, respx_router: respx.MockRouter
) -> None:
    """The mods wait for the next run instead of failing one by one."""
    respx_router.get("/mods/dependencies").mock(side_effect=httpx.ReadTimeout("no answer"))

    result = _start(player, "--yes")

    assert result.exit_code == 0
    assert _arrived(player) == ({PLAYED}, set())
    assert "no mod was moved: The Forge cannot be reached" in result.output


def test_waiting_tells_the_three_cases_apart(player: Moving) -> None:
    """Nothing was moved, something is missing, everything is here."""
    before = _move("waiting")
    _start(player, "--no-mods", "--yes")
    between = _move("waiting")
    player.port(player.forge.list_mod(2, "Late"))
    _start(player, "--with-mod", "5", "--yes")
    after = _move("waiting")

    assert "nothing was moved" in before.output
    assert "First" in between.output
    assert "every mod of the old installation is here" in after.output


def test_waiting_says_when_the_mod_list_is_missing(player: Moving) -> None:
    """Otherwise a mod would look as if it had no version."""
    _start(player, "--no-mods", "--yes")
    player.forge.db_path.unlink()

    result = _move("waiting")

    assert result.exit_code == 0
    assert "note: The mod list has not been downloaded yet" in result.output


def test_the_app_plans_moves_and_asks_what_is_left(player: Moving) -> None:
    """The three functions answer through ``sptmod rpc``, the long ones with their progress."""
    request = {"path": str(player.new), "source": str(player.old)}

    _, planned = invoke_rpc("plan_move", {**request, "operation_id": "op-1"})
    _, applied = invoke_rpc("apply_move", {**request, "profiles": [PLAYED], "mods": [1]})
    _, waiting = invoke_rpc("list_waiting_mods", {"path": str(player.new)})

    assert_progress_then_result(planned)
    assert_progress_then_result(applied)
    plan, result = planned[-1]["data"], applied[-1]["data"]
    assert (plan["operation_id"], plan["profiles"][0]["state"]) == ("op-1", "ready")
    assert {mod["names"][0]: mod["state"] for mod in plan["mods"]}["Twin"] == "unlinked"
    assert (result["profiles"], result["mods"]) == ([PLAYED], [{"name": "First", "forge_id": 1, "version": "2.0.0"}])
    assert [mod["names"] for mod in waiting[-1]["data"]["mods"]] == [["Late"], ["Tuned"], ["Twin"]]

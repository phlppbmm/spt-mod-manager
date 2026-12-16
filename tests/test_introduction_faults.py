"""Setup and the return to it, ended or hindered at every step they take.

Both work on folders the player cannot afford to lose. Setup may leave no trace
when it fails, and whatever it left when it was killed must not stop the next
attempt; the return ends completely old or completely new like every other
operation. ``fault_injection`` disturbs each step in turn.
"""

from pathlib import Path

import pytest

from fault_injection import Fault, Scenario, problems_after_every_step, problems_at_every_step
from game_sequences import MODS, PLUGINS, mod_archive, write_files
from introduction import ALREADY_SET_UP, RefusedError, active_mods, return_to_setup, set_up
from modded_installations import CONFIGS, changed_by_setup, changes_between, everything, without
from sptmod.core import services

pytestmark = pytest.mark.timeout(180)

ALPHA = f"{MODS}/Alpha"
BETA = f"{PLUGINS}/Beta"
PROFILE = "SPT/user/profiles/abc.json"


@pytest.fixture
def game(tmp_path: Path) -> Path:
    """A small folder nobody set up yet, with a server mod, a plugin, settings and a profile."""
    root = tmp_path / "template"
    write_files(
        root,
        {
            "SPT/SPT_Data/configs/core.json": '{"sptVersion": "4.0.1"}',
            f"{ALPHA}/package.json": '{"name": "Alpha", "version": "1.0.0"}',
            f"{ALPHA}/config.json": b'{"edited": true}\r\n',
            f"{BETA}/package.json": '{"name": "Beta", "version": "2.0.0"}',
            f"{CONFIGS}/beta.cfg": "by hand\r\n",
            PROFILE: "{}",
        },
    )
    return root


@pytest.mark.parametrize(
    ("adopt", "fault"),
    [(True, Fault.KILLED), (True, Fault.REFUSED), (True, Fault.DISK_FULL), (False, Fault.KILLED)],
    ids=["killed", "refused", "disk-full", "killed-adopting-nothing"],
)
def test_setup_disturbed_at_any_step_can_be_repeated(game: Path, tmp_path: Path, adopt: bool, fault: Fault) -> None:
    """No step costs a file, and the next attempt ends with everything set up.

    A setup that failed leaves no trace. After one that was killed the next
    attempt either completes it or finds it complete: the mods are listed and
    can be taken out, and going back to the state at setup is possible.
    """
    before = everything(game)
    expected = {ALPHA: ("Alpha", "1.0.0"), BETA: ("Beta", "2.0.0")} if adopt else {}

    def judge(root: Path, ended: int) -> list[str]:
        found = changes_between(before, everything(root)) if ended > 0 else changed_by_setup(before, root)
        if ended > 0 and (root / ".git").exists():
            found.append("the failed setup left its records behind")
        try:
            set_up(root, adopt=adopt)
        except RefusedError as error:
            if error.code != ALREADY_SET_UP:
                return [*found, f"setup cannot be repeated: {error}"]
        if active_mods(root) != expected:
            return [*found, f"the mods are {active_mods(root)}"]
        if not adopt:
            services.adopt_mod(root, Path(ALPHA))
        services.disable_mod(root, "Alpha")
        found += changed_by_setup(without(before, ALPHA), root)
        return_to_setup(root)
        return found + changed_by_setup(before, root)

    scenario = Scenario(
        template=game,
        operation=lambda root: set_up(root, adopt=adopt),
        follow_up=services.list_mods,
        scratch=tmp_path / "scratch",
    )
    assert problems_after_every_step(scenario, fault, judge) == []


@pytest.mark.parametrize("fault", list(Fault))
def test_the_return_to_setup_disturbed_at_any_step_is_old_or_new(game: Path, tmp_path: Path, fault: Fault) -> None:
    """The folder is completely as before the return or completely as at setup.

    A mod installed since, one removed since, edited settings and progress in
    a profile are all part of the one switch.
    """
    set_up(game, adopt=True)
    services.install_from_archive(
        game, mod_archive(tmp_path / "more", "Newcomer", "1.0.0", {f"{PLUGINS}/Newcomer/new.dll": "MZ"})
    )
    services.remove_mod(game, "Alpha")
    write_files(game, {f"{CONFIGS}/beta.cfg": "changed", PROFILE: '{"played": true}'})
    scenario = Scenario(
        template=game,
        operation=return_to_setup,
        follow_up=lambda root: services.disable_mod(root, "Beta"),
        scratch=tmp_path / "scratch",
    )

    assert problems_at_every_step(scenario, fault) == []

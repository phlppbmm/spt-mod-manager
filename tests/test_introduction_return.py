"""Going back to the state a folder was in when sptmod was set up on it.

The point of introduction is the earliest state a player can return to, and
they have to get exactly that: every managed file byte for byte, the mods that
were there, and the profiles of that day, with the current ones kept as copies.
Each test changes a folder the way months of playing do and goes back.
"""

import contextlib
import hashlib
import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import pytest
import respx
from typer.testing import CliRunner

from conftest import clean_repo_at
from fixture_types import ClientFactory, MakeArchive
from fixtures_spt import BUILD, SptReleaseSource
from game_sequences import MODS, PLUGINS, ForgeShelf, capture, git, mod_archive, write_files
from introduction import (
    RefusedError,
    active_mods,
    adopt_one,
    is_plain,
    plan_return,
    return_to_setup,
    set_up,
)
from modded_installations import (
    CONFIGS,
    Entry,
    build_modded,
    changed_by_setup,
    everything,
    is_recordable,
)
from spt_installation import BOTH_LAYOUTS, SERIES_4_0, SERIES_4_1, Series, build_installation
from sptmod.cli import app
from sptmod.core import game_dir, services

pytestmark = pytest.mark.timeout(90)

PROFILES = "SPT/user/profiles"
GOOD = f"{MODS}/Good"
PLAYED = json.dumps({"characters": {"pmc": {"Info": {"Level": 40}}}})


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that recommends whatever release a test published last."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


@pytest.fixture
def small(tmp_path: Path) -> Path:
    """An untouched installation with one server mod, one plugin, settings and two profiles."""
    root = build_installation(tmp_path / "game", SERIES_4_0)
    write_files(
        root,
        {
            f"{GOOD}/package.json": '{"name": "Good", "version": "1.0.0"}',
            f"{GOOD}/config/config.json": b'{"edited": "before setup"}\r\n',
            f"{PLUGINS}/Other.dll": "MZ other",
            f"{CONFIGS}/other.cfg": "before setup\r\n",
            f"{PROFILES}/second.json": '{"characters": {}}',
        },
    )
    return root


def _play_for_months(root: Path, series: Series, forge: ForgeShelf) -> None:
    """Do everything to the corpus that can happen to it between setup and return.

    The last changes are not secured yet, as after every session.
    """
    mods, profiles = f"{series.runtime}/user/mods", f"{series.runtime}/user/profiles"
    forge.install(root, "Newcomer", "1.0.0", {f"{PLUGINS}/Newcomer/new.dll": "MZ 1", f"{CONFIGS}/newcomer.cfg": "1"})
    forge.upgrade(root, "Newcomer", "2.0.0", {f"{PLUGINS}/Newcomer/newer.dll": "MZ 2"})
    services.disable_mod(root, "NoPackage")
    services.remove_mod(root, "AcmeTrader", force=True)
    services.disable_mod(root, "Loose")
    services.enable_mod(root, "Loose")
    write_files(
        root,
        {
            f"{PLUGINS}/ClientFolder/settings.json": '{"edited": "again"}',
            f"{PLUGINS}/ClientFolder/cache/generated.bin": "written while playing",
            f"{PLUGINS}/Newcomer/generated.bin": "written while playing",
            f"{mods}/SelfIgnored/unix.txt": "changed",
            f"{CONFIGS}/BepInEx.cfg": "[Logging]\nEnabled = true\n",
            f"{CONFIGS}/added-later.cfg": "new",
            f"{profiles}/abc.json": PLAYED,
            f"{profiles}/new-player.json": PLAYED,
        },
    )


def _copies_of_profiles(root: Path, runtime: str) -> dict[str, list[str]]:
    """Return the contents of the profile copies below the game's backups folder."""
    found: dict[str, list[str]] = {}
    for copy in (root / runtime / "user/profiles/backups").rglob("*.json"):
        found.setdefault(copy.name, []).append(copy.read_text(encoding="utf-8"))
    return found


@pytest.mark.parametrize("series", BOTH_LAYOUTS)
def test_months_later_everything_is_as_it_was_at_setup(tmp_path: Path, series: Series, shelf: ForgeShelf) -> None:
    """After installs, updates, switched mods, edits and play one call restores the day of setup.

    Files and the mod list are those of setup, the progress made since lies in
    the game's backups folder, the mods work, and it works a second time.
    """
    root = build_modded(tmp_path / "game", series)
    before = everything(root)
    set_up(root, adopt=True)
    listed = active_mods(root)

    for _ in range(2):
        _play_for_months(root, series, shelf)
        return_to_setup(root)
        assert not changed_by_setup(before, root)
        assert active_mods(root) == listed
        assert not _unrecorded(root)
        copies = _copies_of_profiles(root, series.runtime)
        assert PLAYED in copies["abc.json"]
        assert PLAYED in copies["new-player.json"]


def _unrecorded(root: Path) -> list[Path]:
    """Return the files of the folder that differ from what is recorded."""
    report = services.status(root)
    return [
        *report.modified_profiles,
        *report.modified_configs,
        *report.modified_mod_settings,
        *report.game_files_changed,
        *report.other_modified,
        *report.other_untracked,
    ]


@pytest.mark.parametrize("adopt", [False, True], ids=["nothing-adopted", "all-adopted"])
def test_the_recorded_state_holds_every_managed_file(tmp_path: Path, adopt: bool) -> None:
    """Everything the player loses after setup comes back, adopted or not.

    All mods, settings and profiles are deleted by hand, links and the files of
    a developer's own copy included. Only what nobody could record is left
    alone, because it would stay gone.
    """
    series = SERIES_4_1
    root = build_modded(tmp_path / "game", series)
    before = everything(root)
    set_up(root, adopt=adopt)
    managed = ("BepInEx/plugins/", "BepInEx/patchers/", f"{CONFIGS}/", f"{series.runtime}/user/")
    lost = [
        path
        for path, (kind, _, _) in before.items()
        if kind in ("file", "link") and path.startswith(managed) and "/logs/server" not in path and is_recordable(path)
    ]
    for path in lost:
        (root / path).unlink()

    return_to_setup(root)

    assert len(lost) > 30
    assert not changed_by_setup(before, root)


def _install_over_an_adopted_mod(root: Path, work: Path) -> None:
    """Install a newer release over a mod that was there at setup."""
    archive = mod_archive(work, "Good", "9.0.0", {f"{GOOD}/new.js": "x", f"{GOOD}/config/config.json": "{}"})
    services.install_from_archive(root, archive, force=True)


def _remove_every_mod(root: Path, work: Path) -> None:
    """Remove all mods that were there at setup, so their folders are gone."""
    del work
    for name, _ in active_mods(root).values():
        services.remove_mod(root, name, force=True)


def _lose_a_profile(root: Path, work: Path) -> None:
    """Delete a profile and play on with the other one."""
    del work
    (root / PROFILES / "second.json").unlink()
    write_files(root, {f"{PROFILES}/abc.json": PLAYED})


def _secure_the_edits(root: Path, work: Path) -> None:
    """Edit settings and have the result recorded."""
    del work
    write_files(root, {f"{GOOD}/config/config.json": "{}", f"{CONFIGS}/other.cfg": "other\n"})
    services.snapshot(root)


@pytest.mark.parametrize(
    "change", [_install_over_an_adopted_mod, _remove_every_mod, _lose_a_profile, _secure_the_edits]
)
def test_single_changes_are_taken_back(small: Path, tmp_path: Path, change: Callable[[Path, Path], None]) -> None:
    """Each change alone is taken back completely, and the mods can be switched afterwards."""
    before = everything(small)
    set_up(small, adopt=True)
    listed = active_mods(small)
    change(small, tmp_path / "more")
    assert changed_by_setup(before, small)

    return_to_setup(small)

    assert not changed_by_setup(before, small)
    assert active_mods(small) == listed
    services.disable_mod(small, "Good")
    assert not (small / GOOD).exists()
    services.enable_mod(small, "Good")
    assert not changed_by_setup(before, small)


def test_a_mod_adopted_after_setup_is_still_there_after_the_return(small: Path) -> None:
    """Adopting later does not make a mod one that was installed since.

    Its files belong to the state at setup, so they come back even when the mod
    was removed in between. One that was never adopted returns as just that: it
    is still offered, and adopting it works.
    """
    before = everything(small)
    set_up(small, adopt=False)
    services.adopt_mod(small, Path(GOOD))
    services.remove_mod(small, "Good", force=True)

    return_to_setup(small)

    assert not changed_by_setup(before, small)
    other = f"{PLUGINS}/Other.dll"
    assert other not in active_mods(small)
    assert other in [mod.path.as_posix() for mod in services.status(small).manual_mods]
    adopt_one(small, other)
    assert active_mods(small)[other] == ("Other", "0.0.0")


def _recorded_contents(root: Path) -> set[tuple[str, str]]:
    """Return path and content hash of every file any recorded step holds."""
    found: set[tuple[str, str]] = set()
    for commit in git(root, "rev-list", "HEAD").split():
        for line in git(root, "ls-tree", "-r", "-z", commit).split("\0")[:-1]:
            described, _, path = line.partition("\t")
            found.add((path, described.split(" ")[2]))
    return found


def test_files_sptmod_does_not_manage_neither_stop_the_return_nor_get_lost(small: Path) -> None:
    """Mods copied in by hand and files deleted by hand are no reason to refuse.

    The return is the way out of a folder that went wrong, so it has to work in
    exactly such a folder. The plan names the hand-copied mods among what goes,
    and every file that was there before is still in the recorded history.
    """
    before = everything(small)
    set_up(small, adopt=False)
    adopt_one(small, GOOD)
    services.adopt_mod(small, Path(PLUGINS, "Other.dll"), version_override="3.0.0")
    listed = active_mods(small)
    (small / PLUGINS / "Other.dll").unlink()
    (small / GOOD / "package.json").unlink()
    write_files(
        small,
        {
            f"{MODS}/ByHand/package.json": '{"name": "ByHand", "version": "1.0.0"}',
            f"{MODS}/ByHand/.gitignore": "*\n",
            f"{MODS}/ByHand/text.txt": b"one\r\ntwo\n",
            f"{PLUGINS}/LooseByHand.dll": b"MZ\x00by hand",
            f"{GOOD}/config/config.json": "changed",
            f"{PROFILES}/abc.json": PLAYED,
        },
    )
    there = {
        (path, hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest())
        for path, (kind, _, content) in everything(small).items()
        if kind == "file" and path.startswith((f"{MODS}/", f"{PROFILES}/", "BepInEx/"))
    }

    going = plan_return(small).going
    return_to_setup(small)

    assert len(going) == 2
    assert all("ByHand" in entry for entry in going)
    assert sum("LooseByHand" in entry for entry in going) == 1
    assert not changed_by_setup(before, small)
    assert active_mods(small) == listed
    assert not there - _recorded_contents(small)


@pytest.mark.parametrize("series", BOTH_LAYOUTS)
def test_an_spt_change_is_taken_back_as_well(
    tmp_path: Path, db_path: Path, series: Series, *, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """The program files of the day of setup return, and sptmod knows their version.

    Profiles of a newer SPT do not work with the older one, so going back to
    the old profiles without the old SPT would leave neither usable.
    """
    root = build_installation(tmp_path / "game", series)
    write_files(root, {f"{PLUGINS}/Other.dll": "MZ other"})
    before = everything(root)
    set_up(root, adopt=True)
    release = make_archive(series.release(series.newer), "zip")
    spt_release_source.offer(release, version=series.newer, client_build=BUILD)
    services.apply_spt_release(root, series.newer, db_path=db_path, allow_incompatible_mods=True)
    assert services.status(root).spt_version == series.newer

    return_to_setup(root)

    assert not changed_by_setup(before, root)
    assert services.status(root).spt_version == series.installed
    assert list(active_mods(root)) == [f"{PLUGINS}/Other.dll"]


def test_the_plan_names_what_the_return_changes(small: Path, tmp_path: Path) -> None:
    """The player sees which mods go, which come back and whose progress is affected.

    Asking changes nothing, and a mod nothing happened to is not named.
    """
    set_up(small, adopt=True)
    services.install_from_archive(small, mod_archive(tmp_path / "more", "Newcomer", "1.0.0", {}))
    services.remove_mod(small, "Good", force=True)
    write_files(small, {f"{PROFILES}/abc.json": PLAYED, f"{PROFILES}/new.json": PLAYED})
    state, history = everything(small), [commit.hash for commit in services.history(small)]

    plan = plan_return(small)

    assert plan.available
    assert datetime.fromisoformat(plan.date).year >= 2026
    assert (plan.going, plan.coming_back) == (["Newcomer"], ["Good"])
    assert (plan.profiles, plan.profiles_going) == (["abc.json"], ["new.json"])
    assert not changed_by_setup(state, small)
    assert [commit.hash for commit in services.history(small)] == history


def test_nothing_to_take_back_is_said_and_changes_nothing(small: Path) -> None:
    """Right after setup the return reports that nothing has changed since."""
    set_up(small, adopt=True)
    state, history = everything(small), capture(small).history

    notice = return_to_setup(small)

    assert is_plain(notice)
    assert not changed_by_setup(state, small)
    assert capture(small).history == history
    exit_code, output = _return_by_command(small, "--yes")
    assert exit_code == 0
    assert "".join(notice.split()) in "".join(output.split())
    assert not _copies_of_profiles(small, "SPT")


# --- refused ------------------------------------------------------------------


def _return_by_command(root: Path, *arguments: str, answer: str = "") -> tuple[int, str]:
    """Run ``sptmod restore-setup`` in the game folder; return exit code and output."""
    with contextlib.chdir(root):
        result = CliRunner().invoke(app, ["restore-setup", *arguments], input=answer)
    return result.exit_code, result.output


def test_a_folder_an_older_version_set_up_says_it_is_not_available(small: Path) -> None:
    """Such a folder never recorded the state at setup, and nothing pretends it did.

    The plan gives the reason, the operation refuses with it, the command line
    prints it, and the folder stays as it is.
    """
    clean_repo_at(small)
    write_files(small, {f"{PROFILES}/abc.json": PLAYED})
    state = everything(small)

    plan = plan_return(small)
    with pytest.raises(RefusedError) as refusal:
        return_to_setup(small)
    exit_code, output = _return_by_command(small, "--yes")

    assert not plan.available
    assert is_plain(plan.reason)
    assert refusal.value.code not in ("INTERNAL_ERROR", "VALIDATION_ERROR")
    assert is_plain(str(refusal.value))
    assert exit_code != 0
    assert "".join(plan.reason.split()) in "".join(output.split())
    assert not changed_by_setup(state, small)


def _changed_since_setup(root: Path) -> dict[str, Entry]:
    """Set the folder up, change settings and a profile, and return its state."""
    set_up(root, adopt=True)
    write_files(root, {f"{CONFIGS}/other.cfg": "changed", f"{PROFILES}/abc.json": PLAYED})
    return everything(root)


def test_the_return_is_refused_while_the_game_runs(small: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Files are never replaced under a running game, and no copy of a profile is left behind."""
    state = _changed_since_setup(small)
    monkeypatch.setattr(game_dir, "running_game_processes", lambda: ["SPT.Server.exe"])

    with pytest.raises(RefusedError, match="running") as refusal:
        return_to_setup(small)

    assert refusal.value.code == "GAME_RUNNING"
    assert not changed_by_setup(state, small)
    assert not _copies_of_profiles(small, "SPT")


def test_the_command_asks_before_it_goes_back(small: Path) -> None:
    """Declined it changes nothing; confirmed, or with ``--yes``, it restores the folder."""
    before = everything(small)
    state = _changed_since_setup(small)

    _, question = _return_by_command(small, answer="n\n")
    assert "abc" in question
    assert not changed_by_setup(state, small)

    exit_code, output = _return_by_command(small, answer="y\n")
    assert exit_code == 0, output
    assert not changed_by_setup(before, small)

    write_files(small, {f"{CONFIGS}/other.cfg": "changed again"})
    exit_code, output = _return_by_command(small, "--yes")
    assert exit_code == 0, output
    assert not changed_by_setup(before, small)

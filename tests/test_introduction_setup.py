"""Setting sptmod up on an installation somebody already plays on.

Nobody starts with an empty folder: there are mods of every kind, edited
settings and profiles with progress. Setup has to leave every byte of it alone,
take every mod under control that can be, name every other one with its reason,
and refuse as a whole only where nothing may be touched. The corpus of
``modded_installations`` holds one specimen of everything that went wrong.
"""

import contextlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from game_sequences import MODS, PLUGINS, Files, git, managed_files, mod_archive, write_files
from introduction import (
    ALREADY_SET_UP,
    RefusedError,
    active_mods,
    adopt_one,
    is_plain,
    return_to_setup,
    set_up,
)
from modded_installations import (
    BAD_NAME,
    CONFIGS,
    PATCHERS,
    adoptable,
    build_modded,
    changed_by_setup,
    changes_between,
    everything,
    hostile_git_settings,
    make_developer_copy,
    unmanageable,
    without,
)
from spt_installation import BOTH_LAYOUTS, SERIES_4_0, SERIES_4_1, Series, build_installation
from sptmod.cli import app
from sptmod.core import game_dir, services
from sptmod.core.errors import DirtyTreeError

pytestmark = pytest.mark.timeout(90)

GOOD = f"{MODS}/Good"

# A way to set up a folder and adopt its mods: returns what was reported as not
# manageable, with the reasons, as one text per path or one text for all.
type Way = Callable[[Path, Series], dict[str, str]]


def _through_the_app(root: Path, series: Series) -> dict[str, str]:
    """Set up without adopting, then adopt mod after mod like the setup screen."""
    del series
    before = everything(root)
    result = set_up(root, adopt=False)
    assert not changes_between(before, everything(root))
    assert not active_mods(root)
    refused = dict(result.refused)
    for path in result.found:
        try:
            adopt_one(root, path)
        except RefusedError as error:
            refused.setdefault(path, str(error))
    return refused


def _all_at_once(root: Path, series: Series) -> dict[str, str]:
    """Adopt everything that is there as part of the setup."""
    del series
    return set_up(root, adopt=True).refused


def _by_list(root: Path, series: Series) -> dict[str, str]:
    """Adopt an explicit list as part of the setup.

    What cannot be managed is reported whether it is on the list or not: the
    undecodable name is not, because no request can carry it.
    """
    paths = [specimen.path for specimen in adoptable(series.runtime)]
    reportable = unmanageable(series.runtime)
    reportable.pop()
    return set_up(root, adopt=[*paths, *reportable]).refused


def _on_the_command_line(*arguments: str, answers: str = "") -> Way:
    """Set up with ``sptmod init``; the output stands for every reported mod."""

    def run(root: Path, series: Series) -> dict[str, str]:
        result = CliRunner().invoke(app, ["init", str(root), *arguments], input=answers)
        assert result.exit_code == 0, result.output
        output = "".join(result.output.split())
        return {path: "named" for path in unmanageable(series.runtime) if path in output}

    return run


@pytest.mark.parametrize("series", BOTH_LAYOUTS)
@pytest.mark.parametrize(
    "way",
    [
        pytest.param(_through_the_app, id="app"),
        pytest.param(_all_at_once, id="all"),
        pytest.param(_by_list, id="list"),
        pytest.param(_on_the_command_line("--yes"), id="cli-yes"),
        pytest.param(_on_the_command_line(answers="y\n" * 40), id="cli-asking"),
    ],
)
def test_every_mod_is_adopted_or_reported_and_no_file_changes(tmp_path: Path, series: Series, way: Way) -> None:
    """Each way of setting up ends with the same mods listed and the folder as it was.

    Names and versions come from the metadata, the DLL or the file name; mods
    of the same name stay apart. The four mods that cannot be managed are named
    in plain words and never end the setup.
    """
    root = build_modded(tmp_path / "game", series)
    before = everything(root)

    refused = way(root, series)

    assert not changes_between(before, everything(root))
    expected = adoptable(series.runtime)
    listed = active_mods(root)
    assert sorted(listed) == sorted(specimen.path for specimen in expected)
    assert {path: version for path, (_, version) in listed.items()} == {mod.path: mod.version for mod in expected}
    names = {path: name for path, (name, _) in listed.items()}
    assert {mod.path: names[mod.path] for mod in expected if not mod.shares_name} == {
        mod.path: mod.name for mod in expected if not mod.shares_name
    }
    assert all(names[mod.path].casefold().startswith(mod.name.casefold()) for mod in expected)
    assert len({name.casefold() for name in names.values()}) == len(expected)
    for path in unmanageable(series.runtime):
        reasons = [reason for reported, reason in refused.items() if reported.startswith(path)]
        assert len(reasons) == 1, f"{path} was not reported once: {refused}"
        assert is_plain(reasons[0]), reasons[0]


@pytest.mark.parametrize("series", BOTH_LAYOUTS)
def test_adopted_mods_can_be_disabled_enabled_and_removed(tmp_path: Path, series: Series) -> None:
    """Every adopted mod leaves completely, and comes back byte for byte.

    Removing is tried on a mod the profiles use, on one of two namesakes and on
    a single DLL. The neighbours, the mods that were not adopted, the settings and the
    profiles stay as they are the whole time.
    """
    root = build_modded(tmp_path / "game", series)
    before = everything(root)
    set_up(root, adopt=True)
    names = {path: name for path, (name, _) in active_mods(root).items()}
    assert sorted(names) == sorted(specimen.path for specimen in adoptable(series.runtime))

    left = before
    for path, name in names.items():
        services.disable_mod(root, name)
        left = without(left, path)
        assert not changes_between(left, everything(root)), f"after disabling {name}"
    for name in names.values():
        services.enable_mod(root, name)
    assert not changes_between(before, everything(root))
    removed = [f"{series.runtime}/user/mods/acme-trader", f"{PLUGINS}/Combined", f"{PATCHERS}/Patch.dll"]
    for path in removed:
        services.remove_mod(root, names[path], force=True)

    assert not changes_between(without(before, *removed), everything(root))
    assert active_mods(root).keys() == names.keys() - set(removed)


def test_mods_left_alone_do_not_stand_in_the_way(tmp_path: Path) -> None:
    """Without adopting anything the player can install, and adopt later.

    What was there at setup is known and accounted for. A mod copied in by hand
    afterwards is not, and still stops the next operation with its name.
    """
    root = build_modded(tmp_path / "game", SERIES_4_1)
    before = everything(root)
    set_up(root, adopt=False)
    archive = mod_archive(tmp_path / "more", "Newcomer", "1.0.0", {f"{PLUGINS}/Newcomer/new.dll": "MZ"})

    services.install_from_archive(root, archive)
    services.disable_mod(root, "Newcomer")
    assert not changes_between(before, everything(root))

    adopt_one(root, f"{PLUGINS}/ClientFolder")
    with contextlib.chdir(root):
        result = CliRunner().invoke(app, ["adopt", f"{PATCHERS}/Patch.dll"])
    assert result.exit_code == 0, result.output
    assert active_mods(root) == {
        f"{PLUGINS}/ClientFolder": ("ClientFolder", "2.3.4"),
        f"{PATCHERS}/Patch.dll": ("Patch", "0.9.0"),
    }
    services.disable_mod(root, "Patch")
    assert not changes_between(without(before, f"{PATCHERS}/Patch.dll"), everything(root))

    write_files(root, {f"{PLUGINS}/ByHand/hand.dll": "MZ"})
    with pytest.raises(DirtyTreeError, match="ByHand") as refusal:
        services.enable_mod(root, "Patch")
    assert "Combined" not in str(refusal.value)


def _a_developer_copy(folder: Path) -> None:
    """Make the mod folder itself somebody's own repository."""
    write_files(folder, {"package.json": '{"name": "Odd", "version": "1.0.0"}'})
    make_developer_copy(folder)


def _a_file_nobody_may_read(folder: Path) -> None:
    """Put a file into the mod that only another user could read."""
    write_files(folder, {"package.json": '{"name": "Odd", "version": "1.0.0"}', "secret.bin": "x"})
    (folder / "secret.bin").chmod(0)


def _a_developer_copy_inside(folder: Path) -> None:
    """Put somebody's own repository into a subfolder of the mod."""
    write_files(folder, {"package.json": '{"name": "Odd", "version": "1.0.0"}', "library/code.js": "x"})
    make_developer_copy(folder / "library")


def _a_link_to_nowhere(folder: Path) -> None:
    """Leave a link whose target is gone in place of the mod folder."""
    folder.parent.mkdir(exist_ok=True)
    folder.symlink_to(folder.parent / "gone")


def _holding(files: Files) -> Callable[[Path], None]:
    """Return a builder writing ``files`` into the mod folder."""
    return lambda folder: write_files(folder, files)


@pytest.mark.parametrize(
    ("build", "has_to_be_adopted"),
    [
        pytest.param(_holding({"package.json": b'{"name": "\xff\xfe"}'}), True, id="metadata-in-another-encoding"),
        pytest.param(_holding({"package.json": "[]"}), True, id="metadata-is-a-list"),
        pytest.param(_holding({"package.json": '{"name": 7, "version": {}}'}), True, id="metadata-of-wrong-types"),
        pytest.param(_holding({"package.json/inner.txt": "x"}), True, id="metadata-is-a-folder"),
        pytest.param(
            _holding({"package.json": '{"name": "two\\nlines", "version": "1\\n2"}'}), None, id="name-of-two-lines"
        ),
        pytest.param(_holding({"fine.js": "x", "two\nlines.js": "x"}), False, id="file-name-of-two-lines"),
        pytest.param(_holding({"fine.js": "x", BAD_NAME: "x"}), False, id="one-undecodable-file"),
        pytest.param(_holding({"package.json": '{"name": "good", "version": "2.0.0"}'}), True, id="name-in-use"),
        pytest.param(_holding({".gitignore": "*\n", "mod.js": "x"}), True, id="hides-its-own-files"),
        pytest.param(_a_developer_copy, False, id="developer-copy"),
        pytest.param(_a_file_nobody_may_read, False, id="unreadable-file"),
        pytest.param(_a_developer_copy_inside, None, id="developer-copy-inside"),
        pytest.param(_a_link_to_nowhere, False, id="link-to-nowhere"),
    ],
)
def test_one_odd_mod_never_ends_the_setup(
    tmp_path: Path, build: Callable[[Path], None], has_to_be_adopted: bool | None
) -> None:
    """The good mod next to it is adopted, and the odd one is adopted or reported.

    Adopted counts only if it then can be disabled and enabled without a trace.
    Where the design leaves open which of the two it is, either will do.
    """
    root = build_installation(tmp_path / "game", SERIES_4_0)
    write_files(root, {f"{GOOD}/package.json": '{"name": "Good", "version": "1.0.0"}'})
    odd = f"{MODS}/Odd"
    build(root / odd)
    before = everything(root)

    refused = set_up(root, adopt=True).refused

    assert not changed_by_setup(before, root)
    listed = active_mods(root)
    assert listed[GOOD][1] == "1.0.0"
    adopted = odd in listed
    assert adopted != (odd in refused)
    assert has_to_be_adopted in (None, adopted)
    if adopted:
        services.disable_mod(root, listed[odd][0])
        assert not changed_by_setup(without(before, odd), root)
        services.enable_mod(root, listed[odd][0])
    else:
        assert is_plain(refused[odd])
        services.disable_mod(root, listed[GOOD][0])
        services.enable_mod(root, listed[GOOD][0])
    assert not changed_by_setup(before, root)


def test_the_players_git_settings_do_not_affect_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With signing, hooks, excludes and line endings set for other work, nothing differs.

    Setup, switching a mod and the return to setup leave the bytes alone, for
    files with line endings of every kind.
    """
    root = build_modded(tmp_path / "game", SERIES_4_1)
    before = everything(root)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(hostile_git_settings(tmp_path / "player")))

    set_up(root, adopt=True)

    assert len(active_mods(root)) == len(adoptable(SERIES_4_1.runtime))
    services.disable_mod(root, "AcmeTrader")
    services.disable_mod(root, "SelfIgnored")
    return_to_setup(root)
    assert not changes_between(before, everything(root))


# --- refused as a whole -------------------------------------------------------


@pytest.mark.parametrize("adopt", [False, True], ids=["adopting-nothing", "adopting-all"])
@pytest.mark.parametrize("program", ["SPT.Server.exe", "EscapeFromTarkov.exe"])
def test_setup_is_refused_while_the_game_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str, adopt: bool
) -> None:
    """A running server or game changes files, so no consistent state can be recorded.

    Nothing is written; once the program is closed the same setup works.
    """
    root = build_installation(tmp_path / "game", SERIES_4_1)
    write_files(root, {f"{PLUGINS}/Loose.dll": "MZ"})
    before = everything(root)
    running = [program]
    monkeypatch.setattr(game_dir, "running_game_processes", lambda: running)

    with pytest.raises(RefusedError, match="running") as refusal:
        set_up(root, adopt=adopt)

    assert refusal.value.code == "GAME_RUNNING"
    assert not changes_between(before, everything(root))
    assert not (root / ".git").exists()
    running.clear()
    set_up(root, adopt=adopt)
    assert services.status(root).spt_version == SERIES_4_1.installed


def _bookkeeping(root: Path) -> dict[str, bytes]:
    """Read every file of the repository lying in the game folder."""
    folder = root / ".git"
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@pytest.mark.parametrize("adopt", [False, True], ids=["adopting-nothing", "adopting-all"])
def test_a_folder_under_somebody_elses_repository_is_not_touched(tmp_path: Path, adopt: bool) -> None:
    """A player's own repository stays byte for byte, work in progress included.

    The answer must not be that the folder is set up already: the app would
    walk straight in and work on a history that is not its own.
    """
    root = build_installation(tmp_path / "game", SERIES_4_0)
    write_files(root, {".gitignore": "*.dll\n", f"{CONFIGS}/mine.cfg": "first", f"{GOOD}/package.json": "{}"})
    git(root, "init", "--quiet")
    git(root, "config", "user.email", "player@example.invalid")
    git(root, "config", "maintenance.auto", "false")
    git(root, "add", "--", ".gitignore", CONFIGS)
    git(root, "commit", "--quiet", "--message", "my own backup")
    write_files(root, {f"{CONFIGS}/mine.cfg": "second"})
    git(root, "add", "--", CONFIGS)
    before, recorded = everything(root), _bookkeeping(root)

    with pytest.raises(RefusedError) as refusal:
        set_up(root, adopt=adopt)

    assert refusal.value.code not in (ALREADY_SET_UP, "INTERNAL_ERROR")
    assert str(refusal.value).strip()
    assert not changes_between(before, everything(root))
    assert _bookkeeping(root) == recorded


def _stage_a_file(root: Path) -> None:
    """Prepare a first commit that was not made yet."""
    git(root, "add", "--", "SPT/SPT_Data")


def _name_a_remote(root: Path) -> None:
    """Say where the folder is going to be published."""
    git(root, "remote", "add", "origin", "https://example.invalid/backup")


@pytest.mark.parametrize("begin", [_stage_a_file, _name_a_remote])
def test_a_repository_somebody_just_began_is_not_touched(tmp_path: Path, begin: Callable[[Path], None]) -> None:
    """Without a single commit a repository with work or a remote still has an owner.

    Only an empty one can be what a killed setup left behind.
    """
    root = build_installation(tmp_path / "game", SERIES_4_0)
    write_files(root, {f"{GOOD}/package.json": '{"name": "Good", "version": "1.0.0"}'})
    git(root, "init", "--quiet")
    begin(root)
    before, recorded = everything(root), _bookkeeping(root)

    with pytest.raises(RefusedError) as refusal:
        set_up(root, adopt=True)

    assert refusal.value.code not in (ALREADY_SET_UP, "INTERNAL_ERROR")
    assert not changes_between(before, everything(root))
    assert _bookkeeping(root) == recorded


def test_an_empty_repository_of_a_killed_setup_is_continued(tmp_path: Path) -> None:
    """A setup killed right after its first step must not lock the player out."""
    root = build_installation(tmp_path / "game", SERIES_4_0)
    write_files(root, {f"{GOOD}/package.json": '{"name": "Good", "version": "1.0.0"}'})
    git(root, "init", "--quiet")
    before = everything(root)

    set_up(root, adopt=True)

    assert active_mods(root) == {GOOD: ("Good", "1.0.0")}
    assert not changed_by_setup(before, root)


def test_a_repository_around_the_game_folder_is_left_alone(tmp_path: Path) -> None:
    """A game folder inside somebody's repository gets records of its own.

    Work in progress in the outer repository stays exactly as it is, through
    setup and through switching a mod.
    """
    write_files(tmp_path, {"notes.txt": "first", "staged.txt": "not committed yet"})
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "config", "maintenance.auto", "false")
    git(tmp_path, "add", "--", "notes.txt")
    git(tmp_path, "commit", "--quiet", "--message", "outer work")
    git(tmp_path, "add", "--", "staged.txt")
    root = build_installation(tmp_path / "game", SERIES_4_0)
    write_files(root, {f"{GOOD}/package.json": '{"name": "Good", "version": "1.0.0"}'})
    before, outer = everything(root), _bookkeeping(tmp_path)

    set_up(root, adopt=True)
    services.disable_mod(root, "Good")
    services.enable_mod(root, "Good")

    assert (root / ".git").is_dir()
    assert not changed_by_setup(before, root)
    assert _bookkeeping(tmp_path) == outer


@pytest.mark.parametrize("rules", ["*\n", "*.dll\nuser/\nBepInEx/\n", "!*\n"], ids=["all", "some", "nothing"])
def test_the_players_own_gitignore_stays_and_never_blocks(tmp_path: Path, rules: str) -> None:
    """Whatever the file says, sptmod sees the same files and never rewrites it.

    Installing, switching and adopting work, a mod copied in by hand is still
    noticed, and the same holds after the player changed the file.
    """
    good, by_hand = (json.dumps({"name": name, "version": "1.0.0"}) for name in ("Good", "ByHand"))
    root = build_installation(tmp_path / "game", SERIES_4_0)
    write_files(root, {".gitignore": rules, f"{GOOD}/package.json": good, "holiday.txt": "private"})
    before = everything(root)
    set_up(root, adopt=True)
    assert active_mods(root) == {GOOD: ("Good", "1.0.0")}

    services.install_from_archive(
        root, mod_archive(tmp_path / "more", "Newcomer", "1.0.0", {f"{PLUGINS}/Newcomer/new.dll": "MZ"})
    )
    services.disable_mod(root, "Newcomer")
    assert not changes_between(before, everything(root))

    edited = f"# changed\n{rules}"
    write_files(root, {".gitignore": edited, f"{MODS}/ByHand/package.json": by_hand, f"{MODS}/ByHand/x.dll": "MZ"})
    (found,) = services.status(root).manual_mods
    assert (found.path.as_posix(), len(found.files)) == (f"{MODS}/ByHand", 2)
    adopt_one(root, f"{MODS}/ByHand")
    services.disable_mod(root, "Good")
    services.enable_mod(root, "Newcomer")

    assert (root / ".gitignore").read_text(encoding="utf-8") == edited
    assert (root / "holiday.txt").exists()
    assert sorted(name for name, _ in active_mods(root).values()) == ["ByHand", "Newcomer"]


@pytest.mark.parametrize(
    "unreadable", ["SPT/user/profiles/locked.json", f"{CONFIGS}/locked.cfg"], ids=["profile", "config"]
)
def test_setup_is_refused_when_a_profile_or_config_cannot_be_read(tmp_path: Path, unreadable: str) -> None:
    """Without it the recorded state would be incomplete, and nobody would know.

    The message names the file; the folder is left without a trace of setup,
    and setting it up works as soon as the file can be read.
    """
    root = build_installation(tmp_path / "game", SERIES_4_0)
    write_files(root, {unreadable: "{}", f"{GOOD}/package.json": '{"name": "Good", "version": "1.0.0"}'})
    (root / unreadable).chmod(0)
    before = everything(root)

    with pytest.raises(RefusedError, match=Path(unreadable).name) as refusal:
        set_up(root, adopt=True)

    assert is_plain(str(refusal.value))
    assert not changes_between(before, everything(root))
    assert not (root / ".git").exists()
    (root / unreadable).chmod(0o644)
    set_up(root, adopt=True)
    assert active_mods(root) == {GOOD: ("Good", "1.0.0")}


def test_spts_own_client_files_are_never_offered_as_mods(tmp_path: Path) -> None:
    """The patcher and the plugin SPT ships stay part of SPT.

    Patchers count as mods now, and adopting SPT's own one would let a player
    disable SPT.
    """
    root = build_installation(tmp_path / "game", SERIES_4_1)
    write_files(root, {f"{PATCHERS}/Patch.dll": "MZ"})
    assert {f"{PATCHERS}/spt-prepatch.dll", f"{PLUGINS}/spt/spt-core.dll"} <= managed_files(root).keys()

    result = set_up(root, adopt=True)

    assert result.found == [f"{PATCHERS}/Patch.dll"]
    assert not result.refused
    assert active_mods(root) == {f"{PATCHERS}/Patch.dll": ("Patch", "0.0.0")}


def test_the_command_line_says_what_the_return_covers(tmp_path: Path) -> None:
    """``init`` tells the player that the state right now is the earliest one to return to."""
    root = build_installation(tmp_path / "game", SERIES_4_1)

    result = CliRunner().invoke(app, ["init", str(root), "--yes"])

    assert result.exit_code == 0, result.output
    assert "earlier" in result.output.lower()


def test_setup_leaves_the_answer_of_a_set_up_folder_alone(tmp_path: Path) -> None:
    """Setting up twice still says that the folder is set up, and changes nothing.

    The app relies on that answer to open a folder it knows.
    """
    root = build_installation(tmp_path / "game", SERIES_4_0)
    write_files(root, {f"{GOOD}/package.json": json.dumps({"name": "Good", "version": "1.0.0"})})
    set_up(root, adopt=True)
    before, recorded = everything(root), git(root, "rev-parse", "HEAD")

    with pytest.raises(RefusedError) as refusal:
        set_up(root, adopt=True)

    assert refusal.value.code == ALREADY_SET_UP
    assert not changes_between(before, everything(root))
    assert git(root, "rev-parse", "HEAD") == recorded

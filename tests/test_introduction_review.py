"""What a review of setup and return found: states that were lost, mixed or misreported.

Each test follows a player through the sequence that went wrong and compares
the whole folder afterwards, not the one file the finding was about. Mods that
cover each other, and sequences left to chance, are in
``test_introduction_histories``.
"""

import contextlib
import re
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fault_injection import Fault, Scenario, interrupt_halfway, problems_after_every_step
from fixture_types import InstallCommit
from game_sequences import MODS, PLUGINS, git, mod_archive, mod_states, package_json, write_files
from introduced_game import (
    GOOD,
    LEFT_ALONE,
    PROFILES,
    SETTINGS,
    build_game,
    install_by_force,
    recorded_steps,
    set_up_partly,
)
from introduction import RefusedError, active_mods, adopt_one, call, is_plain, plan_return, return_to_setup, set_up
from modded_installations import (
    CONFIGS,
    adoptable,
    build_modded,
    changed_by_setup,
    changes_between,
    everything,
    make_developer_copy,
    reopen_folders,
    unmanageable,
    without,
)
from spt_installation import BOTH_LAYOUTS, SERIES_4_0, Series, build_installation
from sptmod.cli import app
from sptmod.core import services
from sptmod.core.errors import AmbiguousModError, ConflictError, DirtyTreeError, ModFileWriteError, SptmodError
from sptmod.core.repo import Repo

pytestmark = pytest.mark.timeout(120)

@pytest.fixture(autouse=True)
def clean_up_closed_folders(tmp_path: Path) -> Iterator[None]:
    """Open every folder a test closed, whatever became of the test."""
    yield
    reopen_folders(tmp_path)


@pytest.fixture
def game(tmp_path: Path) -> Path:
    """An untouched installation with two mods to adopt and one nobody adopts."""
    return build_game(tmp_path)


# --- V1, V2: progress and closed folders --------------------------------------


def test_progress_made_after_an_interrupted_return_stays(game: Path, tmp_path: Path) -> None:
    """A profile the return had deleted and the game wrote again is the player's.

    The return is killed at each step, then the player plays on. Any other
    deleted file that reappears is no progress: there the state before wins,
    and the new file is kept next to it, which the player is told once.
    """
    profile, library = f"{PROFILES}/new.json", f"{PLUGINS}/Newcomer/new.dll"
    set_up_partly(game)
    install_by_force(game, tmp_path, "Newcomer", {library: "MZ installed"})
    write_files(game, {profile: '{"level": 1}'})

    def judge(root: Path, ended: int) -> list[str]:
        if ended >= 0:
            return []
        is_gone = not (root / library).exists()
        write_files(root, {profile: '{"level": 2}', **({library: "somebody else's"} if is_gone else {})})
        told = ""
        with contextlib.suppress(DirtyTreeError):  # the return was finished, the library is a hand-copied one
            try:
                services.disable_mod(root, "Good")
            except ModFileWriteError as error:
                told = str(error)
                services.disable_mod(root, "Good")
        found: list[str] = []
        if (root / profile).read_text(encoding="utf-8") != '{"level": 2}':
            found.append("the progress is lost")
        names = [name for name, _ in active_mods(root).values()]
        if "Newcomer" in names and (root / library).read_text(encoding="utf-8") != "MZ installed":
            found.append("the library of the mod was not restored")
        is_undone = is_gone and "Newcomer" in names
        if bool(told) != is_undone or (is_undone and f"{library}.kept" not in told):
            found.append(f"the player was told {told!r}")
        if told and (root / f"{library}.kept").read_text(encoding="utf-8") != "somebody else's":
            found.append("the other library is lost")
        return found

    scenario = Scenario(
        template=game, operation=return_to_setup, follow_up=services.list_mods, scratch=tmp_path / "scratch"
    )
    assert problems_after_every_step(scenario, Fault.KILLED, judge) == []


@pytest.mark.parametrize("is_opened", [False, True], ids=["still-closed", "opened-since"])
def test_a_folder_that_was_closed_at_setup_is_never_touched(game: Path, is_opened: bool) -> None:
    """Nobody knows what is in it, so it is reported at setup and survives the return.

    That holds for a whole mod folder and for a folder inside a mod, and also
    when the player opened them in the meantime.
    """
    closed = [game / PLUGINS / "Closed", game / MODS / "Partly/inner"]
    write_files(game, {f"{folder.relative_to(game)}/secret.txt": "unknown" for folder in closed})
    write_files(game, {f"{MODS}/Partly/package.json": '{"name": "Partly", "version": "1.0.0"}'})
    before = everything(game)
    for folder in closed:
        folder.chmod(0)

    refused = set_up(game, adopt=True).refused
    if is_opened:
        for folder in closed:
            folder.chmod(0o755)
    write_files(game, {SETTINGS: "changed"})
    return_to_setup(game)
    for folder in closed:
        folder.chmod(0o755)

    assert sorted(refused) == [f"{PLUGINS}/Closed", f"{MODS}/Partly"]
    assert all(is_plain(reason) for reason in refused.values())
    assert not changed_by_setup(before, game)


# --- V4, V5, V8: what setup says and what it leaves alone ---------------------


@pytest.mark.parametrize("series", BOTH_LAYOUTS)
@pytest.mark.parametrize("adopt", ["nothing", "one", "all"])
def test_every_unmanageable_mod_is_reported_whatever_is_adopted(tmp_path: Path, series: Series, adopt: str) -> None:
    """The setup screen asks for no adoption at first and still has to name them.

    The mods offered for adoption are exactly the ones that can be adopted.
    """
    root = build_modded(tmp_path / "game", series)
    offered = sorted(specimen.path for specimen in adoptable(series.runtime))
    choices: dict[str, list[str] | bool] = {"nothing": False, "one": offered[:1], "all": True}

    result = set_up(root, adopt=choices[adopt])

    assert sorted(result.found) == offered
    assert len(result.refused) == len(unmanageable(series.runtime))
    for path in unmanageable(series.runtime):
        assert [is_plain(why) for named, why in result.refused.items() if named.startswith(path)] == [True]


def _bookkeeping(root: Path) -> dict[str, bytes]:
    """Read every file of the repository lying in the game folder."""
    folder = root / ".git"
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@pytest.mark.parametrize(
    ("name", "request_fields"),
    [
        ("snapshot", {}),
        ("adopt_mod", {"target": GOOD}),
        ("disable_mod", {"name": "Good"}),
        ("enable_mod", {"name": "Good"}),
        ("remove_mod", {"name": "Good"}),
        ("clean_profile", {"mod_name": "Good"}),
        ("revert_spt_update", {}),
        ("restore_setup", {}),
        ("status", {}),
    ],
)
def test_no_operation_writes_into_somebody_elses_repository(
    game: Path, name: str, request_fields: dict[str, str]
) -> None:
    """Every changing operation refuses there in plain words; looking changes nothing.

    The player's own ignore file, staged work and settings of the repository
    stay byte for byte.
    """
    write_files(game, {".gitignore": "*\n!.gitignore\n!BepInEx/\n"})
    git(game, "init", "--quiet")
    git(game, "config", "maintenance.auto", "false")
    git(game, "add", "--force", "--", CONFIGS)
    git(game, "commit", "--quiet", "--message", "my own backup")
    write_files(game, {f"{CONFIGS}/good.cfg": "changed"})
    git(game, "add", "--force", "--", CONFIGS)
    before, recorded = everything(game), _bookkeeping(game)

    try:
        call(name, {"path": str(game), **request_fields})
    except RefusedError as error:
        refusal = str(error)
    else:
        refusal = ""

    assert not changes_between(before, everything(game))
    assert _bookkeeping(game) == recorded
    if name != "status":
        assert is_plain(refusal), refusal


def test_looking_at_a_folder_that_is_not_set_up_writes_nothing(game: Path) -> None:
    """``status`` may refuse or answer there, but leaves no file behind."""
    before = everything(game)

    with contextlib.suppress(RefusedError):
        call("status", {"path": str(game)})

    assert not changes_between(before, everything(game))
    assert not (game / ".git").exists()


@pytest.mark.parametrize(
    "folder", ["SPT", "SPT/user", MODS, "BepInEx", PLUGINS, "BepInEx/patchers", CONFIGS]
)
def test_a_repository_around_several_mods_refuses_setup(game: Path, folder: str) -> None:
    """A history kept for a whole managed folder would hide or lose what is in it.

    Such a folder is no single mod that could be left out, so setup as a whole
    refuses, names it, and changes nothing.
    """
    git(game / folder, "init", "--quiet")
    before = everything(game)

    with pytest.raises(RefusedError, match=re.escape(folder)) as refusal:
        set_up(game, adopt=True)

    assert refusal.value.code != "INTERNAL_ERROR"
    assert not changes_between(before, everything(game))
    assert not (game / ".git").exists()


# --- V6: force over files nobody manages --------------------------------------


@pytest.mark.parametrize("take_out", [services.disable_mod, services.remove_mod], ids=["disabled", "removed"])
def test_files_a_forced_install_replaced_come_back_with_the_mod_gone(
    game: Path, tmp_path: Path, take_out: Callable[[Path, str], object]
) -> None:
    """Forcing a mod over one nobody adopted loses neither its files nor the extra ones.

    Afterwards that mod is as it was and can still be adopted,
    disabled and enabled.
    """
    before = everything(game)
    set_up_partly(game)

    files = {f"{LEFT_ALONE}/left.dll": "MZ forced", f"{LEFT_ALONE}/more.dll": "MZ more"}
    install_by_force(game, tmp_path, "Forced", files)
    assert (game / LEFT_ALONE / "left.dll").read_text(encoding="utf-8") == "MZ forced"
    take_out(game, "Forced")
    assert not changed_by_setup(without(before, f"{MODS}/Forced"), game)

    adopt_one(game, LEFT_ALONE)
    assert active_mods(game)[LEFT_ALONE] == ("LeftAlone", "0.0.0")
    services.disable_mod(game, "LeftAlone")
    assert not changed_by_setup(without(before, LEFT_ALONE), game)
    services.enable_mod(game, "LeftAlone")
    assert not changed_by_setup(before, game)


def _disabled_over_a_hand_made_mod(root: Path, work: Path, series: Series) -> str:
    """Force "Realism" 2.2.0 over a hand-made 2.1.0, disable it and return the folder of both."""
    folder = f"{series.runtime}/user/mods/Realism"
    build_installation(root, series)
    write_files(
        root,
        {
            f"{folder}/package.json": package_json("Realism", "2.1.0"),
            f"{folder}/mod.js": "by hand",
            f"{folder}/mine.json": "only by hand",
        },
    )
    before = everything(root)
    set_up(root, adopt=False)
    install_by_force(root, work, "Realism", {f"{MODS}/Realism/mod.js": "of the archive"}, version="2.2.0")
    services.disable_mod(root, "Realism")
    assert not changed_by_setup(before, root)
    return folder


@pytest.mark.parametrize("series", BOTH_LAYOUTS)
def test_enabling_a_mod_never_overwrites_the_one_adopted_in_its_place(tmp_path: Path, series: Series) -> None:
    """The files the disabled mod once replaced belong to an active mod since their adoption.

    Writing over them again would break that mod while the list still shows it
    as active. The refusal names it, and nothing is changed or recorded.
    """
    root = tmp_path / "game"
    adopt_one(root, _disabled_over_a_hand_made_mod(root, tmp_path, series))
    before, history = everything(root), recorded_steps(root)
    listed = mod_states(root)
    assert listed == {"Realism": ("2.2.0", "disabled"), "Realism (server)": ("2.1.0", "installed")}

    with pytest.raises(ConflictError, match=re.escape("Realism (server)")) as refusal:
        services.enable_mod(root, "Realism")

    assert is_plain(str(refusal.value))
    assert not changes_between(before, everything(root))
    assert mod_states(root) == listed
    assert recorded_steps(root) == history


@pytest.mark.parametrize("series", BOTH_LAYOUTS)
def test_enabling_a_mod_replaces_again_what_nobody_adopted(tmp_path: Path, series: Series) -> None:
    """The player agreed to replace these files when forcing the install, so no question is due.

    The file only the hand-made mod has stays beside the ones of the archive.
    """
    root = tmp_path / "game"
    folder = _disabled_over_a_hand_made_mod(root, tmp_path, series)

    services.enable_mod(root, "Realism")

    assert mod_states(root) == {"Realism": ("2.2.0", "enabled")}
    assert {path.name: path.read_text(encoding="utf-8") for path in (root / folder).iterdir()} == {
        "package.json": package_json("Realism", "2.2.0"),
        "mod.js": "of the archive",
        "mine.json": "only by hand",
    }


# --- V7, V9, V12: what the return says ----------------------------------------


def test_the_plan_tells_profiles_that_go_from_profiles_that_change(game: Path) -> None:
    """Losing a profile is more than seeing it changed, so both are named apart.

    Mods that are still there but whose files were edited since are named as
    well: their edits go. The command line says the same before it asks.
    """
    set_up_partly(game)
    write_files(
        game,
        {
            f"{PROFILES}/abc.json": '{"played": true}',
            f"{PROFILES}/new.json": "{}",
            SETTINGS: "changed",
            f"{LEFT_ALONE}/notes.txt": "changed",
        },
    )

    plan = plan_return(game)
    with contextlib.chdir(game):
        asked = CliRunner().invoke(app, ["restore-setup"], input="n\n").output

    assert (plan.profiles, plan.profiles_going) == (["abc.json"], ["new.json"])
    assert (plan.going, plan.coming_back) == ([], [LEFT_ALONE, "Good"])
    lines = asked.splitlines()
    (changing,) = [line for line in lines if "abc" in line]
    (going,) = [line for line in lines if re.search(r"\bnew\b", line)]
    assert changing != going
    assert any("Good" in line for line in lines)


def test_thousands_of_unmanaged_files_change_nothing_about_the_results(game: Path, tmp_path: Path) -> None:
    """Large mods nobody adopted are common; plan, switching and return stay exact."""
    many = {f"{PLUGINS}/Huge{number % 5}/{number % 40}/{number}.txt": str(number) for number in range(3000)}
    write_files(game, many)
    before = everything(game)
    set_up_partly(game)
    install_by_force(game, tmp_path, "Newcomer", {f"{PLUGINS}/Newcomer/new.dll": "MZ"})
    services.disable_mod(game, "Good")
    assert not changed_by_setup(without(before, GOOD), game, f"{PLUGINS}/Newcomer", f"{MODS}/Newcomer")
    lost = [path for number, path in enumerate(many) if number % 7 == 0]
    for path in lost:
        (game / path).unlink()

    plan = plan_return(game)
    return_to_setup(game)

    assert plan.going == ["Newcomer"]
    assert plan.coming_back == [*(f"{PLUGINS}/Huge{number}" for number in range(5)), "Good"]
    assert not changed_by_setup(before, game)
    assert len(active_mods(game)) == 2


def test_the_return_names_everything_it_leaves_in_place(tmp_path: Path) -> None:
    """Developer copies, names nobody can record and unreadable files stay, and are named.

    The player is told that the state is complete except for these.
    """
    root = build_modded(tmp_path / "game", SERIES_4_0)
    before = everything(root)
    set_up(root, adopt=True)
    write_files(root, {f"{CONFIGS}/BepInEx.cfg": "changed", f"{PLUGINS}/LaterCopy/code.cs": "x"})
    make_developer_copy(root / PLUGINS / "LaterCopy")

    notice = return_to_setup(root)

    for name in ("DevCopy", "Undecodable-", "secret.bin", "LaterCopy"):
        assert name in notice
    assert is_plain(notice)
    left = without(everything(root), f"{PLUGINS}/LaterCopy")
    assert not changes_between(before, left)


# --- V10, V11: folders and permissions ----------------------------------------


@pytest.mark.parametrize("take_out", [services.disable_mod, services.remove_mod], ids=["disabled", "removed"])
def test_empty_folders_inside_a_mod_go_with_it(
    game: Path, tmp_path: Path, take_out: Callable[[Path, str], object]
) -> None:
    """The server takes an empty folder for a broken mod, so none may stay behind.

    The empty folders of other mods are not touched.
    """
    set_up_partly(game)
    install_by_force(game, tmp_path, "Newcomer", {f"{PLUGINS}/Newcomer/new.dll": "MZ"})
    for folder in (f"{GOOD}/logs", f"{GOOD}/cache/deep/deeper", f"{PLUGINS}/Newcomer/empty", f"{LEFT_ALONE}/empty"):
        (game / folder).mkdir(parents=True)
    before = everything(game)

    take_out(game, "Good")
    take_out(game, "Newcomer")

    assert not changes_between(
        without(before, GOOD, f"{PLUGINS}/Newcomer", f"{MODS}/Newcomer"), everything(game)
    )


def test_a_replaced_file_keeps_its_permissions(game: Path, tmp_path: Path) -> None:
    """Who may read a file is the player's decision, also after its content changed.

    The return and an install over an existing file both replace content only.
    """
    (game / SETTINGS).chmod(0o600)
    (game / CONFIGS / "good.cfg").chmod(0o664)
    before = everything(game)
    set_up_partly(game)
    install_by_force(game, tmp_path, "Cover", {SETTINGS: "of Cover"})
    assert everything(game)[SETTINGS] == ("file", 0o600, b"of Cover")
    write_files(game, {f"{CONFIGS}/good.cfg": "changed"})

    return_to_setup(game)

    assert not changed_by_setup(before, game)


# --- Y1 to Y4, Y6: names, closed files and a second return --------------------


@pytest.mark.parametrize("operation", [services.disable_mod, services.remove_mod], ids=["disable", "remove"])
@pytest.mark.parametrize("name", ["CoolMod", "coolmod"])
def test_the_exact_spelling_of_a_name_wins(
    clean_repo: Repo, install_commit: InstallCommit, name: str, operation: Callable[[Path, str], object]
) -> None:
    """Of two mods that differ in case only the one spelled like the request is meant.

    Without this neither could ever be taken out. Only a spelling that fits
    none of them leaves the choice to the player, and changes nothing.
    """
    other = {"CoolMod": "coolmod", "coolmod": "CoolMod"}[name]
    install_commit(clean_repo, "CoolMod", files={f"{PLUGINS}/One/one.dll": "MZ 1"})
    install_commit(clean_repo, "coolmod", files={f"{PLUGINS}/Two/two.dll": "MZ 2"}, minute=2)
    folders = {"CoolMod": f"{PLUGINS}/One", "coolmod": f"{PLUGINS}/Two"}
    root = clean_repo.path
    before = everything(root)

    with pytest.raises(AmbiguousModError):
        operation(root, "COOLMOD")
    assert not changes_between(before, everything(root))
    assert services.mod_files(root, name) != services.mod_files(root, other)
    operation(root, name)

    assert not changes_between(without(before, folders[name]), everything(root))
    assert [mod.name for mod in services.list_mods(root)] == [other]


def _close_a_file(folder: Path) -> Path:
    """Put a file nobody may read into the mod and return it."""
    write_files(folder, {"secret.txt": "as adopted"})
    (folder / "secret.txt").chmod(0)
    return folder / "secret.txt"


def _close_a_folder(folder: Path) -> Path:
    """Put a folder nobody may open into the mod and return it."""
    write_files(folder, {"inner/secret.txt": "as adopted"})
    (folder / "inner").chmod(0)
    return folder / "inner"


@pytest.mark.parametrize("close", [_close_a_file, _close_a_folder])
@pytest.mark.parametrize("is_disabled", [False, True], ids=["active", "disabled"])
def test_a_mod_unreadable_at_setup_returns_as_it_was_adopted(
    game: Path, close: Callable[[Path], Path], is_disabled: bool
) -> None:
    """What it was at setup is unknown, so the earliest known state counts.

    The mod stays adopted and active with the content of its adoption, and the
    notice tells the player why it is not the one of setup.
    """
    partly = f"{MODS}/Partly"
    write_files(game, {f"{partly}/package.json": '{"name": "Partly", "version": "1.0.0"}'})
    closed = close(game / partly)
    set_up_partly(game)
    closed.chmod(0o755 if closed.is_dir() else 0o644)
    adopt_one(game, partly)
    adopted, listed = without(everything(game), ".gitignore"), active_mods(game)
    secret = next((game / partly).rglob("secret.txt"))
    secret.write_text("changed since", encoding="utf-8")
    write_files(game, {SETTINGS: "changed"})
    if is_disabled:
        services.disable_mod(game, "Partly")

    notice = return_to_setup(game)

    assert not changed_by_setup(adopted, game)
    assert active_mods(game) == listed
    assert "Partly" in notice
    assert re.search(r"unknown|not known|could not be read", notice)
    assert is_plain(notice)


@pytest.mark.parametrize("force", [False, True], ids=["plain", "forced"])
@pytest.mark.parametrize("close", [_close_a_file, _close_a_folder])
def test_nothing_is_installed_over_files_that_could_not_come_back(
    game: Path, tmp_path: Path, close: Callable[[Path], Path], force: bool
) -> None:
    """A folder with something unreadable in it is not replaced, forced or not.

    The refusal names the file or folder. Nothing is changed or recorded.
    """
    closed = close(game / LEFT_ALONE)
    set_up_partly(game)
    before, history = everything(game), recorded_steps(game)
    archive = mod_archive(tmp_path / "more", "Forced", "1.0.0", {f"{LEFT_ALONE}/left.dll": "MZ forced"})

    with pytest.raises((ConflictError, ModFileWriteError)) as refusal:
        services.install_from_archive(game, archive, force=force)

    if force:
        assert closed.name in str(refusal.value)
    assert is_plain(str(refusal.value))
    assert not changes_between(before, everything(game))
    assert recorded_steps(game) == history


@pytest.mark.parametrize("force", [False, True], ids=["plain", "forced"])
def test_a_folder_that_cannot_be_opened_stops_an_install_by_name(game: Path, tmp_path: Path, force: bool) -> None:
    """Installing into a closed mod folder is an answer for the player, not an internal error."""
    write_files(game, {f"{PLUGINS}/Closed/inside.txt": "unknown"})
    (game / PLUGINS / "Closed").chmod(0)
    set_up_partly(game)
    before, history = everything(game), recorded_steps(game)
    archive = mod_archive(tmp_path / "more", "Newcomer", "1.0.0", {f"{PLUGINS}/Closed/new.dll": "MZ"})

    with pytest.raises(ModFileWriteError, match="Closed") as refusal:
        services.install_from_archive(game, archive, force=force)

    assert is_plain(str(refusal.value))
    assert not changes_between(before, everything(game))
    assert recorded_steps(game) == history
    (game / PLUGINS / "Closed").chmod(0o755)
    assert (game / PLUGINS / "Closed/inside.txt").read_text(encoding="utf-8") == "unknown"


@pytest.mark.parametrize("take_out", [services.disable_mod, services.remove_mod], ids=["disabled", "removed"])
def test_files_beside_the_ones_of_an_added_mod_survive_it(
    game: Path, tmp_path: Path, take_out: Callable[[Path, str], object]
) -> None:
    """A mod that only adds a file to the folder of another one takes only that file along.

    Nobody adopted the other mod, and the player put a note into it after
    setup. No force is needed, because nothing is replaced.
    """
    set_up_partly(game)
    write_files(game, {f"{LEFT_ALONE}/later.txt": "added after setup"})
    before = everything(game)
    archive = mod_archive(tmp_path / "more", "Addon", "1.0.0", {f"{LEFT_ALONE}/addon.dll": "MZ"})

    services.install_from_archive(game, archive)
    assert changes_between(before, without(everything(game), f"{MODS}/Addon")) == [
        f"'{LEFT_ALONE}/addon.dll' was absent, is a file 644 b'MZ'"
    ]
    take_out(game, "Addon")

    assert not changes_between(before, everything(game))


@pytest.mark.parametrize("close", [_close_a_file, _close_a_folder])
def test_no_mod_is_added_beside_files_that_could_not_come_back(
    game: Path, tmp_path: Path, close: Callable[[Path], Path]
) -> None:
    """Taking the mod out again would lose what cannot be read, so it does not go in.

    The refusal names it, and neither the folder nor the history changes.
    """
    closed = close(game / LEFT_ALONE)
    set_up_partly(game)
    before, history = everything(game), recorded_steps(game)
    archive = mod_archive(tmp_path / "more", "Addon", "1.0.0", {f"{LEFT_ALONE}/addon.dll": "MZ"})

    with pytest.raises((ConflictError, ModFileWriteError), match=closed.name) as refusal:
        services.install_from_archive(game, archive)

    assert is_plain(str(refusal.value))
    assert not changes_between(before, everything(game))
    assert recorded_steps(game) == history


def test_an_install_into_a_folder_of_its_own_is_one_step(game: Path, tmp_path: Path) -> None:
    """Only files of somebody else are worth recording first.

    That goes for a new folder, and for the folder the mod already has, with
    files in it the game wrote.
    """
    set_up_partly(game)
    history = recorded_steps(game)

    install_by_force(game, tmp_path, "Newcomer", {f"{PLUGINS}/Newcomer/new.dll": "MZ 1"})
    assert recorded_steps(game)[1:] == history
    write_files(game, {f"{PLUGINS}/Newcomer/generated.bin": "written while playing"})
    install_by_force(game, tmp_path, "Newcomer", {f"{PLUGINS}/Newcomer/new.dll": "MZ 2"}, version="2.0.0")

    assert recorded_steps(game)[2:] == history
    assert (game / PLUGINS / "Newcomer/generated.bin").read_text(encoding="utf-8") == "written while playing"


def test_a_developer_copy_that_came_later_is_refused_by_name(game: Path) -> None:
    """Adopting one directly gives the reason setup gives, and records nothing."""
    set_up_partly(game)
    write_files(game, {f"{PLUGINS}/LaterCopy/code.cs": "x"})
    make_developer_copy(game / PLUGINS / "LaterCopy")
    before, history = everything(game), recorded_steps(game)

    with pytest.raises(RefusedError, match="LaterCopy") as refusal:
        adopt_one(game, f"{PLUGINS}/LaterCopy")

    assert refusal.value.code == "CONFLICT"
    assert is_plain(str(refusal.value))
    assert not changes_between(before, everything(game))
    assert recorded_steps(game) == history


def test_an_interrupted_change_waits_for_a_folder_closed_since(game: Path, tmp_path: Path) -> None:
    """Undoing it needs to see every file it touched, so the next operation refuses by name.

    Nothing is given up: with the folder open again the same operation first
    restores the state before the interruption.
    """
    set_up_partly(game)
    before = everything(game)
    scenario = Scenario(
        template=game,
        operation=lambda root: install_by_force(
            root, tmp_path, "Cover", {SETTINGS: "of Cover", f"{GOOD}/mod.js": "of Cover", f"{GOOD}/a.js": "new"}
        ),
        follow_up=lambda root: services.disable_mod(root, "Plugin"),
        scratch=tmp_path / "scratch",
    )
    interrupt_halfway(scenario)
    mixed = everything(game)
    (game / GOOD).chmod(0)

    with pytest.raises(ModFileWriteError, match="Good") as refusal:
        scenario.follow_up(game)

    assert is_plain(str(refusal.value))
    (game / GOOD).chmod(0o755)
    assert not changes_between(mixed, everything(game))
    scenario.follow_up(game)
    assert not changes_between(without(before, f"{PLUGINS}/Plugin"), everything(game))


def test_the_return_does_not_overlook_a_folder_that_was_closed_since(game: Path) -> None:
    """Changes in a folder nobody can open any more must not pass as "nothing has changed".

    Whether the return refuses or leaves the folder in place, its answer names
    it, and nothing in the folder is lost.
    """
    set_up_partly(game)
    write_files(game, {SETTINGS: "changed"})
    before = everything(game)
    (game / GOOD).chmod(0)

    try:
        answer = return_to_setup(game)
    except RefusedError as error:
        answer = str(error)

    (game / GOOD).chmod(0o755)
    assert not changes_between(before, everything(game))
    assert "Good" in answer
    assert is_plain(answer)


def test_a_second_return_finds_nothing_to_do(tmp_path: Path) -> None:
    """Also in a folder full of things the return leaves in place.

    Each needless step would show up in the history as something that happened.
    """
    root = build_modded(tmp_path / "game", SERIES_4_0)
    set_up(root, adopt=True)
    write_files(root, {f"{CONFIGS}/BepInEx.cfg": "changed", f"{PLUGINS}/LaterCopy/code.cs": "x"})
    make_developer_copy(root / PLUGINS / "LaterCopy")
    return_to_setup(root)
    state, history = everything(root), recorded_steps(root)

    notice = return_to_setup(root)

    assert "nothing has changed" in notice.lower()
    assert recorded_steps(root) == history
    assert not changes_between(state, everything(root))


@pytest.mark.parametrize("close", [_close_a_file, _close_a_folder])
def test_a_mod_unreadable_at_setup_does_not_keep_the_return_busy(
    game: Path, close: Callable[[Path], Path]
) -> None:
    """A state nobody recorded is no difference the return could ever take back.

    Comparing with setup finds the files of such a mod new each time, so every
    further return would add the same steps again.
    """
    partly = f"{MODS}/Partly"
    write_files(game, {f"{partly}/package.json": '{"name": "Partly", "version": "1.0.0"}'})
    closed = close(game / partly)
    set_up_partly(game)
    closed.chmod(0o755 if closed.is_dir() else 0o644)
    adopt_one(game, partly)
    write_files(game, {SETTINGS: "changed"})
    return_to_setup(game)
    state, listed, history = everything(game), active_mods(game), recorded_steps(game)

    notice = return_to_setup(game)

    assert recorded_steps(game) == history
    assert "nothing has changed" in notice.lower()
    assert not changes_between(state, everything(game))
    assert active_mods(game) == listed


def test_an_edit_of_files_that_came_back_without_a_mod_is_secured(game: Path, tmp_path: Path) -> None:
    """A mod nobody adopted that another one had replaced can be edited freely.

    Its files are recorded since then. An edit counts as changed settings, is
    secured with the profiles, and stops no other operation.
    """
    set_up_partly(game)
    install_by_force(game, tmp_path, "Forced", {f"{LEFT_ALONE}/left.dll": "MZ forced"})
    services.remove_mod(game, "Forced")
    write_files(game, {f"{LEFT_ALONE}/notes.txt": "edited"})
    before = everything(game)

    assert services.status(game).modified_mod_settings == [Path(LEFT_ALONE, "notes.txt")]
    services.disable_mod(game, "Good")

    assert not services.status(game).modified_mod_settings
    assert not changes_between(without(before, GOOD), everything(game))


def test_installing_into_a_folder_that_is_not_set_up_writes_nothing(game: Path, tmp_path: Path) -> None:
    """Without a setup there is no state to go back to, so nothing is installed."""
    before = everything(game)

    with pytest.raises(SptmodError):
        install_by_force(game, tmp_path, "Newcomer", {f"{PLUGINS}/Newcomer/new.dll": "MZ"})

    assert not changes_between(before, everything(game))
    assert not (game / ".git").exists()

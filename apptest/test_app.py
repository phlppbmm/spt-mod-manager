"""Drives the packaged app through its user interface and checks what that does to the game folder.

Every click goes the whole way: web view, Tauri command, bundled sidecar, git
and the fake Forge. After each step the page, the files on disk and the mod
list of the sidecar have to agree.
"""

from pathlib import Path

from blackbox.archives import ModBuild, bulk, client_mod, combined_mod, server_mod
from blackbox.driver import Sptmod
from blackbox.forge import FakeForge
from blackbox.http_server import Fault
from blackbox.json_values import Json
from blackbox.known_bugs import known_bug
from blackbox.layouts import Layout

from apptest.desktop import DesktopApp
from apptest.webdriver import Page

MEBIBYTE = 1024 * 1024
ROWS = "//div[@role='row'][starts-with(@id, 'modrow-')]"
NO_ROWS = "//p[normalize-space()='No mods match the current filters.']"
DIALOG = "//div[@role='dialog']"
CANDIDATES = "//ul[contains(@class, 'candidates')]//label"
SETUP_ERROR = "//p[contains(@class, 'error-text')]"
MOD_TABLE = "//div[@role='grid']"


def _button(label: str) -> str:
    return f"//button[normalize-space()='{label}'][not(@disabled)]"


def _row(name: str) -> str:
    return f"{ROWS}[.//strong[normalize-space()='{name}']]"


def _row_in_state(name: str, state: str) -> str:
    return f"{_row(name)}[.//span[contains(@class, 'badge')][normalize-space()='{state}']]"


def _choose_folder(page: Page, folder: Path) -> None:
    page.type_into("//input[@aria-label='SPT installation folder']", str(folder))
    page.click(_button("Continue"))


def _listed_names(page: Page) -> list[str]:
    return sorted(page.texts(f"{ROWS}//strong"))


def _put_in_by_hand(mod: ModBuild, layout: Layout) -> Json:
    """Return what ``status`` reports for ``mod`` while sptmod does not manage it."""
    files = sorted(mod.installed(layout))
    folder = next(path[: path.index(mod.folder) + len(mod.folder)] for path in files)
    return {"path": folder, "files": list[Json](files)}


def _assert_bundled_sidecar_installs(app: DesktopApp, sidecar: Path) -> None:
    """Assert that the running install is the app's child, from the package and not from an override."""
    process = app.process()
    assert "SPTMOD_CLI" not in process.environ()
    installs = [child.exe() for child in process.children(recursive=True) if "install_mod" in child.cmdline()]
    assert installs == [str(sidecar)]
    assert f"sptmod: using CLI {sidecar} (SidecarFirst)" in app.log


def test_a_mod_is_installed_with_live_progress_and_removed_again(
    app: DesktopApp, sptmod: Sptmod, forge: FakeForge
) -> None:
    """Open a new game folder, install one of two published mods and remove it, all in the window.

    The Forge holds the download open halfway, so the row has to show exactly
    that progress while the game folder is still untouched. Files and mod list
    are compared after setup, install and removal, because a window showing
    success proves nothing about the game folder.
    """
    mod = combined_mod("betterhideout", server_files={"assets/hideout.bundle": bulk(2 * MEBIBYTE)})
    published = forge.publish_mod("Better Hideout")
    version = forge.publish_version(published, "1.0.0", mod.archive())
    forge.publish_version(forge.publish_mod("Quiet Traders"), "3.1.0", server_mod("quiettraders", "3.1.0").archive())
    download = forge.inject(version.file_path, Fault(hold_after=MEBIBYTE))
    game, page = sptmod.game, app.page
    unmodded = game.tree()

    _choose_folder(page, game.root)
    page.wait_for(_row_in_state("Better Hideout", "Not installed"))
    assert _listed_names(page) == ["Better Hideout", "Quiet Traders"]
    sptmod.check(unmodded, [])

    page.click(f"{_row('Better Hideout')}{_button('Install')}")
    page.click(f"{DIALOG}{_button('Install')}")
    download.wait_until_held()
    percent = round(MEBIBYTE * 100 / len(version.archive))
    progress = f"{_row('Better Hideout')}//span[contains(@class, 'progress')]"
    page.wait_for(f"{progress}[normalize-space()='download {percent}%'][contains(@title, '1.0 MB of 2.0 MB')]")
    _assert_bundled_sidecar_installs(app, sptmod.binary.path)
    assert not unmodded.differences(game.tree())

    download.release()
    page.wait_for(_row_in_state("Better Hideout", "Active"))
    assert not page.texts(progress)
    page.click(_button("Installed"))
    page.wait_until(lambda: _listed_names(page) == ["Better Hideout"], "the installed mods are not just the new one")
    modded = unmodded.with_files(mod.installed(game.layout), executable=mod.programs(game.layout))
    sptmod.check(modded, [("betterhideout", "1.0.0", "installed")])

    page.click(f"{_row('Better Hideout')}//summary[@aria-label='More actions']")
    page.click(f"{_row('Better Hideout')}{_button('Remove')}")
    page.click(f"{DIALOG}{_button('Remove')}")
    page.wait_for(NO_ROWS)
    sptmod.check(unmodded, [("betterhideout", "1.0.0", "removed")])
    page.click(_button("All"))
    page.wait_for(_row_in_state("Better Hideout", "Not installed"))


def test_setup_offers_the_mods_already_in_the_folder(app: DesktopApp, sptmod: Sptmod) -> None:
    """Choose a folder with a server and a client mod put in by hand.

    Setup has to name both and leave every file as it is, because the player
    has not agreed to anything yet.
    """
    game = sptmod.game
    game.place(server_mod("handmadetrader"), client_mod("HandmadeHud"))
    before = game.tree()

    _choose_folder(app.page, game.root)

    app.page.wait_for(CANDIDATES)
    assert sorted(app.page.texts(CANDIDATES)) == ["BepInEx/plugins/HandmadeHud", f"{game.layout.mods}/handmadetrader"]
    assert not before.differences(game.tree(), exact_modes=True)


@known_bug("4f5", "confirming the adoption reports that the folder is already set up and adopts nothing")
def test_adopting_the_mods_found_during_setup_lists_them_as_installed(app: DesktopApp, sptmod: Sptmod) -> None:
    """Choose a folder with two server mods put in by hand and confirm their adoption.

    The app has to open with both listed as active and no file changed,
    because adoption is how an existing installation comes under management.
    """
    game = sptmod.game
    game.place(server_mod("handmadetrader"), server_mod("handmadequests", "2.0.0"))
    before = game.tree()
    _choose_folder(app.page, game.root)
    app.page.wait_for(CANDIDATES)

    app.page.click(_button("Adopt 2 of 2 and finish"))

    app.page.wait_for(f"{SETUP_ERROR} | {MOD_TABLE}")
    assert app.page.texts(SETUP_ERROR) == []
    app.page.click(_button("Installed"))
    for name in ("handmadequests", "handmadetrader"):
        app.page.wait_for(_row_in_state(name, "Active"))
    sptmod.check(before, [("handmadequests", "2.0.0", "installed"), ("handmadetrader", "1.0.0", "installed")])


@known_bug("4f5", "finishing without adopting anything reports that the folder is already set up and setup stays open")
def test_declining_the_adoption_opens_the_app_with_nothing_adopted(app: DesktopApp, sptmod: Sptmod) -> None:
    """Choose a folder with a server and a client mod put in by hand, untick both and finish.

    The app has to open with nothing installed, every file as it was and both
    mods still reported as put in by hand, because declining is an answer too.
    """
    game = sptmod.game
    mods = [client_mod("HandmadeHud"), server_mod("handmadetrader")]
    game.place(*mods)
    before = game.tree()
    _choose_folder(app.page, game.root)
    app.page.wait_for(CANDIDATES)

    for mod in mods:
        app.page.click(f"{CANDIDATES}[contains(., '{mod.folder}')]/input")
    app.page.click(_button("Adopt 0 of 2 and finish"))

    app.page.wait_for(f"{SETUP_ERROR} | {MOD_TABLE}")
    assert app.page.texts(SETUP_ERROR) == []
    app.page.click(_button("Installed"))
    app.page.wait_for(NO_ROWS)
    sptmod.check(before, [], {"manual_mods": [_put_in_by_hand(mod, game.layout) for mod in mods]})

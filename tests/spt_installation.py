"""Complete synthetic SPT installations and releases for both folder layouts.

A plain import module, not a pytest plugin. The smaller fixtures leave out the
BepInEx runtime and the loader; here an installation holds everything an SPT
release ships, so a test can tell whether an undo or a refused release left SPT
whole. Everything is derived from :func:`fixtures_spt.spt_release_members`.
"""

from dataclasses import dataclass
from pathlib import Path

import pytest

from conftest import clean_repo_at, legacy_whitelist_repo
from fixture_types import MakeArchive
from fixtures_spt import BUILD, SptReleaseSource, spt_release_members, write_client_exe
from game_sequences import Files, git, write_files
from sptmod.core import services
from sptmod.core.errors import GitError

OLD_STYLE_SUBJECT = "snapshot: game files updated"

# What the archives hold besides the program: never part of an installation.
_PLAYER_CONTENT = ("/user/", "/cache/", "/logs/", "BepInEx/config/")


@dataclass(frozen=True)
class Series:
    """One folder layout with three consecutive SPT versions that use it."""

    runtime: str
    installed: str
    newer: str
    newest: str

    @property
    def server(self) -> str:
        """The server executable, relative to the game folder."""
        return f"{self.runtime}/SPT.Server.exe"

    @property
    def core_config(self) -> str:
        """A configuration file every version ships with the same content."""
        return f"{self.runtime}/SPT_Data/configs/http.json"

    @property
    def changing_config(self) -> str:
        """A configuration file every version ships with a content of its own."""
        return f"{self.runtime}/SPT_Data/configs/quest.json"

    @property
    def data_file(self) -> str:
        """A file of the database no version ships."""
        return f"{self.runtime}/SPT_Data/database/locales/extra.json"

    def release(self, version: str) -> dict[str, str | bytes]:
        """Return the members of the release archive of ``version``.

        One data file exists in this version only, so a change of version also
        adds and deletes files.
        """
        members = {
            member.replace("SPT_Runtime/", f"{self.runtime}/", 1): content
            for member, content in spt_release_members(version, BUILD).items()
        }
        members[self.core_config] = '{"port": 6969}'
        members[self.changing_config] = f'{{"release": "{version}"}}'
        members[f"{self.runtime}/SPT_Data/database/only-in-{version}.json"] = version
        return members

    def program(self, version: str) -> Files:
        """Return the files of ``version`` as they lie in an installation."""
        return {
            path: content
            for path, content in self.release(version).items()
            if not any(part in path for part in _PLAYER_CONTENT)
        }


SERIES_4_0 = Series("SPT", "4.0.1", "4.0.2", "4.0.3")
SERIES_4_1 = Series("SPT_Runtime", "4.1.0", "4.1.1", "4.1.2")
BOTH_LAYOUTS = [pytest.param(SERIES_4_0, id="4.0-layout"), pytest.param(SERIES_4_1, id="4.1-layout")]


def build_installation(root: Path, series: Series) -> Path:
    """Write a complete installation of ``series.installed`` that nothing tracks yet."""
    write_files(root, series.program(series.installed))
    write_files(root, {f"{series.runtime}/user/profiles/abc.json": '{"characters": {}}'})
    (root / series.runtime / "user/mods").mkdir(parents=True)
    write_client_exe(root, BUILD)
    return root


def update_outside(root: Path, series: Series, old: str, new: str) -> None:
    """Replace the program of version ``old`` by ``new`` the way the official installer does."""
    for path in series.program(old):
        (root / path).unlink(missing_ok=True)
    write_files(root, series.program(new))


def record_everything(root: Path) -> None:
    """Set the folder up the way sptmod does today, program files included."""
    clean_repo_at(root)


def record_with_old_style_commit(root: Path) -> None:
    """Set the folder up with the older whitelist and sweep the program files in.

    That is what the first mod operation after the whitelist grew recorded: all
    program files at once, under the subject of an SPT update made outside.
    """
    legacy_whitelist_repo(root)
    sweep_old_style(root)


def sweep_old_style(root: Path) -> None:
    """Record whatever the current whitelist covers the way older versions did."""
    services.status(root)  # brings the whitelist up to date
    git(root, "add", "-A")
    git(root, "commit", "--quiet", "-m", OLD_STYLE_SUBJECT)


def apply_release(
    source: SptReleaseSource, make_archive: MakeArchive, root: Path, series: Series, version: str
) -> None:
    """Publish ``version`` and put it into the game folder through sptmod."""
    source.offer(make_archive(series.release(version), "zip"), version=version, client_build=BUILD)
    services.apply_spt_release(root, version)


def undo_by_service(root: Path) -> str:
    """Undo the last SPT change through the service and return what the caller learns."""
    try:
        return f"went back to {services.revert_spt_update(root).version}"
    except GitError as error:
        return str(error)

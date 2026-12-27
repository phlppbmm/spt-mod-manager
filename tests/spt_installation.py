"""Complete synthetic SPT installations and releases for every folder layout.

A plain import module, not a pytest plugin. The smaller fixtures leave out the
BepInEx runtime and the loader; here an installation holds everything an SPT
release ships, so a test can tell whether an undo or a refused release left SPT
whole. Everything is derived from :func:`fixtures_spt.spt_release_members` and
:func:`fixtures_spt.spt5_release_members`.
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pytest

from conftest import clean_repo_at, legacy_whitelist_repo
from fixture_types import MakeArchive
from fixtures_spt import BUILD, SptReleaseSource, spt5_release_members, spt_release_members, write_client_exe
from game_sequences import Files, git, write_files
from sptmod.core import services
from sptmod.core.errors import GitError
from sptmod.core.game_dir import detect_layout
from sptmod.core.models import ModInfo, ModState, ModType
from sptmod.core.modmeta import build_trailers
from sptmod.core.repo import Repo, gitignore_whitelist
from sptmod.core.whitelist import RUNTIME_DIR_NAMES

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
    is_il2cpp: bool = False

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
        shipped = spt5_release_members if self.is_il2cpp else spt_release_members
        members = {
            member.replace("SPT_Runtime/", f"{self.runtime}/", 1): content
            for member, content in shipped(version, BUILD).items()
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
SERIES_5_0 = Series("SPT_Runtime", "5.0.0", "5.0.1", "5.0.2", is_il2cpp=True)
BOTH_LAYOUTS = [pytest.param(SERIES_4_0, id="4.0-layout"), pytest.param(SERIES_4_1, id="4.1-layout")]
ALL_LAYOUTS = [*BOTH_LAYOUTS, pytest.param(SERIES_5_0, id="5.0-layout")]


def build_installation(root: Path, series: Series) -> Path:
    """Write a complete installation of ``series.installed`` that nothing tracks yet."""
    write_files(root, series.program(series.installed))
    write_files(root, {f"{series.runtime}/user/profiles/abc.json": '{"characters": {}}'})
    (root / series.runtime / "user/mods").mkdir(parents=True)
    write_client_exe(root, BUILD)
    if series.is_il2cpp:
        write_files(root, {"GameAssembly.dll": "the code of the game"})
    return root


# What BepInEx generates when the client of SPT 5 starts for the first time: the
# libraries it makes from the game, the ones it unpacks next to their zip, its
# cache and its logs.
FIRST_START_FILES: Files = {
    "BepInEx/interop/Assembly-CSharp.dll": "made from the game",
    "BepInEx/interop/assembly-hash.txt": "hash of the game",
    "BepInEx/unity-libs/UnityEngine.CoreModule.dll": "unpacked from the zip",
    "BepInEx/cache/chainloader_typeloader.dat": "cache",
    "BepInEx/LogOutput.log": "log",
    "BepInEx/ErrorLog.log": "log of errors",
}


def start_spt5_once(root: Path) -> None:
    """Leave behind what the first start of an SPT 5 client generates."""
    write_files(root, FIRST_START_FILES)


def update_outside(root: Path, series: Series, old: str, new: str) -> None:
    """Replace the program of version ``old`` by ``new`` the way the official installer does."""
    for path in series.program(old):
        (root / path).unlink(missing_ok=True)
    write_files(root, series.program(new))


def record_everything(root: Path) -> None:
    """Set the folder up the way sptmod does today, program files included."""
    clean_repo_at(root)


def record_before_spt5(root: Path) -> list[str]:
    """Set an SPT 5 folder up the way an sptmod that did not know SPT 5 did.

    Its whitelist hid what is new in SPT 5, and it took SPT's client files for
    mods: they are adopted. Returns the names of those mods.
    """
    repo = Repo.init(detect_layout(root))
    (root / ".gitignore").write_text(gitignore_whitelist(RUNTIME_DIR_NAMES[0]), encoding="utf-8")
    adopted = {
        "sptushonka": "BepInEx/plugins/sptushonka",
        "sptushonka-prepatch": "BepInEx/patchers/sptushonka-prepatch.dll",
    }
    found = repo.untracked_under(Path("."))
    program = [file for file in found if not any(file.is_relative_to(source) for source in adopted.values())]
    repo.commit("chore: clean SPT 5.0.0", trailers={"Spt-Version": "5.0.0"}, paths=program)
    for name, source in adopted.items():
        mod = ModInfo(
            name=name,
            version="5.0.0",
            mod_type=ModType.CLIENT,
            author="",
            spt_range="",
            state=ModState.INSTALLED,
            commit="",
            date=datetime.min,
            forge_id="",
            forge_version_id="",
            guid="",
            source=source,
        )
        repo.commit(f"mod: {name} 5.0.0", trailers=build_trailers(mod), paths=repo.untracked_under(Path(source)))
    state = git(root, "commit-tree", "HEAD^{tree}", "-m", "setup: state of the game folder\n\nSpt-Version: 5.0.0")
    repo.keep_introduction(state.strip())
    return list(adopted)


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

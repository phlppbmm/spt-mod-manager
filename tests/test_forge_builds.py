"""A Forge version with several builds: every way to a download takes the one for the game's SPT.

A build is one file of a version, made for the SPT versions it names. The version
itself carries all of them as one constraint, such as ``~5.0.0 || ~4.1.0``, which
the range matcher does not read: going by it, the version fits no SPT at all. Its
link and size are those of the build for the newest SPT. The Forge here answers
from what a test publishes; its dependency answers name that newest build as well,
because nothing proves that the real ones do better.
"""

import json
import shutil
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import respx

from conftest import clean_repo_at
from fixture_types import ClientFactory, JsonDict
from forge_install_env import dep_node, seed_download_cache_entry
from forge_json import (
    current_version_json,
    mod_json_full,
    page_envelope,
    recommended_version_json,
    success_envelope,
    updates_payload,
    version_json,
)
from game_sequences import MODS, Files, mod_archive
from sptmod.core import services
from sptmod.core.errors import ArchiveError
from sptmod.core.forge.catalog import Catalog, NoCompatibleVersionError
from sptmod.core.forge.client import ForgeClient
from sptmod.core.workspace import download_cache_dir

MOD_ID, VERSION_ID = 2643, 18236
FOR_50, FOR_41 = 33498, 33499
PAGE = "https://dl.example/mod/download"

type Builds = Sequence[tuple[int, str]]
type MakeGame = Callable[[str], Path]

BOTH: Builds = [(FOR_50, "~5.0.0"), (FOR_41, "~4.1.0")]


@dataclass
class Version:
    """One published version; ``builds`` pairs build ids with SPT versions, None leaves them out of every answer."""

    version_id: int
    number: str
    builds: Builds | None
    spt: str


class BuildForge:
    """The Forge with mods named by their id, whose files say which build they are.

    ``versions`` can be changed at any time and is what the Forge answers from.
    ``needed`` are the mods every mod depends on, and ``updates`` is the answer
    about updates. The files of two builds differ in size unless ``same_size``.
    """

    def __init__(self, router: respx.MockRouter, client: ForgeClient, db_path: Path, work: Path) -> None:
        """Answer every endpoint; nothing is published yet."""
        self.client = client
        self.db_path = db_path
        self.router = router
        self.versions: dict[int, list[Version]] = {}
        self.needed: list[int] = []
        self.updates: JsonDict = {}
        self.same_size = False
        self._work = work
        router.get("/mods").mock(side_effect=self._answer_mods)
        router.get("/mods/dependencies").mock(side_effect=self._answer_dependencies)
        router.get("/mods/updates").mock(side_effect=self._answer_updates)

    def publish(
        self,
        builds: Builds | None,
        *,
        mod_id: int = MOD_ID,
        version_id: int = VERSION_ID,
        number: str = "2.0.0",
        spt: str = "~5.0.0 || ~4.1.0",
    ) -> None:
        """Make this the only version of the mod and serve its files."""
        self.versions[mod_id] = [Version(version_id, number, builds, spt)]

        def _versions(_: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json=page_envelope([self._version(mod_id, known) for known in self.versions[mod_id]])
            )

        self.router.get(f"/mod/{mod_id}/versions").mock(side_effect=_versions)
        details = httpx.Response(200, json=success_envelope(mod_json_full(id=mod_id)))
        self.router.get(f"/mod/{mod_id}").mock(return_value=details)
        for build_id, _ in builds or ():
            self.serve(f"{PAGE}/{mod_id}/{number}/{build_id}", mod_id, number, str(build_id))
        self.serve(f"{PAGE}/{mod_id}/{number}", mod_id, number, newest_build(builds))

    def serve(self, link: str, mod_id: int, number: str, label: str) -> respx.Route:
        """Serve the file ``label`` of the version at ``link``."""
        return self.router.get(link).mock(return_value=httpx.Response(200, content=self.file(mod_id, number, label)))

    def file(self, mod_id: int, number: str, label: str) -> bytes:
        """Return the archive of one build, which holds ``label``."""
        name = f"Mod{mod_id}"
        padding = "x" * (int(label) % 100 if label.isdecimal() and not self.same_size else 0)
        files: Files = {f"{MODS}/{name}/build.txt": label, f"{MODS}/{name}/data.txt": padding}
        archive = mod_archive(self._work / label, name, number, files)
        return archive.read_bytes()

    def sync(self, root: Path) -> None:
        """Download the mod list the way the app does."""
        services.sync_catalog(root, db_path=self.db_path, client=self.client)

    def install(self, root: Path) -> services.InstallModResult:
        """Install the mod with what it needs."""
        return services.install_mod(root, MOD_ID, db_path=self.db_path, client=self.client)

    def update(self, root: Path) -> services.UpdateResult:
        """Update the mod."""
        return services.update_mod(root, f"Mod{MOD_ID}", db_path=self.db_path, client=self.client)

    def names(self, root: Path) -> list[str]:
        """Return the names the list shows with only compatible mods in it."""
        return [entry.mod.name for entry in services.browse_catalog(root, compatible_only=True, db_path=self.db_path)]

    def _summary(self, mod_id: int, known: Version) -> JsonDict:
        builds = [
            {
                "id": build_id,
                "link": f"{PAGE}/{mod_id}/{known.number}/{build_id}",
                "content_length": len(self.file(mod_id, known.number, str(build_id))),
                "spt_version_constraint": spt,
                "verification_status": "verified",
            }
            for build_id, spt in known.builds or ()
        ]
        return {
            "id": known.version_id,
            "version": known.number,
            "spt_version_constraint": known.spt,
            "downloads": 1,
            "published_at": "2026-12-01T00:00:00Z",
            **({} if known.builds is None else {"builds": builds}),
        }

    def _version(self, mod_id: int, known: Version) -> JsonDict:
        newest = newest_build(known.builds)
        link = f"{PAGE}/{mod_id}/{known.number}" + (f"/{newest}" if len(known.builds or ()) > 1 else "")
        size = len(self.file(mod_id, known.number, newest))
        return version_json(**self._summary(mod_id, known), link=link, content_length=size)

    def _answer_updates(self, _: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=success_envelope(self.updates))

    def _answer_mods(self, _: httpx.Request) -> httpx.Response:
        mods = [
            mod_json_full(
                id=mod_id,
                name=f"Mod{mod_id}",
                versions=[self._summary(mod_id, known) for known in versions],
                updated_at="2026-12-01T00:00:00Z",
            )
            for mod_id, versions in self.versions.items()
        ]
        return httpx.Response(200, json=page_envelope(mods))

    def _answer_dependencies(self, request: httpx.Request) -> httpx.Response:
        nodes = [
            dep_node(
                mod_id=mod_id,
                name=f"Mod{mod_id}",
                version="2.0.0",
                version_id=VERSION_ID + 1,
                link=f"{PAGE}/{mod_id}/2.0.0",
                content_length=len(self.file(mod_id, "2.0.0", newest_build(self.versions[mod_id][0].builds))),
            )
            for mod_id in self.needed
        ]
        return httpx.Response(200, json=success_envelope({request.url.params["mods"]: nodes}))


def newest_build(builds: Builds | None) -> str:
    """Return the id of the build for the newest SPT, which the version itself leads to."""
    return str(max(builds, key=lambda build: build[1].lstrip("~"))[0]) if builds else "only"


def installed_build(root: Path, mod_id: int = MOD_ID) -> str:
    """Return which build of the mod lies in the game folder."""
    return (root / MODS / f"Mod{mod_id}/build.txt").read_text(encoding="utf-8")


def recorded_link(root: Path) -> str:
    """Return the link the mod was recorded with."""
    return next(mod.source for mod in services.list_mods(root) if mod.name == f"Mod{MOD_ID}")


@pytest.fixture
def make_game(fake_game_dir: Path) -> MakeGame:
    """Return how to set up the game folder with one SPT version."""

    def _make(spt_version: str) -> Path:
        core = fake_game_dir / "SPT/SPT_Data/configs/core.json"
        core.write_text(json.dumps({"sptVersion": spt_version}), encoding="utf-8")
        clean_repo_at(fake_game_dir)
        return fake_game_dir

    return _make


@pytest.fixture
def game(make_game: MakeGame) -> Path:
    """The game folder of a player on SPT 4.1.0."""
    return make_game("4.1.0")


@pytest.fixture
def forge(
    respx_router: respx.MockRouter, client_factory: ClientFactory, isolated_default_db_path: Path, tmp_path: Path
) -> BuildForge:
    """A Forge without mods; its list is cached where the command line looks for it."""
    isolated_default_db_path.parent.mkdir(parents=True)
    return BuildForge(respx_router, client_factory(), isolated_default_db_path, tmp_path / "published")


@pytest.mark.parametrize(
    ("spt_version", "build"),
    [pytest.param("4.1.0", FOR_41, id="spt-4.1"), pytest.param("5.0.0", FOR_50, id="spt-5.0")],
)
@pytest.mark.parametrize("builds", [BOTH, BOTH[::-1]], ids=["newest-first", "oldest-first"])
def test_each_spt_version_gets_its_own_build(
    make_game: MakeGame, forge: BuildForge, builds: Builds, spt_version: str, build: int
) -> None:
    """Install one version into both games: file, size and recorded link are those of the fitting build."""
    root = make_game(spt_version)
    forge.publish(builds)
    forge.sync(root)

    (entry,) = forge.install(root).plan.entries

    assert installed_build(root) == str(build)
    assert entry.content_length == len(forge.file(MOD_ID, "2.0.0", str(build)))
    assert recorded_link(root) == f"{PAGE}/{MOD_ID}/2.0.0/{build}"


@pytest.mark.parametrize("spelling", ["~4.1.0", "4.1.*", "4.1.X", "4.1.x", "4.1.0", "4", "~4.1"])
def test_every_spelling_of_an_spt_version_is_understood(game: Path, forge: BuildForge, spelling: str) -> None:
    """The Forge writes the SPT versions of a build in several ways, one exact version per build among them."""
    forge.publish([(1, "5.0.1"), (2, "5"), (3, spelling), (4, "4.0.0"), (5, "4.2.X")])
    forge.sync(game)

    forge.install(game)

    assert installed_build(game) == "3"


def test_of_two_fitting_builds_the_one_published_last_is_taken(game: Path, forge: BuildForge) -> None:
    """The order of the list says nothing, so the higher id decides."""
    forge.publish([(3, "~4.1.0"), (9, "4.1.0"), (5, "4.1.x"), (10, "~5.0.0")])
    forge.sync(game)

    forge.install(game)

    assert installed_build(game) == "9"


@pytest.mark.parametrize("synced", [True, False], ids=["synced-again", "not-synced"])
def test_a_mod_list_from_before_builds_leads_to_the_right_file(game: Path, forge: BuildForge, synced: bool) -> None:
    """Open a database of an older sptmod, which holds a link and knows no builds.

    That link leads to the file for SPT 5.0 by now. With or without a sync the
    Forge is asked before anything is downloaded.
    """
    forge.publish(None, spt="~4.1.0")
    forge.sync(game)
    services.get_mod_details(MOD_ID, db_path=forge.db_path, client=forge.client)
    with sqlite3.connect(forge.db_path) as database:
        database.execute("ALTER TABLE versions DROP COLUMN builds")
        database.execute("UPDATE sync_state SET value = '2' WHERE key = 'data_version'")
    database.close()
    forge.publish(BOTH)
    if synced:
        forge.sync(game)

    forge.install(game)

    assert installed_build(game) == str(FOR_41)


def test_a_sync_brings_a_build_added_to_a_known_version(game: Path, forge: BuildForge) -> None:
    """A version only for SPT 5.0 gets a build for 4.1: the mod becomes compatible and its new file is installed.

    The change check of the SPT version follows in the same way.
    """
    forge.publish(BOTH[:1], spt="~5.0.0")
    forge.sync(game)
    services.get_mod_details(MOD_ID, db_path=forge.db_path, client=forge.client)
    before = forge.names(game)
    with pytest.raises(NoCompatibleVersionError):
        forge.install(game)

    forge.publish(BOTH)
    forge.sync(game)

    assert (before, forge.names(game)) == ([], [f"Mod{MOD_ID}"])
    forge.install(game)
    assert installed_build(game) == str(FOR_41)
    for version, fits in (("5.0.0", True), ("4.0.0", False)):
        report = services.check_spt_compatibility(game, version, db_path=forge.db_path)
        assert (report.compatible == [f"Mod{MOD_ID}"], report.incompatible == [f"Mod{MOD_ID}"]) == (fits, not fits)


def test_a_link_stored_for_other_builds_is_not_used_again(game: Path, forge: BuildForge) -> None:
    """Of two builds only the one for 4.1 is left, so the stored link of the version is the one of the other."""
    forge.publish(BOTH)
    forge.sync(game)
    services.get_mod_details(MOD_ID, db_path=forge.db_path, client=forge.client)
    forge.publish(BOTH[1:], spt="~4.1.0")
    forge.sync(game)

    forge.install(game)

    assert installed_build(game) == str(FOR_41)


def test_a_sync_without_builds_keeps_the_known_ones(game: Path, forge: BuildForge) -> None:
    """The Forge may leave the builds out of an answer, which does not mean that there are none."""
    forge.publish(BOTH)
    forge.sync(game)
    forge.publish(None)
    forge.sync(game)

    assert forge.names(game) == [f"Mod{MOD_ID}"]
    assert services.plan_mod_install(game, MOD_ID, db_path=forge.db_path, client=forge.client).entries[
        0
    ].link == f"{PAGE}/{MOD_ID}/2.0.0/{FOR_41}"


@pytest.mark.parametrize("builds", [None, [], [(FOR_41, "~4.1.0")]], ids=["left-out", "none", "one"])
def test_a_version_without_a_choice_is_installed_by_its_own_link(
    game: Path, forge: BuildForge, builds: Builds | None
) -> None:
    """Without several builds the version's own link is used and recorded."""
    forge.publish(builds, spt="~4.1.0")
    forge.sync(game)

    forge.install(game)

    assert recorded_link(game) == f"{PAGE}/{MOD_ID}/2.0.0"


def test_without_a_fitting_build_nothing_is_installed(game: Path, forge: BuildForge) -> None:
    """A version for SPT 4.0 and 5.0 is refused on 4.1, in plain words, and not listed as compatible."""
    forge.publish([(FOR_50, "~5.0.0"), (FOR_41, "~4.0.0")], spt=">=4.0.0")
    forge.sync(game)

    with pytest.raises(NoCompatibleVersionError, match="supports SPT 4.1.0"):
        forge.install(game)

    assert forge.names(game) == []
    assert services.list_mods(game) == []


def test_a_dependency_gets_the_fitting_build(game: Path, forge: BuildForge) -> None:
    """The Forge names the link of the version for a dependency; the build is chosen all the same."""
    forge.publish(BOTH)
    forge.needed = [7]
    forge.publish([(71, "~5.0.0"), (72, "~4.1.0")], mod_id=7, version_id=VERSION_ID + 1)
    forge.sync(game)

    forge.install(game)

    assert (installed_build(game, 7), installed_build(game)) == ("72", str(FOR_41))


@pytest.mark.parametrize("listed", [None, [(72, "~4.1.0")]], ids=["not-in-the-mod-list", "before-the-second-build"])
def test_a_dependency_the_mod_list_is_behind_on_gets_the_fitting_build(
    game: Path, forge: BuildForge, listed: Builds | None
) -> None:
    """The dependency, or its build for SPT 5.0, was published after the last sync.

    The answer about dependencies leads to that build, so its versions are
    asked for before the download.
    """
    forge.publish(BOTH)
    forge.needed = [7]
    if listed is not None:
        forge.publish(listed, mod_id=7, version_id=VERSION_ID + 1, spt="~4.1.0")
    forge.sync(game)
    forge.publish([(71, "~5.0.0"), (72, "~4.1.0")], mod_id=7, version_id=VERSION_ID + 1)

    forge.install(game)

    assert installed_build(game, 7) == "72"


def test_a_dependency_the_forge_does_not_list_keeps_the_link_it_named(game: Path, forge: BuildForge) -> None:
    """The versions of the mod lack the planned one, so the answer about dependencies is all there is."""
    forge.publish(BOTH)
    forge.publish([(71, "~4.1.0")], mod_id=7, version_id=1)
    forge.needed = [7]
    forge.sync(game)

    plan = services.plan_mod_install(game, MOD_ID, db_path=forge.db_path, client=forge.client)

    assert plan.entries[0].link == f"{PAGE}/7/2.0.0"


@pytest.mark.parametrize("same_size", [False, True], ids=["sizes-differ", "same-size"])
def test_a_link_stored_before_a_second_build_is_not_used(game: Path, forge: BuildForge, same_size: bool) -> None:
    """The mod list knows the only build and the link of the version, and the author adds a build for SPT 5.0.

    That link leads to the new build by now, whose size may be the same.
    """
    forge.same_size = same_size
    forge.publish(BOTH[1:], spt="~4.1.0")
    forge.sync(game)
    services.get_mod_details(MOD_ID, db_path=forge.db_path, client=forge.client)
    forge.publish(BOTH)
    forge.serve(f"{PAGE}/{MOD_ID}/2.0.0", MOD_ID, "2.0.0", str(FOR_50))

    forge.install(game)

    assert installed_build(game) == str(FOR_41)


def test_a_mod_list_of_the_last_release_is_synced_in_full(game: Path, forge: BuildForge) -> None:
    """It knows no builds, so the next sync has to bring them for every mod and not only for recently changed ones."""
    forge.publish(BOTH)
    forge.sync(game)
    with sqlite3.connect(forge.db_path) as database:
        database.execute("UPDATE sync_state SET value = '2' WHERE key = 'data_version'")
    database.close()

    results = [services.sync_catalog(game, db_path=forge.db_path, client=forge.client) for _ in range(2)]

    assert [result.full for result in results] == [True, False]


def test_a_dependency_without_a_fitting_build_stops_the_install(game: Path, forge: BuildForge) -> None:
    """Nothing is installed, and the refusal names the dependency."""
    forge.publish(BOTH)
    forge.publish([(71, "~5.0.0"), (72, "~4.0.0")], mod_id=7, version_id=VERSION_ID + 1)
    forge.needed = [7]
    forge.sync(game)

    with pytest.raises(NoCompatibleVersionError, match="Mod7 2.0.0 has no download for SPT 4.1.0"):
        forge.install(game)

    assert services.list_mods(game) == []



@pytest.mark.parametrize(
    ("builds", "used"), [pytest.param(BOTH, False, id="several"), pytest.param(BOTH[1:], True, id="one")]
)
def test_a_file_kept_by_an_older_sptmod_counts_only_for_a_single_build(
    game: Path, forge: BuildForge, builds: Builds, used: bool
) -> None:
    """The cache used to know the version alone, so a file kept under it can be of any build."""
    forge.same_size = True
    seed_download_cache_entry(download_cache_dir(), VERSION_ID, "Old.zip", forge.file(MOD_ID, "2.0.0", "older"))
    forge.publish(builds, spt="~4.1.0")
    forge.sync(game)

    forge.install(game)

    assert installed_build(game) == ("older" if used else str(FOR_41))


def test_the_kept_files_of_two_builds_do_not_mix(make_game: MakeGame, forge: BuildForge) -> None:
    """Install on 4.1, then with the same cache on 5.0 and on 4.1 again, which downloads nothing more."""
    root = make_game("4.1.0")
    core = root / "SPT/SPT_Data/configs/core.json"
    forge.publish(BOTH)
    forge.sync(root)
    route = forge.serve(f"{PAGE}/{MOD_ID}/2.0.0/{FOR_41}", MOD_ID, "2.0.0", str(FOR_41))

    seen: list[str] = []
    for spt_version in ("4.1.0", "5.0.0", "4.1.0"):
        core.write_text(json.dumps({"sptVersion": spt_version}), encoding="utf-8")
        if seen:
            services.snapshot(root)
        forge.install(root)
        seen.append(installed_build(root))
        services.remove_mod(root, f"Mod{MOD_ID}")

    assert seen == [str(FOR_41), str(FOR_50), str(FOR_41)]
    assert route.call_count == 1


@pytest.mark.parametrize("updating", [False, True], ids=["install", "update"])
def test_an_unusable_file_of_a_build_is_downloaded_again(game: Path, forge: BuildForge, updating: bool) -> None:
    """A kept file that cannot be unpacked is dropped under the build it was kept for, so the next try works."""
    forge.publish(BOTH)
    forge.sync(game)
    link = f"{PAGE}/{MOD_ID}/2.0.0/{FOR_41}"
    good = forge.file(MOD_ID, "2.0.0", str(FOR_41))
    broken = httpx.Response(200, content=b"x" * len(good))
    forge.router.get(link).mock(side_effect=[broken, httpx.Response(200, content=good)])
    if updating:
        install_by_hand(game, forge, "1.0.0")
        offer_update(forge, link, len(good))
    attempt = forge.update if updating else forge.install

    with pytest.raises(ArchiveError):
        attempt(game)
    attempt(game)

    assert installed_build(game) == str(FOR_41)


def install_by_hand(root: Path, shelf: BuildForge, number: str, source: str = "old.zip", label: str = "old") -> None:
    """Install a file of the mod as version ``number``, recorded with ``source`` and linked to the Forge."""
    archive = root.parent / "by-hand.zip"
    archive.write_bytes(shelf.file(MOD_ID, number, label))
    services.install_from_archive(
        root, archive, forge_id=str(MOD_ID), forge_version_id=str(VERSION_ID), source=source
    )


def offer_update(shelf: BuildForge, link: str, size: int) -> None:
    """Let the Forge recommend version 2.0.0 at ``link``."""
    shelf.updates = updates_payload(
        "4.1.0",
        updates=[
            {
                "current_version": current_version_json(
                    version_id=1, mod_id=MOD_ID, name=f"Mod{MOD_ID}", version="1.0.0"
                ),
                "recommended_version": recommended_version_json(
                    version_id=VERSION_ID, version="2.0.0", link=link, content_length=size, spt_version="4.1.0"
                ),
                "update_reason": "newer",
            }
        ],
    )


def test_an_update_ignores_a_file_kept_for_an_unknown_build(game: Path, forge: BuildForge) -> None:
    """The Forge recommends the right build, and a file an older sptmod kept of that version is not taken for it."""
    forge.same_size = True
    forge.publish(BOTH)
    seed_download_cache_entry(
        download_cache_dir(), VERSION_ID, "Old.zip", forge.file(MOD_ID, "2.0.0", str(FOR_50))
    )
    install_by_hand(game, forge, "1.0.0")
    offer_update(forge, f"{PAGE}/{MOD_ID}/2.0.0/{FOR_41}", len(forge.file(MOD_ID, "2.0.0", str(FOR_41))))

    forge.update(game)

    assert installed_build(game) == str(FOR_41)


def test_a_version_the_forge_never_published_is_updated_to_the_fitting_build(game: Path, forge: BuildForge) -> None:
    """The Forge calls 2.0.0 up to date, which is newer than the installed 1.5.0.1, and names no download.

    It is looked up then, and the version itself leads to the file for SPT 5.0.
    """
    never_published(game, forge, BOTH)

    result = forge.update(game)

    assert (result.version, installed_build(game)) == ("2.0.0", str(FOR_41))


def test_an_unpublished_version_without_a_fitting_build_stays(game: Path, forge: BuildForge) -> None:
    """None of the files is for the game's SPT, so the update is refused and the installed file stays."""
    never_published(game, forge, [(FOR_50, "~5.0.0"), (FOR_41, "~4.0.0")])

    with pytest.raises(ArchiveError, match="no download link"):
        forge.update(game)

    assert installed_build(game) == "old"


def never_published(root: Path, shelf: BuildForge, builds: Builds) -> None:
    """Install version 1.5.0.1, which the Forge does not know, and let it answer about 2.0.0 instead."""
    shelf.publish(builds)
    shelf.sync(root)
    install_by_hand(root, shelf, "1.5.0.1")
    current = current_version_json(version_id=VERSION_ID, mod_id=MOD_ID, name="Mod", version="2.0.0")
    shelf.updates = updates_payload("4.1.0", up_to_date=[{**current, "spt_versions": ["4.1.0"]}])


def test_a_build_added_since_the_last_sync_is_not_taken_for_the_fitting_one(game: Path, forge: BuildForge) -> None:
    """The mod list knows a version for SPT 4.1 only, without its link, and the author adds a build for 5.0.

    The link is asked for on install, and the version itself leads to the new
    build by then.
    """
    forge.publish(BOTH[1:], spt="4.1.*")
    forge.sync(game)
    forge.publish(BOTH)

    forge.install(game)

    assert installed_build(game) == str(FOR_41)


@pytest.mark.parametrize("same_size", [False, True], ids=["sizes-differ", "same-size"])
def test_two_installations_sharing_the_cache_get_their_own_build(
    game: Path, tmp_path: Path, forge: BuildForge, same_size: bool
) -> None:
    """Update the mod in a game on SPT 5.0 and then in one on 4.1, each by the link the Forge recommends.

    The size tells a kept file of another build only where the two differ.
    """
    other = tmp_path / "other/game"
    shutil.copytree(game, other)
    (other / "SPT/SPT_Data/configs/core.json").write_text('{"sptVersion": "5.0.0"}', encoding="utf-8")
    services.snapshot(other)
    forge.same_size = same_size
    forge.publish(BOTH)

    for root, build in ((other, FOR_50), (game, FOR_41)):
        install_by_hand(root, forge, "1.0.0")
        offer_update(forge, f"{PAGE}/{MOD_ID}/2.0.0/{build}", len(forge.file(MOD_ID, "2.0.0", str(build))))
        forge.update(root)

    assert (installed_build(other), installed_build(game)) == (str(FOR_50), str(FOR_41))


def test_the_details_carry_the_builds(game: Path, forge: BuildForge) -> None:
    """The versions of the detail view say which file is for which SPT version."""
    forge.publish(BOTH)
    forge.sync(game)

    details = services.get_mod_details(MOD_ID, db_path=forge.db_path, client=forge.client)

    assert [(build.id, build.spt_version_constraint) for build in details.versions[0].builds or ()] == list(BOTH)
    with Catalog(forge.db_path) as catalog:
        assert catalog.get_versions(MOD_ID) == details.versions

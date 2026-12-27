"""Options and fixtures of the black-box scenarios.

Fixtures are thin: each one only starts and stops a harness object that works
without pytest too.
"""

import shutil
from collections.abc import Callable, Generator, Iterator
from itertools import count
from pathlib import Path

import pytest

from blackbox.driver import BINARY_ENV, Sptmod, SptmodBinary, find_binary
from blackbox.errors import HarnessError
from blackbox.forge import FakeForge
from blackbox.game import GameFolder, build_game
from blackbox.interrupted_scenario import PlayedGame, PlayedGames, build_played_game
from blackbox.isolation import IsolatedEnvironment
from blackbox.launch_scenario import LaunchScenario
from blackbox.launch_stubs import LaunchStubs, create_certificate
from blackbox.layouts import SPT_40, SPT_41, SPT_50, Layout
from blackbox.live_game import LiveGame, assert_untouched, build_live_game, fingerprint, folder_elsewhere
from blackbox.new_installation import Creation, Offer, offer
from blackbox.operations import CliOperations, Operations, RpcOperations

type Connect = Callable[[GameFolder], Sptmod]
type Prepare = Callable[[], Creation]

# One scenario runs many processes; only a hang ever gets here.
TEST_TIMEOUT_SECONDS = 180

_BINARY = pytest.StashKey[SptmodBinary]()
_FAILED = pytest.StashKey[bool]()


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add the option naming the binary under test."""
    parser.addoption("--sptmod-binary", help=f"sptmod binary to test (default: ${BINARY_ENV}, else PATH)")


def pytest_configure(config: pytest.Config) -> None:
    """Find the binary before anything runs, so a missing one fails the whole run."""
    try:
        binary = find_binary(config.getoption("--sptmod-binary"))
    except HarnessError as error:
        raise pytest.UsageError(str(error)) from error
    config.stash[_BINARY] = binary
    config.option.sptmod_packaged = binary.packaged


def pytest_report_header(config: pytest.Config) -> str:
    """Name the binary under test in the output."""
    binary = config.stash[_BINARY]
    return f"sptmod binary: {binary.path} ({'packaged' if binary.packaged else 'from source'})"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Give every scenario the time limit of this suite.

    An ini file cannot: pytest takes the value of ``--sptmod-binary PATH`` for
    a test path when it looks for one, and then reads the configuration of the
    unit tests with their five seconds.
    """
    for item in items:
        if item.get_closest_marker("timeout") is None:
            item.add_marker(pytest.mark.timeout(TEST_TIMEOUT_SECONDS))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Delete the folder of a scenario as soon as it has ended without a failure.

    The game folders of one run have several hundred thousand files, enough to
    fill a temporary file system. pytest's own retention policy would keep
    those of every expected failure.
    """
    report = yield
    if report.failed:
        item.stash[_FAILED] = True
    if report.when == "teardown" and _FAILED not in item.stash and isinstance(item, pytest.Function):
        folder = item.funcargs.get("tmp_path")
        if isinstance(folder, Path):
            shutil.rmtree(folder, ignore_errors=True)
    return report


@pytest.fixture(scope="session")
def sptmod_binary(request: pytest.FixtureRequest) -> SptmodBinary:
    """Return the binary under test."""
    return request.config.stash[_BINARY]


@pytest.fixture
def forge() -> Iterator[FakeForge]:
    """Run an empty fake Forge and fail the test on requests it does not know."""
    with FakeForge() as server:
        yield server
    server.verify()


@pytest.fixture
def environment(tmp_path: Path, forge: FakeForge) -> IsolatedEnvironment:
    """Return the private environment of the test's child processes."""
    return IsolatedEnvironment(tmp_path, forge)


@pytest.fixture
def connect(sptmod_binary: SptmodBinary, environment: IsolatedEnvironment) -> Connect:
    """Return a function binding the binary under test to a game folder."""
    return lambda game: Sptmod(sptmod_binary, environment, game)


@pytest.fixture(
    params=[
        pytest.param(SPT_40, id="spt-4.0"),
        pytest.param(SPT_41, id="spt-4.1"),
        pytest.param(SPT_50, id="spt-5.0"),
    ]
)
def game(request: pytest.FixtureRequest, tmp_path: Path) -> GameFolder:
    """Return an unmodded game folder sptmod has not seen yet, once per layout."""
    layout: Layout = request.param
    return build_game(tmp_path / "game", layout)


@pytest.fixture
def sptmod(connect: Connect, game: GameFolder) -> Sptmod:
    """Return the binary bound to the unmanaged game folder of :func:`game`."""
    return connect(game)


@pytest.fixture(
    params=[
        pytest.param((CliOperations, SPT_40), id="cli-on-spt-4.0"),
        pytest.param((RpcOperations, SPT_41), id="rpc-on-spt-4.1"),
        pytest.param((RpcOperations, SPT_50), id="rpc-on-spt-5.0"),
    ]
)
def managed(request: pytest.FixtureRequest, tmp_path: Path, connect: Connect) -> Operations:
    """Return the operations on a game folder already set up with sptmod.

    The transports are spread over the layouts, so all are covered without
    running every scenario on every pair.
    """
    factory: Callable[[Sptmod], Operations]
    layout: Layout
    factory, layout = request.param
    driver = connect(build_game(tmp_path / "game", layout))
    driver.arrange_rpc("init_game_dir")
    operations: Operations = factory(driver)
    return operations


@pytest.fixture(scope="session")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create the self-signed certificate of the stub SPT servers."""
    return create_certificate(tmp_path_factory.mktemp("certificate"))


@pytest.fixture
def stubs(tmp_path: Path, environment: IsolatedEnvironment, certificate: Path) -> Iterator[LaunchStubs]:
    """Return the stand-ins for server and game; all their processes are gone afterwards."""
    launch_stubs = LaunchStubs(tmp_path / "stubs", environment, certificate)
    yield launch_stubs
    launch_stubs.close()


@pytest.fixture
def launchable(tmp_path: Path, stubs: LaunchStubs, connect: Connect) -> LaunchScenario:
    """Return an SPT 4.1 game that is set up with sptmod and can be launched with the stubs."""
    return LaunchScenario.set_up(connect(build_game(tmp_path / "game", SPT_41)), stubs)


@pytest.fixture(scope="session")
def played_game_template(tmp_path_factory: pytest.TempPathFactory, sptmod_binary: SptmodBinary) -> Path:
    """Build the game every scenario about an interrupted operation starts from."""
    return build_played_game(tmp_path_factory.mktemp("played"), sptmod_binary)


@pytest.fixture(scope="session")
def known_steps() -> dict[str, list[str]]:
    """Return where sweeps remember the steps of an operation, so each is counted once."""
    return {}


@pytest.fixture
def played_games(
    played_game_template: Path, tmp_path: Path, sptmod_binary: SptmodBinary, forge: FakeForge
) -> Iterator[PlayedGames]:
    """Return a source of copies of that game; none of their processes is left afterwards."""
    games = PlayedGames(played_game_template, tmp_path, sptmod_binary, forge)
    yield games
    games.close()


@pytest.fixture
def played_game(played_games: PlayedGames) -> PlayedGame:
    """Return one copy of the played game."""
    return played_games.copy()


@pytest.fixture(scope="session")
def live_games(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[Layout, LiveGame]]:
    """Build one live game per SPT series, which every scenario of this run only reads."""
    with folder_elsewhere(tmp_path_factory.getbasetemp()) as folder:
        yield {
            layout: build_live_game(folder / layout.spt_version, layout.client_build) for layout in (SPT_41, SPT_50)
        }


@pytest.fixture
def live_game(live_games: dict[Layout, LiveGame]) -> Iterator[LiveGame]:
    """Return the live game for SPT 4.1; the scenario fails when it changed the smallest thing in it."""
    own = live_games[SPT_41]
    before = fingerprint(own.root)
    yield own
    assert_untouched(own.root, before)


@pytest.fixture
def offered(forge: FakeForge) -> Offer:
    """Publish the SPT 4.1 release that fits :func:`live_game`."""
    return offer(forge, SPT_41)


@pytest.fixture
def prepare(
    tmp_path: Path, sptmod_binary: SptmodBinary, forge: FakeForge, live_game: LiveGame, offered: Offer
) -> Iterator[Prepare]:
    """Return a source of new installations to create; none of their processes is left afterwards."""
    prepared: list[Creation] = []
    numbers = count()

    def create() -> Creation:
        new = Creation(tmp_path / f"new-{next(numbers)}", sptmod_binary, forge, live_game, offered)
        prepared.append(new)
        return new

    yield create
    for started in prepared:
        started.close()


@pytest.fixture
def creation(prepare: Prepare) -> Creation:
    """Return one new installation to create."""
    return prepare()

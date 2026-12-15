"""Options and fixtures that put the packaged app in front of every desktop test.

Run it from the repository root, naming the Debian package to test::

    uv run pytest apptest --app-package=sptmod.deb --app-artifacts=evidence

The ``=`` matters: pytest takes a separate value for a test path and then reads
the configuration of the unit tests instead of this suite's.
"""

import os
from collections.abc import Generator, Iterator
from pathlib import Path

import pytest
from blackbox.driver import Sptmod, find_binary
from blackbox.forge import FakeForge
from blackbox.game import build_game
from blackbox.isolation import IsolatedEnvironment

from apptest.desktop import DesktopApp, DesktopError, sidecar_of, unpack_deb, virtual_display

PACKAGE_ENV = "SPTMOD_APP_PACKAGE"
# Every wait has its own, shorter deadline; only a hang ever gets here.
TEST_TIMEOUT_SECONDS = 180
_APP = pytest.StashKey[DesktopApp]()


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add the options naming the package under test and the folder for failure evidence."""
    group = parser.getgroup("desktop app")
    group.addoption("--app-package", help=f"Debian package of the app (default: ${PACKAGE_ENV})")
    group.addoption("--app-artifacts", type=Path, help="folder for a screenshot and the app's stderr of failed tests")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Give every test the time limit of this suite, whichever configuration file pytest reads."""
    for item in items:
        item.add_marker(pytest.mark.timeout(TEST_TIMEOUT_SECONDS))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Save the evidence of a failed test while its app is still on screen."""
    report = yield
    directory: Path | None = item.config.getoption("--app-artifacts")
    started = item.config.stash.get(_APP, None)
    if report.failed and report.when != "teardown" and directory is not None and started is not None:
        started.save_evidence(directory / item.name)
    return report


@pytest.fixture(scope="session")
def app_executable(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Unpack the package under test once and return the app executable in it."""
    package: str | None = request.config.getoption("--app-package") or os.environ.get(PACKAGE_ENV)
    if not package:
        raise DesktopError(f"name the app's Debian package with --app-package or {PACKAGE_ENV}")
    return unpack_deb(Path(package), tmp_path_factory.mktemp("package"))


@pytest.fixture(scope="session")
def display() -> Iterator[str]:
    """Run one virtual display for the whole run."""
    with virtual_display() as name:
        yield name


@pytest.fixture
def forge() -> Iterator[FakeForge]:
    """Run an empty fake Forge for one test and fail it on requests the Forge does not know."""
    with FakeForge() as server:
        yield server
    server.verify()


@pytest.fixture
def environment(tmp_path: Path, forge: FakeForge, display: str) -> IsolatedEnvironment:
    """Return the private environment the app runs in, with the display added."""
    isolated = IsolatedEnvironment(tmp_path, forge)
    isolated.extra["DISPLAY"] = display
    isolated.extra["GDK_BACKEND"] = "x11"
    return isolated


@pytest.fixture
def sptmod(app_executable: Path, environment: IsolatedEnvironment, tmp_path: Path) -> Sptmod:
    """Return the sidecar of the package, bound to an unmodded game folder sptmod has not seen yet."""
    sidecar = find_binary(str(sidecar_of(app_executable)))
    return Sptmod(sidecar, environment, build_game(tmp_path / "SPT game"))


@pytest.fixture
def app(
    request: pytest.FixtureRequest,
    app_executable: Path,
    environment: IsolatedEnvironment,
    tmp_path: Path,
) -> Iterator[DesktopApp]:
    """Start the app for one test and close it afterwards."""
    stash = request.config.stash
    stash[_APP] = DesktopApp(app_executable, environment.variables(), tmp_path / "app-stderr.log")

    def forget() -> None:
        del stash[_APP]

    # Not part of the cleanup below: the report of an app that did not start
    # is written after that, and still needs the log.
    request.addfinalizer(forget)
    with stash[_APP].running() as started:
        yield started

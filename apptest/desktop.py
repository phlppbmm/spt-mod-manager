"""Starts the packaged desktop app on a virtual display, under WebDriver control."""

import contextlib
import os
import shutil
import socket
import subprocess
import time
import urllib.error
from collections.abc import Generator, Mapping
from pathlib import Path
from typing import Final, Self

import psutil
from blackbox.errors import HarnessError

from apptest.webdriver import Page, WebDriverError, request

START_TIMEOUT: Final = 30.0
STOP_TIMEOUT: Final = 10.0
POLL_INTERVAL: Final = 0.05


class DesktopError(HarnessError):
    """Something the desktop tests need is missing or did not start."""


def require_program(name: str) -> str:
    """Return the path of ``name``; a missing program fails the run instead of skipping it."""
    found = shutil.which(name)
    if found is None:
        raise DesktopError(f"{name} is not installed")
    return found


def unpack_deb(package: Path, target: Path) -> Path:
    """Unpack the Debian package into ``target`` and return the app executable inside."""
    if not package.is_file():
        raise DesktopError(f"no app package at {package}")
    subprocess.run([require_program("dpkg-deb"), "--extract", package, target], check=True)
    executables = list((target / "usr" / "bin").iterdir())
    if len(executables) != 1:
        raise DesktopError(f"{package} holds {len(executables)} executables in usr/bin, expected one")
    return executables[0]


def sidecar_of(executable: Path) -> Path:
    """Return the sptmod CLI bundled with the app ``executable``."""
    return executable.parents[1] / "lib" / "sptmod" / "sidecar" / "sptmod"


@contextlib.contextmanager
def virtual_display() -> Generator[str]:
    """Run Xvfb on a display number it picks itself and yield that display."""
    reader, writer = os.pipe()
    command = [require_program("Xvfb"), "-displayfd", str(writer), "-screen", "0", "1280x900x24", "-nolisten", "tcp"]
    with subprocess.Popen(command, pass_fds=(writer,), stderr=subprocess.DEVNULL) as server:
        os.close(writer)
        with os.fdopen(reader) as announced:
            number = announced.readline().strip()
        try:
            if not number:
                raise DesktopError("Xvfb ended without opening a display")
            yield f":{number}"
        finally:
            server.terminate()


class DesktopApp:
    """One app process with its own WebDriver, environment and log."""

    def __init__(self, executable: Path, environment: Mapping[str, str], log: Path) -> None:
        self._executable = executable
        self._environment = {
            **environment,
            "TAURI_AUTOMATION": "true",
            "TAURI_WEBVIEW_AUTOMATION": "true",
        }
        self._log = log
        self._driver: subprocess.Popen[bytes] | None = None
        self._page: Page | None = None

    @property
    def page(self) -> Page:
        """The web view of the running app."""
        if self._page is None:
            raise DesktopError("the app is not running")
        return self._page

    @property
    def log(self) -> str:
        """Everything the app has written to stderr so far."""
        return self._log.read_text(encoding="utf-8", errors="replace")

    @contextlib.contextmanager
    def running(self) -> Generator[Self]:
        """Keep the driver and, below it, the app running; both log to the same file."""
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        command = [require_program("WebKitWebDriver"), f"--port={port}"]
        with (
            self._log.open("wb") as sink,
            subprocess.Popen(command, env=self._environment, stdout=sink, stderr=sink) as driver,
        ):
            self._driver = driver
            try:
                self._connect(driver, f"http://127.0.0.1:{port}")
                yield self
            finally:
                self._stop(driver)

    def process(self) -> psutil.Process:
        """Return the app's main process."""
        for process in self._descendants():
            with contextlib.suppress(psutil.Error):
                if Path(process.exe()) == self._executable:
                    return process
        raise DesktopError(f"{self._executable} is not running:\n{self.log}")

    def save_evidence(self, directory: Path) -> None:
        """Store the app's stderr and, while it still runs, a screenshot in ``directory``."""
        directory.mkdir(parents=True, exist_ok=True)
        if self._log.exists():
            shutil.copyfile(self._log, directory / "app-stderr.log")
        if self._page is not None:
            try:
                (directory / "screenshot.png").write_bytes(self._page.screenshot())
            except (WebDriverError, OSError) as error:
                (directory / "screenshot-failed.txt").write_text(f"{error}\n", encoding="utf-8")

    def _connect(self, driver: subprocess.Popen[bytes], url: str) -> None:
        """Wait for the driver and let it start the app."""
        deadline = time.monotonic() + START_TIMEOUT
        while not _answers(url):
            if driver.poll() is not None or time.monotonic() > deadline:
                raise DesktopError(f"WebKitWebDriver did not start:\n{self.log}")
            time.sleep(POLL_INTERVAL)
        self._page = Page(url, str(self._executable))

    def _stop(self, driver: subprocess.Popen[bytes]) -> None:
        """Close the app and end every process it left behind."""
        processes = self._descendants()
        if self._page is not None:
            with contextlib.suppress(WebDriverError, OSError):
                self._page.quit()
        self._page = None
        self._driver = None
        driver.terminate()
        _, alive = psutil.wait_procs(processes, STOP_TIMEOUT)
        for process in alive:
            with contextlib.suppress(psutil.NoSuchProcess):
                process.kill()

    def _descendants(self) -> list[psutil.Process]:
        if self._driver is None:
            return []
        try:
            return psutil.Process(self._driver.pid).children(recursive=True)
        except psutil.NoSuchProcess:
            return []


def _answers(url: str) -> bool:
    try:
        request("GET", f"{url}/status")
    except (urllib.error.URLError, ConnectionError):
        return False
    return True

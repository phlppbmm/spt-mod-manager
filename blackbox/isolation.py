"""The environment every child process of a scenario runs in.

Nothing of the machine's user leaks in and nothing of the scenario leaks out:
home and all application folders are fresh, inherited ``GIT_*``, ``WINE*`` and
``SPTMOD_*`` variables are gone, the Forge and the SPT release source are the
fake ones, and every other host is behind a proxy that does not exist.
"""

import os
from pathlib import Path
from typing import Protocol

_DROPPED_PREFIXES = ("GIT_", "SPTMOD_", "XDG_", "PYTHON", "PYTEST", "WINE")
# Port 1 (tcpmux) is privileged and unused, so a connection is refused at once.
_DEAD_PROXY = "http://127.0.0.1:1"
_LOCAL_HOSTS = "127.0.0.1,localhost"
_PROXY_VARIABLES = ("http_proxy", "https_proxy", "ftp_proxy", "all_proxy")


class RemoteServices(Protocol):
    """Where the two remote services are reachable; :class:`~blackbox.forge.FakeForge` is one."""

    @property
    def api_url(self) -> str:
        """Base URL of the Forge API."""
        raise NotImplementedError

    @property
    def releases_url(self) -> str:
        """URL of the SPT release list."""
        raise NotImplementedError

    @property
    def mirror_url(self) -> str:
        """Base URL of the host with the manifest of SPT's mirrors."""
        raise NotImplementedError


class IsolatedEnvironment:
    """A private home with its variables, usable for any child process.

    Args:
        root: A folder of the scenario's own; the home is created below it.
        services: The fake Forge and release source the process may talk to.

    Attributes:
        home: The home directory, where ``~/.gitconfig`` and the like go.
        extra: Variables added on top of the isolation, or replacing parts of
            it, for example ``{"SPTMOD_PROCESS_SCAN": "on"}``.
        search_path: Folders searched before the inherited ``PATH``, first one
            first; put a folder with a substitute ``git`` here.
    """

    def __init__(self, root: Path, services: RemoteServices) -> None:
        """Create the private folders below ``root``."""
        self.home = root / "home"
        self.extra: dict[str, str] = {}
        self.search_path: list[Path] = []
        self._services = services
        self._folders = {
            "XDG_CONFIG_HOME": self.home / ".config",
            "XDG_CACHE_HOME": self.home / ".cache",
            "XDG_DATA_HOME": self.home / ".local" / "share",
            "XDG_STATE_HOME": self.home / ".local" / "state",
            "XDG_RUNTIME_DIR": self.home / ".runtime",
        }
        for folder in (self.home, *self._folders.values()):
            folder.mkdir(parents=True, exist_ok=True)
        self._folders["XDG_RUNTIME_DIR"].chmod(0o700)

    @property
    def cache_dir(self) -> Path:
        """The folder sptmod keeps downloads and its catalog in (``XDG_CACHE_HOME``)."""
        return self._folders["XDG_CACHE_HOME"]

    def variables(self) -> dict[str, str]:
        """Return the complete environment for a child process."""
        inherited = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(_DROPPED_PREFIXES) and name.lower() not in (*_PROXY_VARIABLES, "no_proxy")
        }
        proxies = dict.fromkeys(_PROXY_VARIABLES, _DEAD_PROXY) | {"no_proxy": _LOCAL_HOSTS}
        path = os.pathsep.join([*map(str, self.search_path), os.environ.get("PATH", os.defpath)])
        return {
            **inherited,
            **{name: str(folder) for name, folder in self._folders.items()},
            **proxies,
            **{name.upper(): value for name, value in proxies.items()},
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "APPDATA": str(self._folders["XDG_CONFIG_HOME"]),
            "LOCALAPPDATA": str(self._folders["XDG_CACHE_HOME"]),
            "PATH": path,
            "TZ": "UTC",
            "COLUMNS": "200",
            "GIT_CONFIG_NOSYSTEM": "1",
            "SPTMOD_FORGE_URL": self._services.api_url,
            "SPTMOD_SPT_RELEASE_URL": self._services.releases_url,
            "SPTMOD_SPT_MIRROR_URL": self._services.mirror_url,
            "SPTMOD_PROCESS_SCAN": "off",
            **self.extra,
        }

    def write_git_config(self, text: str) -> None:
        """Give the user of this home the global git settings ``text``."""
        (self.home / ".gitconfig").write_text(text, encoding="utf-8")

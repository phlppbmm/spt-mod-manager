"""The game folder layouts sptmod supports."""

from dataclasses import dataclass

ARCHIVE_SERVER_ROOT = "SPT/user/mods"
PLUGINS_ROOT = "BepInEx/plugins"
PATCHERS_ROOT = "BepInEx/patchers"
CONFIG_ROOT = "BepInEx/config"


@dataclass(frozen=True)
class Layout:
    """Where an SPT series keeps its server, and which release is installed.

    Attributes:
        runtime: The name of the server folder in the game root.
        spt_version: The SPT version the server executable reports.
        client_build: The Escape from Tarkov build the client reports.
        il2cpp: Whether the client is the one of SPT 5, built with IL2CPP.
    """

    runtime: str
    spt_version: str
    client_build: str
    il2cpp: bool = False

    @property
    def mods(self) -> str:
        """The folder of the server mods, relative to the game root."""
        return f"{self.runtime}/user/mods"

    @property
    def profiles(self) -> str:
        """The folder of the player profiles, relative to the game root."""
        return f"{self.runtime}/user/profiles"

    def installed_path(self, archive_path: str) -> str:
        """Return where a file an archive keeps at ``archive_path`` is installed."""
        prefix = f"{ARCHIVE_SERVER_ROOT}/"
        if archive_path.startswith(prefix):
            return f"{self.mods}/{archive_path.removeprefix(prefix)}"
        return archive_path


SPT_40 = Layout(runtime="SPT", spt_version="4.0.11", client_build="40087")
SPT_41 = Layout(runtime="SPT_Runtime", spt_version="4.1.2", client_build="40743")
SPT_50 = Layout(runtime="SPT_Runtime", spt_version="5.0.0", client_build="48982", il2cpp=True)

"""The game folder layouts sptmod supports."""

from dataclasses import dataclass

ARCHIVE_SERVER_ROOT = "SPT/user/mods"
ARCHIVE_PREPATCHER_ROOT = "SPT/user/patchers"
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
        game_version: The version of the game that build belongs to.
        is_il2cpp: Whether the client is built with IL2CPP, as it is since SPT 5.
    """

    runtime: str
    spt_version: str
    client_build: str
    game_version: str = "0.16.9"
    is_il2cpp: bool = False

    @property
    def mods(self) -> str:
        """The folder of the server mods, relative to the game root."""
        return f"{self.runtime}/user/mods"

    @property
    def profiles(self) -> str:
        """The folder of the player profiles, relative to the game root."""
        return f"{self.runtime}/user/profiles"

    @property
    def prepatchers(self) -> str:
        """The folder of the server prepatchers, relative to the game root."""
        return f"{self.runtime}/user/patchers"

    @property
    def own_plugins(self) -> str:
        """The folder of the client plugins that are SPT itself."""
        return f"{PLUGINS_ROOT}/{'sptushonka' if self.is_il2cpp else 'spt'}"

    @property
    def own_patcher(self) -> str:
        """The client patcher that is SPT itself."""
        return f"{PATCHERS_ROOT}/{'sptushonka' if self.is_il2cpp else 'spt'}-prepatch.dll"

    def installs(self, archive_path: str) -> bool:
        """Return whether a file an archive keeps at ``archive_path`` is installed at all.

        Server prepatchers are for SPT 5 only.
        """
        return self.is_il2cpp or not archive_path.startswith(f"{ARCHIVE_PREPATCHER_ROOT}/")

    def installed_path(self, archive_path: str) -> str:
        """Return where a file an archive keeps at ``archive_path`` is installed."""
        for prefix, folder in ((ARCHIVE_SERVER_ROOT, self.mods), (ARCHIVE_PREPATCHER_ROOT, self.prepatchers)):
            if archive_path.startswith(f"{prefix}/"):
                return f"{folder}{archive_path.removeprefix(prefix)}"
        return archive_path


SPT_40 = Layout(runtime="SPT", spt_version="4.0.11", client_build="40087")
SPT_41 = Layout(runtime="SPT_Runtime", spt_version="4.1.2", client_build="40743")
SPT_50 = Layout(
    runtime="SPT_Runtime", spt_version="5.0.0", client_build="48982", game_version="1.3.5.1", is_il2cpp=True
)

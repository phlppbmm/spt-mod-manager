"""Contract models of linking mods to the Forge."""

from pathlib import Path

from sptmod.core import services
from sptmod.core.forge.matching import MatchReason

from .base import CoreModel


class LinkCandidate(CoreModel):
    """A mod of the Forge an installed mod could be."""

    mod_id: int
    name: str
    author: str
    latest_version: str
    detail_url: str
    reason: MatchReason


class LinkSuggestion(CoreModel):
    """An installed mod without a link and what it could be on the Forge."""

    name: str
    author: str
    installed_version: str
    source: str
    candidates: list[LinkCandidate]
    clear: bool


class LinkSuggestions(CoreModel):
    """Outcome of ``suggest_links``."""

    suggestions: list[LinkSuggestion] = []
    notice: str = ""


class ModLink(CoreModel):
    """The player's word that an installed mod is this mod of the Forge."""

    name: str
    mod_id: int


class SuggestLinksRequest(CoreModel):
    """Parameters of ``suggest_links``."""

    path: Path
    db_path: Path | None = None


class LinkModsRequest(CoreModel):
    """Parameters of ``link_mods``."""

    path: Path
    links: list[ModLink]
    db_path: Path | None = None

    def service_kwargs(self) -> dict[str, object]:
        """Return the request with its links as the core type the service takes."""
        links = [services.ModLink(name=link.name, mod_id=link.mod_id) for link in self.links]
        return {**super().service_kwargs(), "links": links}


class UnlinkModRequest(CoreModel):
    """Parameters of ``unlink_mod``."""

    path: Path
    name: str

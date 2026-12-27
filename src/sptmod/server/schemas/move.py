"""Contract models of moving from an older SPT installation into a new one."""

from pathlib import Path

from sptmod.core.services import MoveModState, MoveProfileState

from .base import CoreModel
from .links import LinkCandidate


class MoveProfile(CoreModel):
    """A player profile of the old installation and what moving it would do."""

    file: str
    profile_id: str
    nickname: str
    level: int
    side: str
    state: MoveProfileState
    reason: str = ""
    unproven: bool = False
    changed_since_move: bool = False


class MoveMod(CoreModel):
    """A mod of the old installation and what moving it would do.

    ``names`` holds several names for the parts of one mod. ``candidates`` are
    filled for an unlinked mod; ``settings`` are the changed settings files,
    relative to the old installation.
    """

    names: list[str]
    forge_id: int | None
    version: str
    enabled: bool
    state: MoveModState
    new_version: str = ""
    reason: str = ""
    candidates: list[LinkCandidate] = []
    settings: list[Path] = []


class MovePlan(CoreModel):
    """What can be moved from an old installation into a new one.

    While ``checked`` is false, ``notice`` says what about the mods could not
    be found out.
    """

    source: Path
    source_version: str
    spt_version: str
    profiles: list[MoveProfile] = []
    mods: list[MoveMod] = []
    notes: list[str] = []
    checked: bool = True
    notice: str = ""


class MovedMod(CoreModel):
    """A mod that was asked for and is in the new installation."""

    name: str
    forge_id: int
    version: str


class MoveFailure(CoreModel):
    """A mod that was asked for and could not be installed."""

    name: str
    forge_id: int
    reason: str


class MoveResult(CoreModel):
    """What was asked for and is in the new installation now, and what is not."""

    profiles: list[str] = []
    profiles_kept: list[str] = []
    backups: list[Path] = []
    mods: list[MovedMod] = []
    failed: list[MoveFailure] = []
    messages: list[str] = []


class WaitingMods(CoreModel):
    """The mods active in the old installation at the last move that are not here yet."""

    source: Path | None = None
    source_version: str = ""
    mods: list[MoveMod] = []
    checked: bool = True
    notice: str = ""


class PlanMoveRequest(CoreModel):
    """Parameters of ``plan_move``; ``path`` is the new installation, ``source`` the old one.

    ``operation_id`` names the progress stream; a generated one is used and
    echoed back when the caller sends none.
    """

    path: Path
    source: Path
    db_path: Path | None = None
    store_path: Path | None = None
    operation_id: str | None = None


class PlanMoveResponse(MovePlan):
    """Outcome of ``plan_move`` plus its progress operation ID."""

    operation_id: str


class ApplyMoveRequest(CoreModel):
    """Parameters of ``apply_move``.

    ``profiles`` and ``replace_profiles`` are profile IDs, ``mods`` Forge IDs.
    """

    path: Path
    source: Path
    profiles: list[str] = []
    mods: list[int] = []
    replace_profiles: list[str] = []
    share_prefix: bool = False
    db_path: Path | None = None
    store_path: Path | None = None
    operation_id: str | None = None


class ApplyMoveResponse(MoveResult):
    """Outcome of ``apply_move`` plus its progress operation ID."""

    operation_id: str


class ListWaitingModsRequest(CoreModel):
    """Parameters of ``list_waiting_mods``."""

    path: Path
    db_path: Path | None = None
    store_path: Path | None = None

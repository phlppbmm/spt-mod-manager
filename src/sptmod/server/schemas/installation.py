"""Contract models of creating a new SPT installation from the player's own game."""

from pathlib import Path

from sptmod.core.services import InstallationVerdict

from .base import CoreModel


class LiveClient(CoreModel):
    """A game of the player a new installation can be made from."""

    path: Path
    version: str
    build: int
    size: int
    origin: str


class InstallableRelease(CoreModel):
    """A published SPT release a new installation can be made with."""

    spt_version: str
    client_build: int
    download_size: int | None = None


class PlannedStep(CoreModel):
    """One step of creating a new installation.

    ``name`` is the step the progress events carry; ``size`` is in bytes and
    zero when there is nothing to say about it.
    """

    name: str
    title: str
    size: int = 0


class NewInstallationPlan(CoreModel):
    """What creating a new installation would do, and whether it can start.

    ``problem`` says why while ``ready`` is false. ``needed_space`` is an
    estimate, and it is what is still missing when ``continues`` is set.
    ``warnings`` are sentences to show before the player starts.
    """

    source: LiveClient
    target: Path | None = None
    spt_version: str
    client_build: int
    verdict: InstallationVerdict
    message: str
    steps: list[PlannedStep] = []
    copy_size: int = 0
    shares_data: bool = False
    download_size: int = 0
    needed_space: int = 0
    free_space: int = 0
    continues: bool = False
    ready: bool = False
    problem: str = ""
    warnings: list[str] = []


class NewInstallationResult(CoreModel):
    """Outcome of creating a new installation."""

    game_dir: Path
    spt_version: str
    client_build: int
    warnings: list[str] = []


class CancelResult(CoreModel):
    """Outcome of ``cancel_new_installation``."""

    message: str


class FindLiveClientsRequest(CoreModel):
    """Parameters of ``find_live_clients``, which takes none."""


class ListInstallableReleasesRequest(CoreModel):
    """Parameters of ``list_installable_releases``, which takes none."""


class PlanNewInstallationRequest(CoreModel):
    """Parameters of ``plan_new_installation``.

    Without ``target`` only the game is judged; without ``spt_version`` the
    newest release is planned.
    """

    source: Path
    target: Path | None = None
    spt_version: str | None = None


class CreateNewInstallationRequest(CoreModel):
    """Parameters of ``create_new_installation``.

    ``operation_id`` names the progress stream; a generated one is used and
    echoed back when the caller sends none.
    """

    source: Path
    target: Path
    spt_version: str
    operation_id: str | None = None


class CreateNewInstallationResponse(NewInstallationResult):
    """Outcome of ``create_new_installation`` plus its progress operation ID."""

    operation_id: str


class CancelNewInstallationRequest(CoreModel):
    """Parameters of ``cancel_new_installation``."""

    target: Path

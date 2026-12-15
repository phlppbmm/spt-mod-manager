"""The mod operations, the same way through the command line and through RPC.

Scenarios about mods hold for both, so they take an :class:`Operations` and
run once per transport.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from blackbox.driver import CliResult, RpcResult, Sptmod
from blackbox.errors import HarnessError
from blackbox.json_values import Json


@dataclass(frozen=True)
class Outcome:
    """How an operation ended.

    Attributes:
        refusal: Empty on success; otherwise the exit code of the command or
            the error code of the RPC call.
        report: Everything that was said, for an assertion message.
    """

    refusal: str
    report: str

    def expect_success(self) -> None:
        """Assert that the operation succeeded."""
        assert not self.refusal, self.report

    def expect_refusal(self, refusal: "Refusal") -> None:
        """Assert that the operation was refused for exactly that reason."""
        assert self.refusal in (str(refusal.exit_code), refusal.rpc_code), self.report

    def arranged(self) -> None:
        """Require success of a step that only prepares the scenario.

        Raises:
            HarnessError: the operation failed.
        """
        if self.refusal:
            raise HarnessError(self.report)


@dataclass(frozen=True)
class Refusal:
    """One reason to refuse, as the exit code and as the RPC error code."""

    exit_code: int
    rpc_code: str


class Operations(Protocol):
    """The mod operations on the game folder of :attr:`sptmod`."""

    sptmod: Sptmod

    def install_from_forge(self, name: str) -> Outcome:
        """Install the mod the Forge lists as ``name``, with its dependencies."""
        raise NotImplementedError

    def install_archive(self, archive: Path, *, version: str | None = None) -> Outcome:
        """Install a local archive, with ``version`` where it carries none."""
        raise NotImplementedError

    def update(self, name: str) -> Outcome:
        """Update one installed mod."""
        raise NotImplementedError

    def disable(self, name: str) -> Outcome:
        """Disable one mod."""
        raise NotImplementedError

    def enable(self, name: str) -> Outcome:
        """Enable one mod."""
        raise NotImplementedError

    def remove(self, name: str) -> Outcome:
        """Remove one mod."""
        raise NotImplementedError


class CliOperations:
    """The operations as a player types them."""

    def __init__(self, sptmod: Sptmod) -> None:
        """Run the operations through the command line of ``sptmod``."""
        self.sptmod = sptmod

    def install_from_forge(self, name: str) -> Outcome:
        """Run ``install NAME --yes``."""
        return _cli(self.sptmod.cli("install", name, "--yes"))

    def install_archive(self, archive: Path, *, version: str | None = None) -> Outcome:
        """Run ``install --file ARCHIVE``."""
        named = () if version is None else ("--version", version)
        return _cli(self.sptmod.cli("install", "--file", str(archive), *named))

    def update(self, name: str) -> Outcome:
        """Run ``update NAME --yes``."""
        return _cli(self.sptmod.cli("update", name, "--yes"))

    def disable(self, name: str) -> Outcome:
        """Run ``disable NAME``."""
        return _cli(self.sptmod.cli("disable", name))

    def enable(self, name: str) -> Outcome:
        """Run ``enable NAME``."""
        return _cli(self.sptmod.cli("enable", name))

    def remove(self, name: str) -> Outcome:
        """Run ``remove NAME --yes``."""
        return _cli(self.sptmod.cli("remove", name, "--yes"))


class RpcOperations:
    """The operations as the desktop app calls them."""

    def __init__(self, sptmod: Sptmod) -> None:
        """Run the operations through the RPC calls of ``sptmod``."""
        self.sptmod = sptmod

    def install_from_forge(self, name: str) -> Outcome:
        """Call ``install_mod``."""
        return _rpc(self.sptmod.rpc("install_mod", mod_id_or_name=name))

    def install_archive(self, archive: Path, *, version: str | None = None) -> Outcome:
        """Call ``install_from_archive``."""
        return _rpc(self.sptmod.rpc("install_from_archive", archive=str(archive), version_override=version))

    def update(self, name: str) -> Outcome:
        """Call ``update_mod``."""
        return _rpc(self.sptmod.rpc("update_mod", name=name))

    def disable(self, name: str) -> Outcome:
        """Call ``disable_mod``."""
        return _rpc(self.sptmod.rpc("disable_mod", name=name))

    def enable(self, name: str) -> Outcome:
        """Call ``enable_mod``."""
        return _rpc(self.sptmod.rpc("enable_mod", name=name))

    def remove(self, name: str) -> Outcome:
        """Call ``remove_mod``."""
        return _rpc(self.sptmod.rpc("remove_mod", name=name))


def either(operations: Operations, command: Sequence[str], function: str, **request: Json) -> Outcome:
    """Run what has no method of its own: ``command``, or ``function`` through RPC."""
    if isinstance(operations, CliOperations):
        return _cli(operations.sptmod.cli(*command))
    return _rpc(operations.sptmod.rpc(function, **request))


def _cli(result: CliResult) -> Outcome:
    return Outcome("" if result.exit_code == 0 else str(result.exit_code), result.describe())


def _rpc(result: RpcResult) -> Outcome:
    return Outcome("" if result.succeeded else result.error.code, result.describe())

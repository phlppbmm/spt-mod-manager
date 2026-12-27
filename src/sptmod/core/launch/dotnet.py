"""Whether the .NET host will find the frameworks the SPT server needs.

The SPT 5.0 server uses the .NET installed on the machine. Without it the
server ends at once and says why only on a console nobody sees, so the search
of the native host is repeated here before the server is started. The rules are
those of dotnet/runtime, ``src/native/corehost``: ``fxr_resolver.cpp`` and
``hostmisc/pal.*.cpp`` for the folder, ``runtime_config.cpp`` for the settings,
``fxr/fx_resolver.cpp`` for the versions. Whatever cannot be read never leads
to a refusal, because that would block a server that may well start.
"""

import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Final

from sptmod.core.errors import LaunchError
from sptmod.core.models import Json

if sys.platform == "win32":
    import winreg

_HOST_LIBRARY: Final = "hostfxr.dll" if sys.platform == "win32" else "libhostfxr.so"
_ROOT_VARIABLES: Final[tuple[str, ...]] = ("DOTNET_ROOT_X64", "DOTNET_ROOT")
_DISABLED_VARIABLE: Final = "DOTNET_DISABLE_RUNTIME_VERSIONS"
_REGISTRATION_FILES: Final[tuple[str, ...]] = ("install_location_x64", "install_location")
_IDENTIFIERS: Final = r"(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
_VERSION: Final = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    rf"(?:-({_IDENTIFIERS}(?:\.{_IDENTIFIERS})*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
_DOWNLOAD_PAGE: Final = "https://dotnet.microsoft.com/download/dotnet"


@dataclass(frozen=True, order=True)
class _Version:
    """One framework version, ordered the way the host orders them; ``text`` is how it was written."""

    major: int
    minor: int
    patch: int
    released: bool
    pre_release: tuple[tuple[bool, int, str], ...]
    text: str = field(compare=False)


# The patch the SPT 5.0 release notes ask for; the server itself also runs on an older one.
_RECOMMENDED: Final = _Version(10, 0, 9, True, (), "10.0.9")


class _Reach(IntEnum):
    """The furthest part of a version that may differ from the required one."""

    EXACT = 0
    PATCH = 1
    MINOR = 2
    MAJOR = 3


@dataclass(frozen=True)
class _Reference:
    """What an application or a framework asks of one framework."""

    version: _Version
    reach: _Reach
    highest: bool
    prefers_release: bool

    def merged(self, other: "_Reference") -> "_Reference":
        """Return the reference that satisfies both: the higher version, the stricter settings."""
        return _Reference(
            version=max(self.version, other.version),
            reach=min(self.reach, other.reach),
            highest=self.highest or other.highest,
            prefers_release=self.prefers_release or other.prefers_release,
        )

    def accepts(self, version: _Version) -> bool:
        """Return whether ``version`` may stand in for the required one."""
        if self.reach is _Reach.EXACT:
            return version == self.version
        shared = _Reach.MAJOR - self.reach
        wanted = (self.version.major, self.version.minor)[:shared]
        return version >= self.version and (version.major, version.minor)[:shared] == wanted


# The roll-forward settings by name, as how far they reach and whether the
# highest version wins over the closest one.
_ROLL_FORWARD: Final[dict[str, tuple[_Reach, bool]]] = {
    "disable": (_Reach.EXACT, False),
    "latestpatch": (_Reach.PATCH, False),
    "minor": (_Reach.MINOR, False),
    "latestminor": (_Reach.MINOR, True),
    "major": (_Reach.MAJOR, False),
    "latestmajor": (_Reach.MAJOR, True),
}
# The same for DOTNET_ROLL_FORWARD_ON_NO_CANDIDATE_FX, the older variable.
_OLD_ROLL_FORWARD: Final[dict[str, str]] = {"0": "LatestPatch", "1": "Minor", "2": "Major"}
# Settings of .NET Core 2, which no SPT release uses; a file that carries one is not judged.
_OLD_SETTINGS: Final[frozenset[str]] = frozenset({"applyPatches", "rollForwardOnNoCandidateFx"})


def check_server_runtimes(
    binary: Path,
    environment: Mapping[str, str],
    *,
    registration_dir: Path = Path("/etc/dotnet"),
    default_root: Path = Path("/usr/share/dotnet"),
) -> None:
    """Refuse to start the server program ``binary`` when the .NET host would not find what it needs.

    Args:
        binary: The server program; its requirement is read from the
            ``.runtimeconfig.json`` file beside it, and it is started in its folder.
        environment: The environment the server will get.
        registration_dir: The folder of the files that register an install
            location on Linux.
        default_root: Where .NET is installed by default on Linux.

    Raises:
        LaunchError: A framework is missing or too old.
    """
    if (binary.parent / _HOST_LIBRARY).exists():
        return
    config = binary.with_name(f"{binary.name.removesuffix('.exe')}.runtimeconfig.json")
    references = _references(config, environment)
    if not references:
        return
    root, variable = _dotnet_root(binary.parent, environment, registration_dir, default_root)
    missing = _missing_frameworks(root, references, environment)
    problems = [
        f"{name} {reference.version.text} or a newer {reference.version.major}.x "
        f"(found: {_found(root, name, environment)})"
        for name, reference in missing.items()
    ]
    if not _has_host(root):
        problems.insert(0, "the .NET host (found: none)")
    if not problems:
        return
    needed = max([_RECOMMENDED, *(reference.version for reference in (missing or references).values())])
    reason = f", because {variable} names that folder" if variable else ""
    raise LaunchError(
        f"The SPT server cannot start, because .NET is missing or too old. It needs: {'; '.join(problems)}. "
        f"sptmod looked in {root}{reason}. Install .NET Runtime {needed.major} and ASP.NET Core Runtime "
        f"{needed.major}, version {needed.text} or newer, x64, then try again: "
        f"{_DOWNLOAD_PAGE}/{needed.major}.{needed.minor}"
    )


def _parsed(text: str) -> _Version | None:
    """Read a version, ``None`` for text the host does not take as one."""
    match = _VERSION.fullmatch(text)
    if match is None:
        return None
    major, minor, patch, pre_release = match.groups()
    identifiers = pre_release.split(".") if pre_release else []
    return _Version(
        major=int(major),
        minor=int(minor),
        patch=int(patch),
        released=not identifiers,
        # A number is lower than any text, and numbers compare by their value.
        pre_release=tuple((False, int(part), "") if part.isdecimal() else (True, 0, part) for part in identifiers),
        text=text,
    )


def _references(config: Path, environment: Mapping[str, str]) -> dict[str, _Reference]:
    """Return what the runtimeconfig file ``config`` asks for, empty when that cannot be told."""
    try:
        payload: Json = json.loads(config.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    options = payload.get("runtimeOptions") if isinstance(payload, dict) else None
    if not isinstance(options, dict):
        return {}
    listed = options.get("frameworks", [])
    if not isinstance(listed, list):
        return {}
    references: dict[str, _Reference] = {}
    for framework in ([options["framework"]] if "framework" in options else []) + listed:
        if not isinstance(framework, dict) or _OLD_SETTINGS & (options.keys() | framework.keys()):
            return {}
        name = framework.get("name")
        reference = _reference(framework, options, environment)
        if not isinstance(name, str) or reference is None:
            return {}
        references[name] = reference
    return references


def _reference(
    framework: dict[str, Json], options: dict[str, Json], environment: Mapping[str, str]
) -> _Reference | None:
    """Read one framework entry with the settings that apply to it, ``None`` when it is unreadable."""
    version = _parsed(str(framework.get("version")))
    setting = (
        environment.get("DOTNET_ROLL_FORWARD")
        or framework.get("rollForward")
        or options.get("rollForward")
        or _OLD_ROLL_FORWARD.get(environment.get("DOTNET_ROLL_FORWARD_ON_NO_CANDIDATE_FX", ""), "Minor")
    )
    rule = _ROLL_FORWARD.get(str(setting).lower())
    if version is None or rule is None:
        return None
    reach, highest = rule
    allows_pre_release = environment.get("DOTNET_ROLL_FORWARD_TO_PRERELEASE") == "1"
    return _Reference(version, reach, highest, version.released and not allows_pre_release)


def _dotnet_root(
    server_dir: Path, environment: Mapping[str, str], registration_dir: Path, default_root: Path
) -> tuple[Path, str]:
    """Return the one folder the host uses and the variable that names it, empty for none.

    The host never looks any further, even when that folder holds no .NET. A
    variable naming a folder that does not exist counts as not set.
    """
    for variable in _ROOT_VARIABLES:
        value = environment.get(variable)
        if value and os.path.exists(server_dir / value):
            return Path(os.path.realpath(server_dir / value)), variable
    if sys.platform == "win32":
        return _windows_root(environment), ""
    for name in _REGISTRATION_FILES:
        try:
            line = (registration_dir / name).read_bytes().partition(b"\n")[0]
        except FileNotFoundError:
            continue
        except OSError:
            break
        return (Path(os.fsdecode(line)) if line else default_root), ""
    return default_root, ""


if sys.platform == "win32":

    def _windows_root(environment: Mapping[str, str]) -> Path:
        """Return the install location from the registry, or the default folder.

        The host always reads the 32-bit view of the registry.
        """
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\dotnet\Setup\InstalledVersions\x64",
                access=winreg.KEY_READ | winreg.KEY_WOW64_32KEY,
            ) as key:
                location, kind = winreg.QueryValueEx(key, "InstallLocation")
        except OSError:
            location, kind = "", winreg.REG_NONE
        if kind == winreg.REG_SZ and location:
            return Path(location)
        return Path(environment.get("PROGRAMFILES", r"C:\Program Files")) / "dotnet"


def _folders(path: Path) -> list[str]:
    """Return the names of the folders in ``path``, none when it cannot be listed."""
    try:
        return [entry.name for entry in path.iterdir() if entry.is_dir()]
    except OSError:
        return []


def _has_host(root: Path) -> bool:
    """Return whether the newest host below ``root`` has its library; the host tries no other."""
    host = root / "host" / "fxr"
    versions = [version for version in map(_parsed, _folders(host)) if version is not None]
    return bool(versions) and (host / max(versions).text / _HOST_LIBRARY).exists()


def _installed(root: Path, name: str) -> list[_Version]:
    """Return the complete versions of the framework ``name`` below ``root``."""
    folder = root / "shared" / name
    versions = [version for version in map(_parsed, _folders(folder)) if version is not None]
    return [version for version in versions if (folder / version.text / f"{name}.deps.json").exists()]


def _disabled(environment: Mapping[str, str]) -> list[str]:
    """Return the versions the player told the host not to use."""
    return environment.get(_DISABLED_VARIABLE, "").split(";")


def _found(root: Path, name: str, environment: Mapping[str, str]) -> str:
    """Name the installed versions of a framework, and which of them the player switched off."""
    return ", ".join(
        f"{version.text}, switched off by {_DISABLED_VARIABLE}"
        if version.text in _disabled(environment)
        else version.text
        for version in sorted(_installed(root, name))
    ) or "none"


def _missing_frameworks(
    root: Path, references: dict[str, _Reference], environment: Mapping[str, str]
) -> dict[str, _Reference]:
    """Return the references no installed version below ``root`` satisfies.

    A framework may need others itself, in a higher version than the
    application asks for: ASP.NET Core wants the plain runtime of its own
    patch. Those references join the first ones until nothing changes anymore.
    """
    disabled = _disabled(environment)
    while True:
        combined = dict(references)
        missing: dict[str, _Reference] = {}
        for name, reference in references.items():
            versions = [version for version in _installed(root, name) if version.text not in disabled]
            picked = _picked(versions, reference)
            if picked is None:
                missing[name] = reference
                continue
            config = root / "shared" / name / picked.text / f"{name}.runtimeconfig.json"
            for needed, inner in _references(config, environment).items():
                combined[needed] = combined.get(needed, inner).merged(inner)
        if combined == references:
            return missing
        references = combined


def _picked(versions: list[_Version], reference: _Reference) -> _Version | None:
    """Return the version the host picks for ``reference``, ``None`` when none fits.

    A release is preferred. The closest version wins, or the highest one when
    the settings say so, and from a release the host goes on to the newest
    patch.
    """
    releases = [version for version in versions if version.released]
    for candidates in (releases, versions) if reference.prefers_release else (versions,):
        fitting = [version for version in candidates if reference.accepts(version)]
        if not fitting:
            continue
        best = max(fitting) if reference.highest else min(fitting)
        if not best.released or reference.reach is _Reach.EXACT:
            return best
        return max(version for version in candidates if (version.major, version.minor) == (best.major, best.minor))
    return None

"""Tests for ``check_server_runtimes``: whether the .NET host will find what the SPT server needs.

Every test builds a synthetic .NET folder below ``tmp_path`` and hands over the
environment the server would get, so nothing depends on the .NET of the machine
and no .NET program is ever started. The expected answers follow the native
host of .NET 10 (``fxr_resolver.cpp``, ``fx_resolver.cpp``, ``runtime_config.cpp``).
"""

import json
from pathlib import Path
from typing import Any

import pytest

from sptmod.core.errors import LaunchError
from sptmod.core.launch.dotnet import check_server_runtimes

_CORE = "Microsoft.NETCore.App"
_WEB = "Microsoft.AspNetCore.App"


def _config(path: Path, options: object) -> None:
    """Write a runtimeconfig file with ``options`` as its ``runtimeOptions``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"runtimeOptions": options}), encoding="utf-8")


def _framework(root: Path, name: str, version: str, needs: dict[str, Any] | None = None) -> Path:
    """Install one framework version below ``root``; ``needs`` are the options of its own config."""
    folder = root / "shared" / name / version
    folder.mkdir(parents=True)
    (folder / f"{name}.deps.json").write_text("{}", encoding="utf-8")
    if needs is not None:
        _config(folder / f"{name}.runtimeconfig.json", needs)
    return folder


def _dotnet(root: Path, *versions: str) -> Path:
    """Install the .NET host and both frameworks in every one of ``versions`` below ``root``."""
    host = root / "host" / "fxr" / "10.0.9"
    host.mkdir(parents=True)
    (host / "libhostfxr.so").touch()
    for version in versions:
        _framework(root, _CORE, version)
        _framework(root, _WEB, version)
    return root


def _options(version: str = "10.0.0", **extra: Any) -> dict[str, Any]:
    """Return the runtime options the SPT 5.0 server ships, for another version or with ``extra``."""
    frameworks = [{"name": name, "version": version} for name in (_CORE, _WEB)]
    return {"tfm": "net10.0", "frameworks": frameworks, **extra}


@pytest.fixture(name="server")
def server_fixture(tmp_path: Path) -> Path:
    """The path of a server program with the runtimeconfig file SPT 5.0 ships beside it."""
    binary = tmp_path / "game" / "SPT_Runtime" / "SPT.Server.Linux"
    _config(binary.with_name("SPT.Server.Linux.runtimeconfig.json"), _options())
    return binary


def _check(server: Path, tmp_path: Path, **environment: str) -> None:
    """Run the check with the machine-wide locations moved below ``tmp_path``."""
    check_server_runtimes(
        server, environment, registration_dir=tmp_path / "etc", default_root=tmp_path / "default"
    )


def _refusal(server: Path, tmp_path: Path, **environment: str) -> str:
    """Run the check, expect a refusal and return its text."""
    with pytest.raises(LaunchError) as caught:
        _check(server, tmp_path, **environment)
    return str(caught.value)


# --------------------------------------------------------------------------
# which versions satisfy the server
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "installed",
    [
        pytest.param(("10.0.0",), id="exactly-the-required-version"),
        pytest.param(("10.0.5",), id="newer-patch-below-what-the-release-notes-ask-for"),
        pytest.param(("10.3.1",), id="newer-minor"),
        pytest.param(("8.0.1", "10.0.9", "11.0.0"), id="among-other-majors"),
        pytest.param(("10.1.0-rc.1.25451.107",), id="only-a-pre-release-above"),
        pytest.param(("10.0.9", "10.0.10-preview.1"), id="release-beside-a-pre-release"),
    ],
)
def test_check_accepts_versions_the_host_rolls_forward_to(
    server: Path, tmp_path: Path, installed: tuple[str, ...]
) -> None:
    """A version of the same major at or above the required one lets the launch go on.

    A refusal here would block a server that starts.
    """
    _dotnet(tmp_path / "default", *installed)

    _check(server, tmp_path)


@pytest.mark.parametrize(
    ("installed", "found"),
    [
        pytest.param((), "none", id="nothing-installed"),
        pytest.param(("8.0.1", "9.0.2"), "8.0.1, 9.0.2", id="older-majors"),
        pytest.param(("11.0.0",), "11.0.0", id="newer-major"),
        pytest.param(("10.0.0-rc.2.25502.107",), "10.0.0-rc.2.25502.107", id="pre-release-of-the-required-version"),
        pytest.param(("010.0.9", "10.0", "latest"), "none", id="folders-that-are-no-versions"),
    ],
)
def test_check_refuses_versions_the_host_does_not_take(
    server: Path, tmp_path: Path, installed: tuple[str, ...], found: str
) -> None:
    """The refusal names each framework, what is there, where, and what to install from where."""
    root = _dotnet(tmp_path / "default", *installed)

    text = _refusal(server, tmp_path)

    assert f"{_CORE} 10.0.0 or a newer 10.x (found: {found})" in text
    assert f"{_WEB} 10.0.0 or a newer 10.x (found: {found})" in text
    assert str(root) in text
    assert ".NET Runtime 10 and ASP.NET Core Runtime 10, version 10.0.9 or newer, x64" in text
    assert "https://dotnet.microsoft.com/download/dotnet/10.0" in text


def test_check_names_only_the_framework_that_is_missing(server: Path, tmp_path: Path) -> None:
    """With only the ASP.NET Core part missing, the plain runtime is not blamed."""
    root = _dotnet(tmp_path / "default")
    _framework(root, _CORE, "10.0.9")

    text = _refusal(server, tmp_path)

    assert f"{_WEB} 10.0.0" in text
    assert _CORE not in text


def test_check_ignores_a_version_folder_without_its_deps_file(server: Path, tmp_path: Path) -> None:
    """A leftover version folder without the framework's deps file does not count, as for the host."""
    root = _dotnet(tmp_path / "default", "10.0.9")
    (root / "shared" / _WEB / "10.0.9" / f"{_WEB}.deps.json").unlink()

    assert f"{_WEB} 10.0.0 or a newer 10.x (found: none)" in _refusal(server, tmp_path)


def test_check_leaves_out_versions_the_player_disabled(server: Path, tmp_path: Path) -> None:
    """Versions named in ``DOTNET_DISABLE_RUNTIME_VERSIONS`` are not used by the host, so they do not count."""
    _dotnet(tmp_path / "default", "10.0.8", "10.0.9")

    _check(server, tmp_path, DOTNET_DISABLE_RUNTIME_VERSIONS="10.0.9")
    text = _refusal(server, tmp_path, DOTNET_DISABLE_RUNTIME_VERSIONS="10.0.8;10.0.9")
    assert "10.0.9, switched off by DOTNET_DISABLE_RUNTIME_VERSIONS" in text


# --------------------------------------------------------------------------
# the frameworks a framework itself needs
# --------------------------------------------------------------------------


def test_check_refuses_an_aspnet_runtime_newer_than_the_plain_runtime(server: Path, tmp_path: Path) -> None:
    """The host takes the newest ASP.NET Core patch, whose own config asks for the same plain runtime.

    10.0.5 alone would satisfy the server, but ASP.NET Core 10.0.14 does not
    start on it, so the refusal asks for 10.0.14.
    """
    root = _dotnet(tmp_path / "default", "10.0.5")
    needs = {"rollForward": "LatestPatch", "framework": {"name": _CORE, "version": "10.0.14"}}
    _framework(root, _WEB, "10.0.14", needs)

    text = _refusal(server, tmp_path)

    assert f"{_CORE} 10.0.14 or a newer 10.x (found: 10.0.5)" in text
    assert "version 10.0.14 or newer" in text


def test_check_accepts_matching_frameworks_that_need_each_other(server: Path, tmp_path: Path) -> None:
    """ASP.NET Core with its real config passes beside the plain runtime of the same version."""
    root = _dotnet(tmp_path / "default")
    _framework(root, _CORE, "10.0.14")
    needs = {"rollForward": "LatestPatch", "framework": {"name": _CORE, "version": "10.0.14"}}
    _framework(root, _WEB, "10.0.14", needs)

    _check(server, tmp_path)


# --------------------------------------------------------------------------
# roll-forward settings
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setting", "installed", "accepted"),
    [
        pytest.param("Major", "11.0.1", True, id="major-takes-the-next-major"),
        pytest.param("latestmajor", "11.0.1", True, id="names-ignore-case"),
        pytest.param("LatestMinor", "10.2.0", True, id="latest-minor-takes-a-newer-minor"),
        pytest.param("LatestPatch", "10.2.0", False, id="latest-patch-keeps-the-minor"),
        pytest.param("LatestPatch", "10.0.7", True, id="latest-patch-takes-a-newer-patch"),
        pytest.param("Disable", "10.0.7", False, id="disable-wants-the-exact-version"),
        pytest.param("Disable", "10.0.0", True, id="disable-takes-the-exact-version"),
    ],
)
@pytest.mark.parametrize("place", ["environment", "options", "framework"])
def test_check_follows_the_roll_forward_setting(
    server: Path, tmp_path: Path, place: str, setting: str, installed: str, accepted: bool
) -> None:
    """A roll-forward setting counts wherever the host reads it: environment, config file, or one framework."""
    _dotnet(tmp_path / "default", installed)
    environment: dict[str, str] = {}
    options = _options()
    if place == "environment":
        environment["DOTNET_ROLL_FORWARD"] = setting
    elif place == "options":
        options["rollForward"] = setting
    else:
        for framework in options["frameworks"]:
            framework["rollForward"] = setting
    _config(server.with_name("SPT.Server.Linux.runtimeconfig.json"), options)

    if accepted:
        _check(server, tmp_path, **environment)
    else:
        assert f"found: {installed}" in _refusal(server, tmp_path, **environment)


def test_check_follows_the_older_roll_forward_variable(server: Path, tmp_path: Path) -> None:
    """``DOTNET_ROLL_FORWARD_ON_NO_CANDIDATE_FX=2`` still allows the next major, as in the host."""
    _dotnet(tmp_path / "default", "11.0.1")

    _check(server, tmp_path, DOTNET_ROLL_FORWARD_ON_NO_CANDIDATE_FX="2")


@pytest.mark.parametrize(
    ("environment", "refused"),
    [
        pytest.param({}, False, id="release-preferred"),
        pytest.param({"DOTNET_ROLL_FORWARD_TO_PRERELEASE": "1"}, True, id="pre-release-allowed"),
    ],
)
def test_check_picks_a_pre_release_only_when_told_to(
    server: Path, tmp_path: Path, environment: dict[str, str], refused: bool
) -> None:
    """The host takes the newest release unless the player allows pre-releases.

    The pre-release of ASP.NET Core needs a plain runtime that is not there,
    so the answer shows which of the two versions was picked.
    """
    root = _dotnet(tmp_path / "default", "10.0.9")
    needs = {"framework": {"name": _CORE, "version": "10.0.11-rc.10"}}
    _framework(root, _WEB, "10.0.11-rc.10", needs)
    _framework(root, _CORE, "10.0.11-rc.9.2")

    if refused:
        assert f"{_CORE} 10.0.11-rc.10" in _refusal(server, tmp_path, **environment)
    else:
        _check(server, tmp_path, **environment)


# --------------------------------------------------------------------------
# where the host looks
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["DOTNET_ROOT_X64", "DOTNET_ROOT"])
def test_check_uses_only_the_folder_the_environment_names(server: Path, tmp_path: Path, name: str) -> None:
    """A folder named by the environment wins, and the host looks nowhere else when it holds nothing.

    The refusal says which variable is behind it, because installing .NET in
    the usual place would not help.
    """
    _dotnet(tmp_path / "default", "10.0.9")
    empty = _dotnet(tmp_path / "own")

    text = _refusal(server, tmp_path, **{name: str(empty)})

    assert str(empty) in text
    assert f"because {name} names that folder" in text


def test_check_prefers_the_variable_for_x64(server: Path, tmp_path: Path) -> None:
    """``DOTNET_ROOT_X64`` wins over ``DOTNET_ROOT``."""
    good = _dotnet(tmp_path / "good", "10.0.9")
    empty = _dotnet(tmp_path / "empty")

    _check(server, tmp_path, DOTNET_ROOT_X64=str(good), DOTNET_ROOT=str(empty))


@pytest.mark.parametrize("value", ["", "/no/such/folder"])
def test_check_passes_over_a_variable_that_names_nothing(server: Path, tmp_path: Path, value: str) -> None:
    """An empty variable or one naming a missing folder is ignored, and the default folder is used."""
    _dotnet(tmp_path / "default", "10.0.9")

    _check(server, tmp_path, DOTNET_ROOT=value)


def test_check_reads_a_relative_folder_from_the_server_folder(server: Path, tmp_path: Path) -> None:
    """A relative ``DOTNET_ROOT`` counts from the folder the server runs in."""
    _dotnet(server.parent / "net", "10.0.9")

    _check(server, tmp_path, DOTNET_ROOT="net")


@pytest.mark.parametrize("name", ["install_location_x64", "install_location"])
def test_check_uses_the_registered_folder(server: Path, tmp_path: Path, name: str) -> None:
    """The first line of either registration file names the folder, which wins over the default one."""
    registered = _dotnet(tmp_path / "registered", "10.0.9")
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / name).write_text(f"{registered}\nsecond line\n", encoding="utf-8")

    _check(server, tmp_path)


def test_check_does_not_fall_back_from_a_registered_folder(server: Path, tmp_path: Path) -> None:
    """A registered folder without .NET ends the search although the default folder has it."""
    _dotnet(tmp_path / "default", "10.0.9")
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / "install_location").write_text(str(tmp_path / "gone"), encoding="utf-8")

    assert str(tmp_path / "gone") in _refusal(server, tmp_path)


@pytest.mark.parametrize("damage", ["empty", "unreadable"])
def test_check_goes_to_the_default_folder_after_a_damaged_registration(
    server: Path, tmp_path: Path, damage: str
) -> None:
    """An empty or unreadable x64 registration ends the look at the registration files, as in the host.

    A folder in the place of the file cannot be read by anybody, root included.
    """
    _dotnet(tmp_path / "default", "10.0.9")
    (tmp_path / "etc").mkdir()
    registration = tmp_path / "etc" / "install_location_x64"
    if damage == "empty":
        registration.touch()
    else:
        registration.mkdir()
    (tmp_path / "etc" / "install_location").write_text(str(tmp_path / "gone"), encoding="utf-8")

    _check(server, tmp_path)


@pytest.mark.parametrize("damage", ["no-host-folder", "no-host-library"])
def test_check_refuses_a_folder_without_the_dotnet_host(server: Path, tmp_path: Path, damage: str) -> None:
    """The frameworks alone do not help: without its host library .NET cannot start the server."""
    root = _dotnet(tmp_path / "default", "10.0.9")
    library = root / "host" / "fxr" / "10.0.9" / "libhostfxr.so"
    library.unlink()
    if damage == "no-host-folder":
        library.parent.rmdir()

    text = _refusal(server, tmp_path)

    assert "the .NET host (found: none)" in text
    assert _CORE not in text


# --------------------------------------------------------------------------
# when the requirement is unknown
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(None, id="missing"),
        pytest.param("not json", id="no-json"),
        pytest.param("[]", id="no-object"),
        pytest.param("{}", id="no-options"),
        pytest.param('{"runtimeOptions": {"frameworks": {}}}', id="frameworks-no-list"),
        pytest.param('{"runtimeOptions": {"frameworks": ["x"]}}', id="framework-no-object"),
        pytest.param('{"runtimeOptions": {"framework": {"name": "x"}}}', id="no-version"),
        pytest.param('{"runtimeOptions": {"framework": {"name": "x", "version": "ten"}}}', id="version-unreadable"),
        pytest.param('{"runtimeOptions": {"framework": {"name": 1, "version": "10.0.0"}}}', id="name-no-text"),
        pytest.param(
            '{"runtimeOptions": {"rollForward": "Up", "framework": {"name": "x", "version": "10.0.0"}}}',
            id="unknown-roll-forward",
        ),
        pytest.param(
            '{"runtimeOptions": {"applyPatches": false, "framework": {"name": "x", "version": "10.0.0"}}}',
            id="outdated-setting",
        ),
        pytest.param('{"runtimeOptions": {"includedFrameworks": []}}', id="brings-its-own-dotnet"),
    ],
)
def test_check_never_refuses_when_the_requirement_is_unknown(
    server: Path, tmp_path: Path, content: str | None
) -> None:
    """Without a readable requirement the server is started, although no .NET is there at all."""
    config = server.with_name("SPT.Server.Linux.runtimeconfig.json")
    if content is None:
        config.unlink()
    else:
        config.write_text(content, encoding="utf-8")

    _check(server, tmp_path)


def test_check_accepts_a_server_that_brings_its_own_host(server: Path, tmp_path: Path) -> None:
    """A host library beside the server is used before any installed .NET, so none is needed."""
    (server.parent / "libhostfxr.so").touch()

    _check(server, tmp_path)


def test_check_reads_the_requirement_of_a_windows_program_name(tmp_path: Path) -> None:
    """The config of ``SPT.Server.exe`` is ``SPT.Server.runtimeconfig.json``, without the extension."""
    server = tmp_path / "SPT.Server.exe"
    _config(tmp_path / "SPT.Server.runtimeconfig.json", _options("12.0.1"))

    text = _refusal(server, tmp_path)

    assert f"{_CORE} 12.0.1" in text
    assert ".NET Runtime 12 and ASP.NET Core Runtime 12, version 12.0.1 or newer, x64" in text
    assert "https://dotnet.microsoft.com/download/dotnet/12.0" in text

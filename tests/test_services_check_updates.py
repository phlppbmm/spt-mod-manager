"""Tests for ``check_updates`` of ``sptmod.core.services``.

Covers the mapping of the four ``/mods/updates`` lists into ``UpdatesReport``,
skipping active mods neither a ``Mod-Forge-Id`` nor the catalog identifies,
and which mod a given name means.
"""

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import respx

from conftest import forge_trailers
from fixture_types import InstallCommit, JsonDict
from forge_json import current_version_json, success_envelope
from sptmod.core import services
from sptmod.core.errors import AmbiguousModError, ModNotFoundError
from sptmod.core.forge.client import ForgeClient
from sptmod.core.repo import Repo

SPT_VERSION = "4.1.0"


def _mock_updates(respx_router: respx.MockRouter, data: JsonDict) -> respx.Route:
    """Mock the Forge /mods/updates endpoint to return a given payload."""
    return respx_router.get("/mods/updates").mock(return_value=httpx.Response(200, json=success_envelope(data)))


def test_check_updates_reports_all_four_lists_and_skips_unmatched_active_mods(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    respx_router: respx.MockRouter,
    db_path: Path,
    install_commit: InstallCommit,
) -> None:
    """If check_updates's body is `pass`, this fails: returns None instead of
    an UpdatesReport with the mods sorted into their four buckets."""
    install_commit(
        clean_repo,
        "Available Mod",
        "1.0.0",
        mod_type="server",
        **forge_trailers("10"),
    )
    install_commit(
        clean_repo,
        "Blocked Mod",
        "1.5.0",
        mod_type="server",
        minute=2,
        **forge_trailers("20"),
    )
    install_commit(
        clean_repo,
        "Uptodate Mod",
        "2.0.0",
        mod_type="server",
        minute=3,
        **forge_trailers("40"),
    )
    install_commit(
        clean_repo,
        "Incompat Mod",
        "0.9.0",
        mod_type="server",
        minute=4,
        **forge_trailers("30"),
    )
    install_commit(
        clean_repo,
        "Ghost Mod",
        "1.0.0",
        mod_type="server",
        minute=5,
        **forge_trailers(""),
    )
    _mock_updates(
        respx_router,
        {
            "spt_version": SPT_VERSION,
            "updates": [
                {
                    "current_version": current_version_json(
                        version_id=100,
                        mod_id=10,
                        name="Available Mod",
                        version="1.0.0",
                        slug="available-mod",
                    ),
                    "recommended_version": {
                        "id": 200,
                        "version": "2.0.0",
                        "link": "https://dl.example/available-2.0.0.zip",
                        "content_length": 12345,
                        "fika_compatibility": "unknown",
                        "spt_versions": [SPT_VERSION],
                    },
                    "update_reason": "newer version available",
                }
            ],
            "blocked_updates": [
                {
                    "current_version": current_version_json(
                        version_id=101,
                        mod_id=20,
                        name="Blocked Mod",
                        version="1.5.0",
                    ),
                    "latest_version": {
                        "id": 201,
                        "version": "2.0.0",
                        "spt_versions": [SPT_VERSION],
                    },
                    "block_reason": "Conflicting mod dependency.",
                    "blocking_mods": [
                        {
                            "mod_id": 99,
                            "mod_guid": None,
                            "mod_name": "Other Mod",
                            "current_version": "1.0.0",
                            "constraint": "<2.0.0",
                            "incompatible_with": "2.0.0",
                        }
                    ],
                }
            ],
            "up_to_date": [
                {
                    "id": 102,
                    "mod_id": 40,
                    "guid": None,
                    "name": "Uptodate Mod",
                    "version": "2.0.0",
                    "spt_versions": [SPT_VERSION],
                }
            ],
            "incompatible_with_spt": [
                {
                    "id": 103,
                    "mod_id": 30,
                    "guid": None,
                    "name": "Incompat Mod",
                    "version": "0.9.0",
                    "reason": "No version for this SPT release.",
                    "latest_compatible_version": "1.0.0",
                }
            ],
        },
    )
    client = client_factory()
    commits_before = len(clean_repo.log())

    report = services.check_updates(clean_repo.path, db_path=db_path, client=client)

    assert report.spt_version == SPT_VERSION
    assert report.available == [
        services.UpdateCandidate(
            name="Available Mod",
            installed_version="1.0.0",
            new_version="2.0.0",
            version_id=200,
            link="https://dl.example/available-2.0.0.zip",
            content_length=12345,
            reason="newer version available",
        )
    ]
    assert report.blocked == [
        services.BlockedUpdate(
            name="Blocked Mod",
            installed_version="1.5.0",
            new_version="2.0.0",
            reason="Conflicting mod dependency.",
            blocking_mods=["Other Mod"],
        )
    ]
    assert report.up_to_date == ["Uptodate Mod"]
    assert report.incompatible == [
        services.IncompatibleMod(
            name="Incompat Mod",
            installed_version="0.9.0",
            reason="No version for this SPT release.",
            latest_compatible_version="1.0.0",
        )
    ]
    assert report.skipped == ["Ghost Mod"]
    # Read-only: nothing is downloaded or written.
    assert len(clean_repo.log()) == commits_before


def test_check_updates_unknown_name_raises_mod_not_found(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    db_path: Path,
    install_commit: InstallCommit,
) -> None:
    """check_updates raises ModNotFoundError when queried by a name not installed.

    Calling check_updates with names=['Missing Mod'] (when only CoolMod is installed)
    raises ModNotFoundError instead of returning an empty report.
    """
    install_commit(clean_repo, "CoolMod", "1.0.0", mod_type="server")
    client = client_factory()

    with pytest.raises(ModNotFoundError):
        services.check_updates(clean_repo.path, names=["Missing Mod"], db_path=db_path, client=client)


@pytest.mark.parametrize("name", ["CoolMod", "coolmod", "COOLMOD"])
def test_check_updates_takes_the_exact_spelling_and_nothing_less(
    clean_repo: Repo,
    client_factory: Callable[..., ForgeClient],
    db_path: Path,
    install_commit: InstallCommit,
    respx_router: respx.MockRouter,
    name: str,
) -> None:
    """Of "CoolMod" and "coolmod" the one spelled like the request is asked about.

    The Forge calls both up to date, but only the one that was meant is
    reported. "COOLMOD" fits neither exactly and both otherwise, and is
    refused as ambiguous before the Forge is asked at all.
    """
    asked = _mock_updates(
        respx_router,
        {
            "spt_version": "4.1.0",
            "updates": [],
            "blocked_updates": [],
            "up_to_date": [
                current_version_json(version_id=10, mod_id=1, name="CoolMod", version="1.0.0"),
                current_version_json(version_id=20, mod_id=2, name="coolmod", version="2.0.0"),
            ],
            "incompatible_with_spt": [],
        },
    )
    install_commit(clean_repo, "CoolMod", "1.0.0", mod_type="server", **forge_trailers("1"))
    install_commit(
        clean_repo,
        "coolmod",
        "2.0.0",
        mod_type="server",
        minute=2,
        **forge_trailers("2"),
    )
    client = client_factory()

    if name == "COOLMOD":
        with pytest.raises(AmbiguousModError):
            services.check_updates(clean_repo.path, names=[name], db_path=db_path, client=client)
        assert not asked.called
    else:
        report = services.check_updates(clean_repo.path, names=[name], db_path=db_path, client=client)
        assert report.up_to_date == [name]

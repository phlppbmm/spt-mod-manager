"""Fixtures of the tests about moving to a new installation.

Registered through ``pytest_plugins`` in :mod:`conftest`.
"""

from pathlib import Path

import pytest
import respx

from fixture_types import ClientFactory
from link_forge import LinkForge
from moving import OLD, Moving, set_up_new, set_up_old


@pytest.fixture
def moving(
    tmp_path: Path, respx_router: respx.MockRouter, client_factory: ClientFactory, isolated_default_db_path: Path
) -> Moving:
    """An SPT 4.1.7 installation with one profile, an empty one of SPT 5 and a Forge without any mod."""
    isolated_default_db_path.parent.mkdir(parents=True)
    forge = LinkForge(respx_router, client_factory(), isolated_default_db_path, tmp_path / "published")
    return Moving(
        old=set_up_old(tmp_path / "SPT 4", OLD),
        new=set_up_new(tmp_path / "SPT 5"),
        forge=forge,
        series=OLD,
        store=isolated_default_db_path.with_name("moves.json"),
    )

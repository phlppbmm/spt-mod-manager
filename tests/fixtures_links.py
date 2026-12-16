"""Fixtures of the tests about linking mods to the Forge.

Registered through ``pytest_plugins`` in :mod:`conftest`.
"""

from pathlib import Path

import pytest
import respx

from conftest import clean_repo_at
from fixture_types import ClientFactory
from link_forge import LinkForge


@pytest.fixture
def link_forge(
    respx_router: respx.MockRouter, client_factory: ClientFactory, isolated_default_db_path: Path, tmp_path: Path
) -> LinkForge:
    """A Forge without any mod, whose mod list is cached where the command line looks for it."""
    isolated_default_db_path.parent.mkdir(parents=True)
    return LinkForge(respx_router, client_factory(), isolated_default_db_path, tmp_path / "published")


@pytest.fixture
def link_game(fake_game_dir: Path) -> Path:
    """A game folder that is set up and has no mod."""
    clean_repo_at(fake_game_dir)
    return fake_game_dir

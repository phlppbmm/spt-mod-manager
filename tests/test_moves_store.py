"""The record of what was moved into a game folder.

Exercised through the public functions of ``sptmod.core.moves`` on a file of
the test.
"""

import json
from pathlib import Path

import pytest

from sptmod.core.models import Json
from sptmod.core.modmeta import InvalidMetadataError
from sptmod.core.moves import RecordedMod, RecordedMove, load_move, save_move

MOVE = RecordedMove(
    Path("/old"),
    "4.1.7",
    [RecordedMod(["Cool", "Cool (client)"], 7, "1.0.0"), RecordedMod(["Homemade"], None, "")],
    {"a1": "9f"},
)


def test_a_move_is_remembered_per_game_folder(tmp_path: Path) -> None:
    """Every folder has its own move, whichever path leads to it, and a later one replaces it."""
    store, here, there = tmp_path / "config/moves.json", tmp_path / "here", tmp_path / "there"
    other = RecordedMove(Path("/other"), "", [])
    here.mkdir()
    (tmp_path / "link").symlink_to(here)

    assert load_move(store, here) is None
    save_move(store, here, RecordedMove(Path("/old"), "4.1.6"))
    save_move(store, there, other)
    save_move(store, here, MOVE)

    assert load_move(store, tmp_path / "link") == MOVE
    assert load_move(store, there) == other
    assert [file.name for file in store.parent.iterdir()] == ["moves.json"]


@pytest.mark.parametrize(
    "document",
    [
        "half",
        [],
        {"games": []},
        {"games": {"HERE": "x"}},
        {"games": {"HERE": {"source": 1, "source_version": "", "mods": []}}},
        {"games": {"HERE": {"source": "/old", "source_version": "", "mods": [], "profiles": []}}},
        {"games": {"HERE": {"source": "/old", "source_version": None, "mods": []}}},
        {"games": {"HERE": {"source": "/old", "source_version": "", "mods": None}}},
        {"games": {"HERE": {"source": "/old", "source_version": "", "mods": ["x"]}}},
        {"games": {"HERE": {"source": "/old", "source_version": "", "mods": [{"names": "x", "version": ""}]}}},
        {"games": {"HERE": {"source": "/old", "source_version": "", "mods": [{"names": [1], "version": ""}]}}},
        {"games": {"HERE": {"source": "/old", "source_version": "", "mods": [{"names": ["x"], "version": 1}]}}},
        {
            "games": {
                "HERE": {
                    "source": "/old",
                    "source_version": "",
                    "mods": [{"names": ["x"], "version": "", "forge_id": "7"}],
                }
            }
        },
    ],
)
def test_a_damaged_record_is_reported_and_stays(tmp_path: Path, document: Json) -> None:
    """Taken for an empty one it would be overwritten, and the player would lose what is still missing."""
    store = tmp_path / "moves.json"
    text = document if isinstance(document, str) else json.dumps(document).replace("HERE", str(tmp_path))
    store.write_text(text, encoding="utf-8")

    with pytest.raises(InvalidMetadataError, match="cannot be read"):
        load_move(store, tmp_path)

    assert store.read_text(encoding="utf-8") == text


def test_a_record_that_cannot_be_opened_is_reported(tmp_path: Path) -> None:
    """A folder in its place stands for everything the system refuses to read."""
    with pytest.raises(InvalidMetadataError):
        load_move(tmp_path, tmp_path)

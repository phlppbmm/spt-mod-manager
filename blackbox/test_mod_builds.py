"""One version of a mod with a file for each SPT series, as authors publish it when a new series is out."""

from pathlib import Path

import pytest

from blackbox.archives import server_mod
from blackbox.conftest import Connect
from blackbox.forge import FakeForge
from blackbox.game import build_game
from blackbox.json_values import as_list, as_object
from blackbox.layouts import SPT_41
from blackbox.operations import CliOperations, Operations, RpcOperations


@pytest.mark.parametrize("transport", [CliOperations, RpcOperations], ids=["cli", "rpc"])
def test_a_player_on_spt_41_gets_the_files_for_spt_41(
    tmp_path: Path, connect: Connect, forge: FakeForge, transport: type[CliOperations | RpcOperations]
) -> None:
    """Install and update a mod and its library, whose versions all have a file for SPT 5.0 as well.

    Both are listed as compatible, and after each step the folder holds exactly
    the files for SPT 4.1.
    """
    operations: Operations = transport(connect(build_game(tmp_path / "game", SPT_41)))
    sptmod = operations.sptmod
    sptmod.arrange_rpc("init_game_dir")
    bare = sptmod.game.tree()
    library = server_mod("Core Library", files={"series.txt": b"4.1"})
    first = server_mod("Checker", files={"series.txt": b"4.1"})
    second = first.evolve("2.0.0", write={first.server("series.txt"): b"4.1 again"})
    listing = forge.publish_mod("Checker")
    forge.publish_version(
        forge.publish_mod("Core Library"),
        "1.0.0",
        server_mod("Core Library", files={"series.txt": b"for 5.0"}).archive(),
        spt="~5.0.0",
        older_builds={"~4.1.0": library.archive()},
    )
    for_50 = server_mod("Checker", files={"series.txt": b"for 5.0"})
    forge.publish_version(
        listing,
        "1.0.0",
        for_50.archive(),
        spt="~5.0.0",
        needs={"Core Library": "^1.0.0"},
        older_builds={"~4.1.0": first.archive()},
    )
    sptmod.arrange_rpc("sync_catalog")
    compatible = as_list(sptmod.arrange_rpc("browse_catalog", compatible_only=True))
    assert [as_object(as_object(entry)["mod"])["name"] for entry in compatible] == ["Checker", "Core Library"]

    operations.install_from_forge("Checker").expect_success()
    with_library = bare.with_files(library.installed(SPT_41))
    sptmod.check(
        with_library.with_files(first.installed(SPT_41)),
        [("Core Library", "1.0.0", "installed"), ("Checker", "1.0.0", "installed")],
    )

    forge.publish_version(
        listing,
        "2.0.0",
        for_50.evolve("2.0.0").archive(),
        spt="~5.0.0",
        needs={"Core Library": "^1.0.0"},
        older_builds={"~4.1.0": second.archive()},
    )
    operations.update("Checker").expect_success()
    sptmod.check(
        with_library.with_files(second.installed(SPT_41)),
        [("Core Library", "1.0.0", "installed"), ("Checker", "2.0.0", "updated")],
    )

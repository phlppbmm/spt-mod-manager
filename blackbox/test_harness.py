"""The harness notices what it promises to notice.

Every other scenario trusts the snapshot comparison and the fake Forge, so a
blind spot there would let all of them pass.
"""

import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from blackbox.errors import HarnessError
from blackbox.forge import FakeForge
from blackbox.game import GameFolder
from blackbox.launch_stubs import LaunchStubs
from blackbox.snapshot import assert_same_tree


def test_a_snapshot_names_every_kind_of_difference(game: GameFolder) -> None:
    """Change one file, add one, delete one and make one executable, then compare.

    Each has to be named, because scenarios rely on one full-tree comparison
    instead of looking at single files; sptmod's bookkeeping and unchanged
    files must not be.
    """
    before = game.tree()
    game.write({"BepInEx/LogOutput.log": b"other\n", "BepInEx/new.txt": b"new"})
    game.write({".sptmod-lock": b"", ".gitignore": b"*"})
    game.path("winhttp.dll").chmod(0o755)
    game.path("UnityPlayer.dll").unlink()

    with pytest.raises(AssertionError) as failure:
        assert_same_tree(before, game.tree())

    details = [line for line in str(failure.value).splitlines() if line.startswith("   ")]
    assert details == ["      '- [Message: BepInEx] Chainloader startup complete\\r\\n'", "      '+ other\\n'"]
    assert [difference.splitlines()[0] for difference in before.differences(game.tree())] == [
        "content differs: BepInEx/LogOutput.log",
        "unexpected file: BepInEx/new.txt",
        "missing file: UnityPlayer.dll",
        "executable bit differs: winhttp.dll should be not executable",
    ]


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/api/v0/auth/login", id="undocumented-endpoint"),
        pytest.param("/api/v0/mods?filter[name]=x", id="parameter-the-fake-does-not-implement"),
        pytest.param("/mod/download/999/nothing/1.0.0", id="download-never-published"),
    ],
)
def test_an_unknown_request_fails_the_verification(path: str) -> None:
    """Ask the fake Forge for something it does not know and verify its traffic.

    A silent 404 could look like "no such mod" to the binary and hide that it
    uses an interface the real Forge does not have.
    """
    with FakeForge() as forge:
        with pytest.raises(urllib.error.HTTPError), urllib.request.urlopen(f"{forge.origin}{path}"):
            pass
        with pytest.raises(HarnessError, match="do not know"):
            forge.verify()


def test_no_stub_outlives_its_test_run(game: GameFolder, stubs: LaunchStubs) -> None:
    """Kill the test run of a server that takes its time to close.

    A run that is stopped halfway cleans nothing up, and such a server ignores
    the signal that would end others, so it has to notice by itself.
    """
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"]) as runner:
        stubs.behave(server="closes-slowly", runner=runner.pid)
        stubs.prepare(game)
        server = stubs.start_server(game)
        assert stubs.running("server") == [server]
        runner.kill()

    stubs.wait_until(lambda: not stubs.running("server"), "the server has ended with its test run")


def test_harness_and_scenarios_import_nothing_of_sptmod() -> None:
    """Read the import lines of this package.

    A port in another language has no Python package to import, so a single
    such import would make the whole suite useless for it.
    """
    sources = Path(__file__).parent.glob("*.py")
    roots = {
        line.split()[1].split(".")[0]
        for source in sources
        for line in source.read_text(encoding="utf-8").splitlines()
        if line.startswith(("import ", "from "))
    }
    assert not roots & {"sptmod", "tests", "conftest", "httpx", "respx", "pydantic"}

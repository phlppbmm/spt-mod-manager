"""Installing, disabling, enabling and removing a mod next to others.

Every scenario runs through the command line and through RPC, and compares the
whole game folder after every step: a mod operation may touch the files of
that mod and nothing else.
"""

from pathlib import Path

from blackbox.archives import bulk, client_mod, combined_mod, server_mod
from blackbox.driver import Sptmod
from blackbox.forge import FakeForge
from blackbox.http_server import Fault
from blackbox.json_values import as_object
from blackbox.operations import Operations

_MEBIBYTE = 1024 * 1024


def test_a_forge_mod_and_its_dependency_through_their_whole_life(managed: Operations, forge: FakeForge) -> None:
    """Install a combined mod needing a library, then toggle, remove and reinstall it.

    The library comes along on its own, and only the mod's own files come and
    go afterwards. Repeating an operation changes nothing. The native helper
    of the mod stays runnable, because the server starts such files.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    library_mod = server_mod("Core Library", "1.2.0")
    extra = {"tools/helper": b"\x7fELF\x02helper", "lies mich ä.txt": b"hi"}
    mod = combined_mod("BigMap", "1.4.0", server_files=extra)
    forge.publish_version(forge.publish_mod("Core Library"), "1.2.0", library_mod.archive())
    forge.publish_version(
        forge.publish_mod("Bigger Maps"), "1.4.0", mod.archive(), needs={"Core Library": "^1.0.0"}
    )
    sptmod.arrange_rpc("sync_catalog")
    bare = sptmod.game.tree()
    with_library = bare.with_files(library_mod.installed(layout))
    complete = with_library.with_files(mod.installed(layout), executable=mod.programs(layout))
    library_line = ("Core Library", "1.2.0", "installed")

    managed.install_from_forge("Bigger Maps").expect_success()
    sptmod.check(complete, [library_line, ("BigMap", "1.4.0", "installed")])

    for _ in range(2):
        managed.disable("BigMap").expect_success()
        sptmod.check(with_library, [library_line, ("BigMap", "1.4.0", "disabled")])
    for _ in range(2):
        managed.enable("BigMap").expect_success()
        sptmod.check(complete, [library_line, ("BigMap", "1.4.0", "enabled")])
    managed.remove("BigMap").expect_success()
    sptmod.check(with_library, [library_line, ("BigMap", "1.4.0", "removed")])

    managed.install_from_forge("Bigger Maps").expect_success()
    sptmod.check(complete, [library_line, ("BigMap", "1.4.0", "installed")])
    managed.remove("Core Library").expect_success()
    managed.remove("BigMap").expect_success()
    sptmod.check(bare, [("Core Library", "1.2.0", "removed"), ("BigMap", "1.4.0", "removed")])


def test_mods_from_archives_through_their_whole_life(managed: Operations, tmp_path: Path) -> None:
    """Install a server, a client and a combined mod from local archives.

    Their states are changed in an order that mixes them, and each step may
    touch only the mod it names. The client mod carries no version, so the
    player gives one. The server mod comes with a prepatcher, which goes and
    comes with it on SPT 5 and is left out on older ones.
    """
    sptmod = managed.sptmod
    layout = sptmod.game.layout
    server = server_mod("Realism", "2.1.0").with_prepatcher("com.acme.realism")
    client, combined = client_mod("Looter", "3.0.0"), combined_mod("BigMap")
    tree = sptmod.game.tree()

    managed.install_archive(server.write_archive(tmp_path)).expect_success()
    managed.install_archive(client.write_archive(tmp_path), version="3.0.0").expect_success()
    managed.install_archive(combined.write_archive(tmp_path)).expect_success()
    for mod in (server, client, combined):
        tree = tree.with_files(mod.installed(layout))
    sptmod.check(
        tree, [("Realism", "2.1.0", "installed"), ("Looter", "3.0.0", "installed"), ("BigMap", "1.0.0", "installed")]
    )

    managed.disable("Realism").expect_success()
    managed.remove("BigMap").expect_success()
    sptmod.check(
        tree.without([*server.installed(layout), *combined.installed(layout)]),
        [("Realism", "2.1.0", "disabled"), ("Looter", "3.0.0", "installed"), ("BigMap", "1.0.0", "removed")],
    )

    managed.enable("Realism").expect_success()
    managed.disable("Looter").expect_success()
    sptmod.check(
        tree.without([*client.installed(layout), *combined.installed(layout)]),
        [("Realism", "2.1.0", "enabled"), ("Looter", "3.0.0", "disabled"), ("BigMap", "1.0.0", "removed")],
    )


def test_an_interrupted_download_continues_where_it_stopped(sptmod: Sptmod, forge: FakeForge) -> None:
    """Cut the connection in the middle of a download and install again.

    The second attempt asks only for the missing part, because SPT mods run
    into hundreds of megabytes, and the two parts make up the right files.
    """
    mod = server_mod("Realism", files={"bundle.bin": bulk(_MEBIBYTE)})
    version = forge.publish_version(forge.publish_mod("Realism"), "1.0.0", mod.archive())
    forge.inject(version.file_path, Fault(cut_after=_MEBIBYTE // 2, times=1))
    sptmod.arrange_rpc("init_game_dir")
    sptmod.arrange_rpc("sync_catalog")
    before = sptmod.game.tree()

    assert sptmod.rpc("install_mod", mod_id_or_name="Realism").error.code == "FORGE_UNAVAILABLE"
    sptmod.check(before, [])
    assert sptmod.rpc("install_mod", mod_id_or_name="Realism").succeeded

    sptmod.check(before.with_files(mod.installed(sptmod.game.layout)), [("Realism", "1.0.0", "installed")])
    ranges = [request.headers.get("range", "") for request in forge.requests if request.path == version.file_path]
    assert len(ranges) == 2
    assert ranges[0] == ""
    start = int(ranges[1].removeprefix("bytes=").removesuffix("-"))
    assert 0 < start <= _MEBIBYTE // 2


def test_install_reports_the_progress_of_a_slow_download(sptmod: Sptmod, forge: FakeForge) -> None:
    """Install a mod of one megabyte that arrives in pieces, over RPC.

    The app draws its progress bar from these events, so there have to be
    several before the end, their percentages may never fall, and the install
    finishes with the complete file in place.
    """
    layout = sptmod.game.layout
    mod = server_mod("Realism", files={"bundle.bin": bulk(_MEBIBYTE)})
    version = forge.publish_version(forge.publish_mod("Realism"), "1.0.0", mod.archive())
    forge.inject(version.file_path, Fault(chunk_size=_MEBIBYTE // 8, chunk_delay=0.02))
    sptmod.arrange_rpc("init_game_dir")
    sptmod.arrange_rpc("sync_catalog")
    before = sptmod.game.tree()

    result = sptmod.rpc("install_mod", mod_id_or_name="Realism", operation_id="op-7")

    assert result.succeeded, result.describe()
    assert as_object(result.data)["operation_id"] == "op-7"
    percentages = [event.percent for event in result.progress if event.step == "download"]
    assert len(set(percentages)) >= 8
    assert percentages == sorted(percentages)
    assert percentages[-1] == 100
    sptmod.check(before.with_files(mod.installed(layout)), [("Realism", "1.0.0", "installed")])

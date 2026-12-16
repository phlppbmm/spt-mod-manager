"""Installations people already play on, with every kind of mod they may hold.

A plain import module, not a pytest plugin. ``build_modded`` writes a complete
SPT installation together with one specimen of everything setting up sptmod has
to cope with: mods with and without usable metadata, loose DLLs, files git
would like to convert or hide, names it cannot record, links, a developer's own
repository and a file nobody may read. ``adoptable`` and ``unmanageable`` say
what has to become of each, so a test never repeats the list.

``everything`` reads a folder completely, whatever is in it, and
``changes_between`` names the differences, because "no existing file changed"
is the promise nearly every test of the introduction is about.
"""

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from game_sequences import PLUGINS, git, write_files
from pe_builder import build_synthetic_exe
from profile_cleanup_corpus import MOD_ITEM_ID, OTHER_ITEM_ID
from spt_database import write_vanilla_database
from spt_installation import Series, build_installation

PATCHERS = "BepInEx/patchers"
CONFIGS = "BepInEx/config"

# A rule file of the player's own, which hides what sptmod has to see.
FOREIGN_RULES = b"# my own rules\r\n*.dll\r\nuser/\r\n"

OWN_RULES = ".gitignore"

# No valid UTF-8, as an archive packed on an old Windows leaves it behind.
BAD_NAME = os.fsdecode(b"Undecodable-\xff\xe4")

type Entry = tuple[str, int, bytes]


@dataclass(frozen=True)
class Specimen:
    """A mod that was there before sptmod, and how it has to be listed.

    ``shares_name`` marks the mods another one shares its name with; only one
    of them can keep the bare name.
    """

    path: str
    name: str
    version: str
    shares_name: bool = False


def adoptable(runtime: str) -> list[Specimen]:
    """Return every mod of the corpus that can be adopted without a question."""
    mods = f"{runtime}/user/mods"
    return [
        Specimen(f"{mods}/acme-trader", "AcmeTrader", "1.2.3"),
        Specimen(f"{mods}/NoPackage", "NoPackage", "3.0.1"),
        Specimen(f"{mods}/Malformed", "Malformed", "0.0.0"),
        Specimen(f"{mods}/Partial", "Partial", "0.0.0"),
        Specimen(f"{mods}/SelfIgnored", "SelfIgnored", "1.0.0"),
        Specimen(f"{mods}/Überwaffe-日本", "Überwaffe 日本", "2.0.0"),
        Specimen(f"{mods}/Combined", "Combined", "1.4.0", shares_name=True),
        Specimen(f"{PLUGINS}/Combined", "Combined", "1.4.1", shares_name=True),
        Specimen(f"{mods}/twin-one", "Twin", "1.0.0", shares_name=True),
        Specimen(f"{mods}/twin-two", "twin", "2.0.0", shares_name=True),
        Specimen(f"{PLUGINS}/ClientFolder", "ClientFolder", "2.3.4"),
        Specimen(f"{PLUGINS}/Loose.dll", "Loose", "1.1.0"),
        Specimen(f"{PLUGINS}/Unversioned.dll", "Unversioned", "0.0.0"),
        Specimen(f"{PATCHERS}/Patch.dll", "Patch", "0.9.0"),
    ]


def unmanageable(runtime: str) -> list[str]:
    """Return the paths of the corpus sptmod has to report and leave alone.

    The name that is no valid UTF-8 is cut off before its first bad byte.
    """
    mods = f"{runtime}/user/mods"
    return [f"{mods}/DevCopy", f"{mods}/Linked", f"{mods}/Locked", f"{mods}/{BAD_NAME[:-2]}"]


def build_modded(root: Path, series: Series) -> Path:
    """Write the installation ``series.installed`` with the complete corpus of mods."""
    build_installation(root, series)
    write_vanilla_database(root, series.runtime)
    mods, profiles = f"{series.runtime}/user/mods", f"{series.runtime}/user/profiles"
    items = json.dumps({MOD_ITEM_ID: {"_id": MOD_ITEM_ID, "_name": "gadget"}})
    seen = {"characters": {"pmc": {"Encyclopedia": {MOD_ITEM_ID: True, OTHER_ITEM_ID: True}}}}
    write_files(
        root,
        {
            OWN_RULES: FOREIGN_RULES,
            f"{mods}/acme-trader/package.json": b'{\r\n  "name": "AcmeTrader",\r\n  "version": "1.2.3"\r\n}\r\n',
            f"{mods}/acme-trader/db/templates/items.json": items,
            f"{mods}/acme-trader/config/config.json": b'{\r\n  "prices": 2, // raised by hand\n}\r\n',
            f"{mods}/acme-trader/tools/run.sh": "#!/bin/sh\nexit 0\n",
            f"{mods}/NoPackage/NoPackage.dll": build_synthetic_exe("3.0.1"),
            f"{mods}/Malformed/package.json": '{"name": "Malformed", "version": ',
            f"{mods}/Malformed/mod.js": "x",
            f"{mods}/Partial/package.json": '{"name": "Partial"}',
            f"{mods}/SelfIgnored/package.json": '{"name": "SelfIgnored", "version": "1.0.0"}',
            f"{mods}/SelfIgnored/.gitignore": "*\n",
            f"{mods}/SelfIgnored/.gitattributes": "* text eol=crlf ident\n*.bin filter=lfs -text\n",
            f"{mods}/SelfIgnored/unix.txt": b"$Id$\none\n",
            f"{mods}/SelfIgnored/logs/kept.bin": b"\x00\r\n\n\xff",
            f"{mods}/Überwaffe-日本/package.json": '{"name": "Überwaffe 日本", "version": "2.0.0"}',
            f"{mods}/Überwaffe-日本/Größe und Maß.json": "{}",
            f"{mods}/Combined/package.json": '{"name": "Combined", "version": "1.4.0"}',
            f"{PLUGINS}/Combined/Combined.dll": build_synthetic_exe("1.4.1"),
            f"{mods}/twin-one/package.json": '{"name": "Twin", "version": "1.0.0"}',
            f"{mods}/twin-two/package.json": '{"name": "twin", "version": "2.0.0"}',
            f"{PLUGINS}/ClientFolder/ClientFolder.dll": build_synthetic_exe("2.3.4"),
            f"{PLUGINS}/ClientFolder/settings.json": '{"edited": "by hand"}',
            f"{PLUGINS}/Loose.dll": build_synthetic_exe("1.1.0"),
            f"{PLUGINS}/Unversioned.dll": b"MZ\x00\r\n",
            f"{PATCHERS}/Patch.dll": build_synthetic_exe("0.9.0"),
            f"{CONFIGS}/BepInEx.cfg": b"[Logging]\r\nEnabled = false\r\n",
            f"{CONFIGS}/com.acme.trader.cfg": "[General]\nPrice = 7 # by hand\n",
            f"{profiles}/abc.json": json.dumps(seen, indent="\t").replace("\n", "\r\n"),
            f"{profiles}/second.json": '{"characters": {}}\n',
            f"{profiles}/backups/old/abc.json": "{}",
            f"{series.runtime}/user/logs/server.log": "log",
        },
    )
    (root / mods / "acme-trader/tools/run.sh").chmod(0o755)
    _add_unmanageable(root, mods)
    return root


def _add_unmanageable(root: Path, mods: str) -> None:
    """Add a developer copy, a link, an unreadable file and an undecodable name."""
    write_files(
        root,
        {
            f"{mods}/DevCopy/package.json": '{"name": "DevCopy", "version": "1.0.0"}',
            f"{mods}/DevCopy/src/mod.js": "under development",
            f"{mods}/Locked/package.json": '{"name": "Locked", "version": "1.0.0"}',
            f"{mods}/Locked/secret.bin": b"nobody may read this",
            f"{mods}/{BAD_NAME}/package.json": '{"name": "Undecodable", "version": "1.0.0"}',
        },
    )
    make_developer_copy(root / mods / "DevCopy")
    outside = root.parent / "linked-mod"
    write_files(outside, {"package.json": '{"name": "Linked", "version": "1.0.0"}'})
    (root / mods / "Linked").symlink_to(outside, target_is_directory=True)
    (root / mods / "Locked/secret.bin").chmod(0)


def make_developer_copy(folder: Path) -> None:
    """Turn ``folder`` into somebody's own repository with one recorded state.

    Without the upkeep git does on its own in the background, which would still
    change files while the test compares them.
    """
    git(folder, "init", "--quiet")
    git(folder, "config", "maintenance.auto", "false")
    git(folder, "add", "--all")
    git(folder, "commit", "--quiet", "--message", "work of a developer")


def reopen_folders(root: Path) -> None:
    """Make every folder below ``root`` accessible again, so it can be cleaned up.

    A closed folder would outlive the test run, whether the test passed or not.
    """
    for folder, names, _ in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            if not os.path.islink(path) and os.stat(path).st_mode & 0o700 != 0o700:
                os.chmod(path, 0o755)


def is_recordable(path: str) -> bool:
    """Return whether the state at setup has to hold the file ``path`` of the corpus."""
    return "/.git/" not in path and BAD_NAME not in path and not path.endswith("secret.bin")


def everything(root: Path) -> dict[str, Entry]:
    """Read every file, link and folder below ``root`` with its mode.

    Left out are sptmod's own bookkeeping, and the copies of profiles the game
    keeps, which a return to the state at setup adds to. An unreadable file
    counts by its size, because that is all anybody can tell about it.
    """
    found: dict[str, Entry] = {}
    for folder, names, files in os.walk(root):
        if Path(folder) == root:
            names[:] = [name for name in names if name != ".git"]
            files = [name for name in files if name != ".sptmod-lock"]
        if folder.endswith("user/profiles"):
            names[:] = [name for name in names if name != "backups"]
        for name in [*names, *files]:
            path = os.path.join(folder, name)
            found[os.path.relpath(path, root)] = _entry(path)
    return found


def _entry(path: str) -> Entry:
    """Read one file, link or folder without following a link."""
    status = os.lstat(path)
    mode = stat.S_IMODE(status.st_mode)
    if stat.S_ISLNK(status.st_mode):
        return "link", 0, os.fsencode(os.readlink(path))
    if stat.S_ISDIR(status.st_mode):
        return "folder", mode, b""
    if not mode & 0o400:
        return "unreadable file", mode, str(status.st_size).encode()
    return "file", mode, Path(path).read_bytes()


def changes_between(before: dict[str, Entry], after: dict[str, Entry]) -> list[str]:
    """Name every path that is not the same in both states."""
    return [
        f"{path!r} was {_described(before.get(path))}, is {_described(after.get(path))}"
        for path in sorted(before.keys() | after.keys())
        if before.get(path) != after.get(path)
    ]


def changed_by_setup(before: dict[str, Entry], root: Path, *apart_from: str) -> list[str]:
    """Name what is not as it was ``before``, apart from the rules setup adds.

    A folder without a ``.gitignore`` gets one; an existing one has to stay.
    The files and folders ``apart_from`` are not compared.
    """
    after = without(everything(root), *apart_from)
    return changes_between(before, after if OWN_RULES in before else without(after, OWN_RULES))


def _described(entry: Entry | None) -> str:
    """Describe one path of a state briefly."""
    if entry is None:
        return "absent"
    kind, mode, content = entry
    return f"a {kind} {mode:o} {content[:30]!r}"


def without(state: dict[str, Entry], *tops: str) -> dict[str, Entry]:
    """Return ``state`` without the given files and folders."""
    return {
        path: entry
        for path, entry in state.items()
        if not any(path == top or path.startswith(f"{top}/") for top in tops)
    }


def hostile_git_settings(home: Path) -> Path:
    """Write user-wide git settings that would break or change everything.

    Line endings are converted, every commit has to be signed by a program that
    refuses, every hook refuses, and the excludes hide the files of most mods.
    """
    (home / "hooks").mkdir(parents=True)
    for hook in ("pre-commit", "commit-msg", "post-checkout", "reference-transaction"):
        script = home / "hooks" / hook
        script.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        script.chmod(0o755)
    (home / "excludes").write_text("*.dll\n*.json\n*.txt\n", encoding="utf-8")
    (home / "attributes").write_text("* text eol=crlf ident\n", encoding="utf-8")
    config = home / "gitconfig"
    config.write_text(
        f"[core]\n\tautocrlf = true\n\tsafecrlf = true\n\thooksPath = {home}/hooks\n"
        f"\texcludesFile = {home}/excludes\n\tattributesFile = {home}/attributes\n"
        "[commit]\n\tgpgSign = true\n[gpg]\n\tprogram = /bin/false\n[status]\n\tshowUntrackedFiles = no\n",
        encoding="utf-8",
    )
    return config

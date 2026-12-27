"""Making the game files ready for a start of SPT 5.0, as its own launcher does before every start.

SPT 5.0 runs on a patched ``GameAssembly.dll`` and ``global-metadata.dat``. The
patches lie in ``<runtime>/SPT_Data/Launcher/Patches/<folder>/`` at the path of
their target plus ``.delta``. The original of a target is kept beside it under
the name the official launcher uses, so both programs can be used in turn.

``GameAssembly.dll`` has the same size before and after, so a size proves
little. What was found out about each file is therefore noted in
``.sptmod-client-files.json`` in the game folder, which is never recorded: the
hashes of patch, original and result, and what ``ConsistencyInfo``, the file
list of an untouched client, says about the original. That list is deleted
before a start.

Every file is replaced by a rename, and in this order: all results are built
under other names, the originals become the backups, the note is written, the marker
of BepInEx deleted and all of it flushed to the disk, only then the results take
their places. Whatever interrupts this leaves whole files, an original for the
next start, and never a changed file next to a marker made for the old one.
"""

import hashlib
import json
import os
import shutil
import stat
import sys
from collections.abc import Callable, Collection, Iterable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Final

from sptmod.core.durable import flush
from sptmod.core.errors import LaunchError
from sptmod.core.game_dir import GameLayout, read_client_build
from sptmod.core.hdiff import TEMP_PREFIX, PatchError, PatchHeader, apply_patch, is_result_of, read_patch
from sptmod.core.launch.state import log
from sptmod.core.models import Json, Progress

BACKUP_SUFFIX: Final = ".spt-bak"
CLIENT_FILES_NOTE_NAME: Final = ".sptmod-client-files.json"
CLIENT_FILES_STEP: Final = "client-files"
_DELTA_SUFFIX: Final = ".delta"
_FILE_LIST: Final = "ConsistencyInfo"
_LOADERS: Final = ("version.dll", "winhttp.dll")
_CLEANED_UP: Final = (
    "BattlEye",
    "Logs",
    _FILE_LIST,
    "EscapeFromTarkov_BE.exe",
    "Uninstall.exe",
    "UnityCrashHandler64.exe",
    "WinPixEventRuntime.dll",
)
_HWECHO: Final = Path("EscapeFromTarkov_Data/Plugins/x86_64/hwecho.dll")
# BepInEx writes this file when everything it generates from the game is complete.
_GENERATED_MARK: Final = Path("BepInEx/interop/assembly-hash.txt")
_REINSTALL: Final = "Install SPT again and try again."
_STEP: Final = 1 << 20
_MEGABYTE: Final = 1_000_000


@dataclass(frozen=True)
class _Entry:
    """What is known about one patched file.

    ``delta``, ``original`` and ``result`` are SHA-256 sums; ``original`` is
    empty when the file was patched before sptmod saw it and no original is
    kept. ``listed`` holds size and byte sum of the original as the file list
    of the game names them. ``client`` is the build of the client the file was
    judged for, empty when it could not be read.
    """

    delta: str = ""
    original: str = ""
    result: str = ""
    listed: list[int] | None = None
    client: str = ""


type _Note = dict[str, _Entry]


@dataclass(frozen=True)
class _Evidence:
    """What there is to tell an original by.

    ``same_client`` says whether ``entry`` is about the installed client, and
    is ``None`` when one of the two builds is unknown.
    """

    entry: _Entry
    same_client: bool | None
    listed: list[int] | None
    delta: Path | None


@dataclass(frozen=True)
class _Target:
    """One file to patch, with everything its state is judged by."""

    name: str
    file: Path
    backup: Path
    delta: Path
    delta_sum: str
    header: PatchHeader
    evidence: _Evidence


@dataclass(frozen=True)
class _Job:
    """A target that has to be made from the original ``source``."""

    target: _Target
    source: Path
    original: str
    current: str


def prepare_client_files(layout: GameLayout, progress: Progress | None = None) -> bool:
    """Patch the game files of an SPT 5.0 installation and clean its folder up for a start.

    Everything is checked before the first file is changed. The caller has to
    keep other launches out and make sure that the game is not running.

    Returns:
        Whether a game file changed. The mod loader then generates its own
        files anew, which makes this start slow.

    Raises:
        LaunchError: A file SPT needs is missing or damaged, the client has the
            wrong version, a game file is neither an original nor patched for
            this SPT version, or the disk is full or cannot be written.
    """
    root = layout.root
    try:
        for name in _LOADERS:
            if not _located(root, Path(name)).is_file():
                raise LaunchError(
                    f"{name} is missing from the game folder. Antivirus programs are known to delete it. Bring it "
                    f"back from the quarantine of your antivirus program or install SPT again, and add the game "
                    f"folder to the exceptions of that program."
                )
        _report(progress, 0, "Checking the game files")
        wanted = _wanted_version(layout)
        build = read_client_build(root / layout.client_exe)
        needed = wanted.rsplit(".", maxsplit=1)[-1]
        if build and needed.isdigit() and build != needed:
            raise LaunchError(
                f"Escape from Tarkov build {build} is installed, but this SPT version needs build {needed} "
                f"({wanted}). Install that game version or the SPT version that fits your game."
            )
        patched = _patch(layout, build, wanted, progress)
        _clean_up(layout)
    except PatchError as error:
        raise _damaged_patch(error) from error
    except OSError as error:
        raise LaunchError(
            f"The game files cannot be prepared: {error}. Make sure that the game folder can be written, that the "
            f"disk has space left and that no other program uses the game files, then try again."
        ) from error
    _report(progress, 100, "The game files are ready")
    return patched


def restore_client_files(layout: GameLayout) -> tuple[Path, ...]:
    """Put the originals of all patched game files back.

    Returns:
        The files, relative to the game folder, that stay as they are because
        no original is kept that fits the note and the installed client.

    Raises:
        LaunchError: The note about the patched files is damaged, or a file
            cannot be replaced. Restoring again completes what is missing.
    """
    root = layout.root
    note = _read_note(root)
    if note is None:
        raise LaunchError(
            f"sptmod cannot tell which game files are patched, because {CLIENT_FILES_NOTE_NAME} is damaged. "
            f"Start the game once, then try again."
        )
    ready: list[tuple[Path, Path]] = []
    left: _Note = {}
    try:
        build = read_client_build(root / layout.client_exe)
        listed = _file_list(root, build)
        deltas = {name: delta for name, _, delta in _deltas(layout)}
        for name, entry in note.items():
            file = _located(root, Path(name))
            backup = _backup_of(root, file)
            if _can_go_back(file, backup, _evidence(name, entry, build, listed, deltas.get(name))):
                ready.append((backup, file))
            elif not entry.original or _sum_of(file) != entry.original:
                left[name] = entry
        _move_all(root, ready)
        if left:
            _write_note(root, left)
        else:
            (root / CLIENT_FILES_NOTE_NAME).unlink(missing_ok=True)
    except PatchError as error:
        raise _damaged_patch(error) from error
    except OSError as error:
        raise LaunchError(
            f"Not all original game files can be put back: {error}. Close the game and try again."
        ) from error
    return tuple(Path(name) for name in left)


def _damaged_patch(error: PatchError) -> LaunchError:
    """What the player is told about a patch file that cannot be read."""
    return LaunchError(f"A patch file of SPT is damaged: {error} {_REINSTALL}")


def _patch(layout: GameLayout, build: str, wanted: str, progress: Progress | None) -> bool:
    """Bring every target to the state this SPT version needs; return whether a file changed."""
    root = layout.root
    note = _read_note(root) or {}
    listed = _file_list(root, build)
    targets = _targets(layout, note, build, listed)
    _remove_leftovers(root, targets)
    new_note: _Note = {}
    jobs: list[_Job] = []
    for target in targets:
        judged = _judged(target, build, wanted)
        if isinstance(judged, _Job):
            jobs.append(judged)
            continue
        new_note[target.name] = judged
        if not judged.original or _sum_of_backup(target.backup) != judged.original:
            log(root, f"No original of {target.name} is kept, so it cannot be put back or patched anew.")
    _refuse_unproven(jobs, targets, wanted)
    patched = {target.name for target in targets}
    dropped = {name: entry for name, entry in note.items() if name not in patched}
    moves = _way_back(root, dropped, build, wanted, listed)
    new_note |= {name: dropped[name] for name in moves}
    _require_space(root, jobs)
    try:
        for index, job in enumerate(jobs):
            _report(progress, 10 + 90 * index // len(jobs), f"Patching {job.target.name}")
            new_note[job.target.name] = _built(job, build)
            if new_note[job.target.name].result != job.current:
                moves[job.target.name] = (_draft(job.target.file), job.target.file)
        for job in jobs:
            if job.source != job.target.backup:
                _replace(_draft(job.target.backup), job.target.backup)
        if jobs or new_note != note:
            _write_note(root, new_note)
        _move_all(root, moves.values())
    finally:
        _remove_leftovers(root, targets)
    return bool(moves)


def _refuse_unproven(jobs: list[_Job], targets: list[_Target], wanted: str) -> None:
    """Refuse a game file only its size speaks for when another SPT version patched this folder.

    The official launcher patches one file after the other. When it was killed
    in between, the other file is the result of the installed patch, and the
    one without a backup is a true original.

    Raises:
        LaunchError: Such a file may be patched as well.
    """
    for job in jobs:
        evidence = job.target.evidence
        proven = job.source == job.target.backup or evidence.listed or job.original == evidence.entry.original
        if not proven and any(_is_patched_by_another(target) for target in targets if target != job.target):
            raise _refusal(job.target.name, wanted)


def _is_patched_by_another(target: _Target) -> bool:
    """Whether a file with an original beside it is missing, or patched by a version neither installed nor noted."""
    original = _sum_of_backup(target.backup)
    if not original or not _is_usable(target, target.backup, original):
        return False
    current = _sum_of(target.file)
    if not current:
        return True
    return current not in (original, target.evidence.entry.result) and not is_result_of(target.delta, target.file)


def _way_back(
    root: Path, dropped: _Note, build: str, wanted: str, listed: dict[str, list[int]]
) -> dict[str, tuple[Path, Path]]:
    """Find the originals of the files this SPT version leaves alone, by name as backup and file.

    A file that is an original already needs none.

    Raises:
        LaunchError: A file is patched or missing and has no original to go back to.
    """
    found: dict[str, tuple[Path, Path]] = {}
    for name, entry in dropped.items():
        file = _located(root, Path(name))
        backup = _backup_of(root, file)
        current = _sum_of(file)
        evidence = _evidence(name, entry, build, listed, None)
        if current == entry.original:
            continue
        if _can_go_back(file, backup, evidence):
            found[name] = (backup, file)
        elif not current or not _is_original(file, current, evidence):
            raise _refusal(name, wanted if current else None)
    return found


def _move_all(root: Path, moves: Collection[tuple[Path, Path]]) -> None:
    """Put game files in place, after everything they rely on has reached the disk.

    The marker of BepInEx goes first: next to it, a changed game would run with
    files that were generated from the old one.
    """
    if moves:
        _delete(_located(root, _GENERATED_MARK))
        flush(root)
    for new, file in moves:
        _replace(new, file)


def _deltas(layout: GameLayout) -> Iterable[tuple[str, Path, Path]]:
    """Every patch of the installed SPT version, behind the name and the place of its target."""
    patches = _patch_folder(layout)
    for delta in sorted(patches.glob(f"*/**/*{_DELTA_SUFFIX}")):
        path = Path(*delta.relative_to(patches).parts[1:])
        file = _located(layout.root, Path(str(path).removesuffix(_DELTA_SUFFIX)))
        yield file.relative_to(layout.root).as_posix(), file, delta


def _patch_folder(layout: GameLayout) -> Path:
    """The folder holding the patch folders of the installed SPT version."""
    return layout.root / layout.spt_data_dir / "Launcher" / "Patches"


def _targets(layout: GameLayout, note: _Note, build: str, listed: dict[str, list[int]]) -> list[_Target]:
    """Find the file each patch of the installed SPT version belongs to."""
    targets: dict[str, _Target] = {}
    for name, file, delta in _deltas(layout):
        if name in targets:
            raise LaunchError(f"SPT has two patches for {name}. {_REINSTALL}")
        targets[name] = _Target(
            name=name,
            file=file,
            backup=_backup_of(layout.root, file),
            delta=delta,
            delta_sum=_sum_of(delta),
            header=read_patch(delta),
            evidence=_evidence(name, note.get(name, _Entry()), build, listed, delta),
        )
    if not targets:
        raise LaunchError(f"The patch files of SPT are missing from {_patch_folder(layout)}. {_REINSTALL}")
    return list(targets.values())


def _evidence(name: str, entry: _Entry, build: str, listed: dict[str, list[int]], delta: Path | None) -> _Evidence:
    """Collect what tells the original of ``name`` from any other file."""
    same_client = entry.client == build if entry.client and build else None
    return _Evidence(entry, same_client, listed.get(name.casefold(), entry.listed if same_client else None), delta)


def _judged(target: _Target, build: str, wanted: str) -> _Entry | _Job:
    """Return the entry of a file that is ready, or the job that makes it ready.

    Raises:
        LaunchError: There is no original to patch.
    """
    current = _sum_of(target.file)
    evidence = target.evidence
    known = evidence.entry
    if current and (known.delta, known.result) == (target.delta_sum, current):
        return replace(known, listed=evidence.listed) if evidence.same_client else known
    places = [(target.backup, _sum_of_backup(target.backup)), (target.file, current)]
    for path, content in sorted(places, key=lambda place: place[1] != known.original):
        if content and _is_usable(target, path, content):
            return _Job(target, path, content, current)
    if current and is_result_of(target.delta, target.file):
        return _Entry(target.delta_sum, "", current, evidence.listed, build)
    raise _refusal(target.name, wanted if current else None)


def _is_usable(target: _Target, path: Path, content: str) -> bool:
    """Whether ``target`` can be made from ``path``: an original of the size the patch expects."""
    return path.stat().st_size == target.header.old_size and _is_original(path, content, target.evidence)


def _refusal(name: str, wanted: str | None) -> LaunchError:
    """What the player is told about a file without an original, ``wanted`` being ``None`` when it is missing."""
    problem = "is missing" if wanted is None else f"does not belong to Escape from Tarkov {wanted}".rstrip()
    return LaunchError(
        f"{name} {problem}, and no original of it is kept. Copy it again from your own Escape from Tarkov "
        f"installation of that version, together with the file {_FILE_LIST}, which proves that it is an original. "
        f"Then try again."
    )


def _is_original(path: Path, content: str, evidence: _Evidence) -> bool:
    """Whether ``path`` with the SHA-256 ``content`` can be the original.

    The file list of the game decides when it names the file. Otherwise a file
    that is known or shown to be patched never counts, and with the client the
    note is about only the noted original does.
    """
    known = evidence.entry
    if evidence.listed:
        return [path.stat().st_size, _byte_sum(path)] == evidence.listed
    if content == known.result:
        return False
    if known.original and evidence.same_client is not None and evidence.same_client != (content == known.original):
        return False
    return evidence.delta is None or not is_result_of(evidence.delta, path)


def _can_go_back(file: Path, backup: Path, evidence: _Evidence) -> bool:
    """Whether ``backup`` is the noted original of ``file`` and belongs to the installed client.

    With an unknown client the file has to be the noted result, or an old file
    could take the place of a newer one.
    """
    known = evidence.entry
    content = _sum_of_backup(backup)
    fits = evidence.same_client or (evidence.same_client is None and _sum_of(file) == known.result)
    return bool(content and content == known.original and fits and _is_original(backup, content, evidence))


def _built(job: _Job, build: str) -> _Entry:
    """Write the result of ``job``, and the backup if there is none yet, under their draft names."""
    target = job.target
    source = job.source
    if source != target.backup:
        source = _draft(target.backup)
        shutil.copyfile(job.source, source)
        with source.open("rb+") as handle:
            os.fsync(handle.fileno())
    result = _draft(target.file)
    apply_patch(source, target.delta, result)
    if _sum_of(source) != job.original:
        raise LaunchError(f"{target.name} changed while it was patched. Close every other launcher and try again.")
    return _Entry(target.delta_sum, job.original, _sum_of(result), target.evidence.listed, build)


def _require_space(root: Path, jobs: list[_Job]) -> None:
    """Refuse when the results and the new backups do not fit on the disk."""
    needed = sum(
        job.target.header.new_size + (job.target.header.old_size if job.source != job.target.backup else 0)
        for job in jobs
    )
    free = shutil.disk_usage(root).free
    if free < needed:
        raise LaunchError(
            f"Patching the game files needs {needed // _MEGABYTE + 1} MB of free space in {root}, but only "
            f"{free // _MEGABYTE} MB are left. Free some space and try again."
        )


def _clean_up(layout: GameLayout) -> None:
    """Delete what the official launcher deletes before a start, unless the player excluded it.

    Raises:
        OSError: ``hwecho.dll``, the one file the game must not find, cannot be deleted.
    """
    root = layout.root
    excluded = _excluded(root / layout.launcher_settings_file)
    for name in _CLEANED_UP:
        if name in excluded:
            continue
        try:
            _delete(root / name)
        except OSError as error:
            log(root, f"{name} cannot be deleted: {error}")
    try:
        _delete(_located(root, _HWECHO))
    except OSError as error:
        raise LaunchError(
            f"{_HWECHO.name} cannot be deleted: {error}. The game does not start with it. "
            f"Close the programs that use it and try again."
        ) from error


def _excluded(settings: Path) -> tuple[str, ...]:
    """The names the player keeps from being cleaned up; all of them when the settings cannot be read."""
    if not settings.exists():
        return ()
    content = _json_object(settings)
    names = content.get("ExcludeFromCleanup", []) if content else None
    return tuple(str(name) for name in names) if isinstance(names, list) else _CLEANED_UP


def _delete(path: Path) -> None:
    """Delete a file, a link or a folder with its content, without following links."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, onexc=_deleted_anyway)
    elif os.path.lexists(path):
        _make_writable(path)
        path.unlink()


def _deleted_anyway(function: Callable[..., object], path: str, error: BaseException) -> None:
    """Delete a write-protected entry of a folder on Windows; other systems do not mind the protection."""
    if sys.platform == "win32":
        _make_writable(Path(path))
        function(path)
        return
    raise error


def _make_writable(path: Path) -> None:
    """Lift the write protection that keeps Windows from replacing or deleting a file."""
    if sys.platform == "win32":
        if path.exists():
            path.chmod(stat.S_IWRITE)


def _replace(new: Path, file: Path) -> None:
    """Move ``new`` to the place of ``file``; whatever else shares the old file keeps it."""
    _make_writable(file)
    new.replace(file)


def _draft(path: Path) -> Path:
    """The name ``path`` is prepared under; what an interrupted patch leaves starts the same way."""
    return path.with_name(f"{TEMP_PREFIX}{path.name}.new")


def _remove_leftovers(root: Path, targets: list[_Target]) -> None:
    """Delete everything that was prepared and did not take its place."""
    for folder in {root, *(target.file.parent for target in targets)}:
        for leftover in folder.glob(f"{TEMP_PREFIX}*"):
            leftover.unlink()


def _located(root: Path, relative: Path) -> Path:
    """The place of ``relative`` in the game folder, in the casing the names have there.

    Raises:
        LaunchError: It lies outside the game folder, by its name or behind a link.
    """
    path = root
    for part in relative.parts:
        exact = path / part
        if not os.path.lexists(exact) and path.is_dir():
            alike = sorted(entry for entry in path.iterdir() if entry.name.casefold() == part.casefold())
            exact = next(iter(alike), exact)
        path = exact
    inside = Path(os.path.realpath(path.parent)).is_relative_to(os.path.realpath(root))
    if ".." in relative.parts or not inside:
        raise LaunchError(
            f"{relative} lies outside the game folder, so it is not changed. "
            f"Use a complete copy of the game without links to another installation."
        )
    return path


def _backup_of(root: Path, file: Path) -> Path:
    """The place where the original of ``file`` is kept."""
    return _located(root, file.relative_to(root).with_name(f"{file.name}{BACKUP_SUFFIX}"))


def _wanted_version(layout: GameLayout) -> str:
    """The client version the installed SPT names, empty when it names none."""
    version = _json_object(layout.root / layout.core_config_file).get("compatibleTarkovVersion")
    return version if isinstance(version, str) else ""


def _file_list(root: Path, build: str) -> dict[str, list[int]]:
    """Size and byte sum the game's own file list names, by the lower-case path of each file.

    Empty when the list is missing, unreadable or about another client.
    """
    content = _json_object(root / _FILE_LIST)
    version = str(content.get("Version", "")).rsplit(".", maxsplit=1)[-1]
    entries = content.get("Entries")
    if not isinstance(entries, list) or (build and version.isdigit() and version != build):
        return {}
    listed: dict[str, list[int]] = {}
    for entry in entries:
        if isinstance(entry, dict):
            path, size, checksum = entry.get("Path"), entry.get("Size"), entry.get("Checksum")
            if isinstance(path, str) and isinstance(size, int) and isinstance(checksum, int):
                listed[path.replace("\\", "/").casefold()] = [size, checksum % 2**32]
    return listed


def _byte_sum(path: Path) -> int:
    """The sum of all bytes of a file in 32 bits, the checksum of the game's file list."""
    total = 0
    with path.open("rb") as handle:
        while piece := handle.read(_STEP):
            total += sum(piece)
    return total % 2**32


def _sum_of(path: Path) -> str:
    """The SHA-256 of a file, empty when there is no such file."""
    if not path.is_file():
        return ""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _sum_of_backup(path: Path) -> str:
    """The SHA-256 of a kept original, empty for a link: it may lead to the patched file itself."""
    return "" if path.is_symlink() else _sum_of(path)


def _json_object(path: Path) -> dict[str, Json]:
    """The JSON object in ``path``, empty when there is none that can be read."""
    try:
        content: Json = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return content if isinstance(content, dict) else {}


def _read_note(root: Path) -> _Note | None:
    """Read the note, empty when there is none yet and ``None`` when it is damaged."""
    file = root / CLIENT_FILES_NOTE_NAME
    if not file.exists():
        return {}
    try:
        content = json.loads(file.read_text(encoding="utf-8"))
        return {name: _Entry(**entry) for name, entry in content.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _write_note(root: Path, note: _Note) -> None:
    """Write the note in one piece and wait until it and every backup are on the disk."""
    file = root / CLIENT_FILES_NOTE_NAME
    draft = _draft(file)
    with draft.open("w", encoding="utf-8") as handle:
        json.dump({name: asdict(entry) for name, entry in note.items()}, handle)
        handle.flush()
        os.fsync(handle.fileno())
    draft.replace(file)
    flush(root, [file])


def _report(progress: Progress | None, percent: int, message: str) -> None:
    """Report progress when the caller asked for it."""
    if progress is not None:
        progress(CLIENT_FILES_STEP, percent, message)

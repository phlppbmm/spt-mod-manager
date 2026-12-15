"""Ending or hindering an operation at every single step it takes.

A plain import module, not a pytest plugin. An operation runs in a forked child
process that inherits everything the test prepared, mocked HTTP included. An
audit hook in the child sees each step before it happens -- every git call and
every change of a file or folder below the game folder -- whatever function of
the standard library it comes from. The child is killed, or the step refused,
at step 1, then at step 2, and so on up to the last one, counted beforehand in
an undisturbed run. No step is picked by hand, so a new one is covered as
soon as it exists.

After each disturbed run the caller's next operation follows, and the folder
has to equal one of two complete states: the old one or the new one, each
followed by that same next operation.
"""

import bisect
import errno
import json
import multiprocessing
import os
import shutil
import signal
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import cast

from game_sequences import GameState, capture, managed_files
from sptmod.core.errors import SptmodError
from sptmod.core.workspace import LOCK_FILE_NAME

type Operation = Callable[[Path], object]

_WORKERS = min(os.cpu_count() or 1, 12)
_MOST_STEPS = 400
_REFUSED = 3
_FLAG_VARIABLE = "SPTMOD_TEST_GIT_REFUSES"

# The changes the audit hook counts, with the position of the folder handle in
# the arguments of each event; renaming carries its target as second argument.
_CHANGES = {"os.remove": 1, "os.rmdir": 1, "os.mkdir": 2, "os.chmod": 2, "os.rename": 2, "os.symlink": 2}
# Git calls that only look. Being killed before one, or running out of space
# there, is the same as at the next step that writes, so only a refusal counts
# them: what sptmod makes of an answer it does not get is a case of its own.
_LOOKING = frozenset(
    {"rev-parse", "log", "status", "ls-files", "ls-tree", "diff", "diff-tree", "diff-index", "diff-files", "show"}
)
_SPACE_TAKING = ("open", "os.mkdir", "os.symlink")

# A git that refuses while the flag file exists: once for a single refusal, and
# every call that writes while the flag says the disk is full.
_STUB = """\
#!/bin/sh
if [ -e "$SPTMOD_TEST_GIT_REFUSES" ]; then
    read -r mode < "$SPTMOD_TEST_GIT_REFUSES"
    if [ "$mode" = once ]; then
        rm -f "$SPTMOD_TEST_GIT_REFUSES"
        echo "fatal: refused by the test" >&2
        exit 128
    fi
    for argument in "$@"; do
        case "$argument" in
        add|commit|hash-object|update-index|write-tree|commit-tree|read-tree|checkout-index|update-ref|revert|\
cherry-pick|reset|checkout|config|gc)
            echo "fatal: No space left on device" >&2
            exit 128
            ;;
        esac
    done
fi
exec {git} "$@"
"""


class Fault(StrEnum):
    """What happens to an operation at the chosen step."""

    KILLED = "killed"
    REFUSED = "refused"
    DISK_FULL = "disk-full"


@dataclass(frozen=True)
class Scenario:
    """An operation to disturb, the folder it starts from and what comes after it.

    ``follow_up`` is the next operation the player does; it has to work, and it
    is the latest moment by which an interrupted operation must be settled.
    ``halts`` are the complete states between old and new, each as an operation
    reaching it from the old one: a plan of several mods may stop after any.
    """

    template: Path
    operation: Operation
    follow_up: Operation
    scratch: Path
    halts: Sequence[Operation] = ()


class _Disturbance:
    """The audit hook disturbing one operation below ``root`` at step ``step``."""

    def __init__(self, root: Path, fault: Fault, step: int, record: Path) -> None:
        """Prepare the hook; ``record`` names the files it leaves its notes in."""
        self._root = f"{root}{os.sep}"
        self._fault = fault
        self._left = step
        self._step = step
        self._reached = record.with_suffix(".reached")
        self._steps = record.with_suffix(".steps")
        self._flag = record.with_suffix(".flag")
        self._stub = record.parent / "bin"
        self._busy = False

    def __call__(self, event: str, args: tuple[object, ...]) -> None:
        """Count the step ``event`` stands for and disturb the chosen one."""
        if self._busy or not (event in _CHANGES or event in ("open", "subprocess.Popen")):
            return
        self._busy = True
        try:
            target = self._step_target(event, args)
            if target is None:
                return
            self._left -= 1
            if self._left == 0:
                self._reached.touch()
                self._strike(event, args, target)
            elif self._left < 0 and self._fault is Fault.DISK_FULL:
                self._hinder(event, args, target)
        finally:
            self._busy = False

    def note_steps(self) -> None:
        """Write down how many steps the operation took that just ended."""
        self._busy = True
        self._steps.write_text(str(self._step - self._left), encoding="utf-8")

    def _step_target(self, event: str, args: tuple[object, ...]) -> str | None:
        """Return what the step changes, or None for an event that is no step."""
        if event == "subprocess.Popen":
            return self._git_call(args[1])
        if event == "open" and not _writes(args):
            return None
        path = args[0]
        if not isinstance(path, str | Path):
            return None
        name = str(path)
        handle = args[_CHANGES[event]] if event in _CHANGES else -1
        if isinstance(handle, int) and handle >= 0 and not os.path.isabs(name):
            name = os.path.join(os.readlink(f"/proc/self/fd/{handle}"), name)
        return name if name.startswith(self._root) and not name.endswith(LOCK_FILE_NAME) else None

    def _git_call(self, command: object) -> str | None:
        """Return ``git`` for a git call that counts as a step of this fault."""
        if not isinstance(command, list) or "git" not in command[:1]:
            return None
        only_looks = any(word in command for word in _LOOKING)
        return None if only_looks and self._fault is not Fault.REFUSED else "git"

    def _strike(self, event: str, args: tuple[object, ...], target: str) -> None:
        """Disturb this step the way the fault says."""
        if self._fault is Fault.KILLED:
            if event == "open" and _truncates(args):
                Path(target).write_bytes(b"half")
            os.kill(os.getpid(), signal.SIGKILL)
        if self._fault is Fault.DISK_FULL:
            self._flag.write_text("full\n", encoding="utf-8")
            self._hinder(event, args, target)
        elif event == "subprocess.Popen":
            self._flag.write_text("once\n", encoding="utf-8")
            self._send_to_stub(args[3])
        else:
            raise PermissionError(errno.EACCES, "Permission denied", target)

    def _send_to_stub(self, environment: object) -> None:
        """Let the git call about to start find the git that can refuse.

        The program is looked up in ``environment`` only after the event, and
        calls that nothing disturbs are spared the detour.
        """
        variables = cast("dict[str, str]", environment) if isinstance(environment, dict) else os.environ
        variables["PATH"] = f"{self._stub}{os.pathsep}{variables['PATH']}"

    def _hinder(self, event: str, args: tuple[object, ...], target: str) -> None:
        """Refuse a step that needs space; a file opened for writing is emptied first."""
        if event == "subprocess.Popen":
            self._send_to_stub(args[3])
        if event not in _SPACE_TAKING:
            return
        if event == "open" and _truncates(args):
            Path(target).write_bytes(b"")
        raise OSError(errno.ENOSPC, "No space left on device", target)


def _flags(args: tuple[object, ...]) -> int:
    """Return the flags of an ``open`` event."""
    return args[2] if isinstance(args[2], int) else 0


def _writes(args: tuple[object, ...]) -> bool:
    """Return whether an ``open`` event is about writing."""
    return bool(_flags(args) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))


def _truncates(args: tuple[object, ...]) -> bool:
    """Return whether an ``open`` event empties the file it opens."""
    return bool(_flags(args) & os.O_TRUNC)


def disturbed(root: Path, operation: Operation, fault: Fault, step: int, record: Path) -> tuple[bool, int]:
    """Run ``operation`` on ``root`` in a child process, disturbed at ``step``.

    Returns whether the step was reached and how the child ended: 0 when the
    operation reported success, a negative signal number when it was killed.
    """
    hook = _Disturbance(root, fault, step, record)
    flag = record.with_suffix(".flag")

    _write_stub(record.parent / "bin")

    def child() -> None:
        os.environ[_FLAG_VARIABLE] = str(flag)
        sys.addaudithook(hook)
        try:
            operation(root)
        except (SptmodError, OSError):
            sys.exit(_REFUSED)
        finally:
            hook.note_steps()

    process = multiprocessing.get_context("fork").Process(target=child)
    process.start()
    process.join()
    reached = record.with_suffix(".reached")
    was_reached = reached.exists()
    reached.unlink(missing_ok=True)
    flag.unlink(missing_ok=True)
    return was_reached, process.exitcode or 0


def settled_states(scenario: Scenario) -> tuple[GameState, GameState]:
    """Return the complete old and the complete new state after the follow-up."""
    old = _copied(scenario, "old")
    scenario.follow_up(old)
    new = _copied(scenario, "new")
    scenario.operation(new)
    scenario.follow_up(new)
    return capture(old), capture(new)


def _halts(scenario: Scenario) -> list[GameState]:
    """Return the complete states between old and new after the follow-up."""
    states: list[GameState] = []
    for operation in scenario.halts:
        root = _copied(scenario, "halt")
        operation(root)
        scenario.follow_up(root)
        states.append(capture(root))
    return states


def problems_at_every_step(scenario: Scenario, fault: Fault) -> list[str]:
    """Disturb the operation at each of its steps and describe every bad outcome.

    An outcome is bad when the follow-up is refused, when the folder then is
    neither completely old nor completely new, or when an operation that
    reported success is not completely there. The steps are shared out among
    several processes, because each one needs a folder of its own.
    """
    old, new = settled_states(scenario)
    assert old.differences(new), "the operation must change something"
    complete = [old, *_halts(scenario), new]

    def one_step(step: int, folder: Path) -> tuple[bool, list[str]]:
        root = _copy_to(scenario.template, folder / "game")
        reached, ended = disturbed(root, scenario.operation, fault, step, folder / "record")
        try:
            scenario.follow_up(root)
        except (SptmodError, OSError) as error:
            return reached, [f"the next operation is blocked: {error}"]
        state = capture(root)
        allowed = [new] if ended == 0 else complete
        return reached, min((state.differences(expected) for expected in allowed), key=len)

    return _every_step(scenario, one_step)


def problems_after_every_step(scenario: Scenario, fault: Fault, judge: Callable[[Path, int], list[str]]) -> list[str]:
    """Disturb the operation at each of its steps and let ``judge`` look at each folder.

    For operations ``capture`` cannot compare, because the folder is not set up
    before them. ``judge`` gets the folder and how the operation ended, does
    what the player does next, and names what is wrong.
    """

    def one_step(step: int, folder: Path) -> tuple[bool, list[str]]:
        root = _copy_to(scenario.template, folder / "game")
        reached, ended = disturbed(root, scenario.operation, fault, step, folder / "record")
        return reached, judge(root, ended)

    _fresh(scenario.scratch)
    return _every_step(scenario, one_step)


def problems_settling_twice(scenario: Scenario) -> list[str]:
    """Kill the operation halfway, then kill the next one at each of its steps.

    The first kill hits in the middle of the operation, where the folder is
    neither old nor new; without such a moment there is nothing to settle and nothing to disturb.
    Only a third, undisturbed operation has to find a complete folder.
    """
    old, new = settled_states(scenario)
    halfway = halfway_step(scenario)
    if halfway is None:
        return []

    def one_step(step: int, folder: Path) -> tuple[bool, list[str]]:
        root = _copy_to(scenario.template, folder / "game")
        disturbed(root, scenario.operation, Fault.KILLED, halfway, folder / "record")
        reached, _ = disturbed(root, scenario.follow_up, Fault.KILLED, step, folder / "record")
        try:
            scenario.follow_up(root)
        except (SptmodError, OSError) as error:
            return reached, [f"the next operation is blocked: {error}"]
        state = capture(root)
        return reached, min(state.differences(old), state.differences(new), key=len)

    return _every_step(scenario, one_step)


def interrupt_halfway(scenario: Scenario) -> None:
    """Kill the operation halfway in the prepared folder itself.

    Afterwards the folder holds files that are neither completely old nor
    completely new, which is what every test of recovering starts from.
    """
    step = halfway_step(scenario)
    assert step is not None, "killing the operation never left a mixed folder"
    record = _fresh(scenario.scratch / "interrupted") / "record"
    disturbed(scenario.template, scenario.operation, Fault.KILLED, step, record)


def halfway_step(scenario: Scenario) -> int | None:
    """Return the middle one of the steps at which killing leaves neither old nor new files.

    Those steps follow each other without a gap, so the first and the last one
    are searched for by halving instead of trying every step.
    """
    old = managed_files(scenario.template)
    root = _copied(scenario, "halfway")
    record = root.parent / "record"
    disturbed(root, scenario.operation, Fault.KILLED, _MOST_STEPS, record)
    complete = (old, managed_files(root))
    steps = _steps_taken(root.parent)

    def is_mixed(step: int) -> bool:
        root = _copied(scenario, "halfway")
        disturbed(root, scenario.operation, Fault.KILLED, step, record)
        return managed_files(root) not in complete

    outwards = sorted(range(1, steps + 1), key=lambda step: abs(step - steps // 2))
    inside = next((step for step in outwards if is_mixed(step)), None)
    if inside is None:
        return None
    first = bisect.bisect_left(range(inside), True, lo=1, key=is_mixed)
    behind = bisect.bisect_left(range(steps + 1), True, lo=inside, key=lambda step: not is_mixed(step))
    return first + (behind - first) // 2


def _every_step(scenario: Scenario, one_step: Callable[[int, Path], tuple[bool, list[str]]]) -> list[str]:
    """Run ``one_step`` at every step and return what it found, naming the step."""
    findings = _findings_per_step(scenario, one_step)
    return [f"step {step}: {finding}" for step, found in findings.items() for finding in found]


def _findings_per_step(
    scenario: Scenario, one_step: Callable[[int, Path], tuple[bool, list[str]]]
) -> dict[int, list[str]]:
    """Run ``one_step`` for every step the operation takes and once undisturbed.

    The undisturbed run comes first and tells how many steps there are; one more
    is tried, because an operation may take a step more or less from run to run.
    The folders
    are gone afterwards: there is one per step, each with a whole repository.
    """
    with tempfile.TemporaryDirectory(dir=scenario.scratch) as name:
        scratch = Path(name)
        folder = _fresh(scratch / "undisturbed")
        reached, findings = one_step(_MOST_STEPS, folder)
        assert not reached, f"the operation takes {_MOST_STEPS} steps or more"
        steps = _steps_taken(folder)
        assert steps > 0, "the operation was never disturbed"
        results = _fresh(scratch / "results")

        def worker(first: int) -> None:
            for step in range(first, steps + 2, _WORKERS):
                outcome = one_step(step, _fresh(scratch / f"worker-{first}"))
                (results / str(step)).write_text(json.dumps(outcome), encoding="utf-8")

        context = multiprocessing.get_context("fork")
        workers = [context.Process(target=worker, args=(first,)) for first in range(1, min(_WORKERS, steps + 1) + 1)]
        for process in workers:
            process.start()
        for process in workers:
            process.join()
        assert not any(process.exitcode for process in workers)
        outcomes = {
            step: json.loads((results / str(step)).read_text(encoding="utf-8")) for step in range(1, steps + 2)
        }

    reached_steps = [step for step, (reached, _) in outcomes.items() if reached]
    assert reached_steps == list(range(1, len(reached_steps) + 1)), f"only steps {reached_steps} were reached"
    return {**{step: found for step, (_, found) in outcomes.items()}, steps + 2: findings}


def _steps_taken(folder: Path) -> int:
    """Return how many steps the operation took that ended last in ``folder``."""
    return int((folder / "record.steps").read_text(encoding="utf-8"))


def _write_stub(folder: Path) -> None:
    """Put the git that can refuse into ``folder``, forwarding to the real one."""
    folder.mkdir(exist_ok=True)
    stub = folder / "git"
    stub.write_text(_STUB.replace("{git}", str(shutil.which("git"))), encoding="utf-8")
    stub.chmod(0o755)


def _fresh(folder: Path) -> Path:
    """Return ``folder``, empty."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    return folder


def _copy_to(template: Path, target: Path) -> Path:
    """Copy the prepared game folder and return the copy.

    Recorded contents are shared instead of copied: git never changes one, it
    only adds new ones. The sample scripts git puts into every repository are
    left out.
    """
    recorded = f"{template / '.git' / 'objects'}{os.sep}"

    def copy_file(source: str, copy: str) -> None:
        if source.startswith(recorded):
            os.link(source, copy)
        else:
            shutil.copy2(source, copy)

    ignored = shutil.ignore_patterns("*.sample")
    return shutil.copytree(template, target, symlinks=True, copy_function=copy_file, ignore=ignored)


def _copied(scenario: Scenario, name: str) -> Path:
    """Return a copy of the prepared game folder for an undisturbed run."""
    return _copy_to(scenario.template, _fresh(scenario.scratch / name) / "game")

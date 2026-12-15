"""The program behind :class:`blackbox.stub_git.InterruptingGit`.

It runs in place of git for every call sptmod makes, so it imports as little
as possible. A call that can change the repository or the index is a step of
the operation. Steps are counted, and the one the order names is held or
refused; everything else becomes the real git at once.
"""

import fcntl
import os
import subprocess
import sys
import time

ORDER = "order"
TAKEN = "taken"
STEPS = "steps"
REACHED = "reached"
RELEASED = "released"
HOLD_BEFORE = "hold-before"
HOLD_AFTER = "hold-after"
REFUSE = "refuse"
COUNT = "count"

# Every other subcommand is a step, so that a call nobody thought of is
# interrupted rather than overlooked.
READ_ONLY = frozenset(
    {
        "annotate", "blame", "cat-file", "check-attr", "check-ignore", "check-mailmap",
        "check-ref-format", "config", "count-objects", "describe", "diff", "diff-files",
        "diff-index", "diff-tree", "for-each-ref", "fsck", "grep", "help", "interpret-trailers",
        "log", "ls-files", "ls-remote", "ls-tree", "merge-base", "merge-tree", "name-rev",
        "rev-list", "rev-parse", "shortlog", "show", "show-branch", "show-ref", "status",
        "stripspace", "var", "verify-commit", "version", "whatchanged",
    }
)
_OPTIONS_WITH_VALUE = ("-C", "-c", "--git-dir", "--work-tree", "--namespace")
_LIFETIME_SECONDS = 600
_POLL_SECONDS = 0.005


def run(directory: str, real: str) -> None:
    """Be git: run ``real`` with the arguments of this process, unless the order says otherwise."""
    arguments = sys.argv[1:]
    subcommand = _subcommand(arguments)
    action = "" if not subcommand or subcommand in READ_ONLY else _next_step(directory, subcommand)
    if action == REFUSE:
        _write(directory, REACHED, "0")
        print("fatal: refused by the scenario", file=sys.stderr)
        raise SystemExit(128)
    if action == HOLD_AFTER:
        exit_code = subprocess.run([real, *arguments], check=False).returncode
        _hold(directory, exit_code)
        raise SystemExit(exit_code)
    if action == HOLD_BEFORE:
        _hold(directory, 0)
    os.execv(real, ["git", *arguments])


def _subcommand(arguments: list[str]) -> str:
    """Return the git subcommand, or nothing for a call such as ``git --version``."""
    rest = list(arguments)
    while rest and rest[0].startswith("-"):
        rest = rest[2:] if rest[0] in _OPTIONS_WITH_VALUE else rest[1:]
    return rest[0] if rest else ""


def _next_step(directory: str, subcommand: str) -> str:
    """Count one more step and return what the order wants done with it."""
    with open(os.path.join(directory, STEPS), "a+", encoding="utf-8") as steps:
        fcntl.flock(steps, fcntl.LOCK_EX)
        steps.seek(0)
        number = len(steps.readlines()) + 1
        steps.write(f"{subcommand}\n")
        steps.flush()
        order = os.path.join(directory, ORDER)
        try:
            with open(order, encoding="utf-8") as text:
                action, wanted = text.read().split()
        except FileNotFoundError:
            return ""
        if action == COUNT or int(wanted) != number:
            return ""
        os.rename(order, os.path.join(directory, TAKEN))
        return action


def _hold(directory: str, exit_code: int) -> None:
    """Announce the moment and wait until the scenario lets the call go on."""
    _write(directory, REACHED, str(exit_code))
    deadline = time.monotonic() + _LIFETIME_SECONDS
    while not os.path.exists(os.path.join(directory, RELEASED)):
        if time.monotonic() > deadline:
            raise SystemExit("a crashed test run left this call behind")
        time.sleep(_POLL_SECONDS)


def _write(directory: str, name: str, text: str) -> None:
    """Create a file in one step, so that nobody reads half of it."""
    unfinished = os.path.join(directory, f"{name}.part")
    with open(unfinished, "w", encoding="utf-8") as target:
        target.write(text)
    os.rename(unfinished, os.path.join(directory, name))

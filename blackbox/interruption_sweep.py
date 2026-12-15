"""Interrupting an operation at every step it takes.

A :class:`Trial` is one fresh game with the operation to interrupt. A
:class:`Sweep` runs the operation once undisturbed to learn its steps, and
then once per step on a new trial, several at a time. What went wrong is
collected, so that one failure names every step that broke the contract.
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from typing import Protocol

from blackbox.driver import RpcResult, RunningCall
from blackbox.stub_git import InterruptingGit

_AT_ONCE = 4


class Trial(Protocol):
    """One game of its own and the operation that is to be interrupted on it."""

    @property
    def git(self) -> InterruptingGit:
        """The git the operation uses."""
        raise NotImplementedError

    def start(self) -> RunningCall[RpcResult]:
        """Start the operation."""
        raise NotImplementedError

    def require_complete(self, result: RpcResult) -> None:
        """Make sure an undisturbed operation did all it should, or raise a HarnessError."""
        raise NotImplementedError

    def assert_recovered(self, result: RpcResult | None) -> None:
        """Assert the contract after the interruption; ``result`` is None after a kill."""
        raise NotImplementedError

    def close(self) -> None:
        """End what still runs and delete the game."""
        raise NotImplementedError


class Sweep:
    """Every way to interrupt one operation between its steps.

    Args:
        create: Returns a new trial on every call, also from several threads.
        known_steps: Where the steps of operations are remembered for the run.
        name: The name of the operation in there.
    """

    def __init__(self, create: Callable[[], Trial], known_steps: dict[str, list[str]], name: str) -> None:
        """Prepare the sweep; nothing runs yet."""
        self._create = create
        self._known_steps = known_steps
        self._name = name

    def steps(self) -> list[str]:
        """Return the subcommands of the steps an undisturbed run takes.

        Raises:
            HarnessError: there are none, or the undisturbed run failed.
        """
        if self._name not in self._known_steps:
            with closing(self._create()) as trial:
                trial.git.count_steps()
                result = trial.start().wait()
                steps = trial.git.steps()
                trial.require_complete(result)
            self._known_steps[self._name] = steps
        return self._known_steps[self._name]

    def kill_before_every_step(self) -> None:
        """Kill the operation before each step and assert the contract for all of them."""
        self._for_every_step("killed before", lambda step: self._kill(step, after=False))

    def kill_after_the_last_step(self) -> None:
        """Kill the operation once git has finished the last step, and assert the contract."""
        self._kill(len(self.steps()), after=True)

    def refuse_every_step(self) -> None:
        """Let each step fail in turn and assert the contract for all of them."""
        self._for_every_step("refused", self._refuse)

    def _kill(self, step: int, *, after: bool) -> None:
        with closing(self._create()) as trial:
            if after:
                trial.git.hold_after(step)
            else:
                trial.git.hold_before(step)
            call = trial.start()
            trial.git.wait_until_held(call.process)
            call.kill()
            trial.assert_recovered(None)

    def _refuse(self, step: int) -> None:
        with closing(self._create()) as trial:
            trial.git.refuse(step)
            result = trial.start().wait()
            trial.git.require_reached()
            trial.assert_recovered(result)

    def _for_every_step(self, interruption: str, attempt: Callable[[int], None]) -> None:
        steps = self.steps()
        with ThreadPoolExecutor(_AT_ONCE) as pool:
            outcomes = list(pool.map(partial(_violation, attempt), range(1, len(steps) + 1)))
        violations = [
            f"{interruption} step {number} of {len(steps)} ({subcommand}): {violation}"
            for number, (subcommand, violation) in enumerate(zip(steps, outcomes, strict=True), start=1)
            if violation
        ]
        assert not violations, "\n".join([f"{self._name}: {len(violations)} of {len(steps)} steps", *violations])


def _violation(attempt: Callable[[int], None], step: int) -> str:
    """Return what ``attempt`` asserts in vain, or nothing; any other error passes through."""
    try:
        attempt(step)
    except AssertionError as error:
        return str(error) or "the contract is violated"
    return ""

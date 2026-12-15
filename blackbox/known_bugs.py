"""Markers for scenarios that assert correct behaviour a known bug breaks.

All markers are strict, so the scenario fails as soon as the bug is fixed and
the marker has to go, and all accept only an ``AssertionError``, so a broken
arrangement is never taken for the bug.
"""

import pytest

_BEAD_PREFIX = "spt-mod-manager-"


def known_bug(bead: str, symptom: str) -> pytest.MarkDecorator:
    """Return the marker of a scenario that fails because of bug ``bead``.

    Args:
        bead: The bead without its project prefix, for example ``"j1t"``.
        symptom: What the scenario observes instead of the correct behaviour.
    """
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=f"{_BEAD_PREFIX}{bead}: {symptom}")


def known_packaged_bug(bead: str, symptom: str) -> pytest.MarkDecorator:
    """Return the marker of a scenario that fails in the packaged build only.

    From source the scenario has to pass. ``conftest`` records on the pytest
    configuration whether the binary under test is packaged.
    """
    return pytest.mark.xfail(
        "config.option.sptmod_packaged",
        strict=True,
        raises=AssertionError,
        reason=f"{_BEAD_PREFIX}{bead}: {symptom}",
    )


def known_source_bug(bead: str, symptom: str) -> pytest.MarkDecorator:
    """Return the marker of a scenario that fails from source but not in the packaged build.

    That happens where another bug of the packaged build hides this one.
    """
    return pytest.mark.xfail(
        "not config.option.sptmod_packaged",
        strict=True,
        raises=AssertionError,
        reason=f"{_BEAD_PREFIX}{bead}: {symptom}",
    )

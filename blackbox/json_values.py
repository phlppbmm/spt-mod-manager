"""Typed access to parsed JSON documents."""

from blackbox.errors import HarnessError

type Json = str | int | float | bool | None | list[Json] | dict[str, Json]


def as_object(value: Json) -> dict[str, Json]:
    """Return ``value`` as a JSON object.

    Raises:
        HarnessError: ``value`` is something else.
    """
    if not isinstance(value, dict):
        raise HarnessError(f"expected a JSON object, got {value!r}")
    return value


def as_list(value: Json) -> list[Json]:
    """Return ``value`` as a JSON array.

    Raises:
        HarnessError: ``value`` is something else.
    """
    if not isinstance(value, list):
        raise HarnessError(f"expected a JSON array, got {value!r}")
    return value


def as_text(value: Json) -> str:
    """Return ``value`` as a string.

    Raises:
        HarnessError: ``value`` is something else.
    """
    if not isinstance(value, str):
        raise HarnessError(f"expected a string, got {value!r}")
    return value

"""The exception telling a broken test setup from a failed expectation."""


class HarnessError(Exception):
    """The scenario could not be set up or driven, so it proves nothing.

    Deliberately no ``AssertionError``: scenarios exposing a known bug are
    marked ``xfail(raises=AssertionError)``, and a broken arrangement must
    never pass as that bug.
    """

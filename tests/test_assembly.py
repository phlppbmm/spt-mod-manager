"""What ``read_assembly`` finds in a DLL, and that no DLL makes it fail.

The DLLs of a mod folder come from anywhere: other mod loaders, half finished
downloads, files that are no DLL at all. Whatever is in them, the answer is at
worst that nothing was found.
"""

import struct
from pathlib import Path

import pytest

from assembly_builder import attribute, client_dll, ranged_dll, server_dll
from pe_builder import build_synthetic_exe
from sptmod.core.assembly import MAX_ASSEMBLY_BYTES, Assembly, Plugin, read_assembly

LONG_IDENTIFIER = "com.acme." + "long" * 30


def _read(folder: Path, content: bytes) -> Assembly:
    """Write ``content`` as a DLL and read it."""
    file = folder / "Some.dll"
    file.write_bytes(content)
    return read_assembly(file)


def test_a_client_dll_names_its_plugin_and_not_the_one_it_needs(tmp_path: Path) -> None:
    """Of all attributes only the one with identifier, name and version counts.

    The attribute naming a dependency starts the same way, and taking it would
    link a mod to the library it uses.
    """
    found = _read(tmp_path, client_dll("com.acme.cool", "Cool Mod", "6.0.2.0"))

    assert found.plugins == [Plugin("com.acme.cool", "Cool Mod", "6.0.2.0")]


def test_a_dll_with_two_plugins_names_both_once(tmp_path: Path) -> None:
    """Several plugins in one file are all reported, in order, a repeated one once."""
    first, second = client_dll("com.acme.one", "One", "1.0.0"), client_dll("com.acme.two", "Two", "2.0.0")

    found = _read(tmp_path, first + second + first)

    assert [plugin.guid for plugin in found.plugins] == ["com.acme.one", "com.acme.two"]


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param(("com.acme.cool", "Cool Mod"), id="two-strings"),
        pytest.param(("com.acme.cool", "Cool Mod", "latest"), id="no-version"),
        pytest.param(("com.acme.cool", "", "1.0.0"), id="empty-name"),
        pytest.param(("com.acme.cool", "Cool\nMod", "1.0.0"), id="line-break"),
    ],
)
def test_an_attribute_of_another_kind_is_no_plugin(tmp_path: Path, arguments: tuple[str, ...]) -> None:
    """Attributes that merely resemble a plugin's are passed over."""
    assert _read(tmp_path, b"MZ" + attribute(*arguments)) == Assembly()


def test_strings_that_are_no_utf_8_are_no_plugin(tmp_path: Path) -> None:
    """Bytes that happen to look like an attribute but hold no text are passed over."""
    assert _read(tmp_path, b"MZ\x01\x00\x03a\xffb\x03abc\x051.0.0") == Assembly()


def test_a_server_dll_yields_the_identifiers_it_keeps_or_returns(tmp_path: Path) -> None:
    """A literal stored in a field or returned counts, one handed to a method does not.

    The latter is how a mod asks for another one. Literals of another form,
    such as a sentence or a version, are no identifiers. A long one has a two-byte length.
    """
    content = server_dll(
        stored=["com.acme.server", "Loaded the mod.", "1.2.3"],
        returned=[LONG_IDENTIFIER, "plain"],
        passed_on=["com.needed.library"],
    )

    assert _read(tmp_path, content) == Assembly(literals={"com.acme.server", LONG_IDENTIFIER})


@pytest.mark.parametrize(("length", "is_found"), [(255, True), (257, False)], ids=["long", "too-long"])
def test_a_literal_longer_than_any_identifier_is_ignored(tmp_path: Path, length: int, is_found: bool) -> None:
    """Code can refer to one long text thousands of times, which is why such a text is not looked at."""
    literal = "com.".ljust(length, "x")

    assert _read(tmp_path, server_dll(stored=[literal])).literals == ({literal} if is_found else set())


def test_a_literal_used_over_and_over_is_found_once(tmp_path: Path) -> None:
    """A large DLL full of references to the same literal is read within the time limit of a test."""
    content = server_dll(stored=["com.acme.server"])
    use = content[5:15]

    assert _read(tmp_path, use * 100_000 + content) == Assembly(literals={"com.acme.server"})


def test_a_token_pointing_nowhere_yields_nothing(tmp_path: Path) -> None:
    """Code can look like a use of a literal by chance; its token then leads anywhere.

    One leads behind the stream, one to a length no literal has.
    """
    content = server_dll(stored=["com.acme.server"])
    stray = b"\x72\xff\xff\x00\x70\x2a" + b"\x72\x01\x00\x00\x70\x2a"
    oversized = content.replace(b"\x1fc\0o\0m\0", b"\xdfc\0o\0m\0")

    assert oversized != content
    assert _read(tmp_path, stray + oversized) == Assembly()


@pytest.mark.parametrize("is_large", [False, True], ids=["small", "large"])
@pytest.mark.parametrize("declared", ["~4.1.3", ">=4.0.0 <6.0.0", "4.1.x || 5.0.x", "5.0", "5.0.0"])
def test_a_server_dll_names_the_spt_versions_it_is_for(tmp_path: Path, declared: str, is_large: bool) -> None:
    """The range is the one of the property SptVersion, however it is written.

    The version of the mod is stored the same way and must not be taken for
    it, also when the range is a single version.
    """
    assert _read(tmp_path, ranged_dll(declared, is_large=is_large)).spt_ranges == {declared}


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(ranged_dll("~4.1.3", field="FikaVersion"), id="range-of-something-else"),
        pytest.param(ranged_dll(""), id="empty-range"),
        pytest.param(server_dll(stored=["~4.1.3"]), id="plain-text"),
    ],
)
def test_a_dll_not_saying_its_spt_versions_names_none(tmp_path: Path, content: bytes) -> None:
    """A range that is not the one for SPT is not reported, because a mod could be refused for it."""
    assert _read(tmp_path, content).spt_ranges == set()


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"this is no DLL", id="text"),
        pytest.param(build_synthetic_exe("1.0.0"), id="native"),
        pytest.param(b"BSJB", id="metadata-without-anything"),
        pytest.param(b"BSJB" + struct.pack("<HHII", 1, 1, 0, 0xFFFFFFF0), id="endless-version"),
        pytest.param(b"BSJB" + struct.pack("<HHIIHH", 1, 1, 0, 0, 0, 0), id="no-streams"),
        pytest.param(b"BSJB" + struct.pack("<HHIIHHII", 1, 1, 0, 0, 0, 1, 0, 0) + b"#US", id="unfinished-stream-name"),
    ],
)
def test_a_file_that_is_no_assembly_yields_nothing(tmp_path: Path, content: bytes) -> None:
    """Whatever lies there under the name of a DLL is read without an error."""
    assert _read(tmp_path, content) == Assembly()


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(client_dll("com.acme.cool"), id="client"),
        pytest.param(server_dll(stored=["com.acme.server"], returned=[LONG_IDENTIFIER]), id="server"),
        pytest.param(ranged_dll("~4.1.3"), id="server-with-range"),
    ],
)
def test_a_damaged_dll_never_fails(tmp_path: Path, content: bytes) -> None:
    """A DLL cut off at any byte, or with any byte overwritten, is still read.

    A file that is cut off never names a plugin the whole one does not have.
    """
    whole = _read(tmp_path, content)
    for length in range(len(content)):
        assert set(_read(tmp_path, content[:length]).plugins) <= set(whole.plugins)
    for position in range(len(content)):
        _read(tmp_path, content[:position] + b"\xff" + content[position + 1 :])


def test_an_unreadable_dll_yields_nothing(tmp_path: Path) -> None:
    """A file that is not there, a folder in its place and a closed file are no errors."""
    closed = tmp_path / "Closed.dll"
    closed.write_bytes(client_dll("com.acme.cool"))
    closed.chmod(0)

    assert [read_assembly(file) for file in (tmp_path / "Missing.dll", tmp_path, closed)] == [Assembly()] * 3


@pytest.mark.parametrize(("extra", "is_read"), [(0, True), (1, False)], ids=["at-the-limit", "above-the-limit"])
def test_a_huge_file_is_not_looked_into(tmp_path: Path, extra: int, is_read: bool) -> None:
    """Only a file up to the size limit is searched.

    The rest of the file is a hole, so it takes no room on the disk.
    """
    file = tmp_path / "Huge.dll"
    with file.open("wb") as stream:
        stream.write(client_dll("com.acme.cool"))
        stream.truncate(MAX_ASSEMBLY_BYTES + extra)

    assert bool(read_assembly(file).plugins) == is_read

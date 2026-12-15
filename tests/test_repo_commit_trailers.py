"""Tests for Repo.commit trailer handling and Repo.log trailer parsing/filtering."""

from pathlib import Path

import pytest

from sptmod.core.errors import GitError
from sptmod.core.repo import Repo

FULL_TRAILERS = {
    "Mod": "SAIN",
    "Mod-Version": "3.2.1",
    "Mod-Type": "hybrid",
    "Mod-Author": "Solarint",
    "Mod-SPT": "~4.1.0",
    "Mod-Source": "https://example.invalid/SAIN-3.2.1.7z",
    "Mod-Forge-Id": "1234",
    "Mod-Forge-Version-Id": "56789",
    "Mod-Guid": "",
    "Mod-State": "installed",
}


def _add_mod_file(repo: Repo, name: str = "SAIN") -> Path:
    """Create test mod DLL and return relative path to it.

    Creates repo.path/SPT/user/mods/<name>/plugin.dll with content b"content".
    Returns Path("SPT/user/mods/<name>/plugin.dll") for use in repo.commit(paths=).
    """
    mod_dir = repo.path / "SPT" / "user" / "mods" / name
    mod_dir.mkdir(parents=True)
    (mod_dir / "plugin.dll").write_bytes(b"content")
    return Path("SPT/user/mods") / name / "plugin.dll"


def test_commit_returns_a_real_git_hash(initialized_repo: Repo) -> None:
    """Repo.commit() returns a non-empty hexadecimal commit hash."""
    _add_mod_file(initialized_repo)

    commit_hash = initialized_repo.commit("mod: SAIN 3.2.1", trailers=FULL_TRAILERS)

    assert len(commit_hash) >= 7
    assert all(c in "0123456789abcdef" for c in commit_hash)


def test_commit_trailers_roundtrip_through_log(initialized_repo: Repo) -> None:
    """Repo.commit and Repo.log preserve trailers identically in roundtrip.

    Commits FULL_TRAILERS dict (10 mod-related trailers). Calls Repo.log() and
    verifies commits[0].trailers == FULL_TRAILERS exactly.
    """
    _add_mod_file(initialized_repo)
    initialized_repo.commit("mod: SAIN 3.2.1", trailers=FULL_TRAILERS)

    commits = initialized_repo.log()

    assert len(commits) == 1
    assert commits[0].trailers == FULL_TRAILERS


def test_commit_subject_is_preserved(initialized_repo: Repo) -> None:
    """Repo.log returns exact commit subject line without modification.

    Commits subject "mod: SAIN 3.2.1". Calls Repo.log(). Verifies
    commits[0].subject == "mod: SAIN 3.2.1" exactly.
    """
    _add_mod_file(initialized_repo)
    initialized_repo.commit("mod: SAIN 3.2.1", trailers=FULL_TRAILERS)

    commits = initialized_repo.log()

    assert len(commits) == 1
    assert commits[0].subject == "mod: SAIN 3.2.1"


def test_log_is_newest_first(initialized_repo: Repo) -> None:
    """Repo.log returns commits in reverse chronological order (newest first).

    Commits First (first_hash), then Second (second_hash). Calls Repo.log().
    Verifies len(commits) == 2, commits[0].hash == second_hash,
    commits[1].hash == first_hash.
    """
    path1 = _add_mod_file(initialized_repo, "First")
    first_hash = initialized_repo.commit("mod: First 1.0.0", trailers={**FULL_TRAILERS, "Mod": "First"}, paths=[path1])
    path2 = _add_mod_file(initialized_repo, "Second")
    second_hash = initialized_repo.commit(
        "mod: Second 1.0.0", trailers={**FULL_TRAILERS, "Mod": "Second"}, paths=[path2]
    )

    commits = initialized_repo.log()

    assert len(commits) == 2
    assert commits[0].hash == second_hash
    assert commits[1].hash == first_hash


def test_log_trailer_filter_matches_case_insensitively(initialized_repo: Repo) -> None:
    """Repo.log trailer_filter matches trailer values case-insensitively.

    Commits FULL_TRAILERS (Mod="SAIN", Mod-Type="hybrid"). Calls Repo.log(
    trailer_filter={"Mod": "sain", "Mod-Type": "HYBRID"}). Returns one commit
    with trailers["Mod"] == "SAIN" (original casing, case-insensitive match).
    """
    _add_mod_file(initialized_repo)
    initialized_repo.commit("mod: SAIN 3.2.1", trailers=FULL_TRAILERS)

    commits = initialized_repo.log(trailer_filter={"Mod": "sain", "Mod-Type": "HYBRID"})

    assert len(commits) == 1
    assert commits[0].trailers["Mod"] == "SAIN"


def test_log_trailer_filter_ands_conditions(initialized_repo: Repo) -> None:
    """Repo.log trailer_filter requires all conditions to match (AND logic).

    Commits First (Mod-Type="server") and Second (Mod-Type="client").
    Calls Repo.log(trailer_filter={"Mod": "Second", "Mod-Type": "client"}).
    Returns exactly one commit (Second), not both, proving both conditions required.
    """
    path1 = _add_mod_file(initialized_repo, "First")
    initialized_repo.commit(
        "mod: First 1.0.0",
        trailers={**FULL_TRAILERS, "Mod": "First", "Mod-Type": "server"},
        paths=[path1],
    )
    path2 = _add_mod_file(initialized_repo, "Second")
    initialized_repo.commit(
        "mod: Second 1.0.0",
        trailers={**FULL_TRAILERS, "Mod": "Second", "Mod-Type": "client"},
        paths=[path2],
    )

    commits = initialized_repo.log(trailer_filter={"Mod": "Second", "Mod-Type": "client"})

    assert len(commits) == 1
    assert commits[0].trailers["Mod"] == "Second"


def test_log_trailer_filter_excludes_non_matching_commits(
    initialized_repo: Repo,
) -> None:
    """Repo.log returns empty list when trailer_filter matches no commits.

    Commits First (Mod="First"). Calls Repo.log(trailer_filter={"Mod": "Second"}).
    Returns [] (empty), as no commit has Mod="Second".
    """
    path1 = _add_mod_file(initialized_repo, "First")
    initialized_repo.commit(
        "mod: First 1.0.0",
        trailers={**FULL_TRAILERS, "Mod": "First", "Mod-Type": "server"},
        paths=[path1],
    )

    commits = initialized_repo.log(trailer_filter={"Mod": "Second"})

    assert commits == []


def test_commit_with_explicit_paths_only_stages_those_paths(
    initialized_repo: Repo,
) -> None:
    """Repo.commit() with paths parameter commits only those files."""
    path = _add_mod_file(initialized_repo, "OnlyThis")
    unrelated = Path("SPT/user/profiles/abc.json")
    (initialized_repo.path / unrelated).write_text('{"changed": true}', encoding="utf-8")

    commit_hash = initialized_repo.commit("mod: OnlyThis 1.0.0", paths=[path])

    files = {mod_file.path for mod_file in initialized_repo.show_files(commit_hash)}
    assert files == {path}
    # The unrelated whitelisted file must not have been staged or committed
    # as a side effect: it stays untracked.
    assert unrelated in initialized_repo.status().untracked


def test_commit_with_nothing_to_commit_raises_git_error(initialized_repo: Repo) -> None:
    """Repo.commit raises GitError when paths=[] (nothing to commit).

    Calls initialized_repo.commit("mod: nothing here", paths=[]). Must raise
    GitError (no files staged, nothing to commit).
    """
    with pytest.raises(GitError):
        initialized_repo.commit("mod: nothing here", paths=[])


@pytest.mark.parametrize(
    "bad_value",
    [
        pytest.param("user\nMod-State: installed", id="newline-smuggles-a-second-trailer"),
        pytest.param("user\rinjected", id="carriage-return-smuggles-a-second-line"),
    ],
)
def test_commit_rejects_trailer_values_containing_newlines(initialized_repo: Repo, bad_value: str) -> None:
    """A trailer value carrying a line break is refused and writes no commit.

    Stages a mod file and commits with a ``Mod-Author`` value that contains a
    line break; asserts a GitError and that the repository history stays empty.
    Reason: a line break would let a caller smuggle further trailers (such as
    ``Mod-State: installed``) into the commit message, so the guard must reject
    the whole commit rather than write a partially attacker-controlled one.
    """
    _add_mod_file(initialized_repo)

    with pytest.raises(GitError):
        initialized_repo.commit("mod: SAIN 3.2.1", trailers={"Mod-Author": bad_value})

    assert initialized_repo.log() == []


def test_commit_raises_git_error_when_git_itself_refuses_the_commit(
    initialized_repo: Repo,
) -> None:
    """A commit git cannot store fails with git's own reason and records nothing.

    Distinct from the ``paths=[]`` and trailer-newline guards: here the folder
    git keeps its data in does not take a new file. Once it does, the very same
    commit goes through, so the refusal left nothing behind that blocks it.
    """
    _add_mod_file(initialized_repo)
    storage = initialized_repo.path / ".git" / "objects"
    storage.chmod(0o555)

    try:
        with pytest.raises(GitError, match="insufficient permission"):
            initialized_repo.commit("mod: SAIN 3.2.1", trailers=FULL_TRAILERS)
    finally:
        storage.chmod(0o755)

    assert initialized_repo.log() == []
    commit_hash = initialized_repo.commit("mod: SAIN 3.2.1", trailers=FULL_TRAILERS)
    assert [commit.hash for commit in initialized_repo.log()] == [commit_hash]


def test_commit_of_unchanged_files_raises_git_error(clean_repo: Repo) -> None:
    """Recording files that are exactly as recorded is refused, and adds no step.

    An empty step would show up in the history as a change nobody made.
    """
    history = [commit.hash for commit in clean_repo.log()]

    with pytest.raises(GitError, match="nothing to commit"):
        clean_repo.commit("snapshot: again", paths=[Path("SPT/user/profiles/abc.json")])

    assert [commit.hash for commit in clean_repo.log()] == history

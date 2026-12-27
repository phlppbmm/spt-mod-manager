"""The git layer: every raw git call of sptmod lives here."""

import os
import shutil
import stat
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Final

from sptmod.core.child_environment import child_environment
from sptmod.core.durable import flush
from sptmod.core.errors import (
    GitError,
    GitMissingError,
    ModFileWriteError,
    NotAGameDirError,
)
from sptmod.core.git_settings import COMMITTER_EMAIL, COMMITTER_NAME, INHERITED_GIT_VARIABLES, SETTINGS
from sptmod.core.models import TRAILER_SPT_VERSION, CommitInfo, FileChange, ModFile, RepoStatus
from sptmod.core.records import (
    LOG_FORMAT,
    MODE_FILE,
    MODE_PROGRAM,
    MODE_SYMLINK,
    RECORD_SEPARATOR,
    RecordedChange,
    Tree,
    TreeChanges,
    TreeEntry,
    commit_message,
    ensure_recordable,
    is_readable,
    is_recordable,
    matches_filter,
    parse_log,
    reject_multiline_trailers,
)
from sptmod.core.whitelist import RUNTIME_DIR_NAMES, WHITELIST, WHITELIST_IL2CPP, WHITELIST_START, is_il2cpp_dir

if TYPE_CHECKING:
    from sptmod.core.game_dir import GameLayout


# The state of the game directory when sptmod was set up on it.
_INTRODUCTION_REF: Final = "refs/sptmod/introduction"


def gitignore_whitelist(runtime_dir_name: str, *, is_il2cpp: bool = False) -> str:
    """Return the whitelist ``.gitignore`` for a runtime directory name.

    ``runtime_dir_name`` is ``SPT_Runtime`` or ``SPT``, depending on the
    detected layout of the installation. ``is_il2cpp`` adds what only SPT 5 and
    newer has.
    """
    return (WHITELIST + (WHITELIST_IL2CPP if is_il2cpp else "")).format(runtime_dir_name=runtime_dir_name)


GIT_MISSING_MESSAGE: Final = (
    "sptmod needs Git to keep your mods safe, and it is not installed. "
    "Install it from https://git-scm.com/downloads "
    "(Windows: 'Git for Windows'; Linux: your package manager) "
    "and start sptmod again."
)


def ensure_git_available(*, recheck: bool = False) -> None:
    """Raise unless a git binary is installed and runs.

    The answer is probed once per process; ``recheck`` discards the remembered
    answer and probes again, which is how a changed ``PATH`` becomes visible.

    Raises:
        GitMissingError: no git binary is on ``PATH`` or it cannot be run.
    """
    if recheck:
        _git_runs.cache_clear()
    if not _git_runs():
        raise GitMissingError(GIT_MISSING_MESSAGE)


@lru_cache(maxsize=1)
def _git_runs() -> bool:
    """Return whether a git binary on ``PATH`` answers ``git --version``."""
    if shutil.which("git") is None:
        return False
    try:
        probe = subprocess.run(["git", "--version"], capture_output=True, env=child_environment(), check=False)
    except OSError:
        return False
    return probe.returncode == 0


# Has the last word over every .gitattributes a mod ships, so files are
# recorded and written back byte for byte.
_ATTRIBUTES: Final = "* -text -ident -filter -working-tree-encoding\n"

_CONFIG_KEY_UNSET: Final = 1
_NO_SUCH_COMMIT: Final = 1
_FILE_CHANGE_BY_STATUS: Final[dict[str, FileChange]] = {"A": "added", "D": "deleted"}


class ObjectStore:
    """The recorded contents, file lists and settings of one game directory."""

    def __init__(self, path: Path) -> None:
        """Initialize a repository handle for the given path.

        Args:
            path: The root directory of the repository.
        """
        self.path = path
        # Answers that stay true for as long as the repository exists.
        self._is_ours = False
        self._keeps_modes: bool | None = None

    def head(self) -> str:
        """Return the hash of the newest commit, empty when there is none.

        Raises:
            GitError: the repository cannot be read.
        """
        return self._commit_at("HEAD")

    def _commit_at(self, name: str) -> str:
        if not (self.path / ".git").exists():
            return ""
        result = self._run("rev-parse", "--verify", "--quiet", name)
        if result.returncode not in (0, _NO_SUCH_COMMIT):
            raise GitError(f"git rev-parse {name} failed: {_failure_detail(result)}")
        return result.stdout.strip()

    def tree(self, commit: str) -> Tree:
        """Return every file recorded in ``commit``, a commit or a tree.

        Raises:
            GitError: the commit does not exist or git failed.
        """
        tree: Tree = {}
        for line in self._git("ls-tree", "-r", "-z", commit).split("\0"):
            if not line:
                continue
            described, _, name = line.partition("\t")
            mode, _, blob = described.split(" ")
            tree[Path(name)] = TreeEntry(mode=mode, blob=blob)
        return tree

    def hash_files(self, files: Sequence[Path], *, store: bool = True) -> list[str]:
        """Return the content hashes of ``files``, given as absolute paths.

        The content is hashed byte for byte and stored in the repository unless
        ``store`` is off.

        Raises:
            GitError: a file cannot be read or stored, or git failed.
        """
        return self._git(
            "hash-object",
            *(["-w"] if store else []),
            "--no-filters",
            "--stdin-paths",
            stdin="".join(f"{file.as_posix()}\n" for file in files),
        ).split()

    def store_content(self, content: bytes) -> str:
        """Store ``content`` and return its hash.

        Raises:
            GitError: git failed.
        """
        return self._git("hash-object", "-w", "--no-filters", "--stdin", stdin=content).strip()

    def store_files(self, paths: Sequence[Path], *, store: bool = True) -> Tree:
        """Return the entries the files at ``paths`` would be recorded as.

        ``paths`` are relative to the game directory; one that is missing from
        the disk, is a folder or lies behind a link is left out of the result. With ``store`` the
        contents are stored in the repository as well.

        Raises:
            ModFileWriteError: a file cannot be read, so nothing could bring
                it back.
            GitError: a name cannot be recorded, or git failed.
        """
        modes: dict[Path, str] = {}
        links: Tree = {}
        behind: dict[Path, bool] = {}
        present: dict[Path, int] = {}
        for path in paths:
            try:
                found = (self.path / path).lstat().st_mode
            except (FileNotFoundError, NotADirectoryError):
                continue
            except PermissionError as error:
                raise _unreadable(path) from error
            if not stat.S_ISDIR(found) and not self._behind_link(path, behind):
                present[path] = found
        if not present:
            return {}
        if self._keeps_modes is None:
            self._keeps_modes = self.config_get("core.filemode") != "false"
        recorded = self.tree("HEAD") if not self._keeps_modes and self.is_complete("HEAD") else {}
        for path, found in present.items():
            ensure_recordable(path)
            if not is_readable(self.path / path):
                raise _unreadable(path)
            if stat.S_ISLNK(found):
                target = os.fsencode(os.readlink(self.path / path))
                links[path] = TreeEntry(MODE_SYMLINK, self.store_content(target))
            elif path in recorded:
                modes[path] = recorded[path].mode
            else:
                program = self._keeps_modes and found & stat.S_IXUSR
                modes[path] = MODE_PROGRAM if program else MODE_FILE
        root = self.path.absolute()
        blobs = self.hash_files([root / path for path in modes], store=store)
        return links | {path: TreeEntry(mode, blob) for (path, mode), blob in zip(modes.items(), blobs, strict=True)}

    def _behind_link(self, path: Path, known: dict[Path, bool]) -> bool:
        """Return whether a folder ``path`` lies in is a link to somewhere else.

        ``known`` remembers the answer per folder.
        """
        folder = path.parent
        if folder == Path("."):
            return False
        if folder not in known:
            known[folder] = (self.path / folder).is_symlink() or self._behind_link(folder, known)
        return known[folder]

    def write_tree(self, base: str, changes: TreeChanges) -> str:
        """Store the files of ``base`` with ``changes`` applied, returning the tree.

        ``base`` is a commit or a tree, or empty for no files at all; a path
        mapped to ``None`` is left out.

        Raises:
            GitError: a name cannot be recorded, or git failed.
        """
        for path in changes:
            ensure_recordable(path)
        index = self._fresh_index(base)
        missing = "0" * (len(base) or 40)
        self._git(
            "update-index",
            "-z",
            "--index-info",
            stdin="".join(
                f"0 {missing}\t{path.as_posix()}\0"
                if entry is None
                else f"{entry.mode} {entry.blob}\t{path.as_posix()}\0"
                # A file has to go before a folder can take its place.
                for path, entry in sorted(changes.items(), key=lambda change: change[1] is not None)
            ),
            index=index,
        )
        return self._git("write-tree", index=index).strip()

    def commit_tree(
        self,
        tree: str,
        parent: str,
        message: str,
        trailers: Mapping[str, str] | None = None,
    ) -> str:
        """Store a commit of ``tree`` on top of ``parent`` without moving to it.

        Raises:
            GitError: a trailer contains a line break, or git failed.
        """
        reject_multiline_trailers(trailers)
        return self._git(
            "commit-tree",
            tree,
            *(["-p", parent] if parent else []),
            "-F",
            "-",
            stdin=commit_message(message, trailers),
        ).strip()

    def checkout(self, tree: str, paths: Sequence[Path], directory: Path) -> None:
        """Write the files ``paths`` of ``tree`` below the empty ``directory``.

        Raises:
            GitError: a file could not be written, or git failed.
        """
        if not paths:
            return
        self._git(
            f"--work-tree={directory.absolute()}",
            "checkout-index",
            "-f",
            "-z",
            "--stdin",
            stdin="".join(f"{path.as_posix()}\0" for path in paths),
            index=self._fresh_index(tree),
        )

    def missing_contents(self, blobs: Iterable[str]) -> set[str]:
        """Return which of ``blobs`` the repository does not hold, or only an emptied file of."""
        answers = self._git("cat-file", "--batch-check", stdin="".join(f"{blob}\n" for blob in blobs))
        return {answer.split()[0] for answer in answers.splitlines() if answer.endswith(" missing")}

    def is_complete(self, state: str) -> bool:
        """Return whether the list of files of ``state``, a commit or a tree, can be read completely."""
        return bool(state) and self._run("ls-tree", "-r", state).returncode == 0

    def index_tree(self) -> str:
        """Store the files the index lists as a tree and return it, empty when that fails."""
        tree = self._run("write-tree").stdout.strip()
        return tree if self.is_complete(tree) else ""

    def scratch_dir(self) -> Path:
        """Return the folder inside the repository for unfinished work."""
        scratch = self.path.absolute() / ".git" / "sptmod"
        scratch.mkdir(exist_ok=True)
        return scratch

    def modified(self) -> list[Path]:
        """Return the recorded files that changed, as :meth:`status` reports them.

        Raises:
            GitError: git failed.
        """
        output = self._git(
            "status",
            "--porcelain",
            "--untracked-files=no",
            "--ignore-submodules=all",
            "--no-renames",
            "-z",
        )
        return [Path(entry[3:]) for entry in output.split("\0") if entry]

    def config_get(self, key: str) -> str | None:
        """Return the local git config value of ``key``, or ``None`` if unset.

        Args:
            key: The config key in ``section.name`` form.

        Raises:
            GitError: git failed for a reason other than the key being unset.
        """
        result = self._run("config", "--local", "--get", key)
        if result.returncode == _CONFIG_KEY_UNSET:
            return None
        if result.returncode != 0:
            raise GitError(f"git config --get {key} failed: {_failure_detail(result)}")
        return result.stdout.strip()

    def config_set(self, key: str, value: str) -> None:
        """Set the local git config ``key`` to ``value``.

        Args:
            key: The config key in ``section.name`` form.
            value: The value to store; replaces an existing one.

        Raises:
            GitError: git failed.
        """
        self._git("config", "--local", key, value)

    def is_ours(self) -> bool:
        """Return whether sptmod created this repository."""
        if not (self.path / ".git" / "HEAD").is_file():
            return False
        self._is_ours = (
            self._is_ours
            or self._run("config", "--local", "--get", "user.email").stdout.strip() == COMMITTER_EMAIL
            or bool(self._run("log", f"--format=%(trailers:key={TRAILER_SPT_VERSION})").stdout.strip())
        )
        return self._is_ours

    def is_unused(self) -> bool:
        """Return whether the repository was created and nothing else happened to it.

        Raises:
            GitError: git failed.
        """
        git_dir = self.path / ".git"
        if not git_dir.is_dir():
            return False
        if not (git_dir / "HEAD").is_file():
            return not any(file.is_file() for file in (git_dir / "objects").rglob("*"))
        return not any(self._git(*question) for question in (("for-each-ref",), ("ls-files", "--stage"), ("remote",)))

    def introduction(self) -> CommitInfo | None:
        """Return the commit of the state at setup, or ``None`` when there is none.

        Raises:
            GitError: the repository cannot be read.
        """
        return next(iter(self._history("-1", _INTRODUCTION_REF, at=_INTRODUCTION_REF)), None)

    def _history(self, *args: str, at: str = "HEAD") -> list[CommitInfo]:
        """Return the commits ``git log`` lists, none when there is no commit ``at``."""
        if not (self.path / ".git").exists():
            return []
        result = self._run("log", f"--format={LOG_FORMAT}", *args)
        if result.returncode != 0 and self._commit_at(at):
            raise GitError(f"git log failed: {_failure_detail(result)}")
        return parse_log(result.stdout)

    def keep_introduction(self, commit: str) -> None:
        """Remember ``commit`` as the state the game directory had at setup.

        Raises:
            ModFileWriteError: the disk does not take what was recorded.
            GitError: git failed.
        """
        self._flush()
        self._git("update-ref", _INTRODUCTION_REF, commit)

    def _flush(self) -> None:
        try:
            flush(self.path)
        except OSError as error:
            raise ModFileWriteError(
                f"The disk of the game folder does not save what is written: {error.strerror}. "
                f"Make sure it has space left and works, then try again."
            ) from error

    def _fresh_index(self, base: str) -> Path:
        """Return a separate index holding the files of ``base``."""
        index = self.scratch_dir() / "index"
        index.unlink(missing_ok=True)
        index.with_name("index.lock").unlink(missing_ok=True)
        self._git("read-tree", base or "--empty", index=index)
        return index

    def _git(self, *args: str, stdin: str | bytes = b"", index: Path | None = None) -> str:
        """Run a git command and return stdout, or raise GitError on failure.

        Args:
            *args: Git command arguments.
            stdin: Standard input for the command (optional).
            index: Index file to use instead of the repository's own (optional).

        Returns:
            The stdout output.

        Raises:
            GitError: The command failed (non-zero exit code).
        """
        result = self._run(*args, stdin=stdin, index=index)
        if result.returncode != 0:
            raise GitError(f"git {' '.join(args)} failed: {_failure_detail(result)}")
        return result.stdout

    def _run(
        self, *args: str, stdin: str | bytes = b"", index: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run a git command in this repository and return the result.

        Bytes go through unchanged in both directions, so line endings survive
        on every platform and an undecodable name comes back as it was.

        Args:
            *args: Git command arguments.
            stdin: Standard input for the command (optional).
            index: Index file to use instead of the repository's own (optional).

        Returns:
            The completed process result (does not raise on non-zero exit).

        Raises:
            GitMissingError: git is not installed.
        """
        ensure_git_available()
        root = self.path.absolute()
        environment = {
            name: value
            for name, value in child_environment().items()
            if not name.upper().startswith("GIT_") or name in INHERITED_GIT_VARIABLES
        }
        environment["GIT_OPTIONAL_LOCKS"] = "0"
        if index is not None:
            environment["GIT_INDEX_FILE"] = str(index)
        result = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                f"--git-dir={root / '.git'}",
                f"--work-tree={root}",
                *(part for setting in SETTINGS for part in ("-c", setting)),
                *args,
            ],
            input=_encoded(stdin) if isinstance(stdin, str) else stdin,
            capture_output=True,
            env=environment,
            check=False,
        )
        return subprocess.CompletedProcess(
            result.args,
            result.returncode,
            _decoded(result.stdout),
            _decoded(result.stderr),
        )


class Repo(ObjectStore):
    """A game directory tracked as a git repository."""

    @classmethod
    def init(cls, layout: "GameLayout") -> "Repo":
        """Create a repository in ``layout.root`` with the whitelist ``.gitignore``.

        Writes the whitelist for the detected runtime directory and sets a local
        committer identity so operations do not depend on the global git config.
        The repository has no commit yet; the initial commit is made through
        :meth:`commit`.

        Raises:
            NotAGameDirError: ``layout.root`` is no directory.
            GitError: the directory is already a repository or git failed.
        """
        path = layout.root
        if not path.is_dir():
            raise NotAGameDirError(f"{path} is not a directory")
        if (path / ".git").exists():
            raise GitError(f"{path} is already a git repository")

        repo = cls(path)
        repo.configure(layout)
        return repo

    def configure(self, layout: "GameLayout") -> None:
        """Create or complete the repository, its whitelist and its identity.

        The local committer identity keeps operations independent of the global
        git config. Safe to call on a repository that is already configured,
        which is how a half-finished init is resumed.

        Raises:
            GitError: git failed.
        """
        # Without a template nothing but git's own files gets into it.
        self._git("init", "--quiet", "--template=")
        self.write_whitelist(layout)
        self.write_attributes()
        self._git("config", "user.name", COMMITTER_NAME)
        self._git("config", "user.email", COMMITTER_EMAIL)

    def write_whitelist(self, layout: "GameLayout") -> None:
        """Write the whitelist ``.gitignore`` unless it already holds that text.

        A repository initialized by an older version carries an older
        whitelist; rewriting it is how the paths that whitelist did not cover
        yet become visible. The rewritten file is a normal working-tree change
        the next commit takes along. A file the player wrote stays as it is;
        what sptmod sees never depends on it.
        """
        gitignore = self.path / ".gitignore"
        wanted = gitignore_whitelist(layout.runtime_dir_name, is_il2cpp=layout.is_il2cpp).encode("utf-8")
        if os.path.lexists(gitignore) and (not self.has_own_whitelist() or gitignore.read_bytes() == wanted):
            return
        gitignore.write_bytes(wanted)

    def has_own_whitelist(self) -> bool:
        """Return whether the ``.gitignore`` in place is one sptmod wrote."""
        try:
            content = (self.path / ".gitignore").read_bytes()
        except OSError:
            return False
        return content.replace(b"\r\n", b"\n").startswith(WHITELIST_START)

    def write_attributes(self) -> None:
        """Write the rule that keeps file contents unconverted, if it is missing."""
        attributes = self.path / ".git" / "info" / "attributes"
        if attributes.exists():
            return
        attributes.parent.mkdir(exist_ok=True)
        draft = attributes.with_suffix(".tmp")
        draft.write_bytes(_ATTRIBUTES.encode())
        os.replace(draft, attributes)

    def commit(
        self,
        message: str,
        trailers: Mapping[str, str] | None = None,
        paths: Sequence[Path] | None = None,
    ) -> str:
        """Record the files at ``paths``, or everything the whitelist allows.

        If ``paths`` is ``None``, every changed and untracked file the
        whitelist allows is recorded. If ``paths`` is given, only those files
        are; one that is missing from the disk is recorded as deleted. Empty
        trailer values are kept as an empty trailer. Returns the hash of the
        new commit.

        Args:
            message: The commit message.
            trailers: Commit trailers as key-value pairs (optional).
            paths: Explicit paths to record. If ``None``, uses whitelist (optional).

        Raises:
            GitError: nothing to commit, ``paths`` is an empty sequence, trailer
                values contain newlines, or git failed.
        """
        if paths is not None and not paths:
            raise GitError("nothing to commit: no paths given")
        if paths is None:
            status = self.status()
            paths = [*status.modified, *status.untracked]
        parent = self.head()
        entries = self.store_files(paths)
        tree = self.write_tree(parent, {path: entries.get(path) for path in paths})
        if parent and tree == self._git("rev-parse", f"{parent}^{{tree}}").strip():
            raise GitError("nothing to commit: the files did not change")
        commit_hash = self.commit_tree(tree, parent, message, trailers)
        self.move_head(commit_hash)
        self.tidy()
        return commit_hash

    def changes_in(self, commit: str, prefixes: Sequence[Path]) -> list[RecordedChange]:
        """Return every commit up to ``commit`` with its changes below ``prefixes``.

        Oldest first, also the ones that changed nothing there.

        Raises:
            GitError: the commit does not exist or git failed.
        """
        output = self._git(
            "log",
            "--reverse",
            "--raw",
            "--sparse",
            "--no-abbrev",
            "--no-renames",
            "-z",
            f"--format=%x1e{LOG_FORMAT.removesuffix('%x1e')}",
            commit,
            "--",
            *(prefix.as_posix() for prefix in prefixes),
        )
        changes: list[RecordedChange] = []
        for record in output.split(RECORD_SEPARATOR)[1:]:
            header, _, raw = record.partition("\0")
            fields = raw.lstrip("\n").split("\0")
            files: dict[Path, TreeEntry | None] = {}
            for described, name in zip(fields[::2], fields[1::2], strict=False):
                _, mode, _, blob, status = described.split(" ")
                files[Path(name)] = None if status == "D" else TreeEntry(mode=mode, blob=blob)
            changes.extend(RecordedChange(commit=info, files=files) for info in parse_log(header))
        return changes

    def move_head(self, commit: str) -> None:
        """Make ``commit`` the newest one, without touching any file on disk.

        Everything it relies on reaches the disk first.

        Raises:
            ModFileWriteError: the disk does not take what was written before.
            GitError: git failed.
        """
        self._align_index(commit)
        self._flush()
        self._git("update-ref", "HEAD", commit)
        # It is in place by now; should a power cut still take it, the next operation repairs that.
        with suppress(OSError):
            flush(self.path)

    def clear_stale_locks(self) -> None:
        """Delete the lock files a killed git process left behind.

        Only safe while the caller holds the lock of the game directory.
        """
        git_dir = self.path / ".git"
        for lock in (
            git_dir / "index.lock",
            git_dir / "HEAD.lock",
            git_dir / "config.lock",
            *(git_dir / "refs").rglob("*.lock"),
        ):
            with suppress(OSError):
                lock.unlink(missing_ok=True)

    def drop_staged_changes(self) -> None:
        """Make the index match the newest commit again.

        Raises:
            GitError: git failed.
        """
        if self._run("diff-index", "--cached", "--quiet", "HEAD").returncode == 0:
            return
        head = self.head()
        if head:
            self._align_index(head)
        else:
            self._git("read-tree", "--empty")

    def tidy(self) -> None:
        """Let git pack its storage when it thinks it is time, in the background."""
        self._run("gc", "--auto", "--quiet")

    def log(self, trailer_filter: Mapping[str, str] | None = None) -> list[CommitInfo]:
        """Return commits newest first, with their trailers parsed.

        If the repository has no commits yet, returns an empty list. The
        ``trailer_filter`` keeps only commits whose trailers contain all given
        key/value pairs; values are compared case-insensitively.

        Args:
            trailer_filter: Only return commits matching these trailer key/values
                (case-insensitive, optional).

        Returns:
            List of commits with parsed trailers, newest first.

        Raises:
            GitError: git failed.
        """
        commits = self._history()
        if not trailer_filter:
            return commits
        return [commit for commit in commits if matches_filter(commit.trailers, trailer_filter)]

    def commit_info(self, commit: str) -> CommitInfo:
        """Return the commit ``commit`` with its trailers parsed.

        Raises:
            GitError: the commit does not exist or git failed.
        """
        return parse_log(self._git("log", "-1", f"--format={LOG_FORMAT}", commit))[0]

    def show_files(self, commit_hash: str) -> list[ModFile]:
        """Return the files touched by ``commit_hash``.

        Raises:
            GitError: the commit does not exist or git failed.
        """
        output = self._git("show", "--name-status", "--no-renames", "--format=", "-z", commit_hash)
        fields = [field for field in output.split("\0") if field]
        return [
            ModFile(
                path=Path(name),
                change=_FILE_CHANGE_BY_STATUS.get(status[0], "modified"),
            )
            for status, name in zip(fields[::2], fields[1::2], strict=True)
        ]

    def show_file_bytes(self, commit_hash: str, path: Path) -> bytes:
        """Return the content of ``path`` as of ``commit_hash``, whatever it holds.

        Raises:
            GitError: the commit or path does not exist, or git failed.
        """
        return _encoded(self._git("show", f"{commit_hash}:{path.as_posix()}"))

    def show_file_content(self, commit_hash: str, path: Path) -> str:
        """Return the content of ``path`` as of ``commit_hash``.

        Args:
            commit_hash: The commit to retrieve from.
            path: The file path relative to the repository root.

        Returns:
            The file content as a UTF-8 string.

        Raises:
            GitError: the commit or path does not exist, the content is not
                UTF-8 decodable, or git failed.
        """
        content = self._git("show", f"{commit_hash}:{path.as_posix()}")
        try:
            content.encode("utf-8")
        except UnicodeEncodeError as error:
            raise GitError(f"{path.as_posix()} at {commit_hash} is not UTF-8 text") from error
        return content

    def status(self) -> RepoStatus:
        """Return the parsed porcelain status of the working tree and index.

        Reports both working tree changes (modified) and staged but uncommitted
        changes in the index (also in modified). Untracked files are listed
        separately.

        Returns:
            A ``RepoStatus`` with modified (working tree and index) and untracked
            paths.

        Raises:
            GitError: git failed.
        """
        others = self.everything_untracked_under(Path("."))
        return RepoStatus(
            modified=self.modified(),
            untracked=[path for path in others if is_recordable(path)],
            unrecordable=[path for path in others if not is_recordable(path)],
        )

    def is_clean(self) -> bool:
        """Return whether the working tree and index have no changes.

        Returns ``False`` if there are modified (working tree or staged) files
        or untracked files.

        Returns:
            ``True`` if the tree has no changes, ``False`` otherwise.

        Raises:
            GitError: git failed.
        """
        status = self.status()
        return not status.modified and not status.untracked

    def untracked_under(self, *prefixes: Path) -> list[Path]:
        """Return the untracked files below ``prefixes`` the whitelist allows.

        Only the whitelist decides: an ignore file of the player or of a mod
        neither hides nor shows anything.
        A folder that is a git repository itself is reported file by file, and
        a file whose name cannot be recorded is left out.

        Raises:
            GitError: git failed.
        """
        return [path for path in self.everything_untracked_under(*prefixes) if is_recordable(path)]

    def everything_untracked_under(self, *prefixes: Path) -> list[Path]:
        """Return what :meth:`untracked_under` does, with what cannot be recorded.

        Raises:
            GitError: git failed.
        """
        if self.has_own_whitelist():
            rules = [f"--exclude-from={self.path.absolute() / '.gitignore'}"]
        else:
            runtime = next((name for name in RUNTIME_DIR_NAMES if (self.path / name).is_dir()), RUNTIME_DIR_NAMES[-1])
            whitelist = gitignore_whitelist(runtime, is_il2cpp=is_il2cpp_dir(self.path))
            rules = [f"--exclude={rule}" for rule in whitelist.splitlines()]
        output = self._git(
            "ls-files",
            "--others",
            "-z",
            *rules,
            "--",
            *(prefix.as_posix() for prefix in prefixes),
        )
        found: list[Path] = []
        for entry in output.split("\0"):
            if entry.endswith("/"):
                found.extend(self._files_in(Path(entry)))
            elif entry:
                found.append(Path(entry))
        return found

    def _files_in(self, folder: Path) -> list[Path]:
        """Return every file below ``folder``, relative to the game directory."""
        return sorted(
            Path(parent, name).relative_to(self.path)
            for parent, folders, names in os.walk(self.path / folder)
            for name in (
                *names,
                *(link for link in folders if Path(parent, link).is_symlink()),
            )
        )

    def _align_index(self, commit: str) -> None:
        """Make the index match ``commit``, keeping what it knows about the files."""
        self._git("read-tree", "--reset", commit)
        self._run("update-index", "-q", "--refresh")


def _unreadable(path: Path) -> ModFileWriteError:
    return ModFileWriteError(
        f"{path.as_posix()} cannot be read, so sptmod could not bring it back if "
        f"something went wrong. Make the file readable and try again."
    )


def _encoded(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


def _decoded(output: bytes) -> str:
    return output.decode("utf-8", "surrogateescape")


def _failure_detail(result: subprocess.CompletedProcess[str]) -> str:
    """Extract error message from a failed subprocess result.

    Prefers stderr; falls back to stdout if stderr is empty.

    Args:
        result: The completed process result.

    Returns:
        The error message string, stripped of leading/trailing whitespace.
    """
    return result.stderr.strip() or result.stdout.strip()

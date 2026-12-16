"""What every git call of sptmod is told, whatever the machine is configured to do."""

import sys
from typing import Final

COMMITTER_NAME: Final = "sptmod"
COMMITTER_EMAIL: Final = "sptmod@localhost"

# Settings every call carries, so nothing the user or the machine configured
# for other repositories changes what sptmod records or writes.
SETTINGS: Final[tuple[str, ...]] = (
    "core.autocrlf=false",
    "core.safecrlf=false",
    "core.excludesFile=/dev/null",
    "core.attributesFile=/dev/null",
    "core.hooksPath=/dev/null",
    "core.fsmonitor=false",
    "core.longpaths=true",
    # The way back when a power cut damages the newest commit.
    "core.logAllRefUpdates=true",
    "commit.gpgSign=false",
    "tag.gpgSign=false",
    "i18n.commitEncoding=UTF-8",
    "i18n.logOutputEncoding=UTF-8",
    "log.showRoot=true",
    "log.showSignature=false",
    "gc.packRefs=false",
    f"user.name={COMMITTER_NAME}",
    f"user.email={COMMITTER_EMAIL}",
    *(("core.fsync=committed,reference",) if sys.platform == "win32" else ()),
)
# The only variables of git's own namespace a call inherits; the others can
# point it at another repository, index or identity.
INHERITED_GIT_VARIABLES: Final[frozenset[str]] = frozenset(
    {
        "GIT_AUTHOR_DATE",
        "GIT_COMMITTER_DATE",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_SYSTEM",
        "GIT_EXEC_PATH",
    }
)

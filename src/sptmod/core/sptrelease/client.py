"""HTTP client for the list of published SPT releases (one of three modules importing httpx)."""

import base64
import json
import os
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Final

import httpx

from sptmod.core.errors import SptReleaseRateLimitedError, SptReleaseUnavailableError
from sptmod.core.models import Json

DEFAULT_RELEASES_URLS: Final = (
    "https://api.github.com/repos/SP-Tushonka/build/releases",
    "https://api.github.com/repos/sp-tarkov/build/releases",
)
# SPT's own hosts, in the order its installer asks them.
DEFAULT_MIRROR_HOSTS: Final = (
    "https://patcher.sp-tushonka.com",
    "https://mirror.sp-tushonka.com",
    "https://si.sp-tushonka.com",
)
# Names the mirrors of the newest release of every line.
RELEASE_MANIFEST: Final = "release.json"
RELEASES_PER_PAGE: Final = 100
DEFAULT_TIMEOUT: Final = 30.0
# The list works without the mirrors, so a silent host may not hold it up long.
MIRROR_TIMEOUT: Final = 10.0
# The published manifests have 6 and 12 KiB.
MANIFEST_MAX_BYTES: Final = 4 * 1024 * 1024
UNKNOWN_DATE: Final = datetime.min.replace(tzinfo=UTC)
ARCHIVE_SUFFIX: Final = ".7z"
RATE_LIMIT_STATUS: Final = frozenset({403, 429})
RATE_LIMIT_TIME_FORMAT: Final = "%H:%M"

_TAG_PATTERN: Final = re.compile(r"^v?(\d+\.\d+\.\d+)$")
_NAME_PATTERN: Final = re.compile(r"^SPT (\d+\.\d+\.\d+)(?: \((\d+)\))?$")
# The address of a mirrored archive: its scheme, its file name and its version.
_MIRROR_PATTERN: Final = re.compile(
    r"(https?)://[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63})*(?::(?:[1-5]?\d{1,4}|6[0-4]\d{3}))?/"
    r"(?:[\w.%~-]+/)*(SPT-(\d+\.\d+\.\d+)-[\w.-]+\.7z)",
    re.ASCII | re.IGNORECASE,
)
_SHA256_PATTERN: Final = re.compile(r"[0-9a-f]{64}")
_DIGEST_PREFIX: Final = "sha256:"
_MANIFEST_CHUNK: Final = 64 * 1024
_MD5_BYTES: Final = 16


class SptReleaseEnv(StrEnum):
    """Names of the environment variables the release client reads."""

    RELEASES_URL = "SPTMOD_SPT_RELEASE_URL"
    MIRROR_URL = "SPTMOD_SPT_MIRROR_URL"


def spt_releases_urls() -> tuple[str, ...]:
    """Return the release list URLs: the single one the environment names, or the default sources."""
    named = os.environ.get(SptReleaseEnv.RELEASES_URL)
    return (named,) if named else DEFAULT_RELEASES_URLS


def mirror_schemes() -> tuple[str, ...]:
    """Return how an address on SPT's mirrors may begin: plain http only when the environment names the host."""
    return ("http", "https") if os.environ.get(SptReleaseEnv.MIRROR_URL) else ("https",)


@dataclass(frozen=True)
class SptMirror:
    """One address of a release archive with what its content is checked against.

    ``checksum`` is written in hex: a SHA-256, or an MD5 when SPT publishes
    nothing better.
    """

    url: str
    checksum: str


@dataclass(frozen=True)
class SptRelease:
    """One published SPT release.

    Attributes:
        version: The release version, for example ``4.1.2``.
        client_build: The Escape from Tarkov build the release needs, empty
            when the release does not name one.
        published_at: When the release was published; :data:`UNKNOWN_DATE`
            when the source sends no readable date.
        url: The address of the release page.
        download_url: The address of the release archive, empty when the
            release publishes none.
        archive_name: The file name of the release archive, empty when the
            release publishes none.
        content_length: The size of the release archive in bytes, None when
            the release publishes none or its size is unknown.
        mirrors: Every address of the archive with its checksum, best first;
            ``download_url`` is the first of them. Empty when the release
            publishes no archive, or one without a checksum.
    """

    version: str
    client_build: str
    published_at: datetime
    url: str
    download_url: str
    archive_name: str
    content_length: int | None
    mirrors: tuple[SptMirror, ...] = ()

    @property
    def addresses(self) -> tuple[str, ...]:
        """Every address of the release archive, best first."""
        return tuple(mirror.url for mirror in self.mirrors) or ((self.download_url,) if self.download_url else ())

    @property
    def checksum(self) -> str:
        """The checksum of the release archive in hex, empty when none is published."""
        return self.mirrors[0].checksum if self.mirrors else ""


@dataclass(frozen=True)
class SptListing:
    """The published releases as the sources named them.

    ``complete`` is false when no mirror host had a manifest, so a release may
    have a download this listing does not know.
    """

    releases: list[SptRelease]
    complete: bool


def _mapping(value: Json) -> Mapping[str, Json]:
    empty: dict[str, Json] = {}
    return value if isinstance(value, dict) else empty


def _text(value: Json) -> str:
    return value if isinstance(value, str) else ""


def _optional_number(value: Json) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_published(value: Json) -> datetime:
    try:
        parsed = datetime.fromisoformat(_text(value))
    except ValueError:
        return UNKNOWN_DATE
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _parse_archive(assets: Json) -> Mapping[str, Json]:
    """Return the asset that is the release archive, or an empty one."""
    entries = [_mapping(asset) for asset in (assets if isinstance(assets, list) else [])]
    return next(
        (entry for entry in entries if _text(entry.get("name")).lower().endswith(ARCHIVE_SUFFIX)), _mapping(None)
    )


def _parse_release(data: Mapping[str, Json]) -> SptRelease | None:
    """Parse one release entry, or return None when it carries no usable version."""
    if data.get("draft") is True or data.get("prerelease") is True:
        return None
    tag = _TAG_PATTERN.match(_text(data.get("tag_name")))
    name = _NAME_PATTERN.match(_text(data.get("name")))
    if tag is None or name is None:
        return None
    archive = _parse_archive(data.get("assets"))
    download_url = _text(archive.get("browser_download_url"))
    sha256 = _parse_sha256(_text(archive.get("digest")).removeprefix(_DIGEST_PREFIX))
    return SptRelease(
        version=tag.group(1),
        client_build=name.group(2) or "",
        published_at=_parse_published(data.get("published_at")),
        url=_text(data.get("html_url")),
        download_url=download_url,
        archive_name=_text(archive.get("name")),
        content_length=_optional_number(archive.get("size")),
        mirrors=(SptMirror(download_url, sha256),) if download_url and sha256 else (),
    )


def _parse_sha256(value: str) -> str:
    """Return the SHA-256 ``value`` in lower case, or "" when it is none."""
    lowered = value.lower()
    return lowered if _SHA256_PATTERN.fullmatch(lowered) else ""


def _parse_checksum(mirror: Mapping[str, Json]) -> str:
    """Return the checksum a manifest publishes for ``mirror`` in hex, or "" for no usable one."""
    sha256 = _parse_sha256(_text(mirror.get("Sha256")))
    if sha256:
        return sha256
    try:
        md5 = base64.b64decode(_text(mirror.get("Hash")), validate=True)
    except ValueError:
        return ""
    return md5.hex() if len(md5) == _MD5_BYTES else ""


def _is_reachable_name(url: str) -> bool:
    """Return whether a request can be made for ``url`` at all; some hosts cannot exist."""
    try:
        return bool(httpx.URL(url).host)
    except (httpx.InvalidURL, ValueError):
        return False


def _with_mirrors(release: SptRelease, addresses: Sequence[tuple[re.Match[str], str]]) -> SptRelease:
    """Return ``release`` with the mirrored archives of its version as its download."""
    fitting = [(address, checksum) for address, checksum in addresses if address[3] == release.version]
    if not fitting:
        return release
    first = fitting[0][0]
    return replace(
        release,
        download_url=first[0],
        archive_name=first[2],
        mirrors=tuple(SptMirror(address[0], checksum) for address, checksum in fitting),
    )


def _rate_limit_message(response: httpx.Response) -> str | None:
    """Return what to say about an exhausted hourly limit, or None when this answer is not one.

    GitHub marks the limit either with ``X-RateLimit-Remaining: 0`` plus the
    unix time the window ends, or with ``Retry-After`` in seconds; a refusal
    carrying neither is some other kind of refusal. A moment that has already
    passed -- a clock running off, an answer out of a proxy's cache -- is left
    unsaid rather than promised, because a time in the past reads as an error
    of this program.
    """
    if response.status_code not in RATE_LIMIT_STATUS:
        return None
    headers = response.headers
    retry_after = headers.get("retry-after")
    if headers.get("x-ratelimit-remaining") != "0" and retry_after is None:
        return None
    resumes = _epoch_time(headers.get("x-ratelimit-reset")) or _delay_time(retry_after)
    again = (
        f" It works again from about {resumes.strftime(RATE_LIMIT_TIME_FORMAT)}."
        if resumes is not None and resumes > datetime.now().astimezone()
        else " Try again in a few minutes."
    )
    return (
        "The hourly limit for anonymous requests to the SPT release source is used up, so the list "
        f"cannot be read right now. Your installation is fine -- this only needs waiting.{again}"
    )


def _epoch_time(value: str | None) -> datetime | None:
    """Return the local time the unix timestamp ``value`` names, or None when it names none."""
    try:
        return datetime.fromtimestamp(int(value or ""), tz=UTC).astimezone()
    except (ValueError, OverflowError, OSError):
        return None


def _delay_time(seconds: str | None) -> datetime | None:
    """Return the local time ``seconds`` from now, or None when that is no number of seconds."""
    try:
        return datetime.now().astimezone() + timedelta(seconds=int(seconds or ""))
    except (ValueError, OverflowError):
        return None


class SptReleaseClient:
    """Read-only client for the published SPT releases.

    The sources need no authentication and each is read in one request;
    releases beyond the first page are not fetched because the page holds
    every SPT release a source ever published. By default SPT's current and
    its former release source are read and merged.

    An explicit ``base_url`` or the environment variable
    ``SPTMOD_SPT_RELEASE_URL``, read at construction time, replaces
    :data:`DEFAULT_RELEASES_URLS` with that single URL, so a mirror can be
    pointed at without code changes.

    A release without an archive of its own gets the addresses and the
    checksum the manifest on SPT's mirrors names for it.
    ``SPTMOD_SPT_MIRROR_URL`` replaces the official mirror hosts with a single
    one; when only the release list was replaced, no mirror host is asked.
    """

    def __init__(self, base_url: str | None = None, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        """Initialize an SptReleaseClient.

        Args:
            base_url: The single release list URL to read; defaults to
                ``SPTMOD_SPT_RELEASE_URL`` when that variable is set,
                otherwise to the official release sources.
            timeout: Request timeout in seconds (default: 30.0).
        """
        self.base_urls: tuple[str, ...] = (base_url,) if base_url else spt_releases_urls()
        named_host = os.environ.get(SptReleaseEnv.MIRROR_URL)
        official = self.base_urls == DEFAULT_RELEASES_URLS
        self.mirror_hosts: tuple[str, ...] = (
            (named_host.rstrip("/"),) if named_host else DEFAULT_MIRROR_HOSTS if official else ()
        )
        self._schemes = mirror_schemes()
        self._http = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"Accept": "application/vnd.github+json"},
        )

    def close(self) -> None:
        """Close the underlying HTTP connection pool.

        After calling this, the client should not be reused.
        """
        self._http.close()

    def __enter__(self) -> "SptReleaseClient":
        """Context manager entry; returns self."""
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Context manager exit; closes the HTTP pool."""
        self.close()

    @property
    def source_urls(self) -> tuple[str, ...]:
        """Every address a listing of this client comes from."""
        return self.base_urls + self.mirror_hosts

    def releases(self) -> list[SptRelease]:
        """Return the releases of :meth:`listing`."""
        return self.listing().releases

    def listing(self) -> SptListing:
        """Fetch the published SPT releases of every configured source, newest first.

        Drafts, pre-releases and entries without a readable version are left
        out; a release without a published archive gets the one on SPT's
        mirrors, or is kept with empty download fields when they have none or
        cannot be asked. A version published by more than one source is kept
        once, with the entry of the source read first.

        Returns:
            The parsed releases, ordered by publication date, newest first,
            and whether the mirrors could be asked about them.

        Raises:
            SptReleaseUnavailableError: If a source is unreachable, answers
                with an error status, or sends a body that is not a list of
                releases.
        """
        merged: dict[str, SptRelease] = {}
        for url in self.base_urls:
            for release in self._fetch(url):
                merged.setdefault(release.version, release)
        releases = sorted(merged.values(), key=lambda release: release.published_at, reverse=True)
        if all(release.download_url for release in releases):
            return SptListing(releases, complete=True)
        manifests = (manifest.get("Releases") for manifest in self._manifests(RELEASE_MANIFEST))
        entries = next((found for found in manifests if found and isinstance(found, list)), None)
        addresses = list(self._mirrored_archives(entries or ()))
        silent: set[str] = set()
        completed = [
            release if release.download_url else self._with_size(_with_mirrors(release, addresses), silent)
            for release in releases
        ]
        return SptListing(completed, complete=entries is not None or not self.mirror_hosts)

    def manifest(self, name: str) -> Mapping[str, Json]:
        """Return the manifest ``name``, such as ``release.json``, of the first mirror host that has it.

        Raises:
            SptReleaseUnavailableError: no host answered with a JSON object of
                a reasonable size.
        """
        found = next(self._manifests(name), None)
        if found is None:
            raise SptReleaseUnavailableError(
                "SPT's download servers cannot be reached right now, or their answer is unreadable. "
                "Check your internet connection and try again later."
            )
        return found

    def _mirrored_archives(self, entries: Sequence[Json]) -> Iterator[tuple[re.Match[str], str]]:
        """Yield the usable archive addresses among the manifest ``entries``, each with its checksum."""
        for entry in entries:
            mirrors = _mapping(entry).get("Mirrors")
            for item in mirrors if isinstance(mirrors, list) else []:
                mirror = _mapping(item)
                address = _MIRROR_PATTERN.fullmatch(_text(mirror.get("DownloadUrl")))
                checksum = _parse_checksum(mirror)
                if address is None or address[1].lower() not in self._schemes or not checksum:
                    continue
                if _is_reachable_name(address[0]):
                    yield address, checksum

    def _manifests(self, name: str) -> Iterator[Mapping[str, Json]]:
        """Yield the manifest ``name`` of every mirror host that has a readable one, one request at a time."""
        for host in self.mirror_hosts:
            try:
                document = self._read_limited(f"{host}/{name}")
            except (httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError):
                continue
            if isinstance(document, dict):
                yield document

    def _read_limited(self, url: str) -> Json:
        """Return the JSON behind ``url``, giving up once it is too large to be a manifest.

        A manifest carries the checksums, so one that came over plain http
        after a redirect does not count.
        """
        body = bytearray()
        with self._http.stream(
            "GET", url, headers={"Accept": "application/json"}, timeout=MIRROR_TIMEOUT
        ) as response:
            response.raise_for_status()
            if any(step.url.scheme not in self._schemes for step in [*response.history, response]):
                raise ValueError(f"{url} leads to plain http")
            for chunk in response.iter_bytes(_MANIFEST_CHUNK):
                body += chunk
                if len(body) > MANIFEST_MAX_BYTES:
                    raise ValueError(f"{url} is too large")
        document: Json = json.loads(body)
        return document

    def _with_size(self, release: SptRelease, silent: set[str]) -> SptRelease:
        """Return ``release`` with the size its mirrors report, because the manifest names none.

        A host that does not answer joins ``silent`` and is not asked about
        another release, so it holds the list up only once.
        """
        for url in release.addresses:
            host = url.split("/")[2]
            if host in silent:
                continue
            try:
                response = self._http.head(url, headers={"Accept-Encoding": "identity"}, timeout=MIRROR_TIMEOUT)
            except (httpx.HTTPError, httpx.InvalidURL, ValueError):
                silent.add(host)
                continue
            length = response.headers.get("Content-Length", "")
            if response.is_success and length.isdecimal() and int(length):
                return replace(release, content_length=int(length))
        return release

    def _fetch(self, base_url: str) -> Sequence[SptRelease]:
        try:
            response = self._http.get(base_url, params={"per_page": str(RELEASES_PER_PAGE)})
        except httpx.HTTPError as error:
            raise SptReleaseUnavailableError(
                "The SPT release list cannot be reached. Check your internet connection and try again."
            ) from error
        if not response.is_success:
            limited = _rate_limit_message(response)
            if limited is not None:
                raise SptReleaseRateLimitedError(limited)
            raise SptReleaseUnavailableError(
                f"The SPT release list is not available right now (HTTP {response.status_code}). Try again later."
            )
        try:
            payload: Json = response.json()
        except ValueError as error:
            raise SptReleaseUnavailableError("The SPT release list arrived unreadable.") from error
        if not isinstance(payload, list):
            raise SptReleaseUnavailableError("The SPT release list arrived in an unexpected shape.")
        return [release for item in payload if (release := _parse_release(_mapping(item))) is not None]

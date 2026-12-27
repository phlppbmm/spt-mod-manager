"""The published SPT releases, from the stored listing or from the release sources."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final

from sptmod.core.errors import SptReleaseUnavailableError
from sptmod.core.sptrelease.cache import CachedReleases, read_cached_releases, write_cached_releases
from sptmod.core.sptrelease.client import SptListing, SptRelease, SptReleaseClient

# The date and time a stored release listing is said to be from, written the
# way every other date of this program is written.
STORED_LIST_TIME_FORMAT: Final = "%Y-%m-%d %H:%M"


@dataclass(frozen=True)
class PublishedReleases:
    """The releases a call got hold of and how it got them.

    ``notice`` is empty while nothing went wrong; ``asked`` says whether the
    release source itself answered, which is what tells a listing that is
    merely old from one that is as current as it can be. ``complete`` is false
    when SPT's mirrors could not be asked for the downloads GitHub lacks.
    """

    releases: Sequence[SptRelease]
    notice: str
    asked: bool
    complete: bool


def published_releases(client: SptReleaseClient, refresh: bool) -> PublishedReleases:
    """Return the published releases and, when the source failed, what to say about it.

    The stored copy answers unless a fresh listing was asked for or there is
    none. A source that refuses leaves the stored copy standing, because a
    listing downloaded earlier is worth more than an empty one.
    """
    stored = read_cached_releases(client.source_urls)
    if stored is not None and not refresh:
        return PublishedReleases(stored.releases, "", asked=False, complete=stored.complete)
    try:
        fetched = _keeping_downloads(client.listing(), stored)
    except SptReleaseUnavailableError as error:
        if stored is None:
            return PublishedReleases((), str(error), asked=True, complete=False)
        notice = f"{error} {_stored_list_notice(stored.fetched_at)}"
        return PublishedReleases(stored.releases, notice, asked=True, complete=stored.complete)
    write_cached_releases(client.source_urls, fetched)
    return PublishedReleases(fetched.releases, "", asked=True, complete=fetched.complete)


def _keeping_downloads(fetched: SptListing, stored: CachedReleases | None) -> SptListing:
    """Return ``fetched`` with the stored downloads it lacks only because no mirror answered."""
    if fetched.complete or stored is None:
        return fetched
    known = {release.version: release for release in stored.releases if release.mirrors}
    releases = [
        replace(
            release,
            download_url=earlier.download_url,
            archive_name=earlier.archive_name,
            content_length=earlier.content_length,
            mirrors=earlier.mirrors,
        )
        if not release.download_url and (earlier := known.get(release.version)) is not None
        else release
        for release in fetched.releases
    ]
    return SptListing(releases, complete=False)


def _stored_list_notice(fetched_at: datetime) -> str:
    """Say that the listing on show is the one downloaded at ``fetched_at``."""
    return (
        "The SPT versions shown are the ones downloaded on "
        f"{fetched_at.strftime(STORED_LIST_TIME_FORMAT)}."
    )


def installable_releases(*, refresh: bool = False, client: SptReleaseClient | None = None) -> list[SptRelease]:
    """Return the published releases of every series that have a download, newest first.

    A listing stored while no mirror answered is fetched again, because it may
    lack a download.

    Args:
        refresh: Fetch a fresh listing instead of serving the stored one. When
            that fails, the stored one still answers.
        client: Release source client; a default one is built when omitted.

    Raises:
        SptReleaseUnavailableError: the release source cannot be read and no
            listing is stored.
    """
    if client is None:
        with SptReleaseClient() as owned:
            return installable_releases(refresh=refresh, client=owned)
    published = published_releases(client, refresh)
    if not published.asked and not published.complete:
        published = published_releases(client, refresh=True)
    if not published.releases and published.notice:
        raise SptReleaseUnavailableError(published.notice)
    return [release for release in published.releases if release.download_url]

"""Artwork URL policy.

Which link forms each art source serves, and the one canonical full-size link
they all become, is the OvertureDB contract's to say: ``canonical_art_url``
there is the only place that knows it. This module adds what Overture itself
needs on top: whether a link may be stored as public artwork, the smaller
rendition shown while browsing, and a short name for where artwork comes from.
"""

lazy import asyncio
lazy from typing import NewType, Protocol
lazy from urllib.parse import urlsplit

lazy from overture.catalog_contract.contract import (
    CATALOG_ART_SOURCE_LABELS,
    art_source,
    canonical_art_url,
    preview_art_url,
)
lazy from overture.domain import ArtSource, ArtType
lazy from overture.utils.security import remove_sensitive_url_params
lazy from overture.utils.ssrf import in_plex_direct_domain, is_private_url

#: The rendition that stays sharp in each slot's card, by the sources that serve
#: several sizes.
_POSTER_SIZES = frozendict({"tmdb": "w342", "mediux": "w300"})
_BACKGROUND_SIZES = frozendict({"tmdb": "w780", "mediux": "w1920"})

#: An artwork link ``public_art_url`` has checked: canonical, public, and free
#: of credentials. Only such a link may be saved as a selection.
PublicArtUrl = NewType("PublicArtUrl", str)


class TrustedServers(Protocol):
    """What knows the configured media servers' origins."""

    def is_trusted_media_server_url(self, url: str) -> bool:
        """Return whether *url* is a configured or verified server origin."""
        ...


async def public_art_url(
    value: str | None,
    *,
    dns_cache: dict[str, asyncio.Task[bool]] | None = None,
    fetched_publicly: bool = False,
    app_config: TrustedServers,
) -> PublicArtUrl | None:
    """Return the canonical form of *value* when it is safe to store publicly.

    *fetched_publicly* says the caller has just fetched the URL through the
    private-address guard, so resolving its host again would only let a
    transient DNS failure discard a selection that was already proven public.
    """
    if not value:
        return None
    try:
        clean = canonical_art_url(remove_sensitive_url_params(value))
    except ValueError:
        return None
    hostname = urlsplit(clean).hostname or ""
    if in_plex_direct_domain(hostname) or app_config.is_trusted_media_server_url(clean):
        return None
    if not fetched_publicly and await is_private_url(clean, dns_cache=dns_cache):
        return None
    return PublicArtUrl(clean)


def art_preview_url(url: str, art_type: ArtType) -> str | None:
    """Return a smaller rendition of canonical artwork, when its source has one."""
    sizes = _BACKGROUND_SIZES if art_type is ArtType.BACKGROUND else _POSTER_SIZES
    # A source that serves one size takes no name for it.
    return preview_art_url(url, size=sizes.get(art_source(url) or "", ""))


def selected_art_source(url: str | None) -> ArtSource | None:
    """Return the catalog art source whose host serves a slot's selected artwork.

    Links to hosts the catalog does not use have no source. Whether the artwork
    is OvertureDB's choice is the OvertureDB status, not a source.
    """
    if not url:
        return None
    source = art_source(url)
    return ArtSource(source) if source in ArtSource else None


def art_source_label(url: str) -> str:
    """Return where artwork comes from: its art source, else its site's name."""
    if source := art_source(url):
        return source
    try:
        hostname = urlsplit(url).hostname or ""
    except ValueError:
        hostname = ""
    labels = hostname.rstrip(".").split(".")
    return labels[-2] if len(labels) > 1 else hostname or "external"


def refused_art_host(url: str | None) -> str | None:
    """Say why OvertureDB would refuse artwork from *url*'s host, or None if not.

    Overture accepts art from any host; only a contribution is held to the
    catalog's art sources.
    """
    if not url or selected_art_source(url) is not None:
        return None
    *others, last = CATALOG_ART_SOURCE_LABELS
    host = urlsplit(url).hostname or url
    return (
        f"OvertureDB won't accept art from {host}; "
        f"it accepts {', '.join(others)} and {last}"
    )


def art_refusals(poster_url: str | None, background_url: str | None) -> list[str]:
    """Why OvertureDB would refuse a poster and background, naming each slot."""
    return [
        f"{label}: {reason}"
        for label, url in (("Poster", poster_url), ("Background", background_url))
        if (reason := refused_art_host(url))
    ]

"""The connection to an Emby server, which speaks the MediaBrowser API."""

lazy from typing import ClassVar, override

lazy from overture.media_servers.jellyfin.connection import JellyfinConnection


class EmbyConnection(JellyfinConnection):
    """Requests to the Emby API.

    Emby speaks the MediaBrowser API Jellyfin forked from, with capitalized
    query parameters and a few differently named fields.
    """

    _PAGE_PARAMETERS: ClassVar[tuple[str, str]] = ("StartIndex", "Limit")
    #: Emby lists only a title's name, pictures and running time unasked, and
    #: names not every field it can be asked for in its specification.
    ITEM_FIELDS: ClassVar[str] = (
        "ProviderIds,Path,Studios,Genres,DateCreated,DateModified,PremiereDate,"
        "ProductionYear,OfficialRating,CommunityRating,CriticRating,Tags,"
        "ProductionLocations,Width,SortName,MediaSources,Etag"
    )

    @property
    @override
    def web_base_url(self) -> str:
        """The Emby server root, accepting URLs ending in ``/emby``."""
        base = self.server.url.rstrip("/")
        return base[:-5] if base.lower().endswith("/emby") else base

    @property
    @override
    def api_base_url(self) -> str:
        """Emby's API base URL."""
        return f"{self.web_base_url}/emby"

    @property
    @override
    def auth_headers(self) -> dict[str, str]:
        """Authenticate using Emby's API-key header."""
        return {"X-Emby-Token": self.server.api_key.get_secret_value()}

    @override
    @staticmethod
    def query_params(**params: str) -> dict[str, str]:
        return {key[0].upper() + key[1:]: value for key, value in params.items()}

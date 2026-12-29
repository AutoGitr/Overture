"""What the configured media servers offer: their libraries and web links."""

lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.media_server import ServerLibraryRead, ServerWebLinksRead


class ServerListing:
    """The servers' libraries and web links, as clients read them."""

    def __init__(self, provider_registry: ProviderRegistry) -> None:
        self._providers = provider_registry

    async def libraries(self) -> list[ServerLibraryRead]:
        """Every reachable server's movie and show libraries, the lead's first.

        Raises:
            MediaServerError: When no server answers.
        """
        return [
            ServerLibraryRead(
                key=section.library_id,
                title=section.title,
                media_type=section.media_type,
                server_id=provider.server_id,
            )
            for provider, sections in await self._providers.answers(
                lambda provider: provider.get_sections()
            )
            for section in sections
        ]

    async def web_links(self) -> list[ServerWebLinksRead]:
        """Where each reachable server's web app opens items and collections.

        Raises:
            MediaServerError: When no server answers.
        """
        return [
            ServerWebLinksRead(
                server_id=provider.server_id,
                item=links.item,
                collection=links.collection,
            )
            for provider, links in await self._providers.answers(
                lambda provider: provider.web_links()
            )
        ]

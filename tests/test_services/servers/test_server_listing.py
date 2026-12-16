"""The media servers' libraries in their public form."""

lazy from overture.domain import MediaType
lazy from overture.media_servers.adapters import ServerSection
lazy from overture.schemas.media_server import ServerLibraryRead
lazy from overture.services.servers.listing import ServerListing
lazy from tests.helpers.runtime_helpers import NoopProviderRegistry


async def test_libraries_are_listed_in_their_public_form() -> None:
    class Provider:
        async def get_sections(self) -> list[ServerSection]:
            return [
                ServerSection("a", "A Movies", MediaType.MOVIE, library_id="1:a"),
                ServerSection("z", "Z Movies", MediaType.MOVIE, library_id="1:z"),
                ServerSection("shows", "A Shows", MediaType.SHOW, library_id="1:shows"),
            ]

    assert await ServerListing(NoopProviderRegistry(Provider())).libraries() == [
        ServerLibraryRead(
            key="1:a", title="A Movies", media_type=MediaType.MOVIE, server_id=1
        ),
        ServerLibraryRead(
            key="1:z", title="Z Movies", media_type=MediaType.MOVIE, server_id=1
        ),
        ServerLibraryRead(
            key="1:shows", title="A Shows", media_type=MediaType.SHOW, server_id=1
        ),
    ]

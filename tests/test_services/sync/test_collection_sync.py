"""Mirroring media-server collections, their members and their TMDB match."""

lazy from collections.abc import Callable, Coroutine
lazy from dataclasses import replace
lazy from datetime import UTC, datetime
lazy from pathlib import Path
lazy from typing import Any, override

lazy import httpx2
lazy import pytest
lazy from sqlmodel import select

lazy from overture.config import MediaServerConfig, Settings
lazy from overture.db.ledger import (
    Destination,
    delivery,
    read_asset,
)
lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_collection import (
    MediaCollection,
    MediaCollectionMember,
)
lazy from overture.db.models.media_server import MediaServer
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ArtType,
    AssetStatus,
    CollectionKind,
    CollectionOrder,
    DeliveryChannel,
    JobKind,
    JobOutcome,
    LifecycleStatus,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.media_servers.adapters import ServerCollection
lazy from overture.media_servers.collections import UploadThemes
lazy from overture.media_servers.emby.provider import EmbyProvider
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.collections import JellyfinCollections
lazy from overture.media_servers.jellyfin.connection import JellyfinConnection
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.registry import Provider
lazy from overture.repositories.collection_items import CollectionItemRepository
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.services.collection_policy.locks import (
    COLLECTIONS_LOCK,
    collection_lock,
)
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.collection_folders import (
    collection_folder,
    inspect_theme_file,
)
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.services.sync.collection_sync import (
    CollectionSync,
    ListedCopy,
    by_row,
)
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.phash import PHASH_HEX_LENGTH
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_helpers import (
    copy_id,
    managing_rule,
    server_copy,
    stored_collection,
)
lazy from tests.helpers.factories import (
    seed_asset,
    seed_theme,
    server_ref,
    theme_of,
)
lazy from tests.helpers.media_servers import (
    TEST_SERVER,
    TEST_SERVER_ID,
    configure,
    served_item,
    server_of,
)
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    NoopProviderRegistry,
    idle_downloads,
    queued_targets,
    unused,
)
lazy from tests.helpers.waits import waits_for


def _second_server() -> MediaServerConfig:
    """The server beside the test server."""
    return TEST_SERVER.model_copy(update={"name": "Second"})


def _jellyfin(collections: Path) -> MediaServerConfig:
    """A Jellyfin server whose collections folder Overture sees at *collections*."""
    return TEST_SERVER.model_copy(
        update={
            "type": ServerType.JELLYFIN,
            "name": "Jellyfin",
            "collections_path": collections,
        }
    )


def test_collection_folders_resolve_by_name_inside_the_root(tmp_path: Path) -> None:
    (tmp_path / "Saga [boxset]").mkdir()
    (tmp_path / "Saga [boxset]" / "theme.mp3").write_bytes(b"mp3")
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (tmp_path / "escape [boxset]").symlink_to(outside)
    (tmp_path / "file [boxset]").touch()

    folder = collection_folder(
        _jellyfin(tmp_path), "/jellyfin/data/collections/Saga [boxset]"
    )

    assert folder == (tmp_path / "Saga [boxset]").resolve()
    assert inspect_theme_file(folder) is not None
    assert inspect_theme_file(tmp_path) is None
    for path in (
        "/x/..",
        "/x/missing",
        "/x/escape [boxset]",
        "/x/file [boxset]",
        "",
    ):
        with pytest.raises(ConflictError, match=r"collection|folder"):
            collection_folder(_jellyfin(tmp_path), path)


class Themes(UploadThemes):
    """Uploaded collection themes, which a sync only reads."""

    @override
    async def upload(self, server_item_id: str, mp3_bytes: bytes) -> str:
        raise AssertionError("A sync uploads no theme")

    @override
    async def delete_theme(self, server_item_id: str) -> None:
        raise AssertionError("A sync deletes no theme")


class Listed:
    """A Plex-like server's fixed collections."""

    themes = Themes()

    def __init__(self, server: Server) -> None:
        self._server = server

    async def list_all(self) -> list[ServerCollection]:
        return self._server.listed

    async def exists(self, server_collection_id: str) -> bool:
        self._server.asked.append(server_collection_id)
        if self._server.failing:
            raise MediaServerError("Plex is not answering")
        return server_collection_id in self._server.unlisted


class Down(Listed):
    """The collections of a server that does not answer."""

    @override
    async def list_all(self) -> list[ServerCollection]:
        raise MediaServerError("Plex is not answering")


class Server:
    """A Plex-like server listing fixed collections."""

    server_type = ServerType.PLEX

    def __init__(self, *collections: ServerCollection) -> None:
        self.listed = list(collections)
        #: Collections it holds and leaves out of its list.
        self.unlisted: set[str] = set()
        #: The collections it was asked about one by one.
        self.asked: list[str] = []
        #: Whether it stops answering once it has listed them.
        self.failing = False
        #: The fingerprint of the image at each URL; one missing is unreadable.
        self.images: dict[str, str] = {}
        self.collections = Listed(self)


class BoxSets(JellyfinCollections):
    """Jellyfin's BoxSets, listed as given rather than asked for."""

    def __init__(self, api: JellyfinConnection, listed: list[ServerCollection]) -> None:
        super().__init__(api)
        self._listed = listed

    @override
    async def list_all(self) -> list[ServerCollection]:
        return self._listed


def jellyfin(app_config: Settings, *listed: ServerCollection) -> JellyfinProvider:
    """A Jellyfin server listing *listed* as its collections."""
    provider = JellyfinProvider(
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )
    provider.collections = BoxSets(provider.api, list(listed))
    return provider


class ServedImages(ServerCopies):
    """Server copies whose images are read from fingerprints, not the network."""

    def __init__(self, images: dict[str, str], *, app_config: Settings) -> None:
        super().__init__(
            image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
            images=unused(RemoteImages),
            image_cache=unused(ImageCache),
            config_dir=unused(Path),
        )
        self._shown = images

    @override
    async def collection_image(
        self,
        provider: Provider,
        server_item_id: str,
        art_type: ArtType,
        server_url: str,
    ) -> str:
        if server_url not in self._shown:
            raise httpx2.ConnectError("server unreachable")
        return self._shown[server_url]


def _collection(
    server_id: str,
    *members: str,
    media_type: MediaType | None = MediaType.MOVIE,
    library_id: str | None = "1:1",
    theme_id: str | None = None,
    tmdb_id: int | None = None,
    path: str | None = None,
) -> ServerCollection:
    return ServerCollection(
        id=server_id,
        title=f"Collection {server_id}",
        member_ids=members,
        media_type=media_type,
        library_id=library_id,
        theme_id=theme_id,
        tmdb_id=tmdb_id,
        path=path,
    )


async def _seed_movies(database: Database) -> dict[str, int]:
    async with database.write_session() as session:
        movies = [
            served_item(
                media_type=MediaType.MOVIE,
                title=f"Movie {n}",
                server_item_id=f"m{n}",
                library_id="1:1" if n < 3 else "1:2",
                tmdb_collection_id=10 if n < 2 else None,
            )
            for n in range(4)
        ]
        session.add_all(movies)
    return {movie.copies[0].server_item_id: movie.id or 0 for movie in movies}


async def _seed_second_server(database: Database) -> None:
    async with database.write_session() as session:
        session.add(
            MediaServer(id=2, key="other", title="Second", identity="jellyfin:other")
        )
        await session.flush()
        session.add(
            Library(
                id="2:movies", media_type=MediaType.MOVIE, server_id=2, title="Movies"
            )
        )


type RunSync = Callable[..., Coroutine[Any, Any, JobProbe]]


@pytest.fixture
def downloads() -> DownloadQueue:
    return idle_downloads()


@pytest.fixture
def locks() -> KeyedLock[int | str]:
    return KeyedLock()


class Servers(NoopProviderRegistry):
    """The test server after others in MEDIA_SERVERS, which a sync leaves out.

    A server *beside* it is the second one, which the sync reads too.
    """

    def __init__(
        self, server: object, earlier: tuple[int, ...], beside: Server | None
    ) -> None:
        super().__init__(server)
        self._earlier = earlier
        if beside is not None:
            [second] = NoopProviderRegistry(beside).providers()
            vars(second)["server_id"] = 2
            vars(second)["server"] = _second_server()
            self._providers[2] = second

    @override
    def server_ids(self) -> list[int]:
        return [*self._earlier, *super().server_ids()]


@pytest.fixture
def run(
    app_config: Settings,
    database: Database,
    downloads: DownloadQueue,
    locks: KeyedLock[int | str],
) -> RunSync:
    """Sync a server's collections, optionally of some libraries only."""

    async def sync_from(
        server: object,
        *,
        library_ids: list[str] | None = None,
        earlier: tuple[int, ...] = (),
        beside: Server | None = None,
    ) -> JobProbe:
        registry = Servers(server, earlier, beside)
        sync = CollectionSync(
            downloads=downloads,
            asset_locks=locks,
            provider_registry=registry,
            publisher=NullEventPublisher(),
            database=database,
            checks=ServedImages(getattr(server, "images", {}), app_config=app_config),
        )
        probe = JobProbe(JobKind.SYNC, database)
        await probe.run(sync.run, registry.providers(), library_ids=library_ids)
        return probe

    return sync_from


async def _rows(database: Database) -> dict[str, MediaCollection]:
    async with database.read_session() as session:
        rows = (await session.exec(select(MediaCollection))).all()
    return {key: row for row in rows if (key := copy_id(row)) is not None}


async def test_sync_stores_collections_with_members_and_their_tmdb_match(
    *, run: RunSync, database: Database
) -> None:
    ids = await _seed_movies(database)
    server = Server(
        _collection("saga", "m0", "m1", "m2", "unknown", theme_id="/theme/1"),
        _collection("mixed", "m0", "m2"),
    )

    await run(server)

    rows = await _rows(database)
    assert rows["saga"].tmdb_collection_id is None
    assert rows["saga"].child_count == 4
    assert server_ref(rows["saga"], ServerAsset.THEME) == "/theme/1"
    assert rows["mixed"].tmdb_collection_id is None
    async with database.read_session() as session:
        members = (
            await session.exec(
                select(MediaCollectionMember.media_item_id).where(
                    MediaCollectionMember.collection_id == rows["saga"].id
                )
            )
        ).all()
    assert sorted(members) == sorted([ids["m0"], ids["m1"], ids["m2"]])


def _uploaded_theme(server_item_id: str, ref: str, **fields: Any) -> MediaCollection:
    """Return a collection whose theme Overture uploaded to its copy as *ref*."""
    return seed_theme(
        stored_collection(
            server_item_id=server_item_id, media_type=MediaType.MOVIE, **fields
        ),
        "abcDEF12345",
        destination=Destination(TEST_SERVER_ID, server_item_id, DeliveryChannel.UPLOAD),
        uploaded_as=ref,
    )


async def test_sync_keeps_theme_choices_and_takes_content_only_from_changed_copies(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    async with database.write_session() as session:
        session.add_all(
            [
                _uploaded_theme(
                    "saga", "/theme/saga", monitored=False, tmdb_collection_id=99
                ),
                _uploaded_theme("kept", "/theme/kept"),
                _uploaded_theme("unread", "/theme/unread"),
                stored_collection(
                    server_item_id="gone",
                    media_type=MediaType.MOVIE,
                ),
            ]
        )

    await run(
        Server(
            _collection("saga", "m0", "m1"),
            _collection("kept", "m0", theme_id="/theme/kept"),
            # Overture holds no fingerprint to compare a renamed theme with.
            _collection("unread", "m2", theme_id="/theme/other"),
        ),
    )

    rows = await _rows(database)
    assert set(rows) == {"saga", "kept", "unread"}
    assert rows["saga"].monitored is False
    # A manual match is the user's and outlives the members' majority.
    assert rows["saga"].tmdb_collection_id == 99
    themes = {key: theme_of(row).youtube_id for key, row in rows.items()}
    assert themes == dict.fromkeys(rows, "abcDEF12345")
    assert {key: theme_of(row).status for key, row in rows.items()} == {
        "saga": AssetStatus.PARTIAL,
        "kept": AssetStatus.COMPLETE,
        "unread": AssetStatus.COMPLETE,
    }
    assert server_ref(rows["unread"], ServerAsset.THEME) == "/theme/unread"


async def test_a_library_scoped_sync_leaves_other_libraries_collections(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    async with database.write_session() as session:
        session.add(
            stored_collection(
                server_item_id="elsewhere",
                media_type=MediaType.MOVIE,
                library_id="1:2",
            )
        )

    await run(
        Server(_collection("there", "m3", library_id="1:2"), _collection("here", "m0")),
        library_ids=["1:1"],
    )

    assert set(await _rows(database)) == {"elsewhere", "here"}


async def test_jellyfin_collections_take_type_library_and_theme_from_disk(
    tmp_path: Path, *, run: RunSync, app_config: Settings, database: Database
) -> None:
    await _seed_movies(database)
    folder = tmp_path / "Saga [boxset]"
    folder.mkdir()
    (folder / "theme.mp3").write_bytes(b"mp3")
    configure(app_config, type=ServerType.JELLYFIN, collections_path=tmp_path)

    await run(
        jellyfin(
            app_config,
            _collection(
                "box",
                "m0",
                "m3",
                "m2",
                media_type=None,
                library_id=None,
                tmdb_id=77,
                path="/config/data/collections/Saga [boxset]",
            ),
        ),
    )

    row = (await _rows(database))["box"]
    # A BoxSet stands outside the libraries, so it spans those its members are in.
    assert (row.media_types, row.library_ids) == ([MediaType.MOVIE], ["1:1", "1:2"])
    assert row.tmdb_collection_id == 77
    assert server_ref(row, ServerAsset.THEME) is None
    found = delivery(
        theme_of(row), Destination(TEST_SERVER_ID, "box", DeliveryChannel.FILE)
    )
    assert found is not None
    assert (found.observed_hash is not None, found.file_size) == (True, 3)


async def test_an_unavailable_jellyfin_mount_preserves_theme_facts_and_provenance(
    tmp_path: Path,
    *,
    run: RunSync,
    app_config: Settings,
    database: Database,
) -> None:
    await _seed_movies(database)
    async with database.write_session() as session:
        session.add(
            seed_theme(
                stored_collection(
                    server_item_id="box",
                    media_type=MediaType.MOVIE,
                ),
                "JG5OsfOuEy0",
                file_hash="known",
                file_size=3,
                file_mtime_ns=1234,
                destination=Destination(TEST_SERVER_ID, "box", DeliveryChannel.FILE),
            )
        )

    configure(
        app_config,
        type=ServerType.JELLYFIN,
        collections_path=tmp_path / "missing",
    )
    await run(
        jellyfin(
            app_config,
            _collection("box", "m0", path="/config/collections/Saga [boxset]"),
        ),
    )
    row = (await _rows(database))["box"]
    delivered = delivery(
        theme_of(row), Destination(TEST_SERVER_ID, "box", DeliveryChannel.FILE)
    )
    assert delivered is not None
    assert (theme_of(row).youtube_id, delivered.observed_hash, delivered.file_size) == (
        "JG5OsfOuEy0",
        "known",
        3,
    )


async def test_a_listed_boxset_without_local_members_preserves_manual_matching(
    *, run: RunSync, app_config: Settings, database: Database
) -> None:
    async with database.write_session() as session:
        session.add(
            stored_collection(
                server_item_id="box",
                media_type=MediaType.MOVIE,
                library_id="1:1",
                tmdb_collection_id=99,
            )
        )

    await run(
        jellyfin(
            app_config,
            _collection("box", "unknown", media_type=None, library_id=None, tmdb_id=10),
        ),
        library_ids=["1:1"],
    )
    row = (await _rows(database))["box"]
    assert row.tmdb_collection_id == 99
    assert row.child_count == 1


def test_boxset_marker_or_xml_is_required_and_theme_symlinks_cannot_escape(
    tmp_path: Path,
) -> None:
    plain = tmp_path / "Saga"
    plain.mkdir()
    with pytest.raises(ConflictError, match="BoxSet marker"):
        collection_folder(_jellyfin(tmp_path), "/data/Saga")
    (plain / "collection.xml").write_text("<Item />")
    assert collection_folder(_jellyfin(tmp_path), "/data/Saga") == plain
    outside = tmp_path / "outside.mp3"
    outside.write_bytes(b"audio")
    (plain / "theme.mp3").symlink_to(outside)
    with pytest.raises(ConflictError, match="outside"):
        inspect_theme_file(plain)


async def test_an_unmanaged_collection_mirrors_what_its_server_holds(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    server = Server(_collection("saga", "m0", "m1", "unknown", tmdb_id=10))
    await run(server)
    assert (await _rows(database))["saga"].tmdb_collection_id == 10

    server.listed = [
        replace(
            server.listed[0],
            title="Renamed",
            summary="All of it",
            sort_title="saga 1",
            order_type=CollectionOrder.TITLE_ASC,
        )
    ]
    await run(server)

    saga = (await _rows(database))["saga"]
    assert (saga.title, saga.summary, saga.sort_title, saga.order_type) == (
        "Renamed",
        "All of it",
        "saga 1",
        CollectionOrder.TITLE_ASC,
    )


async def test_a_new_collection_takes_its_kind_and_ids_from_the_server(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    added = datetime(2024, 5, 1, tzinfo=UTC)
    smart = replace(_collection("smart", "m0", tmdb_id=7), smart=True, added_at=added)
    shows = _collection("shows", media_type=MediaType.SHOW, tmdb_id=8)
    server = Server(shows, smart, _collection("films", tmdb_id=9))

    probe = await run(server)

    rows = await _rows(database)
    # TMDB has no collections of shows, but what the server says is kept.
    assert {
        key: (row.kind, row.provider_tmdb_id, row.tmdb_collection_id)
        for key, row in rows.items()
    } == {
        "shows": (CollectionKind.REGULAR, 8, None),
        "smart": (CollectionKind.SMART, 7, 7),
        "films": (CollectionKind.REGULAR, 9, 9),
    }
    assert rows["smart"].server_added_at == added
    logged = [
        JobLogEntry.model_validate(payload["log"])
        for _, payload in probe.events
        if payload.get("log")
    ]
    [summary] = [entry.reason for entry in logged if "read from" in entry.reason][-1:]
    assert summary.startswith("3 read from the servers, 2 of them")
    added_rows = [entry for entry in logged if entry.outcome is JobOutcome.ADDED]
    assert [(entry.target, entry.server) for entry in added_rows] == [
        (f"Collection {key}", TEST_SERVER.title) for key in ("shows", "smart", "films")
    ]

    server.listed = [replace(smart, smart=False)]
    await run(server)
    rows = await _rows(database)
    assert {key: row.kind for key, row in rows.items()} == {
        "smart": CollectionKind.REGULAR
    }


@pytest.mark.parametrize(
    ("held", "listed", "kept"),
    [
        # Plex sorts by date and title itself, so a custom order is a new one.
        (CollectionOrder.RELEASE_ASC, CollectionOrder.CUSTOM, CollectionOrder.CUSTOM),
        (CollectionOrder.TITLE_ASC, CollectionOrder.CUSTOM, CollectionOrder.CUSTOM),
        # Overture stores every other order as a custom one.
        (
            CollectionOrder.PLAYS_DESC,
            CollectionOrder.CUSTOM,
            CollectionOrder.PLAYS_DESC,
        ),
        (
            CollectionOrder.PLAYS_DESC,
            CollectionOrder.TITLE_ASC,
            CollectionOrder.TITLE_ASC,
        ),
        (CollectionOrder.PLAYS_DESC, None, CollectionOrder.PLAYS_DESC),
    ],
)
async def test_an_order_the_server_cannot_name_outlives_what_it_lists(
    held: CollectionOrder,
    listed: CollectionOrder | None,
    kept: CollectionOrder,
    *,
    run: RunSync,
    database: Database,
) -> None:
    async with database.write_session() as session:
        session.add(stored_collection(server_item_id="saga", order_type=held))

    await run(Server(replace(_collection("saga"), order_type=listed)))

    assert (await _rows(database))["saga"].order_type is kept


async def test_a_managed_collection_waiting_for_its_copy_reads_in_the_servers_own(
    *, run: RunSync, database: Database
) -> None:
    """Its next sync takes the server's collection of its title over."""
    async with database.write_session() as session:
        settings = await get_app_settings(session)
        settings.collection_import_unmanaged = False
        session.add(settings)
        for number, title in enumerate(("collection SAGA", "Collection held"), 1):
            row = stored_collection(
                id=number,
                title=title,
                server_item_id="elsewhere" if title.endswith("held") else None,
            )
            row.rule = managing_rule(number)
            session.add(row)
        session.add(stored_collection(id=3, title="Collection loose"))

    await run(
        Server(*(_collection(key) for key in ("saga", "held", "loose"))),
        library_ids=["1:1"],
    )

    assert set(await _rows(database)) == {"elsewhere", "saga"}


async def test_a_managed_collections_kind_is_not_its_servers_to_say(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    async with database.write_session() as session:
        session.add(
            MediaServer(id=2, key="other", title="Other", identity="plex:other")
        )
        await session.flush()
        session.add(
            Library(id="2:1", media_type=MediaType.MOVIE, server_id=2, title="Movies")
        )
        await session.flush()
        row = stored_collection(
            id=1, server_item_id="lead", library_id="2:1", kind=CollectionKind.SMART
        )
        row.copies.append(server_copy("1:1", "saga"))
        session.add(row)
        await session.flush()
        row.rule = managing_rule(1)
    server = Server(_collection("saga"))

    for earlier in ((2,), ()):
        await run(server, earlier=earlier)
        async with database.read_session() as session:
            row = await session.get_one(MediaCollection, 1)
        assert row.kind is CollectionKind.SMART


async def test_a_collection_gone_from_its_server_takes_its_downloads_with_it(
    *, run: RunSync, database: Database, downloads: DownloadQueue
) -> None:
    async with database.write_session() as session:
        session.add_all(
            [
                stored_collection(id=1, server_item_id="gone"),
                stored_collection(id=2, server_item_id="kept"),
            ]
        )
        for number in (1, 2):
            downloads.queue_job(
                session,
                JobTarget(ServerAsset.THEME, "abcDEF12345", collection_id=number),
                "Collection",
            )

    await run(Server(_collection("kept")))

    assert [target.collection_id for target in queued_targets(downloads)] == [2]


@pytest.mark.parametrize("held", [COLLECTIONS_LOCK, "listed", "gone"])
async def test_a_sync_waits_for_an_edit_of_the_collections_it_stores(
    held: str, *, run: RunSync, database: Database, locks: KeyedLock[int | str]
) -> None:
    async with database.write_session() as session:
        rows = {
            key: stored_collection(server_item_id=key) for key in ("listed", "gone")
        }
        session.add_all(rows.values())
    lock = collection_lock(rows[held].id) if held in rows else held

    await waits_for(locks, lock, run(Server(_collection("listed", "m0"))))

    assert set(await _rows(database)) == {"listed"}


async def test_disabling_unmanaged_import_skips_new_collections_and_refreshes_existing(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    await run(Server(_collection("existing", "m0")))
    async with database.write_session() as session:
        settings = await get_app_settings(session)
        settings.collection_import_unmanaged = False
        session.add(settings)
    await run(
        Server(_collection("existing", "m0", "m1"), _collection("new", "m2")),
    )
    rows = await _rows(database)
    assert set(rows) == {"existing"}
    assert rows["existing"].child_count == 2


async def test_imported_text_follows_server_metadata(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    server = Server(
        ServerCollection(
            id="literal",
            title="Literal",
            member_ids=("m0",),
            summary="An {overview}",
            sort_title="01_{literal}",
        )
    )
    await run(server)
    imported = (await _rows(database))["literal"]
    assert imported.summary == "An {overview}"
    assert imported.sort_title == "01_{literal}"
    server.listed = [replace(server.listed[0], summary="Changed {overview}")]
    await run(server)
    refreshed = (await _rows(database))["literal"]
    assert refreshed.summary == "Changed {overview}"
    assert refreshed.summary_source == "Changed {overview}"


@pytest.mark.parametrize(
    ("chosen_by_hand", "held"),
    [(True, "m2"), (False, "m1")],
    ids=["members", "choices"],
)
async def test_what_overture_has_not_sent_yet_survives_a_library_sync(
    *,
    run: RunSync,
    database: Database,
    chosen_by_hand: bool,
    held: str,
) -> None:
    movies = await _seed_movies(database)
    server = Server(_collection("saga", "m0", "m1"))
    await run(server)
    async with database.write_session() as session:
        row = (await _rows(database))["saga"]
        row.title = "Renamed"
        row.rule = CollectionRule(collection_id=stored_id(row))
        if chosen_by_hand:
            row.members_chosen_at = utc_now()
        session.add(row)
        await CollectionRepository(session).replace_members(
            stored_id(row), [movies["m2"]]
        )
    server.listed = [
        replace(_collection("saga", "m1"), thumb_url="https://server.test/new")
    ]
    await run(server)
    refreshed = (await _rows(database))["saga"]
    assert (refreshed.title, server_ref(refreshed, ServerAsset.POSTER)) == (
        "Renamed",
        "https://server.test/new",
    )
    async with database.read_session() as session:
        members = await CollectionItemRepository(session).members(stored_id(refreshed))
    assert [member.id for member in members] == [movies[held]]


UPLOADED = "0" * PHASH_HEX_LENGTH
OTHER = "f" * PHASH_HEX_LENGTH


async def _uploaded_poster(run: RunSync, server: Server, database: Database) -> None:
    """Sync the server's "saga", then record the poster Overture uploaded to it."""
    await _seed_movies(database)
    server.listed = [replace(server.listed[0], thumb_url="https://server.test/1")]
    server.images["https://server.test/1"] = UPLOADED
    await run(server)
    async with database.write_session() as session:
        row = (await _rows(database))["saga"]
        seed_asset(
            row,
            ServerAsset.POSTER,
            upload_hash="a" * 64,
            file_hash="a" * 64,
            fingerprint=UPLOADED,
        )
        session.add(row)


async def _poster_after_sync(
    run: RunSync, server: Server, database: Database, url: str | None
) -> AssetStatus:
    """Sync with the copy showing *url*, and return the poster's status."""
    server.listed = [replace(server.listed[0], thumb_url=url)]
    await run(server)
    return read_asset((await _rows(database))["saga"], ServerAsset.POSTER).status


async def test_an_upload_survives_syncs_while_the_server_still_shows_it(
    *, run: RunSync, database: Database
) -> None:
    """Plex's image URL carries the last edit, so a URL alone proves nothing."""
    server = Server(_collection("saga", "m0"))
    await _uploaded_poster(run, server, database)

    for url in ("https://server.test/1", "https://server.test/edited"):
        server.images[url] = UPLOADED
        status = await _poster_after_sync(run, server, database, url)
        assert status is AssetStatus.COMPLETE
    saga = (await _rows(database))["saga"]
    assert server_ref(saga, ServerAsset.POSTER) == "https://server.test/edited"

    unreadable = await _poster_after_sync(
        run, server, database, "https://server.test/unreadable"
    )
    assert unreadable is AssetStatus.COMPLETE


@pytest.mark.parametrize("url", ["https://server.test/other", None])
async def test_an_image_replaced_on_the_server_is_no_longer_the_one_overture_uploaded(
    url: str | None, *, run: RunSync, database: Database
) -> None:
    server = Server(_collection("saga", "m0"))
    await _uploaded_poster(run, server, database)
    server.images["https://server.test/other"] = OTHER

    replaced = await _poster_after_sync(run, server, database, url)

    assert replaced is AssetStatus.PARTIAL


async def test_managed_collections_keep_overtures_choices_and_outlive_their_server_copy(
    *, run: RunSync, database: Database
) -> None:
    """Overture's sync sends what it manages; only unmanaged ones mirror the server."""
    await _seed_movies(database)
    server = Server(_collection("saga", "m0", "m1"), _collection("loose", "m0"))
    await run(server)
    async with database.write_session() as session:
        row = (await _rows(database))["saga"]
        row.title = "Saga"
        session.add(row)
        session.add(managing_rule(row.id or 0))
    server.listed = [
        replace(server.listed[0], title="Renamed on Plex", member_ids=("m0",)),
        server.listed[1],
    ]
    await run(server)
    saga = (await _rows(database))["saga"]
    assert (saga.title, saga.child_count) == ("Saga", 1)

    server.listed = []
    await run(server)
    async with database.read_session() as session:
        repo = CollectionRepository(session)
        kept = await repo.get(saga.id or 0)
        assert kept is not None
        assert (copy_id(kept), kept.child_count) == (None, 0)
        assert await CollectionItemRepository(session).members(saga.id or 0) == []
        assert [row.title for row in await repo.list_all()] == ["Saga"]


async def test_a_library_sync_keeps_a_separator_a_separator(
    *, run: RunSync, database: Database
) -> None:
    """Plex lists a separator as an empty collection; only Overture knows its role."""
    server = Server(_collection("sep"))
    await run(server)
    async with database.write_session() as session:
        row = (await _rows(database))["sep"]
        row.kind = CollectionKind.SEPARATOR
        session.add(row)
        session.add(managing_rule(row.id or 0))

    await run(server)

    assert (await _rows(database))["sep"].kind is CollectionKind.SEPARATOR


def test_the_copy_on_the_lead_server_leads_whatever_order_libraries_were_saved_in() -> (
    None
):
    row = stored_collection(id=1, title="Requests")
    # Its Jellyfin library was saved first.
    row.copies = [server_copy("2:movies", "j1"), server_copy("1:movies", "p1")]
    listed = [
        ListedCopy(2, ServerCollection(id="j1", title="Requests", member_ids=())),
        ListedCopy(1, ServerCollection(id="p1", title="Requests", member_ids=())),
    ]

    [(owner, copies)] = by_row(listed, [row], [1, 2])

    # Plex leads, so its copy says the collection's images, kind and theme.
    assert owner is row
    assert [copy.key for copy in copies] == [(1, "p1"), (2, "j1")]


async def test_a_server_that_cannot_list_its_collections_keeps_them(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    server = Server(_collection("loose", "m0"))
    await run(server)

    server.collections = Down(server)
    probe = await run(server)

    # The run reports the server and goes on, forgetting none of its collections.
    terminal = probe.terminal()
    assert terminal.status is LifecycleStatus.COMPLETED
    assert terminal.model_dump(mode="json")["log_targets"]["Error"] == 1
    assert set(await _rows(database)) == {"loose"}


async def test_only_a_collection_its_server_says_is_gone_is_forgotten(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    server = Server(*(_collection(name, "m0") for name in ("mine", "loose", "deleted")))
    await run(server)
    mine = (await _rows(database))["mine"]
    async with database.write_session() as session:
        session.add(managing_rule(mine.id or 0))

    # A server still starting lists none of what it holds.
    server.listed, server.unlisted = [], {"mine", "loose"}
    probe = await run(server)

    assert set(await _rows(database)) == {"mine", "loose"}
    assert (await _rows(database))["mine"].child_count == 1
    assert len(_logged(probe, JobOutcome.REMOVED)) == 1


async def test_a_server_that_stops_answering_after_its_list_keeps_its_collections(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    server = Server(_collection("one", "m0"), _collection("two", "m0"))
    await run(server)

    server.listed, server.failing = [], True
    probe = await run(server)

    assert set(await _rows(database)) == {"one", "two"}
    # Each question waits for its retries, so the first failure is the last.
    assert len(server.asked) == 1
    [failed] = _logged(probe, JobOutcome.ERROR)
    assert failed.reason == "Plex is not answering"


@pytest.mark.parametrize("provider_type", [JellyfinProvider, EmbyProvider])
async def test_a_boxset_left_out_of_the_list_stays_while_its_server_finds_it(
    provider_type: type[JellyfinProvider],
    monkeypatch: pytest.MonkeyPatch,
    *,
    run: RunSync,
    app_config: Settings,
    database: Database,
) -> None:
    await _seed_movies(database)
    provider = provider_type(
        server=server_of(app_config, provider_type.server_type),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )
    listed = [_collection(name, "m0") for name in ("held", "deleted")]
    provider.collections = BoxSets(provider.api, listed)
    await run(provider)
    assert set(await _rows(database)) == {"held", "deleted"}

    async def find(item_id: str) -> dict[str, str] | None:
        return {"Id": item_id} if item_id == "held" else None

    monkeypatch.setattr(provider.api, "find", find)
    listed.clear()
    await run(provider)

    assert set(await _rows(database)) == {"held"}


async def test_a_sync_of_one_server_keeps_the_members_another_servers_copy_holds(
    *, run: RunSync, database: Database
) -> None:
    ids = await _seed_movies(database)
    await _seed_second_server(database)
    async with database.write_session() as session:
        only_there = served_item(
            media_type=MediaType.MOVIE,
            title="Jellyfin only",
            server_item_id="j0",
            library_id="2:movies",
        )
        session.add(only_there)
    server = Server(_collection("saga", "m0"))
    await run(server)
    saga = (await _rows(database))["saga"]
    async with database.write_session() as session:
        session.add(managing_rule(saga.id or 0))
        row = await session.get_one(MediaCollection, saga.id)
        row.copies.append(server_copy("2:movies", "box"))
        session.add(row)
        await CollectionRepository(session).replace_members(
            saga.id or 0, [ids["m0"], only_there.id or 0]
        )

    server.listed = [_collection("saga", "m0", "m1")]
    await run(server)

    # Only Plex was read: what its copy holds changes, Jellyfin's stays.
    async with database.read_session() as session:
        members = await CollectionRepository(session).member_ids_in(
            saga.id or 0, {"1:1", "2:movies"}
        )
    assert members == [ids["m0"], ids["m1"], only_there.id]
    assert (await _rows(database))["saga"].child_count == 3


async def test_a_sync_records_the_folder_the_server_keeps_a_collection_in(
    *, run: RunSync, app_config: Settings, database: Database
) -> None:
    await _seed_movies(database)
    async with database.write_session() as session:
        managed = stored_collection(server_item_id="mine", library_id="1:1", id=1)
        session.add(managed)
        await session.flush()
        session.add(managing_rule(1))
    found = [
        replace(_collection(name, "m0"), path=f"/config/{name} [boxset]")
        for name in ("mine", "loose")
    ]

    await run(jellyfin(app_config, *found))

    assert {
        name: row.copies[0].server_path for name, row in (await _rows(database)).items()
    } == {"mine": "/config/mine [boxset]", "loose": "/config/loose [boxset]"}


async def test_emby_collections_are_stored_without_a_theme(
    run: RunSync, app_config: Settings, database: Database
) -> None:
    await _seed_movies(database)

    configure(app_config, type=ServerType.EMBY)
    provider = EmbyProvider(
        server=server_of(app_config, ServerType.EMBY),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )
    boxsets = BoxSets(provider.api, [_collection("saga", "m0")])
    boxsets.themes = None
    provider.collections = boxsets

    await run(provider)

    assert theme_of((await _rows(database))["saga"]).deliveries == []


def _logged(probe: JobProbe, outcome: JobOutcome) -> list[JobLogEntry]:
    """The lines of a run's log that say *outcome*."""
    entries = [
        JobLogEntry.model_validate(payload["log"])
        for _, payload in probe.events
        if payload.get("log")
    ]
    return [entry for entry in entries if entry.outcome is outcome]


async def test_every_server_that_answers_is_read_past_one_that_does_not(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    await _seed_second_server(database)
    server = Server(_collection("plex", "m0"))
    second = Server(_collection("second", library_id="2:movies"))

    await run(server, beside=second)

    assert set(await _rows(database)) == {"plex", "second"}
    server.collections = Down(server)
    second.listed.append(_collection("later", library_id="2:movies"))

    probe = await run(server, beside=second)

    assert set(await _rows(database)) == {"plex", "second", "later"}
    [failed] = _logged(probe, JobOutcome.ERROR)
    assert (failed.server, failed.reason) == (
        TEST_SERVER.title,
        "Plex is not answering",
    )


async def test_a_copy_gone_from_one_server_leaves_the_copy_on_the_other(
    *, run: RunSync, database: Database
) -> None:
    await _seed_movies(database)
    await _seed_second_server(database)
    async with database.write_session() as session:
        managed = stored_collection(
            id=1, title="Managed", server_item_id="p1", library_id="1:1"
        )
        managed.copies.append(server_copy("2:movies", "s1"))
        session.add_all(
            [
                managed,
                stored_collection(
                    id=2, title="Theirs", server_item_id="s2", library_id="2:movies"
                ),
            ]
        )
        await session.flush()
        session.add(managing_rule(1))

    probe = await run(Server(_collection("p1", "m0")), beside=Server())

    async with database.read_session() as session:
        [row] = await CollectionRepository(session).list_all()
    assert (row.title, row.child_count) == ("Managed", 1)
    assert [(copy.server_id, copy.server_item_id) for copy in row.copies] == [
        (1, "p1"),
        (2, None),
    ]
    # The log says which server lost each, and which of them Overture keeps.
    assert [
        (entry.target, entry.server, "keeps it" in entry.reason)
        for entry in _logged(probe, JobOutcome.REMOVED)
    ] == [("Managed", "Second", True), ("Theirs", "Second", False)]


async def test_a_managed_collection_spans_only_the_libraries_chosen_for_it(
    *, run: RunSync, app_config: Settings, database: Database
) -> None:
    await _seed_movies(database)
    async with database.write_session() as session:
        session.add(stored_collection(id=1, server_item_id="mine", library_id="1:1"))
        await session.flush()
        session.add(managing_rule(1))
    # A BoxSet someone added a movie of another library to.
    found = replace(_collection("mine", "m0", "m3"), library_id=None, media_type=None)

    await run(jellyfin(app_config, found))

    assert (await _rows(database))["mine"].library_ids == ["1:1"]


async def test_a_listed_collection_wants_only_the_art_the_settings_choose(
    *, run: RunSync, database: Database
) -> None:
    async with database.write_session() as session:
        settings = await get_app_settings(session)
        settings.collection_backgrounds = False
        session.add(settings)

    await run(Server(_collection("saga")))

    saga = (await _rows(database))["saga"]
    assert read_asset(saga, ServerAsset.BACKGROUND).status is AssetStatus.COMPLETE
    assert read_asset(saga, ServerAsset.POSTER).status is AssetStatus.MISSING

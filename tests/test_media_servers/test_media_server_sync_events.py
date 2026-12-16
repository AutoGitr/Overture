"""Media-server sync library event behavior."""

lazy import os
lazy from collections.abc import AsyncIterator, Callable, Collection
lazy from datetime import UTC, datetime
lazy from pathlib import Path
lazy from typing import Any, cast, override

lazy import pytest
lazy from PIL import Image
lazy from sqlalchemy.ext.asyncio import async_sessionmaker
lazy from sqlmodel import select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import MediaItemCopy
lazy from overture.db.session import Database
lazy from overture.domain import (
    JobOutcome,
    MediaType,
    ServerAsset,
    ServerType,
    TermKind,
)
lazy from overture.media_servers.adapters import ServerItem, SyncItemResult
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin import JellyfinProvider
lazy from overture.repositories.terms import TermRepository
lazy from overture.services.sync.reconciler import LibraryReconciler, ServerTurn
lazy from overture.utils.audio import ThemeAudioMetadata
lazy from overture.utils.failures import UNEXPECTED_FAILURE
lazy from tests.helpers.factories import theme_file_hash
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    copy_ids,
    served_item,
    server_of,
)
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import NoopDownloads, make_local_assets
lazy from tests.helpers.sync_helpers import RecordedReport, sync_full
lazy from tests.helpers.term_helpers import assign


class Provider(JellyfinProvider):
    """A media server listing fixed items; it must never be refreshed."""

    def __init__(self, items: list[ServerItem], *, app_config: Settings) -> None:
        super().__init__(
            server=server_of(app_config, ServerType.JELLYFIN),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        )
        self.items = items
        self.refresh_calls: list[str] = []

    @override
    async def iter_items(
        self, library_ids: list[str] | None = None
    ) -> AsyncIterator[list[ServerItem]]:
        if not library_ids:
            yield self.items
        else:
            yield [item for item in self.items if item.library_id in library_ids]

    @override
    async def refresh_item(
        self, item_id: str, *, unlock: Collection[ServerAsset]
    ) -> None:
        self.refresh_calls.append(item_id)
        raise AssertionError("pull-only sync must not refresh media-server items")


class CreditsProvider(Provider):
    def __init__(
        self,
        credited: dict[str, dict[TermKind, tuple[str, ...]]],
        *,
        app_config: Settings,
    ) -> None:
        super().__init__([], app_config=app_config)
        self.credited = credited
        self.credit_calls: list[list[str]] = []

    @override
    async def get_credits(
        self, server_item_ids: list[str]
    ) -> dict[str, dict[TermKind, tuple[str, ...]]]:
        self.credit_calls.append(server_item_ids)
        return {
            key: self.credited[key] for key in server_item_ids if key in self.credited
        }


def _server_item(
    item_id: str,
    title: str,
    library_id: str = "1:lib1",
    directors: tuple[str, ...] = (),
    folder_path: str | None = None,
    media_type: MediaType = MediaType.MOVIE,
    credits_etag: str | None = None,
) -> ServerItem:
    return ServerItem(
        id=item_id,
        title=title,
        year=1979,
        guids={},
        media_type=media_type,
        poster_url=None,
        background_url=None,
        library_id=library_id,
        credits={TermKind.DIRECTOR: directors} if directors else {},
        credits_etag=credits_etag,
        folder_path=folder_path,
    )


async def test_deferred_credits_are_fetched_only_when_the_etag_changes(
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    async with isolated_session_factory() as session:
        for title, server_id, director in (
            ("Brazil", "same", "Terry Gilliam"),
            ("Alien", "changed", "Someone Else"),
        ):
            movie = served_item(
                media_type=MediaType.MOVIE,
                title=title,
                server_item_id=server_id,
                credits_etag="v1",
            )
            session.add(movie)
            await assign(session, movie, director=[director])
        await session.commit()
    provider = CreditsProvider(
        {
            "changed": {
                TermKind.DIRECTOR: ("Ridley Scott",),
                TermKind.ACTOR: ("Sigourney Weaver",),
            },
            "new": {TermKind.DIRECTOR: ("John Carpenter", "Tommy Lee Wallace")},
            "same": {TermKind.DIRECTOR: ("Wrong",)},
            "show": {
                TermKind.DIRECTOR: ("Episode Director",),
                TermKind.ACTOR: ("Show Actor",),
            },
        },
        app_config=app_config,
    )
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )
    items = [
        _server_item("same", "Brazil", credits_etag="v1"),
        _server_item("changed", "Alien", credits_etag="v2"),
        _server_item("new", "The Thing", credits_etag="v1"),
        _server_item("gone", "Gone", credits_etag="v1"),
        _server_item("inline", "Inline", directors=("Plex Director",)),
        _server_item(
            "show",
            "Show",
            library_id="1:lib-shows",
            media_type=MediaType.SHOW,
            credits_etag="v1",
        ),
    ]

    await reconciler.fill_deferred_credits(provider, items)

    assert provider.credit_calls == [["changed", "new", "gone", "show"]]
    assert [
        (item.credits.get(TermKind.DIRECTOR, ()), item.credits_etag) for item in items
    ] == [
        (("Terry Gilliam",), "v1"),
        (("Ridley Scott",), "v2"),
        (("John Carpenter", "Tommy Lee Wallace"), "v1"),
        ((), None),
        (("Plex Director",), None),
        (("Episode Director",), "v1"),
    ]

    await sync_full(reconciler, items)
    async with isolated_session_factory() as session:
        items = (await session.exec(select(MediaItem))).all()
        directors = await TermRepository(session).values_by_item(
            [item.id or 0 for item in items], TermKind.DIRECTOR
        )
        actors = await TermRepository(session).values_by_item(
            [item.id or 0 for item in items], TermKind.ACTOR
        )
        copies = (await session.exec(select(MediaItemCopy))).all()
        cast = {
            copy.server_item_id: actors.get(copy.media_item_id, []) for copy in copies
        }
        stored = {
            copy.server_item_id: (
                directors.get(copy.media_item_id, []),
                copy.credits_etag,
            )
            for copy in copies
        }
    assert stored["changed"] == (["Ridley Scott"], "v2")
    assert stored["new"] == (["John Carpenter", "Tommy Lee Wallace"], "v1")
    assert stored["gone"] == ([], None)
    # A show keeps its cast; only movies have directors.
    assert stored["show"] == ([], "v1")
    assert (cast["changed"], cast["show"]) == (["Sigourney Weaver"], ["Show Actor"])

    unchanged = [_server_item("changed", "Alien", credits_etag="v2")]
    await reconciler.fill_deferred_credits(provider, unchanged)
    assert len(provider.credit_calls) == 1
    assert unchanged[0].credits[TermKind.ACTOR] == ("Sigourney Weaver",)


async def test_failed_stamp_never_replaces_the_sync_error(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )
    stamped: list[set[int]] = []

    async def reconcile(
        _item: ServerItem, _turn: ServerTurn, _seen: set[int], **_kwargs: object
    ) -> SyncItemResult:
        return SyncItemResult(item_id=42, media_type=MediaType.MOVIE)

    async def report(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("progress failed")

    async def stamp(item_ids: set[int], _server_id: int) -> None:
        stamped.append(set(item_ids))
        raise OSError("disk full")

    monkeypatch.setattr(reconciler, "_reconcile_one", reconcile)
    monkeypatch.setattr(reconciler, "_report", report)
    monkeypatch.setattr(reconciler, "_mark_synced", stamp)
    with pytest.raises(RuntimeError, match="progress failed"):
        await sync_full(reconciler, [_server_item("a", "Alien")])
    assert stamped == [{42}]


async def test_an_items_failure_is_reported_and_the_rest_go_on(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    """An expected failure gives its reason; a bug's is in the log alone."""
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )
    failures = {"a": MediaServerError("The server refused"), "b": KeyError("secret")}

    async def match(item: ServerItem, *_args: object) -> tuple[set[int], None]:
        if item.id in failures:
            raise failures[item.id]
        return set(), None

    monkeypatch.setattr(reconciler, "_match", match)
    reasons: list[str] = []

    class Recording(RecordedReport):
        @override
        async def __call__(
            self, outcome: JobOutcome, target: str, reason: str, /, **kwargs: Any
        ) -> None:
            await super().__call__(outcome, target, reason, **kwargs)
            if outcome is JobOutcome.ERROR:
                reasons.append(reason)

    result, _ = await sync_full(
        reconciler,
        [_server_item(key, key) for key in ("a", "b", "c")],
        report=Recording(),
    )
    assert len(result.created_item_ids) == 1
    assert reasons == ["The server refused", UNEXPECTED_FAILURE]
    [record] = [entry for entry in caplog.records if entry.levelname == "ERROR"]
    assert record.exc_info is not None
    assert record.exc_info[0] is KeyError


@pytest.mark.parametrize("stop_after", [None, 2])
async def test_sync_progress_and_result_share_partial_counters(
    stop_after: int | None,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )
    progress: list[tuple[int, dict[JobOutcome, int]]] = []

    class Recording(RecordedReport):
        @override
        async def __call__(self, *args: Any, **kwargs: Any) -> None:
            await super().__call__(*args, **kwargs)
            progress.append((self.done, dict(self.counts.targets)))

    async def reconcile(
        item: ServerItem, _turn: ServerTurn, _seen: set[int], **_kwargs: object
    ) -> SyncItemResult | str:
        if item.id == "b":
            return "disk unavailable"
        return SyncItemResult(
            item_id=42 if item.id == "a" else 43,
            media_type=MediaType.MOVIE,
            created=item.id == "a",
        )

    monkeypatch.setattr(reconciler, "_reconcile_one", reconcile)
    report = Recording()
    result, _ = await sync_full(
        reconciler,
        [_server_item(key, key) for key in ("a", "b", "c")],
        report=report,
        stop_check=lambda: stop_after is not None and report.done >= stop_after,
    )
    assert result.created_item_ids == [42]
    assert [done for done, _ in progress] == ([1, 2] if stop_after else [1, 2, 3])
    assert progress[-1][1] == {
        JobOutcome.ADDED: 1,
        JobOutcome.ERROR: 1,
        **({} if stop_after else {JobOutcome.UNCHANGED: 1}),
    }


async def test_recent_sync_processes_movies_then_shows_in_title_order(
    *, app_config: Settings, database: Database
) -> None:
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )

    report = RecordedReport()

    # A full sync takes the server's listing order, which lists movie
    # libraries first; recent items arrive in any order and are sorted alike.
    await reconciler.sync_recent(
        [
            _server_item("show-z", "Zulu Show", media_type=MediaType.SHOW),
            _server_item("movie-z", "Zulu Movie"),
            _server_item("show-a", "Alpha Show", media_type=MediaType.SHOW),
            _server_item("movie-a", "Alpha Movie"),
        ],
        ServerTurn(TEST_SERVER_ID),
        report=report,
    )

    assert report.lines == [
        "Added Alpha Movie - new library item",
        "Added Zulu Movie - new library item",
        "Added Alpha Show - new library item",
        "Added Zulu Show - new library item",
    ]


async def test_sync_keeps_distinct_server_items_with_identical_titles(
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    provider = Provider(
        [
            _server_item("original", "All Quiet on the Western Front"),
            _server_item("remake", "All Quiet on the Western Front"),
        ],
        app_config=app_config,
    )
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )
    server_items = [item async for page in provider.iter_items() for item in page]
    _, outcomes = await sync_full(reconciler, server_items)

    async with isolated_session_factory() as session:
        items = list(
            (
                await session.exec(
                    select(MediaItem).where(
                        MediaItem.title == "All Quiet on the Western Front"
                    )
                )
            ).all()
        )

    assert (outcomes[JobOutcome.ADDED], outcomes[JobOutcome.UNCHANGED]) == (2, 0)
    async with database.read_session() as session:
        ids = await copy_ids(session)
    assert {ids[item.id or 0] for item in items} == {"original", "remake"}


async def test_sync_emits_targeted_upserts_and_removals(
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    events: list[tuple[str, object]] = []

    class RecordingPublisher:
        async def broadcast(
            self, event: str, payload: Any = None, **_kwargs: object
        ) -> None:
            events.append((event, payload))

        async def broadcast_built(
            self, builder: Callable[[], tuple[str, Any] | None]
        ) -> bool:
            built = builder()
            if built is None:
                return False
            event, payload = built
            events.append((event, payload))
            return True

    async with isolated_session_factory() as session:
        session.add_all(
            [
                served_item(
                    id=1,
                    media_type=MediaType.MOVIE,
                    title="Removed",
                    server_item_id="removed",
                    library_id="1:lib1",
                ),
                served_item(
                    id=2,
                    media_type=MediaType.MOVIE,
                    title="Revived",
                    server_item_id="revived",
                    library_id="1:lib1",
                    server_removed_at=datetime(2026, 1, 1, tzinfo=UTC),
                ),
                served_item(
                    id=3,
                    media_type=MediaType.MOVIE,
                    title="Changed",
                    server_item_id="changed",
                    library_id="1:lib1",
                ),
                served_item(
                    id=4,
                    media_type=MediaType.MOVIE,
                    title="Skipped",
                    year=1979,
                    server_item_id="skipped",
                    library_id="1:lib1",
                ),
                served_item(
                    id=5,
                    media_type=MediaType.MOVIE,
                    title="Out of Scope",
                    server_item_id="out-of-scope",
                    library_id="1:lib2",
                ),
                preserved := served_item(
                    id=6,
                    media_type=MediaType.MOVIE,
                    title="Preserved Year",
                    year=1980,
                    server_item_id="preserved-year",
                    library_id="1:lib1",
                ),
            ]
        )
        await assign(session, preserved, director=["Existing Director"])
        await session.commit()

    provider = Provider(
        [
            _server_item("revived", "Revived"),
            _server_item("new", "New"),
            _server_item("changed", "Changed", directors=("Ridley Scott",)),
            _server_item("skipped", "Skipped"),
            _server_item(
                "preserved-year", "Preserved Year", directors=("Existing Director",)
            ),
        ],
        app_config=app_config,
    )
    publisher = RecordingPublisher()
    reconciler = LibraryReconciler(
        publisher=publisher,
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )
    pages = provider.iter_items(["1:lib1"])
    server_items = [item async for page in pages for item in page]
    stats, outcomes = await sync_full(reconciler, server_items, library_ids=["1:lib1"])
    lines = outcomes.lines

    async with isolated_session_factory() as session:
        removed = await session.get(MediaItem, 1)
        revived = await session.get(MediaItem, 2)
        changed = await session.get(MediaItem, 3)
        out_of_scope = await session.get(MediaItem, 5)
        preserved_year = await session.get(MediaItem, 6)
        directors = await TermRepository(session).values_by_item(
            [3, 6], TermKind.DIRECTOR
        )

    assert (outcomes[JobOutcome.ADDED], outcomes[JobOutcome.ERROR]) == (1, 0)
    assert stats.created_item_ids
    # Every outcome is one line, and each counter counts exactly its lines.
    assert sorted(lines) == [
        "Added New - new library item",
        "Removed Removed - no longer on the media server; hidden from the library",
        "Unchanged Preserved Year - matches the media server and the local files",
        "Unchanged Skipped - matches the media server and the local files",
        "Updated Changed - changed: metadata",
        "Updated Revived - changed: metadata",
    ]
    assert (
        outcomes[JobOutcome.ADDED],
        outcomes[JobOutcome.UPDATED],
        outcomes[JobOutcome.UNCHANGED],
        outcomes[JobOutcome.REMOVED],
    ) == (1, 2, 2, 1)
    assert outcomes.done == len(server_items) == 5
    assert provider.refresh_calls == []
    assert removed is not None
    assert removed.server_removed_at is not None
    assert revived is not None
    assert revived.server_removed_at is None
    assert changed is not None
    assert directors[3] == ["Ridley Scott"]
    assert changed.year == 1979
    assert preserved_year is not None
    assert preserved_year.year == 1980
    assert directors[6] == ["Existing Director"]
    assert out_of_scope is not None
    assert out_of_scope.server_removed_at is None

    event_names = [event for event, _ in events]
    assert event_names.count("library.item.upserted") == 3
    assert event_names.count("library.item.removed") == 1
    upserted_titles: list[str] = []
    removed_ids: list[int] = []
    for event, raw_payload in events:
        assert isinstance(raw_payload, dict)
        payload = cast("dict[str, Any]", raw_payload)
        if event == "library.item.upserted":
            raw_item = payload["item"]
            assert isinstance(raw_item, dict)
            item_payload = cast("dict[str, Any]", raw_item)
            upserted_titles.append(str(item_payload["title"]))
        if event == "library.item.removed":
            removed_ids.append(int(payload["media_item_id"]))

    # A full sync reconciles in listing order.
    assert sorted(upserted_titles) == ["Changed", "New", "Revived"]
    assert removed_ids == [1]


async def test_sync_emits_upsert_when_only_asset_state_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    events: list[tuple[str, object]] = []

    async def probe(_path: Path) -> ThemeAudioMetadata:
        assert not database.write_lock.locked()
        return ThemeAudioMetadata(duration=35)

    monkeypatch.setattr(
        "overture.services.local_assets.theme.ffprobe_theme_metadata", probe
    )

    class RecordingPublisher:
        async def broadcast(
            self, event: str, payload: Any = None, **_kwargs: object
        ) -> None:
            events.append((event, payload))

        async def broadcast_built(
            self, builder: Callable[[], tuple[str, Any] | None]
        ) -> bool:
            built = builder()
            if built is None:
                return False
            event, payload = built
            events.append((event, payload))
            return True

    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()
    Image.new("RGB", (8, 8), color="red").save(movie_dir / "poster.jpg")
    (movie_dir / "theme.mp3").write_bytes(b"local theme")

    async with isolated_session_factory() as session:
        session.add(
            served_item(
                id=10,
                media_type=MediaType.MOVIE,
                title="Movie",
                year=1979,
                tmdb_id=123,
                folder_path=str(movie_dir),
                server_item_id="movie",
                library_id="1:lib1",
            )
        )
        await session.commit()

    provider = Provider(
        [_server_item("movie", "Movie", folder_path=str(movie_dir))],
        app_config=app_config,
    )
    publisher = RecordingPublisher()
    reconciler = LibraryReconciler(
        publisher=publisher,
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )
    pages = provider.iter_items(["1:lib1"])
    server_items = [item async for page in pages for item in page]
    _, outcomes = await sync_full(reconciler, server_items, library_ids=["1:lib1"])

    assert outcomes[JobOutcome.ERROR] == 0, outcomes.lines
    upserts: list[dict[str, Any]] = [
        payload
        for event, payload in events
        if event == "library.item.upserted" and isinstance(payload, dict)
    ]
    assert len(upserts) == 1
    raw_item = upserts[0]["item"]
    assert isinstance(raw_item, dict)
    item_payload = cast("dict[str, Any]", raw_item)
    # Local files without a recorded link or video are only partly complete.
    assets = item_payload["assets"]
    assert item_payload["art_status"] == "partial"
    assert assets["theme"]["status"] == "partial"
    assert assets["poster"]["file"]["hash"]
    original_hash = assets["theme"]["file"]["hash"]
    assert original_hash

    # Replacing only the theme must publish its new hash, even when presence
    # and saved provenance have not changed.
    events.clear()
    (movie_dir / "theme.mp3").write_bytes(b"replacement theme audio")
    _, outcomes = await sync_full(reconciler, server_items, library_ids=["1:lib1"])
    assert outcomes[JobOutcome.ERROR] == 0, outcomes.lines
    replacements = [
        payload for event, payload in events if event == "library.item.upserted"
    ]
    assert len(replacements) == 1
    replacement = cast("dict[str, Any]", replacements[0])
    replaced_hash = replacement["item"]["assets"]["theme"]["file"]["hash"]
    assert replaced_hash != original_hash

    events.clear()
    await sync_full(reconciler, server_items, library_ids=["1:lib1"])
    assert not [event for event, _ in events if event == "library.item.upserted"]

    # A different folder can contain a different file with identical stat data.
    moved_dir = tmp_path / "Moved"
    moved_dir.mkdir()
    old_stat = (movie_dir / "theme.mp3").stat()
    moved_theme = moved_dir / "theme.mp3"
    moved_theme.write_bytes(b"REPLACEMENT THEME AUDIO")
    os.utime(moved_theme, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    moved_server_item = _server_item("movie", "Movie", folder_path=str(moved_dir))
    moved_server_item.guids = {"tmdb": "123"}
    _, outcomes = await sync_full(
        reconciler,
        [moved_server_item],
        library_ids=["1:lib1"],
    )
    assert outcomes[JobOutcome.ERROR] == 0, outcomes.lines
    async with database.read_session() as session:
        moved_item = await session.get(MediaItem, 10)
        assert moved_item is not None
        assert theme_file_hash(moved_item) != replaced_hash

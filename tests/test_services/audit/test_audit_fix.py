"""Fixing audit findings, and verifying the server took each fix."""

lazy import asyncio
lazy from collections import deque
lazy from collections.abc import Collection, Mapping, Sequence
lazy from dataclasses import replace
lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    JobKind,
    LifecycleStatus,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.plex.collections import PlexCollections
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from overture.schemas.audit import AuditResult, AuditStatus
lazy from overture.schemas.job_snapshots import FindingSelection
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.audit import context as audit_context
lazy from overture.services.audit import fix as module
lazy from overture.services.audit.context import AuditContext
lazy from overture.services.audit.work import AuditTarget
lazy from overture.services.servers.identity import ServerCopy
lazy from overture.services.storage.content import Content
lazy from overture.utils.errors import InvalidRequestError
lazy from tests.helpers.audit_helpers import MakeContext
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import seed_theme, theme_audio
lazy from tests.helpers.media_servers import TEST_SERVER_ID, configure, server_of
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    NoopProviderRegistry,
    finish_run,
    make_runtime,
    make_theme_handler,
    run_findings,
)


class FakeProvider:
    """Record what a fix asks of the media server."""

    def __init__(
        self,
        *,
        refresh_error: Exception | None = None,
        delete_error: Exception | None = None,
    ) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self._refresh_error = refresh_error
        self._delete_error = delete_error

    async def refresh_item(
        self, item_id: str, *, unlock: Collection[ServerAsset]
    ) -> None:
        if self._refresh_error is not None:
            raise self._refresh_error
        self.calls.append(("refresh", item_id, sorted(unlock)))

    async def delete_theme(self, server_item_id: str, theme_id: str | None) -> None:
        self.calls.append(("delete", server_item_id, theme_id))
        if self._delete_error is not None:
            raise self._delete_error


class ServerView:
    """What the fake server shows per audited file: one difference per check.

    The last entry repeats once the list runs out; ``None`` is a match.
    """

    def __init__(
        self, differences: Mapping[tuple[int, str], Sequence[str | None]]
    ) -> None:
        self._differences = {key: deque(value) for key, value in differences.items()}
        self.checks: list[tuple[int, str]] = []

    async def audit_target(
        self, target: AuditTarget, **_kwargs: object
    ) -> list[AuditResult]:
        key = (target.item_id or 0, target.asset)
        self.checks.append(key)
        remaining = self._differences[key]
        difference = remaining.popleft() if len(remaining) > 1 else remaining[0]
        result = AuditResult(
            kind="art",
            item_id=target.item_id,
            art_type=target.asset,
            title=f"item {target.item_id}",
            status=AuditStatus.PHASH_MATCH
            if difference is None
            else AuditStatus.PHASH_MISMATCH,
            reason=difference,
            server_id=TEST_SERVER_ID,
        )
        return [result]


@pytest.fixture(autouse=True)
def immediate_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "CHECK_INTERVAL_SECONDS", 0)


async def _add_items(database: Database, *titles: str) -> None:
    async with database.write_session() as session:
        for item_id, title in enumerate(titles, start=1):
            session.add(MediaItem(id=item_id, media_type=MediaType.MOVIE, title=title))


def _resolve_to(monkeypatch: pytest.MonkeyPatch, ids: Mapping[int, str | None]) -> None:
    async def resolve(
        item_id: int, *_args: object, provider_registry: Any, **_kwargs: object
    ) -> list[ServerCopy]:
        found = ids[item_id]
        provider = provider_registry.get(TEST_SERVER_ID)
        return [] if found is None else [ServerCopy(provider, found)]

    monkeypatch.setattr(audit_context, "resolve_owners", resolve)


def _finding(
    asset: ServerAsset = ServerAsset.POSTER,
    *,
    item_id: int | None = 1,
    collection_id: int | None = None,
    server_id: int | None = TEST_SERVER_ID,
    server_item_id: str | None = "plex-1",
    theme_id: str | None = None,
    refresh_error: str | None = None,
) -> AuditResult:
    """A file an audit found to differ from what a server shows."""
    theme = asset is ServerAsset.THEME
    return AuditResult(
        kind="theme" if theme else "art",
        item_id=item_id if collection_id is None else None,
        collection_id=collection_id,
        art_type=asset,
        status=AuditStatus.THEME_MISMATCH if theme else AuditStatus.PHASH_MISMATCH,
        title="Movie",
        server_id=server_id,
        server_item_id=server_item_id,
        theme_id=theme_id,
        refresh_error=refresh_error,
    )


#: Where a fix can leave a finding, but for the reason it failed.
PENDING, FIXED = "pending", "fixed"


async def _run(
    probe: JobProbe, *findings: AuditResult, provider: Any, context: AuditContext
) -> list[dict[int, str]]:
    """Fix *findings*; return where each save left the findings, by their places."""
    saves: list[dict[int, str]] = []

    async def save(changed: Mapping[int, AuditResult]) -> None:
        saves.append(
            {
                place: FIXED if finding.refreshed else finding.refresh_error or PENDING
                for place, finding in changed.items()
            }
        )

    await probe.run(
        module.run_audit_fix,
        module.plan_fixes(dict(enumerate(findings))),
        context=replace(context, provider_registry=NoopProviderRegistry(provider)),
        save=save,
    )
    return saves


async def test_art_rows_turn_verified_only_once_the_server_shows_the_local_file(
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    await _add_items(database, "Movie")
    _resolve_to(monkeypatch, {1: "plex-1"})
    # The poster is still the old one at the first check.
    server = ServerView({(1, "poster"): ["d=12", None], (1, "background"): [None]})
    monkeypatch.setattr(module, "audit_target", server.audit_target)
    provider = FakeProvider()
    probe = JobProbe(JobKind.AUDIT_FIX, database)

    saves = await _run(
        probe,
        _finding(ServerAsset.POSTER),
        _finding(ServerAsset.BACKGROUND),
        provider=provider,
        context=make_context(),
    )

    # One refresh for the item, unlocking only the slots being fixed.
    assert provider.calls == [("refresh", "plex-1", ["background", "poster"])]
    # Each finding settles on its own check: the background first, then the poster.
    assert saves == [{0: PENDING, 1: PENDING}, {1: FIXED}, {0: FIXED}]
    terminal = probe.terminal()
    payload = terminal.model_dump(mode="json")
    assert terminal.status is LifecycleStatus.COMPLETED
    assert (
        payload["done"],
        payload["total"],
        payload["log_targets"].get("Matched", 0),
    ) == (2, 2, 2)


@pytest.mark.parametrize(
    ("server_id", "difference"),
    [
        (TEST_SERVER_ID, "d=12"),
        # What fails before a server is compared is about none.
        (None, "Local art file is missing"),
        # Another server's copy says nothing about the one that was fixed.
        (9, "The media server no longer holds it"),
    ],
)
async def test_rows_the_server_never_takes_end_unchanged_with_the_latest_difference(
    monkeypatch: pytest.MonkeyPatch,
    server_id: int | None,
    difference: str,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    monkeypatch.setattr(module, "IDLE_TIMEOUT_SECONDS", 0)
    await _add_items(database, "Movie")
    _resolve_to(monkeypatch, {1: "plex-1"})
    shown = _finding(server_id=server_id).model_copy(update={"reason": difference})

    async def audited(*_args: object, **_kwargs: object) -> list[AuditResult]:
        return [shown]

    monkeypatch.setattr(module, "audit_target", audited)
    probe = JobProbe(JobKind.AUDIT_FIX, database)

    saves = await _run(
        probe,
        _finding(),
        provider=FakeProvider(),
        context=make_context(),
    )

    assert saves[-1] == {0: f"Still differs after refresh: {difference}"}
    payload = probe.terminal().model_dump(mode="json")
    assert (
        payload["done"],
        payload["log_targets"].get("Mismatch", 0),
        payload["log_targets"].get("Matched", 0),
    ) == (1, 1, 0)


async def test_a_stopped_fix_lets_the_server_finish_and_leaves_the_rest(
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    await _add_items(database, "Movie")
    _resolve_to(monkeypatch, {1: "plex-1"})
    server = ServerView({(1, "poster"): ["d=12"]})
    monkeypatch.setattr(module, "audit_target", server.audit_target)
    probe = JobProbe(JobKind.AUDIT_FIX, database)
    asked, answered = asyncio.Event(), asyncio.Event()

    class SlowProvider(FakeProvider):
        @override
        async def refresh_item(
            self, item_id: str, *, unlock: Collection[ServerAsset]
        ) -> None:
            asked.set()
            await answered.wait()
            await super().refresh_item(item_id, unlock=unlock)

    provider = SlowProvider()
    fixing = asyncio.create_task(
        _run(
            probe,
            _finding(),
            provider=provider,
            context=make_context(),
        )
    )
    await asked.wait()
    assert probe.slot.stop()
    await asyncio.sleep(0)
    answered.set()

    assert await fixing == [{0: PENDING}]
    assert provider.calls == [("refresh", "plex-1", ["poster"])]
    assert server.checks == []
    assert probe.terminal().status is LifecycleStatus.STOPPED


async def test_themes_are_deleted_before_one_refresh_that_unlocks_the_theme(
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    await _add_items(database, "Show")
    _resolve_to(monkeypatch, {1: "jf-1"})
    monkeypatch.setattr(
        module, "audit_target", ServerView({(1, "theme"): [None]}).audit_target
    )
    provider = FakeProvider()
    probe = JobProbe(JobKind.AUDIT_FIX, database)

    saves = await _run(
        probe,
        _finding(ServerAsset.THEME, server_item_id="jf-1", theme_id="theme-a"),
        _finding(ServerAsset.THEME, server_item_id="jf-1", theme_id="theme-b"),
        provider=provider,
        context=make_context(),
    )

    assert provider.calls == [
        ("delete", "jf-1", "theme-a"),
        ("delete", "jf-1", "theme-b"),
        ("refresh", "jf-1", ["theme"]),
    ]
    assert saves[-1] == {0: FIXED, 1: FIXED}
    # Both server themes belong to one local file, so the run fixes one target.
    assert probe.terminal().model_dump(mode="json")["total"] == 1


async def test_a_failed_theme_delete_skips_the_refresh_and_marks_its_rows(
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    await _add_items(database, "Show")
    _resolve_to(monkeypatch, {1: "jf-1"})
    server = ServerView({(1, "theme"): [None]})
    monkeypatch.setattr(module, "audit_target", server.audit_target)
    provider = FakeProvider(
        delete_error=MediaServerError("Media server returned an error")
    )
    probe = JobProbe(JobKind.AUDIT_FIX, database)

    saves = await _run(
        probe,
        _finding(ServerAsset.THEME, server_item_id="jf-1", theme_id="theme-a"),
        provider=provider,
        context=make_context(),
    )

    assert provider.calls == [("delete", "jf-1", "theme-a")]
    assert saves[-1] == {0: "Media server returned an error"}
    assert server.checks == []
    assert probe.terminal().model_dump(mode="json")["log_targets"].get("Error", 0) == 1


async def test_fix_failures_settle_as_errors_without_a_check(
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    await _add_items(database, "Unresolved", "Refused", "Replaced")
    _resolve_to(monkeypatch, {1: None, 2: "plex-2", 3: "plex-4"})
    server = ServerView({})
    monkeypatch.setattr(module, "audit_target", server.audit_target)
    provider = FakeProvider(refresh_error=MediaServerError("Media server is offline"))
    probe = JobProbe(JobKind.AUDIT_FIX, database)

    saves = await _run(
        probe,
        _finding(item_id=1, server_item_id="plex-1"),
        _finding(item_id=2, server_item_id="plex-2"),
        _finding(item_id=3, server_item_id="plex-3"),
        provider=provider,
        context=make_context(),
    )

    assert saves[-1] == {
        0: "Could not resolve media-server item ID",
        1: "Media server is offline",
        2: "Could not resolve media-server item ID",
    }
    assert server.checks == []
    payload = probe.terminal().model_dump(mode="json")
    assert (payload["done"], payload["log_targets"].get("Error", 0)) == (3, 3)


async def test_the_service_fixes_art_and_themes_in_one_run_and_marks_the_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    await _add_items(database, "Movie")
    _resolve_to(monkeypatch, {1: "plex-1"})
    monkeypatch.setattr(
        module,
        "audit_target",
        ServerView({(1, "poster"): [None], (1, "theme"): [None]}).audit_target,
    )
    provider = FakeProvider()
    runtime = make_runtime(
        config_dir=tmp_path,
        app_config=app_config,
        database=database,
        provider_registry=NoopProviderRegistry(provider),
    )
    audit = runtime.jobs[JobKind.AUDIT]
    chosen = await finish_run(
        audit,
        database,
        _finding(refresh_error="Still differs after refresh: d=12"),
        _finding(ServerAsset.BACKGROUND),
        _finding(ServerAsset.THEME, theme_id="theme-a"),
    )

    response = await runtime.audit.fix(
        FindingSelection(run_id=chosen.run_id, findings=[0, 2])
    )
    await runtime.jobs[JobKind.AUDIT_FIX].wait_idle()

    assert response.status == "started"
    # One item is refreshed once, unlocking both fixed assets.
    assert provider.calls == [
        ("delete", "plex-1", "theme-a"),
        ("refresh", "plex-1", ["poster", "theme"]),
    ]
    assert [
        (row["art_type"], row["refreshed"], row["refresh_error"])
        for row in await run_findings(audit, database)
    ] == [("poster", True, None), ("background", None, None), ("theme", True, None)]


class Reuploads(CollectionArtService):
    """Record which collection images a fix sends again."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, ArtType]] = []

    @override
    async def reupload(self, collection_id: int, art_type: ArtType) -> None:
        self.sent.append((collection_id, art_type))


async def test_a_collection_image_is_uploaded_again_then_verified(
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    async with database.write_session() as session:
        session.add(
            stored_collection(
                id=4,
                server_item_id="box",
                media_type=MediaType.MOVIE,
                title="Saga",
            )
        )

    async def audited(target: AuditTarget, **_kwargs: object) -> list[AuditResult]:
        assert target == AuditTarget(ServerAsset.POSTER, collection_id=4)
        return [
            AuditResult(
                kind="art",
                collection_id=4,
                art_type=target.asset,
                title="Saga",
                status=AuditStatus.PHASH_MATCH,
                server_id=TEST_SERVER_ID,
            )
        ]

    monkeypatch.setattr(module, "audit_target", audited)
    reuploads = Reuploads()
    provider = FakeProvider()

    saves = await _run(
        JobProbe(JobKind.AUDIT_FIX, database),
        _finding(collection_id=4),
        provider=provider,
        context=replace(
            make_context(),
            collection_art=reuploads,
        ),
    )

    assert reuploads.sent == [(4, ArtType.POSTER)]
    # Nothing of an item is refreshed for a collection.
    assert provider.calls == []
    assert saves == [{0: PENDING}, {0: FIXED}]


async def test_a_collection_image_fixed_across_servers_uploads_once(
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    async with database.write_session() as session:
        session.add(
            stored_collection(
                id=4,
                server_item_id="box",
                media_type=MediaType.MOVIE,
                title="Saga",
            )
        )

    async def audited(target: AuditTarget, **_kwargs: object) -> list[AuditResult]:
        assert target == AuditTarget(ServerAsset.POSTER, collection_id=4)
        return [
            AuditResult(
                kind="art",
                collection_id=4,
                art_type=target.asset,
                title="Saga",
                status=AuditStatus.PHASH_MATCH,
                server_id=server_id,
            )
            for server_id in (1, 2)
        ]

    monkeypatch.setattr(module, "audit_target", audited)
    reuploads = Reuploads()

    saves = await _run(
        JobProbe(JobKind.AUDIT_FIX, database),
        _finding(collection_id=4, server_id=1),
        _finding(collection_id=4, server_id=2),
        provider=FakeProvider(),
        context=replace(
            make_context(),
            collection_art=reuploads,
        ),
    )

    assert reuploads.sent == [(4, ArtType.POSTER)]
    assert saves == [{0: PENDING, 1: PENDING}, {0: FIXED, 1: FIXED}]


class _FakeCollectionThemeResolver:
    def __init__(self, audio_bytes: bytes, fingerprint: str) -> None:
        self._audio_bytes = audio_bytes
        self._fingerprint = fingerprint

    async def download_audio(
        self,
        youtube_id: str,
        min_duration: int = 30,
        max_duration: int = 300,
        progress_callback: object = None,
        *,
        normalize_loudness: bool = False,
    ) -> tuple[Content, str | None]:
        del youtube_id, min_duration, max_duration, progress_callback
        del normalize_loudness
        return theme_audio(self._audio_bytes, self._fingerprint, 90), "Saga Theme"


async def test_a_plex_collection_theme_is_uploaded_again_then_verified(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
    make_context: MakeContext,
) -> None:
    uploaded: list[tuple[str, bytes]] = []

    class Themes(PlexCollections):
        @override
        async def upload(self, server_item_id: str, mp3_bytes: bytes) -> str:
            uploaded.append((server_item_id, mp3_bytes))
            return "/library/metadata/box/theme/2"

    async with database.write_session() as session:
        session.add(
            seed_theme(
                stored_collection(
                    id=4,
                    server_item_id="box",
                    media_type=MediaType.MOVIE,
                    title="Saga",
                ),
                "VENZKx1iFzA",
                uploaded_as="/library/metadata/box/theme/1",
            )
        )

    async def audited(target: AuditTarget, **_kwargs: object) -> list[AuditResult]:
        assert target == AuditTarget(ServerAsset.THEME, collection_id=4)
        return [
            AuditResult(
                kind="theme",
                collection_id=4,
                art_type=ServerAsset.THEME,
                title="Saga",
                status=AuditStatus.THEME_MATCH,
                server_id=TEST_SERVER_ID,
                server_item_id="box",
            )
        ]

    monkeypatch.setattr(module, "audit_target", audited)
    provider = PlexProvider(
        server_of(app_config), server_id=TEST_SERVER_ID, app_config=app_config
    )
    provider.collections = Themes(provider)
    handler = make_theme_handler(
        _FakeCollectionThemeResolver(b"new-mp3", "new-fp"), provider, database=database
    )
    saves = await _run(
        JobProbe(JobKind.AUDIT_FIX, database),
        _finding(ServerAsset.THEME, collection_id=4, server_item_id="box"),
        provider=provider,
        context=replace(
            make_context(),
            theme_handler=handler,
        ),
    )

    assert uploaded == [("box", b"new-mp3")]
    async with database.read_session() as session:
        stored = await session.get(type(stored_collection(server_item_id="x")), 4)
        assert stored is not None
        assert read_asset(stored, ServerAsset.THEME).fingerprint == "new-fp"
    assert saves == [{0: PENDING}, {0: FIXED}]


async def test_a_jellyfin_collection_theme_is_written_to_folder_then_verified(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
    make_context: MakeContext,
) -> None:
    refreshed: list[str] = []

    class JellyfinThemeProvider(JellyfinProvider):
        @override
        async def refresh_item(
            self, item_id: str, *, unlock: Collection[ServerAsset]
        ) -> None:
            del unlock
            refreshed.append(item_id)

    folder = tmp_path / "Saga [boxset]"
    folder.mkdir()
    configure(app_config, type=ServerType.JELLYFIN, collections_path=tmp_path)
    async with database.write_session() as session:
        session.add(
            seed_theme(
                stored_collection(
                    id=4,
                    server_item_id="box",
                    media_type=MediaType.MOVIE,
                    title="Saga",
                    server_path="/config/collections/Saga [boxset]",
                ),
                "VENZKx1iFzA",
            )
        )

    async def audited(target: AuditTarget, **_kwargs: object) -> list[AuditResult]:
        assert target == AuditTarget(ServerAsset.THEME, collection_id=4)
        assert (folder / "theme.mp3").read_bytes() == b"jf-mp3"
        return [
            AuditResult(
                kind="theme",
                collection_id=4,
                art_type=ServerAsset.THEME,
                title="Saga",
                status=AuditStatus.THEME_MATCH,
                server_id=TEST_SERVER_ID,
                server_item_id="box",
            )
        ]

    monkeypatch.setattr(module, "audit_target", audited)
    provider = JellyfinThemeProvider(
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )
    handler = make_theme_handler(
        _FakeCollectionThemeResolver(b"jf-mp3", "jf-fp"), provider, database=database
    )
    saves = await _run(
        JobProbe(JobKind.AUDIT_FIX, database),
        _finding(ServerAsset.THEME, collection_id=4, server_item_id="box"),
        provider=provider,
        context=replace(
            make_context(),
            theme_handler=handler,
        ),
    )

    assert refreshed == ["box"]
    assert saves == [{0: PENDING}, {0: FIXED}]


async def test_a_fix_keeps_checking_until_the_server_takes_it(
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    """A failed check, or a server that shows nothing yet, is not the end of it."""
    await _add_items(database, "Movie")
    _resolve_to(monkeypatch, {1: "jf-1"})
    server = ServerView({(1, "theme"): [None]})
    failed = _finding(ServerAsset.THEME, server_id=None)
    answers = deque([[failed], []])

    async def audit_target(target: AuditTarget, **options: object) -> list[AuditResult]:
        if answers:
            return answers.popleft()
        return await server.audit_target(target, **options)

    monkeypatch.setattr(module, "audit_target", audit_target)
    provider = FakeProvider()
    probe = JobProbe(JobKind.AUDIT_FIX, database)

    saves = await _run(
        probe,
        _finding(ServerAsset.THEME, server_item_id="jf-1"),
        provider=provider,
        context=make_context(),
    )

    # The server has no theme to delete, so it is only refreshed.
    assert provider.calls == [("refresh", "jf-1", ["theme"])]
    assert saves[-1] == {0: FIXED}


async def test_a_fix_of_what_is_gone_fails_at_once(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    runtime = make_runtime(
        config_dir=tmp_path,
        app_config=app_config,
        database=database,
        provider_registry=NoopProviderRegistry(FakeProvider()),
    )
    audit = runtime.jobs[JobKind.AUDIT]
    chosen = await finish_run(
        audit,
        database,
        _finding(server_id=9),
        _finding(item_id=7),
        _finding(collection_id=7),
        _finding(ServerAsset.THEME, collection_id=7),
    )

    await runtime.audit.fix(chosen)
    await runtime.jobs[JobKind.AUDIT_FIX].wait_idle()

    assert [row["refresh_error"] for row in await run_findings(audit, database)] == [
        "That media server is no longer configured in MEDIA_SERVERS",
        "Could not resolve media-server item ID",
        "Collection not found",
        "Collection not found",
    ]


def test_a_finding_about_no_server_cannot_be_fixed() -> None:
    with pytest.raises(InvalidRequestError, match=r"No media server holds Movie"):
        module.plan_fixes({0: _finding(server_id=None, server_item_id=None)})

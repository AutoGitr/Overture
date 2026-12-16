"""Request model and pure router helper coverage."""

lazy import re
lazy from collections.abc import Sequence
lazy from pathlib import Path
lazy from typing import Any

lazy import pytest
lazy from fastapi import FastAPI
lazy from fastapi.routing import APIRoute
lazy from fastapi.testclient import TestClient
lazy from pydantic import ValidationError
lazy from starlette.routing import BaseRoute

lazy from overture.config import Settings
lazy from overture.db.ledger import place_local, select_theme
lazy from overture.db.models.catalog import CatalogCollection
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import SeasonCopy
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ASSETS_MATCH_THRESHOLD_DEFAULT,
    CURRENT_SELECTION,
    DEFAULT_ART_SOURCE_ORDER,
    DEFAULT_THEME_SOURCE_ORDER,
    MATCH_THRESHOLD_DEFAULT,
    MATCH_THRESHOLD_MAX,
    ArtRunSource,
    ArtType,
    AssetStatus,
    MediaType,
    RecentUnit,
    ServerAsset,
    ServerType,
    ThemeIdSource,
    ThemeRunSource,
)
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.main import health_router
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.routers import art as art_router
lazy from overture.routers import collections as collections_router
lazy from overture.routers import library as library_router
lazy from overture.routers import media_server as media_server_router
lazy from overture.routers import settings as settings_router
lazy from overture.routers.art import SaveArtRequest
lazy from overture.routers.sync import SyncRunRequest, SyncScheduleWrite
lazy from overture.schemas.app import HealthResponse, ReadinessResponse
lazy from overture.schemas.asset_runs import (
    ArtRunRequest,
    AssetsArtConfig,
    AssetsRequest,
    AssetsThemeConfig,
    ThemeRunRequest,
)
lazy from overture.schemas.assets import (
    ArtAssetSummary,
    ThemeAssetSummary,
    TitleAssetsSummary,
)
lazy from overture.schemas.audit import (
    AuditRefreshTarget,
    AuditRequest,
    AuditStatus,
    AuditThemeDeleteTarget,
    FixAuditRequest,
)
lazy from overture.schemas.common import SaveSelectionResponse
lazy from overture.schemas.library import (
    LibrarySectionRead,
    MediaItemListResponse,
    MediaItemSummary,
    folder_roots_response,
)
lazy from overture.schemas.media_server import ServerLibraryRead
lazy from overture.schemas.settings import ConnectivityStatusResponse
lazy from overture.schemas.themes import (
    SearchRequest,
    SelectThemeRequest,
)
lazy from overture.services import settings as settings_service
lazy from overture.services.art.targets import target_label
lazy from overture.services.asset_runs.plan import kinds
lazy from overture.services.audit.work import (
    AuditTarget,
    item_audit_work,
    item_in_selected_roots,
)
lazy from overture.services.auth.credentials import API_KEY_HEADER
lazy from overture.services.collection_policy.effective import resolve_policy
lazy from overture.services.collections.reader import collection_read
lazy from overture.services.items.reads import (
    ItemFacts,
    media_item_read_from_model,
    season_read_from_model,
)
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.assets import season_poster_candidates
lazy from overture.utils.path import real_path
lazy from tests.helpers.collection_helpers import shown_on_server, stored_collection
lazy from tests.helpers.factories import MediaItemFactory, SeasonFactory, seed_asset
lazy from tests.helpers.runtime_helpers import make_runtime


class TestRestResponseContracts:
    def test_remaining_generic_json_routes_use_explicit_response_models(self) -> None:
        libraries_route = _route_by_path(
            media_server_router.router.routes,
            "/media-server/libraries",
        )
        connectivity_route = _route_by_path(
            settings_router.router.routes,
            "/settings/connectivity",
        )

        assert libraries_route.response_model == list[ServerLibraryRead]
        assert connectivity_route.response_model is ConnectivityStatusResponse

    def test_app_level_json_routes_use_explicit_response_models(self) -> None:
        health_route = _route_by_path(health_router.routes, "/health")
        ready_route = _route_by_path(health_router.routes, "/ready")

        assert health_route.response_model is HealthResponse
        assert ready_route.response_model is ReadinessResponse

    def test_openapi_renders_without_dependency_parameters(
        self, *, test_app: FastAPI
    ) -> None:
        schema = test_app.openapi()

        leaked_parameters = [
            (path, method, parameter["name"])
            for path, operations in schema["paths"].items()
            for method, operation in operations.items()
            for parameter in operation.get("parameters", [])
            if parameter["name"]
            in {
                "db",
                "runtime",
                "art",
                "library",
                "sync",
                "audit",
                "collections",
                "themes",
                "backups",
                "catalog",
                "schedules",
                "renamer",
                "provider_registry",
                "tmdb",
                "events",
                "database",
                "app_config",
                "auth",
            }
        ]

        assert leaked_parameters == []

    def test_a_route_that_needs_signing_in_says_what_it_answers_without(
        self, *, test_app: FastAPI
    ) -> None:
        """Clients and the schema fuzzer read the refusals from the schema.

        A route that needs signing in names the session and API key schemes
        ``require_auth`` reads, so the schema shows which they are; every other
        route says it is public.
        """
        operations = [
            (path, method, operation)
            for path, methods in test_app.openapi()["paths"].items()
            for method, operation in methods.items()
        ]
        guarded = [
            (path, method, operation)
            for path, method, operation in operations
            if operation["security"] == [{"Session": []}, {"ApiKey": []}]
        ]
        assert {
            (path, method)
            for path, method, operation in operations
            if operation["security"] == []
        } == {
            ("/api/auth/config", "get"),
            ("/api/auth/login", "post"),
            ("/api/auth/logout", "post"),
            ("/api/auth/oidc/callback", "get"),
            ("/api/auth/oidc/login", "get"),
            ("/api/health", "get"),
            ("/api/ready", "get"),
        }
        assert len(guarded) > len(operations) / 2
        assert [
            (path, method)
            for path, method, operation in guarded
            if not {"401", "403"} <= set(operation["responses"])
        ] == []

    def test_every_operation_naming_a_scheme_refuses_a_request_without_it(
        self, *, test_app: FastAPI, client: TestClient
    ) -> None:
        """What the schema calls signed in, the API enforces, route by route."""
        paths: dict[str, dict[str, dict[str, Any]]] = test_app.openapi()["paths"]
        operations = [
            (method, re.sub(r"\{[^}]+\}", "1", path))
            for path, methods in paths.items()
            for method, operation in methods.items()
            # An empty requirement makes signing in optional.
            if operation["security"] and {} not in operation["security"]
        ]
        assert operations
        for headers in ({}, {API_KEY_HEADER: "not-a-key"}):
            answered = {
                (method, path): client.request(
                    method, path, headers=headers
                ).status_code
                for method, path in operations
            }
            # A change without a session is refused by the CSRF check first.
            assert {
                key: status
                for key, status in answered.items()
                if status not in {401, 403}
            } == {}

    def test_non_json_routes_are_documented_response_model_exemptions(self) -> None:
        non_json_paths = {
            "/library/items/{item_id}/provider-art",
            "/library/seasons/{season_id}/provider-art",
            "/library/seasons/{season_id}/local-image",
            "/library/items/{item_id}/local-image/{art_type}",
            "/collections/{collection_id}/image/{art_type}",
            "/collections/{collection_id}/local-image/{art_type}",
            "/collections/{collection_id}/art/{art_type}/generated/{style}",
        }
        routes = [
            route
            for module in (
                media_server_router,
                settings_router,
                art_router,
                library_router,
                collections_router,
            )
            for route in module.router.routes
            if isinstance(route, APIRoute)
        ]

        missing_response_models = {
            route.path for route in routes if route.response_model is None
        }

        assert missing_response_models == non_json_paths

    def test_public_response_models_reject_unknown_fields(self) -> None:
        with pytest.raises(ValidationError):
            ServerLibraryRead.model_validate(
                {"key": "1", "title": "Movies", "type": "movie", "unknown": True}
            )

        with pytest.raises(ValidationError):
            ConnectivityStatusResponse.model_validate(
                {"media_server": True, "tmdb": True, "api_key": "secret"}
            )

    async def test_settings_connectivity_returns_the_probed_status(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        app_config: Settings,
        database: Database,
    ) -> None:
        async def fake_status(
            _provider_registry: ProviderRegistry,
            _tmdb_client: TMDBClient,
        ) -> ConnectivityStatusResponse:
            return ConnectivityStatusResponse(media_server=True, tmdb=False)

        monkeypatch.setattr(settings_service, "get_service_status", fake_status)

        runtime = make_runtime(
            config_dir=tmp_path, app_config=app_config, database=database
        )
        response = await settings_router.check_connectivity(runtime.settings_service())

        assert response == ConnectivityStatusResponse(media_server=True, tmdb=False)


class TestLibraryResponseMappers:
    def test_media_item_mapper_shows_each_asset_its_file_and_status(
        self, media_item_factory: MediaItemFactory
    ) -> None:
        """Each asset is one object at the public API boundary."""
        stored = media_item_factory(
            id=7,
            folder_path="/movies/Movie",
            art={
                "poster": {
                    "url": "https://images.test/poster.jpg",
                    "file_hash": "p-hash",
                    "fingerprint": "p-phash",
                    "width": 600,
                    "height": 900,
                },
                "background": {
                    "url": "https://images.test/bg.jpg",
                    "file_hash": "b-hash",
                    "width": 1920,
                    "height": 1080,
                },
            },
        )
        read = media_item_read_from_model(stored, ItemFacts(assets=stored, seasons=[]))

        poster = read.assets.poster
        assert poster.url == "https://images.test/poster.jpg"
        assert poster.content_hash == "p-hash"
        assert poster.file is not None
        assert (poster.file.hash, poster.file.fingerprint) == ("p-hash", "p-phash")
        assert (poster.file.width, poster.file.height) == (600, 900)
        assert [(row.server_id, row.delivered) for row in poster.deliveries] == [
            (None, True)
        ]
        background = read.assets.background
        assert background.file is not None
        assert (background.file.width, background.file.height) == (1920, 1080)
        assert poster.status is AssetStatus.COMPLETE
        assert read.art_status is AssetStatus.COMPLETE

    def test_media_item_mapper_shows_absent_assets_as_missing(
        self, media_item_factory: MediaItemFactory
    ) -> None:
        """An item with no asset rows serialises them blank, not raising."""
        stored = media_item_factory(id=8)
        read = media_item_read_from_model(stored, ItemFacts(assets=stored, seasons=[]))

        assert read.assets.poster.url is None
        assert read.assets.poster.file is None
        assert read.art_status is AssetStatus.MISSING
        assert read.assets.theme.status is AssetStatus.MISSING

    @pytest.mark.parametrize(
        ("file_hash", "status"),
        [(None, AssetStatus.PARTIAL), ("h", AssetStatus.COMPLETE)],
    )
    def test_season_mapper_reports_poster_completeness(
        self,
        season_factory: SeasonFactory,
        file_hash: str | None,
        status: AssetStatus,
    ) -> None:
        season = season_factory(id=2)
        place_local(season, (ServerAsset.SEASON_POSTER,), folder=True)
        seed_asset(
            season,
            ServerAsset.SEASON_POSTER,
            url="https://x/s.jpg",
            file_hash=file_hash,
        )
        assert season_read_from_model(season, None).poster.status is status

    def test_library_collection_mappers_build_stable_response_models(
        self, media_item_factory: MediaItemFactory, season_factory: SeasonFactory
    ) -> None:
        stored = media_item_factory(id=1, media_type=MediaType.MOVIE, title="Movie")
        item = media_item_read_from_model(stored, ItemFacts(assets=stored, seasons=[]))
        season = season_read_from_model(
            season_factory(
                id=2,
                media_item_id=1,
                season_num=1,
                episode_count=3,
                art={"season_poster": {"url": "https://images.test/s.jpg"}},
            ),
            SeasonCopy(
                season_id=2, server_id=1, server_item_id="x2", poster_version="v"
            ),
        )

        summary = MediaItemSummary(
            id=item.id,
            media_type=item.media_type,
            title=item.title,
            assets=TitleAssetsSummary(
                poster=ArtAssetSummary(status=AssetStatus.MISSING),
                background=ArtAssetSummary(status=AssetStatus.MISSING),
                theme=ThemeAssetSummary(status=AssetStatus.MISSING),
            ),
        )
        assert MediaItemListResponse(items=[summary], total=1).total == 1
        library = LibrarySectionRead(
            id="movies",
            title="Movies",
            media_type=MediaType.MOVIE,
            server_id=1,
            count=5,
        )
        assert library.count == 5
        assert folder_roots_response({"movies": ["/movies"]}).shows == []
        assert season.episode_count == 3
        assert season.poster.url == "https://images.test/s.jpg"
        # The lead server's poster is named by its version; a title without a
        # copy shows none.
        assert season.server_poster_version == "v"
        assert item.server_poster_version is None


class TestCollectionResponseMappers:
    @staticmethod
    def _row(thumb: str = "provider-thumb") -> MediaCollection:
        row = stored_collection(
            id=1,
            server_item_id="abc",
            media_type=MediaType.MOVIE,
            title="Collection",
            summary="Summary",
            child_count=3,
            monitored=False,
            tmdb_collection_id=10,
        )
        select_theme(
            row,
            "abcDEF12345",
            source=ThemeIdSource.DOWNLOAD,
            title="Collection Theme",
            duration=120,
        )
        return shown_on_server(
            row, poster=thumb, background="provider-art", theme="/themes/abc"
        )

    def test_collection_mapper_combines_server_state_provenance_and_catalog(
        self,
    ) -> None:
        catalog = CatalogCollection(
            tmdb_id=10, title="Star Wars Collection", youtube_id_themerrdb="a" * 11
        )
        row = self._row()
        settings = AppSettings()
        policy = resolve_policy(settings)
        read = collection_read(
            row, catalog, policy, copies=row.copies, settings=settings
        )

        assert read.server_poster_version is not None
        assert read.server_background_version is not None
        versions = read.server_poster_version + read.server_background_version
        assert "provider" not in versions
        # A replaced server image gets a new version; the same one keeps its version.
        replaced = self._row(thumb="provider-thumb-2")
        renamed = collection_read(
            replaced, None, policy, copies=replaced.copies, settings=settings
        )
        assert renamed.server_poster_version is not None
        assert renamed.server_poster_version != read.server_poster_version
        assert renamed.server_background_version == read.server_background_version
        theme = read.assets.theme
        assert [row.present for row in theme.deliveries] == [True]
        assert theme.youtube_id == "abcDEF12345"
        assert read.monitored is False
        assert read.tmdb_collection_id == 10
        assert (read.catalog_complete, read.catalog_themerrdb) == (
            False,
            True,
        )
        assert renamed.catalog_themerrdb is False


class TestThemeResponseMappers:
    @pytest.mark.parametrize(
        ("job", "status"),
        [
            (("job-1", True), "enqueued"),
            (("job-1", False), "existing"),
            (None, "selected"),
        ],
    )
    def test_save_selection_mapper_reports_the_job_or_a_bare_selection(
        self, job: tuple[str, bool] | None, status: str
    ) -> None:
        assert SaveSelectionResponse.of(job) == SaveSelectionResponse.model_validate(
            {"job_id": job[0] if job else None, "status": status}
        )


def _route_by_path(routes: Sequence[BaseRoute], path: str) -> APIRoute:
    """Return a route from a router route list."""
    for route in routes:
        if isinstance(route, APIRoute) and route.path == path:
            return route
    raise AssertionError(f"Missing route: {path}")


class TestArtRequestContract:
    """Which slot an art request names is settled by the route, not a body field.

    The art type and the match threshold are route parameters, so FastAPI
    rejects a bad one before any handler runs - there is no hand-written
    validator left to test.
    """

    @staticmethod
    def _parameter(
        path: str, method: str, name: str, *, test_app: FastAPI
    ) -> dict[str, Any]:
        operation = test_app.openapi()["paths"][path][method]
        return next(
            parameter
            for parameter in operation["parameters"]
            if parameter["name"] == name
        )

    def test_art_type_is_a_path_enum_of_exactly_the_known_slots(
        self, *, test_app: FastAPI
    ) -> None:
        schema = test_app.openapi()
        art_type = self._parameter(
            "/api/library/items/{item_id}/art/{art_type}",
            "put",
            "art_type",
            test_app=test_app,
        )
        enum_name = art_type["schema"]["$ref"].rsplit("/", 1)[-1]
        declared = schema["components"]["schemas"][enum_name]["enum"]

        assert set(declared) == {art_type.value for art_type in ArtType}

    def test_match_threshold_is_bounded_by_the_route(
        self, *, test_app: FastAPI
    ) -> None:
        threshold = self._parameter(
            "/api/library/items/{item_id}/art/{art_type}/match",
            "post",
            "threshold",
            test_app=test_app,
        )

        assert threshold["schema"]["minimum"] == 0
        assert threshold["schema"]["maximum"] == MATCH_THRESHOLD_MAX
        assert threshold["schema"]["default"] == MATCH_THRESHOLD_DEFAULT

    def test_save_body_carries_only_the_picture(self) -> None:
        assert set(SaveArtRequest.model_fields) == {
            "url",
            "upload_hash",
            "generated",
            "title_only",
            "width",
            "height",
        }

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"url": "https://img.test/a.jpg", "upload_hash": "a" * 64},
            {"url": "https://img.test/a.jpg", "generated": "dark"},
        ],
    )
    def test_save_body_names_exactly_one_picture(self, body: dict[str, str]) -> None:
        with pytest.raises(ValidationError, match="a link, an uploaded image or"):
            SaveArtRequest.model_validate(body)


class TestAssetsRequestContract:
    def test_assets_request_shares_libraries_and_skip_settings(self) -> None:
        request = AssetsRequest(
            library_ids=["1", "1", "2"],
            skip_recent_val=2,
            skip_recent_unit=RecentUnit.DAYS,
            art=AssetsArtConfig(
                source_order=[ArtRunSource.OVERTUREDB, CURRENT_SELECTION]
            ),
            themes=AssetsThemeConfig(
                source_order=[CURRENT_SELECTION, ThemeRunSource.YOUTUBE_SEARCH]
            ),
        )

        assert request.library_ids == ["1", "2"]
        assert request.art_request() == ArtRunRequest(
            library_ids=["1", "2"],
            skip_recent_val=2,
            skip_recent_unit=RecentUnit.DAYS,
            art_types=[ArtType.POSTER, ArtType.BACKGROUND],
            source_order=[ArtRunSource.OVERTUREDB, CURRENT_SELECTION],
            threshold=ASSETS_MATCH_THRESHOLD_DEFAULT,
        )
        assert request.theme_request() == ThemeRunRequest(
            library_ids=["1", "2"],
            skip_recent_val=2,
            skip_recent_unit=RecentUnit.DAYS,
            source_order=[CURRENT_SELECTION, ThemeRunSource.YOUTUBE_SEARCH],
        )

    def test_assets_request_requires_a_selected_workflow(self) -> None:
        with pytest.raises(ValidationError):
            AssetsRequest()

    def test_assets_art_request_defaults_and_deduplicates_library_ids(self) -> None:
        request = ArtRunRequest(library_ids=["1", "1", "2"])

        assert request.library_ids == ["1", "2"]
        assert request.art_types == ["poster", "background"]
        assert request.source_order == list(DEFAULT_ART_SOURCE_ORDER)

    def test_assets_art_request_deduplicates_source_order(self) -> None:
        request = ArtRunRequest(
            source_order=[
                ArtRunSource.OVERTUREDB,
                CURRENT_SELECTION,
                ArtRunSource.LOCAL_ART_MATCHING,
                ArtRunSource.OVERTUREDB,
                CURRENT_SELECTION,
            ],
        )

        assert request.source_order == [
            "overturedb",
            "current_selection",
            "local_art_matching",
        ]

    def test_assets_art_request_rejects_invalid_values(self) -> None:
        invalid_cases: list[dict[str, Any]] = [
            {"art_types": ["theme"]},
            {"library_ids": [""]},
            {"library_ids": ["x" * 129]},
            {"library_ids": [str(i) for i in range(201)]},
            {"skip_recent_val": -1},
            {"skip_recent_unit": "weeks"},
            {"source_order": []},
            {"source_order": ["remote_first"]},
            # What a slot holds always has a place in the order.
            {"source_order": ["overturedb", "local_art_matching"]},
            {"threshold": -2},
            {"threshold": 33},
        ]
        for payload in invalid_cases:
            with pytest.raises(ValidationError):
                ArtRunRequest.model_validate(payload)

    def test_assets_themes_request_deduplicates_and_validates_library_ids(self) -> None:
        assert ThemeRunRequest(library_ids=["movies", "movies", "tv"]).library_ids == [
            "movies",
            "tv",
        ]
        assert ThemeRunRequest().source_order == list(DEFAULT_THEME_SOURCE_ORDER)
        assert ThemeRunRequest().skip_recent_val == 0
        assert ThemeRunRequest().skip_recent_unit == "hours"
        assert ThemeRunRequest(
            source_order=[
                ThemeRunSource.OVERTUREDB,
                ThemeRunSource.YOUTUBE_SEARCH,
                ThemeRunSource.OVERTUREDB,
                CURRENT_SELECTION,
            ],
        ).source_order == ["overturedb", "youtube_search", "current_selection"]

        for library_ids in ([""], ["x" * 129], [str(i) for i in range(201)]):
            with pytest.raises(ValidationError):
                ThemeRunRequest(library_ids=library_ids)
        for source_order in ([], ["local_art_matching"], ["overturedb"]):
            with pytest.raises(ValidationError):
                ThemeRunRequest.model_validate({"source_order": source_order})
        for payload in ({"skip_recent_val": -1}, {"skip_recent_unit": "weeks"}):
            with pytest.raises(ValidationError):
                ThemeRunRequest.model_validate(payload)

    def test_run_label_helper_covers_item_and_season_scope(self) -> None:
        item = MediaItem(
            id=1,
            media_type=MediaType.SHOW,
            title="Show",
        )
        season = Season(season_num=2, media_item_id=1)

        assert target_label(item) == "Show"
        assert target_label(item, season=season) == "Show S02"

    def test_art_runs_list_poster_before_background_then_season_posters(self) -> None:
        request = ArtRunRequest(
            art_types=[ArtType.SEASON_POSTER, ArtType.BACKGROUND, ArtType.POSTER]
        )
        assert kinds(request) == [
            ServerAsset.POSTER,
            ServerAsset.BACKGROUND,
            ServerAsset.SEASON_POSTER,
        ]


class TestSyncAndThemeRequestContract:
    def test_sync_requests_validate_library_ids_and_interval(self) -> None:
        assert SyncRunRequest(library_ids=["1", "1"]).library_ids == ["1"]
        valid_config: dict[str, object] = {
            "mode": "incremental",
            "library_ids": ["1", "1"],
            "download_overturedb_art": True,
            "download_themes": "overturedb_themerrdb",
        }
        valid_schedule = {
            "name": " Hourly  poll ",
            "enabled": True,
            "cron_expression": "0 * * * *",
            "config": valid_config,
        }
        schedule = SyncScheduleWrite.model_validate(valid_schedule)
        assert schedule.name == "Hourly poll"
        assert schedule.config.library_ids == ["1"]
        assert schedule.config.download_overturedb_art is True
        assert schedule.config.download_themes == "overturedb_themerrdb"

        def with_config(**changes: object) -> dict[str, object]:
            return {**valid_schedule, "config": {**valid_config, **changes}}

        invalid_cases = [
            lambda: SyncRunRequest.model_validate({"direction": "pull"}),
            lambda: SyncRunRequest(library_ids=[""]),
            lambda: SyncRunRequest(library_ids=["x" * 129]),
            lambda: SyncRunRequest(library_ids=[str(i) for i in range(201)]),
            lambda: SyncScheduleWrite.model_validate({}),
            lambda: SyncScheduleWrite.model_validate(
                {**valid_schedule, "direction": "pull"}
            ),
            lambda: SyncScheduleWrite.model_validate({**valid_schedule, "name": " "}),
            lambda: SyncScheduleWrite.model_validate(with_config(library_ids=[""])),
            lambda: SyncScheduleWrite.model_validate(
                with_config(library_ids=["x" * 129])
            ),
            lambda: SyncScheduleWrite.model_validate(
                with_config(library_ids=[str(i) for i in range(201)])
            ),
            lambda: SyncScheduleWrite.model_validate(with_config(mode="hourly")),
            lambda: SyncScheduleWrite.model_validate(with_config(mode="full")),
        ]
        for factory in invalid_cases:
            with pytest.raises(ValidationError):
                factory()

    def test_theme_requests_validate_limit_and_youtube_id(self) -> None:
        assert SearchRequest(query="theme", limit=50).limit == 50
        assert SelectThemeRequest(youtube_id="abcDEF123_4").youtube_id == "abcDEF123_4"

        for factory in (
            lambda: SearchRequest(query="theme", limit=0),
            lambda: SearchRequest(query="theme", limit=51),
            lambda: SelectThemeRequest(youtube_id="too-short"),
            lambda: SelectThemeRequest(youtube_id="invalid!!!!"),
        ):
            with pytest.raises(ValidationError):
                factory()


class TestAuditContract:
    def test_audit_request_deduplicates_and_rejects_invalid(self) -> None:
        request = AuditRequest(
            art_types=[ArtType.POSTER, ArtType.POSTER, ArtType.SEASON_POSTER]
        )

        assert request.art_types == ["poster", "season_poster"]
        for art_type in ("theme", "unsupported"):
            with pytest.raises(ValidationError):
                AuditRequest.model_validate({"art_types": [art_type]})

    def test_fix_request_preserves_both_target_lists(self) -> None:
        fix = FixAuditRequest.model_validate(
            {
                "targets": [{"item_id": 1, "art_type": "poster", "server_id": 1}],
                "themes": [
                    {
                        "item_id": 1,
                        "server_id": 1,
                        "server_item_id": "s",
                        "theme_id": "t",
                    }
                ],
                "snapshot_finished_at": "2026-01-01T01:00:00Z",
            }
        )

        assert fix.targets == [
            AuditRefreshTarget(server_id=1, item_id=1, art_type=ArtType.POSTER)
        ]
        assert fix.themes == [
            AuditThemeDeleteTarget(
                server_id=1, item_id=1, server_item_id="s", theme_id="t"
            )
        ]
        collection_fix = FixAuditRequest.model_validate(
            {
                "themes": [
                    {
                        "collection_id": 4,
                        "server_id": 1,
                        "server_item_id": "box",
                    }
                ],
                "snapshot_finished_at": "2026-01-01T01:00:00Z",
            }
        )
        assert collection_fix.themes == [
            AuditThemeDeleteTarget(server_id=1, collection_id=4, server_item_id="box")
        ]
        with pytest.raises(ValidationError, match="Name an item or a collection"):
            AuditThemeDeleteTarget.model_validate(
                {"server_id": 1, "server_item_id": "box"}
            )
        with pytest.raises(ValidationError, match="Name an item or a collection"):
            AuditThemeDeleteTarget.model_validate(
                {
                    "item_id": 1,
                    "collection_id": 4,
                    "server_id": 1,
                    "server_item_id": "box",
                }
            )

    def test_fix_request_needs_a_finding(self) -> None:
        with pytest.raises(ValidationError, match="at least one finding"):
            FixAuditRequest.model_validate(
                {"snapshot_finished_at": "2026-01-01T01:00:00Z"}
            )

    def test_selected_root_and_target_label_helpers(self) -> None:
        item = MediaItem(
            id=1,
            media_type=MediaType.MOVIE,
            title="Movie",
            folder_path=str(Path("/media/movies/Movie")),
        )
        season = Season(media_item_id=1, season_num=1)

        movies, tv = (Path(real_path(root)) for root in ("/media/movies", "/media/tv"))
        assert item_in_selected_roots(item, [movies]) is True
        assert item_in_selected_roots(item, [tv]) is False
        assert (
            item_in_selected_roots(
                MediaItem(media_type=MediaType.MOVIE, title="No Folder"), [movies]
            )
            is False
        )

        assert target_label(item, season=season) == "Movie S01"
        assert target_label(item) == "Movie"

    def test_only_matching_audit_findings_need_no_fix(self) -> None:
        assert {status for status in AuditStatus if status.matched} == {
            AuditStatus.PHASH_MATCH,
            AuditStatus.THEME_MATCH,
        }

    def test_item_audit_work_lists_local_assets_in_result_order(
        self, tmp_path: Path, *, app_config: Settings
    ) -> None:
        folder = tmp_path / "Show"
        season_folder = folder / "Season 01"
        season_folder.mkdir(parents=True)
        for name in ("theme.mp3", "background.jpg", "poster.jpg"):
            (folder / name).write_bytes(b"asset")
        poster_name = season_poster_candidates(ServerType.PLEX, 1)[0]
        (season_folder / poster_name).write_bytes(b"season")
        item = MediaItem(
            id=1, media_type=MediaType.SHOW, title="Show", folder_path=str(folder)
        )
        seasons = [
            Season(id=7, media_item_id=1, season_num=1),
            # No local poster, so no target.
            Season(id=8, media_item_id=1, season_num=2),
        ]

        # Whatever order the art types were chosen in.
        assert item_audit_work(
            item,
            [ArtType.BACKGROUND, ArtType.SEASON_POSTER, ArtType.POSTER],
            check_themes=True,
            seasons=seasons,
            asset_storage=AssetStorage(app_config=app_config),
        ) == [
            AuditTarget(1, ArtType.POSTER),
            AuditTarget(1, ArtType.BACKGROUND),
            AuditTarget(1, ArtType.SEASON_POSTER, 7),
            AuditTarget(1),
        ]

    def test_item_audit_work_includes_only_local_assets(
        self, tmp_path: Path, *, app_config: Settings
    ) -> None:
        folder = tmp_path / "Movie"
        folder.mkdir()
        (folder / "poster.jpg").write_bytes(b"poster")
        (folder / "theme.mp3").write_bytes(b"theme")
        item = MediaItem(
            id=1,
            media_type=MediaType.MOVIE,
            title="Movie",
            folder_path=str(folder),
        )

        assert item_audit_work(
            item,
            [ArtType.POSTER, ArtType.BACKGROUND],
            check_themes=True,
            seasons=[],
            asset_storage=AssetStorage(app_config=app_config),
        ) == [
            AuditTarget(1, ArtType.POSTER),
            AuditTarget(1),
        ]

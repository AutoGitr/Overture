"""FastAPI application coverage using TestClient."""

lazy from collections import deque
lazy from collections.abc import Awaitable, Callable, Iterator, Sequence
lazy from pathlib import Path
lazy from types import SimpleNamespace
lazy from typing import Any, cast, override

lazy import pytest
lazy from fastapi import FastAPI, WebSocket
lazy from fastapi.testclient import TestClient
lazy from pydantic import SecretStr
lazy from sqlmodel import QueuePool
lazy from starlette.websockets import WebSocketDisconnect

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, MediaType
lazy from overture.main import (
    APP_VERSION,
    MAX_REQUEST_BODY,
    create_app,
    websocket_endpoint,
)
lazy from overture.schemas.themes import ThemeSearchResult
lazy from overture.services.auth.credentials import CSRF_COOKIE, CSRF_HEADER
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.utils.passwords import hash_password
lazy from overture.ws.connection_manager import ConnectionManager
lazy from tests.helpers.factories import seed_asset
lazy from tests.helpers.runtime_helpers import make_runtime


@pytest.fixture
def client(*, test_app: FastAPI) -> Iterator[TestClient]:
    test_client = TestClient(test_app)
    try:
        yield test_client
    finally:
        test_client.close()


def test_health_returns_public_status_and_request_id(client: TestClient) -> None:
    response = client.get("/api/health", headers={"X-Request-ID": "rid-health"})

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "rid-health"
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == APP_VERSION
    assert "python" in body
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    directives = response.headers["Content-Security-Policy"].split("; ")
    assert "font-src 'self'" in directives
    assert "style-src 'self' 'unsafe-inline'" in directives
    assert (
        "frame-src https://www.youtube-nocookie.com"
        in response.headers["Content-Security-Policy"]
    )


@pytest.mark.parametrize("query", ["", "?limit=1", "?limit=50"])
def test_theme_search_accepts_defaults_and_limit_boundaries(
    authenticated_client: TestClient, query: str
) -> None:
    response = authenticated_client.get(f"/api/themes/search{query}")
    assert response.status_code == 200
    assert response.json() == {"results": []}


def test_theme_search_reads_every_repeated_video_id(
    authenticated_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    searched: list[Sequence[str] | None] = []

    async def search(
        _resolver: YouTubeResolver,
        _query: str = "",
        _limit: int = 10,
        video_ids: Sequence[str] | None = None,
        *,
        wait: bool = True,
    ) -> list[ThemeSearchResult]:
        del wait
        searched.append(video_ids)
        return []

    monkeypatch.setattr(YouTubeResolver, "search", search)
    response = authenticated_client.get(
        "/api/themes/search?video_ids=abcdefghijk&video_ids=bbcdefghijk"
    )

    assert response.status_code == 200
    assert searched == [["abcdefghijk", "bbcdefghijk"]]


@pytest.mark.parametrize("query", ["limit=0", "limit=51", "video_ids=invalid"])
def test_theme_search_preserves_model_field_constraints(
    authenticated_client: TestClient, query: str
) -> None:
    response = authenticated_client.get(f"/api/themes/search?{query}")
    assert response.status_code == 422


def test_a_body_past_the_limit_is_refused_before_anyone_signs_in(
    client: TestClient,
) -> None:
    response = client.post(
        "/api/auth/login",
        content=b"{" + b" " * MAX_REQUEST_BODY + b"}",
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 413
    assert response.text == "Content Too Large"


@pytest.mark.parametrize("content", ["", "null", "{}"])
def test_assets_stop_accepts_omitted_null_and_default_bodies(
    authenticated_client: TestClient, auth_headers: dict[str, str], content: str
) -> None:
    response = authenticated_client.post(
        "/api/assets/stop",
        content=content,
        headers={**auth_headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 200


def test_login_rejects_explicit_null_body(client: TestClient) -> None:
    response = client.post(
        "/api/auth/login",
        content="null",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422


def test_docs_and_openapi_require_authentication(
    client: TestClient, *, session_token: str
) -> None:
    assert client.get("/api/docs").status_code == 401
    assert client.get("/api/openapi.json").status_code == 401

    client.cookies.set("overture_token", session_token)

    docs_response = client.get("/api/docs")
    assert docs_response.status_code == 200
    assert "swagger-ui" in docs_response.text.lower()
    csp = docs_response.headers["Content-Security-Policy"]
    assert "https://cdn.jsdelivr.net" in csp

    openapi_response = client.get("/api/openapi.json")
    assert openapi_response.status_code == 200
    assert openapi_response.json()["info"]["title"] == "Overture"


def test_auth_me_reports_anonymous_and_cookie_authenticated_users(
    client: TestClient, *, session_token: str
) -> None:
    response = client.get("/api/auth/me")
    assert response.status_code == 200
    assert response.json() == {
        "authenticated": False,
    }

    client.cookies.set("overture_token", session_token)
    response = client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json() == {
        "authenticated": True,
    }


def test_login_rejects_invalid_credentials_without_setting_cookie(
    client: TestClient,
) -> None:
    response = client.post(
        "/api/auth/login",
        json={"password": "wrong-password"},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid credentials"}
    assert "overture_token" not in response.cookies


def test_validation_errors_never_echo_what_was_sent(client: TestClient) -> None:
    response = client.post(
        "/api/auth/login",
        json={"password": {"raw": "secret"}},
    )

    assert response.status_code == 422
    assert "secret" not in response.text
    errors = response.json()["detail"]
    assert {"body", "password"} <= {part for error in errors for part in error["loc"]}
    assert all(set(error) == {"loc", "msg", "type"} for error in errors)


def test_csrf_runs_before_authenticated_mutating_routes(client: TestClient) -> None:
    response = client.post(
        "/api/renamer/scan",
        headers={"X-Request-ID": "rid-csrf"},
        json={},
    )

    assert response.status_code == 403
    assert response.headers["X-Request-ID"] == "rid-csrf"
    assert response.json() == {"detail": "Invalid CSRF token"}


def test_without_sign_in_another_sites_page_cannot_change_anything(
    app_config: Settings, database: Database, tmp_path: Path
) -> None:
    open_config = app_config.model_copy(update={"AUTH_MODE": "none"})
    runtime = make_runtime(
        config_dir=tmp_path, app_config=open_config, database=database
    )
    open_client = TestClient(create_app(runtime))
    try:
        refused = open_client.post(
            "/api/auth/logout", headers={"Origin": "http://elsewhere.example"}
        )
        own = open_client.post(
            "/api/auth/logout", headers={"Origin": "http://testserver"}
        )
        scripted = open_client.post("/api/auth/logout")
    finally:
        open_client.close()

    assert (refused.status_code, refused.json()) == (
        403,
        {"detail": "Cross-site request refused"},
    )
    assert own.status_code < 400
    assert scripted.status_code < 400


def test_without_sign_in_a_stale_api_key_is_no_reason_to_refuse(
    app_config: Settings, database: Database, tmp_path: Path
) -> None:
    open_config = app_config.model_copy(update={"AUTH_MODE": "none"})
    runtime = make_runtime(
        config_dir=tmp_path, app_config=open_config, database=database
    )
    open_client = TestClient(create_app(runtime))
    try:
        response = open_client.get(
            "/api/settings", headers={"X-Api-Key": "deleted-key"}
        )
    finally:
        open_client.close()

    assert response.status_code == 200


def test_mutating_route_with_valid_csrf_still_requires_auth(
    client: TestClient,
) -> None:
    client.cookies.set(CSRF_COOKIE, "same-token")
    response = client.post(
        "/api/renamer/scan",
        headers={CSRF_HEADER: "same-token"},
        json={},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


def test_websocket_without_auth_cookie_is_rejected(client: TestClient) -> None:
    with (
        pytest.raises(WebSocketDisconnect) as exc,
        client.websocket_connect("/ws", headers={"Origin": "http://testserver"}),
    ):
        pass

    assert exc.value.code == 4001


def test_websocket_rejects_missing_and_cross_origin_requests(
    client: TestClient, *, session_token: str
) -> None:
    client.cookies.set("overture_token", session_token)

    with pytest.raises(WebSocketDisconnect) as missing, client.websocket_connect("/ws"):
        pass
    assert missing.value.code == 4003

    with (
        pytest.raises(WebSocketDisconnect) as cross_origin,
        client.websocket_connect("/ws", headers={"Origin": "https://attacker.example"}),
    ):
        pass
    assert cross_origin.value.code == 4003


def test_password_reset_rejects_old_session_for_http_and_websocket(
    tmp_path: Path, app_config: Settings, database: Database, session_token: str
) -> None:
    changed = app_config.model_copy(
        update={"APP_PASSWORD_HASH": SecretStr(hash_password("a new long password"))}
    )
    runtime = make_runtime(config_dir=tmp_path, app_config=changed, database=database)
    restarted = TestClient(create_app(runtime))
    try:
        restarted.cookies.set("overture_token", session_token)
        assert restarted.get("/api/auth/me").json() == {"authenticated": False}
        with (
            pytest.raises(WebSocketDisconnect) as rejected,
            restarted.websocket_connect("/ws", headers={"Origin": "http://testserver"}),
        ):
            pass
        assert rejected.value.code == 4001
    finally:
        restarted.close()


async def test_websocket_ignores_non_object_client_messages(
    tmp_path: Path, *, app_config: Settings, session_token: str, database: Database
) -> None:
    class MalformedClient:
        def __init__(self) -> None:
            self.accepted = False
            self.cookies = {"overture_token": session_token}
            self.headers = {"origin": "http://testserver", "host": "testserver"}
            self.url = type("Url", (), {"scheme": "ws"})()
            self.messages: deque[object] = deque([[]])

        async def accept(self) -> None:
            self.accepted = True

        async def receive_json(self) -> object:
            if self.messages:
                return self.messages.popleft()
            raise WebSocketDisconnect

    client = MalformedClient()
    manager = ConnectionManager()
    runtime = make_runtime(
        config_dir=tmp_path,
        websockets=manager,
        app_config=app_config,
        database=database,
    )

    await websocket_endpoint(cast("WebSocket", client), runtime)

    assert client.accepted is True
    assert manager.active_connections == 0


def test_provider_art_rejects_invalid_type(
    client: TestClient, *, session_token: str
) -> None:
    client.cookies.set("overture_token", session_token)

    unknown = client.get("/api/library/items/1/provider-art?type=thumb")
    season_slot = client.get("/api/library/items/1/provider-art?type=season_poster")

    assert unknown.status_code == 422
    assert season_slot.status_code == 422
    assert season_slot.json() == {"detail": "An item has no season artwork"}


async def test_local_image_returns_its_connection_before_rendering_thumbnail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    client: TestClient,
    database: Database,
    session_token: str,
) -> None:
    pool = database.engine.pool
    assert isinstance(pool, QueuePool)
    async with database.write_session() as session:
        item = MediaItem(
            id=1,
            media_type=MediaType.MOVIE,
            title="Movie",
            folder_path=str(tmp_path),
        )
        seed_asset(item, ArtType.POSTER, file_hash="a" * 64)
        session.add(item)

    checked_out: list[int] = []

    def fail_render(_path: Path, _bounds: tuple[int, int]) -> bytes:
        checked_out.append(pool.checkedout())
        return b""

    original = tmp_path / "cache" / "originals" / "aa" / f"{'a' * 64}.jpg"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"")
    monkeypatch.setattr("overture.services.image_workers.render_thumb", fail_render)
    client.cookies.set("overture_token", session_token)

    response = client.get("/api/library/items/1/local-image/poster?size=display")

    assert response.status_code == 200
    assert checked_out == [0]


def test_image_routes_reject_an_unknown_size(
    client: TestClient, *, session_token: str
) -> None:
    client.cookies.set("overture_token", session_token)

    for path in (
        "/api/library/items/1/local-image/poster?size=huge",
        "/api/library/items/1/provider-art?size=huge",
        "/api/library/seasons/1/provider-art?size=huge",
        "/api/collections/1/image/poster?size=huge",
    ):
        assert client.get(path).status_code == 422, path


class ScriptedClient:
    """A browser that sends what it is told to, then disconnects."""

    def __init__(
        self,
        token: str,
        *messages: object,
        on_accept: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        self.cookies = {"overture_token": token}
        self.headers = {"origin": "http://testserver", "host": "testserver"}
        self.url = SimpleNamespace(scheme="ws")
        self.messages = deque(messages)
        self.closed: list[int] = []
        self._on_accept = on_accept

    async def accept(self) -> None:
        if self._on_accept is not None:
            await self._on_accept()

    async def close(self, code: int = 1000, reason: str = "") -> None:
        del reason
        self.closed.append(code)

    async def send_text(self, _text: str) -> None:
        pass

    async def receive_json(self) -> object:
        message = self.messages.popleft() if self.messages else WebSocketDisconnect()
        if isinstance(message, Exception):
            raise message
        return message


async def test_a_browser_may_ask_for_the_state_again(
    tmp_path: Path, *, app_config: Settings, session_token: str, database: Database
) -> None:
    sent: list[object] = []

    class Hub(ConnectionManager):
        @override
        async def send_realtime_snapshot(self, websocket: Any, builder: Any) -> None:
            sent.append(websocket)

    client = ScriptedClient(session_token, {"event": "client.resync"})
    runtime = make_runtime(
        config_dir=tmp_path, websockets=Hub(), app_config=app_config, database=database
    )

    await websocket_endpoint(cast("WebSocket", client), runtime)

    assert sent == [client]


@pytest.mark.parametrize(
    ("failure", "code"), [(TimeoutError(), 4001), (ValueError("not JSON"), None)]
)
async def test_an_expired_session_or_a_broken_message_ends_the_socket(
    failure: Exception,
    code: int | None,
    tmp_path: Path,
    *,
    app_config: Settings,
    session_token: str,
    database: Database,
) -> None:
    client = ScriptedClient(session_token, failure)
    manager = ConnectionManager()
    runtime = make_runtime(
        config_dir=tmp_path,
        websockets=manager,
        app_config=app_config,
        database=database,
    )

    await websocket_endpoint(cast("WebSocket", client), runtime)

    assert manager.active_connections == 0
    assert (code in client.closed) is (code is not None)


async def test_a_session_revoked_while_its_socket_connects_receives_nothing(
    tmp_path: Path, *, app_config: Settings, session_token: str, database: Database
) -> None:
    manager = ConnectionManager()
    runtime = make_runtime(
        config_dir=tmp_path,
        websockets=manager,
        app_config=app_config,
        database=database,
    )
    client = ScriptedClient(
        session_token,
        {"event": "never read"},
        on_accept=lambda: runtime.auth.revoke(SecretStr(session_token)),
    )

    await websocket_endpoint(cast("WebSocket", client), runtime)

    assert len(client.messages) == 1
    assert manager.active_connections == 0

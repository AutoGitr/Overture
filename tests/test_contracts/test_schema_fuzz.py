"""Every operation the API offers answers as its schema says, whatever it is asked.

Schemathesis generates requests from the OpenAPI schema itself, so a new
route is fuzzed the day it is added: no response may be a server error, and
every response must have the status, headers and body the schema declares.
Changes run against the test database and the test media servers, which no
request reaches, so a job they start fails as it would with every server
offline. ``FUZZ_EXAMPLES`` asks for more examples, as the weekly run does.
"""

# Schemathesis types its checks and schema over a ``Case`` it leaves generic,
# so their types are partly unknown to Pyright and ty.
# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false
# pyright: reportUntypedFunctionDecorator=false

lazy import json
lazy from collections.abc import Iterator
lazy from functools import partial
lazy from pathlib import Path
lazy from typing import Annotated, Any, cast

lazy import httpx2
lazy import pytest
lazy import schemathesis
lazy from anyio.from_thread import BlockingPortal, start_blocking_portal
lazy from fastapi import FastAPI, params
lazy from fastapi.dependencies.utils import get_flat_params
lazy from fastapi.routing import APIRoute, iter_route_contexts
lazy from hypothesis import HealthCheck, settings
lazy from pydantic import TypeAdapter, ValidationError
lazy from pydantic.fields import FieldInfo
lazy from schemathesis.checks import not_a_server_error
lazy from schemathesis.core.transport import CallOutcome
lazy from schemathesis.specs.openapi.checks import (
    allow_header_conformance,
    ignored_auth,
    negative_data_rejection,
    unsupported_method,
)
lazy from sqlmodel import SQLModel

lazy from overture.services.auth.credentials import CSRF_COOKIE, SESSION_COOKIE

#: Checks that hold Overture to what it does not do, each with why.
NOT_CHECKED = [
    # The fuzzer is signed in with a session cookie, which the check cannot
    # take away to try a request without credentials; test_router_contracts
    # sends every operation that needs signing in without them.
    ignored_auth,
    # Authentication answers before routing, so an undeclared method sent with
    # a wrong API key is refused with 401 rather than told 405.
    unsupported_method,
    # Starlette lists in ``Allow`` the methods of the first route of a path,
    # and each method of a path is a route of its own.
    allow_header_conformance,
    # A declared 502 or 503 is a server's or integration's answer, passed on;
    # Overture's own failure is a 500, which the test checks itself.
    not_a_server_error,
]
#: The issue type of a refusal by a validator Overture writes, which states a
#: rule the schema cannot. Any other issue is a constraint the schema omits.
RULE = "value_error"

#: Operations left out, each with why.
NOT_FUZZED = {
    # Signing out would leave every later example refused as signed out;
    # tests/test_auth covers it.
    "/api/auth/logout",
}
#: The operation whose own answer to a wrong password is 401.
SIGN_IN = "/api/auth/login"

#: Every operation of the schema the app serves, which the contracts check keeps
#: equal to the app's own. Read as the tests are collected, so each operation is
#: a test of its own and parallel workers share the run.
schema = schemathesis.openapi.from_path(
    Path(__file__).resolve().parents[2] / "openapi" / "overture.json"
).exclude(path=list(NOT_FUZZED))


@schema.hook
def classify_call_outcome(
    _context: object, _case: object, response: Any
) -> CallOutcome | None:
    """Tell a refusal by a rule of Overture's own from one by the schema.

    A rule no schema can state, such as one field or another, refuses a
    request the schema allows. Any other refusal of one is a constraint the
    schema omits, which ``positive_data_acceptance`` reports.
    """
    if response.status_code in {400, 415}:
        return CallOutcome.CONFLICT
    if response.status_code == 422:
        detail = response.json()["detail"]
        if not isinstance(detail, list) or {issue["type"] for issue in detail} <= {
            RULE
        }:
            return CallOutcome.CONFLICT
    return None


class RunningClient:
    """A client that sends each example to the app on the loop the app runs on.

    Starlette's ``TestClient`` crosses to the app's thread several times a
    request, which costs more than most requests do; this crosses once.
    """

    def __init__(self, portal: BlockingPortal, client: httpx2.AsyncClient) -> None:
        self._portal = portal
        self._client = client

    @property
    def cookies(self) -> httpx2.Cookies:
        """The cookies the client sends."""
        return self._client.cookies

    def request(self, **request: Any) -> httpx2.Response:
        """Send *request* and return the app's answer."""
        return self._portal.call(partial(self._client.request, **request))


@pytest.fixture
def running_client(
    test_app: FastAPI, session_token: str, csrf_pair: tuple[str, str]
) -> Iterator[RunningClient]:
    """A signed-in client of the app started as it runs, and stopped after.

    The app runs on a loop of its own thread, so the jobs requests start go on
    between examples. Stopping it waits for them, as a restart does.
    """
    with (
        start_blocking_portal() as portal,
        portal.wrap_async_context_manager(test_app.router.lifespan_context(test_app)),
    ):
        client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=test_app),
            base_url="http://testserver",
            cookies={SESSION_COOKIE: session_token, CSRF_COOKIE: csrf_pair[1]},
        )
        try:
            yield RunningClient(portal, client)
        finally:
            portal.call(client.aclose)


def _accepted_only_by_conversion(case: Any, app: FastAPI) -> bool:
    """Whether the server reads part of the case only by converting it.

    Pydantic reads a value of another type where it can, such as ``0.0`` for
    ``false`` or ``"5"`` for ``5``, so such a request may be accepted; the
    schema names the types Overture writes and asks for. A body is read so
    when strict JSON validation, which is lax validation without those
    conversions, refuses it. A path or query value is always text, read so
    when what it reads as is written otherwise, as `` 4`` for ``4``. Every
    other constraint is still checked.
    """
    # Included routers stay nested; the contexts give each route's full path,
    # written as the schema writes it. A method the path does not declare
    # reaches no route, so none of its values is read.
    route = next(
        (
            context.original_route
            for context in iter_route_contexts(app.routes)
            if isinstance(context.original_route, APIRoute)
            and context.path_format == case.operation.path
            and case.method.upper() in (context.methods or ())
        ),
        None,
    )
    if route is None:
        return False
    given = {**(case.path_parameters or {}), **(case.query or {})}
    if any(
        isinstance(field.field_info, params.Path | params.Query)
        and isinstance(raw := given.get(field.alias), str)
        and _read_otherwise(_adapter(field.field_info), raw)
        for field in get_flat_params(route.dependant)
    ):
        return True
    if route.body_field is None or not isinstance(case.body, dict | list):
        return False
    body = route.body_field.field_info.annotation
    try:
        if isinstance(body, type) and issubclass(body, SQLModel):
            # Without an instance to fill, SQLModel's initialiser drops ``strict``.
            body.__pydantic_validator__.validate_json(
                json.dumps(case.body), strict=True, self_instance=body.__new__(body)
            )
        else:
            _adapter(route.body_field.field_info).validate_json(
                json.dumps(case.body), strict=True
            )
    except ValidationError:
        return True
    return False


def _adapter(field: FieldInfo) -> TypeAdapter[Any]:
    """Validate as FastAPI validates *field*: its type with its constraints."""
    return TypeAdapter[Any](cast("Any", Annotated)[field.annotation, field])


def _read_otherwise(adapter: TypeAdapter[Any], raw: str) -> bool:
    """Whether *raw* is read as a value that is written otherwise."""
    try:
        value = adapter.validate_strings(raw)
    except ValidationError:
        return False
    if isinstance(value, str):
        return value != raw
    return json.dumps(adapter.dump_python(value, mode="json")) != raw


def _answers_as_its_schema_says(
    case: Any,
    test_app: FastAPI,
    running_client: RunningClient,
    auth_headers: dict[str, str],
) -> None:
    # Signed in as the web app is, with its CSRF header, so a refusal is the
    # route's own and not the CSRF check's.
    request = case.as_transport_kwargs(base_url="", headers=auth_headers)
    # A cookie the schema names is the client's to send, as a browser does,
    # except a generated session or CSRF token, which would sign it out.
    running_client.cookies.update(
        {
            name: value
            for name, value in (request.pop("cookies", None) or {}).items()
            if name not in {SESSION_COOKIE, CSRF_COOKIE}
        }
    )
    # Schemathesis passes a raw body as ``data``, which httpx2 names ``content``.
    if isinstance(request.get("data"), bytes | str):
        request["content"] = request.pop("data")
    response = running_client.request(**request)

    case.validate_response(
        response,
        excluded_checks=[
            *NOT_CHECKED,
            *(
                [negative_data_rejection]
                if _accepted_only_by_conversion(case, test_app)
                else []
            ),
        ],
    )
    assert response.status_code != 500, response.text
    # Only a generated API key or password may be refused: any other 401
    # means an example signed the fuzzer out, and the rest prove nothing.
    if "x-api-key" not in {name.lower() for name in request["headers"]}:
        assert response.status_code != 401 or case.operation.path == SIGN_IN


@schema.parametrize()  # ty: ignore[dynamic-function-decorator-return] -- as above
@settings(
    suppress_health_check=[
        # The authenticated client is set up once per test; examples share it.
        HealthCheck.function_scoped_fixture,
        # A collection rule nests unions told apart by a tag, which generation
        # meets by discarding the drafts that miss it.
        HealthCheck.filter_too_much,
        HealthCheck.too_slow,
    ],
)
def test_the_operation_answers_as_its_schema_says(
    case: Any,
    test_app: FastAPI,
    running_client: RunningClient,
    auth_headers: dict[str, str],
) -> None:
    _answers_as_its_schema_says(case, test_app, running_client, auth_headers)

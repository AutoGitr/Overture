"""Time what Overture asks its servers, and the same reads asked differently."""

lazy import argparse
lazy import asyncio
lazy import math
lazy import os
lazy import re
lazy import statistics
lazy import time
lazy from collections import defaultdict
lazy from dataclasses import dataclass, field
lazy from itertools import batched
lazy from typing import Any

lazy import httpx2

lazy from overture.catalog_contract.contract import is_object
lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.media_servers.errors import MediaServerError
lazy from scripts.verify.common import Case, Overture, Server, api_key, failure
lazy from scripts.verify.writes import write_provider

#: Seconds a request may take while it is timed: past Overture's own limit, so
#: a read too slow for a sync is measured instead of only failing.
PATIENCE = 110
#: Times each variant is sent, as far as the time allowed lasts.
ROUNDS = 3
#: Rows a listing is read for, whatever its page size, and IDs looked up.
PAGED_ROWS = 5000
LOOKED_UP = 100
#: Rows read to see what each field costs.
FIELD_ROWS = 500
PAGE_SIZES = (100, 250, 500, 1000, 5000)
BATCH_SIZES = (10, 25, 50, 100)
PARALLEL = (1, 4)
#: The parameters naming a page's offset and size, on Jellyfin and Emby and on
#: Plex; Emby capitalizes its own.
PAGING = (
    ("startindex", "limit"),
    ("x-plex-container-start", "x-plex-container-size"),
)
#: The IDs in an address, which would tell apart requests of one kind.
_IDS = re.compile(r"/(?:\d[\d,]*|[0-9a-f]{32})(?=/|$)")

#: The reads of Overture's own pages.
OVERTURE_PAGES = (
    "/api/library/items",
    "/api/library/libraries",
    "/api/collections",
    "/api/collections/capabilities?media_type=movie",
    "/api/collections/capabilities?media_type=show",
    "/api/collections/field-values?media_type=movie&field=actor",
    "/api/collections/field-values?media_type=show&field=actor",
    "/api/settings",
    "/api/stats",
    "/api/realtime/snapshot",
)
#: What Overture appends to the details it reads of each title on TMDB.
TMDB_FACTS = "keywords,watch/providers,external_ids"
TMDB_CREDITS = {"movie": "credits", "tv": "aggregate_credits"}


@dataclass(slots=True, frozen=True)
class Sent:
    """One request Overture's client made."""

    url: httpx2.URL
    seconds: float
    size: int

    @property
    def kind(self) -> str:
        """What it asks for, whichever library, page or items it names."""
        params = {name.lower(): value for name, value in self.url.params.items()}
        what = params.get("includeitemtypes") or (
            f"type {params['type']}" if "type" in params else ""
        )
        if not what and "ids" in params:
            what = f"{params.get('fields', 'items')} by ID"
        path = _IDS.sub("/*", self.url.path)
        return f"{path} ({what})" if what else path


@dataclass(slots=True, frozen=True)
class Variant:
    """One way to ask for something, as the requests it takes."""

    label: str
    urls: list[httpx2.URL]
    parallel: int = 1
    #: Whether Overture asks for this much at a time now.
    current: bool = False


@dataclass(slots=True)
class Timing:
    """How long one way of asking took, each run."""

    server: str
    check: str
    label: str
    requests: int
    runs: list[float] = field(default_factory=list[float])
    slowest: float = 0
    size: int = 0
    error: str = ""

    @property
    def seconds(self) -> str:
        """The median run's seconds; nothing when it was refused or never sent."""
        if self.error or not self.runs:
            return ""
        return f"{statistics.median(self.runs):.2f}"


async def _replay(client: httpx2.AsyncClient, variant: Variant, timing: Timing) -> None:
    """Send a variant's requests once, adding the run to *timing*."""
    gate = asyncio.Semaphore(variant.parallel)

    async def send(url: httpx2.URL) -> int:
        async with gate:
            started = time.perf_counter()
            try:
                response = await client.get(url)
                response.raise_for_status()
            except httpx2.HTTPError as exc:
                timing.error = failure(exc) or type(exc).__name__
                return 0
            timing.slowest = max(timing.slowest, time.perf_counter() - started)
            return len(response.content)

    started = time.perf_counter()
    sizes = await asyncio.gather(*map(send, variant.urls))
    timing.runs.append(time.perf_counter() - started)
    timing.size = sum(sizes)


async def compare(
    client: httpx2.AsyncClient,
    server: str,
    check: str,
    variants: list[Variant],
    seconds: float,
) -> list[Timing]:
    """Time each variant up to ``ROUNDS`` times, starting none after *seconds*.

    Overture's own size goes first. Every other round runs backwards, so what a
    server still holds in memory favours no variant.
    """
    ordered = sorted(variants, key=lambda variant: not variant.current)
    timings = [
        Timing(
            server,
            check,
            f"{variant.label} (now)" if variant.current else variant.label,
            len(variant.urls),
        )
        for variant in ordered
    ]
    pairs = list(zip(ordered, timings, strict=True))
    deadline = time.perf_counter() + seconds
    for number in range(ROUNDS):
        for variant, timing in reversed(pairs) if number % 2 else pairs:
            if time.perf_counter() > deadline:
                break
            if not timing.error:
                await _replay(client, variant, timing)
    for timing in timings:
        if not timing.runs:
            timing.error = "not measured: allow more seconds with --speed"
    return timings


def _named(url: httpx2.URL, name: str) -> str | None:
    """How *url* spells a parameter it carries."""
    return next((key for key in url.params if key.lower() == name), None)


def _paging(url: httpx2.URL) -> tuple[str, str] | None:
    """The parameters naming the offset and size of the page *url* asks for."""
    for start_name, size_name in PAGING:
        start, size = _named(url, start_name), _named(url, size_name)
        if start and size:
            return start, size
    return None


async def _total(client: httpx2.AsyncClient, url: httpx2.URL) -> int:
    """How many rows the whole listing *url* reads a page of holds."""
    names = _paging(url)
    if names is None:
        return 0
    response = await client.get(url.copy_merge_params({names[0]: 0, names[1]: 1}))
    response.raise_for_status()
    body = response.json()
    if not is_object(body):
        return 0
    container: Any = body.get("MediaContainer") or body
    return int(container.get("totalSize") or container.get("TotalRecordCount") or 0)


def page_variants(url: httpx2.URL, total: int) -> list[Variant]:
    """The same rows of a listing in pages of other sizes, one or more at once."""
    names = _paging(url)
    rows = min(total, PAGED_ROWS)
    if names is None or rows <= min(PAGE_SIZES):
        return []
    start, size = names
    now = min(int(url.params[size]), rows)
    return [
        Variant(
            f"pages of {page}, {parallel} at once",
            [
                url.copy_merge_params({start: offset, size: min(page, rows - offset)})
                for offset in range(0, rows, page)
            ],
            parallel,
            current=page == now,
        )
        for page in sorted({now, *(min(page, rows) for page in PAGE_SIZES)})
        for parallel in PARALLEL
        if parallel == 1 or page < rows
    ]


def _ids(url: httpx2.URL) -> list[str]:
    """The items *url* looks up by ID, in its query or its path."""
    if name := _named(url, "ids"):
        return url.params[name].split(",")
    return next(
        (part.split(",") for part in url.path.split("/") if "," in part), list[str]()
    )


def _with_ids(url: httpx2.URL, ids: tuple[str, ...]) -> httpx2.URL:
    if name := _named(url, "ids"):
        return url.copy_set_param(name, ",".join(ids))
    path = "/".join(
        ",".join(ids) if "," in part else part for part in url.path.split("/")
    )
    return url.copy_with(path=path)


def batch_variants(sent: list[Sent]) -> list[Variant]:
    """The slowest items one kind of request looks up, in batches of other sizes."""
    slowest = sorted(sent, key=lambda request: -request.seconds)
    ids = list(dict.fromkeys(key for request in slowest for key in _ids(request.url)))
    ids = ids[:LOOKED_UP]
    if len(ids) <= min(BATCH_SIZES):
        return []
    # A batch names several IDs, where the path has room for one or many.
    template = max(sent, key=lambda request: len(_ids(request.url))).url
    now = min(len(_ids(template)), len(ids))
    return [
        Variant(
            f"{size} IDs, {parallel} at once",
            [_with_ids(template, batch) for batch in batched(ids, size, strict=False)],
            parallel,
            current=size == now,
        )
        for size in sorted({now, *(min(size, len(ids)) for size in BATCH_SIZES)})
        for parallel in PARALLEL
        if parallel == 1 or size < len(ids)
    ]


def field_variants(url: httpx2.URL) -> list[Variant]:
    """A request without each of the fields it asks for, to see what one costs."""
    name = _named(url, "fields")
    if name is None:
        return []
    if names := _paging(url):
        rows = min(int(url.params[names[1]]), FIELD_ROWS)
        url = url.copy_merge_params({names[0]: 0, names[1]: rows})
    asked = url.params[name].split(",")
    return [
        Variant("every field", [url], current=True),
        *(
            Variant(
                f"without {left_out}",
                [
                    url.copy_set_param(
                        name, ",".join(key for key in asked if key != left_out)
                    )
                ],
            )
            for left_out in asked
        ),
    ]


async def _read_all(provider: BaseMediaServerProvider[Any], seconds: float) -> None:
    """Read a server as a full sync does, its credits for *seconds* at most."""
    uncredited: list[str] = []
    async for batch in provider.iter_items():
        uncredited.extend(item.id for item in batch if item.credits_etag is not None)
    if provider.collections is not None:
        await provider.collections.list_all()
    # Shows are listed last and credit the most people, so they are read first.
    uncredited.reverse()
    deadline = time.perf_counter() + seconds
    for ids in batched(uncredited, LOOKED_UP, strict=False):
        if time.perf_counter() > deadline:
            return
        await provider.get_credits(list(ids))


def limit_cases(server: str, kinds: dict[str, list[Sent]], limit: float) -> list[Case]:
    """Hold each kind's slowest request against the time Overture waits for one."""
    cases: list[Case] = []
    for kind, sent in kinds.items():
        case = Case(server, "", "speed", kind)
        slowest = max(request.seconds for request in sent)
        said = f"a request took {slowest:.1f} s, and Overture waits {limit:.0f} s"
        if slowest >= limit:
            case.error = said
        elif slowest >= limit / 2:
            case.note = said
        cases.append(case)
    return cases


async def measure_server(
    server: str, url: str, secret: str, *, verify: bool, seconds: float
) -> tuple[list[Case], list[Timing]]:
    """Time a full sync's reads of one server, then variants of the slowest."""
    registry, provider = write_provider(server, url, secret, verify=verify)
    cases: list[Case] = []
    timings: list[Timing] = []
    kinds: defaultdict[str, list[Sent]] = defaultdict(list)
    began: dict[httpx2.Request, float] = {}

    async def start(request: httpx2.Request) -> None:
        began[request] = time.perf_counter()

    async def finish(response: httpx2.Response) -> None:
        await response.aread()
        taken = time.perf_counter() - began.pop(response.request)
        sent = Sent(response.request.url, taken, len(response.content))
        kinds[sent.kind].append(sent)

    try:
        client = await provider.client.get_client()
        limit = client.timeout.read or math.inf
        client.timeout = httpx2.Timeout(PATIENCE)
        client.event_hooks = {"request": [start], "response": [finish]}
        try:
            await _read_all(provider, seconds)
        finally:
            client.event_hooks = {}
        cases.extend(limit_cases(server, kinds, limit))
        for kind, sent in sorted(kinds.items()):
            times = [request.seconds for request in sent]
            timings.append(
                Timing(
                    server,
                    "a full sync's reads",
                    kind,
                    len(sent),
                    [sum(times)],
                    max(times),
                    sum(request.size for request in sent),
                )
            )
        for kind, sent in sorted(kinds.items()):
            print(f"Timing {server}: {kind}...", flush=True)
            slowest = max(sent, key=lambda request: request.seconds).url
            for what, variants in (
                ("page size", page_variants(slowest, await _total(client, slowest))),
                ("batch size", batch_variants(sent)),
                ("fields", field_variants(slowest)),
            ):
                if variants:
                    timings.extend(
                        await compare(
                            client, server, f"{what}: {kind}", variants, seconds
                        )
                    )
    except (MediaServerError, httpx2.HTTPError) as exc:
        cases.append(
            Case(server, "", "speed", "read", error=failure(exc) or type(exc).__name__)
        )
    finally:
        await registry.close()
    return cases, timings


async def measure_overture(url: str, *, verify: bool, seconds: float) -> list[Timing]:
    """Time the reads of Overture's own pages."""
    overture = Overture(url, api_key(), verify=verify)
    try:
        return await compare(
            overture.client,
            "overture",
            "its own API",
            [Variant(path, [httpx2.URL(path)]) for path in OVERTURE_PAGES],
            seconds,
        )
    finally:
        await overture.client.aclose()


async def measure_tmdb(
    key: str, *, verify: bool, seconds: float
) -> tuple[list[Case], list[Timing]]:
    """Time the details of popular titles on TMDB, with and without credits."""
    tmdb = Server(
        "https://api.themoviedb.org/3",
        {"Authorization": f"Bearer {key}"},
        verify=verify,
    )
    timings: list[Timing] = []
    try:
        for kind, people in TMDB_CREDITS.items():
            rows = (await tmdb.get(f"/{kind}/popular"))["results"]
            timings.extend(
                await compare(
                    tmdb.client,
                    "tmdb",
                    f"details of {len(rows)} popular {kind} titles",
                    [
                        Variant(
                            label,
                            [
                                httpx2.URL(
                                    f"/{kind}/{row['id']}",
                                    params={"append_to_response": appended},
                                )
                                for row in rows
                            ],
                            parallel=4,
                            current=appended == TMDB_FACTS,
                        )
                        for label, appended in (
                            ("facts", TMDB_FACTS),
                            (f"facts and {people}", f"{TMDB_FACTS},{people}"),
                        )
                    ],
                    seconds,
                )
            )
    except httpx2.HTTPError as exc:
        error = failure(exc) or type(exc).__name__
        return [Case("tmdb", "", "speed", "read", error=error)], timings
    finally:
        await tmdb.client.aclose()
    return [], timings


async def measure(
    args: argparse.Namespace, given: list[tuple[str, str, str]], *, verify: bool
) -> tuple[list[Case], list[Timing]]:
    """Time Overture, each server given and TMDB, one after another.

    *given* names each server with its address and credential. None is timed
    beside another, since they may share a machine.
    """
    seconds: float = args.speed
    print("Timing Overture...", flush=True)
    cases: list[Case] = []
    timings = await measure_overture(args.url, verify=verify, seconds=seconds)
    for server, url, secret in given:
        print(f"Reading {server} as a full sync does...", flush=True)
        found, timed = await measure_server(
            server, url, secret, verify=verify, seconds=seconds
        )
        cases.extend(found)
        timings.extend(timed)
    if key := os.environ.get("TMDB_READ_ACCESS_TOKEN"):
        print("Timing TMDB...", flush=True)
        found, timed = await measure_tmdb(key, verify=verify, seconds=seconds)
        cases.extend(found)
        timings.extend(timed)
    cases.extend(
        Case(timing.server, "", "speed", timing.label, error=timing.error)
        for timing in timings
        if timing.server == "overture" and timing.error and timing.runs
    )
    return cases, timings


def speed_report(timings: list[Timing]) -> str:
    """Render the timings as Markdown, one table per comparison."""
    tables: defaultdict[tuple[str, str], list[Timing]] = defaultdict(list)
    for timing in timings:
        tables[timing.server, timing.check].append(timing)
    lines = [
        "",
        "# Speed",
        "",
        "Seconds are the median run's, and the slowest request is of every run.",
    ]
    for (server, check), rows in tables.items():
        lines += [
            "",
            f"## {server}: {check}",
            "",
            "| Case | Requests | Seconds | Slowest request | MB | Runs | Problem |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        lines.extend(
            f"| {row.label} | {row.requests} | "
            f"{row.seconds} | "
            f"{row.slowest:.2f} | {row.size / 1e6:.2f} | {len(row.runs)} | "
            f"{row.error.replace('|', '\\|')} |"
            for row in rows
        )
    return "\n".join(lines) + "\n"

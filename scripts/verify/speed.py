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
lazy from overture.domain import MediaType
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
#: Separate requests of one kind sent one and several at once.
SEPARATE = 20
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
    #: Seconds Overture waits for it.
    limit: float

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
    #: People credited in what a run read, which Jellyfin looks up one by one.
    credits: int = 0
    error: str = ""

    @property
    def seconds(self) -> str:
        """The median run's seconds; nothing when it was refused or never sent."""
        if self.error or not self.runs:
            return ""
        return f"{statistics.median(self.runs):.2f}"

    @property
    def per_credit(self) -> str:
        """Milliseconds each credit took, which servers and titles compare by."""
        if not self.credits or not self.seconds:
            return ""
        return f"{statistics.median(self.runs) / self.credits * 1000:.3f}"


def _credits(response: httpx2.Response) -> int:
    """How many people a lookup of credits returned."""
    name = _named(response.request.url, "fields")
    if name is None or response.request.url.params[name] != "People":
        return 0
    return sum(len(item.get("People") or []) for item in response.json()["Items"])


async def _replay(client: httpx2.AsyncClient, variant: Variant, timing: Timing) -> None:
    """Send a variant's requests once, adding the run to *timing*."""
    gate = asyncio.Semaphore(variant.parallel)

    async def send(url: httpx2.URL) -> tuple[int, int]:
        async with gate:
            started = time.perf_counter()
            try:
                response = await client.get(url)
                response.raise_for_status()
            except httpx2.HTTPError as exc:
                timing.error = failure(exc) or type(exc).__name__
                return 0, 0
            timing.slowest = max(timing.slowest, time.perf_counter() - started)
            return len(response.content), _credits(response)

    started = time.perf_counter()
    read = await asyncio.gather(*map(send, variant.urls))
    timing.runs.append(time.perf_counter() - started)
    timing.size = sum(size for size, _ in read)
    timing.credits = sum(people for _, people in read)


async def compare(
    client: httpx2.AsyncClient,
    server: str,
    check: str,
    variants: list[Variant],
    seconds: float,
    *,
    rounds: int = ROUNDS,
) -> list[Timing]:
    """Time each variant up to *rounds* times, starting none after *seconds*.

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
    for number in range(rounds):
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


def _offset(url: httpx2.URL) -> int:
    """How many rows of its listing come before the page *url* asks for."""
    names = _paging(url)
    return int(url.params[names[0]]) if names else 0


def longest_listing(sent: list[Sent]) -> httpx2.URL:
    """The listing that took most pages; of those as long, the slowest."""
    return max(sent, key=lambda request: (_offset(request.url), request.seconds)).url


async def _total(client: httpx2.AsyncClient, url: httpx2.URL) -> int:
    """How many rows the whole listing *url* reads a page of holds.

    At least those before its page, where the server names no total.
    """
    names = _paging(url)
    if names is None:
        return 0
    response = await client.get(url.copy_merge_params({names[0]: 0, names[1]: 1}))
    response.raise_for_status()
    body = response.json()
    if not is_object(body):
        return 0
    container: Any = body.get("MediaContainer") or body
    total = (
        container.get("totalSize")
        or container.get("TotalRecordCount")
        or response.headers.get("X-Plex-Container-Total-Size")
        or 0
    )
    return max(int(total), _offset(url))


def page_variants(url: httpx2.URL, total: int) -> list[Variant]:
    """The same rows of a listing in pages of other sizes, one or more at once.

    Larger pages come first: they take the fewest requests, so a slow server's
    time is not spent on small ones alone.
    """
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
        for page in sorted(
            {now, *(min(page, rows) for page in PAGE_SIZES)}, reverse=True
        )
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


def separate_variants(sent: list[Sent]) -> list[Variant]:
    """The slowest requests of one kind, one and several at once."""
    slowest = sorted(sent, key=lambda request: -request.seconds)
    urls = list(dict.fromkeys(request.url for request in slowest))[:SEPARATE]
    if len(urls) < 2 * max(PARALLEL) or _ids(urls[0]):
        return []
    return [
        Variant(f"{len(urls)} requests, {parallel} at once", urls, parallel)
        for parallel in PARALLEL
    ]


def first_read_variants(template: httpx2.URL, shows: list[str]) -> list[Variant]:
    """Credits of shows not looked up yet, each batch size reading its own.

    The largest batch reads the first shows the server lists, as a first sync
    in batches of that size does. Titles differ between the sizes, so they
    compare by the time per credit.
    """
    each = min(LOOKED_UP, len(shows) // len(BATCH_SIZES))
    return [
        Variant(
            f"shows {start + 1}-{start + each} in batches of {size}",
            [
                _with_ids(template, batch)
                for batch in batched(shows[start : start + each], size, strict=False)
            ],
        )
        for start, size in zip(
            range(0, len(shows), each or 1),
            [size for size in reversed(BATCH_SIZES) if size <= each],
            strict=False,
        )
    ]


async def _list_titles(
    provider: BaseMediaServerProvider[Any],
) -> tuple[list[str], list[str]]:
    """List a server's titles as a full sync does.

    Returns the titles listed without their credits, and the shows of them.
    """
    uncredited = [
        item
        async for batch in provider.iter_items()
        for item in batch
        if item.credits_etag is not None
    ]
    return [item.id for item in uncredited], [
        item.id for item in uncredited if item.media_type is MediaType.SHOW
    ]


async def _read_credits(
    provider: BaseMediaServerProvider[Any], uncredited: list[str], seconds: float
) -> None:
    """Read titles' credits as a full sync does, for *seconds* at most."""
    # Shows are listed last and credit the most people, so they are read first.
    uncredited.reverse()
    deadline = time.perf_counter() + seconds
    for ids in batched(uncredited, LOOKED_UP, strict=False):
        if time.perf_counter() > deadline:
            return
        await provider.get_credits(list(ids))


def limit_cases(server: str, kinds: dict[str, list[Sent]]) -> list[Case]:
    """Hold each kind's slowest request against the time Overture waits for one."""
    cases: list[Case] = []
    for kind, sent in kinds.items():
        case = Case(server, "", "speed", kind)
        worst = max(sent, key=lambda request: request.seconds / request.limit)
        slowest, limit = worst.seconds, worst.limit
        said = f"a request took {slowest:.1f} s, and Overture waits {limit:.0f} s"
        if slowest >= limit:
            case.error = said
        elif slowest >= limit / 2:
            case.note = said
        cases.append(case)
    return cases


async def _compare_kinds(
    client: httpx2.AsyncClient,
    server: str,
    kinds: dict[str, list[Sent]],
    seconds: float,
) -> list[Timing]:
    """Send each kind of request a sync makes again in other ways."""
    timings: list[Timing] = []
    for kind, sent in sorted(kinds.items()):
        print(f"Timing {server}: {kind}...", flush=True)
        slowest = max(sent, key=lambda request: request.seconds).url
        longest = longest_listing(sent)
        for what, variants in (
            ("page size", page_variants(longest, await _total(client, longest))),
            ("batch size", batch_variants(sent)),
            ("fields", field_variants(slowest)),
            ("several at once", separate_variants(sent)),
        ):
            if variants:
                timings.extend(
                    await compare(client, server, f"{what}: {kind}", variants, seconds)
                )
    return timings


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
        # A request given a limit of its own keeps it over the client's.
        waits = response.request.extensions["timeout"]["read"]
        sent = Sent(
            response.request.url,
            taken,
            len(response.content),
            limit if waits == PATIENCE else waits,
        )
        kinds[sent.kind].append(sent)

    try:
        client = await provider.client.get_client()
        limit = client.timeout.read or math.inf
        client.timeout = httpx2.Timeout(PATIENCE)
        hooks: dict[str, list[Any]] = {"request": [start], "response": [finish]}
        client.event_hooks = hooks
        try:
            uncredited, shows = await _list_titles(provider)
            if provider.collections is not None:
                before = sum(map(len, kinds.values()))
                started = time.perf_counter()
                await provider.collections.list_all()
                took = time.perf_counter() - started
                timings.append(
                    Timing(
                        server,
                        "every collection and its members, start to finish",
                        "as Overture reads them",
                        sum(map(len, kinds.values())) - before,
                        [took],
                    )
                )
            if shows:
                await provider.get_credits(shows[-1:])
                [[lookup]] = [
                    sent for sent in kinds.values() if _named(sent[0].url, "ids")
                ]
                client.event_hooks = {}
                variants = first_read_variants(lookup.url, shows[:-1])
                for check in ("credits of shows, first read", "the same shows again"):
                    print(f"Timing {server}: {check}...", flush=True)
                    timings.extend(
                        await compare(
                            client, server, check, variants, seconds, rounds=1
                        )
                    )
                client.event_hooks = hooks
            await _read_credits(provider, uncredited, seconds)
        finally:
            client.event_hooks = {}
        cases.extend(limit_cases(server, kinds))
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
        timings.extend(await _compare_kinds(client, server, kinds, seconds))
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
            (
                "| Case | Requests | Seconds | Slowest request | MB | Credits | "
                "ms per credit | Runs | Problem |"
            ),
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        lines.extend(
            f"| {row.label} | {row.requests} | "
            f"{row.seconds} | "
            f"{row.slowest:.2f} | {row.size / 1e6:.2f} | "
            f"{row.credits or ''} | {row.per_credit} | {len(row.runs)} | "
            f"{row.error.replace('|', '\\|')} |"
            for row in rows
        )
    return "\n".join(lines) + "\n"

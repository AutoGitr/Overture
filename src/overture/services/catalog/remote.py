"""Where OvertureDB publishes the catalog, and the checks on its artifacts."""

lazy import asyncio
lazy import re
lazy from collections.abc import AsyncGenerator, AsyncIterator
lazy from contextlib import asynccontextmanager

lazy import httpx2

lazy from overture.catalog_contract.contract import (
    SCHEMA_VERSION,
    Entry,
    entry_art_urls,
)
lazy from overture.config import Settings
lazy from overture.utils.art_urls import public_art_url
lazy from overture.utils.errors import UnavailableError, UpstreamError

OVERTUREDB_REPO_URL = "https://github.com/AutoGitr/OvertureDB"
#: The catalog OvertureDB publishes for this schema version, as one gzip stream.
CATALOG_URL = (
    f"https://AutoGitr.github.io/OvertureDB/v{SCHEMA_VERSION}/catalog.jsonl.gz"
)
MAX_CATALOG_COMPRESSED_BYTES = 50 * 1024 * 1024
MAX_CATALOG_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
#: The presets OvertureDB publishes beside the catalog, as one JSON file.
PRESETS_URL = "https://AutoGitr.github.io/OvertureDB/presets.json"
MAX_PRESETS_BYTES = 5 * 1024 * 1024
#: Maximum size of the published SHA256SUMS manifest.
MAX_CHECKSUMS_BYTES = 64 * 1024
#: Artwork hosts checked at once while a catalog is validated.
_URL_CHECK_CONCURRENCY = 16
_SHA256_LINE = re.compile(r"^([0-9a-f]{64})  (.+)$")


@asynccontextmanager
async def download(
    client: httpx2.AsyncClient, url: str, *, name: str
) -> AsyncGenerator[AsyncIterator[bytes]]:
    """Yield the chunks of the body at *url*, which *name* describes in an error.

    Raises:
        UpstreamError: When the host refuses the request.
        UnavailableError: When the host does not answer, or breaks off.
    """
    try:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            yield response.aiter_bytes(chunk_size=64 * 1024)
    except httpx2.HTTPStatusError as exc:
        raise UpstreamError(
            f"{name} could not be downloaded: HTTP {exc.response.status_code}"
        ) from exc
    except httpx2.HTTPError as exc:
        raise UnavailableError(
            f"{name} could not be downloaded: {type(exc).__name__}"
        ) from exc


async def read_bounded(
    client: httpx2.AsyncClient, url: str, limit: int, *, name: str
) -> bytes:
    """Return the body at *url*, which *name* describes in an error.

    Raises:
        UpstreamError: When it cannot be downloaded, or is over *limit* bytes.
    """
    data = bytearray()
    async with download(client, url, name=name) as chunks:
        async for chunk in chunks:
            data += chunk
            if len(data) > limit:
                raise UpstreamError(f"{name} exceeds its size limit")
    return bytes(data)


async def fetch_expected_sha256(client: httpx2.AsyncClient, artifact_url: str) -> str:
    """Return the SHA-256 digest ``SHA256SUMS`` publishes beside *artifact_url*.

    Raises:
        UpstreamError: When ``SHA256SUMS`` cannot be downloaded, or omits the
            artifact.
    """
    base, _, artifact = artifact_url.rpartition("/")
    sums = await read_bounded(
        client, f"{base}/SHA256SUMS", MAX_CHECKSUMS_BYTES, name="SHA256SUMS"
    )
    for line in sums.decode("utf-8", errors="replace").splitlines():
        match = _SHA256_LINE.fullmatch(line)
        if match and match.group(2) == artifact:
            digest: str = match.group(1)
            return digest
    raise UpstreamError(f"SHA256SUMS does not list {artifact}")


async def check_catalog_urls(entries: list[Entry], *, app_config: Settings) -> None:
    """Require every artwork link of *entries* to be safe to store publicly.

    Hosts are resolved before the write transaction, so network delays
    cannot hold SQLite's single writer lock.

    Raises:
        UpstreamError: When a link is unsafe or carries credentials.
    """
    pending = iter({url for entry in entries for _, url in entry_art_urls(entry)})
    dns_cache: dict[str, asyncio.Task[bool]] = {}

    async def check_urls() -> None:
        for url in pending:
            public = await public_art_url(
                url, dns_cache=dns_cache, app_config=app_config
            )
            if public != url:
                raise UpstreamError(
                    "Catalog artwork URL is unsafe or contains credentials"
                )

    try:
        async with asyncio.TaskGroup() as group:
            for _ in range(_URL_CHECK_CONCURRENCY):
                group.create_task(check_urls())
    except* UpstreamError as exc:
        raise exc.exceptions[0] from None

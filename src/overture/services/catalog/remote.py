"""Where OvertureDB publishes the catalog, and the checks on its artifacts."""

lazy import asyncio
lazy import re
lazy from typing import Any

lazy import httpx2

lazy from ...catalog_contract.contract import SCHEMA_VERSION, entry_art_urls
lazy from ...config import Settings
lazy from ...utils.art_urls import public_art_url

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


async def fetch_expected_sha256(client: httpx2.AsyncClient, artifact_url: str) -> str:
    """Return the SHA-256 digest ``SHA256SUMS`` publishes beside *artifact_url*.

    Raises:
        ValueError: When ``SHA256SUMS`` cannot be read or omits the artifact.
    """
    base, slash, artifact = artifact_url.rpartition("/")
    if not slash or not base or not artifact:
        raise ValueError("Invalid catalog artifact URL")
    raw = bytearray()
    async with client.stream("GET", f"{base}/SHA256SUMS") as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes(chunk_size=16 * 1024):
            raw += chunk
            if len(raw) > MAX_CHECKSUMS_BYTES:
                raise ValueError("SHA256SUMS exceeds size limit")
    for line in raw.decode("utf-8").splitlines():
        match = _SHA256_LINE.fullmatch(line)
        if match and match.group(2) == artifact:
            return match.group(1)
    raise ValueError(f"SHA256SUMS does not list {artifact}")


async def check_catalog_urls(
    entries: list[dict[str, Any]], *, app_config: Settings
) -> None:
    """Require every artwork link of *entries* to be safe to store publicly.

    Hosts are resolved before the write transaction, so network delays
    cannot hold SQLite's single writer lock.

    Raises:
        ValueError: When a link is unsafe or carries credentials.
    """
    pending = iter({url for entry in entries for _, url in entry_art_urls(entry)})
    dns_cache: dict[str, asyncio.Task[bool]] = {}

    async def check_urls() -> None:
        for url in pending:
            public = await public_art_url(
                url, dns_cache=dns_cache, app_config=app_config
            )
            if public != url:
                raise ValueError(
                    "Catalog artwork URL is unsafe or contains credentials"
                )

    try:
        async with asyncio.TaskGroup() as group:
            for _ in range(_URL_CHECK_CONCURRENCY):
                group.create_task(check_urls())
    except* ValueError as exc:
        raise exc.exceptions[0] from None

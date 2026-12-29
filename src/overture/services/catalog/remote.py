"""Where OvertureDB publishes the catalog, and the checks on its artifacts."""

lazy import re

lazy import httpx2

lazy from overture.catalog_contract.contract import SCHEMA_VERSION
lazy from overture.utils.errors import UnavailableError, UpstreamError
lazy from overture.utils.hashing import sha256_digest

OVERTUREDB_REPO_URL = "https://github.com/AutoGitr/OvertureDB"
#: The catalog OvertureDB publishes for this schema version, as one gzip stream.
CATALOG_URL = (
    f"https://AutoGitr.github.io/OvertureDB/v{SCHEMA_VERSION}/catalog.jsonl.gz"
)
MAX_CATALOG_COMPRESSED_BYTES = 8 * 1024 * 1024
MAX_CATALOG_UNCOMPRESSED_BYTES = 32 * 1024 * 1024
#: The presets OvertureDB publishes beside the catalog, as one JSON file.
PRESETS_URL = "https://AutoGitr.github.io/OvertureDB/presets.json"
MAX_PRESETS_BYTES = 5 * 1024 * 1024
#: Maximum size of the published SHA256SUMS manifest.
MAX_CHECKSUMS_BYTES = 64 * 1024
_SHA256_LINE = re.compile(r"^([0-9a-f]{64})  (.+)$")


async def read_bounded(
    client: httpx2.AsyncClient, url: str, limit: int, *, name: str
) -> bytes:
    """Return the body at *url*, which *name* describes in an error.

    Raises:
        UpstreamError: When the host refuses the request, or the body is over
            *limit* bytes.
        UnavailableError: When the host does not answer, or breaks off.
    """
    data = bytearray()
    try:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                data += chunk
                if len(data) > limit:
                    raise UpstreamError(f"{name} exceeds its size limit")
    except httpx2.HTTPStatusError as exc:
        raise UpstreamError(
            f"{name} could not be downloaded: HTTP {exc.response.status_code}"
        ) from exc
    except httpx2.HTTPError as exc:
        raise UnavailableError(
            f"{name} could not be downloaded: {type(exc).__name__}"
        ) from exc
    return bytes(data)


async def read_verified(
    client: httpx2.AsyncClient, url: str, limit: int, *, name: str, sha256: str
) -> bytes:
    """Return the body at *url*, as :func:`read_bounded`, once its hash is *sha256*."""
    data = await read_bounded(client, url, limit, name=name)
    if sha256_digest(data) != sha256:
        raise UpstreamError(f"{name} failed SHA256SUMS verification")
    return data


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

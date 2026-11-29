"""Read the presets bundle OvertureDB publishes."""

lazy from typing import Any

lazy import httpx2

lazy from ...catalog_contract.contract import read_presets
lazy from ...integrations.http import create_client
lazy from ...utils.hashing import sha256_digest
lazy from . import remote

_SIZE_LIMIT_ERROR = "Presets exceed their size limit"


async def fetch_presets() -> tuple[dict[str, Any], list[object]]:
    """Return the bundle's header and its presets, verified against ``SHA256SUMS``.

    Raises:
        ValueError: When the bundle cannot be downloaded, verified, or read.
    """
    data = bytearray()
    try:
        async with create_client(follow_redirects=True) as client:
            expected = await remote.fetch_expected_sha256(client, remote.PRESETS_URL)
            async with client.stream("GET", remote.PRESETS_URL) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                    data += chunk
                    if len(data) > remote.MAX_PRESETS_BYTES:
                        raise ValueError(_SIZE_LIMIT_ERROR)
        if sha256_digest(bytes(data)) != expected:
            raise ValueError("Presets failed SHA256SUMS verification")
    except (httpx2.HTTPError, OSError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc) == _SIZE_LIMIT_ERROR:
            raise
        raise ValueError("OvertureDB's presets could not be downloaded") from exc
    return read_presets(bytes(data))

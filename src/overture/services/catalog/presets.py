"""Read the presets bundle OvertureDB publishes."""

lazy from typing import Any

lazy import httpx2

lazy from ...catalog_contract.contract import read_presets
lazy from ...integrations.http import create_client
lazy from ...utils.hashing import sha256_digest
lazy from . import remote


async def fetch_presets() -> tuple[dict[str, Any], list[object]]:
    """Return the bundle's header and its presets, verified against ``SHA256SUMS``.

    Raises:
        ValueError: When the bundle cannot be downloaded, verified, or read.
    """
    try:
        async with create_client(follow_redirects=True) as client:
            expected = await remote.fetch_expected_sha256(client, remote.PRESETS_URL)
            data = await remote.read_bounded(
                client, remote.PRESETS_URL, remote.MAX_PRESETS_BYTES, name="Presets"
            )
    except (httpx2.HTTPError, OSError) as exc:
        raise ValueError("OvertureDB's presets could not be downloaded") from exc
    if sha256_digest(data) != expected:
        raise ValueError("OvertureDB's presets do not match their SHA256SUMS")
    return read_presets(data)

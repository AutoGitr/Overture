"""Read the presets bundle OvertureDB publishes."""

lazy from typing import Any

lazy from overture.catalog_contract.contract import read_presets
lazy from overture.integrations.http import create_client
lazy from overture.services.catalog import remote
lazy from overture.utils.errors import UpstreamError
lazy from overture.utils.hashing import sha256_digest


async def fetch_presets() -> tuple[dict[str, Any], list[object]]:
    """Return the bundle's header and its presets, verified against ``SHA256SUMS``.

    Raises:
        UpstreamError: When the bundle cannot be downloaded, verified, or read.
    """
    async with create_client(follow_redirects=True) as client:
        expected = await remote.fetch_expected_sha256(client, remote.PRESETS_URL)
        data = await remote.read_bounded(
            client,
            remote.PRESETS_URL,
            remote.MAX_PRESETS_BYTES,
            name="OvertureDB's presets",
        )
    if sha256_digest(data) != expected:
        raise UpstreamError("OvertureDB's presets do not match their SHA256SUMS")
    try:
        return read_presets(data)
    except ValueError as exc:
        raise UpstreamError(str(exc)) from exc

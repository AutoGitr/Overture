"""Prepare the pinned upstream API contracts used by provider tests."""

lazy import argparse
lazy import hashlib
lazy import json
lazy import urllib.request
lazy from dataclasses import dataclass
lazy from pathlib import Path
lazy from typing import Any

lazy from overture.catalog_contract.contract import is_object

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "openapi"
MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
REDOC_MARKER = "__redoc_state = "


@dataclass(frozen=True)
class ProviderSource:
    """A service's pinned OpenAPI document, and where to fetch it."""

    name: str
    url: str
    version: str
    sha256: str
    redoc: bool = False


SOURCES = (
    ProviderSource(
        name="jellyfin",
        url=(
            "https://repo.jellyfin.org/releases/openapi/stable/jellyfin-openapi-10.11.11.json"
        ),
        version="10.11.11",
        sha256="1d4d82ac1304d44d95dfe2a0315158b05ee9f0d0ebdad211d34b85d19606eddc",
    ),
    ProviderSource(
        name="emby",
        url=(
            "https://raw.githubusercontent.com/MediaBrowser/Emby.SDK/bdd0dd7c0801f6e069dff2795d80cddae6f91791/Resources/OpenApi/openapi_v3.json"
        ),
        version="4.9.5.0",
        sha256="5885caf123c278989770b26f609413ace9d6e39122926a2d9e6ebc851987b723",
    ),
    ProviderSource(
        name="plex",
        url="https://developer.plex.tv/pms/",
        version="1.2.5",
        sha256="85e982cdae3ff7a0935a6c1f768035a5a556fb2310ae8ec5a878cfc10c7f08f7",
        redoc=True,
    ),
    ProviderSource(
        name="mediux",
        url="https://docs.mediux.io/openapi.json",
        version="1.0.0",
        sha256="9ff244e3b3e76685e01076ce143f8475ef0c20f9f5449ead9a59060df16ebb0e",
    ),
)


def _fetch(source: ProviderSource) -> bytes:
    """The document as served now; its pinned digest decides whether it is used."""
    request = urllib.request.Request(
        source.url,
        headers={"User-Agent": "Overture provider-contract preparation"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        body: bytes = response.read(MAX_DOWNLOAD_BYTES)
    return body


def _parse(source: ProviderSource, body: bytes) -> dict[str, Any]:
    text = body.decode("utf-8")
    if source.redoc:
        try:
            start = text.index(REDOC_MARKER) + len(REDOC_MARKER)
        except ValueError as exc:
            raise RuntimeError(f"{source.name}: Redoc state was not found") from exc
        state, _ = json.JSONDecoder().raw_decode(text[start:])
        document = state["spec"]["data"]
    else:
        document = json.loads(text)
    if not is_object(document):
        raise RuntimeError(f"{source.name}: specification is not a JSON object")
    return document


def _canonical(document: dict[str, Any]) -> bytes:
    return json.dumps(
        document,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode()


def _validate(source: ProviderSource, document: dict[str, Any]) -> None:
    version = str(document.get("info", {}).get("version", "")).strip()
    if version != source.version:
        message = (
            f"{source.name}: expected version {source.version}, "
            f"received {version or 'none'}"
        )
        raise RuntimeError(message)
    digest = hashlib.sha256(_canonical(document)).hexdigest()
    if digest != source.sha256:
        message = (
            f"{source.name}: checksum changed; review the contract before updating"
        )
        raise RuntimeError(message)


def prepare(source: ProviderSource, output: Path) -> None:
    """Write *source*'s document into *output*, unless a valid one is there."""
    target = output / f"{source.name}-openapi.json"
    if target.is_file():
        try:
            document = json.loads(target.read_text())
            _validate(source, document)
        except json.JSONDecodeError, OSError, RuntimeError:
            pass
        else:
            return

    document = _parse(source, _fetch(source))
    _validate(source, document)
    output.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        newline="\n",
    )
    temporary.replace(target)


def main() -> None:
    """Fetch every pinned API document the tests read."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    for source in SOURCES:
        prepare(source, args.output.resolve())
        print(f"{source.name} {source.version}")


if __name__ == "__main__":
    main()

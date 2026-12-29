"""OvertureDB's website, for the tests that download from it."""

lazy import httpx2
lazy import pytest

lazy from overture.services.catalog import importer, presets
lazy from overture.utils.hashing import sha256_digest
lazy from tests.helpers.catalog_payloads import Publish


@pytest.fixture
def publish(monkeypatch: pytest.MonkeyPatch) -> Publish:
    """Serve one file and the ``SHA256SUMS`` beside it, as OvertureDB publishes them."""

    def published(name: str, content: bytes, *, sha256: str | None = None) -> list[str]:
        """Publish *content*, and return the paths requested from here on.

        The checksum is the content's own unless *sha256* is given.
        """
        requested: list[str] = []
        checksums = f"{sha256 or sha256_digest(content)}  {name}\n".encode()

        def answer(request: httpx2.Request) -> httpx2.Response:
            requested.append(request.url.path)
            files = {name: content, "SHA256SUMS": checksums}
            return httpx2.Response(200, content=files[request.url.path.split("/")[-1]])

        def client(**_options: object) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(transport=httpx2.MockTransport(answer))

        for module in (importer, presets):
            monkeypatch.setattr(module, "create_client", client)
        return requested

    return published

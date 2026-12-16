"""What services serve goes out with its caching, and a file's cleanup runs."""

lazy from pathlib import Path

lazy import pytest
lazy from fastapi import FastAPI
lazy from fastapi.testclient import TestClient

lazy from overture.services.served import Keep, ServedBytes, ServedFile
lazy from overture.web.served import bytes_response, file_response


@pytest.mark.parametrize(
    ("keep", "cache_control"),
    [
        (Keep.NEVER, "no-cache"),
        (Keep.A_WEEK, "max-age=604800"),
        (Keep.FOREVER, "private, max-age=31536000, immutable"),
        (None, None),
    ],
)
def test_bytes_go_out_with_how_long_a_browser_may_keep_them(
    keep: Keep | None, cache_control: str | None
) -> None:
    response = bytes_response(ServedBytes(b"image", "image/png", keep))

    assert response.body == b"image"
    assert response.media_type == "image/png"
    assert response.headers.get("cache-control") == cache_control


def test_a_file_is_sent_under_its_name_and_then_cleaned_up(tmp_path: Path) -> None:
    archive = tmp_path / "export.zip"
    archive.write_bytes(b"zip")
    cleaned: list[bool] = []
    app = FastAPI()

    @app.get("/file")
    def send() -> object:
        return file_response(
            ServedFile(
                archive,
                "application/zip",
                Keep.NEVER,
                filename="export.zip",
                cleanup=lambda: cleaned.append(True),
            )
        )

    with TestClient(app) as client:
        response = client.get("/file")

    assert response.content == b"zip"
    assert response.headers["cache-control"] == "no-cache"
    assert 'filename="export.zip"' in response.headers["content-disposition"]
    assert cleaned == [True]


def test_a_file_is_cleaned_up_when_sending_it_fails(tmp_path: Path) -> None:
    cleaned: list[bool] = []
    app = FastAPI()

    @app.get("/file")
    def send() -> object:
        return file_response(
            ServedFile(
                tmp_path / "gone.zip",
                "application/zip",
                cleanup=lambda: cleaned.append(True),
            )
        )

    with TestClient(app, raise_server_exceptions=False) as client:
        client.get("/file")

    assert cleaned == [True]

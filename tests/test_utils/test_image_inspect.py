"""Reading the size of an image whose header claims more pixels than are safe."""

lazy from io import BytesIO
lazy from pathlib import Path

lazy import pytest
lazy from PIL import Image

lazy from overture.utils.image import (
    UnsupportedImageFormatError,
    encoded_image_format,
    get_local_image_size,
    inspect_saved_image,
)
lazy from tests.helpers.factories import png_header


@pytest.mark.parametrize("side", [8_000, 20_000])
def test_refuses_an_image_over_the_pixel_limit(side: int) -> None:
    with pytest.raises(UnsupportedImageFormatError, match="exceed safety limit"):
        inspect_saved_image(png_header(side, side))


def test_an_image_pillow_refuses_to_open_has_no_size(tmp_path: Path) -> None:
    path = tmp_path / "poster.png"
    path.write_bytes(png_header(20_000, 20_000))

    assert get_local_image_size(path) == (0, 0)


def test_a_local_image_has_its_size(tmp_path: Path) -> None:
    path = tmp_path / "poster.png"
    Image.new("RGB", (20, 30)).save(path)

    assert get_local_image_size(path) == (20, 30)


def test_a_format_without_a_media_type_is_refused() -> None:
    data = BytesIO()
    Image.new("RGB", (2, 3)).save(data, "DDS")

    with pytest.raises(UnsupportedImageFormatError, match="Unsupported image format"):
        encoded_image_format(data.getvalue())

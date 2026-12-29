"""Artwork generated from a title and a style."""

lazy from io import BytesIO

lazy import pytest
lazy from PIL import Image

lazy from overture.domain import ArtStyle, ArtType
lazy from overture.utils.generated_art import FONT_FILES, font_coverage, render_art


def test_generated_art_is_the_same_for_the_same_title() -> None:
    first = render_art(ArtType.BACKGROUND, ArtStyle.LIGHT, "Studio Ghibli", "Studios")
    assert first == render_art(
        ArtType.BACKGROUND, ArtStyle.LIGHT, "Studio Ghibli", "Studios"
    )
    assert Image.open(BytesIO(first)).size == (3840, 2160)
    # Art without a title is the style's colours alone.
    untitled = render_art(ArtType.BACKGROUND, ArtStyle.LIGHT)
    assert untitled not in {first, render_art(ArtType.BACKGROUND, ArtStyle.DARK)}
    # A title without a heading is generated alone, with no rule above it.
    alone = render_art(ArtType.POSTER, ArtStyle.DARK, "Sagas")
    assert alone != render_art(ArtType.POSTER, ArtStyle.DARK, "Sagas", "Sagas")


def test_generated_gradients_are_dithered_rather_than_banded() -> None:
    background = Image.open(BytesIO(render_art(ArtType.BACKGROUND, ArtStyle.DARK)))
    width, height = background.size
    # A band is a run of rows of one level; the dark gradient spans about 17
    # levels over 2160 rows, so undithered bands would be over 100 rows tall.
    band = 0
    longest = 0
    previous = b""
    for y in range(height):
        row = background.crop((0, y, 8, y + 1)).tobytes()
        band = band + 1 if row == previous else 1
        longest = max(longest, band)
        previous = row
    assert longest < 16
    assert width == 3840


@pytest.mark.parametrize(
    "title",
    [
        "100 Years of Olympic Films: 1912\u20132012",
        "Amélie “Ghibli” — Ωμέγα Ёлки… № ½ € ★ ♫ 🎬",
        "千と千尋の神隠し スタジオジブリ 스튜디오 지브리 宫崎骏",
        "سلسلة أفلام الرعب עברית हिन्दी ภาษาไทย",
    ],
)
def test_bundled_fonts_draw_every_character_of_a_title(title: str) -> None:
    missing = {
        char
        for char in title
        if not any(ord(char) in font_coverage(name) for name in FONT_FILES)
    }
    assert not missing
    assert Image.open(BytesIO(render_art(ArtType.POSTER, ArtStyle.DARK, title)))

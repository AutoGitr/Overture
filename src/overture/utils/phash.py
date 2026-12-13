"""16x16 DCT perceptual hash using Pillow and the standard library.

The 256 lowest frequencies of a 64x64 greyscale rendition tell apart posters
that share a layout but differ in detail, such as another scan or grade,
while the same image at another size or encoding keeps nearly every bit.
"""

lazy import io
lazy import math
lazy import string
lazy from pathlib import Path
lazy from statistics import median

lazy from PIL import Image, UnidentifiedImageError

lazy from overture.utils.image import UnsupportedImageFormatError

PHASH_SIZE = 16
IMG_SIZE = 64
MAX_PHASH_PIXELS = 50_000_000

#: A frequency this weak is rounding error: zero in a flat or symmetric image.
_NEGLIGIBLE = 1e-4

# Precompute the low-frequency rows of the 64-point DCT-II matrix.
# C[k, n] = 2.0 * cos(pi * k * (2 * n + 1) / (2 * N)) for k in [0..15], n in [0..63]
_C: tuple[tuple[float, ...], ...] = tuple(
    tuple(
        2.0 * math.cos(math.pi * k * (2 * n + 1) / (2.0 * IMG_SIZE))
        for n in range(IMG_SIZE)
    )
    for k in range(PHASH_SIZE)
)


def compute_phash(image: Image.Image) -> str:
    """Compute a 256-bit perceptual hash formatted as a 64-character hex string."""
    width, height = image.size
    if width <= 0 or height <= 0 or width * height > MAX_PHASH_PIXELS:
        raise UnsupportedImageFormatError("Image dimensions exceed safety limit")

    # Pillow's size annotation includes an optional, untyped NumPy array alias.
    # This call uses only a tuple; NumPy is deliberately not a dependency.
    img = image.convert("L").resize(  # pyright: ignore[reportUnknownMemberType]
        (IMG_SIZE, IMG_SIZE), Image.Resampling.LANCZOS
    )
    raw = img.tobytes()

    columns = tuple(raw[column::IMG_SIZE] for column in range(IMG_SIZE))

    # Transform columns, then rows, retaining only the 16x16 low frequencies.
    d_rows = [
        [
            sum(weight * pixel for weight, pixel in zip(weights, column, strict=True))
            for column in columns
        ]
        for weights in _C
    ]

    coefficients = [
        sum(value * weight for value, weight in zip(row, weights, strict=True))
        for row in d_rows
        for weights in _C
    ]

    coefficients = [
        0.0 if abs(value) < _NEGLIGIBLE else value for value in coefficients
    ]
    threshold = median(coefficients)

    # Pack 64 bits row-major, including the DC coefficient in the median.
    hash_val = 0
    for value in coefficients:
        hash_val = (hash_val << 1) | (value > threshold)

    return f"{hash_val:0{PHASH_SIZE * PHASH_SIZE // 4}x}"


def _open_and_compute(source: str | Path | io.BytesIO) -> str:
    """Hash the image *source* holds.

    Raises:
        UnsupportedImageFormatError: When it is no image Pillow reads, or too
            large a one.
        OSError: When it cannot be read, or ends early.
    """
    try:
        with Image.open(source) as img:
            return compute_phash(img)
    except Image.DecompressionBombError as exc:
        raise UnsupportedImageFormatError(
            "Image dimensions exceed safety limit"
        ) from exc
    except (UnidentifiedImageError, ValueError) as exc:
        raise UnsupportedImageFormatError("Unreadable image") from exc


def compute_phash_from_bytes(data: bytes) -> str:
    """Compute the perceptual hash from encoded image bytes."""
    return _open_and_compute(io.BytesIO(data))


def compute_phash_from_file(file_path: str | Path) -> str:
    """Compute the perceptual hash directly from an image file path."""
    return _open_and_compute(file_path)


PHASH_HEX_LENGTH = (PHASH_SIZE * PHASH_SIZE) // 4
#: Steps a distance is counted in, from 0 (the same image) up.
_DISTANCE_STEPS = 32
_DISTANCE_SCALE = (PHASH_SIZE * PHASH_SIZE) // _DISTANCE_STEPS


def _parse_phash(value: str) -> int:
    """Parse the pHash format stored by Overture."""
    if len(value) != PHASH_HEX_LENGTH or any(c not in string.hexdigits for c in value):
        raise ValueError("Invalid pHash fingerprint")
    return int(value, 16)


def hamming_distance(hash1: str, hash2: str) -> int:
    """How far apart two perceptual hashes are, in 32 steps.

    Raises:
        ValueError: When either is not a hash Overture computes.
    """
    bits = (_parse_phash(hash1) ^ _parse_phash(hash2)).bit_count()
    return (bits + _DISTANCE_SCALE - 1) // _DISTANCE_SCALE


def same_image(first: str, second: str) -> bool:
    """Whether two perceptual hashes are the same image.

    Servers re-encode what they are sent, so images are compared by sight,
    not by bytes.
    """
    return hamming_distance(first, second) == 0

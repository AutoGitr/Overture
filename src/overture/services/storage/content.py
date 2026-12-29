"""An image or theme on its way to where it is kept."""

lazy from collections.abc import Callable
lazy from dataclasses import dataclass

lazy from overture.db.ledger import ContentFacts, Owner
lazy from overture.utils.image import SAVED_MEDIA_TYPES


@dataclass(frozen=True, slots=True)
class Content:
    """An image or theme held in memory."""

    data: bytes
    facts: ContentFacts
    #: The file extension it is saved under, such as ``.jpg``.
    extension: str

    @property
    def media_type(self) -> str:
        """The media type of an image's bytes."""
        return SAVED_MEDIA_TYPES[self.extension]


def _keep_selection(_owner: Owner) -> None:
    """Record no choice: the content is what the asset's own selection gives."""


@dataclass(frozen=True, slots=True)
class Chosen:
    """Content fetched for an asset, and what records the choice it came from."""

    content: Content
    select: Callable[[Owner], object] = _keep_selection

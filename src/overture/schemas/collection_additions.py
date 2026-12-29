"""New collections and sets, and the presets and files that offer some ready to add.

One form adds them all: a preset's or file's item arrives filled in for this
install, as :class:`NewCollection` or :class:`NewSet`, and is saved as it is or
as the person changed it.
"""

lazy from datetime import datetime
lazy from typing import Annotated, Literal, Self

lazy from pydantic import Field, model_validator

lazy from overture.schemas.base import PositiveId, PublicText, StrictBaseModel
lazy from overture.schemas.collection_presets import (
    PortableCollection,
    PortableGroup,
    PresetId,
    PresetMetadata,
)
lazy from overture.schemas.collections import (
    CollectionGroupPolicy,
    CollectionIdentity,
    CollectionRuleWrite,
)
lazy from overture.schemas.validators import RequiredGroupName

#: Collections and sets one request creates.
ADDITIONS_MAX = 500


class NewCollection(CollectionIdentity):
    """A collection to create, and what it was filled in from, if anything."""

    kind: Literal["collection"]
    rule: CollectionRuleWrite
    #: The preset's or file's collection it was filled in from, whose art it
    #: starts with.
    source: PortableCollection | None = None
    #: The group *source* came with. A collection that joins it gives it these
    #: defaults wherever it leaves one at Default.
    source_group: PortableGroup | None = None
    #: The OvertureDB preset *source* is from, whose changes to it are followed.
    preset_id: PresetId | None = None


class NewSet(StrictBaseModel):
    """A set to create in a group, and what it was filled in from, if anything.

    The group may exist, but not as a set; it keeps the defaults it has
    wherever *policy* leaves one null.
    """

    kind: Literal["set"]
    group: RequiredGroupName
    policy: CollectionGroupPolicy
    #: The preset's or file's set it was filled in from.
    source: PortableGroup | None = None
    #: The OvertureDB preset *source* is from, whose changes to it are followed.
    preset_id: PresetId | None = None

    @model_validator(mode="after")
    def validate_set(self) -> Self:
        """Require what makes the group a set."""
        if self.policy.generator is None:
            raise ValueError("Choose what the set makes collections for")
        return self


type Addition = Annotated[NewCollection | NewSet, Field(discriminator="kind")]


class CollectionAdditions(StrictBaseModel):
    """Collections and sets to create, each on its own."""

    items: Annotated[list[Addition], Field(min_length=1, max_length=ADDITIONS_MAX)]


class AddedCollection(StrictBaseModel):
    """What became of one collection or set to create."""

    #: The collection's title, or the set's group.
    name: str
    #: The group it joined, or its set runs in.
    group: str | None
    #: The collection created; none for a set, or when it was refused.
    collection_id: PositiveId | None = None
    #: Why it was refused, which leaves nothing of it saved.
    error: PublicText | None = None
    #: Why the collection, though created, lacks the art it was to start with.
    art_error: PublicText | None = None


class AddedCollections(StrictBaseModel):
    """What became of each collection and set, in the order they were sent."""

    items: list[AddedCollection]


class PresetItem(StrictBaseModel):
    """One collection or set of a preset or file."""

    kind: Literal["collection", "set"]
    #: The collection's title or the set's group.
    name: str
    #: What adds it, filled in for this install's libraries; none while the
    #: install lacks a library of any media type it holds.
    addition: Addition | None = None


class PresetListing(StrictBaseModel):
    """One OvertureDB preset, or a file, and what it offers."""

    id: str
    #: How it describes itself, which a file of the user's own may lack.
    preset: PresetMetadata | None = None
    #: Its sets, then its collections, in the file's order.
    items: list[PresetItem]
    #: What to set up before its collections can find their titles, such as
    #: "Set TMDB_READ_ACCESS_TOKEN to use TMDB".
    setup: list[PublicText] = Field(default_factory=list[PublicText])


class PresetGallery(StrictBaseModel):
    """The presets OvertureDB publishes."""

    generated_at: datetime | None = None
    presets: list[PresetListing] = Field(default_factory=list[PresetListing])
    #: Why the gallery could not be read.
    error: PublicText | None = None

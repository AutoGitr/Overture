"""MediaCollection model - media-server collections, their copies and members."""

lazy from datetime import datetime
lazy from typing import Any, ClassVar, Optional

lazy from sqlmodel import (
    JSON,
    Field,
    ForeignKeyConstraint,
    Index,
    Relationship,
    SQLModel,
    UniqueConstraint,
)

lazy from overture.db.columns import enum_type, typed_columns
lazy from overture.db.models.asset import Asset
lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import (
    CollectionKind,
    CollectionOrder,
    MediaType,
    library_server,
)
lazy from overture.utils.present import present
lazy from overture.utils.types import JsonValue


class MediaCollection(SQLModel, table=True):
    """One collection as Overture shows it, across every library it spans."""

    __tablename__: ClassVar[Any] = "media_collections"

    id: int | None = Field(default=None, primary_key=True)

    kind: CollectionKind = Field(
        default=CollectionKind.REGULAR, sa_type=enum_type(CollectionKind)
    )
    title: str = Field(default="", nullable=False)
    #: The summary and sort title the server holds, of a collection Overture
    #: does not manage; a managed one's follow from its policy.
    summary: str | None = None
    sort_title: str | None = None
    #: The summary the server had before Overture managed the collection.
    summary_source: str | None = None
    #: The group of a managed collection; an unmanaged one has none.
    group_id: int | None = Field(
        default=None,
        foreign_key="collection_groups.id",
        ondelete="RESTRICT",
        index=True,
    )
    #: The order its stored members are listed in.
    order_type: CollectionOrder = Field(
        default=CollectionOrder.RELEASE_ASC, sa_type=enum_type(CollectionOrder)
    )
    child_count: int = Field(default=0, nullable=False)
    server_added_at: datetime | None = None

    # TMDB collection ID the server itself names, such as a BoxSet's.
    provider_tmdb_id: int | None = None
    tmdb_collection_id: int | None = Field(default=None, index=True)
    #: The value its group's collection set created it for.
    generated_value: str | None = None

    last_matched_at: datetime | None = None

    # Whether the collection is included in theme workflows.
    monitored: bool = Field(default=True, nullable=False)
    #: Excluded by its collection set; kept off the server until selected again
    #: or deleted.
    deselected: bool = Field(default=False, nullable=False)
    #: When its members were last chosen by hand. A copy not sent them yet gets
    #: them in place of its own, even from a sync that otherwise appends.
    members_chosen_at: datetime | None = None

    group: Optional["CollectionGroup"] = Relationship(
        back_populates="collections",
        sa_relationship_kwargs={"lazy": "joined"},
    )
    rule: Optional["CollectionRule"] = Relationship(
        back_populates="collection",
        cascade_delete=True,
        sa_relationship_kwargs={"lazy": "joined", "uselist": False},
    )
    assets: list["Asset"] = Relationship(
        back_populates="collection",
        cascade_delete=True,
        sa_relationship_kwargs={"lazy": "selectin"},
    )
    copies: list["CollectionCopy"] = Relationship(
        back_populates="collection",
        cascade_delete=True,
        sa_relationship_kwargs={"lazy": "selectin", "order_by": "CollectionCopy.id"},
    )
    memberships: list["MediaCollectionMember"] = Relationship(
        back_populates="collection",
        cascade_delete=True,
        sa_relationship_kwargs={
            "lazy": "raise",
            "order_by": "MediaCollectionMember.position",
        },
    )

    def __init__(self, **data: object) -> None:
        # A new row holds none, so reading them never loads from the database.
        super().__init__(**{"assets": [], "copies": [], **data})

    @property
    def group_name(self) -> str | None:
        """The name of the collection's group, if it has one."""
        return self.group.name if self.group else None

    def leave_set(self) -> None:
        """Make a collection its group's set made an ordinary one.

        No set selects or withholds it any more, so it syncs as any other.
        """
        self.generated_value = None
        self.deselected = False

    @property
    def libraries(self) -> list["CollectionLibrary"]:
        """The libraries it spans, those of one copy together."""
        return [part for copy in self.copies for part in copy.libraries]

    @property
    def placed(self) -> list["CollectionCopy"]:
        """The copies a server holds now."""
        return [copy for copy in self.copies if copy.server_item_id is not None]

    def awaits_members(self, copy: "CollectionCopy") -> bool:
        """Whether *copy* was not sent the members last chosen by hand."""
        chosen, sent = self.members_chosen_at, copy.members_sent_at
        return chosen is not None and (sent is None or sent < chosen)

    def add_library(
        self,
        library_id: str,
        media_type: MediaType,
        *,
        spans: bool,
        criteria: dict[str, Any] | None = None,
    ) -> None:
        """Span another library, in its server's copy.

        *spans* says its server keeps one collection for all of its libraries,
        rather than one in each.
        """
        server_id = library_server(library_id)
        copy = (
            next((c for c in self.copies if c.server_id == server_id), None)
            if spans
            else None
        )
        if copy is None:
            copy = CollectionCopy(server_id=server_id)
            self.copies.append(copy)
        copy.libraries.append(
            CollectionLibrary(
                library_id=library_id, media_type=media_type, criteria=criteria
            )
        )

    def remove_library(self, part: "CollectionLibrary") -> None:
        """Span a library no more, nor hold a copy left without any."""
        for copy in list(self.copies):
            if part in copy.libraries:
                copy.libraries.remove(part)
                if not copy.libraries:
                    self.copies.remove(copy)

    def join_copies(self, kept_id: int | None, others: set[int | None]) -> None:
        """Have one copy hold the libraries of *others*, which go."""
        [kept] = [copy for copy in self.copies if copy.id == kept_id]
        for copy in [copy for copy in self.copies if copy.id in others]:
            for part in list(copy.libraries):
                # Taken out first, or it would be deleted with the copy it leaves.
                copy.libraries.remove(part)
                kept.libraries.append(part)
            self.copies.remove(copy)

    @property
    def media_types(self) -> list[MediaType]:
        """What its libraries hold, movies first."""
        held = {part.media_type for part in self.libraries}
        return [media_type for media_type in MediaType if media_type in held]

    @property
    def library_ids(self) -> list[str]:
        """The IDs of the libraries the collection spans."""
        return [part.library_id for part in self.libraries]


class CollectionCopy(SQLModel, table=True):
    """What one media server keeps of a collection, or is to keep at the next sync.

    Plex keeps a collection in each library; Jellyfin and Emby keep one for
    all of their libraries.
    """

    __tablename__: ClassVar[Any] = "collection_copies"
    __table_args__ = (
        UniqueConstraint(
            "server_id", "server_item_id", name="uq_collection_copies_server"
        ),
        UniqueConstraint("id", "collection_id", name="uq_collection_copies_collection"),
    )

    id: int | None = Field(default=None, primary_key=True)
    #: Set on flush from the collection that holds the copy, as :attr:`id` is.
    collection_id: int | None = Field(
        default=None,
        foreign_key="media_collections.id",
        ondelete="CASCADE",
        nullable=False,
        index=True,
    )
    server_id: int = Field(foreign_key="media_servers.id", ondelete="RESTRICT")
    #: The server's ID of its collection; null while it holds none.
    server_item_id: str | None = None
    #: The server's folder for its collection (Jellyfin BoxSets), where its
    #: theme goes.
    server_path: str | None = None
    #: Plex evaluates the members of the collection it holds itself.
    smart: bool = False
    #: The choices the server was last confirmed to have, by name, whether it
    #: holds the collection or keeps none for them; null before the first sync.
    #: A choice it does not name is unknown. See ``services.collections.state``.
    applied: dict[str, JsonValue] | None = Field(default=None, sa_type=JSON)
    #: Why the server refused the last sync; null once it took one.
    problem: str | None = None
    #: The members chosen by hand that the server was last sent, by when they
    #: were chosen; a new copy waits for none.
    members_sent_at: datetime | None = None

    collection: "MediaCollection" = Relationship(back_populates="copies")
    libraries: list["CollectionLibrary"] = Relationship(
        back_populates="server_copy",
        cascade_delete=True,
        # Joined, so the copies of many collections load with theirs in one query.
        sa_relationship_kwargs={"lazy": "joined", "order_by": "CollectionLibrary.id"},
    )

    def __init__(self, **data: object) -> None:
        super().__init__(**{"libraries": [], **data})

    def hold(
        self, server_item_id: str, server_path: str | None, *, smart: bool
    ) -> None:
        """Record the collection the server holds now, with nothing confirmed."""
        self.server_item_id = server_item_id
        self.server_path = server_path
        self.smart = smart
        self.applied = self.problem = None

    def forget(self) -> None:
        """Record that the server holds no collection, nor anything confirmed."""
        self.server_item_id = self.server_path = None
        self.smart = False
        self.applied = self.problem = None

    @property
    def held_id(self) -> str:
        """The server's ID of the collection it holds.

        Raises:
            ValueError: When it holds none.
        """
        return present(self.server_item_id, "The copy's server collection")

    @property
    def lead(self) -> "CollectionLibrary":
        """The library a server that needs one creates the collection in."""
        return self.libraries[0]

    @property
    def library_ids(self) -> tuple[str, ...]:
        """The IDs of the libraries whose members it holds, the lead's first."""
        return tuple(part.library_id for part in self.libraries)


class CollectionLibrary(SQLModel, table=True):
    """One library a collection spans, whose members a server copy holds."""

    __tablename__: ClassVar[Any] = "collection_libraries"
    __table_args__ = (
        UniqueConstraint("collection_id", "library_id", name="uq_collection_library"),
        ForeignKeyConstraint(
            ["copy_id", "collection_id"],
            ["collection_copies.id", "collection_copies.collection_id"],
            ondelete="CASCADE",
            name="fk_collection_libraries_copy",
        ),
        ForeignKeyConstraint(
            ["library_id", "media_type"],
            ["libraries.id", "libraries.media_type"],
            ondelete="RESTRICT",
            name="fk_collection_libraries_library",
        ),
        Index("ix_collection_libraries_copy", "copy_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    # Both are set on flush from the copy that holds the part. The collection is
    # named here too, so it spans a library once.
    copy_id: int | None = Field(default=None, nullable=False)
    collection_id: int | None = Field(default=None, nullable=False)
    library_id: str
    media_type: MediaType = Field(sa_type=enum_type(MediaType), index=True)
    #: A ``FilterGroup`` of field and source conditions. Null on a collection
    #: Overture does not manage, and on a library leaving a managed collection
    #: until the next sync removes it from the server.
    criteria: dict[str, Any] | None = Field(default=None, sa_type=JSON)
    server_copy: "CollectionCopy" = Relationship(back_populates="libraries")


class MediaCollectionMember(SQLModel, table=True):
    """Links a collection to the stored items it holds."""

    __tablename__: ClassVar[Any] = "media_collection_members"
    __table_args__ = (Index("ix_media_collection_members_item", "media_item_id"),)

    position: int = Field(default=0)
    collection_id: int = Field(
        foreign_key="media_collections.id", ondelete="CASCADE", primary_key=True
    )
    media_item_id: int = Field(
        foreign_key="media_items.id", ondelete="CASCADE", primary_key=True
    )

    collection: "MediaCollection" = Relationship(
        back_populates="memberships",
        sa_relationship_kwargs={"lazy": "raise"},
    )
    media_item: "MediaItem" = Relationship(
        back_populates="memberships",
        sa_relationship_kwargs={"lazy": "raise"},
    )


typed_columns(MediaCollection)
typed_columns(CollectionCopy)
typed_columns(CollectionLibrary)

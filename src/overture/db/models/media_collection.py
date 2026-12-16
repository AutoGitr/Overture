"""MediaCollection model - media-server collections and their members."""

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
lazy from overture.db.models.download_job import DownloadJob
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import (
    CollectionFiltering,
    CollectionKind,
    CollectionMode,
    CollectionOrder,
    MediaType,
)
lazy from overture.utils.time import utc_now


class MediaCollection(SQLModel, table=True):
    """One collection as Overture shows it, across every library it spans."""

    __tablename__: ClassVar[Any] = "media_collections"

    id: int | None = Field(default=None, primary_key=True)

    kind: CollectionKind = Field(
        default=CollectionKind.REGULAR, sa_type=enum_type(CollectionKind)
    )
    title: str = Field(default="", nullable=False)
    summary: str | None = None
    summary_source: str | None = None
    sort_title: str | None = None
    #: The group of a managed collection; an unmanaged one has none.
    group_id: int | None = Field(
        default=None,
        foreign_key="collection_groups.id",
        ondelete="RESTRICT",
        index=True,
    )
    collection_mode: CollectionMode | None = Field(
        default=None, sa_type=enum_type(CollectionMode)
    )
    order_type: CollectionOrder = Field(
        default=CollectionOrder.RELEASE_ASC, sa_type=enum_type(CollectionOrder)
    )
    collection_filtering: CollectionFiltering | None = Field(
        default=None, sa_type=enum_type(CollectionFiltering)
    )
    visible_home: bool = False
    visible_shared: bool = False
    visible_library: bool = False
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
    # Saved in Overture and not yet sent to the server. Library syncs keep the
    # saved choices, and the scheduler never creates a collection still unsynced.
    unsynced: bool = Field(default=False, nullable=False)
    #: Its members were chosen in Overture since the last sync, so that sync
    #: sends them in place of the server's, even when it only appends.
    unsynced_members: bool = Field(default=False, nullable=False)

    # Unset until a sync lists the collection; such rows are not shown.
    last_synced_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime | None = None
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
    libraries: list["CollectionLibrary"] = Relationship(
        back_populates="collection",
        cascade_delete=True,
        sa_relationship_kwargs={"lazy": "selectin", "order_by": "CollectionLibrary.id"},
    )
    download_jobs: list["DownloadJob"] = Relationship(
        back_populates="collection",
        cascade_delete=True,
        sa_relationship_kwargs={"lazy": "raise"},
    )
    memberships: list["MediaCollectionMember"] = Relationship(
        back_populates="collection",
        cascade_delete=True,
        sa_relationship_kwargs={
            "lazy": "raise",
            "order_by": "MediaCollectionMember.position",
        },
    )

    def __init__(self, **data: Any) -> None:
        super().__init__(**data)
        # A new row holds no assets, so reading them never loads from the database.
        if "assets" not in data:
            self.assets = []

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
    def copies(self) -> list["CollectionLibrary"]:
        """One part for each server collection holding it.

        Jellyfin and Emby hold every library's members in one collection, so
        several parts can name the same copy; the first stands for it.
        """
        seen: set[tuple[int, str]] = set()
        copies: list[CollectionLibrary] = []
        for part in self.libraries:
            if (
                part.server_item_id
                and (key := (part.server_id, part.server_item_id)) not in seen
            ):
                seen.add(key)
                copies.append(part)
        return copies

    @property
    def media_types(self) -> list[MediaType]:
        """What its libraries hold, movies first."""
        held = {part.media_type for part in self.libraries}
        return [media_type for media_type in MediaType if media_type in held]

    @property
    def library_ids(self) -> list[str]:
        """The IDs of the libraries the collection spans."""
        return [part.library_id for part in self.libraries]


class CollectionLibrary(SQLModel, table=True):
    """One library a collection spans, and where its server keeps its members.

    Jellyfin and Emby keep collections outside their libraries, so every
    library of a collection on one of them names the same server collection;
    Plex keeps one in each library. Libraries of several servers make a
    collection on each.
    """

    __tablename__: ClassVar[Any] = "collection_libraries"
    __table_args__ = (
        UniqueConstraint("collection_id", "library_id", name="uq_collection_library"),
        ForeignKeyConstraint(
            ["library_id", "media_type"],
            ["libraries.id", "libraries.media_type"],
            ondelete="RESTRICT",
            name="fk_collection_libraries_library",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    #: Set on flush from the collection that holds the part, as :attr:`id` is.
    collection_id: int | None = Field(
        default=None,
        foreign_key="media_collections.id",
        ondelete="CASCADE",
        index=True,
        nullable=False,
    )
    library_id: str
    media_type: MediaType = Field(sa_type=enum_type(MediaType), index=True)
    #: The library's server; the library ID names it as well.
    server_id: int = Field(foreign_key="media_servers.id", ondelete="RESTRICT")
    # Null while the collection is withheld from the server.
    server_item_id: str | None = Field(default=None, index=True)
    #: The server's folder for its collection (Jellyfin BoxSets), where its
    #: theme goes.
    server_path: str | None = None
    #: A ``FilterGroup`` of field and source conditions. Null on a collection
    #: Overture does not manage, and on a library leaving a managed collection
    #: until the next sync removes it from the server.
    criteria: dict[str, Any] | None = Field(default=None, sa_type=JSON)
    collection: "MediaCollection" = Relationship(back_populates="libraries")
    # Read only: the media type is the part's own, which the key shares.
    library: Optional["Library"] = Relationship(
        sa_relationship_kwargs={"lazy": "raise", "viewonly": True}
    )

    @property
    def copy_id(self) -> str:
        """The ID of the server collection holding this library's members.

        Raises:
            ValueError: When the server holds no collection for it yet.
        """
        if self.server_item_id is None:
            raise ValueError("The library has no server collection yet")
        return self.server_item_id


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
typed_columns(CollectionLibrary)

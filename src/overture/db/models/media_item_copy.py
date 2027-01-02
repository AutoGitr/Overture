"""MediaItemCopy model - what each media server keeps for its copy of a title."""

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
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import MediaType


class MediaItemCopy(SQLModel, table=True):
    """One media server's copy of a title, and the facts that server keeps for it.

    The title itself (:class:`MediaItem`) is described by its lead copy: the
    one on the first server in MEDIA_SERVERS that lists it.
    """

    __tablename__: ClassVar[Any] = "media_item_copies"
    __table_args__ = (
        UniqueConstraint("media_item_id", "server_id", name="uq_media_item_copy"),
        UniqueConstraint(
            "server_id",
            "media_type",
            "server_item_id",
            name="uq_media_item_copy_server",
        ),
        ForeignKeyConstraint(
            ["library_id", "media_type"],
            ["libraries.id", "libraries.media_type"],
            ondelete="RESTRICT",
            name="fk_media_item_copies_library",
        ),
        Index("ix_media_item_copies_library", "library_id", "removed_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    # Its own index beside the unique one: SQLite settles a tie by the index made
    # last, and through ix_media_item_copies_library it reads a whole library to
    # find a few titles' copies.
    #: Set on flush from the title that holds the copy, as :attr:`id` is.
    media_item_id: int = Field(
        default=None,
        foreign_key="media_items.id",
        ondelete="CASCADE",
        nullable=False,
        index=True,
    )
    server_id: int = Field(foreign_key="media_servers.id", ondelete="RESTRICT")
    media_type: MediaType = Field(sa_type=enum_type(MediaType))
    server_item_id: str
    library_id: str
    added_at: datetime | None = None
    #: When the server's last complete listing left it out.
    removed_at: datetime | None = None
    #: Play state and rating of the account Overture uses on this server.
    plays: int | None = None
    last_played_at: datetime | None = None
    unplayed: bool | None = None
    in_progress: bool | None = None
    user_rating: float | None = None
    #: Plex labels, or Jellyfin and Emby tags, on this server.
    labels: list[str] = Field(default_factory=list, sa_type=JSON)
    #: This server's metadata version the stored credits were read at, for
    #: servers whose listings omit credits (Jellyfin and Emby).
    credits_etag: str | None = None
    #: The version of the poster and background this server shows for the
    #: title, from ``image_version``; null when it shows none.
    poster_version: str | None = None
    background_version: str | None = None

    media_item: Optional["MediaItem"] = Relationship(
        back_populates="copies", sa_relationship_kwargs={"lazy": "raise"}
    )


class SeasonCopy(SQLModel, table=True):
    """One media server's ID of a season of a title it holds."""

    __tablename__: ClassVar[Any] = "season_copies"

    #: Set on flush from the season that holds the copy.
    season_id: int = Field(
        default=None, foreign_key="seasons.id", ondelete="CASCADE", primary_key=True
    )
    server_id: int = Field(
        foreign_key="media_servers.id", ondelete="RESTRICT", primary_key=True
    )
    server_item_id: str
    #: The version of the poster this server shows for the season, from
    #: ``image_version``; null when it shows none.
    poster_version: str | None = None


typed_columns(MediaItemCopy)
typed_columns(SeasonCopy)

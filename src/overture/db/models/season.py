"""Season model - show seasons."""

lazy from datetime import datetime
lazy from typing import Any, ClassVar, Optional

lazy from sqlmodel import (
    Field,
    Index,
    Relationship,
    SQLModel,
    UniqueConstraint,
)

lazy from overture.db.columns import typed_columns
lazy from overture.db.models.asset import Asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import SeasonCopy


class Season(SQLModel, table=True):
    """One season of a TV show."""

    __tablename__: ClassVar[Any] = "seasons"
    __table_args__ = (
        UniqueConstraint("media_item_id", "season_num", name="uq_season"),
        Index("ix_seasons_item_episodes", "media_item_id", "episode_count"),
        Index(
            "ix_seasons_item_number_episodes",
            "media_item_id",
            "season_num",
            "episode_count",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    #: Set on flush from the title that holds the season, as :attr:`id` is.
    media_item_id: int = Field(
        default=None, foreign_key="media_items.id", ondelete="CASCADE", nullable=False
    )
    season_num: int = Field(nullable=False)  # 0 = specials
    title: str | None = None

    episode_count: int = Field(default=0, nullable=False)

    folder_path: str | None = None

    last_matched_at: datetime | None = None

    # Relationships
    media_item: Optional["MediaItem"] = Relationship(
        back_populates="seasons",
        sa_relationship_kwargs={"lazy": "raise"},
    )
    assets: list["Asset"] = Relationship(
        back_populates="season",
        cascade_delete=True,
        sa_relationship_kwargs={"lazy": "selectin"},
    )
    copies: list["SeasonCopy"] = Relationship(
        cascade_delete=True, sa_relationship_kwargs={"lazy": "raise"}
    )

    def __init__(self, **data: object) -> None:
        super().__init__(**{"assets": [], **data})


typed_columns(Season)

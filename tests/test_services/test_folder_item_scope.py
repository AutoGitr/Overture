"""Sidebar item snapshots scope the asset renamer and the audit."""

lazy from pathlib import Path

lazy import pytest
lazy from pydantic import ValidationError
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, MediaType
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.schemas.audit import AuditRequest
lazy from overture.schemas.renamer import ScanRequest
lazy from overture.services.audit.work import AuditTarget, plan_audit
lazy from overture.services.renamer import scan
lazy from overture.utils.time import utc_now
lazy from tests.helpers.factories import MediaItemFactory
lazy from tests.helpers.runtime_helpers import make_local_assets, row_id


@pytest.mark.parametrize("model", [ScanRequest, AuditRequest])
@pytest.mark.parametrize(
    "scope",
    [
        {"item_ids": []},
        {"item_ids": [0]},
        {"item_ids": [1], "movie_folders": ["/media/movies"]},
        {"item_ids": [1], "show_folders": ["/media/tv"]},
    ],
)
def test_invalid_item_scopes_are_rejected(
    model: type[ScanRequest | AuditRequest], scope: dict[str, object]
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(scope)


@pytest.mark.parametrize("model", [ScanRequest, AuditRequest])
def test_item_scopes_are_deduplicated(
    model: type[ScanRequest | AuditRequest],
) -> None:
    assert model(item_ids=[3, 1, 3]).item_ids == [3, 1]


async def test_item_folders_skip_removed_and_folderless_items(
    db_session: AsyncSession, media_item_factory: MediaItemFactory
) -> None:
    movie = media_item_factory(
        id=None, server_item_id="movie", folder_path="/media/movies/Alien"
    )
    show = media_item_factory(
        id=None,
        server_item_id="show",
        media_type=MediaType.SHOW,
        folder_path="/media/tv/Atlanta",
        monitored=False,
    )
    folderless = media_item_factory(id=None, server_item_id="none", folder_path=None)
    removed = media_item_factory(
        id=None,
        server_item_id="removed",
        folder_path="/media/movies/Gone",
        server_removed_at=utc_now(),
    )
    db_session.add_all([movie, show, folderless, removed])
    await db_session.commit()

    folders = await MediaItemRepository(db_session).item_folders(
        [row_id(item) for item in (movie, show, folderless, removed)]
    )

    assert sorted(folders) == [
        ("/media/movies/Alien", "movie"),
        ("/media/tv/Atlanta", "show"),
    ]


async def test_an_item_scope_may_name_more_titles_than_sqlite_binds(
    db_session: AsyncSession, media_item_factory: MediaItemFactory
) -> None:
    movie = media_item_factory(
        id=None, server_item_id="movie", folder_path="/media/movies/Alien"
    )
    db_session.add(movie)
    await db_session.commit()
    # SQLite binds at most 32,766 parameters a statement.
    selected = [row_id(movie), *range(1_000_000, 1_040_000)]
    repo = MediaItemRepository(db_session)

    assert await repo.item_folders(selected) == [("/media/movies/Alien", "movie")]
    page = await repo.list_with_folder_paths(item_ids=selected, after_id=0, limit=2)
    assert [item.id for item in page] == [row_id(movie)]


def test_selected_folders_are_scanned_movies_first_then_by_name() -> None:
    folders = [
        ("/media/movies/Alien", MediaType.MOVIE),
        ("/media/movies/Zodiac", MediaType.MOVIE),
        ("/media/tv/Atlanta", MediaType.SHOW),
        ("/media/tv/Twin Peaks", MediaType.SHOW),
    ]

    assert scan.item_folders(reversed(folders)) == folders


async def test_audit_work_covers_only_the_selected_items(
    tmp_path: Path,
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    folders = {name: tmp_path / "movies" / name for name in ("Selected", "Other")}
    for folder in folders.values():
        folder.mkdir(parents=True)
        (folder / "poster.jpg").write_bytes(b"poster")
    items = [
        media_item_factory(
            id=None, server_item_id=name, title=name, folder_path=str(folder)
        )
        for name, folder in folders.items()
    ]
    db_session.add_all(items)
    await db_session.commit()
    selected = row_id(items[0])

    targets = await plan_audit(
        AuditRequest(item_ids=[selected], art_types=[ArtType.POSTER]),
        make_local_assets(app_config=app_config, database=database),
        database=database,
    )

    assert targets == [AuditTarget(selected, ArtType.POSTER)]

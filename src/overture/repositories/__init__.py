"""Focused database query boundaries."""

lazy from overture.repositories.catalog import CatalogRepository as CatalogRepository
lazy from overture.repositories.collection_items import (
    CollectionItemRepository as CollectionItemRepository,
)
lazy from overture.repositories.collections import (
    CollectionRepository as CollectionRepository,
)
lazy from overture.repositories.downloads import (
    DownloadJobRepository as DownloadJobRepository,
)
lazy from overture.repositories.media_items import (
    MediaItemRepository as MediaItemRepository,
)
lazy from overture.repositories.saved_schedules import (
    SavedScheduleRepository as SavedScheduleRepository,
)
lazy from overture.repositories.seasons import SeasonRepository as SeasonRepository

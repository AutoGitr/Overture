"""Stats router - application metrics and storage statistics."""

lazy from overture.dependencies import StatsDep
lazy from overture.routers.auth import authenticated_router
lazy from overture.schemas.stats import StatsResponse

router = authenticated_router(prefix="/stats", tags=["stats"])


@router.get("")
async def get_stats(stats: StatsDep) -> StatsResponse:
    """Return aggregated totals, percentages, sizes, and database statistics."""
    return await stats.get_stats()

"""Audit runs: planning every target, auditing each, and reporting them."""

lazy from contextlib import aclosing
lazy from dataclasses import replace
lazy from datetime import date

lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import ServerAsset
lazy from overture.jobs.runner import ManagedJob
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.audit import AuditRequest, AuditResult, AuditStatus
lazy from overture.services.audit.collection_assets import (
    audit_collection_art,
    audit_collection_theme,
)
lazy from overture.services.audit.context import AuditContext, finding
lazy from overture.services.audit.item_art import audit_item_art
lazy from overture.services.audit.themes import audit_item_theme
lazy from overture.services.audit.work import (
    AuditTarget,
    plan_audit,
    plan_collection_audit,
)
lazy from overture.services.downloads.targets import target_label
lazy from overture.utils.concurrency import in_order
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.failures import Failure, attempt

#: Targets audited at once. A target mostly waits on the media server, so a
#: few overlap well; fingerprinting stays bounded by the image workers.
AUDIT_CONCURRENCY = 8


async def run_audit(
    job: ManagedJob,
    params: AuditRequest,
    *,
    audit_context: AuditContext,
    today: date,
) -> None:
    """Compare local images and themes to active media-server assets.

    *today* is the date where Overture runs, which decides the collections in
    season.

    Every target is planned before the first comparison, so the total is fixed
    from the start.
    """
    # Servers down now are left out rather than reported for every target.
    audit_context = replace(
        audit_context,
        servers=frozenset(
            provider.server_id
            for provider, _ in await audit_context.provider_registry.answers(
                lambda provider: provider.require_reachable()
            )
        ),
    )
    targets = await plan_audit(
        params,
        audit_context.local_assets,
        database=audit_context.database,
        read=job.read,
    )
    if params.check_collections:
        collections = await plan_collection_audit(
            params, database=audit_context.database, today=today
        )
        targets.extend(collections)
        await job.read(len(collections))
    await job.planned(len(targets))

    async def audit(target: AuditTarget) -> tuple[AuditTarget, list[AuditResult]]:
        return target, await audit_target(target, context=audit_context)

    async with aclosing(in_order(targets, audit, limit=AUDIT_CONCURRENCY)) as audited:
        async for target, results in audited:
            # One line per server compared; the last one finishes the target.
            for index, result in enumerate(results, start=1):
                job.collect(*differences([result]))
                await job.report(
                    result.status.outcome,
                    f"{result.title} ({target.asset})",
                    result.reason or result.status,
                    finished=index == len(results),
                    server=result.log_server,
                )


async def audit_target(
    target: AuditTarget, *, context: AuditContext
) -> list[AuditResult]:
    """Audit one target; return one result per server asset compared.

    A target whose results all match is one the server shows exactly. One that
    fails before a server is compared is a single error.
    """
    theme = target.asset is ServerAsset.THEME
    result = AuditResult(
        kind="theme" if theme else "art",
        item_id=target.item_id,
        season_id=target.season_id,
        collection_id=target.collection_id,
        art_type=target.asset,
        status=AuditStatus.ERROR,
        title=target.owner,
        server_image_present=None if theme else False,
    )
    audited = await attempt(
        f"Audit of {target.owner}",
        _audit_item(result, target.item_id, context)
        if target.item_id is not None
        else _audit_collection(result, target.collection_id or 0, context),
    )
    if isinstance(audited, Failure):
        return [finding(result, AuditStatus.ERROR, audited.reason)]
    return audited


async def _audit_item(
    result: AuditResult, item_id: int, context: AuditContext
) -> list[AuditResult]:
    """Audit the asset *result* names of a title, or of one of its seasons."""
    art_type = result.art_type.art_type
    season = None
    async with context.database.read_session() as session:
        item = await session.get(MediaItem, item_id)
        if item is None:
            raise NotFoundError("Item not found")
        if result.season_id is not None:
            season = await SeasonRepository(session).get_for_item(
                result.season_id, item_id
            )
            if season is None:
                raise NotFoundError("Season not found")
    result.title = target_label(item, season=season)
    result.media_type = item.media_type
    result.season_num = season.season_num if season else None
    if art_type is None:
        return await audit_item_theme(result, item, context)
    return await audit_item_art(result, item, season, art_type, context)


async def _audit_collection(
    result: AuditResult, collection_id: int, context: AuditContext
) -> list[AuditResult]:
    """Audit the asset *result* names of a collection."""
    async with context.database.read_session() as session:
        row = await CollectionRepository(session).get(collection_id)
    if row is None:
        raise NotFoundError("Collection not found")
    result.title = row.title
    if (art_type := result.art_type.art_type) is None:
        return await audit_collection_theme(result, row, context)
    return await audit_collection_art(result, row, art_type, context)


def differences(results: list[AuditResult]) -> list[AuditResult]:
    """Return the results whose server asset differs from the local file."""
    return [result for result in results if not result.status.matched]

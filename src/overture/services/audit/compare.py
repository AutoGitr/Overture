"""Audit runs: planning every target, auditing each, and reporting them."""

lazy import logging
lazy from contextlib import aclosing
lazy from dataclasses import replace
lazy from datetime import date

lazy from overture.domain import JobOutcome
lazy from overture.jobs.runner import JobContext, run_managed_job
lazy from overture.jobs.tally import AuditTally
lazy from overture.schemas.audit import AuditRequest, AuditResult
lazy from overture.services.audit.collection_assets import (
    audit_collection_art,
    audit_collection_theme,
)
lazy from overture.services.audit.context import AuditContext
lazy from overture.services.audit.item_art import audit_item_art
lazy from overture.services.audit.themes import audit_item_theme
lazy from overture.services.audit.work import (
    AuditWork,
    CollectionAuditTarget,
    plan_audit,
    plan_collection_audit,
)
lazy from overture.utils.concurrency import in_order
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.security import sanitise_error

logger = logging.getLogger(__name__)


#: Targets audited at once. A target mostly waits on the media server, so a
#: few overlap well; fingerprinting stays bounded by the image workers.
AUDIT_CONCURRENCY = 8


async def run_audit(
    params: AuditRequest,
    job_context: JobContext,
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
    tally = AuditTally()

    async with run_managed_job(
        job_context,
        tally,
        database=audit_context.database,
    ) as job:
        await job.started()
        # Servers down now are left out rather than reported for every target.
        audit_context = replace(
            audit_context,
            servers=frozenset(
                provider.server_id
                for provider in await audit_context.provider_registry.reachable()
            ),
        )
        targets: list[AuditWork] = list(
            await plan_audit(
                params,
                audit_context.local_assets,
                database=audit_context.database,
                read=job.read,
            )
        )
        if params.check_collections:
            collections = await plan_collection_audit(
                params, database=audit_context.database, today=today
            )
            targets.extend(collections)
            await job.read(len(collections))
        await job.planned(len(targets))
        async with aclosing(
            in_order(
                targets,
                lambda target: _audit_or_fail(target, context=audit_context),
                limit=AUDIT_CONCURRENCY,
            )
        ) as audited:
            async for target, results in audited:
                if job.stop_requested():
                    break
                if isinstance(results, Failure):
                    await job.report(
                        JobOutcome.ERROR,
                        f"{_owner(target)} ({target.asset})",
                        sanitise_error(results.reason),
                    )
                    continue
                # One line per server compared; the last one finishes the target.
                for index, result in enumerate(results, start=1):
                    await job.report(
                        result.status.outcome,
                        f"{result.title or _owner(target)} ({target.asset})",
                        result.reason or result.status,
                        finished=index == len(results),
                        server=result.log_server,
                        results=tally.collect(*differences([result])),
                    )


async def _audit_or_fail(
    target: AuditWork, *, context: AuditContext
) -> tuple[AuditWork, list[AuditResult] | Failure]:
    """Audit one target, returning what failed it instead of ending the run."""
    return target, await attempt(
        f"Audit of {_owner(target)}", audit_target(target, context=context)
    )


def _owner(target: AuditWork) -> str:
    """Name a target's owner when its title is unknown."""
    if isinstance(target, CollectionAuditTarget):
        return f"collection {target.collection_id}"
    return f"item {target.item_id}"


async def audit_target(
    target: AuditWork, *, context: AuditContext
) -> list[AuditResult]:
    """Audit one target; return one result per server asset compared.

    A target whose results all match is one the server shows exactly.
    """
    if isinstance(target, CollectionAuditTarget):
        if (art_type := target.asset.art_type) is None:
            return await audit_collection_theme(target, context=context)
        return await audit_collection_art(target, art_type, context=context)
    if target.art_type is None:
        return await audit_item_theme(target, context=context)
    return await audit_item_art(target, target.art_type, context=context)


def differences(results: list[AuditResult]) -> list[AuditResult]:
    """Return the results whose server asset differs from the local file."""
    return [result for result in results if not result.status.matched]

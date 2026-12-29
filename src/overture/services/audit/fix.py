"""Fix audit findings, then wait until the media server shows the fix.

A media server queues a refresh and answers at once, so an accepted request
says nothing about what the server shows. Each fixed file is audited again
until it matches, and only then is its finding marked fixed.
"""

lazy import asyncio
lazy import time
lazy from collections import defaultdict
lazy from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
lazy from contextlib import aclosing
lazy from dataclasses import dataclass, field, replace

lazy from overture.domain import JobOutcome, ServerAsset
lazy from overture.jobs.runner import ManagedJob
lazy from overture.media_servers.registry import log_server
lazy from overture.schemas.audit import AuditResult
lazy from overture.schemas.job_log import LogServer
lazy from overture.services.audit.compare import (
    AUDIT_CONCURRENCY,
    audit_target,
    differences,
)
lazy from overture.services.audit.context import NO_SERVER_COPY, AuditContext
lazy from overture.services.audit.work import AuditTarget
lazy from overture.utils.concurrency import in_order
lazy from overture.utils.errors import ConflictError, InvalidRequestError
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.threads import finish

#: Seconds between audits of the fixed files the server does not show yet.
CHECK_INTERVAL_SECONDS = 10.0
#: Seconds the server may go without showing another fixed file before the
#: rest are reported unchanged. A server works through its refresh queue one
#: item at a time, so a large selection keeps settling for as long as it
#: makes progress.
IDLE_TIMEOUT_SECONDS = 180.0

#: Stores changed audit findings at their places in the audit's results.
type SaveFindings = Callable[[Mapping[int, AuditResult]], Awaitable[None]]


@dataclass(slots=True, eq=False)
class AuditFix:
    """One audited file being fixed on one server, and the findings it settles."""

    target: AuditTarget
    #: The database's number of the server whose copy is fixed.
    server: int
    #: That server's ID of the title, season or collection.
    server_item_id: str
    label: str
    #: The findings, by their places in the audit's results.
    findings: dict[int, AuditResult] = field(default_factory=dict[int, AuditResult])
    #: The server as the log names it, while it is configured.
    log_server: LogServer | None = None
    #: Why the fix failed, or how the server still differs.
    error: str | None = None


def plan_fixes(findings: Mapping[int, AuditResult]) -> list[AuditFix]:
    """Return one fix per file and server; a server's themes of an item are one.

    Raises:
        InvalidRequestError: When a finding, such as a missing local file, is
            about no server, so there is nothing to fix.
    """
    fixes: dict[object, AuditFix] = {}
    for place, finding in findings.items():
        label = f"{finding.title} ({finding.art_type})"
        if finding.server_id is None:
            raise InvalidRequestError(f"No media server holds {label} to fix")
        target = AuditTarget(
            finding.art_type, finding.item_id, finding.season_id, finding.collection_id
        )
        copy = (finding.server_id, finding.server_item_id or "")
        fix = fixes.setdefault((target, copy), AuditFix(target, *copy, label))
        fix.findings[place] = finding
    return list(fixes.values())


async def _mark(
    fixes: Iterable[AuditFix], save: SaveFindings, *, refreshed: bool | None = None
) -> None:
    """Store where *fixes* stand on their findings: under way, verified or failed."""
    changed = {
        place: finding.model_copy(
            update={"refreshed": refreshed, "refresh_error": fix.error}
        )
        for fix in fixes
        for place, finding in fix.findings.items()
    }
    if changed:
        await save(changed)


async def _apply(fixes: Sequence[AuditFix], context: AuditContext) -> None:
    """Fix every selected finding on its media server.

    A stop lets the server call under way end, so its outcome is never unknown.
    """
    # What sending each collection's file to its servers failed with.
    sent: dict[AuditTarget, str | None] = {}
    refreshes: defaultdict[tuple[int, str], list[AuditFix]] = defaultdict(list)
    for fix in fixes:
        target = fix.target
        if target.collection_id is not None:
            if target not in sent:
                sent[target] = await _failed(
                    fix, _reupload(target.asset, target.collection_id, context)
                )
            fix.error = sent[target]
        else:
            fix.error = await _failed(fix, _delete_themes(fix, context))
            if fix.error is None:
                refreshes[fix.server, fix.server_item_id].append(fix)

    # One refresh reloads everything selected of an item.
    for (server, server_item_id), group in refreshes.items():
        error = await _failed(
            group[0],
            finish(
                context.provider_registry.get(server).refresh_item(
                    server_item_id, unlock={fix.target.asset for fix in group}
                )
            ),
        )
        for fix in group:
            fix.error = error


async def _failed(fix: AuditFix, work: Awaitable[object]) -> str | None:
    """Await a step of *fix*, and return why it failed, if it did."""
    done = await attempt(f"Fixing {fix.label}", work)
    return done.reason if isinstance(done, Failure) else None


async def _reupload(
    asset: ServerAsset, collection_id: int, context: AuditContext
) -> None:
    """Upload an asset Overture holds to each server's copy of its collection."""
    art_type = asset.art_type
    await finish(
        context.theme_handler.reupload(collection_id)
        if art_type is None
        else context.collection_art.reupload(collection_id, art_type)
    )


async def _delete_themes(fix: AuditFix, context: AuditContext) -> None:
    """Delete the selected themes from the server's item, which must still hold it."""
    context.provider_registry.get(fix.server)
    for owner in await context.owners(fix.target.item_id or 0, fix.target.season_id):
        if (owner.provider.server_id, owner.server_item_id) == (
            fix.server,
            fix.server_item_id,
        ):
            break
    else:
        raise ConflictError(NO_SERVER_COPY)
    for finding in fix.findings.values():
        if finding.theme_id is not None:
            await finish(
                owner.provider.delete_theme(owner.server_item_id, finding.theme_id)
            )


async def _difference(
    fix: AuditFix, context: AuditContext
) -> tuple[AuditFix, str | None]:
    """Audit the fixed file again; return how its server differs, or ``None``."""
    results = [
        result
        for result in await audit_target(fix.target, context=context)
        if result.server_id in {None, fix.server}
    ]
    if not results:
        return fix, "The media server no longer holds it"
    if not (differing := differences(results)):
        return fix, None
    return fix, differing[0].reason or differing[0].status


async def _verify(
    fixes: list[AuditFix], job: ManagedJob, context: AuditContext, save: SaveFindings
) -> None:
    """Audit the fixed files until the server shows them, or stops changing."""
    pending = dict.fromkeys(fixes, "")
    changed_at = time.monotonic()
    while pending:
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
        verified: list[AuditFix] = []
        async with aclosing(
            in_order(
                list(pending),
                lambda fix: _difference(fix, context),
                limit=AUDIT_CONCURRENCY,
            )
        ) as audited:
            async for fix, difference in audited:
                if difference is not None:
                    pending[fix] = difference
                    continue
                del pending[fix]
                verified.append(fix)
                await job.report(
                    JobOutcome.MATCHED,
                    fix.label,
                    "media server now shows the local file",
                    server=fix.log_server,
                )
        if verified:
            changed_at = time.monotonic()
            await _mark(verified, save, refreshed=True)
        elif time.monotonic() - changed_at >= IDLE_TIMEOUT_SECONDS:
            break

    for fix, difference in pending.items():
        fix.error = f"Still differs after refresh: {difference}"
        await job.report(
            JobOutcome.MISMATCH, fix.label, fix.error, server=fix.log_server
        )
    await _mark(pending, save)


async def run_audit_fix(
    job: ManagedJob,
    fixes: Sequence[AuditFix],
    *,
    context: AuditContext,
    save: SaveFindings,
) -> None:
    """Apply *fixes*, then verify each against the media server.

    Every finding is first marked pending, so an outcome from an earlier fix
    stops showing; each then settles as verified, unchanged or failed.
    """
    context = replace(context, servers=frozenset(fix.server for fix in fixes))
    registry = context.provider_registry
    for fix in fixes:
        if (provider := registry.find(fix.server)) is not None:
            fix.log_server = log_server(provider)
    await job.planned(len(fixes))
    await _mark(fixes, save)
    await _apply(fixes, context)

    for fix in fixes:
        if fix.error is not None:
            await job.report(
                JobOutcome.ERROR, fix.label, fix.error, server=fix.log_server
            )
    await _mark([fix for fix in fixes if fix.error is not None], save)
    await _verify([fix for fix in fixes if fix.error is None], job, context, save)

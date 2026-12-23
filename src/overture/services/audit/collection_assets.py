"""Audit comparison of the images and themes Overture holds for collections."""

lazy from collections.abc import Callable

lazy from overture.db.ledger import (
    Destination,
    Evidence,
    delivery,
    file_facts,
    observe,
    read_asset,
    record_file,
)
lazy from overture.db.models.asset import Asset
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import ArtType, DeliveryChannel, ServerAsset
lazy from overture.media_servers.registry import Provider
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.audit import AuditResult, AuditStatus
lazy from overture.services.audit.context import (
    AuditContext,
    finding,
    for_server,
    image_finding,
    on_server,
)
lazy from overture.services.audit.themes import (
    compare_served_theme,
    with_local_duration,
)
lazy from overture.services.audit.work import CollectionAuditTarget
lazy from overture.services.collection_policy.destinations import (
    collection_destinations,
)
lazy from overture.services.downloads.collection_theme import copy_part
lazy from overture.services.storage.collection_folders import (
    collection_folder,
    inspect_theme_file,
)
lazy from overture.utils.assets import THEME_FILENAME
lazy from overture.utils.audio import ffprobe_duration
lazy from overture.utils.failures import EXPECTED_ERRORS, failure_reason
lazy from overture.utils.threads import owned_thread
lazy from overture.utils.time import utc_now


def _compared_destinations(
    row: MediaCollection, asset: ServerAsset, context: AuditContext
) -> list[tuple[Destination, Provider]]:
    """Where each server the audit compares shows *asset*, with that server."""
    return [
        (destination, provider)
        for destination in collection_destinations(
            row, asset, context.provider_registry
        )
        if context.compared(
            provider := context.provider_registry.get(destination.server_copy[0])
        )
    ]


def _no_copy(result: AuditResult) -> AuditResult:
    return finding(
        result, AuditStatus.UNRESOLVED_SERVER_ID, "The collection has no server copy"
    )


async def audit_collection_art(
    target: CollectionAuditTarget,
    art_type: ArtType,
    *,
    context: AuditContext,
) -> list[AuditResult]:
    """Audit the image Overture uploaded to a collection against each server copy."""
    result = AuditResult(
        kind="art",
        collection_id=target.collection_id,
        art_type=art_type.server_asset,
        status=AuditStatus.ERROR,
        title="",
        server_image_present=False,
    )
    async with context.database.read_session() as session:
        row = await CollectionRepository(session).get_listed(target.collection_id)
    if row is None:
        return [result.model_copy(update={"reason": "Collection not found"})]
    result.title = row.title
    try:
        uploaded = await context.collection_art.uploaded(row, art_type)
    except EXPECTED_ERRORS as exc:
        return [result.model_copy(update={"reason": failure_reason(exc)})]
    if uploaded is None:
        return [
            finding(result, AuditStatus.LOCAL_MISSING, "Overture has uploaded no image")
        ]
    if uploaded.fingerprint is None:
        return [
            result.model_copy(
                update={"reason": "The uploaded image could not be decoded"}
            )
        ]
    destinations = _compared_destinations(row, target.asset, context)
    if not destinations:
        return [_no_copy(result)]
    results: list[AuditResult] = []
    for destination, provider in destinations:
        shown = for_server(result, provider)
        results += await on_server(
            shown,
            _compare_collection_copy(
                shown,
                provider,
                destination.server_copy[1],
                uploaded.fingerprint,
                expected_hash=uploaded.content_hash,
                context=context,
            ),
        )
    return results


async def _compare_collection_copy(
    result: AuditResult,
    provider: Provider,
    server_item_id: str,
    phash: str,
    *,
    expected_hash: str,
    context: AuditContext,
) -> list[AuditResult]:
    """Compare one server copy's image with the one Overture uploaded, and record it.

    What the copy shows is recorded as a sync records it, so the collection's
    status follows what the audit found.
    """
    art_type = ArtType(result.art_type)
    result.server_item_id = server_item_id
    server_url = await provider.get_collection_image_url(server_item_id, art_type)
    if server_url:
        result.server_image_present = True
        server_phash = await context.server_copies.collection_image(
            provider, server_item_id, art_type, server_url
        )
        found = image_finding(result, phash, server_phash)
    else:
        found = finding(
            result,
            AuditStatus.SERVER_MISSING,
            f"{provider.server.title} has no {art_type.label} for it",
        )
    await _record(
        context,
        found,
        Destination(provider.server_id, server_item_id, DeliveryChannel.UPLOAD),
        expected_hash=expected_hash,
        ref=server_url,
    )
    return [found]


def _asset_snapshot(asset: Asset) -> tuple[object, list[tuple[object, ...]]]:
    return (
        asset.status,
        [
            (
                d.server_id,
                d.channel,
                d.observed_hash,
                d.observed_ref,
                d.file_mtime_ns,
                d.file_size,
            )
            for d in asset.deliveries
        ],
    )


async def _record_collection(
    context: AuditContext,
    collection_id: int,
    kind: ServerAsset,
    *,
    expected_hash: str,
    apply: Callable[[MediaCollection], object],
) -> None:
    """Persist an observation on a collection's asset if its content is unchanged."""
    changed = False
    async with (
        context.asset_storage.asset_locks.acquire(f"collection:{collection_id}"),
        context.database.write_session() as session,
    ):
        row = await CollectionRepository(session).get(collection_id)
        if row is None:
            return
        asset = read_asset(row, kind)
        if asset.content_hash != expected_hash:
            return
        before = _asset_snapshot(asset)
        apply(row)
        after = _asset_snapshot(read_asset(row, kind))
        changed = after != before
        if changed:
            session.add(row)
    if changed:
        await context.publisher.broadcast(
            "collection.updated", {"collection_id": collection_id, "titles": False}
        )


async def _record(
    context: AuditContext,
    found: AuditResult,
    copy: Destination,
    *,
    expected_hash: str,
    ref: str | None,
) -> None:
    """Record what a collection's copy was found to show, if content is unchanged."""
    evidence = Evidence.SAME if found.status.matched else Evidence.DIFFERENT
    await _record_collection(
        context,
        found.collection_id or 0,
        found.art_type,
        expected_hash=expected_hash,
        apply=lambda row: observe(
            row, found.art_type, copy, evidence, ref=ref, at=utc_now()
        ),
    )


async def audit_collection_theme(
    target: CollectionAuditTarget, *, context: AuditContext
) -> list[AuditResult]:
    """Audit the theme Overture holds for a collection against each server copy."""
    result = AuditResult(
        kind="theme",
        collection_id=target.collection_id,
        art_type=ServerAsset.THEME,
        status=AuditStatus.ERROR,
        title="",
    )
    async with context.database.read_session() as session:
        row = await CollectionRepository(session).get_listed(target.collection_id)
    if row is None:
        return [result.model_copy(update={"reason": "Collection not found"})]
    result.title = row.title
    asset = read_asset(row, ServerAsset.THEME)
    expected_hash = asset.content_hash
    if expected_hash is None:
        return [
            finding(result, AuditStatus.LOCAL_MISSING, "Overture holds no theme for it")
        ]
    destinations = _compared_destinations(row, ServerAsset.THEME, context)
    if not destinations:
        return [_no_copy(result)]
    results: list[AuditResult] = []
    for destination, provider in destinations:
        played = for_server(result, provider)
        played.server_item_id = destination.server_item_id
        results += await on_server(
            played,
            _compare_collection_theme(
                played,
                row,
                asset,
                destination,
                provider,
                expected_hash=expected_hash,
                context=context,
            ),
        )
    return results


async def _compare_collection_theme(
    result: AuditResult,
    row: MediaCollection,
    asset: Asset,
    destination: Destination,
    provider: Provider,
    *,
    expected_hash: str,
    context: AuditContext,
) -> list[AuditResult]:
    """Compare the theme one server plays for a collection with Overture's."""
    if destination.channel is DeliveryChannel.UPLOAD:
        found = await _audit_uploaded_collection_theme(
            result,
            asset,
            destination,
            provider,
            expected_hash=expected_hash,
            context=context,
        )
    else:
        found = await _audit_folder_collection_theme(
            result,
            row,
            asset,
            destination,
            provider,
            expected_hash=expected_hash,
            context=context,
        )
    if found.status.matched:
        return [found]
    return [with_local_duration(found, asset.duration)]


async def _audit_uploaded_collection_theme(
    result: AuditResult,
    asset: Asset,
    destination: Destination,
    provider: Provider,
    *,
    expected_hash: str,
    context: AuditContext,
) -> AuditResult:
    theme = next(iter(await provider.get_theme_songs(destination.server_copy[1])), None)
    if theme is None:
        found = finding(
            result,
            AuditStatus.THEME_SERVER_MISSING,
            f"{provider.server.title} has no theme for it",
        )
    else:
        result = result.model_copy(
            update={"server_duration": theme.duration, "theme_id": theme.id}
        )
        if theme.url is None or asset.fingerprint is None:
            reason = (
                "Media server did not report the theme's URL"
                if theme.url is None
                else "The uploaded theme has no audio fingerprint"
            )
            return finding(result, AuditStatus.THEME_UNKNOWN, reason)
        found = await compare_served_theme(
            result, theme.url, asset.fingerprint, provider, context=context
        )
    if found.status is not AuditStatus.THEME_UNKNOWN:
        await _record(
            context,
            found,
            destination,
            expected_hash=expected_hash,
            ref=found.theme_id,
        )
    return found


async def _audit_folder_collection_theme(
    result: AuditResult,
    row: MediaCollection,
    asset: Asset,
    destination: Destination,
    provider: Provider,
    *,
    expected_hash: str,
    context: AuditContext,
) -> AuditResult:
    part = copy_part(row, destination)
    folder = await owned_thread(collection_folder, provider.server, part.server_path)
    theme_path = folder / THEME_FILENAME
    result.local_path = str(theme_path)
    try:
        facts = await owned_thread(
            inspect_theme_file, folder, file_facts(delivery(asset, destination))
        )
    except EXPECTED_ERRORS as exc:
        return finding(result, AuditStatus.THEME_UNKNOWN, failure_reason(exc))
    await _record_collection(
        context,
        result.collection_id or 0,
        ServerAsset.THEME,
        expected_hash=expected_hash,
        apply=lambda current: record_file(
            current, ServerAsset.THEME, facts, destination=destination, at=utc_now()
        ),
    )
    if facts is None:
        return finding(
            result,
            AuditStatus.THEME_SERVER_MISSING,
            f"{provider.server.title} has no theme file in {folder.name}",
        )
    if facts.file_hash == expected_hash:
        return finding(result, AuditStatus.THEME_MATCH, "Same file")
    server_duration = (
        facts.duration
        if facts.duration is not None
        else await ffprobe_duration(theme_path)
    )
    return finding(
        result,
        AuditStatus.THEME_MISMATCH,
        "Media server plays a different file",
        server_duration=server_duration,
    )

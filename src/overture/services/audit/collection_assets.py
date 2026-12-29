"""Audit comparison of the images and themes Overture holds for collections."""

lazy from collections.abc import Callable
lazy from functools import partial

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
lazy from overture.db.stored import stored_id
lazy from overture.domain import ArtType, DeliveryChannel, ServerAsset
lazy from overture.media_servers.registry import Provider
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.audit import AuditResult, AuditStatus
lazy from overture.services.audit.context import (
    AuditContext,
    compare_image,
    finding,
    on_servers,
)
lazy from overture.services.audit.themes import (
    compare_served_theme,
    with_local_duration,
)
lazy from overture.services.collection_policy.destinations import (
    collection_destinations,
)
lazy from overture.services.collection_policy.locks import collection_lock
lazy from overture.services.collection_policy.themes import theme_folder
lazy from overture.services.servers.identity import ServerCopy
lazy from overture.services.storage.collection_folders import inspect_theme_file
lazy from overture.utils.assets import THEME_FILENAME
lazy from overture.utils.audio import ffprobe_duration
lazy from overture.utils.threads import owned_thread


def _copies(
    row: MediaCollection, asset: ServerAsset, context: AuditContext
) -> list[ServerCopy]:
    """Each server copy of the collection that shows *asset* and is compared."""
    registry = context.provider_registry
    copies = [
        ServerCopy(registry.get(server_id), server_item_id)
        for server_id, server_item_id in (
            destination.server_copy
            for destination in collection_destinations(row, asset, registry)
        )
    ]
    return [copy for copy in copies if context.compared(copy.provider)]


def _no_copy(result: AuditResult) -> AuditResult:
    return finding(
        result, AuditStatus.UNRESOLVED_SERVER_ID, "The collection has no server copy"
    )


async def audit_collection_art(
    result: AuditResult,
    row: MediaCollection,
    art_type: ArtType,
    context: AuditContext,
) -> list[AuditResult]:
    """Audit the image Overture uploaded to a collection against each server copy.

    What a copy shows is recorded as a sync records it, so the collection's
    status follows what the audit found.
    """
    uploaded = await context.server_copies.held_image(row, art_type)
    if uploaded is None:
        return [
            finding(result, AuditStatus.LOCAL_MISSING, "Overture has uploaded no image")
        ]
    fingerprint, content_hash = uploaded
    copies = _copies(row, result.art_type, context)
    if not copies:
        return [_no_copy(result)]

    async def compare(shown: AuditResult, copy: ServerCopy) -> list[AuditResult]:
        found, url = await compare_image(
            shown,
            copy,
            art_type,
            fingerprint,
            partial(
                context.server_copies.collection_image,
                copy.provider,
                copy.server_item_id,
                art_type,
            ),
        )
        await _record_shown(context, row, found, content_hash, ref=url)
        return [found]

    return await on_servers(result, copies, compare)


async def _record(
    context: AuditContext,
    row: MediaCollection,
    kind: ServerAsset,
    expected_hash: str,
    observed: Callable[[MediaCollection], object],
) -> None:
    """Record what was *observed* of an asset, unless its content changed since."""
    collection_id = stored_id(row)
    async with (
        context.local_assets.asset_storage.asset_locks.acquire(
            collection_lock(collection_id)
        ),
        context.database.write_session() as session,
    ):
        current = await CollectionRepository(session).get(collection_id)
        if current is None or read_asset(current, kind).content_hash != expected_hash:
            return
        observed(current)
        changed = any(session.is_modified(each) for each in session.dirty)
    if changed:
        context.publisher.publish(
            "collection.updated", {"collection_id": collection_id, "titles": False}
        )


async def _record_shown(
    context: AuditContext,
    row: MediaCollection,
    found: AuditResult,
    expected_hash: str,
    *,
    ref: str | None,
) -> None:
    """Record whether the copy *found* is about shows what Overture uploaded."""
    copy = Destination(found.server_id, found.server_item_id, DeliveryChannel.UPLOAD)
    evidence = Evidence.SAME if found.status.matched else Evidence.DIFFERENT
    await _record(
        context,
        row,
        found.art_type,
        expected_hash,
        lambda current: observe(current, found.art_type, copy, evidence, ref=ref),
    )


async def audit_collection_theme(
    result: AuditResult, row: MediaCollection, context: AuditContext
) -> list[AuditResult]:
    """Audit the theme Overture holds for a collection against each server copy."""
    asset = read_asset(row, ServerAsset.THEME)
    if (expected_hash := asset.content_hash) is None:
        return [
            finding(result, AuditStatus.LOCAL_MISSING, "Overture holds no theme for it")
        ]
    copies = _copies(row, ServerAsset.THEME, context)
    if not copies:
        return [_no_copy(result)]

    async def compare(played: AuditResult, copy: ServerCopy) -> list[AuditResult]:
        if copy.provider.collections.themes is DeliveryChannel.FILE:
            found = await _audit_folder(
                played, row, asset, copy, expected_hash=expected_hash, context=context
            )
        else:
            found = await _audit_upload(played, asset, copy.provider, context)
            if found.status is not AuditStatus.THEME_UNKNOWN:
                await _record_shown(
                    context, row, found, expected_hash, ref=found.theme_id
                )
        if found.status.matched:
            return [found]
        return [with_local_duration(found, asset.duration)]

    return await on_servers(result, copies, compare)


async def _audit_upload(
    result: AuditResult, asset: Asset, provider: Provider, context: AuditContext
) -> AuditResult:
    """Compare the theme a server serves for a collection with Overture's."""
    theme = next(
        iter(await provider.get_theme_songs(result.server_item_id or "")), None
    )
    if theme is None:
        return finding(
            result,
            AuditStatus.THEME_SERVER_MISSING,
            f"{provider.server.title} has no theme for it",
        )
    result.server_duration = theme.duration
    result.theme_id = theme.id
    if theme.url is None or asset.fingerprint is None:
        reason = (
            "Media server did not report the theme's URL"
            if theme.url is None
            else "The uploaded theme has no audio fingerprint"
        )
        return finding(result, AuditStatus.THEME_UNKNOWN, reason)
    return await compare_served_theme(
        result, theme.url, asset.fingerprint, provider, context
    )


async def _audit_folder(
    result: AuditResult,
    row: MediaCollection,
    asset: Asset,
    copy: ServerCopy,
    *,
    expected_hash: str,
    context: AuditContext,
) -> AuditResult:
    """Compare the theme file in a server's folder of a collection with Overture's."""
    provider = copy.provider
    destination = Destination(
        provider.server_id, copy.server_item_id, DeliveryChannel.FILE
    )
    folder = (await theme_folder(row, destination, provider)).path
    result.local_path = str(folder / THEME_FILENAME)
    facts = await owned_thread(
        inspect_theme_file, folder, file_facts(delivery(asset, destination))
    )
    await _record(
        context,
        row,
        ServerAsset.THEME,
        expected_hash,
        lambda current: record_file(
            current, ServerAsset.THEME, facts, destination=destination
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
    result.server_duration = (
        facts.duration
        if facts.duration is not None
        else await ffprobe_duration(folder / THEME_FILENAME)
    )
    return finding(
        result, AuditStatus.THEME_MISMATCH, "Media server plays a different file"
    )

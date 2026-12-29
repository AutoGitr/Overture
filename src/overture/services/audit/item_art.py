"""Audit comparison of a title's or season's images with its local files."""

lazy from pathlib import Path

lazy from overture.db.ledger import FileFacts, local_file, read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.stored import stored_id
lazy from overture.domain import ArtType
lazy from overture.schemas.audit import AuditResult, AuditStatus
lazy from overture.services.audit.context import (
    NO_SERVER_COPY,
    AuditContext,
    compare_image,
    finding,
    on_servers,
)
lazy from overture.services.servers.identity import ServerCopy
lazy from overture.services.storage.assets import require_folder_path
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.threads import owned_thread


async def audit_item_art(
    result: AuditResult,
    item: MediaItem,
    season: Season | None,
    art_type: ArtType,
    context: AuditContext,
) -> list[AuditResult]:
    """Audit one local artwork file against each media server holding it."""
    path = await owned_thread(
        context.local_assets.asset_storage.find_local_art_path,
        art_type,
        item=item,
        season=season,
    )
    if path is None:
        return [finding(result, AuditStatus.LOCAL_MISSING, "Local art file is missing")]
    result.local_path = str(path)
    owners = await context.owners(stored_id(item), season.id if season else None)
    if not owners:
        return [finding(result, AuditStatus.UNRESOLVED_SERVER_ID, NO_SERVER_COPY)]
    # The recorded facts are reused while the file is the one they describe.
    facts = await context.local_assets.inspector.inspect(
        path,
        Path(require_folder_path(item)),
        local_file(read_asset(season or item, art_type.server_asset)),
    )
    if not isinstance(facts, FileFacts):
        raise ConflictError("Local art file changed while it was read")
    if (expected := facts.fingerprint) is None:
        raise ConflictError("Local art file is not an image Overture can read")

    async def compare(shown: AuditResult, copy: ServerCopy) -> list[AuditResult]:
        found, _ = await compare_image(
            shown, copy, art_type, expected, context.server_copies.item_image
        )
        return [found]

    return await on_servers(result, owners, compare)

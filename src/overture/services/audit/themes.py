"""Audit comparison of a title's theme with its local file."""

lazy import logging
lazy from dataclasses import dataclass
lazy from pathlib import Path

lazy from overture.db.ledger import FileFacts, local_file, read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import ServerAsset
lazy from overture.media_servers.adapters import ServerTheme
lazy from overture.media_servers.registry import Provider
lazy from overture.schemas.audit import AuditResult, AuditStatus
lazy from overture.services.audit.context import (
    NO_SERVER_COPY,
    AuditContext,
    finding,
    for_server,
    on_server,
)
lazy from overture.services.audit.work import AuditTarget
lazy from overture.services.servers.identity import ServerCopy
lazy from overture.utils.audio import audio_hash, ffprobe_duration
lazy from overture.utils.failures import EXPECTED_ERRORS
lazy from overture.utils.threads import owned_thread

logger = logging.getLogger(__name__)


THEME_AUDIO_DURATION_TOLERANCE_SECONDS = 3


async def audit_item_theme(
    target: AuditTarget, *, context: AuditContext
) -> list[AuditResult]:
    """Audit one local theme file against each theme the media server plays."""
    result = AuditResult(
        kind="theme",
        item_id=target.item_id,
        art_type=ServerAsset.THEME,
        status=AuditStatus.ERROR,
        title="",
    )

    async with context.database.read_session() as session:
        item = await session.get(MediaItem, target.item_id)

    if not item:
        return [result.model_copy(update={"reason": "Item not found"})]
    result.title = item.title
    result.media_type = item.media_type
    local_path = await owned_thread(context.asset_storage.local_theme_path, item)
    if local_path is None:
        return [
            finding(result, AuditStatus.LOCAL_MISSING, "Local theme file is missing")
        ]
    result.local_path = str(local_path)
    local = _LocalTheme(local_path, local_file(read_asset(item, ServerAsset.THEME)))

    owners = await context.owners(target.item_id, None)
    if not owners:
        return [
            finding(
                result,
                AuditStatus.UNRESOLVED_SERVER_ID,
                NO_SERVER_COPY,
                local_duration=await local.duration(),
            )
        ]
    results: list[AuditResult] = []
    for server_copy in owners:
        played = for_server(result, server_copy.provider)
        results += await on_server(
            played, _compare_server_themes(played, server_copy, local, context=context)
        )
    return results


async def _compare_server_themes(
    result: AuditResult,
    server_copy: ServerCopy,
    local: _LocalTheme,
    *,
    context: AuditContext,
) -> list[AuditResult]:
    """Compare every theme one server has for an item with the local file."""
    result.server_item_id = server_copy.server_item_id
    provider = server_copy.provider
    server_themes = await provider.get_theme_songs(server_copy.server_item_id)
    if not server_themes:
        return [
            finding(
                result,
                AuditStatus.THEME_SERVER_MISSING,
                "Media server has no theme; refresh can pick up local theme.mp3",
                local_duration=await local.duration(),
            )
        ]
    results: list[AuditResult] = []
    for theme in server_themes:
        found = await _compare_theme(result, theme, local, provider, context=context)
        if not found.status.matched:
            found = with_local_duration(found, await local.duration())
        results.append(found)
    return results


@dataclass(slots=True)
class _LocalTheme:
    """The local theme file, read only as far as a comparison needs it."""

    path: Path
    #: What was recorded about the file, reused while it is the same revision.
    known: FileFacts | None
    _audio_hash: str | None = None
    _hashed: bool = False
    _duration: float | None = None
    _probed: bool = False

    async def _current_known(self) -> FileFacts | None:
        """Return *known* when the file on disk still has the same size and mtime."""
        known = self.known
        if known is None:
            return None
        try:
            stat = await owned_thread(self.path.stat)
        except OSError:
            return None
        if (stat.st_mtime_ns, stat.st_size) == (
            known.file_mtime_ns,
            known.file_size,
        ):
            return known
        return None

    async def audio_hash(self) -> str | None:
        """Return the hash of the file's audio, reusing a current fingerprint."""
        if not self._hashed:
            self._hashed = True
            known = await self._current_known()
            if known is not None and known.fingerprint is not None:
                self._audio_hash = known.fingerprint
            else:
                self._audio_hash = await audio_hash(self.path)
        return self._audio_hash

    async def duration(self) -> float | None:
        """Return the file's duration: the recorded one if current, else probed once."""
        if not self._probed:
            self._probed = True
            known = await self._current_known()
            if known is not None and known.duration is not None:
                self._duration = known.duration
            else:
                self._duration = await ffprobe_duration(self.path)
        return self._duration


async def _compare_theme(
    base: AuditResult,
    theme: ServerTheme,
    local: _LocalTheme,
    provider: Provider,
    *,
    context: AuditContext,
) -> AuditResult:
    """Compare one server theme with the local file by what the server plays.

    Plex keeps its own copy of a theme, so the audio it serves is compared
    with the local file's, leaving out tags and other container metadata that
    need not survive the copy. Jellyfin and Emby play the file at the path
    they report, which the server's PATH_MAP gives as Overture sees it, so that
    path is compared with the local one. Durations only describe a difference.
    """
    result = base.model_copy(
        update={
            "server_duration": theme.duration,
            "theme_id": theme.id,
        }
    )
    if theme.url is not None:
        local_hash = await local.audio_hash()
        if local_hash is None:
            return finding(
                result,
                AuditStatus.THEME_UNKNOWN,
                "Could not read the local theme audio",
            )
        return await compare_served_theme(
            result, theme.url, local_hash, provider, context=context
        )
    if theme.path is None:
        return finding(
            result,
            AuditStatus.THEME_UNKNOWN,
            "Media server did not report the theme's file",
        )
    if Path(theme.path) == local.path:
        return finding(result, AuditStatus.THEME_MATCH, "Same file")
    return finding(
        result, AuditStatus.THEME_MISMATCH, "Media server plays a different file"
    )


async def compare_served_theme(
    result: AuditResult,
    url: str,
    fingerprint: str,
    provider: Provider,
    *,
    context: AuditContext,
) -> AuditResult:
    """Compare the audio a server serves for a theme with that of *fingerprint*."""
    try:
        served = await context.server_copies.served_theme(
            provider, url, compared_with=fingerprint
        )
    except EXPECTED_ERRORS as exc:
        logger.debug("Could not download the server theme: %s", exc)
        return finding(
            result,
            AuditStatus.THEME_UNKNOWN,
            "Could not download the media-server theme",
        )
    if served.audio_hash is None:
        return finding(
            result,
            AuditStatus.THEME_UNKNOWN,
            "Could not read the media-server theme audio",
        )
    if served.audio_hash == fingerprint:
        return finding(result, AuditStatus.THEME_MATCH, "Same audio")
    return finding(
        result,
        AuditStatus.THEME_MISMATCH,
        "Media server plays a different file",
        server_duration=served.duration,
    )


def with_local_duration(result: AuditResult, duration: float | None) -> AuditResult:
    """Return *result* with the local theme's length, and how a mismatch differs."""
    result.local_duration = duration
    if (
        result.status is AuditStatus.THEME_MISMATCH
        and result.server_duration is not None
        and duration is not None
    ):
        delta = abs(result.server_duration - duration)
        result.reason = (
            f"{result.reason} of the same length"
            if delta <= THEME_AUDIO_DURATION_TOLERANCE_SECONDS
            else f"{result.reason}; duration differs by {delta:.1f}s"
        )
    return result

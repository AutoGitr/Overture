"""Audit comparison of a title's theme with its local file."""

lazy import logging
lazy from dataclasses import dataclass
lazy from pathlib import Path

lazy from overture.db.ledger import FileFacts, local_file, read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.stored import stored_id
lazy from overture.domain import ServerAsset
lazy from overture.media_servers.adapters import ServerTheme
lazy from overture.media_servers.registry import Provider
lazy from overture.schemas.audit import AuditResult, AuditStatus
lazy from overture.services.audit.context import (
    NO_SERVER_COPY,
    AuditContext,
    finding,
    on_servers,
)
lazy from overture.services.servers.identity import ServerCopy
lazy from overture.utils.audio import audio_hash, ffprobe_duration
lazy from overture.utils.failures import EXPECTED_ERRORS
lazy from overture.utils.threads import owned_thread

logger = logging.getLogger(__name__)


THEME_AUDIO_DURATION_TOLERANCE_SECONDS = 3


@dataclass(slots=True)
class _LocalTheme:
    """A title's theme file, read only as far as a comparison needs it."""

    path: Path
    #: The hash of its audio and its length, once recorded or read.
    fingerprint: str | None = None
    seconds: float | None = None

    @classmethod
    async def at(cls, path: Path, recorded: FileFacts | None) -> _LocalTheme:
        """Read the file at *path*, starting with what is recorded about it."""
        stat = await owned_thread(path.stat)
        if recorded is None or (stat.st_mtime_ns, stat.st_size) != (
            recorded.file_mtime_ns,
            recorded.file_size,
        ):
            return cls(path)
        return cls(path, recorded.fingerprint, recorded.duration)

    async def audio_hash(self) -> str | None:
        """Return the hash of the file's audio."""
        if self.fingerprint is None:
            self.fingerprint = await audio_hash(self.path)
        return self.fingerprint

    async def duration(self) -> float | None:
        """Return the file's length."""
        if self.seconds is None:
            self.seconds = await ffprobe_duration(self.path)
        return self.seconds


async def audit_item_theme(
    result: AuditResult, item: MediaItem, context: AuditContext
) -> list[AuditResult]:
    """Audit one local theme file against each theme the media servers play."""
    path = await owned_thread(context.local_assets.asset_storage.local_theme_path, item)
    if path is None:
        return [
            finding(result, AuditStatus.LOCAL_MISSING, "Local theme file is missing")
        ]
    result.local_path = str(path)
    local = await _LocalTheme.at(path, local_file(read_asset(item, ServerAsset.THEME)))
    owners = await context.owners(stored_id(item), None)
    if not owners:
        result.local_duration = await local.duration()
        return [finding(result, AuditStatus.UNRESOLVED_SERVER_ID, NO_SERVER_COPY)]

    async def compare(played: AuditResult, copy: ServerCopy) -> list[AuditResult]:
        themes = await copy.provider.get_theme_songs(copy.server_item_id)
        if not themes:
            played.local_duration = await local.duration()
            return [
                finding(
                    played,
                    AuditStatus.THEME_SERVER_MISSING,
                    "Media server has no theme; refresh can pick up local theme.mp3",
                )
            ]
        results: list[AuditResult] = []
        for theme in themes:
            found = await _compare_theme(played, theme, local, copy.provider, context)
            if not found.status.matched:
                found = with_local_duration(found, await local.duration())
            results.append(found)
        return results

    return await on_servers(result, owners, compare)


async def _compare_theme(
    base: AuditResult,
    theme: ServerTheme,
    local: _LocalTheme,
    provider: Provider,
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
            result, theme.url, local_hash, provider, context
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

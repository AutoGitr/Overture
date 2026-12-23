"""Renamer scan planning and execution services."""

lazy import os
lazy import re
lazy from collections import defaultdict
lazy from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
lazy from contextlib import aclosing
lazy from dataclasses import dataclass
lazy from itertools import batched
lazy from pathlib import Path

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ITEM_ART_TYPES,
    ArtType,
    JobOutcome,
    MediaType,
    ServerAsset,
    media_sort_key,
    text_sort_key,
)
lazy from overture.jobs.runner import JobContext, ManagedJob, run_managed_job
lazy from overture.jobs.tally import FindingsTally
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.schemas.renamer import AssetIssue, ScanRequest
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.utils.assets import (
    IMAGE_EXTENSIONS,
    ITEM_ASSET_CANDIDATES,
    THEME_FILENAME,
    infer_art_type,
    is_theme_file,
    name_words,
    parse_season_num,
    season_poster_candidates,
    season_poster_filename,
)
lazy from overture.utils.concurrency import in_order
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.image import get_local_image_size
lazy from overture.utils.text import count_label
lazy from overture.utils.threads import owned_thread

#: The names Overture reads for an item's poster and background.
_ITEM_ART_NAMES = frozenset(
    filename
    for art_type in ITEM_ART_TYPES
    for filename in ITEM_ASSET_CANDIDATES[art_type]
)

#: Words in a file name that say which slot it fills, as Plex, Kodi and
#: Jellyfin name local artwork. A file without one is only guessed from its
#: shape, so it is flagged as a possible false positive.
_SLOT_WORDS: frozendict[ServerAsset, frozenset[str]] = frozendict(
    {
        ServerAsset.POSTER: frozenset({"poster", "folder", "cover"}),
        ServerAsset.BACKGROUND: frozenset({"background", "backdrop", "fanart", "art"}),
    }
)
#: Words naming artwork Overture does not manage. A banner or a logo is
#: shaped like a background without being one, so it is never suggested.
_OTHER_ARTWORK_WORDS = frozenset(
    {"banner", "logo", "clearlogo", "clearart", "landscape", "thumb", "disc", "discart"}
)
#: A season's artwork kept in the show folder (``Season01.jpg``,
#: ``season-specials-poster.jpg``): it is the season's, never the show's.
_SEASON_ARTWORK = re.compile(r"season[\s_-]*(?:\d+|specials|all)", re.IGNORECASE)


@dataclass(slots=True, frozen=True)
class _Candidate:
    """A file that could fill a slot under its canonical name."""

    entry: os.DirEntry[str]
    width: int = 0
    height: int = 0

    @property
    def stem(self) -> str:
        return Path(self.entry.name).stem

    @property
    def words(self) -> frozenset[str]:
        return name_words(self.entry.name)


def _list(folder: Path) -> list[os.DirEntry[str]]:
    """Return a folder's entries from one ``scandir``, sorted by name.

    Each entry knows whether it is a file or a directory without another
    stat on filesystems that report entry types.
    """
    with os.scandir(folder) as entries:
        return sorted(entries, key=lambda entry: entry.name)


def _image_extension(name: str) -> str:
    """Return the canonical extension for an image: ``.png``, else ``.jpg``."""
    return ".png" if Path(name).suffix.lower() == ".png" else ".jpg"


def _slot_issues(
    folder: Path,
    names: set[str],
    candidates: list[_Candidate],
    *,
    slot: ServerAsset,
    accepted: Sequence[str],
    suggest: Callable[[_Candidate], str],
    known: Callable[[_Candidate], bool],
    season_num: int | None = None,
) -> Iterator[AssetIssue]:
    """Suggest one candidate for a slot; every other one conflicts with it.

    *accepted* are the names Overture reads for the slot. When the folder
    already holds one, renaming any candidate would replace or shadow it, so
    all of them conflict. Otherwise the candidate most clearly named for the
    slot (then the largest) is suggested. *known* says whether a candidate's
    name marks it for the slot; one that is only guessed is flagged.
    """
    if not candidates:
        return
    filled = next((name for name in accepted if name in names), None)
    canonical = {name.casefold() for name in accepted}
    chosen = (
        None
        if filled is not None
        else max(
            candidates,
            key=lambda candidate: (
                candidate.entry.name.casefold() in canonical,
                known(candidate),
                candidate.width * candidate.height,
            ),
        )
    )
    for candidate in candidates:
        suggested_name = suggest(candidate)
        yield AssetIssue(
            folder=str(folder),
            current_path=candidate.entry.path,
            current_filename=candidate.entry.name,
            suggested_path=str(folder / suggested_name),
            suggested_filename=suggested_name,
            type=slot,
            conflict=candidate is not chosen,
            conflict_with=None
            if candidate is chosen
            else filled or (chosen.entry.name if chosen else ""),
            width=candidate.width,
            height=candidate.height,
            potential_false_positive=not known(candidate),
            season_num=season_num,
        )


def _scan_item_art(
    folder: Path, entries: list[os.DirEntry[str]], art_types: Collection[ServerAsset]
) -> Iterator[AssetIssue]:
    """Find misnamed root-level poster/background files in one media folder.

    Files Overture already reads, a season's artwork, and artwork of a kind
    Overture does not manage are left alone; the rest are classified by shape.
    """
    names = {entry.name for entry in entries}
    by_slot: defaultdict[ArtType, list[_Candidate]] = defaultdict(list)
    for entry in entries:
        candidate = _Candidate(entry)
        if (
            Path(entry.name).suffix.lower() not in IMAGE_EXTENSIONS
            or entry.name in _ITEM_ART_NAMES
            or candidate.words & _OTHER_ARTWORK_WORDS
            or _SEASON_ARTWORK.prefixmatch(candidate.stem)
            or not entry.is_file()
        ):
            continue
        width, height = get_local_image_size(Path(entry.path))
        slot = infer_art_type(width, height)
        if slot is not None and slot.server_asset in art_types:
            by_slot[slot].append(_Candidate(entry, width, height))

    # Poster before background, whichever file name sorts first.
    for slot in ITEM_ART_TYPES:
        candidates = by_slot.get(slot)
        if not candidates:
            continue
        slot_words = _SLOT_WORDS[slot.server_asset]
        yield from _slot_issues(
            folder,
            names,
            candidates,
            slot=slot.server_asset,
            accepted=ITEM_ASSET_CANDIDATES[slot],
            suggest=lambda candidate, slot=slot: (
                f"{slot}{_image_extension(candidate.entry.name)}"
            ),
            known=lambda candidate, words=slot_words: bool(candidate.words & words),
        )


def _scan_theme_files(
    folder: Path, entries: list[os.DirEntry[str]]
) -> Iterator[AssetIssue]:
    """Find a misnamed theme among the MP3s in one media folder."""
    return _slot_issues(
        folder,
        {entry.name for entry in entries},
        [
            _Candidate(entry)
            for entry in entries
            if entry.name.lower().endswith(".mp3")
            and entry.name != THEME_FILENAME
            and entry.is_file()
        ],
        slot=ServerAsset.THEME,
        accepted=[THEME_FILENAME],
        suggest=lambda _candidate: THEME_FILENAME,
        known=lambda candidate: is_theme_file(candidate.entry.name),
    )


def _scan_season_posters(
    entries: list[os.DirEntry[str]], *, app_config: Settings
) -> Iterator[AssetIssue]:
    """Find misnamed season posters under one show folder."""
    for sub in entries:
        season_num = parse_season_num(sub.name)
        if season_num is None or not sub.is_dir():
            continue
        yield from _scan_one_season_folder(
            Path(sub.path), season_num, app_config=app_config
        )


def _scan_one_season_folder(
    sub: Path, season_num: int, *, app_config: Settings
) -> Iterator[AssetIssue]:
    """Find a misnamed poster inside one season folder.

    A name any configured server reads is accepted; the lead server's is
    suggested.
    """
    entries = _list(sub)
    servers = list(dict.fromkeys(server.type for server in app_config.MEDIA_SERVERS))
    accepted = list(
        dict.fromkeys(
            name
            for server in servers
            for name in season_poster_candidates(server, season_num)
        )
    )
    candidates: list[_Candidate] = []
    for entry in entries:
        candidate = _Candidate(entry)
        if (
            Path(entry.name).suffix.lower() not in IMAGE_EXTENSIONS
            or entry.name in accepted
            or candidate.words & _OTHER_ARTWORK_WORDS
            or not entry.is_file()
        ):
            continue
        width, height = get_local_image_size(Path(entry.path))
        if infer_art_type(width, height) == ArtType.POSTER:
            candidates.append(_Candidate(entry, width, height))

    yield from _slot_issues(
        sub,
        {entry.name for entry in entries},
        candidates,
        slot=ServerAsset.SEASON_POSTER,
        accepted=accepted,
        suggest=lambda candidate: season_poster_filename(
            servers[0],
            season_num,
            _image_extension(candidate.entry.name),
        ),
        known=lambda candidate: bool(
            candidate.words & _SLOT_WORDS[ServerAsset.POSTER]
            or _SEASON_ARTWORK.prefixmatch(candidate.stem)
        ),
        season_num=season_num,
    )


def scan_media_folder(
    folder: Path,
    media_type: MediaType,
    art_types: Collection[ServerAsset],
    *,
    app_config: Settings,
) -> Iterator[AssetIssue]:
    """Scan a single movie/show root-level folder for misnamed assets.

    Issues come in the order results are listed: poster, background, season
    posters, then theme.
    """
    try:
        entries = _list(folder)
    except FileNotFoundError, NotADirectoryError:
        return

    if ServerAsset.POSTER in art_types or ServerAsset.BACKGROUND in art_types:
        yield from _scan_item_art(folder, entries, art_types)
    if ServerAsset.SEASON_POSTER in art_types and media_type is MediaType.SHOW:
        yield from _scan_season_posters(entries, app_config=app_config)
    if ServerAsset.THEME in art_types:
        yield from _scan_theme_files(folder, entries)


#: Folders scanned at once. A folder scan waits on its listing and on reading
#: image headers, which overlaps well; results are still reported in order.
_SCAN_CONCURRENCY = 8

#: The path of one folder to scan, and what it holds.
type ScanFolder = tuple[str, MediaType]

#: Issues carried by one progress event.
_ISSUE_BATCH = 100


async def _scan_folder(
    work: ScanFolder, params: ScanRequest, *, app_config: Settings
) -> tuple[Path, list[AssetIssue] | Failure]:
    """Return a folder with its issues, or with the error that stopped its scan."""
    path, media_type = work
    folder = Path(path)
    return folder, await attempt(
        f"Scanning {folder}",
        owned_thread(
            lambda: list(
                scan_media_folder(
                    folder, media_type, params.art_types, app_config=app_config
                )
            )
        ),
    )


async def run_scan(
    params: ScanRequest,
    context: JobContext,
    *,
    app_config: Settings,
    local_assets: LocalAssets,
    database: Database,
) -> None:
    """Scan the selected roots' item folders, or the selected items' folders.

    Planning refreshes the scope's recorded file state and lists every folder,
    so the total is fixed before the first folder is scanned.
    """
    async with run_managed_job(context, FindingsTally()) as job:
        await job.started()
        await local_assets.reconcile(
            item_ids=params.item_ids,
            roots_by_media_type=None
            if params.item_ids is not None
            else {
                MediaType.MOVIE: params.movie_folders,
                MediaType.SHOW: params.show_folders,
            },
            source="renamer.scan",
            read=job.read,
        )
        if params.item_ids is None:
            work = await owned_thread(
                folders_in_roots, params.movie_folders, params.show_folders
            )
        else:
            async with database.read_session() as session:
                found = await MediaItemRepository(session).item_folders(params.item_ids)
            work = item_folders(found)
        await job.planned(len(work))
        async with aclosing(
            in_order(
                work,
                lambda folder: _scan_folder(folder, params, app_config=app_config),
                limit=_SCAN_CONCURRENCY,
            )
        ) as scanned:
            async for folder, issues in scanned:
                if job.stop_requested():
                    break
                await _report_folder(job, folder, issues)


async def _report_folder(
    job: ManagedJob[FindingsTally], folder: Path, found: list[AssetIssue] | Failure
) -> None:
    """Report one scanned folder: its error, or its issues a batch at a time."""
    if isinstance(found, Failure):
        await job.report(JobOutcome.ERROR, folder.name, found.reason)
        return
    first, *rest = list(batched(found, _ISSUE_BATCH, strict=False)) or [()]
    job.tally.collect(*first)
    await job.report(
        JobOutcome.CHECKED,
        folder.name,
        f"{count_label(len(found), 'issue')} found" if found else "no issues found",
    )
    for issues in rest:
        job.tally.collect(*issues)
        await job.progress()


def item_folders(folders: Iterable[ScanFolder]) -> list[ScanFolder]:
    """Order titles' folders for a scan: movies first, then by folder name."""
    return sorted(
        folders, key=lambda folder: media_sort_key(folder[1], *_name(folder[0]))
    )


def folders_in_roots(
    movie_folders: Iterable[str], show_folders: Iterable[str]
) -> list[ScanFolder]:
    """List the folders in each root: the movie roots first, each by folder name."""
    work: list[ScanFolder] = []
    for roots, kind in (
        (movie_folders, MediaType.MOVIE),
        (show_folders, MediaType.SHOW),
    ):
        for root in sorted(roots, key=text_sort_key):
            try:
                with os.scandir(root) as children:
                    paths = [child.path for child in children if child.is_dir()]
            except FileNotFoundError, NotADirectoryError:
                continue
            paths.sort(key=lambda path: text_sort_key(*_name(path)))
            work += [(path, kind) for path in paths]
    return work


def _name(path: str) -> tuple[str, str]:
    """A folder's name, and the path that tells apart two of the same name."""
    return Path(path).name, path

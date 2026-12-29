"""Which files the Renamer suggests, and which it leaves alone."""

lazy from collections.abc import Iterator
lazy from pathlib import Path

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    JobKind,
    LifecycleStatus,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.schemas.renamer import AssetIssue, ScanRequest
lazy from overture.services.renamer import scan
lazy from tests.helpers.media_servers import configure, served_item
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    make_local_assets,
    scan_issue,
)

POSTER = (1000, 1500)
BACKGROUND = (1920, 1080)


def _scan(
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    sizes: dict[str, tuple[int, int]],
    *,
    app_config: Settings,
    media_type: MediaType = MediaType.SHOW,
) -> dict[str, AssetIssue]:
    """Create *sizes* (paths under *folder*; ``(0, 0)`` is no image) and scan."""
    for name in sizes:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")

    def size(path: Path) -> tuple[int, int]:
        return sizes[path.relative_to(folder).as_posix()]

    monkeypatch.setattr(scan, "get_local_image_size", size)
    issues = scan.scan_media_folder(
        folder,
        media_type,
        list(ServerAsset),
        app_config=app_config,
    )
    return {issue.current_filename: issue for issue in issues}


def test_season_artwork_and_other_artwork_in_the_show_folder_are_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    configure(app_config, type=ServerType.PLEX)
    issues = _scan(
        tmp_path,
        monkeypatch,
        {
            "Season01.jpg": POSTER,
            "season-specials-poster.jpg": POSTER,
            "season02-poster.png": POSTER,
            "banner.jpg": (758, 140),
            "clearlogo.png": (800, 310),
            "landscape.jpg": BACKGROUND,
        },
        app_config=app_config,
    )

    assert issues == {}


def test_one_file_is_suggested_per_slot_and_the_rest_conflict_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    issues = _scan(
        tmp_path,
        monkeypatch,
        {"IMG_0001.jpg": (3840, 2160), "fanart.jpg": BACKGROUND},
        app_config=app_config,
    )

    # A file named for the slot beats a larger one only its shape suggests.
    assert issues["fanart.jpg"].conflict is False
    assert issues["fanart.jpg"].potential_false_positive is False
    assert issues["IMG_0001.jpg"].conflict is True
    assert issues["IMG_0001.jpg"].conflict_with == "fanart.jpg"
    assert issues["IMG_0001.jpg"].potential_false_positive is True


def test_a_slot_held_in_another_image_format_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    issues = _scan(
        tmp_path,
        monkeypatch,
        {"poster.png": POSTER, "cover.jpg": POSTER},
        app_config=app_config,
        media_type=MediaType.MOVIE,
    )

    assert list(issues) == ["cover.jpg"]
    assert issues["cover.jpg"].suggested_filename == "poster.jpg"
    assert issues["cover.jpg"].conflict_with == "poster.png"


def test_names_differing_only_in_case_are_suggested_under_their_exact_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    issues = _scan(
        tmp_path,
        monkeypatch,
        {"Poster.JPG": POSTER, "Theme.MP3": (0, 0), "track01.mp3": (0, 0)},
        app_config=app_config,
        media_type=MediaType.MOVIE,
    )

    assert issues["Poster.JPG"].suggested_filename == "poster.jpg"
    assert issues["Poster.JPG"].conflict is False
    assert issues["Theme.MP3"].suggested_filename == "theme.mp3"
    assert issues["Theme.MP3"].conflict is False
    assert issues["track01.mp3"].conflict_with == "Theme.MP3"
    assert issues["track01.mp3"].potential_false_positive is True


@pytest.mark.parametrize(
    ("server", "files", "suggested", "conflicting"),
    [
        # The canonical name in the wrong case wins; JPEG files count too.
        ("plex", {"Season01.JPG", "folder.jpeg"}, "Season01.jpg", "folder.jpeg"),
        # Jellyfin also reads Season01.jpg, so the slot is already held.
        ("jellyfin", {"Season01.jpg", "cover.jpg"}, None, "cover.jpg"),
    ],
)
def test_season_folders_follow_the_names_overture_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server: str,
    files: set[str],
    suggested: str | None,
    conflicting: str,
    *,
    app_config: Settings,
) -> None:
    configure(app_config, type=ServerType(server))
    issues = _scan(
        tmp_path,
        monkeypatch,
        {f"Season 01/{name}": POSTER for name in files},
        app_config=app_config,
    )
    season_issues = {
        name: issue for name, issue in issues.items() if issue.type == "season_poster"
    }

    assert season_issues[conflicting].conflict is True
    chosen = [issue for issue in season_issues.values() if not issue.conflict]
    assert [issue.suggested_filename for issue in chosen] == (
        [suggested] if suggested else []
    )


def test_a_folder_lists_poster_background_season_posters_then_theme(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    issues = _scan(
        tmp_path,
        monkeypatch,
        {
            # Names that sort in the opposite order of the listing.
            "a-song.mp3": (0, 0),
            "b-fanart.jpg": BACKGROUND,
            "c-cover.jpg": POSTER,
            "Season 01/cover.jpg": POSTER,
        },
        app_config=app_config,
    )

    assert [issue.type for issue in issues.values()] == [
        "poster",
        "background",
        "season_poster",
        "theme",
    ]


def test_a_scan_looks_only_for_the_assets_it_is_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    _scan(
        tmp_path,
        monkeypatch,
        {"cover.jpg": POSTER, "song.mp3": (0, 0), "Season 01/wide.jpg": BACKGROUND},
        app_config=app_config,
    )

    def found(folder: Path, kind: ServerAsset) -> list[str]:
        return [
            issue.current_filename
            for issue in scan.scan_media_folder(
                folder, MediaType.SHOW, [kind], app_config=app_config
            )
        ]

    assert found(tmp_path, ServerAsset.POSTER) == ["cover.jpg"]
    assert found(tmp_path, ServerAsset.BACKGROUND) == []
    assert found(tmp_path, ServerAsset.SEASON_POSTER) == []
    assert found(tmp_path, ServerAsset.THEME) == ["song.mp3"]
    assert found(tmp_path / "gone", ServerAsset.THEME) == []


def test_a_suggestion_says_what_the_file_is_and_where_it_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    configure(app_config, type=ServerType.PLEX)
    issues = _scan(
        tmp_path,
        monkeypatch,
        {
            # Folders that hold no season come before, between and after two.
            "Extras/cover.jpg": POSTER,
            "Season 01/cover.PNG": POSTER,
            "Season 02/IMG_1.jpg": POSTER,
            "Season 02/banner.jpg": POSTER,
            "Season 02/still.jpg": BACKGROUND,
            "Season 03/season3.jpg": POSTER,
            "folder.PNG": POSTER,
        },
        app_config=app_config,
    )

    # An image is renamed, never converted, so it keeps its format.
    assert issues["folder.PNG"] == AssetIssue(
        folder=str(tmp_path),
        current_path=str(tmp_path / "folder.PNG"),
        current_filename="folder.PNG",
        suggested_path=str(tmp_path / "poster.png"),
        suggested_filename="poster.png",
        type=ServerAsset.POSTER,
        conflict=False,
        width=POSTER[0],
        height=POSTER[1],
        potential_false_positive=False,
    )
    first = tmp_path / "Season 01"
    assert issues["cover.PNG"] == AssetIssue(
        folder=str(first),
        current_path=str(first / "cover.PNG"),
        current_filename="cover.PNG",
        suggested_path=str(first / "Season01.png"),
        suggested_filename="Season01.png",
        type=ServerAsset.SEASON_POSTER,
        conflict=False,
        width=POSTER[0],
        height=POSTER[1],
        potential_false_positive=False,
        season_num=1,
    )
    # Only its shape says this one is a poster.
    assert issues["IMG_1.jpg"].potential_false_positive is True
    assert issues["IMG_1.jpg"].season_num == 2
    assert issues["season3.jpg"].potential_false_positive is False
    assert issues.keys() == {"folder.PNG", "cover.PNG", "IMG_1.jpg", "season3.jpg"}


def test_a_folder_named_as_an_image_is_no_poster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    (tmp_path / "Season 01" / "cover.jpg").mkdir(parents=True)
    (tmp_path / "Season 02").write_bytes(b"")

    issues = _scan(tmp_path, monkeypatch, {}, app_config=app_config)

    assert issues == {}


def test_folders_are_scanned_movies_first_by_name_whatever_their_case(
    tmp_path: Path,
) -> None:
    names = {"m2": ["b", "A"], "M1": ["Z"], "shows": ["C"]}
    for root, folders in names.items():
        for folder in folders:
            (tmp_path / root / folder).mkdir(parents=True)
    (tmp_path / "m2" / "file.txt").write_bytes(b"")

    def path(name: str) -> str:
        return str(tmp_path / name)

    roots = scan.folders_in_roots(
        [path("m2"), path("gone"), path("M1")], [path("shows")]
    )
    assert roots == [
        (path("M1/Z"), MediaType.MOVIE),
        (path("m2/A"), MediaType.MOVIE),
        (path("m2/b"), MediaType.MOVIE),
        (path("shows/C"), MediaType.SHOW),
    ]
    # Titles chosen one by one come in the same order.
    chosen = [
        ("/shows/A", MediaType.SHOW),
        ("/movies/b", MediaType.MOVIE),
        ("/other/A", MediaType.MOVIE),
    ]
    assert scan.item_folders(chosen) == [chosen[2], chosen[1], chosen[0]]


async def test_a_scan_of_chosen_titles_reports_each_folder_until_stopped(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    probe = JobProbe(JobKind.RENAMER, database)
    async with database.write_session() as session:
        session.add_all(
            served_item(
                id=number,
                media_type=MediaType.MOVIE,
                title=title,
                folder_path=f"/movies/{title}",
            )
            for number, title in enumerate(("A", "B", "C"), start=1)
        )
    scanned: list[str] = []

    def broken(folder: Path, *_args: object, **_kwargs: object) -> list[AssetIssue]:
        scanned.append(folder.name)
        raise PermissionError("no access")

    monkeypatch.setattr(scan, "scan_media_folder", broken)
    monkeypatch.setattr(scan, "_SCAN_CONCURRENCY", 1)

    await probe.run(
        scan.run_scan,
        ScanRequest(item_ids=[1, 2, 3]),
        app_config=app_config,
        local_assets=make_local_assets(app_config=app_config, database=database),
        database=database,
    )

    terminal = probe.terminal()
    assert terminal.status is LifecycleStatus.COMPLETED
    assert terminal.model_dump(mode="json")["log_targets"]["Error"] == 3
    assert scanned == ["A", "B", "C"]


async def test_a_folder_with_many_findings_sends_them_in_batches(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    def many(*_args: object, **_kwargs: object) -> Iterator[AssetIssue]:
        for index in range(250):
            yield scan_issue(f"/media/Movie/{index}.jpg", "/media/Movie/poster.jpg")

    def one_folder(*_roots: list[str]) -> list[scan.ScanFolder]:
        return [("/media/Movie", MediaType.MOVIE)]

    monkeypatch.setattr(scan, "folders_in_roots", one_folder)
    monkeypatch.setattr(scan, "scan_media_folder", many)
    probe = JobProbe(JobKind.RENAMER, database)

    await probe.run(
        scan.run_scan,
        ScanRequest(),
        app_config=app_config,
        local_assets=make_local_assets(app_config=app_config, database=database),
        database=database,
    )

    batches = [
        payload["results"]
        for event, payload in probe.events
        if event.endswith(".progress") and payload["results"]
    ]
    assert [len(batch) for batch in batches] == [100, 100, 50]
    assert probe.terminal().results_total == 250

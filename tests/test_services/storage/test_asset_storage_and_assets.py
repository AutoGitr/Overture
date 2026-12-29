"""Filesystem asset storage and asset-renamer helper coverage."""

lazy import tempfile
lazy from pathlib import Path
lazy from unittest.mock import patch

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.domain import ArtType, MediaType, ServerAsset, ServerType
lazy from overture.services.renamer import scan
lazy from overture.services.storage import media_files
lazy from overture.services.storage.assets import (
    AssetStorage,
    MissingLocalPathError,
    require_folder_path,
)
lazy from overture.services.storage.media_files import (
    PathTraversalError,
    TargetDirectoryMissingError,
)
lazy from overture.utils.assets import (
    infer_art_type,
    is_safe_asset_target,
    parse_season_num,
    season_poster_filename,
)
lazy from overture.utils.path import is_within_roots
lazy from tests.helpers.factories import JPEG, MP3, PNG
lazy from tests.helpers.media_servers import configure, server_of


@pytest.fixture
def storage(app_config: Settings) -> AssetStorage:
    return AssetStorage(app_config=app_config)


def test_resolves_item_art_paths(storage: AssetStorage) -> None:
    folder = "/media/Movie"

    assert storage.resolve_art_paths(folder, ArtType.POSTER, ".png") == [
        str(Path(folder) / "poster.png")
    ]
    assert storage.resolve_art_paths(folder, ArtType.BACKGROUND) == [
        str(Path(folder) / "background.jpg")
    ]


def test_resolves_theme_path(storage: AssetStorage) -> None:
    folder = "/media/Movie"

    assert storage.resolve_theme_path(folder) == str(Path(folder) / "theme.mp3")


def test_resolves_server_specific_season_paths(
    storage: AssetStorage, *, app_config: Settings
) -> None:
    configure(app_config, type=ServerType.PLEX)
    assert storage.resolve_art_paths(
        "/media/Show",
        ArtType.SEASON_POSTER,
        ".jpg",
        season_folder_path="/media/Show/Season 01",
        season_num=1,
    ) == [str(Path("/media/Show/Season 01") / "Season01.jpg")]

    configure(app_config, type=ServerType.JELLYFIN)
    assert storage.resolve_art_paths(
        "/media/Show",
        ArtType.SEASON_POSTER,
        ".jpg",
        season_folder_path="/media/Show/Season 01",
        season_num=1,
    ) == [str(Path("/media/Show/Season 01") / "poster.jpg")]


def test_servers_sharing_a_folder_get_every_season_poster_name_they_read(
    storage: AssetStorage, *, app_config: Settings
) -> None:
    app_config.MEDIA_SERVERS = (
        server_of(app_config, ServerType.PLEX),
        server_of(app_config, ServerType.JELLYFIN),
    )
    with tempfile.TemporaryDirectory() as tmp:
        show = Path(tmp)
        (show / "Season 01").mkdir()
        assert storage.resolve_art_paths(tmp, ArtType.SEASON_POSTER, season_num=1) == [
            str(show / "Season 01" / "Season01.jpg"),
            str(show / "Season 01" / "poster.jpg"),
        ]
        # Jellyfin reads no poster from the show's own folder; Plex does.
        (show / "Season 01").rmdir()
        assert storage.resolve_art_paths(tmp, ArtType.SEASON_POSTER, season_num=1) == [
            str(show / "Season01.jpg")
        ]
        # Only the servers holding the title name its files.
        assert storage.resolve_art_paths(
            tmp, ArtType.POSTER, naming=[ServerType.JELLYFIN]
        ) == [str(show / "poster.jpg")]


@pytest.mark.parametrize("media_server", ["jellyfin", "emby"])
def test_season_art_requires_a_separate_season_folder(
    storage: AssetStorage, media_server: str, *, app_config: Settings
) -> None:
    configure(app_config, type=ServerType(media_server))
    with tempfile.TemporaryDirectory() as tmp:
        for season_folder in (None, tmp):
            with pytest.raises(TargetDirectoryMissingError, match="Season folder"):
                storage.resolve_art_paths(
                    tmp,
                    ArtType.SEASON_POSTER,
                    season_num=1,
                    season_folder_path=season_folder,
                )


def test_plex_season_art_round_trips_in_the_show_root(
    storage: AssetStorage, *, app_config: Settings
) -> None:
    configure(app_config, type=ServerType.PLEX)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "poster.jpg").write_bytes(b"show poster")
        item = MediaItem(id=1, title="Show", media_type=MediaType.SHOW, folder_path=tmp)
        season = Season(media_item_id=1, season_num=1)

        assert (
            storage.find_local_art_path(ArtType.SEASON_POSTER, item=item, season=season)
            is None
        )

        [target] = storage.resolve_art_paths(tmp, ArtType.SEASON_POSTER, season_num=1)
        media_files.write_file(target, b"season poster", tmp)

        assert (
            storage.find_local_art_path(ArtType.SEASON_POSTER, item=item, season=season)
            == root / "Season01.jpg"
        )
        assert (root / "poster.jpg").read_bytes() == b"show poster"


def test_probe_season_folder_prefers_common_sonarr_names(storage: AssetStorage) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "Season 01").mkdir()
        (root / "Specials").mkdir()

        assert storage.probe_season_folder(str(root), 1) == str(root / "Season 01")
        assert storage.probe_season_folder(str(root), 0) == str(root / "Specials")
        assert storage.probe_season_folder(str(root), 2) is None


@pytest.mark.parametrize("name", ["Specials", "Season 00", "Season00"])
def test_probe_season_folder_finds_specials_by_each_common_name(
    storage: AssetStorage, tmp_path: Path, name: str
) -> None:
    (tmp_path / name).mkdir()

    assert storage.probe_season_folder(str(tmp_path), 0) == str(tmp_path / name)


def test_write_file_requires_existing_parent_and_returns_hash() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "poster.jpg"
        stored = media_files.write_file(str(target), b"image-bytes", tmp)

        assert target.is_file()
        assert len(stored.file_hash) == 64
        assert stored.size == len(b"image-bytes")
        assert stored.mtime_ns == target.stat().st_mtime_ns
        assert media_files.stored_file(target) == stored
        assert media_files.identical_file(str(target), stored.file_hash) == stored
        assert media_files.identical_file(str(target), "0" * 64) is None

        with pytest.raises(TargetDirectoryMissingError):
            media_files.write_file(str(Path(tmp) / "missing" / "poster.jpg"), b"x", tmp)


def test_write_file_leaves_one_file_per_art_slot() -> None:
    # Choosing a PNG where a JPEG was saved writes a different filename, so
    # without this both survive and readback - which probes candidates in a
    # fixed order - can hand back the replaced image.
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "poster.jpg").write_bytes(JPEG)
        (folder / "poster.jpeg").write_bytes(JPEG)
        (folder / "background.jpg").write_bytes(JPEG)

        media_files.write_file(str(folder / "poster.png"), PNG, tmp)

        assert not (folder / "poster.jpg").exists()
        assert not (folder / "poster.jpeg").exists()
        assert (folder / "poster.png").read_bytes() == PNG
        assert (folder / "background.jpg").is_file()


@pytest.mark.parametrize("data", [b"#!/bin/sh", b""])
def test_write_file_never_deletes_a_slot_file_that_is_not_an_image(data: bytes) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "poster.jpg").write_bytes(data)

        with pytest.raises(PathTraversalError):
            media_files.write_file(str(folder / "poster.png"), PNG, tmp)

        assert (folder / "poster.jpg").read_bytes() == data
        assert not (folder / "poster.png").exists()


@pytest.mark.parametrize("name", ["movie.mkv", "notes.txt", "folder.jpg", "song.mp3"])
def test_write_file_writes_only_image_and_theme_names(name: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with pytest.raises(PathTraversalError):
            media_files.write_file(str(Path(tmp) / name), JPEG, tmp)

        assert list(Path(tmp).iterdir()) == []


def test_write_file_keeps_non_image_slots_intact() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "theme.jpg").write_bytes(b"unrelated")

        media_files.write_file(str(folder / "theme.mp3"), MP3, tmp)

        assert (folder / "theme.jpg").is_file()


@pytest.mark.parametrize(
    "operation",
    [
        "overture.utils.file.os.replace",
        "pathlib.Path.chmod",
        "overture.utils.file.os.fsync",
    ],
)
def test_write_file_preserves_existing_file_when_precommit_fails(
    operation: str,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "poster.jpg"
        target.write_bytes(b"old")

        with (
            patch(operation, side_effect=OSError("write failed")),
            pytest.raises(OSError, match="write failed"),
        ):
            media_files.write_file(str(target), b"new", tmp)

        assert target.read_bytes() == b"old"
        assert list(Path(tmp).glob(".poster.jpg.*.tmp")) == []


def test_write_file_reports_an_alternate_image_cleanup_failure() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "poster.jpg").write_bytes(JPEG)
        target = root / "poster.png"

        with (
            patch.object(
                Path, "unlink", side_effect=PermissionError("cleanup blocked")
            ),
            pytest.raises(PermissionError, match="cleanup blocked"),
        ):
            media_files.write_file(str(target), b"new", tmp)

        assert target.read_bytes() == b"new"
        assert (root / "poster.jpg").read_bytes() == JPEG


def test_write_file_never_makes_a_folder_removed_while_it_writes(
    tmp_path: Path,
) -> None:
    movie = tmp_path / "Movie"
    movie.mkdir()
    staged = media_files.staged_file

    def removed_first(directory: Path, **kwargs: int) -> object:
        # Radarr deletes the title's folder after the check, before the write.
        directory.rmdir()
        return staged(directory, **kwargs)

    with (
        patch.object(media_files, "staged_file", removed_first),
        pytest.raises(FileNotFoundError),
    ):
        media_files.write_file(str(movie / "poster.jpg"), JPEG, str(tmp_path))

    assert list(tmp_path.iterdir()) == []


def test_write_file_rejects_an_untrusted_target() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "media"
        outside = Path(tmp) / "outside"
        root.mkdir()
        outside.mkdir()

        with pytest.raises(PathTraversalError):
            media_files.write_file(str(outside / "poster.jpg"), b"image", str(root))


class TestMediaRootAndAssetSafety:
    def test_is_within_roots_allows_root_and_nested_paths_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "library"
            nested = root / "Movie" / "poster.jpg"
            sibling = Path(tmp) / "library-extra" / "poster.jpg"

            assert is_within_roots(root, [root]) is True
            assert is_within_roots(nested, [root]) is True
            assert is_within_roots(sibling, [root]) is False

    def test_safe_asset_target_accepts_only_managed_names(self) -> None:
        accepted = [
            "/media/Movie/poster.jpg",
            "/media/Movie/background.png",
            "/media/Movie/theme.mp3",
            "/media/Show/Season 01/Season01.jpg",
            "/media/Show/Specials/season-specials-poster.png",
        ]
        rejected = [
            "/media/Movie/random.jpg",
            "/media/Movie/logo.png",
            "/media/Movie/poster.gif",
            "/media/Movie/theme.wav",
            "/media/Show/Season 01/Episode-thumb.jpg",
        ]

        for path in accepted:
            assert is_safe_asset_target(path) is True
        for path in rejected:
            assert is_safe_asset_target(path) is False


class TestRenamerHelper:
    def test_ratio_and_filename_helpers(self) -> None:
        assert infer_art_type(1000, 1500) == "poster"
        assert infer_art_type(1920, 1080) == "background"
        assert infer_art_type(1000, 1000) is None
        assert infer_art_type(0, 1000) is None

        assert parse_season_num("Season 01") == 1
        assert parse_season_num("Season1") == 1
        assert parse_season_num("Specials") == 0
        assert parse_season_num("Extras") is None

        assert season_poster_filename(ServerType.PLEX, 1, ".jpg") == "Season01.jpg"
        assert season_poster_filename(ServerType.JELLYFIN, 1, ".jpg") == "poster.jpg"
        assert season_poster_filename(ServerType.EMBY, 1, ".jpg") == "poster.jpg"
        assert (
            season_poster_filename(ServerType.JELLYFIN, 0, ".png")
            == "season-specials-poster.png"
        )

    def test_scan_media_folder_reports_expected_renames(
        self, monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
    ) -> None:
        configure(app_config, type=ServerType.PLEX)
        with tempfile.TemporaryDirectory() as tmp:
            show = Path(tmp) / "Show"
            season = show / "Season 01"
            season.mkdir(parents=True)

            (show / "cover.jpg").write_bytes(b"")
            (show / "fanart.jpg").write_bytes(b"")
            (show / "song.mp3").write_bytes(b"")
            (season / "season-cover.jpg").write_bytes(b"")

            def fake_size(path: Path) -> tuple[int, int]:
                if path.name in {"cover.jpg", "season-cover.jpg"}:
                    return 1000, 1500
                if path.name == "fanart.jpg":
                    return 1920, 1080
                return 900, 300

            monkeypatch.setattr(scan, "get_local_image_size", fake_size)
            issues = list(
                scan.scan_media_folder(
                    show,
                    MediaType.SHOW,
                    list(ServerAsset),
                    app_config=app_config,
                )
            )

        by_type = {issue.type: issue for issue in issues}
        assert by_type[ServerAsset.POSTER].suggested_filename == "poster.jpg"
        assert by_type[ServerAsset.BACKGROUND].suggested_filename == "background.jpg"
        assert by_type[ServerAsset.THEME].suggested_filename == "theme.mp3"
        assert by_type[ServerAsset.SEASON_POSTER].suggested_filename == "Season01.jpg"

    def test_a_scan_covers_the_folders_directly_in_each_existing_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a_movies = root / "A Movies"
            z_movies = root / "Z Movies"
            a_shows = root / "A Shows"
            z_shows = root / "Z Shows"
            for folder in (a_movies, z_movies, a_shows, z_shows):
                folder.mkdir()
            (a_movies / "Alien").mkdir()
            (z_movies / "Zodiac").mkdir()
            (a_shows / "Atlanta").mkdir()
            (z_shows / "Twin Peaks").mkdir()
            (a_movies / "not-a-folder.txt").write_text("skip")

            work = scan.folders_in_roots(
                [str(z_movies), str(root / "missing"), str(a_movies)],
                [str(z_shows), str(a_shows)],
            )

        assert work == [
            (str(a_movies / "Alien"), "movie"),
            (str(z_movies / "Zodiac"), "movie"),
            (str(a_shows / "Atlanta"), "show"),
            (str(z_shows / "Twin Peaks"), "show"),
        ]


def test_a_title_without_a_folder_has_no_local_files(storage: AssetStorage) -> None:
    remote = MediaItem(id=1, title="Movie", media_type=MediaType.MOVIE)
    show = MediaItem(
        id=2, title="Show", media_type=MediaType.SHOW, folder_path="/media/Show"
    )

    assert storage.find_local_art_path(ArtType.POSTER, item=remote) is None
    assert storage.local_theme_path(remote) is None
    # A season poster is a season's, so without one there is none to find.
    assert storage.find_local_art_path(ArtType.SEASON_POSTER, item=show) is None
    with pytest.raises(MissingLocalPathError, match="no folder_path"):
        require_folder_path(remote)
    with pytest.raises(ValueError, match="valid season number"):
        storage.resolve_art_paths("/media/Show", ArtType.SEASON_POSTER)


def test_a_server_reading_only_season_folders_finds_no_poster_without_one(
    app_config: Settings, tmp_path: Path
) -> None:
    configure(app_config, type=ServerType.JELLYFIN)
    show = MediaItem(
        id=1, title="Show", media_type=MediaType.SHOW, folder_path=str(tmp_path)
    )

    found = AssetStorage(app_config=app_config).find_local_art_path(
        ArtType.SEASON_POSTER, item=show, season=Season(media_item_id=1, season_num=1)
    )

    assert found is None


def test_every_season_poster_the_servers_read_is_found(
    app_config: Settings, tmp_path: Path
) -> None:
    # Jellyfin reads none without a season folder, which leaves Plex's to find.
    app_config.MEDIA_SERVERS = (
        server_of(app_config, ServerType.JELLYFIN),
        server_of(app_config, ServerType.PLEX),
    )
    storage = AssetStorage(app_config=app_config)

    def written(season_num: int) -> list[Path]:
        paths = storage.resolve_art_paths(
            str(tmp_path), ArtType.SEASON_POSTER, season_num=season_num
        )
        for path in paths:
            Path(path).write_bytes(b"poster")
        return [Path(path) for path in paths]

    def found(season_num: int) -> list[Path]:
        season = Season(media_item_id=1, season_num=season_num)
        return storage.season_poster_paths(str(tmp_path), season, listing=None)

    assert written(1) == found(1) == [tmp_path / "Season01.jpg"]
    # Every server names the poster of the specials alike.
    assert written(0) == found(0) == [tmp_path / "season-specials-poster.jpg"]

    folder = tmp_path / "Season 01"
    folder.mkdir()
    assert written(1) == [folder / "poster.jpg", folder / "Season01.jpg"]
    assert found(1) == [folder / "poster.jpg", folder / "Season01.jpg"]

"""Each low-level concern has one home in ``utils``, read from the code itself.

Code elsewhere reaches these primitives through their home, so a rule about
them (a hash's algorithm, how a file reaches the disk, which clock is read)
holds everywhere by being written once. Migrations are snapshots and keep
their own.
"""

lazy import re
lazy from pathlib import Path

lazy import pytest

lazy import overture

ROOT = Path(overture.__file__).parent

#: Each primitive, and the modules that may use it directly.
HOMES: dict[str, tuple[re.Pattern[str], frozenset[str]]] = {
    "hashing": (
        re.compile(
            r"^\s*(lazy )?(import hashlib|from (hashlib|blake3) import)", re.MULTILINE
        ),
        frozenset({"utils/hashing.py"}),
    ),
    "kept files": (
        re.compile(
            r"\bos\.fsync\(|\btempfile\.|\.replace\([a-z_]*(path|destination|target)\)"
        ),
        frozenset({"utils/file.py", "utils/temporary.py"}),
    ),
    "changes to files and folders": (
        # Media folders change only through media_files, which checks each
        # change; the other homes change only folders Overture owns.
        re.compile(
            r"\.(unlink|rmdir|mkdir|chmod|write_bytes|write_text|symlink_to|"
            r"hardlink_to)\(|(?<!groups)\.rename\(|\bshutil\.(?!which\b)|"
            r"\bos\.(remove|unlink|rename|replace|link|rmdir|makedirs|removedirs)\("
        ),
        frozenset(
            {
                "services/storage/media_files.py",
                "utils/file.py",
                "utils/temporary.py",
                "services/storage/image_cache.py",
                "services/backup/files.py",
                # The config and data folders, made at startup.
                "config.py",
                "runtime.py",
                # A run's copy of the cookies file, in its temporary folder.
                "services/downloads/youtube.py",
            }
        ),
    ),
    "the clock": (
        re.compile(r"\bdatetime\.(now|utcnow|today)\(|\bdate\.today\("),
        frozenset({"utils/time.py"}),
    ),
    "MediaBrowser membership writes": (
        # One place batches the IDs a write carries in its URL.
        re.compile(r"/Collections/\{[^}]*\}/Items"),
        frozenset({"media_servers/jellyfin/client.py"}),
    ),
    "worker threads": (
        # A thread the event loop owns, so a cancelled caller never leaves it
        # running unseen.
        re.compile(r"\bto_thread\("),
        frozenset({"utils/threads.py"}),
    ),
    "HTTP clients": (
        # One place sets the timeouts every outgoing request has.
        re.compile(r"\bhttpx2\.AsyncClient\("),
        frozenset({"integrations/http.py"}),
    ),
    "errors of the HTTP client": (
        # Whoever calls another service translates its errors to Overture's, so
        # nothing above them knows which library made the request.
        re.compile(r"\bexcept\b[^:]*\bhttpx2\."),
        frozenset(
            {
                "integrations/arr.py",
                "integrations/mdblist.py",
                "integrations/mediux.py",
                "integrations/tmdb.py",
                "media_servers/http_client.py",
                "media_servers/plex/client.py",
                "services/catalog/remote.py",
                "services/notifications.py",
                "services/auth/oidc.py",
                "services/servers/images.py",
                "utils/audio.py",
                "utils/image_fetch.py",
            }
        ),
    ),
    "failures raised with an HTTP status": (
        # Code raises a kind from utils/errors.py; routers/errors.py gives it
        # its status.
        re.compile(r"\braise \w*HTTPException\("),
        # A path that no route and no page has, which the frontend's fallback
        # would otherwise answer.
        frozenset({"main.py"}),
    ),
    "routes that need a media server": (
        # The factory declares the 409, 502 and 503 such a route answers.
        re.compile(r"Depends\(require_media_server\)"),
        frozenset({"routers/auth.py"}),
    ),
    "type casts": (
        # A cast is believed, never checked: check the value with a guard such
        # as is_object, or annotate what a library returns untyped.
        re.compile(r"\bcast\("),
        frozenset(),
    ),
    "SQLite files": (
        re.compile(r"\bsqlite3\.connect\("),
        frozenset(
            {
                "utils/scratch.py",
                # One long-lived scratch connection, set up by utils.scratch.
                "services/sync/staging.py",
                # SQLite's online backup API, which SQLModel has no form of.
                "services/backup/files.py",
            }
        ),
    ),
}


def _sources() -> list[tuple[str, str]]:
    return [
        (path.relative_to(ROOT).as_posix(), path.read_text())
        for path in sorted(ROOT.rglob("*.py"))
        if "migrations" not in path.relative_to(ROOT).parts
    ]


@pytest.mark.parametrize("concern", HOMES)
def test_a_primitive_is_used_only_in_its_home(concern: str) -> None:
    pattern, homes = HOMES[concern]
    strays = [
        name
        for name, source in _sources()
        if name not in homes and pattern.search(source)
    ]
    assert strays == [], f"Reach {concern} through {sorted(homes)}"

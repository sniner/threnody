"""The SQLite inventory: tables, views and the small amount of SQL the scan needs."""

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .names import name_key, nfc

# 2: an album may be made of disc folders, track.file is then "CD 1/01 x.flac".
# 3: track.reader.
# 4: names and paths in NFC, artist.key and genre.key, spelling in track_genre and
#    track_credit.
# The steps from one to the next are in upgrade.py.
FORMAT = 4

# The version of what threnody takes from the tags. Tracks recorded with a lower one are
# read again, so raise it when a change to tags.py gives other values for the same file.
READER = 2

TABLES = """
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- key tells whether two names are the same, whatever their case. NOCASE only knows
-- the letters A to Z. name is the most frequent spelling, see choose_spellings.
CREATE TABLE artist (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    key TEXT NOT NULL DEFAULT ''
);

CREATE TABLE genre (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    key TEXT NOT NULL DEFAULT ''
);

-- One row per album folder. Names and paths are in NFC. folder_artist is the top-level
-- folder the album lives in, as named; it is a composer for classical albums
-- and "Various" for compilations. The credits in the tags are in track_credit.
CREATE TABLE album (
    id INTEGER PRIMARY KEY,
    folder TEXT NOT NULL UNIQUE,
    folder_artist_id INTEGER NOT NULL REFERENCES artist(id),
    title TEXT NOT NULL,
    year INTEGER,
    original_year INTEGER,
    date TEXT,
    musicbrainz_id TEXT,
    scanned TEXT NOT NULL
);

-- The [marker] tokens of the folder names: owned, ripped, accurate, found, hires...
CREATE TABLE album_marker (
    album_id INTEGER NOT NULL REFERENCES album(id) ON DELETE CASCADE,
    marker TEXT NOT NULL,
    PRIMARY KEY (album_id, marker)
);

CREATE TABLE track (
    id INTEGER PRIMARY KEY,
    album_id INTEGER NOT NULL REFERENCES album(id) ON DELETE CASCADE,
    file TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    disc INTEGER,
    number INTEGER,
    title TEXT,
    format TEXT NOT NULL,
    lossless INTEGER NOT NULL,
    duration REAL,
    bitrate INTEGER,
    sample_rate INTEGER,
    bit_depth INTEGER,
    channels INTEGER,
    album_tag TEXT,
    date TEXT,
    original_date TEXT,
    musicbrainz_album_id TEXT,
    error TEXT,
    reader INTEGER NOT NULL DEFAULT 0,
    UNIQUE (album_id, file)
);

-- spelling is the name as the tag of this track has it.
CREATE TABLE track_genre (
    track_id INTEGER NOT NULL REFERENCES track(id) ON DELETE CASCADE,
    genre_id INTEGER NOT NULL REFERENCES genre(id),
    spelling TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (track_id, genre_id)
);

-- role is the tag the name came from: artist, album_artist, composer,
-- performer or conductor.
CREATE TABLE track_credit (
    track_id INTEGER NOT NULL REFERENCES track(id) ON DELETE CASCADE,
    artist_id INTEGER NOT NULL REFERENCES artist(id),
    role TEXT NOT NULL,
    spelling TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (track_id, artist_id, role)
);

CREATE UNIQUE INDEX artist_key ON artist(key);
CREATE UNIQUE INDEX genre_key ON genre(key);
CREATE INDEX track_album ON track(album_id);
CREATE INDEX track_credit_artist ON track_credit(artist_id, role);
CREATE INDEX track_genre_genre ON track_genre(genre_id);
"""

# Created again by every upgrade, so raise FORMAT to get a change into an existing
# inventory.
VIEWS = {
    "album_genre": """
    SELECT DISTINCT t.album_id, g.id AS genre_id, g.name AS genre
    FROM track t
    JOIN track_genre tg ON tg.track_id = t.id
    JOIN genre g ON g.id = tg.genre_id
""",
    "album_credit": """
    SELECT DISTINCT t.album_id, c.role, a.id AS artist_id, a.name AS artist
    FROM track t
    JOIN track_credit c ON c.track_id = t.id
    JOIN artist a ON a.id = c.artist_id
""",
    "album_overview": """
    SELECT al.id, fa.name AS folder_artist, al.title, al.year, al.original_year,
        (SELECT group_concat(genre, '; ') FROM
            (SELECT genre FROM album_genre WHERE album_id = al.id ORDER BY genre)
        ) AS genres,
        (SELECT group_concat(artist, '; ') FROM
            (SELECT artist FROM album_credit
             WHERE album_id = al.id AND role = 'album_artist' ORDER BY artist)
        ) AS album_artists,
        (SELECT group_concat(artist, '; ') FROM
            (SELECT artist FROM album_credit
             WHERE album_id = al.id AND role = 'composer' ORDER BY artist)
        ) AS composers,
        COUNT(t.id) AS tracks,
        CAST(ROUND(COALESCE(SUM(t.duration), 0) / 60) AS INTEGER) AS minutes,
        (SELECT group_concat(format, '/') FROM
            (SELECT DISTINCT format FROM track WHERE album_id = al.id ORDER BY format)
        ) AS formats,
        MIN(t.lossless) AS lossless,
        MIN(t.bitrate) / 1000 AS min_kbps,
        MAX(t.sample_rate) AS sample_rate,
        MAX(t.bit_depth) AS bit_depth,
        (SELECT group_concat(marker, ' ') FROM
            (SELECT marker FROM album_marker WHERE album_id = al.id ORDER BY marker)
        ) AS markers,
        al.folder
    FROM album al
    JOIN artist fa ON fa.id = al.folder_artist_id
    LEFT JOIN track t ON t.album_id = al.id
    GROUP BY al.id
""",
    "genre_overview": """
    SELECT g.name AS genre,
        COUNT(DISTINCT t.album_id) AS albums,
        COUNT(t.id) AS tracks,
        ROUND(SUM(t.duration) / 3600, 1) AS hours
    FROM genre g
    JOIN track_genre tg ON tg.genre_id = g.id
    JOIN track t ON t.id = tg.track_id
    GROUP BY g.id
    ORDER BY albums DESC, g.name
""",
    "decade_overview": """
    SELECT (COALESCE(original_year, year) / 10) * 10 AS decade,
        COUNT(*) AS albums
    FROM album
    GROUP BY decade
    ORDER BY decade
""",
    "artist_overview": """
    SELECT a.name AS folder_artist,
        COUNT(DISTINCT al.id) AS albums,
        COUNT(t.id) AS tracks,
        ROUND(SUM(t.duration) / 3600, 1) AS hours,
        (SELECT group_concat(genre, '; ') FROM
            (SELECT DISTINCT ag.genre FROM album_genre ag
             JOIN album x ON x.id = ag.album_id
             WHERE x.folder_artist_id = a.id ORDER BY ag.genre)
        ) AS genres
    FROM artist a
    JOIN album al ON al.folder_artist_id = a.id
    LEFT JOIN track t ON t.album_id = al.id
    GROUP BY a.id
    ORDER BY albums DESC, a.name
""",
    "credit_overview": """
    SELECT role, artist,
        COUNT(DISTINCT album_id) AS albums
    FROM album_credit
    GROUP BY role, artist_id
    ORDER BY role, albums DESC, artist
""",
}


class DbError(Exception):
    """The database cannot be used; the message names the file and the fix."""


def open_db(path: Path | None) -> sqlite3.Connection:
    """Open the inventory, creating the schema in a new file; None opens an empty
    inventory in memory."""
    try:
        con = sqlite3.connect(":memory:" if path is None else path)
    except sqlite3.OperationalError as e:
        raise DbError(f"{path}: {e}") from e
    con.execute("PRAGMA foreign_keys = ON")
    try:
        tables = con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        if not tables.fetchall():
            con.executescript(TABLES)
            create_views(con)
            set_meta(con, "format", str(FORMAT))
            con.commit()
            return con
    except sqlite3.DatabaseError as e:
        con.close()
        raise unusable(path, e) from e
    check_format(con, path)
    return con


def unusable(path: Path | None, e: sqlite3.DatabaseError) -> DbError:
    if getattr(e, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
        return DbError(f"{path}: another program is writing to it, try again later")
    return DbError(f"{path}: cannot use it as a threnody database ({e})")


def open_copy(path: Path) -> sqlite3.Connection:
    """Open a copy of an existing inventory in memory, for a dry run."""
    con = sqlite3.connect(":memory:")
    disk = open_readonly(path)
    try:
        disk.backup(con)
    finally:
        disk.close()
    con.execute("PRAGMA foreign_keys = ON")
    return con


def create_views(con: sqlite3.Connection) -> None:
    for name, select in VIEWS.items():
        con.execute(f"DROP VIEW IF EXISTS {name}")
        con.execute(f"CREATE VIEW {name} AS {select}")


def open_readonly(path: Path) -> sqlite3.Connection:
    """Open an existing inventory for queries; it is never created or changed."""
    if not path.is_file():
        raise DbError(
            f"{path}: no such inventory, build it with: threnody --db {path} scan SOURCE"
        )
    try:
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.OperationalError as e:
        raise DbError(f"{path}: cannot open it, check its permissions ({e})") from e
    check_format(con, path)
    return con


def check_format(con: sqlite3.Connection, path: Path | None) -> None:
    """Raise DbError and close con if it is not an inventory this version can read."""
    try:
        fmt = get_meta(con, "format")
    except sqlite3.DatabaseError as e:
        con.close()
        raise unusable(path, e) from e
    if fmt is None or not fmt.isdigit():
        con.close()
        raise DbError(f"{path}: not a threnody database, choose another file")
    if int(fmt) > FORMAT:
        con.close()
        raise DbError(f"{path}: written by a newer threnody, upgrade threnody")


def get_meta(con: sqlite3.Connection, key: str) -> str | None:
    row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row[0]


def set_meta(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))


def get_exclude(con: sqlite3.Connection) -> frozenset[Path] | None:
    """The folders saved with the first scan, None if there was none. Users edit them
    by hand."""
    raw = get_meta(con, "exclude")
    if raw is None:
        return None
    try:
        folders = json.loads(raw)
    except ValueError:
        folders = None
    if not isinstance(folders, list) or not all(isinstance(f, str) for f in folders):
        raise DbError(
            "the value of meta.exclude in the database is not a JSON list such as "
            '["Incoming", "Various/Radio"], correct it with sqlite3'
        )
    return frozenset(map(Path, folders))


def set_exclude(con: sqlite3.Connection, exclude: frozenset[Path]) -> None:
    folders = sorted(nfc(p.as_posix()) for p in exclude)
    set_meta(con, "exclude", json.dumps(folders, ensure_ascii=False))


class Names:
    """Get-or-create for the artist and genre tables, cached per scan."""

    def __init__(self, con: sqlite3.Connection, table: str) -> None:
        self.con = con
        self.table = table
        self.ids: dict[str, int] = {}

    def id_of(self, name: str) -> int:
        key = name_key(name)
        if key not in self.ids:
            row = self.con.execute(
                f"SELECT id FROM {self.table} WHERE key = ?", (key,)
            ).fetchone()
            if row is None:
                row = self.con.execute(
                    f"INSERT INTO {self.table} (name, key) VALUES (?, ?) RETURNING id",
                    (nfc(name), key),
                ).fetchone()
            self.ids[key] = row[0]
        return self.ids[key]


@dataclass(frozen=True)
class RecordedTrack:
    """A track as the last scan left it."""

    id: int
    album: str
    # Relative to the album folder: "01 Intro.flac", or "CD 1/01 Intro.flac" for
    # an album made of disc folders.
    file: str
    size: int
    mtime_ns: int
    album_tag: str | None
    musicbrainz_album_id: str | None
    # The tags could not be read. Every scan tries again, as the file may have been
    # repaired on the server without a change of size and time.
    failed: bool
    # Recorded by a threnody that took other values from the tags: read it again.
    outdated: bool

    @property
    def path(self) -> str:
        """The file relative to the library."""
        return f"{self.album}/{self.file}"


def recorded_tracks(con: sqlite3.Connection) -> list[RecordedTrack]:
    rows = con.execute(
        "SELECT t.id, al.folder, t.file, t.size, t.mtime_ns, t.album_tag, "
        "t.musicbrainz_album_id, t.error IS NOT NULL, t.reader < ? "
        "FROM track t JOIN album al ON al.id = t.album_id",
        (READER,),
    )
    return [
        RecordedTrack(*values, failed=bool(failed), outdated=bool(outdated))
        for *values, failed, outdated in rows
    ]


def recorded_albums(con: sqlite3.Connection) -> list[str]:
    return [folder for (folder,) in con.execute("SELECT folder FROM album")]


def choose_spellings(con: sqlite3.Connection) -> None:
    """Give every artist and genre the spelling that most tracks have. If several are
    equally frequent, it is the one that more album folders have, then the smallest. So
    it does not depend on which one was read first."""
    folders = Counter(
        (artist, folder.partition("/")[0])
        for artist, folder in con.execute("SELECT folder_artist_id, folder FROM album")
    )
    for table, uses in (("artist", "track_credit"), ("genre", "track_genre")):
        tracks = {
            (id_, spelling): count
            for id_, spelling, count in con.execute(
                f"SELECT {table}_id, spelling, COUNT(DISTINCT track_id) FROM {uses} "
                f"GROUP BY {table}_id, spelling"
            )
        }
        found = tracks.keys() | (folders.keys() if table == "artist" else set())
        best: dict[int, tuple[int, int, str]] = {}
        for id_, spelling in found:
            named = folders[id_, spelling] if table == "artist" else 0
            rank = (-tracks.get((id_, spelling), 0), -named, spelling)
            best[id_] = min(rank, best.get(id_, rank))
        con.executemany(
            f"UPDATE {table} SET name = ? WHERE id = ? AND name != ? COLLATE BINARY",
            [(name, id_, name) for id_, (_, _, name) in best.items()],
        )


def prune_unused(con: sqlite3.Connection) -> None:
    """Remove artists and genres no track or album refers to any more."""
    con.execute("DELETE FROM genre WHERE id NOT IN (SELECT genre_id FROM track_genre)")
    con.execute(
        "DELETE FROM artist WHERE id NOT IN (SELECT artist_id FROM track_credit) "
        "AND id NOT IN (SELECT folder_artist_id FROM album)"
    )

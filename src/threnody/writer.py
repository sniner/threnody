"""Writing the result of a scan into the inventory."""

import re
import sqlite3
from pathlib import Path

from .changes import AlbumScan, FileScan
from .db import READER, Names
from .library import parse_path

YEAR_RE = re.compile(r"\d{4}")


def year_of(date: str | None) -> int | None:
    m = YEAR_RE.search(date or "")
    return int(m.group()) if m else None


def suffix_of(file: str) -> str:
    return Path(file).suffix.lstrip(".").lower()


def track_row(album_id: int, f: FileScan) -> dict[str, object]:
    """The columns of a track row; a file whose tags could not be read keeps its
    name, size and suffix so the inventory still lists it."""
    audio = f.audio
    row: dict[str, object] = {
        "album_id": album_id,
        "file": f.file,
        "size": f.size,
        "mtime_ns": f.mtime_ns,
        "format": audio.stream.format if audio else suffix_of(f.file),
        "lossless": int(audio.stream.lossless) if audio else 0,
        "error": f.error,
        "reader": READER,
    }
    if audio:
        s, t = audio.stream, audio.tags
        row.update(
            disc=t.disc,
            number=t.number,
            title=t.title,
            duration=s.duration,
            bitrate=s.bitrate,
            sample_rate=s.sample_rate,
            bit_depth=s.bit_depth,
            channels=s.channels,
            album_tag=t.album,
            date=t.date,
            original_date=t.original_date,
            musicbrainz_album_id=t.musicbrainz_album_id,
        )
    return row


class Writer:
    """Applies album scans to the database; runs in the main thread only, since a
    SQLite connection must not be shared between threads."""

    def __init__(self, con: sqlite3.Connection, today: str) -> None:
        self.con = con
        self.today = today
        self.artists = Names(con, "artist")
        self.genres = Names(con, "genre")
        # Albums to be updated by finish, with whether they count as changed.
        self.touched: dict[str, bool] = {}

    def apply(self, scan: AlbumScan) -> None:
        """Apply one album scan; the albums found have to come before the merged
        ones, whose tracks they take over. Call finish after the last one."""
        if scan.status == "error" or (scan.status == "unchanged" and not scan.reread):
            return
        if scan.status == "gone":
            self.con.execute("DELETE FROM album WHERE folder = ?", (scan.folder,))
            return
        self.con.executemany(
            "DELETE FROM track WHERE id = ?", [(t.id,) for t in scan.gone]
        )
        if scan.status == "merged":
            self.remove_if_empty(scan.folder)
            return
        if scan.renamed_from:
            self.con.execute(
                "UPDATE album SET folder = ?, folder_artist_id = ? WHERE folder = ?",
                (
                    scan.folder,
                    self.artists.id_of(Path(scan.folder).parts[0]),
                    scan.renamed_from,
                ),
            )
        album_id = self.album_id(scan.folder)
        for f in scan.files:
            if f.status not in ("unchanged", "unread"):
                self.write_track(album_id, f)
            elif f.recorded and (f.recorded.album, f.recorded.file) != (
                scan.folder,
                f.file,
            ):
                self.con.execute(
                    "UPDATE track SET album_id = ?, file = ? WHERE id = ?",
                    (album_id, f.file, f.recorded.id),
                )
        self.touched[scan.folder] = scan.status != "unchanged"

    def finish(self) -> None:
        """Set title, year and the like of the albums applied. An album may lose
        tracks to one applied after it, so this has to wait for the last one."""
        for folder, changed in self.touched.items():
            self.update_album(self.album_id(folder), folder, touch=changed)
        self.touched.clear()

    def remove_if_empty(self, folder: str) -> None:
        """Remove an album whose tracks went to other albums; one that still has
        tracks in a folder that could not be read stays."""
        row = self.con.execute(
            "SELECT id FROM album WHERE folder = ?", (folder,)
        ).fetchone()
        left = self.con.execute(
            "SELECT COUNT(*) FROM track WHERE album_id = ?", (row[0],)
        )
        if left.fetchone()[0]:
            self.touched[folder] = True
        else:
            self.con.execute("DELETE FROM album WHERE id = ?", (row[0],))

    def album_id(self, folder: str) -> int:
        row = self.con.execute(
            "SELECT id FROM album WHERE folder = ?", (folder,)
        ).fetchone()
        if row is not None:
            return int(row[0])
        rel = Path(folder)
        cur = self.con.execute(
            "INSERT INTO album (folder, folder_artist_id, title, scanned) "
            "VALUES (?, ?, ?, ?) RETURNING id",
            (folder, self.artists.id_of(rel.parts[0]), rel.name, self.today),
        )
        return cur.fetchone()[0]

    def write_track(self, album_id: int, f: FileScan) -> None:
        row = track_row(album_id, f)
        if f.recorded is not None:
            self.con.execute("DELETE FROM track WHERE id = ?", (f.recorded.id,))
        self.con.execute(
            "DELETE FROM track WHERE album_id = ? AND file = ?", (album_id, f.file)
        )
        cols = ", ".join(row)
        marks = ", ".join("?" * len(row))
        cur = self.con.execute(
            f"INSERT INTO track ({cols}) VALUES ({marks})", tuple(row.values())
        )
        track_id = cur.lastrowid
        if f.audio is None:
            return
        self.con.executemany(
            "INSERT OR IGNORE INTO track_genre (track_id, genre_id) VALUES (?, ?)",
            [(track_id, self.genres.id_of(g)) for g in f.audio.tags.genres],
        )
        self.con.executemany(
            "INSERT OR IGNORE INTO track_credit (track_id, artist_id, role) "
            "VALUES (?, ?, ?)",
            [
                (track_id, self.artists.id_of(name), role)
                for role, name in f.audio.tags.credits
            ],
        )

    def majority(self, album_id: int, column: str) -> str | None:
        """The value most tracks of the album agree on."""
        row = self.con.execute(
            f"SELECT {column} FROM track WHERE album_id = ? AND {column} IS NOT NULL "
            f"AND {column} != '' GROUP BY {column} ORDER BY COUNT(*) DESC, {column} "
            "LIMIT 1",
            (album_id,),
        ).fetchone()
        return None if row is None else str(row[0])

    def refresh_all(self) -> None:
        """Set title, year, id and markers of every album again, from what is
        recorded, without counting it as a change."""
        for album_id, folder in self.con.execute(
            "SELECT id, folder FROM album"
        ).fetchall():
            self.update_album(album_id, folder, touch=False)

    def update_album(self, album_id: int, folder: str, touch: bool = True) -> None:
        """Set the album's title, year and id from its tracks, falling back to the
        folder names, and its markers from the folder names; touch records today
        as the day the album last changed."""
        files = self.con.execute("SELECT file FROM track WHERE album_id = ?", (album_id,))
        discs = {Path(f).parent for (f,) in files} - {Path()}
        info = parse_path(Path(folder), sorted(discs))
        date = self.majority(album_id, "date")
        self.con.execute(
            "UPDATE album SET title = ?, year = ?, original_year = ?, date = ?, "
            "musicbrainz_id = ?, scanned = coalesce(?, scanned) WHERE id = ?",
            (
                self.majority(album_id, "album_tag") or info.title,
                year_of(date) or info.year,
                year_of(self.majority(album_id, "original_date")),
                date,
                self.majority(album_id, "musicbrainz_album_id") or info.musicbrainz_id,
                self.today if touch else None,
                album_id,
            ),
        )
        self.con.execute("DELETE FROM album_marker WHERE album_id = ?", (album_id,))
        self.con.executemany(
            "INSERT OR IGNORE INTO album_marker (album_id, marker) VALUES (?, ?)",
            [(album_id, m) for m in info.markers],
        )

"""A rescan has to give the inventory a scan into a new database gives."""

import os
import random
import sqlite3
from pathlib import Path

import pytest
from helpers import fake_read, query, write

from threnody.scan import scan
from threnody.tags import AudioFile, Stream, Tags

CONTENT = (
    "SELECT folder, title, year, date, musicbrainz_id FROM album ORDER BY 1",
    """SELECT folder, file, t.title, album_tag, size, mtime_ns FROM track t
    JOIN album a ON a.id = t.album_id ORDER BY 1, 2""",
    "SELECT folder, marker FROM album_marker JOIN album a ON a.id = album_id ORDER BY 1, 2",
    """SELECT folder, role, artist FROM album_credit JOIN album a ON a.id = album_id
    ORDER BY 1, 2, 3""",
)
ALBUMS = ("P", "Q (1980) [z]", "R")
FOLDERS = ("CD 1", "CD 2", "Disc 3", "Foo", "Bar (1990) [a]")


def read(path: Path) -> AudioFile:
    """Tags from the content of the file: "<album>|<number>"."""
    album, number = path.read_text().split("|")
    n = int(number)
    return AudioFile(
        Stream("flac", 9.0, 900_000, 44100, 2, 16),
        Tags(
            title=f"Track {n}",
            album=album or None,
            date=(None, "1990", "2001")[n % 3],
            credits=[("artist", f"Artist {n % 4}")],
        ),
    )


class Library:
    def __init__(self, root: Path, rnd: random.Random) -> None:
        self.root, self.rnd, self.count = root, rnd, 0

    def put(self, path: Path) -> None:
        self.count += 1
        write(path, f"{self.rnd.choice(('X', 'Y', ''))}|{self.count}".encode())
        os.utime(path, ns=(self.count, self.count))

    def place(self) -> Path:
        pick = self.rnd.choice
        folder = self.root / pick("AB") / pick(ALBUMS) / pick((*FOLDERS, ""))
        return folder / f"0{self.rnd.randint(1, 3)} s.flac"

    def change(self) -> None:
        files = sorted(self.root.rglob("*.flac"))
        what = self.rnd.choice(("add", "remove", "touch", "folder", "folder", "file"))
        if what == "add" or not files:
            self.put(self.place())
        elif what == "remove":
            self.rnd.choice(files).unlink()
        elif what == "touch":
            self.put(self.rnd.choice(files))
        else:
            self.move(files, whole_folder=what == "folder")

    def move(self, files: list[Path], whole_folder: bool) -> None:
        if whole_folder:
            old = self.rnd.choice(files).parent
            new = old.parent / self.rnd.choice((*FOLDERS, "S"))
        else:
            old, new = self.rnd.choice(files), self.place()
        if not new.exists():
            new.parent.mkdir(parents=True, exist_ok=True)
            old.rename(new)


@pytest.mark.parametrize("seed", range(25))
def test_rescan_equals_new_scan(tmp_path: Path, seed: int) -> None:
    rnd = random.Random(seed)
    lib = Library(tmp_path / "music", rnd)
    for _ in range(rnd.randint(1, 8)):
        lib.put(lib.place())
    db = tmp_path / "rescanned.db"
    scan(lib.root, db, read=read)
    for step in range(5):
        for _ in range(rnd.randint(1, 3)):
            lib.change()
        fresh = tmp_path / f"fresh{step}.db"
        scan(lib.root, db, read=read, allow_missing=True)
        scan(lib.root, fresh, read=read, allow_missing=True)
        for sql in CONTENT:
            assert query(db, sql) == query(fresh, sql), f"step {step}"


def test_album_that_loses_its_discs_is_updated(tmp_path: Path) -> None:
    src, db = tmp_path / "music", tmp_path / "x.db"
    for n in (1, 2):
        write(src / f"Band/Box/CD {n}/0{n} x.flac", b"Live|1")
    scan(src, db, read=read)
    write(src / "Band/Box/01 Bonus.flac", b"Bonus|2")
    scan(src, db, read=read)
    assert query(db, "SELECT folder, title, year FROM album ORDER BY folder") == [
        ("Band/Box", "Bonus", 2001),
        ("Band/Box/CD 1", "Live", 1990),
        ("Band/Box/CD 2", "Live", 1990),
    ]


def as_old_format(db: Path) -> None:
    con = sqlite3.connect(db)
    con.execute("ALTER TABLE track DROP COLUMN reader")
    con.execute("UPDATE meta SET value = '2' WHERE key = 'format'")
    con.execute("UPDATE album SET scanned = '2000-01-01'")
    con.execute("UPDATE track SET title = 'cut'")
    con.commit()
    con.close()


def test_tracks_of_an_older_threnody_are_read_once_more(tmp_path: Path) -> None:
    src, db = tmp_path / "music", tmp_path / "x.db"
    write(src / "A/One/01 First.flac")
    write(src / "B/Two/01 Second.flac")
    scan(src, db, read=fake_read)
    as_old_format(db)
    reads: list[str] = []

    def counting(path: Path) -> AudioFile:
        reads.append(path.name)
        return fake_read(path)

    # Limited to a folder, the others stay to be read by a later scan.
    result = scan(None, db, read=counting, only=frozenset({Path("A")}))
    assert reads == ["01 First.flac"]
    assert [(a.status, a.counts()) for a in result.albums] == [("unchanged", "")]
    scan(None, db, read=counting)
    scan(None, db, read=counting)
    assert reads == ["01 First.flac", "01 Second.flac"]
    assert query(db, "SELECT title FROM track ORDER BY title") == [
        ("First",),
        ("Second",),
    ]
    assert query(db, "SELECT DISTINCT scanned FROM album") == [("2000-01-01",)]

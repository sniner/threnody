"""A rescan has to give the inventory a scan into a new database gives."""

import os
import random
import sqlite3
from pathlib import Path

import pytest
from helpers import fake_read, query, write

from threnody.changes import under
from threnody.scan import scan
from threnody.tags import AudioFile, Stream, Tags

CONTENT = (
    "SELECT folder, title, year, date, musicbrainz_id FROM album ORDER BY 1",
    """SELECT folder, file, t.title, album_tag, size, mtime_ns FROM track t
    JOIN album a ON a.id = t.album_id ORDER BY 1, 2""",
    "SELECT folder, marker FROM album_marker JOIN album a ON a.id = album_id ORDER BY 1, 2",
    """SELECT folder, role, artist FROM album_credit JOIN album a ON a.id = album_id
    ORDER BY 1, 2, 3""",
    "SELECT folder, genre FROM album_genre JOIN album a ON a.id = album_id ORDER BY 1, 2",
    """SELECT folder, name FROM album a JOIN artist r ON r.id = folder_artist_id
    ORDER BY 1""",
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
            genres=[("Rock", "rock", "ROCK", "Jazz")[n % 4]],
            credits=[("artist", ("Björk", "BJÖRK", "björk", "a", "A")[n % 5])],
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
        if self.rnd.random() < 0.2:
            folder /= pick(FOLDERS)
        return folder / f"0{self.rnd.randint(1, 3)} s.flac"

    def folder(self) -> Path:
        """A folder with audio files in it or below it, relative to the library."""
        files = (p.relative_to(self.root) for p in self.root.rglob("*.flac"))
        folders = {above for file in files for above in file.parents} - {Path()}
        return self.rnd.choice(sorted(folders))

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


def content(db: Path, *only: Path) -> list[list[tuple]]:
    """What is recorded, or the part of it for the albums in the folders of only.

    The spelling of a name depends on the whole library, so a part is compared without
    regard to case.
    """
    rows = [query(db, sql) for sql in CONTENT]
    if not only:
        return rows
    return [
        sorted(tuple(map(fold, r)) for r in table if under(r[0], only)) for table in rows
    ]


def fold(value: object) -> str:
    return str(value).casefold()


def changed_library(root: Path, rnd: random.Random, db: Path) -> Library:
    """A library that has changed since it was scanned into db."""
    lib = Library(root, rnd)
    for _ in range(rnd.randint(4, 10)):
        lib.put(lib.place())
    scan(lib.root, db, read=read)
    for _ in range(rnd.randint(1, 3)):
        lib.change()
    lib.put(lib.place())
    return lib


@pytest.mark.parametrize("seed", range(60))
def test_scan_of_one_folder_equals_new_scan(tmp_path: Path, seed: int) -> None:
    db, fresh = tmp_path / "x.db", tmp_path / "fresh.db"
    lib = changed_library(tmp_path / "music", random.Random(seed), db)
    only = frozenset({lib.folder()})
    result = scan(None, db, read=read, allow_missing=True, only=only)
    scan(lib.root, fresh, read=read)
    assert content(db, *result.only) == content(fresh, *result.only)
    scan(None, db, read=read, allow_missing=True)
    assert content(db) == content(fresh)


@pytest.mark.parametrize("seed", range(60))
def test_scan_without_one_folder_equals_new_scan(tmp_path: Path, seed: int) -> None:
    db, fresh = tmp_path / "x.db", tmp_path / "fresh.db"
    lib = changed_library(tmp_path / "music", random.Random(seed), db)
    excluded = lib.folder()
    before = tracks(db)
    scan(None, db, read=read, allow_missing=True, exclude=frozenset({excluded}))
    scan(lib.root, fresh, read=read, exclude=frozenset({excluded}))
    kept = {t for t in before if under("/".join(t), [excluded])}
    assert tracks(db) == tracks(fresh) | kept
    scan(None, db, read=read, allow_missing=True)
    scan(lib.root, tmp_path / "all.db", read=read)
    assert content(db) == content(tmp_path / "all.db")


def tracks(db: Path) -> set[tuple]:
    sql = "SELECT folder, file FROM track t JOIN album a ON a.id = t.album_id"
    return set(query(db, sql))


@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.parametrize(
    ("above", "only", "widened"),
    [
        ("Band/Box", "Band/Box/CD 1", "Band/Box"),
        # The folder above may itself be one disc of several.
        ("Band/Box/CD 2", "Band/Box/CD 2/CD 1", "Band/Box"),
    ],
)
def test_only_below_a_folder_with_audio_files(
    tmp_path: Path, above: str, only: str, widened: str, recorded: bool
) -> None:
    src, db, fresh = tmp_path / "music", tmp_path / "x.db", tmp_path / "fresh.db"
    write(src / above / "01 Bonus.flac", b"Bonus|1")
    write(src / only / "01 Live.flac", b"Live|2")
    scan(src, fresh, read=read)
    if recorded:
        scan(src, db, read=read)
    result = scan(src, db, read=read, only=frozenset({Path(only)}))
    assert result.only == frozenset({Path(widened)})
    assert content(db) == content(fresh)


def test_excluded_disc_stays_in_its_album(tmp_path: Path) -> None:
    src, db = tmp_path / "music", tmp_path / "x.db"
    first = write(src / "Band/Box/Part A/01 x.flac", b"Live|1")
    write(src / "Band/Box/Part B/01 y.flac", b"Live|2")
    scan(src, db, read=read)
    exclude = frozenset({Path("Band/Box/Part B")})
    result = scan(None, db, read=read, exclude=exclude)
    assert [(a.folder, a.status) for a in result.albums] == [
        ("Band/Box/Part A", "new"),
        ("Band/Box", "merged"),
    ]
    assert tracks(db) == {
        ("Band/Box", "Part B/01 y.flac"),
        ("Band/Box/Part A", "01 x.flac"),
    }

    scan(None, db, read=read)
    first.unlink()
    result = scan(None, db, read=read, exclude=exclude)
    assert [(a.folder, a.status, a.counts()) for a in result.albums] == [
        ("Band/Box", "changed", "1 gone")
    ]
    assert tracks(db) == {("Band/Box", "Part B/01 y.flac")}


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


def as_read_by_an_older_threnody(db: Path) -> None:
    con = sqlite3.connect(db)
    con.execute("UPDATE track SET title = 'cut', reader = 0")
    con.execute("UPDATE album SET scanned = '2000-01-01'")
    con.commit()
    con.close()


def test_tracks_of_an_older_threnody_are_read_once_more(tmp_path: Path) -> None:
    src, db = tmp_path / "music", tmp_path / "x.db"
    write(src / "A/One/01 First.flac")
    write(src / "B/Two/01 Second.flac")
    scan(src, db, read=fake_read)
    as_read_by_an_older_threnody(db)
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

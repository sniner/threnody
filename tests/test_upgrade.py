"""Inventories that older versions of threnody have written.

The files in inventories/ are dumps of the library below, scanned by 0.1.0 before and
after it took disc folders for one album (format 1 and 2) and by 0.2.0 (format 3). The
names were listed in NFD, as macOS does on a network share.
"""

import os
import sqlite3
import unicodedata
from pathlib import Path
from typing import Literal

import pytest
from helpers import query, write
from test_rescan import CONTENT

from threnody.scan import scan
from threnody.tags import AudioFile, Stream, Tags

INVENTORIES = Path(__file__).parent / "inventories"
SCANNED = "2000-01-01"

# path -> album, artist and genre in the tags
LIBRARY = {
    "Björk/Björk – Début (1993) [ripped]/01 Crying.flac": "Début|Björk|Électro",
    "Björk/Björk – Début (1993) [ripped]/02 Más.flac": "Début|BJÖRK; Björk|électro",
    "Frédéric Chopin/Études [vinyl]/CD 1/01 Étude.flac": "|Frédéric Chopin|Classical",
    "Frédéric Chopin/Études [vinyl]/CD 2/01 Étude.flac": "|Frédéric Chopin|classical",
    "AC-DC/Live (1992)/01 Thunder.flac": "Live|AC/DC|Rock",
}


def build(root: Path, form: Literal["NFC", "NFD"]) -> Path:
    for n, (path, tags) in enumerate(LIBRARY.items(), 1):
        file = write(root / unicodedata.normalize(form, path), tags.encode())
        os.utime(file, ns=(n, n))
    return root


def read(path: Path) -> AudioFile:
    album, artists, genre = path.read_text().split("|")
    tags = Tags(
        title=path.stem[3:],
        album=album or None,
        genres=[genre],
        credits=[("artist", name) for name in artists.split("; ")],
    )
    return AudioFile(Stream("flac", 9.0, 900_000, 44100, 2, 16), tags)


def load(version: int, db: Path, source: Path) -> None:
    con = sqlite3.connect(db)
    con.executescript((INVENTORIES / f"format{version}.sql").read_text())
    con.execute("UPDATE meta SET value = ? WHERE key = 'source'", (str(source),))
    con.commit()
    con.close()


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("version", [1, 2, 3])
def test_upgrade_equals_new_scan(
    tmp_path: Path, version: int, form: Literal["NFC", "NFD"]
) -> None:
    src, db, fresh = build(tmp_path / "music", form), tmp_path / "x.db", tmp_path / "y.db"
    load(version, db, src)
    ids = query(db, "SELECT id FROM album WHERE folder LIKE 'AC-DC%'")
    result = scan(None, db, read=read)
    scan(src, fresh, read=read)
    for sql in (
        *CONTENT,
        "SELECT name, key FROM genre ORDER BY key",
        "SELECT key FROM artist ORDER BY key",
        "SELECT type, name, sql FROM sqlite_master WHERE type = 'view' ORDER BY name",
        "SELECT value FROM meta WHERE key = 'format'",
    ):
        assert query(db, sql) == query(fresh, sql)
    assert result.having("gone") == []
    assert query(db, "SELECT id FROM album WHERE folder LIKE 'AC-DC%'") == ids
    # Nothing has changed in the library, except that format 1 had two albums for the
    # two discs.
    days = query(
        db, "SELECT DISTINCT scanned FROM album WHERE folder NOT LIKE '%Chopin%'"
    )
    assert days == [(SCANNED,)]
    if version > 1:
        assert {a.status for a in result.albums} == {"unchanged"}


def test_same_library_on_two_systems(tmp_path: Path) -> None:
    db, reads = tmp_path / "x.db", []

    def counting(path: Path) -> AudioFile:
        reads.append(path)
        return read(path)

    scan(build(tmp_path / "linux", "NFC"), db, read=counting)
    assert len(reads) == len(LIBRARY)
    before = [query(db, sql) for sql in CONTENT]
    exclude = frozenset({Path(unicodedata.normalize("NFD", "Frédéric Chopin"))})
    for only in (frozenset(), frozenset({Path("Björk")})):
        result = scan(build(tmp_path / "mac", "NFD"), db, read=counting, only=only)
        assert {a.status for a in result.albums} == {"unchanged"}
    scan(None, db, read=counting, exclude=exclude)
    assert len(reads) == len(LIBRARY)
    assert [query(db, sql) for sql in CONTENT] == before


def test_names_are_recorded_once(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    scan(build(tmp_path / "music", "NFD"), db, read=read)
    sql = "SELECT name FROM {} ORDER BY id"
    artists = [name for (name,) in query(db, sql.format("artist"))]
    assert sorted(artists) == ["AC-DC", "AC/DC", "Björk", "Frédéric Chopin"]
    assert len(query(db, sql.format("genre"))) == 3
    assert query(db, "SELECT albums FROM artist_overview WHERE folder_artist = 'Björk'")
    # The result does not depend on which scan saw a name first.
    write(tmp_path / "music/BJÖRK/Post (1995)/01 Army.flac", "Post|björk|Rock".encode())
    scan(None, db, read=read)
    assert len(query(db, sql.format("artist"))) == len(artists)

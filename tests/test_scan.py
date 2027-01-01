"""Scans of a small library and what they record."""

import os
import sqlite3
from pathlib import Path

import pytest
from helpers import ALBUM, DISC, VARIOUS, counting, fake_read, query, write

from threnody.cli import main
from threnody.db import get_meta, open_db
from threnody.library import (
    find_audio_folders,
)
from threnody.report import verdict
from threnody.scan import Refusal, scan
from threnody.tags import AudioFile


def run(src: Path | None, db: Path, **kwargs: object):
    return scan(src, db, read=fake_read, jobs=2, **kwargs)  # type: ignore[arg-type]


def test_scan_records_albums_and_tracks(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    result = run(library, db, exclude=frozenset({Path("Incoming")}))
    assert [a.status for a in result.albums] == ["new", "new", "new"]
    assert verdict(result).startswith("3 albums with 4 tracks recorded; 3 new")
    rows = query(
        db,
        "SELECT folder_artist, title, year, genres, composers, tracks, formats, "
        "lossless, markers FROM album_overview ORDER BY folder",
    )
    assert rows[0] == (
        "Bush",
        "Disc 2",
        1999,
        "Live; Rock",
        None,
        1,
        "mp3",
        0,
        "found",
    )
    assert rows[1] == (
        "Johann Sebastian Bach",
        "Brandenburgische Konzerte",
        1982,
        "Classical",
        "J. S. Bach",
        2,
        "flac",
        1,
        "owned ripped",
    )
    assert rows[2][:2] == ("Various", "Forum West")
    assert query(db, "SELECT genre, albums FROM genre_overview") == [
        ("Live", 2),
        ("Rock", 2),
        ("Classical", 1),
    ]
    assert query(db, "SELECT number, title FROM track WHERE album_tag LIKE 'Brand%'") == [
        (1, "Allegro"),
        (2, "Andante"),
    ]
    con = sqlite3.connect(db)
    assert get_meta(con, "source") == str(library)
    assert get_meta(con, "exclude") == '["Incoming"]'
    con.close()


def test_rescan_reads_only_changes(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    run(library, db, exclude=frozenset({Path("Incoming")}))
    reads: list[str] = []
    result = scan(None, db, read=counting(reads))
    assert reads == []
    assert all(a.status == "unchanged" for a in result.albums)

    changed = library / ALBUM / "02 Andante.flac"
    changed.write_bytes(b"B" * 100)
    os.utime(changed, ns=(1, 1))
    write(library / ALBUM / "03 Presto.flac", b"p" * 100)
    (library / DISC / "01 Warm Machine.mp3").unlink()
    write(library / DISC / "01 Warm Machine.flac", b"w" * 100)
    result = scan(None, db, read=counting(reads))
    assert sorted(reads) == ["01 Warm Machine.flac", "02 Andante.flac", "03 Presto.flac"]
    by_folder = {a.folder: a for a in result.albums}
    assert by_folder[ALBUM.as_posix()].status == "changed"
    assert by_folder[ALBUM.as_posix()].counts() == "1 new, 1 changed"
    assert by_folder[DISC.as_posix()].counts() == "1 new, 1 gone"
    assert by_folder[VARIOUS.as_posix()].status == "unchanged"
    assert query(db, "SELECT file FROM track ORDER BY file") == [
        ("01 Allegro.flac",),
        ("01 Intro.flac",),
        ("01 Warm Machine.flac",),
        ("02 Andante.flac",),
        ("03 Presto.flac",),
    ]


def test_gone_albums_are_removed_within_limits(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    run(library, db, exclude=frozenset({Path("Incoming")}))
    for p in (library / VARIOUS).iterdir():
        p.unlink()
    (library / VARIOUS).rmdir()
    result = scan(None, db, read=fake_read)
    assert [a.folder for a in result.having("gone")] == [VARIOUS.as_posix()]
    assert query(db, "SELECT COUNT(*) FROM album") == [(2,)]
    assert query(db, "SELECT name FROM artist WHERE name = 'Various'") == []

    empty = tmp_path / "empty"
    (empty / "Incoming").mkdir(parents=True)
    with pytest.raises(Refusal, match="2 of 2 recorded albums are gone"):
        scan(empty, db, read=fake_read)
    assert query(db, "SELECT COUNT(*) FROM album") == [(2,)]
    scan(empty, db, read=fake_read, allow_missing=True)
    assert query(db, "SELECT COUNT(*) FROM album, artist, genre") == [(0,)]


def test_dry_run_writes_nothing(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    result = run(library, db, dry_run=True)
    assert len(result.having("new")) == 4
    assert not db.exists()
    run(library, db)
    write(library / ALBUM / "03 Presto.flac", b"p" * 100)
    result = run(library, db, dry_run=True)
    assert len(result.having("changed")) == 1
    assert query(db, "SELECT COUNT(*) FROM track") == [(5,)]


def test_unreadable_file_is_recorded_with_error(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    write(library / VARIOUS / "02 Broken.flac", b"bad")
    result = run(library, db)
    assert [a.folder for a in result.errors] == [VARIOUS.as_posix()]
    assert verdict(result).endswith("1 with errors, see the warnings above")
    assert query(db, "SELECT format, error FROM track WHERE file = '02 Broken.flac'") == [
        ("flac", "broken")
    ]
    # Fixed on the server without a change of size or time: read again anyway.
    st = (library / VARIOUS / "02 Broken.flac").stat()
    write(library / VARIOUS / "02 Broken.flac", b"god")
    os.utime(library / VARIOUS / "02 Broken.flac", ns=(st.st_atime_ns, st.st_mtime_ns))
    result = run(library, db)
    assert result.errors == []
    assert query(db, "SELECT title, error FROM track WHERE file = '02 Broken.flac'") == [
        ("Broken", None)
    ]


def test_refusals(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    with pytest.raises(Refusal, match="no source yet"):
        run(None, db)
    with pytest.raises(Refusal, match="no such directory"):
        run(tmp_path / "nowhere", db)
    with pytest.raises(Refusal, match="--exclude Nope: no such folder"):
        run(library, db, exclude=frozenset({Path("Nope")}))
    with pytest.raises(Refusal, match="its directory does not exist"):
        run(library, tmp_path / "no" / "music.db")
    (tmp_path / "text.db").write_text("not a database")
    with pytest.raises(Refusal, match="cannot use it as a threnody database"):
        run(library, tmp_path / "text.db")


def test_open_db_rejects_newer_format(tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    con = open_db(db)
    con.execute("UPDATE meta SET value = '99' WHERE key = 'format'")
    con.commit()
    con.close()
    with pytest.raises(Exception, match="newer threnody"):
        open_db(db)


def test_unreadable_folder_keeps_its_albums(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    run(library, db, exclude=frozenset({Path("Incoming")}))
    locked = library / "Various"
    locked.chmod(0)
    try:
        found = find_audio_folders(library)
        assert VARIOUS not in found.folders
        assert list(found.unreadable) == [Path("Various")]
        result = scan(None, db, read=fake_read)
    finally:
        locked.chmod(0o755)
    assert result.having("gone") == []
    assert [a.folder for a in result.having("error")] == ["Various"]
    assert query(db, "SELECT COUNT(*) FROM album") == [(3,)]


def test_scan_only_below_given_folders(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    run(library, db, exclude=frozenset({Path("Incoming")}))
    scanned = query(db, "SELECT value FROM meta WHERE key = 'scanned'")
    other = ALBUM.parent / "Johann Sebastian Bach – Goldberg-Variationen (1981) [ripped]"
    write(library / other / "01 Aria.flac", b"g" * 100)
    for p in (library / VARIOUS).iterdir():
        p.unlink()
    (library / VARIOUS).rmdir()
    reads: list[str] = []
    result = scan(None, db, read=counting(reads), only=frozenset({ALBUM.parent}))
    assert reads == ["01 Aria.flac"]
    assert [a.folder for a in result.albums] == [ALBUM.as_posix(), other.as_posix()]
    assert verdict(result) == (
        "2 albums with 3 tracks recorded below Johann Sebastian Bach; "
        "1 new, 0 changed, 0 gone"
    )
    # Various is gone from the share, but outside the scan it stays recorded.
    assert query(db, "SELECT COUNT(*) FROM album") == [(4,)]
    assert query(db, "SELECT value FROM meta WHERE key = 'scanned'") == scanned
    # An absolute path inside the source counts as relative to it. A folder with
    # no albums left is refused like an empty share.
    only = frozenset({library / VARIOUS.parent})
    with pytest.raises(Refusal, match="1 of 1 recorded albums are gone"):
        scan(None, db, read=fake_read, only=only)
    result = scan(None, db, read=fake_read, only=only, allow_missing=True)
    assert [a.status for a in result.albums] == ["gone"]


def test_only_refusals(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    run(library, db, exclude=frozenset({Path("Incoming")}))
    with pytest.raises(Refusal, match="--only Nope: no such folder"):
        run(None, db, only=frozenset({Path("Nope")}))
    with pytest.raises(Refusal, match="inside Incoming, which is excluded"):
        run(None, db, only=frozenset({Path("Incoming/New Band - Demo")}))
    with pytest.raises(Refusal, match="not a folder of"):
        run(None, db, only=frozenset({tmp_path}))


def test_renamed_folder_keeps_its_album(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    run(library, db, exclude=frozenset({Path("Incoming")}))
    (album_id,) = query(db, f"SELECT id FROM album WHERE folder = '{ALBUM.as_posix()}'")
    renamed = ALBUM.parent / f"{ALBUM.name} [vinyl]"
    (library / ALBUM).rename(library / renamed)
    changed = library / renamed / "02 Andante.flac"
    changed.write_bytes(b"B" * 100)
    os.utime(changed, ns=(1, 1))
    reads: list[str] = []
    result = scan(None, db, read=counting(reads))
    assert reads == ["02 Andante.flac"]
    assert [a.folder for a in result.having("renamed")] == [renamed.as_posix()]
    assert result.having("gone") == []
    assert verdict(result).endswith("0 new, 0 changed, 1 renamed, 0 gone")
    assert query(db, f"SELECT id FROM album WHERE folder = '{renamed.as_posix()}'") == [
        album_id
    ]
    assert query(
        db, "SELECT markers FROM album_overview WHERE folder LIKE '%vinyl%'"
    ) == [("owned ripped vinyl",)]


def test_renames_do_not_count_as_gone(tmp_path: Path) -> None:
    src = tmp_path / "music"
    names = [f"Band {n}/Band {n} – Album (1990)" for n in range(5)]
    for name in names:
        write(src / name / f"01 Song {name[:6]}.flac", name.encode())
    db = tmp_path / "music.db"
    run(src, db)
    for name in names:
        (src / name).rename(src / f"{name} [found]")
    reads: list[str] = []
    result = scan(None, db, read=counting(reads))
    assert reads == []
    assert len(result.having("renamed")) == 5
    assert query(db, "SELECT COUNT(*) FROM album WHERE folder LIKE '%[found]'") == [(5,)]


def tagged_reader(album: str, reads: list[str] | None = None, mbid: str | None = None):
    """fake_read, but every file carries the given album tag; a file holding
    "other" gets the album tag "Other"."""

    def read(path: Path) -> AudioFile:
        if reads is not None:
            reads.append(path.name)
        audio = fake_read(path)
        audio.tags.album = "Other" if path.read_bytes() == b"other" else album
        audio.tags.musicbrainz_album_id = mbid
        return audio

    return read


LIVE = Path("Band/Band – Live (1990) [ripped] [owned]")


def test_disc_folders_are_one_album(tmp_path: Path) -> None:
    src = tmp_path / "music"
    write(src / LIVE / "CD 1" / "01 Intro.flac", b"a" * 10)
    write(src / LIVE / "CD 2" / "01 Encore.flac", b"b" * 10)
    db = tmp_path / "music.db"
    result = run(src, db)
    assert [(a.folder, a.status) for a in result.albums] == [(LIVE.as_posix(), "new")]
    assert verdict(result).startswith("1 album with 2 tracks recorded; 1 new")
    assert query(db, "SELECT file FROM track ORDER BY file") == [
        ("CD 1/01 Intro.flac",),
        ("CD 2/01 Encore.flac",),
    ]
    assert query(db, "SELECT year, markers FROM album_overview") == [
        (1990, "owned ripped")
    ]
    reads: list[str] = []
    result = scan(None, db, read=counting(reads))
    assert reads == []
    assert [a.status for a in result.albums] == ["unchanged"]


def test_discs_merge_and_split_without_reading_again(tmp_path: Path) -> None:
    src = tmp_path / "music"
    box = Path("Band/Band – Anthology")
    write(src / box / "Anthology – Disc A" / "01 Early.flac", b"a" * 10)
    db = tmp_path / "music.db"
    scan(src, db, read=tagged_reader("Anthology"))
    (track_id,) = query(db, "SELECT id FROM track")
    assert query(db, "SELECT folder FROM album") == [
        ((box / "Anthology – Disc A").as_posix(),)
    ]

    # A second disc with the same album tag: both become one album. The track
    # recorded before is moved, not read again, and as all recorded tracks come
    # from one album, that album's row is kept for it.
    write(src / box / "Anthology – Disc B" / "01 Late.flac", b"b" * 10)
    reads: list[str] = []
    result = scan(None, db, read=tagged_reader("Anthology", reads))
    assert reads == ["01 Late.flac"]
    assert [(a.folder, a.status, a.counts()) for a in result.albums] == [
        (box.as_posix(), "renamed", "1 new")
    ]
    assert query(db, "SELECT folder FROM album") == [(box.as_posix(),)]
    assert query(db, "SELECT id, file FROM track WHERE file LIKE '%Early%'") == [
        (track_id[0], "Anthology – Disc A/01 Early.flac")
    ]

    # Disc B retagged as another album: the discs are albums of their own again.
    retagged = src / box / "Anthology – Disc B" / "01 Late.flac"
    retagged.write_bytes(b"other")
    os.utime(retagged, ns=(1, 1))
    result = scan(None, db, read=tagged_reader("Anthology"))
    assert sorted(a.folder for a in result.having("new")) == [
        (box / "Anthology – Disc A").as_posix(),
        (box / "Anthology – Disc B").as_posix(),
    ]
    assert query(db, "SELECT COUNT(*) FROM album") == [(2,)]
    assert query(db, f"SELECT file FROM track WHERE id = {track_id[0]}") == [
        ("01 Early.flac",)
    ]


def test_box_of_albums_stays_apart(tmp_path: Path) -> None:
    src = tmp_path / "music"
    write(src / "Band/Band – Box [found]/First (1970)" / "01 A.flac", b"a" * 10)
    write(src / "Band/Band – Box [found]/Second (1971)" / "01 B.flac", b"b" * 10)
    db = tmp_path / "music.db"
    result = run(src, db)
    assert len(result.having("new")) == 2
    assert query(db, "SELECT title, year, markers FROM album_overview ORDER BY year") == [
        ("First", 1970, "found"),
        ("Second", 1971, "found"),
    ]


def test_renamed_disc_album_keeps_its_row(tmp_path: Path) -> None:
    src = tmp_path / "music"
    write(src / LIVE / "CD 1" / "01 Intro.flac", b"a" * 10)
    write(src / LIVE / "CD 2" / "01 Encore.flac", b"b" * 10)
    db = tmp_path / "music.db"
    run(src, db)
    (album_id,) = query(db, "SELECT id FROM album")
    vinyl = LIVE.parent / f"{LIVE.name} [vinyl]"
    (src / LIVE).rename(src / vinyl)
    reads: list[str] = []
    result = scan(None, db, read=counting(reads))
    assert reads == []
    assert [(a.status, a.renamed_from) for a in result.albums] == [
        ("renamed", LIVE.as_posix())
    ]
    assert query(db, "SELECT id, markers FROM album_overview") == [
        (album_id[0], "owned ripped vinyl")
    ]


def test_only_on_a_disc_folder_scans_the_album(tmp_path: Path) -> None:
    src = tmp_path / "music"
    write(src / LIVE / "CD 1" / "01 Intro.flac", b"a" * 10)
    db = tmp_path / "music.db"
    run(src, db)
    write(src / LIVE / "CD 2" / "01 Encore.flac", b"b" * 10)
    result = run(None, db, only=frozenset({LIVE / "CD 1"}))
    assert result.only == frozenset({LIVE})
    assert [(a.folder, a.status, a.counts()) for a in result.albums] == [
        (LIVE.as_posix(), "changed", "1 new")
    ]


def test_discs_recorded_apart_are_merged(tmp_path: Path) -> None:
    src = tmp_path / "music"
    box = Path("Band/Band – Anthology")
    for disc in ("Disc A", "Disc B"):
        write(src / box / f"Anthology – {disc}" / f"01 {disc}.flac", disc.encode())
    db = tmp_path / "music.db"
    # Recorded with different album tags, as two albums.
    base = tagged_reader("Anthology")

    def apart(path: Path) -> AudioFile:
        audio = base(path)
        audio.tags.album = path.parent.name
        return audio

    scan(src, db, read=apart)
    assert query(db, "SELECT COUNT(*) FROM album") == [(2,)]
    # Retagged with one album name, which the inventory learns from the files.
    for disc in ("Disc A", "Disc B"):
        f = src / box / f"Anthology – {disc}" / f"01 {disc}.flac"
        os.utime(f, ns=(1, 1))
    result = scan(None, db, read=tagged_reader("Anthology"))
    assert [(a.folder, a.status) for a in result.albums] == [
        (box.as_posix(), "new"),
        ((box / "Anthology – Disc A").as_posix(), "merged"),
        ((box / "Anthology – Disc B").as_posix(), "merged"),
    ]
    assert result.albums[0].sources == [
        (box / "Anthology – Disc A").as_posix(),
        (box / "Anthology – Disc B").as_posix(),
    ]
    assert verdict(result).startswith("1 album with 2 tracks recorded; 1 new")
    assert query(db, "SELECT folder, tracks FROM album_overview") == [(box.as_posix(), 2)]


def test_scan_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    audio, db = Path(__file__).parent / "audio", tmp_path / "x.db"
    album = tmp_path / "music/Band/Album"
    write(album / "01 A.flac", (audio / "flac.flac").read_bytes())
    args = ["--db", str(db), "scan", str(tmp_path / "music")]
    assert main([*args, "-n"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(
        "dry run, nothing written: 1 album with 1 track recorded; 1 new"
    )
    assert not db.exists()
    assert main(args) == 0
    assert capsys.readouterr().out.endswith(f"0 gone; inventory in {db}\n")
    write(album / "02 B.flac", b"bad")
    assert main(["--db", str(db), "scan"]) == 1
    assert "1 changed, 0 gone; 1 with errors" in capsys.readouterr().out
    assert main(["--db", str(db), "scan", str(tmp_path / "nowhere")]) == 2

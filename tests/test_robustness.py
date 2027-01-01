"""Folder names as typed, damaged files, unusable databases, interrupted scans."""

import functools
import logging
import os
import signal
import sqlite3
import struct
import threading
import time
import unicodedata
from pathlib import Path

import mutagen.id3
import mutagen.mp4
import pytest
from helpers import fake_read, query, write
from mutagen._vorbis import VCommentDict

import threnody
from threnody.cli import main
from threnody.library import LibraryError, find_audio_folders, listed_folder, resolve_only
from threnody.scan import Refusal, scan
from threnody.tags import AudioFile, TagError, read_audio, tags_of

HARVEST = Path("Neil Young/Harvest (1972)")


@pytest.fixture
def src(tmp_path: Path) -> Path:
    write(tmp_path / "music" / HARVEST / "01 Out.flac")
    write(tmp_path / "music" / "Incoming/Demo/01 New.flac")
    return tmp_path / "music"


def albums(db: Path) -> list[str]:
    return [f for (f,) in query(db, "SELECT folder FROM album ORDER BY folder")]


def test_public_interface() -> None:
    assert all(hasattr(threnody, name) for name in threnody.__all__)
    assert (Path(threnody.__file__).parent / "py.typed").is_file()


def test_only_finds_the_folder_in_another_unicode_form(tmp_path: Path) -> None:
    listed = unicodedata.normalize("NFD", "Björk")
    typed = unicodedata.normalize("NFC", "Björk")
    src, db = tmp_path / "music", tmp_path / "x.db"
    write(src / listed / "Debut (1993)" / "01 A.flac")
    scan(src, db, read=fake_read)
    result = scan(None, db, read=fake_read, only=frozenset({Path(typed)}))
    assert [a.status for a in result.albums] == ["unchanged"]
    assert len(albums(db)) == 1
    result = scan(None, db, read=fake_read, exclude=frozenset({Path(typed)}))
    assert result.albums == []


def test_folder_in_another_case(src: Path, tmp_path: Path) -> None:
    typed = Path("neil young")
    if not (src / typed).exists():
        with pytest.raises(LibraryError, match="no such folder"):
            listed_folder(src, typed)
        return
    db = tmp_path / "x.db"
    scan(src, db, read=fake_read)
    scan(None, db, read=fake_read, only=frozenset({typed}))
    assert albums(db) == ["Incoming/Demo", HARVEST.as_posix()]


def test_folders_outside_the_library_are_refused(src: Path) -> None:
    write(src.parent / "other/X/01 Z.flac")
    with pytest.raises(LibraryError, match=r"without '\.\.'"):
        resolve_only(src, [Path("../other")])
    with pytest.raises(LibraryError, match="not a folder of"):
        resolve_only(src, [src.parent / "other"])
    with pytest.raises(LibraryError, match="the whole library"):
        resolve_only(src, [src])


def test_absolute_exclude(src: Path, tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    scan(src, db, read=fake_read, exclude=frozenset({src / "Incoming"}))
    assert albums(db) == [HARVEST.as_posix()]
    assert query(db, "SELECT value FROM meta WHERE key = 'exclude'") == [
        ('["Incoming"]',)
    ]


def test_relative_source_is_saved_absolute(
    src: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    scan(Path("music"), tmp_path / "x.db", read=fake_read)
    monkeypatch.chdir(src)
    result = scan(None, tmp_path / "x.db", read=fake_read)
    assert {a.status for a in result.albums} == {"unchanged"}


def test_refused_first_scan_creates_no_database(src: Path, tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    with pytest.raises(Refusal):
        scan(tmp_path / "nowhere", db)
    with pytest.raises(Refusal):
        scan(src, db, only=frozenset({Path("Nope")}))
    assert not db.exists()


def test_unusable_databases(src: Path, tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    with pytest.raises(Refusal, match="unable to open"):
        scan(src, tmp_path, read=fake_read)
    scan(src, db, read=fake_read)
    write(src / "New/Album/01 A.flac")
    db.chmod(0o444)
    if not os.access(db, os.W_OK):
        with pytest.raises(Refusal, match="readonly.*nothing was written"):
            scan(None, db, read=fake_read)
    result = scan(None, db, read=fake_read, dry_run=True)
    assert [a.folder for a in result.having("new")] == ["New/Album"]
    db.chmod(0o644)
    assert "New/Album" not in albums(db)


def test_locked_database_is_noticed_before_reading(
    src: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "x.db"
    scan(src, db, read=fake_read)
    write(src / "New/Album/01 A.flac")
    connect = sqlite3.connect
    other = connect(db, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    monkeypatch.setattr(sqlite3, "connect", lambda p: connect(p, timeout=0.05))
    reads: list[Path] = []

    def read(path: Path) -> AudioFile:
        reads.append(path)
        return fake_read(path)

    with pytest.raises(Refusal, match="locked; nothing was written"):
        scan(None, db, read=read)
    other.close()
    assert reads == []


def test_values_of_tags() -> None:
    comments = VCommentDict()
    comments["title"] = ["I. Moderato; Allegro"]
    comments["album"] = ["Songs; Dances"]
    comments["album artist"] = ["One; Two"]
    comments["year"] = ["1972"]
    comments["tracknumber"] = ["20240101202401012024"]
    tags = tags_of(comments)
    assert (tags.title, tags.album) == ("I. Moderato; Allegro", "Songs; Dances")
    assert tags.credits == [("album_artist", "One"), ("album_artist", "Two")]
    assert (tags.date, tags.number) == ("1972", None)
    comments["albumartist"] = ["Three"]
    comments["date"] = ["1971"]
    assert tags_of(comments).credits == [("album_artist", "Three")]
    assert tags_of(comments).date == "1971"

    atoms = mutagen.mp4.MP4Tags()
    atoms["----:com.apple.iTunes:ALBUM ARTIST"] = [b"One"]
    assert tags_of(atoms).credits == [("album_artist", "One")]
    frames = mutagen.id3.ID3()
    frames.add(mutagen.id3.TXXX(encoding=3, desc="ALBUM ARTIST", text=["One"]))
    frames.add(mutagen.id3.TIT2(encoding=3, text=["x\udcff"]))
    assert tags_of(frames).credits == [("album_artist", "One")]
    assert tags_of(frames).title == "x?"


def dsf(channels: int = 2, rate: int = 2822400, offset: int = 0) -> bytes:
    data = b"\x55" * 8192
    size = 28 + 52 + 12 + len(data)
    fmt = (52, 1, 0, 2, channels, rate, 1, 32768, 4096, 0)
    return (
        b"DSD "
        + struct.pack("<QQQ", 28, size, offset)
        + b"fmt "
        + struct.pack("<QIIIIIIQII", *fmt)
        + b"data"
        + struct.pack("<Q", 12 + len(data))
        + data
    )


def test_damaged_files_do_not_end_the_scan(src: Path, tmp_path: Path) -> None:
    good = write(src / "A/B/01 good.dsf", dsf())
    assert read_audio(good).stream.format == "dsd"
    # mutagen raises ZeroDivisionError and ValueError for these.
    zero = write(src / "A/B/02 zero.dsf", dsf(rate=0))
    far = write(src / "A/B/03 far.DSF", dsf(offset=2**64 - 1))
    for path in (zero, far):
        with pytest.raises(TagError, match="damaged"):
            read_audio(path)
    db = tmp_path / "x.db"
    result = scan(src, db, exclude=frozenset({Path("Incoming"), Path("Neil Young")}))
    assert len(result.errors[0].errors) == 2
    assert query(db, "SELECT format, error IS NULL FROM track ORDER BY file") == [
        ("dsd", 1),
        ("dsf", 0),
        ("dsf", 0),
    ]


def test_names_that_are_not_utf8(src: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Not every file system takes such names, so a tilde stands for a bad byte.
    monkeypatch.setattr("threnody.library.is_text", lambda name: "~" not in name)
    write(src / "notes ~.txt")
    write(src / "01 ~.flac")
    write(src / "Neil Young/scan ~.jpg")
    write(src / "A/B/01 ~.flac")
    write(src / "A/B/CD 1/01 A.flac")
    write(src / "A/C ~/01 A.flac")
    found = find_audio_folders(src)
    assert list(found.folders) == [Path("Incoming/Demo"), HARVEST]
    assert list(found.unreadable) == [Path("A/C ~"), Path("A/B")]
    assert all("UTF-8" in reason for reason in found.unreadable.values())


def test_name_that_is_not_utf8_on_disk(src: Path) -> None:
    try:
        write(src / "A/B" / os.fsdecode(b"01 \xff.flac"))
    except OSError:
        pytest.skip("this file system only takes UTF-8 names")
    assert "UTF-8" in find_audio_folders(src).unreadable[Path("A/B")]


def test_names_beginning_with_dots(src: Path) -> None:
    write(src / "Metallica/...And Justice for All (1988)/01 Blackened.flac")
    write(src / ".Trash/Old/01 A.flac")
    found = find_audio_folders(src).folders
    assert Path("Metallica/...And Justice for All (1988)") in found
    assert len(found) == 3


def test_file_that_cannot_be_accessed(src: Path, tmp_path: Path) -> None:
    db, album = tmp_path / "x.db", src / HARVEST
    write(album / "02 Alabama.flac")
    (album / "03 Gone.flac").symlink_to(tmp_path / "nowhere")
    result = scan(src, db, read=fake_read)
    assert [a.errors for a in result.errors] == [
        ["03 Gone.flac: cannot read this file: No such file or directory"]
    ]
    assert result.tracks == 3
    assert files(db, HARVEST) == ["01 Out.flac", "02 Alabama.flac"]
    # A file that was recorded stays so, and the rest of the album is updated.
    (album / "01 Out.flac").unlink()
    (album / "01 Out.flac").symlink_to(tmp_path / "nowhere")
    write(album / "04 Words.flac")
    result = scan(None, db, read=fake_read)
    assert [(a.status, a.counts()) for a in result.errors] == [("changed", "1 new")]
    assert files(db, HARVEST) == ["01 Out.flac", "02 Alabama.flac", "04 Words.flac"]


def files(db: Path, album: Path) -> list[str]:
    sql = "SELECT folder, file FROM track t JOIN album a ON a.id = t.album_id ORDER BY 2"
    return [file for folder, file in query(db, sql) if folder == album.as_posix()]


def test_folder_whose_files_cannot_be_accessed(src: Path, tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    scan(src, db, read=fake_read)
    (src / HARVEST / "01 Out.flac").unlink()
    (src / HARVEST / "01 Out.flac").symlink_to(tmp_path / "nowhere")
    (src / "A/B").mkdir(parents=True)
    (src / "A/B/01 A.flac").symlink_to(tmp_path / "nowhere")
    result = scan(None, db, read=fake_read)
    assert [a.folder for a in result.having("error")] == ["A/B", HARVEST.as_posix()]
    assert albums(db) == ["Incoming/Demo", HARVEST.as_posix()]


def test_file_that_stays_unreadable_is_no_change(src: Path, tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    write(src / HARVEST / "02 Bad.flac", b"bad")
    scan(src, db, read=fake_read)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE album SET scanned = '2000-01-01'")
    con.close()
    result = scan(None, db, read=fake_read)
    assert {a.status for a in result.albums} == {"unchanged"}
    assert len(result.errors) == 1
    assert query(db, "SELECT DISTINCT scanned FROM album") == [("2000-01-01",)]


def test_only_with_another_source(src: Path, tmp_path: Path) -> None:
    db, only = tmp_path / "x.db", frozenset({Path("Harvest (1972)")})
    scan(src, db, read=fake_read)
    with pytest.raises(Refusal, match="--only"):
        scan(src / "Neil Young", db, read=fake_read, only=only)
    # The same library can be mounted elsewhere on another computer.
    moved = src.rename(tmp_path / "mounted")
    result = scan(moved, db, read=fake_read, only=frozenset({HARVEST}))
    assert [a.status for a in result.albums] == ["unchanged"]
    assert query(db, "SELECT value FROM meta WHERE key = 'source'") == [(str(src),)]


def test_source_with_two_dots(
    src: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, real = tmp_path / "x.db", src.resolve()
    monkeypatch.chdir(src / "Neil Young")
    scan(Path(".."), db, read=fake_read)
    assert query(db, "SELECT value FROM meta WHERE key = 'source'") == [(str(real),)]
    result = scan(None, db, read=fake_read, only=frozenset({real / "Neil Young"}))
    assert [a.status for a in result.albums] == ["unchanged"]


def test_only_with_a_folder_inside_another(src: Path) -> None:
    only = [Path("Neil Young"), HARVEST, Path("Incoming")]
    assert resolve_only(src, only) == {Path("Neil Young"), Path("Incoming")}


@pytest.mark.parametrize("value", ["Incoming", '"Incoming"', "[1]", "{}"])
def test_damaged_exclude_setting(src: Path, tmp_path: Path, value: str) -> None:
    db = tmp_path / "x.db"
    scan(src, db, read=fake_read)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE meta SET value = ? WHERE key = 'exclude'", (value,))
    con.close()
    with pytest.raises(Refusal, match="meta.exclude.*JSON list"):
        scan(None, db, read=fake_read)


def test_find_with_an_unusable_database(
    src: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = tmp_path / "x.db"
    scan(src, db, read=fake_read)
    find = ["--db", str(db), "find", "harvest"]
    connect = sqlite3.connect
    other = connect(db, isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    monkeypatch.setattr(
        sqlite3, "connect", lambda p, uri=False: connect(p, timeout=0.05, uri=uri)
    )
    assert main(find) == 2
    assert "another program is writing" in caplog.messages[-1]
    other.close()
    assert main(find) == 0
    db.chmod(0)
    if not os.access(db, os.R_OK):
        assert main(find) == 2
        assert "cannot open it" in caplog.messages[-1]
    db.chmod(0o644)


@pytest.mark.parametrize("jobs", ["0", "-3", "x"])
def test_jobs_has_to_be_a_positive_number(jobs: str) -> None:
    with pytest.raises(SystemExit) as e:
        main(["scan", "-j", jobs])
    assert e.value.code == 2


def test_what_is_not_recorded_is_mentioned(
    src: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(src / "00 Loose.flac")
    write(src / "A/B/01 A.wv")
    write(src / "A/B/02 B.WV")
    write(src / "A/B/cover.jpg")
    write(tmp_path / "ext/01 L.flac")
    (src / "A/Linked").symlink_to(tmp_path / "ext")
    with caplog.at_level(logging.INFO):
        scan(src, tmp_path / "x.db", read=fake_read)
    assert caplog.messages[-1] == (
        "not recorded: 1 audio file outside any folder; 2 audio files of formats "
        "threnody does not read (.wv); links to folders (A/Linked)"
    )


def test_interrupted_scan_stops_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for n in range(100):
        write(tmp_path / "music" / f"A/B{n}" / "01 A.flac")
    reads: list[Path] = []

    def slow(path: Path) -> AudioFile:
        reads.append(path)
        time.sleep(0.05)
        return fake_read(path)

    monkeypatch.setattr("threnody.cli.scan", functools.partial(scan, read=slow))
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    timer = threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGINT))
    timer.start()
    try:
        db = str(tmp_path / "x.db")
        assert main(["--db", db, "scan", str(tmp_path / "music")]) == 130
    finally:
        timer.cancel()
        signal.signal(signal.SIGINT, previous)
    assert len(reads) < 60
    assert caplog.messages[-1] == "interrupted, nothing was written"
    assert albums(tmp_path / "x.db") == []

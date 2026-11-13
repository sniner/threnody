import os
import sqlite3
from pathlib import Path

import mutagen.id3
import mutagen.mp4
import pytest
from mutagen._vorbis import VCommentDict

from threnody.cli import main
from threnody.db import get_meta, open_db, open_readonly
from threnody.library import (
    FolderTags,
    find_audio_folders,
    group_albums,
    parse_folder,
    parse_path,
)
from threnody.lookup import find
from threnody.scan import Refusal, scan, verdict
from threnody.tags import AudioFile, Stream, TagError, Tags, tags_of

ALBUM = Path(
    "Johann Sebastian Bach/Johann Sebastian Bach – Brandenburgische Konzerte (1982) [ripped] [owned]"
)
DISC = Path(
    "Bush/Bush – The Science of Things/Bush - The Science of Things – Disc 2 (1999) [found]"
)
VARIOUS = Path("Various/Forum West (1967) [ripped]")


def write(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def fake_read(path: Path) -> AudioFile:
    """Tags derived from the file name: "<n> <title>.<suffix>" with the album
    folder's name as album; a file holding "bad" cannot be read."""
    if path.read_bytes() == b"bad":
        raise TagError("broken")
    number, _, title = path.stem.partition(" ")
    folder = parse_folder(path.parent.name)
    fmt = "flac" if path.suffix == ".flac" else "mp3"
    return AudioFile(
        Stream(fmt, 200.0, 900_000, 44100, 2, 16 if fmt == "flac" else None),
        Tags(
            title=title,
            album=folder.title,
            date=str(folder.year) if folder.year else None,
            number=int(number),
            genres=["Classical"] if "Bach" in str(path) else ["Rock", "Live"],
            credits=[("artist", path.parts[-3]), ("composer", "J. S. Bach")]
            if "Bach" in str(path)
            else [("artist", path.parts[-3])],
        ),
    )


@pytest.fixture
def library(tmp_path: Path) -> Path:
    src = tmp_path / "music"
    write(src / ALBUM / "01 Allegro.flac", b"a" * 100)
    write(src / ALBUM / "02 Andante.flac", b"b" * 100)
    write(src / ALBUM / "cover.jpg")
    write(src / ALBUM / ".DS_Store")
    write(src / DISC / "01 Warm Machine.mp3", b"c" * 100)
    write(src / VARIOUS / "01 Intro.flac", b"d" * 100)
    write(src / "@eaDir" / "Junk" / "01 x.flac")
    write(src / "Incoming" / "New Band - Demo" / "01 y.flac")
    return src


def run(src: Path | None, db: Path, **kwargs: object):
    return scan(src, db, read=fake_read, jobs=2, **kwargs)  # type: ignore[arg-type]


def query(db: Path, sql: str) -> list[tuple]:
    con = sqlite3.connect(db)
    try:
        return [tuple(r) for r in con.execute(sql)]
    finally:
        con.close()


def test_find_audio_folders(library: Path) -> None:
    found = find_audio_folders(library, frozenset({Path("Incoming")}))
    assert list(found.folders) == [DISC, ALBUM, VARIOUS]
    assert found.folders[ALBUM] == ["01 Allegro.flac", "02 Andante.flac"]
    assert list(find_audio_folders(library).folders) == [
        DISC,
        Path("Incoming/New Band - Demo"),
        ALBUM,
        VARIOUS,
    ]


def test_parse_folder() -> None:
    info = parse_folder(
        "AC-DC – Back in Black (2003-02-18) [ripped] [accurate] [owned] "
        "{musicbrainz-83ff6988-2f79-40b9-82d5-437f2a5da5f3}"
    )
    assert info.title == "Back in Black"
    assert info.year == 2003
    assert info.markers == ("ripped", "accurate", "owned")
    assert info.musicbrainz_id == "83ff6988-2f79-40b9-82d5-437f2a5da5f3"
    info = parse_folder("Bloodhound Gang (1999) - Hooray for Boobies [found]")
    assert (info.title, info.year) == ("Bloodhound Gang - Hooray for Boobies", 1999)
    info = parse_folder("1973 - Clannad")
    assert (info.title, info.year) == ("Clannad", 1973)
    info = parse_folder("Buffy the Vampire Slayer")
    assert (info.title, info.year, info.markers) == ("Buffy the Vampire Slayer", None, ())
    info = parse_folder("The Rolling Stones – Aftermath (1996) [hires][found][UK]")
    assert info.markers == ("hires", "found", "UK")
    assert info.title == "Aftermath"


def test_vorbis_tags() -> None:
    comments = VCommentDict()
    comments["title"] = ["Allegro"]
    comments["album"] = ["Brandenburgische Konzerte"]
    comments["date"] = ["1982"]
    comments["tracknumber"] = ["03"]
    comments["genre"] = ["Classical;Baroque", "Baroque"]
    comments["artist"] = ["Johann Sebastian Bach; Trevor Pinnock"]
    comments["composer"] = ["Johann Sebastian Bach"]
    comments["performer"] = ["The English Concert", "Trevor Pinnock"]
    tags = tags_of(comments)
    assert (tags.title, tags.album, tags.date, tags.number) == (
        "Allegro",
        "Brandenburgische Konzerte",
        "1982",
        3,
    )
    assert tags.genres == ["Classical", "Baroque"]
    assert tags.credits == [
        ("artist", "Johann Sebastian Bach"),
        ("artist", "Trevor Pinnock"),
        ("composer", "Johann Sebastian Bach"),
        ("performer", "The English Concert"),
        ("performer", "Trevor Pinnock"),
    ]


def test_mp4_tags() -> None:
    atoms = mutagen.mp4.MP4Tags()
    atoms["\xa9nam"] = ["Kryptonite"]
    atoms["\xa9alb"] = ["The Better Life"]
    atoms["\xa9day"] = ["2000"]
    atoms["\xa9gen"] = ["Alternative Rock"]
    atoms["\xa9ART"] = ["3 Doors Down"]
    atoms["trkn"] = [(1, 11)]
    atoms["disk"] = [(2, 2)]
    atoms["----:com.apple.iTunes:MusicBrainz Album Id"] = [b"abc-123"]
    atoms["----:com.apple.iTunes:CONDUCTOR"] = [b"Nobody"]
    tags = tags_of(atoms)
    assert (tags.title, tags.number, tags.disc) == ("Kryptonite", 1, 2)
    assert tags.musicbrainz_album_id == "abc-123"
    assert tags.genres == ["Alternative Rock"]
    assert tags.credits == [("artist", "3 Doors Down"), ("conductor", "Nobody")]


def test_id3_tags() -> None:
    frames = mutagen.id3.ID3()
    frames.add(mutagen.id3.TIT2(encoding=3, text=["Glass Of Water"]))
    frames.add(mutagen.id3.TALB(encoding=3, text=["LeftRightLeftRightLeft"]))
    frames.add(mutagen.id3.TDRC(encoding=3, text=["2009-05-15"]))
    frames.add(mutagen.id3.TRCK(encoding=3, text=["1/9"]))
    frames.add(mutagen.id3.TPOS(encoding=3, text=["1/1"]))
    frames.add(mutagen.id3.TCON(encoding=3, text=["(17)", "Britpop;Live Performance"]))
    frames.add(mutagen.id3.TPE1(encoding=3, text=["Coldplay"]))
    frames.add(mutagen.id3.TPE2(encoding=3, text=["Coldplay"]))
    frames.add(mutagen.id3.TXXX(encoding=3, desc="PERFORMER", text=["Coldplay"]))
    tags = tags_of(frames)
    assert (tags.date, tags.number, tags.disc) == ("2009-05-15", 1, 1)
    assert tags.genres == ["Rock", "Britpop", "Live Performance"]
    assert tags.credits == [
        ("artist", "Coldplay"),
        ("album_artist", "Coldplay"),
        ("performer", "Coldplay"),
    ]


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

    def counting(path: Path) -> AudioFile:
        reads.append(path.name)
        return fake_read(path)

    result = scan(None, db, read=counting)
    assert reads == []
    assert all(a.status == "unchanged" for a in result.albums)

    changed = library / ALBUM / "02 Andante.flac"
    changed.write_bytes(b"B" * 100)
    os.utime(changed, ns=(1, 1))
    write(library / ALBUM / "03 Presto.flac", b"p" * 100)
    (library / DISC / "01 Warm Machine.mp3").unlink()
    write(library / DISC / "01 Warm Machine.flac", b"w" * 100)
    result = scan(None, db, read=counting)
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
    with pytest.raises(Refusal, match="not a threnody database"):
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


def counting_reader(reads: list[str]):
    def read(path: Path) -> AudioFile:
        reads.append(path.name)
        return fake_read(path)

    return read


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
    result = scan(None, db, read=counting_reader(reads), only=frozenset({ALBUM.parent}))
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
    with pytest.raises(Refusal, match="inside Incoming, which scans skip"):
        run(None, db, only=frozenset({Path("Incoming/New Band - Demo")}))
    with pytest.raises(Refusal, match="not a folder of the source"):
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
    result = scan(None, db, read=counting_reader(reads))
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
    result = scan(None, db, read=counting_reader(reads))
    assert reads == []
    assert len(result.having("renamed")) == 5
    assert query(db, "SELECT COUNT(*) FROM album WHERE folder LIKE '%[found]'") == [(5,)]


def test_find(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    write(src_nfd := library / "Frédéric Chopin/Nocturnes (1965)" / "01 Op.9.flac")
    write(library / "AC-DC/AC-DC – Back in Black (1980)" / "01 Hells Bells.flac")
    run(library, db, exclude=frozenset({Path("Incoming")}))
    con = open_readonly(db)
    try:
        assert find(con, ["j.", "s.", "bach"]) == [ALBUM.as_posix()]
        assert find(con, ["AC/DC"]) == ["AC-DC/AC-DC – Back in Black (1980)"]
        assert find(con, ["Frédéric", "nocturnes"]) == [
            src_nfd.parent.relative_to(library).as_posix()
        ]
        assert find(con, ["SCIENCE", "things", "found"]) == [DISC.as_posix()]
        assert find(con, ["bach", "goldberg"]) == []
    finally:
        con.close()


def test_find_command(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "music.db"
    run(library, db, exclude=frozenset({Path("Incoming")}))
    assert main(["--db", str(db), "find", "forum", "west"]) == 0
    assert capsys.readouterr().out == f"{VARIOUS.as_posix()}\n"
    assert main(["--db", str(db), "find", "nothing", "here"]) == 1
    assert capsys.readouterr().out == ""
    assert main(["--db", str(tmp_path / "none.db"), "find", "bach"]) == 2
    assert not (tmp_path / "none.db").exists()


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


def test_parse_path_takes_markers_from_every_folder() -> None:
    info = parse_path(
        Path(
            "Frédéric Chopin/Frédéric Chopin – The Chopin Collection (1991) [ripped] "
            "[owned] {musicbrainz-f5845f45-9d74-47c9-b819-43ba4cc51c9f}/CD 1"
        )
    )
    assert info.markers == ("ripped", "owned")
    assert (info.year, info.musicbrainz_id) == (
        1991,
        "f5845f45-9d74-47c9-b819-43ba4cc51c9f",
    )
    info = parse_path(
        Path("The Doors/Box (2012) [hires] [found]/Full Circle (1972) [found]")
    )
    assert (info.title, info.year, info.markers) == (
        "Full Circle",
        1972,
        ("hires", "found"),
    )


def test_group_albums() -> None:
    def tags(album: str | None, mb: str | None = None) -> FolderTags:
        return FolderTags(album, mb)

    folders = {
        Path("A/Live (1990)/CD 1"): tags("Live"),
        Path("A/Live (1990)/CD 2"): tags(None),
        Path("B/Set/Set – Disc 01"): tags("Set"),
        Path("B/Set/Set – Disc 02"): tags("Set"),
        Path("C/Box/First"): tags("First"),
        Path("C/Box/Second"): tags("Second"),
        Path("D/Pair/One"): tags("Same", "id-1"),
        Path("D/Pair/Two"): tags("Same", "id-2"),
        Path("E/Lonely/Part"): tags("Lonely"),
        Path("F/Mixed"): tags("Mixed"),
        Path("F/Mixed/Bonus"): tags("Mixed"),
        Path("G/Album"): tags("Album"),
    }
    album = group_albums(folders)
    assert album[Path("A/Live (1990)/CD 2")] == Path("A/Live (1990)")
    assert album[Path("B/Set/Set – Disc 02")] == Path("B/Set")
    assert album[Path("C/Box/Second")] == Path("C/Box/Second")
    assert album[Path("D/Pair/Two")] == Path("D/Pair/Two")
    assert album[Path("E/Lonely/Part")] == Path("E/Lonely/Part")
    assert album[Path("F/Mixed/Bonus")] == Path("F/Mixed/Bonus")
    assert album[Path("G/Album")] == Path("G/Album")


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
    result = scan(None, db, read=counting_reader(reads))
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
    result = scan(None, db, read=counting_reader(reads))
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


def test_old_database_format_is_upgraded(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    run(library, db, exclude=frozenset({Path("Incoming")}))
    # Format 1 took the markers from the album folder's own name only.
    con = sqlite3.connect(db)
    con.execute("UPDATE meta SET value = '1' WHERE key = 'format'")
    con.execute("DELETE FROM album_marker")
    con.execute("UPDATE album SET scanned = '2000-01-01'")
    con.commit()
    con.close()
    result = run(None, db)
    assert all(a.status == "unchanged" for a in result.albums)
    assert query(db, "SELECT value FROM meta WHERE key = 'format'") == [("2",)]
    assert query(db, "SELECT markers FROM album_overview ORDER BY folder") == [
        ("found",),
        ("owned ripped",),
        ("ripped",),
    ]
    assert query(db, "SELECT DISTINCT scanned FROM album") == [("2000-01-01",)]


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

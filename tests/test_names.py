import logging
import os
import unicodedata
from pathlib import Path

import pytest
from helpers import fake_read, query, write

from threnody import listed_folder, name_key, nfc, on_disk, parse_path
from threnody.reading import in_nfc
from threnody.scan import scan
from threnody.tags import AudioFile, Stream, Tags

COMPOSED = "Bj\xf6rk"
DECOMPOSED = "Bjo\u0308rk"


def test_nfc_and_name_key() -> None:
    assert nfc(DECOMPOSED) == nfc(COMPOSED) == COMPOSED
    assert name_key(DECOMPOSED.upper()) == name_key(COMPOSED)
    assert name_key("Bjork") != name_key(COMPOSED)
    assert parse_path(Path(DECOMPOSED)).title == COMPOSED


@pytest.mark.parametrize("made", [COMPOSED, DECOMPOSED])
@pytest.mark.parametrize("asked", [COMPOSED, DECOMPOSED])
def test_on_disk(tmp_path: Path, made: str, asked: str) -> None:
    file = write(tmp_path / made / f"{made}.flac")
    assert on_disk(tmp_path, f"{asked}/{asked}.flac").samefile(file)
    assert on_disk(tmp_path, Path(asked)).samefile(file.parent)
    assert listed_folder(tmp_path, Path(asked)) == Path(made)


@pytest.mark.parametrize("path", ["No/Such", f"{COMPOSED}/No", "file/x"])
def test_on_disk_without_such_a_file(tmp_path: Path, path: str) -> None:
    write(tmp_path / "file")
    write(tmp_path / DECOMPOSED / "x")
    with pytest.raises(OSError):
        on_disk(tmp_path, path)


def test_same_name_in_both_forms() -> None:
    first, second = Path(DECOMPOSED), Path(COMPOSED)
    files, clashes = in_nfc({first: ["a.flac", "b.flac"], second: ["b.flac", "c.flac"]})
    assert files == {
        second: {
            "a.flac": first / "a.flac",
            "b.flac": first / "b.flac",
            "c.flac": second / "c.flac",
        }
    }
    assert clashes == [second / "b.flac"]


def test_same_name_in_both_forms_on_disk(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    src = tmp_path / "music"
    for form in ("NFC", "NFD"):
        write(src / "A/B" / f"01 {unicodedata.normalize(form, COMPOSED)}.flac")
    if len(list((src / "A/B").iterdir())) < 2:
        pytest.skip("this file system takes both forms for the same name")
    with caplog.at_level(logging.WARNING):
        result = scan(src, tmp_path / "x.db", read=fake_read)
    assert (result.tracks, len(result.errors)) == (1, 1)
    assert "rename one of them" in caplog.messages[-1]


def spelled(path: Path) -> AudioFile:
    """Artist and genre from the content of the file: "<artist>|<genre>"."""
    artist, genre = path.read_text().split("|")
    tags = Tags(genres=[genre], credits=[("artist", artist), ("composer", artist)])
    return AudioFile(Stream("flac", 9.0, 900_000, 44100, 2, 16), tags)


def names(db: Path, table: str) -> list[str]:
    return [name for (name,) in query(db, f"SELECT name FROM {table} ORDER BY key")]


def test_the_most_frequent_spelling_is_recorded(tmp_path: Path) -> None:
    src, db = tmp_path / "music", tmp_path / "x.db"
    album = src / "Various/Album"
    first = write(album / "01 A.flac", b"Sigur ros|Melodic death metal")
    write(album / "02 B.flac", b"Sigur Ros|Melodic Death Metal")
    write(album / "03 C.flac", b"Sigur Ros|Melodic Death Metal")
    scan(src, db, read=spelled)
    assert names(db, "genre") == ["Melodic Death Metal"]
    assert names(db, "artist") == ["Sigur Ros", "Various"]

    # A correction of the tags arrives, and so does what becomes the majority later.
    for file in (album / "02 B.flac", album / "03 C.flac"):
        file.write_bytes(b"SIGUR ROS|melodic death metal")
        os.utime(file, ns=(1, 1))
    scan(None, db, read=spelled)
    assert names(db, "genre") == ["melodic death metal"]
    assert names(db, "artist") == ["SIGUR ROS", "Various"]
    for file in (album / "02 B.flac", album / "03 C.flac"):
        file.unlink()
    result = scan(None, db, read=spelled)
    assert names(db, "genre") == ["Melodic death metal"]
    assert names(db, "artist") == ["Sigur ros", "Various"]
    assert [a.status for a in result.albums] == ["changed"]
    assert first.exists()


def test_the_folder_decides_between_equally_frequent_spellings(tmp_path: Path) -> None:
    src, db = tmp_path / "music", tmp_path / "x.db"
    write(src / "Abba/One/01 A.flac", b"ABBA|Pop")
    scan(src, db, read=spelled)
    assert names(db, "artist") == ["ABBA"]
    write(src / "Abba/One/02 B.flac", b"Abba|Pop")
    scan(None, db, read=spelled)
    assert names(db, "artist") == ["Abba"]
    # Without a tag that has the name, it is that of the folder.
    write(src / "The Band/Two/01 C.flac", b"Abba|Pop")
    scan(None, db, read=spelled)
    assert names(db, "artist") == ["Abba", "The Band"]

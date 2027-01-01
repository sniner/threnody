import logging
import unicodedata
from pathlib import Path

import pytest
from helpers import fake_read, write

from threnody import listed_folder, name_key, nfc, on_disk, parse_path
from threnody.reading import in_nfc
from threnody.scan import scan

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

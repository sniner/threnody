"""Small libraries of files that helpers.fake_read makes up tags for."""

from pathlib import Path

import pytest
from helpers import ALBUM, DISC, HARVEST, VARIOUS, write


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


@pytest.fixture
def src(tmp_path: Path) -> Path:
    write(tmp_path / "music" / HARVEST / "01 Out.flac")
    write(tmp_path / "music" / "Incoming/Demo/01 New.flac")
    return tmp_path / "music"

"""Finding albums by words."""

import os
import sqlite3
from pathlib import Path

import pytest
from helpers import ALBUM, DISC, VARIOUS, fake_read, write

from threnody.cli import main
from threnody.db import open_readonly
from threnody.lookup import find
from threnody.names import nfc
from threnody.scan import scan


def test_find(library: Path, tmp_path: Path) -> None:
    db = tmp_path / "music.db"
    write(src_nfd := library / "Frédéric Chopin/Nocturnes (1965)" / "01 Op.9.flac")
    write(library / "AC-DC/AC-DC – Back in Black (1980)" / "01 Hells Bells.flac")
    scan(library, db, read=fake_read, exclude=frozenset({Path("Incoming")}))
    con = open_readonly(db)
    try:
        assert find(con, ["j.", "s.", "bach"]) == [ALBUM.as_posix()]
        assert find(con, ["AC/DC"]) == ["AC-DC/AC-DC – Back in Black (1980)"]
        assert find(con, ["Frédéric", "nocturnes"]) == [
            nfc(src_nfd.parent.relative_to(library).as_posix())
        ]
        assert find(con, ["SCIENCE", "things", "found"]) == [DISC.as_posix()]
        assert find(con, ["bach", "goldberg"]) == []
    finally:
        con.close()


def test_find_command(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "music.db"
    scan(library, db, read=fake_read, exclude=frozenset({Path("Incoming")}))
    assert main(["--db", str(db), "find", "forum", "west"]) == 0
    assert capsys.readouterr().out == f"{VARIOUS.as_posix()}\n"
    assert main(["--db", str(db), "find", "nothing", "here"]) == 1
    assert capsys.readouterr().out == ""
    assert main(["--db", str(tmp_path / "none.db"), "find", "bach"]) == 2
    assert not (tmp_path / "none.db").exists()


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

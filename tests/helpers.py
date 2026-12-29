"""Building small libraries and looking into the inventory."""

import sqlite3
from pathlib import Path

from threnody.library import parse_folder
from threnody.tags import AudioFile, Stream, TagError, Tags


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


def query(db: Path, sql: str) -> list[tuple]:
    con = sqlite3.connect(db)
    try:
        return [tuple(r) for r in con.execute(sql)]
    finally:
        con.close()

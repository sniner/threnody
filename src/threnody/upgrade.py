"""Bringing the inventory of an older threnody up to date."""

import sqlite3
from collections.abc import Callable

from .db import FORMAT, create_views, get_exclude, get_meta, set_exclude, set_meta
from .names import name_key, nfc
from .writer import Writer

# Where the ids of these tables are used.
USES = {
    "artist": (("album", "folder_artist_id"), ("track_credit", "artist_id")),
    "genre": (("track_genre", "genre_id"),),
}


def upgrade(con: sqlite3.Connection, today: str) -> None:
    """Run the steps from the format of the inventory to the current one, in the open
    transaction. What comes from the tags is left to the scan."""
    recorded = int(get_meta(con, "format") or FORMAT)
    if recorded == FORMAT:
        return
    for version in range(recorded + 1, FORMAT + 1):
        if step := STEPS.get(version):
            step(con)
    create_views(con)
    # Titles and markers come from the folder names, which several formats changed.
    Writer(con, today).refresh_all()
    set_meta(con, "format", str(FORMAT))


def add_reader(con: sqlite3.Connection) -> None:
    con.execute("ALTER TABLE track ADD COLUMN reader INTEGER NOT NULL DEFAULT 0")


def store_nfc(con: sqlite3.Connection) -> None:
    for table in USES:
        con.execute(f"ALTER TABLE {table} ADD COLUMN key TEXT NOT NULL DEFAULT ''")
    for table in ("track_credit", "track_genre"):
        con.execute(f"ALTER TABLE {table} ADD COLUMN spelling TEXT NOT NULL DEFAULT ''")
    for table in USES:
        keep_spellings(con, table)
        merge_names(con, table)
        con.execute(f"CREATE UNIQUE INDEX {table}_key ON {table}(key)")
    convert_paths(con, "album", "folder")
    convert_paths(con, "track", "file")
    if (exclude := get_exclude(con)) is not None:
        set_exclude(con, exclude)


def keep_spellings(con: sqlite3.Connection, table: str) -> None:
    """Record the name of each row with the tracks. It is not always what their tags
    have, but a scan reads them all again."""
    user, column = USES[table][-1]
    con.executemany(
        f"UPDATE {user} SET spelling = ? WHERE {column} = ?",
        [(nfc(name), id_) for id_, name in con.execute(f"SELECT id, name FROM {table}")],
    )


def merge_names(con: sqlite3.Connection, table: str) -> None:
    """Make one row of those that only differ in case or Unicode form."""
    kept: dict[str, tuple[int, str]] = {}
    rows = con.execute(f"SELECT id, name FROM {table} ORDER BY id").fetchall()
    for id_, name in rows:
        first, _ = kept.setdefault(name_key(name), (id_, name))
        if first == id_:
            continue
        for user, column in USES[table]:
            # A track may already have the other one; then this row is not needed.
            con.execute(
                f"UPDATE OR IGNORE {user} SET {column} = ? WHERE {column} = ?",
                (first, id_),
            )
            con.execute(f"DELETE FROM {user} WHERE {column} = ?", (id_,))
        con.execute(f"DELETE FROM {table} WHERE id = ?", (id_,))
    con.executemany(
        f"UPDATE {table} SET name = ?, key = ? WHERE id = ?",
        [(nfc(name), key, id_) for key, (id_, name) in kept.items()],
    )


def convert_paths(con: sqlite3.Connection, table: str, column: str) -> None:
    for id_, path in con.execute(f"SELECT id, {column} FROM {table}").fetchall():
        if nfc(path) == path:
            continue
        done = con.execute(
            f"UPDATE OR IGNORE {table} SET {column} = ? WHERE id = ?", (nfc(path), id_)
        )
        if not done.rowcount:
            # Recorded under both forms; the scan reads again what is missing.
            con.execute(f"DELETE FROM {table} WHERE id = ?", (id_,))


STEPS: dict[int, Callable[[sqlite3.Connection], None]] = {3: add_reader, 4: store_nfc}

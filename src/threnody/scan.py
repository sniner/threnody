"""A scan of the library: find albums, read changed files, update the database."""

import datetime
import logging
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from .changes import AlbumScan, ScanResult, assemble, find_moves, gone_albums, under
from .db import (
    DbError,
    choose_spellings,
    get_exclude,
    get_meta,
    open_copy,
    open_db,
    prune_unused,
    recorded_albums,
    recorded_tracks,
    set_exclude,
    set_meta,
)
from .library import (
    LibraryError,
    find_audio_folders,
    listed_folder,
    nfc_path,
    resolve_only,
)
from .reading import ReadJob, in_nfc, scan_all
from .report import counted, ignored, joined, report
from .tags import Reader, read_audio
from .upgrade import upgrade
from .writer import Writer

# A scan refuses to remove more albums than this share of the known albums (but
# always allows GONE_MIN), so an unmounted or half-readable share does not empty
# the inventory.
GONE_SHARE = 0.05
GONE_MIN = 3

log = logging.getLogger(__name__)


class Refusal(Exception):
    """The scan cannot be done, nothing was written; the message says why and what to
    do."""


@dataclass(frozen=True)
class Scope:
    """Which part of the library a scan covers. The folders are relative to source and
    named as the file system lists them."""

    source: Path
    exclude: frozenset[Path]
    only: frozenset[Path]
    # Whether any number of albums may be gone.
    allow_missing: bool


def check_gone(
    found: Collection[object], known: Collection[str], gone: list[str]
) -> None:
    if not gone:
        return
    limit = max(GONE_MIN, int(len(known) * GONE_SHARE))
    if not found or len(gone) > limit:
        raise Refusal(
            f"{len(gone)} of {len(known)} recorded albums are gone from the source "
            f"(at most {limit} are removed per scan); check that the share is "
            "complete, or pass --allow-missing if they were really removed"
        )


def resolve_source(source: Path | None, recorded: str | None, only: bool) -> Path:
    """Return the library to scan as an absolute path; only says whether the scan is
    limited to some of its folders."""
    if source is None:
        if recorded is None:
            raise Refusal(
                "this database has no source yet, name the library folder to scan"
            )
        source = Path(recorded)
        log.info("scanning %s, the source recorded in the database", source)
    if not source.is_dir():
        raise Refusal(f"{source}: no such directory, check that the share is mounted")
    # On another computer the library may be mounted elsewhere, so a recorded source
    # that is not there says nothing.
    if only and recorded and Path(recorded).is_dir() and not source.samefile(recorded):
        raise Refusal(
            f"{source}: not the source of this inventory, which is {recorded}; give "
            "--only folders of that one, or use another database"
        )
    # Saved in the database, so it has to be valid from every folder. absolute keeps
    # "..", and only resolve removes it correctly if there are links.
    return source.resolve() if ".." in source.parts else source.absolute()


def resolve_exclude(
    source: Path, exclude: frozenset[Path], saved: frozenset[Path]
) -> frozenset[Path]:
    """Combine --exclude with the folders saved in the database, all relative to
    source and named as listed."""
    result = set()
    for folders_given, hint in (
        (exclude, "--exclude {}"),
        (saved, "{}; it is excluded in the database, correct meta.exclude with sqlite3"),
    ):
        for folder in sorted(folders_given):
            try:
                rel = listed_folder(source, folder)
            except LibraryError as e:
                raise Refusal(hint.format(e)) from e
            if rel == Path():
                raise Refusal(hint.format(f"{folder}: this is the whole library"))
            result.add(rel)
    if result:
        log.info("skipping %s", joined(result))
    return frozenset(result)


def open_for_scan(db_path: Path, dry_run: bool) -> sqlite3.Connection:
    """Open the inventory. A dry run and a scan that creates the database get one in
    memory, so nothing is on disk before the arguments are checked."""
    if not db_path.parent.is_dir():
        raise Refusal(f"{db_path}: its directory does not exist, create it first")
    if is_new(db_path):
        return open_db(None)
    return open_copy(db_path) if dry_run else open_db(db_path)


def is_new(db_path: Path) -> bool:
    return not db_path.exists() or (db_path.is_file() and not db_path.stat().st_size)


def scan(
    source: Path | None,
    db_path: Path,
    *,
    read: Reader = read_audio,
    jobs: int = 4,
    dry_run: bool = False,
    allow_missing: bool = False,
    exclude: frozenset[Path] = frozenset(),
    only: frozenset[Path] = frozenset(),
    progress: bool = False,
) -> ScanResult:
    """Bring the inventory in db_path up to date with source, or with the folders
    of source given in only; a dry run changes nothing, not even a database that
    does not exist yet. progress logs a line every 10 seconds while files are
    checked.

    Raises Refusal if the scan cannot be done; nothing is written then.
    """
    started = datetime.datetime.now()
    try:
        con = open_for_scan(db_path, dry_run)
        try:
            source = resolve_source(source, get_meta(con, "source"), bool(only))
            saved = get_exclude(con)
            exclude = resolve_exclude(source, exclude, saved or frozenset())
            try:
                only = resolve_only(source, only, exclude)
            except LibraryError as e:
                raise Refusal(f"--only {e}") from e
            if is_new(db_path) and not dry_run:
                con.close()
                con = open_db(db_path)
            # Taken before the files are read, so that a database that is locked or
            # read-only is noticed now and not after minutes.
            con.execute("BEGIN IMMEDIATE")
            upgrade(con, started.date().isoformat())
            scope = Scope(source, exclude, only, allow_missing)
            result = scan_into(con, scope, ReadJob(source, read, jobs, progress), started)
            record_scan(con, result, source, exclude if saved is None else None)
            # The commit waits for programs that are reading the database.
            con.execute("PRAGMA busy_timeout = 60000")
            con.commit()
        finally:
            con.close()
    except DbError as e:
        raise Refusal(str(e)) from e
    except sqlite3.OperationalError as e:
        raise Refusal(f"{db_path}: {e}; nothing was written") from e
    return result


def record_scan(
    con: sqlite3.Connection,
    result: ScanResult,
    source: Path,
    exclude: frozenset[Path] | None,
) -> None:
    """Write what the inventory records about the scan itself; exclude are the folders
    to save for later scans, None to keep those saved."""
    if not result.only or get_meta(con, "source") is None:
        set_meta(con, "source", str(source))
    if exclude is not None:
        set_exclude(con, exclude)
    if not result.only:
        set_meta(con, "scanned", result.started.isoformat(timespec="seconds"))


def scan_into(
    con: sqlite3.Connection, scope: Scope, job: ReadJob, started: datetime.datetime
) -> ScanResult:
    below = f", only below {joined(scope.only)}" if scope.only else ""
    log.info("step 1 of 2: looking for album folders in %s%s", scope.source, below)
    discovery = find_audio_folders(scope.source, scope.exclude, scope.only)
    # From here on all names are in NFC, as in the inventory.
    folders, clashes = in_nfc(discovery.folders)
    unreadable = {nfc_path(p): reason for p, reason in discovery.unreadable.items()}
    only = frozenset(map(nfc_path, scope.only))
    recorded = [t for t in recorded_tracks(con) if in_scope(t.album, only)]
    albums = [a for a in sorted(recorded_albums(con)) if in_scope(a, only)]
    unseen = [*unreadable, *map(nfc_path, scope.exclude)]
    moves = find_moves(folders, recorded, unseen)
    if not scope.allow_missing:
        gone = gone_albums(folders, moves, recorded, albums, unseen)
        check_gone(folders, albums, gone)

    what = counted(len(folders), "folder")
    log.info("step 2 of 2: checking %s for new and changed files", what)
    if not albums:
        what = "nothing below these folders is recorded yet" if only else "empty database"
        log.info("%s: every file gets read, which takes a while", what)
    if any(t.outdated for t in recorded):
        log.info(
            "inventory written by an older threnody: its files get read once more, "
            "which takes a while"
        )
    scans = scan_all(job, folders, {t.path: t for t in recorded}, moves)
    result = assemble(scans, unreadable, recorded, albums, unseen)
    result += map(same_name, clashes)
    writer = Writer(con, started.date().isoformat())
    for album in result:
        report(album)
        writer.apply(album)
    writer.finish()
    prune_unused(con)
    choose_spellings(con)
    if text := ignored(discovery):
        log.info("not recorded: %s", text)
    return ScanResult(result, started, only)


def same_name(file: Path) -> AlbumScan:
    error = "another file has this name in a different Unicode form, rename one of them"
    return AlbumScan(file.as_posix(), "error", errors=[error])


def in_scope(folder: str, only: frozenset[Path]) -> bool:
    return not only or under(folder, only)

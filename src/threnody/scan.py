"""A scan of the library: find albums, read changed files, update the database."""

import concurrent.futures
import contextlib
import datetime
import logging
import sqlite3
import time
from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path

from .changes import AlbumScan, FileScan, FolderScan, assemble, under
from .db import (
    DbError,
    RecordedTrack,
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
    Discovery,
    LibraryError,
    find_audio_folders,
    listed_folder,
    nfc_path,
    resolve_only,
)
from .names import nfc
from .tags import Reader, TagError, read_audio
from .upgrade import upgrade
from .writer import Writer

# A scan refuses to remove more albums than this share of the known albums (but
# always allows GONE_MIN), so an unmounted or half-readable share does not empty
# the inventory.
GONE_SHARE = 0.05
GONE_MIN = 3

# The statuses of an album that is in the library after the scan.
PRESENT = ("new", "changed", "renamed", "unchanged")

log = logging.getLogger(__name__)

# Folder -> name of each audio file in it -> where to find the file. Folders and names
# are in NFC, as in the inventory. The last path is as the file system lists it, since a
# file may not open under another Unicode form of its name.
Files = dict[Path, dict[str, Path]]


class Refusal(Exception):
    """The scan cannot be done, nothing was written; the message says why and what to
    do."""


@dataclass
class ScanResult:
    albums: list[AlbumScan]
    started: datetime.datetime
    # The folders the scan was limited to with --only; empty for a full scan.
    only: frozenset[Path] = frozenset()

    def having(self, status: str) -> list[AlbumScan]:
        return [a for a in self.albums if a.status == status]

    @property
    def errors(self) -> list[AlbumScan]:
        return [a for a in self.albums if a.errors]

    @property
    def tracks(self) -> int:
        """The number of tracks recorded for the albums looked at."""
        files = (f for a in self.albums if a.status in PRESENT for f in a.files)
        return sum(f.status != "unread" or f.recorded is not None for f in files)


@dataclass
class Context:
    source: Path
    read: Reader
    today: str
    progress: bool = False


def in_nfc(folders: Mapping[Path, list[str]]) -> tuple[Files, list[Path]]:
    """Return the files found under their names in NFC, and those left out because
    another one has the same name in NFC."""
    files: Files = {}
    clashes = []
    for folder, names in folders.items():
        entries = files.setdefault(nfc_path(folder), {})
        for name in names:
            if entries.setdefault(nfc(name), folder / name) != folder / name:
                clashes.append(folder / name)
    return files, clashes


def scan_folder(
    ctx: Context,
    rel: Path,
    files: dict[str, Path],
    recorded: dict[str, RecordedTrack],
    recorded_as: str,
) -> FolderScan:
    """Read the audio files of one folder that are new or changed since the last
    scan; recorded holds the tracks by their path, recorded_as is the folder this
    one was recorded as."""
    scan = FolderScan(rel, recorded_as)
    for name, path in files.items():
        rec = recorded.get(f"{recorded_as}/{name}")
        scan.files.append(scan_file(ctx, name, ctx.source / path, rec))
    if all(f.status == "unread" for f in scan.files):
        scan.error = scan.files[0].error
    return scan


def scan_file(
    ctx: Context, name: str, path: Path, recorded: RecordedTrack | None
) -> FileScan:
    """Read an audio file if it is new or changed since the last scan."""
    try:
        st = path.stat()
    except OSError as e:
        reason = e.strerror or str(e)
        return FileScan(name, 0, 0, "unread", recorded, error=reason)
    entry = FileScan(name, st.st_size, st.st_mtime_ns, "unchanged", recorded)
    if recorded is None:
        entry.status = "new"
    elif (recorded.size, recorded.mtime_ns) != (entry.size, entry.mtime_ns):
        entry.status = "changed"
    elif recorded.outdated or recorded.failed:
        entry.status = "reread"
    else:
        return entry
    log.debug("reading %s", path)
    try:
        entry.audio = ctx.read(path)
    except TagError as e:
        entry.error = str(e)
    else:
        if recorded is not None and recorded.failed:
            entry.status = "changed"
    return entry


def scan_all(
    ctx: Context,
    folders: Files,
    recorded: dict[str, RecordedTrack],
    moves: dict[Path, str],
    jobs: int,
) -> list[FolderScan]:
    results: dict[Path, FolderScan] = {}
    last_report = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {
            pool.submit(
                scan_folder, ctx, rel, files, recorded, moves.get(rel, rel.as_posix())
            ): rel
            for rel, files in folders.items()
        }
        try:
            for future in concurrent.futures.as_completed(futures):
                results[futures[future]] = future.result()
                if ctx.progress and time.monotonic() - last_report > 10:
                    log.info(
                        "checking for new and changed files: %d of %d folders done",
                        len(results),
                        len(folders),
                    )
                    last_report = time.monotonic()
        except BaseException:
            # Otherwise leaving the with block waits until every folder is read.
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    return [results[rel] for rel in folders]


def report(album: AlbumScan) -> None:
    for err in album.errors:
        log.warning("%s: %s", album.folder, err)
    counts = f" ({album.counts()})" if album.counts() else ""
    if album.status == "new" and len(album.sources) == 1:
        log.info("new: %s, from %s", album.folder, album.sources[0])
    elif album.status == "new" and album.sources:
        log.info(
            "new: %s, made of %d albums recorded before",
            album.folder,
            len(album.sources),
        )
    elif album.status == "new":
        log.info("new: %s", album.folder)
    elif album.status == "changed":
        log.info("changed: %s%s", album.folder, counts)
    elif album.status == "renamed":
        log.info("renamed: %s, was %s%s", album.folder, album.renamed_from, counts)
    elif album.status == "gone":
        log.info("gone: %s", album.folder)


def find_moves(
    folders: Files, recorded: list[RecordedTrack], unseen: list[Path]
) -> dict[Path, str]:
    """Pair folders not recorded yet with recorded folders that are gone and held
    the same file names: the folder was renamed, or an album folder above it.

    A pair is taken only when the file names occur in one new and one gone folder.
    A wrong pair is harmless: the files that differ are read, and the tracks end up
    as they would after removing the old folder and adding the new one.
    """
    recorded_names: dict[str, set[str]] = defaultdict(set)
    for t in recorded:
        folder, _, name = t.path.rpartition("/")
        recorded_names[folder].add(name)
    found = {rel.as_posix() for rel in folders}
    gone_by_names: dict[frozenset[str], list[str]] = defaultdict(list)
    for folder, names in recorded_names.items():
        if folder not in found and not under(folder, unseen):
            gone_by_names[frozenset(names)].append(folder)
    new_by_names: dict[frozenset[str], list[Path]] = defaultdict(list)
    for rel, names in folders.items():
        if rel.as_posix() not in recorded_names:
            new_by_names[frozenset(names)].append(rel)
    return {
        rels[0]: gone_by_names[key][0]
        for key, rels in new_by_names.items()
        if len(rels) == 1 and len(gone_by_names.get(key, [])) == 1
    }


def gone_albums(
    folders: Files,
    moves: dict[Path, str],
    recorded: list[RecordedTrack],
    albums: list[str],
    unseen: list[Path],
) -> list[str]:
    """The recorded albums of which no file is found, before any file is read."""
    present = {
        f"{moves.get(rel, rel.as_posix())}/{name}"
        for rel, names in folders.items()
        for name in names
    }
    alive = {t.album for t in recorded if t.path in present or under(t.path, unseen)}
    # An album folder with a folder found at or below it is not gone either: its
    # files may all be new.
    covered = {p.as_posix() for rel in folders for p in (rel, *rel.parents)}
    return [a for a in albums if a not in alive and a not in covered]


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


def joined(paths: Collection[Path]) -> str:
    return ", ".join(p.as_posix() for p in sorted(paths))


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
        with contextlib.closing(open_for_scan(db_path, dry_run)) as con:
            source = resolve_source(source, get_meta(con, "source"), bool(only))
            saved = get_exclude(con)
        exclude = resolve_exclude(source, exclude, saved or frozenset())
        try:
            only = resolve_only(source, only, exclude)
        except LibraryError as e:
            raise Refusal(f"--only {e}") from e
        ctx = Context(source, read, started.date().isoformat(), progress)
        db = open_for_scan(db_path, dry_run) if dry_run else open_db(db_path)
        with contextlib.closing(db) as con:
            # Taken before the files are read, so that a database that is locked or
            # read-only is noticed now and not after minutes.
            con.execute("BEGIN IMMEDIATE")
            upgrade(con, ctx.today)
            result = scan_into(con, ctx, jobs, allow_missing, exclude, only, started)
            record_scan(con, result, source, exclude if saved is None else None)
            # The commit waits for programs that are reading the database.
            con.execute("PRAGMA busy_timeout = 60000")
            con.commit()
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
    con: sqlite3.Connection,
    ctx: Context,
    jobs: int,
    allow_missing: bool,
    exclude: frozenset[Path],
    only: frozenset[Path],
    started: datetime.datetime,
) -> ScanResult:
    below = f", only below {joined(only)}" if only else ""
    log.info("step 1 of 2: looking for album folders in %s%s", ctx.source, below)
    discovery = find_audio_folders(ctx.source, exclude, only)
    folders, clashes = in_nfc(discovery.folders)
    unreadable = {nfc_path(p): reason for p, reason in discovery.unreadable.items()}
    only = frozenset(map(nfc_path, only))
    recorded = [t for t in recorded_tracks(con) if in_scope(t.album, only)]
    albums = [a for a in sorted(recorded_albums(con)) if in_scope(a, only)]
    unseen = [*unreadable, *map(nfc_path, exclude)]
    moves = find_moves(folders, recorded, unseen)
    if not allow_missing:
        gone = gone_albums(folders, moves, recorded, albums, unseen)
        check_gone(folders, albums, gone)

    log.info(
        "step 2 of 2: checking %s for new and changed files",
        folders_count(len(folders)),
    )
    if not albums:
        what = "nothing below these folders is recorded yet" if only else "empty database"
        log.info("%s: every file gets read, which takes a while", what)
    if any(t.outdated for t in recorded):
        log.info(
            "inventory written by an older threnody: its files get read once more, "
            "which takes a while"
        )
    by_path = {t.path: t for t in recorded}
    scans = scan_all(ctx, folders, by_path, moves, jobs)
    result = assemble(scans, unreadable, recorded, albums, unseen)
    result += [
        AlbumScan(
            p.as_posix(),
            "error",
            errors=[
                "another file has this name in a different Unicode form, rename one of them"
            ],
        )
        for p in clashes
    ]
    writer = Writer(con, ctx.today)
    for album in result:
        report(album)
        writer.apply(album)
    writer.finish()
    prune_unused(con)
    if text := ignored(discovery):
        log.info("not recorded: %s", text)
    return ScanResult(result, started, only)


def ignored(found: Discovery) -> str:
    """What the search saw but does not record, for the user to judge."""
    parts = []
    if found.loose:
        parts.append(f"{files_count(found.loose)} outside any folder")
    if found.other:
        suffixes = ", ".join(sorted(found.other))
        parts.append(
            f"{files_count(found.other.total())} of formats threnody does not read "
            f"({suffixes})"
        )
    if found.links:
        parts.append(f"links to folders ({joined(found.links)})")
    return "; ".join(parts)


def in_scope(folder: str, only: frozenset[Path]) -> bool:
    return not only or under(folder, only)


def albums_count(n: int) -> str:
    return f"{n:,} album" if n == 1 else f"{n:,} albums"


def files_count(n: int) -> str:
    return f"{n:,} audio file" if n == 1 else f"{n:,} audio files"


def folders_count(n: int) -> str:
    return f"{n:,} folder" if n == 1 else f"{n:,} folders"


def tracks_count(n: int) -> str:
    return f"{n:,} track" if n == 1 else f"{n:,} tracks"


def verdict(result: ScanResult) -> str:
    recorded = sum(a.status in PRESENT for a in result.albums)
    below = f" below {joined(result.only)}" if result.only else ""
    renamed = len(result.having("renamed"))
    text = (
        f"{albums_count(recorded)} with {tracks_count(result.tracks)} recorded{below}; "
        f"{len(result.having('new'))} new, {len(result.having('changed'))} changed, "
        + (f"{renamed} renamed, " if renamed else "")
        + f"{len(result.having('gone'))} gone"
    )
    if result.errors:
        text += f"; {len(result.errors)} with errors, see the warnings above"
    return text

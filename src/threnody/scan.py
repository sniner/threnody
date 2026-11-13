"""A scan of the library: find albums, read changed files, update the database."""

import concurrent.futures
import datetime
import logging
import sqlite3
import time
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from .changes import AlbumScan, FileScan, FolderScan, assemble, under
from .db import (
    FORMAT,
    DbError,
    RecordedTrack,
    get_exclude,
    get_meta,
    open_db,
    prune_unused,
    recorded_albums,
    recorded_tracks,
    set_exclude,
    set_meta,
)
from .library import find_audio_folders, holds_audio
from .tags import Reader, TagError, read_audio
from .writer import Writer

# A scan refuses to remove more albums than this share of the known albums (but
# always allows GONE_MIN), so an unmounted or half-readable share does not empty
# the inventory.
GONE_SHARE = 0.05
GONE_MIN = 3

# The statuses of an album that is in the library after the scan.
PRESENT = ("new", "changed", "renamed", "unchanged")

log = logging.getLogger(__name__)


class Refusal(Exception):
    """The scan cannot start; the message says why and what to do."""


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
        return sum(len(a.files) for a in self.albums if a.status in PRESENT)


@dataclass
class Context:
    source: Path
    read: Reader
    today: str
    progress: bool = False


def scan_folder(
    ctx: Context,
    rel: Path,
    names: list[str],
    recorded: dict[str, RecordedTrack],
    recorded_as: str,
) -> FolderScan:
    """Read the audio files of one folder that are new or changed since the last
    scan; recorded holds the tracks by their path, recorded_as is the folder this
    one was recorded as."""
    scan = FolderScan(rel, recorded_as)
    folder = ctx.source / rel
    try:
        for name in names:
            st = (folder / name).stat()
            rec = recorded.get(f"{recorded_as}/{name}")
            entry = FileScan(name, st.st_size, st.st_mtime_ns, "unchanged", rec)
            if rec is None or (rec.size, rec.mtime_ns) != (st.st_size, st.st_mtime_ns):
                entry.status = "new" if rec is None else "changed"
                log.debug("reading %s", folder / name)
                try:
                    entry.audio = ctx.read(folder / name)
                except TagError as e:
                    entry.error = str(e)
            scan.files.append(entry)
    except OSError as e:
        scan.error = e.strerror or str(e)
    return scan


def scan_all(
    ctx: Context,
    folders: dict[Path, list[str]],
    recorded: dict[str, RecordedTrack],
    moves: dict[Path, str],
    jobs: int,
) -> list[FolderScan]:
    results: dict[Path, FolderScan] = {}
    last_report = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {
            pool.submit(
                scan_folder, ctx, rel, names, recorded, moves.get(rel, rel.as_posix())
            ): rel
            for rel, names in folders.items()
        }
        for future in concurrent.futures.as_completed(futures):
            results[futures[future]] = future.result()
            if ctx.progress and time.monotonic() - last_report > 10:
                log.info(
                    "checking for new and changed files: %d of %d folders done",
                    len(results),
                    len(folders),
                )
                last_report = time.monotonic()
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
    folders: dict[Path, list[str]], recorded: list[RecordedTrack], unseen: list[Path]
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
    folders: dict[Path, list[str]],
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


def resolve_source(con: sqlite3.Connection, source: Path | None) -> Path:
    if source is None:
        recorded = get_meta(con, "source")
        if recorded is None:
            raise Refusal(
                "this database has no source yet, name the library folder to scan"
            )
        source = Path(recorded)
        log.info("scanning %s, the source recorded in the database", source)
    if not source.is_dir():
        raise Refusal(f"{source}: no such directory, check that the share is mounted")
    return source


def resolve_exclude(
    con: sqlite3.Connection, source: Path, exclude: frozenset[Path]
) -> frozenset[Path]:
    """Combine --exclude with the folders saved in the database; a database
    without any gets the folders of this scan, so later scans need no options."""
    for rel in sorted(exclude):
        if not (source / rel).is_dir():
            raise Refusal(f"--exclude {rel}: no such folder in the source")
    saved = get_exclude(con)
    if saved is None:
        set_exclude(con, exclude)
    else:
        for rel in sorted(saved):
            if not (source / rel).is_dir():
                raise Refusal(
                    f"{rel}: no such folder in the source; it is excluded in the "
                    "database, remove it from meta.exclude with sqlite3"
                )
        exclude = exclude | saved
    if exclude:
        log.info("skipping %s", folders(exclude))
    return exclude


def resolve_only(
    source: Path, only: frozenset[Path], exclude: frozenset[Path]
) -> frozenset[Path]:
    """Check the folders of --only and make them relative to source; an absolute
    path inside source is accepted, as the shell completes one. A folder that may
    be a disc of an album is widened to the album, so its other discs are seen."""
    result = set()
    for rel in sorted(only):
        if rel.is_absolute():
            if not rel.is_relative_to(source):
                raise Refusal(f"--only {rel}: not a folder of the source {source}")
            rel = rel.relative_to(source)
        if rel == Path():
            raise Refusal(f"--only {source}: the whole source, scan without --only")
        if not (source / rel).is_dir():
            raise Refusal(f"--only {rel}: no such folder in the source")
        if skipped := next((x for x in sorted(exclude) if rel.is_relative_to(x)), None):
            raise Refusal(
                f"--only {rel}: inside {skipped}, which scans skip "
                "(given with --exclude or saved in meta.exclude)"
            )
        if len(rel.parts) > 2 and is_disc_folder(source, rel):
            log.info(
                "--only %s: scanning %s as a whole, its folders may be the discs "
                "of one album",
                rel,
                rel.parent,
            )
            rel = rel.parent
        result.add(rel)
    return frozenset(result)


def is_disc_folder(source: Path, rel: Path) -> bool:
    try:
        return holds_audio(source / rel) and not holds_audio(source / rel.parent)
    except OSError as e:
        raise Refusal(f"--only {rel}: cannot read it ({e.strerror or e})") from e


def folders(paths: Collection[Path]) -> str:
    return ", ".join(p.as_posix() for p in sorted(paths))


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
    checked."""
    started = datetime.datetime.now()
    if not db_path.exists() and not db_path.parent.is_dir():
        raise Refusal(f"{db_path}: its directory does not exist, create it first")
    try:
        con = open_db(None if dry_run and not db_path.exists() else db_path)
    except DbError as e:
        raise Refusal(str(e)) from e
    try:
        source = resolve_source(con, source)
        exclude = resolve_exclude(con, source, exclude)
        only = resolve_only(source, only, exclude)
        ctx = Context(source, read, started.date().isoformat(), progress)
        result = scan_into(con, ctx, jobs, allow_missing, exclude, only, started)
        if int(get_meta(con, "format") or FORMAT) < 2:
            log.info(
                "inventory written by an older threnody: taking the markers of every "
                "album from all folders of its path"
            )
            Writer(con, ctx.today).refresh_all()
        if dry_run:
            con.rollback()
        else:
            set_meta(con, "source", str(source))
            set_meta(con, "format", str(FORMAT))
            if not only:
                set_meta(con, "scanned", started.isoformat(timespec="seconds"))
            con.commit()
    finally:
        con.close()
    return result


def scan_into(
    con: sqlite3.Connection,
    ctx: Context,
    jobs: int,
    allow_missing: bool,
    exclude: frozenset[Path],
    only: frozenset[Path],
    started: datetime.datetime,
) -> ScanResult:
    below = f", only below {folders(only)}" if only else ""
    log.info("step 1 of 2: looking for album folders in %s%s", ctx.source, below)
    discovery = find_audio_folders(ctx.source, exclude, only)
    recorded = [t for t in recorded_tracks(con) if in_scope(t.album, only)]
    albums = [a for a in sorted(recorded_albums(con)) if in_scope(a, only)]
    unseen = [*discovery.unreadable, *exclude]
    moves = find_moves(discovery.folders, recorded, unseen)
    if not allow_missing:
        gone = gone_albums(discovery.folders, moves, recorded, albums, unseen)
        check_gone(discovery.folders, albums, gone)

    log.info(
        "step 2 of 2: checking %s for new and changed files",
        folders_count(len(discovery.folders)),
    )
    if not albums:
        what = "nothing below these folders is recorded yet" if only else "empty database"
        log.info("%s: every file gets read, which takes a while", what)
    by_path = {t.path: t for t in recorded}
    scans = scan_all(ctx, discovery.folders, by_path, moves, jobs)
    result = assemble(scans, discovery.unreadable, recorded, albums, unseen)
    writer = Writer(con, ctx.today)
    for album in result:
        report(album)
        writer.apply(album)
    prune_unused(con)
    return ScanResult(result, started, only)


def in_scope(folder: str, only: frozenset[Path]) -> bool:
    return not only or under(folder, only)


def albums_count(n: int) -> str:
    return f"{n:,} album" if n == 1 else f"{n:,} albums"


def folders_count(n: int) -> str:
    return f"{n:,} folder" if n == 1 else f"{n:,} folders"


def tracks_count(n: int) -> str:
    return f"{n:,} track" if n == 1 else f"{n:,} tracks"


def verdict(result: ScanResult) -> str:
    recorded = sum(a.status in PRESENT for a in result.albums)
    below = f" below {folders(result.only)}" if result.only else ""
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

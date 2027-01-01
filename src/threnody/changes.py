"""What a scan changes: the albums made of the folders read, compared with the
inventory track by track. Nothing here reads files or the database."""

import datetime
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .db import RecordedTrack
from .library import FolderTags, disc_parent, group_albums
from .tags import AudioFile

# reread: the same file, recorded by an older threnody or with an error that is still
# there. unread: the file cannot be accessed.
FileStatus = Literal["new", "changed", "unchanged", "reread", "unread"]

# merged: a recorded album whose files now belong to other albums.
AlbumStatus = Literal["new", "changed", "renamed", "unchanged", "merged", "gone", "error"]

# The statuses of an album that is in the library after the scan.
PRESENT: tuple[AlbumStatus, ...] = ("new", "changed", "renamed", "unchanged")

# Folder -> name of each audio file in it -> where to find the file. Folders and names
# are in NFC, as in the inventory. The last path is as the file system lists it, since a
# file may not open under another Unicode form of its name.
Files = dict[Path, dict[str, Path]]


@dataclass
class FileScan:
    name: str
    size: int
    mtime_ns: int
    status: FileStatus
    # The track this file was recorded as, also when its folder was renamed since.
    recorded: RecordedTrack | None = None
    audio: AudioFile | None = None
    error: str | None = None


@dataclass
class FolderScan:
    """The audio files of one folder, read where they are new or changed."""

    folder: Path
    # The folder the files were recorded in: folder, or its name before a rename.
    recorded_as: str
    files: list[FileScan] = field(default_factory=list)
    # Set when the folder could not be read to the end.
    error: str | None = None

    def tags(self) -> FolderTags:
        albums, ids = [], []
        for f in self.files:
            if f.audio is not None:
                albums.append(f.audio.tags.album)
                ids.append(f.audio.tags.musicbrainz_album_id)
            elif f.recorded is not None and f.status in ("unchanged", "unread"):
                albums.append(f.recorded.album_tag)
                ids.append(f.recorded.musicbrainz_album_id)
        return FolderTags.of(albums, ids)


@dataclass
class AlbumScan:
    folder: str
    status: AlbumStatus = "unchanged"
    # By their path relative to the album folder.
    files: dict[str, FileScan] = field(default_factory=dict)
    # Recorded tracks of this album whose files are gone.
    gone: list[RecordedTrack] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    renamed_from: str | None = None
    # For a new album: the recorded albums its files were part of.
    sources: list[str] = field(default_factory=list)

    @property
    def reread(self) -> bool:
        return any(f.status == "reread" for f in self.files.values())

    def counts(self) -> str:
        c = Counter(f.status for f in self.files.values())
        parts = [f"{c[s]} {s}" for s in ("new", "changed") if c[s]]
        if self.gone:
            parts.append(f"{len(self.gone)} gone")
        return ", ".join(parts)


@dataclass
class ScanResult:
    albums: list[AlbumScan]
    started: datetime.datetime
    # The folders the scan was limited to with --only; empty for a full scan.
    only: frozenset[Path] = frozenset()

    def having(self, status: AlbumStatus) -> list[AlbumScan]:
        return [a for a in self.albums if a.status == status]

    @property
    def errors(self) -> list[AlbumScan]:
        return [a for a in self.albums if a.errors]

    @property
    def tracks(self) -> int:
        """The number of tracks recorded for the albums looked at."""
        files = (f for a in self.albums if a.status in PRESENT for f in a.files.values())
        return sum(f.status != "unread" or f.recorded is not None for f in files)


def under(path: str, folders: Iterable[Path]) -> bool:
    place = Path(path)
    return any(place.is_relative_to(f) for f in folders)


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


def assemble(
    folders: list[FolderScan],
    unreadable: Mapping[Path, str],
    recorded: list[RecordedTrack],
    recorded_albums: Collection[str],
    unseen: list[Path],
) -> list[AlbumScan]:
    """Group the folders into albums and work out what changed for each album.

    unreadable are the folders the search could not list, with the reason; unseen
    the folders whose recorded tracks stay as they are (unreadable and excluded
    ones). A folder that could not be read leaves its album as recorded, and so do
    the other discs of its album, since their grouping cannot be decided without
    it.
    """
    by_folder = {f.folder: f for f in folders}
    blocked = {
        parent
        for path in [*unreadable, *(f.folder for f in folders if f.error)]
        if (parent := disc_parent(path, by_folder)) is not None
    }
    failed = [
        f for f in folders if f.error or disc_parent(f.folder, by_folder) in blocked
    ]
    failed_folders = {f.folder for f in failed}
    unseen = [*unseen, *(Path(f.recorded_as) for f in failed)]
    album_of = group_albums(
        {f.folder: f.tags() if not f.error else FolderTags(None, None) for f in folders}
    )
    albums: dict[str, AlbumScan] = {}
    for scan in folders:
        if scan.folder in failed_folders:
            continue
        album = album_of[scan.folder]
        entry = albums.setdefault(album.as_posix(), AlbumScan(album.as_posix()))
        for f in scan.files:
            file = (scan.folder.relative_to(album) / f.name).as_posix()
            entry.files[file] = f
            if f.error:
                what = "this file" if f.status == "unread" else "the tags"
                entry.errors.append(f"{file}: cannot read {what}: {f.error}")
    rest = compare(albums, recorded, recorded_albums, unseen)
    errors = [
        AlbumScan(f.folder.as_posix(), "error", errors=[failure(f)]) for f in failed
    ]
    errors += [
        AlbumScan(rel.as_posix(), "error", errors=[f"cannot read this folder: {reason}"])
        for rel, reason in unreadable.items()
    ]
    return [*sorted(albums.values(), key=lambda a: a.folder), *rest, *errors]


def failure(scan: FolderScan) -> str:
    if scan.error:
        return f"cannot read this folder: {scan.error}"
    return "left as recorded, another disc folder of its album could not be read"


def compare(
    albums: dict[str, AlbumScan],
    recorded: list[RecordedTrack],
    recorded_albums: Collection[str],
    unseen: list[Path],
) -> list[AlbumScan]:
    """Set the status of each album found; return the other recorded albums that
    change: merged into others, gone, or changed if only a part of the album was
    looked at and files in it are gone."""
    claimed: dict[str, set[str]] = defaultdict(set)
    claimed_ids = set()
    for album in albums.values():
        for f in album.files.values():
            if f.recorded is not None:
                claimed[f.recorded.album].add(album.folder)
                claimed_ids.add(f.recorded.id)
    loose: dict[str, list[RecordedTrack]] = defaultdict(list)
    # Albums with tracks in folders that were not looked at.
    kept: set[str] = set()
    for t in recorded:
        if under(t.path, unseen):
            kept.add(t.album)
        elif t.id not in claimed_ids:
            loose[t.album].append(t)
    for album in albums.values():
        set_status(album, albums, recorded_albums, claimed, loose, kept)
    renamed = {a.renamed_from for a in albums.values() if a.renamed_from}
    rest = []
    for folder in sorted(set(recorded_albums) - albums.keys() - renamed):
        if claimed[folder]:
            rest.append(AlbumScan(folder, "merged", gone=loose[folder]))
        elif folder not in kept:
            rest.append(AlbumScan(folder, "gone"))
        elif loose[folder]:
            rest.append(AlbumScan(folder, "changed", gone=loose[folder]))
    return rest


def set_status(
    album: AlbumScan,
    albums: dict[str, AlbumScan],
    recorded_albums: Collection[str],
    claimed: dict[str, set[str]],
    loose: dict[str, list[RecordedTrack]],
    kept: set[str],
) -> None:
    if album.folder in recorded_albums:
        album.gone = loose[album.folder]
        moved = any(
            f.recorded is not None
            and (f.recorded.album, f.recorded.file) != (album.folder, file)
            for file, f in album.files.items()
        )
        lost = claimed[album.folder] - {album.folder}
        if (
            moved
            or lost
            or album.gone
            or any(f.status in ("new", "changed") for f in album.files.values())
        ):
            album.status = "changed"
        return
    sources = sorted({f.recorded.album for f in album.files.values() if f.recorded})
    if (
        len(sources) == 1
        and sources[0] not in albums
        and sources[0] not in kept
        and claimed[sources[0]] == {album.folder}
    ):
        album.status = "renamed"
        album.renamed_from = sources[0]
        album.gone = loose[sources[0]]
    else:
        album.status = "new"
        album.sources = sources

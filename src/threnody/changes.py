"""What a scan changes: the albums made of the folders read, compared with the
inventory track by track."""

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .db import RecordedTrack
from .library import FolderTags, disc_parent, group_albums
from .tags import AudioFile


@dataclass
class FileScan:
    name: str
    size: int
    mtime_ns: int
    # new, changed, unchanged, reread: the same file, recorded by an older threnody or
    # with an error that is still there, or unread: the file cannot be accessed.
    status: str
    # The track this file was recorded as, also when its folder was renamed since.
    recorded: RecordedTrack | None = None
    audio: AudioFile | None = None
    error: str | None = None
    # Relative to the album folder; set once the album is known.
    file: str = ""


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
        albums: Counter[str] = Counter()
        ids: Counter[str] = Counter()
        for f in self.files:
            if f.audio is not None:
                album, mb = f.audio.tags.album, f.audio.tags.musicbrainz_album_id
            elif f.recorded is not None and f.status in ("unchanged", "unread"):
                album, mb = f.recorded.album_tag, f.recorded.musicbrainz_album_id
            else:
                continue
            albums.update([album] if album else [])
            ids.update([mb] if mb else [])
        return FolderTags(most_common(albums), most_common(ids))


def most_common(counts: Counter[str]) -> str | None:
    """The most frequent value, a tie going to the smallest, as in Writer.majority."""
    return min(counts, key=lambda v: (-counts[v], v)) if counts else None


@dataclass
class AlbumScan:
    folder: str
    # new, changed, renamed or unchanged for an album in the library; merged for a
    # recorded album whose files now belong to other albums; gone; error.
    status: str = "unchanged"
    files: list[FileScan] = field(default_factory=list)
    # Recorded tracks of this album whose files are gone.
    gone: list[RecordedTrack] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    renamed_from: str | None = None
    # For a new album: the recorded albums its files were part of.
    sources: list[str] = field(default_factory=list)

    @property
    def reread(self) -> bool:
        return any(f.status == "reread" for f in self.files)

    def counts(self) -> str:
        c = Counter(f.status for f in self.files)
        parts = [f"{c[s]} {s}" for s in ("new", "changed") if c[s]]
        if self.gone:
            parts.append(f"{len(self.gone)} gone")
        return ", ".join(parts)


def under(path: str, folders: Iterable[Path]) -> bool:
    place = Path(path)
    return any(place.is_relative_to(f) for f in folders)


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
            f.file = (scan.folder.relative_to(album) / f.name).as_posix()
            entry.files.append(f)
            if f.error:
                what = "this file" if f.status == "unread" else "the tags"
                entry.errors.append(f"{f.file}: cannot read {what}: {f.error}")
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
        for f in album.files:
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
            and (f.recorded.album, f.recorded.file) != (album.folder, f.file)
            for f in album.files
        )
        lost = claimed[album.folder] - {album.folder}
        if (
            moved
            or lost
            or album.gone
            or any(f.status in ("new", "changed") for f in album.files)
        ):
            album.status = "changed"
        return
    sources = sorted({f.recorded.album for f in album.files if f.recorded is not None})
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

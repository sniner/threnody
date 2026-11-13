"""Finding album folders and reading what their names say."""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

# Suffixes of files whose tags threnody can read (Vorbis comments, MP4 atoms, ID3).
AUDIO_SUFFIXES = frozenset(
    {".flac", ".m4a", ".mp3", ".dsf", ".dff", ".ogg", ".opus", ".wav", ".aif", ".aiff"}
)

# NAS housekeeping folders (Synology, QNAP) that are not part of any album.
SKIP_NAMES = frozenset({"@eaDir", "#recycle", "#snapshot", "@Recycle", "lost+found"})

MARKER_RE = re.compile(r"\s*\[([^\]]+)\]")
MUSICBRAINZ_RE = re.compile(r"\s*\{musicbrainz-([0-9a-f-]{36})\}")
YEAR_RE = re.compile(r"\s*\((\d{4})(?:-\d\d){0,2}\)")
LEADING_YEAR_RE = re.compile(r"^(\d{4}) - ")
DISC_RE = re.compile(r"(?:CD|Disc|Disk) ?\d+", re.IGNORECASE)


def is_skipped(name: str) -> bool:
    return name.startswith(".") or name in SKIP_NAMES


def is_audio(name: str) -> bool:
    return Path(name).suffix.lower() in AUDIO_SUFFIXES


def holds_audio(folder: Path) -> bool:
    return any(not is_skipped(p.name) and is_audio(p.name) for p in folder.iterdir())


@dataclass
class Discovery:
    # Folder relative to the root -> names of the audio files directly in it, sorted.
    folders: dict[Path, list[str]] = field(default_factory=dict)
    # Folders that could not be read, relative to the root, with the reason.
    unreadable: dict[Path, str] = field(default_factory=dict)


def find_audio_folders(
    root: Path,
    exclude: frozenset[Path] = frozenset(),
    only: frozenset[Path] = frozenset(),
) -> Discovery:
    """Find the folders below root that hold audio files directly.

    Paths in the result, in exclude and in only are relative to root; with only,
    the search covers just those folders. Which of the folders are albums is up to
    group_albums. A folder that cannot be read is listed in Discovery.unreadable
    rather than raising; the caller must not treat albums below it as gone.

    Path.walk tells files from folders without a stat per entry, which matters on
    a network share; the only stat per file is the one the scan makes for size and
    modification time.
    """
    found = Discovery()

    def on_error(e: OSError) -> None:
        folder = Path(e.filename or root)
        found.unreadable[folder.relative_to(root)] = e.strerror or str(e)

    for start in sorted(only) or [Path()]:
        for folder, dirnames, filenames in (root / start).walk(on_error=on_error):
            rel = folder.relative_to(root)
            dirnames[:] = sorted(
                d for d in dirnames if not is_skipped(d) and rel / d not in exclude
            )
            audio = sorted(f for f in filenames if not is_skipped(f) and is_audio(f))
            if audio and folder != root:
                found.folders[rel] = audio
    found.folders = dict(sorted(found.folders.items()))
    return found


@dataclass(frozen=True)
class FolderTags:
    """The album and MusicBrainz album id most files of a folder agree on."""

    album: str | None
    musicbrainz_id: str | None


def disc_parent(folder: Path, audio_folders: Mapping[Path, object]) -> Path | None:
    """The folder above folder if it can be an album made of disc folders: not an
    artist folder and holding no audio files itself."""
    parent = folder.parent
    if len(parent.parts) >= 2 and parent not in audio_folders:
        return parent
    return None


def group_albums(folders: Mapping[Path, FolderTags]) -> dict[Path, Path]:
    """Return the album folder of every folder holding audio files.

    The folders below a folder without audio files of its own are the discs of
    one album, the folder above them, if all of them are named like "CD 1" or
    "Disc 2", or if there are several and their tags agree on the album and on
    the MusicBrainz album id where there is one. Otherwise, and always directly
    below an artist folder, every folder is an album of its own: the albums of a
    box set or a series carry their own album names.
    """
    siblings: dict[Path, list[Path]] = {}
    for folder in folders:
        if (parent := disc_parent(folder, folders)) is not None:
            siblings.setdefault(parent, []).append(folder)
    album = {folder: folder for folder in folders}
    for parent, discs in siblings.items():
        if is_one_album(discs, folders):
            album.update((disc, parent) for disc in discs)
    return album


def is_one_album(discs: list[Path], folders: Mapping[Path, FolderTags]) -> bool:
    if all(DISC_RE.fullmatch(d.name) for d in discs):
        return True
    names = {folders[d].album for d in discs}
    ids = {folders[d].musicbrainz_id for d in discs} - {None}
    return len(discs) > 1 and len(names) == 1 and None not in names and len(ids) < 2


@dataclass(frozen=True)
class FolderInfo:
    title: str
    year: int | None
    markers: tuple[str, ...]
    musicbrainz_id: str | None


def parse_folder(name: str) -> FolderInfo:
    """Read title, year and markers from an album folder name.

    The folder convention is "Artist – Title (Year) [marker]... {musicbrainz-id}",
    but older folders are named "Artist (Year) - Title" or "Year - Title", so the
    year is taken from anywhere in the name and the title is what is left once the
    artist, year, markers and id are removed. Tags take precedence over all of
    this; it is the fallback for files without them.
    """
    markers = tuple(m.group(1) for m in MARKER_RE.finditer(name))
    rest = MARKER_RE.sub("", name)
    mb = MUSICBRAINZ_RE.search(rest)
    rest = MUSICBRAINZ_RE.sub("", rest)
    year = None
    if m := YEAR_RE.search(rest):
        year = int(m.group(1))
        rest = rest[: m.start()] + rest[m.end() :]
    elif m := LEADING_YEAR_RE.match(rest):
        year = int(m.group(1))
        rest = rest[m.end() :]
    _, dash, after = rest.partition(" – ")
    title = (after if dash else rest).strip(" -")
    return FolderInfo(title or name, year, markers, mb.group(1) if mb else None)


def parse_path(folder: Path, discs: Iterable[Path] = ()) -> FolderInfo:
    """Read title, year, markers and MusicBrainz id from an album folder path.

    The markers of every folder in the path count, so an album in a box folder
    marked [found] is found as well, and so do those of the album's disc folders,
    given in discs relative to folder. Year and id come from the innermost folder
    of the path that names one, the title from the album folder itself.
    """
    infos = [parse_folder(name) for name in folder.parts]
    below = [parse_folder(name) for disc in discs for name in disc.parts]
    markers = tuple(dict.fromkeys(m for info in infos + below for m in info.markers))
    year = next((i.year for i in reversed(infos) if i.year), None)
    mb = next((i.musicbrainz_id for i in reversed(infos) if i.musicbrainz_id), None)
    return FolderInfo(infos[-1].title, year, markers, mb)

"""Finding album folders and reading what their names say."""

import logging
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .formats import AUDIO_SUFFIXES, OTHER_SUFFIXES
from .names import name_key, nfc

# NAS housekeeping folders (Synology, QNAP) that are not part of any album.
SKIP_NAMES = frozenset({"@eaDir", "#recycle", "#snapshot", "@Recycle", "lost+found"})

MARKER_RE = re.compile(r"\s*\[([^\]]+)\]")
MUSICBRAINZ_RE = re.compile(r"\s*\{musicbrainz-([0-9a-f-]{36})\}")
YEAR_RE = re.compile(r"\s*\((\d{4})(?:-\d\d){0,2}\)")
LEADING_YEAR_RE = re.compile(r"^(\d{4}) - ")
DISC_RE = re.compile(r"(?:CD|Disc|Disk) ?\d+", re.IGNORECASE)

SUFFIX_RE = re.compile(r"\.\w{1,5}$")

log = logging.getLogger(__name__)


class LibraryError(Exception):
    """A folder cannot be used; the message names it and says why."""


def is_hidden(name: str) -> bool:
    """Three dots are the beginning of a title: "...And Justice for All"."""
    return name.startswith(".") and not name.startswith("...")


def is_skipped(name: str) -> bool:
    """Whether a file or folder is hidden or belongs to the NAS."""
    return is_hidden(name) or name in SKIP_NAMES


def is_audio(name: str) -> bool:
    return Path(name).suffix.lower() in AUDIO_SUFFIXES


def holds_audio(folder: Path) -> bool:
    return any(not is_skipped(p.name) and is_audio(p.name) for p in folder.iterdir())


def has_album(folder: Path) -> bool:
    """Whether there are audio files in folder or in the folders directly in it. Deeper
    ones are left out, as a hidden folder may be a large one of some program."""
    try:
        return holds_audio(folder) or any(
            holds_audio(p) for p in folder.iterdir() if p.is_dir()
        )
    except OSError:
        return False


@dataclass
class Discovery:
    # Folder relative to the root -> names of the audio files directly in it, sorted.
    folders: dict[Path, list[str]] = field(default_factory=dict)
    # Folders that could not be read, relative to the root, with the reason.
    unreadable: dict[Path, str] = field(default_factory=dict)
    # What was seen but is not in folders: the number of audio files directly in the
    # root, the number of files by suffix that are music in another format, the links to
    # folders, and the hidden folders with audio files in them or directly below.
    loose: int = 0
    other: Counter[str] = field(default_factory=Counter)
    links: list[Path] = field(default_factory=list)
    hidden: list[Path] = field(default_factory=list)

    def note_ignored(self, root: Path, folder: Path, filenames: list[str]) -> None:
        """Count what is left out in folder, given relative to root.

        walk lists a link to a folder among the files. Finding out which name is a
        link takes a stat, so only names without a file suffix are looked at.
        """
        for name in filenames:
            if is_skipped(name):
                continue
            if not SUFFIX_RE.search(name):
                path = root / folder / name
                if path.is_symlink() and path.is_dir():
                    self.links.append(folder / name)
            elif (suffix := Path(name).suffix.lower()) in OTHER_SUFFIXES:
                self.other[suffix] += 1


def find_audio_folders(
    root: Path,
    exclude: frozenset[Path] = frozenset(),
    only: frozenset[Path] = frozenset(),
) -> Discovery:
    """Find the folders below root that hold audio files directly.

    Paths in the result, in exclude and in only are relative to root; with only,
    the search covers just those folders. Which of the folders are albums is up to
    group_albums. A folder that cannot be read is listed in Discovery.unreadable
    rather than raising; the caller must not treat albums below it as gone. So is a
    folder whose own name or that of an audio file in it is not valid UTF-8.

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
            audio = sorted(f for f in filenames if not is_skipped(f) and is_audio(f))
            if folder != root and not all(map(is_text, audio)):
                # Its subfolders are left out as well: whether they are albums of their
                # own depends on the files here.
                found.unreadable[rel] = (
                    "the name of an audio file in it is not valid UTF-8, rename the file"
                )
                dirnames.clear()
                continue
            dirnames[:] = sorted(d for d in dirnames if rel / d not in exclude)
            found.hidden += [
                rel / d for d in dirnames if is_hidden(d) and has_album(folder / d)
            ]
            dirnames[:] = [d for d in dirnames if not is_skipped(d)]
            for name in [d for d in dirnames if not is_text(d)]:
                found.unreadable[rel / name] = "its name is not valid UTF-8, rename it"
                dirnames.remove(name)
            found.note_ignored(root, rel, filenames)
            if folder == root:
                found.loose = len(audio)
            elif audio:
                found.folders[rel] = audio
    found.folders = dict(sorted(found.folders.items()))
    return found


def is_text(name: str) -> bool:
    """Whether name can be encoded. On Linux a file name is a string of bytes, and
    one that is not UTF-8 is listed with surrogates."""
    return name.isascii() or not any("\ud800" <= c <= "\udfff" for c in name)


def nfc_path(path: Path) -> Path:
    return Path(nfc(path.as_posix()))


def listed_folder(root: Path, folder: Path) -> Path:
    """Return folder relative to root, named as the file system lists it.

    folder is relative to root or an absolute path inside it. A file system may open
    a name in another case or Unicode form than it lists, and a search or the
    inventory would take the two for different folders. Raises LibraryError if there
    is no such folder.
    """
    if folder.is_absolute():
        if not folder.is_relative_to(root):
            raise LibraryError(f"{folder}: not a folder of {root}")
        folder = folder.relative_to(root)
    if ".." in folder.parts:
        raise LibraryError(f"{folder}: name the folder without '..'")
    found = Path()
    for part in folder.parts:
        try:
            name = listed_name(root / found, part)
        except OSError as e:
            raise LibraryError(f"{folder}: cannot read it ({e.strerror or e})") from e
        if name is None:
            raise LibraryError(f"{folder}: no such folder in {root}")
        found /= name
    if not (root / found).is_dir():
        raise LibraryError(f"{folder}: not a folder")
    return found


def listed_name(parent: Path, name: str) -> str | None:
    names = [p.name for p in parent.iterdir()]
    if name in names:
        return name
    if same := [n for n in names if nfc(n) == nfc(name)]:
        return same[0]
    typed = parent / name
    if not typed.exists():
        return None
    alike = [n for n in names if name_key(n) == name_key(name)]
    return next((n for n in alike if typed.samefile(parent / n)), None)


def resolve_only(
    root: Path, only: Iterable[Path], exclude: Iterable[Path] = ()
) -> frozenset[Path]:
    """Return the folders a search is to be limited to, for find_audio_folders.

    The folders in only are relative to root or absolute paths inside it; the result
    is relative to root and named as listed. A folder with audio files below an album
    folder is widened to the folder above it: group_albums has to see the files there
    and the other folders to tell whether they are the discs of one album. A folder
    inside another one of the result is left out. exclude has folders as listed_folder
    returns them.

    Raises LibraryError for a folder that does not exist, is excluded or is root
    itself.
    """
    exclude = sorted(exclude)
    result = set()
    for folder in sorted(only):
        rel = listed_folder(root, folder)
        if rel == Path():
            raise LibraryError(f"{folder}: this is the whole library")
        if skipped := next((x for x in exclude if rel.is_relative_to(x)), None):
            raise LibraryError(f"{rel}: inside {skipped}, which is excluded")
        wide = widened(root, rel)
        if wide != rel:
            log.info(
                "%s: taking %s as a whole, its folders may be the discs of one album",
                rel,
                wide,
            )
        result.add(wide)
    return frozenset(p for p in result if result.isdisjoint(p.parents))


def widened(root: Path, rel: Path) -> Path:
    """The folder that has to be searched to know the album of the files in rel."""
    try:
        while len(rel.parts) > 2 and holds_audio(root / rel):
            rel = rel.parent
    except OSError as e:
        raise LibraryError(f"{rel}: cannot read it ({e.strerror or e})") from e
    return rel


@dataclass(frozen=True)
class FolderTags:
    """The album and MusicBrainz album id most files of a folder agree on."""

    album: str | None
    musicbrainz_id: str | None

    @classmethod
    def of(
        cls, albums: Iterable[str | None], musicbrainz_ids: Iterable[str | None]
    ) -> "FolderTags":
        """Make it of the album and the MusicBrainz album id of every file."""
        return cls(most_common(albums), most_common(musicbrainz_ids))


def most_common(values: Iterable[str | None]) -> str | None:
    """Return the most frequent value, of several the smallest, so that the order of the
    files does not matter."""
    counts = Counter(v for v in values if v)
    return min(counts, key=lambda v: (-counts[v], v)) if counts else None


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

    A folder that is missing in folders counts as one without audio files. So if
    folders is only a part of the library, it needs the folders directly above and
    beside the ones in it as well, or a folder is taken for a disc of an album that
    it does not belong to.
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
    this; it is the fallback for files without them. The result is in NFC.
    """
    name = nfc(name)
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

"""Reading tags and stream properties of an audio file with mutagen."""

import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import mutagen
from mutagen._vorbis import VCommentDict
from mutagen.id3 import ID3
from mutagen.mp4 import MP4Tags

from .formats import LOSSLESS, format_of
from .names import nfc

# The largest integer SQLite can store.
INT_MAX = 2**63 - 1


class TagError(Exception):
    """An audio file could not be read."""


@contextmanager
def damage_as_tag_error() -> Iterator[None]:
    """Turn whatever mutagen raises into TagError.

    mutagen wraps the errors it expects, OSError among them, in MutagenError. On a
    damaged file it also raises others: ValueError, IndexError, struct.error and
    ZeroDivisionError were seen, some of them only when a property of the stream is
    read.
    """
    try:
        yield
    except TagError:
        raise
    except mutagen.MutagenError as e:
        raise TagError(str(e) or type(e).__name__) from e
    except Exception as e:
        raise TagError(f"the file is damaged ({type(e).__name__}: {e})") from e


@dataclass
class Tags:
    title: str | None = None
    album: str | None = None
    date: str | None = None
    original_date: str | None = None
    number: int | None = None
    disc: int | None = None
    musicbrainz_album_id: str | None = None
    genres: list[str] = field(default_factory=list)
    # (role, name) pairs in tag order, without duplicates.
    credits: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class Stream:
    format: str
    duration: float
    # None if the file does not say it.
    bitrate: int | None
    sample_rate: int
    channels: int
    bit_depth: int | None

    @property
    def lossless(self) -> bool:
        return self.format in LOSSLESS


@dataclass
class AudioFile:
    stream: Stream
    tags: Tags


Reader = Callable[[Path], AudioFile]


def texts(raw: Iterable[object]) -> list[str]:
    """The values of a tag as text in NFC, with white space collapsed and without empty
    values and duplicates."""
    out: list[str] = []
    for item in raw:
        text = item.decode("utf-8", "replace") if isinstance(item, bytes) else str(item)
        # A lone surrogate cannot be encoded, neither for SQLite nor for output.
        text = text.encode("utf-8", "replace").decode("utf-8")
        text = nfc(" ".join(text.split()))
        if text and text not in out:
            out.append(text)
    return out


def split(vals: Iterable[str]) -> list[str]:
    """Split the values of a genre or name tag at semicolons, which many taggers
    write instead of separate values. Not for titles: "Moderato; Allegro" is one."""
    return texts(part for value in vals for part in value.split(";"))


def first(vals: list[str]) -> str | None:
    return vals[0] if vals else None


def number(vals: list[str]) -> int | None:
    """Return the number before a slash ("3/12"), if there is one. More than nine
    digits are not a track number."""
    if not vals:
        return None
    m = re.match(r"\s*\(?(\d{1,9})(?!\d)", vals[0])
    return int(m.group(1)) if m else None


def plain(name: str) -> str:
    """Reduce the name of a tag to what taggers agree on: "MusicBrainz Album Id" and
    "MUSICBRAINZ_ALBUMID" are both "musicbrainzalbumid"."""
    return re.sub(r"[\s_]", "", name).lower()


class TextTags:
    """The text tags of an audio file, under the same names for every format."""

    def __init__(self, tags: Iterable[tuple[str, Iterable[object]]]) -> None:
        self.raw: dict[str, list[Iterable[object]]] = {}
        for name, values in tags:
            self.raw.setdefault(plain(name), []).append(values)

    def get(self, *names: str) -> list[str]:
        """Return the values of the first of these tags that has any. Case, spaces and
        underscores in a name do not matter."""
        for name in names:
            for values in self.raw.get(plain(name), []):
                if found := texts(values):
                    return found
        return []


# The names that MP4 and ID3 have for the common tags. They name all other tags freely,
# as Vorbis comments do for every tag.
MP4_NAMES = {
    "\xa9nam": "title",
    "\xa9alb": "album",
    "\xa9day": "date",
    "\xa9gen": "genre",
    "\xa9ART": "artist",
    "aART": "albumartist",
    "\xa9wrt": "composer",
}
MP4_NUMBERS = {"trkn": "tracknumber", "disk": "discnumber"}
ID3_NAMES = {
    "TIT2": "title",
    "TALB": "album",
    "TDRC": "date",
    "TYER": "year",
    "TDOR": "originaldate",
    "TRCK": "tracknumber",
    "TPOS": "discnumber",
    "TPE1": "artist",
    "TPE2": "albumartist",
    "TPE3": "conductor",
    "TCOM": "composer",
}


def vorbis_tags(tags: VCommentDict) -> Iterator[tuple[str, Iterable[object]]]:
    # "albumartist" comes before "album artist" if a file has both.
    for name in sorted(tags.keys(), key=lambda n: (n != plain(n), n)):
        yield name, tags[name]


def mp4_tags(tags: MP4Tags) -> Iterator[tuple[str, Iterable[object]]]:
    for atom, name in MP4_NAMES.items():
        yield name, tags.get(atom) or []
    for atom, name in MP4_NUMBERS.items():
        # Pairs of number and total; 0 stands for a missing number.
        yield name, [n for n, *_ in tags.get(atom) or [] if n]
    for atom, values in tags.items():
        if atom.startswith("----:"):
            yield atom.rsplit(":", 1)[-1], values


def id3_tags(tags: ID3) -> Iterator[tuple[str, Iterable[object]]]:
    for frame, name in ID3_NAMES.items():
        for f in tags.getall(frame):
            yield name, f.text
    for f in tags.getall("TCON"):
        yield "genre", f.genres
    for f in tags.getall("TMCL"):
        yield "musicians", [name for _, name in f.people]
    for f in tags.getall("TXXX"):
        yield f.desc, f.text


@damage_as_tag_error()
def text_tags(tags: object) -> TextTags:
    """Return the text tags of a mutagen file (its attribute tags). Raises TagError if
    they are damaged or of a kind threnody does not know."""
    if tags is None:
        return TextTags([])
    if isinstance(tags, VCommentDict):
        return TextTags(vorbis_tags(tags))
    if isinstance(tags, MP4Tags):
        return TextTags(mp4_tags(tags))
    if isinstance(tags, ID3):
        return TextTags(id3_tags(tags))
    raise TagError(f"tags of type {type(tags).__name__} are not supported")


# The roles a credit can have, with the tags the names come from.
ROLES = {
    "artist": ("artist",),
    "album_artist": ("albumartist",),
    "composer": ("composer",),
    "performer": ("performer", "musicians"),
    "conductor": ("conductor",),
}


@damage_as_tag_error()
def tags_of(tags: object) -> Tags:
    """Return what threnody records of the tags of a mutagen file (its attribute
    tags). Raises TagError if they are damaged or of a kind it does not know."""
    get = text_tags(tags).get
    return Tags(
        title=first(get("title")),
        album=first(get("album")),
        date=first(split(get("date", "year"))),
        original_date=first(split(get("originaldate", "originalyear"))),
        number=number(get("tracknumber")),
        disc=number(get("discnumber")),
        musicbrainz_album_id=first(split(get("musicbrainz_albumid"))),
        genres=split(get("genre")),
        credits=[
            (role, name)
            for role, sources in ROLES.items()
            for name in split(value for source in sources for value in get(source))
        ],
    )


@damage_as_tag_error()
def stream_of(audio: mutagen.FileType) -> Stream:
    """Return the stream properties of a mutagen file. Raises TagError if they are
    damaged or the format is not one threnody knows."""
    fmt = format_of(audio)
    if fmt is None:
        raise TagError(f"{type(audio).__name__} files are not supported")
    info = audio.info
    if info is None:
        raise TagError("no stream information")
    depth = getattr(info, "bits_per_sample", None)
    stream = Stream(
        format=fmt.name,
        duration=float(info.length),
        bitrate=int(getattr(info, "bitrate", 0) or 0) or None,
        sample_rate=int(getattr(info, "sample_rate", 0) or fmt.sample_rate),
        channels=int(getattr(info, "channels", 0) or 0),
        # Lossy formats report a nominal depth that says nothing about the file.
        bit_depth=int(depth) if depth and fmt.lossless else None,
    )
    if max(stream.bitrate or 0, stream.sample_rate, stream.channels) > INT_MAX:
        raise TagError("the stream information is damaged")
    return stream


@damage_as_tag_error()
def open_audio(path: Path) -> mutagen.FileType:
    """Return the mutagen object of an audio file, for callers that need more of it
    than read_audio returns.

    Raises TagError if the file cannot be opened or read or is not an audio file.
    """
    audio = mutagen.File(path)
    if audio is None:
        raise TagError("not an audio file mutagen can read")
    return audio


def read_audio(path: Path) -> AudioFile:
    """Return the stream properties and tags of an audio file.

    Raises TagError if the file cannot be opened or read or is not of a format
    threnody knows.
    """
    audio = open_audio(path)
    return AudioFile(stream_of(audio), tags_of(audio.tags))

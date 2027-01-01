"""The audio formats threnody reads. This table is the only place that lists them."""

from dataclasses import dataclass

import mutagen
from mutagen.aiff import AIFF
from mutagen.dsdiff import DSDIFF
from mutagen.dsf import DSF
from mutagen.flac import FLAC
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4
from mutagen.oggflac import OggFLAC
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE


@dataclass(frozen=True)
class Format:
    name: str
    lossless: bool
    suffixes: tuple[str, ...]
    types: tuple[type[mutagen.FileType], ...]
    # For a type that can hold several formats.
    codec: str | None = None
    # For a format that always has the same one, so mutagen does not report it.
    sample_rate: int = 0


# The first one that fits is taken.
FORMATS = (
    Format("flac", True, (".flac",), (FLAC, OggFLAC)),
    Format("alac", True, (".m4a",), (MP4,), codec="alac"),
    Format("aac", False, (".m4a",), (MP4,)),
    Format("mp3", False, (".mp3",), (MP3,)),
    Format("dsd", True, (".dsf", ".dff"), (DSF, DSDIFF)),
    Format("vorbis", False, (".ogg", ".oga"), (OggVorbis,)),
    Format("opus", False, (".opus",), (OggOpus,), sample_rate=48_000),
    Format("wav", True, (".wav",), (WAVE,)),
    Format("aiff", True, (".aif", ".aiff"), (AIFF,)),
)

AUDIO_SUFFIXES = frozenset(suffix for f in FORMATS for suffix in f.suffixes)
LOSSLESS = frozenset(f.name for f in FORMATS if f.lossless)

# Suffixes of music and audio books that are not read.
OTHER_SUFFIXES = frozenset(
    {".aac", ".ac3", ".ape", ".dts", ".m4b", ".mka", ".mpc", ".ra", ".tak", ".tta"}
    | {".wma", ".wv"}
)


def format_of(audio: mutagen.FileType) -> Format | None:
    codec = getattr(audio.info, "codec", None)
    for f in FORMATS:
        if isinstance(audio, f.types) and f.codec in (None, codec):
            return f
    return None

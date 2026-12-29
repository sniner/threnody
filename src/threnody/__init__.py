"""Inventory of a music library in a SQLite database.

As a library, threnody finds the album folders of a music library and reads the tags
and stream properties of audio files. The names in __all__ are its public interface.

As a program, it keeps what it finds in one SQLite file: albums, tracks, genres and the
names credited as artist, album artist, composer, performer or conductor, each with the
role the tag gave it. Nothing is interpreted: the folder an album is in and the names in
its tags are recorded side by side. A repeated scan reads only files that are new or
changed and removes what is gone.
"""

from importlib.metadata import version

from .library import (
    Discovery,
    FolderInfo,
    FolderTags,
    LibraryError,
    find_audio_folders,
    group_albums,
    is_audio,
    is_skipped,
    listed_folder,
    parse_path,
    resolve_only,
)
from .tags import (
    AudioFile,
    Reader,
    Stream,
    TagError,
    Tags,
    open_audio,
    read_audio,
    stream_of,
    tags_of,
)

__all__ = [
    "AudioFile",
    "Discovery",
    "FolderInfo",
    "FolderTags",
    "LibraryError",
    "Reader",
    "Stream",
    "TagError",
    "Tags",
    "find_audio_folders",
    "group_albums",
    "is_audio",
    "is_skipped",
    "listed_folder",
    "open_audio",
    "parse_path",
    "read_audio",
    "resolve_only",
    "stream_of",
    "tags_of",
]

__version__ = version("threnody")

# threnody

threnody is primarily a part of [cortege](https://github.com/sniner/cortege), a
radio station for your own music library. cortege uses it to find the albums in
the library and to read the tags of the audio files.

It can also be used on its own, to build a database of your music collection. You
do not need cortege for that, and this README describes this use.

threnody keeps an inventory of a music library in a SQLite database: every
album with its tracks, genres, credited names and the format, bit rate and
sample rate of every file. The database is meant to be queried, by hand or by a script, for
questions the library itself cannot answer: which genres and decades are well
covered and which are not, which composers and performers are there, how much
of the library is lossless.

## Installation

```
uv tool install threnody
```

threnody needs Python 3.12 or later and runs on Linux and macOS.

## Usage

```
threnody [--db FILE] [-v | -q] scan [-n] [-j N] [-x DIR]... [--only DIR]...
                                    [--allow-missing] [SOURCE]
threnody [--db FILE] find WORD...
```

`scan` brings the inventory up to date with the library:

- `--db FILE`: the inventory (default: `threnody.db` in the current folder)
- `-n`, `--dry-run`: show what would change, write nothing
- `-j N`, `--jobs N`: albums read in parallel (default 4)
- `-x DIR`, `--exclude DIR`: skip this folder of SOURCE, given relative to it;
  may be repeated (see [Settings](#settings))
- `--only DIR`: scan only this folder of SOURCE, given relative to it; may be
  repeated. Albums outside these folders stay as they are recorded. A folder
  with audio files inside an album folder is widened to the album folder, as it
  may be one disc of several.
- `--allow-missing`: accept any number of albums that are gone from SOURCE
- `-v` logs every file read, `-q` only problems

DIR can also be an absolute path inside SOURCE.

SOURCE is only read, never written to. Example:

```
threnody --db ~/music.db scan -x Incoming /mnt/nas/music
threnody --db ~/music.db scan --only "Neil Young"
```

Exit code 0 means everything was recorded, 1 that some files or folders could
not be read (listed as warnings), 2 that the scan was not possible, 130 that it
was interrupted. After 2 and 130 the inventory is as it was before.

On a terminal, a scan reports every 10 seconds how many albums it has checked.
When its output goes to a file or a pipe, these lines are left out.

`find` prints the folder of every album whose folder name, title or credited
names contain all the words:

```
threnody --db ~/music.db find neil young harvest
```

Case, accents, spaces and punctuation are ignored: `ac/dc` finds a folder
named `AC-DC`, and `Frédéric` finds the name however the file system stores
the accent. Track titles are not searched. `find` only reads the database.
Exit code 0 means that at least one album matched, 1 that none did, 2 that the
search did not start.

## Settings

The first scan into a database saves SOURCE and the folders given by
`--exclude` in it, so later scans need neither:

```
threnody --db ~/music.db scan
```

`--exclude` on a later scan adds folders for that scan only. The saved folders
are in the `meta` table under `exclude`, as a JSON list; edit them with
`sqlite3`. A scan stops if a saved folder does not exist in SOURCE. Albums that
are already recorded stay as they are when their folder is excluded later.

A later scan with another SOURCE, for example where the library is mounted on
another computer, saves that one instead. A scan with `--only` does not change the
saved SOURCE, and stops if it is given a different one while the saved one is there.

## Which folders are albums

An album is a folder that holds audio files directly, or a folder whose
subfolders are the discs of one album. threnody searches SOURCE at any depth, so
a library laid out as `Artist/Album/` works as well as one with deeper folders.

The subfolders of a folder that holds no audio files itself are the discs of
one album if all of them are named like `CD 1`, `CD2` or `Disc 3`, or if there
are several and their tags agree on the album name and, where they have one, on
the MusicBrainz album id. Otherwise each of them is an album of its own, as the
albums of a box set or a series carry their own names in the tags. The folders
directly below the folder artist are always albums of their own.

```
Artist/Album (1990) [ripped]/CD 1/            one album, Album (1990)
Artist/Album (1990) [ripped]/CD 2/
Artist/Anthology/Anthology – Disc 01/         one album if the tags agree
Artist/Anthology/Anthology – Disc 02/         on the album name
Artist/Box [vinyl]/First Album (1970)/        two albums
Artist/Box [vinyl]/Second Album (1971)/
```

A folder with audio files and subfolders with more of them gives one album for
the folder and one for each subfolder.

The top-level folder an album lives in is recorded as its *folder artist*, as
named. What the tags say is recorded separately (see below), so a library that
files classical albums under the composer and compilations under `Various`
loses nothing.

Audio files are those with the suffix `.flac`, `.m4a`, `.mp3`, `.dsf`, `.dff`,
`.ogg`, `.oga`, `.opus`, `.wav`, `.aif` or `.aiff`. The scan mentions how many files it saw
of other music formats, such as `.wv` or `.ape`, and does not record them. The same
goes for audio files directly in SOURCE, which belong to no album, for links to
folders, which it does not follow, and for hidden folders with albums in them, such as
`.38 Special`: rename the folder to have it recorded. Other hidden files and folders,
NAS housekeeping folders (`@eaDir`, `#recycle`, ...) and the folders given with
`--exclude` are skipped. A name that begins with three dots, such as
`...And Justice for All`, does not count as hidden.

## What is recorded

| Table | Content |
|-------|---------|
| `album` | one row per album folder: path, folder artist, title, year, original year, date, MusicBrainz release id |
| `album_marker` | the `[marker]` tokens of every folder in the album's path and of its disc folders, such as `vinyl`, `ripped`, `hires` |
| `track` | one row per audio file: the file relative to the album folder (`CD 1/01 Intro.flac` for a disc folder), disc and track number, title, format, lossless, duration, bit rate, sample rate, bit depth, channels, size, modification time, plus the album, date and MusicBrainz id tags as written in the file |
| `genre`, `track_genre` | the genres of each track; a tag holding `Rock;Live Performance` gives two |
| `artist`, `track_credit` | every name credited on a track, with the role the tag gave it: `artist`, `album_artist`, `composer`, `performer` or `conductor` |
| `meta` | format version, SOURCE, excluded folders, time of the last full scan (without `--only`) |

`track.format` is one of `flac`, `alac`, `aac`, `mp3`, `dsd`, `vorbis`,
`opus`, `wav` and `aiff`. For a file that could not be read it is the suffix of the
file, and `track.error` says what was wrong.

All text is stored in the Unicode form NFC, in which `é` is one character. This is
how names are typed, so they can be used in a query with `=` or `LIKE`. Linux keeps
file names as they were written, while macOS lists those on a network share as `e`
followed by a combining accent. In the inventory both are the same, so a library can
be scanned from either system. To open a file by its path in the inventory, use
`threnody.on_disk` (see [Use in Python](#use-in-python)): on macOS the path itself
does not always work.

Artists and genres that differ only in case are recorded once, in the spelling that
most tracks have. This is also so for a folder artist whose name is in the tags:
`Chvrches` becomes `CHVRCHES` if the tags have it that way. `spelling` in `track_genre` and `track_credit` has the name as the
tag of the track has it. So a correction of the tags arrives with the next scan.

An album's title, date and MusicBrainz id are the values most of its tracks
agree on; a folder whose files have no tags gets them from the folder name, the
year and id from the innermost folder of the path that has one. The
year is the first four digits of the date, `original_year` those of the
`originaldate` tag where there is one.

Nothing is interpreted. "Ludwig van Beethoven; Alfred Brendel" in an artist tag
gives two `artist` credits, not a composer and a performer. Only names and genres are
split at a semicolon, titles are not. `Various` as a folder artist stays `Various`. If the tags are improved later, a scan picks the
change up.

Views for the usual questions:

| View | Content |
|------|---------|
| `album_overview` | one line per album with genres, album artists, composers, track count, minutes, formats, lowest bit rate, markers |
| `genre_overview` | albums, tracks and hours per genre |
| `decade_overview` | albums per decade of the original year, or the year where there is none |
| `artist_overview` | albums, tracks, hours and genres per folder artist |
| `credit_overview` | albums per credited name and role |
| `album_genre`, `album_credit` | the genres and credits of each album, taken from its tracks |

For example, the composers with the most albums:

```
sqlite3 music.db "SELECT artist, albums FROM credit_overview WHERE role = 'composer' LIMIT 20"
```

## Repeated scans

A scan compares each file's size and modification time with the inventory and
reads only new or changed files. A scan over an unchanged library costs one
stat per file: seconds on a local disk, about a minute for 20,000 files on a
network share. Albums and files that are gone from SOURCE are removed from the
inventory.

A renamed folder keeps its tracks. When a recorded folder is gone and a new
folder holds exactly the same file names, the scan records the new name and
reads only the files whose size or modification time changed. If the same file
names occur in more than one gone or new folder, those folders count as gone
and new. Likewise, when disc folders become one album or one album becomes
several, the tracks move to the new albums and only changed files are read.

After an update of threnody a scan may read all files once more, if the new version
takes more from the tags. It says so, and does not count the albums as changed.

If more than 5% of the recorded albums (at least 3) are gone at once, the scan
stops before writing anything. That is usually an unmounted or incomplete share.
Renamed folders do not count, and with `--only` the 5% are counted among the
albums below the given folders. Pass `--allow-missing` if the albums were
removed on purpose.

A file whose tags cannot be read is still recorded with its name, size and
suffix, the scan reports it as a warning, and every later scan tries it again.
A file that cannot be accessed at all, such as a broken link, is reported too. It is
not recorded, or stays as it is recorded from an earlier scan.

## Use in Python

The part of threnody that cortege uses is a library: it finds the albums and reads
the tags, without a database.

```python
from pathlib import Path

from threnody import TagError, find_audio_folders, read_audio

library = Path("/mnt/nas/music")
for folder, names in find_audio_folders(library).folders.items():
    for name in names:
        try:
            audio = read_audio(library / folder / name)
        except TagError as e:
            print(f"{folder / name}: {e}")
        else:
            print(audio.tags.title, audio.stream.format)
```

`find_audio_folders` returns names as the file system lists them, and all other text
comes in NFC. Three functions help with names from different systems:

- `nfc(text)` converts text to the form to store and compare
- `name_key(text)` returns a key for comparing names regardless of case
- `on_disk(root, path)` finds the file that a stored path stands for

For tags that `read_audio` does not return, `text_tags` gives access to all text tags,
under the same names for every format:

```python
from threnody import open_audio, text_tags

tags = text_tags(open_audio(path).tags)
print(tags.get("replaygain_track_gain"))
```

The public interface is what `threnody.__all__` lists. Everything else may change
with any version.

## Development

```
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run basedpyright
```

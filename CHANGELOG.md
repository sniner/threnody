# Changelog

Format: [Keep a Changelog](https://keepachangelog.com)

## [0.3.0] - 2027-01-01

### Breaking changes

- **`threnody.Stream.bitrate`** is `None` if the file does not say it. It was 0 before

### Added

- **Use in Python**: `text_tags` gives access to all text tags of a file, under the same names for
  every format. `nfc`, `name_key` and `on_disk` are for names and paths that come from different
  systems. `FolderTags.of` finds the album that most files of a folder agree on
- **Files with the suffix `.oga`** are recorded
- **`scan`** mentions hidden folders with audio files, such as `.38 Special`, which it does not record

### Changed

- **Inventory**: the next scan converts it and reads all files once more. An older threnody cannot
  open the inventory after that
- **Names and paths** are stored in the Unicode form NFC. A library can now be scanned from macOS and
  Linux in turn without files being read again, and names with accents can be used in queries
- **Artists and genres** whose names differ only in case are shown in the spelling that most tracks
  have. Before, the one that was read first was kept, even if the tags were corrected
- **Tags that programs name freely**, such as `ORIGINALDATE` or `MUSICBRAINZ_ALBUMID`, are found in
  every spelling and in every format. MP3 files without the usual tag for the year get it from `YEAR`

### Fixed

- **Artists and genres** were recorded twice if the name had an accent and the folder and the tags, or
  two scans, had it in different forms or in different case
- **Opus files** had a sample rate of 0
- **MP4 files** without a track or disc number had the number 0
- **Bit rate**: if it is not known, it is left empty. Before, it was 0 and became the lowest bit rate of
  the album
- **`scan --only`** and `threnody.resolve_only`: with a folder such as `Album/CD 1`, when `Album` has
  audio files of its own, the scan ended with an error or recorded the files as part of `Album`. Such
  a folder is now widened to the folder above it, like the other disc folders
- **`scan --exclude`** with one disc of an album moved the recorded tracks of that disc to a wrong
  folder. Files that are gone from the other discs stayed recorded
- **`scan --only`** with a SOURCE other than the saved one replaced it, so the next scan found nearly
  all albums gone. Now the saved one is kept, and another SOURCE is refused if the saved one is there
- **Broken links** and other files that cannot be accessed kept the whole album from being recorded.
  Now only the file is left out, with a warning
- **Unreadable files**: an album with one counted as changed in every scan
- **Names that are not UTF-8**: one such name, even of a text file, left out everything in its folder
  and below it. Now this is only so for an audio file, and a folder is left out on its own
- **Names with three dots at the beginning**, such as `...And Justice for All`, were skipped as hidden
- **SOURCE** given with `..` was saved that way, and absolute paths for `--only` and `--exclude` were
  refused after that
- **`find`** ended with an error if the database could not be opened. While another program writes to
  it, the message says so
- **Excluded folders**: a value that was edited by hand and is not valid ended the scan with an error.
  Now a message says what it has to look like
- **`scan --jobs`** took 0 and negative numbers as 1. Now they are refused

## [0.2.0] - 2026-12-29

### Breaking changes

- **`threnody.scan.resolve_only`** is now `threnody.resolve_only`. It raises `LibraryError`
  instead of `Refusal`, and its messages no longer begin with `--only`, so add that where your
  program has such an option

### Added

- **Use in Python**: the names in `threnody.__all__` are the public interface, with type
  information. New are `open_audio`, for programs that need more of a file than its tags and
  format, and `listed_folder`
- **`scan`** mentions music it does not record: files in formats it does not read, files outside
  any folder, and links to folders
- **Album artist**: also read from the tag `ALBUM ARTIST`, which some taggers write
- **Year**: also read from the tag `YEAR` of FLAC, Ogg and Opus files without a `DATE`

### Changed

- **Inventory**: the next scan reads all files once more, to record what was missing or wrong. An
  older threnody cannot open the inventory after that
- **MusicBrainz id**: the one in the tags is used if the folder name has another

### Fixed

- **Titles and album names** with a semicolon were cut off there: "Moderato; Allegro" was
  recorded as "Moderato"
- **`scan --only`** recorded albums a second time if the folder was typed in upper or lower case
  other than its own, or with an accent stored in another form, as on macOS. It also accepted
  folders outside the library
- **`scan --exclude`** had no effect with an absolute path or an accent stored in another form
- **Damaged files** could end the scan with nothing recorded. They are listed as warnings now
- **Ctrl-C** ends a scan at once instead of after all files are read
- **Album title and year** stayed as they were when the files of an album moved to another one
- **SOURCE** given as a relative path was not found by later scans from another folder
- **Database** that is locked or cannot be written: a message before the scan instead of an error
  after it
- **First scan** that is refused, for example for a mistyped folder, no longer leaves an empty
  database

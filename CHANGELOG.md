# Changelog

Format: [Keep a Changelog](https://keepachangelog.com)

## [Unreleased]

### Fixed

- **`scan --only`** and `threnody.resolve_only`: with a folder such as `Album/CD 1`, when `Album` has
  audio files of its own, the scan ended with an error or recorded the files as part of `Album`. Such
  a folder is now widened to the folder above it, like the other disc folders
- **`scan --exclude`** with one disc of an album moved the recorded tracks of that disc to a wrong
  folder. Files that are gone from the other discs stayed recorded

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

"""Finding folders, reading their names and grouping them into albums."""

import os
from pathlib import Path

import pytest
from helpers import ALBUM, DISC, HARVEST, VARIOUS, write

from threnody import (
    FolderTags,
    LibraryError,
    find_audio_folders,
    group_albums,
    parse_path,
    resolve_only,
)
from threnody.library import parse_folder


def test_find_audio_folders(library: Path) -> None:
    found = find_audio_folders(library, frozenset({Path("Incoming")}))
    assert list(found.folders) == [DISC, ALBUM, VARIOUS]
    assert found.folders[ALBUM] == ["01 Allegro.flac", "02 Andante.flac"]
    assert list(find_audio_folders(library).folders) == [
        DISC,
        Path("Incoming/New Band - Demo"),
        ALBUM,
        VARIOUS,
    ]


def test_parse_folder() -> None:
    info = parse_folder(
        "AC-DC – Back in Black (2003-02-18) [ripped] [accurate] [owned] "
        "{musicbrainz-83ff6988-2f79-40b9-82d5-437f2a5da5f3}"
    )
    assert info.title == "Back in Black"
    assert info.year == 2003
    assert info.markers == ("ripped", "accurate", "owned")
    assert info.musicbrainz_id == "83ff6988-2f79-40b9-82d5-437f2a5da5f3"
    info = parse_folder("Bloodhound Gang (1999) - Hooray for Boobies [found]")
    assert (info.title, info.year) == ("Bloodhound Gang - Hooray for Boobies", 1999)
    info = parse_folder("1973 - Clannad")
    assert (info.title, info.year) == ("Clannad", 1973)
    info = parse_folder("Buffy the Vampire Slayer")
    assert (info.title, info.year, info.markers) == ("Buffy the Vampire Slayer", None, ())
    info = parse_folder("The Rolling Stones – Aftermath (1996) [hires][found][UK]")
    assert info.markers == ("hires", "found", "UK")
    assert info.title == "Aftermath"


def test_parse_path_takes_markers_from_every_folder() -> None:
    info = parse_path(
        Path(
            "Frédéric Chopin/Frédéric Chopin – The Chopin Collection (1991) [ripped] "
            "[owned] {musicbrainz-f5845f45-9d74-47c9-b819-43ba4cc51c9f}/CD 1"
        )
    )
    assert info.markers == ("ripped", "owned")
    assert (info.year, info.musicbrainz_id) == (
        1991,
        "f5845f45-9d74-47c9-b819-43ba4cc51c9f",
    )
    info = parse_path(
        Path("The Doors/Box (2012) [hires] [found]/Full Circle (1972) [found]")
    )
    assert (info.title, info.year, info.markers) == (
        "Full Circle",
        1972,
        ("hires", "found"),
    )


def test_group_albums() -> None:
    def tags(album: str | None, mb: str | None = None) -> FolderTags:
        return FolderTags(album, mb)

    folders = {
        Path("A/Live (1990)/CD 1"): tags("Live"),
        Path("A/Live (1990)/CD 2"): tags(None),
        Path("B/Set/Set – Disc 01"): tags("Set"),
        Path("B/Set/Set – Disc 02"): tags("Set"),
        Path("C/Box/First"): tags("First"),
        Path("C/Box/Second"): tags("Second"),
        Path("D/Pair/One"): tags("Same", "id-1"),
        Path("D/Pair/Two"): tags("Same", "id-2"),
        Path("E/Lonely/Part"): tags("Lonely"),
        Path("F/Mixed"): tags("Mixed"),
        Path("F/Mixed/Bonus"): tags("Mixed"),
        Path("G/Album"): tags("Album"),
    }
    album = group_albums(folders)
    assert album[Path("A/Live (1990)/CD 2")] == Path("A/Live (1990)")
    assert album[Path("B/Set/Set – Disc 02")] == Path("B/Set")
    assert album[Path("C/Box/Second")] == Path("C/Box/Second")
    assert album[Path("D/Pair/Two")] == Path("D/Pair/Two")
    assert album[Path("E/Lonely/Part")] == Path("E/Lonely/Part")
    assert album[Path("F/Mixed/Bonus")] == Path("F/Mixed/Bonus")
    assert album[Path("G/Album")] == Path("G/Album")


def test_folders_outside_the_library_are_refused(src: Path) -> None:
    write(src.parent / "other/X/01 Z.flac")
    with pytest.raises(LibraryError, match=r"without '\.\.'"):
        resolve_only(src, [Path("../other")])
    with pytest.raises(LibraryError, match="not a folder of"):
        resolve_only(src, [src.parent / "other"])
    with pytest.raises(LibraryError, match="the whole library"):
        resolve_only(src, [src])


def test_only_with_a_folder_inside_another(src: Path) -> None:
    only = [Path("Neil Young"), HARVEST, Path("Incoming")]
    assert resolve_only(src, only) == {Path("Neil Young"), Path("Incoming")}


def test_names_that_are_not_utf8(src: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Not every file system takes such names, so a tilde stands for a bad byte.
    monkeypatch.setattr("threnody.library.is_text", lambda name: "~" not in name)
    write(src / "notes ~.txt")
    write(src / "01 ~.flac")
    write(src / "Neil Young/scan ~.jpg")
    write(src / "A/B/01 ~.flac")
    write(src / "A/B/CD 1/01 A.flac")
    write(src / "A/C ~/01 A.flac")
    found = find_audio_folders(src)
    assert list(found.folders) == [Path("Incoming/Demo"), HARVEST]
    assert list(found.unreadable) == [Path("A/C ~"), Path("A/B")]
    assert all("UTF-8" in reason for reason in found.unreadable.values())


def test_name_that_is_not_utf8_on_disk(src: Path) -> None:
    try:
        write(src / "A/B" / os.fsdecode(b"01 \xff.flac"))
    except OSError:
        pytest.skip("this file system only takes UTF-8 names")
    assert "UTF-8" in find_audio_folders(src).unreadable[Path("A/B")]


def test_hidden_folders_with_audio_files_are_noted(src: Path) -> None:
    write(src / ".38 Special/Tour de Force (1983)/01 A.flac")
    write(src / "Various/.hits/01 A.mp3")
    write(src / "Various/.hits/._01 A.mp3")
    write(src / ".config/settings.txt")
    write(src / "Various/.git/objects/x")
    write(src / "#recycle/Old/01 A.flac")
    write(src / ".old/Band/01 A.flac")
    found = find_audio_folders(src, exclude=frozenset({Path(".old")}))
    assert found.hidden == [Path(".38 Special"), Path("Various/.hits")]
    assert len(found.folders) == 2


def test_names_beginning_with_dots(src: Path) -> None:
    write(src / "Metallica/...And Justice for All (1988)/01 Blackened.flac")
    write(src / ".Trash/Old/01 A.flac")
    found = find_audio_folders(src).folders
    assert Path("Metallica/...And Justice for All (1988)") in found
    assert len(found) == 3


def test_tags_of_a_folder() -> None:
    assert FolderTags.of(["A", "B", None, "B"], [None, ""]) == FolderTags("B", None)
    # A tie must not depend on the order of the files.
    assert FolderTags.of(["B", "A"], []) == FolderTags.of(["A", "B"], [])

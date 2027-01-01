"""Tags and formats. The files in audio/ are a fifth of a second of a sine, made with
ffmpeg."""

from pathlib import Path

import mutagen.id3
import mutagen.mp4
import pytest
from mutagen._vorbis import VCommentDict

from threnody import TagError, Tags, TextTags, is_audio, read_audio, tags_of, text_tags
from threnody.formats import AUDIO_SUFFIXES, FORMATS, OTHER_SUFFIXES

AUDIO = Path(__file__).parent / "audio"

# Name -> format, lossless, bits per sample
FILES = {
    "flac.flac": ("flac", True, 16),
    "flac.ogg": ("flac", True, 16),
    "alac.m4a": ("alac", True, 16),
    "aac.m4a": ("aac", False, None),
    "mp3.mp3": ("mp3", False, None),
    "vorbis.ogg": ("vorbis", False, None),
    "opus.opus": ("opus", False, None),
    "aiff.aiff": ("aiff", True, 16),
    "wav.wav": ("wav", True, 16),
}


@pytest.mark.parametrize("name", FILES)
def test_read_audio(name: str) -> None:
    audio = read_audio(AUDIO / name)
    stream = audio.stream
    assert (stream.format, stream.lossless, stream.bit_depth) == FILES[name]
    assert stream.duration == pytest.approx(0.2, abs=0.1)
    assert stream.sample_rate in (8000, 44100, 48000)
    assert stream.channels in (1, 2)
    assert stream.bitrate is None or stream.bitrate > 10_000
    # ffmpeg does not write tags that mutagen reads into WAV.
    if name != "wav.wav":
        tags = audio.tags
        assert (tags.title, tags.album, tags.number) == ("\xc9tude", "Album", 3)
        assert (tags.date, tags.genres) == ("1990", ["Rock"])
        assert tags.credits == [
            ("artist", "One"),
            ("artist", "Two"),
            ("album_artist", "Three"),
        ]


def test_every_format_but_dsd_has_a_file() -> None:
    assert {f for f, *_ in FILES.values()} == {f.name for f in FORMATS} - {"dsd"}
    assert AUDIO_SUFFIXES.isdisjoint(OTHER_SUFFIXES)
    assert is_audio("01 Intro.OGA")


def test_file_that_is_not_audio(tmp_path: Path) -> None:
    (tmp_path / "01 x.flac").write_text("text")
    with pytest.raises(TagError):
        read_audio(tmp_path / "01 x.flac")
    with pytest.raises(TagError, match="not supported"):
        tags_of({"title": "x"})
    assert tags_of(None) == Tags()


def vorbis(tags: dict[str, str]) -> VCommentDict:
    comments = VCommentDict()
    for name, value in tags.items():
        comments[name] = [value]
    return comments


def mp4(tags: dict[str, str]) -> mutagen.mp4.MP4Tags:
    atoms = mutagen.mp4.MP4Tags()
    for name, value in tags.items():
        atoms[f"----:com.apple.iTunes:{name}"] = [value.encode()]
    return atoms


def id3(tags: dict[str, str]) -> mutagen.id3.ID3:
    frames = mutagen.id3.ID3()
    for name, value in tags.items():
        frames.add(mutagen.id3.TXXX(encoding=3, desc=name, text=[value]))
    return frames


def test_vorbis_tags() -> None:
    comments = VCommentDict()
    comments["title"] = ["Allegro"]
    comments["album"] = ["Brandenburgische Konzerte"]
    comments["date"] = ["1982"]
    comments["tracknumber"] = ["03"]
    comments["genre"] = ["Classical;Baroque", "Baroque"]
    comments["artist"] = ["Johann Sebastian Bach; Trevor Pinnock"]
    comments["composer"] = ["Johann Sebastian Bach"]
    comments["performer"] = ["The English Concert", "Trevor Pinnock"]
    tags = tags_of(comments)
    assert (tags.title, tags.album, tags.date, tags.number) == (
        "Allegro",
        "Brandenburgische Konzerte",
        "1982",
        3,
    )
    assert tags.genres == ["Classical", "Baroque"]
    assert tags.credits == [
        ("artist", "Johann Sebastian Bach"),
        ("artist", "Trevor Pinnock"),
        ("composer", "Johann Sebastian Bach"),
        ("performer", "The English Concert"),
        ("performer", "Trevor Pinnock"),
    ]


def test_mp4_tags() -> None:
    atoms = mutagen.mp4.MP4Tags()
    atoms["\xa9nam"] = ["Kryptonite"]
    atoms["\xa9alb"] = ["The Better Life"]
    atoms["\xa9day"] = ["2000"]
    atoms["\xa9gen"] = ["Alternative Rock"]
    atoms["\xa9ART"] = ["3 Doors Down"]
    atoms["trkn"] = [(1, 11)]
    atoms["disk"] = [(2, 2)]
    atoms["----:com.apple.iTunes:MusicBrainz Album Id"] = [b"abc-123"]
    atoms["----:com.apple.iTunes:CONDUCTOR"] = [b"Nobody"]
    tags = tags_of(atoms)
    assert (tags.title, tags.number, tags.disc) == ("Kryptonite", 1, 2)
    assert tags.musicbrainz_album_id == "abc-123"
    assert tags.genres == ["Alternative Rock"]
    assert tags.credits == [("artist", "3 Doors Down"), ("conductor", "Nobody")]


def test_id3_tags() -> None:
    frames = mutagen.id3.ID3()
    frames.add(mutagen.id3.TIT2(encoding=3, text=["Glass Of Water"]))
    frames.add(mutagen.id3.TALB(encoding=3, text=["LeftRightLeftRightLeft"]))
    frames.add(mutagen.id3.TDRC(encoding=3, text=["2009-05-15"]))
    frames.add(mutagen.id3.TRCK(encoding=3, text=["1/9"]))
    frames.add(mutagen.id3.TPOS(encoding=3, text=["1/1"]))
    frames.add(mutagen.id3.TCON(encoding=3, text=["(17)", "Britpop;Live Performance"]))
    frames.add(mutagen.id3.TPE1(encoding=3, text=["Coldplay"]))
    frames.add(mutagen.id3.TPE2(encoding=3, text=["Coldplay"]))
    frames.add(mutagen.id3.TXXX(encoding=3, desc="PERFORMER", text=["Coldplay"]))
    tags = tags_of(frames)
    assert (tags.date, tags.number, tags.disc) == ("2009-05-15", 1, 1)
    assert tags.genres == ["Rock", "Britpop", "Live Performance"]
    assert tags.credits == [
        ("artist", "Coldplay"),
        ("album_artist", "Coldplay"),
        ("performer", "Coldplay"),
    ]


def test_values_of_tags() -> None:
    comments = VCommentDict()
    comments["title"] = ["I. Moderato; Allegro"]
    comments["album"] = ["Songs; Dances"]
    comments["album artist"] = ["One; Two"]
    comments["year"] = ["1972"]
    comments["tracknumber"] = ["20240101202401012024"]
    tags = tags_of(comments)
    assert (tags.title, tags.album) == ("I. Moderato; Allegro", "Songs; Dances")
    assert tags.credits == [("album_artist", "One"), ("album_artist", "Two")]
    assert (tags.date, tags.number) == ("1972", None)
    comments["albumartist"] = ["Three"]
    comments["date"] = ["1971"]
    assert tags_of(comments).credits == [("album_artist", "Three")]
    assert tags_of(comments).date == "1971"

    atoms = mutagen.mp4.MP4Tags()
    atoms["----:com.apple.iTunes:ALBUM ARTIST"] = [b"One"]
    assert tags_of(atoms).credits == [("album_artist", "One")]
    frames = mutagen.id3.ID3()
    frames.add(mutagen.id3.TXXX(encoding=3, desc="ALBUM ARTIST", text=["One"]))
    frames.add(mutagen.id3.TIT2(encoding=3, text=["x\udcff"]))
    assert tags_of(frames).credits == [("album_artist", "One")]
    assert tags_of(frames).title == "x?"


@pytest.mark.parametrize("container", [vorbis, mp4, id3])
def test_free_tags_are_the_same_in_every_format(container) -> None:
    for tags in (
        {"ORIGINALDATE": "1970", "MusicBrainz Album Id": "id", "ALBUM ARTIST": "One"},
        {"originaldate": "1970", "MUSICBRAINZ_ALBUMID": "id", "AlbumArtist": "One"},
        {"originalyear": "1970", "musicbrainz_albumid": "id", "Album_Artist": "One"},
    ):
        found = tags_of(container(tags))
        assert (found.original_date, found.musicbrainz_album_id) == ("1970", "id")
        assert found.credits == [("album_artist", "One")]
    gain = text_tags(container({"REPLAYGAIN_TRACK_GAIN": "-3.1 dB"}))
    assert gain.get("replaygain_track_gain") == ["-3.1 dB"]
    assert gain.get("replaygain_album_gain") == []


def test_the_tag_of_the_format_comes_first() -> None:
    frames = id3({"ALBUM ARTIST": "Free", "PERFORMER": "Anna"})
    frames.add(mutagen.id3.TPE2(encoding=3, text=["Own"]))
    frames.add(mutagen.id3.TMCL(encoding=3, people=[["violin", "Ben"]]))
    assert tags_of(frames).credits == [
        ("album_artist", "Own"),
        ("performer", "Anna"),
        ("performer", "Ben"),
    ]
    atoms = mp4({"ALBUM ARTIST": "Free"})
    atoms["aART"] = [" "]
    assert tags_of(atoms).credits == [("album_artist", "Free")]


def test_numbers() -> None:
    # MP4 has 0 where only the total is known. Elsewhere it is a hidden first track.
    atoms = mutagen.mp4.MP4Tags()
    atoms["trkn"] = [(0, 12)]
    atoms["disk"] = [(0, 0)]
    assert (tags_of(atoms).number, tags_of(atoms).disc) == (None, None)
    assert tags_of(vorbis({"tracknumber": "00"})).number == 0


def test_text_is_in_nfc() -> None:
    assert TextTags([("Title", ["Bjo\u0308rk", "Bj\xf6rk"])]).get("TITLE") == ["Bj\xf6rk"]

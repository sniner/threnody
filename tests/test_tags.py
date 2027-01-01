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

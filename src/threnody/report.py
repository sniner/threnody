"""What a scan tells the user about its result."""

import logging
from collections.abc import Collection
from pathlib import Path

from .changes import PRESENT, AlbumScan, ScanResult
from .library import Discovery

log = logging.getLogger(__name__)


def counted(n: int, what: str) -> str:
    return f"{n:,} {what}" if n == 1 else f"{n:,} {what}s"


def joined(paths: Collection[Path]) -> str:
    return ", ".join(p.as_posix() for p in sorted(paths))


def report(album: AlbumScan) -> None:
    for err in album.errors:
        log.warning("%s: %s", album.folder, err)
    counts = f" ({album.counts()})" if album.counts() else ""
    match album.status:
        case "new" if len(album.sources) == 1:
            log.info("new: %s, from %s", album.folder, album.sources[0])
        case "new" if album.sources:
            made_of = len(album.sources)
            log.info("new: %s, made of %d albums recorded before", album.folder, made_of)
        case "new" | "gone":
            log.info("%s: %s", album.status, album.folder)
        case "changed":
            log.info("changed: %s%s", album.folder, counts)
        case "renamed":
            log.info("renamed: %s, was %s%s", album.folder, album.renamed_from, counts)
        case "unchanged" | "merged" | "error":
            pass


def ignored(found: Discovery) -> str:
    """What the search saw but does not record, for the user to judge."""
    parts = []
    if found.loose:
        parts.append(f"{counted(found.loose, 'audio file')} outside any folder")
    if found.other:
        suffixes = ", ".join(sorted(found.other))
        parts.append(
            f"{counted(found.other.total(), 'audio file')} of formats threnody does not read "
            f"({suffixes})"
        )
    if found.links:
        parts.append(f"links to folders ({joined(found.links)})")
    if found.hidden:
        parts.append(f"hidden folders with audio files ({joined(found.hidden)})")
    return "; ".join(parts)


def verdict(result: ScanResult) -> str:
    recorded = sum(a.status in PRESENT for a in result.albums)
    below = f" below {joined(result.only)}" if result.only else ""
    renamed = len(result.having("renamed"))
    text = (
        f"{counted(recorded, 'album')} with {counted(result.tracks, 'track')} recorded{below}; "
        f"{len(result.having('new'))} new, {len(result.having('changed'))} changed, "
        + (f"{renamed} renamed, " if renamed else "")
        + f"{len(result.having('gone'))} gone"
    )
    if result.errors:
        text += f"; {len(result.errors)} with errors, see the warnings above"
    return text

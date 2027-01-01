"""Reading the audio files that are new or changed since the last scan."""

import concurrent.futures
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .changes import Files, FileScan, FolderScan
from .db import RecordedTrack
from .library import nfc_path
from .names import nfc
from .tags import Reader, TagError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReadJob:
    source: Path
    read: Reader
    # Folders read in parallel.
    jobs: int
    # Whether to log a line every 10 seconds.
    progress: bool


def in_nfc(folders: Mapping[Path, list[str]]) -> tuple[Files, list[Path]]:
    """Return the files found under their names in NFC, and those left out because
    another one has the same name in NFC."""
    files: Files = {}
    clashes = []
    for folder, names in folders.items():
        entries = files.setdefault(nfc_path(folder), {})
        for name in names:
            if entries.setdefault(nfc(name), folder / name) != folder / name:
                clashes.append(folder / name)
    return files, clashes


def scan_folder(
    job: ReadJob,
    rel: Path,
    files: dict[str, Path],
    recorded: dict[str, RecordedTrack],
    recorded_as: str,
) -> FolderScan:
    """Read the audio files of one folder that are new or changed since the last
    scan; recorded holds the tracks by their path, recorded_as is the folder this
    one was recorded as."""
    folder = FolderScan(rel, recorded_as)
    for name, path in files.items():
        rec = recorded.get(f"{recorded_as}/{name}")
        folder.files.append(scan_file(job, name, job.source / path, rec))
    if all(f.status == "unread" for f in folder.files):
        folder.error = folder.files[0].error
    return folder


def scan_file(
    job: ReadJob, name: str, path: Path, recorded: RecordedTrack | None
) -> FileScan:
    """Read an audio file if it is new or changed since the last scan."""
    try:
        st = path.stat()
    except OSError as e:
        reason = e.strerror or str(e)
        return FileScan(name, 0, 0, "unread", recorded, error=reason)
    entry = FileScan(name, st.st_size, st.st_mtime_ns, "unchanged", recorded)
    if recorded is None:
        entry.status = "new"
    elif (recorded.size, recorded.mtime_ns) != (entry.size, entry.mtime_ns):
        entry.status = "changed"
    elif recorded.outdated or recorded.failed:
        entry.status = "reread"
    else:
        return entry
    log.debug("reading %s", path)
    try:
        entry.audio = job.read(path)
    except TagError as e:
        entry.error = str(e)
    else:
        if recorded is not None and recorded.failed:
            entry.status = "changed"
    return entry


def scan_all(
    job: ReadJob,
    folders: Files,
    recorded: dict[str, RecordedTrack],
    moves: dict[Path, str],
) -> list[FolderScan]:
    results: dict[Path, FolderScan] = {}
    last_report = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=job.jobs) as pool:
        futures = {
            pool.submit(
                scan_folder, job, rel, files, recorded, moves.get(rel, rel.as_posix())
            ): rel
            for rel, files in folders.items()
        }
        try:
            for future in concurrent.futures.as_completed(futures):
                results[futures[future]] = future.result()
                if job.progress and time.monotonic() - last_report > 10:
                    log.info(
                        "checking for new and changed files: %d of %d folders done",
                        len(results),
                        len(folders),
                    )
                    last_report = time.monotonic()
        except BaseException:
            # Otherwise leaving the with block waits until every folder is read.
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    return [results[rel] for rel in folders]

"""Find files in an album's synced folders that the album does not have yet."""
import logging
import os
import time
from collections import defaultdict
from typing import Callable, Iterable, List, Optional

from core.media_loader import GIF_EXTENSIONS, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, classify_media
from core.path_key import path_key

logger = logging.getLogger(__name__)

MEDIA_EXTENSIONS = {
    'image': IMAGE_EXTENSIONS,
    'gif': GIF_EXTENSIONS,
    'video': VIDEO_EXTENSIONS,
}

# Files changed more recently than this may still be being written
SETTLE_SECONDS = 10


def _never() -> bool:
    return False


def list_media_files(folder: str, media_types: Iterable[str], recursive: bool = True,
                     is_cancelled: Callable[[], bool] = _never) -> Optional[List[str]]:
    """
    List media files of the given types in a folder, by path.

    Returns None if the folder itself cannot be read, for example because its
    drive is disconnected. Unreadable subfolders are skipped.
    """
    extensions = set().union(*(MEDIA_EXTENSIONS[t] for t in media_types))
    root = os.path.realpath(folder)
    files = []
    pending = [root]
    while pending and not is_cancelled():
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if recursive:
                                pending.append(entry.path)
                            continue
                        # "._name" files are macOS metadata, not media
                        if (os.path.splitext(entry.name)[1].lower() not in extensions
                                or entry.name.startswith("._") or not entry.is_file()):
                            continue
                        # Albums store resolved paths
                        files.append(os.path.realpath(entry.path) if entry.is_symlink() else entry.path)
                    except OSError:
                        continue
        except OSError as e:
            if current == root:
                logger.info("Synced folder is not available: %s", e)
                return None
            logger.warning("Skipped unreadable folder: %s", e)
    return sorted(files)


class FolderScan:
    """Result of looking for new files in the synced folders of some albums."""

    def __init__(self):
        self.new_files = []  # dicts, see scan_folders
        self.unreachable = []  # folders that could not be read
        self.unsettled = {}  # album_id -> files skipped because they may be incomplete


def scan_folders(job: dict, missing: List[dict], scan: FolderScan,
                 is_cancelled: Callable[[], bool] = _never, now: float = None):
    """
    Look for new files in one album's synced folders and add them to scan.

    Args:
        job: From Database.get_folder_sync_jobs
        missing: The missing files found so far, as dicts with id, original_path,
            filename and file_size. Those of other albums are not considered.

    Each new file is a dict with album_id, album_name, path, file_size, auto_add,
    and what match_missing sets.
    """
    now = time.time() if now is None else now
    seen = {path_key(path) for _, path, _ in job['media']}
    seen.update(path_key(path) for path in job['ignored'])
    found = {}

    for folder in job['folders']:
        paths = list_media_files(folder['path'], folder['media_types'], folder['recursive'], is_cancelled)
        if is_cancelled():
            return
        if paths is None:
            scan.unreachable.append(folder['path'])
            continue
        for path in paths:
            key = path_key(path)
            if key in seen:
                continue
            if key in found:  # In two overlapping folders
                found[key]['auto_add'] |= folder['auto_add']
                continue
            try:
                stat = os.stat(path)
            except OSError:
                continue
            if stat.st_size == 0 or 0 <= now - stat.st_mtime < SETTLE_SECONDS:
                scan.unsettled[job['album_id']] = scan.unsettled.get(job['album_id'], 0) + 1
                seen.add(key)
                continue
            found[key] = {
                'album_id': job['album_id'],
                'album_name': job['album_name'],
                'path': path,
                'file_size': stat.st_size,
                'auto_add': folder['auto_add'],
            }

    new_files = list(found.values())
    album_ids = {media_id for media_id, _, _ in job['media']}
    match_missing(new_files, [m for m in missing if m['id'] in album_ids])
    scan.new_files.extend(new_files)


def match_missing(new_files: List[dict], missing: List[dict]):
    """
    Recognize new files that are missing ones under a new path.

    Sets on each new file:
        match: The missing file it seems to be, or None
        match_kind: 'moved' (same name and size) or 'renamed' (only the size and
            type are the same, and no other file has them), or None
        uncertain: It could be one of several missing files, so there is no match
    """
    by_name = defaultdict(list)
    for media in missing:
        if media['file_size']:
            by_name[path_key(media['filename']), media['file_size']].append(media)

    unmatched = []
    for file in new_files:
        file.update(match=None, match_kind=None, uncertain=False)
        candidates = by_name.get((path_key(os.path.basename(file['path'])), file['file_size']))
        if candidates:
            file.update(match=candidates.pop(0), match_kind='moved')
        else:
            unmatched.append(file)

    by_size = defaultdict(lambda: ([], []))
    for candidates in by_name.values():
        for media in candidates:
            by_size[classify_media(media['filename']), media['file_size']][0].append(media)
    for file in unmatched:
        key = classify_media(file['path']), file['file_size']
        if key in by_size:
            by_size[key][1].append(file)
    for candidates, files in by_size.values():
        if len(candidates) == 1 and len(files) == 1:
            files[0].update(match=candidates[0], match_kind='renamed')
        else:
            for file in files:
                file['uncertain'] = True


def needs_review(file: dict) -> bool:
    """Whether the user has to decide about a new file from a scan."""
    return not file['auto_add'] or file['match'] is not None or file['uncertain']


def still_new(db, new_files: List[dict]) -> List[dict]:
    """
    Drop files that were added or ignored since the scan, or whose album is no
    longer synced. Matches with records that are gone are cleared.
    """
    known, ids = {}, {}
    for album_id in {file['album_id'] for file in new_files}:
        for job in db.get_folder_sync_jobs(album_id):
            known[album_id] = {path_key(path) for _, path, _ in job['media']}
            known[album_id].update(path_key(path) for path in job['ignored'])
            ids[album_id] = {media_id for media_id, _, _ in job['media']}

    remaining = []
    for file in new_files:
        album_id = file['album_id']
        if album_id not in known or path_key(file['path']) in known[album_id]:
            continue
        if file['match'] and file['match']['id'] not in ids[album_id]:
            file.update(match=None, match_kind=None)
        remaining.append(file)
    return remaining

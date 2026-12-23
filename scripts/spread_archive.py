"""
Persistent spread archive.

Picks scripts call merge() each morning for every upcoming game that
has a spread from ESPN.  The file survives until git commit, so if
Firestore writes fail or a day is missed, the next run can still
recover yesterday's spread from the archive.

Format:
  { "<firestore_doc_id>": {"vegasSpread": float, "spreadEdge": float}, ... }
"""

import json
import os

ARCHIVE_PATH = os.path.normpath(
    os.path.join(os.path.dirname(__file__), '..', 'src', 'assets', 'spread-archive.json')
)


def load() -> dict:
    if not os.path.exists(ARCHIVE_PATH):
        return {}
    try:
        with open(ARCHIVE_PATH, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def merge(new_entries: dict) -> None:
    """Merge new_entries into the archive and write back to disk."""
    if not new_entries:
        return
    archive = load()
    archive.update(new_entries)
    with open(ARCHIVE_PATH, 'w', encoding='utf-8') as f:
        json.dump(archive, f, indent=2, sort_keys=True)
    print(f'[SpreadArchive] {len(new_entries)} entries merged ({len(archive)} total).')

"""
Repair Firestore game docs that are missing vegasSpread or predictionBackfilled.

DEFAULTS TO DRY-RUN.  Pass --live to write.

Usage:
    python repair_games.py --fix-spread [--sport NBA] [--live]
    python repair_games.py --fix-backfilled [--sport NFL] [--live]
    python repair_games.py --fix-spread --fix-backfilled --sport NBA --live
    python repair_games.py --fix-spread --limit 50          # inspect first 50 matches

Modes:
  --fix-spread       Docs where vegasSpread is null/absent; restore from spread-archive.json.
  --fix-backfilled   Completed docs (actualHomeScore set) that have a prediction but no
                     predictionBackfilled flag.

Options:
  --sport SPORT      Filter by sport name (NBA, NFL, NCAAM, NCAAF, NHL).
  --limit N          Stop after N docs are *patched* (not scanned). Safety cap.
  --live             Write to Firestore.  Omitting this flag is a dry-run.
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
import spread_archive
from game_common import commit_with_retry

SA_JSON    = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')
BATCH_SIZE = 400   # Firestore WriteBatch max is 500; stay well under


def _init_firestore():
    if not SA_JSON:
        sys.exit('[Repair] FIREBASE_SERVICE_ACCOUNT not set — cannot connect to Firestore.')
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore as fb_firestore
    except ImportError:
        sys.exit('[Repair] firebase-admin not installed.')
    cred = credentials.Certificate(json.loads(SA_JSON))
    app  = firebase_admin.initialize_app(cred, name='repair_games')
    db   = fb_firestore.client(app)
    return db, app, firebase_admin


def _stream(db, sport: str | None):
    col = db.collection('games')
    if sport:
        col = col.where('sport', '==', sport)
    return col.stream()


def _flush_batch(db, writes: list[tuple], label: str, dry_run: bool) -> int:
    """Apply a list of (doc_ref, patch_dict) writes in a single WriteBatch."""
    if not writes:
        return 0
    if dry_run:
        for ref, patch in writes:
            parts = ', '.join(f'{k}={v!r}' for k, v in patch.items())
            print(f'  [DRY-RUN] {ref.id}: {parts}')
        return len(writes)

    batch = db.batch()
    for ref, patch in writes:
        batch.update(ref, patch)
    commit_with_retry(batch, label)
    for ref, patch in writes:
        parts = ', '.join(f'{k}={v!r}' for k, v in patch.items())
        print(f'  [LIVE]    {ref.id}: {parts}')
    return len(writes)


def fix_spread(db, sport: str | None, dry_run: bool, limit: int | None) -> int:
    """Restore vegasSpread (and spreadEdge) from spread-archive.json for null-spread docs."""
    archive = spread_archive.load()
    if not archive:
        print('[Repair:spread] Spread archive is empty — nothing to restore from.')
        return 0

    scanned   = 0
    patched   = 0
    no_arch   = 0
    pending_w: list[tuple] = []

    for snap in _stream(db, sport):
        scanned += 1
        d = snap.to_dict() or {}
        if d.get('vegasSpread') is not None:
            continue
        arc = archive.get(snap.id, {})
        vs  = arc.get('vegasSpread')
        if vs is None:
            no_arch += 1
            continue

        patch: dict = {'vegasSpread': vs}
        se = arc.get('spreadEdge')
        if se is not None:
            patch['spreadEdge'] = se

        pending_w.append((snap.reference, patch))

        if len(pending_w) >= BATCH_SIZE:
            patched += _flush_batch(db, pending_w, 'repair:spread', dry_run)
            pending_w = []
            if limit and patched >= limit:
                break

    patched += _flush_batch(db, pending_w, 'repair:spread', dry_run)
    if limit:
        patched = min(patched, limit)

    print(f'[Repair:spread] Scanned {scanned} | patched {patched} | '
          f'no-archive {no_arch} | dry_run={dry_run}')
    return patched


def fix_backfilled(db, sport: str | None, dry_run: bool, limit: int | None) -> int:
    """Add predictionBackfilled=True to completed docs that have a prediction but lack the flag."""
    scanned   = 0
    patched   = 0
    pending_w: list[tuple] = []

    for snap in _stream(db, sport):
        scanned += 1
        d = snap.to_dict() or {}
        # Only completed games that already have a prediction
        if d.get('actualHomeScore') is None:
            continue
        if d.get('predictedHomeScore') is None:
            continue
        if d.get('predictionBackfilled') is not None:
            continue   # already flagged

        pending_w.append((snap.reference, {'predictionBackfilled': True}))

        if len(pending_w) >= BATCH_SIZE:
            patched += _flush_batch(db, pending_w, 'repair:backfilled', dry_run)
            pending_w = []
            if limit and patched >= limit:
                break

    patched += _flush_batch(db, pending_w, 'repair:backfilled', dry_run)
    if limit:
        patched = min(patched, limit)

    print(f'[Repair:backfilled] Scanned {scanned} | patched {patched} | dry_run={dry_run}')
    return patched


def main():
    ap = argparse.ArgumentParser(
        description='Repair missing Firestore fields (dry-run by default).')
    ap.add_argument('--fix-spread',      action='store_true',
                    help='Restore vegasSpread from spread archive')
    ap.add_argument('--fix-backfilled',  action='store_true',
                    help='Add predictionBackfilled=True to completed docs that lack it')
    ap.add_argument('--sport',           metavar='SPORT',
                    help='Filter by sport name (NBA, NFL, NCAAM, NCAAF, NHL)')
    ap.add_argument('--limit',           type=int, default=None,
                    help='Stop after N docs patched (safety cap; default: unlimited)')
    ap.add_argument('--live',            action='store_true',
                    help='Write to Firestore.  Omitting this flag is a dry-run.')
    args = ap.parse_args()

    if not args.fix_spread and not args.fix_backfilled:
        ap.error('Specify at least one of --fix-spread or --fix-backfilled.')

    dry_run = not args.live
    if dry_run:
        print('[Repair] DRY-RUN mode — no Firestore writes will occur.  Pass --live to write.')
    else:
        print('[Repair] LIVE mode — Firestore writes are ENABLED.')

    if args.sport:
        print(f'[Repair] Sport filter: {args.sport}')
    if args.limit:
        print(f'[Repair] Patch limit: {args.limit}')

    db, app, firebase_admin = _init_firestore()
    try:
        if args.fix_spread:
            fix_spread(db, args.sport, dry_run, args.limit)
        if args.fix_backfilled:
            fix_backfilled(db, args.sport, dry_run, args.limit)
    finally:
        firebase_admin.delete_app(app)


if __name__ == '__main__':
    main()

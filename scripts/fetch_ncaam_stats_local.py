"""
Local-only script: fetch NCAAM stats from Barttorvik and upload to Firebase Storage.

Run this from your laptop when Barttorvik is accessible (it blocks GitHub Actions IPs).
The uploaded CSV is used as a fallback by fetch_ncaam_stats.py in GitHub Actions.

Usage:
  export FIREBASE_SERVICE_ACCOUNT=$(cat /path/to/service-account.json)
  python scripts/fetch_ncaam_stats_local.py

Or on Windows:
  $env:FIREBASE_SERVICE_ACCOUNT = Get-Content C:\\path\\to\\service-account.json -Raw
  python scripts/fetch_ncaam_stats_local.py

Requires:
  FIREBASE_SERVICE_ACCOUNT  - Firebase service account JSON string (env var)
"""

import json
import os
import subprocess
import sys

_SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPTS)

import fetch_ncaam_stats


def upload_to_storage(local_path: str) -> None:
    sa_json = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')
    if not sa_json:
        print('[NCAAM Local] FIREBASE_SERVICE_ACCOUNT not set — cannot upload.')
        sys.exit(1)
    try:
        import firebase_admin
        from firebase_admin import credentials, storage as fb_storage
    except ImportError:
        print('[NCAAM Local] firebase-admin not installed — cannot upload.')
        sys.exit(1)

    cred   = credentials.Certificate(json.loads(sa_json))
    app    = firebase_admin.initialize_app(cred, {'storageBucket': fetch_ncaam_stats.BUCKET})
    bucket = fb_storage.bucket()
    blob   = bucket.blob(fetch_ncaam_stats.STORAGE_BLOB_NAME)
    blob.cache_control = 'no-cache, no-store, must-revalidate'
    blob.upload_from_filename(local_path, content_type='text/csv')
    firebase_admin.delete_app(app)
    print(f'[NCAAM Local] Uploaded {fetch_ncaam_stats.STORAGE_BLOB_NAME}'
          f' -> gs://{fetch_ncaam_stats.BUCKET}/{fetch_ncaam_stats.STORAGE_BLOB_NAME}')


def main():
    result = subprocess.run(
        [sys.executable, os.path.join(_SCRIPTS, 'fetch_ncaam_stats.py')],
        check=False,
    )
    if result.returncode != 0:
        print(f'[NCAAM Local] fetch_ncaam_stats.py exited {result.returncode} — aborting upload.')
        sys.exit(result.returncode)

    if not os.path.exists(fetch_ncaam_stats.OUTPUT):
        print('[NCAAM Local] CSV not written by fetch step — aborting upload.')
        sys.exit(1)

    upload_to_storage(fetch_ncaam_stats.OUTPUT)
    print('[NCAAM Local] Done. GitHub Actions will use this CSV as a fallback next run.')


if __name__ == '__main__':
    main()

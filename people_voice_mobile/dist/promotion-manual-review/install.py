#!/usr/bin/env python3
"""Apply a checked update to the existing service, preserving unrelated code."""
import argparse
import datetime
import json
import os
from pathlib import Path
import shutil
import tempfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('app', type=Path, help='Path to the existing podcast_service/app.py')
parser.add_argument('--apply', action='store_true', help='Apply after verifying; default only checks')
args = parser.parse_args()
target = args.app.resolve(strict=True)
source = target.read_text()
if '@app.post("/promotions/requests", status_code=201)' in source:
    raise SystemExit('The request endpoint already exists. No files changed; review the installed version.')
updated = source
changes = json.loads(Path(__file__).with_name('changes.json').read_text())
for number, change in enumerate(changes, 1):
    if updated.count(change['before']) != 1:
        raise SystemExit('Version differs from the verified service (block %s). No files changed. Send the server source for adaptation, without secrets.' % number)
    updated = updated.replace(change['before'], change['after'], 1)
compile(updated, str(target), 'exec')
print('Compatible service; %s changes validated.' % len(changes))
if not args.apply:
    raise SystemExit('Check only. Repeat with --apply to install.')
stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
backup = target.with_name(target.name + '.backup-' + stamp)
shutil.copy2(target, backup)
fd, name = tempfile.mkstemp(prefix='.promotion-update-', dir=target.parent)
try:
    with os.fdopen(fd, 'w') as f:
        f.write(updated)
        f.flush()
        os.fsync(f.fileno())
    shutil.copystat(target, name)
    stat = target.stat()
    if hasattr(os, 'chown') and os.geteuid() == 0:
        os.chown(name, stat.st_uid, stat.st_gid)
    os.replace(name, target)
finally:
    if os.path.exists(name): os.unlink(name)
print('Installed. Backup:', backup)
print('Restart or rebuild the service using your existing deployment procedure.')

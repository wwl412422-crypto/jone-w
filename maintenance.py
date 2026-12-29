"""Integrity-checked SQLite online backup and offline restore."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import argparse
import sqlite3

from storage import BEIJING, DB, ROOT, process_lock


def copy_database(source, target):
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as src:
        if src.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('Source database failed integrity_check')
        tables = {row[0] for row in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'config', 'uploads', 'merchant', 'ns30_terminal_asset', 'jl_batch'} <= tables:
            raise ValueError('Source is not an initialized PostalData database')
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
            if dst.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise ValueError('Destination failed integrity_check')


def backup():
    directory = ROOT / 'backups'
    directory.mkdir(exist_ok=True)
    stamp = datetime.now(BEIJING).strftime('%Y%m%d-%H%M%S-%f')
    target = directory / f'postal-{stamp}.sqlite'
    copy_database(DB, target)
    print(target)


def restore(source):
    if source == DB:
        raise ValueError('Select a backup file')
    with process_lock('web'), process_lock('sync'):
        if DB.exists():
            backup()
        copy_database(source, DB)
        print(DB)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['backup', 'restore'])
    parser.add_argument('source', nargs='?', type=Path)
    args = parser.parse_args()
    if args.action == 'backup':
        backup()
    elif args.source is None:
        parser.error('Restore requires the path to a backup.')
    else:
        restore(args.source.resolve(strict=True))

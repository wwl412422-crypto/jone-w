"""Canonical PostalData database and Windows process locks."""
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import os
if os.name == 'nt':
    import msvcrt
else:
    import fcntl
import secrets
import sqlite3
from zoneinfo import ZoneInfo

from engine import init_engine
from jl_sync import init as init_sync
from ns30_inventory import init_inventory

ROOT = Path(__file__).resolve().parent
DB = ROOT / 'data' / 'postal.sqlite'
BEIJING = ZoneInfo('Asia/Shanghai')


def db():
    connection = sqlite3.connect(DB, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=ON')
    return connection


@contextmanager
def process_lock(name, *, wait=False):
    """Serialize database/browser jobs; optionally wait for the current owner."""
    DB.parent.mkdir(exist_ok=True)
    with (DB.parent / (name + '.lock')).open('a+b') as handle:
        while True:
            try:
                if os.name == 'nt':
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    operation = fcntl.LOCK_EX if wait else (fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(handle.fileno(), operation)
                break
            except OSError as exc:
                if wait:
                    import time
                    time.sleep(.5)
                    continue
                raise SystemExit(f'PostalData {name} is already running.') from exc
        try:
            yield
        finally:
            if os.name == 'nt':
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def initialize():
    for directory in (DB.parent, ROOT / 'logs', ROOT / 'backups'):
        directory.mkdir(exist_ok=True)
    with db() as connection:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS config(k TEXT PRIMARY KEY,v TEXT);
            CREATE TABLE IF NOT EXISTS uploads(
                id INTEGER PRIMARY KEY,kind INTEGER,name TEXT,stamp TEXT,
                digest TEXT,rows INTEGER,headers TEXT,body TEXT,UNIQUE(kind,digest)
            );
        """)
        init_engine(connection)
        init_sync(connection)
        init_inventory(connection)
        connection.executemany('INSERT OR IGNORE INTO config VALUES (?,?)', [
            ('secret', secrets.token_hex(32)),
            ('sync_first_day', datetime.now(BEIJING).date().isoformat()),
        ])

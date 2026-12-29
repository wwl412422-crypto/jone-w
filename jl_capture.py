"""Independent SQLite store for validated JiaLian observations."""
from pathlib import Path


def attach_capture_store(connection, path):
    connection.execute('ATTACH DATABASE ? AS jl_capture', (str(Path(path)),))
    with connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS jl_capture.merchant_capture(
            period TEXT NOT NULL, merchant_no TEXT NOT NULL, merchant_name TEXT,
            bank_manager TEXT NOT NULL, joined TEXT DEFAULT '', captured_at TEXT NOT NULL,
            PRIMARY KEY(period, merchant_no))""")
        connection.execute("""CREATE TABLE IF NOT EXISTS jl_capture.terminal_capture(
            period TEXT NOT NULL, merchant_no TEXT NOT NULL, serial TEXT NOT NULL,
            PRIMARY KEY(period, merchant_no, serial),
            FOREIGN KEY(period, merchant_no) REFERENCES merchant_capture(period, merchant_no))""")
        columns = {row[1] for row in connection.execute('PRAGMA jl_capture.table_info(merchant_capture)')}
        if 'joined' not in columns:
            connection.execute("ALTER TABLE jl_capture.merchant_capture ADD COLUMN joined TEXT DEFAULT ''")


def save_capture(connection, period, mid, name, manager, serials, joined=''):
    connection.execute("""INSERT INTO jl_capture.merchant_capture
        (period,merchant_no,merchant_name,bank_manager,joined,captured_at)
        VALUES(?,?,?,?,?,datetime('now'))
        ON CONFLICT(period,merchant_no) DO UPDATE SET
        merchant_name=excluded.merchant_name,bank_manager=excluded.bank_manager,
        joined=coalesce(nullif(excluded.joined,''),jl_capture.merchant_capture.joined),
        captured_at=excluded.captured_at""", (period, mid, name, manager, joined))
    connection.execute('DELETE FROM jl_capture.terminal_capture WHERE period=? AND merchant_no=?',
                       (period, mid))
    connection.executemany('INSERT INTO jl_capture.terminal_capture VALUES(?,?,?)',
                           ((period, mid, serial) for serial in serials))

"""Durable staging for an authorized merchant source adapter."""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def init(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS jl_batch(
            period TEXT PRIMARY KEY, cursor TEXT, listed INTEGER NOT NULL DEFAULT 0,
            error TEXT, attempts INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS jl_task(
            period TEXT NOT NULL REFERENCES jl_batch(period), mid TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT, PRIMARY KEY(period,mid));
        CREATE TABLE IF NOT EXISTS jl_merchant(
            mid TEXT PRIMARY KEY, name TEXT, manager TEXT, serials TEXT, period TEXT NOT NULL, joined TEXT DEFAULT '');
    """)
    columns = {row[1] for row in conn.execute('PRAGMA table_info(jl_merchant)')}
    if 'joined' not in columns:
        conn.execute("ALTER TABLE jl_merchant ADD COLUMN joined TEXT DEFAULT ''")


def enqueue(conn, first_day, now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo('Asia/Shanghai'))
    due = now.date() - timedelta(days=1 if now.hour >= 3 else 2)
    with conn:
        conn.execute("INSERT OR IGNORE INTO jl_batch(period) VALUES ('full')")
        while first_day <= due:
            conn.execute("INSERT OR IGNORE INTO jl_batch(period) VALUES (?)", (first_day.isoformat(),))
            first_day += timedelta(days=1)


class AuthorizationRequired(Exception):
    pass


def run_batch(conn, period, source, *, capture=False):
    """Run one batch using a single worker and an explicitly configured source."""
    batch = conn.execute('SELECT cursor,listed FROM jl_batch WHERE period=?', (period,)).fetchone()
    cursor, listed = batch
    if not listed:
        try:
            mids, next_cursor = source.list_page(period, cursor)
            if next_cursor is not None and next_cursor == cursor:
                raise ValueError('Repeated cursor')
            mids = list(mids)
            if any(not isinstance(mid, str) or not mid.strip() for mid in mids):
                raise ValueError('Missing merchant number')
        except AuthorizationRequired:
            with conn:
                conn.execute("UPDATE jl_batch SET error='需要登录' WHERE period=?", (period,))
            raise
        except Exception as exc:
            with conn:
                reason = str(exc).strip() or exc.__class__.__name__
                conn.execute("UPDATE jl_batch SET error=?,attempts=attempts+1 WHERE period=?",
                             (f'列表读取失败：{reason[:200]}', period))
            raise
        with conn:
            conn.executemany('INSERT OR IGNORE INTO jl_task(period,mid) VALUES (?,?)',
                             [(period, mid.strip()) for mid in mids])
            conn.execute('UPDATE jl_batch SET cursor=?,listed=?,error=NULL,attempts=0 WHERE period=?',
                         (next_cursor, next_cursor is None, period))
    tasks = conn.execute("""SELECT mid FROM jl_task
        WHERE period=? AND status<>'done' AND attempts<3 ORDER BY mid""", (period,)).fetchall()
    for (mid,) in tasks:
        try:
            detail = source.detail(mid)
            if detail['mid'] != mid or detail['partner'] != '邮政金融局':
                raise ValueError('Unexpected merchant or partner')
            name = clean(detail.get('name'))
            manager = clean(detail.get('manager'))
            serials = sorted({value for item in detail.get('serials') or [] if (value := clean(item))})
            if not manager or not serials:
                raise ValueError('Incomplete detail')
        except AuthorizationRequired:
            with conn:
                conn.execute("UPDATE jl_batch SET error='需要登录' WHERE period=?", (period,))
            raise
        except Exception as exc:
            with conn:
                reason = str(exc).strip() or exc.__class__.__name__
                conn.execute("""UPDATE jl_task SET status='failed',attempts=attempts+1,error=?
                    WHERE period=? AND mid=?""", (f'详情读取或校验失败：{reason[:200]}', period, mid))
            continue
        with conn:
            existing = conn.execute(
                'SELECT name,manager,serials,period,joined FROM jl_merchant WHERE mid=?', (mid,)
            ).fetchone()
            old_serials = []
            if existing:
                try:
                    old_serials = json.loads(existing[2] or '[]')
                except (TypeError, ValueError):
                    old_serials = []
            # 同一商户号的机身号采用并集，允许多个终端并行存在；重复机身号自动去重。
            merged_serials = sorted({clean(value) for value in old_serials + serials if clean(value)})
            is_newer = (not existing or existing[3] == 'full' or period == 'full' or period >= existing[3])
            if capture:
                from jl_capture import save_capture
                save_capture(conn, period, mid, name, manager, serials, clean(detail.get('joined')) or '')
            if is_newer:
                conn.execute("""INSERT INTO jl_merchant(mid,name,manager,serials,period,joined) VALUES (?,?,?,?,?,?)
                    ON CONFLICT(mid) DO UPDATE SET name=coalesce(excluded.name,jl_merchant.name),
                    manager=coalesce(excluded.manager,jl_merchant.manager),serials=excluded.serials,
                    period=excluded.period,joined=coalesce(nullif(excluded.joined,''),jl_merchant.joined)""",
                             (mid, name, manager, json.dumps(merged_serials, ensure_ascii=False), period,
                              clean(detail.get('joined')) or ''))
            elif existing:
                conn.execute('UPDATE jl_merchant SET serials=? WHERE mid=?',
                             (json.dumps(merged_serials, ensure_ascii=False), mid))
            sync_merchant_mapping(conn, mid, manager)
            conn.execute("""UPDATE jl_task SET status='done',attempts=attempts+1,error=NULL
                WHERE period=? AND mid=?""", (period, mid))
            conn.execute('UPDATE jl_batch SET error=NULL WHERE period=?', (period,))


def clean(value):
    if isinstance(value, str) and value.strip() not in ('', '-', '--', '多台终端'):
        return value.strip()


def sync_merchant_mapping(conn, mid, manager):
    """Keep merchant organization fields synchronized from the branch master."""
    row = conn.execute(
        'SELECT city, county, branch FROM organization_mapping WHERE branch=?',
        (clean(manager) or '',)
    ).fetchone()
    if row:
        conn.execute('''INSERT INTO merchant_mapping(mid,city,county,branch,source)
            VALUES(?,?,?,?,?) ON CONFLICT(mid) DO UPDATE SET city=excluded.city,
            county=excluded.county, branch=excluded.branch, source=excluded.source''',
                     (mid, row['city'], row['county'], row['branch'], '机构映射匹配'))
        conn.execute('DELETE FROM merchant_unmatched WHERE mid=?', (mid,))
    else:
        conn.execute('INSERT OR REPLACE INTO merchant_unmatched(mid,manager) VALUES(?,?)',
                     (mid, clean(manager) or ''))


def retry(conn, period):
    with conn:
        conn.execute("""UPDATE jl_task SET status='pending',attempts=0,error=NULL
            WHERE period=? AND status='failed'""", (period,))
        conn.execute('UPDATE jl_batch SET attempts=0,error=NULL WHERE period=?', (period,))


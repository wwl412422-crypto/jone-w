"""手工同步嘉联合伙人“我的机具”库存数据。"""
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import closing

from jl_source_v2 import JiaLianSource
from jl_sync import AuthorizationRequired
from ns30_inventory import sync_merchant_info_ns30, sync_inventory_relations
from storage import DB, db, process_lock
from manual_inventory_status import update_status


def sync_once(run_id=None):
    if not run_id:
        return _sync_once(None)
    update_status(run_id, status='running', stage='连接嘉联会话并读取库存列表', error='')
    try:
        result = _sync_once(run_id)
    except Exception as exc:
        update_status(run_id, status='failed', stage='更新失败', finished_at=datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds'), error=str(exc)[:1000])
        raise
    count = result[0] if isinstance(result, tuple) else int(result or 0)
    update_status(run_id, status='completed', stage='库存已写入并完成关系重建', record_count=count,
                  finished_at=datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds'), error='')
    return result


def _sync_once(run_id=None):
    if not DB.is_file():
        return 0
    with process_lock('sync'), closing(db()) as c:
        c.execute("""CREATE TABLE IF NOT EXISTS jialian_inventory_capture(
            serial TEXT PRIMARY KEY, model TEXT, status TEXT, account TEXT,
            payload TEXT NOT NULL, captured_at TEXT NOT NULL)""")
        # Use the same visible, authorized Chrome session flow as the latest
        # merchant collector.  If the session is expired, leave the browser
        # open for manual login instead of silently creating a new session.
        source = JiaLianSource(headless=False)
        try:
            if not source.check_session():
                source.page.goto('https://agent.jlpay.com/', wait_until='domcontentloaded')
                source.page.wait_for_url(
                    re.compile(r'^https://agent\.jlpay\.com/p/agent/home(?:[?#].*)?$'),
                    timeout=300000,
                )
                source.page.wait_for_timeout(5000)
                if not source.check_session():
                    raise AuthorizationRequired('需要登录')
            try:
                rows, summary = source.inventory_rows(session_checked=True)
            except AuthorizationRequired:
                print('嘉联专用 Chrome 会话已失效，请人工登录后重试。')
                if run_id:
                    raise
                return 0
            if run_id:
                update_status(run_id, stage=f'已读取 {len(rows)} 台设备，正在更新本地库存', record_count=len(rows))
        finally:
            source.close()
        stamp = datetime.now().isoformat(timespec='seconds')
        new_serials = set()
        count = 0
        for row in rows:
            serial = str(row.get('physn') or '').strip()
            if not serial:
                continue
            new_serials.add(serial)
            model = str(row.get('model') or '').strip()
            # 嘉联记录只要有绑定时间，就按已绑定处理；保存为本地绑定日期。
            raw_bind_time = row.get('bindTime') or row.get('firstBindTime') or ''
            bind_date = ''
            if raw_bind_time:
                try:
                    value = float(raw_bind_time)
                    bind_date = datetime.fromtimestamp(value / 1000 if value > 100000000000 else value, ZoneInfo('Asia/Shanghai')).date().isoformat()
                except (TypeError, ValueError, OSError, OverflowError):
                    bind_date = str(raw_bind_time).strip()[:10]
            # bindTime 是判定绑定的权威字段，优先于库存状态码。
            asset_status = 'active' if bind_date else ('returned' if str(row.get('status') or '').strip() in {'4', '撤机', '注销', '已注销'} else 'in_stock')
            c.execute("""INSERT INTO jialian_inventory_capture
                (serial,model,status,account,payload,captured_at) VALUES(?,?,?,?,?,?)
                ON CONFLICT(serial) DO UPDATE SET model=excluded.model,status=excluded.status,
                account=excluded.account,payload=excluded.payload,captured_at=excluded.captured_at""",
                      (serial, model, str(row.get('status') or ''), '13216718111a',
                       json.dumps(row, ensure_ascii=False), stamp))
            # 同步嘉联撤机状态；正常设备保留本地已启用状态，避免同步覆盖启用记录。
            c.execute("""INSERT INTO ns30_terminal_asset
                (serial,status,city,county,branch,source,installed,created_at,updated_at,model,partner_model)
                VALUES(?,?,'','','','嘉联合伙人后台数据（手工获取）',?,?,?, ?,?)
                ON CONFLICT(serial) DO UPDATE SET partner_model=excluded.partner_model,
                model=CASE WHEN ns30_terminal_asset.source='人工导入数据' THEN ns30_terminal_asset.model ELSE excluded.model END,
                status=CASE
                WHEN excluded.installed<>'' THEN 'active'
                WHEN excluded.status='returned' THEN 'returned'
                WHEN ns30_terminal_asset.status='active' THEN 'active'
                ELSE excluded.status END,
                source=CASE WHEN ns30_terminal_asset.source='人工导入数据' THEN ns30_terminal_asset.source ELSE excluded.source END,
                installed=CASE WHEN excluded.installed<>'' THEN excluded.installed ELSE ns30_terminal_asset.installed END,
                updated_at=excluded.updated_at""",
                      (serial, asset_status, bind_date, stamp, stamp, model, model))
            count += 1
        # Rebuild the unified inventory relationships before returning so the
        # next page view immediately reflects the newly collected data.
        sync_merchant_info_ns30(c)
        sync_inventory_relations(c)
        # The partner inventory response is authoritative.  Old partner-only
        # serials absent from this response are removed from current stock;
        # retain them as returned history rather than letting them reappear.
        old_rows = c.execute(
            "SELECT serial FROM ns30_terminal_asset WHERE source='嘉联合伙人后台数据（手工获取）'"
        ).fetchall()
        stale = [row[0] for row in old_rows if row[0] not in new_serials]
        if stale:
            c.executemany(
                "UPDATE ns30_terminal_asset SET status='returned', merchant_mid='', warehouse_key=NULL, city='', county='', branch='', updated_at=? WHERE serial=? AND source='嘉联合伙人后台数据（手工获取）'",
                [(stamp, serial) for serial in stale],
            )
            c.executemany("DELETE FROM jialian_inventory_capture WHERE serial=?", [(serial,) for serial in stale])
        c.commit()
        return count, summary


if __name__ == '__main__':
    print(sync_once())

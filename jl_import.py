"""Materialize verified JiaLian details without overwriting manually managed records."""
import json
from collections import defaultdict

from engine import s, ns30_serials
from ns30_inventory import ensure_org_warehouses, now


def apply_verified_merchants(connection):
    branches = defaultdict(set)
    for body, in connection.execute('SELECT body FROM uploads WHERE kind=1'):
        for row in json.loads(body):
            org = tuple(s(row.get(key)) for key in ('市公司名称', '区县名称', '网点名称'))
            if all(org):
                branches[org[2]].add(org)

    devices = defaultdict(set)
    for mid, name, manager, serials, joined in connection.execute(
        'SELECT mid,name,manager,serials,coalesce(joined,\'\') FROM jl_merchant'
    ):
        connection.execute("""INSERT INTO merchant(mid,name,joined) VALUES(?,?,?)
            ON CONFLICT(mid) DO UPDATE SET name=excluded.name,
            joined=CASE WHEN excluded.joined<>'' THEN excluded.joined ELSE merchant.joined END
            WHERE excluded.name<>'' OR excluded.joined<>''""", (mid, name or '', joined or ''))
        excluded = connection.execute('SELECT 1 FROM merchant_excluded WHERE mid=?', (mid,)).fetchone()
        if excluded:
            continue
        existing = connection.execute('SELECT city,county,branch,source FROM merchant_mapping WHERE mid=?',
                                      (mid,)).fetchone()
        choices = branches[s(manager)]
        if existing and existing[3] != '嘉联自动匹配':
            org = tuple(s(value) for value in existing[:3])
        elif len(choices) == 1:
            org = next(iter(choices))
            connection.execute("""INSERT INTO merchant_mapping VALUES(?,?,?,?,'嘉联自动匹配')
                ON CONFLICT(mid) DO UPDATE SET city=excluded.city,county=excluded.county,branch=excluded.branch
                WHERE merchant_mapping.source='嘉联自动匹配'""", (mid, *org))
        else:
            org = ('', '', '')
            connection.execute("DELETE FROM merchant_mapping WHERE mid=? AND source='嘉联自动匹配'", (mid,))
        if all(org):
            connection.execute('DELETE FROM merchant_unmatched WHERE mid=?', (mid,))
            ensure_org_warehouses(connection, *org)
        else:
            connection.execute("""INSERT INTO merchant_unmatched VALUES(?,?)
                ON CONFLICT(mid) DO UPDATE SET manager=excluded.manager""", (mid, s(manager)))

        for serial in json.loads(serials):
            # Composite fields can contain NS30 plus OQR/SQR; materialize only strict NS30 IDs.
            for key in ns30_serials(serial):
                devices[key].add((mid, org))

    stamp = now()
    for serial, candidates in devices.items():
        if len(candidates) != 1:
            connection.execute("""INSERT INTO data_issue(kind,detail)
                SELECT '嘉联设备冲突',? WHERE NOT EXISTS(
                SELECT 1 FROM data_issue WHERE kind='嘉联设备冲突' AND detail=?)""", (serial, serial))
            continue
        mid, org = next(iter(candidates))
        joined = connection.execute('SELECT joined FROM merchant WHERE mid=?', (mid,)).fetchone()
        # 统计明细以商户号绑定的机身号为唯一终端键；统计日期由商户入网日期提供。
        connection.execute(
            'INSERT OR REPLACE INTO terminal_ns30(serial,mid,installed) VALUES(?,?,?)',
            (serial, mid, (joined[0] if joined else '') or '')
        )
        connection.execute("""INSERT OR IGNORE INTO ns30_terminal_asset
            (serial,status,city,county,branch,source,created_at,updated_at)
            VALUES(?,'active',?,?,?,'嘉联合伙人后台数据（手工获取）',?,?)""", (serial, *org, stamp, stamp))
        connection.execute("""UPDATE ns30_terminal_asset SET city=?,county=?,branch=?,updated_at=?
            WHERE serial=? AND source='嘉联合伙人后台数据（手工获取）' AND status='active'
            AND (city<>? OR county<>? OR branch<>?)""", (*org, stamp, serial, *org))

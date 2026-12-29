"""NS30 inventory ledger for PostalData. All mutations are transactional."""
from __future__ import annotations
import sqlite3
import json
import re
from collections import defaultdict
from datetime import datetime

class InventoryError(ValueError):
    pass

def now():
    return datetime.now().isoformat(timespec='seconds')

def is_excluded_city(value):
    """湘邮数据中宁波市公司不纳入库存及统计。"""
    return '宁波' in str(value or '').replace(' ', '')

def init_inventory(c: sqlite3.Connection, *, schema=True):
    if schema:
        c.executescript('''
    CREATE TABLE IF NOT EXISTS ns30_warehouse(
      warehouse_key TEXT PRIMARY KEY, level TEXT NOT NULL CHECK(level IN ('pool','city','county','branch')),
      city TEXT NOT NULL DEFAULT '', county TEXT NOT NULL DEFAULT '', branch TEXT NOT NULL DEFAULT '',
      name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS ns30_terminal_asset(
      serial TEXT PRIMARY KEY, status TEXT NOT NULL CHECK(status IN ('in_stock','active','returned','damaged','lost','pending_review')),
      warehouse_key TEXT, city TEXT NOT NULL DEFAULT '', county TEXT NOT NULL DEFAULT '', branch TEXT NOT NULL DEFAULT '',
      original_warehouse_key TEXT, source TEXT NOT NULL DEFAULT '', installed TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      FOREIGN KEY(warehouse_key) REFERENCES ns30_warehouse(warehouse_key)
    );
    CREATE TABLE IF NOT EXISTS ns30_inventory_flow(
      id INTEGER PRIMARY KEY AUTOINCREMENT, event_key TEXT UNIQUE NOT NULL, serial TEXT NOT NULL,
      event_type TEXT NOT NULL, from_warehouse TEXT, to_warehouse TEXT, reason TEXT NOT NULL DEFAULT '',
      operator TEXT NOT NULL DEFAULT '', stamp TEXT NOT NULL, note TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS ns30_adjustment(
      id INTEGER PRIMARY KEY AUTOINCREMENT, adjustment_key TEXT UNIQUE NOT NULL,
      warehouse_key TEXT NOT NULL, before_qty INTEGER NOT NULL, after_qty INTEGER NOT NULL,
      delta INTEGER NOT NULL, reason TEXT NOT NULL, operator TEXT NOT NULL, stamp TEXT NOT NULL,
      serials_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'completed'
    );
    CREATE TABLE IF NOT EXISTS ns30_activation(
      serial TEXT PRIMARY KEY, city TEXT NOT NULL DEFAULT '', county TEXT NOT NULL DEFAULT '',
      branch TEXT NOT NULL DEFAULT '', activated_at TEXT NOT NULL, source TEXT NOT NULL DEFAULT '',
      FOREIGN KEY(serial) REFERENCES ns30_terminal_asset(serial)
    );
    CREATE INDEX IF NOT EXISTS idx_ns30_asset_wh_status ON ns30_terminal_asset(warehouse_key,status);
    CREATE INDEX IF NOT EXISTS idx_ns30_asset_org ON ns30_terminal_asset(city,county,branch,status);
    CREATE INDEX IF NOT EXISTS idx_ns30_flow_serial ON ns30_inventory_flow(serial,stamp);
    ''')
        if 'model' not in {row[1] for row in c.execute('PRAGMA table_info(ns30_terminal_asset)')}:
            c.execute("ALTER TABLE ns30_terminal_asset ADD COLUMN model TEXT NOT NULL DEFAULT ''")
        if 'merchant_mid' not in {row[1] for row in c.execute('PRAGMA table_info(ns30_terminal_asset)')}:
            c.execute("ALTER TABLE ns30_terminal_asset ADD COLUMN merchant_mid TEXT NOT NULL DEFAULT ''")
        columns={row[1] for row in c.execute('PRAGMA table_info(ns30_terminal_asset)')}
        if 'partner_model' not in columns:
            c.execute("ALTER TABLE ns30_terminal_asset ADD COLUMN partner_model TEXT NOT NULL DEFAULT ''")
        if 'category' not in columns:
            c.execute("ALTER TABLE ns30_terminal_asset ADD COLUMN category TEXT NOT NULL DEFAULT ''")
        if 'qr_linked' not in columns:
            c.execute("ALTER TABLE ns30_terminal_asset ADD COLUMN qr_linked INTEGER NOT NULL DEFAULT 0")
    # Unallocated stock pool: an asset holding location, not a physical city warehouse.
    c.execute("INSERT OR IGNORE INTO ns30_warehouse VALUES('POSTAL_POOL','pool','','','','邮政总库存待分配',1,?)", (now(),))
    # 清理历史湘邮宁波资产；上传原始记录保留，但不再进入统一库存统计。
    ningbo = [r[0] for r in c.execute("SELECT serial FROM ns30_terminal_asset WHERE source='湘邮数据（导入）' AND city LIKE '%宁波%'").fetchall()]
    if ningbo:
        c.executemany('DELETE FROM ns30_activation WHERE serial=?', [(s,) for s in ningbo])
        c.executemany('DELETE FROM ns30_terminal_asset WHERE serial=? AND source=\'湘邮数据（导入）\'', [(s,) for s in ningbo])
    # Build actual org warehouses from the existing merchant mapping table.
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='merchant_mapping'").fetchone():
        for city, county, branch in c.execute("SELECT DISTINCT city,county,branch FROM merchant_mapping WHERE coalesce(city,'')<>''"):
            ensure_org_warehouses(c, city, county, branch)
    # Seed historical NS30 devices as already activated; never deduct stock a second time.
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='terminal_ns30'").fetchone():
        rows = c.execute('''SELECT t.serial,t.installed,m.city,m.county,m.branch
                            FROM terminal_ns30 t LEFT JOIN merchant_mapping m ON m.mid=t.mid
                            WHERE coalesce(t.serial,'')<>'' ''').fetchall()
        for serial, installed, city, county, branch in rows:
            city, county, branch = city or '', county or '', branch or ''
            c.execute('''INSERT OR IGNORE INTO ns30_terminal_asset
              (serial,status,warehouse_key,city,county,branch,original_warehouse_key,source,installed,created_at,updated_at)
              VALUES(?,'active',NULL,?,?,?,NULL,'嘉联合伙人后台数据（手工获取）',?,?,?)''',
              (serial, city, county, branch, installed or '', now(), now()))
            c.execute('INSERT OR IGNORE INTO ns30_activation VALUES(?,?,?,?,?,?)',
                      (serial, city, county, branch, installed or now(), '历史终端统计'))

    c.execute("UPDATE ns30_terminal_asset SET model='NS30' WHERE model='' AND source IN ('历史NS30终端统计','嘉联合伙人后台数据（手工获取）')")
    # Relationship rebuilds are triggered after an upload or manual sync.
    # Do not rewrite the large inventory tables on every web-service startup;
    # concurrent launches otherwise hold SQLite write locks and cause 500s.


def sync_merchant_info_ns30(c):
    """将商户信息表全部 NS30 机身号增量归档到终端库存资产表。"""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='uploads'").fetchone():
        return
    mappings={mid:(city,county,branch) for mid,city,county,branch in c.execute(
        "SELECT mid,city,county,branch FROM merchant_mapping WHERE mid NOT IN (SELECT mid FROM merchant_excluded)")}
    entries={}
    for body, in c.execute('SELECT body FROM uploads WHERE kind=0 ORDER BY id'):
        for row in json.loads(body):
            mid=str(row.get('商户号') or '').strip()
            if not re.fullmatch(r'\d{12,18}',mid): continue
            joined=str(row.get('入网时间') or '').strip()[:10]
            for key,value in row.items():
                if '机身号' not in str(key): continue
                for serial in re.split(r'[,，;；\s]+',str(value or '').strip().upper()):
                    if serial.startswith(('NS30','JLYD','OQR')):
                        entries.setdefault(serial,(mid,joined))
    stamp=now()
    for serial,(mid,joined) in entries.items():
        city,county,branch=mappings.get(mid,('','',''))
        c.execute("""INSERT OR IGNORE INTO ns30_terminal_asset
          (serial,status,warehouse_key,city,county,branch,original_warehouse_key,source,installed,created_at,updated_at,model,merchant_mid)
          VALUES(?,'active',NULL,?,?,?,NULL,'嘉联合伙人后台数据（手工获取）',?,?,?,'NS30',?)""",
          (serial,city,county,branch,joined,stamp,stamp,mid))
        c.execute("""UPDATE ns30_terminal_asset SET city=?,county=?,branch=?,installed=CASE WHEN ?<>'' THEN ? ELSE installed END,
          merchant_mid=?,updated_at=?
          WHERE serial=? AND (merchant_mid='' OR source IN ('商户信息表','历史NS30终端统计','嘉联商户终端明细','嘉联合伙人后台数据（手工获取）'))""",
          (city,county,branch,joined,joined,mid,stamp,serial))


def sync_inventory_relations(c):
    """汇总嘉联、湘邮、手工导入和商户机身号，形成统一设备类别。"""
    columns={row[1] for row in c.execute('PRAGMA table_info(ns30_terminal_asset)')}
    if 'category' not in columns:
        return
    upload_stamp = None
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='uploads'").fetchone():
        upload_stamp = c.execute("SELECT max(stamp) FROM uploads WHERE kind=5").fetchone()[0]
    last_stamp = None
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='config'").fetchone():
        last_stamp = c.execute("SELECT v FROM config WHERE k='inventory_relations_stamp'").fetchone()
        last_stamp = last_stamp[0] if last_stamp else None
    # 最新湘邮上传按当前快照同步库存；上传历史仍保留在 uploads 中供审计和历史报表使用。
    if upload_stamp and upload_stamp != last_stamp:
        latest = c.execute("SELECT body FROM uploads WHERE kind=5 ORDER BY id DESC LIMIT 1").fetchone()
        parsed=[]
        if latest:
            for row in json.loads(latest[0]):
                touch_serial=next((str(row.get(k) or '').strip().upper() for k in ('碰一碰终端号','碰一碰设备号','碰一碰机身号','碰一碰终端序列号') if str(row.get(k) or '').strip()),'')
                serial=touch_serial or str(row.get('码牌终端号') or '').strip().upper()
                if not serial: continue
                raw_type=str(row.get('设备类型') or row.get('机具类型') or row.get('设备型号') or row.get('机具型号') or row.get('型号') or '').strip().upper()
                device_category='碰一碰' if touch_serial or raw_type in ('碰一碰','JLYD') else '码牌'
                city=str(row.get('市级公司') or row.get('市分公司') or '').strip()
                if is_excluded_city(city):
                    continue
                county=str(row.get('区县名称') or '').strip()
                branch=str(row.get('网点名称') or '').strip()
                mid=str(row.get('上游商户号') or row.get('微邮付商户号') or '').strip()
                raw_bound=str(row.get('绑定时间') or '').strip()
                bound=raw_bound
                for date_fmt in ('%Y年%m月%d日','%Y-%m-%d','%Y/%m/%d','%Y.%m.%d'):
                    try:
                        bound=datetime.strptime(raw_bound,date_fmt).date().isoformat(); break
                    except ValueError: pass
                parsed.append((serial,device_category,city,county,branch,mid,bound))
        current_serials={item[0] for item in parsed}
        # Never retire the full existing snapshot because a malformed/empty upload was supplied.
        if current_serials:
            c.execute("UPDATE ns30_terminal_asset SET status='returned',updated_at=? WHERE source='湘邮数据（导入）'",(now(),))
            for serial,device_category,city,county,branch,mid,bound in parsed:
                existing=c.execute('SELECT source FROM ns30_terminal_asset WHERE serial=?',(serial,)).fetchone()
                if existing:
                    c.execute("""UPDATE ns30_terminal_asset SET qr_linked=1,
                        status=CASE WHEN source='湘邮数据（导入）' THEN 'active' ELSE status END,
                        category=CASE WHEN source='人工导入数据' AND model IN ('码牌','贴牌') THEN '码牌' WHEN source='人工导入数据' AND model='碰一碰' THEN '碰一碰' WHEN source='人工导入数据' THEN category WHEN ?='碰一碰' THEN '碰一碰' ELSE '码牌' END,
                        city=CASE WHEN source='人工导入数据' THEN city ELSE ? END,
                        county=CASE WHEN source='人工导入数据' THEN county ELSE ? END,
                        branch=CASE WHEN source='人工导入数据' THEN branch ELSE ? END,
                        merchant_mid=CASE WHEN source='人工导入数据' THEN merchant_mid WHEN ?<>'' THEN ? ELSE merchant_mid END,
                        installed=CASE WHEN source='人工导入数据' THEN installed WHEN ?<>'' THEN ? ELSE installed END,
                        updated_at=? WHERE serial=?""",
                        (device_category,city,county,branch,mid,mid,bound,bound,now(),serial))
                else:
                    c.execute("""INSERT INTO ns30_terminal_asset
                        (serial,status,city,county,branch,source,installed,created_at,updated_at,model,merchant_mid,category,qr_linked)
                        VALUES(?,'active',?,?,?,'湘邮数据（导入）',?,?,?,?,?, ?,1)""",
                        (serial,city,county,branch,bound,now(),now(),device_category,mid,device_category))
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='config'").fetchone():
            c.execute("INSERT INTO config(k,v) VALUES('inventory_relations_stamp',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (upload_stamp,))
    # 手工导入的机构和型号优先；嘉联型号只作为补充，不覆盖手工字段。
    c.execute("""UPDATE ns30_terminal_asset SET partner_model=coalesce(nullif(partner_model,''),model)
                 WHERE source='嘉联合伙人后台数据（手工获取）' AND coalesce(model,'')<>''""")
    c.execute("""UPDATE ns30_terminal_asset SET category=CASE
        WHEN source='人工导入数据' AND model IN ('码牌','贴牌') THEN '码牌'
        WHEN source='人工导入数据' AND model='碰一碰' THEN '碰一碰'
        WHEN source='湘邮数据（导入）' AND model='碰一碰' THEN '碰一碰'
        WHEN qr_linked=1 THEN '码牌'
        WHEN upper(coalesce(model,partner_model,''))='NS30' OR upper(serial) LIKE 'NS30%' THEN 'NS30'
        WHEN upper(coalesce(model,partner_model,''))='JLYD' OR upper(serial) LIKE 'JLYD%' THEN '碰一碰'
        WHEN upper(coalesce(model,partner_model,''))='OQR' OR upper(serial) LIKE 'OQR%' THEN '邮政电子码'
        ELSE '其他' END""")
    # 商户没有 NS30、码牌或碰一碰时，其余关联设备统一归入邮政电子码。
    c.execute("""UPDATE ns30_terminal_asset SET category='邮政电子码'
        WHERE coalesce(merchant_mid,'')<>''
          AND category NOT IN ('NS30','碰一碰','码牌')
          AND NOT EXISTS (SELECT 1 FROM ns30_terminal_asset x
                          WHERE x.merchant_mid=ns30_terminal_asset.merchant_mid
                            AND x.category IN ('NS30','碰一碰','码牌'))""")
    # 同一商户只要存在有效设备，其他机身号一并排除出邮政电子码。
    c.execute("""UPDATE ns30_terminal_asset SET category='其他'
        WHERE category='邮政电子码' AND EXISTS (
            SELECT 1 FROM ns30_terminal_asset x
            WHERE x.merchant_mid=ns30_terminal_asset.merchant_mid
              AND x.category IN ('NS30','碰一碰','码牌'))""")
    # 没有嘉联商户号的设备不得归入邮政电子码。
    c.execute("UPDATE ns30_terminal_asset SET category='其他' WHERE category='邮政电子码' AND coalesce(merchant_mid,'')='' ")
    # 在库设备按已知组织归入对应实体仓；已启用/注销设备不占实体库存。
    for serial, city, county, branch in c.execute("""
        SELECT serial,city,county,branch FROM ns30_terminal_asset
        WHERE status='in_stock' AND warehouse_key IS NULL AND coalesce(city,'')<>''
    """).fetchall():
        level = 'branch' if branch else 'county' if county else 'city'
        key = warehouse_for(c, level, city, county, branch)
        c.execute("UPDATE ns30_terminal_asset SET warehouse_key=?,original_warehouse_key=coalesce(original_warehouse_key,?),updated_at=? WHERE serial=?",
                  (key, key, now(), serial))


def sync_terminal_uploads(c):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='uploads'").fetchone():
        return
    terminals = defaultdict(set)
    for body, in c.execute('SELECT body FROM uploads WHERE kind=4'):
        for row in json.loads(body):
            serial = str(row.get('机身设备号') or row.get('机身号') or '').strip().upper()
            if serial not in ('', '-', '--', '多台终端'):
                terminals[serial].add(tuple(str(row.get(key) or '').strip()
                    for key in ('商户号', '机具型号', '装机时间')))
    mappings = {mid: (city, county, branch) for mid, city, county, branch in c.execute(
        'SELECT mid,city,county,branch FROM merchant_mapping WHERE mid NOT IN (SELECT mid FROM merchant_excluded)')}
    stamp = now()
    for serial, entries in terminals.items():
        merchant_ids, models, installed_dates = (
            {entry[index] for entry in entries if entry[index]} for index in range(3))
        if len(merchant_ids) > 1 or len(models) > 1:
            continue
        model = next(iter(models), '')
        installed = min(installed_dates, default='')
        org = tuple(part or '' for part in mappings.get(next(iter(merchant_ids), ''), ('','','')))
        if is_excluded_city(org[0]):
            continue
        c.execute("""INSERT OR IGNORE INTO ns30_terminal_asset
            (serial,status,city,county,branch,source,installed,created_at,updated_at,model)
            VALUES (?,'active',?,?,?,'湘邮数据（导入）',?,?,?,?)""", (serial,*org,installed,stamp,stamp,model))
        c.execute("UPDATE ns30_terminal_asset SET model=? WHERE serial=? AND model='' AND ?<>''",
                  (model,serial,model))
        if installed:
            c.execute("""INSERT OR IGNORE INTO ns30_activation
                SELECT serial,city,county,branch,?,'终端信息表' FROM ns30_terminal_asset
                WHERE serial=? AND source='湘邮数据（导入）' AND status='active'""", (installed,serial))


def ensure_org_warehouses(c, city, county, branch):
    city, county, branch = [str(x or '').strip() for x in (city,county,branch)]
    if not city: raise InventoryError('必须指定地市分公司')
    ck='CITY:'+city
    c.execute('INSERT OR IGNORE INTO ns30_warehouse VALUES(?,?,?,?,?,?,1,?)',(ck,'city',city,'','',city+'总仓',now()))
    if county:
        qk='COUNTY:'+city+'/'+county
        c.execute('INSERT OR IGNORE INTO ns30_warehouse VALUES(?,?,?,?,?,?,1,?)',(qk,'county',city,county,'',county+'仓',now()))
    else: qk=None
    if branch and not county:
        raise InventoryError('网点仓必须指定所属区县')
    if branch:
        bk='BRANCH:'+city+'/'+(county or '')+'/'+branch
        c.execute('INSERT OR IGNORE INTO ns30_warehouse VALUES(?,?,?,?,?,?,1,?)',(bk,'branch',city,county,branch,branch+'网点仓',now()))
    else: bk=None
    return ck,qk,bk

def warehouse_for(c, level, city, county='', branch=''):
    ck,qk,bk=ensure_org_warehouses(c,city,county,branch)
    if level in ('county','branch') and not county: raise InventoryError('区县仓和网点仓必须指定区县')
    if level=='branch' and not branch: raise InventoryError('网点仓必须指定网点')
    key={'city':ck,'county':qk,'branch':bk}.get(level)
    if not key: raise InventoryError('所选层级缺少对应组织信息')
    return key

def stock_count(c, warehouse_key, model=''):
    return c.execute("SELECT count(*) FROM ns30_terminal_asset WHERE warehouse_key=? AND status='in_stock' AND (?='' OR coalesce(nullif(model,''),'待确认型号')=?)",(warehouse_key,model,model)).fetchone()[0]

def import_serials(c, serials, warehouse_key, operator='管理员', model=''):
    serials=[str(x).strip() for x in serials if str(x).strip()]
    if not serials: raise InventoryError('没有可导入的机身号')
    if len(set(serials)) != len(serials): raise InventoryError('导入文件内存在重复机身号')
    wh=c.execute('SELECT city,county,branch FROM ns30_warehouse WHERE warehouse_key=? AND active=1',(warehouse_key,)).fetchone()
    if not wh: raise InventoryError('目标仓库不存在或已停用')
    stamp=now()
    for serial in serials:
        existing=c.execute('SELECT status FROM ns30_terminal_asset WHERE serial=?',(serial,)).fetchone()
        if existing:
            # 重复机身号按人工库存表更新型号和归属；已启用设备保留使用状态。
            c.execute("""UPDATE ns30_terminal_asset SET model=?,source='人工导入数据',
                       city=?,county=?,branch=?,
                       warehouse_key=CASE WHEN status='in_stock' THEN ? ELSE warehouse_key END,
                       original_warehouse_key=coalesce(original_warehouse_key,?),updated_at=?
                       WHERE serial=?""",(model.strip(),*wh,warehouse_key,warehouse_key,stamp,serial))
        else:
            c.execute("""INSERT INTO ns30_terminal_asset(serial,status,warehouse_key,city,county,branch,original_warehouse_key,source,created_at,updated_at,model)
                         VALUES(?,'in_stock',?,?,?,?,?,'人工导入数据',?,?,?)""",(serial,warehouse_key,*wh,warehouse_key,stamp,stamp,model.strip()))
        c.execute('INSERT INTO ns30_inventory_flow(event_key,serial,event_type,to_warehouse,reason,operator,stamp) VALUES(?,?,?,?,?,?,?)',
                  ('IMPORT:'+serial+':'+stamp,serial,'入库',warehouse_key,'库存导入（新增或更新）',operator,stamp))
    return len(serials)

def transfer_serials(c, serials, source_key, target_key, operator='管理员', reason='库存调拨'):
    serials=[str(x).strip() for x in serials if str(x).strip()]
    if not serials or len(set(serials))!=len(serials): raise InventoryError('机身号为空或重复')
    if source_key==target_key: raise InventoryError('调出仓与调入仓不能相同')
    target=c.execute('SELECT city,county,branch FROM ns30_warehouse WHERE warehouse_key=? AND active=1',(target_key,)).fetchone()
    if not target: raise InventoryError('调入仓库不存在')
    stamp=now()
    for serial in serials:
        row=c.execute("SELECT status,warehouse_key FROM ns30_terminal_asset WHERE serial=?",(serial,)).fetchone()
        if not row or row['status']!='in_stock' or row['warehouse_key']!=source_key:
            raise InventoryError('设备不在调出仓或不是库存状态：'+serial)
    for serial in serials:
        c.execute('UPDATE ns30_terminal_asset SET warehouse_key=?,city=?,county=?,branch=?,updated_at=? WHERE serial=?',(target_key,target[0],target[1],target[2],stamp,serial))
        c.execute('INSERT INTO ns30_inventory_flow(event_key,serial,event_type,from_warehouse,to_warehouse,reason,operator,stamp) VALUES(?,?,?,?,?,?,?,?)',
                  ('TRANSFER:'+serial+':'+stamp,serial,'调拨',source_key,target_key,reason,operator,stamp))
    return len(serials)

def activate_terminal(c, serial, city, county, branch, operator='管理员', source='NS30启用'):
    serial=str(serial).strip()
    if not serial: raise InventoryError('机身号不能为空')
    target=warehouse_for(c,'branch',city,county,branch)
    row=c.execute('SELECT status,warehouse_key FROM ns30_terminal_asset WHERE serial=?',(serial,)).fetchone()
    if not row: raise InventoryError('邮政总库存中不存在该机身号，需先入库')
    if row['status']=='active' or c.execute('SELECT 1 FROM ns30_activation WHERE serial=?',(serial,)).fetchone():
        raise InventoryError('该机身号已经启用，禁止重复扣减')
    if row['status']!='in_stock': raise InventoryError('设备当前状态不可启用：'+row['status'])
    src=row['warehouse_key']; stamp=now()
    if src != target:
        # A device physically held by the county/city warehouse is first allocated to the actual branch.
        if not c.execute('SELECT 1 FROM ns30_warehouse WHERE warehouse_key=?',(src,)).fetchone():
            raise InventoryError('设备当前仓库无效')
        c.execute('INSERT INTO ns30_inventory_flow(event_key,serial,event_type,from_warehouse,to_warehouse,reason,operator,stamp) VALUES(?,?,?,?,?,?,?,?)',
                  ('AUTO-TRANSFER:'+serial+':'+stamp,serial,'加机自动划拨',src,target,'按实际加机网点自动划拨',operator,stamp))
    c.execute("UPDATE ns30_terminal_asset SET status='active',warehouse_key=NULL,city=?,county=?,branch=?,updated_at=? WHERE serial=?",(city,county,branch,stamp,serial))
    c.execute('INSERT INTO ns30_activation VALUES(?,?,?,?,?,?)',(serial,city,county,branch,stamp,source))
    c.execute('INSERT INTO ns30_inventory_flow(event_key,serial,event_type,from_warehouse,to_warehouse,reason,operator,stamp) VALUES(?,?,?,?,?,?,?,?)',
              ('ACTIVATE:'+serial,serial,'终端启用扣减',target,None,source,operator,stamp))

def adjust_target(c, warehouse_key, target_qty, serials, reason, operator='管理员'):
    if reason=='设备转仓': raise InventoryError('设备转仓必须使用库存调拨，不能用手工盘点调整')
    if not isinstance(target_qty,int) or target_qty<0: raise InventoryError('调整后库存必须是非负整数')
    serials=[str(x).strip() for x in serials if str(x).strip()]
    if len(set(serials))!=len(serials): raise InventoryError('机身号重复')
    before=stock_count(c,warehouse_key); delta=target_qty-before
    if len(serials)!=abs(delta): raise InventoryError(f'数量与机身号不一致：需关联{abs(delta)}台，当前选择{len(serials)}台')
    wh=c.execute('SELECT city,county,branch FROM ns30_warehouse WHERE warehouse_key=? AND active=1',(warehouse_key,)).fetchone()
    if not wh: raise InventoryError('仓库不存在')
    stamp=now(); adj='ADJ:'+warehouse_key+':'+stamp
    if delta<0:
        for serial in serials:
            r=c.execute("SELECT status,warehouse_key FROM ns30_terminal_asset WHERE serial=?",(serial,)).fetchone()
            if not r or r['status']!='in_stock' or r['warehouse_key']!=warehouse_key:
                raise InventoryError('只能减少本仓未启用库存设备：'+serial)
        status={'设备报损':'damaged','设备丢失':'lost','设备退回':'returned','盘点差异':'pending_review','其他':'pending_review'}.get(reason,'pending_review')
        for serial in serials:
            c.execute('UPDATE ns30_terminal_asset SET status=?,warehouse_key=NULL,updated_at=? WHERE serial=?',(status,stamp,serial))
            c.execute('INSERT INTO ns30_inventory_flow(event_key,serial,event_type,from_warehouse,reason,operator,stamp) VALUES(?,?,?,?,?,?,?)',
                      (adj+':'+serial,serial,'手工库存减少',warehouse_key,reason,operator,stamp))
    elif delta>0:
        pool='POSTAL_POOL'
        for serial in serials:
            r=c.execute("SELECT status,warehouse_key FROM ns30_terminal_asset WHERE serial=?",(serial,)).fetchone()
            if not r or r['status']!='in_stock' or r['warehouse_key']!=pool:
                raise InventoryError('增加库存只能选择邮政总库存待分配池中的未分配设备：'+serial)
        for serial in serials:
            c.execute('UPDATE ns30_terminal_asset SET warehouse_key=?,city=?,county=?,branch=?,updated_at=? WHERE serial=?',(warehouse_key,*wh,stamp,serial))
            c.execute('INSERT INTO ns30_inventory_flow(event_key,serial,event_type,from_warehouse,to_warehouse,reason,operator,stamp) VALUES(?,?,?,?,?,?,?,?)',
                      (adj+':'+serial,serial,'手工库存增加',pool,warehouse_key,reason,operator,stamp))
    c.execute('INSERT INTO ns30_adjustment(adjustment_key,warehouse_key,before_qty,after_qty,delta,reason,operator,stamp,serials_json,status) VALUES(?,?,?,?,?,?,?,?,?,?)',
              (adj,warehouse_key,before,target_qty,delta,reason,operator,stamp, __import__('json').dumps(serials,ensure_ascii=False),'completed'))
    return before,target_qty,delta

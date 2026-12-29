import json, collections, re
from decimal import Decimal

def s(x): return str(x or '').strip()
def date(x): return s(x).replace('年','-').replace('月','-').replace('日','')[:10]
def money(x):
 try:return int(Decimal(s(x).replace(',',''))*100)
 except:return 0

def valid_merchant_id(value):
 """嘉联商户号：仅接受纯数字且长度在 12-18 位，过滤表头、渠道文本和旧测试号。"""
 return bool(re.fullmatch(r'\d{12,18}', s(value)))

def merchant_manager(row):
 return s(row.get('银行客户经理名称') or row.get('归属客户经理名称') or
          row.get('归属营业所(银行客户经理)') or row.get('归属营业所（银行客户经理）'))

def ns30_serials(value):
 """Return distinct, strictly valid NS30 terminal IDs from scalar or list input."""
 values=value if isinstance(value,(list,tuple,set)) else [value]
 found=set()
 for value in values:
  for token in re.split(r'[,，、;；/\\\s]+', s(value).upper()):
   if re.fullmatch(r'NS30[0-9]+', token): found.add(token)
 return sorted(found)

def merchant_serials(row):
 values=[]
 for key,value in row.items():
  if '机身号' not in str(key): continue
  for item in re.split(r'[,，、;；/\\\s]+', s(value)):
   if item and item not in ('-','--','多台终端'): values.append(item)
 return sorted(set(values))

def init_engine(c):
 c.executescript('''CREATE TABLE IF NOT EXISTS merchant_mapping(mid TEXT PRIMARY KEY,city TEXT,county TEXT,branch TEXT,source TEXT); CREATE TABLE IF NOT EXISTS organization_mapping(branch TEXT PRIMARY KEY,county TEXT,city TEXT,branch_code TEXT NOT NULL DEFAULT ''); CREATE TABLE IF NOT EXISTS merchant_excluded(mid TEXT PRIMARY KEY); CREATE TABLE IF NOT EXISTS merchant_mapping_log(mid TEXT,city TEXT,county TEXT,branch TEXT,stamp TEXT); CREATE TABLE IF NOT EXISTS merchant_unmatched(mid TEXT PRIMARY KEY,manager TEXT); CREATE TABLE IF NOT EXISTS merchant(mid TEXT PRIMARY KEY,name TEXT,joined TEXT); CREATE TABLE IF NOT EXISTS terminal_ns30(serial TEXT PRIMARY KEY,mid TEXT,installed TEXT); CREATE TABLE IF NOT EXISTS ns30_manual_binding(serial TEXT PRIMARY KEY,mid TEXT NOT NULL,operator TEXT,updated_at TEXT NOT NULL); CREATE TABLE IF NOT EXISTS xiangyou_qrcode(key TEXT PRIMARY KEY,mid TEXT,bound TEXT); CREATE TABLE IF NOT EXISTS transaction_detail(oid TEXT PRIMARY KEY,mid TEXT,day TEXT,amount INTEGER,fee INTEGER,profit INTEGER); CREATE TABLE IF NOT EXISTS jialian_trade_capture(oid TEXT PRIMARY KEY,mid TEXT,day TEXT,amount INTEGER NOT NULL DEFAULT 0,fee INTEGER NOT NULL DEFAULT 0,profit INTEGER NOT NULL DEFAULT 0,raw TEXT NOT NULL DEFAULT '',captured_at TEXT NOT NULL DEFAULT ''); CREATE TABLE IF NOT EXISTS transaction_month_history(month TEXT,mid TEXT,n INTEGER,amount INTEGER,profit INTEGER,PRIMARY KEY(month,mid)); CREATE TABLE IF NOT EXISTS data_issue(kind TEXT,detail TEXT);''')
 c.execute('''CREATE TABLE IF NOT EXISTS jialian_profit_capture(line_id TEXT PRIMARY KEY,order_id TEXT NOT NULL,serial TEXT,mid TEXT,merchant_name TEXT,trade_time TEXT,stat_day TEXT,card_amount INTEGER NOT NULL DEFAULT 0,rate TEXT,trade_type TEXT,business_type TEXT,cap_flag TEXT,partner_account TEXT,partner_name TEXT,total_profit INTEGER NOT NULL DEFAULT 0,withdraw_profit INTEGER NOT NULL DEFAULT 0,partner_profit INTEGER NOT NULL DEFAULT 0,raw TEXT NOT NULL DEFAULT '',captured_at TEXT NOT NULL DEFAULT '')''')
 cols={r[1] for r in c.execute('PRAGMA table_info(jialian_profit_capture)')}
 if 'line_id' not in cols:
  c.execute('ALTER TABLE jialian_profit_capture RENAME TO jialian_profit_capture_legacy')
  c.execute('''CREATE TABLE jialian_profit_capture(line_id TEXT PRIMARY KEY,order_id TEXT NOT NULL,serial TEXT,mid TEXT,merchant_name TEXT,trade_time TEXT,stat_day TEXT,card_amount INTEGER NOT NULL DEFAULT 0,rate TEXT,trade_type TEXT,business_type TEXT,cap_flag TEXT,partner_account TEXT,partner_name TEXT,total_profit INTEGER NOT NULL DEFAULT 0,withdraw_profit INTEGER NOT NULL DEFAULT 0,partner_profit INTEGER NOT NULL DEFAULT 0,raw TEXT NOT NULL DEFAULT '',captured_at TEXT NOT NULL DEFAULT '')''')
  c.execute('''INSERT INTO jialian_profit_capture(line_id,order_id,serial,mid,merchant_name,trade_time,stat_day,card_amount,rate,trade_type,business_type,cap_flag,partner_account,partner_name,total_profit,withdraw_profit,partner_profit,raw,captured_at)
               SELECT 'legacy:'||order_id,order_id,serial,mid,merchant_name,trade_time,stat_day,card_amount,rate,trade_type,business_type,cap_flag,partner_account,partner_name,total_profit,withdraw_profit,partner_profit,raw,captured_at
               FROM jialian_profit_capture_legacy''')
  c.execute('DROP TABLE jialian_profit_capture_legacy')
 c.execute("ALTER TABLE organization_mapping ADD COLUMN branch_code TEXT NOT NULL DEFAULT ''") if 'branch_code' not in {r[1] for r in c.execute('PRAGMA table_info(organization_mapping)')} else None
 c.execute("ALTER TABLE merchant ADD COLUMN total_profit INTEGER NOT NULL DEFAULT 0") if 'total_profit' not in {r[1] for r in c.execute('PRAGMA table_info(merchant)')} else None

def refresh_merchant_profit(c):
 """按商户号汇总全部分润明细；分润行不按订单号去重。"""
 c.execute("UPDATE merchant SET total_profit=coalesce((SELECT sum(p.total_profit) FROM jialian_profit_capture p WHERE p.mid=merchant.mid),0)")


def rebuild(c):
 data=collections.defaultdict(list)
 for k,b in c.execute('select kind,body from uploads order by id'):data[k].extend(json.loads(b))
 manual_bindings=list(c.execute('select serial,mid,operator,updated_at from ns30_manual_binding')) if c.execute("select 1 from sqlite_master where type='table' and name='ns30_manual_binding'").fetchone() else []
 for t in ['merchant','merchant_unmatched','terminal_ns30','xiangyou_qrcode','transaction_detail','transaction_month_history','data_issue']:c.execute('delete from '+t)
 branches=collections.defaultdict(set)
 branch_codes=collections.defaultdict(set)
 for r in data[1]:
  branch=s(r.get('网点名称'))
  branches[branch].add(tuple(s(r.get(k)) for k in ['市公司名称','区县名称','网点名称']))
  code=s(r.get('网点机构号'))
  if branch and code: branch_codes[branch].add(code)
 c.execute('delete from organization_mapping')
 for branch,values in branches.items():
  if not branch or len(values)!=1: continue
  city,county,_=next(iter(values))
  codes=branch_codes.get(branch,set())
  branch_code=next(iter(codes)) if len(codes)==1 else ''
  c.execute('insert into organization_mapping(branch,county,city,branch_code) values(?,?,?,?)',(branch,county,city,branch_code))
 merchants={s(r.get('商户号')):r for r in data[0] if valid_merchant_id(r.get('商户号'))}
 # 商户信息表本身也是 NS30 的完整来源：逐行拆分所有机身号，只保留 NS30。
 merchant_devices=collections.defaultdict(set)
 for r in data[0]:
  mid=s(r.get('商户号'))
  if not valid_merchant_id(mid): continue
  for serial in merchant_serials(r):
   serial=serial.upper()
   if re.fullmatch(r'NS30[0-9]+', serial):
    merchant_devices[serial].add((mid,date(r.get('入网时间'))))
 for serial,vals in merchant_devices.items():
  mids={v[0] for v in vals}
  if len(mids)!=1:
   issue_detail=serial
   c.execute('insert into data_issue values(?,?)',('设备冲突',issue_detail))
   continue
  mid,joined=sorted(vals)[0]
  c.execute('insert or ignore into terminal_ns30 values(?,?,?)',(serial,mid,joined))
 for mid,r in merchants.items():
  manager=merchant_manager(r); serials=merchant_serials(r)
  if not manager:
   # 详情采集中暂时没有机身号不等于不合规；只有客户经理缺失才进入人工匹配。
   # 机身号由嘉联详情采集结果补齐，避免把“尚未读取详情”误报为人工异常。
   c.execute('insert or replace into merchant_unmatched(mid,manager) values(?,?)',(mid,manager))
   continue
  # 明确指定基础字段，兼容已增加的汇总字段（total_profit）。
  c.execute('insert into merchant(mid,name,joined) values(?,?,?)',(mid,s(r.get('商户名')),date(r.get('入网时间'))))
  if c.execute('select 1 from merchant_excluded where mid=? union select 1 from merchant_mapping where mid=?',(mid,mid)).fetchone():continue
  # 商户信息表可能使用“归属营业所(银行客户经理)”作为网点字段，统一按网点匹配机构主表。
  m=manager
  opts=branches[m]
  if m and len(opts)==1:c.execute('insert into merchant_mapping values(?,?,?,?,?)',(mid,*next(iter(opts)),'自动匹配'))
  else:c.execute('insert into merchant_unmatched values(?,?)',(mid,m))
 def issue(k,v):c.execute('insert into data_issue values(?,?)',(k,v))
 devices=collections.defaultdict(set)
 for r in data[4]:
  if s(r.get('机具型号'))=='NS30':
   for serial in ns30_serials(r.get('机身设备号')):
    devices[serial].add((s(r.get('商户号')),date(r.get('装机时间'))))
 for key,vals in devices.items():
  if len({v[0] for v in vals})!=1:issue('设备冲突',key);continue
  mid,dt=sorted(vals)[0];c.execute('insert or ignore into terminal_ns30 values(?,?,?)',(key,mid,dt))
 for serial,mid,operator,updated_at in manual_bindings:
  for valid_serial in ns30_serials(serial):
   c.execute('insert or replace into terminal_ns30(serial,mid,installed) values(?,?,coalesce((select installed from terminal_ns30 where serial=?),?))',(valid_serial,mid,valid_serial,updated_at[:10]))
 # identical rows within one upload are preserved; across snapshots use maximum multiplicity
 import hashlib
 qr={}
 for b, in c.execute('select body from uploads where kind=5 order by id'):
  counts=collections.Counter(json.dumps(r,sort_keys=True,ensure_ascii=False) for r in json.loads(b))
  for raw,n in counts.items():qr[raw]=max(qr.get(raw,0),n)
 for raw,n in qr.items():
  r=json.loads(raw);mid=s(r.get('上游商户号'))
  if mid in merchants:
   for i in range(n):c.execute('insert into xiangyou_qrcode values(?,?,?)',(hashlib.sha256(raw.encode()).hexdigest()+':'+str(i),mid,date(r.get('绑定时间'))))
 for r in data[2]:
  oid=s(r.get('订单号'));dt=date(r.get('交易时间')); typ=s(r.get('交易类型'))
  if not oid or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',dt) or typ not in ['公众号扫码消费','码付消费']:issue('待核验交易',oid);continue
  c.execute('insert or ignore into transaction_detail values(?,?,?,?,?,?)',(oid,s(r.get('商户号')),dt,money(r.get('刷卡金额')),money(r.get('手续费')),money(r.get('总分润金额'))))
 for row in c.execute('select oid,mid,day,amount,fee,profit from jialian_trade_capture'):
  c.execute('insert or replace into transaction_detail values(?,?,?,?,?,?)', row)
 for r in data[3]:
  m=date(r.get('统计月份'))[:7];mid=s(r.get('商户号'))
  if not mid or not re.fullmatch(r'\d{4}-\d{2}',m):continue
  c.execute('insert or replace into transaction_month_history values(?,?,?,?,?)',(m,mid,int(money(r.get('交易笔数'))/100),money(r.get('刷卡金额合计')),money(r.get('总分润金额合计'))))

 refresh_merchant_profit(c)

 if c.execute("SELECT 1 FROM sqlite_master WHERE name='jl_merchant'").fetchone() and c.execute('SELECT 1 FROM jl_merchant LIMIT 1').fetchone():
  from jl_import import apply_verified_merchants
  apply_verified_merchants(c)

def report(c,period,value,level,city='',county='',branch='',end=None,inventory_qr=False,terminal_total_all=False):
 end=end or value
 def inside(dt): return bool(dt) and value<=dt[:len(value)]<=end
 maps={r[0]:tuple(r[1:4]) for r in c.execute('select * from merchant_mapping where mid not in (select mid from merchant_excluded)')}; out={}
 def org_row(a,mid=''):
  if not a or not any(a):a=('归属待补充','','')
  if '宁波' in str(a[0] or ''): return None
  if any(v and v!=a[i] for i,v in enumerate([city,county,branch])):return None
  key=a[:level] if level<4 else (*a,mid)
  return out.setdefault(key,[0,0,0,0,0,0,0,0,0,0,set(),0,0,0,0,0,0])
 def row(mid):
  return org_row(maps.get(mid),mid)
 for mid,name,dt in c.execute('select mid,name,joined from merchant'):
  r=row(mid)
  if r is not None:
   if dt and dt[:len(value)]<=end:r[0]+=1
   if inside(dt):r[1]+=1
 for table,idx in ([('terminal_ns30',2)] if inventory_qr else [('terminal_ns30',2),('xiangyou_qrcode',4)]):
  terminal_rows=(c.execute("""select t.serial,t.mid,coalesce(nullif(t.installed,''),nullif(a.installed,''),'')
                              from terminal_ns30 t left join ns30_terminal_asset a on a.serial=t.serial""")
                 if table=='terminal_ns30' else c.execute('select * from '+table))
  seen_terminals=set()
  for serial,mid,dt in terminal_rows if table=='terminal_ns30' else ((None,mid,dt) for _,mid,dt in terminal_rows):
   serials=ns30_serials(serial) if table=='terminal_ns30' else [None]
   for valid_serial in serials:
    if valid_serial is not None and valid_serial in seen_terminals:continue
    if valid_serial is not None:seen_terminals.add(valid_serial)
    r=row(mid)
    if r is not None:
     # NS30 按严格设备号去重，日期优先采用库存绑定时间。
     stat_dt=dt
     if stat_dt and (terminal_total_all or stat_dt[:len(value)]<=end):r[idx]+=1
     if inside(stat_dt):r[idx+1]+=1
 if inventory_qr:
  # 仿库存管理口径：总库存、未安装（在库且未绑定）、已使用（已绑定且未退回）。
  # 已绑定设备优先按商户号匹配商户机构表，再用湘邮上传记录里的商户号/机身号补齐网点。
  source_org_by_mid=collections.defaultdict(set); source_org_by_serial={}
  for body, in c.execute('select body from uploads where kind=5 order by id'):
   for item in json.loads(body):
    source_org=tuple(str(item.get(k) or '').strip() for k in ('市级公司','区县名称','网点名称'))
    if not all(source_org):continue
    source_serial=str(item.get('码牌终端号') or item.get('碰一碰终端号') or item.get('碰一碰设备号') or '').strip().upper()
    if source_serial:source_org_by_serial[source_serial]=source_org
    for key in ('微邮付商户号','上游商户号'):
     source_mid=str(item.get(key) or '').strip()
     if source_mid:source_org_by_mid[source_mid].add(source_org)
  source_org_by_mid={mid:next(iter(orgs)) for mid,orgs in source_org_by_mid.items() if len(orgs)==1}
  for serial,mid,asset_city,asset_county,asset_branch,status,category in c.execute("""select serial,merchant_mid,city,county,branch,status,category
        from ns30_terminal_asset where source='人工导入数据' and status<>'returned' and category in ('碰一碰','码牌')"""):
   stored_org=(asset_city,asset_county,asset_branch) if any((asset_city,asset_county,asset_branch)) else None
   org=maps.get(mid) or source_org_by_mid.get(mid) or source_org_by_serial.get(serial) or stored_org
   r=org_row(org,mid)
   if r is None:continue
   base_idx=11 if category=='碰一碰' else 14
   r[base_idx]+=1
   if status=='in_stock' and not mid:r[base_idx+1]+=1
   if mid:r[base_idx+2]+=1
 hist=set(x[0] for x in c.execute('select distinct month from transaction_month_history')) if period!='day' else set()
 for mid,dt,n,amt,fee,profit in c.execute('select mid,day,1,amount,fee,profit from transaction_detail'):
  if not inside(dt) or dt[:7] in hist:continue
  r=row(mid)
  if r is not None:r[6]+=n;r[7]+=amt;r[8]+=fee;r[9]+=profit;r[10].add(mid)
 if period=='day':
  profit_start, profit_end = value, end
 elif period=='month':
  profit_start, profit_end = value+'-01', end+'-31'
 else:
  profit_start, profit_end = value+'-01-01', end+'-12-31'
 for mid,dt,profit in c.execute('select mid,stat_day,total_profit from jialian_profit_capture where stat_day>=? and stat_day<=?',(profit_start,profit_end)):
  if not inside(dt):continue
  r=row(mid)
  if r is not None:r[9]+=profit
 for m,mid,n,amt,profit in c.execute('select * from transaction_month_history'):
  if m not in hist or not inside(m):continue
  r=row(mid)
  if r is not None:
   r[6]+=n;r[7]+=amt;r[9]+=profit
   if n>0:r[10].add(mid)
 return [( ' / '.join(k) or '全省',*r[:6],len(r[10]),r[6],r[7]/100,None if any(inside(m) for m in hist) else r[8]/100,r[9]/100,*r[11:17]) for k,r in sorted(out.items())]

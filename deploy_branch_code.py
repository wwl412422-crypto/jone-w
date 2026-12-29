from pathlib import Path
from datetime import datetime

stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
for name in ('app.py', 'engine.py'):
    p = Path(name)
    Path('backups').mkdir(exist_ok=True)
    (Path('backups') / f'{name}.before_branch_code_{stamp}.bak').write_text(p.read_text())

engine = Path('engine.py')
s = engine.read_text()
s = s.replace(
    "CREATE TABLE IF NOT EXISTS organization_mapping(branch TEXT PRIMARY KEY,county TEXT,city TEXT);",
    "CREATE TABLE IF NOT EXISTS organization_mapping(branch TEXT PRIMARY KEY,county TEXT,city TEXT,branch_code TEXT NOT NULL DEFAULT '');"
)
needle = " c.execute(\"ALTER TABLE merchant ADD COLUMN total_profit INTEGER NOT NULL DEFAULT 0\") if 'total_profit' not in {r[1] for r in c.execute('PRAGMA table_info(merchant)')} else None"
if 'ALTER TABLE organization_mapping ADD COLUMN branch_code' not in s:
    s = s.replace(needle, " c.execute(\"ALTER TABLE organization_mapping ADD COLUMN branch_code TEXT NOT NULL DEFAULT ''\") if 'branch_code' not in {r[1] for r in c.execute('PRAGMA table_info(organization_mapping)')} else None\n" + needle)
old = " branches=collections.defaultdict(set)\n for r in data[1]:branches[s(r.get('网点名称'))].add(tuple(s(r.get(k)) for k in ['市公司名称','区县名称','网点名称']))\n c.execute('delete from organization_mapping')\n for branch,values in branches.items():\n  if not branch or len(values)!=1: continue\n  city,county,_=next(iter(values))\n  c.execute('insert into organization_mapping(branch,county,city) values(?,?,?)',(branch,county,city))"
new = " branches=collections.defaultdict(set)\n branch_codes=collections.defaultdict(set)\n for r in data[1]:\n  branch=s(r.get('网点名称'))\n  branches[branch].add(tuple(s(r.get(k)) for k in ['市公司名称','区县名称','网点名称']))\n  code=s(r.get('网点机构号'))\n  if branch and code: branch_codes[branch].add(code)\n c.execute('delete from organization_mapping')\n for branch,values in branches.items():\n  if not branch or len(values)!=1: continue\n  city,county,_=next(iter(values))\n  codes=branch_codes.get(branch,set())\n  branch_code=next(iter(codes)) if len(codes)==1 else ''\n  c.execute('insert into organization_mapping(branch,county,city,branch_code) values(?,?,?,?)',(branch,county,city,branch_code))"
if old not in s: raise SystemExit('engine rebuild block not found')
s = s.replace(old, new)
engine.write_text(s)

app = Path('app.py')
s = app.read_text()
old = "coalesce(om.city,''),coalesce(om.county,''),coalesce(mm.branch,'')\n            FROM merchant m"
new = "coalesce(om.city,''),coalesce(om.county,''),coalesce(mm.branch,''),coalesce(om.branch_code,'')\n            FROM merchant m"
if old not in s: raise SystemExit('merchant SELECT block not found')
s = s.replace(old, new, 1)
old = "rows.append((row[0],name,manager,joined,serials,row[6],row[7],row[8],row[3]/100 if profit_permission.get('view') and profit_permission.get('amount') and org_allowed((row[6],row[7],row[8]),profit_permission.get('scopes',[])) else 0))"
new = "rows.append((row[0],name,manager,joined,serials,row[6],row[7],row[8],row[3]/100 if profit_permission.get('view') and profit_permission.get('amount') and org_allowed((row[6],row[7],row[8]),profit_permission.get('scopes',[])) else 0,row[9]))"
if old not in s: raise SystemExit('merchant row block not found')
s = s.replace(old, new, 1)
s = s.replace("writer.writerow(['商户号','商户名称','市分公司','区县','网点','归属客户经理','入网日期','机身号','总分润金额（元）'])", "writer.writerow(['商户号','商户名称','市分公司','区县','网点','网点编号','归属客户经理','入网日期','机身号','总分润金额（元）'])", 1)
s = s.replace("writer.writerow([r[0],r[1],r[5],r[6],r[7],r[2],r[3],'、'.join(r[4]),f'{r[8]:.2f}'])", "writer.writerow([r[0],r[1],r[5],r[6],r[7],r[9],r[2],r[3],'、'.join(r[4]),f'{r[8]:.2f}'])", 1)
s = s.replace('<th>网点</th><th>归属客户经理</th>', '<th>网点</th><th>网点编号</th><th>归属客户经理</th>', 1)
s = s.replace("<td>{{r[7] or '—'}}</td><td>{{r[2] or '—'}}</td>", "<td>{{r[7] or '—'}}</td><td>{{r[9] or '—'}}</td><td>{{r[2] or '—'}}</td>", 1)
app.write_text(s)

import collections, json, sys
sys.path.insert(0, str(Path.cwd()))
from storage import initialize, db
initialize()
with db() as c:
    codes = collections.defaultdict(set)
    for (body,) in c.execute('SELECT body FROM uploads WHERE kind=1 ORDER BY id'):
        for row in json.loads(body or '[]'):
            branch = str(row.get('网点名称') or '').strip()
            code = str(row.get('网点机构号') or '').strip()
            if branch and code:
                codes[branch].add(code)
    for branch, values in codes.items():
        c.execute('UPDATE organization_mapping SET branch_code=? WHERE branch=?',
                  (next(iter(values)) if len(values) == 1 else '', branch))
    c.commit()
print('patched', stamp)

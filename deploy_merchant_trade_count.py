from pathlib import Path
from datetime import datetime

stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
p = Path('app.py')
Path('backups').mkdir(exist_ok=True)
(Path('backups') / f'app.py.before_merchant_trade_count_{stamp}.bak').write_text(p.read_text())
s = p.read_text()
needle = "        profit_permission=permissions(db).get('profit',{})\n"
insert = "        profit_permission=permissions(db).get('profit',{})\n        trade_permission=permissions(db).get('trade',{})\n"
if 'trade_permission=permissions(db).get' not in s:
    s = s.replace(needle, insert, 1)
needle = "        upload_map={}\n"
insert = "        trade_counts={}\n        if trade_permission.get('view'):\n            trade_scope_sql,trade_scope_args=scope_sql(trade_permission.get('scopes',[]),('mm.city','mm.county','mm.branch'))\n            trade_count_rows=c.execute(f\"SELECT p.mid,count(DISTINCT nullif(p.order_id,'')) FROM jialian_profit_capture p JOIN merchant_mapping mm ON mm.mid=p.mid WHERE {trade_scope_sql} AND p.mid NOT IN (SELECT mid FROM merchant_excluded) GROUP BY p.mid\",trade_scope_args).fetchall()\n            trade_counts={r[0]:r[1] for r in trade_count_rows}\n        upload_map={}\n"
if 'trade_count_rows=' not in s:
    s = s.replace(needle, insert, 1)
old = "rows.append((row[0],name,manager,joined,serials,row[6],row[7],row[8],row[3]/100 if profit_permission.get('view') and profit_permission.get('amount') and org_allowed((row[6],row[7],row[8]),profit_permission.get('scopes',[])) else 0,row[9]))"
new = "rows.append((row[0],name,manager,joined,serials,row[6],row[7],row[8],row[3]/100 if profit_permission.get('view') and profit_permission.get('amount') and org_allowed((row[6],row[7],row[8]),profit_permission.get('scopes',[])) else 0,row[9],trade_counts.get(row[0]) if trade_permission.get('view') and org_allowed((row[6],row[7],row[8]),trade_permission.get('scopes',[])) else None))"
if old not in s: raise SystemExit('merchant rows append not found')
s = s.replace(old, new, 1)
s = s.replace("'网点编号','归属客户经理'", "'网点编号','交易笔数（笔）','归属客户经理'", 1)
s = s.replace("r[7],r[9],r[2],r[3]", "r[7],r[9],r[10],r[2],r[3]", 1)
s = s.replace('<th>网点编号</th><th>归属客户经理</th>', '<th>网点编号</th><th>交易笔数（笔）</th><th>归属客户经理</th>', 1)
s = s.replace("<td>{{r[9] or '—'}}</td><td>{{r[2] or '—'}}</td>", "<td>{{r[9] or '—'}}</td><td>{{r[10] if r[10] is not none else '—'}}</td><td>{{r[2] or '—'}}</td>", 1)
p.write_text(s)
print('patched', stamp)

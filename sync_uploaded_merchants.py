import json
import re
from storage import db, initialize

def text(value):
    return str(value or '').strip()

def first(row, *keys):
    for key in keys:
        if key in row and text(row[key]):
            return text(row[key])
    return ''

initialize()
with db() as c:
    branch_map = {r['branch']: (r['city'], r['county'])
                  for r in c.execute('select branch,city,county from organization_mapping')}
    latest = {}
    for body, in c.execute('select body from uploads where kind=0 order by id'):
        for row in json.loads(body):
            mid = first(row, '商户号')
            if not re.fullmatch(r'\d{12,18}', mid):
                continue
            latest[mid] = row
    matched = unmatched = 0
    for mid, row in latest.items():
        branch = first(row, '归属客户经理名称', '归属营业所(银行客户经理)', '归属营业所（银行客户经理）', '银行客户经理名称')
        pair = branch_map.get(branch)
        if pair:
            city, county = pair
            c.execute('''insert into merchant_mapping(mid,city,county,branch,source)
                values(?,?,?,?,?) on conflict(mid) do update set city=excluded.city,
                county=excluded.county,branch=excluded.branch,source=excluded.source''',
                      (mid, city, county, branch, '机构映射匹配'))
            c.execute('delete from merchant_unmatched where mid=?', (mid,))
            matched += 1
        else:
            c.execute('insert or replace into merchant_unmatched(mid,manager) values(?,?)', (mid, branch))
            unmatched += 1
    c.commit()
    print(f'uploaded_merchants={len(latest)}; matched={matched}; unmatched={unmatched}; branches={len(branch_map)}')

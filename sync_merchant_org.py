from storage import db, initialize

initialize()
with db() as c:
    mappings = {row['branch']: (row['city'], row['county'])
                for row in c.execute('select branch, city, county from organization_mapping')}
    matched = 0
    unmatched = 0
    for row in c.execute('select mid, manager from jl_merchant'):
        mid = str(row['mid'] or '').strip()
        branch = str(row['manager'] or '').strip()
        if not mid:
            continue
        pair = mappings.get(branch)
        if pair:
            city, county = pair
            c.execute('''insert into merchant_mapping(mid, city, county, branch, source)
                         values(?,?,?,?,?)
                         on conflict(mid) do update set city=excluded.city,
                           county=excluded.county, branch=excluded.branch,
                           source=excluded.source''',
                      (mid, city, county, branch, '机构映射匹配'))
            c.execute('delete from merchant_unmatched where mid=?', (mid,))
            matched += 1
        else:
            c.execute('insert or replace into merchant_unmatched(mid, manager) values(?,?)', (mid, branch))
            unmatched += 1
    c.commit()
    print(f'matched={matched}; unmatched={unmatched}; mappings={len(mappings)}')

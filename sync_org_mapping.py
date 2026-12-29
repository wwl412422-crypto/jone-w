import collections
import json
from storage import db, initialize

def clean(value):
    return str(value or '').strip()

initialize()
with db() as connection:
    branches = collections.defaultdict(set)
    for body, in connection.execute('select body from uploads where kind=1 order by id'):
        for row in json.loads(body):
            branch = clean(row.get('网点名称'))
            if branch:
                branches[branch].add((clean(row.get('市公司名称')), clean(row.get('区县名称'))))
    conflicts = sorted(branch for branch, values in branches.items() if len(values) != 1)
    connection.execute('delete from organization_mapping')
    inserted = 0
    for branch, values in branches.items():
        if len(values) != 1:
            continue
        city, county = next(iter(values))
        connection.execute('insert into organization_mapping(branch, county, city) values(?,?,?)', (branch, county, city))
        inserted += 1
    connection.commit()
    print(f'organization_mapping={inserted}; conflicts={len(conflicts)}')
    if conflicts:
        print('conflict_branches=' + '|'.join(conflicts))

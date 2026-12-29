import json
import re
from storage import db, initialize
from jl_source_v2 import JiaLianSource
from jl_source import JiaLianSource as BaseSource
from jl_sync import clean, sync_merchant_mapping

initialize()
with db() as c:
    body = c.execute('select body from uploads where kind=0 order by id desc limit 1').fetchone()
    targets = []
    if body:
        for row in json.loads(body[0]):
            mid = clean(row.get('商户号'))
            serials = [clean(row.get(k)) or '' for k in ('OQR机身号','NS机身号') if (clean(row.get(k)) or '') not in ('','-','--')]
            if re.fullmatch(r'\d{12,18}', mid) and not serials:
                existing = c.execute('select manager,serials from jl_merchant where mid=?', (mid,)).fetchone()
                if existing and clean(existing['manager']):
                    continue
                targets.append(mid)
    source = JiaLianSource(headless=True)
    recovered = failed = 0
    try:
        if not source.check_session():
            raise RuntimeError('专用 Chrome 会话失效，请人工登录')
        for mid in targets:
            try:
                BaseSource._search(source, 'full', mid)
                rows = source._visible_rows()
                if len(rows) != 1:
                    raise RuntimeError(f'商户查询未唯一命中（{len(rows)} 行）')
                detail = source._read_detail(rows[0])
                close = source.page.get_by_role('button', name='关闭', exact=True)
                if close.count() and close.last.is_visible():
                    close.last.click(force=True)
                manager = clean(detail.get('manager'))
                serials = sorted({clean(v) for v in detail.get('serials') or [] if clean(v)})
                if not manager:
                    raise RuntimeError('详情缺少归属客户经理')
                c.execute('''insert into jl_merchant(mid,name,manager,serials,period,joined)
                    values(?,?,?,?,?,?) on conflict(mid) do update set name=excluded.name,
                    manager=excluded.manager,serials=excluded.serials,
                    joined=coalesce(nullif(excluded.joined,''),jl_merchant.joined)''',
                    (mid, clean(detail.get('name')), manager, json.dumps(serials, ensure_ascii=False),
                     'detail-recovery', clean(detail.get('joined'))))
                c.execute('''insert into merchant(mid,name,joined) values(?,?,?)
                    on conflict(mid) do update set name=coalesce(nullif(excluded.name,''),merchant.name),
                    joined=coalesce(nullif(excluded.joined,''),merchant.joined)''',
                    (mid, clean(detail.get('name')), clean(detail.get('joined'))[:10]))
                sync_merchant_mapping(c, mid, manager)
                recovered += 1
                c.commit()
            except Exception as exc:
                failed += 1
                print(f'{mid}: {exc}')
            finally:
                try:
                    close = source.page.get_by_role('button', name='关闭', exact=True)
                    if close.count() and close.last.is_visible():
                        close.last.click(force=True)
                except Exception:
                    pass
    finally:
        source.close()
    print(f'targets={len(targets)}; recovered={recovered}; failed={failed}')

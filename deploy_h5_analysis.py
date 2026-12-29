from pathlib import Path
from datetime import datetime

p = Path('h5_dashboard.py')
stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
Path('backups').mkdir(exist_ok=True)
(Path('backups') / f'h5_dashboard.py.before_analysis_{stamp}.bak').write_text(p.read_text())
s = p.read_text()
if 'from h5_analysis import build_analysis' not in s:
    s = s.replace('from rbac import permissions, scope_sql, org_allowed',
                  'from rbac import permissions, scope_sql, org_allowed\nfrom h5_analysis import build_analysis')
needle = "            device_interval=[sum(int(item[key] or 0) for item in device_daily) for key in ('ns30','touch','qr')]\n"
if 'analysis_html=build_analysis' not in s:
    insert = needle + "            analysis_html=build_analysis(c,start,end,city_f,county_f,branch_f,perm,trade_view,trade_amount_view,profit_amount_view,inventory_view)\n"
    if needle not in s: raise SystemExit('H5 device interval hook not found')
    s = s.replace(needle, insert, 1)
needle = '</section>{% if trade_view or profit_amount_view %}'
replace = '</section>{% if analysis_html %}{{analysis_html|safe}}{% endif %}{% if trade_view or profit_amount_view %}'
if replace not in s:
    if needle not in s: raise SystemExit('H5 page insertion point not found')
    s = s.replace(needle, replace, 1)
needle = 'device_interval=device_interval,rows=rows'
replace = 'device_interval=device_interval,analysis_html=analysis_html,rows=rows'
if replace not in s:
    if needle not in s: raise SystemExit('H5 template context hook not found')
    s = s.replace(needle, replace, 1)
p.write_text(s)
print('patched', stamp)

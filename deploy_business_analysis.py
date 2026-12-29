from pathlib import Path
from datetime import datetime

stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
for name in ('app.py', 'rbac.py'):
    p = Path(name)
    Path('backups').mkdir(exist_ok=True)
    (Path('backups') / f'{name}.business_analysis_{stamp}.bak').write_text(p.read_text())

app = Path('app.py')
s = app.read_text()
if 'from business_analysis import register_business_analysis' not in s:
    s = s.replace('from h5_dashboard import register_h5', 'from h5_dashboard import register_h5\nfrom business_analysis import register_business_analysis')
if '<a href="/business-analysis">经营分析</a>' not in s:
    s = s.replace('<a href="/dashboard">经营总览</a>', '<a href="/dashboard">经营总览</a><a href="/business-analysis">经营分析</a>')
if 'register_business_analysis(app, db, page)' not in s:
    s = s.replace('register_h5(app, db, account_scope)', 'register_h5(app, db, account_scope)\nregister_business_analysis(app, db, page)')
app.write_text(s)

p = Path('rbac.py')
s = p.read_text()
needle = "    elif endpoint=='h5_dashboard':"
insert = "    elif endpoint=='business_analysis':\n        if not any(permissions(db).get(m,{}).get('view') for m in ('inventory','trade','profit','merchants')): abort(403)\n"
if "endpoint=='business_analysis'" not in s:
    s = s.replace(needle, insert + needle)
p.write_text(s)
print(stamp)

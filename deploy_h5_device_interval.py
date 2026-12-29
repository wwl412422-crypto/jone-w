from pathlib import Path
from datetime import datetime

p = Path('h5_dashboard.py')
stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
Path('backups').mkdir(exist_ok=True)
(Path('backups') / f'h5_dashboard.py.before_device_interval_{stamp}.bak').write_text(p.read_text())
s = p.read_text()
old = '<div class="sub">已使用 {{\'{:,}\'.format(assets[i*3+1] or 0)}} · 未安装 {{\'{:,}\'.format(assets[i*3+2] or 0)}}</div>'
new = '<div class="sub">区间启用 {{\'{:,}\'.format(device_interval[i] or 0)}} · 已使用 {{\'{:,}\'.format(assets[i*3+1] or 0)}} · 未安装 {{\'{:,}\'.format(assets[i*3+2] or 0)}}</div>'
if old not in s: raise SystemExit('device card template not found')
s = s.replace(old, new, 1)
s = s.replace('设备使用情况（日汇总）', '区间启用设备（日汇总）', 1)
needle = "                day+=timedelta(days=1)\n\n        trade_by="
replace = "                day+=timedelta(days=1)\n            device_interval=[sum(int(item[key] or 0) for item in device_daily) for key in ('ns30','touch','qr')]\n\n        trade_by="
if needle not in s: raise SystemExit('device daily aggregation point not found')
s = s.replace(needle, replace, 1)
old = 'start=start,end=end,total=total,assets=assets,device_daily=device_daily,rows=rows'
new = 'start=start,end=end,total=total,assets=assets,device_daily=device_daily,device_interval=device_interval,rows=rows'
if old not in s: raise SystemExit('template context not found')
s = s.replace(old, new, 1)
p.write_text(s)
print('patched', stamp)

from pathlib import Path
from datetime import datetime

p = Path('h5_dashboard.py')
stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
Path('backups').mkdir(exist_ok=True)
(Path('backups') / f'h5_dashboard.py.before_device_card_layout_{stamp}.bak').write_text(p.read_text())
s = p.read_text()
old_css = '.sub{font-size:12px;color:#688078;margin-top:8px}'
new_css = old_css + '.device-interval{font-size:17px;font-weight:600;line-height:1.5;color:#19382e}.device-total{font-size:15px;font-weight:600;margin-top:10px;color:#58736a}'
if old_css not in s: raise SystemExit('sub css not found')
s = s.replace(old_css, new_css, 1)
old_card = '<div class="card"><span>{{name}} 总数</span><strong>{{\'{:,}\'.format(assets[i*3] or 0)}}</strong><div class="sub">区间启用 {{\'{:,}\'.format(device_interval[i] or 0)}} · 已使用 {{\'{:,}\'.format(assets[i*3+1] or 0)}} · 未安装 {{\'{:,}\'.format(assets[i*3+2] or 0)}}</div></div>'
new_card = '<div class="card"><div class="device-interval">区间启用 {{\'{:,}\'.format(device_interval[i] or 0)}} · 已使用 {{\'{:,}\'.format(assets[i*3+1] or 0)}} · 未安装 {{\'{:,}\'.format(assets[i*3+2] or 0)}}</div><div class="device-total">{{name}} 总数：{{\'{:,}\'.format(assets[i*3] or 0)}}</div></div>'
if old_card not in s: raise SystemExit('device card markup not found')
s = s.replace(old_card, new_card, 1)
p.write_text(s)
print('patched', stamp)

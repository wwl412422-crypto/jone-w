from datetime import datetime
from pathlib import Path
import time
from zoneinfo import ZoneInfo
from jialian_profit_sync import sync_once
from storage import db

DAYS = ('2026-12-12', '2026-12-13')
LOG = Path(r'C:\PostalData\logs\profit_sync.log')
TZ = ZoneInfo('Asia/Shanghai')

def log(message):
    line = f"[{datetime.now(TZ).isoformat(timespec='seconds')}] {message}"
    with LOG.open('a', encoding='utf-8') as f: f.write(line + '\n')
    print(line, flush=True)

def state(day):
    with db() as c:
        r = c.execute('SELECT status,rows,error FROM jialian_profit_batch WHERE day=?',(day,)).fetchone()
    return (r['status'], int(r['rows'] or 0), r['error']) if r else (None,0,None)

for day in DAYS:
    while True:
        try:
            result = sync_once(day)
            status, rows, error = state(day)
            if status == 'done' and rows > 0:
                log(f'补采入库成功：{day}，明细{rows}条，商户{result}；继续下一天')
                break
            raise RuntimeError(f'无有效明细 status={status}, rows={rows}, error={error}')
        except Exception as exc:
            log(f'补采失败：{day}，{type(exc).__name__}: {exc}；5分钟后重试')
            time.sleep(300)
log('12月12日、13日补采流程完成')

"""嘉联分润采集工作进程：每日08:00采集T-1，失败每5分钟重试，成功后退出。"""
from datetime import datetime, timedelta
from pathlib import Path
import time
from zoneinfo import ZoneInfo

from jialian_profit_sync import sync_once, target_day
from storage import db, ROOT, process_lock

BEIJING = ZoneInfo('Asia/Shanghai')
LOG = ROOT / 'logs' / 'profit_sync.log'


def log(message):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(BEIJING).isoformat(timespec='seconds')
    line = f'[{stamp}] {message}'
    print(line, flush=True)
    with LOG.open('a', encoding='utf-8') as stream:
        stream.write(line + '\n')


def batch_status(day):
    with db() as conn:
        row = conn.execute('SELECT status, rows, error FROM jialian_profit_batch WHERE day=?', (day,)).fetchone()
    return (row['status'], int(row['rows'] or 0), row['error']) if row else (None, 0, None)


if __name__ == '__main__':
    day = target_day()
    log(f'开始处理目标日期 {day}')
    while True:
        try:
            with process_lock('sync', wait=True):
                count = sync_once(day)
            status, rows, error = batch_status(day)
            if status == 'done' and rows > 0:
                # sync_once closes the dedicated Chrome in its finally block.
                log(f'采集并入库成功：日期={day}，明细={rows}，本次处理={count}；专用 Chrome 已关闭，下次任务启动时重开')
                break
            raise RuntimeError(f'采集未形成有效明细：status={status}, rows={rows}, error={error}')
        except Exception as exc:
            status, rows, error = batch_status(day)
            reason = error or str(exc)
            log(f'采集失败：日期={day}，状态={status}，已入库={rows}，原因={type(exc).__name__}: {reason}；5分钟后自动重试')
            time.sleep(300)

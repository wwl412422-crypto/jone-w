"""Persistent file-backed status for manual JiaLian inventory updates."""
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import json, os
from storage import DB

def _pid_alive(pid):
    try:
        pid = int(pid)
        if os.name == 'nt':
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError, ValueError, TypeError):
        return False

STATUS_FILE = DB.parent / 'manual_inventory_sync_status.json'
BEIJING = ZoneInfo('Asia/Shanghai')

def now_text():
    return datetime.now(BEIJING).isoformat(timespec='seconds')

def read_status():
    try:
        return json.loads(STATUS_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None

def update_status(run_id, **fields):
    current = read_status() or {}
    if current.get('run_id') != run_id:
        current = {'run_id': run_id, 'started_at': now_text(), 'record_count': 0}
    current.update(fields)
    current['updated_at'] = now_text()
    tmp = STATUS_FILE.with_name(STATUS_FILE.name + f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, STATUS_FILE)
    return current

def current_status():
    current = read_status()
    if not current or current.get('status') not in ('queued', 'running'):
        return current
    pid = current.get('pid')
    if pid and not _pid_alive(pid):
        return update_status(current['run_id'], status='failed', stage='后台进程已退出',
                             finished_at=now_text(), error='后台进程已退出，未正常回报完成状态')
    if current.get('status') == 'queued' and not pid:
        try:
            updated = datetime.fromisoformat(current.get('updated_at', ''))
            if (datetime.now(BEIJING) - updated).total_seconds() > 90:
                return update_status(current['run_id'], status='failed', stage='启动超时',
                                     finished_at=now_text(), error='排队后 90 秒内未启动后台进程')
        except (TypeError, ValueError):
            pass
    return current

"""嘉联“我的利润”T-1 POS+交易流水导出采集器。"""
from datetime import datetime, timedelta
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import zipfile
from zoneinfo import ZoneInfo

from jl_source import open_source
from storage import db, ROOT

PROFIT_URL = 'https://agent.jlpay.com/p/agent/myProfit/list'
EXPORT_URL = 'https://agent.jlpay.com/p/agent/exportDown/list'
BEIJING = ZoneInfo('Asia/Shanghai')
DOWNLOAD_DIR = ROOT / 'data' / 'profit_downloads'


def target_day():
    return (datetime.now(BEIJING) - timedelta(days=1)).date().isoformat()


def _choose_day(page, label, day):
    field = _date_field(page, label)
    if field.input_value().strip() == day:
        return
    field.click(force=True)
    page.wait_for_timeout(500)
    # The portal uses react-datetime. Move adjacent-month cells into the
    # target month, then select the non-adjacent day cell.
    wanted = str(int(day[-2:]))
    adjacent = [c for c in page.locator('td.rdtDay:visible').all()
                if c.inner_text().strip() == wanted]
    if adjacent:
        cls = adjacent[-1].get_attribute('class') or ''
        if 'rdtNew' in cls:
            page.locator('a.rdtNext:visible').first.click(force=True)
            page.wait_for_timeout(250)
        elif 'rdtOld' in cls:
            page.locator('a.rdtPrev:visible').last.click(force=True)
            page.wait_for_timeout(250)
    cells = [c for c in page.locator('td.rdtDay:visible').all()
             if c.inner_text().strip() == wanted and not any(
                 x in (c.get_attribute('class') or '') for x in ('rdtOld', 'rdtNew'))]
    if not cells:
        raise RuntimeError(f'{label} 未找到 {day}')
    cells[-1].click(force=True)
    page.wait_for_timeout(300)


def _date_field(page, label):
    """Locate the portal date input across current and legacy placeholder text."""
    start = label.startswith('开始日期')
    field_name = '开始日期' if start else '结束日期'
    candidates = [label,
                  f'{field_name}(不允许跨月)', f'{field_name}（不允许跨月）',
                  f'{field_name}(商户统计)', f'{field_name}（商户统计）',
                  f'{field_name}(统计)', f'{field_name}（统计）']
    for candidate in candidates:
        loc = page.get_by_placeholder(candidate, exact=True)
        if loc.count():
            return loc.first
    # Portal text has changed more than once; accept a date input whose
    # placeholder still identifies the start/end field.
    for field in page.locator('input').all():
        placeholder = (field.get_attribute('placeholder') or '').strip()
        if field_name in placeholder:
            return field
    body_text = page.locator('body').inner_text() if page.locator('body').count() else ''
    if '重新登录' in body_text or '请登录' in body_text:
        raise RuntimeError('嘉联合伙人登录会话已失效；请在采集器专用 Chrome 完成登录后等待自动重试')
    placeholders = [((field.get_attribute('placeholder') or '').strip()) for field in page.locator('input').all()]
    raise RuntimeError(f'分润页面未找到日期控件：目标={field_name}；页面={page.url}；标题={page.title()}；当前输入框={placeholders}')


def _ready_download_button(page, day):
    for row in page.locator('tr:visible').all():
        text = row.inner_text()
        if 'posp交易流水导出' not in text or '已生成' not in text:
            continue
        period = re.search(r'(\d{4}-\d{2}-\d{2})\s*[~～]\s*(\d{4}-\d{2}-\d{2})', text)
        # Match the report period, never its creation timestamp.
        if not period or (period.group(1), period.group(2)) != (day, day):
            continue
        button = row.get_by_role('button', name='下载', exact=True)
        if button.count():
            return button
    return None


def _wait_download_row(page, day):
    deadline = datetime.now(BEIJING) + timedelta(minutes=5)
    while datetime.now(BEIJING) < deadline:
        button = None if retry_fresh_export else _ready_download_button(page, day)
        if button:
            return button
        page.reload(wait_until='domcontentloaded')
        page.wait_for_timeout(1200)
        page.wait_for_timeout(5000)
    raise TimeoutError(f'{day} 分润流水导出任务 5 分钟内未生成')


def _xlsx_rows(path):
    from openpyxl import load_workbook
    book = load_workbook(path, read_only=True, data_only=True)
    sheet = book.active
    values = sheet.iter_rows(values_only=True)
    headers = [str(x or '').strip() for x in next(values)]
    for row in values:
        item = {headers[i]: row[i] if i < len(row) else None for i in range(len(headers))}
        if item.get('订单号'):
            yield item


def _ingest_archive(archive, file_key, default_day):
    """将一个下载文件写入分润明细；同一文件只允许成功入库一次。"""
    unpacked = archive.parent / ('unpacked-' + hashlib.sha1(file_key.encode('utf-8')).hexdigest()[:12])
    with zipfile.ZipFile(archive) as z:
        z.extractall(unpacked)
    files = list(unpacked.rglob('*.xlsx'))
    if not files:
        raise RuntimeError('分润流水压缩包内未找到 XLSX 文件')
    stamp = datetime.now(BEIJING).isoformat(timespec='seconds')
    count = 0
    with db() as c:
        from engine import init_engine, refresh_merchant_profit
        init_engine(c)
        c.execute('''CREATE TABLE IF NOT EXISTS jialian_profit_file(
            file_key TEXT PRIMARY KEY, filename TEXT, status TEXT NOT NULL,
            rows INTEGER NOT NULL DEFAULT 0, error TEXT, updated_at TEXT NOT NULL)''')
        existing = c.execute('SELECT status,rows FROM jialian_profit_file WHERE file_key=?', (file_key,)).fetchone()
        if existing and existing[0] == 'done' and int(existing[1] or 0) > 0:
            return int(existing[1] or 0)
        c.execute('''INSERT INTO jialian_profit_file(file_key,filename,status,updated_at)
                     VALUES(?,?,?,?) ON CONFLICT(file_key) DO UPDATE SET status='running',error=NULL,updated_at=excluded.updated_at''',
                  (file_key, archive.name, 'running', stamp))
        occurrences = {}
        for row in _xlsx_rows(files[0]):
            oid = str(row.get('订单号') or '').strip()
            if not oid:
                continue
            def money(v):
                try: return int(round(float(str(v or 0).replace(',', '')) * 100))
                except Exception: return 0
            raw = json.dumps(row, ensure_ascii=False, default=str, sort_keys=True)
            n = occurrences.get(raw, 0); occurrences[raw] = n + 1
            line_id = hashlib.sha256(f'{file_key}|{raw}|{n}'.encode('utf-8')).hexdigest()
            c.execute('''INSERT OR IGNORE INTO jialian_profit_capture VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                      (line_id, oid, str(row.get('机具号') or '').strip(), str(row.get('商户号') or '').strip(),
                       str(row.get('商户名') or '').strip(), str(row.get('交易时间') or '').strip(),
                       str(row.get('统计日期') or default_day)[:10], money(row.get('刷卡金额')), str(row.get('费率') or '').strip(),
                       str(row.get('交易类型') or '').strip(), str(row.get('卡类型') or '').strip(),
                       str(row.get('是否封顶') or '').strip(), str(row.get('合伙人账号') or '').strip(),
                       str(row.get('合伙人姓名') or '').strip(), money(row.get('总分润金额')),
                       money(row.get('提现分润金额')), money(row.get('合伙人分润')), raw, stamp))
            count += 1
        refresh_merchant_profit(c)
        _refresh_profit_summary(c)
        c.execute("UPDATE jialian_profit_file SET rows=?,status='done',error=NULL,updated_at=? WHERE file_key=?", (count, stamp, file_key))
        c.commit()
    return count


def sync_once(day=None):
    day = day or target_day()
    with db() as c:
        from engine import init_engine
        init_engine(c)
        c.execute('''CREATE TABLE IF NOT EXISTS jialian_profit_batch(
            day TEXT PRIMARY KEY, rows INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending', error TEXT,
            updated_at TEXT NOT NULL)''')
        existing = c.execute('SELECT status,rows,error FROM jialian_profit_batch WHERE day=?', (day,)).fetchone()
        # 每个统计日成功下载一次即可；失败、未完成或中断的任务会在下一次调度时重试。
        if existing and existing[0] == 'done' and int(existing[1] or 0) > 0:
            return int(existing[1] or 0)
        # A known corrupt download must not be retried forever; request a fresh export.
        retry_fresh_export = bool(existing and existing[2] and (
            'BadZipFile' in existing[2] or 'invalid download saved=' in existing[2]))
        c.execute('''INSERT INTO jialian_profit_batch(day,status,error,updated_at)
            VALUES(?,?,NULL,?) ON CONFLICT(day) DO UPDATE SET status='running',error=NULL,updated_at=excluded.updated_at''',
                  (day, 'running', datetime.now(BEIJING).isoformat(timespec='seconds')))
        c.commit()
    source = open_source()
    if not source.check_session():
        source.close()
        raise RuntimeError('等待嘉联自动登录或人工完成验证码/二次验证')
    page = source.page
    tmp = Path(tempfile.mkdtemp(prefix='profit-', dir=str(DOWNLOAD_DIR.parent)))
    archive = None
    try:
        DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        # 重试时优先复用已有同日已生成报表，避免每 5 分钟重复创建导出任务。
        page.goto(EXPORT_URL, wait_until='domcontentloaded')
        page.wait_for_timeout(1000)
        button = _ready_download_button(page, day)
        if button is None:
            page.goto(PROFIT_URL, wait_until='domcontentloaded')
            page.wait_for_timeout(1800)
            start_label = '开始日期(不允许跨月)'
            end_label = '结束日期(不允许跨月)'
            _choose_day(page, start_label, day)
            _choose_day(page, end_label, day)
            start = _date_field(page, start_label).input_value().strip()
            end = _date_field(page, end_label).input_value().strip()
            if start != day or end != day:
                raise RuntimeError(f'分润查询日期不一致: {start} / {end}，目标 {day}')
            page.get_by_role('button', name='查询', exact=True).click(force=True)
            page.wait_for_timeout(6000)
            page.get_by_role('button', name='操作', exact=True).click(force=True)
            page.wait_for_timeout(300)
            page.get_by_text('导出POS+交易流水', exact=True).click(force=True)
            confirm = page.get_by_role('button', name='确定', exact=True)
            if confirm.count():
                confirm.last.click(force=True)
            else:
                confirm = page.get_by_text('确定', exact=True)
                if not confirm.count():
                    confirm = page.locator('.ant-modal-confirm-btns button:visible').last
                confirm.click(force=True)
            page.goto(EXPORT_URL, wait_until='domcontentloaded')
            button = _wait_download_row(page, day)
        with page.expect_download(timeout=60000) as info:
            button.click(force=True)
        download = info.value
        archive = tmp / (download.suggested_filename or f'profit-{day}.zip')
        download.save_as(str(archive))
        with zipfile.ZipFile(archive) as z:
            z.extractall(tmp / 'unpacked')
        files = list((tmp / 'unpacked').rglob('*.xlsx'))
        if not files:
            raise RuntimeError('分润流水压缩包内未找到 XLSX 文件')
        stamp = datetime.now(BEIJING).isoformat(timespec='seconds')
        parsed_rows = list(_xlsx_rows(files[0]))
        by_day = {}
        for row in parsed_rows:
            trade_day = str(row.get('交易时间') or '')[:10]
            try:
                if datetime.strptime(trade_day, '%Y-%m-%d').strftime('%Y-%m-%d') != trade_day:
                    raise ValueError()
            except ValueError:
                raise RuntimeError(f'分润明细交易日期无效：{trade_day!r}')
            by_day.setdefault(trade_day, []).append(row)
        if not parsed_rows:
            raise RuntimeError(f'{day} 分润导出文件没有有效订单，拒绝覆盖现有数据')
        count = 0
        with db() as c:
            c.execute('DELETE FROM jialian_profit_capture WHERE stat_day=?', (day,))
            occurrences = {}
            for row in parsed_rows:
                oid = str(row.get('订单号') or '').strip()
                if not oid:
                    continue
                row_day = str(row.get('交易时间') or '')[:10]
                if row_day != day and c.execute('SELECT 1 FROM jialian_profit_capture WHERE stat_day=? AND order_id=? LIMIT 1',(row_day,oid)).fetchone():
                    continue
                def money(v):
                    try: return int(round(float(str(v or 0).replace(',', '')) * 100))
                    except Exception: return 0
                raw = json.dumps(row, ensure_ascii=False, default=str, sort_keys=True)
                n = occurrences.get(raw, 0); occurrences[raw] = n + 1
                line_id = hashlib.sha256(f'{row_day}|{raw}|{n}'.encode('utf-8')).hexdigest()
                c.execute('''INSERT INTO jialian_profit_capture VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                          (line_id, oid, str(row.get('机具号') or '').strip(), str(row.get('商户号') or '').strip(),
                           str(row.get('商户名') or '').strip(), str(row.get('交易时间') or '').strip(),
                           row_day, money(row.get('刷卡金额')), str(row.get('费率') or '').strip(),
                           str(row.get('交易类型') or '').strip(), str(row.get('卡类型') or '').strip(),
                           str(row.get('是否封顶') or '').strip(), str(row.get('合伙人账号') or '').strip(),
                           str(row.get('合伙人姓名') or '').strip(), money(row.get('总分润金额')),
                           money(row.get('提现分润金额')), money(row.get('合伙人分润')), raw, stamp))
                if row_day == day: count += 1
            from engine import refresh_merchant_profit
            refresh_merchant_profit(c)
            _refresh_profit_summary(c)
            c.execute("UPDATE jialian_profit_batch SET rows=?,status='done',error=NULL,updated_at=? WHERE day=?", (count, stamp, day))
            c.commit()
        return count
    except Exception as exc:
        error = str(exc)
        if archive and archive.is_file() and not zipfile.is_zipfile(archive):
            try:
                failed_dir = DOWNLOAD_DIR / 'failed'
                failed_dir.mkdir(parents=True, exist_ok=True)
                os.chmod(failed_dir, 0o700)
                stamp_name = datetime.now(BEIJING).strftime('%Y%m%d-%H%M%S')
                saved = failed_dir / f'{day}-{stamp_name}-{archive.name}'
                shutil.copy2(archive, saved)
                os.chmod(saved, 0o600)
                signature = archive.read_bytes()[:32].hex()
                error += f' [invalid download saved={saved.name}; bytes={archive.stat().st_size}; signature={signature}]'
            except Exception as diagnostic_error:
                error += f' [download diagnostic failed: {type(diagnostic_error).__name__}]'
        with db() as c:
            c.execute("UPDATE jialian_profit_batch SET status='failed',error=?,updated_at=? WHERE day=?", (error[:500], datetime.now(BEIJING).isoformat(timespec='seconds'), day))
            c.commit()
        raise
    finally:
        source.close()
        shutil.rmtree(tmp, ignore_errors=True)


def _refresh_profit_summary(c):
    """Persist daily/organizational profit totals for the summary table."""
    c.execute('''CREATE TABLE IF NOT EXISTS jialian_profit_summary(
        stat_day TEXT NOT NULL,
        mid TEXT NOT NULL,
        card_amount INTEGER NOT NULL DEFAULT 0,
        total_profit INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL,
        PRIMARY KEY(stat_day, mid)
    )''')
    stamp = datetime.now(BEIJING).isoformat(timespec='seconds')
    c.execute('DELETE FROM jialian_profit_summary')
    c.execute('''INSERT INTO jialian_profit_summary(stat_day,mid,card_amount,total_profit,updated_at)
                 SELECT stat_day, mid, coalesce(sum(card_amount),0), coalesce(sum(total_profit),0), ?
                 FROM jialian_profit_capture
                 WHERE trim(mid)<>''
                 GROUP BY stat_day, mid''', (stamp,))


def sync_available(timeout_ms=300000, only_ranges=None):
    """扫描报表下载框，逐个处理已生成文件；成功文件不会再次下载。"""
    source = open_source()
    page = source.page
    tmp = Path(tempfile.mkdtemp(prefix='profit-files-', dir=str(DOWNLOAD_DIR.parent)))
    total = 0
    try:
        DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        page.goto(EXPORT_URL, wait_until='domcontentloaded')
        page.wait_for_timeout(1500)
        rows = page.locator('tr:visible').all()
        candidates = []
        for row in rows:
            text = row.inner_text()
            if 'posp交易流水导出' not in text or '已生成' not in text:
                continue
            found = re.search(r'(\d{4}-\d{2}-\d{2})\s*[~～]\s*(\d{4}-\d{2}-\d{2})', text)
            button = row.get_by_role('button', name='下载', exact=True)
            if found and button.count():
                candidates.append((found.group(1), found.group(2), button))
        for start, end, button in candidates:
            if only_ranges and (start, end) not in only_ranges:
                continue
            file_key = f'range:{start}:{end}'
            with db() as c:
                c.execute('''CREATE TABLE IF NOT EXISTS jialian_profit_file(
                    file_key TEXT PRIMARY KEY, filename TEXT, status TEXT NOT NULL,
                    rows INTEGER NOT NULL DEFAULT 0, error TEXT, updated_at TEXT NOT NULL)''')
                done = c.execute('SELECT status FROM jialian_profit_file WHERE file_key=?', (file_key,)).fetchone()
            if done and done[0] == 'done':
                continue
            try:
                with page.expect_download(timeout=timeout_ms) as info:
                    button.click(force=True)
                download = info.value
                archive = tmp / (download.suggested_filename or f'profit-{start}_{end}.zip')
                download.save_as(str(archive))
                total += _ingest_archive(archive, file_key, start)
            except Exception as exc:
                with db() as c:
                    stamp = datetime.now(BEIJING).isoformat(timespec='seconds')
                    c.execute('''INSERT INTO jialian_profit_file(file_key,filename,status,error,updated_at)
                                 VALUES(?,?,?,?,?) ON CONFLICT(file_key) DO UPDATE SET status='failed',error=excluded.error,updated_at=excluded.updated_at''',
                              (file_key, '', 'failed', str(exc)[:500], stamp))
                    c.commit()
        return total
    finally:
        source.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    print(sync_once())



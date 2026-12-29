"""Collect JiaLian POS+ transaction details for the previous Beijing day."""
from datetime import datetime, timedelta
import json
from zoneinfo import ZoneInfo

from jl_source import open_source
from storage import DB, db

TRADE_URL = 'https://agent.jlpay.com/p/agent/tradeManage/trade/list'
BEIJING = ZoneInfo('Asia/Shanghai')


def _target_day():
    return (datetime.now(BEIJING) - timedelta(days=1)).date().isoformat()


def _pick_day(page, label, day):
    field = page.get_by_placeholder(label, exact=True)
    # Prefer the controlled text input: this avoids accidentally selecting the
    # same day number from the previous month when the calendar opens on a
    # 30-day default range.
    try:
        field.click(force=True)
        field.press('Control+A')
        field.fill(day)
        field.press('Tab')
        page.wait_for_timeout(200)
        if field.input_value().strip() == day:
            return
    except Exception:
        pass
    try:
        field.evaluate("""(el, value) => {
            const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
            setter.call(el, value);
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            el.blur();
        }""", day)
        page.wait_for_timeout(300)
        if field.input_value().strip() == day:
            return
    except Exception:
        pass
    try:
        field.click(force=True)
        field.press('Control+A')
        page.keyboard.type(day, delay=20)
        field.press('Enter')
        page.wait_for_timeout(300)
        if field.input_value().strip() == day:
            return
    except Exception:
        pass
    field.click(force=True)
    page.wait_for_timeout(700)
    # If the target day is rendered as an adjacent-month cell, move the
    # calendar to the target month before selecting it.
    adjacent = page.locator('td.rdtDay:visible').filter(has_text=str(int(day[-2:]))).last
    if adjacent.count():
        classes = adjacent.get_attribute('class') or ''
        if 'rdtNew' in classes:
            page.locator('a.rdtNext:visible').first.click(force=True)
            page.wait_for_timeout(300)
        elif 'rdtOld' in classes:
            page.locator('a.rdtPrev:visible').last.click(force=True)
            page.wait_for_timeout(300)
    candidates = page.locator('td.rdtDay:not(.rdtOld):not(.rdtNew):visible').all()
    if not candidates:
        # Some portal builds attach the old/new classes after the first paint;
        # rescan all visible days and exclude those classes in Python.
        candidates = [cell for cell in page.locator('td.rdtDay:visible').all()
                      if not any(flag in (cell.get_attribute('class') or '')
                                 for flag in ('rdtOld', 'rdtNew'))]
    for cell in candidates:
        if cell.inner_text().strip() == str(int(day[-2:])):
            cell.click(force=True)
            page.wait_for_timeout(350)
            return
    raise RuntimeError(f'交易日期控件未找到 {day}')


def _pick_success(page):
    """Set the visible transaction-status filter to 成功 before querying."""
    placeholder = page.get_by_text('---交易状态---', exact=True).last
    if not placeholder.count():
        raise RuntimeError('交易状态筛选控件未找到')
    placeholder.click(force=True)
    page.wait_for_timeout(250)
    option = page.get_by_text('成功', exact=True).last
    if not option.count():
        raise RuntimeError('交易状态“成功”选项未找到')
    option.click(force=True)
    page.wait_for_timeout(250)


def sync_once(day=None):
    day = day or _target_day()
    with db() as connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS jialian_trade_capture(
            oid TEXT PRIMARY KEY, mid TEXT, day TEXT, amount INTEGER NOT NULL DEFAULT 0,
            fee INTEGER NOT NULL DEFAULT 0, profit INTEGER NOT NULL DEFAULT 0,
            raw TEXT NOT NULL, captured_at TEXT NOT NULL)""")
        connection.execute("""CREATE TABLE IF NOT EXISTS jialian_trade_batch(
            day TEXT PRIMARY KEY, total INTEGER NOT NULL DEFAULT 0, pages INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending', error TEXT, updated_at TEXT NOT NULL)""")
        done = connection.execute("SELECT status FROM jialian_trade_batch WHERE day=?", (day,)).fetchone()
        if done and done[0] == 'done':
            return 0
        now = datetime.now(BEIJING).isoformat(timespec='seconds')
        connection.execute("""INSERT INTO jialian_trade_batch(day,status,error,updated_at)
            VALUES(?,?,NULL,?) ON CONFLICT(day) DO UPDATE SET status='running',error=NULL,updated_at=excluded.updated_at""",
                           (day, 'running', now))
        connection.commit()

    source = open_source()
    page = source.page
    try:
        page.goto(TRADE_URL, wait_until='domcontentloaded')
        page.wait_for_timeout(2200)
        _pick_day(page, '交易开始时间', day)
        _pick_day(page, '交易结束时间', day)
        start_value = page.get_by_placeholder('交易开始时间', exact=True).input_value().strip()
        end_value = page.get_by_placeholder('交易结束时间', exact=True).input_value().strip()
        if start_value != day or end_value != day:
            raise RuntimeError(f'交易查询范围未收敛到单日: {start_value} 至 {end_value}，目标 {day}')
        _pick_success(page)
        latest = {}
        def remember(response):
            if 'businessDetailTrade' not in response.url:
                return
            try:
                latest.clear()
                latest.update(response.json())
            except Exception:
                pass
        page.on('response', remember)
        page.keyboard.press('Escape')
        page.get_by_role('button', name='查询', exact=True).click(force=True)
        page.wait_for_timeout(5000)
        # The portal's first response is authoritative for total/page count;
        # subsequent pages are selected through the visible UI, so no token is
        # extracted or persisted outside the browser session.
        size = page.locator('.antd-Select-value').last
        if size.count():
            size.click(force=True)
            options = page.get_by_text('100', exact=True)
            if options.count():
                options.last.click(force=True)
                page.wait_for_timeout(2500)
        captured = 0
        page_no = 1
        while True:
            text = page.locator('body').inner_text()
            rows = page.locator('.antd-PlainField').all_inner_texts()
            # Capture the rendered table through the API response where the
            # page exposes it; this avoids fragile column-position parsing.
            response = latest
            if response and response.get('rows'):
                with db() as connection:
                    stamp = datetime.now(BEIJING).isoformat(timespec='seconds')
                    for row in response['rows']:
                        # 嘉联成功交易同时满足接口返回码 00 和交易状态 2；
                        # 失败、超时关单等记录不进入交易统计数据库。
                        if str(row.get('retCode') or '') != '00' or str(row.get('status') or '') != '2':
                            continue
                        oid = str(row.get('listId') or '').strip()
                        if not oid:
                            continue
                        connection.execute(
                            'INSERT OR REPLACE INTO jialian_trade_capture(oid,mid,day,amount,fee,profit,raw,captured_at) VALUES(?,?,?,?,?,?,?,?)',
                            (oid, str(row.get('merNo') or '').strip(), str(row.get('tradeTime') or day)[:10],
                             int(row.get('amount') or 0), int(row.get('fee') or 0), 0,
                             json.dumps(row, ensure_ascii=False), stamp))
                        connection.execute(
                            'INSERT OR REPLACE INTO transaction_detail(oid,mid,day,amount,fee,profit) VALUES(?,?,?,?,?,?)',
                            (oid, str(row.get('merNo') or '').strip(), str(row.get('tradeTime') or day)[:10],
                             int(row.get('amount') or 0), int(row.get('fee') or 0), 0))
                        captured += 1
                    connection.commit()
            stat = page.get_by_text('显示第', exact=False).last
            if not stat.count() or '总共' not in stat.inner_text():
                break
            total_text = stat.inner_text()
            import re
            m = re.search(r'总共\s*(\d+)', total_text)
            total = int(m.group(1)) if m else captured
            page_size = 100 if size.count() else 20
            if page_no * page_size >= total:
                break
            page_no += 1
            item = page.locator('.antd-Pagination-pager-item').filter(has_text=str(page_no)).last
            if item.count():
                item.click(force=True)
            else:
                jump = page.locator('input').last
                jump.fill(str(page_no)); jump.press('Enter')
            page.wait_for_timeout(1200)
        with db() as connection:
            connection.execute("UPDATE jialian_trade_batch SET total=?,pages=?,status='done',error=NULL,updated_at=? WHERE day=?",
                               (captured, page_no, datetime.now(BEIJING).isoformat(timespec='seconds'), day))
            connection.commit()
        return captured
    except Exception as exc:
        with db() as connection:
            connection.execute("UPDATE jialian_trade_batch SET status='failed',error=?,updated_at=? WHERE day=?",
                               (str(exc)[:500], datetime.now(BEIJING).isoformat(timespec='seconds'), day))
            connection.commit()
        raise
    finally:
        source.close()

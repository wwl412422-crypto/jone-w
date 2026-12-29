"""嘉联采集器 v2：以可见列表行作为结果判据，避免旧空状态节点误判。"""
from jl_source import (JiaLianSource as _Base, LIST_URL, PARTNER, DETAIL_WAIT_MS,
                        FULL_END, FULL_START, PAGE_RANGE)
import re
from storage import ROOT


class JiaLianSource(_Base):
    """兼容原同步接口，强化查询提交、结果确认和列表读取。"""

    def _visible_rows(self):
        table = self._list_table()
        rows = []
        seen = set()
        buttons = table.get_by_role('button', name='查看', exact=True).all()
        for button in buttons:
            try:
                node = button.locator('xpath=ancestor::tr[1]')
                if not node.count():
                    node = button.locator('xpath=ancestor::*[@role="row"][1]')
                if not node.count() or not node.is_visible():
                    continue
                key = node.inner_text()
                if key in seen:
                    continue
                seen.add(key)
                rows.append(node)
            except Exception:
                continue
        print(f'列表行诊断：查看按钮 {len(buttons)} 个，识别可读行 {len(rows)} 个', flush=True)
        return rows

    def _search(self, period, mid=''):
        # 严格按人工步骤进入：登录后 -> 商户管理 -> 全部商户。
        self.page.goto('https://agent.jlpay.com/p/agent/home', wait_until='domcontentloaded')
        # 通知弹窗是延迟挂载的，提前屏蔽其遮罩，避免稍后拦截菜单点击。
        self.page.add_style_tag(content='.ant-modal-wrap,.ant-modal-mask{display:none!important;pointer-events:none!important;}')
        # 首页可能再次弹出营销通知，先关闭可见弹窗，避免遮挡菜单。
        for selector in ('.ant-modal-wrap:visible', '[role="dialog"]:visible'):
            for modal in self.page.locator(selector).all():
                try:
                    close = modal.locator('.ant-modal-close, button[aria-label="Close"], button[aria-label="关闭"]').first
                    if close.count() and close.is_visible():
                        close.click(force=True)
                    else:
                        self.page.keyboard.press('Escape')
                except Exception:
                    continue
        # Some portal builds render the close control without a usable
        # bounding box; remove only the visible notice overlay as fallback.
        self.page.evaluate("""() => {
          for (const el of document.querySelectorAll('.ant-modal-wrap, .ant-modal-mask')) {
            if (getComputedStyle(el).display !== 'none') el.remove();
          }
        }""")
        self.page.wait_for_timeout(500)
        self.page.get_by_text('商户管理', exact=True).first.wait_for(timeout=120000)
        all_merchants = self.page.get_by_text('全部商户', exact=True).first
        if not all_merchants.is_visible():
            self.page.get_by_text('商户管理', exact=True).first.click()
            self.page.wait_for_timeout(500)
        all_merchants.click()
        self.page.get_by_role('button', name='查询', exact=True).wait_for(timeout=120000)
        from datetime import date
        start = date.fromisoformat(period)
        fields = []
        for label in ('申请开始时间', '申请截止时间'):
            field = self.page.get_by_placeholder(label, exact=True).first
            field.click(force=True)
            self.page.wait_for_timeout(500)
            # 页面实际使用的日期控件版本可能是 Ant、Element 或定制面板；
            # 统一扫描当前可见日期表格单元格，不向输入框直接写日期。
            cells = self.page.locator('td.rdtDay:visible, td:visible').all()
            if not cells:
                debug = self.page.evaluate("""() => Array.from(document.querySelectorAll('*')).filter(el => {
                  const s = getComputedStyle(el), r = el.getBoundingClientRect();
                  return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0 && el.children.length === 0 && el.textContent.trim() === '6';
                }).slice(-20).map(el => ({tag: el.tagName, cls: el.className, parent: el.parentElement && el.parentElement.className}))""")
                print(f'{period}: 日期元素调试 {debug}', flush=True)
                cells = self.page.locator('[class*="day"]:visible, [class*="date"]:visible, [class*="cell"]:visible').all()
            chosen = None
            for candidate in cells:
                title = candidate.get_attribute('title') or ''
                data_value = candidate.get_attribute('data-value') or ''
                classes = candidate.get_attribute('class') or ''
                if ('rdtDay' in classes and 'rdtDisabled' not in classes and data_value == str(start.day)) or (('available' in classes or 'ant-picker-cell' in classes) and 'disabled' not in classes and title == start.isoformat()):
                    chosen = candidate
                    break
            if chosen is None:
                # 兼容没有 title 属性的日期控件，只从当前弹层中选可用日期格。
                for candidate in cells:
                    classes = candidate.get_attribute('class') or ''
                    data_value = candidate.get_attribute('data-value') or ''
                    if (('rdtDay' in classes and 'rdtDisabled' not in classes and data_value == str(start.day)) or ('disabled' not in classes and ('available' in classes or 'ant-picker-cell' in classes)) and candidate.inner_text().strip() == str(start.day)):
                        chosen = candidate
                        break
            if chosen is None:
                debug_paths = []
                try:
                    debug_dir = ROOT / 'data'
                    debug_dir.mkdir(parents=True, exist_ok=True)
                    screenshot = debug_dir / f'date-debug-{period}.png'
                    html = debug_dir / f'date-debug-{period}.html'
                    self.page.screenshot(path=str(screenshot), full_page=False)
                    html.write_text(self.page.content(), encoding='utf-8')
                    debug_paths = [str(screenshot), str(html)]
                except Exception as debug_error:
                    print(f'{period}: 保存日期控件诊断失败：{type(debug_error).__name__}: {debug_error}', flush=True)
                print(f'{period}: 日期控件未匹配，页面={self.page.url}，标题={self.page.title()}，诊断={debug_paths}', flush=True)
                raise RuntimeError(f'{period}: 日历中未找到可选日期 {start.isoformat()}')
            chosen.click(force=True)
            self.page.wait_for_timeout(700)
            fields.append(field)
        values = [f.input_value() for f in fields]
        print(f'{period}: v2 日期值 {values[0]} / {values[1]}', flush=True)
        if values != [start.isoformat(), start.isoformat()]:
            raise RuntimeError(f'{period}: 日期控件未接受同日 T-1 值 {values}')
        # 严格按操作顺序：选择开始时间、选择截止时间、点击查询。
        self.page.get_by_role('button', name='查询', exact=True).click()
        # 嘉联列表接口在日期查询后可能延迟刷新，固定等待 30 秒再判断结果。
        self.page.wait_for_timeout(30000)
        print(f'{period}: 已按开始时间/截止时间同日查询，等待读取结果', flush=True)

    def is_empty_result(self):
        # 只以可见行判定；不读取隐藏“暂无数据”节点。
        return not self._visible_rows()

    def list_page(self, period, cursor):
        # v2 首页直接读取当前可见结果；4 条以内无需依赖易变的分页文本。
        if getattr(self, 'prepared_period', None) != period:
            self._search(period)
        rows = self._visible_rows()
        if not rows:
            raise RuntimeError(f'{period}: v2 查询结果为空')
        ids = []
        seen_mids = set()
        expected_rows = len(rows)
        for index in range(expected_rows):
            # 详情弹窗关闭后页面会重新渲染，不能继续使用旧的 row locator。
            current_rows = self._visible_rows()
            if len(current_rows) != expected_rows:
                raise RuntimeError(f'{period}: 详情返回后列表行数变化，期望 {expected_rows} 行，实际 {len(current_rows)} 行')
            row = current_rows[index]
            try:
                detail = self._read_detail(row)
                mid = detail['mid'].strip()
                if mid in seen_mids:
                    raise RuntimeError(f'{period}: 第 {index + 1} 行读取到重复商户号 {mid}')
                seen_mids.add(mid)
                self.cached[mid] = detail
                ids.append(mid)
            except Exception as exc:
                print(f'v2 跳过第 {index} 行详情：{exc}', flush=True)
            finally:
                close = self.page.get_by_role('button', name='关闭', exact=True)
                if close.count() and close.last.is_visible():
                    close.last.click(force=True)
                    self._list_table().wait_for()
        if len(ids) != expected_rows or len(ids) != len(set(ids)):
            raise RuntimeError(f'{period}: 商户号校验失败，列表 {expected_rows} 行，唯一商户号 {len(set(ids))} 个')
        if not ids:
            raise RuntimeError(f'{period}: v2 详情全部读取失败')
        print(f'v2 列表读取：{len(ids)} 户', flush=True)
        return ids, None

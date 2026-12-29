"""Read-only JiaLian partner portal adapter for PostalData."""
from datetime import date, datetime, timedelta
from pathlib import Path
import re
import json
import os
import time
import subprocess
import shutil
import urllib.request
from urllib.parse import urlparse, parse_qs, unquote
from zoneinfo import ZoneInfo
from jl_sync import AuthorizationRequired

LIST_URL = 'https://agent.jlpay.com/p/agent/business/allBusiness/list'
# 嘉联“我的机具”库存接口（与浏览器页面 /p/agent/stock/list 一致）。
INVENTORY_URL = 'https://agent.jlpay.com/front/myPhysnListRpc'
# 专用持久化 Chrome 配置：人工登录后的 Cookie/会话由 Chrome 配置保存，
# 后续启动自动复用；不保存或读取明文账号密码。
PROFILE = Path(os.environ.get('JL_PROFILE', str(Path(__file__).resolve().parent / 'data' / 'jl-chrome-manual')))
CDP_PORT = int(os.environ.get('JL_CDP_PORT', '9222'))
PARTNER = '邮政金融局'
FULL_START = date(2026, 1, 1)
FULL_END = datetime.now(ZoneInfo('Asia/Shanghai')).date() - timedelta(days=1)
PAGE_RANGE = re.compile(r'显示第\s*(\d+)\s*到第\s*(\d+)\s*条记录[，,]\s*总共\s*(\d+)\s*条记录')
QUERY_SETTLE_MS = 1800
RESULT_SETTLE_MS = 2200
DETAIL_WAIT_MS = 30000


def open_source():
    return JiaLianSource()


class JiaLianSource:
    def __init__(self, *, headless=True):
        from playwright.sync_api import sync_playwright
        self.playwright = sync_playwright().start()
        try:
            endpoint = f'http://127.0.0.1:{CDP_PORT}'
            if not self._cdp_ready(endpoint):
                self._start_dedicated_chrome()
            # 状态检查、采集任务均连接同一个常驻 Chrome 实例。
            self.browser = self.playwright.chromium.connect_over_cdp(endpoint, timeout=60000)
            self.context = self.browser.contexts[0] if self.browser.contexts else self.browser.new_context()
            self._connected_over_cdp = True
        except Exception:
            self.playwright.stop()
            raise
        # A prior login can leave a stale login tab before the authenticated
        # tab. Prefer the existing authenticated portal page instead of pages[0].
        pages = list(self.context.pages)
        self.page = next((page for page in pages
                          if page.url.startswith('https://agent.jlpay.com/p/agent/')
                          and '/login/' not in page.url), None)
        if self.page is None:
            self.page = next((page for page in pages
                              if page.url.startswith('https://agent.jlpay.com/')), None)
        if self.page is None:
            self.page = pages[0] if pages else self.context.new_page()
        print(f'复用嘉联标签页：{self.page.url}', flush=True)
        self.page.set_default_timeout(30000)
        self.cached = {}
        self.last_keepalive = time.monotonic()

    @staticmethod
    def _cdp_ready(endpoint):
        try:
            with urllib.request.urlopen(endpoint + '/json/version', timeout=1) as response:
                return response.status == 200
        except Exception:
            return False

    def _start_dedicated_chrome(self):
        PROFILE.mkdir(parents=True, exist_ok=True)
        if os.name == 'nt':
            candidates = [os.environ.get('JL_CHROME_EXE', ''),
                r'C:\Program Files\Google\Chrome\Application\chrome.exe',
                r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
                os.path.expandvars(r'%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe')]
            chrome = next((p for p in candidates if p and Path(p).exists()), None)
        else:
            candidates = [os.environ.get('JL_CHROME_EXE', '')] + [
                shutil.which(name) for name in ('google-chrome-stable','google-chrome','chromium','chromium-browser')]
            chrome = next((p for p in candidates if p and Path(p).exists()), None)
        if not chrome:
            raise RuntimeError('找不到 Chrome，请先安装 Chrome 或设置 JL_CHROME_EXE')
        chrome_env = os.environ.copy()
        chrome_args = [
            chrome,
            f'--remote-debugging-port={CDP_PORT}',
            f'--user-data-dir={PROFILE}',
            '--password-store=gnome',
            '--no-first-run', '--no-default-browser-check',
            '--disable-session-crashed-bubble',
        ]
        if os.name != 'nt':
            # Scheduled services can reuse the user's unlocked Secret Service
            # keyring and current RDP display when those sessions are available.
            bus = Path(f'/run/user/{os.getuid()}/bus')
            if bus.exists():
                chrome_env.setdefault('DBUS_SESSION_BUS_ADDRESS', f'unix:path={bus}')
            if not chrome_env.get('DISPLAY') and Path('/tmp/.X11-unix/X10').exists() and Path('/home/wwl/.Xauthority').exists():
                chrome_env['DISPLAY'] = ':10'
                chrome_env['XAUTHORITY'] = '/home/wwl/.Xauthority'
            if not chrome_env.get('DISPLAY'):
                chrome_args.append('--headless=new')
        chrome_args.append('https://agent.jlpay.com/')
        subprocess.Popen(chrome_args, close_fds=True,
                         start_new_session=(os.name != 'nt'), env=chrome_env)
        endpoint = f'http://127.0.0.1:{CDP_PORT}'
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self._cdp_ready(endpoint):
                return
            time.sleep(.5)
        raise RuntimeError('专用 Chrome 启动超时，未建立共享会话')

    def maybe_keepalive(self, interval_seconds=1200):
        """在安全采集间隔刷新专用 Chrome 页面并确认会话仍有效。"""
        if time.monotonic() - self.last_keepalive < interval_seconds:
            return None
        self.page.reload(wait_until='domcontentloaded', timeout=60000)
        self.page.wait_for_timeout(2000)
        ok = self.check_session()
        self.last_keepalive = time.monotonic()
        return ok

    def close(self, *, close_browser=True):
        """Close the dedicated Chrome after each run; the next run starts it on demand."""
        if getattr(self, '_connected_over_cdp', False):
            try:
                if close_browser:
                    session = self.browser.new_browser_cdp_session()
                    session.send('Browser.close')
            except Exception:
                # Chrome may already have exited; still release Playwright.
                pass
            finally:
                self.playwright.stop()
            return
        if os.environ.get('JL_KEEP_BROWSER') == '1':
            self.playwright.stop()
            return
        try:
            self.context.close()
        finally:
            self.playwright.stop()

    def check_session(self, login_wait_seconds=None):
        """Reuse an authenticated session or submit Chrome's saved autofill.

        Password values are checked only in the browser for non-emptiness and
        are never returned to Python, logged, or persisted by PostalData.
        """
        timeout = int(login_wait_seconds or os.environ.get('JL_LOGIN_WAIT_SECONDS', '300'))
        deadline = time.monotonic() + max(0, timeout)
        self.page.goto(LIST_URL, wait_until='domcontentloaded')
        autofill_checked = False
        auto_submitted = False
        while True:
            try:
                query = self.page.get_by_role('button', name='查询', exact=True)
                if query.count() and query.first.is_visible():
                    self.page.wait_for_timeout(1000)
                    return True
                # Some valid sessions redirect a deep link to the portal home.
                # Recognize the authenticated shell by its merchant menu and
                # absence of a visible password form.
                shell = self.page.evaluate("""() => {
                  const visible = el => {
                    if (!el) return false;
                    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                  };
                  const password = [...document.querySelectorAll('input[type=password]')].some(visible);
                  const body = document.body ? document.body.innerText : '';
                  return !password && /商户管理|全部商户/.test(body);
                }""")
                if shell:
                    self.page.wait_for_timeout(500)
                    return True
            except Exception:
                pass

            password = self.page.locator('input[type=password]').first
            if password.count() and not autofill_checked:
                try:
                    password.focus()
                    self.page.wait_for_timeout(1200)
                    ready = self.page.evaluate("""() => {
                      const pwd = document.querySelector('input[type=password]');
                      const visible = el => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                      };
                      const inputs = [...document.querySelectorAll('input')].filter(el =>
                        el.type !== 'password' && el.type !== 'checkbox' && visible(el));
                      const account = inputs.find(el =>
                        /账号|账户|用户名|手机号|user|account|phone/i.test((el.placeholder||'')+' '+(el.name||''))) || inputs[0];
                      return Boolean(visible(pwd) && pwd.value && account && account.value.trim());
                    }""")
                    if ready and not auto_submitted:
                        consent = self.page.locator('input[type=checkbox]').first
                        if consent.count() and not consent.is_checked():
                            consent.check(force=True)
                        login = self.page.locator('button').filter(has_text=re.compile(r'登\s*录')).first
                        if login.count():
                            login.click(force=True)
                            auto_submitted = True
                except Exception:
                    pass
                autofill_checked = True

            if time.monotonic() >= deadline:
                return False
            # Keep the RDP-visible login form open long enough for manual login
            # or CAPTCHA/second-factor completion when saved autofill is absent.
            self.page.wait_for_timeout(1000)

    def _list_table(self):
        return self.page.get_by_role('table').filter(has=self.page.get_by_text('合伙人姓名', exact=True))

    def _dismiss_ai_overlay(self):
        """移除嘉联右下角 AI 客服浮层，避免拦截列表行按钮点击。"""
        self.page.evaluate("""() => {
          const nodes = [...document.querySelectorAll('*')];
          for (const node of nodes) {
            const text = (node.innerText || '').trim();
            const aria = node.getAttribute('aria-label') || '';
            if (text !== 'AI客服' && !aria.includes('AI客服')) continue;
            let target = node;
            for (let i = 0; i < 6 && target.parentElement; i++) {
              const style = getComputedStyle(target);
              const rect = target.getBoundingClientRect();
              if (style.position === 'fixed' || (rect.width > 80 && rect.height > 40)) {
                target.style.setProperty('display', 'none', 'important');
                break;
              }
              target = target.parentElement;
            }
          }
        }""")

    def _enlarge_page_size(self):
        """尽量将列表页大小调到 100，失败不影响采集。"""
        try:
            self.page.evaluate("""() => {
              const els = [...document.querySelectorAll('input,select,[role="combobox"]')];
              const el = els.find(x => (x.value || x.innerText || '').trim() === '20');
              if (el && el.tagName === 'SELECT') {
                const opt = [...el.options].find(o => o.value === '100' || o.textContent.trim() === '100');
                if (opt) { el.value = opt.value; el.dispatchEvent(new Event('change', {bubbles:true})); }
              }
            }""")
        except Exception:
            pass

    def _search(self, period, mid=''):
        start = date.fromisoformat(period) if period != 'full' else FULL_START
        end = start if period != 'full' else FULL_END
        # 每次查询都从空值开始写入，避免日期组件保留上一次查询的内部状态。
        for label, value in (('申请开始时间', start.isoformat()), ('申请截止时间', end.isoformat())):
            field = self.page.get_by_placeholder(label, exact=True).or_(self.page.get_by_role('textbox', name=label, exact=True)).first
            # 日期控件偶尔会在定时任务刚启动时吞掉第一次输入；重试并在
            # 最后使用原生 setter 触发 input/change，确保查询条件真正提交。
            for attempt in range(3):
                self.page.keyboard.press('Escape')
                self.page.wait_for_timeout(250)
                field.click(force=True)
                field.press('Control+A')
                field.fill('')
                field.fill(value)
                field.press('Tab' if attempt < 2 else 'Enter')
                self.page.wait_for_timeout(650 + attempt * 350)
                if field.input_value() == value:
                    break
                if attempt == 2:
                    field.evaluate("""(el, v) => {
                      const setter = Object.getOwnPropertyDescriptor(
                        HTMLInputElement.prototype, 'value').set;
                      setter.call(el, v);
                      el.dispatchEvent(new Event('input', {bubbles: true}));
                      el.dispatchEvent(new Event('change', {bubbles: true}));
                    }""", value)
                    self.page.wait_for_timeout(500)
            if field.input_value() != value:
                raise RuntimeError(f'嘉联日期控件未接受查询日期: {label}={value}')

        merchant_field = self.page.get_by_placeholder('商户号', exact=True)
        merchant_field.click()
        merchant_field.press('Control+A')
        merchant_field.fill(mid)
        self._dismiss_ai_overlay()
        print(f'{period}: 已确认日期 {start.isoformat()} 至 {end.isoformat()}，准备查询', flush=True)
        self.page.get_by_role('button', name='查询', exact=True).click()
        # 给日期组件、请求和表格渲染留出稳定时间，不能立即读取旧列表。
        self.page.wait_for_timeout(QUERY_SETTLE_MS)
        self._list_table().wait_for(timeout=30000)
        self._dismiss_ai_overlay()
        # 查询接口响应可能较慢；只判断可见结果，避免隐藏旧节点“暂无数据”误判。
        self.page.wait_for_function("""() => {
            const visible = el => { if (!el) return false; const s=getComputedStyle(el),r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0; };
            const empty = [...document.querySelectorAll('*')].some(el => visible(el) && (el.innerText||'').trim()==='暂无数据');
            const text = document.body ? document.body.innerText : '';
            const range = /显示第\\s*\\d+\\s*到第\\s*\\d+\\s*条记录/.test(text);
            const view = [...document.querySelectorAll('button')].some(el => visible(el) && (el.innerText||'').trim()==='查看');
            return range || empty;
        }""", timeout=120000)
        self.page.wait_for_timeout(RESULT_SETTLE_MS)
        self._dismiss_ai_overlay()
        self._enlarge_page_size()
        # 调整每页数量可能触发第二次接口请求，再等待一次稳定结果。
        self.page.wait_for_timeout(RESULT_SETTLE_MS)
        self.page.wait_for_function("""() => {
            const visible = el => { if (!el) return false; const s=getComputedStyle(el),r=el.getBoundingClientRect(); return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0; };
            const empty = [...document.querySelectorAll('*')].some(el => visible(el) && (el.innerText||'').trim()==='暂无数据');
            const text = document.body ? document.body.innerText : '';
            const range = /显示第\\s*\\d+\\s*到第\\s*\\d+\\s*条记录/.test(text);
            const view = [...document.querySelectorAll('button')].some(el => visible(el) && (el.innerText||'').trim()==='查看');
            return range || empty;
        }""", timeout=120000)
        print(f'{period}: 查询结果已稳定，可开始读取', flush=True)

    def is_empty_result(self):
        table = self._list_table()
        # 嘉联分页范围是服务端返回的权威总数；优先使用它，避免旧空状态节点误判。
        try:
            _first, _last, total = self._range()
            return total == 0
        except Exception:
            pass
        # 页面会保留隐藏的“暂无数据”节点，不能只按 count 判断。
        empty_nodes = table.get_by_text('暂无数据', exact=True).all()
        visible_empty = any(node.is_visible() for node in empty_nodes)
        visible_view = any(button.is_visible() for button in
                           table.get_by_role('button', name='查看', exact=True).all())
        return visible_empty and not visible_view

    def _range(self):
        values = self.page.get_by_text(PAGE_RANGE).all_inner_texts()
        if not values:
            raise RuntimeError('无法确认嘉联分页总数')
        ranges = [tuple(map(int, PAGE_RANGE.search(text).groups())) for text in values
                   if PAGE_RANGE.search(text)]
        if not ranges:
            raise RuntimeError('无法解析嘉联分页范围')
        # 页面可能同时渲染顶部和底部分页，取总记录数最大的有效范围。
        return max(ranges, key=lambda item: (item[2], item[1]))

    def _select_page(self, index):
        first, last, total = self._range()
        page_size = last - first + 1 if last < total else (
            (first - 1) // max(index - 1, 1) if first > 1 else last)
        current = (first - 1) // page_size + 1
        if current > index:
            raise RuntimeError('当前查询页超过断点页，请重新查询')
        for page_number in range(current + 1, index + 1):
            expected_first = (page_number - 1) * page_size + 1
            buttons = self.page.get_by_role('button', name=str(page_number), exact=True)
            if not buttons.count():
                raise RuntimeError(f'找不到嘉联分页按钮 {page_number}')
            buttons.last.click()
            self.page.get_by_text(re.compile(rf'显示第\s*{expected_first}\s*到第')).first.wait_for()

    def _matching_rows(self):
        table = self._list_table()
        # 嘉联页面的 data-item 嵌套结构会让按文本找行漏掉虚拟化行。
        # 以每个“查看”按钮为锚点反查真实表格行，再校验合伙人字段。
        rows = []
        buttons = table.get_by_role('button', name='查看', exact=True).all()
        seen = set()
        for button in buttons:
            row = button.locator('xpath=ancestor::*[@role="row"][1]')
            if not row.count() or not row.get_by_role('button', name='查看', exact=True).count():
                continue
            text = row.inner_text()
            if PARTNER not in text:
                continue
            # 同一按钮可能被前端重复渲染，按文本和按钮数量去重。
            key = (text, row.get_by_role('button', name='查看', exact=True).count())
            if key in seen:
                continue
            seen.add(key)
            if row.count():
                rows.append(row)
        print(f'列表行诊断：查看按钮 {len(buttons)} 个，识别邮政金融局行 {len(rows)} 个', flush=True)
        return rows

    def _read_detail(self, row):
        row.scroll_into_view_if_needed()
        self._dismiss_ai_overlay()
        row.get_by_role(
            'button', name='查看', exact=True).click(force=True)
        # 详情接口按需加载；等待关键字段出现即可，不再每户固定阻塞 30 秒。
        manager_label = self.page.get_by_text('归属银行客户经理', exact=True)
        manager_label.wait_for(timeout=DETAIL_WAIT_MS)

        summary = self.page.get_by_role('table').filter(has=manager_label)
        body_lines = [line.strip() for line in self.page.locator('body').inner_text().splitlines()
                      if line.strip()]
        try:
            summary_lines = [line.strip() for line in summary.inner_text().splitlines() if line.strip()]
        except Exception:
            summary_lines = []
        field_labels = {
            '商户号', '商户名', '经营名称', '归属合伙人', '归属银行客户经理',
            '入网时间', '进件时间', '入网日期', '机身号', '终端号',
            '员工姓名', '员工账号', '商户状态', '商户类型', '入网机型',
        }

        def field(label):
            # 页面当前版本把详情表渲染为 data-item，普通 XPath 不一定能定位到值。
            # 纯文本按“标签下一行”读取，避免因前端 ARIA 结构变化丢失字段。
            # 优先在详情表自身取值，避免把后台列表或弹窗外的标签串入解析。
            for lines in (summary_lines, body_lines):
                try:
                    pos = lines.index(label)
                except ValueError:
                    continue
                for value in lines[pos + 1:pos + 8]:
                    if value and value not in ('修改', '变更记录') and value != label and value not in field_labels:
                        if label in ('商户号', '机身号', '终端号') and not re.search(r'[0-9A-Za-z]', value):
                            continue
                        return value
            text = summary.get_by_text(label, exact=True)
            if not text.count():
                return ''
            # 嘉联详情页使用 ARIA data-item/rowheader，而不是标准 th/td。
            # 先按行读取第二项，兼容两种 DOM 结构。
            row = text.locator('xpath=ancestor::*[@role="row"][1]')
            if row.count():
                cells = [value.strip() for value in row.get_by_role('cell').all_inner_texts()]
                if len(cells) >= 2:
                    return cells[-1]
                content = row.inner_text().strip()
                if content.startswith(label):
                    return content[len(label):].strip()
            cell = text.locator(
                'xpath=ancestor-or-self::*[self::th or self::td or @role="rowheader" or @role="cell"][1]'
                '/following-sibling::*[1]')
            return cell.inner_text().strip()

        partner = re.split(r'[（(]', field('归属合伙人'), maxsplit=1)[0].strip()
        if partner != PARTNER:
            raise ValueError('商户详情归属与列表不一致')
        terminals = self.page.get_by_role('table').filter(
            has=self.page.get_by_role('columnheader', name='机身号', exact=True)).filter(
            has=self.page.get_by_role('columnheader', name='终端号', exact=True))
        terminals.get_by_role('columnheader', name='机身号', exact=True).wait_for()
        column = [value.strip() for value in terminals.get_by_role('columnheader').all_text_contents()].index('机身号')
        serials = [row.get_by_role('cell').nth(column).inner_text().strip()
                   for row in terminals.get_by_role('row').all()[1:]
                   if row.get_by_role('cell').count() > column]
        # 新版详情页基础信息可能不展示商户号，渠道信息中的编号也可能只有
        # 10 位。详情链接参数 mno 才是列表对应的 12-18 位商户号。
        mid = ''
        try:
            params = parse_qs(urlparse(self.page.url).query).get('params', [''])[0]
            payload = json.loads(unquote(params))
            candidate = str(payload.get('mno') or '').strip()
            if re.fullmatch(r'\d{12,18}', candidate):
                mid = candidate
        except Exception:
            pass
        try:
            if not mid:
                merchant_labels = self.page.get_by_text('商户号', exact=True)
                if merchant_labels.count():
                    label_node = merchant_labels.first
                    for level in range(1, 8):
                        ancestor = label_node.locator('xpath=' + '/..' * level)
                        text = ancestor.inner_text()
                        candidates = re.findall(r'(?<!\d)\d{12,18}(?!\d)', text)
                        if candidates:
                            mid = candidates[0]
                            break
        except Exception:
            pass
        if not re.fullmatch(r'\d{12,18}', mid or ''):
            raw_mid = field('商户号')
            if raw_mid:
                mid_candidates = re.findall(r'(?<!\d)\d{12,18}(?!\d)', raw_mid)
                mid = mid_candidates[0] if mid_candidates else raw_mid.strip()
        if not re.fullmatch(r'\d{12,18}', mid or ''):
            raise ValueError(f'未读取到有效商户号: {mid or ""}')
        joined = ''
        for label in ('入网时间', '进件时间', '入网日期'):
            try:
                joined = field(label)
                if joined:
                    break
            except Exception:
                continue
        # 列表详情链接本身带 regTime，作为详情页未显示入网时间时的可靠回退。
        if not joined:
            try:
                params = parse_qs(urlparse(self.page.url).query).get('params', [''])[0]
                payload = json.loads(unquote(params))
                joined = str(payload.get('regTime') or '').strip()
            except Exception:
                pass
        return {'mid': mid, 'partner': partner, 'name': field('商户名'),
                'joined': joined, 'manager': field('归属银行客户经理'), 'serials': serials}

    def list_page(self, period, cursor):
        page_number = int(cursor or '1')
        if getattr(self, 'prepared_period', None) != period:
            self._search(period)
        try:
            self.page.get_by_text(PAGE_RANGE).first.wait_for(timeout=15000)
        except Exception:
            # 嘉联在无结果时不渲染分页范围，只显示“暂无数据”。这属于
            # 有效的空批次，不应被误记为“列表读取失败”并反复重试。
            if self.is_empty_result():
                print(f'{period}: 查询结果为空，批次标记为已读取', flush=True)
                return [], None
            raise
        if self.is_empty_result():
            raise RuntimeError('嘉联列表无数据，需验证本次查询是否已成功提交')
        self._select_page(page_number)
        first, last, total = self._range()
        print(f'分页诊断：第 {page_number} 页，页面范围 {first}-{last}/{total}', flush=True)
        ids = []
        for index, row in enumerate(self._matching_rows(), start=1):
            try:
                detail = self._read_detail(row)
            except Exception as exc:
                print(f'跳过第 {index} 行详情：{exc}', flush=True)
                continue
            self.cached[detail['mid']] = detail
            ids.append(detail['mid'])
            self.page.get_by_role('button', name='关闭', exact=True).click()
            self._list_table().wait_for()
            if self._range()[1:] != (last, total):
                raise RuntimeError('返回商户列表后分页发生变化')
        expected = last - first + 1
        if len(ids) != expected:
            raise RuntimeError(f'列表第 {page_number} 页应读取 {expected} 户，实际识别 {len(ids)} 户')
        print(f'列表入队诊断：第 {page_number} 页入队 {len(ids)} 户', flush=True)
        return ids, str(page_number + 1) if last < total else None

    def detail(self, mid):
        if mid in self.cached:
            return self.cached[mid]
        self._search('full', mid)
        rows = self._matching_rows()
        if len(rows) != 1:
            raise ValueError('商户查询未唯一命中')
        result = self._read_detail(rows[0])
        self.page.get_by_role('button', name='关闭', exact=True).click()
        if result['mid'] != mid:
            raise ValueError('商户号与查询条件不一致')
        return result

    def inventory_rows(self, account='13216718111a', page_size=100, *, session_checked=False):
        """读取嘉联“我的机具”库存列表，复用当前专用 Chrome 会话 Cookie。"""
        # Callers using the latest visible-session flow already verified the
        # session immediately before this request; navigating back to the
        # merchant list here can invalidate a still-valid inventory page.
        if not session_checked and not self.check_session():
            raise AuthorizationRequired('需要登录')
        self.page.goto('https://agent.jlpay.com/p/agent/stock/list', wait_until='domcontentloaded')
        self.page.wait_for_timeout(1500)
        payload = {
            # 网页真实请求字段：已下拨=isDown=1，合伙人手机号=phone；机具状态留空表示按页面全部状态获取。
            'phone': account, 'isDown': '1',
            'bindDateStart': '', 'bindDateEnd': '', 'activateStatus': '',
            'activateDateStart': '', 'activateDateEnd': '', 'pageSize': page_size,
            'pageIndex': 1, 'order': 'asc', 'limit': page_size, 'offset': 0,
        }
        data = self.page.evaluate("""async ({url,payload}) => {
          const r = await fetch(url, {method:'POST', credentials:'include',
            headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
          return await r.json();
        }""", {'url': INVENTORY_URL, 'payload': payload})
        if str(data.get('ret_code') or '').upper() in ('S401', '401'):
            raise RuntimeError(data.get('ret_msg') or '嘉联库存接口返回失败')
        total = int(data.get('total') or 0)
        rows = list(data.get('rows') or [])
        for page_index in range(2, (total + page_size - 1) // page_size + 1):
            payload.update(pageIndex=page_index, offset=(page_index - 1) * page_size)
            page_data = self.page.evaluate("""async ({url,payload}) => {
              const r = await fetch(url, {method:'POST', credentials:'include',
                headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
              return await r.json();
            }""", {'url': INVENTORY_URL, 'payload': payload})
            rows.extend(page_data.get('rows') or [])
        return rows, {'total': total, 'downCount': data.get('downCount'),
                      'bindCount': data.get('bindCount'), 'actCount': data.get('actCount')}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--login', action='store_true')
    options = parser.parse_args()
    source = JiaLianSource(headless=not options.login)
    try:
        if options.login:
            source.page.goto('https://agent.jlpay.com/', wait_until='domcontentloaded')
            source.page.wait_for_url(re.compile(r'^https://agent\.jlpay\.com/p/agent/(?:home|business/allBusiness/list)(?:[?#].*)?$'), timeout=180000)
        if not source.check_session():
            raise SystemExit('未检测到嘉联登录会话')
        source.page.get_by_role('button', name='查询', exact=True).click()
        source._list_table().get_by_role('row').nth(1).wait_for()
        from playwright.sync_api import TimeoutError
        try:
            source._list_table().get_by_text(PARTNER, exact=True).first.wait_for(timeout=8000)
        except TimeoutError:
            source._search('full')
            source._list_table().get_by_text(PARTNER, exact=True).first.wait_for(timeout=8000)
        rows = source._matching_rows()
        if not rows:
            raise SystemExit('已读取网页，但当前页没有匹配的邮政金融局商户')
        detail = source._read_detail(rows[0])
        if not detail['manager']:
            raise SystemExit('已读取详情，但该商户缺少归属银行客户经理')
        print(f"只读验证成功：已读取商户号、归属银行客户经理及 {len(detail['serials'])} 条机身号。")
    finally:
        source.close()

from datetime import date, datetime, timedelta
from calendar import monthrange
from flask import request
from rbac import permissions, scope_sql, org_allowed


def _shift_month(value, months=-1):
    d = date.fromisoformat(value)
    idx = d.year * 12 + d.month - 1 + months
    year, month = divmod(idx, 12)
    month += 1
    return date(year, month, min(d.day, monthrange(year, month)[1])).isoformat()


def _previous_window(start, end):
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    days = (b - a).days + 1
    prev_end = a - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    return prev_start.isoformat(), prev_end.isoformat()


def register_business_analysis(app, db, page):
    @app.route('/business-analysis')
    def business_analysis():
        today = (date.today() - timedelta(days=1)).isoformat()
        start = request.args.get('start', today).strip()
        end = request.args.get('end', today).strip()
        try:
            date.fromisoformat(start); date.fromisoformat(end)
            if start > end: raise ValueError()
        except ValueError:
            return '日期范围无效，请返回重新选择。', 400
        granularity = request.args.get('period', 'day')
        if granularity not in ('day', 'month', 'year'): granularity = 'day'
        city_f, county_f, branch_f = [request.args.get(k, '').strip() for k in ('city','county','branch')]
        prev_start, prev_end = _previous_window(start, end)
        month_start, month_end = _shift_month(start), _shift_month(end)
        current_label = f'{start} 至 {end}'
        previous_label = f'{prev_start} 至 {prev_end}'
        month_label = f'{month_start} 至 {month_end}'
        perm = permissions(db)
        enabled = {k: bool(perm.get(k, {}).get('view')) for k in ('trade','profit','inventory','merchants')}
        amount_ok = {'trade': enabled['trade'] and bool(perm['trade'].get('amount')),
                     'profit': enabled['profit'] and bool(perm['profit'].get('amount'))}
        if not any(enabled.values()):
            return '当前账号没有经营分析数据权限。', 403
        windows = [('current', start, end), ('previous', prev_start, prev_end), ('month', month_start, month_end)]
        result = {name: {} for name, _, _ in windows}
        with db() as c:
            # Menus expose only locations granted to the relevant modules.
            orgs = [tuple(str(v or '') for v in r) for r in c.execute(
                'SELECT DISTINCT city,county,branch FROM organization_mapping ORDER BY city,county,branch')]
            visible = set()
            for module in ('trade','profit','inventory','merchants'):
                if enabled[module]:
                    visible.update(o for o in orgs if org_allowed(o, perm[module].get('scopes', [])))
            cities = sorted({o[0] for o in visible if o[0]})
            counties = sorted({o[1] for o in visible if o[1] and (not city_f or o[0] == city_f)})
            branches = sorted({o[2] for o in visible if o[2] and (not city_f or o[0] == city_f) and (not county_f or o[1] == county_f)})
            if city_f and city_f not in cities: city_f = ''
            if county_f and county_f not in counties: county_f = ''
            if branch_f and branch_f not in branches: branch_f = ''
            filters = [('mm.city',city_f),('mm.county',county_f),('mm.branch',branch_f)]
            def org_where(alias_cols, module):
                clauses, args = [], []
                for col, val in zip(alias_cols, (city_f,county_f,branch_f)):
                    if val: clauses.append(col+'=?'); args.append(val)
                scope, scope_args = scope_sql(perm[module].get('scopes', []), alias_cols)
                clauses.extend(['('+scope+')', "coalesce("+alias_cols[0]+",'') NOT LIKE '%宁波%'", 'coalesce(mm.mid,\'\') NOT IN (SELECT mid FROM merchant_excluded)'])
                return ' AND '.join(clauses), args + scope_args
            for key, a, b in windows:
                if enabled['merchants']:
                    w, args = org_where(('mm.city','mm.county','mm.branch'),'merchants')
                    result[key]['new_merchants'] = c.execute(f"SELECT count(*) FROM merchant m LEFT JOIN merchant_mapping mm ON mm.mid=m.mid WHERE m.joined>=? AND m.joined<=? AND {w}", [a,b]+args).fetchone()[0]
                if enabled['trade'] or enabled['profit']:
                    module = 'trade' if enabled['trade'] else 'profit'
                    w, args = org_where(('mm.city','mm.county','mm.branch'),module)
                    row = c.execute(f"SELECT count(DISTINCT nullif(p.order_id,'')),count(DISTINCT p.mid),coalesce(sum(p.card_amount),0),coalesce(sum(p.total_profit),0) FROM jialian_profit_capture p JOIN merchant_mapping mm ON mm.mid=p.mid WHERE substr(p.trade_time,1,10)>=? AND substr(p.trade_time,1,10)<=? AND {w}", [a,b]+args).fetchone()
                    if enabled['trade']:
                        result[key].update(orders=row[0], active_merchants=row[1])
                        if amount_ok['trade']: result[key]['trade_amount'] = row[2] / 100 / 10000
                    if enabled['profit'] and amount_ok['profit']: result[key]['profit'] = row[3] / 100
                if enabled['inventory']:
                    iw, iargs = org_where(('a.city','a.county','a.branch'),'inventory')
                    result[key]['ns30_activations'] = c.execute(f"SELECT count(DISTINCT a.serial) FROM ns30_activation a LEFT JOIN merchant_mapping mm ON mm.mid=(SELECT merchant_mid FROM ns30_terminal_asset WHERE serial=a.serial LIMIT 1) WHERE substr(a.activated_at,1,10)>=? AND substr(a.activated_at,1,10)<=? AND {iw}", [a,b]+iargs).fetchone()[0]
                    result[key]['ns30_new'] = c.execute(f"SELECT count(DISTINCT a.serial) FROM ns30_terminal_asset a LEFT JOIN merchant_mapping mm ON mm.mid=a.merchant_mid WHERE a.category='NS30' AND a.status<>'returned' AND substr(coalesce(nullif(a.installed,''),nullif(a.created_at,'')),1,10)>=? AND substr(coalesce(nullif(a.installed,''),nullif(a.created_at,'')),1,10)<=? AND {iw}", [a,b]+iargs).fetchone()[0]
                if enabled['inventory'] and key == 'current':
                    w, args = org_where(('a.city','a.county','a.branch'),'inventory')
                    row = c.execute(f"SELECT count(*),sum(CASE WHEN coalesce(a.merchant_mid,'')<>'' THEN 1 ELSE 0 END) FROM ns30_terminal_asset a LEFT JOIN merchant_mapping mm ON mm.mid=a.merchant_mid WHERE a.category='NS30' AND a.status<>'returned' AND {w}", args).fetchone()
                    result[key]['ns30_total'] = row[0] or 0
                    result[key]['ns30_used'] = row[1] or 0
        metrics = [
            ('new_merchants','新增商户','户'),
            ('active_merchants','活跃商户','户'), ('profit','总分润','元'),
            ('trade_amount','交易金额','万元'), ('orders','交易笔数','笔'),
            ('ns30_activations','区间启用NS30','台'), ('ns30_new','区间新增NS30','台')]
        metrics = [(k,n,u) for k,n,u in metrics if any(k in v for v in result.values())]
        def display(v, key):
            return f'{v:,.2f}' if key in ('trade_amount','profit') else f'{int(v or 0):,}'
        body = '''<h2>经营分析</h2><p>按经营总览的日期和机构筛选口径展示。当前区间使用上方筛选日期；上个周期为当前区间之前的等长区间；上个月周期按当前起止日期各自回退一个月（月底日期按上月最后一天计算）。</p>
<form method="get" class="analysis-filters"><label>统计粒度 <select name="period"><option value="day" {% if period=='day' %}selected{% endif %}>日</option><option value="month" {% if period=='month' %}selected{% endif %}>月</option><option value="year" {% if period=='year' %}selected{% endif %}>年</option></select></label><label>开始<input type="date" name="start" value="{{start}}"></label><label>结束<input type="date" name="end" value="{{end}}"></label><label>市分公司<select name="city"><option value="">全部</option>{% for x in cities %}<option {% if x==city_f %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><label>区县<select name="county"><option value="">全部</option>{% for x in counties %}<option {% if x==county_f %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><label>网点<select name="branch"><option value="">全部</option>{% for x in branches %}<option {% if x==branch_f %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><button>查询</button></form>
<div class="cards">{% for k,n,u in metrics %}<div class="card"><span>{{n}}</span><h2>{{fmt(current.get(k,0),k)}} <small>{{u}}</small></h2><small>上个周期（{{previous_label}}）：{{fmt(previous.get(k,0),k)}}<br>上个月周期（{{month_label}}）：{{fmt(month.get(k,0),k)}}</small></div>{% endfor %}{% if snapshot %}<div class="card"><span>NS30库存使用</span><h2>{{fmt(current.get('ns30_used',0),'count')}} / {{fmt(current.get('ns30_total',0),'count')}}</h2><small>已使用 / 库存总数 · {{snapshot_rate}}%</small></div>{% endif %}</div>
<h3>指标对比</h3><div class="scroll"><table><tr><th>指标</th><th>当前区间<br>{{current_label}}</th><th>上个周期<br>{{previous_label}}</th><th>变化</th><th>变化率</th><th>上个月周期<br>{{month_label}}</th><th>变化</th><th>变化率</th></tr>{% for k,n,u in metrics %}{% set cv=current.get(k,0) %}{% set pv=previous.get(k,0) %}{% set mv=month.get(k,0) %}<tr><td>{{n}}（{{u}}）</td><td>{{fmt(cv,k)}}</td><td>{{fmt(pv,k)}}</td><td>{{fmt(cv-pv,k)}} {{u}}</td><td>{{rate(cv,pv)}}</td><td>{{fmt(mv,k)}}</td><td>{{fmt(cv-mv,k)}} {{u}}</td><td>{{rate(cv,mv)}}</td></tr>{% endfor %}</table></div>
<h3>经营观察建议</h3><ul><li>交易笔数、活跃商户同步下降时，优先跟进沉默商户和重点网点。</li><li>新增商户增长但活跃商户未同步增长时，检查新商户首笔交易转化。</li><li>NS30库存使用率按“已使用NS30 ÷ NS30库存”计算，持续偏低时可结合网点库存安排设备投放。</li><li>分润与交易笔数趋势背离时，核对交易结构、费率和分润入账情况。</li></ul>'''
        def rate(cur, base):
            return '—' if not base else f'{(cur-base)/base*100:+.1f}%'
        snapshot = enabled['inventory']
        snapshot_rate = round((result['current'].get('ns30_used',0) / result['current'].get('ns30_total',0) * 100) if result['current'].get('ns30_total') else 0, 1)
        return page(body, start=start, end=end, period=granularity, city_f=city_f, county_f=county_f, branch_f=branch_f,
                    cities=cities, counties=counties, branches=branches, metrics=metrics,
                    current=result['current'], previous=result['previous'], month=result['month'], fmt=display, rate=rate, snapshot=snapshot, snapshot_rate=snapshot_rate,
                    current_label=current_label, previous_label=previous_label, month_label=month_label)

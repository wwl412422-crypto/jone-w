from calendar import monthrange
from datetime import date, timedelta

from flask import render_template_string

from rbac import scope_sql


TEMPLATE = r'''<style>
.h5-analysis .analysis-intro{margin:4px 0 14px;color:#6f827b;font-size:12px;line-height:1.6}
.h5-analysis .analysis-filter{display:flex;gap:8px;align-items:end;margin:10px 0 12px}.h5-analysis .analysis-filter label{flex:1;color:#58736a;font-size:11px}.h5-analysis .analysis-filter select,.h5-analysis .analysis-filter button{box-sizing:border-box;width:100%;margin-top:4px;padding:9px;border:1px solid #dbe6e0;border-radius:8px;background:white;color:#173b30}.h5-analysis .analysis-filter button{width:auto;background:#08734e;color:white;border:0;padding:9px 18px}
.h5-analysis .metric-block{margin-top:12px;padding:12px;border:1px solid #edf1ef;border-radius:11px;background:#fff}
.h5-analysis .metric-block h3{margin:0 0 10px;font-size:15px;color:#173b30}
.h5-analysis .metric-current{background:#eaf4ee;border-radius:9px;padding:11px 12px;margin-bottom:8px}
.h5-analysis .metric-current span{display:block;color:#58736a;font-size:11px;line-height:1.5}
.h5-analysis .metric-current strong{display:block;font-size:23px;margin-top:4px;color:#173b30}
.h5-analysis .metric-current small{font-size:13px;color:#58736a}
.h5-analysis .period-grid{display:grid;grid-template-columns:1fr 1fr;gap:7px}
.h5-analysis .period-card{border:1px solid #edf1ef;border-radius:8px;padding:8px;min-width:0}
.h5-analysis .period-card span{display:block;color:#688078;font-size:10px;line-height:1.45}
.h5-analysis .period-card strong{display:block;font-size:15px;margin:4px 0;color:#173b30}
.h5-analysis .period-card small{color:#58736a;font-size:10px}
.h5-analysis .analysis-chart{margin-top:11px;padding-top:10px;border-top:1px solid #edf1ef}
.h5-analysis .analysis-chart h4{font-size:12px;margin:0 0 8px;color:#173b30}
.h5-analysis .trend-list{height:160px;display:flex;align-items:stretch;gap:5px;overflow-x:auto;overflow-y:hidden;padding:3px 0 0;border-bottom:1px solid #dfe8e3}
.h5-analysis .trend-row{flex:0 0 36px;min-width:36px;height:100%;display:grid;grid-template-rows:16px minmax(0,1fr) 18px;align-items:end;gap:2px;color:#647970}
.h5-analysis .trend-row label{font-size:9px;text-align:center;white-space:nowrap;overflow:hidden}
.h5-analysis .trend-track{height:100%;display:flex;align-items:flex-end;justify-content:center}
.h5-analysis .trend-track i{display:block;width:20px;min-height:0;border-radius:4px 4px 0 0;background:#318de0}
.h5-analysis .trend-row b{font-size:9px;text-align:center;font-weight:600;white-space:nowrap;overflow:hidden}
.h5-analysis .analysis-note{font-size:10px;color:#71847d;margin:7px 0 0;line-height:1.5}
</style>
<section class="panel h5-analysis"><div class="section-title">经营分析</div>
<p class="analysis-intro">按上方日期和机构范围统计，选择一个指标查看区间对比和每日趋势。</p>
<form class="analysis-filter" method="get" action="/h5"><input type="hidden" name="start" value="{{start}}"><input type="hidden" name="end" value="{{end}}"><input type="hidden" name="city" value="{{city}}"><input type="hidden" name="county" value="{{county}}"><input type="hidden" name="branch" value="{{branch}}"><label>分析指标<select name="analysis_metric">{% for option in metric_options %}<option value="{{option.key}}" {% if option.key==selected_metric %}selected{% endif %}>{{option.name}}</option>{% endfor %}</select></label><button type="submit">分析</button></form>
{% for block in blocks %}<article class="metric-block"><h3>{{block.name}}分析</h3>
<div class="metric-current"><span>当前区间（{{current_label}}）</span><strong>{{block.current}} <small>{{block.unit}}</small></strong></div>
<div class="period-grid"><div class="period-card"><span>上个周期<br>{{previous_label}}</span><strong>{{block.previous}} {{block.unit}}</strong><small>变化 {{block.prev_delta}} · {{block.prev_rate}}</small></div><div class="period-card"><span>上个月周期<br>{{month_label}}</span><strong>{{block.month}} {{block.unit}}</strong><small>变化 {{block.month_delta}} · {{block.month_rate}}</small></div></div>
<div class="analysis-chart"><h4>{{block.name}}趋势</h4><div class="trend-list">{% for point in block.trend %}<div class="trend-row"><b>{{point.value}}</b><div class="trend-track"><i style="height:{{point.pct}}%"></i></div><label>{{point.label}}</label></div>{% endfor %}</div><p class="analysis-note">按日统计；无记录日期显示为0。日期较多时可横向滑动查看。</p></div>
</article>{% endfor %}
</section>'''


def _shift_month(value, offset=-1):
    d = date.fromisoformat(value)
    year, month0 = divmod(d.year * 12 + d.month - 1 + offset, 12)
    month = month0 + 1
    return date(year, month, min(d.day, monthrange(year, month)[1])).isoformat()


def _previous_window(start, end):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    length = (last - first).days + 1
    previous_end = first - timedelta(days=1)
    return (previous_end - timedelta(days=length - 1)).isoformat(), previous_end.isoformat()


def build_analysis(c, start, end, city, county, branch, permissions,
                   trade_view, trade_amount_view, profit_amount_view, inventory_view,
                   selected_metric='new_merchants'):
    previous_start, previous_end = _previous_window(start, end)
    month_start, month_end = _shift_month(start), _shift_month(end)
    windows = {
        'current': (start, end),
        'previous': (previous_start, previous_end),
        'month': (month_start, month_end),
    }
    module_view = {
        key: bool(permissions.get(key, {}).get('view'))
        for key in ('merchants', 'trade', 'profit', 'inventory')
    }
    scopes = {key: permissions.get(key, {}).get('scopes', []) if allowed else []
              for key, allowed in module_view.items()}
    selected_org = (city, county, branch)

    definitions = [
        ('new_merchants', '新增商户', '户', module_view['merchants'], 'merchants'),
        ('active', '活跃商户', '户', trade_view, 'trade'),
        ('profit', '总分润', '元', profit_amount_view, 'profit'),
        ('trade_amount', '交易金额', '万元', trade_amount_view, 'trade'),
        ('orders', '交易笔数', '笔', trade_view, 'trade'),
        ('ns30_active', '区间启用NS30', '台', inventory_view, 'inventory'),
        ('ns30_new', '区间新增NS30', '台', inventory_view, 'inventory'),
    ]
    visible = [(key, name, unit, scope_key) for key, name, unit, enabled, scope_key in definitions if enabled]
    if not visible:
        return ''
    metric_options = [{'key': key, 'name': name} for key, name, unit, scope_key in visible]
    visible_keys = {item['key'] for item in metric_options}
    if selected_metric not in visible_keys:
        selected_metric = visible[0][0]
    visible = [item for item in visible if item[0] == selected_metric]

    def where(module, columns):
        clauses, args = [], []
        for column, value in zip(columns, selected_org):
            if value:
                clauses.append(f'{column}=?')
                args.append(value)
        scope, scope_args = scope_sql(scopes[module], columns)
        clauses.extend(('(' + scope + ')', f"coalesce({columns[0]},'') NOT LIKE '%宁波%'") )
        return ' AND '.join(clauses), args + scope_args

    def metric_value(key, first, last):
        if key in ('orders', 'active', 'trade_amount'):
            filt, args = where('trade', ('mm.city', 'mm.county', 'mm.branch'))
            amount = 'coalesce(sum(p.card_amount),0)' if key == 'trade_amount' else '0'
            row = c.execute(f'''SELECT count(DISTINCT nullif(p.order_id,'')), count(DISTINCT p.mid), {amount}
                FROM jialian_profit_capture p JOIN merchant_mapping mm ON mm.mid=p.mid
                WHERE substr(p.trade_time,1,10)>=? AND substr(p.trade_time,1,10)<=?
                AND p.mid NOT IN (SELECT mid FROM merchant_excluded) AND {filt}''',
                [first, last] + args).fetchone()
            if key == 'orders': return int(row[0] or 0)
            if key == 'active': return int(row[1] or 0)
            return (row[2] or 0) / 100 / 10000
        if key == 'profit':
            filt, args = where('profit', ('mm.city', 'mm.county', 'mm.branch'))
            row = c.execute('''SELECT coalesce(sum(p.total_profit),0) FROM jialian_profit_capture p
                JOIN merchant_mapping mm ON mm.mid=p.mid WHERE substr(p.trade_time,1,10)>=?
                AND substr(p.trade_time,1,10)<=? AND p.mid NOT IN (SELECT mid FROM merchant_excluded)
                AND ''' + filt, [first, last] + args).fetchone()
            return (row[0] or 0) / 100
        if key == 'new_merchants':
            filt, args = where('merchants', ('mm.city', 'mm.county', 'mm.branch'))
            row = c.execute('''SELECT count(*) FROM merchant m LEFT JOIN merchant_mapping mm ON mm.mid=m.mid
                WHERE substr(coalesce(m.joined,''),1,10)>=? AND substr(coalesce(m.joined,''),1,10)<=?
                AND ''' + filt, [first, last] + args).fetchone()
            return int(row[0] or 0)
        if key == 'ns30_active':
            filt, args = where('inventory', ('a.city', 'a.county', 'a.branch'))
            row = c.execute('''SELECT count(DISTINCT n.serial) FROM ns30_activation n
                JOIN ns30_terminal_asset a ON a.serial=n.serial WHERE date(n.activated_at)>=date(?)
                AND date(n.activated_at)<=date(?) AND a.category='NS30' AND a.source NOT LIKE '湘邮%'
                AND ''' + filt, [first, last] + args).fetchone()
            return int(row[0] or 0)
        filt, args = where('inventory', ('a.city', 'a.county', 'a.branch'))
        date_expr = "substr(coalesce(nullif(a.installed,''),nullif(a.created_at,'')),1,10)"
        row = c.execute(f'''SELECT count(DISTINCT a.serial) FROM ns30_terminal_asset a
            LEFT JOIN merchant_mapping mm ON mm.mid=a.merchant_mid WHERE a.category='NS30'
            AND a.status<>'returned' AND {date_expr}>=? AND {date_expr}<=? AND {filt}''',
            [first, last] + args).fetchone()
        return int(row[0] or 0)

    def daily_values(key):
        if key in ('orders', 'active', 'trade_amount'):
            filt, args = where('trade', ('mm.city', 'mm.county', 'mm.branch'))
            expr = {
                'orders': "count(DISTINCT nullif(p.order_id,''))",
                'active': 'count(DISTINCT p.mid)',
                'trade_amount': 'coalesce(sum(p.card_amount),0)',
            }[key]
            rows = c.execute(f'''SELECT substr(p.trade_time,1,10), {expr}
                FROM jialian_profit_capture p JOIN merchant_mapping mm ON mm.mid=p.mid
                WHERE substr(p.trade_time,1,10)>=? AND substr(p.trade_time,1,10)<=?
                AND p.mid NOT IN (SELECT mid FROM merchant_excluded) AND {filt}
                GROUP BY substr(p.trade_time,1,10) ORDER BY 1''', [start, end] + args).fetchall()
            return {str(row[0]): ((row[1] or 0) / 100 / 10000 if key == 'trade_amount' else int(row[1] or 0)) for row in rows}
        if key == 'profit':
            filt, args = where('profit', ('mm.city', 'mm.county', 'mm.branch'))
            rows = c.execute('''SELECT substr(p.trade_time,1,10), coalesce(sum(p.total_profit),0)
                FROM jialian_profit_capture p JOIN merchant_mapping mm ON mm.mid=p.mid
                WHERE substr(p.trade_time,1,10)>=? AND substr(p.trade_time,1,10)<=?
                AND p.mid NOT IN (SELECT mid FROM merchant_excluded) AND ''' + filt +
                ' GROUP BY substr(p.trade_time,1,10) ORDER BY 1', [start, end] + args).fetchall()
            return {str(row[0]): (row[1] or 0) / 100 for row in rows}
        if key == 'new_merchants':
            filt, args = where('merchants', ('mm.city', 'mm.county', 'mm.branch'))
            rows = c.execute('''SELECT substr(m.joined,1,10), count(*) FROM merchant m
                LEFT JOIN merchant_mapping mm ON mm.mid=m.mid WHERE substr(m.joined,1,10)>=?
                AND substr(m.joined,1,10)<=? AND ''' + filt +
                ' GROUP BY substr(m.joined,1,10) ORDER BY 1', [start, end] + args).fetchall()
            return {str(row[0]): int(row[1] or 0) for row in rows}
        if key == 'ns30_active':
            filt, args = where('inventory', ('a.city', 'a.county', 'a.branch'))
            rows = c.execute('''SELECT substr(n.activated_at,1,10), count(DISTINCT n.serial)
                FROM ns30_activation n JOIN ns30_terminal_asset a ON a.serial=n.serial
                WHERE date(n.activated_at)>=date(?) AND date(n.activated_at)<=date(?)
                AND a.category='NS30' AND a.source NOT LIKE '湘邮%' AND ''' + filt +
                ' GROUP BY substr(n.activated_at,1,10) ORDER BY 1', [start, end] + args).fetchall()
            return {str(row[0]): int(row[1] or 0) for row in rows}
        filt, args = where('inventory', ('a.city', 'a.county', 'a.branch'))
        date_expr = "substr(coalesce(nullif(a.installed,''),nullif(a.created_at,'')),1,10)"
        rows = c.execute(f'''SELECT {date_expr}, count(DISTINCT a.serial) FROM ns30_terminal_asset a
            LEFT JOIN merchant_mapping mm ON mm.mid=a.merchant_mid WHERE a.category='NS30'
            AND a.status<>'returned' AND {date_expr}>=? AND {date_expr}<=? AND {filt}
            GROUP BY {date_expr} ORDER BY 1''', [start, end] + args).fetchall()
        return {str(row[0]): int(row[1] or 0) for row in rows}

    first_day, last_day = date.fromisoformat(start), date.fromisoformat(end)
    day_count = (last_day - first_day).days + 1
    blocks = []
    for key, name, unit, scope_key in visible:
        values = {period: metric_value(key, first, last) for period, (first, last) in windows.items()}
        money = key in ('profit', 'trade_amount')

        def fmt(value):
            return f'{value:,.2f}' if money else f'{int(value or 0):,}'

        def compare(current, baseline):
            delta = current - baseline
            delta_text = ('+' if delta > 0 else '') + fmt(delta)
            rate = '—' if not baseline else f'{delta / baseline * 100:+.1f}%'
            return delta_text, rate

        current, previous, month = (values[k] for k in ('current', 'previous', 'month'))
        previous_delta, previous_rate = compare(current, previous)
        month_delta, month_rate = compare(current, month)
        data = daily_values(key)
        raw = []
        cursor = first_day
        while cursor <= last_day:
            raw.append((cursor.isoformat(), data.get(cursor.isoformat(), 0)))
            cursor += timedelta(days=1)
        max_value = max((float(value or 0) for _, value in raw), default=0) or 1
        trend = [{
            'label': day[5:],
            'value': fmt(value),
            'pct': round(float(value or 0) / max_value * 100) if value else 0,
        } for day, value in raw]
        blocks.append({
            'name': name,
            'unit': unit,
            'current': fmt(current),
            'previous': fmt(previous),
            'month': fmt(month),
            'prev_delta': previous_delta,
            'prev_rate': previous_rate,
            'month_delta': month_delta,
            'month_rate': month_rate,
            'trend': trend,
        })

    return render_template_string(
        TEMPLATE,
        blocks=blocks,
        current_label=f'{start} 至 {end}',
        previous_label=f'{previous_start} 至 {previous_end}',
        month_label=f'{month_start} 至 {month_end}',
        day_count=day_count,
        metric_options=metric_options,
        selected_metric=selected_metric,
        start=start, end=end, city=city or '', county=county or '', branch=branch or '',
    )

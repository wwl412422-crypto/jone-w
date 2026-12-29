from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from flask import request, session, render_template_string
from rbac import permissions, scope_sql, org_allowed
from h5_analysis import build_analysis

TEMPLATE = r"""<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no"><title>经营看板</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f7f5;color:#19382e;font:15px -apple-system,BlinkMacSystemFont,"Microsoft YaHei",Arial,sans-serif}.top{background:#076347;color:#fff;padding:18px 16px 20px}.top h1{margin:0 0 7px;font-size:22px}.top small{opacity:.82}.wrap{padding:14px;max-width:760px;margin:auto}.panel{background:#fff;border-radius:14px;padding:14px;margin-bottom:14px;box-shadow:0 2px 10px #153b2d0c}.filters{display:grid;grid-template-columns:1fr 1fr;gap:9px}.filters label{font-size:12px;color:#687b73}.filters input,.filters select{width:100%;margin-top:5px;padding:10px;border:1px solid #dce7e1;border-radius:8px;background:#fff;color:#19382e}.filters button{grid-column:span 2;padding:11px;border:0;border-radius:8px;background:#08734e;color:#fff;font-size:15px}.section-title{font-size:16px;font-weight:700;margin:2px 0 12px}.cards{display:grid;grid-template-columns:1fr 1fr;gap:9px}.card{background:#eaf4ee;border-radius:11px;padding:13px;min-height:78px}.card span{display:block;font-size:12px;color:#58736a}.card strong{display:block;font-size:22px;margin-top:7px}.sub{font-size:12px;color:#688078;margin-top:8px}.device-interval{font-size:17px;font-weight:600;line-height:1.5;color:#19382e}.device-total{font-size:15px;font-weight:600;margin-top:10px;color:#58736a}.tablewrap{overflow:auto}table{width:100%;border-collapse:collapse;min-width:650px;font-size:13px}th,td{text-align:left;padding:10px 8px;border-bottom:1px solid #edf1ef;white-space:nowrap}th{color:#557066;font-weight:600}.org{white-space:normal;min-width:150px}.logout{color:#fff;float:right;text-decoration:none}.note{color:#71847d;font-size:12px;line-height:1.5}.empty{text-align:center;color:#8b9993;padding:22px}.side-nav{position:fixed;z-index:40;left:0;top:0;bottom:0;width:300px;padding:18px;background:#006747;overflow-y:auto;overflow-x:hidden}.side-nav a{display:block;color:#fff;text-decoration:none;padding:11px 12px;margin:4px 0;border-radius:6px;white-space:nowrap}.side-nav a:hover,.side-nav a.active{background:#218b65}.app-shell{margin-left:300px;min-height:100vh}@media(max-width:760px){.side-nav{position:sticky;top:0;bottom:auto;width:100%;height:52px;display:flex;align-items:center;gap:4px;padding:6px 8px;overflow-x:auto;overflow-y:hidden}.side-nav a{display:block;flex:0 0 auto;padding:9px 10px;margin:0}.app-shell{margin-left:0}}
</style><nav class="side-nav"><a href="/dashboard">经营总览</a><a class="active" href="/h5">H5经营看板</a><a href="/merchants">商户信息</a><a href="/inventory">库存管理</a><a href="/dashboard?view=merchant">商户入网统计</a><a href="/dashboard?view=terminal">NS30终端统计</a><a href="/dashboard?view=qr">湘邮码牌统计</a><a href="/dashboard?view=trade">交易数据统计</a><a href="/dashboard?view=profit">商户分润统计</a><a href="/unmatched">人工匹配</a><a href="/imports">导入统计</a><a href="/upload">数据上传</a><a href="/upload/history">上传记录</a><a href="/analysis">数据预览</a></nav><div class="app-shell"><header class="top"><a class="logout" href="/logout">退出</a><h1>经营数据</h1><small>{{role_label}} · {{org_label}}</small></header><main class="wrap"><section class="panel"><form class="filters" method="get"><label>开始日期<input type="date" name="start" value="{{start}}"></label><label>结束日期<input type="date" name="end" value="{{end}}"></label>{% if role=='total_admin' %}<label>市分公司<select name="city"><option value="">全部</option>{% for x in cities %}<option value="{{x}}" {% if x==city_f %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label>{% endif %}{% if role in ('total_admin','region_manager') %}<label>区县<select name="county"><option value="">全部</option>{% for x in counties %}<option value="{{x}}" {% if x==county_f %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label>{% endif %}{% if role in ('total_admin','region_manager','county_manager') %}<label>网点<select name="branch"><option value="">全部</option>{% for x in branches %}<option value="{{x}}" {% if x==branch_f %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label>{% endif %}<button>查询</button></form></section>{% if analysis_html %}{{analysis_html|safe}}{% endif %}{% if trade_view or profit_amount_view %}<section class="panel"><div class="section-title">{{'交易数据' if trade_view else '分润数据'}}</div><div class="cards">{% if trade_view %}<div class="card"><span>交易商户</span><strong>{{'{:,}'.format(total[0] or 0)}}</strong></div><div class="card"><span>交易笔数</span><strong>{{'{:,}'.format(total[1] or 0)}}</strong></div>{% if trade_amount_view %}<div class="card"><span>交易金额（万元）</span><strong>{{'{:,.2f}'.format((total[2] or 0)/100/10000)}}</strong></div>{% endif %}{% endif %}{% if profit_amount_view %}<div class="card"><span>总分润（元）</span><strong>{{'{:,.2f}'.format((total[3] or 0)/100)}}</strong></div>{% endif %}</div><p class="note">统计区间：{{start}} 至 {{end}}。交易按商户号归属汇总。</p></section>{% endif %}{% if inventory_view %}<section class="panel"><div class="section-title">设备使用情况</div><div class="cards">{% for i,name in [(0,'NS30'),(1,'碰一碰'),(2,'码牌')] %}<div class="card"><div class="device-interval">区间启用 {{'{:,}'.format(device_interval[i] or 0)}} · 已使用 {{'{:,}'.format(assets[i*3+1] or 0)}} · 未安装 {{'{:,}'.format(assets[i*3+2] or 0)}}</div><div class="device-total">{{name}} 总数：{{'{:,}'.format(assets[i*3] or 0)}}</div></div>{% endfor %}</div><p class="note">设备数据按库存管理当前状态统计；湘邮原始记录不重复计入库存。</p></section><section class="panel"><div class="section-title">区间启用设备（日汇总）</div><div class="tablewrap"><table><thead><tr><th>日期</th><th>NS30当日启用</th><th>碰一碰当日启用</th><th>码牌当日启用</th><th>当日启用设备数</th></tr></thead><tbody>{% for d in device_daily %}<tr><td>{{d.day}}</td><td>{{'{:,}'.format(d.ns30)}}</td><td>{{'{:,}'.format(d.touch)}}</td><td>{{'{:,}'.format(d.qr)}}</td><td>{{'{:,}'.format(d.total)}}</td></tr>{% else %}<tr><td class="empty" colspan="5">所选范围暂无记录</td></tr>{% endfor %}</tbody></table></div><p class="note">按库存核验的启用日期统计，机身号去重；仅统计库存内的 NS30、碰一碰和码牌，湘邮原始记录不重复计入。</p></section>{% endif %}{% if trade_view or profit_amount_view or inventory_view %}<section class="panel"><div class="section-title">机构明细</div><div class="tablewrap"><table><thead><tr><th>机构</th>{% if trade_view %}<th>交易商户</th><th>交易笔数</th>{% if trade_amount_view %}<th>金额(万元)</th>{% endif %}{% endif %}{% if profit_amount_view %}<th>分润(元)</th>{% endif %}{% if inventory_view %}<th>NS30使用/总数</th><th>碰一碰使用/总数</th><th>码牌使用/总数</th>{% endif %}</tr></thead><tbody>{% for r in rows %}<tr><td class="org">{{r.org}}</td>{% if trade_view %}<td>{{r.merchants}}</td><td>{{r.orders}}</td>{% if trade_amount_view %}<td>{{'{:,.2f}'.format(r.amount)}}</td>{% endif %}{% endif %}{% if profit_amount_view %}<td>{{'{:,.2f}'.format(r.profit)}}</td>{% endif %}{% if inventory_view %}<td>{{r.devices[1]}} / {{r.devices[0]}}</td><td>{{r.devices[4]}} / {{r.devices[3]}}</td><td>{{r.devices[7]}} / {{r.devices[6]}}</td>{% endif %}</tr>{% else %}<tr><td class="empty" colspan="{{detail_cols}}">所选范围暂无记录</td></tr>{% endfor %}</tbody></table></div></section>{% endif %}</main></div></html>"""


def register_h5(app, db, account_scope):
    @app.route('/h5')
    def h5_dashboard():
        # The account's organization scope is authoritative; URL filters only narrow it.
        role=session.get('role','')
        scoped=account_scope()
        scoped_city,scoped_county,scoped_branch=(scoped[k] for k in ('city','county','branch'))
        yesterday=(datetime.now(ZoneInfo('Asia/Shanghai'))-timedelta(days=1)).date().isoformat()
        start=request.args.get('start',yesterday).strip(); end=request.args.get('end',yesterday).strip()
        try:
            datetime.strptime(start,'%Y-%m-%d'); datetime.strptime(end,'%Y-%m-%d')
            if start>end: raise ValueError()
        except ValueError: return '日期范围无效',400
        city_f=request.args.get('city','').strip()
        county_f=request.args.get('county','').strip()
        branch_f=request.args.get('branch','').strip()
        city_aliases={'温州分公司':'温州市分公司','衢州分公司':'衢州市分公司'}
        def canonical_org(row):
            values=tuple(str(v or '') for v in row)
            return (city_aliases.get(values[0],values[0]),values[1],values[2])
        perm=permissions(db)
        trade_view=bool(perm.get('trade',{}).get('view'))
        trade_amount_view=trade_view and bool(perm.get('trade',{}).get('amount'))
        profit_view=bool(perm.get('profit',{}).get('view'))
        profit_amount_view=profit_view and bool(perm.get('profit',{}).get('amount'))
        inventory_view=bool(perm.get('inventory',{}).get('view'))
        with db() as c:
            orgs=[canonical_org(r) for r in c.execute('SELECT DISTINCT city,county,branch FROM organization_mapping ORDER BY city,county,branch')]
            asset_orgs=[canonical_org(r) for r in c.execute("""SELECT DISTINCT coalesce(nullif(a.city,''),nullif(w.city,''),''),coalesce(nullif(a.county,''),nullif(w.county,''),''),coalesce(nullif(a.branch,''),nullif(w.branch,''),'') FROM ns30_terminal_asset a LEFT JOIN ns30_warehouse w ON w.warehouse_key=a.warehouse_key WHERE a.category IN ('NS30','碰一碰','码牌')""")]
            trade_scope=perm.get('trade',{}).get('scopes',[]) if trade_view else []
            profit_scope=perm.get('profit',{}).get('scopes',[]) if profit_view else []
            inv_scope=perm.get('inventory',{}).get('scopes',[]) if inventory_view else []
            active_scopes=[sc for allowed,sc in ((trade_view,trade_scope),(profit_view,profit_scope),(inventory_view,inv_scope)) if allowed]
            visible=sorted({o for o in orgs+asset_orgs if any(org_allowed(o,sc) for sc in active_scopes)})
            cities=sorted({o[0] for o in visible if o[0]})
            counties=sorted({o[1] for o in visible if o[1] and (not city_f or o[0]==city_f)})
            branches=sorted({o[2] for o in visible if o[2] and (not city_f or o[0]==city_f) and (not county_f or o[1]==county_f)})
            if city_f and city_f not in cities: city_f=scoped_city or ''
            if county_f and county_f not in counties: county_f=scoped_county or ''
            if branch_f and branch_f not in branches: branch_f=scoped_branch or ''
            clauses=[]; params=[]
            for col,val in zip(('mm.city','mm.county','mm.branch'),(city_f,county_f,branch_f)):
                if val: clauses.append(col+'=?'); params.append(val)
            trade_where=["substr(p.trade_time,1,10)>=?","substr(p.trade_time,1,10)<=?","mm.mid NOT IN (SELECT mid FROM merchant_excluded)"]+clauses
            trade_scope_sql,trade_scope_args=scope_sql(trade_scope,('mm.city','mm.county','mm.branch'))
            trade_where.append('('+trade_scope_sql+')')
            trade_params=[start,end]+params+trade_scope_args
            trade_from='FROM jialian_profit_capture p JOIN merchant_mapping mm ON mm.mid=p.mid'
            if trade_view:
                trade_rows=c.execute(f"SELECT mm.city,mm.county,mm.branch,count(distinct p.mid),count(distinct nullif(p.order_id,'')),coalesce(sum(p.card_amount),0) {trade_from} WHERE {' AND '.join(trade_where)} GROUP BY mm.city,mm.county,mm.branch",trade_params).fetchall()
            else:
                trade_rows=[]
            profit_rows=[]
            if profit_amount_view:
                profit_where=["substr(p.trade_time,1,10)>=?","substr(p.trade_time,1,10)<=?","mm.mid NOT IN (SELECT mid FROM merchant_excluded)"]+clauses
                profit_scope_sql,profit_scope_args=scope_sql(profit_scope,('mm.city','mm.county','mm.branch'))
                profit_where.append('('+profit_scope_sql+')')
                profit_params=[start,end]+params+profit_scope_args
                profit_rows=c.execute(f"SELECT mm.city,mm.county,mm.branch,coalesce(sum(p.total_profit),0) {trade_from} WHERE {' AND '.join(profit_where)} GROUP BY mm.city,mm.county,mm.branch",profit_params).fetchall()
            total=(sum(int(r[3] or 0) for r in trade_rows),sum(int(r[4] or 0) for r in trade_rows),sum(int(r[5] or 0) for r in trade_rows),sum(int(r[3] or 0) for r in profit_rows))
            if not trade_amount_view: total=(total[0],total[1],0,total[3])
            raw_lc="coalesce(nullif(a.city,''),nullif(w.city,''),'')"
            lc=f"CASE {raw_lc} WHEN '温州分公司' THEN '温州市分公司' WHEN '衢州分公司' THEN '衢州市分公司' ELSE {raw_lc} END"
            ln="coalesce(nullif(a.county,''),nullif(w.county,''),'')"; lb="coalesce(nullif(a.branch,''),nullif(w.branch,''),'')"
            aw=["a.status<>'returned'","a.category IN ('NS30','碰一碰','码牌')","NOT (a.category IN ('碰一碰','码牌') AND a.source='湘邮数据（导入）')"]; ap=[]
            inv_scope_sql,inv_scope_args=scope_sql(inv_scope,(lc,ln,lb))
            aw.append('('+inv_scope_sql+')'); ap.extend(inv_scope_args)
            for col,val in zip((lc,ln,lb),(city_f,county_f,branch_f)):
                if val: aw.append(col+'=?'); ap.append(val)
            def asset_query(group=False):
                sel=f'{lc},{ln},{lb},' if group else ''
                grp=f' GROUP BY {lc},{ln},{lb}' if group else ''
                metrics=[]
                for cat in ('NS30','碰一碰','码牌'):
                    metrics.extend([f"count(DISTINCT CASE WHEN a.category='{cat}' THEN a.serial END)",f"count(DISTINCT CASE WHEN a.category='{cat}' AND coalesce(a.merchant_mid,'')<>'' AND a.source NOT LIKE '湘邮%' THEN a.serial END)",f"count(DISTINCT CASE WHEN a.category='{cat}' AND a.status='in_stock' AND coalesce(a.merchant_mid,'')='' THEN a.serial END)"])
                return c.execute(f"SELECT {sel}{','.join(metrics)} FROM ns30_terminal_asset a LEFT JOIN ns30_warehouse w ON w.warehouse_key=a.warehouse_key WHERE {' AND '.join(aw)}{grp}",ap).fetchall()
            assets=asset_query()[0]
            device_rows=asset_query(True)
            # Match the inventory verification "consumed" metric: count unique devices by activation date.
            activation_where=["date(n.activated_at)>=date(?)","date(n.activated_at)<=date(?)"]
            activation_params=[start,end]
            raw_nc="coalesce(n.city,'')"
            nc=f"CASE {raw_nc} WHEN '温州分公司' THEN '温州市分公司' WHEN '衢州分公司' THEN '衢州市分公司' ELSE {raw_nc} END"
            day_scope_sql,day_scope_args=scope_sql(inv_scope,(nc,'n.county','n.branch'))
            activation_where.append('('+day_scope_sql+')'); activation_params.extend(day_scope_args)
            for col,val in zip((nc,"n.county","n.branch"),(city_f,county_f,branch_f)):
                if val:
                    activation_where.append(col+'=?')
                    activation_params.append(val)
            device_daily_rows=c.execute(f"""SELECT substr(n.activated_at,1,10) day,
                count(DISTINCT CASE WHEN a.category='NS30' THEN n.serial END) ns30,
                count(DISTINCT CASE WHEN a.category='碰一碰' THEN n.serial END) touch,
                count(DISTINCT CASE WHEN a.category='码牌' THEN n.serial END) qr
                FROM ns30_activation n
                JOIN ns30_terminal_asset a ON a.serial=n.serial
                WHERE {' AND '.join(activation_where)}
                  AND a.category IN ('NS30','碰一碰','码牌')
                  AND (a.category<>'NS30' OR (n.serial GLOB 'NS30*' AND substr(n.serial,5)<>'' AND substr(n.serial,5) NOT GLOB '*[^0-9]*'))
                  AND a.source NOT LIKE '湘邮%'
                GROUP BY substr(n.activated_at,1,10)""",activation_params).fetchall()
            if not inventory_view:
                assets=(0,)*9; device_rows=[]; device_daily_rows=[]
            daily_map={str(r['day']): (int(r['ns30'] or 0),int(r['touch'] or 0),int(r['qr'] or 0)) for r in device_daily_rows}
            device_daily=[]
            day=datetime.strptime(start,'%Y-%m-%d').date()
            last_day=datetime.strptime(end,'%Y-%m-%d').date()
            while day<=last_day:
                counts=daily_map.get(day.isoformat(),(0,0,0))
                device_daily.append({'day':day.isoformat(),'ns30':counts[0],'touch':counts[1],'qr':counts[2],'total':sum(counts)})
                day+=timedelta(days=1)
            device_interval=[sum(int(item[key] or 0) for item in device_daily) for key in ('ns30','touch','qr')]
            analysis_html=build_analysis(c,start,end,city_f,county_f,branch_f,perm,trade_view,trade_amount_view,profit_amount_view,inventory_view)

        trade_by={(str(r[0] or ''),str(r[1] or ''),str(r[2] or '')):r[3:] for r in trade_rows}
        profit_by={(str(r[0] or ''),str(r[1] or ''),str(r[2] or '')):int(r[3] or 0) for r in profit_rows}
        device_by={(str(r[0] or ''),str(r[1] or ''),str(r[2] or '')):r[3:] for r in device_rows}
        keys=set(trade_by)|set(profit_by)|set(device_by)
        for org in visible:
            if (not city_f or org[0]==city_f) and (not county_f or org[1]==county_f) and (not branch_f or org[2]==branch_f): keys.add(org)
        rows=[]
        for org in sorted(keys):
            tr=trade_by.get(org,(0,0,0)); dv=device_by.get(org,(0,)*9)
            rows.append({'org':' / '.join(x for x in org if x) or '归属待补充','merchants':tr[0],'orders':tr[1],'amount':round(tr[2]/100/10000,2),'profit':round(profit_by.get(org,0)/100,2),'devices':dv})
        detail_cols=1+(2 if trade_view else 0)+(1 if trade_amount_view else 0)+(1 if profit_amount_view else 0)+(3 if inventory_view else 0)
        role_label={'total_admin':'总账号','region_manager':'市分公司','county_manager':'区县','branch_user':'网点'}.get(role,'业务账号')
        org_label=' / '.join(x for x in (scoped_city,scoped_county,scoped_branch) if x) or '全省'
        return render_template_string(TEMPLATE,role=role,role_label=role_label,org_label=org_label,start=start,end=end,total=total,assets=assets,device_daily=device_daily,device_interval=device_interval,analysis_html=analysis_html,rows=rows,cities=cities,counties=counties,branches=branches,city_f=city_f,county_f=county_f,branch_f=branch_f,trade_view=trade_view,trade_amount_view=trade_amount_view,profit_amount_view=profit_amount_view,inventory_view=inventory_view,detail_cols=detail_cols)

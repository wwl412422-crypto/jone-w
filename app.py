from contextlib import closing
from flask import Flask, request, redirect, render_template_string, session, abort, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from pathlib import Path
import sqlite3, secrets, getpass, json, hashlib, io, os, subprocess, sys, uuid
import pandas as pd
from waitress import serve
from engine import rebuild, report, valid_merchant_id, ns30_serials
from storage import ROOT as P, DB, db, initialize, process_lock
from manual_inventory_status import read_status, current_status, update_status
from flask import send_file
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import re
from urllib.parse import urlencode
from ns30_inventory import init_inventory, warehouse_for, import_serials, transfer_serials, activate_terminal, adjust_target, stock_count, sync_merchant_info_ns30, sync_inventory_relations, InventoryError
from rbac import init_users, scope as account_scope, in_scope, login_user, guard as rbac_guard, make_session, manage_users, create_user_page, permissions, org_allowed, scope_sql
from h5_dashboard import register_h5
from business_analysis import register_business_analysis
U=P/'uploads'
app=Flask(__name__)
@app.errorhandler(500)
def log_internal_error(error):
    import traceback
    log_path=P/'logs'/'flask_errors.log'
    log_path.parent.mkdir(parents=True,exist_ok=True)
    original=getattr(error,'original_exception',None)
    with log_path.open('a',encoding='utf-8') as stream:
        stream.write(f"\n[{datetime.now(ZoneInfo('Asia/Shanghai')).isoformat()}] {request.method} {request.path}?{request.query_string.decode('utf-8','replace')}\n")
        stream.write(''.join(traceback.format_exception(type(original),original,original.__traceback__)) if original else traceback.format_exc())
    return 'Internal Server Error',500
app.config.update(MAX_CONTENT_LENGTH=50*1024*1024, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Strict')
@app.after_request
def disable_html_cache(response):
    if response.mimetype == 'text/html':
        response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response.headers['Pragma'] = 'no-cache'
    return response
T=['商户信息表','机构映射表','商户分润明细表','商户分润汇总表','终端信息表','湘邮数据']
BUILD_VERSION='PostalData-1.0.0'
HTML='''<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>邮政经营管理平台</title><style>body{margin:0;background:#f5f7f6;font:16px Microsoft YaHei,Arial;color:#203a31}header{background:#07543e;color:white;padding:18px 22px;font-size:23px;display:flex;justify-content:space-between;align-items:center;gap:16px}nav{padding:18px;background:#006747;color:white;overflow:auto}nav a{color:white;text-decoration:none;padding:9px;border-radius:5px}nav a:hover,nav a.active{background:#218b65}a{color:#08734e;margin-right:22px}nav{position:fixed;top:72px;bottom:0;width:190px;box-sizing:border-box}nav a{display:block;margin:4px 0}main{margin:24px 24px 24px 210px;padding:20px;background:white;border-radius:12px}.muted{color:#718078;font-size:13px}.pill{display:inline-block;padding:3px 8px;border-radius:12px;background:#e8f3ed;color:#08734e;font-size:12px}table{border-collapse:collapse;width:100%}td,th{padding:12px;border-bottom:1px solid #ddd;text-align:left}button{background:#08734e;color:white;border:0;padding:10px 20px;border-radius:5px}input,select{padding:9px;margin:8px}small{color:#687c72}.cards{display:flex;flex-wrap:wrap;gap:12px}.card{background:#eaf4ee;padding:20px;min-width:145px;border-radius:8px}.scroll{overflow:auto}</style><header><span>邮政经营管理平台</span></header>{% if session.get('auth') %}<nav><a href="/dashboard">经营总览</a><a href="/business-analysis">经营分析</a><a href="/h5">H5经营看板</a><a href="/merchants">商户信息</a><a href="/inventory">库存管理</a><a href="/dashboard?view=merchant">商户入网统计</a><a href="/dashboard?view=terminal">NS30终端统计</a><a href="/dashboard?view=qr">湘邮码牌统计</a><a href="/dashboard?view=trade">交易数据统计</a><a href="/dashboard?view=profit">商户分润统计</a><a href="/unmatched">人工匹配</a><a href="/imports">导入统计</a><a href="/upload">数据上传</a><a href="/upload/history">上传记录</a><a href="/analysis">数据预览</a></nav>{% endif %}<main>'''
HTML=HTML.replace('</style>', '.header-user{display:flex;align-items:center;gap:14px;font-size:15px}.header-user .header-username{opacity:.92}.header-user a{color:#fff;margin:0;text-decoration:none}.header-user form{margin:0}.header-user button{background:#fff;color:#07543e;padding:8px 14px;cursor:pointer}</style>')
# Keep the account identifier page visible in the production navigation while
# preserving the compact single-line HTML template above.
HTML=HTML.replace('<a href="/upload">数据上传</a>', '<a href="/upload">数据上传</a><a href="/account">嘉联账号</a>')
HTML=HTML.replace('<header><span>邮政经营管理平台</span></header>', """<header><span>邮政经营管理平台</span>{% if session.get('auth') %}<div class="header-user"><span class="header-username">账号：{{session.get('username','')}}</span>{% if session.get('role')=='total_admin' %}<a href="/users">账号管理</a>{% elif session.get('role') in ('region_manager','county_manager') %}<a href="/users/create">创建下级账号</a>{% endif %}<form method="post" action="/logout"><input type="hidden" name="csrf" value="{{session.csrf}}"><button type="submit">退出登录</button></form></div>{% endif %}</header>""")
HTML=HTML.replace('<a href="/unmatched">人工匹配</a>', '<a href="/unmatched">人工匹配</a><a href="/mapping">机构映射</a>')
# All data tables use the same lightweight pager. It keeps filters in the URL
# and lets the user switch between 20, 50 and 100 visible rows.
HTML=HTML.replace('</style>', '.pager{display:flex;align-items:center;gap:10px;margin:12px 0;color:#687c72;font-size:13px}.pager select{margin:0;padding:5px}</style>')
HTML=HTML.replace('<main>', '''<main><script>
document.addEventListener('DOMContentLoaded',function(){
 function addPager(table){
  var rows=Array.from(table.querySelectorAll('tr')).slice(1);
  if(rows.length<=20)return;
  var bar=document.createElement('div'); bar.className='pager';
  bar.innerHTML='<label>每页显示 <select><option value="20">20</option><option value="50">50</option><option value="100">100</option></select> 条</label><button type="button" data-prev>上一页</button><button type="button" data-next>下一页</button><span></span>';
  var select=bar.querySelector('select'), info=bar.querySelector('span'), prev=bar.querySelector('[data-prev]'), next=bar.querySelector('[data-next]'), page=1;
  function render(){
   var size=Number(select.value), pages=Math.max(1,Math.ceil(rows.length/size));
   if(page>pages)page=pages;
   rows.forEach(function(row,i){row.style.display=(i>=(page-1)*size&&i<page*size)?'':'none';});
   info.textContent='第 '+page+' / '+pages+' 页，共 '+rows.length+' 条';
   prev.disabled=page<=1; next.disabled=page>=pages;
  }
  select.addEventListener('change',function(){page=1;render();});
  prev.addEventListener('click',function(){if(page>1){page--;render();}});
  next.addEventListener('click',function(){var pages=Math.max(1,Math.ceil(rows.length/Number(select.value)));if(page<pages){page++;render();}});
  table.parentNode.insertBefore(bar,table.nextSibling); render();
 }
 document.querySelectorAll('table').forEach(addPager);
});
</script>''')
# Place the two profit sort controls inside their corresponding summary cards.
HTML=HTML.replace('<main>', '''<main><script>
document.addEventListener('DOMContentLoaded',function(){
  var title=document.querySelector('h2');
  if(!title || title.textContent.trim()!=='商户分润统计') return;
  var cards=document.querySelectorAll('.card');
  var buttons=document.querySelectorAll('th button[form="profit-filter"]');
  for(var i=0;i<2;i++){
    if(buttons[i] && cards[i]){
      var value=cards[i].querySelector('h2');
      cards[i].insertBefore(buttons[i],value||null);
    }
  }
});
</script>''')
# Keep the fixed navigation and the page content from overlapping at normal
# and high browser zoom levels.
HTML=HTML.replace('</style>', 'header{position:sticky;top:0;z-index:30}nav{position:fixed;top:72px;bottom:0;left:0;width:300px;height:calc(100vh - 72px);box-sizing:border-box;overflow-y:auto;overflow-x:hidden;overscroll-behavior:contain;z-index:20}main{margin-left:330px;min-width:0;overflow-x:auto}.inventory-tools{background:#f6faf8;border:1px solid #d8e9e0;border-radius:10px;padding:14px 18px;margin:14px 0}.inventory-tools h3{margin:0 0 10px}.inventory-filters{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px}.inventory-filters label{white-space:nowrap}.inventory-filters select{margin:0;min-width:130px}.inventory-tabs{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}.inventory-tabs a{margin:0;padding:8px 12px;border-radius:6px;background:#e8f3ed}.inventory-tabs a:first-child{background:#08734e;color:#fff}</style>')
def page(body,**kw):
 body=body.replace('当前在库','当前库存').replace('在库数量','库存数量')
 body=body.replace('手续费缺失显示—。','')
 body=body.replace('<th>当前库存</th>','<th>当前库存</th><th>注销机身号</th>')
 body=body.replace('<td>{{row.stock}}</td>','<td>{{row.stock}}</td><td>{{row.cancelled}}</td>')
 body=body.replace('按商户入网日期统计；读取商户信息表全部机身号，仅统计 NS30 开头设备；同一商户多台设备逐台计入。','按库存管理中的 NS30 绑定时间统计；通过机身号关联商户信息，未绑定机身号不计入已绑定终端统计。')
 if 'NS30终端统计' in body:
  card_sort='<form method="get" style="display:inline;margin-left:8px"><input type="hidden" name="view" value="terminal"><input type="hidden" name="start" value="{{value}}"><input type="hidden" name="end" value="{{end}}"><input type="hidden" name="city" value="{{filters[0]}}"><input type="hidden" name="county" value="{{filters[1]}}"><input type="hidden" name="branch" value="{{filters[2]}}"><button name="sort" value="total" type="submit">降序</button></form>'
  new_sort=card_sort.replace('value="total"','value="new"')
  body=body.replace('<div class="card">NS30<h2>', '<div class="card">NS30总数 '+card_sort+'<h2>',1)
  body=body.replace('<div class="card">新增NS30<h2>', '<div class="card">新增NS30 '+new_sort+'<h2>',1)
  body=body.replace('<th>市分公司</th>','<th>排名</th><th>市分公司</th>',1)
  body=body.replace('<button type="submit" name="sort" value="desc">按NS30总数降序</button>','',1)
 # Inventory navigation is rendered explicitly by the inventory page.
 body=body.replace('<h3>分型号库存</h3>', '<h3>分型号库存 <a href="/inventory?export=inventory_all">导出全部库存明细</a></h3>')
 body=body.replace("{% if action=='import' %}", "{% if action=='ns30_unbound' %}<h3>NS30未绑定机身号</h3><p class=\"muted\">未匹配记录可手工配置商户号与机身号。</p><p>待配置 {{unbound_ns30|length}} 条 <a href=\"/inventory?action=ns30_unbound&export=1\">导出Excel</a></p><table><tr><th>机身号</th><th>所在库存</th><th>市分公司</th><th>区县</th><th>网点</th><th>状态</th><th>更新时间</th><th>手工配置商户号</th><th>操作</th></tr>{% for r in unbound_ns30 %}<tr><td>{{r.serial}}</td><td>{{r.warehouse_name}}</td><td>{{r.city or '—'}}</td><td>{{r.county or '—'}}</td><td>{{r.branch or '—'}}</td><td>{% if r.status=='returned' %}注销机身号{% elif r.status=='active' %}已启用{% else %}在库{% endif %}</td><td>{{r.updated_at or '—'}}</td><td><form method=\"post\"><input type=\"hidden\" name=\"csrf\" value=\"{{session.csrf}}\"><input type=\"hidden\" name=\"action\" value=\"bind_ns30\"><input type=\"hidden\" name=\"serial\" value=\"{{r.serial}}\"><input name=\"mid\" placeholder=\"商户号（12-18位）\" required></td><td><button>保存商户-机身号</button></form></td></tr>{% else %}<tr><td colspan=\"9\">暂无未绑定 NS30 机身号</td></tr>{% endfor %}</table>{% elif action=='import' %}")
 return render_template_string(HTML+body+'</main></html>',**kw)
@app.before_request
def guard():
 return rbac_guard(db)
@app.route('/login',methods=['GET','POST'])
def login():
 init_users(db); msg=''
 if request.method=='POST':
  identity=login_user(db,request.form.get('username','').strip(),request.form.get('password',''))
  if identity:
   make_session(identity)
   return redirect('/dashboard')
  msg='账号或密码错误，或账号已停用'
 return render_template_string('''<!doctype html><html lang="zh"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>邮政经营管理平台 · 登录</title><style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;background:radial-gradient(ellipse at 20% 20%,#f8fbff 0,#eaf2fc 44%,#e2ecfa 100%);font-family:"Microsoft YaHei",Arial,sans-serif;color:#19382e;display:flex;align-items:center;justify-content:center;padding:28px}.login-card{width:min(100%,520px);background:#fff;border-radius:22px;padding:54px 56px 48px;box-shadow:0 18px 55px rgba(38,70,113,.12)}.brand{text-align:center;margin-bottom:42px}.brand-name{font-size:27px;font-weight:700;letter-spacing:1px}.brand-sub{font-size:14px;color:#6d7e8b;margin-top:9px}.error{background:#fff0f0;color:#d84a4a;border:1px solid #ffd8d8;border-radius:8px;padding:12px 14px;margin:-14px 0 22px;font-size:14px}.field{display:block;margin:0 0 18px}.field span{display:block;font-size:14px;font-weight:600;margin:0 0 8px;color:#3b5149}.field input{width:100%;height:52px;border:1px solid #d9e3ed;background:#f2f6fc;border-radius:8px;padding:0 15px;font-size:16px;color:#203a31;outline:none}.field input:focus{border-color:#218b65;box-shadow:0 0 0 3px rgba(33,139,101,.12)}.login-button{width:100%;height:54px;border:0;border-radius:9px;background:#08734e;color:white;font-size:18px;font-weight:600;letter-spacing:3px;margin-top:12px;cursor:pointer}.login-button:hover{background:#066443}.login-foot{text-align:center;color:#89968f;font-size:12px;margin-top:22px}@media(max-width:520px){body{padding:18px}.login-card{padding:42px 25px 34px;border-radius:16px}.brand{margin-bottom:34px}.brand-name{font-size:23px}}
</style></head><body><main class="login-card"><div class="brand"><div class="brand-name">邮政经营管理平台</div><div class="brand-sub">账号密码登录</div></div>{% if msg %}<div class="error" role="alert">{{msg}}</div>{% endif %}<form method="post" autocomplete="on"><label class="field"><span>登录账号</span><input name="username" type="text" autocomplete="username" placeholder="请输入账号" required autofocus></label><label class="field"><span>登录密码</span><input name="password" type="password" autocomplete="current-password" placeholder="请输入密码" required></label><button class="login-button" type="submit">登 录</button></form><div class="login-foot">请使用管理员创建的账号登录</div></main></body></html>''',msg=msg)
@app.route('/logout',methods=['GET','POST'])
def logout():
 session.clear(); return redirect('/login')
@app.route('/users/create',methods=['GET','POST'])
def create_user():
 result=create_user_page(db)
 return page(result) if isinstance(result,str) else result

@app.route('/users',methods=['GET','POST'])
def users_page():
 result=manage_users(db)
 return page(result) if isinstance(result,str) else result
@app.route('/imports')
def old_dashboard():
 with db() as c: counts=[c.execute('select count(*),coalesce(sum(rows),0) from uploads where kind=?',(i,)).fetchone() for i in range(6)]
 return page('<h2>数据驾驶舱</h2><div class="cards">{% for n,r in items %}<div class="card">{{n}}<h2>{{r[1]}} 行</h2>{{r[0]}} 批次</div>{% endfor %}</div><p>地市分公司 → 县域分行 → 支行网点</p><p>当前为导入统计，尚未确认五表关联键，不将累计上传行数视为真实经营指标。</p>',items=list(zip(T,counts)))

@app.route('/mapping', methods=['GET','POST'])
def mapping_page():
 msg=''
 if request.method=='POST':
  f=request.files.get('file')
  if not f or not f.filename: msg='请选择机构映射表文件'
  else:
   raw=f.read(); ext=Path(f.filename).suffix.lower()
   if ext not in ('.xlsx','.xls','.csv'): abort(400,'不支持的格式')
   if ext=='.csv':
    try: d=pd.read_csv(io.BytesIO(raw),dtype=str,keep_default_na=False)
    except UnicodeDecodeError: d=pd.read_csv(io.BytesIO(raw),dtype=str,keep_default_na=False,encoding='gb18030')
   else: d=pd.read_excel(io.BytesIO(raw),dtype=str,keep_default_na=False)
   h=hashlib.sha256(raw).hexdigest()
   with db() as c:
    try:
     c.execute('insert into uploads(kind,name,stamp,digest,rows,headers,body) values(?,?,?,?,?,?,?)',(1,'机构映射补充-'+f.filename,datetime.now().isoformat(timespec='seconds'),h,len(d),json.dumps(list(d.columns),ensure_ascii=False),d.to_json(orient='records',force_ascii=False)))
     rebuild(c); init_inventory(c,schema=False); c.commit(); msg=f'机构映射补充上传成功：{len(d)} 行'
    except sqlite3.IntegrityError: msg='相同文件已上传，不重复导入'
 q=request.args.get('q','').strip(); city=request.args.get('city','').strip(); county=request.args.get('county','').strip(); branch=request.args.get('branch','').strip()
 with db() as c:
  rows=c.execute("""SELECT om.city,om.county,om.branch,count(mm.mid) AS merchants
   FROM organization_mapping om LEFT JOIN merchant_mapping mm ON mm.branch=om.branch
   WHERE coalesce(om.city,'') NOT LIKE '%宁波%' AND (?='' OR om.city LIKE ? OR om.county LIKE ? OR om.branch LIKE ?) AND (?='' OR om.city=?) AND (?='' OR om.county=?) AND (?='' OR om.branch=?)
   GROUP BY om.city,om.county,om.branch ORDER BY om.city,om.county,om.branch LIMIT 500""",(q,'%'+q+'%','%'+q+'%','%'+q+'%',city,city,county,county,branch,branch)).fetchall()
  total=c.execute("SELECT count(*) FROM organization_mapping WHERE coalesce(city,'') NOT LIKE '%宁波%'").fetchone()[0]
 body='''<h2>机构层级映射表</h2>{% if msg %}<p style="color:green">{{msg}}</p>{% endif %}<form method="get"><input name="q" value="{{q}}" placeholder="市分公司、区县或网点"><input name="city" value="{{city}}" placeholder="市分公司"><input name="county" value="{{county}}" placeholder="区县"><input name="branch" value="{{branch}}" placeholder="网点"><button>查询</button></form><p>当前机构层级 {{total}} 组；最多显示 500 组。</p><form method="post" enctype="multipart/form-data"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>补充上传机构映射表 <input type="file" name="file" accept=".csv,.xlsx,.xls" required></label><button>上传并合并</button></form><div class="scroll"><table><tr><th>市分公司</th><th>区县</th><th>网点</th><th>关联商户数</th></tr>{% for r in rows %}<tr>{% for v in r %}<td>{{v or '—'}}</td>{% endfor %}</tr>{% else %}<tr><td colspan="4">暂无机构层级数据</td></tr>{% endfor %}</table></div><p class="muted">机构层级关系独立维护；商户对应的市分公司、区县、网点会同步显示在商户信息表。</p>'''
 return page(body,msg=msg,q=q,city=city,county=county,branch=branch,rows=rows,total=total)
@app.route('/account', methods=['GET', 'POST'])
def account():
 msg=''
 if request.method=='POST':
  account_id=request.form.get('account_id','').strip()
  if not account_id or len(account_id)>128:
   msg='请输入有效的账号标识'
  else:
   with db() as c:
    c.execute("INSERT INTO config(k,v) VALUES('jl_account_id',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",(account_id,))
   return redirect('/upload#merchant-sync')
 with db() as c:
  row=c.execute("SELECT v FROM config WHERE k='jl_account_id'").fetchone()
  session_row=c.execute("SELECT v FROM config WHERE k='jl_session_status'").fetchone()
 account_id=row[0] if row else ''
 status = (session_row[0] if session_row else ('未配置账号标识' if not account_id else '等待采集器检测登录'))
 last_refresh_row=c.execute("SELECT v FROM config WHERE k='jl_session_last_refresh'").fetchone()
 last_refresh=last_refresh_row[0] if last_refresh_row else '尚未保活'
 return page('''<h2>嘉联账号管理</h2><table><tr><th>账号标识</th><td>{{account_id or '未配置'}}</td></tr><tr><th>账号状态</th><td>{{status}}</td></tr><tr><th>最近保活</th><td>{{last_refresh}}</td></tr></table><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>账号标识 <input name="account_id" value="{{account_id}}" maxlength="128" required></label><button>保存并继续检测登录</button></form>{% if '失效' in status %}<p><strong>请打开专用 Chrome，人工登录后再刷新本页面。</strong></p>{% endif %}<p>密码请由人工在 Windows 凭据管理器或专用 Chrome 中保存；网页不接收、不显示、不写入密码。</p><p class="muted">采集器每 20 分钟在安全采集间隔刷新专用 Chrome，并同步登录状态。</p>''',account_id=account_id,status=status,last_refresh=last_refresh)

@app.route('/inventory/manual-sync/status')
def manual_inventory_sync_status():
 status=current_status()
 return jsonify(status=status or {'status':'none','stage':'尚无手工更新记录'})


@app.route('/upload',methods=['GET','POST'])
def upload():
 msg=''
 if request.method=='POST':
  if request.form.get('action') == 'inventory_import':
   try:
    with db() as c:
     n=import_inventory_file(c,request.files.get('file'),session.get('username','管理员'))
    return upload_page(f'库存管理表导入成功：{n} 台设备。')
   except (InventoryError,ValueError,sqlite3.IntegrityError) as e:
    return upload_page('库存管理表导入失败：'+str(e))
  if request.form.get('action') == 'manual_jialian_sync':
   previous=current_status()
   if previous and previous.get('status') in ('queued','running'):
    return upload_page('嘉联库存手工更新正在进行中，请查看更新状态。')
   run_id=uuid.uuid4().hex
   update_status(run_id,status='queued',stage='等待后台采集器启动',started_at=datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds'),finished_at=None,pid=None,record_count=0,error='')
   env=os.environ.copy(); env['JL_MANUAL_SYNC']='1'; env['JL_MANUAL_RUN_ID']=run_id
   flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
   try:
    worker=subprocess.Popen([sys.executable, str(P/'sync_worker.py')], cwd=str(P), env=env,
                             creationflags=flags, close_fds=True)
    update_status(run_id,pid=worker.pid)
   except Exception as exc:
    update_status(run_id,status='failed',stage='启动失败',finished_at=datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds'),error=str(exc)[:500])
    return upload_page('嘉联库存手工更新启动失败：'+str(exc))
   return upload_page('嘉联后台手工更新已提交，请在本页查看实时状态和结果。')
  if request.form.get('action') == 'retry_sync' or (request.form.get('period') and 'kind' not in request.form):
   from jl_sync import retry
   period = request.form.get('period', '')
   try:
    date.fromisoformat(period)
   except (TypeError, ValueError):
    abort(400)
   with closing(db()) as c:
    if not c.execute('SELECT 1 FROM jl_batch WHERE period=?', (period,)).fetchone():
     abort(404)
    retry(c, period)
   env=os.environ.copy(); env['JL_RETRY_PERIOD']=period
   flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
   try:
    subprocess.Popen([sys.executable, str(P/'sync_worker.py')], cwd=str(P), env=env,
                     creationflags=flags, close_fds=True)
   except Exception as exc:
    with closing(db()) as c:
     c.execute('UPDATE jl_batch SET error=? WHERE period=?', ('后台启动失败：'+str(exc)[:150], period))
   return redirect('/upload#merchant-sync')
  try:
   k=int(request.form['kind']); assert 0<=k<6
   f=request.files['file']; raw=f.read(); ext=Path(f.filename).suffix.lower(); assert ext in ('.xlsx','.xls','.csv'),'不支持的格式'
   h=hashlib.sha256(raw).hexdigest()
   if ext=='.csv':
    try: d=pd.read_csv(io.BytesIO(raw),dtype=str,keep_default_na=False)
    except UnicodeDecodeError: d=pd.read_csv(io.BytesIO(raw),dtype=str,keep_default_na=False,encoding='gb18030')
   else: d=pd.read_excel(io.BytesIO(raw),dtype=str,keep_default_na=False)
   with db() as c:
    c.execute('insert into uploads(kind,name,stamp,digest,rows,headers,body) values(?,?,?,?,?,?,?)',(k,f.filename,datetime.now().isoformat(timespec='seconds'),h,len(d),json.dumps(list(d.columns),ensure_ascii=False),d.to_json(orient='records',force_ascii=False)))
    rebuild(c)
    init_inventory(c, schema=False)
    if k==5:
     sync_inventory_relations(c)
   msg=f'上传成功：{len(d)} 行；湘邮库存及绑定关系已同步' if k==5 else f'上传成功：{len(d)} 行'
  except sqlite3.IntegrityError: msg='相同文件已上传，不重复导入'
  except Exception as e: msg='上传失败：'+str(e)
 return upload_page(msg)

@app.route('/upload/history')
@app.route('/analysis')
def history():
 with db() as c: rows=c.execute('select id,kind,name,stamp,rows from uploads order by id desc').fetchall()
 return page('<h2>上传记录与数据预览</h2><table><tr><th>类别</th><th>文件</th><th>时间</th><th>行数</th></tr>{% for r in rows %}<tr><td>{{types[r.kind]}}</td><td><a href="/preview/{{r.id}}">{{r.name}}</a></td><td>{{r.stamp}}</td><td>{{r.rows}}</td></tr>{% endfor %}</table>',rows=rows,types=T)
@app.route('/preview/<int:i>')
def preview(i):
 with db() as c:
  r=c.execute('select * from uploads where id=?',(i,)).fetchone()
  excluded_branches={str(x[0] or '').strip() for x in c.execute("SELECT branch FROM organization_mapping WHERE city LIKE '%宁波%'")}
  excluded_mids={str(x[0]) for x in c.execute("SELECT mid FROM merchant_mapping WHERE city LIKE '%宁波%'")}
 if not r: abort(404)
 headers=json.loads(r['headers']); rows=json.loads(r['body']); filtered=[]
 for row in rows:
  city_value=next((str(row.get(k) or '') for k in ('市级公司','市分公司','市公司名称','市公司','地市') if row.get(k)), '')
  manager=next((str(row.get(k) or '').strip() for k in ('归属营业所','银行客户经理','归属客户经理','网点名称','网点') if row.get(k)), '')
  mid=str(row.get('商户号') or row.get('上游商户号') or row.get('微邮付商户号') or '').strip()
  if '宁波' in city_value or manager in excluded_branches or mid in excluded_mids: continue
  filtered.append(row)
 return page('<h2>{{name}}</h2><p>前100行预览（已排除宁波分公司）</p><div class="scroll"><table><tr>{% for h in headers %}<th>{{h}}</th>{% endfor %}</tr>{% for row in rows %}<tr>{% for h in headers %}<td>{{row.get(h,"")}}</td>{% endfor %}</tr>{% endfor %}</table></div>',name=r['name'],headers=headers,rows=filtered[:100])
@app.route('/health')
def health():
    # Public diagnostic endpoint: confirms which project build is actually serving this port.
    from flask import jsonify
    return jsonify(status='ok', build=BUILD_VERSION, database=str(DB.name), inventory_route='/inventory')

@app.route('/merchants')
def merchants():
    q=request.args.get('q','').strip()
    start=request.args.get('start','').strip()
    end=request.args.get('end','').strip()
    sort=request.args.get('sort','joined_desc')
    city=request.args.get('city','').strip()
    county=request.args.get('county','').strip()
    branch=request.args.get('branch','').strip()
    for date_value in (start,end):
        if date_value:
            try:
                if datetime.strptime(date_value,'%Y-%m-%d').strftime('%Y-%m-%d')!=date_value: raise ValueError()
            except ValueError: return '日期格式无效，请使用 YYYY-MM-DD。',400
    if start and end and start>end: return '开始日期不能晚于结束日期。',400
    with db() as c:
        merchant_permission=permissions(db).get('merchants',{})
        merchant_scopes=merchant_permission.get('scopes',[])
        profit_permission=permissions(db).get('profit',{})
        trade_permission=permissions(db).get('trade',{})
        excluded_branches={str(x[0] or '').strip() for x in c.execute("SELECT branch FROM organization_mapping WHERE city LIKE '%宁波%'")}
        org_rows=c.execute("""SELECT DISTINCT coalesce(om.city,''),coalesce(om.county,''),coalesce(mm.branch,'')
            FROM merchant_mapping mm LEFT JOIN organization_mapping om ON om.branch=mm.branch
            WHERE coalesce(om.city,'') NOT LIKE '%宁波%' ORDER BY 1,2,3""").fetchall()
        org_tree=sorted({tuple(str(value or '') for value in item) for item in org_rows
                         if org_allowed(item,merchant_scopes)})
        city_options=sorted({item[0] for item in org_tree if item[0]})
        if city and city not in city_options: return '市分公司筛选值无权访问或不存在。',403
        county_options=sorted({item[1] for item in org_tree if item[1] and (not city or item[0]==city)})
        if county and county not in county_options: return '区县筛选值无权访问或不存在。',403
        branch_options=sorted({item[2] for item in org_tree if item[2] and (not city or item[0]==city) and (not county or item[1]==county)})
        if branch and branch not in branch_options: return '网点筛选值无权访问或不存在。',403
        raw_rows=c.execute("""SELECT m.mid,m.name,m.joined,coalesce(m.total_profit,0),coalesce(j.manager,''),coalesce(j.serials,'[]'),
            coalesce(om.city,''),coalesce(om.county,''),coalesce(mm.branch,''),coalesce(om.branch_code,'')
            FROM merchant m LEFT JOIN jl_merchant j ON j.mid=m.mid LEFT JOIN merchant_mapping mm ON mm.mid=m.mid LEFT JOIN organization_mapping om ON om.branch=mm.branch
            WHERE (?='' OR m.mid LIKE ? OR m.name LIKE ?) ORDER BY m.joined DESC, m.mid""",
                       (q,'%'+q+'%','%'+q+'%')).fetchall()
        trade_data={}
        if trade_permission.get('view'):
            trade_scope_sql,trade_scope_args=scope_sql(trade_permission.get('scopes',[]),('mm.city','mm.county','mm.branch'))
            amount_expr='coalesce(sum(p.card_amount),0)' if trade_permission.get('amount') else '0'
            trade_rows=c.execute(f"SELECT p.mid,count(DISTINCT nullif(p.order_id,'')),{amount_expr} FROM jialian_profit_capture p JOIN merchant_mapping mm ON mm.mid=p.mid WHERE {trade_scope_sql} AND p.mid NOT IN (SELECT mid FROM merchant_excluded) GROUP BY p.mid",trade_scope_args).fetchall()
            trade_data={r[0]:(r[1],r[2]/100) for r in trade_rows}
        upload_map={}
        latest=c.execute("SELECT body FROM uploads WHERE kind=0 ORDER BY id DESC LIMIT 1").fetchone()
        if latest:
            for item in json.loads(latest[0]):
                def pick(*names):
                    for key,value in item.items():
                        if any(key == name or name in key for name in names):
                            value=str(value or '').strip().lstrip('\t')
                            if value:return value
                    return ''
                mid=pick('商户号')
                if valid_merchant_id(mid):
                    serials=sorted({pick('OQR机身号'),pick('NS机身号')} - {''})
                    upload_map[mid]=(pick('归属营业所','银行客户经理'),serials,pick('商户名','商户名称'),pick('入网时间'))
        rows=[]
        for row in raw_rows:
            upload=upload_map.get(row[0])
            if upload:
                manager,serials,name,joined=upload
                name=name or row[1]; joined=joined or row[2]
            else:
                manager=row[4]
                try: serials=json.loads(row[5] or '[]')
                except (TypeError, ValueError): serials=[]
                name=row[1]; joined=row[2]
            if valid_merchant_id(row[0]) and manager.strip():
                if manager.strip() in excluded_branches: continue
                if not org_allowed((row[6],row[7],row[8]), merchant_scopes): continue
                if city and row[6]!=city: continue
                if county and row[7]!=county: continue
                if branch and row[8]!=branch: continue
                # 入网日期以自然日为节点展示，不显示时分秒。
                joined=str(joined or '').strip()[:10]
                if start and (not joined or joined<start): continue
                if end and (not joined or joined>end): continue
                rows.append((row[0],name,manager,joined,serials,row[6],row[7],row[8],row[3]/100 if profit_permission.get('view') and profit_permission.get('amount') and org_allowed((row[6],row[7],row[8]),profit_permission.get('scopes',[])) else 0,row[9],trade_data.get(row[0],(0,0))[0] if trade_permission.get('view') and org_allowed((row[6],row[7],row[8]),trade_permission.get('scopes',[])) else None,trade_data.get(row[0],(0,0))[1] if trade_permission.get('view') and trade_permission.get('amount') and org_allowed((row[6],row[7],row[8]),trade_permission.get('scopes',[])) else None))
        rows.sort(key=(lambda item:(item[8],item[3] or '',item[0])) if sort=='profit_desc' else (lambda item:(item[3] or '',item[0])), reverse=True)
        total=len(rows)
    if request.args.get('export') == '1':
        import csv
        output=io.StringIO(newline='')
        writer=csv.writer(output)
        writer.writerow(['商户号','商户名称','市分公司','区县','网点','网点编号','交易笔数（笔）','交易金额（元）','归属客户经理','入网日期','机身号','总分润金额（元）'])
        for r in rows:
            writer.writerow([r[0],r[1],r[5],r[6],r[7],r[9],r[10],f'{r[11]:.2f}' if r[11] is not None else '—',r[2],r[3],'、'.join(r[4]),f'{r[8]:.2f}'])
        filename='商户信息_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'.csv'
        return send_file(io.BytesIO(('\ufeff'+output.getvalue()).encode('utf-8')),mimetype='text/csv; charset=utf-8',as_attachment=True,download_name=filename)
    merchant_html = """<h2>商户信息</h2><form class="merchant-filter"><input name="q" value="{{q}}" placeholder="商户号或商户名称"><label>开始日期<input type="date" name="start" value="{{start}}"></label><label>结束日期<input type="date" name="end" value="{{end}}"></label><label>市分公司<select name="city" id="merchant-city"><option value="">全部</option>{% for x in city_options %}<option value="{{x}}" {% if x==city %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><label>区县<select name="county" id="merchant-county"><option value="">全部</option>{% for x in county_options %}<option value="{{x}}" {% if x==county %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><label>网点<select name="branch" id="merchant-branch"><option value="">全部</option>{% for x in branch_options %}<option value="{{x}}" {% if x==branch %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><input type="hidden" name="sort" value="{{sort}}"><button>查询</button><button name="export" value="1">Excel导出</button></form>
 <div class="cards"><div class="card">商户资料总数<h2>{{total}}</h2><form style="margin:0"><input type="hidden" name="q" value="{{q}}"><input type="hidden" name="start" value="{{start}}"><input type="hidden" name="end" value="{{end}}"><input type="hidden" name="city" value="{{city}}"><input type="hidden" name="county" value="{{county}}"><input type="hidden" name="branch" value="{{branch}}"><button name="sort" value="{{'joined_desc' if sort=='profit_desc' else 'profit_desc'}}">{{'按入网日期降序' if sort=='profit_desc' else '总分润降序'}}</button></form></div></div><div class="scroll"><table><tr><th>商户号</th><th>商户名称</th><th>市分公司</th><th>区县</th><th>网点</th><th>网点编号</th><th>交易笔数（笔）</th><th>交易金额（元）</th><th>归属客户经理</th><th>入网日期（年月日）</th><th>机身号（可多个）</th><th>总分润金额（元）</th></tr>{% for r in rows %}<tr><td>{{r[0]}}</td><td>{{r[1]}}</td><td>{{r[5] or '—'}}</td><td>{{r[6] or '—'}}</td><td>{{r[7] or '—'}}</td><td>{{r[9] or '—'}}</td><td>{{r[10] if r[10] is not none else '—'}}</td><td>{{'%.2f'|format(r[11]) if r[11] is not none else '—'}}</td><td>{{r[2] or '—'}}</td><td>{{r[3] or '—'}}</td><td>{% for serial in r[4] %}{{serial}}{% if not loop.last %}、{% endif %}{% else %}—{% endfor %}</td><td>{{'%.2f'|format(r[8])}}</td></tr>{% endfor %}</table></div><p class="muted">筛选条件同时应用于商户列表和 Excel 导出；分润降序按商户总分润金额排列。</p><script>(function(){const orgs={{org_tree|tojson}};const city=document.getElementById('merchant-city'),county=document.getElementById('merchant-county'),branch=document.getElementById('merchant-branch');function fill(el,values,selected){el.innerHTML='<option value="">全部</option>';[...new Set(values.filter(Boolean))].sort().forEach(v=>{const o=document.createElement('option');o.value=v;o.textContent=v;if(v===selected)o.selected=true;el.appendChild(o)})}city.addEventListener('change',()=>{const c=city.value;fill(county,orgs.filter(x=>!c||x[0]===c).map(x=>x[1]),'');fill(branch,orgs.filter(x=>!c||x[0]===c).map(x=>x[2]),'')});county.addEventListener('change',()=>{const c=city.value,d=county.value;fill(branch,orgs.filter(x=>(!c||x[0]===c)&&(!d||x[1]===d)).map(x=>x[2]),'')})})()</script>"""
    return page(merchant_html,q=q,rows=rows,total=total,start=start,end=end,sort=sort,city=city,county=county,branch=branch,city_options=city_options,county_options=county_options,branch_options=branch_options,org_tree=org_tree)

def _merchant_upload_rows(connection):
    rows=[]
    for body, in connection.execute('SELECT body FROM uploads WHERE kind=0 ORDER BY id'):
        rows.extend(json.loads(body))
    return rows

def _merchant_upload_value(item, *names):
    for key,value in item.items():
        if any(key == name or name in key for name in names):
            value=str(value or '').strip().lstrip('\t')
            if value:
                return value
    return ''

def _merchant_quality(item):
    mid=_merchant_upload_value(item,'商户号')
    manager=_merchant_upload_value(item,'归属营业所','银行客户经理')
    serials=sorted({
        _merchant_upload_value(item,'OQR机身号'),
        _merchant_upload_value(item,'NS机身号'),
    } - {''})
    return mid,manager,serials,valid_merchant_id(mid) and bool(manager) and bool(serials)

@app.route('/merchants/invalid/export')
def export_invalid_merchants():
    import csv
    with db() as c:
        source=_merchant_upload_rows(c)
        excluded_branches={str(x[0] or '').strip() for x in c.execute("SELECT branch FROM organization_mapping WHERE city LIKE '%宁波%'")}
    # 同一商户号只导出最新一条，避免人工匹配文件重复膨胀。
    dedup={}
    for item in source:
        mid=_merchant_upload_value(item,'商户号')
        key=mid or json.dumps(item,ensure_ascii=False,sort_keys=True)
        dedup[key]=item
    invalid=[]
    for item in dedup.values():
        mid,manager,serials,ok=_merchant_quality(item)
        if not ok and manager.strip() not in excluded_branches:
            row=dict(item)
            row['人工匹配客户经理']=manager
            row['人工匹配机身号']='、'.join(serials)
            invalid.append(row)
    fields=[]
    for row in invalid:
        for key in row:
            if key not in fields: fields.append(key)
    if not fields:
        fields=['商户号','商户名','入网时间','人工匹配客户经理','人工匹配机身号']
    buf=io.StringIO(newline='')
    writer=csv.DictWriter(buf,fieldnames=fields,extrasaction='ignore')
    writer.writeheader(); writer.writerows(invalid)
    return send_file(io.BytesIO(('\ufeff'+buf.getvalue()).encode('utf-8')),as_attachment=True,
                     download_name='不合规商户-人工匹配.csv',mimetype='text/csv')

@app.route('/merchants/invalid/upload', methods=['POST'])
def import_invalid_merchants():
    f=request.files.get('file')
    if not f or not f.filename:
        return redirect('/merchants')
    raw=f.read(); ext=Path(f.filename).suffix.lower()
    if ext not in ('.xlsx','.xls','.csv'):
        abort(400,'不支持的格式')
    if ext=='.csv':
        try: d=pd.read_csv(io.BytesIO(raw),dtype=str,keep_default_na=False)
        except UnicodeDecodeError: d=pd.read_csv(io.BytesIO(raw),dtype=str,keep_default_na=False,encoding='gb18030')
    else:
        d=pd.read_excel(io.BytesIO(raw),dtype=str,keep_default_na=False)
    h=hashlib.sha256(raw).hexdigest()
    with db() as c:
        c.execute('insert into uploads(kind,name,stamp,digest,rows,headers,body) values(?,?,?,?,?,?,?)',
                  (0,'人工匹配-'+f.filename,datetime.now().isoformat(timespec='seconds'),h,len(d),
                   json.dumps(list(d.columns),ensure_ascii=False),d.to_json(orient='records',force_ascii=False)))
        rebuild(c); init_inventory(c,schema=False)
        c.commit()
    return redirect('/merchants')

HEAD=['机构','商户数','新增商户','NS30','新增NS30','码牌','新增码牌','活跃商户','交易笔数','交易金额（万元）','手续费','总分润','碰一碰总库存','碰一碰未安装库存','碰一碰已使用库存','码牌总库存','码牌未安装库存','码牌已使用库存']
@app.route('/')
@app.route('/dashboard')
def dashboard():
 view=request.args.get('view','all')
 views={'all':('经营总览',[0,1,2,3,4,5,7,8,9,11],'综合经营指标（不统计新增码牌，按日统计）'),'merchant':('商户入网统计',[0,1,2],'按商户入网时间统计'),'terminal':('NS30终端统计',[0,3,4],'按商户入网日期统计；机身号按商户号去重，机构归属取商户网点'),'qr':('导入库存统计',[0,12,13,14,15,16,17],'读取库存管理表导入数据，仅统计碰一碰和码牌；总库存、未安装和已使用口径与库存管理一致'),'trade':('交易数据统计',[0,7,8,9],'使用分润明细表交易数据，按商户号归属的市分公司、区县、网点统计；交易笔数按订单号去重，交易金额按刷卡金额（万元）统计，不统计新增码牌'),'profit':('商户分润统计',[0,11],'仅统计总分润，按交易时间或历史统计月份')}
 views['terminal']=('NS30终端统计',[0,3,4],'按库存管理中的 NS30 绑定时间统计；机身号按绑定关系去重，机构归属取商户网点')
 view=view if view in views else 'all'
 title,cols,note=views[view]
 if view=='all': note='综合经营指标（按日统计）'
 heads=[HEAD[i] for i in cols]
 period=request.args.get('period','day' if view in ('all','terminal','profit') else 'month'); period=period if period in ['day','month','year'] else 'month'
 if view=='all': period='day'
 if view in ('terminal','profit','trade'): period='day'
 if view=='terminal':
  # 首次打开 NS30 页面时使用库存管理中的绑定时间作为统计日期范围。
  with db() as bounds_db:
   min_join,max_join=bounds_db.execute("""select coalesce(min(bind_dt),'2026-01-01'),coalesce(max(bind_dt),'2026-12-31') from (
       select coalesce(nullif(t.installed,''),nullif(a.installed,''),'') as bind_dt
       from terminal_ns30 t left join ns30_terminal_asset a on a.serial=t.serial
       where coalesce(nullif(t.installed,''),nullif(a.installed,''),'')<>''
   )""").fetchone()
  value=request.args.get('start',min_join[:10])
  end=request.args.get('end',max_join[:10])
 else:
  profit_default=(datetime.now(ZoneInfo('Asia/Shanghai'))-timedelta(days=1)).date().isoformat()
  defaults={'day':profit_default,'month':profit_default[:7],'year':profit_default[:4]}
  trade_defaults={'day':profit_default,'month':profit_default[:7],'year':profit_default[:4]}
  value=request.args.get('start',request.args.get('value',profit_default if view=='profit' else trade_defaults[period] if view=='trade' else defaults[period]))
  end=request.args.get('end',value)
 fmt={'day':'%Y-%m-%d','month':'%Y-%m','year':'%Y'}[period]
 try:
  for v in (value,end):
   if datetime.strptime(v,fmt).strftime(fmt)!=v: raise ValueError()
  if value>end: raise ValueError()
 except ValueError: return '日期范围无效，请返回重新选择。',400
 default_level=3 if view in ('profit','trade','merchant') else 1
 level=max(0,min(4,request.args.get('level',default_level,type=int)))
 if view in ('profit','merchant','qr'): level=3
 filters=[request.args.get(k,'') for k in ['city','county','branch']]
 if view=='all':
  # 查询时始终展开到网点：市筛选展示下属全部区县/网点，区县筛选展示下属全部网点。
  level=3
 with db() as c:
  if view=='trade':
   # 交易页只需读取已确认的机构映射，避免重新解析大体量机构上传 JSON。
   choices=sorted({tuple(x) for x in c.execute('select distinct city,county,branch from merchant_mapping')})
  elif view=='qr':
   choice_set={tuple(str(v or '').strip() for v in x) for x in c.execute("""select city,county,branch from ns30_terminal_asset
        where source='人工导入数据' and category in ('碰一碰','码牌') and status<>'returned'
        union select m.city,m.county,m.branch from ns30_terminal_asset a join merchant_mapping m on m.mid=a.merchant_mid
        where a.source='人工导入数据' and a.category in ('碰一碰','码牌') and a.status<>'returned'""") if any(v for v in x)}
   asset_serials={x[0] for x in c.execute("select serial from ns30_terminal_asset where source='人工导入数据' and category in ('碰一碰','码牌') and status<>'returned'")}
   asset_mids={x[0] for x in c.execute("select merchant_mid from ns30_terminal_asset where source='人工导入数据' and category in ('碰一碰','码牌') and status<>'returned' and coalesce(merchant_mid,'')<>''")}
   for body, in c.execute('select body from uploads where kind=5'):
    for item in json.loads(body):
     serial=str(item.get('码牌终端号') or item.get('碰一碰终端号') or item.get('碰一碰设备号') or '').strip().upper()
     mids={str(item.get(k) or '').strip() for k in ('微邮付商户号','上游商户号')}
     org=tuple(str(item.get(k) or '').strip() for k in ('市级公司','区县名称','网点名称'))
     if all(org) and (serial in asset_serials or asset_mids.intersection(mids)):choice_set.add(org)
   choices=sorted(choice_set)
  else:
   choices=sorted({tuple(str(r.get(k) or '').strip() for k in ['市公司名称','区县名称','网点名称']) for b, in c.execute('select body from uploads where kind=1') for r in json.loads(b)} | {tuple(x) for x in c.execute('select distinct city,county,branch from merchant_mapping')})
  if view in ('trade','profit','terminal','qr','merchant','all'):
   scope_module={'trade':'trade','profit':'profit','terminal':'inventory','qr':'inventory','merchant':'merchants'}.get(view)
   if scope_module:
    choice_scope=permissions(db).get(scope_module,{}).get('scopes',[])
    choices=[x for x in choices if org_allowed(x,choice_scope)]
   elif view=='all':
    module_scopes=[permissions(db).get(m,{}).get('scopes',[]) for m in ('merchants','inventory','trade','profit')]
    choices=[x for x in choices if any(org_allowed(x,sc) for sc in module_scopes)]
  for i in range(3):
   if filters[i] and not any(x[i]==filters[i] and all(not filters[j] or x[j]==filters[j] for j in range(i)) for x in choices): filters[i:] = ['']*(3-i)
  # 交易页完全使用分润明细表，跳过经营总览的全量历史重算，避免页面加载缓慢。
  if view=='trade':
   rows=[]; totals=[]
  else:
   rows=report(c,period,value,level,*filters,end=end,inventory_qr=(view=='qr')); totals=report(c,period,value,0,*filters,end=end,inventory_qr=(view=='qr'))
  if view in ('trade','all'):
   # 交易统计以分润明细为唯一数据源；商户号只通过商户机构映射确定统计归属。
   org_map={r[0]:tuple(r[1:4]) for r in c.execute('select mid,city,county,branch from merchant_mapping where mid not in (select mid from merchant_excluded)')}
   if period=='day':
    trade_start, trade_end = value, end
   elif period=='month':
    trade_start, trade_end = value+'-01', end+'-31'
   else:
    trade_start, trade_end = value+'-01-01', end+'-12-31'
   def trade_inside(day):
    if not day:return False
    d=str(day)[:10]
    if period=='day': return value<=d<=end
    if period=='month': return value<=d[:7]<=end
    return value<=d[:4]<=end
   def trade_group(group_level):
    # 直接在 SQLite 聚合，避免把几十万条明细逐行搬到 Python，显著降低页面等待时间。
    if group_level <= 3:
     group_cols=['mm.city','mm.county','mm.branch'][:group_level]
     select_cols=', '.join(group_cols)
     select_prefix=(select_cols+', ') if select_cols else ''
     where=["substr(p.trade_time,1,10)>=?","substr(p.trade_time,1,10)<=?"]; params=[trade_start,trade_end]
     for col,val in zip(['mm.city','mm.county','mm.branch'],filters):
      if val: where.append(col+'=?'); params.append(val)
     sql=f'''select {select_prefix}count(distinct p.mid),count(distinct nullif(p.order_id,'')),
                    coalesce(sum(p.card_amount),0),coalesce(sum(p.total_profit),0)
             from jialian_profit_capture p join merchant_mapping mm on mm.mid=p.mid
             where {' and '.join(where)}'''
     if group_cols: sql += ' group by '+select_cols
     out=[]
     for row in c.execute(sql,params):
      n=len(group_cols); key=tuple(str(x or '') for x in row[:n]); vals=row[n:]
      out.append((' / '.join(key) or '全省',0,0,0,0,0,0,int(vals[0] or 0),int(vals[1] or 0),float(vals[2] or 0)/100,None,float(vals[3] or 0)/100))
     return out
    return []
   trade_rows=trade_group(level); trade_totals=trade_group(0)
   if view=='trade':
    rows,totals=trade_rows,trade_totals
   else:
    trade_by_org={r[0]:r for r in trade_rows}; trade_total=trade_totals[0] if trade_totals else None
    def merge_trade(base, fallback):
     merged=[]
     for item in base:
      t=trade_by_org.get(item[0])
      if not t and item[0]=='全省': t=fallback
      item=list(item)
      # trade_group places its metrics at indexes 7..11. A branch without
      # transactions must stay at zero instead of inheriting the province total.
      metrics=t[7:11] if t else (0,0,0,None)
      item[7],item[8],item[9],item[10]=metrics
      merged.append(tuple(item))
     return merged
    rows=merge_trade(rows,trade_total); totals=merge_trade(totals,trade_total)
    if view=='all':
     # 展开所有已登记网点；当前筛选期无交易/设备记录的网点也显示为 0。
     org_rows=c.execute("""SELECT DISTINCT city,county,branch FROM organization_mapping
       WHERE coalesce(city,'')<>'' AND coalesce(county,'')<>'' AND coalesce(branch,'')<>''
         AND (?='' OR city=?) AND (?='' OR county=?) AND (?='' OR branch=?)
       ORDER BY city,county,branch""",(filters[0],filters[0],filters[1],filters[1],filters[2],filters[2])).fetchall()
     present={r[0] for r in rows}
     for city_name,county_name,branch_name in org_rows:
      label=' / '.join(str(x or '') for x in (city_name,county_name,branch_name))
      if label not in present:
       rows.append((label,*([0]*17)))
       present.add(label)
     rows.sort(key=lambda r:r[0])
  daily_profit=0.0
  if view=='all':
   daily_profit_row=c.execute("""SELECT coalesce(sum(p.total_profit),0)
    FROM jialian_profit_capture p JOIN merchant_mapping mm ON mm.mid=p.mid
    WHERE substr(p.trade_time,1,10)>=? AND substr(p.trade_time,1,10)<=? AND mm.mid NOT IN (SELECT mid FROM merchant_excluded)
      AND (?='' OR mm.city=?) AND (?='' OR mm.county=?) AND (?='' OR mm.branch=?)""",
    (value,end,filters[0],filters[0],filters[1],filters[1],filters[2],filters[2])).fetchone()
   daily_profit=float(daily_profit_row[0] or 0)/100
   all_profit_row=c.execute("""SELECT coalesce(sum(p.total_profit),0)
    FROM jialian_profit_capture p JOIN merchant_mapping mm ON mm.mid=p.mid
    WHERE mm.mid NOT IN (SELECT mid FROM merchant_excluded)
      AND (?='' OR mm.city=?) AND (?='' OR mm.county=?) AND (?='' OR mm.branch=?)""",
    (filters[0],filters[0],filters[1],filters[1],filters[2],filters[2])).fetchone()
   all_profit=float(all_profit_row[0] or 0)/100
  profit_amount={}
  if view=='profit':
   org_map={r[0]:tuple(r[1:4]) for r in c.execute('select mid,city,county,branch from merchant_mapping where mid not in (select mid from merchant_excluded)')}
   if period=='day':
    profit_start, profit_end = value, end
   elif period=='month':
    profit_start, profit_end = value+'-01', end+'-31'
   else:
    profit_start, profit_end = value+'-01-01', end+'-12-31'
   for mid,trade_time,card_amount in c.execute('select mid,trade_time,card_amount from jialian_profit_capture where substr(trade_time,1,10)>=? and substr(trade_time,1,10)<=?',(profit_start,profit_end)):
    trade_day=str(trade_time or '')[:10]
    if not trade_day or not (value<=trade_day<=end): continue
    org=org_map.get(mid)
    if not org or any(filters[i] and filters[i]!=org[i] for i in range(3)): continue
    profit_amount[org]=profit_amount.get(org,0)+int(card_amount or 0)
  terminal_rows=[]
  if view=='terminal':
   for r in report(c,'day',value,3,*filters,end=end,terminal_total_all=True):
    org=(r[0].split(' / ',2)+['',''])[:3]
    terminal_rows.append((*org,r[3],r[4]))
   sort_mode=request.args.get('sort','total')
   terminal_rows.sort(key=(lambda row:(row[4],row[3])) if sort_mode=='new' else (lambda row:(row[3],row[4])),reverse=True)
   terminal_rows=[(f'TOP {i}' if i<=3 else str(i),*row) for i,row in enumerate(terminal_rows,1)]
 # Apply independent module scopes to each dashboard metric row before rendering/export.
 if view in ('all','merchant','terminal','qr','trade','profit'):
  module_for={'merchant':'merchants','terminal':'inventory','qr':'inventory','trade':'trade','profit':'profit'}
  module=view if view in ('trade','profit') else module_for.get(view)
  row_scopes=permissions(db).get(module,{}).get('scopes',[]) if module else None
  def row_org(item): return tuple((str(item[0] or '').split(' / ',2)+['',''])[:3])
  filtered=[]
  for item in rows:
   org=row_org(item)
   if view=='all':
    if not any(org_allowed(org,permissions(db).get(m,{}).get('scopes',[])) for m in ('merchants','inventory','trade','profit')): continue
    item=list(item)
    for inds,m in (((1,2),'merchants'),((3,4,5,6,12,13,14,15,16,17),'inventory'),((7,8,9,10),'trade'),((11,),'profit')):
     if not org_allowed(org,permissions(db).get(m,{}).get('scopes',[])):
      for ix in inds: item[ix]=0
    filtered.append(tuple(item))
   elif org_allowed(org,row_scopes): filtered.append(item)
  rows=filtered
  if view=='all':
   trade_amount=permissions(db).get('trade',{}).get('amount',False)
   profit_amount_allowed=permissions(db).get('profit',{}).get('amount',False)
   rows=[tuple((0 if (i==9 and not trade_amount) or (i==11 and not profit_amount_allowed) else v) for i,v in enumerate(r)) for r in rows]
  elif view=='trade' and not permissions(db).get('trade',{}).get('amount',False):
   rows=[tuple((0 if i==9 else v) for i,v in enumerate(r)) for r in rows]
  elif view=='profit' and not permissions(db).get('profit',{}).get('amount',False):
   rows=[tuple((0 if i==11 else v) for i,v in enumerate(r)) for r in rows]
  if view=='profit':
   profit_scope=permissions(db).get('profit',{}).get('scopes',[])
   profit_amount={org:(amount if permissions(db).get('profit',{}).get('amount',False) else 0) for org,amount in profit_amount.items() if org_allowed(org,profit_scope)}
  if view=='terminal':
   terminal_scope=permissions(db).get('inventory',{}).get('scopes',[])
   terminal_rows=[r for r in terminal_rows if org_allowed(tuple(r[1:4]),terminal_scope)]
   terminal_rows=[(f'TOP {i}' if i<=3 else str(i),*r[1:]) for i,r in enumerate(terminal_rows,1)]
   totals=[('授权范围',sum(int(r[4] or 0) for r in terminal_rows),sum(int(r[5] or 0) for r in terminal_rows))]
  # Aggregate cards from the same filtered rows so they cannot disclose outside-scope totals.
  if rows and view in ('trade','profit','merchant','all','qr'):
   sums=[]
   for ix in range(1,len(rows[0])):
    vals=[r[ix] for r in rows]
    sums.append(sum((float(v or 0) for v in vals if isinstance(v,(int,float))),0) if any(isinstance(v,(int,float)) for v in vals) else '')
   totals=[('授权范围',*sums)]
  elif view in ('trade','profit','merchant','all','qr'):
   totals=[]
  if view=='all':
   daily_profit=sum(float(r[11] or 0) for r in rows)
   all_profit=daily_profit
 if view=='all' and totals:
  total_row=list(totals[0]); total_row[11]=all_profit; totals[0]=tuple(total_row)
 def display_row(r):
  return tuple(round(float(r[i])/10000,2) if i==9 and r[i] is not None else r[i] for i in cols)
 if view!='terminal':
  rows=[display_row(r) for r in rows]; totals=[display_row(r) for r in totals]
 else:
  # The NS30 page renders terminal_rows/terminal totals directly; generic report
  # rows have a different shape and must not be indexed using dashboard columns.
  rows=[]
 merchant_sort='merchant_desc'
 merchant_sort_links={}
 if view=='merchant':
  merchant_sort=request.args.get('sort','merchant_desc')
  if merchant_sort not in ('merchant_desc','new_desc'): merchant_sort='merchant_desc'
  sort_index=2 if merchant_sort=='new_desc' else 1
  rows=sorted(rows,key=lambda r:(int(r[sort_index] or 0),str(r[0])),reverse=True)
  base_params={'view':'merchant','period':period,'start':value,'end':end,'level':3,
               'city':filters[0],'county':filters[1],'branch':filters[2]}
  for mode in ('merchant_desc','new_desc'):
   params=dict(base_params); params['sort']=mode
   merchant_sort_links[mode]='?'+urlencode({k:v for k,v in params.items() if v!=''})
 if view=='trade':
  sort_mode=request.args.get('sort','amount_desc')
  sort_index={'active_desc':1,'orders_desc':2,'amount_desc':3}.get(sort_mode,3)
  trade_rows=sorted(rows,key=lambda r:(r[sort_index],r[0]),reverse=True)
  ranked=[]
  for i,r in enumerate(trade_rows,1):
   org=(r[0].split(' / ',2)+['',''])[:3]
   ranked.append((f'TOP {i}' if i<=3 else str(i),*org,r[1],r[2],r[3]))
  trade_total=totals[0] if totals else ('全省',0,0,0)
  if request.args.get('export')=='1':
   b=io.BytesIO();pd.DataFrame(ranked,columns=['排名','市分公司','区县','网点','活跃商户','交易笔数','交易金额（万元）']).to_excel(b,index=False);b.seek(0)
   return send_file(b,download_name='交易数据统计.xlsx',as_attachment=True)
  return page('''<h2>交易数据统计</h2><p>{{note}}</p><form><input type="hidden" name="view" value="trade"><label>开始<input type="date" name="start" value="{{value}}" required></label><label>结束<input type="date" name="end" value="{{end}}" required></label>{% for k,n in [('city','市分公司'),('county','区县'),('branch','网点')] %}<label>{{n}}<select id="{{k}}" name="{{k}}"></select></label>{% endfor %}<script>
 const choices={{choices|tojson}}, selected={{filters|tojson}}, ids=['city','county','branch'];
 function refresh(from){for(let i=from;i<3;i++){let el=document.getElementById(ids[i]),old=from===0?selected[i]:'';let opts=[...new Set(choices.filter(r=>ids.slice(0,i).every((k,j)=>!document.getElementById(k).value||r[j]===document.getElementById(k).value)).map(r=>r[i]).filter(Boolean))].sort();el.replaceChildren(new Option('全部',''),...opts.map(x=>new Option(x,x)));el.value=opts.includes(old)?old:'';}}
 ids.forEach((k,i)=>document.getElementById(k).addEventListener('change',()=>refresh(i+1)));refresh(0);
 </script><button>查询</button><button name="export" value="1">Excel导出</button></form><div class="cards"><div class="card">活跃商户<h2>{{'{:,}'.format(trade_total[1])}}</h2></div><div class="card">交易笔数<h2>{{'{:,}'.format(trade_total[2])}}</h2></div><div class="card">交易金额（万元）<h2>{{'{:,.2f}'.format(trade_total[3])}}</h2></div></div><div class="scroll"><table><tr><th>排名</th><th>市分公司</th><th>区县</th><th>网点</th><th>活跃商户</th><th>交易笔数</th><th>交易金额（万元）</th></tr>{% for r in ranked %}<tr>{% for v in r %}<td>{{('{:,.2f}'.format(v) if v is float else '{:,}'.format(v) if v is integer else v)}}</td>{% endfor %}</tr>{% endfor %}</table></div>''',period=period,value=value,end=end,level=level,note=note,ranked=ranked,trade_total=trade_total,choices=choices,filters=filters)
 if view=='terminal':
  if request.args.get('export')=='1':
   detail_rows=[]
   detail_sql="""SELECT t.serial,t.mid,coalesce(m.name,''),
       coalesce(nullif(t.installed,''),nullif(a.installed,''),''),
       coalesce(mm.city,''),coalesce(mm.county,''),coalesce(mm.branch,'')
       FROM terminal_ns30 t
       LEFT JOIN ns30_terminal_asset a ON a.serial=t.serial
       LEFT JOIN merchant m ON m.mid=t.mid
       LEFT JOIN merchant_mapping mm ON mm.mid=t.mid"""
   seen_serials=set()
   for raw_serial,mid,name,bind_dt,org_city,org_county,org_branch in c.execute(detail_sql):
    bind_dt=str(bind_dt or '')[:10]
    if not bind_dt or bind_dt>end: continue
    org=(org_city,org_county,org_branch)
    if not any(org): org=('归属待补充','','')
    if any(v and v!=org[i] for i,v in enumerate(filters)): continue
    if not org_allowed(org,permissions(db).get('inventory',{}).get('scopes',[])): continue
    for serial in ns30_serials(raw_serial):
     if serial in seen_serials: continue
     seen_serials.add(serial)
     detail_rows.append((serial,mid or '',name,org[0],org[1],org[2],bind_dt,'是' if value<=bind_dt<=end else '否'))
   detail_rows.sort(key=lambda row:(row[6],row[0]),reverse=True)
   columns=['机身号','商户号','商户名称','市分公司','区县','网点','绑定日期','是否本期新增']
   b=io.BytesIO();pd.DataFrame(detail_rows,columns=columns).to_excel(b,index=False);b.seek(0)
   return send_file(b,download_name='NS30终端明细.xlsx',as_attachment=True)
  terminal_total=totals[0][1] if totals else 0
  terminal_new=totals[0][2] if totals else 0
  return page('''<h2>NS30终端统计</h2><p>按商户入网日期统计；读取商户信息表全部机身号，仅统计 NS30 开头设备；同一商户多台设备逐台计入。</p><form><input type="hidden" name="view" value="terminal"><label>开始<input type="date" name="start" value="{{value}}"></label><label>结束<input type="date" name="end" value="{{end}}"></label><label>市分公司<select name="city"><option value="">全部</option>{% for x in choices|map(attribute=0)|select|unique|list %}<option value="{{x}}" {% if filters[0]==x %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><label>区县<select name="county"><option value="">全部</option>{% for x in choices|map(attribute=1)|select|unique|list %}<option value="{{x}}" {% if filters[1]==x %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><label>网点<select name="branch"><option value="">全部</option>{% for x in choices|map(attribute=2)|select|unique|list %}<option value="{{x}}" {% if filters[2]==x %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><button>查询</button><button name="export" value="1">Excel导出</button></form><div class="cards"><div class="card">NS30<h2>{{terminal_total}}</h2></div><div class="card">新增NS30<h2>{{terminal_new}}</h2></div></div><div class="scroll"><table><tr><th>市分公司</th><th>区县</th><th>网点</th><th>NS30</th><th>新增NS30</th></tr>{% for r in terminal_rows %}<tr>{% for v in r %}<td>{{v or '—'}}</td>{% endfor %}</tr>{% endfor %}</table></div>''',value=value,end=end,choices=choices,filters=filters,terminal_rows=terminal_rows,terminal_total=terminal_total,terminal_new=terminal_new)
 if view=='profit':
  profit_rows=[]
  for r in rows:
   org=tuple((r[0].split(' / ',2)+['',''])[:3])
   profit_rows.append((*org,r[1],round(profit_amount.get(org,0)/1000000,2)))
  sort_mode=request.args.get('sort','profit_desc')
  profit_rows.sort(key=lambda row: row[4] if sort_mode=='trade_desc' else row[3], reverse=True)
  profit_rows=[(f'TOP {i}' if i<=3 else str(i),*row) for i,row in enumerate(profit_rows,1)]
  profit_total=totals[0][1] if totals else 0
  trade_total=round(sum(profit_amount.values())/1000000,2)
  if request.args.get('export')=='1':
   b=io.BytesIO();pd.DataFrame(profit_rows,columns=['排名','市分公司','区县','网点','总分润金额（元）','交易金额（万元）']).to_excel(b,index=False);b.seek(0)
   return send_file(b,download_name='商户分润统计.xlsx',as_attachment=True)
  return page('''<h2>商户分润统计</h2><p>按日统计，默认开始和结束日期为北京时间 T-1；分润明细不按订单号去重，按商户号归属的市分公司、区县、网点统计，总分润按元、交易金额按刷卡金额（万元）汇总到网点。</p><form id="profit-filter"><input type="hidden" name="view" value="profit"><label>开始<input type="date" name="start" value="{{value}}" required></label><label>结束<input type="date" name="end" value="{{end}}" required></label>{% for k,n in [('city','市分公司'),('county','区县'),('branch','网点')] %}<label>{{n}}<select id="{{k}}" name="{{k}}"></select></label>{% endfor %}<script>
 const choices={{choices|tojson}}, selected={{filters|tojson}}, ids=['city','county','branch'];
 function refresh(from){for(let i=from;i<3;i++){let el=document.getElementById(ids[i]),old=from===0?selected[i]:'';let opts=[...new Set(choices.filter(r=>ids.slice(0,i).every((k,j)=>!document.getElementById(k).value||r[j]===document.getElementById(k).value)).map(r=>r[i]).filter(Boolean))].sort();el.replaceChildren(new Option('全部',''),...opts.map(x=>new Option(x,x)));el.value=opts.includes(old)?old:'';}}
 ids.forEach((k,i)=>document.getElementById(k).addEventListener('change',()=>refresh(i+1)));refresh(0);</script><button>查询</button><button name="export" value="1">Excel导出</button></form><div class="cards"><div class="card">总分润（元）<h2>{{'{:,.0f}'.format(profit_total) if profit_total==(profit_total|int) else '{:,.2f}'.format(profit_total)}}</h2></div><div class="card">交易金额（万元）<h2>{{'{:,.0f}'.format(trade_total) if trade_total==(trade_total|int) else '{:,.2f}'.format(trade_total)}}</h2></div></div><div class="scroll"><table><tr><th>排名</th><th>市分公司</th><th>区县</th><th>网点</th><th>总分润金额（元）</th><th>交易金额（万元）</th></tr>{% for r in profit_rows %}<tr>{% for v in r %}<td>{{('{:,.2f}'.format(v) if v is float else v) if v is not none and v!='' else '—'}}</td>{% endfor %}</tr>{% endfor %}</table></div>''',period=period,value=value,end=end,title='商户分润统计',view=view,profit_rows=profit_rows,profit_total=profit_total,trade_total=trade_total,choices=choices,filters=filters)
 if view=='qr':
  if request.args.get('export')=='1':
   b=io.BytesIO();pd.DataFrame(rows,columns=heads).to_excel(b,index=False);b.seek(0);return send_file(b,download_name=title+'.xlsx',as_attachment=True)
  return page('''<h2>{{title}}</h2><p>{{note}}</p><form><input type="hidden" name="view" value="qr">{% for k,n in [('city','市公司'),('county','区县'),('branch','网点')] %}<label>{{n}}<select id="{{k}}" name="{{k}}"></select></label>{% endfor %}<script>
 const choices={{choices|tojson}}, selected={{filters|tojson}}, ids=['city','county','branch'];
 function refresh(from){for(let i=from;i<3;i++){let el=document.getElementById(ids[i]),old=from===0?selected[i]:'';let opts=[...new Set(choices.filter(r=>ids.slice(0,i).every((k,j)=>!document.getElementById(k).value||r[j]===document.getElementById(k).value)).map(r=>r[i]).filter(Boolean))].sort();el.replaceChildren(new Option('全部',''),...opts.map(x=>new Option(x,x)));el.value=opts.includes(old)?old:'';}}
 ids.forEach((k,i)=>document.getElementById(k).addEventListener('change',()=>refresh(i+1)));refresh(0);
 </script><button>查询</button><a href="/dashboard?view=qr">重置</a><button name="export" value="1">Excel导出</button></form><div class="cards">{% if totals %}{% for h in heads[1:] %}<div class="card">{{h}}<h2>{{'{:,}'.format(totals[0][loop.index])}}</h2></div>{% endfor %}{% endif %}</div><div class="scroll"><table><tr>{% for h in heads %}<th>{{h}}</th>{% endfor %}</tr>{% for r in rows %}<tr>{% for v in r %}<td>{{v if v is not none and v!='' else '—'}}</td>{% endfor %}</tr>{% endfor %}</table></div>''',title=title,note=note,heads=heads,rows=rows,totals=totals,choices=choices,filters=filters)
 if request.args.get('export')=='1':
  b=io.BytesIO();pd.DataFrame(rows,columns=heads).to_excel(b,index=False);b.seek(0);return send_file(b,download_name=title+'.xlsx',as_attachment=True)
 return page('''<h2>{{title}}</h2><p>{{note}}</p><form><input type="hidden" name="view" value="{{view}}"><label>统计粒度<select name="period" id="period">{% for k,n in ([('day','日')] if view in ('all','terminal') else [('day','日'),('month','月'),('year','年')]) %}<option value="{{k}}" {% if period==k %}selected{% endif %}>{{n}}</option>{% endfor %}</select></label><label>开始<input id="start" name="start" value="{{value}}" required></label><label>结束<input id="end" name="end" value="{{end}}" required></label><select name="level">{% for n in ['全省','市公司','区县','网点','商户'] %}<option value="{{loop.index0}}" {% if level==loop.index0 %}selected{% endif %}>{{n}}</option>{% endfor %}</select>{% for k,n in [('city','市公司'),('county','区县'),('branch','网点')] %}<label>{{n}}<select id="{{k}}" name="{{k}}"></select></label>{% endfor %}<script>
 const choices={{choices|tojson}}, selected={{filters|tojson}}, ids=['city','county','branch'];
function refresh(from){for(let i=from;i<3;i++){let el=document.getElementById(ids[i]);let old=from===0?selected[i]:'';let opts=[...new Set(choices.filter(r=>ids.slice(0,i).every((k,j)=>!document.getElementById(k).value||r[j]===document.getElementById(k).value)).map(r=>r[i]).filter(Boolean))].sort();el.replaceChildren(new Option('全部',''),...opts.map(x=>new Option(x,x)));el.value=opts.includes(old)?old:'';}}
ids.forEach((k,i)=>document.getElementById(k).addEventListener('change',()=>refresh(i+1)));refresh(0);
let prev={{period|tojson}};function dates(){let mode=document.getElementById('period').value;for(let id of ['start','end']){let el=document.getElementById(id),v=el.value;el.type='text';if(mode!==prev){v=mode==='year'?v.slice(0,4):mode==='month'?(v.length===4?v+'-01':v.slice(0,7)):(v.length===4?v+'-01-01':v.length===7?v+'-01':v);}el.type=mode==='day'?'date':mode==='month'?'month':'number';if(mode==='year'){el.min=1900;el.max=9999;el.step=1;}else{el.removeAttribute('min');el.removeAttribute('max');el.removeAttribute('step');}el.value=v;}prev=mode;}document.getElementById('period').addEventListener('change',dates);dates();</script><button>查询</button><button name="export" value="1">Excel导出</button></form><p>历史汇总月份优先使用汇总；手续费缺失显示—。历史存量为现有记录按日期回推，非历史状态快照。</p><div class="cards">{% if totals %}{% for h in heads[1:] %}<div class="card">{{h}}<h2 style="display:flex;align-items:center;gap:12px"><span>{% set v=totals[0][loop.index] %}{{('{:,.0f}'.format(v) if v is float and v==(v|int) else '{:,.2f}'.format(v) if v is float else '{:,}'.format(v) if v is integer else v) if v is not none else '—'}}</span>{% if view=='merchant' and loop.index==1 %}<a href="{{merchant_sort_links['merchant_desc']}}" title="按商户数降序" aria-label="按商户数降序" style="display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;border-radius:50%;margin:0;text-decoration:none;background:{{'#08734e' if merchant_sort=='merchant_desc' else '#d9eee4'}};color:{{'#fff' if merchant_sort=='merchant_desc' else '#08734e'}}"><svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2v11M4.5 9.5 8 13l3.5-3.5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></a>{% elif view=='merchant' and loop.index==2 %}<a href="{{merchant_sort_links['new_desc']}}" title="按新增商户降序" aria-label="按新增商户降序" style="display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;border-radius:50%;margin:0;text-decoration:none;background:{{'#08734e' if merchant_sort=='new_desc' else '#d9eee4'}};color:{{'#fff' if merchant_sort=='new_desc' else '#08734e'}}"><svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2v11M4.5 9.5 8 13l3.5-3.5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></a>{% endif %}</h2></div>{% endfor %}{% endif %}{% if view=='all' %}<div class="card">当日分润<h2>{{'{:,.0f}'.format(daily_profit) if daily_profit==(daily_profit|int) else '{:,.2f}'.format(daily_profit)}}</h2><small>统计日期：{{value}} 至 {{end}}</small></div>{% endif %}</div>{% if view=='merchant' %}<p class="muted">当前按{{'新增商户' if merchant_sort=='new_desc' else '商户数'}}降序</p>{% endif %}<div class="scroll"><table><tr>{% for h in heads %}<th>{{h}}</th>{% endfor %}</tr>{% for r in rows %}<tr>{% for v in r %}<td>{{('{:,.2f}'.format(v) if v is float else '{:,}'.format(v) if v is integer else v) if v is not none else '—'}}</td>{% endfor %}</tr>{% endfor %}</table></div>''',period=period,value=value,end=end,level=level,heads=heads,title=title,note=note,view=view,rows=rows,totals=totals,choices=choices,filters=filters,daily_profit=daily_profit,merchant_sort=merchant_sort,merchant_sort_links=merchant_sort_links)
@app.route('/unmatched',methods=['GET','POST'])
def unmatched():
 with db() as c:
  # 数据校验：已有完整归属的商户仅在提交匹配时清理，GET 页面保持只读。
  if request.method=='POST':
   c.execute("""DELETE FROM merchant_unmatched
       WHERE mid IN (SELECT mm.mid FROM merchant_mapping mm
                     WHERE coalesce(mm.city,'')<>'' AND coalesce(mm.county,'')<>'' AND coalesce(mm.branch,'' )<>'')""")
   mid=request.form['mid']; a=tuple(request.form[k].strip() for k in ['city','county','branch'])
   if not all(a):abort(400)
   c.execute('insert or replace into merchant_mapping values(?,?,?,?,?)',(mid,*a,'人工确认'));c.execute('insert into merchant_mapping_log values(?,?,?,?,?)',(mid,*a,datetime.now().isoformat()));c.execute('delete from merchant_unmatched where mid=?',(mid,))
  excluded_branches={str(x[0] or '').strip() for x in c.execute("SELECT branch FROM organization_mapping WHERE city LIKE '%宁波%'")}
  rows=[r for r in c.execute('select * from merchant_unmatched').fetchall() if str(r['manager'] or '').strip() not in excluded_branches]; issues=c.execute('select kind,count(*) from data_issue group by kind').fetchall()
 return page('''<h2>人工匹配</h2><p><a href="/inventory?action=ns30_unbound">机身号匹配</a>：按机身号补录商户关联；<a href="/inventory?action=adjust">库存调整</a>：处理库存盘点差异。</p><h2>待匹配商户</h2>{% for r in rows %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="mid" value="{{r[0]}}">{{r[0]}} {{r[1]}}<input name="city" placeholder="市公司" required><input name="county" placeholder="区县" required><input name="branch" placeholder="网点" required><button>确认归属</button></form>{% endfor %}<h2>数据异常</h2>{% for r in issues %}<p>{{r[0]}}：{{r[1]}}</p>{% endfor %}''',rows=rows,issues=issues)
def _inventory_header_key(value):
    return re.sub(r'[\s\ufeff_\-（）()【】\[\]：:]+','',str(value or '')).casefold()

def _inventory_header_matches(field, value):
    key=_inventory_header_key(value)
    aliases={
        'serial':('机身号','机身设备号','序列号','sn号','sn','serial','serialnumber'),
        'model':('设备型号','机具型号','型号','设备类型','model'),
        'city':('市分公司','市公司','市级公司','地市','city','分公司'),
        'county':('区县','县区','县区名称','county','县市区'),
        'branch':('网点','支局','营业所','branch'),
    }
    if any(_inventory_header_key(alias) in key for alias in aliases[field]):
        return True
    return False

def import_inventory_file(connection, upload, operator='管理员'):
    if not upload or not upload.filename:
        raise InventoryError('请选择库存管理表文件')
    raw=upload.read(); ext=Path(upload.filename).suffix.lower()
    if ext not in ('.xlsx','.xls','.csv'):
        raise InventoryError('仅支持 .xlsx、.xls 或 .csv 文件')
    if ext=='.csv':
        try: frame=pd.read_csv(io.BytesIO(raw),dtype=str,keep_default_na=False)
        except UnicodeDecodeError: frame=pd.read_csv(io.BytesIO(raw),dtype=str,keep_default_na=False,encoding='gb18030')
    else:
        frame=pd.read_excel(io.BytesIO(raw),dtype=str,keep_default_na=False)
    frame.columns=[str(col).strip() for col in frame.columns]
    aliases={
        'serial':('机身号','机身设备号','机身设备号（SN）','序列号','SN号','SN'),
        'model':('设备型号','机具型号','型号','设备类型'),
        'city':('市分公司','市分公司名称','市公司','市公司名称','地市','地市分公司','city','分公司'),
        'county':('区县','区县名称','县区','county','县市区'),
        'branch':('网点','网点名称','支局','营业所','branch'),
    }
    selected={field:next((name for name in frame.columns if _inventory_header_matches(field,name)),None) for field in aliases}
    missing=[field for field,name in selected.items() if not name]
    if missing: raise InventoryError('库存管理表缺少字段：'+'、'.join(missing)+'；已读取表头：'+'、'.join(map(str,frame.columns)))
    groups={}
    for idx,row in frame.iterrows():
        values={field:str(row[name]).strip() for field,name in selected.items()}
        if not any(values.values()): continue
        if not values['serial'] or not values['model'] or not values['city']:
            raise InventoryError(f'第 {idx+2} 行缺少必填字段，至少需要机身号、设备型号、市分公司；区县或网点为空时按上级仓登记')
        groups.setdefault((values['city'],values['county'],values['branch'],values['model']),[]).append(values['serial'].upper())
    if not groups: raise InventoryError('库存管理表没有可导入的数据')
    total=0
    for (city,county,branch,model),serials in groups.items():
        level='branch' if branch else 'county' if county else 'city'
        key=warehouse_for(connection,level,city,county,branch)
        total += import_serials(connection,serials,key,operator,model)
    return total

def expand_scope_to_fully_selected_parents(connection, scopes):
    """Include county/city aggregate rows only when all mapped descendants are authorized."""
    scopes={tuple((list(item)+['','',''])[:3]) for item in (scopes or [])}
    if not scopes:
        return []
    def covers(org):
        return any(all(not wanted or wanted==actual for wanted,actual in zip(scope,org)) for scope in scopes)
    rows=[tuple(r) for r in connection.execute("SELECT DISTINCT city,county,branch FROM organization_mapping WHERE coalesce(city,'')<>''")]
    county_branches={}; city_counties={}
    for city,county,branch in rows:
        city,county,branch=city or '',county or '',branch or ''
        if not city or not county: continue
        city_counties.setdefault(city,set()).add(county)
        if branch: county_branches.setdefault((city,county),set()).add((city,county,branch))
        else: county_branches.setdefault((city,county),set())
    covered_counties=set()
    for (city,county),branches in county_branches.items():
        if covers((city,county,'')) or (branches and all(covers(path) for path in branches)):
            covered_counties.add((city,county))
            if not covers((city,county,'')):
                scopes.add((city,county,''))
    for city,counties in city_counties.items():
        if counties and all((city,county) in covered_counties for county in counties) and not covers((city,'','')):
            scopes.add((city,'',''))
    return sorted(scopes)

@app.route('/inventory', methods=['GET','POST'])
def inventory():
    msg=''; error=''
    action=request.args.get('action','overview')
    if request.method=='GET' and action=='import':
        return redirect('/upload#inventory-upload')
    with db() as c:
        if request.method=='POST':
            action=request.form.get('action','overview')
            operator=session.get('username','管理员')
            if session.get('role')!='total_admin' and action in ('import','transfer','activate','adjust','bind_ns30'):
                abort(403)
            c.execute('SAVEPOINT inventory_action')
            try:
                if action=='import':
                    upload=request.files.get('file')
                    if not upload or not upload.filename:
                        raise InventoryError('请选择库存管理表文件')
                    raw=upload.read(); ext=Path(upload.filename).suffix.lower()
                    if ext not in ('.xlsx','.xls','.csv'):
                        raise InventoryError('仅支持 .xlsx、.xls 或 .csv 文件')
                    if ext=='.csv':
                        try: frame=pd.read_csv(io.BytesIO(raw),dtype=str,keep_default_na=False)
                        except UnicodeDecodeError: frame=pd.read_csv(io.BytesIO(raw),dtype=str,keep_default_na=False,encoding='gb18030')
                    else:
                        frame=pd.read_excel(io.BytesIO(raw),dtype=str,keep_default_na=False)
                    frame.columns=[str(col).strip() for col in frame.columns]
                    aliases={
                        'serial':('机身号','机身设备号','机身设备号（SN）','序列号'),
                        'model':('设备型号','机具型号','型号'),
                        'city':('市分公司','市分公司名称','市公司','市公司名称','地市','city','分公司'),
                        'county':('区县','区县名称','县区','county','县市区'),
                        'branch':('网点','网点名称','支局','营业所','branch'),
                    }
                    selected={field:next((name for name in frame.columns if _inventory_header_matches(field,name)),None) for field in aliases}
                    missing=[field for field,name in selected.items() if not name]
                    if missing: raise InventoryError('库存管理表缺少字段：'+'、'.join(missing)+'；已读取表头：'+'、'.join(map(str,frame.columns)))
                    groups={}
                    for idx,row in frame.iterrows():
                        values={field:str(row[name]).strip() for field,name in selected.items()}
                        if not any(values.values()): continue
                        if not values['serial'] or not values['model'] or not values['city']:
                            raise InventoryError(f'第 {idx+2} 行缺少必填字段，至少需要机身号、设备型号、市分公司；区县或网点为空时按上级仓登记')
                        groups.setdefault((values['city'],values['county'],values['branch'],values['model']),[]).append(values['serial'].upper())
                    if not groups: raise InventoryError('库存管理表没有可导入的数据')
                    total=0
                    for (city,county,branch,model),serials in groups.items():
                        level='branch' if branch else 'county' if county else 'city'
                        key=warehouse_for(c,level,city,county,branch)
                        total += import_serials(c,serials,key,operator,model)
                    msg=f'库存管理表导入成功：{total} 台设备。'
                elif action=='transfer':
                    n=transfer_serials(c,request.form.get('serials','').splitlines(),request.form.get('source',''),request.form.get('target',''),operator)
                    msg=f'成功调拨 {n} 台设备。'
                elif action=='activate':
                    activate_terminal(c,request.form.get('serial',''),request.form.get('city','').strip(),request.form.get('county','').strip(),request.form.get('branch','').strip(),operator)
                    msg='终端启用登记成功，已按实际网点自动划拨并扣减一台。'
                elif action=='adjust':
                    key=request.form.get('warehouse','')
                    target_qty=int(request.form.get('target_qty','-1'))
                    serials=request.form.get('serials','').splitlines()
                    before,after,delta=adjust_target(c,key,target_qty,serials,request.form.get('reason','盘点差异'),operator)
                    msg=f'库存调整成功：{before} → {after} 台。'
                elif action=='bind_ns30':
                    serial=request.form.get('serial','').strip().upper()
                    mid=request.form.get('mid','').strip()
                    if not serial.startswith('NS30'): raise InventoryError('机身号必须是 NS30 型号')
                    if not valid_merchant_id(mid): raise InventoryError('商户号必须是 12-18 位数字')
                    asset=c.execute("SELECT model FROM ns30_terminal_asset WHERE serial=?",(serial,)).fetchone()
                    if not asset or str(asset['model'] or '').upper()!='NS30': raise InventoryError('库存中不存在该 NS30 机身号')
                    c.execute("CREATE TABLE IF NOT EXISTS ns30_manual_binding(serial TEXT PRIMARY KEY,mid TEXT NOT NULL,operator TEXT,updated_at TEXT NOT NULL)")
                    stamp=datetime.now().isoformat(timespec='seconds')
                    c.execute('INSERT OR REPLACE INTO ns30_manual_binding(serial,mid,operator,updated_at) VALUES(?,?,?,?)',(serial,mid,operator,stamp))
                    c.execute('INSERT OR REPLACE INTO terminal_ns30(serial,mid,installed) VALUES(?,?,COALESCE((SELECT installed FROM terminal_ns30 WHERE serial=?),?))',(serial,mid,serial,stamp[:10]))
                    mapped=c.execute('SELECT city,county,branch FROM merchant_mapping WHERE mid=?',(mid,)).fetchone()
                    if mapped:
                        c.execute('UPDATE ns30_terminal_asset SET merchant_mid=?,city=?,county=?,branch=?,updated_at=? WHERE serial=?',(mid,mapped['city'],mapped['county'],mapped['branch'],stamp,serial))
                    else:
                        c.execute('UPDATE ns30_terminal_asset SET merchant_mid=?,updated_at=? WHERE serial=?',(mid,stamp,serial))
                    msg=f'已手工配置：商户 {mid} ↔ 机身号 {serial}。'
                    action='ns30_unbound'
                c.execute('RELEASE SAVEPOINT inventory_action')
            except (InventoryError,ValueError,sqlite3.IntegrityError) as e:
                c.execute('ROLLBACK TO SAVEPOINT inventory_action')
                c.execute('RELEASE SAVEPOINT inventory_action')
                error=str(e)
        # Relations are rebuilt on startup and after uploads/actions. Avoid
        # rescanning thousands of source rows on every read-only page view.
        if request.method == 'POST':
            sync_merchant_info_ns30(c)
            sync_inventory_relations(c)
        inventory_scope=expand_scope_to_fully_selected_parents(c,permissions(db).get('inventory',{}).get('scopes',[]))
        warehouses=[w for w in c.execute("SELECT warehouse_key,level,name,city,county,branch FROM ns30_warehouse WHERE active=1 ORDER BY CASE level WHEN 'pool' THEN 0 WHEN 'city' THEN 1 WHEN 'county' THEN 2 ELSE 3 END,city,county,branch").fetchall() if org_allowed((w['city'],w['county'],w['branch']),inventory_scope)]
        # Reuse the exact organization names already maintained by merchant_mapping.
        org_rows=c.execute("SELECT DISTINCT city,county,branch FROM merchant_mapping WHERE coalesce(city,'')<>'' ORDER BY city,county,branch").fetchall()
        org_rows=[r for r in org_rows if org_allowed((r['city'],r['county'],r['branch']),inventory_scope)]
        cities=sorted({r['city'] for r in org_rows if r['city']})
        scope_f=request.args.get('scope','all').strip(); city_f=request.args.get('city','').strip(); county_f=request.args.get('county','').strip(); branch_f=request.args.get('branch','').strip()
        start_f=request.args.get('start','').strip(); end_f=request.args.get('end','').strip()
        if city_f and city_f not in cities: city_f=''
        counties=sorted({r['county'] for r in org_rows if r['county'] and (not city_f or r['city']==city_f)})
        branches=sorted({r['branch'] for r in org_rows if r['branch'] and (not city_f or r['city']==city_f) and (not county_f or r['county']==county_f)})
        if county_f and county_f not in counties: county_f=''
        if branch_f and branch_f not in branches: branch_f=''
        org_sql="(?='' OR city=?) AND (?='' OR county=?) AND (?='' OR branch=?)"
        org_args=(city_f,city_f,county_f,county_f,branch_f,branch_f)
        inv_scope_sql,inv_scope_args=scope_sql(inventory_scope,('city','county','branch'))
        org_sql += ' AND ('+inv_scope_sql+')'; org_args += tuple(inv_scope_args)
        model_sql="coalesce(nullif(category,''),'其他')"
        # 码牌、碰一碰的总库存以人工导入库存为准；仅存在于湘邮原始表的设备不计入库存看板。
        visible_sql="category IN ('NS30','碰一碰','码牌','邮政电子码') AND NOT (category IN ('码牌','碰一碰') AND source='湘邮数据（导入）')"
        models=[row[0] for row in c.execute('SELECT DISTINCT '+model_sql+' FROM ns30_terminal_asset WHERE '+org_sql+' ORDER BY 1',org_args)]
        model_f=request.args.get('model','').strip()
        asset_sql=org_sql+" AND "+visible_sql+" AND (?='' OR "+model_sql+"=?)"
        asset_args=org_args+(model_f,model_f)
        physical_asset_sql=asset_sql+" AND category<>'邮政电子码'"
        model_counts=c.execute('SELECT '+model_sql+' AS model,'
            "count(DISTINCT CASE WHEN status<>'returned' THEN CASE WHEN category='邮政电子码' THEN nullif(merchant_mid,'') ELSE serial END END) AS total_stock,"
            "count(DISTINCT CASE WHEN status='in_stock' AND coalesce(merchant_mid,'')='' AND coalesce(installed,'')='' THEN serial END) AS uninstalled,"
            "count(DISTINCT CASE WHEN status<>'returned' AND (coalesce(merchant_mid,'')<>'' OR coalesce(installed,'')<>'') AND source NOT LIKE '湘邮%' THEN CASE WHEN category='邮政电子码' THEN coalesce(nullif(merchant_mid,''),serial) ELSE serial END END) AS used "
            "FROM ns30_terminal_asset WHERE "+org_sql+" AND "+visible_sql+
            ' GROUP BY 1 ORDER BY 1',org_args).fetchall()
        stats={
          'assets':c.execute("SELECT count(*) FROM ns30_terminal_asset WHERE status<>'returned' AND "+physical_asset_sql,asset_args).fetchone()[0],
          'stock':(c.execute("SELECT count(*) FROM ns30_terminal_asset WHERE status='in_stock' AND warehouse_key='POSTAL_POOL' AND "+visible_sql+" AND category<>'邮政电子码' AND (?='' OR "+model_sql+"=?)",(model_f,model_f)).fetchone()[0] if scope_f=='province' and session.get('role')=='total_admin' else c.execute("SELECT count(*) FROM ns30_terminal_asset WHERE status='in_stock' AND "+physical_asset_sql,asset_args).fetchone()[0]),
          'active':c.execute("SELECT count(*) FROM ns30_terminal_asset WHERE status='active' AND "+physical_asset_sql,asset_args).fetchone()[0],
          'cancelled':c.execute("SELECT count(*) FROM ns30_terminal_asset WHERE status='returned' AND "+asset_sql,asset_args).fetchone()[0],
          'exceptions':c.execute("SELECT count(*) FROM ns30_terminal_asset WHERE status IN ('pending_review','lost','damaged') AND "+asset_sql,asset_args).fetchone()[0]
        }
        stats['uninstalled_stock']=c.execute("SELECT count(*) FROM ns30_terminal_asset WHERE status='in_stock' AND coalesce(merchant_mid,'')='' AND coalesce(installed,'')='' AND "+physical_asset_sql,asset_args).fetchone()[0]
        stats['installed_stock']=c.execute("SELECT count(*) FROM ns30_terminal_asset WHERE status<>'returned' AND (coalesce(merchant_mid,'')<>'' OR coalesce(installed,'')<>'') AND "+physical_asset_sql,asset_args).fetchone()[0]
        stats['postal_merchants']=c.execute("SELECT count(DISTINCT merchant_mid) FROM ns30_terminal_asset WHERE category='邮政电子码' AND status<>'returned' AND coalesce(merchant_mid,'')<>'' AND "+asset_sql,asset_args).fetchone()[0]
        stats['unallocated']=c.execute("SELECT count(*) FROM ns30_terminal_asset WHERE status='in_stock' AND warehouse_key IS NULL AND "+asset_sql,asset_args).fetchone()[0]
        date_sql="(?='' OR date(activated_at)>=date(?)) AND (?='' OR date(activated_at)<=date(?))"
        consumed=c.execute('SELECT count(*) FROM ns30_activation WHERE '+org_sql+' AND '+date_sql+
          " AND (?='' OR serial IN (SELECT serial FROM ns30_terminal_asset WHERE "+model_sql+'=?))',
          org_args+(start_f,start_f,end_f,end_f,model_f,model_f)).fetchone()[0]
        stats['consumed']=consumed
        # Inventory board location summary: group physical assets by city/county/branch.
        # Postal e-code is merchant-level accounting and is intentionally excluded here.
        loc_city="coalesce(nullif(a.city,''),nullif(w.city,''),'')"
        loc_county="coalesce(nullif(a.county,''),nullif(w.county,''),'')"
        loc_branch="coalesce(nullif(a.branch,''),nullif(w.branch,''),'')"
        loc_filter=f"(?='' OR {loc_city}=?) AND (?='' OR {loc_county}=?) AND (?='' OR {loc_branch}=?)"
        loc_scope_sql,loc_scope_args=scope_sql(inventory_scope,(loc_city,loc_county,loc_branch))
        loc_filter += ' AND ('+loc_scope_sql+')'
        location_args=(city_f,city_f,county_f,county_f,branch_f,branch_f,*loc_scope_args,model_f,model_f)
        location_rows=c.execute(
            "WITH base AS (SELECT "+loc_city+" AS city,"+loc_county+" AS county,"+loc_branch+" AS branch,"
            "a.serial,a.status,a.merchant_mid,a.installed FROM ns30_terminal_asset a "
            "LEFT JOIN ns30_warehouse w ON w.warehouse_key=a.warehouse_key WHERE "+
            visible_sql.replace('category','a.category').replace('source','a.source')+
            " AND a.category<>'邮政电子码' AND "+loc_filter+" AND (?='' OR "+model_sql.replace('category','a.category')+"=?) ), "
            "city_rollup AS (SELECT city,'' AS county,'' AS branch,"
            "count(DISTINCT CASE WHEN status<>'returned' THEN serial END) total_stock,"
            "count(DISTINCT CASE WHEN status='in_stock' AND coalesce(merchant_mid,'')='' AND coalesce(installed,'')='' THEN serial END) uninstalled,"
            "count(DISTINCT CASE WHEN status<>'returned' AND (coalesce(merchant_mid,'')<>'' OR coalesce(installed,'')<>'') THEN serial END) used "
            "FROM base WHERE city<>'' GROUP BY city), "
            "county_rollup AS (SELECT city,county,'' AS branch,"
            "count(DISTINCT CASE WHEN status<>'returned' THEN serial END),"
            "count(DISTINCT CASE WHEN status='in_stock' AND coalesce(merchant_mid,'')='' AND coalesce(installed,'')='' THEN serial END),"
            "count(DISTINCT CASE WHEN status<>'returned' AND (coalesce(merchant_mid,'')<>'' OR coalesce(installed,'')<>'') THEN serial END) "
            "FROM base WHERE city<>'' AND county<>'' GROUP BY city,county), "
            "branch_rollup AS (SELECT city,county,branch,"
            "count(DISTINCT CASE WHEN status<>'returned' THEN serial END) AS total_stock,"
            "count(DISTINCT CASE WHEN status='in_stock' AND coalesce(merchant_mid,'')='' AND coalesce(installed,'')='' THEN serial END) AS uninstalled,"
            "count(DISTINCT CASE WHEN status<>'returned' AND (coalesce(merchant_mid,'')<>'' OR coalesce(installed,'')<>'') THEN serial END) AS used "
            "FROM base WHERE city<>'' AND county<>'' AND branch<>'' GROUP BY city,county,branch) "
            "SELECT * FROM branch_rollup "
            "ORDER BY city, county, branch",
            location_args).fetchall()
        # Show descendants for city/county selections; branch selection shows only that branch.
        if branch_f:
            location_rows=[row for row in location_rows if row['branch']==branch_f]
        elif county_f:
            location_rows=[row for row in location_rows if row['county']==county_f]
        warehouse_rows=[(row,row['total_stock'],row['uninstalled'],row['used']) for row in location_rows]
        terminals=c.execute("SELECT serial,"+model_sql+",CASE status WHEN 'in_stock' THEN '在库' WHEN 'active' THEN '已启用' WHEN 'returned' THEN '注销机身号' WHEN 'damaged' THEN '已报损' WHEN 'lost' THEN '已丢失' WHEN 'pending_review' THEN '待核异常' ELSE status END,city,county,branch,installed,updated_at FROM ns30_terminal_asset WHERE (?='' OR serial LIKE ?) AND "+asset_sql+" ORDER BY updated_at DESC LIMIT 100",(request.args.get('q',''),'%'+request.args.get('q','%')+'%')+asset_args).fetchall()
        unbound_ns30=c.execute("""SELECT a.serial,a.status,a.source,a.updated_at,a.model,
                 coalesce(w.name, CASE WHEN a.warehouse_key IS NULL THEN '未分配库存' ELSE '库存仓' END) AS warehouse_name,
                 coalesce(a.city,'') AS city,coalesce(a.county,'') AS county,coalesce(a.branch,'') AS branch
          FROM ns30_terminal_asset a LEFT JOIN ns30_warehouse w ON w.warehouse_key=a.warehouse_key
          WHERE upper(a.model)='NS30' AND coalesce(a.merchant_mid,'')='' AND coalesce(a.installed,'')=''
            AND NOT EXISTS (SELECT 1 FROM terminal_ns30 t WHERE upper(t.serial)=upper(a.serial))
          ORDER BY a.updated_at DESC LIMIT 500""").fetchall()
        if action=='ns30_unbound' and request.args.get('export')=='1':
            rows=c.execute("""SELECT a.serial,
                 coalesce(w.name, CASE WHEN a.warehouse_key IS NULL THEN '未分配库存' ELSE '库存仓' END),
                 coalesce(a.city,''),coalesce(a.county,''),coalesce(a.branch,''),
                 CASE a.status WHEN 'returned' THEN '注销机身号' WHEN 'active' THEN '已启用' ELSE '在库' END,
                 coalesce(a.updated_at,'')
              FROM ns30_terminal_asset a LEFT JOIN ns30_warehouse w ON w.warehouse_key=a.warehouse_key
              WHERE upper(a.model)='NS30' AND coalesce(a.merchant_mid,'')='' AND coalesce(a.installed,'')=''
                AND NOT EXISTS (SELECT 1 FROM terminal_ns30 t WHERE upper(t.serial)=upper(a.serial))
              ORDER BY a.updated_at DESC""").fetchall()
            rows=[r for r in rows if org_allowed((r[2],r[3],r[4]),permissions(db).get('inventory',{}).get('scopes',[]))]
            b=io.BytesIO(); pd.DataFrame([tuple(r) for r in rows], columns=['机身号','所在库存','市分公司','区县','网点','状态','更新时间']).to_excel(b,index=False); b.seek(0)
            return send_file(b,download_name='NS30未绑定机身号.xlsx',as_attachment=True)
        if request.args.get('export')=='postal_codes':
            postal_scope_sql,postal_scope_args=scope_sql(permissions(db).get('inventory',{}).get('scopes',[]),('a.city','a.county','a.branch'))
            postal_sql="""SELECT a.merchant_mid,
                 group_concat(DISTINCT CASE WHEN a.category IN ('NS30','码牌','碰一碰') THEN a.serial END),
                 group_concat(DISTINCT CASE WHEN a.category NOT IN ('NS30','码牌','碰一碰') THEN a.serial END),
                 group_concat(DISTINCT CASE WHEN a.category IN ('NS30','码牌','碰一碰') THEN coalesce(a.model,'') END),
                 group_concat(DISTINCT CASE WHEN a.category NOT IN ('NS30','码牌','碰一碰') THEN coalesce(a.model,'') END),
                 group_concat(DISTINCT coalesce(a.city,'')),group_concat(DISTINCT coalesce(a.county,'')),
                 group_concat(DISTINCT coalesce(a.branch,''))
              FROM ns30_terminal_asset a
              WHERE a.category='邮政电子码' AND coalesce(a.merchant_mid,'')<>'' AND a.status<>'returned'
                AND ({scope})
              GROUP BY a.merchant_mid ORDER BY a.merchant_mid""".format(scope=postal_scope_sql)
            rows=c.execute(postal_sql,postal_scope_args).fetchall()
            b=io.BytesIO(); pd.DataFrame([tuple(r) for r in rows], columns=['嘉联商户号','有效机身号（NS30/码牌/碰一碰）','无效机身号（其他型号）','有效设备型号','无效设备型号','市分公司','区县','网点']).to_excel(b,index=False); b.seek(0)
            return send_file(b,download_name='邮政电子码人工核验.xlsx',as_attachment=True)
        if request.args.get('export')=='inventory_all':
            export_asset_sql=asset_sql.replace('city','a.city').replace('county','a.county').replace('branch','a.branch').replace('category','a.category').replace('source','a.source').replace('model','a.model')
            rows=c.execute("""SELECT a.serial,coalesce(a.category,''),coalesce(a.model,''),
                 CASE a.status WHEN 'in_stock' THEN '未安装' WHEN 'active' THEN '已安装' WHEN 'returned' THEN '注销' ELSE a.status END,
                 coalesce(a.merchant_mid,''),coalesce(w.name,'未分配库存'),coalesce(a.city,''),
                 coalesce(a.county,''),coalesce(a.branch,''),coalesce(a.source,''),
                 coalesce(a.installed,''),coalesce(a.updated_at,'')
              FROM ns30_terminal_asset a LEFT JOIN ns30_warehouse w ON w.warehouse_key=a.warehouse_key
              WHERE """+export_asset_sql+" ORDER BY a.category,a.serial",asset_args).fetchall()
            b=io.BytesIO(); pd.DataFrame([tuple(r) for r in rows], columns=['机身号','库存分类','设备型号','状态','嘉联商户号','所在库存','市分公司','区县','网点','数据来源','安装时间','更新时间']).to_excel(b,index=False); b.seek(0)
            return send_file(b,download_name='全部库存明细.xlsx',as_attachment=True)
        flows=c.execute('SELECT serial,event_type,from_warehouse,to_warehouse,reason,operator,stamp FROM ns30_inventory_flow ORDER BY id DESC LIMIT 100').fetchall()
    return page('''
    <h2>库存管理</h2><p>库存来源：湘邮数据（导入）、嘉联合伙人后台数据（手工获取）、库存管理表。系统先分别保存三类来源，再按唯一机身号、型号和机构归属生成库存资产；库存管理表按市分公司、区县和网点登记设备。</p>
    {% if msg %}<p style="color:green">{{msg}}</p>{% endif %}{% if error %}<p style="color:#b42318">操作未完成：{{error}}</p>{% endif %}
    <div class="cards">{% for label,val in [('总库存',stats.assets),('未安装库存',stats.uninstalled_stock),('已安装库存',stats.installed_stock),('邮政电子码数量',stats.postal_merchants)] %}<div class="card">{{label}}<h2>{{val}}</h2>台</div>{% endfor %}</div>
    <section class="inventory-tools"><h3>库存看板筛选</h3><form method="get" action="/inventory" class="inventory-filters"><input type="hidden" name="action" value="overview"><label>设备分类 <select name="model"><option value="">全部分类</option>{% for model in models %}<option {% if model_f==model %}selected{% endif %}>{{model}}</option>{% endfor %}</select></label><label>地市 <select name="city"><option value="">全部地市</option>{% for x in cities %}<option value="{{x}}" {% if city_f==x %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><label>区县 <select name="county"><option value="">全部区县</option>{% for x in counties %}<option value="{{x}}" {% if county_f==x %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><label>网点 <select name="branch"><option value="">全部网点</option>{% for x in branches %}<option value="{{x}}" {% if branch_f==x %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label><button>查询库存</button><a href="/inventory">重置</a></form><div class="inventory-tabs"><a href="/inventory">库存总数</a><a href="/inventory?action=activate">终端启用</a><a href="/inventory?action=terminals">机身号查询</a><a href="/inventory?action=ns30_unbound">NS30未绑定</a></div></section>
    {% if action=='import' %}<h3>库存管理表（导入库存机身号）</h3><p class="muted">导入表需包含：机身号、设备型号、市分公司、区县、网点；每行一台设备，系统按网点自动入库。</p><form method="post" enctype="multipart/form-data"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="import"><p><input type="file" name="file" accept=".xlsx,.xls,.csv" required></p><button>导入并登记库存</button></form>
    {% elif action=='transfer' %}<h3>库存调拨</h3><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="transfer"><p>调出仓 <select name="source">{% for w in warehouses %}<option value="{{w.warehouse_key}}">{{w.name}}（{{w.city}}/{{w.county}}/{{w.branch}}）</option>{% endfor %}</select></p><p>调入仓 <select name="target">{% for w in warehouses %}{% if w.level!='pool' %}<option value="{{w.warehouse_key}}">{{w.name}}（{{w.city}}/{{w.county}}/{{w.branch}}）</option>{% endif %}{% endfor %}</select></p><p>机身号（每行一台）<br><textarea name="serials" rows="7" cols="55" required></textarea></p><button>提交调拨</button></form>
    {% elif action=='activate' %}<h3>终端启用登记</h3><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="activate"><p>机身号 <input name="serial" required></p><p>实际加机地市 <input name="city" required></p><p>区县 <input name="county" required></p><p>网点 <input name="branch" required></p><button>登记启用并自动划拨扣减</button></form><small>若设备在区县仓或地市仓，系统先划拨至实际网点，再完成启用扣减；重复启用会被拒绝。</small>
    {% elif action=='adjust' %}<h3>手工调整仓库库存总数</h3><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="adjust"><p>调整仓库 <select name="warehouse">{% for w in warehouses %}{% if w.level!='pool' %}<option value="{{w.warehouse_key}}">{{w.name}}（{{w.city}}/{{w.county}}/{{w.branch}}）</option>{% endif %}{% endfor %}</select></p><p>调整后库存总数 <input type="number" min="0" name="target_qty" required></p><p>调整原因 <select name="reason"><option>盘点差异</option><option>设备报损</option><option>设备丢失</option><option>设备退回</option><option>其他</option><option>设备转仓</option></select></p><p>对应机身号（每行一台，数量必须等于调整差额）<br><textarea name="serials" rows="7" cols="55"></textarea></p><button>校验并保存调整</button></form><small>减少库存只能选择该仓未启用机身号；增加库存只能选择邮政总库存待分配池中的设备；设备转仓必须使用调拨功能。校验失败整笔回滚。</small>
    {% elif action=='terminals' %}<h3>终端机身号档案</h3><form><input type="hidden" name="action" value="terminals"><input type="hidden" name="model" value="{{model_f}}"><input name="q" placeholder="机身号搜索" value="{{request.args.get('q','')}}"><button>查询</button></form><table><tr><th>机身号</th><th>机具型号</th><th>状态</th><th>地市</th><th>区县</th><th>网点</th><th>装机时间</th><th>更新时间</th></tr>{% for r in terminals %}<tr>{% for v in r %}<td>{{v or '—'}}</td>{% endfor %}</tr>{% endfor %}</table>
    {% elif action=='flows' %}<h3>库存流水</h3><table><tr><th>机身号</th><th>类型</th><th>来源仓</th><th>目标仓</th><th>原因</th><th>操作人</th><th>时间</th></tr>{% for r in flows %}<tr>{% for v in r %}<td>{{v or '—'}}</td>{% endfor %}</tr>{% endfor %}</table>
    {% else %}<h3>分型号库存</h3><table><tr><th>机具型号</th><th>总库存</th><th>未安装库存</th><th>已使用库存</th></tr>{% for row in model_counts %}<tr><td>{{row.model}}</td><td>{{row.total_stock or 0}}</td><td>{{row.uninstalled or 0}}</td><td>{{row.used or 0}}</td></tr>{% else %}<tr><td colspan="4">暂无终端记录</td></tr>{% endfor %}</table><h3>市、区县、网点库存</h3><table><tr><th>市分公司</th><th>区县</th><th>网点</th><th>总库存</th><th>未安装库存</th><th>已使用库存</th></tr>{% for w,total,uninstalled,used in warehouse_rows %}<tr><td>{{w.city or '—'}}</td><td>{{w.county or '—'}}</td><td>{{w.branch or '—'}}</td><td>{{total}}</td><td>{{uninstalled}}</td><td>{{used}}</td></tr>{% else %}<tr><td colspan="6">暂无库存记录</td></tr>{% endfor %}</table><p><small>按网点汇总全部下属库存；总库存、未安装、已使用均不包含邮政电子码。</small></p>{% endif %}
    ''',action=action,msg=msg,error=error,stats=stats,models=models,model_f=model_f,model_counts=model_counts,warehouses=warehouses,warehouse_rows=warehouse_rows,terminals=terminals,flows=flows,unbound_ns30=unbound_ns30,cities=cities,counties=counties,branches=branches,city_f=city_f,county_f=county_f,branch_f=branch_f,start_f=start_f,end_f=end_f)


@app.route('/sync', methods=['GET', 'POST'])
def merchant_sync():
 if request.method == 'POST':
  return redirect('/upload', code=307)
 return redirect('/upload')


def upload_page(msg):
 from sync_worker import adapter_configured
 manual_run=current_status()
 with closing(db()) as c:
  uploads = {r['kind']: r for r in c.execute(
   'SELECT kind,count(*) AS batches,max(stamp) AS latest FROM uploads GROUP BY kind')}
  inventory = c.execute(
   "SELECT count(*) AS assets,max(a.updated_at) AS latest FROM ns30_terminal_asset a LEFT JOIN ns30_warehouse w ON w.warehouse_key=a.warehouse_key WHERE coalesce(nullif(a.city,''),nullif(w.city,''),'') NOT LIKE '%宁波%'").fetchone()
  source_counts = {r['source']: r['count'] for r in c.execute(
   "SELECT coalesce(a.source,'未标记') AS source,count(*) AS count FROM ns30_terminal_asset a LEFT JOIN ns30_warehouse w ON w.warehouse_key=a.warehouse_key WHERE coalesce(nullif(a.city,''),nullif(w.city,''),'') NOT LIKE '%宁波%' GROUP BY a.source")}
  rows = c.execute("""SELECT b.period,b.listed,b.cursor,b.error,b.attempts,
       count(t.mid) AS total, count(CASE WHEN t.status='done' THEN 1 END) AS done,
       count(CASE WHEN t.status='failed' THEN 1 END) AS failed
       FROM jl_batch b LEFT JOIN jl_task t ON t.period=b.period
       GROUP BY b.period
       ORDER BY CASE WHEN b.period='full' THEN 1 ELSE 0 END ASC, date(b.period) DESC""").fetchall()
  # 页面只显示最近 10 个日期批次；全量批次不作为可操作的采集批次展示。
  dated = [row for row in rows if row['period'] != 'full'][:10]
  rows = [dict(row, progress=(round(row['done'] * 100 / row['total']) if row['total'] else 0))
          for row in dated]
  details = c.execute("""SELECT count(*) AS total,
       count(nullif(trim(manager),'')) AS managers,
       count(CASE WHEN serials NOT IN ('','[]') THEN 1 END) AS serials
       FROM jl_merchant""").fetchone()
 types = {i: name for i, name in enumerate(T)}
 types.update({2:'分润明细表',4:'湘邮数据（导入）',5:'湘邮数据表'})
 return page("""<h2>数据上传中心</h2>
 <p role="status">{{msg}}</p>
 <section id="merchant-sync">
 <h3>商户信息表自动获取</h3>
 <p>按商户日期分批采集，失败后可在对应日期行重新采集。每日北京时间 03:00 处理 T-1；列表分页从已保存的断点续传。</p>
 <p>自动获取完成后会同步写入“商户信息”页面；页面批次记录最多保留最近10个商户日期，历史原始上传数据仍可在上传记录中追溯。</p>
 <p class="muted">支持存量导入；商户号需为 12-18 位纯数字且按商户号去重；兼容“银行客户经理名称”和“归属营业所(银行客户经理)”字段。缺少归属网点或机身号的记录仅保留在上传记录，不进入商户信息页面；同一商户多个机身号并行保留。</p>
 <p>嘉联授权会话：<strong>
 {% if not configured %}未配置授权连接器
 {% elif waiting_auth %}等待授权或重新登录
 {% else %}已配置连接器，授权状态由同步任务检查{% endif %}</strong></p>
 <p>已暂存商户详情 {{details.total}} 户，含客户经理 {{details.managers}} 户，含机身号 {{details.serials}} 户。</p>
 <div class="scroll"><table id="merchant-batch-table"><caption>商户同步批次记录（最多保留最近10个商户日期）</caption>
 <tr><th>商户日期</th><th>列表分页进度</th><th>已发现</th><th>详情已暂存</th><th>数据处理进度</th><th>失败</th><th>待处理</th><th>操作</th></tr>
 {% for row in rows %}<tr><td>{{'首次全量' if row.period=='full' else row.period}}</td>
 <td>{{'已读完' if row.listed else '已保存断点' if row.cursor is not none else '待开始'}}
 {% if row.error %}<br>{{row.error}}{% if row.error == '列表读取失败' %}<br><span class="muted">此前未记录具体原因，请重新排队后查看详细原因</span>{% endif %}{% endif %}</td>
 <td>{{row.total}}</td><td>{{row.done}}</td><td><progress value="{{row.progress}}" max="100"></progress> {{row.progress}}%</td><td>{{row.failed}}</td><td>{{row.total-row.done-row.failed}}</td>
 <td>{% if row.failed or row.error or row.attempts %}
 <form method="post" action="/upload">
 <input type="hidden" name="csrf" value="{{session.csrf}}">
 <input type="hidden" name="action" value="retry_sync">
 <input type="hidden" name="period" value="{{row.period}}"><button>重新排队</button></form>
 {% endif %}</td></tr>
 {% else %}<tr><td colspan="8">暂无同步批次</td></tr>{% endfor %}</table></div>
 </section>
 <h3>库存来源数据上传</h3>
 <p class="muted">三类库存来源分别保存、分别校验，再按唯一机身号生成库存资产。</p>
 <div class="cards" id="inventory-sources">
 <section class="card" id="xiangyou-upload"><h4>1. 湘邮数据导入</h4><p>统一使用下方“湘邮数据表”入口，保留最新导入路径。</p><a href="#file-upload-5">进入湘邮数据导入</a></section>
 <section class="card" id="jialian-fetch"><h4>2. 嘉联合伙人后台数据（手工获取）</h4><p>已登记 {{source_counts.get('嘉联合伙人后台数据（手工获取）',0)}} 台</p><p class="muted">筛选：已下拨｜合伙人手机号 13216718111a｜机具状态</p><form method="post" action="/upload"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="manual_jialian_sync"><button type="submit">手工更新</button></form><p class="muted">复用专用 Chrome 会话，登录失效时提示人工登录。</p><div id="manual-inventory-status" data-status="{{manual_run.status if manual_run else 'none'}}"><strong>最近更新状态：</strong><span id="manual-status-summary">{% if manual_run %}{{'进行中' if manual_run.status in ('queued','running') else '已完成' if manual_run.status=='completed' else '失败' if manual_run.status=='failed' else manual_run.status}}{% if manual_run.stage %} · {{manual_run.stage}}{% endif %}{% if manual_run.record_count is not none %} · {{manual_run.record_count}} 台{% endif %}{% if manual_run.finished_at %} · {{manual_run.finished_at}}{% elif manual_run.updated_at %} · {{manual_run.updated_at}}{% endif %}{% if manual_run.error %} · {{manual_run.error}}{% endif %}{% else %}尚无状态记录{% endif %}</span> <button type="button" id="manual-status-refresh">查询状态</button>{% if manual_run.note %}<small>{{manual_run.note}}</small>{% endif %}</div></section><script>(function(){const box=document.getElementById('manual-inventory-status'),label=document.getElementById('manual-status-summary'),button=document.getElementById('manual-status-refresh');if(!box)return;let timer=null;async function refresh(){try{const r=await fetch('/inventory/manual-sync/status',{cache:'no-store'});const d=await r.json();const s=d.status||'none';box.dataset.status=s;const title=s==='queued'||s==='running'?'进行中':s==='completed'?'已完成':s==='failed'?'失败':'尚无记录';label.textContent=title+(d.stage?' · '+d.stage:'')+(d.record_count!==undefined?' · '+d.record_count+' 台':'')+(d.finished_at?' · '+d.finished_at:d.updated_at?' · '+d.updated_at:'')+(d.error?' · '+d.error:'')+(d.note?' · '+d.note:'');if(s==='queued'||s==='running')timer=setTimeout(refresh,3000);}catch(e){label.textContent='状态查询失败，请稍后重试';}}button.addEventListener('click',()=>{if(timer)clearTimeout(timer);refresh();});if(box.dataset.status==='queued'||box.dataset.status==='running')timer=setTimeout(refresh,3000);})();</script>
 <section class="card" id="inventory-upload"><h4>3. 库存管理表（导入库存机身号）</h4><p>已登记 {{inventory.assets}} 台{% if inventory.latest %}，最近更新 {{inventory.latest}}{% endif %}</p><p class="muted">文件需包含：机身号、设备型号、市分公司、区县、网点；每行一台设备。</p><form method="post" action="/upload" enctype="multipart/form-data"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="inventory_import"><input type="file" name="file" accept=".xlsx,.xls,.csv" required><button>导入并登记库存</button></form></section>
 </div>
 <h3>文件上传</h3>
 <p><small>每次读取第一个工作表，首行为表头。相同文件按哈希去重，不自动合并重叠业务记录。</small></p>
 <div class="cards">
 {% for kind in (0,1,2,5,3) %}
 {% set record = uploads.get(kind) %}
 <section class="card" id="file-upload-{{kind}}"><h4>{{types[kind]}}</h4>
 <p>{% if record %}{{record.batches}} 批次，最近上传 {{record.latest}}{% else %}暂无上传记录{% endif %}</p>
 <p class="muted">{{'自动获取见上方' if kind == 0 else '自动获取未接入'}}</p>
 <form method="post" action="/upload" enctype="multipart/form-data">
 <input type="hidden" name="csrf" value="{{session.csrf}}">
 <input type="hidden" name="kind" value="{{kind}}">
 <input type="file" name="file" aria-label="{{types[kind]}}文件" accept=".xlsx,.xls,.csv" required>
 <button>上传并保存</button></form></section>
 {% endfor %}
 </div>
 <p><a href="/upload/history">查看上传记录</a></p>
 """, msg=msg, rows=rows, details=details, uploads=uploads, inventory=inventory, source_counts=source_counts, types=types,
 configured=adapter_configured(),
 waiting_auth=any(row['error'] in ('等待授权会话', '需要登录') for row in rows), manual_run=manual_run)


register_h5(app, db, account_scope)
register_business_analysis(app, db, page)

def main():
 initialize()
 init_users(db)
 app.secret_key = read_secret()
 with db() as c:
  if not c.execute("select 1 from config where k='password'").fetchone():
   while True:
    p=getpass.getpass('Set access password (12+ characters): ')
    if len(p)>=12: break
   c.execute('insert into config values (?,?)',('password',generate_password_hash(p)))
 print('PostalData build:',BUILD_VERSION,flush=True)
 print('Health: http://127.0.0.1:8080/health',flush=True)
 serve(app,host='0.0.0.0',port=8080)


def read_secret():
 with db() as c:
  return c.execute("SELECT v FROM config WHERE k='secret'").fetchone()[0]


if __name__ == '__main__':
 with process_lock('web'):
  main()







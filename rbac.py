from werkzeug.security import generate_password_hash, check_password_hash
from flask import request, session, abort, redirect
from datetime import datetime
from zoneinfo import ZoneInfo
import secrets, sqlite3
from urllib.parse import quote

def init_users(db):
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS app_user(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, account_type TEXT NOT NULL, role TEXT NOT NULL, city TEXT NOT NULL DEFAULT '', county TEXT NOT NULL DEFAULT '', branch TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1, created_by TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)""")
        if 'external_id' not in {r[1] for r in c.execute('PRAGMA table_info(app_user)')}: c.execute("ALTER TABLE app_user ADD COLUMN external_id TEXT NOT NULL DEFAULT ''")
        c.execute("CREATE TABLE IF NOT EXISTS app_user_permission(username TEXT NOT NULL,module TEXT NOT NULL,can_view INTEGER NOT NULL DEFAULT 0,can_amount INTEGER NOT NULL DEFAULT 0,scopes_json TEXT NOT NULL DEFAULT '[]',updated_by TEXT NOT NULL DEFAULT '',updated_at TEXT NOT NULL,PRIMARY KEY(username,module))")
        legacy=c.execute("SELECT v FROM config WHERE k='password'").fetchone()
        if legacy:
            c.execute("INSERT OR IGNORE INTO app_user(username,password_hash,account_type,role,created_at) VALUES('admin',?,'total','total_admin',?)",(legacy[0],datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds')))

def scope(): return {k:session.get(k,'') or '' for k in ('city','county','branch')}
def in_scope(city,county,branch):
    s=scope(); return (not s['city'] or city==s['city']) and (not s['county'] or county==s['county']) and (not s['branch'] or branch==s['branch'])
def login_user(db, username, password):
    with db() as c:
        u=c.execute('SELECT * FROM app_user WHERE username=? AND enabled=1',(username,)).fetchone()
        if 'external_id' not in {r[1] for r in c.execute('PRAGMA table_info(app_user)')}: c.execute("ALTER TABLE app_user ADD COLUMN external_id TEXT NOT NULL DEFAULT ''")
        c.execute("CREATE TABLE IF NOT EXISTS app_user_permission(username TEXT NOT NULL,module TEXT NOT NULL,can_view INTEGER NOT NULL DEFAULT 0,can_amount INTEGER NOT NULL DEFAULT 0,scopes_json TEXT NOT NULL DEFAULT '[]',updated_by TEXT NOT NULL DEFAULT '',updated_at TEXT NOT NULL,PRIMARY KEY(username,module))")
        legacy=c.execute("SELECT v FROM config WHERE k='password'").fetchone()
    if u and check_password_hash(u['password_hash'],password):
        return {k:u[k] for k in ('username','account_type','role','city','county','branch')}
    if username in ('admin','总账号') and legacy and check_password_hash(legacy[0],password):
        return dict(username='admin',account_type='total',role='total_admin',city='',county='',branch='')
    return None

def guard(db):
    if request.endpoint not in ('login','health','static') and not session.get('auth'):
        return redirect('/login?next='+quote(request.full_path,safe=''))
    if request.method=='POST' and request.endpoint!='login' and request.form.get('csrf')!=session.get('csrf'):
        abort(403)
    if not session.get('auth') or session.get('role')=='total_admin': return None
    endpoint=request.endpoint or ''
    module=None
    if endpoint=='merchants' or endpoint in ('export_invalid_merchants','import_invalid_merchants'): module='merchants'
    elif endpoint=='inventory' or endpoint=='manual_inventory_sync_status': module='inventory'
    elif endpoint=='dashboard':
        view=request.args.get('view','all')
        if view=='trade': module='trade'
        elif view=='profit': module='profit'
        elif view in ('terminal','qr'): module='inventory'
        elif view=='merchant': module='merchants'
        elif view=='all':
            if not permissions(db).get('inventory',{}).get('view'): abort(403)
            if not permissions(db).get('trade',{}).get('view'): abort(403)
            if not permissions(db).get('profit',{}).get('view'): abort(403)
            if not permissions(db).get('merchants',{}).get('view'): abort(403)
    elif endpoint=='business_analysis':
        if not any(permissions(db).get(m,{}).get('view') for m in ('inventory','trade','profit','merchants')): abort(403)
    elif endpoint=='h5_dashboard':
        # H5 combines independent modules; allow the page when at least one is
        # authorized and let the dashboard hide/filter each module separately.
        if not any(permissions(db).get(m,{}).get('view') for m in ('inventory','trade','profit')):
            abort(403)
    if module and not permissions(db).get(module,{}).get('view'): abort(403)
    return None

def make_session(identity):
    session.clear(); session.update(identity); session['auth']=True; session['csrf']=secrets.token_hex(24)

MODULES=('inventory','profit','trade','merchants')
LABELS={'inventory':'库存','profit':'分润','trade':'交易','merchants':'商户数'}
def permissions(db, username=None):
    username=username or session.get('username','')
    if session.get('role')=='total_admin' and username==session.get('username',''):
        return {m:{'view':True,'amount':True,'scopes':[]} for m in MODULES}
    import json
    with db() as c: rows=c.execute('SELECT module,can_view,can_amount,scopes_json FROM app_user_permission WHERE username=?',(username,)).fetchall()
    out={m:{'view':False,'amount':False,'scopes':[]} for m in MODULES}
    for r in rows:
        if r['module'] in out: out[r['module']]={'view':bool(r['can_view']),'amount':bool(r['can_amount']),'scopes':json.loads(r['scopes_json'] or '[]')}
    return out
def allowed_orgs(db,module):
    p=permissions(db).get(module,{'view':False,'scopes':[]})
    if not p['view']: return []
    if session.get('role')=='total_admin' or not p['scopes']: return None
    return [tuple(x) for x in p['scopes']]
def org_allowed(org,scopes):
    vals=(list(org or ())+['','',''])[:3]
    if '宁波' in str(vals[0] or ''): return False
    if session.get('role')=='total_admin' or scopes is None:return True
    return any(all(not wanted or wanted==actual for wanted,actual in zip(scope,vals)) for scope in scopes)

def scope_sql(scopes, columns):
    if not columns: return '1=1', []
    city_guard=f"coalesce(cast(({columns[0]}) as text),'') NOT LIKE '%宁波%'"
    if session.get('role')=='total_admin' or scopes is None: return city_guard, []
    exact=[]; partial=[]
    for item in scopes:
        vals=(list(item)+['','',''])[:3]
        if not any(vals): return '1=1', []
        if all(vals): exact.append(tuple(vals))
        else:
            terms=[]; args=[]
            for col,val in zip(columns,vals):
                if val: terms.append(f'{col}=?'); args.append(val)
            partial.append((' AND '.join(terms) or '1=1',args))
    blocks=[]; params=[]
    # Keep SQL expression depth bounded for accounts with hundreds or thousands of exact sites.
    for offset in range(0,len(exact),250):
        chunk=exact[offset:offset+250]
        values=','.join(['('+','.join(['?']*len(columns))+')']*len(chunk))
        blocks.append('('+', '.join(columns)+') IN (VALUES '+values+')')
        params.extend(val for row in chunk for val in row)
    # Partial paths (city or county wildcards) also stay in small OR groups.
    for offset in range(0,len(partial),250):
        chunk=partial[offset:offset+250]
        blocks.append('('+' OR '.join('('+expr+')' for expr,_ in chunk)+')')
        for _,args in chunk: params.extend(args)
    scoped_sql=('('+' OR '.join(blocks)+')' if blocks else '0=1')
    return f'({city_guard}) AND ({scoped_sql})', params

def manage_users(db):
    role=session.get('role')
    if role not in ('total_admin','region_manager','county_manager'): abort(403)
    import json
    msg='目标账号密码已重置。' if request.args.get('notice')=='password-reset' else ''
    with db() as c:
        all_orgs=[tuple(r) for r in c.execute('SELECT DISTINCT city,county,branch FROM organization_mapping ORDER BY city,county,branch')]
        if role=='total_admin': orgs=[o for o in all_orgs if org_allowed(o,[])]
        else:
            parent_scopes=[]
            for perm in permissions(db).values(): parent_scopes.extend(perm.get('scopes',[]))
            orgs=[o for o in all_orgs if org_allowed(o,parent_scopes)
                  and o[0]==session.get('city')
                  and (role!='county_manager' or o[1]==session.get('county'))]
        def account_in_range(u):
            if u['username']==session.get('username'): return False
            if u['created_by']==session.get('username'): return True
            if role=='total_admin': return True
            loc=(u['city'] or '',u['county'] or '',u['branch'] or '')
            return (u['city']==session.get('city') and
                    (role!='county_manager' or u['county']==session.get('county')) and
                    any(all(not value or value==org[i] for i,value in enumerate(loc)) for org in orgs))
        if request.method=='POST':
            action=request.form.get('action','')
            uid=request.form.get('user_id',type=int); u=c.execute('SELECT * FROM app_user WHERE id=?',(uid,)).fetchone()
            if role!='total_admin' and (not u or not account_in_range(u)): abort(403)
            if action=='disable' and role=='total_admin' and u: c.execute('UPDATE app_user SET enabled=0 WHERE id=?',(uid,)); msg='账号已停用。'
            elif action=='reset_password' and u:
                password=request.form.get('new_password','')
                confirmation=request.form.get('confirm_password','')
                if len(password)<8 or len(password)>128:
                    msg='新密码长度须为 8 至 128 个字符。'
                elif password!=confirmation:
                    msg='两次输入的新密码不一致。'
                else:
                    c.execute('UPDATE app_user SET password_hash=? WHERE id=?',(generate_password_hash(password),uid))
                    return redirect('/users?notice=password-reset')
            elif u and request.form.get('action')=='save_permissions':
                pending=[]
                invalid_scope=False
                for m in MODULES:
                    view=int(request.form.get(m+'_view')=='1'); amount=int(request.form.get(m+'_amount')=='1') if m in ('trade','profit') else 0
                    selected=[]
                    for item in request.form.getlist(m+'_scope'):
                        try:selected.append(orgs[int(item)])
                        except (ValueError,IndexError):pass
                    if view and u['role']!='total_admin' and not selected:
                        msg=f'{LABELS[m]}已启用查看，但没有选择机构范围；授权未保存。请先选择机构，或关闭该模块的查看权限。'
                        invalid_scope=True
                        break
                    pending.append((m,view,amount,selected))
                if not invalid_scope:
                    c.execute('UPDATE app_user SET external_id=? WHERE id=?',(request.form.get('external_id','').strip()[:128],uid))
                    stamp=datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds')
                    for m,view,amount,selected in pending:
                        c.execute('INSERT INTO app_user_permission VALUES(?,?,?,?,?,?,?) ON CONFLICT(username,module) DO UPDATE SET can_view=excluded.can_view,can_amount=excluded.can_amount,scopes_json=excluded.scopes_json,updated_by=excluded.updated_by,updated_at=excluded.updated_at',(u['username'],m,view,amount,json.dumps(selected,ensure_ascii=False),session.get('username',''),stamp))
                    msg='授权已保存。'
        users=c.execute('SELECT id,username,account_type,city,county,branch,enabled,external_id,created_by FROM app_user ORDER BY id DESC').fetchall()
        if role!='total_admin': users=[u for u in users if account_in_range(u)]
        target=c.execute('SELECT * FROM app_user WHERE id=?',(request.args.get('edit',type=int),)).fetchone() if request.args.get('edit',type=int) else None
        reset_target=c.execute('SELECT * FROM app_user WHERE id=?',(request.args.get('reset',type=int),)).fetchone() if request.args.get('reset',type=int) else None
        if target and role!='total_admin' and not account_in_range(target): abort(403)
        if reset_target and role!='total_admin' and not account_in_range(reset_target): abort(403)
        current=permissions(db,target['username']) if target else {}
        for permission in current.values(): permission['scopes']=[tuple(x) for x in permission.get('scopes',[])]
    from flask import render_template_string
    template="""<h2>账号与独立授权</h2><p>{{msg}}</p><p><a href="/users/create">创建新账号</a></p><table><tr><th>账号</th><th>类型</th><th>机构</th><th>外部账号ID</th><th>状态</th><th>操作</th></tr>{% for u in users %}<tr><td>{{u.username}}</td><td>{{u.account_type}}</td><td>{{u.city}} / {{u.county}} / {{u.branch}}</td><td>{{u.external_id or '—'}}</td><td>{{'启用' if u.enabled else '停用'}}</td><td><a href="/users?edit={{u.id}}">配置权限</a> · <a href="/users?reset={{u.id}}">重置密码</a></td></tr>{% endfor %}</table>{% if reset_target %}<h3>重置 {{reset_target.username}} 的密码</h3><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="reset_password"><input type="hidden" name="user_id" value="{{reset_target.id}}"><label>新密码 <input type="password" name="new_password" minlength="8" maxlength="128" autocomplete="new-password" required></label> <label>确认新密码 <input type="password" name="confirm_password" minlength="8" maxlength="128" autocomplete="new-password" required></label> <button>确认重置</button></form>{% endif %}{% if target %}<h3>配置 {{target.username}}</h3><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="save_permissions"><input type="hidden" name="user_id" value="{{target.id}}"><label>外部账号 ID <input name="external_id" value="{{target.external_id or ''}}"></label>{% for m,label in labels.items() %}<fieldset><legend>{{label}}</legend><label><input type="checkbox" name="{{m}}_view" value="1" {% if current[m].view %}checked{% endif %}>可查看</label>{% if m in ('trade','profit') %}<label><input type="checkbox" name="{{m}}_amount" value="1" {% if current[m].amount %}checked{% endif %}>可查看金额</label>{% endif %}<details><summary>机构范围（普通账号未选择机构则无可见范围；总账号不受限）</summary><div class="org-tools"><input type="search" placeholder="搜索市分公司、区县或网点" data-org-search><button type="button" data-org-select>全选搜索结果</button><button type="button" data-org-clear>取消选择结果</button><span data-org-count></span></div>{% for i,o in indexed_orgs %}<label class="org-option" data-org-text="{{o[0]}} {{o[1]}} {{o[2]}}" style="display:block"><input type="checkbox" name="{{m}}_scope" value="{{i}}" {% if o in current[m].scopes %}checked{% endif %}>{{o[0]}} / {{o[1]}} / {{o[2]}}</label>{% endfor %}</details></fieldset>{% endfor %}<button>保存授权</button></form><script>
document.querySelectorAll('fieldset').forEach(function(box){
 const input=box.querySelector('[data-org-search]'), items=[...box.querySelectorAll('.org-option')], select=box.querySelector('[data-org-select]'), clear=box.querySelector('[data-org-clear]'), count=box.querySelector('[data-org-count]');
 function filtered(){const q=(input.value||'').trim().toLowerCase();const shown=items.filter(x=>x.dataset.orgText.toLowerCase().includes(q));items.forEach(x=>x.hidden=!shown.includes(x));count.textContent='匹配 '+shown.length+' 个机构';return shown;}
 input.addEventListener('input',filtered);select.addEventListener('click',()=>filtered().forEach(x=>x.querySelector('input').checked=true));clear.addEventListener('click',()=>filtered().forEach(x=>x.querySelector('input').checked=false));filtered();
});
</script>{% endif %}"""
    return render_template_string(template,msg=msg,users=users,target=target,reset_target=reset_target,orgs=orgs,indexed_orgs=list(enumerate(orgs)),cities=sorted({o[0] for o in orgs if o[0]}),counties=sorted({(o[0],o[1]) for o in orgs if o[0] and o[1]}),labels=LABELS,current=current,current_role=role)


def create_user_page(db):
    created=False
    role=session.get('role')
    if role not in ('total_admin','region_manager','county_manager'): abort(403)
    import json
    msg=''
    labels_types={'city':'市分公司账号','county':'区县账号','branch':'网点账号'}
    if role=='total_admin': type_options=[('city',labels_types['city']),('county',labels_types['county']),('branch',labels_types['branch'])]
    elif role=='region_manager': type_options=[('county',labels_types['county']),('branch',labels_types['branch'])]
    else: type_options=[('branch',labels_types['branch'])]
    with db() as c:
        all_orgs=[tuple(r) for r in c.execute('SELECT DISTINCT city,county,branch FROM organization_mapping ORDER BY city,county,branch')]
        if role=='total_admin': orgs=[o for o in all_orgs if org_allowed(o,[])]
        else:
            allowed_scopes=[]
            for perm in permissions(db).values(): allowed_scopes.extend(perm.get('scopes',[]))
            orgs=[o for o in all_orgs if org_allowed(o,allowed_scopes)
                  and (not session.get('city') or o[0]==session.get('city'))
                  and (role!='county_manager' or (not session.get('county') or o[1]==session.get('county')))]
        if request.method=='POST':
            name=request.form.get('new_username','').strip(); password=request.form.get('new_password',''); typ=request.form.get('new_type','')
            selected=[]
            if role=='total_admin' and typ=='city':
                wanted=set(request.form.getlist('new_city')); selected=[o for o in orgs if o[0] in wanted]
            elif typ=='county' and role in ('total_admin','region_manager'):
                wanted=set(request.form.getlist('new_county')); selected=[o for o in orgs if o[0]+'|'+o[1] in wanted]
            elif typ=='branch' and role in ('total_admin','region_manager','county_manager'):
                wanted=set(request.form.getlist('new_branch')); selected=[o for o in orgs if '|'.join(o) in wanted]
            if not name or len(name)>64 or len(password)<8: msg='账号名需为1至64位，初始密码至少8位。'
            elif typ not in {x[0] for x in type_options} or not selected: msg='请选择当前账号可管理的下级机构。'
            else:
                from werkzeug.security import generate_password_hash
                city,county,branch=selected[0]; child_role={'city':'region_manager','county':'county_manager','branch':'branch_user'}[typ]
                try:
                    stamp=datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds')
                    c.execute('INSERT INTO app_user(username,password_hash,account_type,role,city,county,branch,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(name,generate_password_hash(password),typ,child_role,city,county if typ!='city' else '',branch if typ=='branch' else '',session.get('username',''),stamp))
                    for module in MODULES:
                        c.execute('INSERT INTO app_user_permission(username,module,can_view,can_amount,scopes_json,updated_by,updated_at) VALUES(?,?,?,0,?,?,?)',(name,module,int(request.form.get('new_'+module)=='1'),json.dumps(selected,ensure_ascii=False),session.get('username',''),stamp))
                    msg='下级账号创建成功，机构范围已限制在当前账号可管理范围内。'; created=True
                except sqlite3.IntegrityError: msg='账号名已存在。'
    if created:
        from flask import redirect
        return redirect('/users')
    from flask import render_template_string
    template="""<h2>创建下级账号</h2><p>{{msg}}</p><p><a href="/dashboard">返回经营总览</a></p><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>登录账号 <input name="new_username" maxlength="64" required></label><label>初始密码 <input type="password" name="new_password" minlength="8" placeholder="至少8位" required></label><label>账号层级 <select name="new_type">{% for typ,label in type_options %}<option value="{{typ}}">{{label}}</option>{% endfor %}</select></label>{% if cities %}<fieldset><legend>市分公司</legend>{% for x in cities %}<label><input type="checkbox" name="new_city" value="{{x}}">{{x}}</label>{% endfor %}</fieldset>{% endif %}{% if counties %}<fieldset><legend>区县（可多选）</legend>{% for x in counties %}<label><input type="checkbox" name="new_county" value="{{x[0]}}|{{x[1]}}">{{x[0]}} / {{x[1]}}</label>{% endfor %}</fieldset>{% endif %}<fieldset><legend>网点（可多选）</legend><div class="create-check-list">{% for x in orgs %}<label><input type="checkbox" name="new_branch" value="{{x[0]}}|{{x[1]}}|{{x[2]}}">{{x[0]}} / {{x[1]}} / {{x[2]}}</label>{% endfor %}</div></fieldset><fieldset><legend>初始数据权限</legend>{% for m,label in labels.items() %}<label><input type="checkbox" name="new_{{m}}" value="1">{{label}}可查看</label>{% endfor %}</fieldset><button>创建账号并保存权限</button></form><style>.create-check-list{max-height:220px;overflow:auto;border:1px solid #ccd3d7;padding:8px;display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:4px 12px}.create-check-list label{display:flex;align-items:center;gap:6px}.create-check-list input{width:auto}</style>"""
    return render_template_string(template,msg=msg,orgs=orgs,cities=sorted({o[0] for o in orgs if o[0]}),counties=sorted({(o[0],o[1]) for o in orgs if o[0] and o[1]}),labels=LABELS,type_options=type_options)


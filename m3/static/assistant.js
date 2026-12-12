/* 同一个 Web Component 用于独立页与三个模块侧栏，数据和权限均由后端管理。 */
(() => {
  'use strict';
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const labels = {id:'记录 ID',room_id:'教室 ID',room_name:'教室',seat_id:'座位 ID',start:'开始时间',end:'结束时间',start_time:'开始时间',end_time:'结束时间',description:'描述',purpose:'用途',note:'说明',comment:'意见',reason:'原因',approved:'是否通过',rating:'评分',assignee_id:'维修人员 ID',name:'名称',state:'状态',status:'状态',available:'可用',area:'区域',outlet:'插座',label:'座位编号',active:'启用',opens:'开放小时',closes:'关闭小时'};
  const states = {pending:'等待确认',superseded:'已被新操作替代',cancelled:'已取消',expired:'已过期',executing:'执行中或结果待核实',succeeded:'已执行',failed:'执行失败',unknown:'结果待核实'};
  Object.assign(labels,{created:'创建时间',updated:'更新时间',due:'处理时限',escalated:'已超时升级',maintenance_start:'维修开始',repair_note:'维修记录',acceptance_note:'验收说明',review:'评价',history:'处理轨迹',action:'动作',text:'内容',detail:'说明',room:'教室',sources:'占用原因',items:'记录',total:'总数',offset:'起始位置',limit:'每页数量',applicant_name:'申请人',reject_reason:'驳回原因',sync_status:'同步状态',sync_last_error:'同步说明',expires_at:'截止时间',created_at:'创建时间',decided_at:'审批时间',message:'结果'});
  const businessStates={pending:'待派单',starting:'下架同步中',repairing:'维修中',awaiting_acceptance:'待验收',closing:'恢复同步中',closed:'已关闭',cancelled:'已取消',reserved:'待签到',checked_in:'已签到',completed:'已完成',violated:'未签到违约',PENDING_L1:'待一级审批',PENDING_L2:'待二级审批',APPROVED:'审批通过',REJECTED:'已驳回',CANCELLED:'已撤销',SUCCEEDED:'同步成功',PENDING:'等待处理',FAILED:'失败',RETRY:'等待重试'};
  labels.assignee_name='维修人员';
  const dataView = value => {
    if (Array.isArray(value)) return value.length ? value.map((row,i)=>`<section class="record"><div class="muted">记录 ${i+1}</div>${dataView(row)}</section>`).join('') : '<span class="muted">暂无记录</span>';
    if (value && typeof value === 'object') return `<dl>${Object.entries(value).filter(([k])=>!['reporter_id','applicant_id','user_id','version','sync_jobs'].includes(k)).map(([k,v])=>`<dt>${esc(labels[k]||k)}</dt><dd>${v&&typeof v==='object'?dataView(v):esc(v===true?'是':v===false?'否':['state','status','sync_status'].includes(k)?businessStates[v]||v:v??'—')}</dd>`).join('')}</dl>`;
    return esc(value);
  };
  class Assistant extends HTMLElement {
    constructor(){super();this.attachShadow({mode:'open'});this.cid=null;this.busy=false;this.user=null;this.sessionChanged=()=>{this.cid=null;this.user=null;if(!this.closed)this.open();};}
    async api(path, body){
      const r=await fetch('/api/assistant'+path,{method:body===undefined?'GET':'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},...(body===undefined?{}:{body:JSON.stringify(body)})});
      const d=await r.json();if(!r.ok){if(r.status===401){this.user=null;this.cid=null;this.login();}throw new Error(typeof d.detail==='string'?d.detail:'请求失败，请稍后再试');}return d;
    }
    connectedCallback(){this.full=this.hasAttribute('full');this.closed=!this.full;this.renderShell();document.addEventListener('qixue-session-changed',this.sessionChanged);if(this.full)this.open();}
    disconnectedCallback(){document.removeEventListener('qixue-session-changed',this.sessionChanged);}
    renderShell(){
      this.shadowRoot.innerHTML=`<link rel="stylesheet" href="/static/assistant.css"><button class="launch ${this.full?'hidden':''}" aria-label="打开智能助手">✦ 栖学助手</button><section class="frame ${this.full?'':'side'} ${this.closed?'hidden':''}" aria-label="智能助手"><header class="head"><div class="row"><div><div class="eyebrow">QIXUE / ASSISTANT</div><h1>把事情，交代清楚。</h1></div>${this.full?'<a href="/">返回服务台</a>':'<button data-close aria-label="关闭助手">关闭</button>'}</div><div class="muted" id="identity">栖学助手 · 查询直接执行，写操作由你确认</div></header><div id="workspace"></div></section>`;
      this.shadowRoot.querySelector('#workspace').style.cssText='display:flex;flex-direction:column;flex:1;min-height:0';
      this.shadowRoot.querySelector('.launch').onclick=()=>this.open();
      this.shadowRoot.querySelector('[data-close]')?.addEventListener('click',()=>this.close());
      this.shadowRoot.addEventListener('keydown',e=>{if(e.key==='Escape'&&!this.full)this.close();});
    }
    close(){this.closed=true;this.shadowRoot.querySelector('.frame').classList.add('hidden');this.shadowRoot.querySelector('.launch').focus();}
    async open(){
      this.closed=false;this.shadowRoot.querySelector('.frame').classList.remove('hidden');
      try{const r=await fetch('/api/auth/me',{credentials:'same-origin'});if(!r.ok)return this.login();const u=await r.json();if(this.user?.id!==u.id)this.cid=null;this.user=u;await this.workspace();}catch{this.login();}
    }
    login(){
      this.user=null;this.cid=null;this.shadowRoot.querySelector('#identity').textContent='请使用业务账号登录';
      this.shadowRoot.querySelector('#workspace').innerHTML=`<form class="login"><div class="eyebrow">WELCOME BACK</div><h2>使用业务账号登录</h2><p class="muted">助手沿用你的账号权限。</p><label>账号<input name="username" autocomplete="username" required></label><label>密码<input name="password" type="password" autocomplete="current-password" required></label><button class="primary">登录</button><p class="status" role="status"></p></form>`;
      this.shadowRoot.querySelector('form').onsubmit=async e=>{e.preventDefault();e.stopPropagation();const f=e.target;const button=f.querySelector('button');button.disabled=true;try{const r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(new FormData(f)))});const d=await r.json();if(!r.ok)throw new Error(d.detail||'登录失败');f.reset();await this.open();}catch(error){f.querySelector('.status').textContent=error.message;}finally{button.disabled=false;}};
    }
    async workspace(){
      this.shadowRoot.querySelector('#identity').textContent=`${this.user.display_name} · 查询直接执行，写操作由你确认`;
      const rows=await this.api('/conversations');if(!this.cid)this.cid=rows[0]?.id;
      this.shadowRoot.querySelector('#workspace').innerHTML=`<div class="toolbar"><select aria-label="历史会话">${rows.map(c=>`<option value="${esc(c.id)}" ${c.id===this.cid?'selected':''}>${esc(c.title)}</option>`).join('')}</select><button data-new>新对话</button>${!this.full?'<a href="/assistant" target="_blank" rel="noopener">独立页 ↗</a>':''}<button data-refresh aria-label="刷新会话">刷新</button></div><div class="messages" role="log" aria-live="polite"></div><div class="pending"></div><form class="composer"><label for="ask" class="muted">你想办理什么？</label><textarea id="ask" maxlength="4000" required placeholder="例如：查询我提交的教室申请"></textarea><div class="row"><span class="muted">不确定的信息，我会先问你。</span><button class="primary" ${this.busy?'disabled':''}>${this.busy?'处理中…':'发送 ↗'}</button></div><div class="status" role="status"></div></form>`;
      this.shadowRoot.querySelector('[data-new]').onclick=async()=>{if(this.busy)return;try{this.cid=(await this.api('/conversations',{})).id;await this.workspace();}catch(e){this.error(e);}};
      this.shadowRoot.querySelector('[data-refresh]').onclick=()=>{if(!this.busy)this.workspace().catch(e=>this.error(e));};
      this.shadowRoot.querySelector('select').onchange=async e=>{if(this.busy)return;this.cid=e.target.value;await this.workspace();};
      this.shadowRoot.querySelector('form').onsubmit=e=>{e.preventDefault();e.stopPropagation();this.send();};
      const messages=this.cid?await this.api('/conversations/'+this.cid):[];
      const log=this.shadowRoot.querySelector('.messages');
      log.innerHTML=messages.length?messages.map(m=>this.message(m)).join(''):`<div class="welcome"><div class="eyebrow">YOUR CAMPUS COMPANION</div><h2>从一句话，开始办理。</h2><p class="muted">查座位、办申请、跟进维修。每一步都使用你的真实权限。</p><div class="examples">${(this.user.role==='technician'?['查看分配给我的维修工单','我该如何提交完工记录？']:this.user.role.startsWith('approver')?['有哪些教室申请等待我审批？','查看我的站内通知']:['查询可使用的教室','查看我的报修进度','查看我的站内通知']).map(t=>`<button data-example="${esc(t)}">${esc(t)} ↗</button>`).join('')}</div></div>`;
      this.shadowRoot.querySelectorAll('[data-example]').forEach(b=>b.onclick=()=>{this.shadowRoot.querySelector('textarea').value=b.dataset.example;this.shadowRoot.querySelector('textarea').focus();});
      await this.pending();log.scrollTop=log.scrollHeight;
    }
    message(m){return `<article class="bubble ${m.role==='user'?'user':''}"><div class="author">${m.role==='user'?'你':'栖学助手'}</div><div class="text">${esc(m.text)}</div>${(m.cards||[]).filter(c=>c.kind==='result').map(c=>`<section class="card"><h2>${esc(c.title)}</h2><div class="data">${dataView(c.data)}</div><a href="${['/','/m1/','/m2/demo/'].includes(c.link)?c.link:'/'}" target="_blank" rel="noopener">打开业务页面 ↗</a></section>`).join('')}</article>`;}
    async pending(){
      const rows=await this.api('/intents');const wanted=new URLSearchParams(location.search).get('intent');
      const relevant=rows.filter(r=>r.state==='pending'||r.state==='executing'||r.state==='unknown'||r.id===wanted);
      const host=this.shadowRoot.querySelector('.pending');if(!host)return;
      host.innerHTML=relevant.map(r=>`<section class="card confirm"><div class="badge">${esc(states[r.state]||r.state)} · 有效期至 ${esc(r.expires.replace('T',' '))}（北京时间）</div><h2>${esc(r.title)}</h2><div class="data">${dataView({...r.preview,...r.arguments})}${r.result?dataView(r.result):''}</div>${r.state==='pending'?`<div class="actions"><button class="primary" data-confirm="${esc(r.id)}">确认提交</button><button data-cancel="${esc(r.id)}">取消</button></div>`:'<p class="muted">请查询实际业务记录，勿重复提交。</p>'}</section>`).join('');
      host.querySelectorAll('[data-confirm],[data-cancel]').forEach(b=>b.onclick=async()=>{const id=b.dataset.confirm||b.dataset.cancel;host.querySelectorAll('button').forEach(x=>x.disabled=true);try{const result=await this.api(`/intents/${id}/${b.dataset.confirm?'confirm':'cancel'}`,{});await this.workspace();if(result.state&&result.state!=='succeeded')this.error(new Error(result.result?.detail||states[result.state]));}catch(e){this.error(e);await this.pending();}});
    }
    error(e){const el=this.shadowRoot.querySelector('.status');if(el)el.textContent=e.message;}
    async send(){
      if(this.busy)return;const input=this.shadowRoot.querySelector('textarea');const message=input.value.trim();if(!message)return;
      this.busy=true;const button=this.shadowRoot.querySelector('.composer button');button.disabled=true;button.textContent='处理中…';
      let failure;
      try{if(!this.cid)this.cid=(await this.api('/conversations',{})).id;const detail={context:''};document.dispatchEvent(new CustomEvent('qixue-context-request',{detail}));const context=`页面：${location.pathname}；${detail.context||document.title}`.slice(0,300);await this.api(`/conversations/${this.cid}/messages`,{message,context});input.value='';}
      catch(e){failure=e;}finally{this.busy=false;button.disabled=false;button.textContent='发送 ↗';if(this.user){try{await this.workspace();if(failure){this.shadowRoot.querySelector('textarea').value=message;this.error(failure);}}catch(e){this.error(e);}}}
    }
  }
  customElements.define('qixue-assistant',Assistant);
  if(!document.querySelector('qixue-assistant'))document.body.append(document.createElement('qixue-assistant'));
})();

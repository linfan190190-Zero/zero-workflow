"use strict";
// Workspace and account refreshes share one registry, but clients change independently.
let desktopSeq=0, appliedBoxSeq=0;
function beginDesktopRead(){
 const seq=++desktopSeq, sources=D.clients?.slice()||[];
 return {
  response:request('desktop'),
  apply({box,clients,...environment},{workspace=false,switchedIndex}={}){
   if(seq>appliedBoxSeq){
    D.box=box;
    appliedBoxSeq=seq;
   }
   if(workspace){
    D.clients=clients.map((client,i)=>sources[i]===D.clients?.[i]?client:D.clients[i]);
   }else if(switchedIndex!==undefined&&sources[switchedIndex]===D.clients[switchedIndex]){
    D.clients[switchedIndex]=clients[switchedIndex];
   }
   return environment;
  }
 };
}
const accountUI=(()=>{
 let logoutEmail,cleanupTicket,activeTab=0,pending,watch=null,pendingOp=null,ipLoading=false;
 const quotaBusy=new Set(), lastAutoRefresh=new Map();

 // --- Data selectors ---
 const allAccounts=()=>D.box.clients[box]?.accounts||[];
 const realAccounts=()=>allAccounts().filter(r=>!r.legacy);
 const legacyAccounts=()=>allAccounts().filter(r=>r.legacy);
 const current=()=>realAccounts().find(r=>r.active)||{ref:'current',name:tr("本机默认账号"),active:true,mode:'default',legacy:false};
 const orderedReal=()=>{const cur=current();return [cur,...realAccounts().filter(r=>!r.active)]};
 const exact=i=>Number.isInteger(i)?orderedReal()[i]:null;
 const target=i=>orderedReal()[i]||current();
 const isCurrentRef=ref=>!ref||ref==='current'||ref===current().ref;
 const client=()=>D.clients[box];
 const select=r=>{pending={ref:r.ref,revision:D.box.revision}};
 const call=(op,extra={})=>post({action:'profile-'+op,client:box,confirm:true,...pending,...extra});

 // --- Shared formatting helpers ---
 const actions=html=>'<div class="flex wrap account-actions">'+html+'</div>';
 const footer=html=>'<div class="section">'+actions(html+btn('close',tr("取消")))+'</div>';
 const action=(op,i,label,style='secondary')=>btn('box-'+op+':'+i,label,'btn '+style);
 const identity=r=>r.active&&client().auth?.source==='environment'?'':r.active?(client().auth?.state==='in'&&client().auth?.email?client().auth.email:(r.email||'')):(r.email||'');
 const accountName=r=>r.mode==='default'&&r.name==='本机默认账号'?tr("本机默认账号"):r.name;
 const title=r=>safe(accountName(r)||identity(r));
 const newestQuota=(a,b)=>{
  const va=a?.available?a:null, vb=b?.available?b:null;
  if(!va)return vb;
  if(!vb)return va;
  return (Date.parse(va.fetched_at||'')||0)>=(Date.parse(vb.fetched_at||'')||0)?va:vb;
 };
 function accountQuota(r,c=client()){
  if(!r.active)return r.quota?.available?r.quota:null;
  if(c.auth?.state!=='in')return null;
  if(r.email&&c.auth.email&&r.email.toLowerCase()!==c.auth.email.toLowerCase())return c.quota||null;
  return newestQuota(r.quota,c.quota);
 }
 const isCurrentLow=()=>{
  const q=accountQuota(current());
  return Boolean(q?.available&&q.windows?.some(w=>(Number(w.used_pct)||0)>=90));
 };
 const isWatching=r=>!!(watch&&watch.client===box&&watch.ref===r.ref);
 const formatTime=iso=>{
  if(!iso)return '—';
  const d=new Date(iso);
  if(!Number.isFinite(+d))return '—';
  return d.toLocaleString(document.documentElement.lang,{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
 };

 // --- Explicit account state machine (single source of truth for UI buttons & labels) ---
 function accountState(r){
  if(r.archived)return 'archived';
  if(r.active){
   const s=client().auth?.state;
   return (s==='out'||s==='expired')?'active_need_login':'active_ready';
  }
  if(!r.switchable)return 'disabled';
  const hasEnv=Boolean(r.snapshot||r.verified||r.email||r.last);
  if(!hasEnv||['pending','out','expired'].includes(r.auth_state))return 'standby_need_login';
  return 'standby_ready';
 }

 // --- Login watcher ---
 function stopWatch(){
  if(!watch)return;
  watch.cancelled=true;
  clearTimeout(watch.timer);
  watch=null;
 }

 function startWatch(clientIdx,ref){
  stopWatch();
  const w={client:clientIdx,ref,timer:null,attempt:0,maxAttempts:15,cancelled:false,statusText:tr("等待官方登录完成…")};
  watch=w;
  if(view==='box')draw();
  const poll=async()=>{
   if(w.cancelled)return;
   w.attempt++;
   try{
    const res=await post({action:'profile-verify',client:w.client,ref:w.ref,revision:D.box.revision,confirm:true});
    if(w.cancelled)return;
    if(res.verified||res.state==='in'){
     stopWatch();
     await reload();
     await probeClient(w.client,true);
     refreshQuotas(w.client,'single',w.ref,false).catch(()=>{});
     note(res.email?tr("已确认登录（")+res.email+(english?')':'）'):tr("已确认登录状态"));
     return;
    }
    if(res.state==='mismatch'||res.state==='duplicate'||res.state==='missing'){
     stopWatch();
     await reload();
     note(systemText(res.message)||tr("请手动核对登录状态"));
     return;
    }
    w.statusText=tr("等待登录核验（")+w.attempt+'/'+w.maxAttempts+(english?')':'）');
   }catch(err){
    if(w.cancelled)return;
    if(String(err.message||'').includes('刷新')){
     await reload().catch(()=>{});
    }else{
     stopWatch();
     note(err.message);
     return;
    }
   }
   if(w.attempt>=w.maxAttempts){
    stopWatch();
    if(view==='box')draw();
    note(tr("暂未检测到登录完成，完成授权后可重新刷新状态"));
    return;
   }
   if(view==='box')draw();
   w.timer=setTimeout(poll,4500);
  };
  w.timer=setTimeout(poll,3000);
 }

 // --- Non-blocking quota refresh (single fast backend call, never freezes global UI) ---
 async function refreshQuotas(clientIdx=box,scope='all',ref='current',notify=true){
  if(quotaBusy.has(clientIdx))return;
  const source=D.clients[clientIdx];
  quotaBusy.add(clientIdx);
  lastAutoRefresh.set(clientIdx,Date.now());
  if(view==='box'&&box===clientIdx)draw();
  try{
   const res=await post({action:'profile-quota',client:clientIdx,scope,ref,force:true,confirm:true});
   if(source!==D.clients[clientIdx]){
    await reload();
    return;
   }
   const results=res.results||{};
   const activeAcct=(D.box?.clients?.[clientIdx]?.accounts||[]).find(r=>!r.legacy&&r.active);
   const liveQ=results[activeAcct?.ref]||results.current;
   if(liveQ?.available&&source?.auth?.state==='in')source.quota=liveQ;
   await reload();
   if(notify){
    const count=res.updated||0, cachedCount=res.cached_count||0;
    if(count&&cachedCount)note(tr("已更新实时额度，部分备用账号显示历史缓存"));
    else if(count)note(tr("已更新实时额度"));
    else if(cachedCount)note(tr("备用账号暂不支持后台实时查询，当前显示历史缓存"));
    else note(tr("暂未读取到新的额度数据，请确认账号已登录"));
   }
  }catch(err){
   if(notify)note(err.message);
  }finally{
   quotaBusy.delete(clientIdx);
   if(view==='box')draw();
  }
 }

 function maybeAutoRefreshQuota(clientIdx){
  if(quotaBusy.has(clientIdx)||!D.clients[clientIdx]?.cli)return;
  if(D.clients[clientIdx].auth?.state!=='in')return;
  const now=Date.now();
  if(now-(lastAutoRefresh.get(clientIdx)||0)<30000)return;
  const cur=(D.box?.clients?.[clientIdx]?.accounts||[]).find(r=>!r.legacy&&r.active);
  const q=accountQuota(cur||{active:true},D.clients[clientIdx]);
  const fetched=Date.parse(q?.fetched_at||'')||0;
  if(!q||now-fetched>120000){
   lastAutoRefresh.set(clientIdx,now);
   refreshQuotas(clientIdx,'all','current',false);
  }
 }

 // --- Views: Accounts tab ---
 function quotaBars(r){
  const q=accountQuota(r);
  if(!q||!q.available||!q.windows?.length)return '';
  const items=q.windows.map(w=>{
   const used=Number(w.used_pct)||0;
   const rem=Number.isFinite(Number(w.remaining_pct))?Number(w.remaining_pct):Math.max(0,100-used);
   const tone=quotaTone(used);
   const pctText=english?`${rem}% left`:`剩余 ${rem}%`;
   const reset=quotaReset(w.resets_at);
   return `<div class="quota-item ${tone}">`+
    `<div class="quota-meta"><span>${safe(quotaWindowLabel(w))}</span><b>${safe(pctText)}</b></div>`+
    `<div class="quota-bar"><i style="width:${Math.max(0,Math.min(100,rem))}%"></i></div>`+
    (reset?`<div class="quota-reset">${safe(reset)}</div>`:'')+
    `</div>`;
  }).join('');
  const isCached=Boolean(q.cached||q.live===false);
  let cacheNote='';
  if(isCached){
   const stamp=q.fetched_at?formatTime(q.fetched_at):'';
   const tail=q.stale_reason==='standby_cached'?tr("切入后实时刷新"):'';
   const parts=[tr("历史缓存"),stamp,tail].filter(Boolean).join(' · ');
   cacheNote=`<div class="quota-cache-note">${safe(parts)}</div>`;
  }
  return `<div class="quota-strip">${items}</div>${cacheNote}`;
 }

 function accountRow(r,i){
  const waiting=isWatching(r);
  const st=accountState(r);
  const q=accountQuota(r);
  const low=r.active&&q?.available&&q.windows?.some(w=>(Number(w.used_pct)||0)>=90);
  const stateLabel=st==='archived'?when(r.archived):waiting?watch.statusText:
   st==='active_ready'||st==='active_need_login'?'CLI · '+loginLabel(client()):
   st==='disabled'?systemText(r.status):
   st==='standby_need_login'?tr("待登录"):tr("独立环境已就绪");
  const email=identity(r);
  const legacyHint=r.mode==='private'||(!r.active&&current().mode==='private')
   ?tr("旧版独立 CLI 环境暂不支持整机切换，请保留原账号数据。"):'';
  const meta=[email&&email!==accountName(r)?email:'',stateLabel,legacyHint].filter(Boolean).join(' · ');

  const badges=[];
  if(r.active)badges.push('<span class="pill">'+tr("当前")+'</span>');
  if(q?.plan)badges.push('<span class="pill plan">'+safe(q.plan)+'</span>');
  if(low)badges.push('<span class="pill danger">'+tr("临近限额")+'</span>');
  if(r.ip_conflict?.length)badges.push('<span class="pill warn" title="'+safe(tr("与以下账号共用出口 IP：")+r.ip_conflict.join('、'))+'">'+tr("同 IP 提醒")+'</span>');

  let primary='';
  if(!waiting){
   if(st==='active_need_login'){
    if(client().cli)primary=action('login-row',i,tr("登录"),'primary');
    else if(client().desktop)primary=btn('launch:'+box,tr("打开"),'btn primary');
   }else if(st==='active_ready'){
    if(client().desktop)primary=btn('launch:'+box,client().desktop_running?tr("打开"):tr("启动"),'btn soft');
   }else if(st==='standby_need_login'){
    primary=action('enter-login',i,tr("登录"),'soft');
   }else if(st==='standby_ready'){
    primary=action('switch',i,tr("切换"),isCurrentLow()?'primary':'soft');
   }
  }
  const buttons=st==='archived'
   ?action('unshelve',i,tr("恢复"),'soft')+action('delete',i,tr("删除"),'danger')
   :primary+action('manage',i,tr("管理"));
  return line(ic('user')+'<div class="grow"><h3>'+title(r)+(badges.length?' '+badges.join(' '):'')+
   '</h3><p class="txt">'+safe(meta)+'</p>'+quotaBars(r)+'</div>',actions(buttons));
 }

 function accountView(){
  const list=orderedReal();
  const activeRows=list.map((r,i)=>r.archived?'':accountRow(r,i)).join('');
  const legacy=legacyAccounts();
  const cleanup=(D.box.clients[box]?.cleanup||[]).map(ticket=>line(ic("archive")+txt(tr("账号已移除"),tr("部分本地文件仍被占用，请关闭相关 CLI 后重试。")),btn("box-cleanup:"+ticket,tr("重新清理"),"btn soft"))).join("");
  const legacyBlock=legacy.length
   ?section(tr("历史账号记录"))+pane(legacy.map((r,li)=>
    line(ic('archive')+txt(safe(r.name),systemText(r.status)+(r.snapshot?' · '+tr("含环境快照"):'')),
     actions(btn('box-adopt:'+li,tr("启用管理"),'btn soft')+btn('box-del-legacy:'+li,tr("删除"),'btn danger')))).join(''))
   :'';
  return pane(activeRows+cleanup)+
   '<p class="txt account-hint">'+tr("切换账号将同步作用于桌面客户端与命令行，并自动保留你的 Skills、规则与 MCP 配置。")+'</p>'+
   legacyBlock;
 }

 // --- Views: Outbound IP log tab (read-only audit log of real system/Clash exit IP) ---
 function outboundLogView(){
  const rows=orderedReal().map(row=>{
   if(row.archived)return '';
   const conflict=row.ip_conflict?.length?' <span class="pill warn">'+safe(tr("与「")+row.ip_conflict[0]+tr("」同 IP"))+'</span>':'';
   const ipText=row.ip?safe([row.ip,row.country,row.source].filter(Boolean).join(' · '))+conflict:'<span class="fine">'+tr("未检测")+'</span>';
   const timeText=row.checked?safe(formatTime(row.checked)):'<span class="fine">—</span>';
   return '<tr><td>'+title(row)+(row.active?' <span class="pill">'+tr("当前")+'</span>':'')+'</td><td>'+ipText+
    '</td><td>'+timeText+'</td></tr>';
  }).join('');
  return section(tr("账号出口记录"),btn('box-check-ip',ic('refresh')+(ipLoading?tr("检测中…"):tr("检测当前出口")),'btn soft'))+
   pane('<div class="route-scroll"><table class="routes log-table"><thead><tr><th>'+tr("账号")+'</th><th>'+tr("最近出口 IP")+'</th><th>'+tr("检测时间")+'</th></tr></thead><tbody>'+rows+'</tbody></table></div>')+
   '<p class="txt section">'+tr("仅记录检测时系统代理或分流工具的实际出口 IP 与时间，不修改电脑或代理设置。")+'</p>';
 }

 // --- Views: Archived tab (archived accounts only, clean & focused) ---
 function archiveView(){
  const archivedRows=orderedReal().map((r,i)=>r.archived?accountRow(r,i):'').join('');
  return pane(archivedRows||'<div class="block muted">'+tr("暂无已归档账号。")+'</div>');
 }

 function page(){
  const loading=quotaBusy.has(box);
  if(D.box.available&&activeTab===0)setTimeout(()=>maybeAutoRefreshQuota(box),0);
  const refreshBtn='<button data-a="box-quota-all" class="btn"'+(loading?' disabled':'')+'>'+ic('refresh')+(loading?tr("刷新中…"):tr("刷新额度"))+'</button>';
  const headButtons=D.box.available?refreshBtn+btn('box-add',ic('plus')+tr("新增账号"),'btn primary'):'';
  const headRow=head(tr("账号管理"),tr("管理多账号独立环境、查看实时额度，限额满时一键换号继续工作。"),headButtons);
  if(!D.box.available)return headRow+pane(line(safe(systemText(D.box.error))));
  const content=activeTab===0?accountView():activeTab===1?outboundLogView():archiveView();
  return '<div class="accounts">'+headRow+seg(names.map((n,i)=>app(i,20)+n),box,'box-client')+
   '<div class="account-tabs">'+[tr("我的账号"),tr("出口记录"),tr("已归档")].map((label,i)=>btn('box-tab:'+i,label,i===activeTab?'selected':'')).join('')+
   '</div>'+content+'</div>';
 }

 // --- Modals (all centered, zero redundant controls) ---
 function addAccount(){
  select(current());
  popup(tr("新增账号"),
   '<label>'+tr("账号名称（可选）")+'<input maxlength="40" id="account-name" placeholder="'+tr("例如：备用号 2 / Team 号")+'"></label>'+
   footer(btn('box-create',tr("创建独立环境"),'btn primary')));
  $('#account-name').focus();
 }

 function manage(r,i){
  select(r);
  const c=client();
  const group=(heading,detail,buttons)=>'<div class="manage-group"><h3>'+heading+'</h3>'+(detail?'<p class="txt">'+detail+'</p>':'')+(buttons?actions(buttons):'')+'</div>';
  const name='<label>'+tr("账号名称")+'<input maxlength="40" id="account-name" value="'+safe(r.name)+'"></label>'+
   btn('box-save',tr("保存名称"),'btn soft');

  const external=r.active&&(c.auth?.source==='environment'||c.auth?.method==='API Key');
  let logoutSection='';
  if(external){
   const hint=c.auth?.source==='environment'?tr("CLI 使用环境变量中的令牌，退出登录不会停用它。"):tr("此登录由 API 密钥提供，请在密钥来源处管理。");
   logoutSection=group(tr("退出登录"),hint,'');
  }else if(r.active){
   let btns='';
   if(c.desktop)btns+=action('desktop',i,tr("前往客户端退出"));
   if(c.cli&&['in','expired'].includes(c.auth?.state))btns+=action('logout',i,tr("退出 CLI 登录"),'danger');
   if(btns)logoutSection=group(tr("退出登录"),tr("桌面端请在应用账号菜单中退出；命令行可直接在此退出。"),btns);
  }else if(r.mode==='private'&&r.verified&&c.cli){
   logoutSection=group(tr("退出登录"),'',action('logout',i,tr("退出 CLI 登录"),'danger'));
  }

  const archive=!r.active
   ?group(tr("归档与删除"),tr("归档将把账号移入「已归档」并保留本地数据；删除会移除本机记录与快照，不影响平台账号和项目文件。"),
    action('shelve',i,tr("归档账号"))+action('delete',i,tr("删除账号"),'danger'))
   :group(tr("归档与删除"),tr("当前正在使用该账号。如需归档或删除，请先切换到其他账号。"),'');
  popup(tr("管理账号"),name+logoutSection+archive);
  dialog.classList.add('modal-wide');
 }

 function sortedActiveTasks(){
  const list=D.memory?.active||[];
  return list.map((task,idx)=>({task,idx})).sort((a,b)=>{
   const ta=Date.parse(a.task?.updated_at||'')||0;
   const tb=Date.parse(b.task?.updated_at||'')||0;
   if(tb!==ta)return tb-ta;
   return b.idx-a.idx;
  });
 }

 function showCloseConfirm(res,onProceed){
  pendingOp=onProceed;
  const list=(res.processes||[]).slice(0,8).map(p=>'<li>'+safe(p.name)+(p.pid?' (PID '+safe(p.pid)+')':'')+'</li>').join('');
  if(res.needs_force_close){
   popup(tr("部分进程未响应正常退出"),
    '<p class="problem">'+tr("以下进程未能正常关闭。强制结束进程可能导致未保存的工作丢失，建议先手动保存后再继续。")+'</p>'+
    (list?'<ul class="proc-list">'+list+'</ul>':'')+
    footer(btn('box-close-proceed',tr("强制关闭并继续"),'btn danger')));
   return;
  }
  popup(tr("请先关闭 ")+safe(res.platform_name||names[box]),
   '<p class="txt">'+tr("检测到客户端或命令行正在运行。将先尝试正常退出，关闭后再继续切换并保存当前账号与 Skills。")+'</p>'+
   (list?'<ul class="proc-list">'+list+'</ul>':'')+
   footer(btn('box-close-proceed',tr("正常关闭并继续"),'btn primary')));
 }

 function showSwitchComplete(res){
  const fresh=!!res.is_fresh_blank_slot;
  const sharedOk=res.shared_preserved!==false;
  const warn=res.warnings?.length?'<p class="problem">'+safe(res.warnings.map(systemText).join(' '))+'</p>':'';
  const c=client();
  if(fresh){
   const btns=(c.desktop?btn('box-launch-after',tr("打开 ")+names[box]+tr(" 登录"),'btn primary'):'')+
    (c.cli?btn('box-login-after',tr("终端登录 CLI"),c.desktop?'btn soft':'btn primary'):'')+
    btn('close',tr("稍后登录"),'btn');
   const summary=sharedOk
    ?tr("已进入「")+safe(res.name||'')+tr("」的独立环境，原账号与 Skills 已自动保存。现在登录新账号即可。")
    :tr("已进入「")+safe(res.name||'')+tr("」的独立环境，但部分共享配置未能完整恢复，请先查看下方提醒后再登录新账号。");
   popup(tr("请登录新账号"),
    '<p class="txt">'+summary+'</p>'+warn+
    '<div class="section">'+actions(btns)+'</div>');
   return;
  }

  const tasks=D.root?sortedActiveTasks():[];
  const activeEntry=tasks[0];
  let handoffHtml='';
  if(activeEntry){
   const taskSelector=tasks.length>1
    ?'<label class="switch-task-pick">'+tr("选择要交接的任务")+'<select id="switch-handoff-task">'+
      tasks.map(({task,idx})=>'<option value="'+idx+'">'+safe(task.title)+'</option>').join('')+
      '</select></label>'
    :'<p class="txt">'+safe(D.name)+' · '+safe(activeEntry.task.title)+'</p>';
   handoffHtml='<div class="switch-handoff"><h3>'+tr("继续当前项目进度")+'</h3>'+
    taskSelector+
    actions(btn('box-handoff-copy:'+activeEntry.idx,tr("一键复制交接进度"),'btn primary')+(c.desktop?btn('box-launch-after',tr("打开 ")+names[box],'btn soft'):''))+
    '</div>';
  }else if(D.root){
   handoffHtml='<div class="switch-handoff"><h3>'+tr("当前项目")+' · '+safe(D.name)+'</h3>'+
    '<p class="txt">'+tr("可在新账号窗口中直接打开该项目继续工作。")+'</p>'+
    actions((c.desktop?btn('box-launch-after',tr("打开 ")+names[box],'btn primary'):'')+btn('close',tr("完成"),'btn'))+
    '</div>';
  }else{
   handoffHtml='<div class="section">'+actions((c.desktop?btn('box-launch-after',tr("打开 ")+names[box],'btn primary'):'')+btn('close',tr("完成"),'btn'))+'</div>';
  }
  const switchedSummary=sharedOk
   ?tr("桌面客户端与命令行已同步切换，Skills、规则与 MCP 已自动保留。")
   :tr("桌面客户端与命令行已切换，但部分共享配置未能完整恢复，请查看下方提醒。");
  popup(tr("已切换账号 · ")+safe(res.name||''),
   '<p class="txt">'+switchedSummary+'</p>'+warn+handoffHtml);
 }

 // --- Actions ---
 async function executeSwitch(r,autoClose=false,forceClose=false){
  select(r);
  const res=await call('switch',{auto_close:autoClose,force_close:forceClose});
  if(res.needs_close){
   showCloseConfirm(res,()=>executeSwitch(r,true,Boolean(res.needs_force_close)));
   return;
  }
  stopWatch();
  // Detach the previous client's pending probes and quota requests before redraw.
  D.clients[box]={...client(),auth:null,quota:null,loading:false};
  lastAutoRefresh.delete(box);
  await reload(box);
  probeClient(box,true);
  showSwitchComplete(res);
 }

 async function checkCurrentIp(){
  if(ipLoading)return;
  ipLoading=true;
  if(view==='box')draw();
  try{
   select(current());
   const result=await call('check');
   await reload();
   const description=[result.last_verified_ip,result.country,result.source,result.reachable===false?tr("平台连通性待确认"):''].filter(Boolean).join(' · ');
   note(description||tr("已完成出口检测"));
  }catch(err){
   note(err.message);
  }finally{
   ipLoading=false;
   if(view==='box')draw();
  }
 }

 async function reload(switchedIndex){
  const read=beginDesktopRead();
  read.apply(await read.response,{switchedIndex});
  draw();
 }

 async function triggerLogin(r){
  select(r);
  const res=await call('login');
  note(systemText(res.message)||tr("已打开官方登录程序，完成后将自动核验该账号"));
  startWatch(box,r.ref);
 }

 async function click(a,v){
  const i=Number(v),r=target(i);
  switch(a){
   case 'box-client':box=i;draw();return;
   case 'box-tab':activeTab=i;draw();return;
   case 'box-add':return addAccount();
   case 'box-manage':return manage(r,i);
   case 'box-quota-all':refreshQuotas(box,'all','current',true);return;
   case 'box-check-ip':checkCurrentIp();return;
   case 'box-close-proceed':{
    const fn=pendingOp;pendingOp=null;
    if(fn)return fn();
    return;
   }
   case 'box-desktop':
    await post({action:'launch',client:box});
    dialog.close();
    note(tr("请在桌面客户端的账号菜单中退出登录。"));
    return;
   case 'box-launch-after':
    await post({action:'launch',client:box});
    dialog.close();
    note(tr("已启动 ")+names[box]);
    return;
   case 'box-login-after':
    dialog.close();
    return triggerLogin(current());
   case 'box-handoff-copy':{
    const pick=$('#switch-handoff-task');
    const taskIdx=pick?Number(pick.value):(Number.isInteger(i)?i:0);
    dialog.close();
    return resumeClick('resume-task',taskIdx);
   }
   case 'box-create':{
    const name=$('#account-name').value.trim();
    select(current());
    await call('add',{name,env_mode:'live',switch_now:false});
    dialog.close();
    await reload();
    note(tr("已创建独立环境，点击「登录」即可切入并登录新账号"));
    return;
   }
   case 'box-save':{
    const name=$('#account-name').value.trim();
    await call('edit',{name});
    dialog.close();
    await reload();
    note(tr("已保存修改"));
    return;
   }
   case 'box-enter-login':
   case 'box-switch':
    if(!r.switchable)return;
    return executeSwitch(r,false);
   case 'box-adopt':{
    const row=legacyAccounts()[i];
    if(!row)return;
    select(row);
    await call('adopt',{unlock:true});
    await reload();
    note(tr("已启用该账号，现在可以直接切换或管理"));
    return;
   }
   case 'box-del-legacy':{
    const row=legacyAccounts()[i];
    if(!row)return;
    select(row);
    popup(tr("删除历史记录"),
     '<p>'+tr("确定删除「")+safe(row.name)+(english?'”?</p>':'」？</p>')+
     '<p class="txt">'+tr("将移除这条本机记录和对应槽位文件，不影响平台账号或项目文件。")+'</p>'+
     footer(btn('box-remove',tr("确认删除"),'btn danger')));
    return;
   }
   case 'box-logout':
    select(r);
    logoutEmail=identity(r);
    popup(tr("退出 CLI 登录"),'<p>'+title(r)+'</p><p class="txt">'+
     tr("退出当前账号的命令行登录，保留本地记录。")+'</p>'+
     footer(btn('box-logout-confirm',tr("确认退出"),'btn danger')));
    return;
   case 'box-logout-confirm':{
    stopWatch();
    const result=await call('logout',{confirm_logout:true,expected_email:logoutEmail});
    dialog.close();await refresh(true);
    note(result.state==='out'?tr("已退出 CLI 登录"):tr("未能确认退出，请核对 CLI 登录状态。"));return;
   }
   case 'box-shelve':case 'box-unshelve':{
    if(isWatching(r))stopWatch();
    select(r);
    const restoring=a==='box-unshelve';
    await call(restoring?'unshelve':'shelve');
    dialog.close();
    activeTab=restoring?0:2;
    await reload();
    note(restoring?tr("账号已恢复到主列表"):tr("账号已移入「已归档」，本地环境数据已保留"));
    return;
   }
   case 'box-login-row':
    await triggerLogin(r);dialog.close();return;
   case 'box-delete':{
    const row=exact(i);
    if(!row)return;
    if(row.active){note(tr("当前正在使用的账号不可删除，请先切换到其他账号"));return;}
    select(row);
    popup(tr("删除账号"),
     '<p>'+tr("确定删除「")+title(row)+(english?'”?</p>':'」？</p>')+
     '<p class="problem">'+tr("将移除这条本机记录和该账号的本地环境快照。不会影响平台账号、共享 Skills 或项目文件。")+'</p>'+
     footer(btn('box-remove',tr("确认删除"),'btn danger')));
    return;
   }
   case 'box-remove':{
    if(isCurrentRef(pending?.ref)){
     if(dialog.open)dialog.close();
     note(tr("当前正在使用的账号不可删除，请先切换到其他账号"));
     return;
    }
    if(watch&&watch.client===box&&watch.ref===pending?.ref)stopWatch();
    const deletion=await call('delete');
    await reload();
    if(dialog.open)dialog.close();
    if(deletion.cleanup_ticket){
     cleanupTicket=deletion.cleanup_ticket;
     popup(tr("账号已移除"),'<p>'+tr("部分本地文件仍被占用，请关闭相关 CLI 后重试。")+'</p>'+footer(btn('box-cleanup',tr("重新清理"),'btn primary')));
     return;
    }
    note(tr("账号记录已删除"));
    return;
   }
   case 'box-cleanup':
    select(current());
    await call('cleanup',{ticket:v||cleanupTicket});
    await reload();
    dialog.close();note(tr("已清理剩余文件。"));
    return;
  }
 }
 return {page,click};
})();
const boxPage=accountUI.page, boxClick=accountUI.click;

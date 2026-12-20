"use strict";
const tokenKey='zero-workflow-panel';
const token=new URLSearchParams(location.hash.slice(1)).get('token')||sessionStorage.getItem(tokenKey);
if(token) sessionStorage.setItem(tokenKey,token);
if(location.hash) history.replaceState(null,'',location.pathname);
let D={},projects=[],pj=-1,view='home',tab=1,box=0,filter=0,dark=false,timer,busy=false;
const hosts=['codex','claude-code','antigravity'];

async function request(path,data){
 const response=await fetch('/api/'+path,{
  method:data?'POST':'GET',headers:{'X-Local-Token':token||'','Content-Type':'application/json'},
  body:data?JSON.stringify(data):undefined,cache:'no-store'
 }).catch(()=>{throw Error(tr("无法连接本机服务，请重新打开 Zero Dex。"))});
 const result=await response.json();
 if(!response.ok)throw Error(systemText(result.error)||tr("操作失败，请刷新后重试。"));
 return result;
}
const post=data=>request('desktop',data);
function applyState(state){
 Object.assign(D,state);
 projects=D.projects.map(p=>{
  const key=Array.from(p.root).reduce((n,ch)=>(n*31+ch.codePointAt(0))%5,0);
  return {...p,slug:p.root,color:['#8a62e7','#3e76e7','#19a78b','#d0873d','#cc638f'][key],
   icon:['folder','layers','box','code','file'][key],app:hosts.indexOf(p.last_host||p.host)};
 });
 pj=projects.findIndex(p=>p.root===D.root);
 dark=D.dark;
 document.documentElement.toggleAttribute('data-dark',dark);
}
async function change(data){
 const state=await request('action',{root:D.root,revision:D.revision,...data});
 applyState(state);
 draw();
 return D;
}
async function refresh(force=false){
 const read=beginDesktopRead();
 const [state,result]=await Promise.all([request('state'),read.response]);
 const environment=read.apply(result,{workspace:true});
 setLanguage(environment.language);
 applyState({...state,...environment});
 if(view==='book')await loadBook();
 draw();
 detectClients(force);
}
function chrome(){
 const active=view==='project'?'folder':view;
 const pages=pageNames();
 const nav=k=>btn(k,ic(k)+pages[k],'nav '+(active===k?'on':''));
 const initials=D.user.split(/\s+/).map(t=>t[0]).join('').toUpperCase().slice(0,2);
 $('aside').innerHTML=`<div class="brand flex">${insignia}Zero Dex</div>
  <nav>${Object.keys(pages).map(nav).join('')}</nav>
  <div class="foot"><div class="profile flex"><div class="avatar">${safe(initials)}</div><div class="grow"><b>${safe(D.user)}</b><small>Zero Dex · v${safe(D.version)}</small></div></div></div>`;
 $('header').innerHTML=`<div class="flex trail" style="min-width:0">${icon('menu','panel',tr("切换侧边栏"))}<b class="sep"></b><span>${view==='project'?btn('folder',tr("我的项目"),'link'):tr("工作区")}</span><span class="arrow">/</span><b class="clip">${view==='project'?safe(D.name):pages[view]}</b></div>
  <div class="flex gap">${icon('theme',dark?'sun':'moon',dark?tr("浅色外观"):tr("深色外观"))}${btn("language",english?"简体中文":"English","btn language",english?"Switch to Chinese":"切换为英文")}${icon('refresh','refresh',tr("刷新工作区"))}</div>`;
}
function clientState(c){
 if(!c.desktop)return tr("未检测到安装");
 if(c.desktop_running===true)return tr("运行中");
 if(c.desktop_running===false)return tr("已安装，未运行");
 return tr("已安装，状态未知");
}
function launcher(i){
 const c=D.clients[i];
 const cliState=loginLabel(c);
 const row=(label,value,on,action)=>action
  ?btn(action,'<span>'+label+'</span><b class="flex"><i class="dot '+(on?'':'off')+'"></i><span class="clip">'+safe(value)+'</span></b>','field',safe(label+' · '+value))
  :'<div class="field flex"><span>'+label+'</span><b class="flex"><i class="dot '+(on?'':'off')+'"></i><span class="clip">'+safe(value)+'</span></b></div>';
 return '<article class="launcher">'+art(i)+app(i,54)+'<h2>'+names[i]+'</h2>'+
  '<div class="fields">'+row(tr("客户端"),clientState(c),c.desktop_running===true)+
  row('CLI',cliState,c.auth?.state==='in','box:'+i)+'</div>'+
  '<div class="go">'+(c.desktop?btn('launch:'+i,(c.desktop_running?tr("打开 "):tr("启动 "))+names[i]+ic('up')):btn('more:'+i,tr("查看安装情况")))+'</div></article>';
}
function when(s){
 const t=new Date(s),minutes=Math.floor((Date.now()-t)/60000);
 if(!Number.isFinite(minutes))return '—';
 if(minutes<1)return tr("刚刚");
 const locale=document.documentElement.lang;
 if(minutes<1440)return new Intl.RelativeTimeFormat(locale).format(-Math.floor(minutes<60?minutes:minutes/60),minutes<60?'minute':'hour');
 return t.toLocaleDateString(locale);
}
function empty(iconKey,title,desc,actions=''){
 return pane(`<div class="empty">${ic(iconKey)}<h3>${title}</h3><p>${desc}</p>${actions}</div>`);
}
function rows(all=false){
 if(!projects.length)return empty('folder',tr("还没有添加项目"),tr("选一个已有文件夹，就能查看项目进度和设置。"),btn('add',ic('plus')+tr("选择文件夹"),'btn primary'));
 const items=projects.slice(0,all?projects.length:3).map((p,i)=>btn('project:'+i,
   `<span class="left">${pIcon(p)}<span class="clip"><h3 class="clip">${safe(p.name)}</h3></span></span>
    <span class="work muted clip">${safe(p.task||systemText(p.task_hint)||tr("暂无工作记录"))}</span>
    <span class="who">${p.app>=0?appName(p.app):'<span class="fine">'+tr("未指定")+'</span>'}</span>
    <span class="fine">${when(p.last_used||p.updated)}</span>${ic('right')}`,'row',safe(p.root))).join('');
 return '<div class="list"><div class="row th"><span>'+tr("项目名称")+'</span><span class="work">'+tr("上次工作")+'</span><span class="who">'+tr("最近使用客户端")+'</span><span>'+tr("最近使用")+'</span><span></span></div>'+items+'</div>';
}
function home(){
 const installed=D.clients.filter(c=>c.desktop).length,run=D.clients.filter(c=>c.desktop_running).length;
 return head(tr("首页"),english?`${installed} installed · ${run} running`:`本机检测到 ${installed} 个客户端，${run} 个正在运行。`)+
 '<div class="grid3">'+names.map((_,i)=>launcher(i)).join('')+'</div>';
}
function folder(){
 return head(tr("我的项目"),tr("选择项目，查看最近工作或调整项目设置。"),(projects.length?btn('sync-manage',tr("项目管理")):'')+btn('add',ic('plus')+tr("添加项目"),'btn primary'))+rows(true);
}
function draw(){
 chrome();
 $('#page').className=view==='project'?'compact':'';
 $('#page').innerHTML=view==='team'&&!D.root?head(tr("Agent 协作"),tr("为每个项目单独安排分工。"))+
  empty('team',tr("选择要配置的项目"),tr("你可以只用一个 AI，也可以分别安排调研、开发和审查。"),btn('pick',tr("选择项目"),'btn primary')):
  ({home,box:boxPage,folder,project:projectPage,team:teamPage,book})[view]();
}
function goto(v){
 view=v;
 if(innerWidth<=960)document.body.classList.remove('fold');
 draw();scrollTo(0,0);
}
function pickProject(){
 popup(tr("选择项目"),projects.map((p,i)=>btn('choose:'+i,pIcon(p)+txt(safe(p.name),safe(p.root)),'line inter')).join('')+btn('add',ic('plus')+tr("添加项目"),'btn primary section'));
}
function addProject(picking=false){
 return openAddProjectModal(picking);
}
async function chooseProject(action,root,preservePage){
 const state=await request('action',{action,root});
 if(state.cancelled)return;
 applyState(state);
 dialog.close();
 tab=state.memory?.active?.length?0:1;
 if(preservePage&&view==='book')await loadBook();
 goto(preservePage&&['team','book'].includes(view)?view:'project');
}
async function clickAction(el){
 const parts=el.dataset.a.split(':'),[a,v,y]=parts,k=Number(v);
 if(a.startsWith('resume-'))return resumeClick(a,k);
 if(a.startsWith('pr-'))return projectClick(a,v,parts,el);
 if(a.startsWith('box-'))return boxClick(a,v,parts,el);
 if(a.startsWith('lib-'))return bookClick(a,v);
 if(a==='browse'||a==='manual')return chooseProject(a==='browse'?'browse':'select',$('#directory').value.trim(),dialog.dataset.pick==='true');
 if(a==='project'||a==='choose')return chooseProject('select',projects[k].root,a==='choose');
 if(a.startsWith('sync-'))return syncClick(a,k,parts,el);
 if(a.startsWith('team-'))return teamClick(a,k,parts,el);
 if(a.startsWith('cat-'))return catalogClick(a,k);
 const picking=dialog.open&&dialog.dataset.pick==='true';
 dialog.close();
 delete dialog.dataset.pick;
 if(Object.hasOwn(pageNames(),a)){
  if(a==='box'&&v!==undefined)box=k;
  if(a==='book')await loadBook();
  goto(a);return;
 }
 switch(a){
  case 'close':return;
  case 'menu':document.body.classList.toggle('fold');return;
  case 'theme':dark=(await post({action:'appearance',dark:!dark})).dark;D.dark=dark;document.documentElement.toggleAttribute('data-dark',dark);draw();return;
  case 'refresh':await refresh(true);note(tr("已刷新，正在检测客户端"));return;
  case 'language':{
   const result=await post({action:'language',language:english?'zh-CN':'en-US'});
   note("");
   setLanguage(result.language);
   draw();return;
  }
  case 'pick':pickProject();dialog.dataset.pick='true';return;
  case 'add':return addProject(picking);
  case 'openFolder':await post({action:'open-folder',root:D.root});return;
  case 'launch':
   await post({action:'launch',client:k});
   note(tr("已请求打开 ")+names[k]);
   setTimeout(()=>{if(!busy&&view==='home'&&!dialog.open)refresh().catch(e=>note(e.message))},1700);
   return;
  case 'more':{
   const c=D.clients[k];
   popup(names[k],line(app(k,34)+txt(clientState(c),safe(c.path||tr("请先安装客户端，随后重新检测。"))))+
    (c.cli_path&&c.cli_path!==c.path?line(txt(tr("命令行"),safe(c.cli_path))):'')+
    choice('box',k,tr("账号管理"),false)+line(txt(tr("CLI 登录指引"),safe(systemText(c.login_hint)||tr("请先安装对应的命令行工具。"))))+
    (c.installed?choice('launch',k,tr("打开客户端"),false):choice('refresh',k,tr("重新检测"),false)));return;
  }

 }
}
function errorMessage(error){
 if(!dialog.open){note(error.message);return}
 let node=$('dialog .problem[role=alert]');
 if(!node){node=document.createElement('div');node.className='problem';node.role='alert';dialog.append(node)}
 node.textContent=error.message;node.scrollIntoView({block:'nearest'});
}
document.addEventListener('click',async e=>{
 const el=e.target.closest('[data-a]');
 if(!el||busy)return;
 busy=true;
 $('dialog [role="alert"].problem')?.remove();
 const indicator=setTimeout(()=>{el.disabled=true;document.body.style.cursor='progress'},220);
 try{await clickAction(el)}
 catch(error){errorMessage(error)}
 finally{clearTimeout(indicator);el.disabled=false;document.body.style.cursor='';busy=false}
});
document.addEventListener('keydown',e=>{
 if(busy)return;
 if(e.key==='Enter'&&!e.isComposing){
  if(e.target.id==='directory')$('[data-a="manual"]').click();
 }
});
async function start(){
 try{await refresh()}
 catch(error){
  $('#page').innerHTML=empty('monitor',tr("无法读取本机工作区"),safe(error.message),'<button id="retry" class="btn">'+tr("重新连接")+'</button>');
  $('#retry').onclick=start;
 }
}
start();

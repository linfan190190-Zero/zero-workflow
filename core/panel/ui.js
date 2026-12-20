"use strict";
const $=q=>document.querySelector(q);
const paths={
home:"M4 3.5h5a1 1 0 0 1 1 1V10H3V4.5a1 1 0 0 1 1-1ZM14 3.5h6a1 1 0 0 1 1 1V10h-7zM3 14h7v6.5H4a1 1 0 0 1-1-1zM14 14h7v5.5a1 1 0 0 1-1 1h-6z",
box:"m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5",
folder:"M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18",
team:"M9 5a3 3 0 1 0 6 0 3 3 0 1 0-6 0M2 19a3 3 0 1 0 6 0 3 3 0 1 0-6 0M16 19a3 3 0 1 0 6 0 3 3 0 1 0-6 0M12 8v4H5v4m7-4h7v4",
book:"M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5Q17 3 12 6Zm0 0v14",
settings:"m9 4 1-2h4l1 2 2 1 2.4-.2 2 3.6L20 11v2l1.4 2.6-2 3.6L17 19l-2 1-1 2h-4l-1-2-2-1-2.4.2-2-3.6L4 13v-2L2.6 8.4l2-3.6L7 5zM8.5 12a3.5 3.5 0 1 0 7 0 3.5 3.5 0 1 0-7 0",
sun:"M7.5 12a4.5 4.5 0 1 0 9 0 4.5 4.5 0 1 0-9 0M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.5 1.5m11.2 11.2 1.5 1.5m0-14.2-1.5 1.5M6.4 17.6l-1.5 1.5",
moon:"M20.8 14.1a9 9 0 0 1-11-11A9.2 9.2 0 1 0 20.8 14.1Z",
panel:"M5 3.5h14a2 2 0 0 1 2 2v13a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-13a2 2 0 0 1 2-2ZM9 4v16",
refresh:"M20 5v5h-5M4 19v-5h5M4.3 9a8.3 8.3 0 0 1 15.4-.3M4.3 15a8.3 8.3 0 0 0 15.4 0",
right:"m9 6 6 6-6 6",down:"m6 9 6 6 6-6",up:"M7 17 17 7M7 7h10v10",arrow:"M4 12h16m-6-6 6 6-6 6",more:"M5 12h.1m6.9 0h.1m6.9 0h.1",
swap:"M4 8h16l-4-4M20 16H4l4 4",user:"M8 7a4 4 0 1 0 8 0 4 4 0 1 0-8 0M4 21v-2a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v2",
check:"m5 12 5 5 9-10",close:"m6 6 12 12M6 18 18 6",plus:"M4 12h16M12 4v16",
film:"M4 3h16a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1ZM7 3v18M17 3v18M3 8h4m10 0h4M3 16h4m10 0h4M3 12h18",
code:"m7 7-5 5 5 5m10-10 5 5-5 5m-3-13-4 16",
layers:"m12 2 10 5-10 5L2 7zM2 12l10 5 10-5M2 17l10 5 10-5",
clock:"M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M12 6v6l4 2",
monitor:"M5 4h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm7 13v3m-4 0h8",
edit:"M4 20l1-5L17 3a2 2 0 0 1 3 3L8 19zM14 6l4 4",
shield:"M12 2c3 2 6 3 9 3 0 10-3 14-9 17C6 19 3 15 3 5c3 0 6-1 9-3Zm-4 10 3 3 5-6",
file:"M5 3h9l5 5v13H5ZM14 3v6h5M8 13h8m-8 4h5",
archive:"M3 4h18v4H3zM5 8v12h14V8m-9 4h4",
pin:"M9 3h8M10 3v7l-4 5h14l-4-5V3m-3 12v6"
};
function ic(name){return '<svg class="ico" aria-hidden="true" viewBox="0 0 24 24" '+(name==='more'?'style="stroke-width:3.6"':'')+'><path d="'+paths[name]+'"/></svg>'}
const insignia='<svg viewBox="0 0 38 38"><defs><linearGradient id="zd" x2=".3" y2="1"><stop stop-color="#5487ff"/><stop offset="1" stop-color="#2f47e8"/></linearGradient></defs><path fill="url(#zd)" d="M8 3H33Q39 3 35 8L14 29H35L29 35H5Q-1 35 3 30L24 9H2Z"/><path fill="#789bfc" d="M4 16H15L9 22H4Z"/><path fill="#2f53dd" d="M24 22L30 16H34V22Z"/></svg>';
const names=['Codex','Claude Code','Antigravity'];
let uid=0;
function app(i,sz=24){
 const mark=['openai','claude-color','antigravity-color'][i];
 return '<span class="appmark brandmark" style="--sz:'+sz+'px"><img alt="" src="/'+mark+'.svg"></span>';
}
function art(i){
 let a='<svg class="art" viewBox="0 0 330 142" preserveAspectRatio="none">',s=Math.sin,c=Math.cos;
 const scheme=[['#78dafa','#256aff','#635dfa'],['#ffcb69','#fc8a38','#e55730'],['#31c9dd','#7357fe','#ed79bf']];
 const id='wave'+(++uid);
 a+='<defs><linearGradient id="'+id+'" x1="0" y1=".85" x2="1" y2=".25">'+scheme[i].map((col,j)=>'<stop offset="'+j/2+'" stop-color="'+col+'"/>').join('')+'</linearGradient></defs>';
 for(let k=0;k<54;k++){
  const t=k/53;
  let path='';
  if(i==0)path='M 93 '+(38+t*34)+' C 159 '+(124-t*80)+' 184 '+(-117+t*210)+' 230 '+(21+t*50)+' S 305 '+(145-t*190)+' 376 '+(3-t*39);
  if(i==1) {
   let u=t*2.1-1.1;
   path='M 100 '+(46+35*t)+' C '+(267-78*t)+' '+(76-80*t)+' '+(178+110*t)+' '+(-68+203*t)+' '+(280+31*t)+' '+(26+36*t)+' S 349 '+(60-t*134)+' 376 0';
  }
  if(i==2)path='M 96 '+(25+t*25)+' C 216 '+(4+t*170)+' 215 '+(-57+t*25)+' 252 '+(6+t*37)+' S 292 '+(93+t*63)+' 381 '+(-16+t*15);
  a+='<path d="'+path+'" stroke="url(#'+id+')" stroke-width="1.12" stroke-opacity="'+(.08+.67*s(t*3.14159)**.8)+'" fill="none"/>';
 }
 return a+'</svg>'
}
const pageNames=()=>({home:tr("首页"),box:tr("账号管理"),folder:tr("我的项目"),team:tr("Agent 协作"),book:tr("经验库")});
const roleNames=()=>[tr("主会话"),tr("技术调研"),tr("开发实施"),tr("独立审查")];
const btn=(a,text,cls='btn',title='')=>'<button data-a="'+a+'" class="'+cls+'" '+(title?'title="'+title+'" aria-label="'+title+'"':'')+'>'+text+'</button>';
const icon=(a,i,title)=>btn(a,ic(i),'icon',title);
const txt=(t,d)=>'<div class="grow"><h3>'+t+'</h3><p class="txt">'+d+'</p></div>';
const head=(t,d,more='')=>'<div class="between pagehead"><div><h1>'+t+'</h1><p>'+d+'</p></div><div class="flex">'+more+'</div></div>';
const section=(t,more='')=>'<div class="between sub"><h2>'+t+'</h2>'+more+'</div>';
const seg=(list,index,cmd)=>'<div class="segment">'+list.map((t,k)=>btn(cmd+':'+k,t,k==index?'sel':'')).join('')+'</div>';
const status=(on,label)=>'<span class="status"><i class="dot '+(on?'':'off')+'"></i>'+label+'</span>';
const sw=(cmd,val,name)=>'<button class="switch" aria-label="'+name+'" role="switch" data-a="'+cmd+'" aria-checked="'+!!val+'"></button>';
const appName=i=>'<span class="flex">'+app(i,22)+names[i]+'</span>';
const pane=(x)=>'<div class="panel">'+x+'</div>';
const line=(content,action='',extra='')=>'<div class="line">'+content+action+extra+'</div>';
const sel=(key,opts,n)=>'<select aria-label="'+key+'" data-setting="'+key+'">'+opts.map((item,k)=>'<option value="'+k+'" '+(k==n?'selected':'')+'>'+item+'</option>').join('')+'</select>';
const pIcon=p=>'<span class="projectico" style="color:'+p.color+';background:'+p.color+'18">'+ic(p.icon)+'</span>';
const dialog=$('dialog');
function popup(title,contents){dialog.classList.remove('drawer','modal-wide');dialog.innerHTML='<div class="between"><h2>'+title+'</h2>'+icon('close','close',tr("关闭"))+'</div>'+contents;if(!dialog.open)dialog.showModal()}
function note(t){clearTimeout(timer);$('#toast').textContent=t;timer=setTimeout(()=>$('#toast').textContent='',2200)}
function choice(cmd,k,t,active){return btn(cmd+':'+k,'<span class="grow">'+t+'</span>'+(active?'<span class="blue">'+ic('check')+'</span>':''),'line inter')}
function safe(s){return String(s??"").replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'","&#39;")}
function quotaTone(used){return used>=90?'danger':used>=75?'warn':''}
function quotaReset(iso){
 if(!iso)return '';
 const ms=Date.parse(iso)-Date.now();
 if(!Number.isFinite(ms)||ms<=0)return tr("即将重置");
 const mins=Math.ceil(ms/60000);
 if(mins<60)return english?`resets in ${mins}m`:`${mins} 分钟后重置`;
 const hours=Math.floor(mins/60), remM=mins%60;
 if(hours<48)return english?`resets in ${hours}h${remM?remM+'m':''}`:`${hours} 小时${remM?remM+' 分':''}后重置`;
 const days=Math.floor(hours/24), remH=hours%24;
 return english?`resets in ${days}d${remH?remH+'h':''}`:`${days} 天${remH?remH+' 小时':''}后重置`;
}
function quotaWindowLabel(w){
 if(!english)return w.label||(w.window==='7d'?'周限额':'5 小时');
 const base=w.window==='7d'?'Weekly':'5h';
 return w.group?`${w.group} ${base}`:base;
}
function quotaCompact(q){
 if(!q||!q.available||!q.windows?.length)return null;
 const agy=q.source==='agy_cli';
 const list=agy?q.windows.filter(w=>w.window==='7d').slice(0,2):q.windows.slice(0,2);
 const items=list.length?list:q.windows.slice(0,2);
 const maxUsed=Math.max(...q.windows.map(w=>Number(w.used_pct)||0));
 const text=items.map(w=>{
  const rem=Number.isFinite(Number(w.remaining_pct))?Number(w.remaining_pct):Math.max(0,100-(Number(w.used_pct)||0));
  if(agy){
   const grp=w.group||'Model';
   return english?`${grp} ${rem}% left`:`${grp} 剩 ${rem}%`;
  }
  const tag=w.window==='7d'?(english?'7d':'周'):'5h';
  return english?`${tag} ${rem}% left`:`${tag} 剩 ${rem}%`;
 }).join(' · ');
 return {text,tone:quotaTone(maxUsed),maxUsed};
}

"use strict";
// Incremental results never replace an in-progress role or project form.
const catalogEvents=new EventTarget();
function detectClients(force=false){
 D.clients.forEach((client,i)=>{if(client.cli)probeClient(i,force)});
}
async function probeClient(i,force){
 const c=D.clients[i];
 if(c.loading)return;
 c.loading=true;
 try{Object.assign(c,{quota:null},await post({action:'probe',client:i,force}))}
 catch{
  c.quota=null;
  c.auth={state:'error',method:'',label:'',email:''};
  c.warning=tr("本次查询失败，暂时只能使用本地候选。");
 }
 finally{c.loading=false}
 if(c!==D.clients[i])return;
 if(view==='home'||view==='box'||view==='team')draw();
 catalogEvents.dispatchEvent(new Event('client-'+i));
}
const authNames=()=>({missing:tr("未安装"),in:tr("已登录"),out:tr("未登录"),expired:tr("登录已过期"),error:tr("检测失败"),unknown:tr("检测失败")});
function loginLabel(c){
 if(!c.cli)return tr("未安装");
 if(c.loading||(!c.auth&&c.loading!==false))return tr("检测中…");
 if(c.auth?.source==='environment')return tr("环境变量认证");
 if(c.auth?.method==='API Key')return tr("API 密钥认证");
 const state=c.auth?.state||'unknown';
 return authNames()[state]||tr("检测失败");
}
const claudeAliasLabels=()=>({
 opus:tr("Claude Opus（别名 · 权限未验证）"),
 sonnet:tr("Claude Sonnet（别名 · 权限未验证）"),
 haiku:tr("Claude Haiku（别名 · 权限未验证）")
});
function i18nModelLabel(label,id){
 if(!english)return label;
 if(label===id+'（本地配置 · 权限未验证）')return id+' (local, access unverified)';
 return tr(label);
}
function modelLabel(c,id){
 if(id==='default')return tr("客户端默认模型");
 if(Object.hasOwn(c?.labels||{},id)){
  const label=c.labels[id];
  return i18nModelLabel(label,id);
 }
 if(c?.name==='Claude Code'&&Object.hasOwn(claudeAliasLabels(),id))return claudeAliasLabels()[id];
 return id;
}
const selectOpt=(value,label)=>new Option(label,value);
function modelPicker(node,i,{value='',effort='',optional=false,clientDefault=false}={}){
 const c=D.clients[i];
 node.innerHTML=`<p class="txt" data-warning></p>
  <div data-picker>
   <label>${tr("使用模型")}<select id="pr-model" class="model-select"></select></label>
   <label data-level>${tr("思考程度")}<select id="pr-effort"></select></label>
  </div>`;
 const find=q=>node.querySelector(q), models=find('#pr-model'),levels=find('#pr-effort');
 function updateEffort(){
  const id=models.value;
  const values=id&&id!=='default'?(c.efforts_by_model?.[id]||[]):[];
  const embedded=/-(low|medium|high|xhigh|max)$/i.test(id);
  levels.replaceChildren(selectOpt('',tr("使用默认值")));
  if(!embedded)for(const level of new Set(values))levels.add(selectOpt(level,level==='xhigh'?'XHigh':level));
  levels.value=id===value&&values.includes(effort)&&!embedded?effort:'';
  find('[data-level]').hidden=levels.options.length<=1;
 }
 function populate(wanted){
  const rawModels=i===1&&!c.models.length?['opus','sonnet','haiku']:c.models;
  const all=[...new Set([...rawModels,value&&value!=='default'?value:''].filter(Boolean))];
  models.replaceChildren();
  if(optional){
   models.add(selectOpt('',tr("跟随客户端")));
  }else if(clientDefault){
   models.add(selectOpt('default',tr("客户端默认模型（不预设模型权限）")));
  }else{
   models.add(selectOpt('',tr("请选择模型")));
  }
  const groups=new Map();
  for(const id of all){
   const label=modelLabel(c,id);
   const group=!rawModels.includes(id)?tr("已保存 · 未在本次列表中确认"):
    i===1?tr("Claude 别名 / 本地候选（权限未验证）"):
    i===2?String(label).split(' ')[0]:names[i];
   if(!groups.has(group)){
    const el=document.createElement('optgroup');el.label=group;groups.set(group,el);models.append(el);
   }
   groups.get(group).append(selectOpt(id,label));
  }
  models.value=wanted||(clientDefault?'default':'');
  if(models.selectedIndex<0)models.selectedIndex=0;
  const warnEl=find('[data-warning]');
  warnEl.textContent=systemText(c.warning)||'';
  warnEl.hidden=!warnEl.textContent;
  updateEffort();
 }
 function reload(){
  if(!node.isConnected||find('#pr-model')!==models){catalogEvents.removeEventListener('client-'+i,reload);return}
  const login=node.parentElement.querySelector('[data-login]');
  if(login)login.textContent='CLI · '+loginLabel(c);
  const saved=levels.value;
  populate(models.value||value);
  if(saved&&Array.from(levels.options).some(o=>o.value===saved))levels.value=saved;
 }
 catalogEvents.addEventListener('client-'+i,reload);
 dialog.addEventListener('close',()=>catalogEvents.removeEventListener('client-'+i,reload),{once:true});
 models.onchange=()=>{updateEffort()};
 populate(value);
}
function readModel(){
 const model=$('#pr-model').value;
 return {model,effort:$('#pr-effort').value};
}
async function catalogClick(){
 return;
}

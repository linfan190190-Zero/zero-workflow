"use strict";
let personalRows=[];
const statuses=()=>({verified:tr("已验证"),pending:tr("待验证"),stale:tr("已过时")});
function withExperience(){return D.root&&!D.legacy&&D.enabled.includes(4)}
async function loadBook(){
 if(!withExperience())personalRows=await request('personal');
}
function library(){return withExperience()?D.experience:personalRows}
function book(){
 const enabled=withExperience();
 const picker=btn('pick',ic('folder')+'<span class="clip" style="max-width:30vw">'+safe(D.name||tr("选择项目"))+'</span>'+ic('down'));
 const add=filter===3||(!enabled&&filter===2)?'':btn('lib-add',ic('plus')+tr("记一条"),'btn primary');
 const list=library().map((r,i)=>{
  if(filter===3?!r.archived:r.archived||filter===1&&r.scope!=='personal'||filter===2&&r.scope!=='project')return '';
  const scope=r.scope==='personal'?tr("个人通用"):D.name;
  const tag=`<span class="${r.status==='verified'?'pill':'fine'}">${safe(statuses()[r.status])}</span>`;
  return btn('lib-edit:'+i,txt(safe(r.title),safe(scope)+'　·　'+safe(r.body))+tag+ic('right'),'line inter');
 }).join('');
 const hint=!enabled&&filter!==1&&filter!==3?line(ic('folder')+txt(D.root?tr("当前项目未开启经验积累"):tr("未选择项目"),tr("个人通用经验可以直接查看。")),D.root?btn('lib-settings',tr("项目设置"),'link'):btn('pick',tr("选择项目"),'link')):'';
 const none=filter===3?tr("没有已归档的经验。"):filter===2?tr("还没有项目经验。"):tr("还没有经验记录。");
 return head(tr("经验库"),tr("查看 AI 记下的解决办法，决定哪些经验可以跨项目使用。"),picker+add)+
  seg([tr("全部"),tr("个人通用"),tr("项目经验"),tr("已归档")],filter,'lib-filter')+
  '<div class="section book-list">'+pane(hint+(list||'<div class="block muted">'+none+'</div>'))+'</div>';
}
function editLesson(i){
 const r=library()[i],scope=r?.scope||(!withExperience()||filter===1?'personal':'project');
 const scopeText=scope==='personal'?tr("个人通用 · 可供本机其他项目使用"):tr("项目经验 · ")+safe(D.name);
 if(r?.archived){
  popup(safe(r.title),`<p class="fine">${scopeText}${tr(" · 已归档")}</p><p style="white-space:pre-wrap">${safe(r.body)}</p>`+btn('lib-restore:'+i,tr("恢复经验"),'btn primary'));return;
 }
 const field=(id,label,multi=false)=>`<label>${label}${multi?`<textarea maxlength="8000" id="lib-${id}">${safe(r?.[id])}</textarea>`:`<input maxlength="8000" id="lib-${id}" value="${safe(r?.[id])}">`}</label>`;
 const options=Object.entries(statuses()).map(([val,title])=>`<option value="${val}" ${val===(r?.status||'pending')?'selected':''}>${title}</option>`).join('');
 popup(r?tr("编辑经验"):tr("记一条经验"),`<p class="fine">${scopeText}</p>
  ${field('title',tr("标题"))+field('context',tr("什么时候适用"),true)+field('body',tr("解决办法"),true)}
  <label>${tr("验证情况")}<select id="lib-status">${options}</select></label>${field('evidence',tr("验证依据（已验证时必填）"),true)}
  <div class="flex wrap section">${btn('lib-save:'+i,tr("保存"),'btn primary')+(r?btn('lib-archive:'+i,tr("归档")):'')}
  ${r?.status==='verified'&&scope==='project'?btn('lib-promote:'+i,tr("复制到个人通用"),'link'):''}</div>`);
 dialog.dataset.scope=scope;
}
async function bookClick(a,v){
 const i=Number(v),r=library()[i];
 if(a==='lib-settings'){tab=1;goto('project');return}
 if(a==='lib-filter'){filter=i;draw();return}
 if(a==='lib-add'||a==='lib-edit'){editLesson(a==='lib-add'?-1:i);return}
 const data={action:a.slice(4),scope:r?.scope||dialog.dataset.scope,id:r?.id,expected:r?.revision};
 if(a==='lib-save'){
  data.action='experience';
  for(const key of ['title','context','body','status','evidence'])data[key]=$('#lib-'+key).value.trim();
  if(!data.title||!data.body)throw Error(tr("请填写标题和解决办法。"));
  if(data.status==='verified'&&!data.evidence)throw Error(tr("请填写验证依据。"));
  data.kind=r?.kind;
  if(data.scope==='personal'&&!confirm(tr("确认已去除敏感内容，并允许本机其他项目使用这条经验？")))return;
 }else if(a==='lib-promote'){
  if(['title','context','body','status','evidence'].some(key=>$('#lib-'+key).value.trim()!==(r[key]||'')))throw Error(tr("请先保存修改，再复制到个人通用。"));
  if(!confirm(tr("确认标题、适用条件、解决办法和验证依据都已脱敏？将复制到本机个人经验库，项目原文保留。")))return;
 }else if(!confirm(`${tr("确认")}${a==='lib-archive'?tr("归档"):tr("恢复")}「${r.title}」？`))return;
 data.confirm=true;
 if(withExperience())await change(data);
 else personalRows=await request('personal',data);
 dialog.close();
 if(a==='lib-restore'||a==='lib-save'&&filter===3)filter=0;
 if(a==='lib-promote')filter=1;
 draw();note(a==='lib-promote'?tr("已复制到个人通用"):tr("经验库已更新"));
}

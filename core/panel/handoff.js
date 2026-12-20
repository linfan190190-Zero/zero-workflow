"use strict";
// Only the selected workstream is read. Handoff is shown before the user copies it.
async function resumeClick(action,i){
 if(action==='resume-project'){
  if(!D.root){
   if(!projects.length){dialog.close();goto('folder');return}
   return chooseProject('select',projects[0].root,false);
  }
  dialog.close();
  applyState(await request('state'));tab=0;goto('project');
  if(D.memory?.active?.length!==1)return;
  i=0;
 }
 if(action==='resume-copy'){
  const field=$('#handoff-text');
  try{await navigator.clipboard.writeText(field.value);note(tr("已复制，粘贴到目标项目的新对话即可"))}
  catch{field.focus();field.select();note(tr("请按 Ctrl+C 复制"))}
  return;
 }
 const task=D.memory.active[i];
 const {handoff:r}=await request('action',{action:'resume',root:D.root,revision:D.revision,id:task.id});
 const text=[tr("请接续项目「")+D.name+tr("」中的任务「")+r.title+(english?'”.':'」。'),tr("工作目录 ")+D.root,
  tr("请先读取 Zero Workflow 的项目记忆（resume --id ")+r.id+tr("），核对当前文件和上次进度。"),
  tr("目标　")+r.goal,tr("已记录进度　")+r.summary,tr("下一步　")+r.next_action,
  ...(r.blockers||[]).map(b=>tr("待解决　")+b)].join('\n');
 popup(tr("继续上次工作"),'<p class="txt">'+tr("最近记录于 ")+safe(new Date(r.updated_at).toLocaleString(document.documentElement.lang))+
  tr("。核对后复制到新对话，不会自动发送。")+'</p><textarea id="handoff-text" readonly rows="9" aria-label="'+tr("交接内容")+'"></textarea>'+
  '<div class="flex wrap section">'+btn('resume-copy',tr("复制交接内容"),'btn primary')+btn('openFolder',tr("打开项目文件夹"))+'</div>');
 $('#handoff-text').value=text;
}

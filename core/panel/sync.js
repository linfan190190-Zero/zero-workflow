"use strict";

function projectSelection(title, intro, items, manage=false, extraFooter=''){
 const available=items.filter(item=>!item.existing).length;
 const action=manage?'sync-remove':'sync-apply';
 const choices=items.map((item,i)=>{
  const client=names[hosts.indexOf(item.last_host||item.host)];
  const meta=[client,when(item.last_used||item.updated)].filter(Boolean).join(' · ');
  const disabled=item.existing;
  return `<label class="line" style="display:flex;flex-wrap:nowrap;margin:0;cursor:${disabled?'default':'pointer'};${disabled?'color:var(--muted);background:var(--side)':''}">
   <input type="checkbox" style="width:16px;height:16px;accent-color:var(--blue);flex:none" value="${i}" ${disabled?'disabled checked':''}>
   <span class="grow" style="min-width:0">
    <b>${safe(item.name||item.root.split(/[\\/]/).pop())}</b>
    <span class="fine"> · ${safe(meta)}</span>
    <span class="txt" style="display:block;overflow-wrap:anywhere">${safe(item.root)}</span>
   </span>${disabled?'<span class="fine" style="flex:none">'+tr("已添加")+'</span>':''}
  </label>`;
 }).join('');
 const listBlock=items.length?`<div id="sync-options" style="max-height:40vh;overflow:auto;margin-top:12px">${choices}</div>`:'';
 const controls=available?`<div class="between section">${btn('sync-toggle',tr("全选"),'link')}
  <span id="sync-count" class="fine"></span>
  <button data-a="${action}" class="btn primary" ${manage?'style="background:#c33742;color:white;border-color:#c33742"':''} disabled>${manage?tr("从列表移除"):tr("添加所选项目")}</button></div>`:
  (extraFooter?'':`<div class="section">${btn('close',tr("关闭"),'btn')}</div>`);
 popup(title,intro+listBlock+controls+extraFooter);
 dialog.classList.add('modal-wide');
 const list=$('#sync-options');
 if(available&&list){
  const update=()=>{
   const count=list.querySelectorAll('input:enabled:checked').length;
   $('dialog [data-a="sync-toggle"]').textContent=count===available?tr("取消全选"):tr("全选");
   $('#sync-count').textContent=`${tr("已选 ")}${count}${english&&count===1?' item':tr(" 项")}`;
   $('dialog [data-a="'+action+'"]').disabled=!count;
  };
  list.onchange=update;
  update();
 }
 return list;
}

function manualFolderBlock(){
 return `<div class="manage-group"><h3>${tr("或手动选择项目文件夹")}</h3>
  <div class="flex wrap section" style="margin-top:10px">${btn('browse',ic('folder')+tr("从电脑选择文件夹"),'btn soft')}</div>
  <details><summary>${tr("输入完整路径")}</summary>
   <label style="margin-top:8px"><input id="directory" autocomplete="off" placeholder="${tr("项目文件夹的完整路径")}"></label>
   ${btn('manual',tr("打开项目"))}
  </details></div>`;
}

function syncPreview({token,items,duplicates,skipped,failures}, pickMode=false){
 const client=host=>names[hosts.indexOf(host)]||tr("未知客户端");
 const warnings=failures.length?`<p class="txt">${failures.map(client).join('、')}${tr(" 的部分记录暂时无法读取。")}</p>`:'';
 const count=items.filter(item=>!item.existing).length;
 const hint=english&&count===1?'Select the scanned project to add it, or choose a folder from your computer below.':count?`${tr("扫描到 ")}${count}${tr(" 个可添加的项目，勾选即可加入，也可在下方从电脑选择文件夹。")}`:
  items.length?tr("扫描到的项目均已添加，可在下方从电脑选择其他文件夹。"):tr("暂未扫描到新的项目记录，可直接从下方选择电脑文件夹。");
 const list=projectSelection(tr("添加项目"),`<p class="txt">${hint}</p>${warnings}`,items,false,manualFolderBlock());
 dialog.dataset.pick=String(pickMode);
 if(list){
  list.dataset.token=token;
  list.dataset.items=JSON.stringify(items.map(it=>it.root));
 }
}

async function openAddProjectModal(pickMode=false){
 popup(tr("添加项目"),'<p class="txt">'+tr("正在扫描本机项目记录…")+'</p>'+manualFolderBlock());
 dialog.classList.add('modal-wide');
 dialog.dataset.pick=String(pickMode);
 try{
  const preview=await post({action:'sync-start'});
  if(dialog.open)syncPreview(preview,pickMode);
 }catch{
  if(dialog.open){
   popup(tr("添加项目"),'<p class="txt">'+tr("暂未能自动扫描本机项目，请直接从电脑选择文件夹。")+'</p>'+manualFolderBlock());
   dialog.classList.add('modal-wide');
   dialog.dataset.pick=String(pickMode);
  }
 }
}

async function syncClick(a){
 if(a==='sync-start'){
  return openAddProjectModal(false);
 }
 if(a==='sync-manage'){
  const list=projectSelection(tr("项目管理"),'<p class="txt">'+tr("勾选要从本机列表移除的项目。项目文件、设置和记录会保留，之后可以重新添加。")+'</p>',projects,true);
  list.dataset.root=D.root;
  list.querySelectorAll('input').forEach((el,i)=>el.dataset.root=projects[i].root);
  return;
 }
 const list=$('#sync-options');
 if(!list)return;
 if(a==='sync-toggle'){
  const all=!!list.querySelector('input:enabled:not(:checked)');
  list.querySelectorAll('input:enabled').forEach(el=>el.checked=all);
  list.onchange();return;
 }
 const chosen=Array.from(list.querySelectorAll('input:enabled:checked'));
 if(!chosen.length)return;
 if(a==='sync-remove'){
  const roots=chosen.map(el=>el.dataset.root);
  const state=await request('action',{action:a,root:list.dataset.root,roots,confirm:true});
  dialog.close();
  applyState(state);
  goto('folder');
  note(`${tr("已从列表移除 ")}${roots.length}${english&&roots.length===1?' project':tr(" 个项目")}`);
 }else if(a==='sync-apply'){
  const pickMode=dialog.dataset.pick==='true';
  const selection=chosen.map(el=>Number(el.value));
  let roots=[];
  try{roots=JSON.parse(list.dataset.items||'[]')}catch{}
  const firstAdded=roots[selection[0]];
  const result=await post({action:a,token:list.dataset.token,selection});
  if(pickMode&&firstAdded){
   await chooseProject('select',firstAdded,true);
  }else{
   applyState(await request('state'));
   dialog.close();
   draw();
  }
  note(`${tr("已添加 ")}${result.count}${english&&result.count===1?' project':tr(" 个项目")}`);
 }
}

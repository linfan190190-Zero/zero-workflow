"use strict";
const teamUI=(()=>{
  const hostKeys = ["codex", "claude-code", "antigravity"];
  const cliKeys = ["codex-cli", "claude-cli", "agy-cli"];
  const roles = ["brain", "researcher", "builder", "reviewer"];
  const policies = ["manual", "auto", "fixed"];
  const hostName = host => names[hostKeys.indexOf(host)] || tr("暂不接入");
  function node(k) {
    const role = roles[k], s = D.settings;
    const slot = k ? D.bindings?.slots?.[role] : null;
    const enabled = !k || s.roles.includes(role);
    const native = !slot?.engine || slot.engine==="native";
    const client = native ? hostKeys.indexOf(s.host) : cliKeys.indexOf(slot.engine);
    const model = !slot?.model || slot.model === "inherit" ? tr("跟随主会话") :
      slot.model === "default" ? tr("客户端默认模型") : safe(modelLabel(D.clients[client]||{},slot.model));
    const title = client < 0 ? tr("选择客户端") : names[client]+(native?"":" CLI");
    const icon = enabled && client>=0 ? app(client,38) :
      '<span class="projectico" style="background:var(--side)">'+ic("plus")+'</span>';
    const prompt = enabled ? title : tr("选择 AI");
    const hint = !enabled ? tr("未参与") : k ? model : tr("使用当前对话的模型");
    return btn("team-role:"+k,'<div class="between"><h3>'+roleNames()[k]+'</h3>'+
      ic(k?"edit":"monitor")+'</div><div class="flex">'+icon+
      '<div class="grow"><b>'+prompt+'</b><p class="clip">'+hint+'</p></div></div>',
      "node"+(k?"":" chief"));
  }

  function dashboard(){
    const graph='<div class="network panel">'+node(0)+'<svg class="wire" viewBox="0 0 900 80" preserveAspectRatio="none"><g fill="none" stroke="#8aa3f6" stroke-width="1.4"><path d="M450 0V80M145 80V53Q145 40 158 40H742Q755 40 755 53V80"/></g><circle cx="450" cy="40" r="4.5" fill="var(--solid)" stroke="var(--bg)" stroke-width="2"/></svg><div class="grid3">'+[1,2,3].map(node).join('')+'</div></div>';
    return graph + participation() + historyList();
  }

  function roleModal(k) {
    const s = D.settings;
    if (!k || !s.host) {
      popup(tr("配置主会话"),'<p class="txt">'+tr("选择负责分工的客户端。保存后，项目会接入所选客户端，已有入口会保留。模型由当前对话决定。")+'</p>'+
        '<label>'+tr("项目客户端")+picker("lead",tr("项目客户端"),[["",tr("选择客户端")],...hostKeys.map((h,i)=>[h,names[i]])],s.host)+'</label>'+
        btn("team-lead:"+k,tr("应用到当前项目"),"btn primary"));
      return;
    }
    const role = roles[k], enabled = s.roles.includes(role);
    const slot = D.bindings?.slots?.[role] || {};
    const engines = [["native",hostName(s.host)+tr(" · 内置协作")],...cliKeys.map((c,i)=>[c,names[i]+tr(" · 命令行")])];
    popup((english?'Configure ':tr("配置"))+roleNames()[k],
      '<p class="txt">'+["",tr("只读调研，不修改项目。"),tr("在指定范围内执行任务。"),tr("只读检查，独立给出结论。")][k]+'</p>'+
      '<label>'+tr("使用哪个客户端")+picker("engine",tr("使用哪个客户端"),engines,slot.engine || "native")+'</label>'+
      '<div id="pr-model-options"></div>'+
      '<div class="section flex wrap">'+btn("team-assign:"+k,enabled?tr("应用到当前项目"):tr("启用此岗位"),"btn primary")+
      (enabled ? btn("team-disable:"+k,tr("关闭岗位")) : "")+
      (enabled && slot.engine ? btn("team-unbind:"+k,tr("恢复默认"),"link") : "")+'</div>');

    const engine=$('#pr-engine');
    engine.onchange=()=>{
      const i=cliKeys.indexOf(engine.value),current=engine.value===slot.engine;
      const node=$('#pr-model-options');
      if(i<0){
        node.innerHTML='<p class="txt">'+tr("由主会话分派，模型支持情况取决于当前客户端。")+'</p><div class="section"></div>';
        modelPicker(node.lastElementChild,hostKeys.indexOf(s.host),{optional:true,
          value:current&&slot.model!=="inherit"?slot.model:"",effort:current?slot.reasoning_effort:""});
        return;
      }
      const c=D.clients[i];
      const initialModel=current?(slot.model||'default'):(i===1?'default':(c.model||'default'));
      node.innerHTML=`<p class="txt" data-login>CLI · ${safe(loginLabel(c))}</p><div class="section"></div>`;
      modelPicker(node.lastElementChild,i,{value:initialModel,
        effort:current?slot.reasoning_effort:"",clientDefault:true});
    };
    engine.onchange();
  }
  const picker=(...args)=>dexProjects.picker(...args);
  const configure=changes=>dexProjects.configure(D.enabled,{...D.settings,...changes});
  const stages=()=>([['planning',tr("制定方案前")],['implementation',tr("开始开发时")],['verification',tr("验证成果时")],['delivery',tr("提交交付前")]]);
  const defaults={researcher:'planning',builder:'implementation',reviewer:'delivery'};
  const errors=()=>({timeout:tr("等待超时"),auth_or_verification_required:tr("需要登录或验证账号"),quota_or_rate_limit:tr("额度或频率受限"),exec_os_error:tr("客户端启动失败"),nonzero_exit:tr("客户端执行失败"),unexpected_response:tr("未收到约定的测试回执"),missing_response:tr("没有收到回复"),invalid_or_failed_response:tr("未返回有效结果")});
  const stage=r=>D.settings.stages?.[r]||defaults[r];
  const roleName=r=>roleNames()[roles.indexOf(r)];
  function participation(){
    const s=D.settings;
    if(!s.roles.length)return section(tr("工作分工"))+pane(line(ic('user')+txt(tr("目前只有主 AI 在工作"),tr("点击上方任一岗位，选择参与的 AI。启用后可以设置它什么时候加入。"))));
    const options=[[tr("由我指定"),tr("我明确要求时才调用，例如「让 Gemini 帮我检查方案」。")],[tr("让主 AI 自己决定"),tr("主 AI 在已授权范围内，选择是否需要其他岗位帮忙。")],[tr("按我的分工执行"),tr("为已开启的岗位指定参与阶段。")]];
    const rows=options.map(([t,d],i)=>btn('team-policy:'+i,txt(t,d)+(s.policy===policies[i]?'<span class="blue">'+ic('check')+'</span>':''),'line inter'));
    const fixed=s.roles.map(r=>roleName(r)+' · '+stages().find(v=>v[0]===stage(r))?.[1]).join('　');
    return section(tr("其他 AI 怎么参与工作？"),btn('team-check',tr("测试协作"),'btn'))+pane(rows.join('')+
      (s.policy==='fixed'?line(txt(tr("固定分工"),fixed),btn('team-policy:2',tr("调整阶段"),'link')):''))+
      '<p class="txt">'+tr("这些分工供主 AI 在对话中执行，保存后不会在后台自动发任务。")+'</p>';
  }
  function stageDialog(){
    popup(tr("按我的分工执行"),D.settings.roles.map(r=>`<label>${roleName(r)}${picker(r,tr("参与阶段"),stages(),stage(r))}</label>`).join('')+btn('team-stages',tr("保存分工"),'btn primary'));
  }
  const runText=r=>r.ok?tr("已收到回复"):errors()[r.error_kind]||tr("任务失败");
  function historyList(){
    const list=(D.runs||[]).map((r,i)=>{
      const meta=[roleName(r.role),modelLabel(D.clients[cliKeys.indexOf(r.engine)]||{},r.model),when(r.at),r.elapsed_seconds+tr(" 秒")].filter(Boolean);
      return btn('team-result:'+i,ic('clock')+txt(safe(r.title||tr("协作任务")),safe(meta.join(' · ')))+`<span class="${r.ok?'pill':'fine'}">${safe(runText(r))}</span>`+ic('right'),'line inter');
    });
    return section(tr("最近协作"),btn('refresh',ic('refresh')+tr("刷新"),'link'))+pane(list.join('')||'<div class="block muted">'+tr("命令行任务完成后，可以在这里查看最近的回复摘要和失败原因。")+'</div>');
  }
  function detail(r){
    const c=D.clients[cliKeys.indexOf(r.engine)]||{};
    const meta=[hostName(r.host)+' → '+(names[cliKeys.indexOf(r.engine)]||r.engine),roleName(r.role),modelLabel(c,r.model),r.effort,r.elapsed_seconds+tr(" 秒"),new Date(r.at).toLocaleString(document.documentElement.lang)];
    popup(safe(r.title||tr("协作任务")),`<p class="fine">${safe(meta.filter(Boolean).join(' · '))}</p><h3>${safe(runText(r))}</h3><p class="run-answer">${safe(r.summary||(r.ok?tr("旧记录未保存回复。"):tr("请检查配置、登录状态及当前模型权限。")))}</p>`);
  }
  let checking=false;
  function checks(){
    const choices=D.settings.roles.map(r=>[r,roleName(r)]);
    popup(tr("测试协作"),'<label>'+tr("选择岗位")+picker('test',tr("测试岗位"),choices,choices[0][0])+'</label><div id="check-info"></div>');
    const choice=$('#pr-test');
    choice.onchange=()=>{
      const slot=D.bindings.slots?.[choice.value],i=cliKeys.indexOf(slot?.engine);
      const el=$('#check-info');
      if(i<0){el.innerHTML='<p class="txt">'+tr("这个岗位使用内置协作，请在主 AI 对话中点名调用。")+'</p>';return}
      const c=D.clients[i];
      el.innerHTML=line(app(i,28)+txt(names[i],safe(modelLabel(c,slot.model))))+
        '<p class="txt">'+tr("检查配置不调用模型。发送测试会使用当前账号额度，只发送一个固定的项目去重示例，不发送项目文件。")+'</p><div class="flex wrap section">'+
        btn('team-verify',tr("检查配置"))+btn('team-run',tr("发送测试任务"),'btn primary')+'</div><p class="txt" id="check-result"></p>';
    };
    choice.onchange();
  }
  async function test(send){
    if(checking)throw Error(tr("已有测试正在进行。"));
    const role=$('#pr-test').value,slot=D.bindings.slots[role],c=D.clients[cliKeys.indexOf(slot.engine)];
    const root=D.root,output=$('#check-result');
    checking=true;
    $('#pr-test').disabled=true;
    output.textContent=send?tr("已发起测试。可关闭窗口，完成后查看最近协作。"):tr("正在检查…");
    try{
      const result=await request('collaboration',{role,root,revision:D.revision,engine:slot.engine,
        model:slot.model,effort:slot.reasoning_effort||'',confirm:send});
      if(result.runs&&D.root===root){D.runs=result.runs;if(view==='team')draw()}
      output.textContent=systemText(result.message)||(result.ok?tr("已收到测试回执，用时 ")+result.elapsed+tr(" 秒。"):errors()[result.error_kind]||tr("测试失败"));
      if(!dialog.open)note(output.textContent);
    }catch(err){output.textContent=err.message;if(!dialog.open)note(err.message)}
    finally{checking=false;const field=$('#pr-test');if(field)field.disabled=false}
  }
  async function click(action,k){
    const role=roles[k];
    switch(action){
      case 'team-role':return roleModal(k);
      case 'team-lead':{
        const host=$('#pr-lead').value;
        if(!host)throw Error(tr("请选择主会话客户端。"));
        if(host!==D.settings.host&&!await configure({host}))return;
        dialog.close();if(k)roleModal(k);return;
      }
      case 'team-assign':{
        const engine=$('#pr-engine').value;
        const opts=readModel();
        if(engine==='native'&&!opts.model)opts.model='inherit';
        if(engine!=='native'&&!opts.model)opts.model='default';
        await change({action:'assign',role,engine,...opts});
        dialog.close();note(tr("已保存")+roleNames()[k]);return;
      }
      case 'team-disable':return configure({roles:D.settings.roles.filter(r=>r!==role)});
      case 'team-unbind':
        if(confirm(tr("恢复为跟随主会话？"))){await change({action:'unbind',role});dialog.close()}return;
      case 'team-policy':return k===2?stageDialog():configure({policy:policies[k]});
      case 'team-stages':return configure({policy:'fixed',stages:Object.fromEntries(D.settings.roles.map(r=>[r,$('#pr-'+r).value]))});
      case 'team-result':return detail(D.runs[k]);
      case 'team-check':return checks();
      case 'team-run':case 'team-verify':test(action==='team-run').catch(errorMessage);return;
    }
  }
  return {dashboard,click};
})();
const teamPage=()=>dexProjects.teamShell(teamUI.dashboard);
const teamClick=(...args)=>teamUI.click(...args);

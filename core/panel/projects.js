"use strict";

// The UI keeps changes local until Save. A project revision always belongs to a
// particular directory; never reapply a previous directory's draft on another.
const dexProjects = (() => {
  const hostKeys = ["codex", "claude-code", "antigravity"];
  const drafts = new Map();
  const features=()=>([
    [tr("记住项目进度"), tr("换窗口或更换 AI 后，可以从上次保存的位置继续。"), "clock"],
    [tr("跟踪原始目标"), tr("在交付前检查成果有没有偏离最初的要求。"), "pin"],
    [tr("保持项目整洁"), tr("检查散落的文件和目录结构。"), "folder"],
    [tr("积累项目经验"), tr("保存验证过的办法，供后续工作参考。"), "book"],
    [tr("交付前检查"), tr("对照需求检查实际成果。"), "shield"],
    [tr("允许多个 Agent 协作"), tr("让其他 AI 参与调研、开发或审查。"), "team"],
    [tr("记录正式发布"), tr("保留发布版本、验证结果和回滚方式。"), "archive"]
  ]);
  const labels=()=>({
    active:tr("进行中"), blocked:tr("受阻"), completed:tr("已完成"), cancelled:tr("已取消"),
    pending_acceptance:tr("待验收"), needs_reconciliation:tr("待核对"), pass:tr("通过"),
    unconfirmed_or_changed:tr("目标未确认或已变更"), confirmed:tr("已确认"), self:tr("主会话"),
    ok:tr("正常"), warn:tr("提醒"), error:tr("异常"), info:tr("提示")
  });
  const label = value => safe(Object.hasOwn(labels(), value) ? labels()[value] : value || "");
  const eachOption = (options, current) => options.map(([value, title]) =>
    `<option value="${safe(value)}"${value === current ? " selected" : ""}>${safe(title)}</option>`).join("");
  const picker = (key, title, options, current) =>
    `<select aria-label="${title}" id="pr-${key}">${eachOption(options, current)}</select>`;
  const hostPicker = host => picker("host", tr("项目客户端"),
    [["", tr("暂不接入客户端")], ...hostKeys.map((h,i) => [h,names[i]])], host);
  const projectLink = () => btn("pr-settings", tr("前往项目设置"));
  const block = (title, text, action="") => pane(line(txt(title, text), action));
  const stamp = raw => {
    const date = new Date(raw);
    return raw && Number.isFinite(+date)
      ? date.toLocaleString(document.documentElement.lang, {dateStyle:"short",timeStyle:"short"}) : "";
  };

  function draft() {
    const saved = drafts.get(D.root);
    if (saved && saved.revision === D.revision) return saved;
    if (drafts.delete(D.root)) note(tr("项目配置已更新，已重新读取设置"));
    return {revision:D.revision, enabled:D.enabled.slice(), settings:structuredClone(D.settings)};
  }

  function updateDraft(edit) {
    const d = draft();
    edit(d);
    if (JSON.stringify(d.enabled) === JSON.stringify(D.enabled) &&
        JSON.stringify(d.settings) === JSON.stringify(D.settings)) drafts.delete(D.root);
    else drafts.set(D.root, d);
    draw();
  }

  function settingsRows({enabled, settings:s}) {
    const reviewOptions = [["self",tr("主会话自检")]];
    if (enabled.includes(6) && s.roles.includes("reviewer")) {
      reviewOptions.push(["independent",tr("独立审查")],["cross",tr("交叉审查")]);
    }
    const controls = {
      3:picker("level", tr("整洁程度"), [["loose",tr("宽松检查")],["standard",tr("常规检查")],["strict",tr("严格检查")]], s.level),
      5:picker("review", tr("审查方式"), reviewOptions, s.review),
      6:btn("pr-team", tr("配置分工")+ic("right"), "link")
    };
    const row = id => {
      const [title, message, symbol] = features()[id-1];
      const on = enabled.includes(id);
      const tip = id === 5 && on && reviewOptions.length === 1
        ? tr("当前由主会话自检。启用审查员后可选独立或交叉审查。") : message;
      return line('<span class="muted flex">'+ic(symbol)+'</span>'+txt(title,tip),
        on ? controls[id] || "" : "", sw("pr-toggle:"+id,on,title));
    };
    return [[tr("进度与文件"),1,2,3],[tr("经验与质量"),4,5],[tr("协作与发布"),6,7]]
      .map(([title,...ids]) => '<div class="group">'+title+'</div>'+pane(ids.map(row).join(""))).join("");
  }

  function settingsView(d) {
    const changed = drafts.has(D.root);
    const explanation = D.legacy ? tr("检测到旧版项目。请核对开关，确认后备份并迁移配置。")
      : !D.initialized ? tr("选择要开启的功能，保存后才会写入项目。接入客户端可让 AI 读取工作规则。")
      : d.settings.host !== D.settings.host ? (d.settings.host ? tr("保存后会为这个项目接入所选客户端，保留已有客户端。") : tr("保存后会移除本工具管理的客户端入口。"))
      : changed ? tr("修改尚未保存。关闭功能会保留已有记录。") : "";
    return settingsRows(d) +
      '<div class="between section wrap"><div class="grow fine">'+explanation+'</div><div class="flex wrap">'+
      hostPicker(d.settings.host)+(changed ? btn("pr-reset",tr("撤销"),"link") : "")+
      (changed || !D.initialized || D.legacy ? btn("pr-save",D.legacy?tr("迁移并保存"):tr("保存更改"),"btn primary") :
        '<span class="fine">'+ic("check")+tr(" 已保存")+'</span>')+'</div></div>';
  }

  function activeRows() {
    return (D.memory?.active || []).map((task,i) =>
      line(ic("clock")+txt(safe(task.title),safe(task.id)+" · "+label(task.state)+
        (task.next_action ? '<br>'+tr("下一步　")+safe(task.next_action) : "")),
      "<small>"+stamp(task.updated_at)+"</small>",btn("resume-task:"+i,tr("继续工作"),"btn soft"))).join("");
  }

  function historyRows(limit) {
    const items = [];
    function add(date, symbol, title, detail) {
      items.push({date, row:line(ic(symbol)+txt(title,detail),"<small>"+stamp(date)+"</small>")});
    }
    for (const task of D.memory?.recent_outcomes || []) {
      add(task.finished_at,"archive",safe(task.title || task.id),label(task.state)+" · "+safe(task.summary));
    }
    for (const review of D.reviews || []) {
      add(review.updated_at,"shield",tr("审查")+(review.verdict === "pass" ? tr("通过") : tr("受阻"))+" · "+safe(review.summary),
        tr("审查人　")+label(review.reviewer)+'<br>'+tr("依据　")+safe(review.evidence));
    }
    for (const release of D.releases || []) {
      add(release.updated_at,"layers",tr("发布 · ")+safe(release.summary),
        tr("产物　")+safe(release.artifact)+'<br>'+tr("验证　")+safe(release.evidence)+'<br>'+tr("回滚　")+safe(release.rollback));
    }
    const rows = items.sort((a,b) => Date.parse(b.date)-Date.parse(a.date))
      .slice(0,limit).map(i=>i.row).join("");
    return rows ? pane(rows) : block(tr("暂无记录"),tr("已开启功能中的任务归档、质量审查和发布结果会显示在这里。"));
  }

  function goalRows() {
    if (!D.enabled.includes(2)) return "";
    const g = D.goals || {}, c = g.criteria || {};
    const lines = [g.current_phase && tr("当前阶段　")+safe(g.current_phase),
      g.priority_next && tr("下一步　")+safe(g.priority_next),
      c.total ? tr("已验收 ")+safe(c.checked)+" / "+safe(c.total) : tr("尚未填写验收条件"),
      ...(c.unchecked || []).map(item=>tr("待验收　")+safe(item))].filter(Boolean);
    return section(tr("目标与验收"),btn("pr-goals",tr("切换作品"),"link"))+
      block(safe(g.workstream_id || tr("项目"))+" · "+(label(g.status) || tr("暂时无法读取")),lines.join("<br>"));
  }

  function activity() {
    const checks = (D.checks || []).filter(item=>["error","warn"].includes(item.level));
    const active = activeRows();
    return (active ? section(tr("进行中的任务"))+pane(active) : "")+goalRows()+
      section(tr("最近活动"),btn("pr-tab:3",tr("查看历史")+ic("right"),"link"))+historyRows(3)+
      section(tr("项目检查"),D.can_repair ? btn("pr-repair",tr("重建记忆索引"),"link") : "")+
      (checks.length ? pane(checks.map(item=>line(ic("shield")+txt(label(item.level),safe(systemText(item.message))))).join("")) :
        block(D.initialized ? tr("未发现异常") : tr("还未保存项目设置"),
          D.initialized ? tr("已检查当前开启的功能。") : tr("保存设置后可查看项目检查结果。")));
  }

  function memoryView() {
    if (!D.enabled.includes(1)) return block(tr("项目记忆已关闭"),tr("开启后可以在这里查看上次保存的进度。"),projectLink());
    const active = activeRows();
    const recent = (D.memory?.recent_outcomes || []).map(r=>
      line(ic("archive")+txt(safe(r.title || r.id),safe(r.summary)),"<small>"+stamp(r.finished_at)+"</small>")).join("");
    const readOnly = D.checks?.some(item=>item.code==="readonly_status_adapter");
    return (readOnly ? block(tr("已有其他工具在管理进度"),tr("为避免重复写入，Zero Dex 没有接管项目记录。")) :
      active ? pane(active) : block(tr("暂无进行中的任务"),tr("让 AI 保存一次进度，之后就能从这里接着做。")))+
      (recent ? section(tr("近期归档"))+pane(recent) : "");
  }

  function page() {
    const d = draft();
    const body = tab===1 ? settingsView(d) : D.legacy ?
      block(tr("请先核对旧版项目设置"),tr("确认迁移后可读取新版项目记录。"),projectLink()) :
      tab===0 ? activity() : tab===2 ? memoryView() : historyRows();
    return '<div style="overflow-wrap:anywhere">'+
      head(safe(D.name),safe(D.root),btn("openFolder",ic("folder")+tr("打开文件夹")))+
      '<div class="between wrap">'+seg([tr("项目动态"),tr("项目设置"),tr("项目记忆"),tr("历史记录")],tab,"pr-tab")+
      (drafts.has(D.root) ? btn("pr-saveTop",tr("保存更改"),"btn primary") :
        '<span class="small">'+(D.legacy ? tr("旧版项目") : D.initialized ? tr("仅应用于当前项目") : tr("尚未保存"))+'</span>')+
      '</div><div class="section">'+body+'</div></div>';
  }

  function teamShell(render) {
    draft();
    const header = head(tr("Agent 协作"),tr("选择项目后，点击岗位即可调整分工。"),
      btn("pick",ic("folder")+'<span class="clip" style="max-width:35vw">'+safe(D.name)+'</span>'+ic("down")));
    if (drafts.has(D.root))
      return header + block(tr("项目设置尚未保存"),tr("请先保存或撤销修改，再配置协作。"),projectLink());
    if (D.legacy || !D.enabled.includes(6))
      return header + block(D.legacy ? tr("项目使用旧版配置") : tr("这个项目尚未开启协作"),tr("可以继续由主会话独立处理。"),projectLink());
    return header + render();
  }

  async function configure(enabled, settings) {
    const adjusted = {...settings};
    if (enabled.includes(5) && adjusted.review!=="self" &&
        (!enabled.includes(6) || !adjusted.roles.includes("reviewer"))) {
      if (!confirm(tr("审查员未参与，交付前检查将改为主会话自检。继续保存吗？"))) return false;
      adjusted.review="self";
    }
    if (D.settings.host && !settings.host &&
        !confirm(tr("移除当前项目由插件管理的客户端入口？项目记录和已修改文件会保留。"))) return false;
    const list = enabled.map(id=>features()[id-1][0]).join("、") || tr("全部关闭");
    if (D.legacy && !confirm(tr("备份并迁移「")+D.name+tr("」的旧版配置？\\n本次选择　")+list)) return false;
    const current = drafts.get(D.root);
    const root = D.root;
    drafts.delete(root);
    try {
      await change({action:"configure",enabled,settings:adjusted,confirm:D.legacy});
    } catch (error) {
      if (current) drafts.set(root,current);
      throw error;
    }
    dialog.close();
    return true;
  }

  document.addEventListener("change", event => {
    const element = event.target;
    if (!["pr-host","pr-level","pr-review"].includes(element.id)) return;
    updateDraft(d=>{ d.settings[element.id.slice(3)] = element.value; });
    document.getElementById(element.id)?.focus({preventScroll:true});
  });
  window.addEventListener("beforeunload",event=>{
    if (drafts.size) { event.preventDefault(); event.returnValue=""; }
  });

  async function click(action, value) {
    const k = Number(value), d = draft(), s = D.settings;
    switch (action) {
      case "pr-tab":
        tab=k;
        draw();
        return;
      case "pr-settings":
        tab=1;
        goto("project");
        return;
      case "pr-toggle":
        updateDraft(current=>{
          current.enabled = current.enabled.includes(k) ?
            current.enabled.filter(v=>v!==k) : [...current.enabled,k].sort((a,b)=>a-b);
        });
        $('[data-a="pr-toggle:'+k+'"]')?.focus({preventScroll:true});
        return;
      case "pr-reset":
        drafts.delete(D.root);
        draw();
        return;
      case "pr-saveTop":
      case "pr-save":
        if (await configure(d.enabled,d.settings)) note(tr("项目设置已保存"));
        return;
      case "pr-team":
        if (drafts.has(D.root) || D.legacy) {
          if (!confirm(tr("配置分工前需要保存本次项目设置，继续吗？"))) return;
          if (!await configure(d.enabled,d.settings)) return;
        }
        goto("team");
        return;
      case "pr-repair":
        if (confirm(tr("使用现有任务文件重建当前项目的进度索引？"))) {
          await change({action:"repair",confirm:true});
          note(tr("已重建索引"));
        }
        return;
      case "pr-goals":
        popup(tr("查看作品目标"),'<label>'+tr("作品编号")+'<input id="pr-id" placeholder="'+tr("留空查看项目目标")+'" value="'+
          safe(D.goals?.workstream_id || "")+'"></label>'+btn("pr-go",tr("查看"),"btn primary"));
        return;
      case "pr-go":
        await change({action:"goals",id:$("#pr-id").value.trim()});
        dialog.close();
        return;
    }
  }

  return {page, teamShell, click, configure, picker};
})();

function projectPage() { return dexProjects.page(); }
async function projectClick(a,k) { return dexProjects.click(a,k); }

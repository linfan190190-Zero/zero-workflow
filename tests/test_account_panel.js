// Exercise the panel actions without a browser, real profiles or client processes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

test('switch discards old identity, quota and late replies until the new login is confirmed', async () => {
  const a = {ref:'a', name:'A', active:true};
  const b = {ref:'b', name:'B', active:false, switchable:true};
  const oldQuota = {available:true, windows:[{used_pct:11, remaining_pct:89}]};
  const box = accounts => ({available:true, clients:[{accounts}]});
  const client = {cli:true, auth:{state:'in',email:'a@example.org'}, quota:oldQuota};
  const D = {clients:[client], box:box([a,b])};
  const identity = value => value || '';
  const join = (...args) => args.join('');
  const noop = () => {};
  let resolveQuota, resolveProbe, nextProbe;
  const oldProbe = new Promise(resolve => {resolveProbe=resolve});
  const lateQuota = new Promise(resolve => {resolveQuota=resolve});
  nextProbe = oldProbe;
  const context = vm.createContext({
    D, box:0, view:'box', english:false, Event, EventTarget, names:['Codex'],
    safe:identity, tr:identity, systemText:identity, btn:join, line:join, pane:identity,
    quotaTone:noop, quotaWindowLabel:noop, quotaReset:noop, ic:noop, app:noop,
    head:noop, seg:noop, popup:noop, draw:noop, setTimeout:noop, note:noop,
    post:async ({action}) => {
      if(action==='probe')return nextProbe;
      if(action==='profile-quota')return lateQuota;
      assert.equal(action,'profile-switch');
      nextProbe={auth:{state:'out'}};
      return {switched:true,is_fresh_blank_slot:true};
    },
    request:async () => ({
      clients:[{cli:true}], box:box([{...a,active:false},{...b,active:true}])
    })
  });
  const run = code => vm.runInContext(code,context);
  for(const file of ['catalog.js','box.js']){
    run(fs.readFileSync(path.join(__dirname,'../core/panel',file),'utf8'));
  }
  assert.match(run('boxPage()'), /89%/);
  const pendingProbe = run('probeClient(0,true)');
  await run("boxClick('box-quota-all')");
  await run("boxClick('box-switch','1')");
  resolveProbe({auth:client.auth,quota:oldQuota});
  resolveQuota({results:{current:oldQuota}});
  await pendingProbe;
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(D.clients[0].auth.state,'out');
  assert.ok(!D.clients[0].quota);
  assert.doesNotMatch(run('boxPage()'), /89%|a@example/);
  nextProbe = {auth:{state:'in',email:'b@example.org'},quota:{available:true,windows:[{used_pct:77,remaining_pct:23}]}};
  await run('probeClient(0,true)');
  assert.match(run('boxPage()'), /23%/);
});

for(const order of [[0,1],[1,0]]){
  test('Claude switch and Codex quota keep the newest registry, reply order '+order, async () => {
    const next = () => new Promise(resolve => setImmediate(resolve));
    const noop = () => {};
    const registry = revision => ({revision, available:true, clients:[
      {accounts:[{name:'Codex',ref:'0',active:true}]},
      {accounts:[{name:'A',ref:'a',active:!revision},
        {name:'B',ref:'b',active:!!revision,switchable:!revision,auth_state:'pending',snapshot:true}]}
    ]});
    const D = {clients:[{auth:{state:'in'}},{auth:{state:'in'}}], box:registry(0)};
    const requests = [];
    let finishQuota;
    const context = vm.createContext({
      D, box:0, english:false, view:'box', names:['Codex','Claude'], draw:noop,
      note:noop, probeClient:noop, btn:noop, tr:x=>x, safe:x=>x, popup:noop,
      request:() => new Promise(resolve => requests.push(resolve)),
      post:async ({action}) => {
        if(action==='profile-quota')return new Promise(resolve => {finishQuota=resolve});
        assert.equal(action,'profile-switch');
        return {switched:true,is_fresh_blank_slot:false,name:'B'};
      }
    });
    vm.runInContext(fs.readFileSync(path.join(__dirname,'../core/panel/box.js'),'utf8'),context);
    const click = vm.runInContext('boxClick',context);
    await click('box-quota-all');
    await click('box-client','1');
    const switching = click('box-enter-login','1');
    await next();
    assert.equal(requests.length,1);
    finishQuota({updated:1,results:{}});
    await next();
    assert.equal(requests.length,2);
    for(const i of order){
      requests[i]({clients:[{cli:true},{cli:true}],box:registry(i+1)});
      await next();
    }
    await switching;
    assert.equal(D.box.revision,2);
    assert.equal(D.clients[1].cli,true);
    assert.ok(!D.clients[1].auth);
    assert.equal(D.clients[0].auth.state,'in');
  });
}

test('an older workspace read cannot undo a completed switch', async () => {
  const D = {clients:[{auth:{state:'in'}},{}],box:{revision:0}};
  const context = vm.createContext({D,request:async () => ({clients:[{},{}], box:{revision:1}})});
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../core/panel/box.js'),'utf8'),context);
  const workspace = context.beginDesktopRead();
  D.clients[0] = {auth:null};
  const switched = context.beginDesktopRead();
  switched.apply({clients:[{cli:true},{}],box:{revision:2}},{switchedIndex:0});
  workspace.apply(await workspace.response,{workspace:true});
  assert.equal(D.box.revision,2);
  assert.equal(D.clients[0].cli,true);
});

test('English switch warnings distinguish incomplete rollback and preserve the recovery path', () => {
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../core/panel/language.js'),'utf8'),context);
  vm.runInContext('english=true',context);
  const message = context.systemText('切换环境失败（写入失败），且自动回滚未完全成功（恢复失败），原账号快照保存在 D:/账号/a。');
  assert.match(message,/rollback was incomplete/i);
  assert.ok(message.includes('D:/账号/a'));
  assert.match(context.systemText('部分共享配置恢复受限，请检查 Skills 与 MCP 目录。'),/Skills and MCP/);
});

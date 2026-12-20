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

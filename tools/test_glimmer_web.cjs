// Offline companion for the real browser smoke test. No server or model needed.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {test} = require('node:test');
const assert = require('node:assert/strict');
const web = path.join(__dirname, '..', 'serve', 'web');
const src = fs.readFileSync(path.join(web, 'app.js'), 'utf8');
const html = fs.readFileSync(path.join(web, 'index.html'), 'utf8');

function setup(health) {
  const bar = {hidden:true,dataset:{}};
  const pick = {
    hidden:true, dataset:{}, options:['auto','off','on'].map(value => ({value})),
    setAttribute(k,v) { this[k] = v; }
  };
  const note = {};
  const ids = {'glimmer-speed':bar, 'glimmer-mode':pick, 'glimmer-status':note};
  const ctx = {
    $: name => ids[name], health, lastMetrics:{engine:{}},
    t8Text:(zh,en) => zh
  };
  const fragment = src.slice(src.indexOf('let glimmerTurn = null;'), src.indexOf('function renderSmart('));
  vm.runInNewContext(fragment, ctx);
  return {bar, pick, note, ctx, render(info) {
    ctx.lastMetrics.engine.glimmer_acceleration = info;
    ctx.renderGlimmer(info);
  }};
}

const local = {t8_comfy:true, t8_glimmer_cpu:true, glimmer_policy:'auto', model:'glimmer'};

test('normal chat and external queue do not advertise local execution', () => {
  const x = setup({});
  x.render({actual:'verified',verified_batches:2});
  assert.equal(x.bar.hidden,true);
  x.ctx.health = {t8_comfy:true};
  x.render({actual:'unconfirmed',requested:'on'});
  assert.equal(x.bar.hidden,false);
  assert.equal(x.pick.hidden,true);
  assert.match(x.note.textContent,/未回传/);
  x.render({actual:'regular',requested:'off'});
  assert.equal(x.bar.hidden,true);
});

test('UI requires verified batches and preserves the next request policy', () => {
  const x = setup({...local});
  x.render({stage:'idle'});
  assert.equal(x.pick.value,'auto');
  assert.equal(x.pick.hidden,false);
  assert.equal(x.bar.hidden,false);
  x.render({stage:'decode',requested:'auto',reason:'trial',verified_batches:0});
  assert.doesNotMatch(x.note.textContent,/已执行/);
  for (const width of [8,16]) {
    x.render({stage:'done',requested:'auto',actual:'verified',verified_batches:4,verification_rows:width});
    assert.match(x.note.textContent,/已执行 DFlash/);
    assert.match(x.note.textContent,new RegExp('M' + width));
    assert.match(x.note.textContent,/验证 4 批/);
  }
  x.pick.value='off';
  x.pick.onchange();
  assert.match(x.note.textContent,/仅用主模型/);
  x.render({stage:'done',requested:'auto',actual:'verified',verified_batches:16});
  assert.equal(x.pick.value,'off');
  assert.doesNotMatch(x.note.textContent,/已执行/);
  x.ctx.t8Text=(zh,en) => en;
  x.render({stage:'done',requested:'off',verified_batches:0});
  assert.match(x.note.textContent,/Regular/);
  assert.match(x.pick.options[1].textContent,/Off/);
});

test('fallback, aborted, unobserved and incompatible states stay visible', () => {
  const x = setup({...local});
  x.render({requested:'auto',actual:'fallback',stage:'done',reason:'slow_draft',verified_batches:3});
  assert.equal(x.bar.dataset.fallback,'true');
  assert.match(x.note.textContent,/切回普通推理/);
  assert.match(x.note.textContent,/验证 3 批/);
  x.render({requested:'auto',stage:'done',reason:'not_executed',actual:'fallback',verified_batches:0});
  assert.match(x.note.textContent,/未执行/);
  x.render({stage:'idle',compatible:false});
  assert.match(x.note.textContent,/不兼容/);
  x.render({stage:'aborted'});
  assert.match(x.note.textContent,/中止/);
});

test('controls are hidden before health arrives and scoped to CPU requests', () => {
  for (const id of ['glimmer-speed','glimmer-mode','glimmer-status'])
    assert.equal(html.split('id="' + id + '"').length,2);
  assert.match(html,/id="glimmer-speed" hidden/);
  assert.match(src,/if \(health\.t8_glimmer_cpu\) body\.glimmer_draft = \$\('glimmer-mode'\)\.value/);
  assert.match(src,/\$\('glimmer-mode'\)\.disabled = on/);
});

test('turn cache opts in per chat, rotates on navigation, never crosses to an external engine', () => {
  const calls = [];
  const reuse = {checked:false};
  const ctx = {
    $:id => id === 'glimmer-reuse' ? reuse : undefined,
    health:{...local, glimmer_turn_cache:true},
    messages:[{}],
    fetch:(path,req)=>{calls.push([path, JSON.parse(req.body)]); return Promise.resolve();},
    headers:()=>({}), crypto:require('node:crypto').webcrypto
  };
  vm.runInNewContext(src.slice(src.indexOf('let glimmerTurn = null;'),src.indexOf('function renderGlimmer(')),ctx);
  assert.equal(ctx.glimmerSession(),undefined);
  reuse.checked=true;
  const a=ctx.glimmerSession();
  assert.match(a,/^[0-9a-f]{32}$/);
  ctx.messages.push({}); assert.equal(ctx.glimmerSession(),a);
  ctx.messages=[{}];
  const b=ctx.glimmerSession();
  assert.notEqual(b,a);
  assert.deepEqual(calls,[['v1/glimmer/forget',{glimmer_cache_id:a}]]);
  ctx.forgetGlimmerTurn();
  assert.equal(calls[1][1].glimmer_cache_id,b);
  ctx.health={t8_comfy:true}; assert.equal(ctx.glimmerSession(),undefined);
  ctx.health=local; assert.equal(ctx.glimmerSession(),undefined);
  assert.match(html,/id="glimmer-reuse-group" hidden/);
  assert.match(html,/id="glimmer-reuse" type="checkbox"/);
});

// Read-only reader regression scenarios against the current single-panel UI.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync(process.argv[2], 'utf8');
const scenario = process.argv[3];
const data = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'));
class Element {
  constructor() { this.children = []; this._text = ''; this.value = ''; this.checked = false; }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(node => node.textContent).join(''); }
  set innerHTML(_) { throw Error('Unsafe HTML insertion'); }
  set outerHTML(_) { throw Error('Unsafe HTML replacement'); }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; this._text = ''; }
  setAttribute(name, value) { this[name] = value; }
  addEventListener() {}
  focus() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
}
const markup = html.split('<script>', 1)[0];
const nodes = new Map([...markup.matchAll(/\bid="([^"]+)"/g)].map(match => [match[1], new Element()]));
const get = id => nodes.get(id) || null;
assert.equal(get('attempts'), null);
assert.equal(get('export-evidence'), null);
assert.equal(get('include-evidence'), null);
const calls = [];
let snapshotReads = 0;
const api = {
  discover_models: async () => ({ok:true, pending:true}),
  snapshot: async () => { snapshotReads++; return structuredClone(data); },
  evidence: async (...args) => { calls.push(['evidence', ...args]); throw Error('Polling/export must not request manual evidence'); },
  download_logs: async (...args) => { calls.push(['download_logs', ...args]); return {ok:true, message:'Export saved'}; }
};
const document = {getElementById:get, createElement:() => new Element(), hidden:false, addEventListener() {}};
const listeners = {};
let poll;
const context = vm.createContext({document, window:{pywebview:{api}, addEventListener:(name, callback) => { listeners[name] = callback; }},
  setInterval(callback, ms) { if (ms === 4000) poll = callback; }});
vm.runInContext(html.split('<script>')[1].split('</script>')[0], context);
const render = () => vm.runInContext('render(' + JSON.stringify(data) + ')', context);
const flush = async () => new Promise(resolve => setImmediate(resolve));
(async () => {
  await listeners.pywebviewready(); await flush(); render();
  if (scenario === 'snapshot') {
    assert.equal(get('run-task').textContent, '1 / 1');
    assert.notEqual(get('run-status').textContent, 'Completed');
    assert.equal(calls.length, 0, 'Polling must not read evidence bodies');
    const before = snapshotReads;
    await poll(); await flush();
    assert.equal(snapshotReads, before + 1);
    await get('download-logs').onclick(); await flush();
    assert.deepEqual(calls, [['download_logs']]);
  } else if (scenario === 'current') {
    data.state.pending_checkpoint = {task:'one'}; data.state.status = 'checkpointing'; render();
    assert.equal(get('run-task').textContent, '1 / 1');
    assert.equal(get('run-status').textContent, 'Awaiting recovery');
    data.state.status = 'completed'; data.state.completed = ['one'];
    data.summary.completion_confirmed = false; render();
    assert.notEqual(get('run-status').textContent, 'Completed', 'A checkpoint alone cannot certify completion');
    delete data.state.pending_checkpoint; data.summary.completion_confirmed = true; render();
    assert.equal(get('run-status').textContent, 'Completed');
  } else if (scenario === 'evidence') {
    const origin = data.root;
    data.controller.batch = {parent:'other', selected:'other/current', ready:true};
    await poll(); await flush();
    assert.equal(vm.runInContext('latest.root', context), origin);
    assert.equal(calls.length, 0);
    assert.equal(get('download-logs').disabled, false);
    await get('download-logs').onclick(); await flush();
    assert.deepEqual(calls, [['download_logs']], 'Automatic export takes no client evidence paths or current batch');
    for (const node of nodes.values()) {
      assert(!node.href, 'Missing/unsafe evidence must not become clickable links');
      assert(!node.textContent.includes('../secret.txt'));
    }
    data.exists = false; await poll(); await flush();
    assert.equal(get('download-logs').disabled, true);
  } else if (scenario === 'nulls') {
    for (const value of [null, undefined]) {
      data.task_count = value; data.controller.task_count = value;
      data.state.current_task = null; data.summary.current = null; render();
      assert.equal(get('run-task').textContent, '-- / --');
    }
    data.task_count = 0; data.summary.current = 0; render();
    assert.equal(get('run-task').textContent, '0 / 0', 'A real zero must survive null fallback');
  } else if (scenario === 'text') {
    const payload = '<img src=x onerror=globalThis.injected=true>';
    data.controller.plan = payload; data.controller.selection_error = payload;
    data.files = [{path:payload, status:'available'}]; render();
    assert.equal(get('plan-path').textContent, payload);
    assert(get('progress-error').textContent.includes(payload));
    for (const id of ['plan-path', 'progress-error']) {
      assert.equal(get(id).children.length, 0, 'Payload must remain text, not elements');
    }
    api.download_logs = async () => { calls.push(['download_logs']); return {ok:true, message:payload}; };
    await get('download-logs').onclick(); await flush();
    assert.equal(get('message').textContent, payload);
    assert.equal(get('message').children.length, 0);
    assert.equal(vm.runInContext('globalThis.injected', context), undefined);
  } else { throw Error('Unknown reader scenario: ' + scenario); }
  console.log('Reader scenario passed: ' + scenario);
})().catch(error => { console.error(error); process.exitCode = 1; });

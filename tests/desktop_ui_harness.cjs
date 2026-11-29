// Runs the actual embedded dashboard JavaScript against a deliberately tiny DOM.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this._text = ''; this.disabled = false; }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
  set innerHTML(value) { throw Error('Untrusted HTML insertion'); }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; this._text = ''; }
  setAttribute(name, value) { this[name] = value; }
  focus() { document.activeElement = this; }
  setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }
  addEventListener() {}
  showModal() { this.open = true; this.focus(); }
  close() { this.open = false; }
  contains(target) { return this === target || this.children.some(child => child.contains?.(target)); }
}
const markup = fs.readFileSync(process.argv[3], 'utf8');
const ids = new Set([...markup.matchAll(/id="([^"]+)"/g)].map(match => match[1]));
const nodes = new Map();
const get = id => { assert(ids.has(id), 'Missing DOM node: ' + id); if (!nodes.has(id)) nodes.set(id, new Element(id)); return nodes.get(id); };
get('audit-model').value = '';
get('audit-result').textContent = 'Not audited';
get('audit-result').className = 'pill muted';
const document = {getElementById: get, createElement: tag => new Element(tag),
  createTextNode: text => ({textContent: String(text)})};
get('configuration').hidden = true;
let data = {root:'', exists:false, empty:true, state:null, events:[], event_errors:[],
  controller:{models:[{model:'explicit-auditor', displayName:'Auditor', efforts:['low','high'], default:'high'},
    {model:'real-fast', displayName:'Fast', efforts:['minimal','medium'], default:'minimal'},
    {model:'real-reviewer', displayName:'Reviewer', efforts:['high','xhigh'], default:'high'}], active:false, uncertain:false, repo:null, plan:null, logs:null, resume_ready:false, start_ready:false,
    preflight:{branch:'feature/ui', clean:true, errors:[]}}};
const discoveredModels = data.controller.models;
data.controller.models = [];
const calls = [];
let launchResult = {ok:false, cancelled:true};
let failStatus = false;
let snapshotReads = 0;
let pendingSnapshot = null;
const batches = new Set(['C:/batches/Existing batch']);
const api = {
  discover_models: async () => { calls.push(['discover_models']); return {ok:true, pending:true}; },
  save_model_preferences: async preferences => { calls.push(['save_model_preferences', preferences]); data.controller.model_preferences = preferences; return {ok:true}; },
  choose_batch_parent: async () => ({ok:true, path:'C:/batches'}),
  create_batch: async (parent, name) => { calls.push(['create_batch', parent, name]); batches.add(parent + '/' + name); return {ok:true, path:parent + '/' + name, message:'Batch created. Save to use it.'}; },
  batch_draft_status: async (parent, name) => batches.has(parent + '/' + name) ? {ready:true} : {ready:false,error:'Choose or create a valid batch, then Save.'},
  save_batch: async (parent, selected) => { calls.push(['save_batch', parent, selected]); data.controller.batch = {parent, selected, ready:true}; return {ok:true}; },
  apply_configuration: async profile => { calls.push(['apply_configuration', profile]); data.controller.configuration_ready = true; data.controller.configuration = profile; data.controller.model_preferences = {model_audit:profile.model_audit, effort_audit:profile.effort_audit, model_a:profile.model_a, effort_a:profile.effort_a, model_b:profile.model_b, effort_b:profile.effort_b}; return {ok:true}; },
  snapshot: async () => { snapshotReads++; if (pendingSnapshot) await pendingSnapshot; if (failStatus) throw Error('status unavailable'); return structuredClone(data); },
  select_plan: async (...args) => { calls.push(['select_plan', ...args]); data.controller.plan = 'C:\\plans\\task.json'; data.controller.repo = 'C:/project'; data.controller.start_ready = true; return {ok:true}; },
  start: async (...args) => { calls.push(['start', ...args]); if (launchResult.ok) { data.controller.active = true; data.controller.logs = data.root = 'C:\\runs\\one'; data.exists = true; data.empty = false; } return launchResult; },
  start_audit: async (...args) => { calls.push(['start_audit', ...args]); return launchResult; },
  start_correcting_audit: async (...args) => api.start_audit(...args),
  stop_after_task: async (...args) => { calls.push(['stop_after_task', ...args]); data.controller.stop_requested = true; return {ok:true}; },
  resume: async (...args) => { calls.push(['resume', ...args]); data.controller.active = true; data.controller.resume_ready = false; return {ok:true}; },
};
const listeners = {};
let poll;
let tick;
let now = Date.parse('2026-10-25T12:00:00Z');
const documentListeners = {};
document.addEventListener = (name, callback) => { documentListeners[name] = callback; };
const newContext = () => vm.createContext({document, window:{pywebview:{api}, addEventListener:(name, callback) => { listeners[name] = callback; }},
  Date: class extends Date { static now() { return now; } },
  setInterval:(callback, ms) => { if (ms === 1000) tick = callback; else { assert.equal(ms, 4000); poll = callback; } }});
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), newContext());
const flush = async () => { await new Promise(resolve => setImmediate(resolve)); };
const click = async id => { await get(id).onclick(); await flush(); };
(async () => {
  const scenario = process.argv[4];
  if (scenario?.startsWith('desktop-')) {
    data.controller.models = structuredClone(discoveredModels);
    const preferences = {model_audit:'explicit-auditor',effort_audit:'low',model_a:'real-fast',effort_a:'medium',model_b:'real-reviewer',effort_b:'xhigh'};
    data.controller.model_preferences = preferences;
    data.controller.batch = {parent:'C:/batches',selected:null,ready:false,error:'Choose or create a batch, then Save.'};
    await listeners.pywebviewready(); await flush();
    if (scenario === 'desktop-model-labels') {
      for (const id of ['audit-model','model-a','model-b']) {
        assert.deepEqual(get(id).children.map(x => x.textContent), ['Auditor','Fast','Reviewer']);
        assert.deepEqual(get(id).children.map(x => x.value), discoveredModels.map(x => x.model));
      }
    } else if (scenario === 'desktop-reasoning-reopen') {
      assert(!get('effort-audit').disabled); assert.equal(get('effort-audit').value, 'low');
      get('effort-audit').value = 'high'; get('effort-audit').onchange();
      get('effort-audit').value = 'low'; get('effort-audit').onchange();
      await click('save-models'); assert.equal(data.controller.model_preferences.effort_audit, 'low');
      vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), newContext());
      await listeners.pywebviewready(); await flush();
      assert.equal(get('effort-audit').value, 'low');
      assert.equal(get('model-a').value, 'real-fast');
    } else if (scenario === 'desktop-incompatible-effort') {
      get('audit-model').value = 'real-fast'; get('audit-model').onchange();
      assert.equal(get('effort-audit').value, ''); assert(get('save-models').disabled);
      assert(get('effort-audit').children.find(x => x.value === '').disabled);
      get('effort-audit').value = 'medium'; get('effort-audit').onchange();
      await click('save-models'); assert.equal(data.controller.model_preferences.model_audit, 'real-fast');
      assert.equal(data.controller.model_preferences.effort_audit, 'medium');
      data.controller.models[1].efforts = ['future_effort']; data.controller.models[1].default = 'future_effort';
      await poll(); assert.equal(get('effort-audit').value, '');
      get('effort-audit').value = 'future_effort'; get('effort-audit').onchange();
      get('effort-a').value = 'future_effort'; get('effort-a').onchange();
      await click('save-models'); assert.equal(data.controller.model_preferences.effort_audit, 'future_effort');
    } else if (scenario === 'desktop-missing-models') {
      data.controller.models = discoveredModels.slice(1); await poll();
      assert.equal(get('audit-model').value, ''); assert(get('effort-audit').disabled);
      assert(get('audit-model').children[0].disabled); assert(get('save-models').disabled);
      data.controller.models = []; data.controller.catalog_error = 'Discovery failed'; await poll();
      assert.equal(get('audit-model').children.length, 1); assert(get('save-models').disabled);
      assert.match(get('catalog-status').textContent, /Discovery failed/);
      assert.equal(get('configuration-readiness').textContent, '', 'Discovery has one owning warning');
      assert.equal(get('model-preferences-status').textContent, '');
      assert.equal(data.controller.model_preferences.model_audit, 'explicit-auditor');
    } else if (scenario === 'desktop-duplicate-safe-text') {
      data.controller.models[0].displayName = data.controller.models[1].displayName = '<img onerror=bad()>';
      await poll(); assert.match(get('configuration-readiness').textContent, /ambiguous/);
      assert.equal(get('audit-model').children[0].textContent, '<img onerror=bad()>');
      assert.notEqual(get('audit-model').children[0].value, get('audit-model').children[1].value);
      assert.equal(get('audit-model').children[0].title, 'explicit-auditor');
      assert.equal(get('audit-model').children[0]['aria-label'], '<img onerror=bad()>; model ID explicit-auditor');
    } else if (scenario === 'desktop-batch-lifecycle') {
      assert.match(get('batch-status').textContent, /Choose or create/);
      assert(!get('configuration-readiness').textContent.includes('batch'));
      get('batch-name').value = 'New'; get('batch-name').oninput(); await flush();
      await click('create-batch'); assert.equal(data.controller.batch.selected, null);
      assert.match(get('batch-status').textContent, /Save to use/);
      assert((await api.batch_draft_status('C:/batches', 'New')).ready);
      const assertOneDraftNotice = () => {
        const notices = ['batch-status','configuration-status','configuration-readiness','model-preferences-status','message']
          .map(id => get(id).textContent).filter(Boolean);
        assert.equal(notices.length, 1, 'Pending-save draft has one owning local notice');
        assert.match(notices[0], /Save to use/);
        assert(!/unavailable|Choose or create/i.test(notices[0]), 'No obsolete missing-batch warning');
      };
      assertOneDraftNotice();
      await poll(); await click('nav-dashboard'); await click('nav-configuration');
      assert.match(get('batch-status').textContent, /Save to use/);
      assertOneDraftNotice();
      assert.equal(get('configuration-status').textContent, ''); assert.equal(get('message').textContent, '');
      await click('save-batch'); assert.equal(data.controller.batch.selected, 'C:/batches/New');
      await poll(); assert(!get('batch-status').textContent.includes('Save to use'));
      assert(!/unavailable|Choose or create/i.test(get('batch-status').textContent));
      now += 6000; tick(); await poll(); assert.equal(get('batch-status').textContent, '');
      vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), newContext());
      await listeners.pywebviewready(); await flush();
      assert.equal(get('batch-name').value, 'New'); assert.equal(get('batch-status').textContent, '');
    } else if (scenario === 'desktop-batch-errors') {
      get('batch-name').value = '../invalid'; get('batch-name').oninput(); await flush();
      assert.match(get('batch-status').textContent, /valid batch/);
      api.create_batch = async () => ({ok:false,error:'Create denied'});
      await click('create-batch'); await poll(); assert.equal(get('batch-status').textContent, 'Create denied');
      get('batch-name').value = 'Existing batch'; get('batch-name').oninput(); await flush();
      api.save_batch = async () => ({ok:false,error:'Save denied'});
      await click('save-batch'); await poll(); assert.equal(get('batch-status').textContent, 'Save denied');
      await click('save-models'); assert.equal(get('batch-status').textContent, 'Save denied');
      assert.equal(data.controller.model_preferences.effort_audit, 'low');
      batches.delete('C:/batches/Existing batch'); get('batch-name').oninput(); await flush(); await poll();
      assert.match(get('batch-status').textContent, /valid batch/);
      assert(!get('model-preferences-status').textContent.includes('batch'));
    } else if (scenario === 'desktop-warning-lifetime') {
      data.controller.preflight.errors = ['Security blocker <script>']; data.controller.repo = 'C:/repo';
      await poll(); const blocker = get('progress-error').textContent;
      now += 60000; tick(); await poll(); await click('nav-configuration'); await click('nav-dashboard');
      assert.equal(get('progress-error').textContent, blocker);
      assert.equal(blocker.split('Security blocker').length - 1, 1);
      await click('save-models'); assert.equal(get('configuration-status').className, 'notice green');
      now += 6000; tick(); assert.equal(get('configuration-status').textContent, '');
      assert.equal(get('progress-error').textContent, blocker);
      data.controller.preflight.errors = []; await poll(); assert(!get('progress-error').textContent.includes('Security blocker'));
      failStatus = true; await poll(); assert.match(get('message').textContent, /Could not load status/);
      failStatus = false; await poll(); assert.equal(get('message').textContent, '');
      data.controller.batch = {parent:'C:/batches',selected:'C:/batches/Saved',ready:true};
      get('batch-name').value = 'Saved'; await poll();
      api.choose_batch_parent = async () => ({ok:false,cancelled:true});
      await click('choose-batch-parent');
      assert.equal(get('batch-status').className, 'notice muted');
      now += 6000; tick(); assert.equal(get('batch-status').textContent, '');
    } else if (scenario === 'desktop-stages-counters') {
      for (const [status, rewrites, expected] of [['reserved',0,'Auditing'],['audit_invoking',0,'Auditing'],['rewrite_invoking',1,'Correcting 1/5'],['audit_invoking',1,'Re-auditing'],['rewrite_invoking',5,'Correcting 5/5'],['exhausted',5,'Blocked'],['stopped',2,'Stopped']]) {
        data.controller.audit = {correction:{status,rewrites}}; await poll(); assert.equal(get('audit-result').textContent, expected);
      }
      data.controller.audit = {status:'APPROVE',verified:true,correction_ready:true,correction:{status:'approved',rewrites:1}};
      data.controller.plan = 'C:/batches/Saved/01_Plans/Plan_revision.json';
      data.controller.configuration_ready = true;
      data.controller.start_ready = true;
      await poll(); assert.equal(get('audit-result').textContent, '\u2713 Approved');
      assert.equal(get('audit-result').className, 'pill green');
      assert.equal(get('audit-error').textContent, '');
      assert(!get('start').disabled, 'Durably validated correction can continue through Start');
      await click('start'); assert.deepEqual(calls.at(-1), ['start', 3, false]);
      data.controller.active = true; data.task_count = 2;
      data.state = {status:'stopped',completed:['one','two'],current_task:null};
      for (const stage of ['Running','Sandbox Testing','Sandbox Fix 1/5','Reviewing Fix','Sandbox Retesting','Publishing']) {
        data.summary = {stage,current:2,start_utc:'2026-10-25T11:00:00Z'}; await poll();
        assert.equal(get('run-status').textContent, stage); assert.equal(get('run-task').textContent, '2 / 2');
        assert.equal(get('run-time').textContent, '01:00:00');
      }
      data.controller.active = false; data.summary.verification_status = 'passed'; data.summary.verification_confirmed = true; data.state.publication = {outcome:'pending',finished_utc:'2026-10-25T12:00:00Z'};
      await poll(); assert.match(get('run-status').textContent, /publication failed/);
      data.state = {status:'completed'}; data.summary.completion_confirmed = false;
      await poll(); assert.notEqual(get('run-status').textContent, 'Completed');
      data.summary.completion_confirmed = true; await poll(); assert.equal(get('run-status').textContent, 'Completed');
    } else throw Error('Unknown desktop scenario');
    console.log('UI06 desktop scenario passed: ' + scenario); return;
  }
  if (scenario) {
    const refs = [
      {ref:'refs/heads/main', sha:'a'.repeat(40)},
      {ref:'refs/heads/unpublished', sha:'b'.repeat(40)},
      {ref:'refs/remotes/origin/main', sha:'c'.repeat(40)},
      {ref:'refs/remotes/origin/feature/remote', sha:'d'.repeat(40)}
    ];
    data.controller.repo = 'C:/selected'; data.controller.repository = 'owner/repo';
    data.controller.github = {ok:true, branch:'feature/current', refs};
    api.github_repositories = async () => { calls.push(['github_repositories']); return {ok:true, available:true, repositories:['owner/repo']}; };
    api.github_branches = async repo => { calls.push(['github_branches', repo]); return data.controller.github; };
    api.select_github_ref = async (...args) => {
      calls.push(['select_github_ref', ...args]);
      data.controller.github.branch = args[1]; data.controller.start_ready = false;
      data.controller.audit = {status:'Not audited'};
      return {ok:true, selection:{branch:args[1]}};
    };
    api.save_publication_preference = async value => { calls.push(['save_publication_preference', value]); data.controller.publication_preference = value; return {ok:true}; };
    await listeners.pywebviewready(); await flush();
    if (scenario === 'discovery') {
      await click('github-discover');
      assert.deepEqual(get('github-discovered').children.map(x => x.value), ['owner/repo']);
      assert.match(get('github-status').textContent, /Authenticated/);
      assert.match(get('github-source').children[0].textContent, /Local: refs\/heads\/main/);
      assert.match(get('github-source').children[2].textContent, /Remote: refs\/remotes\/origin\/main/);
      assert.notEqual(get('github-source').children[0].textContent, get('github-source').children[2].textContent);
    } else if (scenario === 'local-base' || scenario === 'remote-base') {
      get('github-mode').value = 'new'; get('github-mode').onchange();
      assert(!get('github-new-fields').hidden && get('github-existing-fields').hidden);
      const index = scenario === 'local-base' ? 1 : 2;
      get('github-source').value = String(index); get('github-destination').value = 'work/custom';
      await click('github-create');
      assert.deepEqual(calls.at(-1), ['select_github_ref','owner/repo','work/custom',refs[index].ref,refs[index].sha,true]);
      assert.equal(get('github-selected').textContent, 'Selected branch: work/custom');
      assert(!calls.some(x => /push|fetch/.test(x[0])));
    } else if (scenario === 'existing') {
      data.controller.plan = 'C:/plan.json'; data.controller.configuration_ready = true;
      data.controller.start_ready = true;
      data.controller.audit = {status:'APPROVE',verified:true,start_approved:true};
      await poll(); assert(!get('start').disabled);
      get('github-existing').value = '3'; await click('github-select');
      assert.deepEqual(calls.at(-1), ['select_github_ref','owner/repo','feature/remote',refs[3].ref,refs[3].sha,false]);
      assert(get('start').disabled && get('approval-indicator').className === 'indicator');
    } else if (scenario === 'cancel-collision-offline') {
      get('github-source').value = '1'; get('github-destination').value = 'work/custom';
      api.select_github_ref = async () => ({ok:true,cancelled:true});
      await click('github-create'); assert.match(get('github-status').textContent, /Cancelled/);
      assert.equal(get('github-selected').textContent, 'Selected branch: feature/current');
      api.select_github_ref = async () => ({ok:false,error:'Branch name collides'});
      await click('github-create'); assert.match(get('github-status').textContent, /collides/);
      api.github_repositories = async () => ({ok:true,available:false,repositories:[],message:'Offline. Authenticate or choose local checkout.'});
      await click('github-discover'); assert.match(get('github-status').textContent, /Offline/);
      assert.equal(data.controller.repo, 'C:/selected');
      data.controller.repository = null; await poll(); assert.match(get('github-connection').textContent, /Local-only/);
    } else if (scenario === 'locked') {
      for (const status of [{active:true}, {active:null,uncertain:true}, {active:false,uncertain:true}]) {
        Object.assign(data.controller, status); await poll();
        for (const id of ['github-mode','github-existing','github-repository','github-source','github-destination','github-discover','github-connect','github-local','github-associate','github-refs','github-fetch','github-create','github-select','github-publish','github-retry']) assert(get(id).disabled, id);
        const count = calls.length; await click('github-discover'); await click('github-select');
        assert.equal(calls.length, count);
      }
    } else if (scenario === 'opt-in') {
      assert.equal(get('github-publish').checked, false);
      get('github-publish').checked = true; await get('github-publish').onchange();
      assert.deepEqual(calls.at(-1), ['save_publication_preference',true]);
      await poll(); assert(get('github-publish').checked);
      assert(!calls.some(x => /push_approved|start/.test(x[0])));
    } else throw Error('Unknown scenario');
    console.log('UI06 repository scenario passed: ' + scenario);
    return;
  }
  assert(get('start').disabled);
  await listeners.pywebviewready(); await flush();
  assert(calls.some(call => call[0] === 'discover_models'), 'Startup discovers without Refresh');
  assert.equal(get('run-status').textContent, 'Idle');
  assert.equal(get('plan-path').textContent, 'Selected JSON file');
  assert(get('start').disabled && get('download-audit').disabled && get('download-logs').disabled);
  assert.equal(get('approval-indicator').className, 'indicator');
  data.controller.preflight.errors = ['Select a Git repository root.'];
  await poll();
  assert(get('progress-error').textContent.includes('Configuration'));
  assert.equal(get('configuration').hidden, false);
  assert.equal(get('nav-configuration')['aria-current'], 'page');
  assert.equal(get('audit-model').children.length, 1);
  data.controller.catalog_error = 'Discovery unavailable. Authenticate Codex CLI and restart.';
  await poll(); assert(get('catalog-status').textContent.includes('Authenticate'));
  assert(get('start-audit').disabled && get('start').disabled);
  data.controller.catalog_error = null; data.controller.models = discoveredModels;
  await poll(); assert(get('model-a').children.length > 1);
  assert.deepEqual(calls.map(call => call[0]), ['discover_models']);
  assert(get('start-audit').disabled);
  await click('nav-configuration'); assert(!get('configuration').hidden);
  await click('nav-dashboard'); assert(get('configuration').hidden);
  data.controller.preflight.errors = [];
  // Parent and newly created batch are drafts until explicit Save; polling preserves them.
  data.controller.batch = {parent:'C:/old', selected:'C:/old/saved', ready:true};
  await poll();
  await click('choose-batch-parent');
  assert.equal(get('batch-parent').value, 'C:/batches');
  assert.equal(data.controller.batch.selected, 'C:/old/saved');
  get('batch-name').value = 'Custom batch';
  await click('create-batch');
  assert.deepEqual(calls.at(-1), ['create_batch', 'C:/batches', 'Custom batch']);
  assert.equal(get('batch-name').value, 'Custom batch');
  assert.equal(data.controller.batch.selected, 'C:/old/saved');
  await click('save-batch');
  assert.deepEqual(calls.at(-1), ['save_batch', 'C:/batches', 'C:/batches/Custom batch']);
  assert.equal(data.controller.batch.selected, 'C:/batches/Custom batch');
  get('batch-name').value = 'Existing batch'; get('batch-name').oninput();
  await click('save-batch');
  assert.deepEqual(calls.at(-1), ['save_batch', 'C:/batches', 'C:/batches/Existing batch']);
  const parentPicker = api.choose_batch_parent;
  api.choose_batch_parent = async () => ({ok:true, cancelled:true});
  await click('choose-batch-parent');
  assert.equal(get('batch-parent').value, 'C:/batches');
  assert.equal(data.controller.batch.selected, 'C:/batches/Existing batch');
  api.choose_batch_parent = parentPicker;
  // Native Browse and contextual settings; no launch on selection.
  await click('browse-plan');
  assert.equal(calls.at(-1)[0], 'select_plan');
  assert.equal(get('configuration').hidden, true, 'Browse never navigates');
  await click('nav-configuration'); assert(!get('configuration').hidden);
  assert.equal(get('plan-path').textContent, 'C:\\plans\\task.json');
  assert(get('start').disabled);
  await click('nav-dashboard');
  // Keep native selection races covered through the remaining Browse control.
  let releaseSelection;
  const selectedPlan = api.select_plan;
  api.select_plan = async (...args) => { await new Promise(resolve => { releaseSelection = resolve; }); return selectedPlan(...args); };
  const selecting = click('browse-plan'); await flush();
  const beforeSelectionRepeat = calls.length;
  await click('browse-plan'); await click('start'); await poll();
  assert.equal(calls.length, beforeSelectionRepeat, 'Repeated selections and launch stay blocked during native selection');
  releaseSelection(); await selecting; api.select_plan = selectedPlan;
  for (const error of ['Runs are blocked on main/master. Switch to a feature branch first.',
    'Plan validation failed: malformed plan', 'Commit or discard changes before START.']) {
    data.controller.start_ready = false; data.controller.preflight.errors = [error];
    await poll(); assert(get('start').disabled); assert(get('progress-error').textContent.includes(error));
  }
  data.controller.preflight.errors = [];

  data.controller.audit_ready = true;
  await poll(); await click('start-audit');
  assert(get('start-audit').disabled, 'Missing configuration locks audit');
  await click('nav-configuration');
  assert(!calls.some(call => call[0] === 'start_audit'));
  assert.deepEqual(get('audit-model').children.map(n => n.value), ['', 'explicit-auditor', 'real-fast', 'real-reviewer'], 'Audit offers every catalog model with its supported efforts');
  get('audit-model').value = 'explicit-auditor'; get('audit-model').onchange();
  assert.deepEqual(get('effort-audit').children.map(n => n.value), ['low','high','']);
  get('effort-audit').value = 'low'; get('effort-audit').onchange();
  get('model-a').value = 'real-fast'; get('model-a').onchange();
  assert.equal(get('effort-a').value, '', 'A new model needs explicit supported reasoning');
  assert.deepEqual(get('effort-a').children.map(n => n.value), ['minimal','medium','']);
  get('effort-a').value = 'medium'; get('effort-a').onchange();
  get('model-a').value = 'real-reviewer'; get('model-a').onchange();
  assert.equal(get('effort-a').value, '', 'Changing model never substitutes an unsupported effort');
  get('effort-a').value = 'high'; get('effort-a').onchange();
  get('model-b').value = 'real-reviewer'; get('model-b').onchange();
  get('effort-b').value = 'xhigh'; get('effort-b').onchange();
  await click('save-models');
  assert.equal(data.controller.model_preferences.effort_audit, 'low');
  assert.equal(data.controller.configuration.effort_audit, 'low', 'Visible non-High selection reaches authorization');
  assert.equal(data.controller.model_preferences.effort_b, 'xhigh');
  assert(data.controller.configuration_ready, 'Save binds choices through apply API for the selected plan');
  assert.equal(data.controller.configuration.effort_b, 'xhigh');
  assert.equal(data.controller.configuration.model_a, 'real-reviewer');
  data.controller.configuration.goal = 'Exact goal';
  await poll(); await click('save-models');
  assert.equal(data.controller.configuration.goal, 'Exact goal', 'Model Save preserves the existing audit goal');
  // A stale enabled button must still fail closed with guidance for controls that remain.
  for (const missing of ['model', 'readiness']) {
    data.controller.audit_ready = missing !== 'readiness';
    await poll();
    if (missing === 'model') get('audit-model').value = '';
    get('start-audit').disabled = false;
    await click('nav-dashboard');
    const beforeBlockedAudit = calls.length;
    await click('start-audit');
    assert.equal(calls.length, beforeBlockedAudit, 'Blocked audit never invokes the bridge');
    assert.equal(get('configuration').hidden, false);
    const guidance = get('message').textContent;
    assert(guidance.includes('compatible Plan Audit model saved in Configuration'));
    assert(guidance.includes('--repo PATH'));
    assert(guidance.includes('switch its branch with Git before starting the app'));
    assert(guidance.includes('Dashboard readiness errors'));
    assert(!guidance.includes('Choose the target checkout, feature branch'));
    assert.equal(get('message').className, 'notice red');
    get('audit-model').value = 'explicit-auditor';
  }
  data.controller.audit_ready = true;
  await poll();
  await click('nav-dashboard');
  let releaseAudit;
  api.start_audit = async (...args) => { calls.push(['start_audit', ...args]); await new Promise(resolve => { releaseAudit = resolve; }); return {ok:true}; };
  const auditing = click('start-audit'); await flush();
  const auditCalls = calls.length;
  await click('start-audit'); assert.equal(calls.length, auditCalls, 'No concurrent audit');
  assert(get('start').disabled && get('browse-plan').disabled);
  releaseAudit(); await auditing;
  assert.deepEqual(calls.at(-1), ['start_audit', 'explicit-auditor', 'Exact goal', false, true]);
  // A completed bridge action must stay disabled until its resulting snapshot arrives.
  let releaseAfterAction;
  pendingSnapshot = new Promise(resolve => { releaseAfterAction = resolve; });
  api.start_audit = async (...args) => { calls.push(['start_audit', ...args]); return {ok:true}; };
  const settlingAudit = click('start-audit'); await flush();
  const beforeDuplicate = calls.length;
  assert(get('start-audit').disabled);
  await click('start-audit'); assert.equal(calls.length, beforeDuplicate);
  releaseAfterAction(); await settlingAudit; pendingSnapshot = null;

  // Audit cancellation needs no run stop identity and never terminates its child.
  data.controller.active = true;
  data.controller.automatic_start_pending = true;
  data.controller.stop_identity = null;
  await poll();
  assert.equal(get('stop').disabled, false);
  assert(get('stop').title.includes('read-only audit finishes normally'));
  const ordinaryStop = api.stop_after_task;
  api.stop_after_task = async expected => {
    calls.push(['cancel_automatic_start', expected]);
    data.controller.automatic_start_pending = false;
    return {ok:true, message:'Automatic Start cancelled. The read-only audit finishes normally.'};
  };
  await click('stop');
  assert.deepEqual(calls.at(-1), ['cancel_automatic_start', null]);
  assert(get('stop').disabled);
  assert(get('message').textContent.includes('Automatic Start cancelled'));
  api.stop_after_task = ordinaryStop;
  data.controller.active = false;

  const approved = {status:'APPROVE', verified:true, start_approved:true, identity:{plan_sha256:'exact'}};
  // No UI-local approval, alternate field names, or partial backend flags unlock Start.
  for (const audit of [undefined, {result:'Approved', verified:true}, {status:'APPROVE'},
    {status:'APPROVE', verified:true}, {status:'APPROVE', start_approved:true},
    {status:'APPROVE', verified:false, start_approved:true}]) {
    data.controller.audit = audit; data.controller.start_ready = true;
    await poll(); assert(get('start').disabled);
    assert.equal(get('approval-indicator').className, 'indicator');
    const before = calls.length; await click('start'); assert.equal(calls.length, before);
  }
  for (const status of ['Idle','Running','REVISE','REJECT','BLOCK','Infrastructure error','Unknown']) {
    data.controller.audit = {status, verified:false, error:'Reason <img onerror=bad()>'};
    data.controller.start_ready = false; data.controller.audit_ready = status !== 'Running';
    if (status === 'Running') data.controller.active = true;
    await poll(); assert(get('start').disabled);
    assert.notEqual(get('audit-result').className, 'pill green');
    assert(get('audit-error').textContent.includes('<img onerror=bad()>'));
    if (status === 'Running') assert(get('start-audit').disabled);
    data.controller.active = false;
  }
  data.controller.audit = approved; data.controller.start_ready = false;
  await poll(); assert(get('start').disabled);
  assert.equal(get('audit-result').textContent, '\u2713 Approved');
  assert.equal(get('approval-indicator').className, 'indicator');
  data.controller.start_ready = true;
  await poll(); assert(!get('start').disabled);
  assert.equal(get('approval-indicator').className, 'indicator green');
  // Wrong file types and controller plan errors fail closed even with stale approval flags.
  data.controller.plan = 'C:\\plans\\wrong.md';
  await poll(); assert(get('start').disabled && get('start-audit').disabled);
  assert(get('progress-error').textContent.includes('Select a JSON plan'));
  data.controller.plan = 'C:\\plans\\invalid.json';
  data.controller.validation_errors = {plan:'Invalid JSON <script>bad()</script>'};
  data.controller.start_ready = data.controller.audit_ready = false;
  await poll(); assert(get('start').disabled && get('start-audit').disabled);
  assert(get('progress-error').textContent.includes('<script>bad()</script>'));
  delete data.controller.validation_errors;
  data.controller.plan = 'C:\\plans\\task.json';
  data.controller.start_ready = data.controller.audit_ready = true;
  await poll();
  get('model-a').focus(); await poll();
  assert.equal(document.activeElement, get('model-a'), 'Polling preserves keyboard focus');
  await click('start'); assert.deepEqual(calls.at(-1), ['start', 3, false]);
  assert(get('message').textContent.includes('Cancelled'));
  failStatus = true; await poll();
  assert(get('start').disabled); assert.notEqual(get('audit-result').className, 'pill green');
  assert.equal(get('approval-indicator').className, 'indicator');
  assert(get('message').textContent.includes('status unavailable'));
  failStatus = false; await poll();

  // Exports only use the bridge; report availability never implies authorization.
  api.download_audit = async () => { calls.push(['download_audit']); return {ok:true, message:'Download saved: audit-report.json'}; };
  api.download_logs = async () => { calls.push(['download_logs']); return {ok:false, error:'Save exports outside the target checkout'}; };
  data.controller.audit_export_available = true;
  data.exists = true; data.root = data.controller.logs = 'C:\\runs\\one';
  data.files = [{path:'review.json', status:'available'}, {path:'gone.txt', status:'missing'}];
  await poll();
  await poll(); await click('download-audit');
  assert.deepEqual(calls.at(-1), ['download_audit']);
  assert(get('message').textContent.includes('audit-report.json'));
  await click('download-logs'); assert.deepEqual(calls.at(-1), ['download_logs']);
  assert(get('message').textContent.includes('outside the target'));

  // Saved recovery reuses Start's position and only the controller's strict readiness.
  data.state = {status:'stopped', repo:'untrusted', plan_sha256:'wrong'};
  data.controller.start_ready = false; data.controller.resume_ready = false;
  await poll(); assert(get('start').disabled); assert.equal(get('start-label').textContent, 'Start');
  data.controller.resume_ready = true;
  await poll(); assert.equal(get('start-label').textContent, 'Resume');
  await click('start'); assert.deepEqual(calls.at(-1), ['resume', 3]);
  assert.equal(get('run-status').textContent, 'Running');
  const beforeActiveBrowse = calls.length;
  await click('browse-plan');
  assert.equal(get('configuration').hidden, true, 'Browse never navigates');
  await click('nav-configuration'); assert(!get('configuration').hidden);
  assert.equal(calls.length, beforeActiveBrowse, 'Active-run Browse cannot change selections; Configuration remains independently accessible');
  assert(get('save-models').disabled && get('audit-model').disabled);
  assert(get('save-batch').disabled && get('create-batch').disabled && get('choose-batch-parent').disabled);
  await click('nav-dashboard');
  delete data.controller.stop_identity; await poll(); assert(get('stop').disabled);
  data.controller.stop_identity = {run_id:'cli-run', generation:0};
  data.controller.stop_requested = false;
  await poll(); assert(!get('stop').disabled);
  await click('stop');
  assert.equal(calls.at(-1)[0], 'stop_after_task');
  assert.deepEqual(calls.at(-1)[1], data.controller.stop_identity);
  assert(get('stop').disabled); assert(get('stop').title.includes('Stop after current task'));
  assert(get('message').textContent.includes('Stop requested'));
  data.state = {status:'running', current_task:'third', completed:['first','second']};
  data.task_count = 8;
  data.summary = {start_utc:'2026-10-25T10:00:00Z'};
  await poll(); assert.equal(get('run-task').textContent, '3 / 8');
  assert.equal(get('run-time').textContent, '02:00:00');
  const beforeTick = snapshotReads; now += 1000; tick();
  assert.equal(get('run-time').textContent, '02:00:01'); assert.equal(snapshotReads, beforeTick);
  delete data.summary;
  for (const [current, completed, total, expected] of [
    ['first', [], 4, '1 / 4'], ['second', ['first','second'], 4, '2 / 4'],
    [null, [], 4, '-- / 4'], ['x', undefined, 4, '-- / 4'],
    ['x', ['dup','dup'], 4, '-- / 4'], ['x', [null], 4, '-- / 4'],
    ['overflow', ['first','second'], 2, '-- / 2']]) {
    data.state.current_task = current; data.state.completed = completed; data.task_count = total;
    await poll(); assert.equal(get('run-task').textContent, expected);
  }
  delete data.task_count; data.controller.task_count = 4;
  data.state.current_task = 'third'; data.state.completed = ['first','second'];
  await poll(); assert.equal(get('run-task').textContent, '3 / 4', 'Controller task-count fallback');
  delete data.controller.task_count;
  data.state.status = 'stopping'; await poll(); assert.equal(get('run-status').textContent, 'Stopping');
  data.controller.active = false; data.controller.resume_ready = false;
  data.state.status = 'completed';
  await poll(); assert.notEqual(get('run-status').textContent, 'Completed');
  data.summary = {completion_confirmed:true, verification_status:'passed', current:2, duration_seconds:3661};
  await poll(); assert.equal(get('run-status').textContent, 'Completed');
  data.controller.error = 'Previous child exited with code 1';
  await poll(); assert.equal(get('run-status').textContent, 'Completed');
  assert(!get('progress-error').textContent.includes('Previous child'));
  assert.equal(get('run-time').textContent, '01:01:01');
  now += 1000; tick(); assert.equal(get('run-time').textContent, '01:01:01');
  data.summary.completion_confirmed = false; data.summary.verification_status = 'failed';
  data.summary.error = 'Final check failed <script>bad()</script>';
  await poll(); assert.equal(get('run-status').textContent, 'Failed');
  assert(get('progress-error').textContent.includes('<script>bad()</script>'));
  data.controller.active = null; data.controller.uncertain = true;
  await poll(); assert.equal(get('run-status').textContent, 'Unknown child status');
  assert(get('start').disabled);
  data.controller.active = false; data.controller.uncertain = false;
  data.state.status = 'stopped'; await poll();
  assert.equal(get('run-status').textContent, 'Failed', 'Final verification failure takes precedence over stopped state');
  delete data.summary;
  data.state.status = 'checkpointing'; await poll();
  assert.equal(get('run-status').textContent, 'Awaiting recovery'); assert(get('start').disabled);
  data.state.status = 'stopped';
  await poll(); assert.equal(get('run-status').textContent, 'Stopped');
  data.state = null; data.state_error = 'state.json is corrupt or unreadable';
  await poll(); assert(get('progress-error').textContent.includes('state.json is corrupt'));
  data.exists = false; await poll(); assert(get('download-logs').disabled);
  assert(get('progress-error').textContent.includes('missing or unavailable'));
  // Coalesce reads; background/closed windows do not poll or tick.
  let releaseSnapshot;
  pendingSnapshot = new Promise(resolve => { releaseSnapshot = resolve; });
  const beforeSlow = snapshotReads; const slow = poll(), overlapping = poll();
  assert.equal(snapshotReads, beforeSlow + 1);
  releaseSnapshot(); await slow; await overlapping; pendingSnapshot = null;
  document.hidden = true; const beforeHidden = snapshotReads;
  await poll(); tick(); assert.equal(snapshotReads, beforeHidden);
  document.hidden = false; listeners.pagehide(); await poll(); tick();
  assert.equal(snapshotReads, beforeHidden);
  listeners.pageshow(); await flush(); assert(snapshotReads > beforeHidden);
  // Restoring invalid saved efforts never picks a default from the catalog.
  await click('save-models');
  data.controller.model_preferences.effort_a = 'retired-effort';
  data.controller.preferences_error = 'Review selections and Save models.';
  await poll();
  assert.equal(get('effort-a').value, '');
  assert(get('effort-a').children.some(n => n.textContent.includes('retired-effort')));
  assert(get('model-preferences-status').textContent.includes('Review selections'));
  const futureModel = data.controller.models.find(m => m.model === 'real-fast');
  futureModel.efforts = ['future_effort_2']; futureModel.default = 'future_effort_2';
  await poll();
  get('model-a').value = 'real-fast'; get('model-a').onchange();
  assert.deepEqual(get('effort-a').children.map(n => n.value), ['future_effort_2','']);
  assert.equal(get('effort-a').value, '', 'Future effort also requires explicit selection');
  get('effort-a').value = 'future_effort_2'; get('effort-a').onchange();
  // Saving without plan/batch authorization survives a new JavaScript startup.
  data.controller.repo = data.controller.plan = data.controller.configuration = null;
  data.controller.configuration_ready = data.controller.start_ready = data.controller.audit_ready = false;
  data.controller.preferences_error = null;
  await poll();
  const beforeIndependentSave = calls.length;
  await click('save-models');
  assert.deepEqual(calls.slice(beforeIndependentSave).map(call => call[0]), ['save_model_preferences']);
  const saved = structuredClone(data.controller.model_preferences);
  const beforeRestart = calls.length;
  nodes.clear();
  vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), newContext());
  await listeners.pywebviewready(); await flush();
  assert.equal(get('configuration').hidden, false, 'Every startup opens Configuration');
  for (const [id, key] of [['audit-model','model_audit'], ['model-a','model_a'], ['model-b','model_b'],
                            ['effort-a','effort_a'], ['effort-b','effort_b']]) assert.equal(get(id).value, saved[key]);
  assert(get('start-audit').disabled && get('start').disabled, 'Restored choices never authorize work');
  assert.deepEqual(calls.slice(beforeRestart).map(call => call[0]), ['discover_models'], 'Startup only discovers models');
  assert.equal(get('batch-name').value, 'Existing batch');
  data.controller.model_preferences.model_b = 'retired-model';
  data.controller.preferences_error = 'Unavailable model. Review selections and Save models.';
  await poll();
  assert.equal(get('model-b').value, '');
  assert(get('model-b').children.find(n => n.value === '').disabled, 'Retired model leaves a disabled unselected placeholder');
  assert.deepEqual(get('model-b').children.filter(n => n.value).map(n => n.value), data.controller.models.map(m => m.model), 'Only real catalog IDs are selectable');
  assert(get('model-preferences-status').textContent.includes('Review selections'));
  assert(get('start').disabled && get('start-audit').disabled);
  // Render the actual distinct local/remote refs and send their exact SHA to
  // the native bridge. JavaScript never manufactures a confirmation flag.
  const refs = [{ref:'refs/heads/topic', sha:'a'.repeat(40)},
                {ref:'refs/remotes/origin/topic', sha:'b'.repeat(40)}];
  api.github_branches = async repository => { calls.push(['github_branches', repository]); return {ok:true, refs}; };
  api.select_github_ref = async (...args) => { calls.push(['select_github_ref', ...args]); return {ok:true, cancelled:true}; };
  get('github-repository').value = 'owner/repo';
  await click('github-refs');
  assert.deepEqual(get('github-source').children.map(n => n.textContent), refs.map(ref => (ref.ref.startsWith('refs/heads/') ? 'Local: ' : 'Remote: ') + ref.ref + ' @ ' + ref.sha));
  get('github-source').value = '1'; get('github-destination').value = 'work/custom';
  await click('github-create');
  assert.deepEqual(calls.at(-1), ['select_github_ref', 'owner/repo', 'work/custom', refs[1].ref, refs[1].sha, true]);
  assert(get('github-status').textContent.includes('Cancelled'));
  data.summary = {verification_status:'passed', verification_confirmed:true};
  data.state = {status:'stopped', auto_push:{repository:'owner/repo', branch:'work/custom'}, publication:{outcome:'pending'}};
  await poll(); assert(get('publication-status').textContent.includes('passed locally'));
  assert(get('publication-status').textContent.includes('not confirmed'));
  data.state.publication = {outcome:'published', commit:'c'.repeat(40), finished_utc:'2026-01-01T00:00:00Z'};
  await poll(); assert(get('publication-status').textContent.includes('Remote confirmed: owner/repo / work/custom'));
  assert(get('publication-status').textContent.includes('c'.repeat(40)));
  data.controller.active = true; await poll();
  for (const id of ['github-source','github-destination','github-create','github-select','github-publish']) assert(get(id).disabled);
  console.log('Dashboard selection, audit, authorization, recovery, export and state contracts passed');
})().catch(error => { console.error(error); process.exitCode = 1; });

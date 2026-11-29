"""Optional native desktop bridge; importing this module never loads a GUI."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import sys
import threading
from pathlib import Path

from auto_coding.desktop_reader import (read_run, read_evidence, export_run, export_audit,
                                       export_file, directory_identity, redact_export)
from auto_coding.desktop_control import DesktopController
from auto_coding.simple_run import load_tasks


HTML = r'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Auto-Coding</title><style>
*{box-sizing:border-box}
body{margin:0;height:100vh;display:flex;flex-direction:column;padding:16px;background:#000;color:#c9c9c9;font:20px/1.5 "Segoe UI",Arial,sans-serif}
button,input,select{font:inherit;color:inherit}
button{border:1px solid #202020;border-radius:999px;padding:10px 24px;background:transparent;font-size:22px;font-weight:600;cursor:pointer;white-space:normal;max-width:100%}
button:hover:enabled{background:#191919}
button:disabled{color:#aaa;cursor:not-allowed}
button:focus-visible,input:focus-visible,select:focus-visible,[tabindex]:focus-visible{outline:3px solid #8bbcff;outline-offset:3px}
[hidden]{display:none!important}
.dashboard{width:100%;flex:1;min-height:0;min-width:0;overflow:auto;border:1px solid #292929;border-radius:20px;padding:20px 18px 28px;background:#020202}
h1{font-size:25px;line-height:1.5;margin:0 0 14px;color:#ddd}
.file-row{display:flex;align-items:center;gap:12px}
.selected-file{display:flex;align-items:center;gap:14px;flex:1;min-width:0;border:1px solid #303030;border-radius:14px;min-height:68px;padding:14px}
#plan-path{overflow-wrap:anywhere;min-width:0;user-select:text}
.icon{width:24px;height:24px;display:inline-block;vertical-align:middle;flex-shrink:0;margin-right:8px}
.selected-file .icon{margin:0}
.controls{display:flex;align-items:center;flex-wrap:wrap;gap:12px;margin-top:12px}
.filled{background:#101010;border-color:#101010}
.pill{border-radius:999px;font-weight:600;font-size:19px;padding:2px 12px;min-width:133px;text-align:center}
.muted{color:#aaa}.green{color:#00c25a;background:#002512}.red{color:#ffb0b0}.amber{color:#e5ca92}
.section-divider{border:0;border-top:1px solid #292929;margin:32px 0 36px}
.unlock{display:flex;align-items:center;gap:12px;margin:0 0 26px}
.indicator{display:inline-block;width:21px;height:21px;background:#666;border-radius:50%;flex-shrink:0}
.indicator.green{background:#00bd56}
.run-summary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:20px;margin:22px 0 0}
.run-summary dt{font-size:18px}.run-summary dd{margin:2px 0 0;font-size:25px;font-weight:650;color:#ddd;overflow-wrap:anywhere}
.notice{font-size:15px;white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0 0}.notice:empty{display:none}
.configuration-page{color:#ccc;padding:4px;min-width:0}
.configuration-page h2{font-size:22px;margin:0;color:#ddd}
.configuration-page label{display:block;font-size:16px;margin:14px 0 6px}
.configuration-page input,.configuration-page select{background:#161616;border:1px solid #555;border-radius:10px;padding:10px 12px;width:100%;min-width:0;font-size:17px}
.configuration-page input[type=checkbox]{width:auto}
.configuration-page button{font-size:16px;padding:10px 18px;min-height:46px}
.configuration-page .notice{font-size:14px}
.storage-row,.section-heading{display:flex;align-items:center;gap:12px}
.storage-row input{flex:1}.storage-row button{flex-shrink:0}
.section-heading{justify-content:space-between}
.save-button{min-width:112px}.save-button .icon{width:20px;height:20px}
.model-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:24px}
.model-column{min-width:0}.model-column h3{font-size:18px;margin:18px 0 0}
nav{flex-shrink:0;display:flex;gap:8px;margin-bottom:14px}nav button{font-size:16px;padding:8px 18px}nav [aria-current=page]{background:#202020;border-color:#777}
.repository-panel{font-size:15px}.repository-panel h2{font-size:22px;margin:0}.repository-panel label{display:block;margin-top:8px}.repository-panel input:not([type=checkbox]),.repository-panel select{background:#161616;border:1px solid #555;border-radius:8px;padding:6px;max-width:100%}.repository-panel button{font-size:15px;padding:6px 14px}.repository-panel .controls{gap:8px;margin-top:8px}
select{min-width:0;max-width:100%}
@media(max-width:700px){body{font-size:16px;padding:12px}.model-grid{grid-template-columns:1fr}.storage-row{flex-wrap:wrap}.storage-row input{flex-basis:100%}.dashboard{padding:18px 14px;min-height:0}button{font-size:17px;padding:10px 16px}.pill{font-size:16px}.file-row{gap:8px}.selected-file{min-height:60px;padding:10px;gap:8px}.run-summary{gap:12px}.run-summary dd{font-size:21px}.section-divider{margin:26px 0}.unlock{margin-bottom:20px}}
@media(max-width:400px){.file-row{flex-wrap:wrap}.selected-file{flex-basis:100%}.controls{gap:8px}}
@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto}}
</style></head><body>
<nav aria-label="App pages"><button id="nav-configuration" aria-controls="configuration" aria-current="page">Configuration</button><button id="nav-dashboard" aria-controls="dashboard-page">Dashboard</button></nav>
<main id="page-viewport" class="dashboard">
<div id="dashboard-page" aria-label="Dashboard" hidden>
<section class="repository-panel" aria-labelledby="repository-title"><h2 id="repository-title">GitHub Repository</h2>
<p id="github-connection" class="notice" role="status" aria-live="polite"></p>
<label for="github-repository">Repository (OWNER/REPO)</label><input id="github-repository" list="github-discovered"><datalist id="github-discovered"></datalist>
<div class="controls"><button id="github-discover">Discover repositories</button><button id="github-connect">Change repository</button><button id="github-local">Choose local checkout</button><button id="github-associate">Associate local checkout</button><button id="github-refs">Read refs</button><button id="github-fetch">Fetch explicitly</button></div>
<label for="github-mode">Branch choice</label><select id="github-mode"><option value="existing">Existing branch</option><option value="new">New branch</option></select>
<div id="github-existing-fields"><label for="github-existing">Development branch (protected destinations are rejected)</label><select id="github-existing"></select><button id="github-select">Select Branch</button></div>
<div id="github-new-fields" hidden><label for="github-source">Base branch (exact local or remote ref and HEAD)</label><select id="github-source"></select>
<label for="github-destination">New branch name</label><input id="github-destination"><button id="github-create">Create Branch</button></div>
<p id="github-selected" class="notice" role="status"></p>
<label><input id="github-publish" type="checkbox"> Automatically push after successful verification</label>
<p class="notice">Requires native authorization for the exact repository, branch, base and HEAD before the run. Saved preference alone grants no permission.</p>
<button id="github-retry">Retry saved publication only</button><p id="github-status" class="notice" role="status" aria-live="polite"></p>
</section>
<hr class="section-divider">
<section aria-labelledby="audit-title">
<h1 id="audit-title">Plan Audit</h1>
<div class="file-row"><div class="selected-file"><svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M14 2H6a2 2 0 0 0-2 2v16h16V8zM14 2v6h6M10 10l-3 4 3 4m4-8 3 4-3 4"/></svg><div id="plan-path" tabindex="0" role="textbox" aria-readonly="true" aria-label="Selected JSON file">Selected JSON file</div></div><button id="browse-plan" title="Choose a JSON plan">Browse</button></div>
<div class="controls"><button id="start-audit" class="filled" disabled>Start Audit</button><span id="audit-result" class="pill muted" role="status" aria-live="polite">Idle</span><button id="download-audit" disabled title="Download the verified audit report/log; no fix artifact is generated">Download Fix / Log</button></div>
<p id="audit-error" class="notice red" role="alert"></p>
</section>
<hr class="section-divider">
<section aria-label="Run controls and status">
<p class="unlock"><span id="approval-indicator" class="indicator" aria-hidden="true"></span>Run controls unlock after approved audit</p>
<div class="controls"><button id="start" class="filled" disabled aria-describedby="start-reason"><svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="m10 8 6 4-6 4z"/></svg><span id="start-label">Start</span></button><button id="stop" disabled title="Stop after current task" aria-label="Stop after current task"><svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="3"/></svg>Stop</button><button id="download-logs" disabled><svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2v13m-5-5 5 5 5-5M3 15v5h18v-5"/></svg>Download Logs</button></div>
<span id="start-reason" hidden>Start requires verified approval for the exact selected inputs.</span>
<dl class="run-summary"><div><dt>Status</dt><dd id="run-status" role="status" aria-live="polite">Idle</dd></div><div><dt>Task</dt><dd id="run-task">-- / --</dd></div><div><dt>Time</dt><dd id="run-time">--:--:--</dd></div></dl>
<p id="publication-status" class="notice" role="status" aria-live="polite"></p>
<p id="progress-error" class="notice red" role="alert"></p>
</section>
<p id="message" class="notice" role="status" aria-live="polite"></p>

</div>
<section id="configuration" class="configuration-page" aria-label="Configuration">
<section aria-labelledby="storage-title"><h2 id="storage-title">Batch Storage</h2>
<label for="batch-parent">Storage location</label><div class="storage-row"><input id="batch-parent" readonly><button id="choose-batch-parent">Change Location</button></div>
<label for="batch-name">Batch name</label><div class="storage-row"><input id="batch-name" maxlength="120"><button id="create-batch">New Batch</button><button id="save-batch" class="save-button" aria-label="Save Batch Storage"><svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 3h14l3 3v15H3V3zM7 3v6h10V3M7 21v-8h10v8"/></svg>Save</button></div>
<p id="batch-status" class="notice" role="status" aria-live="polite"></p></section>
<hr class="section-divider">
<section aria-labelledby="models-title"><div class="section-heading"><h2 id="models-title">Models &amp; Reasoning</h2><button id="save-models" class="save-button" aria-label="Save Models &amp; Reasoning"><svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 3h14l3 3v15H3V3zM7 3v6h10V3M7 21v-8h10v8"/></svg>Save</button></div>
<div class="model-grid">
<div class="model-column"><h3>Plan Audit</h3><label for="audit-model">Model</label><select id="audit-model"></select><label for="effort-audit">Reasoning</label><select id="effort-audit"><option value="high">high</option></select></div>
<div class="model-column"><h3>Codex A</h3><label for="model-a">Model</label><select id="model-a"></select><label for="effort-a">Reasoning</label><select id="effort-a"></select></div>
<div class="model-column"><h3>Codex B</h3><label for="model-b">Model</label><select id="model-b"></select><label for="effort-b">Reasoning</label><select id="effort-b"></select></div>
</div>
<p id="catalog-status" class="notice" role="status" aria-live="polite"></p><p id="model-preferences-status" class="notice" role="status" aria-live="polite"></p><p id="configuration-readiness" class="notice" role="status" aria-live="polite"></p><p id="configuration-status" class="notice" role="status" aria-live="polite"></p>
</section>

</section></main>
<script>
const get = id => document.getElementById(id);
let latest = null, busy = false, ready = false, refreshing = null, closed = false;
function el(tag, text) { const node = document.createElement(tag); if (text !== undefined) node.textContent = String(text); return node; }
const notices = new Map();
function notice(id, text = '', kind = 'muted', transient = false) {
  const node = get(id), value = String(text || ''), previous = notices.get(id);
  if (!previous || previous.text !== value || previous.kind !== kind) {
    if (node.textContent !== value) node.textContent = value;
    node.className = 'notice ' + kind;
    notices.set(id, {text:value, kind, until:transient ? Date.now() + 5000 : null});
  }
}
function expireNotices() {
  for (const [id, item] of notices) if (item.until && Date.now() >= item.until) notice(id);
}
function message(text, error = false) { notice('message', text, error ? 'red' : 'muted', !error); }
function clearActionNotices() {
  for (const id of ['message','configuration-status']) if (!['red','amber'].includes(notices.get(id)?.kind)) notice(id);
}
let configurationDirty = false, configurationSignature = null, selectedBatch = '';
function navigate(page) {
  get('page-viewport').scrollTop = 0;
  get('dashboard-page').hidden = page !== 'dashboard';
  get('configuration').hidden = page !== 'configuration';
  get('nav-dashboard').setAttribute('aria-current', page === 'dashboard' ? 'page' : 'false');
  get('nav-configuration').setAttribute('aria-current', page === 'configuration' ? 'page' : 'false');
}
function configure() { navigate('configuration'); }
function dirtyConfiguration() { configurationDirty = true; renderConfiguration(latest?.controller || {}); updateControls(); }
function profile() { return {model_audit:get('audit-model').value, effort_audit:get('effort-audit').value, model_a:get('model-a').value,
  model_b:get('model-b').value, effort_a:get('effort-a').value, effort_b:get('effort-b').value,
  attempts:latest?.controller?.configuration?.attempts ?? 3, goal:latest?.controller?.configuration?.goal ?? ''}; }
function preferences() { const p = profile(); return {model_audit:p.model_audit, effort_audit:p.effort_audit, model_a:p.model_a, effort_a:p.effort_a, model_b:p.model_b, effort_b:p.effort_b}; }
function modelEfforts(role, selected) {
  const model = (latest?.controller?.models || []).find(m => m.model === get(role === 'audit' ? 'audit-model' : 'model-' + role).value);
  const list = get('effort-' + role); list.replaceChildren();
  (model?.efforts || []).forEach(e => { const option = el('option', e); option.value = e; list.append(option); });
  if (!selected || !model?.efforts.includes(selected)) {
    const unavailable = el('option', selected ? 'Unavailable saved effort: ' + selected : 'Choose supported effort'); unavailable.value = ''; unavailable.disabled = true; list.append(unavailable); list.value = '';
  } else list.value = selected;
}
function validChoices() {
  return ['audit','a','b'].every(role => {
    const model = (latest?.controller?.models || []).find(m => m.model === get(role === 'audit' ? 'audit-model' : 'model-' + role).value);
    return model?.efforts.includes(get('effort-' + role).value);
  });
}
let batchRendered = false;
function renderConfiguration(c) {
  if (c.batch) {
    if (!batchRendered) {
      get('batch-parent').value = c.batch.parent || '';
      selectedBatch = c.batch.selected || '';
      get('batch-name').value = selectedBatch.split(/[\\/]/).pop() || '';
      batchRendered = true;
    }
    const draft = c.batch_draft, action = notices.get('batch-status');
    const error = draft && !draft.ready ? draft.error : !draft?.ready ? c.batch.error : '';
    if (action?.kind === 'red') { /* Keep operation failures until the next batch action. */ }
    else if (error) notice('batch-status', error, 'amber');
    else if (draft?.ready) notice('batch-status', 'Batch created or selected. Save to use it.', 'amber');
    else if (!action?.until) notice('batch-status');
  }
  const signature = JSON.stringify([c.models, c.configuration, c.model_preferences]);
  if (signature !== configurationSignature) {
    const savedModels = c.model_preferences ? Object.fromEntries(['model_audit','effort_audit','model_a','model_b','effort_a','effort_b'].map(key => [key, c.model_preferences[key] || ''])) : {};
    const p = configurationDirty ? profile() : {...(c.configuration || {}), ...savedModels};
    if (c.model_preferences && c.configuration && ['model_audit','effort_audit','model_a','model_b','effort_a','effort_b'].some(key => c.model_preferences[key] !== c.configuration[key])) configurationDirty = true;
    ['audit','a','b'].forEach(role => {
      const list = get(role === 'audit' ? 'audit-model' : 'model-' + role);
      const selected = p['model_' + role] || '';
      list.replaceChildren();
      if (!(c.models || []).some(m => m.model === selected)) {
        const placeholder = el('option', 'Choose model'); placeholder.value = ''; placeholder.disabled = true; list.append(placeholder);
      }
      (c.models || []).forEach(m => {
        const option = el('option', m.displayName); option.value = m.model; option.title = m.model;
        if ((c.models || []).some(other => other.model !== m.model && other.displayName === m.displayName)) option.setAttribute('aria-label', m.displayName + '; model ID ' + m.model);
        list.append(option);
      });
      list.value = (c.models || []).some(m => m.model === selected) ? selected : '';
    });
    ['audit','a','b'].forEach(role => modelEfforts(role, p['effort_' + role]));
    configurationSignature = signature;
  }
  const duplicateNames = (c.models || []).some((m, i, all) => all.some((other, j) => i !== j && other.displayName === m.displayName));
  const hasCatalog = (c.models || []).length > 0;
  notice('configuration-readiness', !hasCatalog ? '' : duplicateNames ? 'Catalog names are ambiguous. Check option tooltips for exact model IDs before selecting and saving.' : c.preferences_error ? '' : !validChoices() ? 'Select an available model and supported reasoning for each role.' : configurationDirty ? 'Unsaved model choices. Save Models & Reasoning.' : '', 'amber');
  notice('model-preferences-status', hasCatalog ? c.preferences_error || '' : '', 'amber');
  const discovering = !hasCatalog && (!c.catalog_error || /^Discovering /i.test(c.catalog_error));
  notice('catalog-status', discovering ? 'Discovering authenticated Codex models…' : c.catalog_error ? c.catalog_error + ' Authenticate the local Codex CLI and restart the application to retry discovery.' : hasCatalog ? '' : 'Model catalog unavailable. Authenticate the local Codex CLI and restart the application.', discovering ? 'muted' : 'amber');
}
const controls = ['choose-batch-parent','batch-name','create-batch','save-batch','browse-plan','audit-model','effort-audit','model-a','model-b','effort-a','effort-b','save-models'];
function jsonPlan() { return typeof latest?.controller?.plan === 'string' && /\.json$/i.test(latest.controller.plan); }
function resumable() { return jsonPlan() && latest?.controller?.resume_ready === true; }
function approved() {
  const c = latest?.controller || {}, a = c.audit || {};
  return jsonPlan() && c.start_ready === true && a.status === 'APPROVE' && a.verified === true && (a.start_approved === true || a.correction_ready === true);
}
function updateControls() {
  const c = latest?.controller || {}, audit = c.audit || {};
  const locked = busy || !ready || c.active !== false || c.uncertain;
  controls.forEach(id => { get(id).disabled = locked; });
  ['audit','a','b'].forEach(role => {
    get('effort-' + role).disabled = locked || !(c.models || []).some(m => m.model === get(role === 'audit' ? 'audit-model' : 'model-' + role).value);
  });
  get('save-models').disabled = locked || !validChoices();
  ['github-mode','github-existing','github-repository','github-source','github-destination','github-discover','github-connect','github-local','github-associate','github-refs','github-fetch','github-create','github-select','github-publish','github-retry'].forEach(id => { get(id).disabled = locked; });
  get('browse-plan').disabled = locked;
  get('browse-plan').title = c.active !== false || c.uncertain
    ? 'Selections are locked while running or process status is uncertain'
    : 'Choose a JSON plan';
  get('start-audit').disabled = locked || configurationDirty || !jsonPlan() || c.configuration_ready !== true || c.audit_ready !== true;
  get('download-audit').disabled = busy || !ready || !c.audit_export_available;
  get('download-logs').disabled = busy || !ready || !latest?.exists;
  const verified = audit.status === 'APPROVE' && audit.verified === true;
  const auditLabel = auditPresentation(audit);
  if (get('audit-result').textContent !== auditLabel) get('audit-result').textContent = auditLabel;
  get('audit-result').className = 'pill ' + (verified ? 'green' : ['Blocked','Infrastructure error'].includes(auditLabel) ? 'red' : ['Idle','Unverified'].includes(auditLabel) ? 'muted' : 'amber');
  get('approval-indicator').className = 'indicator' + (!locked && !configurationDirty && c.configuration_ready === true && approved() ? ' green' : '');
  notice('audit-error', c.audit_selection_error || audit.error || (['REVISE','REJECT','BLOCK','Infrastructure error'].includes(audit.status) || auditLabel === 'Blocked' ? c.audit_reason || 'Audit did not approve this plan. Download the report for details.' : ''), 'red');
  get('start').disabled = locked || !(resumable() || (!configurationDirty && c.configuration_ready === true && approved()));
  get('start-label').textContent = resumable() ? 'Resume' : 'Start';
  get('start-reason').textContent = !get('start').disabled ? '' : c.start_reason || 'Start requires verified approval for the exact selected inputs and native authorization.';
  get('start').title = get('start-reason').textContent;
  const pendingAudit = c.automatic_start_pending === true;
  get('stop').disabled = busy || !ready || (!pendingAudit && (!c.stop_identity || c.stop_requested || latest?.state?.status === 'completed' || (c.active !== true && !c.uncertain)));
  get('stop').title = pendingAudit ? audit.correction ? 'Stop correction after the current call and cancel automatic Start' : 'Cancel automatic Start; the read-only audit finishes normally' : c.stop_requested ? 'Stop after current task: request saved' : 'Stop after current task';
}
function auditPresentation(audit) {
  if (audit.verified && audit.status === 'APPROVE') return '\u2713 Approved';
  const correction = audit.correction;
  if (correction) {
    if (correction.status === 'rewrite_invoking') return Number.isInteger(correction.rewrites) && correction.rewrites >= 1 && correction.rewrites <= 5 ? 'Correcting ' + correction.rewrites + '/5' : 'Blocked';
    if (['audit_invoking','candidate_validated','audited','reserved'].includes(correction.status)) return correction.rewrites > 0 ? 'Re-auditing' : 'Auditing';
    return correction.status === 'stopped' ? 'Stopped' : 'Blocked';
  }
  return ({Running:'Auditing', 'Not audited':'Idle', APPROVE:'Unverified', BLOCK:'Blocked', REJECT:'Blocked', REVISE:'Blocked'})[audit.status] || audit.status || 'Idle';
}
function runPresentation(data) {
  const c = data.controller || {}, state = data.state || {};
  if (c.uncertain || (c.active !== false && c.active !== true)) return {label:'Unknown child status', color:'amber'};
  if (c.active) return {label:state.status === 'stopping' ? 'Stopping' : data.summary?.stage || 'Running', color:'blue'};
  if (state.publication?.outcome === 'pending') return {label:data.summary?.verification_confirmed === true && state.publication.finished_utc ? 'Verified locally — publication failed' : 'Stopped', color:'amber'};
  if (data.summary?.verification_status === 'failed' || state.status === 'failed') return {label:'Failed', color:'red'};
  if (state.status === 'completed' && data.summary?.completion_confirmed === true) return {label:'Completed', color:'green'};
  if (state.status === 'checkpointing' || state.pending_checkpoint) return {label:'Awaiting recovery', color:'amber'};
  if (state.status === 'stopped') return {label:'Stopped', color:'amber'};
  if (c.logs || data.root) return {label:state.status ? 'Unknown run state' : 'Awaiting recorded state', color:'amber'};
  return {label:'Idle', color:'muted'};
}
function updateElapsed(now = Date.now()) {
  const data = latest || {}, c = data.controller || {}, summary = data.summary || {};
  const start = Date.parse(summary.start_utc);
  const live = c.active === true && !c.uncertain && Number.isFinite(start) && now >= start;
  const seconds = live ? Math.floor((now - start) / 1000) : summary.duration_seconds;
  const valid = typeof seconds === 'number' && Number.isFinite(seconds) && seconds >= 0;
  const whole = Math.floor(seconds);
  const text = valid
    ? [Math.floor(whole / 3600), Math.floor(whole / 60) % 60, whole % 60].map(n => String(n).padStart(2, '0')).join(':') : '--:--:--';
  const hint = live ? 'Live wall time since persisted start UTC (includes pauses).'
    : valid ? 'Persisted duration from recorded UTC events (includes pauses).'
    : 'Elapsed time is unavailable: no confirmed start and end, or process status is unknown.';
  if (document.getElementById('run-time').textContent !== text) document.getElementById('run-time').textContent = text;
  document.getElementById('run-time').title = hint;
}
function render(data) {
  latest = data;
  const c = data.controller || {};
  renderConfiguration(c);
  renderRepository(c);
  get('plan-path').textContent = c.plan || 'Selected JSON file';
  const git = c.preflight || {};
  const count = data.task_count ?? c.task_count;
  const currentTask = data.state?.current_task;
  const completedTasks = data.state?.completed;
  let taskNumber = '--';
  // Tasks execute in plan order. During checkpointing the current ID may
  // already be recorded as completed; keep its position until it advances.
  if (typeof currentTask === 'string' && currentTask && Array.isArray(completedTasks)
      && completedTasks.every(id => typeof id === 'string' && id)
      && new Set(completedTasks).size === completedTasks.length) {
    const completedIndex = completedTasks.indexOf(currentTask);
    const position = completedIndex >= 0 ? completedIndex + 1 : completedTasks.length + 1;
    if (count == null || Number.isInteger(count) && position <= count) taskNumber = position;
  }
  document.getElementById('run-task').textContent = taskNumber + ' / ' + (count ?? '--');
  if (Number.isInteger(data.summary?.current) && data.summary.current >= 0
      && (count == null || data.summary.current <= count)) {
    document.getElementById('run-task').textContent = data.summary.current + ' / ' + (count ?? '--');
  }

  if (get('run-status').textContent !== runPresentation(data).label) get('run-status').textContent = runPresentation(data).label;
  const publication = data.state?.publication, publicationConfig = data.state?.auto_push;
  const publicationText = data.summary?.verification_confirmed === true
    ? publication?.outcome === 'published'
      ? 'Remote confirmed: ' + (publicationConfig?.repository || '') + ' / ' + (publicationConfig?.branch || '') + ' @ ' + publication.commit + ' (' + publication.finished_utc + ')'
      : 'Final verification passed locally. ' + (publicationConfig ? 'Publication is not confirmed; local commits are preserved.' : 'Automatic publication is off.')
    : publicationConfig ? 'Not published. Waiting for complete final verification.' : '';
  notice('publication-status', publicationText, publication?.outcome === 'published' ? 'green' : publicationConfig ? 'amber' : 'muted');
  const reconciled = runPresentation(data).label === 'Completed'
    || c.active === false && !c.uncertain && data.state?.status === 'checkpointing';
  const errors = [...(c.repo || c.plan || c.logs ? git.errors || [] : []), ...Object.values(c.validation_errors || {}), c.selection_error, git.resume_error, git.start_error, reconciled ? null : c.error, data.summary?.error];
  if (c.plan && !jsonPlan()) errors.push('Select a JSON plan (.json) using Browse.');
  if (c.logs && data.state_error) errors.push(data.state_error);
  if (c.logs && !data.exists) errors.push('Selected log directory is missing or unavailable.');
  if (configurationDirty || c.configuration_ready !== true) errors.push(configurationDirty ? 'Save model choices in Configuration.' : c.configuration_reason || 'Review Configuration before auditing.');
  notice('progress-error', [...new Set(errors.filter(Boolean))].join(' '), 'red');
  if (runPresentation(data).label === 'Completed' && get('message').textContent.startsWith('Launch accepted.')) message('');
  updateControls(); updateElapsed();
}
async function refresh(clearMessage = true) {
  if (!ready || busy || closed || document.hidden) return;
  if (refreshing) return refreshing;
  refreshing = (async () => {
    try { const data = await window.pywebview.api.snapshot();
      if (batchRendered && data.controller?.batch) {
        const parent = get('batch-parent').value, name = get('batch-name').value;
        const saved = data.controller.batch;
        const normalized = path => String(path || '').replace(/\\/g, '/').toLowerCase();
        if (normalized(parent + '/' + name) !== normalized(saved.selected) && (name || normalized(parent) !== normalized(saved.parent))) {
          const draft = await window.pywebview.api.batch_draft_status(parent, name);
          if (parent === get('batch-parent').value && name === get('batch-name').value) data.controller.batch_draft = draft;
        }
      }
      if (closed || document.hidden) return;
      if (clearMessage || get('message').textContent.startsWith('Could not load status:')) message('');
      render(data); }
    catch (error) {
      if (closed || document.hidden) return;
      latest = {...(latest || {}), controller: {...(latest?.controller || {}), active: null, uncertain: true, audit:{status:'Unknown', verified:false}, start_ready:false, audit_ready:false}};
      render(latest);
      message('Could not load status: ' + error, true);
    }
  })();
  try { await refreshing; } finally { refreshing = null; }
}
async function act(method) {
  if (busy || !ready) return;
  const launch = ['start','resume'].includes(method);
  const button = {select_plan:'browse-plan',start:'start',resume:'start',start_audit:'start-audit',stop_after_task:'stop',download_audit:'download-audit',download_logs:'download-logs'}[method];
  if (get(button).disabled) return;
  if (method === 'start_audit' && (!latest?.controller?.audit_ready || !get('audit-model').value.trim())) { configure(); message('Auditing requires a compatible Plan Audit model saved in Configuration and a configured target checkout on a feature branch. Supply the checkout with --repo PATH when starting the desktop app; switch its branch with Git before starting the app. Review Dashboard readiness errors for details.', true); return; }
  // A native selection or confirmation can race polling. Wait, then recheck authorization.
  clearActionNotices(); busy = true; updateControls();
  try {
    if (refreshing) await refreshing;
    if (launch && (latest?.controller?.active !== false || latest?.controller?.uncertain || (method === 'resume' ? !resumable() : !approved()))) throw Error('Selection or authorization changed. Review current status.');
    const args = launch ? (method === 'start' ? [profile().attempts, get('github-publish').checked === true] : [profile().attempts]) : [];
    if (method === 'stop_after_task') args.push(latest?.controller?.stop_identity);
    if (method === 'start_audit') args.push(get('audit-model').value.trim(), profile().goal, get('github-publish').checked === true, true);
    const result = await window.pywebview.api[method === 'start_audit' ? 'start_correcting_audit' : method](...args);
    if (method === 'select_plan' && result.ok && !result.cancelled) {
      const snapshot = await window.pywebview.api.snapshot(); render(snapshot);
      if (snapshot.controller?.model_preferences && !snapshot.controller.preferences_error && !configurationDirty) await bindModels();
    }
    const text = result.cancelled ? 'Cancelled. No work launched.' : result.error || result.message || result.warning || (method === 'stop_after_task' && result.ok ? 'Stop requested. Current task and safe checkpoint handling finish first.' : result.ok ? launch ? 'Launch accepted. Waiting for durable runner progress.' : method === 'download_audit' ? 'Verified audit report/log exported. No fix artifact was generated.' : '' : result.text || 'Action failed.');
    notice('message', text, result.cancelled ? 'muted' : result.warning ? 'amber' : !result.ok ? 'red' : launch ? 'muted' : 'green', result.cancelled || result.ok && !result.warning);
  } catch (error) { message('Action failed: ' + error, true); }
  finally {
    busy = false; ready = false; updateControls(); ready = true;
    await refresh(false);
  }
}
async function bindModels() {
  if (!latest?.controller?.repo || !jsonPlan()) return;
  const result = await window.pywebview.api.apply_configuration(profile());
  if (!result.ok) throw Error(result.error || 'Cannot bind model choices to this plan. Review Configuration and Save again.');
  configurationDirty = false;
}
async function workspaceAction(method, args, button) {
  if (busy || !ready || get(button).disabled) return;
  clearActionNotices();
  const noticeId = method === 'save_model_preferences' ? 'configuration-status' : 'batch-status';
  notice(noticeId);
  busy = true; updateControls();
  try {
    if (refreshing) await refreshing;
    const result = await window.pywebview.api[method](...args);
    if (result.ok && !result.cancelled) {
      if (method === 'choose_batch_parent' && result.path) { get('batch-parent').value = result.path; selectedBatch = ''; }
      if (method === 'create_batch' && result.path) selectedBatch = result.path;
      if (method === 'save_model_preferences') {
        configurationDirty = false;
        await bindModels();
      }
    }
    notice(noticeId, result.cancelled ? 'Cancelled. Saved selections unchanged.' : result.error || (result.ok ? method === 'save_model_preferences' ? 'Model choices saved.' : result.message || 'Selection updated.' : 'Action failed.'), result.cancelled ? 'muted' : !result.ok ? 'red' : 'green', result.cancelled || result.ok);
  } catch (error) { notice(noticeId, 'Configuration action failed: ' + error, 'red'); }
  finally { busy = false; ready = false; updateControls(); ready = true; await refresh(false); }
}
get('choose-batch-parent').onclick = () => workspaceAction('choose_batch_parent', [], 'choose-batch-parent');
get('create-batch').onclick = () => workspaceAction('create_batch', [get('batch-parent').value, get('batch-name').value], 'create-batch');
get('batch-name').oninput = () => { selectedBatch = ''; notice('batch-status'); refresh(false); };
get('save-batch').onclick = () => workspaceAction('save_batch', [get('batch-parent').value, selectedBatch || get('batch-parent').value + '/' + get('batch-name').value], 'save-batch');
function modelChanged(role) {
  const list = get(role === 'audit' ? 'audit-model' : 'model-' + role);
  const selected = list.value;
  if (selected) { list.replaceChildren(...Array.from(list.children).filter(option => option.value)); list.value = selected; }
  modelEfforts(role, get('effort-' + role).value); dirtyConfiguration();
}
function effortChanged(role) {
  const list = get('effort-' + role);
  const selected = list.value;
  if (selected) { list.replaceChildren(...Array.from(list.children).filter(option => option.value)); list.value = selected; }
  dirtyConfiguration();
}
get('audit-model').onchange = () => modelChanged('audit');
get('effort-audit').onchange = () => effortChanged('audit');
['a','b'].forEach(role => {
  get('model-' + role).onchange = () => modelChanged(role);
  get('effort-' + role).onchange = () => effortChanged(role);
});
get('save-models').onclick = () => workspaceAction('save_model_preferences', [preferences()], 'save-models');
let githubRefs = [], repositorySignature = null, publicationPreferenceRendered = false;
const githubRepo = () => (get('github-repository').value || '').trim();
function renderRefs(refs) {
  githubRefs = refs;
  ['github-source','github-existing'].forEach(id => {
    const list = get(id), previous = list.value; list.replaceChildren();
    refs.forEach((ref, index) => {
      const label = (ref.ref.startsWith('refs/heads/') ? 'Local: ' : 'Remote: ') + ref.ref + ' @ ' + ref.sha;
      const option = el('option', label); option.value = String(index); list.append(option);
    });
    list.value = refs[Number(previous)] ? previous : refs.length ? '0' : '';
  });
}
function renderRepository(c) {
  const signature = JSON.stringify([c.repo, c.repository]);
  if (signature !== repositorySignature) {
    repositorySignature = signature;
    get('github-repository').value = c.repository || '';
    renderRefs([]);
  }
  if (c.github?.ok && JSON.stringify(c.github.refs) !== JSON.stringify(githubRefs)) renderRefs(c.github.refs || []);
  if (c.github && !c.github.ok) renderRefs([]);
  get('github-connection').textContent = c.repository
    ? 'GitHub checkout: ' + c.repository + ' / ' + c.repo + '. Authentication is checked by Discover or explicit network actions.' + (c.github?.error ? ' Checkout unavailable: ' + c.github.error : '')
    : c.repo ? 'Local-only checkout: ' + c.repo + '. GitHub is optional; associate this checkout to use GitHub branch controls.'
    : 'Disconnected. Choose a local checkout or discover and select a GitHub repository.';
  get('github-selected').textContent = 'Selected branch: ' + (c.github?.branch || c.preflight?.branch || 'none');
  if (!publicationPreferenceRendered) {
    get('github-publish').checked = c.publication_preference === true;
    publicationPreferenceRendered = true;
  }
}
async function githubAction(method, args) {
  const actions = {
    github_repositories:(...a) => window.pywebview.api.github_repositories(...a),
    connect_github:(...a) => window.pywebview.api.connect_github(...a),
    select_repo:(...a) => window.pywebview.api.select_repo(...a),
    use_local_github:(...a) => window.pywebview.api.use_local_github(...a),
    github_branches:(...a) => window.pywebview.api.github_branches(...a),
    fetch_github:(...a) => window.pywebview.api.fetch_github(...a),
    select_github_ref:(...a) => window.pywebview.api.select_github_ref(...a),
    save_publication_preference:(...a) => window.pywebview.api.save_publication_preference(...a),
    push_approved_commits:(...a) => window.pywebview.api.push_approved_commits(...a)
  };
  if (busy || !ready || latest?.controller?.active !== false || latest?.controller?.uncertain || !Object.hasOwn(actions, method)) return;
  clearActionNotices(); notice('github-status');
  busy = true; updateControls();
  try {
    const result = await actions[method](...args);
    if (result.refs) renderRefs(result.refs);
    if (result.repositories) {
      get('github-discovered').replaceChildren();
      result.repositories.forEach(repo => { const option = el('option', repo); option.value = repo; get('github-discovered').append(option); });
    }
    notice('github-status', result.cancelled ? 'Cancelled. Checkout and saved selection unchanged.'
      : result.error || result.message || (method === 'github_repositories' && result.available ? 'Authenticated with gh. Choose a repository.' : result.ok ? 'Selection updated.' : 'Action failed.'), result.cancelled ? 'muted' : !result.ok ? 'red' : result.available === false ? 'amber' : 'green', result.cancelled || result.ok && result.available !== false);
    if (method === 'save_publication_preference' && !result.ok) get('github-publish').checked = latest?.controller?.publication_preference === true;
  } catch (error) {
    if (method === 'save_publication_preference') get('github-publish').checked = latest?.controller?.publication_preference === true;
    notice('github-status', 'Repository operation failed. Check authentication/connectivity or use a local checkout: ' + error, 'red');
  }
  finally { busy = false; await refresh(false); updateControls(); }
}
get('github-discover').onclick = () => githubAction('github_repositories', []);
get('github-connect').onclick = () => githubAction('connect_github', [githubRepo()]);
get('github-local').onclick = () => githubAction('select_repo', []);
get('github-associate').onclick = () => githubAction('use_local_github', [githubRepo()]);
get('github-refs').onclick = () => githubAction('github_branches', [githubRepo()]);
get('github-fetch').onclick = () => githubAction('fetch_github', [githubRepo()]);
get('github-mode').value = 'existing';
get('github-mode').onchange = () => {
  get('github-new-fields').hidden = get('github-mode').value !== 'new';
  get('github-existing-fields').hidden = get('github-mode').value === 'new';
};
function githubSelect(create) {
  const list = get(create ? 'github-source' : 'github-existing');
  const selected = list.value === '' ? null : githubRefs[Number(list.value)];
  if (!selected) return;
  const name = create ? get('github-destination').value.trim()
    : selected.ref.replace(/^refs\/heads\/|^refs\/remotes\/[^/]+\//, '');
  return githubAction('select_github_ref', [githubRepo(), name, selected.ref, selected.sha, create]);
}
get('github-create').onclick = () => githubSelect(true);
get('github-select').onclick = () => githubSelect(false);
get('github-publish').onchange = () => githubAction('save_publication_preference', [get('github-publish').checked === true]);
get('github-retry').onclick = () => githubAction('push_approved_commits', []);
get('nav-dashboard').onclick = () => navigate('dashboard');
get('nav-configuration').onclick = configure;
get('browse-plan').onclick = async () => {
  if (get('browse-plan').disabled) return;
  if (latest?.controller?.active === false && !latest?.controller?.uncertain) await act('select_plan');
};
get('start').onclick = () => act(resumable() ? 'resume' : 'start');
Object.entries({stop:'stop_after_task','start-audit':'start_audit','download-audit':'download_audit','download-logs':'download_logs'}).forEach(([id,method]) => { get(id).onclick = () => act(method); });
navigate('configuration');
updateControls();
window.addEventListener('pywebviewready', async () => {
  ready = true;
  try { await window.pywebview.api.discover_models(); }
  catch (error) { message('Model discovery unavailable: ' + error + '. Authenticate the local Codex CLI and restart the application.', true); }
  await refresh(false);
});
window.addEventListener('pagehide', () => { closed = true; });
window.addEventListener('pageshow', () => { closed = false; refresh(false); });
document.addEventListener('visibilitychange', () => { if (!document.hidden && !closed) { updateElapsed(); refresh(false); } });
setInterval(() => { if (!closed && !document.hidden) { updateElapsed(); expireNotices(); } }, 1000);
setInterval(() => refresh(false), 4000);
</script></body></html>'''


class NativeDialogs:
    """Mockable boundary, bound to a window only after create_window succeeds."""

    def __init__(self, webview, window):
        self._webview, self._window = webview, window

    def choose(self, kind):
        name = "OPEN" if kind == "plan" else "FOLDER"
        enum = getattr(self._webview, "FileDialog", None)
        dialog_type = getattr(enum, name) if enum is not None else getattr(self._webview, name + "_DIALOG")
        options = {"allow_multiple": False}
        if kind == "plan":
            options["file_types"] = ("JSON task plans (*.json)",)
        result = self._window.create_file_dialog(dialog_type, **options)
        return result[0] if result and not isinstance(result, str) else result

    def confirm(self, message):
        return self._window.create_confirmation_dialog("Confirm local runner launch", message)

    def save(self, filename):
        enum = getattr(self._webview, 'FileDialog', None)
        kind = getattr(enum, 'SAVE') if enum is not None else self._webview.SAVE_DIALOG
        result = self._window.create_file_dialog(kind, save_filename=filename,
                                                file_types=('JSON report (*.json)',))
        return result[0] if result and not isinstance(result, str) else result


class Bridge:
    """Small JS API. Selection never launches; each launch needs native confirmation.

    A fresh controller on run selection prevents stale metadata from a previous
    run making a legacy run appear resumable. Never replace a tracked live job.
    """

    def __init__(self, root: Path | None = None, *, controller=None,
                 dialogs=None, controller_factory=DesktopController):
        self._controller_factory = controller_factory
        self._controller = controller if controller is not None else controller_factory()
        self._dialogs = dialogs
        self._lock = threading.RLock()
        self._launch_lock = threading.Lock()
        self._auto_spawn_lock = threading.Lock()
        self._automatic_start = None
        self._auto_cancel = threading.Event()
        self._automatic_notice = None
        self._root = Path(root).expanduser() if root is not None else None
        self._selection_error = None
        self._approved_evidence = {}
        if root is not None:
            result = self.open_run(str(root))
            if not result["ok"]:
                self._selection_error = result["error"]

    @staticmethod
    def _failure(exc):
        return {"ok": False, "error": str(exc) or type(exc).__name__}

    def _select(self, kind, path):
        self._cancel_automatic_start()
        with self._lock:
            try:
                if path is None:
                    if self._dialogs is None:
                        raise ValueError("Native dialogs are unavailable.")
                    path = self._dialogs.choose(kind)
                    if not path:
                        return {"ok": True, "cancelled": True}
                if not isinstance(path, str) or not path.strip():
                    raise ValueError("Select a nonempty path.")
                status = self._controller.job_status()
                if status["active"] is not False or status.get("uncertain"):
                    raise ValueError("Cannot change selections while a job is active or its launch status is unknown.")
                if kind == "run":
                    candidate = self._controller_factory()
                    result = candidate.reopen(path)
                    if result["ok"]:
                        self._controller = candidate
                        self._root = candidate.logs
                else:
                    result = getattr(self._controller, "select_" + kind)(path)
                self._selection_error = result.get("error")
                if result.get("ok") and kind in {"repo", "run"} and hasattr(self._controller, "discover_models"):
                    self._controller.discover_models()
                return result
            except Exception as exc:
                self._selection_error = str(exc)
                return self._failure(exc)

    def _batch_dialog(self, kind):
        with self._lock:
            try:
                status = self._controller.job_status()
                if status['active'] is not False or status.get('uncertain'):
                    raise ValueError('Batch selection is locked while execution is active or uncertain.')
                if self._dialogs is None:
                    raise ValueError('Native dialogs are unavailable.')
                path = self._dialogs.choose(kind)
                return {'ok': True, 'path': path} if path else {'ok': True, 'cancelled': True}
            except (OSError, ValueError) as exc:
                return self._failure(exc)

    def choose_batch_parent(self):
        return self._batch_dialog('batch-parent')

    def choose_batch(self):
        return self._batch_dialog('batch')

    def create_batch(self, parent, name):
        with self._lock:
            return self._controller.configure_batch('create', parent=parent, name=name)

    def save_batch(self, parent, selected):
        self._cancel_automatic_start()
        with self._lock:
            return self._controller.configure_batch('save', parent=parent, selected=selected)

    def batch_draft_status(self, parent, name):
        with self._lock:
            return self._controller.batch_draft_status(parent, name)

    def select_repo(self, path=None):
        return self._select("repo", path)

    def _github(self, action, *args, **kwargs):
        if action not in {'list_repositories', 'branches', 'push_eligibility'}:
            self._cancel_automatic_start()
        try:
            result = self._controller.github(action, *args, **kwargs)
            self._selection_error = result.get("error")
            return result
        except Exception:
            self._selection_error = "Workspace operation failed. Check Git availability and repository access, then retry."
            return {"ok": False, "error": self._selection_error}

    def connect_github(self, repository):
        with self._lock:
            return self._github("connect", repository)

    def github_repositories(self):
        with self._lock:
            return self._github("list_repositories")

    def github_branches(self, repository):
        with self._lock:
            return self._github("branches", repository)

    def fetch_github(self, repository):
        with self._lock:
            return self._github("fetch", repository)

    def save_publication_preference(self, enabled):
        self._cancel_automatic_start()
        with self._lock:
            return self._controller.save_publication_preference(enabled)

    def create_github_branch(self, repository, name, base="main", confirmed_base=False):
        # Compatibility signature only: a browser boolean cannot authorize Git.
        return {"ok": False, "error": "Choose a fully qualified source ref and exact SHA, then confirm in the native dialog."}

    def use_local_github(self, repository):
        self._cancel_automatic_start()
        with self._lock:
            try:
                return self._controller.use_local_github(repository)
            except (OSError, ValueError) as exc:
                return self._failure(exc)

    def select_github_ref(self, repository, name, source_ref, source_sha, create=True):
        self._cancel_automatic_start()
        with self._lock:
            try:
                if type(create) is not bool or self._dialogs is None:
                    raise ValueError('Exact-ref selection requires a trusted native confirmation.')
                def confirm(choice):
                    return self._dialogs.confirm(
                        f"{'Create' if choice['create'] else 'Select'} development branch?"
                        f"\nRepository: {choice['repository']}\nLocal checkout: {choice['path']}"
                        f"\nCurrent checkout HEAD: {choice['starting_head']}"
                        f"\nExact source ref: {choice['source_ref']}\nCommit SHA: {choice['base_sha']}"
                        f"\nIntended destination: {choice['destination']}"
                        "\nThe source branch will remain unchanged. Publication requires separate run consent.")
                result = self._controller.select_github_ref(repository, name, source_ref, source_sha,
                                                            create=create, confirm=confirm)
                if result.get('ok') and not result.get('cancelled'):
                    self._root = None
                    self._selection_error = None
                return result
            except (OSError, ValueError, TypeError) as exc:
                return self._failure(exc)

    def checkout_github_branch(self, repository, name):
        return {"ok": False, "error": "Select the exact local ref and SHA using the branch selector."}

    def push_approved_commits(self):
        with self._lock:
            return self._controller.retry_publication()

    def select_plan(self, path=None):
        return self._select("plan", path)

    def discover_models(self):
        with self._lock:
            return self._controller.discover_models()

    def save_model_preferences(self, preferences):
        self._cancel_automatic_start()
        with self._lock:
            return self._controller.save_model_preferences(preferences)

    def refresh_models(self):
        with self._lock:
            return self._controller.refresh_models()

    def apply_configuration(self, profile):
        self._cancel_automatic_start()
        with self._lock:
            return self._controller.apply_configuration(profile)

    def _configured(self, *, audit_model=None, goal=None, attempts=None):
        """The native bridge accepts no client assertion of readiness."""
        if not hasattr(self._controller, 'configuration_status'):
            return  # Compatibility with injected non-production controllers.
        c = self._controller
        active = c.job_status()
        if active['active'] is not False or active.get('uncertain'):
            raise ValueError('A desktop run is already active or uncertain; inspect saved status.')
        if not c.refresh_models()['ok']:
            raise ValueError(c.catalog_error)
        status = c.configuration_status()
        if not status['ready']:
            raise ValueError(status['reason'])
        profile = c.configuration
        if audit_model is not None and (audit_model != profile['model_audit'] or goal != profile['goal']):
            raise ValueError('Audit selections changed. Apply configuration before launching.')
        if attempts is not None and attempts != profile['attempts']:
            raise ValueError('Retry budget changed. Apply configuration before launching.')

    def open_run(self, path=None):
        return self._select("run", path)

    def selected_paths(self):
        with self._lock:
            return self._controller.selected_paths()

    def job_status(self):
        with self._lock:
            try:
                status = dict(self._controller.job_status())
                if hasattr(self._controller, "audit_status"):
                    status["audit"] = self._controller.audit_status()
                if hasattr(self._controller, 'batch_status'):
                    status['batch'] = self._controller.batch_status()
                paths = self._controller.selected_paths()
                errors = {}
                for name in ("repo", "plan", "logs"):
                    value = paths[name]
                    if value and not (Path(value).is_file() if name == "plan" else Path(value).is_dir()):
                        errors[name] = "Selected path is missing or unavailable."
                plan_sha = None
                if paths["plan"] and "plan" not in errors:
                    try:
                        tasks, plan_sha = load_tasks(Path(paths["plan"]))
                        status["task_count"] = len(tasks)
                    except Exception as exc:
                        errors["plan"] = str(exc)
                state = read_run(self._root).get("state") if self._root else None
                if self._root and (not state or state.get("plan_sha256") != plan_sha):
                    # A newly selected plan cannot supply counts for a different
                    # inspected run. Prefer its durable manifest or Unknown.
                    status.pop("task_count", None)
                status["validation_errors"] = errors
                status["preflight"] = self._controller.preflight()
                status["start_ready"] = bool(
                    paths["repo"] and plan_sha and not errors
                    and status["active"] is False and not status.get("uncertain")
                    and status["preflight"].get("clean") is True
                    and not status["preflight"].get("start_error")
                    and not status["preflight"].get("errors"))
                eligible = status["start_ready"]
                audit = status.get("audit", {})
                status["audit_ready"] = eligible and audit.get("audit_ready") is True
                status["start_ready"] = eligible and (audit.get("start_approved") is True or audit.get("correction_ready") is True)
                if hasattr(self._controller, 'configuration_status'):
                    configuration = self._controller.configuration_status()
                    profile = self._controller.configuration
                    status.update(configuration_ready=configuration['ready'],
                                  configuration_reason=configuration['reason'], configuration=profile,
                                  models=self._controller.catalog, catalog_error=self._controller.catalog_error,
                                  model_preferences=self._controller.model_preferences,
                                  preferences_error=self._controller.preferences_error)
                    status['audit_ready'] &= configuration['ready']
                    status['start_ready'] &= configuration['ready']
                    audit_config = audit.get('configuration', {})
                    if profile and (audit_config.get('model') != profile.get('model_audit')
                                    or audit_config.get('goal') != profile.get('goal')):
                        status['start_ready'] = False
                        if audit.get('verified'):
                            status['audit_selection_error'] = ('Audit model or goal changed. Restore the audited settings '
                                                               'or revise the plan for a new one-shot audit.')
                unavailable = ("Run busy or child status unknown. Wait, then unchanged approval will be revalidated."
                    if status["active"] is not False or status.get("uncertain")
                    else " ".join(status["preflight"].get("errors", [])) or "Target must be clean and eligible." if not eligible else None)
                status["start_reason"] = unavailable or ("Verified APPROVE. Start requires native authorization."
                    if status["start_ready"] else audit.get("error") or "Start requires verified APPROVE evidence for the exact selected inputs.")
                status["audit_reason"] = unavailable or audit.get("error") or (
                    "This exact plan and target already consumed their one-shot audit. Inspect the saved result; revise the plan before another audit."
                    if not audit.get("audit_ready") else "Ready for audit with the saved model and supported reasoning.")
                # The controller and CLI revalidate again on launch.
                status["resume_ready"] = bool(
                    not errors and paths["repo"] and plan_sha and state
                    and (state.get("status") == "stopped" or
                         (state.get("auto_push") and state.get("status") == "checkpointing"))
                    and state.get("repo") == paths["repo"]
                    and state.get("plan_sha256") == plan_sha
                    and status["active"] is False and not status.get("uncertain")
                    and not status["preflight"].get("errors")
                    and not status["preflight"].get("resume_error"))
                if status['resume_ready'] and hasattr(self._controller, 'saved_model_profile'):
                    try:
                        from auto_coding.model_catalog import validate_profile
                        original = self._controller.saved_model_profile()
                        if original:
                            validate_profile(original, self._controller.catalog)
                        status['resume_models'] = original
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        status['resume_ready'] = False
                        status['start_reason'] = 'Resume unavailable: ' + str(exc)
                status["selection_error"] = self._selection_error
                repository = getattr(self._controller, "repository", None)
                status["publication_preference"] = self._controller.publication_preference()
                status["repository"] = repository
                if repository:
                    status["github"] = self._controller.github("branches", repository)
                    push = self._controller.github("push_eligibility", repository)
                    status["push"] = {"eligible": push.get("eligible", False), "reason": push.get("reason") or push.get("error")}
                else:
                    status["push"] = {"eligible": False, "reason": "Connect a managed GitHub repository with approved local checkpoints to publish."}
                return status
            except Exception as exc:
                return {"active": None, "uncertain": True, "exit_code": None,
                        "error": str(exc), "resume_ready": False}

    def _launch(self, action, attempts, auto_push=False):
        self._cancel_automatic_start()
        if not self._launch_lock.acquire(blocking=False):
            return {"ok": False, "error": "A launch confirmation is already in progress."}
        try:
            return self._confirmed_launch(action, attempts, auto_push)
        finally:
            self._launch_lock.release()

    def _confirmed_launch(self, action, attempts, auto_push=False, *, automatic=None):
        with self._lock:
            try:
                if automatic is not None:
                    self._check_automatic_start(automatic)
                if type(attempts) is not int or not 1 <= attempts <= 10:
                    raise ValueError("Attempts must be an integer between 1 and 10.")
                if action == 'start':
                    self._configured(attempts=attempts)
                    if self._controller.audit_status().get('correction_ready') is True:
                        accepted = self._controller.accept_corrected_plan()
                        if not accepted.get('ok'):
                            raise ValueError(accepted.get('error') or 'No exact approved correction is available.')
                        self._root = self._controller.logs
                paths = self._controller.selected_paths()
                if type(auto_push) is not bool:
                    raise ValueError("Auto-push must be explicitly selected.")
                saved_publication = None
                if action == "resume" and self._controller.logs:
                    saved_publication = read_run(self._controller.logs).get("state", {}).get("auto_push")
                    auto_push = bool(saved_publication)
                branch = self._controller.preflight()["branch"]
                publication = self._controller.publication_choice() if action == 'start' and auto_push else None
                approval = None
                if action == "start":
                    approval = self._controller.audit_status()
                    if not approval.get("start_approved"):
                        raise ValueError(approval.get("error") or "Start requires verified APPROVE audit evidence.")
                    if hasattr(self._controller, 'configuration'):
                        profile = self._controller.configuration
                        audit_config = approval.get('configuration', {})
                        if (audit_config.get('model') != profile['model_audit']
                                or audit_config.get('goal') != profile['goal']):
                            raise ValueError('Audit model or goal differs from configuration; verified approval required.')
                requested_models = getattr(self._controller, 'configuration', None)
                if action == 'resume' and self._controller.logs:
                    requested_models = (self._controller.saved_model_profile()
                                        if hasattr(self._controller, 'saved_model_profile') else None)
                requested_models = dict(requested_models) if requested_models else None
                model_description = (f"A: {requested_models['model_a']} ({requested_models['effort_a']}); "
                                     f"B: {requested_models['model_b']} ({requested_models['effort_b']})"
                                     if requested_models else 'Original CLI settings; no new model overrides.')
                destination = publication if action == 'start' else saved_publication
                publication_description = ''
                if destination:
                    publication_description = (
                        '\nPublish only after final full Sandbox success:'
                        f"\nGitHub repository: {destination['repository']}"
                        f"\nDestination: refs/heads/{destination['branch']}"
                        f"\nExact source ref: {destination.get('source_ref', 'saved original selection')}"
                        f"\nBase commit: {destination.get('base_sha', 'saved original base')}"
                        f"\nStarting HEAD: {destination.get('starting_head', 'saved original HEAD')}"
                        f"\nExpected remote commit: {destination.get('expected_remote') or 'new branch'}")
                message = (f"{action.upper()} the local runner?\nRepository: {paths['repo']}"
                           + (f"\nManaged GitHub repository: {self._controller.repository}"
                              if getattr(self._controller, 'repository', None) else "")
                           + f"\nBranch: {branch or 'Unknown (launch will be blocked)'}"
                           f"\nPlan: {paths['plan']}\nSelected logs: {paths['logs']}"
                           + (f"\nApproved audit: {approval['directory']}"
                              f"\nAudit identity: {json.dumps(approval.get('identity'), sort_keys=True)}"
                              if approval is not None else "\nResume uses this run's persisted authorization and recovery checks.")
                           + f"\nAuthorized models/reasoning: {model_description}"
                           + f"\nAttempts: {attempts}\nThe runner may modify and commit project files."
                           + (publication_description
                            if auto_push else "\nCheckpoints remain local. No automatic push, merge, force-push or branch creation.")
                           + "\nNO automatic main merge or force push."
                           "\nLocal Codex CLI authentication is required."
                           "\nClosing the window leaves the runner alive in the background.")
                if self._dialogs is None:
                    raise ValueError("Launch requires native confirmation; dialogs are unavailable.")
                if self._dialogs.confirm(message) is not True:
                    return {"ok": False, "cancelled": True, "error": "Launch cancelled."}
                if self._controller.preflight()["branch"] != branch:
                    raise ValueError("Git branch changed during confirmation. Inspect the current branch and confirm again.")
                if publication is not None:
                    if self._controller.publication_choice() != publication:
                        raise ValueError('Publication repository, destination, remote or starting commit changed during confirmation.')
                if approval is not None:
                    current = self._controller.audit_status()
                    if (not current.get("start_approved")
                            or any(current.get(key) != approval.get(key) for key in ("identity", "directory"))):
                        raise ValueError("Approved audit changed during confirmation. Inspect the selected inputs and confirm again.")
                if action == 'start':
                    self._configured(attempts=attempts)
                    if getattr(self._controller, 'configuration', None) != requested_models:
                        raise ValueError('Model configuration changed during confirmation. Review and confirm again.')
                elif hasattr(self._controller, 'saved_model_profile'):
                    if self._controller.saved_model_profile() != requested_models:
                        raise ValueError('Saved model profile changed during confirmation. Review and confirm again.')
                options = {"attempts": attempts}
                if automatic is not None:
                    self._check_automatic_start(automatic)
                    options['start_guard'] = lambda: self._automatic_spawn(automatic)
                if action == "start" and auto_push:
                    options["auto_push"] = True
                    self._controller._publication_consent = publication
                try:
                    result = getattr(self._controller, action)(**options)
                finally:
                    if publication is not None:
                        self._controller._publication_consent = None
                # Even a failed launch may have created useful diagnostic logs.
                if self._controller.logs is not None:
                    self._root = self._controller.logs
                return result
            except Exception as exc:
                return self._failure(exc)

    def start(self, attempts=3, auto_push=False):
        return self._launch("start", attempts, auto_push)

    def start_audit(self, model="", goal="", auto_push=False, *, correction=False, automatic_correction=False):
        # Install the new session ticket before waiting for the bridge lock so
        # Stop during that wait cannot be lost by replacing its cancelled event.
        with self._auto_spawn_lock:
            self._auto_cancel.set()
            cancel = threading.Event()
            self._auto_cancel = cancel
        if not self._launch_lock.acquire(blocking=False):
            return {"ok": False, "error": "A launch confirmation is already in progress."}
        try:
            with self._lock:
                context = None
                context_error = None
                if self._dialogs is None:
                    raise ValueError("Audit launch requires native confirmation; dialogs are unavailable.")
                if not isinstance(model, str) or not model.strip():
                    raise ValueError("Configure an explicit audit model and supported reasoning first.")
                self._configured(audit_model=model, goal=goal)
                requested_profile = dict(self._controller.configuration) if getattr(self._controller, 'configuration', None) else None
                paths = self._controller.selected_paths()
                message = (f"Start {'bounded correcting' if correction else 'one read-only'} plan audit?\nRepository: {paths['repo']}\nPlan: {paths['plan']}"
                           f"\nAudit model: {model}\nReasoning: {(requested_profile or {}).get('effort_audit', 'high').capitalize()}\nGoal: {goal}"
                           "\nAfter verified approval and audit completion, Start will request native confirmation."
                           + ("\nAt most five rewrite attempts, each followed by independent audit. Only bounded JSON clarifications are permitted. Use Accept Corrected Plan then Start after approval." if correction else "\nLogs and the one-shot ledger stay outside the target.")
                           + "\nClosing the window leaves the runner alive. Failed or uncertain calls cannot be repeated.")
                if correction and automatic_correction:
                    message = message.replace('Use Accept Corrected Plan then Start after approval.',
                        'The exact approved revision will be selected before native Start confirmation.')
                if self._dialogs.confirm(message) is not True:
                    return {"ok": False, "cancelled": True, "error": "Audit launch cancelled."}
                self._configured(audit_model=model, goal=goal)
                if getattr(self._controller, 'configuration', None) != requested_profile:
                    raise ValueError('Model configuration changed during confirmation. Review and confirm again.')
                if hasattr(self._controller, 'automatic_audit_context'):
                    try:
                        context = self._controller.automatic_audit_context()
                    except Exception as exc:
                        context_error = str(exc)
                result = (self._controller.start_correcting_audit if correction else self._controller.start_audit)(model=model, goal=goal)
                if self._controller.logs is not None:
                    self._root = self._controller.logs
                self._automatic_start = None
                self._automatic_notice = None
                if ((not correction or automatic_correction) and result.get('ok') is True and not result.get('reused')
                        and getattr(self._controller, 'process', None) is not None
                        and hasattr(self._controller, 'automatic_audit_context')):
                    try:
                        if result.get('error') or self._controller._launch_uncertain:
                            raise ValueError('Audit launch status is uncertain. Inspect saved logs.')
                        if context is None:
                            raise ValueError(context_error or 'Saved audit inputs unavailable.')
                        if self._controller.automatic_audit_context() != context:
                            raise ValueError('Audit inputs changed during launch.')
                        intent = self._controller.logs / 'desktop-audit.json'
                        saved_intent = json.loads(intent.read_text(encoding='utf-8'))
                        if (saved_intent['identity'] != context['identity']
                                or saved_intent['configuration'] != context['configuration']):
                            raise ValueError('Audit inputs changed during launch.')
                        self._automatic_start = dict(context=context, cancel=cancel, auto_push=auto_push is True, correction=correction,
                            controller=self._controller, logs=self._controller.logs,
                            process=self._controller.process, intent=saved_intent, intent_path=intent)
                    except Exception as exc:
                        self._automatic_notice = 'Automatic Start disabled: ' + str(exc)
                return result
        except Exception as exc:
            return self._failure(exc)
        finally:
            self._launch_lock.release()

    def start_correcting_audit(self, model="", goal="", auto_push=False, automatic=False):
        return self.start_audit(model, goal, auto_push, correction=True, automatic_correction=automatic is True)

    def accept_corrected_plan(self):
        self._cancel_automatic_start()
        with self._lock:
            result = self._controller.accept_corrected_plan()
            if result.get('ok'):
                self._root = self._controller.logs
            return result

    def stop_after_task(self, expected):
        # Do this before waiting for a native confirmation holding _lock.
        self._cancel_automatic_start()
        with self._lock:
            try:
                ticket = self._automatic_start
                if (ticket is not None and self._controller is ticket['controller']
                        and self._controller.logs == ticket['logs']):
                    self._automatic_start = None
                    if ticket.get('correction'):
                        return self._controller.stop_after_task(expected)
                    return {'ok': True, 'message': 'Automatic Start cancelled. The read-only audit finishes normally; no run will launch automatically.'}
                return self._controller.stop_after_task(expected)
            except Exception as exc:
                return self._failure(exc)

    def resume(self, attempts=3):
        return self._launch("resume", attempts)

    def _cancel_automatic_start(self):
        # Lock order: release this lock before acquiring the bridge/controller
        # locks. The launch path holds those locks when it reaches Popen.
        with self._auto_spawn_lock:
            self._auto_cancel.set()

    @contextmanager
    def _automatic_spawn(self, ticket):
        # Input verification can be slow; Stop remains responsive throughout it.
        self._check_automatic_start(ticket, spawning=True)
        with self._auto_spawn_lock:
            if ticket['cancel'].is_set():
                raise ValueError('Automatic Start cancelled before launch.')
            # Cancellation and the Popen decision share one critical section.
            # A Stop ordered after spawn still follows ordinary safe-stop gates.
            yield

    def _check_automatic_start(self, ticket, *, spawning=False):
        c = self._controller
        if (ticket['cancel'].is_set() or c is not ticket['controller']
                or (not spawning and c.logs != ticket['logs'])):
            raise ValueError('Automatic Start cancelled. Use Start after reviewing the selected inputs.')
        if c.automatic_audit_context() != ticket['context']:
            raise ValueError('Audit inputs or saved configuration changed. Review before Start.')
        intent = json.loads(ticket.get('intent_path', ticket['logs'] / 'desktop-audit.json').read_text(encoding='utf-8'))
        if intent != ticket['intent']:
            raise ValueError('Audit launch record changed. Inspect saved logs before Start.')
        if ticket['cancel'].is_set():
            raise ValueError('Automatic Start cancelled during input verification.')

    def _advance_automatic_start(self):
        """Polling recovers lost UI callbacks; a consumed ticket is never retried."""
        ticket = self._automatic_start
        if ticket is None:
            return
        try:
            self._check_automatic_start(ticket)
            status = self._controller.job_status()
            if (status.get('uncertain') or status.get('stop_requested') or status.get('error')
                    or status.get('outcome') in {'failed', 'stopped', 'cancelled'}):
                raise ValueError('Audit activity or cleanup is uncertain, or Stop was requested.')
            code = ticket['process'].poll()
            if code is None:
                if self._controller.process is not ticket['process']:
                    raise ValueError('Tracked audit process changed.')
                return
            if type(code) is not int or code != 0 or status.get('exit_code') != 0:
                raise ValueError('Audit process did not complete successfully. Inspect audit logs.')
            if status.get('active') is not False:
                raise ValueError('Another job is active. Review before Start.')
            if ticket.get('correction'):
                accepted = self._controller.accept_corrected_plan()
                if not accepted.get('ok'):
                    raise ValueError(accepted.get('error') or 'No exact approved correction is available.')
                ticket['logs'] = self._controller.logs
                ticket['context'] = self._controller.automatic_audit_context()
                ticket['approved_directory'] = str(self._controller.logs)
                self._root = self._controller.logs
                self._check_automatic_start(ticket)
            approval = self._controller.audit_status()
            if (approval.get('status') != 'APPROVE' or approval.get('verified') is not True
                    or approval.get('start_approved') is not True
                    or approval.get('identity') != ticket['context']['identity']
                    or approval.get('directory') != ticket.get('approved_directory', ticket['intent']['directory'])):
                raise ValueError(approval.get('error') or 'Audit did not provide verified APPROVE evidence.')
            self._automatic_start = None
            if not self._launch_lock.acquire(blocking=False):
                raise ValueError('A manual launch is already in progress. Automatic Start cancelled.')
            try:
                result = self._confirmed_launch('start', ticket['context']['saved']['profile']['attempts'],
                                                auto_push=ticket.get('auto_push', False), automatic=ticket)
                self._automatic_notice = result.get('error') if not result.get('ok') else None
            finally:
                self._launch_lock.release()
        except Exception as exc:
            self._automatic_start = None
            self._automatic_notice = 'Automatic Start disabled: ' + str(exc)

    def _audit_export_root(self):
        if self._root:
            # A stopped/failed saved audit can have diagnostics but no report.
            if self._root.parent.name == '02_Audit':
                from auto_coding.diagnostic_export import originating_batch
                if originating_batch(self._root) is not None:
                    return self._root
            for root in (self._root, self._root / 'audit'):
                if (root / 'audit-evidence.json').exists():
                    return root
            # CLI runs do not persist a selectable plan path. Their matching
            # state/manifest binding still identifies the historical audit.
            records = [export_file(self._root, name) for name in ('state.json', 'run-manifest.json')]
            if all(record['ok'] for record in records):
                state, manifest = [json.loads(record['text']) for record in records]
                binding = state.get('plan_audit')
                if binding and binding == manifest.get('plan_audit'):
                    from auto_coding import plan_audit
                    root = Path(binding['directory'])
                    saved = export_file(root, 'audit-evidence.json')
                    if saved['ok']:
                        evidence = json.loads(saved['text'])
                        if (plan_audit.digest(evidence) == binding.get('evidence_sha256')
                                and evidence['identity']['plan_sha256'] == state.get('plan_sha256')
                                and evidence['identity']['target']['repo'] == state.get('repo')):
                            return root  # export_audit independently verifies its ledger/report.
        audit = self._controller.audit_status()
        if audit.get('report') and audit.get('directory'):
            return Path(audit['directory'])
        raise ValueError('No verified audit report available. Open saved audit logs.')

    def _download(self, kind):
        with self._lock:
            try:
                root = self._audit_export_root() if kind == 'audit' else self._root
                if root is None:
                    raise ValueError('No run selected. Open run logs first.')
                from auto_coding.diagnostic_export import originating_batch, export_diagnostics
                selected = self.selected_paths()
                forbidden = (selected['repo'],) if selected.get('repo') else ()
                if originating_batch(root, forbidden) is not None:
                    job = self.job_status()
                    destination = export_diagnostics(root, kind, forbidden=forbidden,
                        active=bool(job.get('active') or job.get('uncertain')))
                    return {'ok': True, 'message': f'Download saved: {destination}', 'path': str(destination)}
                if self._dialogs is None:
                    raise ValueError('Native Save As is unavailable.')
                identity = directory_identity(root)
                selected = self.selected_paths()
                build = lambda: (export_audit(root) if kind == 'audit' else
                    export_run(root, self._approved_evidence.get(identity, {})))
                initial = build()  # Validate before Save As; re-read after the dialog.
                filename = 'audit-report.json' if kind == 'audit' else 'run-logs.json'
                # Historical exports follow their original workflow, even after
                # the operator saves another batch for future launches.
                context = self._root or root
                if context.parent.name in ('02_Audit', '03_Runs'):
                    filename = str(context.parent.parent / '04_Exports' / filename)
                destination = self._dialogs.save(filename)
                if not destination:
                    return {'ok': False, 'cancelled': True, 'message': 'Download cancelled. No export written.'}
                if not isinstance(destination, str) or not Path(destination).is_absolute():
                    raise ValueError('Save As must select an absolute filename.')
                if self.selected_paths() != selected or directory_identity(root) != identity:
                    raise ValueError('Selected directory changed during Save As. Reopen and retry.')
                destination = Path(destination)
                resolved = destination.resolve(strict=False)
                if destination.parent.resolve(strict=True) != destination.parent.absolute():
                    raise ValueError('Save As directory must not contain links.')
                forbidden = [Path(identity[0])]
                if self._root:
                    forbidden.append(self._root.resolve())
                if selected.get('repo'):
                    forbidden.append(Path(selected['repo']).resolve())
                if kind == 'audit':
                    forbidden.append(Path(initial['identity']['target']['repo']).resolve())
                if any(resolved == path or resolved.is_relative_to(path) for path in forbidden):
                    raise ValueError('Save exports outside the target checkout and original log directories.')
                payload = build()
                # Redact values before encoding, so exported JSON stays valid.
                def clean(value):
                    if isinstance(value, dict):
                        return {redact_export(str(k)): ('[redacted]' if any(s in str(k).casefold()
                            for s in ('password', 'secret', 'credential', 'api_key', 'authorization')) else clean(v))
                            for k, v in value.items()}
                    if isinstance(value, list):
                        return [clean(v) for v in value]
                    return redact_export(value) if isinstance(value, str) else value
                content = json.dumps(clean(payload), ensure_ascii=False, indent=2)
                if len(content.encode('utf-8')) > 12 * 1024 * 1024:
                    raise ValueError('Export exceeds the 12 MB total limit; select fewer evidence files.')
                # Exclusive creation prevents silent overwrite, including symlinks.
                with destination.open('x', encoding='utf-8') as stream:
                    stream.write(content)
                return {'ok': True, 'message': f'Download saved: {destination}'}
            except FileExistsError:
                return {'ok': False, 'error': 'Destination exists. Choose a new filename; no file was overwritten.'}
            except Exception as exc:
                return self._failure(exc)

    def download_audit(self):
        return self._download('audit')

    def download_logs(self):
        return self._download('run')

    def snapshot(self):
        with self._lock:
            self._advance_automatic_start()
            status = self.job_status()
            status['automatic_start_pending'] = bool(
                self._automatic_start and not self._automatic_start['cancel'].is_set())
            if self._automatic_notice:
                status['selection_error'] = self._automatic_notice
            try:
                data = read_run(self._root) if self._root else {"root":"", "exists":False, "state":None, "state_error":"Ready. Select a project and task plan, or open an existing run for inspection.", "events":[], "event_errors":[], "empty":True}
            except Exception as exc:
                data = {"root": str(self._root), "exists": False, "state": None,
                        "state_error": str(exc), "events": [], "event_errors": [], "empty": True}
            try:
                audit_root = self._audit_export_root()
                from auto_coding.diagnostic_export import originating_batch
                if originating_batch(audit_root) is None:
                    export_audit(audit_root, diagnostics=False)
                status['audit_export_available'] = True
            except Exception:
                status['audit_export_available'] = False
            data["controller"] = {**self.selected_paths(), **status}
            return data

    def evidence(self, name):
        with self._lock:
            if not isinstance(name, str):
                return {"ok": False, "text": "Evidence name must be a relative path string."}
            try:
                result = read_evidence(self._root, name) if self._root else {"ok":False, "text":"No log directory selected."}
                if result['ok'] and export_file(self._root, name)['ok']:
                    self._approved_evidence.setdefault(directory_identity(self._root), {})[name] = hashlib.sha256(
                        result['text'].encode('utf-8')).hexdigest()
                return result
            except Exception as exc:
                return {"ok": False, "text": f"Evidence could not be read: {exc}"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Auto-Coding desktop and run log viewer")
    parser.add_argument("--logs", type=Path, help="existing run log directory")
    parser.add_argument("--repo", type=Path, help="explicit clean target checkout on a feature branch")
    args = parser.parse_args(argv)
    try:
        import webview
    except ImportError:
        print("Desktop window requires optional pywebview. Install with: python -m pip install 'pywebview[winforms]'", file=sys.stderr)
        return 2
    try:
        api = Bridge(args.logs)
        if args.repo is not None:
            original = api._controller.repo
            result = api.select_repo(str(args.repo))
            if not result.get('ok'):
                raise ValueError(result.get('error'))
            if args.logs is not None and original is not None and original != api._controller.repo:
                raise ValueError('--repo must match the original repository saved in --logs.')
            check = api._controller.preflight()
            if args.logs is None and (check['errors'] or check['clean'] is not True):
                raise ValueError('Explicit --repo requires a clean target feature branch. ' + ' '.join(check['errors']))
        window = webview.create_window("Auto-Coding - Run Dashboard", html=HTML, js_api=api, width=1280, height=800, min_size=(360, 400))
        api._dialogs = NativeDialogs(webview, window)
        webview.start()
        return 0
    except Exception as exc:
        print(f"Could not start the desktop window. On Windows install Microsoft Edge WebView2 Runtime and pywebview: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

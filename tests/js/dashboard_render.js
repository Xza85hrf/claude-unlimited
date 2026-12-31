// Runs the real static/app.js against a stub DOM and prints what a grok and a
// codex profile render as. No build, no network: `node tests/js/dashboard_render.js`.
// Prints one JSON object; tests/test_dashboard_grok_ui.py asserts on it.
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const root = path.resolve(__dirname, '..', '..', 'claude_unlimited');
const en = JSON.parse(fs.readFileSync(path.join(root, 'locales', 'en.json'), 'utf8'));
const src = ['theme.js', 'app.js'].map((file) => fs.readFileSync(path.join(root, 'static', file), 'utf8')).join('\n');

const els = {};
function makeEl(id) {
  const classes = new Set();
  const base = {
    id, dataset: {}, style: { setProperty() {} }, textContent: '', innerHTML: '', value: '',
    firstChild: { textContent: '' }, children: [], handlers: {},
    classList: {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c),
      toggle: (c, on) => { (on === undefined ? !classes.has(c) : on) ? classes.add(c) : classes.delete(c); },
      contains: (c) => classes.has(c),
    },
    attrs: {}, setAttribute(k, v) { base.attrs[k] = String(v); },
    addEventListener(type, handler) { base.handlers[type] = handler; },
    getAttribute() { return null; }, removeAttribute() {},
    querySelector: () => makeEl('q'), querySelectorAll: () => [], appendChild() {}, remove() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 0, height: 0 }),
    replaceChildren() {}, closest: () => null, focus() {},
    click() { if (this.handlers.click) this.handlers.click(); },
  };
  return base;
}
const document = {
  getElementById: (id) => (els[id] = els[id] || makeEl(id)),
  querySelector: () => ({ content: 'csrf', getAttribute: () => '', addEventListener() {}, remove() {} }),
  querySelectorAll: () => [],
  createElement: () => makeEl('created'),
  addEventListener() {}, documentElement: makeEl('html'), body: makeEl('body'),
};
const calls = [];
let responses = {};
const sandbox = {
  document, console,
  window: { addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }),
            innerWidth: 1200, location: { pathname: '/', search: '', href: '' }, history: { pushState() {}, replaceState() {} } },
  navigator: { language: 'en', clipboard: {} }, localStorage: { getItem: () => null, setItem() {} },
  history: { pushState() {}, replaceState() {} }, location: { pathname: '/', search: '', href: '' },
  setInterval() { return 0; }, setTimeout() { return 0; }, clearTimeout() {}, clearInterval() {},
  MutationObserver: class { observe() {} disconnect() {} }, requestAnimationFrame() {}, AbortController, URLSearchParams, Intl, Date, Math, JSON,
  fetch: async (url, opts = {}) => {
    calls.push({ url, method: opts.method || 'GET', body: opts.body || null });
    const hit = await responses[url];
    if (hit?.json) return { ok: false, status: 502, json: hit.json };
    return { ok: !!hit, status: hit ? 200 : 404, json: async () => hit || { error: 'offline' } };
  },
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
process.on('unhandledRejection', () => {});
vm.runInContext(src, sandbox, { filename: 'app.js' });
const run = (code) => vm.runInContext(code, sandbox);
const text = (html) => String(html).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

(async () => {
  run(`_strings = ${JSON.stringify(en)}`);
  const modelMap = {
    mapping: [
      { claude_model: 'claude-opus-5-5', claude_label: 'Opus 5.5', model: 'grok-x', reasoning_effort: 'high' },
      { claude_model: 'claude-haiku-5-5', claude_label: 'Haiku 5.5', model: 'grok-y', reasoning_effort: 'low' }],
    selectable_models: [{ id: 'grok-x', label: 'Grok X' }, { id: 'grok-y', label: 'Grok Y' }],
    claude_selectable_models: [{ id: 'claude-opus-5-5', label: 'Opus 5.5' }, { id: 'claude-haiku-5-5', label: 'Haiku 5.5' },
                               { id: 'claude-sonnet-5-5', label: 'Sonnet 5.5' }, { id: 'claude-fable-5-5', label: 'Fable 5.5' }],
    reasoning_efforts: ['low', 'medium', 'high', 'xhigh'],
    defaults: [{ claude_model: 'claude-fable-5-5', model: 'grok-y', effort: 'medium' }],
  };
  responses = { '/api/grok/model-map': modelMap, '/api/settings': { settings: {} } };

  const grok = { id: 'g1', name: 'Grok A', kind: 'grok', auth_mode: 'grok_subscription', plan: 'SuperGrok Lite',
    enabled: true, status_word: 'exhausted', state: 'exhausted', priority: 1, switch_threshold: 98, automatic: true,
    usage_5h_percent: 100, usage_5h_resets_at: null, usage_window_label: 'weekly', usage_7d_percent: null,
    codex_model: 'grok-x', codex_reasoning_effort: 'high', live_agents: 0 };
  const codex = { ...grok, id: 'c1', name: 'Codex A', kind: 'codex', auth_mode: 'chatgpt_subscription', plan: 'plus',
    codex_model: null, codex_reasoning_effort: null, max_concurrency: 3, background_max_concurrency: 1 };
  const api = { ...grok, id: 'a1', name: 'Server', kind: 'api', auth_mode: 'api_key', plan: null, cost_usd_total: null, tokens_total: 0, max_silence_seconds: 900 };
  run(`_lastProfiles = ${JSON.stringify([grok, codex, api])}`);

  const out = {};
  const dayFormat = { day: 'numeric', month: 'short' };
  out.stats_labels = {
    day: run("statsAxisLabel('2026-12-26', 'day')"),
    week: run("statsAxisLabel('2026-12-26', 'week')"),
    month: run("statsAxisLabel('2026-12-01', 'month')"),
    hour: run("statsAxisLabel('2026-12-26T14:00:00-05:00', 'hour')"),
  };
  out.expected_stats_labels = {
    day: new Date(2026, 11, 26).toLocaleDateString(undefined, dayFormat),
    week: new Date(2026, 11, 26).toLocaleDateString(undefined, dayFormat),
    month: new Date(2026, 11, 1).toLocaleDateString(undefined, { month: 'short' }),
    hour: '14:00',
  };
  out.grok_card = text(run(`renderProfileCard(${JSON.stringify(grok)})`));
  out.codex_card = text(run(`renderProfileCard(${JSON.stringify(codex)})`));
  // A key billed per token shows its token limit in the table, never a percentage.
  const key = { ...grok, name: 'Key', auth_mode: 'api_key', plan: null, usage_5h_percent: null, token_threshold: null, tokens_total: 0, cost_usd_total: null };
  out.threshold_cells = {};
  for (const [name, p] of Object.entries({
    gemini: { ...key, kind: 'gemini', token_threshold: 2000000 }, gemini_unset: { ...key, kind: 'gemini' },
    api: { ...key, kind: 'api', token_threshold: 2000000 }, grok })) {
    const html = run(`renderProfileTableRow(${JSON.stringify(p)})`);
    out.threshold_cells[name] = text(html.match(/data-action="threshold"[^>]*>([\s\S]*?)<svg/)[1]);
  }
  out.grok_badge_no_plan = text(run(`planBadge(${JSON.stringify({ ...grok, plan: null })})`));

  run(`openProfileDetailModal('g1')`);
  out.grok_detail = {
    sub: els.pd_sub.textContent, status: els.pd_status_tag.textContent, bars: text(els.pd_bars.innerHTML),
    grok_fields: els.pd_grok_fields.style.display, codex_fields: els.pd_codex_fields.style.display,
    model: els.pd_grok_model.dataset.value, effort: els.pd_grok_reasoning.dataset.value,
    model_help: text(els.pd_grok_model_help.innerHTML), concurrency_fields: els.pd_concurrency_fields.style.display,
  };
  els.pd_grok_model.dataset.value = 'grok-y';
  els.pd_grok_reasoning.dataset.value = '';
  els.pd_name_input.value = 'Grok A';
  els.pd_priority_val.textContent = '1';
  els.pd_threshold_val.textContent = '98';
  responses['/api/profiles/g1'] = { profile: grok };
  calls.length = 0;
  await run(`saveProfileDetail()`);
  out.grok_detail_save = JSON.parse((calls.find((c) => c.method === 'PATCH') || {}).body || 'null');

  // The sort list is built before the texts arrive and has to follow each language.
  const sort = els.profileSortSelect;
  const sortValue = { textContent: '' };
  sort.querySelector = () => sortValue;
  sort.dataset.value = 'usage';
  out.profile_sort = {};
  for (const code of ['es', 'en']) {
    responses[`/api/locales/${code}`] = { strings: JSON.parse(fs.readFileSync(path.join(root, 'locales', `${code}.json`), 'utf8')) };
    await run(`setLanguage('${code}', { persist: false })`);
    out.profile_sort[code] = { list: sort._cuOptions.map((o) => o.label), closed: sortValue.textContent };
  }

  run(`openProfileDetailModal('c1')`);
  out.codex_detail = {
    sub: els.pd_sub.textContent, bars: text(els.pd_bars.innerHTML),
    grok_fields: els.pd_grok_fields.style.display, codex_fields: els.pd_codex_fields.style.display,
    concurrency_fields: els.pd_concurrency_fields.style.display,
    slots: [els.pd_max_concurrency_input.value, els.pd_background_max_concurrency_input.value].map(String),
  };
  els.pd_name_input.value = 'Codex A';
  els.pd_max_concurrency_input.value = '4';
  els.pd_background_max_concurrency_input.value = '';
  responses['/api/profiles/c1'] = { profile: codex };
  calls.length = 0;
  await run(`saveProfileDetail()`);
  out.codex_detail_save = JSON.parse((calls.find((c) => c.method === 'PATCH') || {}).body || 'null');

  // "Ollama" in Add profile: the API endpoint form with an address and a key filled in.
  const [url, credential] = ['f_base_url', 'f_credential'].map((id) => document.getElementById(id));
  const pick = (card) => { run(`selectType('${card}')`); return [url.value, credential.value]; };
  credential.value = 'sk-ant-typed-before';
  out.ollama = { picked: pick('ollama'), form: [els.manualPane.style.display, els.f_base_url_wrap.style.display] };
  document.getElementById('f_name').value = 'Local';
  calls.length = 0;
  await run(`submitProfile()`);
  out.ollama.sent = JSON.parse(calls.find((c) => c.method === 'POST').body);
  url.value = 'http://192.168.1.20:11434';
  out.ollama.picked_again = pick('ollama');
  out.ollama.edited_then_api = pick('api');
  pick('ollama');
  out.ollama.then_api = pick('api');
  run(`openProfileDetailModal('a1')`);
  out.api_silence = [String(els.pd_max_silence_input.value)];
  els.pd_name_input.value = 'Server';
  responses['/api/profiles/a1'] = { profile: api };
  for (const typed of ['1800', '']) {
    run(`openProfileDetailModal('a1')`);
    els.pd_max_silence_input.value = typed;
    calls.length = 0;
    await run(`saveProfileDetail()`);
    out.api_silence.push(JSON.parse(calls.find((c) => c.method === 'PATCH').body).max_silence_seconds);
  }
  // "Tell the model what was left out": an API profile's switch in the edit dialog, then in Add profile.
  const local = { ...key, id: 'a1', name: 'Local', kind: 'api', note_left_out: true };
  const noteRow = () => [els.pd_note_left_out_row?.style.display, els.pd_note_left_out_toggle?.classList.contains('off')];
  const sentBy = async (code, method) => {
    calls.length = 0;
    await run(code);
    return JSON.parse(calls.find((c) => c.method === method)?.body || '{}').note_left_out;
  };
  delete responses['/api/profiles/a1'];   // a save that is refused leaves the dialog open
  run(`openProfileDetailModal('c1')`);   // a step above has opened another one
  out.note_left_out = { codex: noteRow() };
  run(`_lastProfiles = ${JSON.stringify([grok, codex, local])}`);
  run(`openProfileDetailModal('a1')`);
  els.pd_name_input.value = 'Local';
  out.note_left_out.api = noteRow();
  out.note_left_out.saved = [await sentBy('saveProfileDetail()', 'PATCH')];
  document.getElementById('pd_note_left_out_toggle').classList.add('off');
  out.note_left_out.saved.push(await sentBy('saveProfileDetail()', 'PATCH'));
  const added = document.getElementById('f_note_left_out_toggle').classList;
  out.note_left_out.added = [];
  for (const type of ['api', 'gemini']) {
    run(`selectType('${type}')`);
    added.remove('off');
    out.note_left_out.added.push([els.f_note_left_out_wrap?.style.display, await sentBy('submitProfile()', 'POST')]);
  }
  added.add('off');
  run(`selectType('api')`);
  out.note_left_out.added.push([els.f_note_left_out_wrap?.style.display, await sentBy('submitProfile()', 'POST')]);
  out.note_left_out.clicked = {};
  for (const prefix of ['f', 'pd']) {
    const toggle = document.getElementById(`${prefix}_note_left_out_toggle`);
    toggle.classList.add('off');
    toggle.click();
    const on = !toggle.classList.contains('off');
    toggle.click();
    out.note_left_out.clicked[prefix] = [on, toggle.classList.contains('off')];
  }
  document.getElementById('f_note_left_out_toggle').classList.remove('off');
  run('openModal()');
  out.note_left_out.reset = document.getElementById('f_note_left_out_toggle').classList.contains('off');
  run(`_lastProfiles = ${JSON.stringify([grok, codex])}`);

  // Every action behind the confirm dialog, refused: the stub answers 404 to all of them.
  delete responses['/api/profiles/c1'];   // an earlier step may have answered for it
  run(`openProfileDetailModal('c1')`);
  const showToast = sandbox.showToast;
  out.refused = {};
  for (const action of ['removeProfileFromDetail', 'resetAllProfiles', 'regeneratePlaceholderToken', 'killProcess']) {
    out.refused[action] = [];
    sandbox.showToast = (...args) => out.refused[action].push(args);
    run(`${action}()`);
    els.confirm_input.value = els.confirm_input.dataset.expected;
    await run('submitConfirmModal()').catch(() => {});
  }
  sandbox.showToast = showToast;

  // Every change made on a card, in the table or in the menu of a row: refused, then saved.
  const key1 = { ...key, id: 'k1', name: 'Key', kind: 'api', token_threshold: 500 };
  run(`_lastProfiles = ${JSON.stringify([grok, key1])}`);
  const click = (list, selector, profile) => {
    const row = { dataset: { id: profile.id }, querySelector: () => ({ textContent: profile.name }) };
    const control = { classList: { contains: () => false }, closest: () => row };   // `off` is not set: a switch that is on
    return els[list].handlers.click({ stopPropagation() {}, target: { closest: (s) => (s === selector ? control : null) } });
  };
  const inMenu = (profile, action) => {
    const [pop, item, { createElement }] = [makeEl('menu'), makeEl('item'), document];
    item.dataset.menuAction = action;
    pop.querySelectorAll = () => [item];
    document.createElement = () => pop;
    run('openProfileKebabMenu')(makeEl('kebab'), profile.id);
    document.createElement = createElement;
    return item.handlers.click({ stopPropagation() {} });
  };
  const typed = (value, profile) => {
    sandbox.window.prompt = () => value;
    return click('profilesTableBody', '[data-action="threshold"]', profile);
  };
  const { setLiveHtml } = sandbox;
  sandbox.setLiveHtml = () => {};
  out.changes = {};
  for (const [name, change] of Object.entries({
    card_switch: () => click('profiles', '.toggle-enabled', grok),
    table_switch: () => click('profilesTableBody', '.toggle-enabled', grok),
    menu_switch: () => inMenu(grok, 'toggle'),
    switch_threshold: () => typed('50', grok),
    token_limit: () => typed('2000', key1), no_token_limit: () => typed('', key1),
  })) {
    out.changes[name] = {};
    for (const [answer, given] of Object.entries({ refused: undefined, saved: {} })) {
      Object.assign(responses, { '/api/profiles/g1': given, '/api/profiles/k1': given,
        '/api/profiles': { profiles: [grok, key1] }, '/api/status': {} });
      calls.length = 0;
      const toasts = [];
      sandbox.showToast = (...args) => toasts.push(args.slice(0, 3));
      await change().catch(() => {});
      out.changes[name][answer] = { toasts, sent: calls.filter((c) => c.method === 'PATCH').map((c) => JSON.parse(c.body)),
        read_again: calls.some((c) => c.method === 'GET') };
    }
  }
  Object.assign(sandbox, { setLiveHtml, showToast });

  // One table: the Codex list and the Grok list merge by claude_model.
  responses['/api/codex/model-map'] = {
    mapping: [
      { claude_model: 'claude-opus-5-5', openai_model: 'gpt-x', reasoning_effort: 'high', claude_effort: null },
      { claude_model: 'claude-sonnet-5-5', openai_model: 'gpt-y', reasoning_effort: 'low', claude_effort: null }],
    selectable_models: ['gpt-x', 'gpt-y'], reasoning_efforts: ['low', 'high'],
    claude_selectable_models: modelMap.claude_selectable_models, claude_efforts: [],
    defaults: [{ claude_model: 'claude-fable-5-5', model: 'gpt-y', effort: 'low' }], unmapped: [],
  };
  const grokCols = () => [...els.parityRows.innerHTML.matchAll(/id="parity_(gmodel|geffort)_(\d+)" data-value="([^"]*)"/g)].map((m) => `${m[1]}_${m[2]}=${m[3]}`);
  await run(`loadModelParity()`);
  out.map_rows = grokCols();
  out.map_headers = { model: els.parityGrokModelTh.style.display, effort: els.parityGrokEffortTh.style.display };
  out.map_codex_only_row = run(`collectParity()`).map((r) => r.claude_model);
  out.map_collected = run(`collectGrokMap()`);
  run(`onAddParityRow()`);
  out.map_after_add = run(`collectGrokMap()`);
  run(`_parityRows = _parityRows.slice(0, 2); _parityRows[1].grok_model = ''`);
  calls.length = 0;
  await run(`saveModelParity()`);
  out.map_save = calls.filter((c) => c.method === 'PATCH').map((c) => JSON.parse(c.body));
  calls.length = 0;
  await run(`resetModelParity()`);
  out.map_reset = calls.filter((c) => c.method === 'PATCH').map((c) => JSON.parse(c.body));

  run(`_lastProfiles = ${JSON.stringify([codex])}`);
  run(`renderParityRows()`);
  out.map_rows_without_grok = grokCols();
  out.map_headers_without_grok = els.parityGrokModelTh.style.display;
  calls.length = 0;
  await run(`saveModelParity()`);
  out.map_save_without_grok = calls.filter((c) => c.method === 'PATCH').map((c) => Object.keys(JSON.parse(c.body)));
  run(`_lastProfiles = ${JSON.stringify([grok, codex])}`);

  responses['/api/settings'] = { settings: {} };
  calls.length = 0;
  els.grokCliToggle.classList.add('off');
  await run(`toggleGrokCli()`);
  out.cli_toggle = calls.filter((c) => c.method === 'PATCH').map((c) => JSON.parse(c.body));
  out.cli_toggle_off_class = els.grokCliToggle.classList.contains('off');

  // "Only my user account": a switch, or a disabled one with the reason beside it.
  const only = document.getElementById('onlyMyUserToggle');
  const onlyAttrs = {};
  only.setAttribute = (k, v) => { onlyAttrs[k] = v; };
  only.getAttribute = (k) => onlyAttrs[k] ?? null;
  only.removeAttribute = (k) => { delete onlyAttrs[k]; };
  out.only_my_user = {};
  for (const supported of [true, false]) {
    run(`renderOnlyMyUser(false, ${supported})`);
    calls.length = 0;
    await run(`toggleOnlyMyUser()`);
    out.only_my_user[supported ? 'supported' : 'unsupported'] = {
      disabled: onlyAttrs['aria-disabled'] ?? null,
      note: els.onlyMyUserUnsupported.style.display,
      sent: calls.filter((c) => c.method === 'PATCH').map((c) => JSON.parse(c.body)),
      on: !only.classList.contains('off'),
    };
  }

  run(`_lastProfiles = ${JSON.stringify([grok])}`);
  await run(`refreshCodexCreditsVisibility()`);
  out.visible_with_grok = { cli: els.grokCliSection.style.display };
  run(`_lastProfiles = ${JSON.stringify([codex])}`);
  await run(`refreshCodexCreditsVisibility()`);
  out.visible_without_grok = { cli: els.grokCliSection.style.display };

  const unknown = { key: 'unpriced', cost_usd: null, share: 0, requests: 2, tokens: 200, uncosted_events: 2 };
  const zero = { key: 'zero', cost_usd: 0, share: 0, requests: 1, tokens: 100, uncosted_events: 0 };
  const mixed = { key: 'mixed', cost_usd: 1, share: 100, requests: 3, tokens: 300, uncosted_events: 2 };
  const statsUrl = '/api/usage/stats?range=1m';
  responses[statsUrl] = {
    totals: mixed, by_model: [mixed, zero, unknown], by_project: [unknown],
    by_profile: [unknown], by_requested_model: [unknown],
  };
  await run('loadStats()');
  out.stats_mixed = text(run('_lastLiveHtml.statsBody'));
  responses[statsUrl] = {
    totals: mixed, buckets: ['26', '27', '28'].map((day) => ({ date: `2026-12-${day}`, tokens: 100, requests: 1 })),
    series: [{ kind: 'codex', points: [1, 4, 4.5] }, { kind: 'oauth', points: [2, 1.25, 0] }],
  };
  await run('delete _lastLiveHtml.statsBody; loadStats()');
  out.stats_two_lines = text(run('_lastLiveHtml.statsBody'));
  responses[statsUrl] = { totals: unknown, by_model: [unknown] };
  await run('delete _lastLiveHtml.statsBody; loadStats()');
  out.stats_unpriced = text(run('_lastLiveHtml.statsBody'));
  run(`setLiveHtml = (el, html) => { if (el) _lastLiveHtml[el.id] = html; }`);
  // Statistics stays open while its figures stay the same: poll ticks before and after another language is chosen.
  const { querySelector } = document;
  document.querySelector = () => null;   // no dialog is open
  sandbox.loadStatus = async () => {};
  responses[statsUrl] = { totals: mixed, by_model: [mixed] };
  await run('loadStats()');
  run(`_currentView = 'stats'; _statsPlot = { destroy() {} }`);   // the chart library is not loaded here
  const nextTick = async () => {
    run('delete _lastLiveHtml.statsBody');
    await run('pollLiveUpdate()');
    return text(run(`_lastLiveHtml.statsBody || ''`));
  };
  out.stats_same_language = await nextTick();
  run('renderActivityFilters()');
  out.activity_filters = { en: text(els.activityFilters.innerHTML) };
  await run(`setLanguage('es', { persist: false })`);
  out.activity_filters.es = text(els.activityFilters.innerHTML);
  out.stats_other_language = await nextTick();
  await run(`setLanguage('en', { persist: false })`);
  document.querySelector = querySelector;
  // The same figures drawn twice into the same panel, with a chart library that draws nothing.
  sandbox.window.uPlot = sandbox.uPlot = class {
    over = { addEventListener() {}, removeEventListener() {} };
    destroy() {}
  };
  sandbox.window.removeEventListener = () => {};
  sandbox.getComputedStyle = () => ({ getPropertyValue: () => '' });
  const chart = sandbox.chart = { ...makeEl('chart'), appendChild(el) { this.children.push(el); },
                                  replaceChildren(...kids) { this.children = kids; } };
  for (let i = 0; i < 2; i += 1) run(`statsDestroyPlot(); mountStatsChart(chart, [{ date: '2026-01-01', cost_usd: 1 }], [], 'day')`);
  out.chart_drawn_twice = chart.children.map((el) => el.className);
  run('statsDestroyPlot()');
  delete sandbox.window.uPlot;
  // Two periods chosen quickly, the first one's answer last; then reads that fail.
  out.periods = {};
  for (const [page, load, range, body] of [
    ['stats', 'loadStats', '_statsRange', 'statsBody'], ['summary', 'loadUsageSummary', '_usageRange', 'costRow']]) {
    const url = (r) => `/api/usage/${page}?range=${r}`;
    const answer = (r, cost) => ({ range: r, totals: { cost_usd: cost }, daily_totals: [], daily_totals_by_profile: [],
      profile_colors: {}, profile_names: {}, model_split: [], project_split: [], hourly_histogram: [], cost_by_profile: { k1: cost } });
    const show = (r) => run(`${range} = '${r}'; ${load}()`);
    const seen = () => ({ text: text(run(`_lastLiveHtml.${body} || ''`)), busy: document.getElementById(body).attrs['aria-busy'] });
    const got = out.periods[page] = {};
    run(`_lastProfiles = [{ id: 'k1', name: 'Key', kind: 'api' }]; delete _lastLiveHtml.${body}`);
    await show('1h');
    got.first_failed = seen();
    let late;
    responses[url('1y')] = new Promise((resolve) => { late = resolve; });
    responses[url('1d')] = answer('1d', 7);
    responses[url('1w')] = answer('1w', 55);
    await show('1w');
    const old = show('1y');
    got.waiting = seen();
    await show('1d');
    late(answer('1y', 999));
    await old;
    got.late = seen();
    let refuse;
    responses[url('1y')] = new Promise((resolve) => { refuse = resolve; });
    const failing = show('1y');
    await show('1d');
    refuse();
    await failing;
    got.late_failure = seen();
    delete responses[url('1d')];
    delete responses[url('1m')];
    await show('1d');
    got.refresh_failed = seen();
    responses[url('1d')] = { json: async () => ({ error: 'store_unreadable', message: 'The usage store cannot be read.' }) };
    await show('1d');
    got.store_unreadable = seen();
    await show('1m');
    got.switch_failed = seen();
  }
  // The project card is drawn from the Usage summary, so it follows the chosen period.
  run(`_usageRange = '1w'`);
  responses['/api/usage/summary?range=1w'] = {
    range: '1w', daily_totals: [], daily_totals_by_profile: [], profile_colors: {}, profile_names: {}, model_split: [],
    hourly_histogram: [], cost_by_profile: {},
    project_split: [{ project_id: '-a-app', display_name: 'a-app', tokens: 1982, percent: 99.1 }],
  };
  await run(`loadUsageSummary()`);
  out.project_card = text(run(`_lastLiveHtml.projectUsageList`));

  // Each list of the live views: never read, read, refreshes that end badly, one that works again.
  sandbox.setLiveHtml = (el, html) => { if (el) run('_lastLiveHtml')[el.id] = html; };
  sandbox.loadStatus = async () => {};
  const show = (el) => ({ rows: text(run('_lastLiveHtml')[el.id] || ''), above: el.dataset.refreshError ?? null });
  const event = (id, words) => ({ id, timestamp: `2026-12-26T0${id}:00:00Z`, category: 'session', text: words });
  const unreadable = { json: async () => JSON.parse('<html>') };   // the page of a proxy in between
  const left = { json: async () => { throw Object.assign(new Error('left'), { name: 'AbortError' }); } };
  const { fetch } = sandbox;
  sandbox.fetch = async (url, opts) => (responses[url]?.json
    ? { ok: false, status: 502, json: responses[url].json } : fetch(url, opts));
  const noUsage = { range: '1w', daily_totals: [], daily_totals_by_profile: [], profile_colors: {}, profile_names: {},
    model_split: [], hourly_histogram: [], cost_by_profile: {} };
  run('for (const id in _listShows) delete _listShows[id]');   // steps above have read some of them
  out.lists = {};
  for (const [id, load, url, answer] of [
    ['profiles', 'loadProfiles()', '/api/profiles', { profiles: [codex] }],
    ['profilesTableBody', 'loadProfilesTable()', '/api/profiles', { profiles: [codex] }],
    ['activityPreview', 'loadActivityPreview()', '/api/activity?limit=8', { events: [event(1, 'Codex A opened')] }],
    ['projectUsageList', 'loadUsageSummary()', '/api/usage/summary?range=1w',
      { ...noUsage, project_split: [{ project_id: 'p', display_name: 'Codex A', tokens: 10, percent: 100 }] }],
    ['activityList', 'loadActivity()', '/api/activity?limit=200', { events: [event(1, 'Codex A opened')] }],
  ]) {
    const el = document.getElementById(id);
    out.lists[id] = {};
    for (const [step, given] of [['never_read', undefined], ['read', answer], ['left', left],
      ['failed', undefined], ['unreadable', unreadable], ['read_again', answer]]) {
      responses[url] = given;
      await run(load);
      out.lists[id][step] = show(el);
    }
  }
  // Rows of another filter are not the last known ones of this filter.
  out.other_rows = {};
  for (const change of [`_profileSearch = 'work'`, `_profileStatusFilter = 'enabled'`, `_profileSort = 'name'`]) {
    responses['/api/profiles'] = { profiles: [codex] };
    await run('loadProfilesTable()');
    delete responses['/api/profiles'];
    run(change);
    await run('loadProfilesTable()');
    out.other_rows[change] = show(els.profilesTableBody);
  }
  const page = { events: Array.from({ length: 200 }, () => event(1, 'Codex A opened')) };
  const activity = async (step) => {
    await run(`loadActivity(${step === 'older' ? '{}, true' : ''})`);
    out.activity[step] = { ...show(els.activityList), older_button: els.activityOlderBtn.style.display };
  };
  out.activity = {};
  Object.assign(responses, { '/api/activity?limit=200': page, '/api/activity?limit=200&before=1': page });
  await activity('first');
  await activity('older');
  delete responses['/api/activity?limit=200'];
  await activity('failed');
  run(`_activityFilter = 'error'`);
  await activity('other_filter');
  run('_activityFilter = null');
  await activity('filter_taken_back');
  responses['/api/service'] = { installed: true, running: true };
  responses['/api/service/uninstall'] = {};
  responses['/api/service/install'] = {};
  const servicePosts = () => calls.filter(({ url, method }) => url.startsWith('/api/service/') && method === 'POST');
  await run('loadDaemonServiceStatus()');
  await run('toggleAutostart()');
  out.autostart = {
    opened: els.confirmScrim.classList.contains('open'),
    warning: document.getElementById('confirm_body').textContent,
    before_confirm: servicePosts(),
  };
  await run('submitConfirmModal()');
  out.autostart.without_word = servicePosts();
  run('closeConfirmModal()');
  out.autostart.after_cancel = servicePosts();
  out.autostart.enabled_after_cancel = !els.autostartToggle.classList.contains('off');

  await run('toggleAutostart()');
  responses['/api/service'] = { installed: false, running: false };
  document.getElementById('confirm_input').value = 'STOP';
  await run('submitConfirmModal()');
  out.autostart.after_confirm = servicePosts();
  responses['/api/service'] = { installed: true, running: true };
  await run('toggleAutostart()');
  out.autostart.after_enable = servicePosts();

  run('_toasts = []; showToast = (kind, title) => _toasts.push(title)');
  run("_api = api; api = async (path) => { if (path === '/api/service/uninstall') throw _failure; return _api(path); }");
  run("_failure = new Error('denied')");
  await run('setAutostart(false)');
  out.autostart.refused = run('_toasts');
  run("_toasts = []; _connectionOk = true; _failure = new TypeError('Failed to fetch')");
  await run('setAutostart(false)');
  out.autostart.no_answer = run('_toasts');
  responses['/health'] = {};   // the daemon still answers: that was a failure
  run('_toasts = []; _connectionOk = true');
  await run('setAutostart(false)');
  out.autostart.no_answer_but_running = run('_toasts');

  // Texts that app.js puts together itself, in each language.
  sandbox.window.location.host = 'cu.test:4317';
  sandbox.loadProfiles = sandbox.loadProfilesTable = async () => {};
  const ago = (seconds) => run(`formatPastRelative('${new Date(Date.now() - seconds * 1000).toISOString()}')`);
  out.texts = {};
  document.getElementById('context1mVerdict').replaceChildren = function (...lines) { this.textContent = lines.map((line) => line.textContent).join(' '); };
  for (const code of ['en', 'de', 'es', 'ro']) {
    responses = { [`/api/locales/${code}`]: { strings: JSON.parse(fs.readFileSync(path.join(root, 'locales', `${code}.json`), 'utf8')) } };
    await run(`setLanguage('${code}', { persist: false })`);
    const said = out.texts[code] = { times: [300, 3 * 3600, 2 * 86400, 15 * 86400, 40 * 86400, 400 * 86400].map(ago) };
    // Chosen while Settings is open: the line of the language before is on screen.
    said.daemon_kept = document.getElementById('daemonStatusSub').textContent;
    said.context1m_kept = document.getElementById('context1mVerdict').textContent;
    run("renderContext1mVerdict({ enabled: false, reason: 'user_forced_200k' })");
    said.context1m = els.context1mVerdict.textContent;
    run('_lastStatus = { uptime_seconds: 3 * 3600 }');
    for (const running of [true, false]) {
      responses['/api/service'] = { installed: true, running };
      await run('loadDaemonServiceStatus()');
      said[running ? 'daemon' : 'daemon_stopped'] = els.daemonStatusSub.textContent;
    }
    await run('checkConnection()');   // /health is not among the answers
    said.banner = els.connectionBannerSub.textContent;
    responses['/api/import-claude-code'] = { account: { email: 'a@example.com', org_name: 'Org $&' }, profile: { name: 'A' } };
    const importing = run('importCurrentLogin()');
    said.looking = els.importStatus.textContent;
    await importing;
    said.imported = els.importStatus.textContent;
    els.imp_file.files = [];
    await run('previewImport()');
    said.no_file = els.imp_error.textContent;
    els.imp_file.files = ['bundle'];
    sandbox.FileReader = class { readAsText() { this.onerror(); } };
    await run('previewImport()');
    said.unreadable = els.imp_error.textContent;
    sandbox.FileReader = class { readAsText() { this.result = '{}'; this.onload(); } };
    responses['/api/import/preview'] = { profiles: [{ name: 'A & B' }, { name: '{n} $&' }], settings_included: true, activity_count: 2 };
    await run('previewImport()');
    said.preview = els.imp_preview_body.innerHTML;
    responses['/api/import/preview'] = { profiles: [], settings_included: false, activity_count: 0 };
    await run('previewImport()');
    said.preview_empty = els.imp_preview_body.innerHTML;
  }

  console.log(JSON.stringify(out, null, 2));
})().catch((e) => { console.error(e); process.exit(1); });

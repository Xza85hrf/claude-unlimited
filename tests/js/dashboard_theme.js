// Runs the real static/theme.js and static/app.js, in the order the page loads
// them, and prints the theme after each step. No build, no network:
// `node tests/js/dashboard_theme.js`. tests/test_dashboard_theme.py asserts on it.
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const load = (file) => fs.readFileSync(path.resolve(__dirname, '..', '..', 'claude_unlimited', 'static', file), 'utf8');
const nothing = () => {};

// Stands in for everything on the page that has nothing to do with the theme.
const other = new Proxy(function () {}, {
  get: (_, key) => (key === Symbol.toPrimitive ? () => '' : key === Symbol.iterator ? function* () {} : other),
  set: () => true, apply: () => other, construct: () => other,
});

function element(dataset = {}) {
  const classes = new Set();
  const el = {
    dataset, classes, children: [], innerHTML: '', style: {},
    classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)), add: nothing, remove: nothing },
    addEventListener: (_, handler) => { el.click = handler; },
    appendChild(child) { el.children.push(child); },
    replaceChildren() { el.children.length = 0; },
  };
  return el;
}

// The stylesheet's --accent and --text-faint in each theme. The chart is painted
// to a canvas, so it reads them at the moment it is drawn.
const COLOURS = { dark: { accent: '#43C6FF', 'text-faint': '#86868F' }, light: { accent: '#09669B', 'text-faint': '#686D75' } };

function open(system, picked) {
  const html = element();
  const app = element();
  const buttons = ['dark', 'light'].map((themeChoice) => element({ themeChoice }));
  const stored = picked ? { 'cu-theme': picked } : {};
  const media = { matches: system === 'light', changed: nothing, addEventListener: (_, handler) => { media.changed = handler; } };
  const page = vm.createContext({
    window: {
      matchMedia: (query) => (query === '(prefers-color-scheme: light)' ? media : other),
      location: { pathname: '/', search: '' }, addEventListener: nothing,
    },
    document: {
      documentElement: html, body: other, createElement: () => element(), addEventListener: nothing,
      getElementById: (id) => (id === 'appRoot' ? app : other), querySelector: () => other,
      querySelectorAll: (selector) => (selector === '[data-theme-choice]' ? buttons : []),
    },
    localStorage: { getItem: (key) => stored[key] ?? null, setItem: (key, value) => { stored[key] = value; } },
    getComputedStyle: () => ({ getPropertyValue: (name) => COLOURS[html.classes.has('light-theme') ? 'light' : 'dark'][name.replace('--', '')] || '' }),
    fetch: () => new Promise(nothing), navigator: other, MutationObserver: other, AbortController, URLSearchParams,
    setInterval: nothing, clearInterval: nothing, setTimeout: nothing, clearTimeout: nothing, requestAnimationFrame: nothing,
  });

  const shown = (el) => (el.classes.has('light-theme') ? 'light' : 'dark');
  const now = () => [shown(html), shown(app), buttons.filter((b) => b.classes.has('on')).map((b) => b.dataset.themeChoice).join(),
                     stored['cu-theme'] ?? null];
  vm.runInContext(load('theme.js'), page);
  const beforeThePage = shown(html);
  vm.runInContext(load('app.js'), page);

  // uPlot paints to a canvas: a stub in its place keeps the colours it was given.
  const plots = [];
  class uPlot { constructor(opts, data, host) { Object.assign(this, { opts, data, host, cursor: {} }); this.over = { addEventListener: nothing }; plots.push(this); }
    destroy() { this.destroyed = true; } setSize() {} }
  page.window.uPlot = uPlot;
  page.uPlot = uPlot;
  const host = element();
  const chart = () => vm.runInContext('mountStatsChart', page)(host, [{ date: '2026-12-29', cost_usd: 1 }], [{ kind: 'oauth', points: [1] }], 'day');
  const drawn = () => ({ plots: plots.length, children: host.children.length,
    stroke: plots.at(-1).opts.series[1].stroke, legend: host.children.at(-1).innerHTML,
    flags: vm.runInContext('[_statsFingerprint, _statsLastPoll]', page) });
  return {
    opened: [beforeThePage, ...now()],
    system: (theme) => { media.matches = theme === 'light'; media.changed(); return now(); },
    run: (code) => vm.runInContext(code, page),
    pick: (theme) => { buttons.find((b) => b.dataset.themeChoice === theme).click(); return now(); },
    chart: () => { chart(); return drawn(); },
  };
}

const out = { opened: {} };
for (const system of ['light', 'dark']) {
  for (const picked of [null, 'light', 'dark']) out.opened[`${system} system, ${picked} picked`] = open(system, picked).opened;
}
const page = open('light', null);
out.system_changes = [page.system('dark'), page.system('light')];
out.picked = [page.pick('dark'), page.system('dark'), page.system('light'), page.pick('light'), page.system('dark')];
// The Statistics chart is painted to a canvas: the last of it in the old colours
// is destroyed, and with the same numbers the poll would leave the new one alone.
const live = open('dark', null);
live.chart();
live.run('_statsFingerprint = "drawn"; _statsLastPoll = 1;');
live.system('light');
const first = live.chart();
const again = live.chart();
out.chart = { flags_after_change: first.flags, children_after_remount: again.children,
  stroke: [first.stroke, again.stroke], legend: again.legend };
console.log(JSON.stringify(out));

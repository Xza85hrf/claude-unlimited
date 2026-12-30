// Runs the real static/app.js against a stub DOM and prints how its controls
// answer to the keyboard. No build, no network: `node tests/js/dashboard_keyboard.js`.
// Prints one JSON object; tests/test_dashboard_keyboard.py asserts on it.
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const src = ['theme.js', 'app.js'].map((file) =>
  fs.readFileSync(path.resolve(__dirname, '..', '..', 'claude_unlimited', 'static', file), 'utf8')).join('\n');

const listeners = {};   // what app.js puts on `document`
const byId = {};
class Element {
  constructor(tagName = 'DIV', className = '') {
    const classes = new Set(className.split(' ').filter(Boolean));
    Object.assign(this, { tagName, nodeType: 1, attrs: {}, dataset: {}, handlers: {}, items: [], clicks: 0,
      style: { setProperty() {} }, textContent: '', innerHTML: '', value: '', childNodes: [], children: [], attributes: [] });
    this.classList = {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
      toggle: (c, on) => { (on === undefined ? !classes.has(c) : on) ? classes.add(c) : classes.delete(c); },
    };
  }
  matches(selector) { return selector.split(',').some((s) => this.classList.contains(s.trim().slice(1))); }
  closest(selector) { return this.matches(selector) ? this : null; }
  querySelector() { return new Element(); }
  querySelectorAll() { return this.items; }
  hasAttribute(name) { return name in this.attrs; }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  removeAttribute(name) { delete this.attrs[name]; }
  addEventListener(type, handler) { this.handlers[type] = handler; }
  focus() { document.activeElement = this; }
  click() { this.clicks += 1; }
  appendChild() {} replaceChildren() {} remove() {}
  getBoundingClientRect() { return { left: 0, top: 0, width: 0, height: 0 }; }
}
const document = {
  activeElement: null, documentElement: new Element(), body: new Element(),
  getElementById: (id) => (byId[id] = byId[id] || new Element()),
  querySelector: () => new Element(), querySelectorAll: () => [],
  createElement: (tag) => new Element(tag.toUpperCase()),
  addEventListener: (type, handler) => (listeners[type] = listeners[type] || []).push(handler),
};
const sandbox = {
  document, console, Element,
  window: { addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }),
            innerWidth: 1200, location: { pathname: '/', search: '', href: '' }, history: { pushState() {}, replaceState() {} } },
  navigator: { language: 'en', clipboard: {} }, localStorage: { getItem: () => null, setItem() {} },
  history: { pushState() {}, replaceState() {} }, location: { pathname: '/', search: '', href: '' },
  setInterval() { return 0; }, setTimeout() { return 0; }, clearTimeout() {}, clearInterval() {},
  MutationObserver: class { observe() {} disconnect() {} }, requestAnimationFrame() {}, AbortController, URLSearchParams,
  fetch: async () => ({ ok: false, status: 404, json: async () => ({ error: 'offline' }) }),
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
process.on('unhandledRejection', () => {});
vm.runInContext(src, sandbox, { filename: 'app.js' });
const run = (code) => vm.runInContext(code, sandbox);

const press = (target, key) => {
  const event = { key, target, prevented: false, stopped: false,
    preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; } };
  (target.handlers.keydown ? [target.handlers.keydown] : listeners.keydown).forEach((handler) => handler(event));
  return event;
};

const out = { interactive: run('INTERACTIVE_SELECTOR').split(',') };

out.controls = {};
for (const [name, tag, className] of [
  ['chip', 'DIV', 'filter-chip on'], ['select', 'DIV', 'select-input'], ['type', 'DIV', 'type-card'],
  ['ticked', 'DIV', 'checkbox on'], ['unticked', 'DIV', 'checkbox'], ['native', 'BUTTON', 'filter-chip']]) {
  const el = new Element(tag, className);
  run('applyA11ySemantics')(el);
  const scrolls = ['Enter', ' '].map((key) => !press(el, key).prevented);
  out.controls[name] = { role: el.getAttribute('role'), tabindex: el.getAttribute('tabindex'),
    checked: el.getAttribute('aria-checked'), clicks: el.clicks, left_to_browser: scrolls };
}

// Which button of a row is chosen, for each class: marked `.on`, marked `.sel`, not marked.
out.pressed = Object.fromEntries(out.interactive.map((selector) => [selector, ['on', 'sel', ''].map((mark) => {
  const el = new Element('DIV', `${selector.slice(1)} ${mark}`);
  run('applyA11ySemantics')(el);
  return el.getAttribute('aria-pressed');
})]));

// A switch is named by the title in the row around it.
out.switches = {};
for (const [row, title] of [['field-row', 'field-title'], ['toggle-row', 'toggle-row-title'], ['notif-row', 'field-title'], ['row', 'p-name']]) {
  const el = new Element('DIV', 'toggle');
  const label = new Element('DIV', title);
  const around = new Element('DIV', row);
  around.querySelector = (selector) => (label.matches(selector) ? label : null);
  el.closest = (selector) => (around.matches(selector) ? around : null);
  run('applyInputLabels')(el);
  const name = el.getAttribute('aria-labelledby');
  out.switches[row] = name && name === label.id ? title : name;
}

// A redraw: the new markup has to carry the semantics before it is morphed in.
const switchInRow = new Element('DIV', 'toggle off');
document.createElement = () => ({ content: { childNodes: [], querySelectorAll: () => [switchInRow] } });
run('setLiveHtml')(new Element(), '<div class="toggle off"></div>');
out.redrawn = [switchInRow.getAttribute('role'), switchInRow.getAttribute('tabindex'), switchInRow.getAttribute('aria-checked')];

// A popup of three items, the second one selected.
const pop = new Element();
pop.items = [new Element(), new Element('DIV', 'sel'), new Element()];
const anchor = new Element();
let closed = 0;
run('typeof wirePopupKeys === "undefined" ? () => {} : wirePopupKeys')(pop, anchor, () => { closed += 1; });
const place = () => (document.activeElement === anchor ? 'anchor' : pop.items.indexOf(document.activeElement));
out.popup = { opened: place(), steps: [] };
for (const key of ['ArrowDown', 'ArrowDown', 'ArrowUp', 'Home', 'End', 'a', 'Escape', 'Tab']) {
  const event = press(pop, key);
  out.popup.steps.push([key, place(), closed, event.prevented, event.stopped]);
}

(async () => {
  // What a screen reader is told: the page's language, and a name for each row's switch and menu button.
  sandbox.api = async () => ({ strings: { 'profiles.enabled_label': 'on: {name}', 'profiles.menu_label': 'menu: {name}',
    'profiles.moved': 'now {n}' } });
  await run("setLanguage('es', { persist: false })");
  out.language = document.documentElement.lang;
  const row = { id: 'a', name: 'A & "B" $&', enabled: true, kind: 'oauth', priority: 1, switch_threshold: 98 };
  out.names = ['renderProfileCard', 'renderProfileTableRow'].map((render) =>
    [...run(render)(row).matchAll(/aria-label="([^"]*)"/g)].map((match) => match[1]));

  // Move up / Move down in the menu of the first and the second of three rows (two share a priority).
  const writes = [];
  sandbox.api = async (url, opts) => { writes.push([url, JSON.parse(opts.body).priority]); };
  sandbox.loadProfilesTable = sandbox.loadProfiles = async () => { document.activeElement = document.body; };
  sandbox.showToast = (kind, title) => { writes.push([kind, title]); };
  document.querySelector = () => null;
  const choose = async (id, action) => {
    run(`_lastProfiles = ${JSON.stringify([{ id: 'c', priority: 2 }, { id: 'a', priority: 1 }, { id: 'b', priority: 2 }])}`);
    writes.length = 0;
    const pop = new Element();
    const item = new Element();
    item.dataset.menuAction = action;
    pop.querySelectorAll = () => {   // read from the markup the menu was given
      const tag = pop.innerHTML.match(new RegExp(`<[^>]*data-menu-action="${action}"[^>]*>`))[0];
      if (tag.includes('aria-disabled="true"')) item.setAttribute('aria-disabled', 'true');
      return [item];
    };
    document.createElement = () => pop;
    const redrawn = new Element();   // the row's button after the move
    const button = new Element();
    button.closest = () => ({ querySelector: (selector) => (selector.includes(`"${id}"`) ? redrawn : null) });
    run('openProfileKebabMenu')(button, id);
    await item.handlers.click({ stopPropagation() {} });
    return [...writes.map((write) => write.join(' = ')), document.activeElement === redrawn ? 'focus kept' : 'no move'];
  };
  out.moves = { first_up: await choose('a', 'move_up'), first_down: await choose('a', 'move_down'),
    last_up: await choose('b', 'move_up'), last_down: await choose('b', 'move_down') };
  console.log(JSON.stringify(out));
})();

// StackBOM dashboard. Everything from a scanned project is untrusted, so it only ever
// reaches the page as text: h() uses textContent, never HTML.

const token = document.querySelector('meta[name=stackbom-token]').content;
const $ = id => document.getElementById(id);

function h(tag, props, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith('on')) element.addEventListener(name.slice(2), value);
    else if (name === 'width%') element.style.width = `${value}%`;
    else if (name === 'grow') element.style.flex = `${value} 0 4px`;
    else if (name === 'value') element.value = value;
    else element.setAttribute(name, value === true ? '' : value);
  }
  return fill(element, children);
}
// Replaces what is inside; skips anything empty.
function fill(element, ...children) {
  element.replaceChildren(...children.flat(Infinity).filter(c => c !== null && c !== undefined && c !== false));
  return element;
}

const ICONS = {
  grid: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z', home: 'M4 19V9l8-5 8 5v10zM9 19v-6h6v6',
  box: 'M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9', shield: 'M12 3l7 3v5c0 5-3 8-7 10-4-2-7-5-7-10V6zM12 8v4M12 15.5v.1',
  tree: 'M6 4v13a2 2 0 002 2h4M6 9h6M15 6h5v5h-5zM15 16h5v5h-5z', paper: 'M6 3h9l4 4v14H6zM14 3v5h5M9 13h7M9 17h5',
  up: 'M12 20V6M6 11l6-6 6 6', clock: 'M12 4a8 8 0 100 16 8 8 0 000-16zM12 8v4.5l3 2', gear: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4',
  down: 'M12 4v11M7 11l5 5 5-5M5 20h14', chevron: 'M9 6l6 6-6 6', back: 'M15 6l-6 6 6 6', menu: 'M4 7h16M4 12h16M4 17h16', folder: 'M3 6h6l2 2h10v11H3z', close: 'M6 6l12 12M18 6L6 18', plus: 'M12 5v14M5 12h14', check: 'M4 12.5l5.5 5.5L20 7', scan: 'M20 12a8 8 0 11-2.5-5.8M20 3v4.5h-4.5', find: 'M11 4a7 7 0 100 14 7 7 0 000-14zM16 16l4.5 4.5', date: 'M5 6h14v14H5zM5 10h14M9 3v4M15 3v4',
};
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('class', 'i'); svg.setAttribute('aria-hidden', 'true');
  path.setAttribute('d', ICONS[name]); svg.append(path);
  return svg;
}

const SEVERITY = {critical: 'Critical', high: 'High', medium: 'Medium', low: 'Low', unknown: 'Not rated'};
const STATUS = {affected: 'Vulnerable', review: 'Needs review', clear: 'No known issues', unchecked: 'Not checked'};
const USE = {runtime: 'Runtime', optional: 'Optional', dev: 'Development', build: 'Build tool', unknown: 'Not requested'};
const CONFIDENCE = {
  high: 'High: exact version from a lockfile or installed package', medium: 'Medium: exact version stated in a project file',
  low: 'Low: a version range, a value worked out from build code, the program that a file was made with, or an image tag that can change', unknown: 'Unknown: the version could not be determined'};
const ECOSYSTEM = {python: 'Python', npm: 'npm', dart: 'Flutter/Dart', maven: 'Android/Java', gradle: 'Gradle plugin', docker: 'Container image', nuget: '.NET', go: 'Go', cargo: 'Rust', composer: 'PHP', gem: 'Ruby', hex: 'Elixir', swift: 'Swift', conan: 'C/C++ (Conan)', vcpkg: 'C/C++ (vcpkg)', cmake: 'C/C++ (CMake)', godot: 'Godot add-on', product: 'Program'};
const INPUT = {'copied library': 'JavaScript library copied into the project', 'web page': 'Page that loads libraries from the web', 'Local library': 'Library file kept in the project',
  Dockerfile: 'Container images it uses', 'Compose file': 'Container images it uses'};
const RESULT = {
  fits: ['clear', 'Fits', 'The new version can be installed, and it fits with your other packages.'],
  moves: ['medium', 'Fits with other changes', 'The new version fits, but only if other packages your project asks for change too.'],
  blocked: ['critical', 'Does not fit', 'The new version does not fit with your other packages.'],
  passes: ['clear', 'Tests pass', 'Your own tests still pass with the new version.'],
  loads: ['medium', 'Loads, no tests', 'It can be installed, and the packages your project asks for still load. No tests were found in your project, so whether the app works is not known.'],
  breaks: ['critical', 'Tests fail', 'Something that works today fails with the new version.'],
  untested: ['unknown', 'No answer', 'This update could not be tested.']};
const SUPPORT = {ended: ['critical', 'End-of-Life'], soon: ['medium', 'Ends soon'], supported: ['clear', 'Supported']};
const LICENCE = {unknown: 'Unknown', 'strong copyleft': 'Strong copyleft', other: 'Other', 'weak copyleft': 'Weak copyleft', permissive: 'Permissive'};
const ORDER = {severity: Object.keys(SEVERITY), status: Object.keys(STATUS), update: ['major', 'minor', 'patch', 'current'], licence: Object.keys(LICENCE)};

const S = {state: null, scan: null, scans: [], tests: [], updates: [], changes: null, compared: null, query: '', found: null, wanted: null, page: 'projects', project: null, detail: null, hash: null, watch: null, wantedTest: null, ui: {}, open: new Set()};

// -- talking to the server ----------------------------------------------------

async function api(path, method = 'GET', body) {
  let response;
  try {
    response = await fetch('/api/' + path, {method, headers: {'X-StackBOM-Token': token, ...(body ? {'Content-Type': 'application/json'} : {})},
      body: body && JSON.stringify(body)});
  } catch { throw new Error('StackBOM is not running. Start it again, then reload this page.'); }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'The request was not accepted.');
  return data;
}
async function download(scan, format) {
  let response;
  try { response = await fetch(`/api/scans/${scan}/export/${format}`, {headers: {'X-StackBOM-Token': token}}); }
  catch { throw new Error('StackBOM is not running. Start it again, then reload this page.'); }
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || 'The file could not be made.');
  const name = response.headers.get('Content-Disposition').match(/filename="([^"]+)"/)[1], address = URL.createObjectURL(await response.blob());
  h('a', {href: address, download: name}).click();
  setTimeout(() => URL.revokeObjectURL(address), 60000);
  toast(`${name} was saved to your downloads.`);
}
let toastTimer;
function toast(text) { $('toast').textContent = text; clearTimeout(toastTimer); toastTimer = setTimeout(() => { $('toast').textContent = ''; }, 4500); }
const attempt = action => async event => { try { await action(event); } catch (error) { toast(error.message); } };

// -- small pieces ---------------------------------------------------------------

const count = (n, one, many = one + 's') => `${n.toLocaleString()} ${n === 1 ? one : many}`;
const when = iso => new Date(iso).toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'});
const badge = (tone, text, title) => h('span', {class: `badge ${tone}`, title}, text);
const severity = s => badge(s, SEVERITY[s]);
const status = c => badge(c.status, STATUS[c.status], c.reason || null);
const version = c => c.version || (c.specs ? `? (${c.specs})` : '?');
const button = (label, action, kind = '', iconName) => h('button', {type: 'button', class: `btn ${kind}`, onclick: attempt(action)}, iconName && icon(iconName), label);
const heading = (title, text, ...actions) => h('div', {class: 'head'}, h('div', null, h('h1', null, title), text && h('p', null, text)), h('div', {class: 'row'}, actions));
const panel = (title, n, body, ...tools) => h('section', {class: 'panel'}, h('header', null, h('h2', null, title, n !== null && h('span', {class: 'n'}, n.toLocaleString())), h('div', {class: 'row'}, tools)), body);
const pick = (value, options, onchange, label) => h('select', {onchange: e => onchange(e.target.value), 'aria-label': label},
  options.map(([key, text]) => h('option', {value: key, selected: String(key) === String(value)}, text)));
const day = iso => new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, {dateStyle: 'medium'});
const chance = n => n < 0.01 ? 'below 1%' : n >= 0.995 ? 'over 99%' : `${Math.round(n * 100)}%`;
// What to fix first: malicious, then attacked now, then by severity, then by chance of attack. The same as urgency() in report.py.
const urgency = f => (f.malicious ? 0 : 1e6) + (f.exploited ? 0 : 1e5) + ORDER.severity.indexOf(f.severity) * 1e4 - (f.epss || 0) * 1000 - (f.score || 0) / 100;
const attack = f => f.malicious ? h('span', {class: 'chip major'}, 'Malicious') : f.exploited ? h('span', {class: 'chip major', title: `On CISA's list since ${f.exploited}`}, 'Exploited now') : typeof f.epss === 'number' ? h('span', {class: 'one', title: 'Chance that it is exploited somewhere in the next 30 days (EPSS)'}, chance(f.epss)) : h('span', {class: 'muted'}, 'Not known');
const supportTag = c => badge(...SUPPORT[c.support]);
const until = c => c.support_until ? day(c.support_until) : c.support === 'supported' ? 'No end date yet' : 'No date given';
const newSites = () => S.state.settings.online ? S.state.sites.filter(x => !S.state.settings.sites.includes(x.site)) : [];
const packageLink = c => h('button', {type: 'button', class: 'link', 'data-package': c.id, onclick: e => openPackage(c.id, e.currentTarget)}, c.name);
const link = page => `#/p/${S.project}/${page}`;
const stat = (label, value, text, tone, page) => h(page ? 'a' : 'div', {class: 'stat', href: page && link(page)}, h('span', {class: 'label'}, label), h('b', {class: tone || null}, typeof value === 'number' ? value.toLocaleString() : value), h('small', null, text));

// Tabs: each is [id, title, content, number]. Returns the elements, and choose() to open one of them.
function tabs(list, first) {
  let open;
  const page = h('div', {class: 'tabpage', role: 'tabpanel', id: 'tabpage', tabindex: 0});
  const buttons = list.map(([id, title, , n]) => h('button', {type: 'button', role: 'tab', class: 'tab', id: `tab-${id}`, 'aria-controls': 'tabpage', onclick: () => choose(id)}, title, n && badge('unknown', n)));
  function choose(id, focus) {
    open = id;
    const now = list.findIndex(x => x[0] === id);
    buttons.forEach((b, i) => { b.setAttribute('aria-selected', String(i === now)); b.tabIndex = i === now ? 0 : -1; });
    fill(page, list[now][2]); page.setAttribute('aria-labelledby', `tab-${id}`);
    if (focus) buttons[now].focus();
  }
  const move = e => {
    const at = buttons.indexOf(document.activeElement), to = {ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: list.length - 1}[e.key];
    if (to !== undefined) { e.preventDefault(); choose(list[(to + list.length) % list.length][0], true); }
  };
  choose(first || list[0][0]);
  return {parts: [h('div', {class: 'tabs', role: 'tablist', onkeydown: move}, buttons), page], choose, now: () => open};
}
function bars(rows, total) {
  const most = Math.max(1, ...rows.map(r => r.n));
  return h('div', {class: 'bars'}, rows.map(r => h('div', {title: total ? `${r.label}: ${r.n} of ${total}` : null},
    h('span', null, r.label), h('span', null, r.n > 0 && h('i', {class: r.tone || '', 'width%': Math.max(1.5, 100 * r.n / most)})), h('b', null, r.n.toLocaleString()))));
}

// A table with search, filters, sorting and pages. Its choices are remembered while the page is open.
function table({key, title, rows, columns, filters = [], search, sort, empty}) {
  const ui = S.ui[key] ??= {q: '', page: 0, sort, down: false, f: {}};
  const box = h('div', {class: 'rows'});
  const number = h('span', {class: 'n'});
  const clear = h('button', {type: 'button', class: 'btn', onclick: () => { ui.q = ''; ui.f = {}; ui.page = 0; for (const x of controls) x.value = ''; draw(); controls[0].focus(); }}, 'Clear filters');
  function draw() {
    clear.hidden = !ui.q && !Object.values(ui.f).some(Boolean);
    const words = ui.q.toLowerCase().split(/\s+/).filter(Boolean);
    let shown = rows.filter(r => filters.every(f => !ui.f[f.id] || f.test(r, ui.f[f.id])) && (!words.length || words.every(w => search(r).toLowerCase().includes(w))));
    const by = columns.find(c => c.id === ui.sort);
    if (by) {
      const compare = (a, b) => { const x = by.sort(a), y = by.sort(b); return typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), undefined, {numeric: true}); };
      shown = [...shown].sort((a, b) => ui.down ? compare(b, a) : compare(a, b));
    }
    box.order = shown.map(r => (r.component || r).id);
    const size = 50, pages = Math.max(1, Math.ceil(shown.length / size));
    ui.page = Math.min(ui.page, pages - 1);
    number.textContent = shown.length === rows.length ? rows.length.toLocaleString() : `${shown.length.toLocaleString()} of ${rows.length.toLocaleString()}`;
    const go = by => { ui.page += by; draw(); box.closest('.panel').scrollIntoView({block: 'start'}); };
    box.replaceChildren(shown.length ? h('div', {class: 'scroll'}, h('table', null,
      h('thead', null, h('tr', null, columns.map(c => h('th', {class: c.cls === 'num' ? 'num' : null, scope: 'col', 'aria-sort': ui.sort === c.id ? (ui.down ? 'descending' : 'ascending') : null},
        c.sort ? h('button', {type: 'button', onclick: () => { ui.down = ui.sort === c.id && !ui.down; ui.sort = c.id; draw(); }}, c.title, ui.sort === c.id ? (ui.down ? ' ↓' : ' ↑') : '') : h('span', null, c.title))))),
      h('tbody', null, shown.slice(ui.page * size, (ui.page + 1) * size).map(r => h('tr', null, columns.map(c => h('td', {class: c.cls || null}, c.cell(r)))))))) :
      h('p', {class: 'empty'}, rows.length ? 'Nothing matches these filters.' : empty));
    if (pages > 1) box.append(h('footer', {class: 'pager'}, h('span', null, `Showing ${(ui.page * size + 1).toLocaleString()} to ${Math.min(shown.length, (ui.page + 1) * size).toLocaleString()} of ${shown.length.toLocaleString()}`), h('span', {class: 'row'},
      h('button', {type: 'button', class: 'btn', disabled: ui.page === 0, onclick: () => go(-1)}, 'Previous'), h('button', {type: 'button', class: 'btn', disabled: ui.page >= pages - 1, onclick: () => go(1)}, 'Next'))));
  }
  const controls = [search && h('input', {type: 'search', placeholder: 'Search', 'aria-label': `Search ${title}`, value: ui.q, oninput: e => { ui.q = e.target.value; ui.page = 0; draw(); }}),
    ...filters.filter(f => f.options.length > 2).map(f => pick(ui.f[f.id] || '', f.options, v => { ui.f[f.id] = v; ui.page = 0; draw(); }, f.label))].filter(Boolean);
  draw();
  return h('section', {class: 'panel'}, h('header', null, h('h2', null, title, number)), controls.length > 0 && h('div', {class: 'filters'}, controls, clear), box);
}

// -- one scan, indexed ------------------------------------------------------------

function indexScan(scan) {
  scan.byId = new Map(scan.components.map(c => [c.id, c]));
  scan.children = new Map(); scan.parents = new Map(); scan.found = new Map();
  const put = (map, key, value) => map.has(key) ? map.get(key).push(value) : map.set(key, [value]);
  for (const [parent, child] of scan.edges) { put(scan.children, parent, child); put(scan.parents, child, parent); }
  for (const list of scan.children.values()) list.sort((a, b) => scan.byId.get(a).name.localeCompare(scan.byId.get(b).name));
  for (const f of scan.findings) put(scan.found, f.component_id, f);
  const folder = path => path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
  scan.places = [...new Set(scan.inputs.map(i => folder(i.file)))].sort();
  const longest = [...scan.places].sort((a, b) => b.length - a.length);
  for (const c of scan.components) c.places = [...new Set(c.sources.map(s => longest.find(p => p === '' || s.file.startsWith(p + '/')) ?? ''))];
  // Packages that lead to a vulnerable one.
  scan.leads = ancestors(scan, scan.components.filter(c => c.status === 'affected').map(c => c.id));
  return scan;
}
function ancestors(scan, ids) {
  const seen = new Set(), queue = [...ids];
  while (queue.length) for (const parent of scan.parents.get(queue.pop()) || []) if (!seen.has(parent)) { seen.add(parent); queue.push(parent); }
  return seen;
}
function reasons(scan, id) {
  // The shortest way from each requested package down to this one.
  const paths = [], seen = new Set([id]);
  let level = [[id]];
  while (level.length && paths.length < 6) {
    const next = [];
    for (const path of level) for (const parent of scan.parents.get(path[0]) || []) {
      if (seen.has(parent)) continue;
      seen.add(parent);
      const longer = [parent, ...path];
      if (scan.byId.get(parent).direct) paths.push(longer);
      next.push(longer);
    }
    level = next;
  }
  return paths.slice(0, 6);
}
const placeName = p => p || 'Project folder';
const filterOf = {
  place: () => ({id: 'place', label: 'Location', options: [['', 'All locations'], ...S.scan.places.map(p => [p || '.', placeName(p)])], test: (r, v) => (r.component || r).places.includes(v === '.' ? '' : v)}),
  ecosystem: () => ({id: 'eco', label: 'Type', options: [['', 'All types'], ...[...new Set(S.scan.components.map(c => c.ecosystem))].map(e => [e, ECOSYSTEM[e]])], test: (r, v) => (r.component || r).ecosystem === v}),
  direct: () => ({id: 'direct', label: 'Direct or indirect', options: [['', 'Direct and indirect'], ['1', 'Direct only'], ['0', 'Indirect only']], test: (r, v) => (r.component || r).direct === (v === '1')}),
};
const useText = c => `${c.direct ? 'Direct' : 'Indirect'} · ${USE[c.scope]}`;

function advice(c) {
  const found = (S.scan.found.get(c.id) || []).filter(f => f.confirmed);
  if (found.some(f => f.malicious)) return 'This version was reported as malicious. Remove it now, and change any passwords or keys it could have reached.';
  if (!found.length) return c.status === 'review' ? 'Issues were reported for this package, but whether this version is affected could not be confirmed. Read the advisories below.' : null;
  if (!c.fix) return `No fixed version has been published for ${found.length === 1 ? 'this issue' : 'these issues'}. Look for a replacement, or check whether your project uses the affected part.`;
  const through = c.direct ? '' : (() => { const path = reasons(S.scan, c.id)[0]; return path ? ` It comes in through ${S.scan.byId.get(path[0]).name}, so updating that may be enough.` : ''; })();
  const fixes = c.unfixed ? `It fixes ${found.length - c.unfixed} of ${found.length} known issues.` : `It fixes ${found.length === 1 ? 'the known issue' : `all ${found.length} known issues`}.`;
  const major = c.version && c.fix.split('.')[0] !== c.version.split('.')[0] ? ' This is a major update, so check for breaking changes.' : '';
  const own = c.fix_issues ? ` Version ${c.fix} has ${count(c.fix_issues, 'known issue')} of its own, so ${c.latest && c.latest !== c.fix ? `look at the latest version, ${c.latest}, first` : 'read those before you choose it'}.` : '';
  const tested = {fits: ' It was tested and fits with your other packages.', moves: ' It was tested and fits, but other packages must change too.',
    blocked: ' It was tested and does not fit with your other packages yet.', passes: ' Your own tests still pass with it.', loads: ' It was tested and your packages still load.', breaks: ' Your own tests fail with it, so it needs work first.'}[lastTest(c, c.fix)?.status] || ' It has not been tested with your project.';
  return `Update to ${c.fix} or later. ${fixes}${own}${major}${through}${tested}`;
}

// The columns of a list of known issues. only: for one package, so its name is left out and there is room for more.
const issueColumns = only => [
  {id: 'severity', title: 'Severity', sort: r => ORDER.severity.indexOf(r.severity) * 100 - (r.score || 0), cell: r => [severity(r.severity), r.score !== null && h('small', null, `CVSS ${r.score.toFixed(1)}`)]},
  {id: 'attack', title: 'Exploited', sort: urgency, cell: r => [attack(r), only && r.exploited && h('small', null, `On CISA's list since ${r.exploited}`)], cls: 'one'},
  !only && {id: 'package', title: 'Package', sort: r => r.component.name, cell: r => [packageLink(r.component), h('small', {class: 'mono'}, r.component.version)]},
  {id: 'issue', title: 'Issue', sort: r => r.advisory, cls: 'wide', cell: r => [r.summary, h('small', null, advisoryLink(r.advisory), r.aliases.filter(a => only || a.startsWith('CVE')).map(a => ` · ${a}`))]},
  {id: 'range', title: 'Affected versions', cell: r => r.affected || '–', cls: 'ver'},
  {id: 'fixed', title: 'Fixed in', sort: r => r.fixed || '', cell: r => r.fixed || h('span', {class: 'muted'}, 'No fix yet'), cls: 'ver'},
  {id: 'state', title: 'Match', sort: r => +!r.confirmed, cell: r => r.confirmed ? 'Confirmed' : h('span', {title: 'Reported for this package, but its version range could not be confirmed here'}, 'Needs review')},
  {id: 'date', title: 'Published', sort: r => r.published, cell: r => r.published || '–', cls: 'one'}].filter(Boolean);

// -- pages ------------------------------------------------------------------------

function offNotice() {
  const s = S.scan;
  if (s.online && newSites().length) return h('div', {class: 'notice'}, h('p', null, h('b', null, 'New checks are available. '), 'They use sites you have not agreed to yet: ', newSites().map(x => x.site).join(', '), '.'), button('See what is sent', askOnline, 'main'));
  if (s.online) return null;
  return h('div', {class: 'notice'}, h('p', null, h('b', null, 'Vulnerabilities and updates have not been checked. '),
    S.state.settings.online ? 'Online checks are now on. Scan again to use them.' : 'Online checks are off, so nothing here should be read as safe.'),
    S.state.settings.online ? button('Scan again', scanNow, 'main') : button('Turn on online checks', askOnline, 'main'));
}

function nothingFound() {
  if (S.scan.components.length) return null;
  const about = S.scan.warnings.length ? 'The reason is under "Needs a look".' : 'StackBOM found no file that names packages, such as package.json, requirements.txt or composer.json.';
  return h('div', {class: 'notice'}, h('p', null, h('b', null, 'No packages were found in this project. '), about));
}

const PAGES = {
  projects() {
    const list = S.state.projects;
    if (!list.length) return [heading('Projects'), h('section', {class: 'panel'}, h('div', {class: 'empty'}, h('h2', null, 'Add your first project'),
      h('p', null, 'Choose a project folder. StackBOM reads its files and lists every package. It never runs or changes your project.'), button('Add project', addProject, 'main', 'plus')))];
    return [heading('Projects', `${count(list.length, 'project')} on this computer.`, button('Add project', addProject, 'main', 'plus')),
      h('div', {class: 'cards'}, list.map(p => {
        const c = p.scan?.counts, total = c && ORDER.severity.reduce((n, s) => n + c[s], 0);
        return h('article', {class: 'card'}, h('div', null, h('h2', null, h('a', {href: `#/p/${p.id}/overview`}, p.name)), h('div', {class: 'path mono'}, p.folder)),
          c ? [h('dl', null, h('div', null, h('dt', null, 'Packages'), h('dd', null, c.components.toLocaleString())), h('div', null, h('dt', null, 'Vulnerable'), h('dd', {class: p.scan.online && c.affected ? 'critical' : null}, p.scan.online ? c.affected.toLocaleString() : '–')),
              h('div', null, h('dt', null, 'Updates'), h('dd', null, p.scan.online ? c.outdated.toLocaleString() : '–'))),
            total > 0 && h('div', null, h('div', {class: 'split'}, ORDER.severity.filter(s => c[s]).map(s => h('i', {class: `s-${s}`, grow: c[s], title: `${SEVERITY[s]}: ${c[s]}`}))),
              h('small', {class: 'muted'}, ORDER.severity.filter(s => c[s]).map(s => `${c[s]} ${SEVERITY[s].toLowerCase()}`).join(', '))),
            h('small', {class: 'muted'}, `Scanned ${when(p.scan.finished)}. ${p.scan.online ? (c.unchecked ? `${count(c.unchecked, 'package')} could not be checked.` : 'Every package was checked.') : 'Vulnerabilities not checked.'}`)]
            : h('p', {class: 'muted'}, 'Not scanned yet.'),
          h('div', {class: 'row'}, h('a', {class: 'btn', href: `#/p/${p.id}/overview`}, 'Open'), button('Scan', () => scanNow(null, p.id), '', 'scan'), button('Remove', () => removeProject(p), 'danger')));
      }))];
  },

  overview() {
    const s = S.scan, c = s.counts, project = current();
    const first = new Map([...s.found].map(([id, list]) => [id, list.filter(f => f.confirmed).sort((a, b) => urgency(a) - urgency(b))[0]]));
    const rank = x => Math.floor(urgency({...first.get(x.id), epss: 0, score: 0}) / 1e4);
    const fix = s.components.filter(x => x.status === 'affected').sort((a, b) => rank(a) - rank(b) || (b.direct - a.direct) || urgency(first.get(a.id)) - urgency(first.get(b.id)) || a.name.localeCompare(b.name));
    const denied = s.components.filter(x => x.licence_rule), dated = s.components.filter(x => ['ended', 'soon'].includes(x.support));
    const extra = s.components.filter(x => x.scope === 'unknown'), old = s.components.filter(x => x.deprecated);
    const issues = [
      ...denied.length ? [h('li', null, h('b', null, `${count(denied.length, 'package')} with a licence you do not allow: `), join(denied.slice(0, 12).map(packageLink)), denied.length > 12 && ' and more')] : [],
      ...dated.length ? [h('li', null, h('b', null, `${count(dated.length, 'package')} without fixes, now or soon: `), join(dated.slice(0, 12).map(packageLink)), dated.length > 12 && ' and more')] : [],
      ...extra.length ? [h('li', null, h('b', null, `${count(extra.length, 'package')} not requested by any project file: `), join(extra.slice(0, 12).map(packageLink)), extra.length > 12 && ' and more', '. ', h('span', {class: 'muted'}, 'Installed or locked, but nothing asks for them.'))] : [],
      ...old.length ? [h('li', null, h('b', null, `${count(old.length, 'package')} deprecated or withdrawn: `), join(old.slice(0, 12).map(packageLink)), old.length > 12 && ' and more')] : [],
      ...s.warnings.map(w => h('li', null, h('span', {class: 'mono'}, w.file || '.'), h('br'), w.message))];
    return [heading(project.name, `${project.folder}. Scanned ${when(s.finished)} in ${s.seconds} seconds.`), nothingFound(), offNotice(),
      h('div', {class: 'stats'}, stat('Packages', c.components, `${c.direct} direct, ${c.components - c.direct} indirect`, null, 'packages'),
        stat('Vulnerable', s.online ? c.affected : '–', s.online ? `${count(s.findings.filter(f => f.confirmed).length, 'known issue')}${c.exploited ? `, ${c.exploited} exploited now` : ''}${c.review ? `, ${c.review} to review` : ''}` : 'not checked', s.online && c.affected ? 'critical' : null, 'vulnerabilities'),
        stat('Not checked', c.unchecked, !s.online ? 'online checks were off' : c.unchecked ? 'reason shown on each package' : c.components ? 'every package was checked' : 'no packages to check', c.unchecked ? 'medium' : null, 'packages'),
        stat('Updates available', s.online ? c.outdated : '–', s.online ? `${s.components.filter(x => x.direct && ['major', 'minor', 'patch'].includes(x.update_kind)).length} for direct packages` : 'not checked', null, 'updates'),
        stat('Licence unknown', c.no_licence, !s.online ? 'more are found with online checks' : c.no_licence ? 'no licence was stated' : c.components ? 'every package states one' : 'no packages to check', null, 'licences')),
      panel('Fix first', s.online ? fix.length : null, fix.length ? h('div', {class: 'scroll'}, h('table', null, h('thead', null, h('tr', null, ['Worst', 'Package', 'Version', 'Use', 'Exploited', 'Issues', 'What to do'].map(t => h('th', {scope: 'col'}, h('span', null, t))))),
          h('tbody', null, fix.slice(0, 8).map(x => h('tr', null, h('td', null, severity(first.get(x.id).severity)), h('td', {class: 'pkg'}, packageLink(x)), h('td', {class: 'ver'}, x.version), h('td', {class: 'one'}, useText(x)), h('td', {class: 'one'}, attack(first.get(x.id))), h('td', null, (s.found.get(x.id) || []).filter(f => f.confirmed).length),
            h('td', {class: 'wide'}, x.fix ? ['Update to ', h('b', {class: 'mono'}, x.fix), x.unfixed ? `, ${x.unfixed} would remain` : '', x.fix_issues ? h('small', null, 'That version has known issues too') : null] : 'No fixed version yet')))))) :
          h('p', {class: 'empty'}, !c.components ? 'There were no packages to check, so this does not mean that the project is safe.' : !s.online ? 'Turn on online checks to see which packages have known vulnerabilities.' : c.unchecked ? `No known vulnerabilities in the ${count(c.clear, 'package')} that could be checked.` : 'No known vulnerabilities were found.'),
          fix.length > 8 && h('a', {class: 'btn', href: link('vulnerabilities')}, 'See all vulnerabilities')),
      h('div', {class: 'grid'}, h('div', {class: 'stack'}, panel('Needs a look', issues.length, issues.length ? h('ul', {class: 'list'}, issues) : h('p', {class: 'empty'}, s.inputs.length ? 'No warnings. Every supported file was read.' : 'No warnings, but also no file that StackBOM can read.')),
        panel('Read from', s.inputs.length, h('ul', {class: 'list'}, s.inputs.map(i => h('li', null, h('span', {class: 'mono'}, i.file), h('div', {class: 'muted'}, INPUT[i.kind] || `${ECOSYSTEM[i.ecosystem]}, ${i.has_tree ? 'with full dependency tree' : 'list only'}`)))))),
      h('div', {class: 'stack'}, changesPanel(),
        s.online && panel('Known issues by severity', null, h('div', {class: 'pad'}, bars(ORDER.severity.map(k => ({label: SEVERITY[k], n: c[k], tone: k}))))),
        panel('How packages are used', null, h('div', {class: 'pad'}, bars(Object.keys(USE).map(k => ({label: USE[k], n: s.components.filter(x => x.scope === k).length})).filter(r => r.n), c.components)))))];
  },

  packages() {
    return [heading('Packages', 'Every library found, with its exact version where one is known. Select a package for details.'), offNotice(),
      table({key: 'packages', title: 'Packages', rows: S.scan.components, sort: 'name', empty: 'No packages were found in this project.',
        search: c => `${c.name} ${c.version || ''} ${c.licence || ''}`,
        filters: [filterOf.place(), filterOf.ecosystem(), filterOf.direct(),
          {id: 'scope', label: 'Use', options: [['', 'Any use'], ...Object.entries(USE).filter(([k]) => S.scan.components.some(c => c.scope === k))], test: (c, v) => c.scope === v},
          {id: 'status', label: 'Vulnerability', options: [['', 'Any status'], ...Object.entries(STATUS)], test: (c, v) => c.status === v}],
        columns: [
          {id: 'name', title: 'Package', sort: c => c.name, cell: c => h('div', {class: 'named'}, packageLink(c), c.summary && h('span', {class: 'muted', title: c.summary}, c.summary)), cls: 'wide'},
          {id: 'version', title: 'Version', sort: c => c.version || '', cell: version, cls: 'ver'},
          {id: 'eco', title: 'Type', sort: c => c.ecosystem, cell: c => ECOSYSTEM[c.ecosystem]},
          {id: 'use', title: 'Use', sort: useText, cell: useText, cls: 'one'},
          {id: 'latest', title: 'Latest', sort: c => c.latest || '', cell: c => c.latest ? c.update_kind === 'current' ? h('span', {class: 'muted'}, 'Up to date') : h('span', {class: 'mono'}, c.latest) : h('span', {class: 'muted', title: c.latest_reason}, 'Not checked'), cls: 'one'},
          {id: 'status', title: 'Vulnerability', sort: c => ORDER.status.indexOf(c.status), cell: status},
          {id: 'licence', title: 'Licence', sort: c => c.licence || '', cell: c => c.licence || h('span', {class: 'muted'}, 'Unknown')},
          {id: 'conf', title: 'Confidence', sort: c => Object.keys(CONFIDENCE).indexOf(c.confidence), cell: c => h('span', {title: CONFIDENCE[c.confidence]}, CONFIDENCE[c.confidence].split(':')[0])}]})];
  },

  vulnerabilities() {
    const s = S.scan, c = s.counts, rows = s.findings.map(f => ({...f, component: s.byId.get(f.component_id)}));
    return [heading('Vulnerabilities', 'Known issues from the public OSV database for the exact versions in this project. Records of the same issue under several names are shown once. "Exploited" shows what attackers are using now, or the chance of it in the next 30 days.'), offNotice(),
      h('div', {class: 'stats'}, ORDER.severity.map(k => stat(SEVERITY[k], s.online ? c[k] : '–', s.online ? 'confirmed for this version' : 'not checked', s.online && c[k] ? k : null))),
      s.online && c.unchecked > 0 && h('div', {class: 'notice'}, h('p', null, h('b', null, `${count(c.unchecked, 'package')} could not be checked. `), [...new Set(s.components.filter(x => x.status === 'unchecked').map(x => x.reason))].join(', '), '.')),
      table({key: 'vulns', title: 'Issues', rows, sort: 'attack', empty: !s.components.length ? 'No packages were found, so there was nothing to check.' : s.online ? 'No known vulnerabilities in the packages that were checked.' : 'Nothing has been checked yet.',
        search: r => `${r.component.name} ${r.advisory} ${r.aliases.join(' ')} ${r.summary}`,
        filters: [{id: 'sev', label: 'Severity', options: [['', 'Any severity'], ...Object.entries(SEVERITY)], test: (r, v) => r.severity === v}, filterOf.place(), filterOf.ecosystem(), filterOf.direct(),
          {id: 'attack', label: 'Exploited', options: [['', 'Any chance'], ['now', 'Exploited now'], ['likely', '10% or more']], test: (r, v) => v === 'now' ? !!(r.exploited || r.malicious) : !!(r.exploited || r.malicious) || r.epss >= 0.1},
          {id: 'fix', label: 'Fix', options: [['', 'With or without a fix'], ['1', 'Has a fix'], ['0', 'No fix yet']], test: (r, v) => !!r.fixed === (v === '1')}],
        columns: issueColumns()})];
  },

  tree() {
    const s = S.scan, ui = S.ui.tree ??= {q: '', place: '', only: ''}, box = h('div', {class: 'tree'}), info = h('p', {class: 'pad muted'}, '');
    const flat = s.inputs.filter(i => !i.has_tree && !INPUT[i.kind] && !s.inputs.some(o => o.has_tree && o.ecosystem === i.ecosystem && dir(o.file) === dir(i.file)));
    function draw() {
      const words = ui.q.trim().toLowerCase();
      const hits = new Set((words || ui.only) ? s.components.filter(c => (!words || c.name.toLowerCase().includes(words)) && (!ui.only || c.status === 'affected')).map(c => c.id) : []);
      const filtering = !!(words || ui.only), above = filtering ? ancestors(s, hits) : null;
      const visible = id => !filtering || hits.has(id) || above.has(id);
      let left = 600;
      const node = (id, trail) => {
        left--;
        const c = s.byId.get(id), all = s.children.get(id) || [], kids = filtering && !hits.has(id) ? all.filter(visible) : all, loop = trail.includes(id), key = [...trail, id].join('/');
        const line = h('div', {class: `node ${hits.has(id) ? 'hit' : ''}`}), item = h('li', null, line);
        const open = () => { const list = h('ul'); for (const kid of kids) { if (left <= 0) { list.append(h('li', {class: 'muted pad'}, 'Too many to show. Search to narrow the list.')); break; } list.append(node(kid, [...trail, id])); } item.append(list); };
        if (kids.length && !loop) {
          const expanded = S.open.has(key) || (filtering && above.has(id) && trail.length < 12);
          const toggle = h('button', {type: 'button', class: 'tog', 'aria-expanded': String(expanded), 'aria-label': `Show what ${c.name} uses`, onclick: () => {
            const now = toggle.getAttribute('aria-expanded') !== 'true'; toggle.setAttribute('aria-expanded', String(now));
            if (now) { S.open.add(key); left = 600; open(); } else { S.open.delete(key); item.querySelector('ul')?.remove(); } }}, icon('chevron'));
          line.append(toggle); if (expanded) open();
        } else line.append(h('span', {class: 'leaf'}));
        line.append(packageLink(c), h('span', {class: 'mono muted'}, version(c)), ...[c.status === 'affected' && badge('affected', 'Vulnerable'),
          c.status !== 'affected' && s.leads.has(id) && h('span', {class: 'chip'}, 'uses a vulnerable package'), kids.length > 0 && h('span', {class: 'muted'}, `(${all.length})`), loop && h('span', {class: 'muted'}, 'already shown above')].filter(Boolean));
        return item;
      };
      const roots = s.components.filter(c => (c.direct || !(s.parents.get(c.id) || []).length) && visible(c.id) && (!ui.place || c.places.includes(ui.place === '.' ? '' : ui.place)));
      const list = h('ul');
      for (const c of roots) { if (left <= 0) { list.append(h('li', {class: 'muted pad'}, 'Too many to show. Search to narrow the list.')); break; } list.append(node(c.id, [])); }
      box.replaceChildren(roots.length ? list : h('p', {class: 'empty'}, 'Nothing matches.'));
      info.textContent = filtering ? `${count(hits.size, 'matching package')}.` : `${count(roots.length, 'package')} at the top level. Open one to see what it brings in.`;
    }
    draw();
    return [heading('Dependency tree', 'Which package brought in which. The top level is what your project asks for, plus anything nothing else needs.'),
      flat.length > 0 && h('div', {class: 'notice'}, h('p', null, h('b', null, 'No tree for some files. '), flat.map(i => i.file).join(', '), flat.length === 1 ? ' does not' : ' do not', ' record which package brought in which, so those packages are only listed.')),
      panel('Tree', null, h('div', null, h('div', {class: 'filters'},
        h('input', {type: 'search', placeholder: 'Find a package', 'aria-label': 'Find a package', value: ui.q, oninput: e => { ui.q = e.target.value; draw(); }}),
        s.places.length > 1 && pick(ui.place, [['', 'All locations'], ...s.places.map(p => [p || '.', placeName(p)])], v => { ui.place = v; draw(); }, 'Location'),
        s.counts.affected > 0 && pick(ui.only, [['', 'All packages'], ['1', 'Vulnerable only']], v => { ui.only = v; draw(); }, 'Show')), info, box))];
  },

  licences() {
    const s = S.scan, groups = new Map();
    for (const c of s.components) { const name = c.licence || ''; groups.has(name) ? groups.get(name).push(c) : groups.set(name, [c]); }
    const rows = [...groups].map(([name, list]) => ({name, list, kind: list[0].licence_kind}));
    const kinds = Object.keys(LICENCE).map(k => ({label: LICENCE[k], n: s.components.filter(c => c.licence_kind === k).length, tone: k === 'unknown' ? 'unknown' : ''}));
    const denied = s.components.filter(c => c.licence_rule), rules = S.state.settings.licence_deny;
    return [heading('Licences', 'Grouped as a general guide, not legal advice. Unknown licences come first, because they need checking by hand.', h('a', {class: 'btn', href: '#/settings'}, rules.length ? 'Change rules' : 'Set rules')), offNotice(),
      rules.length > 0 && !denied.length && h('div', {class: 'notice good'}, h('p', null, h('b', null, 'No package breaks your licence rules. '), !rules.some(r => r.toLowerCase() === 'unknown') && s.counts.no_licence ? `${count(s.counts.no_licence, 'package')} have no known licence, so check those by hand.` : '')),
      denied.length > 0 && table({key: 'denied', title: 'Not allowed by your rules', rows: denied, sort: 'name', empty: '', search: c => `${c.name} ${c.licence || ''}`, filters: [filterOf.direct()],
        columns: [{id: 'name', title: 'Package', sort: c => c.name, cell: c => [packageLink(c), h('small', {class: 'mono'}, version(c))], cls: 'wide'}, {id: 'licence', title: 'Licence', sort: c => c.licence || '', cell: c => c.licence || 'Unknown'},
          {id: 'rule', title: 'Rule', sort: c => c.licence_rule, cell: c => h('span', {class: 'chip major'}, c.licence_rule)}, {id: 'use', title: 'Use', sort: useText, cell: useText, cls: 'one'}]}),
      h('div', {class: 'grid'}, table({key: 'licences', title: 'Licences', rows, sort: 'kind', empty: 'No packages were found.', search: r => `${r.name || 'unknown'} ${r.list.map(c => c.name).join(' ')}`,
        filters: [{id: 'kind', label: 'Group', options: [['', 'All groups'], ...Object.entries(LICENCE).filter(([k]) => rows.some(r => r.kind === k))], test: (r, v) => r.kind === v}],
        columns: [{id: 'name', title: 'Licence', sort: r => r.name, cell: r => h('b', null, r.name || 'Unknown'), cls: 'mid'}, {id: 'kind', title: 'Group', sort: r => ORDER.licence.indexOf(r.kind) * 10000 - r.list.length, cell: r => LICENCE[r.kind], cls: 'one'},
          {id: 'n', title: 'Packages', sort: r => r.list.length, cell: r => r.list.length, cls: 'num'},
          {id: 'who', title: 'Used by', cls: 'wide', cell: r => { const cell = h('div'); const show = all => cell.replaceChildren(...join((all ? r.list : r.list.slice(0, 6)).map(packageLink)), ...(!all && r.list.length > 6 ? [' ', h('button', {type: 'button', class: 'link more', onclick: () => show(true)}, `Show all ${r.list.length}`)] : [])); show(false); return cell; }}]}),
      panel('By group', null, h('div', {class: 'pad'}, bars(kinds, s.components.length)), null))];
  },

  updates() {
    const s = S.scan, rows = s.components.filter(c => ['major', 'minor', 'patch'].includes(c.update_kind) || c.deprecated);
    return [heading('Updates', 'Packages with a newer version. Major updates can break things; patch updates are usually safe. Test one to see whether it fits with your other packages.'), offNotice(),
      table({key: 'updates', title: 'Updates', rows, sort: 'direct', empty: s.online ? 'Every package that could be checked is up to date.' : 'Nothing has been checked yet.', search: c => c.name,
        filters: [filterOf.direct(), {id: 'kind', label: 'Size', options: [['', 'Any size'], ['major', 'Major'], ['minor', 'Minor'], ['patch', 'Patch']], test: (c, v) => c.update_kind === v}, filterOf.place(), filterOf.ecosystem()],
        columns: [{id: 'name', title: 'Package', sort: c => c.name, cell: c => [packageLink(c), c.deprecated && h('small', {class: 'error'}, c.deprecated)], cls: 'wide'},
          {id: 'now', title: 'Current', cell: version, cls: 'ver'}, {id: 'latest', title: 'Latest', cell: c => c.latest || '–', cls: 'ver'},
          {id: 'kind', title: 'Size', sort: c => ORDER.update.indexOf(c.update_kind), cell: c => ORDER.update.slice(0, 3).includes(c.update_kind) ? h('span', {class: `chip ${c.update_kind}`}, c.update_kind[0].toUpperCase() + c.update_kind.slice(1)) : '–'},
          {id: 'direct', title: 'Use', sort: c => `${+!c.direct}${c.name}`, cell: useText, cls: 'one'}, {id: 'status', title: 'Vulnerability', sort: c => ORDER.status.indexOf(c.status), cell: status},
          {id: 'test', title: 'Test', cls: 'one', cell: c => { const t = lastTest(c); return t ? [testLink(t), h('small', {class: 'mono'}, t.to)] : c.test_in?.length ? button('Test', () => askTest(c)) : h('span', {class: 'muted', title: 'Updates of this package cannot be tested'}, 'Not possible yet'); }}]})];
  },

  support() {
    const s = S.scan, rows = s.components.filter(c => c.support), named = s.components.length - rows.length;
    return [heading('End-of-Life', 'When the makers stop fixing problems in the version you use. After that, new security holes stay open.'), offNotice(),
      s.online && h('div', {class: 'notice'}, h('p', null, h('b', null, 'Only well-known products publish these dates. '), `${count(named, 'package')} ${named === 1 ? 'has' : 'have'} no known date. That does not mean they are supported.`)),
      table({key: 'support', title: 'Support', rows, sort: 'until', empty: s.online ? 'None of the packages has a published date.' : 'Nothing has been checked yet.', search: c => `${c.name} ${c.support_name}`,
        filters: [{id: 'state', label: 'Support', options: [['', 'Any support'], ...Object.entries(SUPPORT).map(([k, v]) => [k, v[1]])], test: (c, v) => c.support === v}, filterOf.place(), filterOf.ecosystem()],
        columns: [{id: 'name', title: 'Package', sort: c => c.name, cell: c => [packageLink(c), h('small', {class: 'mono'}, version(c))], cls: 'wide'}, {id: 'line', title: 'Product', sort: c => c.support_name, cell: c => c.support_name, cls: 'one'},
          {id: 'state', title: 'Support', sort: c => Object.keys(SUPPORT).indexOf(c.support), cell: supportTag}, {id: 'until', title: 'Fixes until', sort: c => c.support_until || (c.support === 'ended' ? '0' : '9999'), cell: until, cls: 'one'},
          {id: 'latest', title: 'Latest', cell: c => c.latest || '–', cls: 'ver'}, {id: 'use', title: 'Use', sort: useText, cell: useText, cls: 'one'}]})];
  },

  compare() {
    const r = S.compared, options = S.scans.map(x => [x.id, when(x.finished)]), go = (a, b) => { location.hash = link(`compare/${Math.min(a, b)}/${Math.max(a, b)}`); };
    if (!r) return [heading('What changed'), h('p', {class: 'empty'}, 'These scans could not be compared.')];
    const now = name => S.scan.id === r.new.id ? S.scan.components.find(c => c.name === name.name && c.ecosystem === name.ecosystem) : null, nameOf = x => now(x) ? packageLink(now(x)) : h('b', null, x.name);
    const issue = x => h('li', null, h('div', {class: 'row'}, severity(x.severity), attack(x), nameOf(x), h('span', {class: 'mono muted'}, x.versions.join(', '))), x.summary, h('div', {class: 'muted'}, advisoryLink(x.advisory), `. ${x.why}.`));
    const issues = (title, rows, empty) => panel(title, rows.length, rows.length ? h('ul', {class: 'list'}, rows.map(issue)) : h('p', {class: 'empty'}, empty));
    const all = [...r.changed.map(x => ({...x, kind: 'Changed'})), ...r.added.map(x => ({...x, kind: 'Added'})), ...r.removed.map(x => ({...x, kind: 'Removed'}))];
    return [heading('What changed', 'The packages and known issues of two scans, side by side.', h('a', {class: 'btn', href: link('history')}, 'All scans')),
      h('div', {class: 'row between'}, h('label', null, 'From ', pick(r.old.id, options, v => go(+v, r.new.id), 'Earlier scan')), h('label', null, 'to ', pick(r.new.id, options, v => go(r.old.id, +v), 'Newer scan'))),
      r.issues ? h('div', {class: 'grid even'}, issues('New issues', r.issues.new, 'No new issues.'), issues('Issues that are gone', r.issues.gone, 'No issue went away.')) :
        h('div', {class: 'notice'}, h('p', null, h('b', null, 'Known issues are not compared. '), 'Online checks were off in one of these scans.')),
      r.issues?.unknown.length > 0 && [h('div', {class: 'notice'}, h('p', null, h('b', null, 'Not known whether these are fixed. '), 'The packages could not be checked again.')), issues('No longer checked', r.issues.unknown, '')],
      table({key: 'compare', title: 'Packages', rows: all, sort: 'name', empty: 'The packages are the same in both scans.', search: x => x.name,
        filters: [{id: 'kind', label: 'Change', options: [['', 'Any change'], ['Changed', 'Changed'], ['Added', 'Added'], ['Removed', 'Removed']], test: (x, v) => x.kind === v}],
        columns: [{id: 'name', title: 'Package', sort: x => x.name, cell: x => [nameOf(x), h('small', null, ECOSYSTEM[x.ecosystem])], cls: 'wide'}, {id: 'kind', title: 'Change', sort: x => x.kind, cell: x => x.kind},
          {id: 'from', title: 'Before', cell: x => x.from.join(', ') || '–', cls: 'ver'}, {id: 'to', title: 'After', cell: x => x.to.join(', ') || '–', cls: 'ver'},
          {id: 'licence', title: 'Licence change', cell: x => x.licence ? `${x.licence[0].join(', ')} → ${x.licence[1].join(', ')}` : '–', cls: 'wide'}]})];
  },

  search() {
    const r = S.found, box = h('input', {type: 'search', id: 'find', placeholder: 'For example log4j 2.14, or CVE-2021-44228', 'aria-label': 'Package, version or issue number', value: S.query, maxlength: 200});
    const open = x => { S.scan = null; S.wanted = x.id; location.hash = `#/p/${x.project_id}/packages`; };
    return [heading('Search all projects', 'Find which of your projects use a package, or have a known issue. It looks in the newest scan of each project.'),
      h('form', {class: 'row find', onsubmit: attempt(async e => { e.preventDefault(); await find(box.value); drawPage(); $('find').focus(); })}, box, h('button', {class: 'btn main'}, icon('find'), 'Search')),
      r && r.not_scanned.length > 0 && h('div', {class: 'notice'}, h('p', null, h('b', null, 'Not scanned yet, so not searched: '), r.not_scanned.join(', '))),
      r && table({key: 'search', title: r.total > r.rows.length ? `First ${r.rows.length} of ${r.total} results` : 'Results', rows: r.rows, empty: 'No project uses this, as far as the last scans show.',
        filters: [{id: 'project', label: 'Project', options: [['', 'All projects'], ...[...new Map(r.rows.map(x => [x.project_id, x.project]))]], test: (x, v) => x.project_id === +v}, {id: 'status', label: 'Vulnerability', options: [['', 'Any status'], ...Object.entries(STATUS)], test: (x, v) => x.status === v}],
        columns: [{id: 'name', title: 'Package', sort: x => x.name, cell: x => [h('button', {type: 'button', class: 'link', onclick: () => open(x)}, x.name), x.matched.length > 0 && h('small', null, x.matched.join(', '))], cls: 'wide'}, {id: 'project', title: 'Project', sort: x => x.project, cell: x => x.project},
          {id: 'version', title: 'Version', sort: x => x.version || '', cell: version, cls: 'ver'}, {id: 'eco', title: 'Type', sort: x => x.ecosystem, cell: x => ECOSYSTEM[x.ecosystem]}, {id: 'use', title: 'Use', sort: useText, cell: useText, cls: 'one'},
          {id: 'status', title: 'Vulnerability', sort: x => ORDER.status.indexOf(x.status), cell: status}, {id: 'when', title: 'Scanned', sort: x => x.finished, cell: x => when(x.finished), cls: 'one'}]})];
  },

  tests() {
    return [heading('Update tests', 'Each test checks whether a new version can be installed and fits with your other packages. It can also run your project\'s own tests.'), updatesPanel(),
      table({key: 'tests', title: 'Tests', rows: S.tests, sort: 'when', search: t => t.name, empty: 'No updates tested yet. Open a package, or the Updates page, and select "Test".',
        filters: [{id: 'result', label: 'Result', options: [['', 'Any result'], ...Object.entries(RESULT).map(([k, r]) => [k, r[1]])], test: (t, v) => t.status === v}],
        columns: [{id: 'name', title: 'Package', sort: t => t.name, cell: t => [h('button', {type: 'button', class: 'link', onclick: () => showTest(t)}, t.name), t.place && h('small', null, t.place)], cls: 'wide'},
          {id: 'from', title: 'From', cell: t => t.from || '?', cls: 'ver'}, {id: 'to', title: 'To', cell: t => t.to, cls: 'ver'},
          {id: 'result', title: 'Result', sort: t => Object.keys(RESULT).indexOf(t.status), cell: testLink, cls: 'one'},
          {id: 'why', title: 'Details', cell: t => t.reasons[0] || (t.broken?.length ? `${count(t.broken.length, 'failure')} that ${t.broken.length === 1 ? 'is' : 'are'} not there today` : t.after ? `${count(t.after.passed, 'check')} passed` : t.changes.length ? `${count(t.changes.length, 'other package')} would change` : 'No other package has to change'), cls: 'wide'},
          {id: 'when', title: 'Tested', sort: t => -t.id, cell: t => when(t.finished), cls: 'one'}]})];
  },

  history() {
    return [heading('Scan history', 'Every scan is kept, so you can look back at what was installed, and see what changed since the scan before. Up to 200 are shown.'),
      table({key: 'history', title: 'Scans', rows: S.scans, sort: 'when', empty: 'No scans yet.', columns: [
        {id: 'when', title: 'Scanned', sort: r => -r.id, cell: r => [h('b', null, when(r.finished)), r.id === S.scan.id && h('small', null, 'Shown now')]},
        {id: 'mode', title: 'Online checks', cell: r => r.online ? 'On' : 'Off'}, {id: 'n', title: 'Packages', cell: r => r.counts.components.toLocaleString(), cls: 'num'},
        {id: 'v', title: 'Vulnerable', cell: r => r.online ? r.counts.affected : '–', cls: 'num'}, {id: 'u', title: 'Updates', cell: r => r.online ? r.counts.outdated : '–', cls: 'num'},
        {id: 'x', title: 'Not checked', cell: r => r.counts.unchecked, cls: 'num'}, {id: 'w', title: 'Warnings', cell: r => r.counts.warnings, cls: 'num'},
        {id: 'diff', title: '', cell: r => { const older = S.scans[S.scans.indexOf(r) + 1]; return older && h('a', {class: 'btn', href: link(`compare/${older.id}/${r.id}`)}, 'What changed'); }},
        {id: 'go', title: '', cell: r => r.id !== S.scan.id && button('View', async () => { S.scan = indexScan(await api(`scans/${r.id}`)); location.hash = link('overview'); })}]})];
  },

  export() {
    const s = S.scan, c = s.counts;
    const file = (format, title, ending, text) => h('div', {class: 'setting'}, h('div', null, h('b', null, title), ' ', h('span', {class: 'chip mono'}, ending), h('p', null, text)),
      button('Download', () => download(s.id, format), 'main', 'down'));
    return [heading('Export', `Save the scan from ${when(s.finished)} as a file: ${count(c.components, 'package')}.`), offNotice(),
      s.online && c.unchecked > 0 && h('div', {class: 'notice'}, h('p', null, h('b', null, `${count(c.unchecked, 'package')} could not be checked for vulnerabilities. `), 'The files say so, with the reason for each one.')),
      h('section', {class: 'panel'}, h('header', null, h('h2', null, 'File types')),
        file('excel', 'Excel workbook', '.xlsx', 'For reading and sharing. Separate sheets for the summary, packages, vulnerabilities, files read and warnings.'),
        file('webpage', 'Web page', '.html', 'A report to send to someone. It opens in any browser, needs no internet and runs no scripts.'),
        file('cyclonedx', 'CycloneDX 1.6', '.cdx.json', 'The standard SBOM format. Use it when another tool, or a customer, asks for an SBOM.'),
        file('csv', 'CSV', '.csv', 'One plain list of packages, for scripts and other spreadsheets.')),
      h('p', {class: 'muted'}, 'The files contain the project name, package names and the files they were found in. They do not contain code, or the full path of the project folder.')];
  },

  settings() {
    const s = S.state.settings, box = h('textarea', {id: 'exclude', rows: 5, spellcheck: 'false', placeholder: 'my-company-*\n@my-scope/*'}, s.exclude.join('\n'));
    const isGroup = r => LICENCE[r.toLowerCase()], groups = Object.keys(LICENCE).filter(g => g !== 'permissive').map(g => [g, h('input', {type: 'checkbox', checked: s.licence_deny.includes(g)})]);
    const names = h('textarea', {id: 'deny', rows: 3, spellcheck: 'false', placeholder: 'AGPL-3.0*\nBUSL-1.1'}, s.licence_deny.filter(r => !isGroup(r)).join('\n')), fine = h('textarea', {id: 'allow', rows: 3, spellcheck: 'false', placeholder: 'package-we-have-a-licence-for'}, s.licence_allow.join('\n'));
    const about = {unknown: 'No licence was stated', 'strong copyleft': 'Such as GPL and AGPL. Sharing your app can mean sharing its code', other: 'Anything that is not recognised', 'weak copyleft': 'Such as LGPL and MPL. Changes to the package itself must be shared'};
    return [heading('Settings'),
      h('section', {class: 'panel'}, h('header', null, h('h2', null, 'Online checks')),
        h('div', {class: 'setting'}, h('div', null, h('b', null, s.online ? 'Online checks are on' : 'Online checks are off'), h('p', null, 'Finds known vulnerabilities, newer versions, support dates and missing licences. Only names and versions of public packages, and numbers of known issues, are sent.')),
          newSites().length ? button('New checks: see what is sent', askOnline, 'main') : null, s.online ? button('Turn off', async () => { await api('settings', 'PUT', {online: false}); await refresh(); toast('Online checks are off.'); }) : button('Turn on', askOnline, 'main')),
        h('div', {class: 'setting'}, h('label', {for: 'exclude'}, h('b', null, 'Never send these packages'), h('p', null, 'One name per line. Use * for any text. Packages from private sources are already left out.')),
          button('Save list', async () => { await api('settings', 'PUT', {exclude: box.value.split('\n')}); await refresh(); toast('Saved. It applies from the next scan.'); }), box),
        h('div', {class: 'setting'}, h('div', null, h('b', null, 'Saved answers'), h('p', null, 'Latest versions are kept for one day, so repeat scans are faster. Vulnerabilities are checked again on every scan.')),
          button('Clear', async () => { const r = await api('lookups', 'DELETE'); toast(`${count(r.removed, 'saved answer')} cleared.`); }))),
      h('section', {class: 'panel'}, h('header', null, h('h2', null, 'Licence rules')),
        h('div', {class: 'setting'}, h('div', null, h('b', null, 'Not allowed'), h('p', null, 'Packages with these licences are marked on the Licences page and in exports. This is a guide, not legal advice.')),
          button('Save rules', async () => { await api('settings', 'PUT', {licence_deny: [...groups.filter(([, x]) => x.checked).map(([g]) => g), ...names.value.split('\n')], licence_allow: fine.value.split('\n')}); S.scan = null; await refresh(); toast('Saved. The rules apply to every scan, also the ones you already have.'); }),
          h('div', {class: 'choices'}, groups.map(([g, x]) => h('label', {class: 'check'}, x, h('span', null, h('b', null, LICENCE[g]), h('small', null, about[g]))))),
          h('label', {for: 'deny'}, h('b', null, 'Also not allowed, by name'), h('p', null, 'One per line. Use * for any text.')), names,
          h('label', {for: 'allow'}, h('b', null, 'Packages that are fine anyway'), h('p', null, 'One package name per line.')), fine)),
      h('section', {class: 'panel'}, h('header', null, h('h2', null, 'Sites used by online checks')), h('div', {class: 'scroll'}, sitesTable()),
        h('p', {class: 'pad muted'}, `Testing an update contacts ${[...new Set(Object.values(S.state.test_sites).flat())].join(', ')}, and only when you start a test.`)),
      h('section', {class: 'panel'}, h('header', null, h('h2', null, 'Your data')), h('div', {class: 'pad'}, h('p', null, 'Projects and scans are saved only on this computer:'), h('p', {class: 'mono'}, S.state.data_folder)))];
  },
};
async function find(text) {
  S.query = text.trim();
  S.found = S.query ? await api(`search?q=${encodeURIComponent(S.query)}`) : null;
  S.ui.search = undefined;
}
function changesPanel() {
  const r = S.changes;
  if (!r || S.scan.id !== r.new.id) return null;
  const line = (n, text, tone) => h('li', {class: 'sum'}, text, badge(n ? tone : 'unknown', n.toLocaleString()));
  return panel('Since the scan before', null, h('ul', {class: 'list'}, r.issues ? [line(r.issues.new.length, 'New known issues', 'critical'), line(r.issues.gone.length, 'Known issues gone', 'clear')] : h('li', {class: 'muted'}, 'Known issues are not compared, because online checks were off in one of the scans.'),
    line(r.changed.length, 'Packages changed', 'low'), line(r.added.length, 'Packages added', 'low'), line(r.removed.length, 'Packages removed', 'low')), h('a', {class: 'btn', href: link(`compare/${r.old.id}/${r.new.id}`)}, 'Details'));
}
const dir = path => path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
const join = list => list.flatMap((x, i) => i ? [', ', x] : [x]);
const advisoryLink = id => h('a', {href: `https://osv.dev/vulnerability/${encodeURIComponent(id)}`, target: '_blank', rel: 'noreferrer'}, id);
const sitesTable = () => h('table', null, h('thead', null, h('tr', null, ['Site', 'Used for', 'What is sent'].map(t => h('th', {scope: 'col'}, h('span', null, t))))),
  h('tbody', null, S.state.sites.map(x => h('tr', null, h('td', {class: 'mono'}, x.site), h('td', null, x.purpose), h('td', null, x.sends)))));

// -- package details ----------------------------------------------------------------

// The details of a package or a test take the place of the page, next to the menu. The page stays as it was underneath.
// Each one is also a step in the browser's history, so the Back button of the browser works.
let returnTo = null, order = [];
function openDetails(details, how, name, ...content) {
  const box = $('details'), state = history.state;
  if (box.hidden) returnTo = document.activeElement;
  if (how === 'replace') history.replaceState({details, depth: state?.depth || 1}, '');
  else if (how !== 'keep') history.pushState({details, depth: (state?.depth || 0) + 1}, '');
  S.detail = {...details, name};
  fill(box, h('div', {class: 'inside'}, content));
  box.hidden = false; box.scrollTop = 0; $('main').inert = true; drawFrame(); box.querySelector('button').focus();
}
function hideDetails() {
  if ($('details').hidden) return;
  const last = S.detail; S.detail = null;
  $('details').hidden = true; $('main').inert = false; drawFrame();
  // Back to where it was opened, or to the last package that was looked at.
  const same = x => x?.isConnected && (last.kind !== 'package' || x.dataset.package === String(last.id));
  const target = same(returnTo) ? returnTo : last.kind === 'package' && [...$('main').querySelectorAll('[data-package]')].find(same) || returnTo;
  if (target?.isConnected) target.focus();
}
function closeDetails() {
  const depth = history.state?.depth;
  hideDetails();
  if (depth) history.go(-depth);
}
function showFromHistory() {
  const d = history.state?.details, test = d?.kind === 'test' && S.tests.find(t => t.id === d.id);
  if (d?.kind === 'package' && S.scan?.byId.has(d.id)) showPackage(d.id, 'keep'); else if (test) showTest(test, 'keep'); else hideDetails();
}
// Opened from a list: Previous and Next follow that list, as it is filtered and sorted.
function openPackage(id, from) {
  if ($('main').contains(from)) {
    const rows = from.closest('.rows')?.order || [], near = () => [...from.closest('.panel')?.querySelectorAll('[data-package]') || []].map(x => x.dataset.package);
    const ids = new Map([...S.scan.byId.keys()].map(x => [String(x), x]));
    order = [...new Set(rows.includes(id) ? rows : near().map(x => ids.get(x)))];
  }
  showPackage(id);
}
const detailsHead = (title, text, actions, steps) => [h('div', {class: 'row between'}, h('button', {type: 'button', class: 'btn', onclick: closeDetails}, icon('back'), `Back to ${pageTitle()}`), steps), h('div', {class: 'head'}, h('div', null, h('h1', null, title), h('p', {class: 'mono'}, text)), h('div', {class: 'row'}, actions))];
function stepsOf(id, tab) {
  const at = order.indexOf(id);
  if (at < 0 || order.length < 2) return null;
  const go = by => { showPackage(order[at + by], 'replace', tab()); const again = $('details').querySelector(by < 0 ? '.prev' : '.next'); if (again && !again.disabled) again.focus(); };
  return h('div', {class: 'row steps-row'}, h('span', {class: 'muted'}, `${(at + 1).toLocaleString()} of ${order.length.toLocaleString()}`), h('button', {type: 'button', class: 'btn prev', disabled: at === 0, onclick: () => go(-1)}, icon('back'), 'Previous'), h('button', {type: 'button', class: 'btn next', disabled: at === order.length - 1, onclick: () => go(1)}, 'Next', icon('chevron')));
}
function showPackage(id, how, tab) {
  const s = S.scan, c = s.byId.get(id), found = [...s.found.get(id) || []].sort((a, b) => urgency(a) - urgency(b)), paths = reasons(s, id), uses = s.children.get(id) || [], usedBy = s.parents.get(id) || [], todo = advice(c), test = lastTest(c);
  const fact = (name, value) => value && [h('dt', null, name), h('dd', null, value)];
  const some = ids => { const cell = h('span'); const show = all => cell.replaceChildren(...join((all ? ids : ids.slice(0, 15)).map(x => packageLink(s.byId.get(x)))), ...(!all && ids.length > 15 ? [' ', h('button', {type: 'button', class: 'link more', onclick: () => show(true)}, `Show all ${ids.length}`)] : [])); show(false); return cell; };
  const why = [c.direct && h('p', null, 'Your project asks for it directly.'), 
    paths.map(path => h('div', {class: 'why'}, path.flatMap((x, i) => [i ? h('span', {class: 'muted'}, '→') : null, x === id ? h('b', null, c.name) : packageLink(s.byId.get(x))]))),
    !c.direct && !paths.length && h('p', {class: 'muted'}, c.scope === 'build' && c.ecosystem === 'python' ? 'It comes with every new Python environment.' : ['maven', 'gradle'].includes(c.ecosystem) ? (c.scope === 'unknown' ? 'It is in the version catalog, but no build file uses it.' : 'The lockfile lists it, but does not say which package brought it in.') : c.ecosystem === 'go' ? 'go.mod lists it, but does not say which package brought it in.' : ['swift', 'conan'].includes(c.ecosystem) ? 'The lockfile lists it, but does not say which package brought it in.' : usedBy.length ? 'Only packages that nothing asks for use it.' : 'No project file asks for it, and no other package needs it. It may have been installed by hand.'),
    uses.length > 0 && [h('h2', null, `Uses (${uses.length})`), some(uses)], usedBy.length > 0 && [h('h2', null, `Used by (${usedBy.length})`), some(usedBy)]];
  const details = tabs([['summary', 'Summary', h('dl', {class: 'facts'}, fact('Vulnerability', [status(c), found.length > 0 && [' ', h('button', {type: 'button', class: 'link', onclick: () => details.choose('issues', true)}, `See ${count(found.length, 'known issue')}`)], c.reason && h('div', {class: 'muted'}, c.reason)]),
      fact('Latest version', c.latest ? c.update_kind === 'current' ? `${c.latest} (up to date)` : c.latest : h('span', {class: 'muted'}, `Not checked: ${c.latest_reason.toLowerCase()}`)),
      c.support && fact('Fixes until', [supportTag(c), h('div', {class: 'muted'}, `${c.support_name}: ${until(c)}`)]), fact('Deprecated', c.deprecated && h('span', {class: 'error'}, c.deprecated)), fact('Use', useText(c)), fact('Licence', c.licence ? [`${c.licence} (${LICENCE[c.licence_kind].toLowerCase()})`, c.licence_rule && h('div', {class: 'error'}, 'Not allowed by your rules')] : ['Unknown', c.licence_rule && h('div', {class: 'error'}, 'Not allowed by your rules')]),
      fact('Type', ECOSYSTEM[c.ecosystem]), fact('Comes from', c.ecosystem !== 'product' && {registry: c.ecosystem === 'swift' ? 'GitHub' : 'Public registry', private: 'Private source', git: 'Git', url: 'Web address', path: 'Local file', sdk: 'Part of the SDK'}[c.origin]), fact('Asked for as', c.specs && h('span', {class: 'mono'}, c.specs)),
      fact('Confidence', CONFIDENCE[c.confidence]))], found.length > 0 && ['issues', 'Known issues', [h('p', {class: 'muted'}, '"Exploited" shows what attackers are using now, or the chance of it in the next 30 days.'),
      table({key: 'issues', title: 'Known issues', rows: found, sort: 'attack', empty: '', columns: issueColumns(true)})], found.length], ['why', 'Why it is here', h('div', {class: 'sheet'}, why)], ['files', 'Found in', h('ul', {class: 'list'}, c.sources.map(x => h('li', {class: 'mono'}, x.line ? `${x.file}, line ${x.line}` : x.file)))]].filter(Boolean), found.length && (tab ? tab === 'issues' : S.page === 'vulnerabilities') ? 'issues' : tab && tab !== 'issues' ? tab : 'summary');
  openDetails({kind: 'package', id}, how, c.name, detailsHead(c.name, version(c), c.test_in?.length > 0 && [test && h('span', null, `Last test, ${test.to}: `, testLink(test)), button('Test an update', () => askTest(c), todo ? 'main' : '', 'check')], stepsOf(id, details.now)),
    c.summary && h('p', null, c.summary), todo && h('div', {class: 'advice'}, h('b', null, 'What to do'), h('p', null, todo)),
    c.test_in && !c.test_in.length && c.origin === 'registry' && !['docker', 'product'].includes(c.ecosystem) && h('p', {class: 'muted test'}, !['python', 'npm', 'dart', 'maven', 'gradle'].includes(c.ecosystem) ? `StackBOM cannot test updates of ${ECOSYSTEM[c.ecosystem]} packages yet.` : c.ecosystem === 'npm' ? 'Updates cannot be tested for packages that are copied into the project.' : c.ecosystem === 'maven' ? 'Updates cannot be tested for packages in a Maven project (pom.xml), only in a Gradle lockfile, or copied into the project.' : 'Updates of this package cannot be tested.'),
    details.parts);
}

// -- testing an update --------------------------------------------------------------

// With Gradle, only a build shows whether a version fits, so the words must not promise more.
const GRADLE = {fits: ['unknown', 'Exists, not built', 'The new version exists, and StackBOM found where to change it. Whether it fits is only known after building your app.'],
  loads: ['medium', 'Builds, no tests', 'Your app still builds with the new version. No unit tests were found in your project, so whether it works is not known.']};
const isGradle = t => ['maven', 'gradle'].includes(t.ecosystem);
const resultOf = t => isGradle(t) && GRADLE[t.status] || (t.ecosystem === 'dart' && t.status === 'loads' ? [...RESULT.loads.slice(0, 2), 'It can be installed, and your code still fits with it. No tests were found in your project, so whether the app works is not known.'] : RESULT[t.status]);
const lastTest = (c, to) => S.tests.find(t => t.ecosystem === c.ecosystem && t.name === c.name && t.from === c.version && (!to || t.to === to));
const testLink = t => h('button', {type: 'button', class: 'link tag', onclick: () => showTest(t)}, badge(resultOf(t)[0], resultOf(t)[1]));
function askTest(c, last) {
  const newer = ['major', 'minor', 'patch'].includes(c.update_kind) ? c.latest : null, sites = S.state.test_sites[c.ecosystem].join(' and ');
  const to = h('input', {required: true, autocomplete: 'off', spellcheck: 'false', maxlength: 256, value: last?.to || c.fix || newer || '', placeholder: 'For example 2.1.0'});
  const offers = [c.fix && [c.fix, 'fixes known issues'], newer && newer !== c.fix && [newer, 'latest']].filter(Boolean);
  let place = last && c.test_in.includes(last.place) ? last.place : c.test_in[0];
  let run = '';
  const gradle = isGradle(c), hereOnly = gradle || c.ecosystem === 'dart';
  const trusted = h('input', {type: 'checkbox', checked: false}), trust = h('label', {class: 'check', hidden: true}, trusted, 'I trust this project and its packages'), dockerText = h('span', null, 'Checking whether Docker is running…');
  const option = (value, title, text) => h('label', {class: 'check'}, h('input', {type: 'radio', name: 'run', value, checked: value === run, disabled: value === 'docker', onchange: () => { run = value; trust.hidden = run !== 'here'; }}), h('span', null, h('b', null, title), h('small', null, text)));
  api('docker').then(r => { dockerText.textContent = r.problem || 'The safer choice: it runs in a container that cannot see your files, and is offline during the tests.'; const choice = $('dialog').querySelector('input[value=docker]'); if (choice) choice.disabled = !!r.problem; }).catch(error => { dockerText.textContent = error.message; });
  ask(formOf(`Test an update of ${c.name}?`, [
    h('p', null, gradle ? 'StackBOM looks up the new version and finds where to change it. To know whether your app still works with it, choose to build it too. That can take several minutes.' : 'StackBOM checks whether the new version can be installed and fits with your other packages. This can take a few minutes for a large project.'),
    h('label', null, `New version (you have ${version(c)})`, to),
    offers.length > 1 && h('div', {class: 'row'}, offers.map(([v, why]) => h('button', {type: 'button', class: 'btn', onclick: () => { to.value = v; }}, `${v}, ${why}`))),
    c.test_in.length > 1 && h('label', null, 'Where', pick(place, c.test_in.map(p => [p, placeName(p)]), v => { place = v; }, 'Where')),
    h('fieldset', null, h('legend', null, 'What to check'), gradle ? option('', 'Only whether the version exists', 'Nothing of your project is run.') : option('', 'Only whether it fits', 'Nothing that is downloaded is run.'),
      !hereOnly && option('docker', 'Also run my project\'s tests, in Docker', dockerText), option('here', gradle ? 'Also build it and run its unit tests, on this computer' : 'Also run my project\'s tests, on this computer', 'Runs code of your project and its packages with your own rights. Only for projects you trust.'), trust),
    h('ul', {class: 'points'}, h('li', null, 'Your project is not changed.'),
      h('li', null, 'Copies are made in a temporary folder and deleted afterwards. Files that may hold passwords, such as .env, are not copied.'),
      h('li', null, `It contacts ${sites}, and sends the names and versions of your public packages.${c.ecosystem === 'dart' ? ' New versions are kept in the cache that Flutter uses for all your projects. Its tests can only run on this computer, because there is no official Docker image with Flutter.' : gradle ? ' A build uses your own Gradle, Java and Android SDK, and keeps what it downloads in Gradle\'s own folder, as always. It can also contact the other sources in your build files. It cannot run in Docker, because there is no official image with the Android tools.' : (c.ecosystem === 'npm' ? ' If your project uses Yarn or pnpm, that program is fetched from there too.' : '') + ' With Docker, it can also download an image from Docker Hub.'}`))],
    'Start test', async () => { if (run === 'here' && !trusted.checked) throw new Error('Tick the box first, to confirm that you trust this project.'); await api(`projects/${S.project}/tests`, 'POST', {ecosystem: c.ecosystem, name: c.name, current: c.version, target: to.value, place, run}); closeDetails(); return follow('test', S.project); }));
}
function showTest(t, how) {
  const [tone, title, text] = resultOf(t), c = S.scan?.components.find(x => x.ecosystem === t.ecosystem && x.name === t.name && x.version === t.from), older = x => x.from && x.from.localeCompare(x.to, undefined, {numeric: true}) > 0;
  openDetails({kind: 'test', id: t.id}, how, t.name, detailsHead(t.name, `${t.from || '?'} → ${t.to}`), h('div', {class: `advice ${tone}`}, h('b', null, title), h('p', null, text)),
    t.reasons.length > 0 && [h('h2', null, 'Why'), h('ul', {class: 'list'}, t.reasons.map(r => h('li', null, r)))],
    t.after && t.before && [h('h2', null, t.ecosystem === 'dart' && t.status === 'loads' ? 'Code files checked' : isGradle(t) && t.status === 'loads' ? 'Builds' : t.status === 'loads' || t.broken.some(b => b.name.startsWith('Load ')) ? 'Packages loaded' : 'Your tests'), h('table', null, h('thead', null, h('tr', null, ['', 'Passed', 'Failed', 'Skipped'].map(x => h('th', {scope: 'col'}, h('span', null, x))))),
      h('tbody', null, [['Today', t.before], ['With the update', t.after]].map(([name, n]) => h('tr', null, h('td', null, name), h('td', null, n.passed), h('td', null, n.failed), h('td', null, n.skipped)))))],
    t.broken?.length > 0 && [h('h2', null, `Fails with the update (${t.broken.length})`), h('ul', {class: 'list'}, t.broken.map(x => h('li', null, h('b', null, x.name), h('div', {class: 'muted mono'}, x.message))))],
    t.output?.trim() && h('details', null, h('summary', null, 'Last part of the output'), h('pre', null, t.output)),
    t.changes.length > 0 && [h('h2', null, `Changes with it (${t.changes.length})`), h('ul', {class: 'list'}, t.changes.map(x => h('li', null, h('b', null, x.name), ' ', h('span', {class: 'mono'}, x.from ? `${x.from} → ${x.to}` : x.to), ' ', !x.from ? h('span', {class: 'chip'}, 'new') : older(x) && h('span', {class: 'chip'}, 'older version'), x.why && h('div', {class: 'muted'}, x.why))))],
    t.notes.length > 0 && [h('h2', null, 'Good to know'), h('ul', {class: 'list'}, t.notes.map(n => h('li', null, n)))],
    t.left_out.length > 0 && [h('h2', null, `Left out of the test (${t.left_out.length})`), h('ul', {class: 'list'}, t.left_out.map(x => h('li', null, h('b', null, x.name), h('div', {class: 'muted'}, x.reason))))],
    !isGradle(t) && ['fits', 'moves'].includes(t.status) && h('p', {class: 'test'}, 'This does not show whether your app still works. Test again and choose to run your project\'s tests as well.'),
    t.status === 'passes' && h('p', {class: 'test'}, 'Tests only show what they check. Look at the parts of your app that they do not cover.'),
    ['fits', 'moves', 'loads', 'passes'].includes(t.status) && updateSteps(t),
    h('p', {class: 'muted test'}, `Tested ${when(t.finished)}${t.ran ? (t.ran === 'docker' ? ' in Docker' : ' on this computer') : ''}${t.place ? ` in ${t.place}` : ''}${t.compared ? `, against ${count(t.compared, 'package')}` : ''}, in ${t.seconds} s.`),
    c && h('div', {class: 'row test'}, c.test_in?.length > 0 && button('Test again', () => askTest(c, t)), button('Package details', () => showPackage(c.id))));
}

// -- making an update ---------------------------------------------------------------

const code = text => h('pre', null, text);
const copyButton = text => button('Copy', async () => { try { await navigator.clipboard.writeText(text); } catch { throw new Error('Your browser did not allow copying. Select the text instead.'); } toast('Copied.'); });
const changeLines = edits => edits.map(e => [h('p', null, 'In ', h('span', {class: 'mono'}, e.file), `, line ${e.line}:`), h('dl', {class: 'facts swap'}, h('dt', null, 'Now'), h('dd', {class: 'mono'}, e.old), h('dt', null, 'New'), h('dd', {class: 'mono'}, h('b', null, e.new)))]);
function updateSteps(t) {
  const box = h('div', null, h('h2', null, 'How to update'), h('p', {class: 'muted'}, 'Reading your project files…'));
  api(`projects/${S.project}/tests/${t.id}/steps`).then(g => {
    const mine = S.updates.find(u => u.trial === t.id && u.can_undo), byTool = g.tool === 'npm';
    if (g.done) return fill(box, h('h2', null, 'How to update'), h('p', null, `Your project already has ${t.name} ${t.to}.`), mine && [h('p', {class: 'muted'}, `StackBOM installed it ${when(mine.finished)}. ${isGradle(t) ? 'Build your app again' : 'Restart your app'} to use it.`), h('div', {class: 'row test'}, button('Undo this update', () => askUndo(mine)))]);
    const command = [`cd ${/^[\w.:\\/-]+$/.test(g.folder) ? g.folder : `'${g.folder.replaceAll("'", g.folder.includes('\\') ? "''" : "'\\''")}'`}`, ...g.commands].join('\n');
    const own = !byTool && g.edits.length > 0;
    fill(box, h('h2', null, 'How to update'), g.install && h('div', {class: 'row'}, button('Install this update', () => askInstall(t, g), 'main', 'down')),
      g.install && h('p', {class: 'muted test'}, 'StackBOM shows what will change and asks first. Or do it yourself:'),
      g.commands.length > 0 && h('ol', {class: 'steps'}, own && h('li', null, h('b', null, g.edits.length === 1 ? 'Change this line' : 'Change these lines'), changeLines(g.edits)),
        h('li', null, h('div', {class: 'row between'}, h('b', null, 'Run this in a terminal'), copyButton(command)), code(command)),
        h('li', null, h('b', null, isGradle(t) ? 'Start your app' : 'Restart your app'), ', check that it works, and select Scan now.')),
      g.notes.length > 0 && h('ul', {class: 'points'}, g.notes.map(n => h('li', null, n))), g.problem && h('p', {class: 'muted test'}, g.problem));
  }).catch(error => fill(box, h('h2', null, 'How to update'), h('p', {class: 'error'}, error.message)));
  return box;
}
function askInstall(t, g) {
  ask(formOf(`Install ${t.name} ${t.to}?`, [h('p', null, h('b', null, 'This changes your project. '), h('span', {class: 'mono'}, g.folder)),
    h('div', null, h('p', null, 'Packages that change:'), h('ul', {class: 'points'}, g.packages.map(p => h('li', null, h('b', null, p.name), ' ', h('span', {class: 'mono'}, p.from ? `${p.from} → ${p.to}` : `${p.to} (new)`))))),
    h('div', null, g.edits.length ? changeLines(g.edits) : h('p', null, 'No version number in your project files has to change.'), !['pip', 'Gradle'].includes(g.tool) && h('p', null, `${g.tool} also updates the lockfile.`)),
    h('ul', {class: 'points'}, !isGradle(t) && h('li', null, 'Close your app first, if it is running.'), h('li', null, 'StackBOM saves the old versions before it changes anything. If something fails, or you stop it, everything is put back.'),
      h('li', null, 'You can undo it later, on the Update tests page.'),
      isGradle(t) ? h('li', null, 'Only the version in your build files changes. Gradle fetches the package when you build your app again, or select Sync Now in Android Studio.') : t.ecosystem === 'dart' ? h('li', null, 'It runs pub, the package tool of Flutter and Dart. Build your app again afterwards.') : t.ecosystem === 'npm' ? h('li', null, `${g.tool} can run the installation scripts of packages and of your project on this computer, as it always does. Only do this for projects you trust.`) : g.tool !== 'pip' ? h('li', null, `It runs ${g.tool} for the lockfile and pip for the packages, on this computer. Only do this for projects you trust.`) : h('li', null, 'It runs pip from the project\'s own virtual environment on this computer. Only do this for projects you trust.'),
      t.ran === 'docker' && h('li', null, 'You tested it in Docker, on Linux. Check your app after installing it on this computer.'))],
    'Install', async () => { await api(`projects/${S.project}/tests/${t.id}/install`, 'POST', {seen: g.id}); closeDetails(); return follow('update', S.project); }));
}
function askUndo(u) {
  ask(formOf(`Undo the update of ${u.name}?`, [h('p', null, 'These go back to the versions from before the update:'),
    h('ul', {class: 'points'}, [{name: u.name, from: u.from, to: u.to}, ...u.changes].map(c => h('li', null, h('b', null, c.name), ' ', h('span', {class: 'mono'}, c.from ? `${c.to} → ${c.from}` : `${c.to} → removed`)))),
    u.edits.length > 0 && h('p', null, `The version in ${[...new Set(u.edits.map(e => e.file))].join(', ')} goes back too.`), h('p', {class: 'muted'}, isGradle(u) ? 'Build your app again afterwards.' : 'Close your app first, if it is running.')],
    'Undo', async () => { await api(`projects/${S.project}/updates/${u.id}/undo`, 'POST'); closeDetails(); return follow('update', S.project); }));
}
const UPDATE = {installed: ['clear', 'Installed'], undone: ['unknown', 'Undone'], stuck: ['critical', 'Not finished'], preparing: ['medium', 'Busy'], running: ['medium', 'Busy'], undoing: ['medium', 'Busy']};
function updatesPanel() {
  if (!S.updates.length) return null;
  return panel('Installed by StackBOM', S.updates.length, h('div', {class: 'scroll'}, h('table', null, h('thead', null, h('tr', null, ['Package', 'From', 'To', 'State', 'When', ''].map(x => h('th', {scope: 'col'}, h('span', null, x))))),
    h('tbody', null, S.updates.slice(0, 20).map(u => h('tr', null, h('td', {class: 'wide'}, h('b', null, u.name), u.changes.length > 0 && h('small', null, `and ${count(u.changes.length, 'other package')}`)), h('td', {class: 'ver'}, u.from), h('td', {class: 'ver'}, u.to),
      h('td', null, badge(...UPDATE[u.state]), u.state === 'stuck' && h('small', null, 'It stopped halfway. Undo it to put everything back.')), h('td', {class: 'one'}, when(u.finished)),
      h('td', null, u.can_undo && button('Undo this update', () => askUndo(u)))))))));
}

// -- windows ------------------------------------------------------------------------

function ask(content) {
  const box = $('dialog'); S.watch = null; box.replaceChildren(content); if (!box.open) box.showModal();
}
const closeDialog = () => $('dialog').close();
$('dialog').addEventListener('close', () => { if (!$('dialog').open) S.watch = null; });
const formOf = (title, body, confirm, action, kind = 'main') => {
  const error = h('p', {class: 'error', role: 'alert'}, ''), go = h('button', {class: `btn ${kind}`}, confirm);
  return h('form', {onsubmit: async e => { e.preventDefault(); go.disabled = true; error.textContent = ''; try { if (await action() !== 'stay') closeDialog(); } catch (x) { error.textContent = x.message; } go.disabled = false; }},
    h('h1', null, title), body, error, h('div', {class: 'row end'}, h('button', {type: 'button', class: 'btn', onclick: closeDialog}, 'Cancel'), go));
};
function askOnline() {
  ask(formOf(newSites().length ? 'Turn on the new checks?' : 'Turn on online checks?', [h('p', null, 'During a scan, StackBOM will contact these sites. It sends only the names and versions of public packages, and numbers of known issues: never file paths, project names, code or private packages.'), h('div', {class: 'scroll'}, sitesTable())],
    S.project ? 'Turn on and scan' : 'Turn on', async () => { await api('settings', 'PUT', {online: true}); if (S.project) return scanNow(); else { await refresh(); toast('Online checks are on. They run with the next scan.'); } }));
}
function addProject() {
  const folder = h('input', {id: 'folder', required: true, autocomplete: 'off', placeholder: 'Full path of the project folder', oninput: () => { latest++; }}), list = h('div', {class: 'folders'});
  let latest = 0;  // typing, or a newer click, makes an answer that is still on its way out of date
  const show = async path => {
    const mine = ++latest;
    try {
      const r = await api(`folders?path=${encodeURIComponent(path)}`);
      if (mine === latest && r.path) folder.value = r.path;
      list.replaceChildren(...(r.parent !== null ? [h('button', {type: 'button', onclick: () => show(r.parent)}, icon('up'), 'Up one level')] : []),
        ...r.folders.map(f => h('button', {type: 'button', onclick: () => show(f.path)}, icon('folder'), f.name, f.project && h('span', {class: 'chip'}, 'project files'))), ...(r.folders.length ? [] : [h('p', {class: 'empty'}, 'No folders inside.')]));
      list.scrollTop = 0;
    } catch (error) { toast(error.message); }
  };
  ask(formOf('Add a project', [h('label', null, 'Project folder', folder), list, h('p', {class: 'muted'}, 'StackBOM only reads the folder. It never runs or changes anything in it.')], 'Add and scan', async () => {
    const r = await api('projects', 'POST', {folder: folder.value}); return follow('scan', r.id, () => { location.hash = `#/p/${r.id}/overview`; }); }));
  const last = S.state.projects.at(-1)?.folder, start = last ? last.replace(/[\\/][^\\/]+[\\/]?$/, '') : '';
  show(/^[A-Za-z]:$/.test(start) ? start + '\\' : start);
}
function removeProject(p) {
  ask(formOf(`Remove ${p.name}?`, h('p', null, 'This deletes its saved scans from StackBOM. The project folder itself is not touched. Updates that StackBOM installed there stay, and can no longer be undone.'), 'Remove', async () => { await api(`projects/${p.id}`, 'DELETE'); await refresh(); toast(`${p.name} was removed.`); }, 'danger'));
}
async function scanNow(_, project = S.project) { await api(`projects/${project}/scan`, 'POST'); return follow('scan', project); }

// -- frame ----------------------------------------------------------------------------

const current = () => S.state.projects.find(p => p.id === S.project);
const MENU = [['Project', [['overview', 'Overview', 'home'], ['packages', 'Packages', 'box'], ['tree', 'Dependency tree', 'tree']]],
  ['Security', [['vulnerabilities', 'Vulnerabilities', 'shield'], ['licences', 'Licences', 'paper']]],
  ['Maintenance', [['updates', 'Updates', 'up'], ['support', 'End-of-Life', 'date'], ['tests', 'Update tests', 'check']]],
  ['Reports', [['history', 'Scan history', 'clock'], ['export', 'Export', 'down']]]];
const NAV = MENU.flatMap(([, pages]) => pages);
const smallMenu = () => document.documentElement.hasAttribute('data-small-menu');

const pageTitle = () => NAV.find(x => x[0] === S.page)?.[1] || {settings: 'Settings', search: 'Search all projects', compare: 'What changed'}[S.page] || 'All projects';

function drawFrame() {
  const item = (href, label, iconName, active, n, bad) => h('a', {href, 'aria-current': active ? 'page' : null, title: smallMenu() ? label : null}, icon(iconName), h('span', {class: 't'}, label), n ? h('span', {class: `count ${bad ? 'bad' : ''}`}, n.toLocaleString()) : null);
  const p = current(), c = S.scan?.counts, n = c && {packages: c.components, ...(S.scan.online ? {vulnerabilities: c.affected, updates: c.outdated} : {})};
  const choice = p && pick(p.id, S.state.projects.map(x => [x.id, x.name]), id => { location.hash = `#/p/${id}/${S.page === 'compare' ? 'history' : S.page}`; }, 'Project');
  fill($('nav'), item('#/projects', 'All projects', 'grid', S.page === 'projects'), item('#/search', 'Search all projects', 'find', S.page === 'search'),
    p && MENU.map(([title, pages], i) => [h('h2', null, title), i === 0 && choice, pages.map(([page, label, x]) => item(link(page), label, x, S.page === page || page === 'history' && S.page === 'compare', n?.[page], page === 'vulnerabilities'))]),
    h('h2', null, 'StackBOM'), item('#/settings', 'Settings', 'gear', S.page === 'settings'));
  const title = pageTitle();
  document.title = `${S.detail ? `${S.detail.name} · ` : ''}${title}${p ? ` · ${p.name}` : ''} · StackBOM`;
  fill($('crumb'), p && [h('a', {href: link('overview')}, p.name), h('span', null, '/')], S.detail ? [h('a', {href: location.hash}, title), h('span', null, '/'), S.detail.name] : title);
  $('quick').hidden = S.page === 'search';
  fill($('tools'), h('a', {class: 'pill online', href: '#/settings'}, h('i', {class: `dot ${S.state.settings.online ? 'on' : ''}`}), `Online checks ${S.state.settings.online ? 'on' : 'off'}`),
    p && h('button', {type: 'button', class: 'btn main', disabled: S.state.jobs[p.id]?.state === 'running', onclick: attempt(scanNow)}, icon('scan'), 'Scan now'));
}
function drawFold() {
  const text = smallMenu() ? 'Show the full menu' : 'Make the menu small';
  fill($('fold'), icon('menu')); $('fold').title = text; $('fold').setAttribute('aria-label', text);
}
const dismissed = new Set();
// -- progress: a window with the steps, and a strip above the page for when that window is closed ----

const jobsOf = kind => S.state[{scan: 'jobs', test: 'tests', update: 'updates'}[kind]];
const projectName = id => S.state.projects.find(p => p.id === +id)?.name || 'Project';
const workTitle = (kind, id, j) => kind === 'scan' ? `Scanning ${projectName(id)}` : kind === 'test' ? `Testing ${j.name} ${j.target}` : j.action === 'undo' ? `Undoing the update of ${j.name}` : `Installing ${j.name} ${j.target}`;
const amount = j => j.total ? ` (${j.done.toLocaleString()} of ${j.total.toLocaleString()})` : '';
const canStop = (kind, j) => j.state === 'running' && (kind === 'test' || kind === 'update' && j.action === 'install');
const stopWork = (kind, id) => api(`projects/${id}/${kind}s/running`, 'DELETE');
const lasted = seconds => seconds < 1 ? '' : seconds < 60 ? `${Math.floor(seconds)} s` : `${Math.floor(seconds / 60)} min ${Math.floor(seconds % 60)} s`;
const finishedTests = new Map();  // tests that ended while their window was closed: project -> test
function openTest(project, test) {
  finishedTests.delete(+project);
  const found = +project === S.project && S.tests.find(t => t.id === test);
  if (found) { drawProgress(); return showTest(found); }
  S.wantedTest = test; location.hash = `#/p/${project}/tests`;
}

function drawProgress() {
  const strips = [];
  for (const kind of ['scan', 'test', 'update']) for (const [id, j] of Object.entries(jobsOf(kind))) {
    const what = kind === 'scan' ? projectName(id) : `${projectName(id)}: ${workTitle(kind, id, j)}`;
    if (j.state === 'running') strips.push(h('div', {class: 'strip'}, h('span', null, `${what}${kind === 'scan' ? ':' : '.'} ${j.stage}${amount(j)}…`), h('progress', {'aria-label': what, ...(j.total ? {max: j.total, value: j.done} : {})}),
      button('Show steps', () => watch(kind, +id)), canStop(kind, j) && button('Stop', () => stopWork(kind, id))));
    else if (j.state === 'failed' && !dismissed.has(j.error)) strips.push(h('div', {class: 'strip bad'}, h('span', null, `${what}: ${j.error}`), button('Dismiss', () => { dismissed.add(j.error); drawProgress(); })));
  }
  for (const [id, t] of finishedTests) if (S.state.projects.some(p => p.id === id)) strips.push(h('div', {class: 'strip'}, h('span', null, `${projectName(id)}: the test of ${t.name} ${t.target} is finished.`), button('See the result', () => openTest(id, t.test), 'main'), button('Dismiss', () => { finishedTests.delete(id); drawProgress(); })));
  fill($('progress'), strips);
}

// What was done, what is busy, and where it went wrong. Only what really happened is listed, because the steps differ per project.
function stepList(j, again) {
  const steps = j.steps || [], undo = steps.findIndex(s => s.text === 'Putting everything back'), last = undo > 0 ? undo - 1 : steps.length - 1;
  const mark = {ok: ['check', 'Done'], now: [null, 'Busy'], bad: ['close', 'Failed'], stopped: ['close', 'Stopped'], back: ['back', 'Put back']};
  const line = (state, text, seconds) => h('li', {class: state}, h('span', {class: 'mark'}, mark[state][0] ? icon(mark[state][0]) : h('i', {class: 'spin'})), h('span', {class: 'hide'}, `${mark[state][1]}: `), h('span', {class: 'what'}, text), h('span', {class: 'muted'}, lasted(seconds)));
  const now = Date.now() / 1000;
  const lines = steps.map((s, i) => {
    const running = j.state === 'running' && i === steps.length - 1, bad = i === last && {failed: 'bad', cancelled: 'stopped'}[j.state] || (undo > 0 && i === last ? 'bad' : null);
    return line(running ? 'now' : bad || (undo > 0 && i >= undo ? 'back' : 'ok'), s.text, (steps[i + 1]?.at || j.ended || now) - s.at);
  });
  if (again) lines.push(line({running: 'now', failed: 'bad'}[again.state] || 'ok', `Scanning the project again${again.state === 'running' && again.steps?.length ? `: ${again.stage[0].toLowerCase()}${again.stage.slice(1)}` : ''}`, (again.ended || now) - again.started));
  return lines;
}

function watch(kind, id) {
  const part = (tag, props) => h(tag, props), w = {kind, id, title: part('h1', {id: 'work-title'}), stage: part('p', {role: 'status'}), bar: part('progress', {'aria-labelledby': 'work-title'}), amount: part('p', {class: 'muted'}), steps: part('ol', {class: 'work-steps'}), result: part('div', {class: 'work-result', role: 'status'}), extra: part('span', {class: 'row'})};
  w.stop = button('Stop', async () => { w.stopping = true; drawWatch(); await stopWork(kind, id); }, 'danger');
  w.hide = button('Continue in the background', closeDialog);
  ask(h('div', {class: 'work'}, w.title, h('p', {class: 'muted'}, kind === 'scan' ? S.state.projects.find(p => p.id === id)?.folder : projectName(id)), h('div', {class: 'work-now'}, w.stage, w.bar, w.amount), w.steps, w.result, h('div', {class: 'row end'}, w.stop, w.hide, w.extra)));
  S.watch = w; w.hide.focus(); drawWatch();
}
function drawWatch() {
  const w = S.watch, j = w && jobsOf(w.kind)[w.id];
  if (!w || w.over) return;
  if (!j) return closeDialog();
  const again = w.kind === 'update' && j.state === 'done' ? S.state.jobs[w.id] : null, busy = j.state === 'running' ? j : again?.state === 'running' ? again : null;
  const say = (element, text) => { if (element.textContent !== text) element.textContent = text; };  // so a screen reader only hears what is new
  say(w.title, workTitle(w.kind, w.id, j));
  fill(w.steps, stepList(j, again)); w.steps.scrollTop = w.steps.scrollHeight;
  w.stop.hidden = !canStop(w.kind, j); w.stop.disabled = !!w.stopping; w.stop.textContent = w.stopping ? 'Stopping…' : 'Stop';
  if (busy) {
    say(w.stage, w.stopping ? 'Stopping…' : `${busy.stage}…`); say(w.amount, busy.total ? `${busy.done.toLocaleString()} of ${busy.total.toLocaleString()}` : ' ');
    if (busy.total) { w.bar.max = busy.total; w.bar.value = busy.done; } else w.bar.removeAttribute('value');
    return;
  }
  w.over = true; w.stage.parentNode.hidden = true;
  const [tone, text, main] = outcomeOf(w.kind, w.id, j);
  w.result.className = `work-result advice ${tone}`; fill(w.result, text);
  w.hide.textContent = 'Close';
  if (main) { fill(w.extra, main); main.focus(); } else w.hide.focus();
}
function outcomeOf(kind, id, j) {
  if (j.state === 'failed') { dismissed.add(j.error); drawProgress(); return ['critical', [h('b', null, kind === 'scan' ? 'The scan failed' : kind === 'test' ? 'The test could not be finished' : j.action === 'undo' ? 'Not undone' : 'Not installed'), h('p', null, j.error)]]; }
  if (j.state === 'cancelled') return ['unknown', [h('b', null, 'Stopped'), h('p', null, kind === 'test' ? 'The test was stopped. Your project was not changed.' : 'The installation was stopped, and everything was put back.')]];
  if (kind === 'update') return ['clear', [h('b', null, j.action === 'undo' ? 'Undone' : 'Installed'), h('p', null, updateText(j))]];
  if (kind === 'test') {
    const t = id === S.project && S.tests.find(x => x.id === j.test), [tone, title, text] = t ? resultOf(t) : ['unknown', 'Finished', 'Open the result to see whether the update fits.'];
    return [tone, [h('b', null, title), h('p', null, text), t?.reasons[0] && h('p', null, t.reasons[0])], button('See the result', () => { closeDialog(); openTest(id, j.test); }, 'main')];
  }
  const scan = S.state.projects.find(p => p.id === id)?.scan, c = scan?.counts;
  return [c && (!scan.online || c.affected || c.unchecked) ? 'medium' : 'clear', [h('b', null, 'Scan finished'), c && h('p', null, `${count(c.components, 'package')} found. ${scan.online ? `${c.affected ? `${c.affected.toLocaleString()} ${c.affected === 1 ? 'has' : 'have'} known vulnerabilities.` : 'No known vulnerabilities in the ones that could be checked.'}${c.unchecked ? ` ${count(c.unchecked, 'package')} could not be checked.` : ''}` : 'Vulnerabilities were not checked, because online checks are off.'}`)],
    id !== S.project && button('See the results', () => { closeDialog(); location.hash = `#/p/${id}/overview`; }, 'main')];
}
const began = new Set();  // work that this page started, so that it is noticed even if it ends at once
async function follow(kind, id, then) {
  began.add(`${kind} ${id}`); if (kind === 'test') finishedTests.delete(id);
  S.watch = {kind, id, over: true};  // the window is about to open, so no message is needed as well
  await refresh();
  if (then) then();
  if (jobsOf(kind)[id]) watch(kind, id);
  return 'stay';
}

function drawPage(keepPlace) {
  const main = $('main'), top = main.scrollTop, p = current(), needsScan = !['projects', 'settings', 'search'].includes(S.page);
  let content;
  if (needsScan && !p) content = [h('p', {class: 'empty'}, 'This project no longer exists.')];
  else if (needsScan && !S.scan) content = [heading(p.name, p.folder), h('section', {class: 'panel'}, h('p', {class: 'empty'}, S.state.jobs[p.id]?.state === 'running' ? 'Scanning. Results appear here when it finishes.' : 'Not scanned yet. Select "Scan now".'))];
  else {
    const old = needsScan && S.page !== 'compare' && S.scan.id !== S.scans[0]?.id;
    content = [old && h('div', {class: 'notice'}, h('p', null, h('b', null, 'You are looking at an older scan '), `from ${when(S.scan.finished)}.`), button('Show the latest', async () => { S.scan = null; await loadProject(); draw(); }, 'main')), ...PAGES[S.page]()];
  }
  fill(main, content); main.scrollTop = keepPlace ? top : 0;
}
function draw(keepPlace) { drawFrame(); drawProgress(); drawPage(keepPlace); }

async function loadProject() {
  if (!current()) { S.scan = null; S.scans = []; S.tests = []; S.updates = []; S.changes = null; return; }
  S.updates = await api(`projects/${S.project}/updates`);
  S.tests = await api(`projects/${S.project}/tests`);
  S.scans = await api(`projects/${S.project}/scans`);
  if (S.scan?.project_id !== S.project) S.scan = S.scans.length ? indexScan(await api(`scans/${S.scans[0].id}`)) : null;
  S.changes = S.scans.length > 1 ? await api(`compare/${S.scans[1].id}/${S.scans[0].id}`) : null;
}
const told = new Set(), updateKey = u => `${u.action} ${u.update}`;
const updateText = u => {
  const next = isGradle(u) || u.ecosystem === 'dart' ? 'Build your app again' : 'Restart your app';
  return u.action === 'undo' ? `${u.name} is back at ${u.target}. ${next}.` : `${u.name} ${u.target} is ${isGradle(u) ? 'in your build files' : 'installed'}. ${next} to use it.`;
};
let timer;
async function refresh() {
  clearTimeout(timer);
  const before = S.state?.jobs || {}, testsBefore = S.state?.tests || {}, updatesBefore = S.state?.updates || {};
  S.state = await api('state');
  const ended = (kind, old) => Object.entries(jobsOf(kind)).filter(([id, j]) => { const mine = began.has(`${kind} ${id}`); if (j.state === 'running') return false; began.delete(`${kind} ${id}`); return mine || old[id]?.state === 'running'; });
  const watched = (kind, id) => S.watch?.id === +id && (S.watch.kind === kind || kind === 'scan' && S.watch.kind === 'update');
  const finished = ended('scan', before);
  if (finished.some(([id, j]) => +id === S.project && j.state === 'done')) { S.scan = null; closeDetails(); await loadProject(); const u = S.state.updates[S.project], text = u?.state === 'done' && !told.has(updateKey(u)) && told.add(updateKey(u)) ? updateText(u) : 'Scan finished.'; if (!watched('scan', S.project)) toast(text); }
  const tested = ended('test', testsBefore);
  for (const [id, t] of tested) {
    if (t.state === 'done' && +id === S.project) S.tests = await api(`projects/${id}/tests`);
    if (watched('test', id)) continue;
    if (t.state === 'cancelled') toast('The test was stopped.'); else if (t.state === 'done') finishedTests.set(+id, t);
  }
  const updated = ended('update', updatesBefore);
  for (const [id, u] of updated) {
    if (+id === S.project) S.updates = await api(`projects/${id}/updates`);
    if (watched('update', id)) continue;
    if (u.state === 'cancelled') toast('The installation was stopped, and everything was put back.');
    else if (u.state === 'done') toast(updateText(u));
  }
  if (!S.state.projects.some(p => p.id === S.project)) S.scan = null;
  const running = [...Object.values(S.state.jobs), ...Object.values(S.state.tests), ...Object.values(S.state.updates)].some(j => j.state === 'running');
  if (finished.length || tested.length || updated.length || !Object.keys(before).length || !running) draw(true); else { drawFrame(); drawProgress(); if (!S.scan) drawPage(true); }
  drawWatch();
  if (running) timer = setTimeout(() => refresh().catch(lost), 700);
}
function lost(error) {
  if (S.watch && !S.watch.over) { const w = S.watch; w.over = true; w.stage.parentNode.hidden = true; w.stop.hidden = true; w.hide.textContent = 'Close'; w.result.className = 'work-result advice critical'; fill(w.result, error.message); }
  $('progress').replaceChildren(h('div', {class: 'strip bad'}, h('span', null, error.message), h('button', {type: 'button', class: 'btn', onclick: () => location.reload()}, 'Reload')));
}

async function route() {
  const [, page, id, sub, older, newer] = location.hash.match(/^#\/(p|projects|settings|search)(?:\/(\d+)\/(\w+)(?:\/(\d+)\/(\d+))?)?$/) || [null, 'projects'];
  S.hash = location.hash; hideDetails(); $('side').classList.remove('open');
  S.page = page === 'p' ? (NAV.some(x => x[0] === sub) || sub === 'compare' && newer ? sub : 'overview') : page;
  S.project = page === 'p' ? +id : page === 'projects' || page === 'search' ? null : S.project;
  if (!S.state) await refresh();
  if (S.project && S.scan?.project_id !== S.project) { S.scan = null; S.ui = {}; S.open.clear(); }
  if (S.project && !S.scan) await loadProject();
  if (S.page === 'compare') S.compared = await api(`compare/${older}/${newer}`).catch(() => null);
  draw();
  const wanted = S.wanted, test = S.tests.find(t => t.id === S.wantedTest); S.wanted = S.wantedTest = null;
  if (wanted && S.scan?.byId.has(wanted)) showPackage(wanted); else if (test) showTest(test); else if (history.state?.details) showFromHistory();
}
addEventListener('hashchange', () => route().catch(lost));
addEventListener('popstate', () => { if (location.hash === S.hash) showFromHistory(); });  // another page: route() does it
// A link to the page that is already underneath closes the details.
addEventListener('click', e => { const a = e.target.closest?.('a[href^="#/"]'); if (a && S.detail && a.getAttribute('href') === location.hash) { e.preventDefault(); $('side').classList.remove('open'); closeDetails(); } });
addEventListener('keydown', e => { if (e.key === 'Escape' && !$('dialog').open && !$('details').hidden) closeDetails(); });
$('menu').append(icon('menu')); drawFold();
$('menu').addEventListener('click', () => $('side').classList.toggle('open'));
for (const id of ['main', 'details']) $(id).addEventListener('click', () => $('side').classList.remove('open'));
$('fold').addEventListener('click', () => { localStorage.setItem('menu', document.documentElement.toggleAttribute('data-small-menu') ? 'small' : 'full'); drawFold(); drawFrame(); });
$('quick').addEventListener('submit', attempt(async e => {
  e.preventDefault();
  const box = $('quick').querySelector('input'); await find(box.value); box.value = ''; location.hash = '#/search';
}));
$('dialog').addEventListener('click', e => { if (e.target === $('dialog')) closeDialog(); });
route().catch(lost);

/* Stock Ledger front-end (Alpine.js, no build step). */

const BURN_WARN_PCT = 5;        // warn when a closed challan loses more than this %
const AGING_WARN_DAYS = 180;    // amber after this many days with vendor
const AGING_DANGER_DAYS = 300;  // red: close to the 1-year GST deemed-supply limit

// Colour marks the kind of entry: gradient icon (tile), soft badge, save button.
const ICON_IN = 'M12 3v11m0 0l-4-4m4 4l4-4M4 15v3a2 2 0 002 2h12a2 2 0 002-2v-3';
const ICON_OUT = 'M12 14V3m0 0L8 7m4-4l4 4M4 15v3a2 2 0 002 2h12a2 2 0 002-2v-3';
const TYPES = {
  PURCHASE:   { label: 'Purchase In',   route: 'purchase',   hint: 'Bought from a party', icon: ICON_IN,  badge: 'bg-emerald-50 text-emerald-700 ring-emerald-600/20', btn: 'bg-emerald-600 hover:bg-emerald-500 shadow-glow', tile: 'bg-gradient-to-b from-emerald-400 to-emerald-600' },
  LABOUR_OUT: { label: 'Labour Out',    route: 'labour-out', hint: 'Sent to a vendor',    icon: ICON_OUT, badge: 'bg-amber-50 text-amber-700 ring-amber-600/25',       btn: 'bg-orange-600 hover:bg-orange-500 shadow-glow',     tile: 'bg-gradient-to-b from-amber-400 to-orange-500' },
  LABOUR_IN:  { label: 'Labour In',     route: 'labour-in',  hint: 'Back from a vendor',  icon: ICON_IN,  badge: 'bg-blue-50 text-blue-700 ring-blue-600/20',          btn: 'bg-blue-600 hover:bg-blue-500 shadow-glow',       tile: 'bg-gradient-to-b from-sky-400 to-blue-600' },
  SALE:       { label: 'Sale Out',      route: 'sale',       hint: 'Sold to a party',     icon: ICON_OUT, badge: 'bg-rose-50 text-rose-700 ring-rose-600/20',          btn: 'bg-rose-600 hover:bg-rose-500 shadow-glow',       tile: 'bg-gradient-to-b from-rose-400 to-rose-600' },
  OPENING:    { label: 'Opening Stock', route: 'opening',    hint: 'Stock on day one',    icon: ICON_IN,  badge: 'bg-zinc-50 text-zinc-600 ring-zinc-500/20',          btn: 'bg-ink hover:bg-zinc-800 shadow-glow',            tile: 'bg-gradient-to-b from-zinc-400 to-zinc-600' },
};
const ROUTE_TYPE = Object.fromEntries(Object.entries(TYPES).map(([k, v]) => [v.route, k]));
const NAV = [
  ['home', '#/', 'Home', 'M3 11l9-8 9 8v9a1 1 0 01-1 1h-5v-6h-6v6H4a1 1 0 01-1-1z'],
  ['stock', '#/stock', 'Stock', 'M3 7l9-4 9 4-9 4-9-4zm0 5l9 4 9-4M3 17l9 4 9-4'],
  ['ledger', '#/ledger', 'Ledger', 'M4 6h16M4 12h16M4 18h10'],
  ['reports', '#/reports', 'Reports', 'M5 20V11M12 20V4M19 20v-6M3 20h18'],
  ['masters', '#/masters', 'Masters', 'M12 15a3 3 0 100-6 3 3 0 000 6zm7.4-3a7.4 7.4 0 00-.1-1.3l2-1.6-2-3.4-2.4 1a7.6 7.6 0 00-2.2-1.3L14.3 3h-4.6l-.4 2.4a7.6 7.6 0 00-2.2 1.3l-2.4-1-2 3.4 2 1.6a7.4 7.4 0 000 2.6l-2 1.6 2 3.4 2.4-1c.7.6 1.4 1 2.2 1.3l.4 2.4h4.6l.4-2.4c.8-.3 1.5-.7 2.2-1.3l2.4 1 2-3.4-2-1.6c.1-.4.1-.9.1-1.3z'],
];
const REPORTS = [
  { key: 'reconciliation', title: 'Stock reconciliation', period: true, desc: 'Opening, in, out and closing stock of every material, type, grade and size for a period.' },
  { key: 'vendor-pending', title: 'Vendor pending & aging', period: false, desc: 'Material with each vendor right now, grouped by how long it has been out.' },
  { key: 'burn', title: 'Burn %', period: true, desc: 'Loss on challans closed in a period, by vendor and by material.' },
];
const ITEM_TYPES = { RAW: 'Raw', FG: 'Finished', SCRAP: 'Scrap' };
const MASTER_TABS = [['materials', 'Materials', 'material'], ['shapes', 'Types', 'type'], ['grades', 'Grades', 'grade'],
  ['parties', 'Parties', 'party'], ['vendors', 'Vendors', 'vendor'], ['users', 'Users', 'user']];
const ENDPOINT = { purchase: 'purchase', sale: 'sale', opening: 'opening', 'labour-out': 'labour-out', 'labour-in': 'labour-in' };
// What a user may do beyond looking. The owner ticks these per user (Masters → Users); the server enforces them.
const PERMS = [
  ['can_write', 'Add & edit entries', 'Purchase, labour, sale, opening stock. Edit entries. Add parties.'],
  ['can_delete', 'Delete entries', 'Must give a reason, which is kept with the entry.'],
  ['can_masters', 'Manage masters', 'Materials, types, grades and vendors.'],
  ['is_owner', 'Owner', 'Users and their permissions. Backups.'],
];
const DELETE_REASONS = ['Entered twice', 'Wrong quantity', 'Wrong material or size', 'Wrong party or vendor', 'Entered by mistake'];
const FIELD_NAMES = { reason: 'Reason',  qty: 'Quantity', material_id: 'Material', shape_id: 'Type', grade_id: 'Grade', size: 'Size',
  party_id: 'Party', vendor_id: 'Vendor', date: 'Date', lot_id: 'Challan', recv_qty: 'Received qty', scrap_qty: 'Scrap qty', name: 'Name', ref_no: 'Bill / invoice / challan no.',
  challan_no: 'Challan no.', remarks: 'Remarks', password: 'Password', hsn: 'HSN', phone: 'Phone', gstin: 'GSTIN', unit: 'Unit' };

const nf = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 3 });
const r3 = (x) => Math.round((+x || 0) * 1000) / 1000;
const num = (x) => nf.format(r3(x));
const dmy = (iso) => { if (!iso) return ''; const [y, m, d] = iso.slice(0, 10).split('-'); return `${d}-${m}-${y}`; };
// same matching as the server: "12 MM" and "12mm" are one stock line
const sizeKey = (s) => (s || '').trim().replace(/\s+/g, '').toLowerCase().replace(/[×*]/g, 'x');
// stage: RAW / FG (Finished). Raw and Finished of the same material/type/grade/size are separate stock.
const blankSpec = (stage = null) => ({ stage, material_id: null, shape_id: null, grade_id: null, size: '' });

// The shared material picker edits the active row. Keep all rows in bill order.
const purchaseLine = () => ({ spec: blankSpec('RAW'), qty: '' });
function purchaseForm(header, lines = [purchaseLine()]) {
  return {
    ...header, lines, active: 0,
    get spec() { return this.lines[this.active].spec; },
    set spec(value) { this.lines[this.active].spec = value; },
    get qty() { return this.lines[this.active].qty; },
    set qty(value) { this.lines[this.active].qty = value; },
  };
}

// index.html has one copy of the Material / Type / Grade / Size block (#spec-tpl). Before Alpine
// starts, stamp it into every <div data-spec="spec|recv">, with $K naming the form field it fills.
function stampSpecBlocks() {
  const tpl = document.getElementById('spec-tpl');
  const walk = (root) => {
    root.querySelectorAll('template').forEach((t) => walk(t.content));
    root.querySelectorAll('[data-spec]').forEach((el) => { el.innerHTML = tpl.innerHTML.replaceAll('$K', el.dataset.spec); });
  };
  if (tpl) walk(document);
}

const store = {
  get(k) { try { return JSON.parse(localStorage.getItem(k)); } catch (e) { return null; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* storage blocked: fine */ } },
};

async function api(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (e) { /* no body */ }
  if (res.status === 401 && !url.startsWith('/api/auth/')) window.dispatchEvent(new Event('auth-lost'));
  if (!res.ok) {
    let msg = data && data.detail;
    if (Array.isArray(msg)) {
      msg = msg.map((d) => {
        const f = FIELD_NAMES[(d.loc || []).slice(-1)[0]] || (d.loc || []).slice(-1)[0];
        if ((d.type || '').startsWith('greater_than')) return `${f} must be more than 0.`;
        if (d.type === 'string_too_long') return `${f} is too long.`;
        if (d.type === 'missing') return `${f} is required.`;
        return `${f}: ${d.msg}`;
      }).join(' ');
    }
    throw new Error(msg || `Something went wrong (${res.status}).`);
  }
  return data;
}

function blankLedgerFilters(item_id = null) {
  return { entry_type: '', date_from: '', date_to: '', q: '', item_id,
    material_id: null, shape_id: null, grade_id: null, bill_number: '', party_id: null, vendor_id: null, include_deleted: false };
}

document.addEventListener('alpine:init', () => {
  stampSpecBlocks();
  Alpine.data('app', () => ({
    TYPES, ITEM_TYPES, MASTER_TABS, PERMS, DELETE_REASONS, NAV, REPORTS, BURN_WARN_PCT, num, dmy, sizeKey,
    ready: false,
    auth: { setup_needed: false, users: [], me: null }, login: { user_id: null, password: '', name: '', code: '' },
    meta: { items: [], materials: [], shapes: [], grades: [], parties: [], vendors: [], today: '' },
    route: 'home', param: null,
    form: {}, editId: null, saved: null, busy: false,
    toast: null, toastTimer: null,
    sheet: { open: false, title: '', q: '', options: [], groups: [], onPick: null, addParty: false, adding: false, party: {} },
    // labour in
    openLots: [], lotStep: 'vendor', lotVendor: null, lot: null,
    // stock
    stock: { items: [], with_vendors: [] }, stockTab: 'RAW', stockQ: '', hideZero: true,
    // ledger
    ledger: [], lf: blankLedgerFilters(), draft: blankLedgerFilters(), ledgerRequest: 0,
    del: null,  // { entry, reason } while the delete sheet is open
    backupStatus: null,
    entry: null,
    // masters
    mtab: 'materials', mq: '', medit: null, users: [],
    // reports
    rep: { key: null, from: '', to: '', data: null },
    // home
    recent: [], homeLots: [],

    async init() {
      window.addEventListener('hashchange', () => this.auth.me && this.onRoute());
      window.addEventListener('auth-lost', () => { this.auth.me = null; this.loadAuth(); });
      try { await this.loadAuth(); } catch (e) { this.showError(e); }
      if (this.auth.me) await this.start();
      this.ready = true;
    },
    async start() {
      try { await this.loadMeta(); } catch (e) { this.showError(e); }
      await this.onRoute();
    },

    // ------------------------------------------------ login
    async loadAuth() {
      this.auth = await api('GET', '/api/auth/state');
      if (!this.auth.me && this.auth.users.length === 1) this.pickLogin(this.auth.users[0]);
    },
    can(p) { return !!this.auth.me && !!this.auth.me[p]; },
    get canWrite() { return this.can('can_write'); },
    get canDelete() { return this.can('can_delete'); },
    get canMasters() { return this.can('can_masters'); },
    get isOwner() { return this.can('is_owner'); },
    roleLabel(u) {
      if (!u) return '';
      if (u.is_owner) return 'Owner';
      const p = [u.can_write && 'Add & edit', u.can_delete && 'Delete', u.can_masters && 'Masters'].filter(Boolean);
      return p.length ? p.join(' · ') : 'View only';
    },
    pickLogin(u) { this.login = { user_id: u.id, name: u.name, password: '' }; this.$nextTick(() => { const el = document.getElementById('login-pw'); if (el) el.focus(); }); },
    async doLogin() {
      try {
        if (this.auth.setup_needed) {
          if (!this.login.name.trim()) throw new Error('Enter your name.');
          this.busy = true;
          this.auth.me = await api('POST', '/api/auth/setup', { name: this.login.name, password: this.login.password, code: this.login.code || '' });
        } else {
          if (!this.login.user_id) throw new Error('Tap your name.');
          this.busy = true;
          this.auth.me = await api('POST', '/api/auth/login', { user_id: this.login.user_id, password: this.login.password });
        }
        this.auth.setup_needed = false;
        this.login = { user_id: null, password: '', name: '', code: '' };
        this.toast = null;
        await this.start();
      } catch (e) { this.showError(e); } finally { this.busy = false; }
    },
    async logout() {
      if (!confirm('Log out?')) return;
      try { await api('POST', '/api/auth/logout'); } catch (e) { /* already logged out */ }
      this.auth.me = null;
      await this.loadAuth();
    },
    async loadMeta() { this.meta = await api('GET', '/api/meta'); },

    // ------------------------------------------------ navigation
    go(h) { if (location.hash === h) this.onRoute(); else location.hash = h; },
    back() { if (this.route === 'labour-in' && this.lotStep !== 'vendor' && !this.saved && !this.editId) { this.lotStep = this.lotStep === 'form' ? 'lots' : 'vendor'; return; } history.length > 1 ? history.back() : this.go('#/'); },
    async onRoute() {
      const parts = location.hash.replace(/^#\/?/, '').split('/');
      let r = parts[0] || 'home';
      this.param = parts[1] || null;
      if (!this.canWrite && (r === 'edit' || ROUTE_TYPE[r])) r = 'home';  // only writers open entry forms
      this.saved = null; this.sheet.open = false; this.editId = null; this.medit = null; this.del = null; this.toast = null;
      window.scrollTo(0, 0);
      try {
        if (r === 'edit') {
          const e = await api('GET', `/api/entries/${this.param}`);
          const rr = TYPES[e.entry_type].route;
          this.form = rr === 'purchase' ? purchaseForm(e.form, e.form.lines || [{ spec: e.form.spec, qty: e.form.qty }])
            : { ...this.blankForm(rr), ...e.form, spec: { ...blankSpec(), ...e.form.spec } };
          const takes = e.entry_type === 'SALE' || (e.entry_type === 'LABOUR_OUT' && !e.form.is_opening);
          this._origFor = { id: e.id, item_id: e.form.item_id, qty: takes ? e.form.qty : 0 };
          this.editId = e.id;
          this.route = rr;
          return;
        }
        if (['purchase', 'sale', 'opening', 'labour-out'].includes(r)) {
          this.form = this.blankForm(r);
          if (r === 'labour-out') this.form.challan_no = (await api('GET', '/api/labour/next-challan')).challan_no;
        }
        if (r === 'labour-in') { this.form = this.blankForm(r); this.lotStep = 'vendor'; this.lot = null; this.lotVendor = null; await this.loadLots(); }
        if (r === 'stock') this.stock = await api('GET', '/api/stock');
        if (r === 'ledger') await this.loadLedger();
        if (r === 'entry') this.entry = await api('GET', `/api/entries/${this.param}`);
        if (r === 'home') await this.loadHome();
        if (r === 'report') { this.rep.key = this.param; this.rep.data = null; if (!this.rep.from) this.setPeriod(this.periods()[2], false); await this.loadReport(); }
        if (r === 'masters' && this.isOwner) await Promise.all([this.loadUsers(), this.loadBackupStatus()]);
        if (r === 'masters' && !this.isOwner && this.mtab === 'users') this.mtab = 'materials';
      } catch (e) { this.showError(e); }
      this.route = r;
    },
    nav(n) { if (n[0] === 'ledger' && this.route !== 'ledger') this.lf = blankLedgerFilters(); this.go(n[1]); },
    navOn(n) { return this.route === n[0] || (n[0] === 'ledger' && this.route === 'entry') || (n[0] === 'reports' && this.route === 'report'); },
    get title() {
      const t = ROUTE_TYPE[this.route];
      if (t) return (this.editId ? 'Edit ' : '') + TYPES[t].label;
      if (this.route === 'report') return (this.report && this.report.title) || 'Report';
      return { home: 'Stock Ledger', stock: 'Stock', ledger: 'Ledger', entry: 'Entry', masters: 'Masters', reports: 'Reports' }[this.route] || '';
    },
    get isForm() { return !!ROUTE_TYPE[this.route]; },
    get saveBtn() { const t = ROUTE_TYPE[this.route]; return t ? TYPES[t].btn : 'bg-ink hover:bg-zinc-800 shadow-glow'; },

    // ------------------------------------------------ lookups
    item(id) { return this.meta.items.find((i) => i.id === id) || null; },
    itemName(id) { const i = this.item(id); return i ? i.name : ''; },
    party(id) { return this.meta.parties.find((p) => p.id === id) || null; },
    vendor(id) { return this.meta.vendors.find((v) => v.id === id) || null; },
    get activeVendors() { return this.meta.vendors.filter((v) => v.active); },

    blankForm(r) {
      const date = this.meta.today, raw = blankSpec('RAW');
      if (r === 'purchase') return purchaseForm({ date, party_id: null, ref_no: '', hsn: '', remarks: '', recv: blankSpec() });
      // every form carries spec + recv, so a form template still on screen during a route change never reads undefined
      return { spec: blankSpec(), recv: blankSpec(), ...{
        sale: { date, spec: blankSpec('FG'), party_id: null, qty: '', ref_no: '', hsn: '', remarks: '' },
        opening: { date, spec: blankSpec(), qty: '', hsn: '', remarks: '' },  // no default: say which on purpose
        'labour-out': { date, vendor_id: null, spec: raw, qty: '', challan_no: '', hsn: '', remarks: '', is_opening: false },
        'labour-in': { date, lot_id: null, recv: blankSpec('FG'), recv_qty: '', scrap_material_id: null, scrap_qty: '', close: false, ref_no: '', hsn: '', remarks: '' },
      }[r] };
    },

    // ------------------------------------------------ material / type / grade / size
    // k is the form field holding the choice: 'spec' (main material) or 'recv' (labour in, metal received)
    mat(id) { return this.meta.materials.find((m) => m.id === id) || null; },
    specMat(k) { return this.mat(this.form[k] && this.form[k].material_id); },
    specMaterials(k) {
      const cur = this.form[k].material_id;
      return this.meta.materials.filter((m) => (m.active || m.id === cur) && !(k === 'recv' && m.is_scrap));
    },
    specShapes(k) { const cur = this.form[k].shape_id; return this.meta.shapes.filter((t) => t.active || t.id === cur); },
    specGrades(k) {
      const f = this.form[k];
      return this.meta.grades.filter((g) => g.material_id === f.material_id && (g.active || g.id === f.grade_id));
    },
    setMaterial(k, id) {
      const f = this.form[k], m = this.mat(id);
      f.material_id = id;
      if (m && m.is_scrap) Object.assign(f, { shape_id: null, grade_id: null, size: '' });
      else if (!this.meta.grades.some((g) => g.id === f.grade_id && g.material_id === id)) f.grade_id = null;
    },
    // outgoing = stock must be there, so show what is in stock
    specOut(k) { return k === 'spec' && (this.route === 'sale' || (this.route === 'labour-out' && !this.form.is_opening)); },
    specMissing(k, what = 'material', f = this.form[k]) {
      const m = this.mat(f.material_id);
      if (!m) return `Select ${what}.`;
      if (m.is_scrap) return '';
      if (!f.stage) return `Select Raw or Finished for ${m.name}.`;
      if (!f.shape_id) return `Select type (tube, rod, sheet or strip) for ${m.name}.`;
      if (!f.grade_id && this.meta.grades.some((g) => g.material_id === f.material_id && g.active)) return `Select ${m.name} grade.`;
      return '';
    },
    // the stock line this choice points at, if it exists yet
    specItem(k) {
      const f = this.form[k], m = this.specMat(k);
      if (this.specMissing(k)) return null;
      if (this.route === 'labour-out' && this.specOut(k) && !m.is_scrap && !sizeKey(f.size)) {
        const choices = this.sizeChips(k);
        return choices.find((i) => !i.size_key) || (choices.length === 1 ? choices[0] : null);
      }
      return this.findItem(m.is_scrap ? { material_id: m.id, type: 'SCRAP', shape_id: null, grade_id: null, key: '' }
        : { material_id: m.id, type: f.stage, shape_id: f.shape_id, grade_id: f.grade_id || null, key: sizeKey(f.size) });
    },
    findItem(w) {
      return this.meta.items.find((i) => i.material_id === w.material_id && i.type === w.type && i.shape_id === w.shape_id
        && i.grade_id === w.grade_id && i.size_key === w.key) || null;
    },
    // the line under the picker when sending out: stock, or what to do next
    specStatus(k) {
      const f = this.form[k], m = this.specMat(k), it = this.specItem(k);
      if (this.route === 'labour-out' && !m.is_scrap && !sizeKey(f.size)) {
        if (it) return { text: `${it.size ? 'Using ' + it.size : 'No size'} · ${num(this.available(it.id))} ${it.unit} in stock`, warn: false };
        if (this.sizeChips(k).length > 1) return { text: 'Several sizes are in stock. Select the size being sent.', warn: true };
      }
      if (it && this.available(it.id) > 0.0005) return { text: `In stock: ${num(this.available(it.id))} ${it.unit}`, warn: false };
      if (!m.is_scrap && !f.size.trim() && this.sizeChips(k).length) return { text: 'Tap a size above, or type one.', warn: false };
      if (m.is_scrap) return { text: `No ${m.name} in stock.`, warn: true };
      const other = f.stage === 'FG' ? 'RAW' : 'FG';
      const o = this.findItem({ material_id: m.id, type: other, shape_id: f.shape_id, grade_id: f.grade_id || null, key: sizeKey(f.size) });
      const oq = o ? this.available(o.id) : 0;
      return { warn: true, text: `No ${ITEM_TYPES[f.stage]} stock of this size.`
        + (oq > 0.0005 ? ` ${ITEM_TYPES[other]} has ${num(oq)} ${o.unit}; tap ${ITEM_TYPES[other]} above to use it.` : '') };
    },
    specStock(k) { const i = this.specItem(k); return i ? this.available(i.id) : 0; },
    specUnit(k) { const i = this.specItem(k); return i ? i.unit : 'kg'; },
    // sizes already used for this material + type + grade (only ones in stock when sending out)
    sizeChips(k) {
      const f = this.form[k];
      if (!f.shape_id) return [];
      return this.meta.items.filter((i) => i.material_id === f.material_id && i.type === f.stage && i.shape_id === f.shape_id
        && i.grade_id === (f.grade_id || null) && (this.specOut(k) ? this.available(i.id) > 0.0005 : i.used));
    },
    pickFromStock(k) {
      const options = this.meta.items.filter((i) => this.available(i.id) > 0.0005)
        .map((i) => ({ id: i.id, label: i.name, right: `${num(this.available(i.id))} ${i.unit}`, group: i.type }));
      const first = this.form[k].stage || 'RAW';  // Sale shows Finished first, Labour Out shows Raw first
      this.openSheet({ title: 'Pick from stock', options, groups: [first, ...['RAW', 'FG', 'SCRAP'].filter((g) => g !== first)], empty: 'Nothing in stock.',
        onPick: (id) => {
          const i = this.item(id);
          this.form[k] = { stage: i.type === 'SCRAP' ? this.form[k].stage : i.type, material_id: i.material_id, shape_id: i.shape_id, grade_id: i.grade_id, size: i.size };
        } });
    },

    // available stock for the selected item; on edit, add back what this entry already took
    available(itemId) {
      const it = this.item(itemId);
      if (!it) return 0;
      let a = it.stock;
      if (this.editId && this.editOrig && this.editOrig.item_id === itemId) a += this.editOrig.qty || 0;
      return r3(a);
    },

    // ------------------------------------------------ picker sheet
    openSheet(cfg) {
      this.sheet = { open: true, q: '', groups: [], addParty: false, adding: false, party: {}, ...cfg };
      this.$nextTick(() => { const el = document.getElementById('sheet-q'); if (el && window.innerWidth > 640) el.focus(); });
    },
    closeSheet() { this.sheet.open = false; },
    get sheetOptions() {
      const q = this.sheet.q.trim().toLowerCase();
      return this.sheet.options.filter((o) => !q || (o.label + ' ' + (o.sub || '')).toLowerCase().includes(q));
    },
    sheetGroup(g) { return this.sheetOptions.filter((o) => o.group === g); },
    pickOption(o) { this.sheet.onPick(o.id); this.closeSheet(); },
    pickFirst() { const o = this.sheet.groups.flatMap((g) => this.sheetGroup(g))[0]; if (o) this.pickOption(o); },

    pickParty(field) {
      const options = this.meta.parties.filter((p) => p.active).map((p) => ({ id: p.id, label: p.name, sub: p.gstin || p.phone || '', group: '' }));
      this.openSheet({ title: 'Select party', options, groups: [''], addParty: true, empty: 'No party found.', onPick: (id) => { this.form[field] = id; } });
    },
    startAddParty() { this.sheet.party = { name: this.sheet.q.trim(), gstin: '', phone: '' }; this.sheet.adding = true; },
    async saveNewParty() {
      try {
        if (!this.sheet.party.name.trim()) throw new Error('Enter party name.');
        this.busy = true;
        const p = await api('POST', '/api/parties', this.sheet.party);
        await this.loadMeta();
        this.sheet.onPick(p.id);
        this.closeSheet();
        this.notify(`Added party ${p.name}`);
      } catch (e) { this.showError(e); } finally { this.busy = false; }
    },

    // ------------------------------------------------ labour in
    async loadLots() { this.openLots = await api('GET', '/api/lots?status=OPEN'); },
    lotsFor(vid) { return this.openLots.filter((l) => l.vendor_id === vid); },
    pendingFor(vid) { return r3(this.lotsFor(vid).reduce((s, l) => s + l.pending, 0)); },
    chooseVendor(v) { this.lotVendor = v; this.lotStep = 'lots'; window.scrollTo(0, 0); },
    get scrapMaterials() { return this.meta.materials.filter((m) => m.is_scrap && (m.active || m.id === this.form.scrap_material_id)); },
    chooseLot(l) {
      this.lot = l;
      // what was sent usually comes back as the same material/type/grade; scrap = last used, else "<metal> Scrap"
      const pref = (store.get('li-pref') || {})[l.spec.material_id] || {};
      const named = this.meta.materials.find((m) => m.is_scrap && m.active && m.name.toLowerCase() === `${l.material_name} scrap`.toLowerCase());
      const sent = this.mat(l.spec.material_id);
      this.form = { ...this.blankForm('labour-in'), lot_id: l.id,
        recv: sent && !sent.is_scrap ? { ...l.spec, stage: 'FG' } : blankSpec('FG'),
        scrap_material_id: pref.scrap || (named && named.id) || null };
      this.lotStep = 'form';
      window.scrollTo(0, 0);
    },
    get li() {
      const l = this.lot;
      if (!l) return null;
      const recv = +this.form.recv_qty || 0, sc = +this.form.scrap_qty || 0;
      const left = r3(l.pending - recv - sc);
      const closes = this.form.close || Math.abs(left) < 0.0005;
      const burn = this.form.close ? Math.max(left, 0) : 0;
      const burnPct = l.qty_out ? Math.round((burn / l.qty_out) * 10000) / 100 : 0;
      return { recv, sc, left, over: left < -0.0005, closes, burn, burnPct, warn: burnPct > BURN_WARN_PCT };
    },
    agingClass(days) {
      if (days >= AGING_DANGER_DAYS) return 'bg-rose-50 text-rose-700 ring-rose-600/20';
      if (days >= AGING_WARN_DAYS) return 'bg-amber-50 text-amber-700 ring-amber-600/25';
      return 'bg-zinc-50 text-zinc-600 ring-zinc-500/20';
    },

    // ------------------------------------------------ purchase items
    get purchaseTotal() {
      return r3((this.form.lines || []).reduce((sum, line) => sum + r3(line.qty), 0));
    },
    purchaseName({ spec: s }) {
      const material = this.mat(s.material_id);
      if (!material) return 'New item';
      if (material.is_scrap) return material.name;
      const type = this.meta.shapes.find((t) => t.id === s.shape_id);
      const grade = this.meta.grades.find((g) => g.id === s.grade_id);
      return [[material.name, type?.name].join(' ').trim(), grade?.name, s.size, ITEM_TYPES[s.stage]].filter(Boolean).join(' · ');
    },
    purchaseError(line) {
      return this.specMissing('spec', 'material', line.spec) || (r3(line.qty) > 0 ? '' : 'Enter at least 0.001 kg.');
    },
    selectPurchaseLine(index) {
      this.form.active = index;
      this.$nextTick(() => this.$refs.purchaseEditor?.scrollIntoView({ block: 'start' }));
    },
    addPurchaseLine() {
      const f = this.form, error = this.purchaseError(f.lines[f.active]);
      if (error) return this.notify(error, 'err');
      f.lines.push(purchaseLine());
      this.selectPurchaseLine(f.lines.length - 1);
    },
    removePurchaseLine() {
      const f = this.form, index = f.active;
      if (f.lines.length < 2 || ((f.spec.material_id || f.qty) && !confirm('Remove this item from the purchase?'))) return;
      f.active = Math.max(0, index - 1);
      f.lines.splice(index, 1);
    },
    summaryLines(e) {
      if (e.entry_type !== 'PURCHASE' || e.lines.length < 2) return e.lines;
      return [{ item_name: e.lines.length + ' items', qty: e.total_qty, unit: 'kg' }];
    },

    // ------------------------------------------------ save
    async save() {
      const r = this.route, f = { ...this.form };
      try {
        if (!f.date) throw new Error('Select date.');
        if (r === 'labour-in') {
          if (!f.lot_id) throw new Error('Select a challan.');
          f.recv_qty = +f.recv_qty || 0; f.scrap_qty = +f.scrap_qty || 0;
          if (f.recv_qty > 0 && this.specMissing('recv', 'the material received')) throw new Error(this.specMissing('recv', 'the material received'));
          if (f.scrap_qty > 0 && !f.scrap_material_id) throw new Error('Select which scrap came back.');
          if (f.recv_qty <= 0 && f.scrap_qty <= 0 && !f.close) throw new Error('Enter received or scrap quantity.');
          if (f.recv_qty <= 0) f.recv = null;
          if (this.li.over) throw new Error(`Only ${num(this.lot.pending)} kg is pending on this challan.`);
          if (f.close && f.recv_qty <= 0 && f.scrap_qty <= 0 &&
              !confirm(`Close challan with nothing received? All ${num(this.lot.pending)} kg will be counted as burn.`)) return;
          if (f.close && this.li.warn &&
              !confirm(`Burn is ${this.li.burnPct}% (${num(this.li.burn)} kg). That's higher than usual. Save anyway?`)) return;
        } else if (r === 'purchase') {
          if (!f.party_id) throw new Error('Select party.');
          for (const [i, line] of f.lines.entries()) {
            const error = this.purchaseError(line);
            if (error) {
              this.selectPurchaseLine(i);
              throw new Error(`Item ${i + 1}: ${error}`);
            }
          }
          delete f.spec; delete f.qty; delete f.active; delete f.item_id;
        } else {
          if (r === 'labour-out' && !f.vendor_id) throw new Error('Select vendor.');
          if (this.specMissing('spec')) throw new Error(this.specMissing('spec'));
          if (r === 'sale' && !f.party_id) throw new Error('Select party.');
          f.qty = +f.qty;
          if (!(f.qty > 0)) throw new Error('Enter quantity.');
          if (this.specOut('spec')) {
            const it = this.specItem('spec');
            if (r === 'labour-out' && !sizeKey(f.spec.size)) {
              if (!it && this.sizeChips('spec').length > 1) throw new Error(this.specStatus('spec').text);
              // Prevent a stock change from silently switching the size at save time.
              f.expected_item_id = it?.id;
            }
            if (!it || f.qty > this.available(it.id) + 0.0005)
              throw new Error(it ? `Only ${num(this.available(it.id))} ${it.unit} of ${it.name} in stock.` : 'None of this material, type, grade and size is in stock. Check the size.');
          }
        }
        this.busy = true;
        const res = this.editId
          ? await api('PUT', `/api/entries/${this.editId}`, f)
          : await api('POST', `/api/entries/${ENDPOINT[r]}`, f);
        if (r === 'labour-in' && this.lot) {
          const pref = store.get('li-pref') || {};
          pref[this.lot.spec.material_id] = { scrap: f.scrap_material_id };
          store.set('li-pref', pref);
        }
        await this.loadMeta();
        if (r === 'labour-in') await this.loadLots();
        this.saved = res;
        this.toast = null;
        window.scrollTo(0, 0);
      } catch (e) { this.showError(e); } finally { this.busy = false; }
    },
    async again() {
      const r = this.route, keepDate = this.form.date, keepVendor = this.lotVendor;
      this.saved = null; this.editId = null;
      this.form = this.blankForm(r);
      this.form.date = keepDate;
      if (r === 'labour-in') {
        this.lot = null;
        this.lotStep = keepVendor && this.lotsFor(keepVendor.id).length ? 'lots' : 'vendor';
      } else if (r === 'labour-out') {
        this.form.challan_no = (await api('GET', '/api/labour/next-challan')).challan_no;
      }
      if (location.hash.startsWith('#/edit')) location.hash = `#/${r}`;
      window.scrollTo(0, 0);
    },
    stockNow(itemId) { const i = this.item(itemId); return i ? `${num(i.stock)} ${i.unit}` : ''; },
    savedLot() { return this.saved && this.saved.lot_id ? this.openLots.find((l) => l.id === this.saved.lot_id) : null; },

    // edit support: remember what the entry originally took out, so "available" is right
    get editOrig() {
      if (!this.editId || !this._origFor || this._origFor.id !== this.editId) return null;
      return this._origFor;
    },
    _origFor: null,

    // ------------------------------------------------ stock
    get stockRows() {
      const q = this.stockQ.trim().toLowerCase();
      return this.stock.items.filter((i) => i.type === this.stockTab && (i.used || Math.abs(i.stock) > 0.0005)
        && (!this.hideZero || Math.abs(i.stock) > 0.0005)
        && (!q || i.name.toLowerCase().includes(q)));
    },
    stockTotal(type) { return r3(this.stock.items.filter((i) => i.type === type).reduce((s, i) => s + i.stock, 0)); },
    get vendorGroups() {
      const by = {};
      for (const l of this.stock.with_vendors) (by[l.vendor_name] = by[l.vendor_name] || []).push(l);
      return Object.entries(by).map(([name, lots]) => ({ name, lots, total: r3(lots.reduce((s, l) => s + l.pending, 0)) }));
    },
    get withVendorTotal() { return r3(this.stock.with_vendors.reduce((s, l) => s + l.pending, 0)); },
    openItemLedger(i) { this.lf = blankLedgerFilters(i.id); this.go('#/ledger'); },

    // ------------------------------------------------ ledger
    ledgerFields: [
      ['vendor_id', 'Vendor'], ['item_id', 'Item'], ['material_id', 'Material'],
      ['shape_id', 'Type'], ['grade_id', 'Grade'],
    ],
    get filterCount() {
      return Object.keys(this.lf).filter((key) => key !== 'q' && this.lf[key]).length;
    },
    get ledgerSummary() {
      const f = this.lf;
      return [...this.ledgerFields.map(([key]) => this.ledgerValue(key, f)),
        f.item_id && 'Stock ' + this.stockNow(f.item_id), f.bill_number && 'Bill ' + f.bill_number,
        TYPES[f.entry_type]?.label, f.date_from && 'From ' + dmy(f.date_from),
        f.date_to && 'To ' + dmy(f.date_to), f.include_deleted && 'Including deleted'].filter(Boolean).join(' · ');
    },
    ledgerValue(key, filters) {
      if (key === 'vendor_id' && filters.party_id) return this.party(filters.party_id)?.name;
      if (!filters[key]) return '';
      return this.ledgerRows(key).find((r) => r.id === filters[key])?.name;
    },
    ledgerRows(key) {
      return { vendor_id: this.meta.vendors, item_id: this.meta.items, material_id: this.meta.materials,
        shape_id: this.meta.shapes, grade_id: this.meta.grades }[key];
    },
    matchesSpec(item) {
      return item && ['material_id', 'shape_id', 'grade_id'].every((k) => !this.draft[k] || item[k] === this.draft[k]);
    },
    pickLedgerField(key, label) {
      const d = this.draft;
      let rows = this.ledgerRows(key);
      if (key === 'item_id') rows = rows.filter((i) => this.matchesSpec(i));
      if (key === 'grade_id' && d.material_id) rows = rows.filter((g) => g.material_id === d.material_id);
      const options = rows.map((r) => ({ id: r.id, label: r.name, group: '',
        sub: key === 'grade_id' ? this.meta.materials.find((m) => m.id === r.material_id)?.name
          : key === 'vendor_id' ? 'Labour vendor' : '' }));
      // Purchase suppliers and sale customers live in the separate parties table.
      if (key === 'vendor_id') {
        for (const p of this.meta.parties) options.push({ id: 'party-' + p.id, label: p.name, sub: 'Party', group: '' });
      }
      options.unshift({ id: 0, label: 'All', group: '' });
      this.openSheet({ title: label, options, groups: [''], empty: 'No matches found.', onPick: (id) => {
        d[key] = id || null;
        if (key === 'vendor_id') {
          d.party_id = typeof id === 'string' ? Number(id.slice(6)) : null;
          if (d.party_id) d.vendor_id = null;
        }
        if (key === 'material_id' && id) {
          if (!this.meta.grades.some((g) => g.id === d.grade_id && g.material_id === id)) d.grade_id = null;
          if (rows.find((m) => m.id === id).is_scrap) d.shape_id = null;
        }
        if (d.item_id && !this.matchesSpec(this.item(d.item_id))) d.item_id = null;
      } });
    },
    async loadLedger() {
      const request = ++this.ledgerRequest;
      const p = new URLSearchParams();
      for (const [k, v] of Object.entries(this.lf)) if (v) p.set(k, v);
      const rows = await api('GET', `/api/entries?${p}`);
      if (request === this.ledgerRequest) this.ledger = rows;
    },
    updateLedger(changes) {
      Object.assign(this.lf, changes);
      this.loadLedger().catch((e) => this.showError(e));
    },
    get ledgerGroups() {
      const g = [];
      for (const e of this.ledger) {
        if (!g.length || g[g.length - 1].date !== e.date) g.push({ date: e.date, rows: [] });
        g[g.length - 1].rows.push(e);
      }
      return g;
    },
    who(e) { return e.party_name || e.vendor_name || ''; },
    lineText(l) { return `${l.qty > 0 ? '+' : '−'}${num(Math.abs(l.qty))} ${l.unit}`; },
    editEntry(e) { this.go(`#/edit/${e.id}`); },
    deleteEntry(e) { this.del = { entry: e, reason: '' }; },
    async confirmDelete() {
      const e = this.del.entry, reason = this.del.reason.trim();
      try {
        if (reason.length < 3) throw new Error('Pick or type why you are deleting this entry.');
        this.busy = true;
        await api('DELETE', `/api/entries/${e.id}`, { reason });
        await this.loadMeta();
        this.del = null;
        this.notify('Entry deleted');
        history.length > 1 ? history.back() : this.go('#/ledger');
      } catch (err) { this.showError(err); } finally { this.busy = false; }
    },

    // ------------------------------------------------ home
    async loadHome() {
      const [recent, lots] = await Promise.all([api('GET', `/api/entries?limit=${window.innerWidth >= 1024 ? 12 : 6}`), api('GET', '/api/lots?status=OPEN')]);
      this.recent = recent; this.homeLots = lots;
    },
    get homePending() { return r3(this.homeLots.reduce((s, l) => s + l.pending, 0)); },
    get homeOld() { return this.homeLots.filter((l) => l.days_out >= AGING_WARN_DAYS).length; },

    // ------------------------------------------------ masters
    get masterTabs() { return MASTER_TABS.filter((t) => t[0] !== 'users' || this.isOwner); },
    canEditMaster(kind) {
      if (kind === 'users') return this.isOwner;
      if (kind === 'parties') return this.canWrite || this.canMasters;
      return this.canMasters;
    },
    async loadBackupStatus() { this.backupStatus = await api('GET', '/api/backup/status'); },
    masterNoun(kind) { return (MASTER_TABS.find((t) => t[0] === kind) || [])[2] || ''; },
    get masterRows() {
      const q = this.mq.trim().toLowerCase();
      let src = { materials: this.meta.materials, shapes: this.meta.shapes, grades: this.meta.grades,
        parties: this.meta.parties, vendors: this.meta.vendors, users: this.users }[this.mtab];
      if (this.mtab === 'grades') src = [...src].sort((a, b) => a.material_id - b.material_id || a.id - b.id);
      const matName = (r) => (this.mtab === 'grades' && this.mat(r.material_id) ? this.mat(r.material_id).name : '');
      return src.filter((r) => !q || (r.name + ' ' + (r.gstin || '') + ' ' + matName(r)).toLowerCase().includes(q));
    },
    get metalMaterials() { return this.meta.materials.filter((m) => !m.is_scrap && (m.active || (this.medit && m.id === this.medit.data.material_id))); },
    editMaster(kind, row) {
      const blank = { materials: { name: '', is_scrap: false, active: true }, shapes: { name: '', active: true },
        grades: { name: '', material_id: null, active: true },
        parties: { name: '', gstin: '', phone: '', active: true }, vendors: { name: '', gstin: '', active: true },
        users: { name: '', password: '', active: true, can_write: false, can_delete: false, can_masters: false, is_owner: false } }[kind];
      if (!this.canEditMaster(kind)) return;
      this.medit = { kind, id: row ? row.id : null, data: { ...blank, ...(row || {}), ...(kind === 'users' ? { password: '' } : {}) } };
    },
    async loadUsers() { this.users = await api('GET', '/api/users'); },
    async saveMaster() {
      const m = this.medit;
      try {
        if (!m.data.name.trim()) throw new Error('Enter a name.');
        if (m.kind === 'grades' && !m.data.material_id) throw new Error('Select the material this grade is for.');
        this.busy = true;
        if (m.kind === 'users' && !m.id && !m.data.password) throw new Error('Set a password for the new user.');
        await api(m.id ? 'PUT' : 'POST', `/api/${m.kind}${m.id ? '/' + m.id : ''}`, m.data);
        if (m.kind === 'users') { await this.loadUsers(); await this.loadAuth(); } else await this.loadMeta();
        this.medit = null;
        this.notify('Saved');
      } catch (e) { this.showError(e); } finally { this.busy = false; }
    },

    // ------------------------------------------------ reports
    get report() { return REPORTS.find((r) => r.key === this.rep.key) || null; },
    periods() {
      const t = this.meta.today || new Date().toISOString().slice(0, 10);
      const [y, m] = t.split('-').map(Number);
      const iso = (yy, mm, dd) => `${yy}-${String(mm).padStart(2, '0')}-${String(dd).padStart(2, '0')}`;
      const last = (yy, mm) => new Date(yy, mm, 0).getDate();  // days in month mm
      const fy = m >= 4 ? y : y - 1;
      const [ly, lm] = m === 1 ? [y - 1, 12] : [y, m - 1];
      return [
        ['This month', iso(y, m, 1), t],
        ['Last month', iso(ly, lm, 1), iso(ly, lm, last(ly, lm))],
        [`FY ${fy}-${String(fy + 1).slice(2)}`, iso(fy, 4, 1), t],
        ['Apr–Sep', iso(fy, 4, 1), iso(fy, 9, 30) < t ? iso(fy, 9, 30) : t],
        ['Oct–Mar', iso(fy, 10, 1), iso(fy + 1, 3, 31) < t ? iso(fy + 1, 3, 31) : t],
      ].filter((p) => p[1] <= t);
    },
    setPeriod(p, load = true) { this.rep.from = p[1]; this.rep.to = p[2]; if (load) this.loadReport(); },
    async loadReport() {
      if (!this.report) return;
      const q = this.report.period ? `?date_from=${this.rep.from}&date_to=${this.rep.to}` : '';
      try { this.rep.data = await api('GET', `/api/reports/${this.rep.key}${q}`); } catch (e) { this.showError(e); }
    },
    cell(row, col) {
      const v = row[col[0]];
      if (v === '' || v === null || v === undefined) return '';
      if (col[2] === 'num') return num(v);
      if (col[2] === 'pct') return `${v}%`;
      if (col[2] === 'date') return dmy(v);
      return v;
    },
    exportCSV(t) {
      const esc = (v) => { v = v === null || v === undefined ? '' : String(v); return /[",\r\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v; };
      // text starting with = + - @ would run as a formula in Excel, so make it plain text
      const val = (row, col) => {
        const v = col[2] === 'date' ? dmy(row[col[0]]) : row[col[0]];
        return typeof v === 'string' && /^[=+\-@\t\r]/.test(v) ? `'${v}` : v;
      };
      const lines = [t.cols.map((c) => esc(c[1])), ...t.rows.concat(t.total ? [t.total] : []).map((r) => t.cols.map((c) => esc(val(r, c))))];
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob(['\ufeff' + lines.map((l) => l.join(',')).join('\r\n')], { type: 'text/csv' }));  // BOM so Excel reads UTF-8
      a.download = `${t.key}${this.report.period ? `_${this.rep.from}_to_${this.rep.to}` : `_${this.meta.today}`}.csv`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    },

    // ------------------------------------------------ toast
    notify(msg, kind = 'ok') {
      this.toast = { msg, kind };
      clearTimeout(this.toastTimer);
      this.toastTimer = setTimeout(() => { this.toast = null; }, kind === 'err' ? 6000 : 2500);
    },
    showError(e) { this.notify(e.message || String(e), 'err'); },
  }));
});

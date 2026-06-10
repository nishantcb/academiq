/**
 * AcademiQ v3 — Main JavaScript
 * Handles: SSE, search, admin auth, UI state, theme toggle, pagination
 */

const API = `${location.protocol}//${location.host}/api`;
let allJobs = [], currentPage = 1, viewMode = 'card', isAdmin = false;
const PER_PAGE = 10;
let scrapeState = { cur: 0, total: 0, found: 0 };

/* ══════════════════════════════════════════
   THEME
══════════════════════════════════════════ */
function initTheme() {
  const saved = localStorage.getItem('aq_theme') || 'day';
  applyTheme(saved);
}

function applyTheme(mode) {
  document.documentElement.setAttribute('data-theme', mode === 'night' ? 'night' : '');
  const btn = document.getElementById('theme-btn');
  if (btn) {
    btn.innerHTML = mode === 'night'
      ? '<i class="ti ti-sun"></i>'
      : '<i class="ti ti-moon"></i>';
    btn.title = mode === 'night' ? 'Switch to Day mode' : 'Switch to Night mode';
  }
  localStorage.setItem('aq_theme', mode);
}

function toggleTheme() {
  const current = localStorage.getItem('aq_theme') || 'day';
  applyTheme(current === 'day' ? 'night' : 'day');
}

/* ══════════════════════════════════════════
   TOAST NOTIFICATIONS
══════════════════════════════════════════ */
function toast(message, type = 'info', duration = 5000) {
  const container = document.getElementById('toast-container');
  if (!container) return;
  const el = document.createElement('div');
  const icons = { success: 'ti-circle-check', warning: 'ti-alert-triangle', info: 'ti-bell', error: 'ti-alert-circle' };
  el.className = `toast toast-${type === 'error' ? 'warning' : type}`;
  el.innerHTML = `<i class="ti ${icons[type] || 'ti-bell'}"></i><span>${message}</span>`;
  container.appendChild(el);
  setTimeout(() => {
    el.style.animation = 'toast-out .3s ease forwards';
    setTimeout(() => el.remove(), 300);
  }, duration);
}

/* ══════════════════════════════════════════
   SERVER-SENT EVENTS (real-time)
══════════════════════════════════════════ */
function connectSSE() {
  const pill = document.getElementById('live-badge');
  const dot  = document.getElementById('live-dot');
  const txt  = document.getElementById('live-txt');

  function setStatus(state) {
    if (!pill) return;
    pill.className = `live-badge ${state}`;
    txt.textContent = state === 'connected' ? 'Live'
      : state === 'disconnected' ? 'Offline' : 'Connecting…';
  }

  const es = new EventSource(`${API}/events`);
  es.onopen  = () => setStatus('connected');
  es.onerror = () => { setStatus('disconnected'); setTimeout(connectSSE, 5000); es.close(); };

  es.addEventListener('scrape_start', e => {
    const d = JSON.parse(e.data);
    scrapeState = { cur: 0, total: d.total_sources, found: 0 };
    showProgressBar(true);
    updateProgressBar(0, d.total_sources, 'Initialising…');
    setText('prog-found', '0 jobs found');
  });

  es.addEventListener('scrape_progress', e => {
    const d = JSON.parse(e.data);
    scrapeState.cur = d.current;
    updateProgressBar(d.current, d.total || scrapeState.total, d.source);
    setText('prog-srcs', `${d.current} / ${d.total || scrapeState.total} sources`);
  });

  es.addEventListener('scrape_source_done', e => {
    const d = JSON.parse(e.data);
    scrapeState.found += (d.count || 0);
    setText('prog-found', `${scrapeState.found} jobs found`);
  });

  es.addEventListener('scrape_done', e => {
    const d = JSON.parse(e.data);
    updateProgressBar(scrapeState.total, scrapeState.total, 'Complete ✅');
    setText('prog-title', '✅ Scrape complete!');
    setText('prog-found', `${d.total_scraped} scraped · ${d.new_added} new added`);
    toast(`Done — ${d.new_added} new jobs added`, 'success');
    loadStats(); loadLog();
    setTimeout(() => showProgressBar(false), 6000);
    resetSearchBtns();
    setEl('scrape-admin-status', false);
  });

  es.addEventListener('new_request', e => {
    const d = JSON.parse(e.data);
    if (isAdmin) {
      toast(`📋 New source request: ${d.name}`, 'warning', 8000);
      loadRequests(); loadStats();
    }
  });

  es.addEventListener('request_approved', () => { if (isAdmin) { loadRequests(); loadSources(); loadStats(); } });
  es.addEventListener('request_rejected', () => { if (isAdmin) { loadRequests(); loadStats(); } });
  es.addEventListener('jobs_cleared',     () => { toast('Job cache cleared', 'info'); loadStats(); loadCacheInfo(); });
}

function showProgressBar(show) {
  const el = document.getElementById('progress-card');
  if (el) el.classList.toggle('active', show);
}

function updateProgressBar(cur, total, source) {
  const pct = total ? Math.round(cur / total * 100) : 0;
  const fill = document.getElementById('prog-fill');
  if (fill) fill.style.width = pct + '%';
  setText('prog-pct',    pct + '%');
  setText('prog-title',  `Scraping job boards… (${cur}/${total})`);
  if (source) setText('prog-source', source);
}

function resetSearchBtns() {
  const sb = document.getElementById('search-btn');
  const cb = document.getElementById('cache-btn');
  const sc = document.getElementById('scrape-all-btn');
  if (sb) { sb.disabled = false; sb.innerHTML = '<i class="ti ti-search"></i> Search Live'; }
  if (cb) { cb.disabled = false; }
  if (sc) { sc.disabled = false; sc.innerHTML = '<i class="ti ti-refresh"></i> Scrape All Sources Now'; }
}

/* ══════════════════════════════════════════
   TAB NAVIGATION
══════════════════════════════════════════ */
const TAB_NAMES = ['search', 'results', 'sources', 'admin', 'request', 'settings'];

function goTab(name) {
  TAB_NAMES.forEach((t, i) => {
    const btn = document.querySelectorAll('.nav-tab')[i];
    const panel = document.getElementById(`page-${t}`);
    if (btn)   btn.classList.toggle('active', t === name);
    if (panel) panel.classList.toggle('active', t === name);
  });

  const hero = document.getElementById('hero-section');
  if (hero) hero.style.display = name === 'search' ? '' : 'none';

  if (name === 'sources') loadSources();
  if (name === 'admin')   { isAdmin ? showAdminContent() : showAdminLocked(); }
  if (name === 'settings') { loadConfigForm(); loadStats(); loadCacheInfo(); }
}

/* ══════════════════════════════════════════
   CHIP SELECTION
══════════════════════════════════════════ */
function toggleChip(el) { el.classList.toggle('selected'); }

function getSelected(groupId) {
  return [...document.querySelectorAll(`#${groupId} .chip.selected`)].map(c => c.dataset.v);
}

/* ══════════════════════════════════════════
   ADMIN AUTH
══════════════════════════════════════════ */
function openLoginModal() {
  document.getElementById('login-modal').classList.remove('hidden');
  setTimeout(() => document.getElementById('login-pw')?.focus(), 100);
}

function closeLoginModal() {
  document.getElementById('login-modal').classList.add('hidden');
  document.getElementById('login-err').style.display = 'none';
  const pw = document.getElementById('login-pw');
  if (pw) pw.value = '';
}

async function doLogin() {
  const email = document.getElementById('login-email').value.trim();
  const pw    = document.getElementById('login-pw').value;
  const errEl = document.getElementById('login-err');
  errEl.style.display = 'none';

  if (!email || !pw) {
    errEl.style.display = 'flex';
    document.getElementById('login-err-txt').textContent = 'Email and password required';
    return;
  }

  try {
    const r = await fetch(`${API}/admin/login`, {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password: pw })
    });
    const d = await r.json();
    if (d.ok) {
      isAdmin = true;
      closeLoginModal();
      onAdminLogin(d.email);
      toast(`Welcome! Logged in as ${d.email}`, 'success');
    } else {
      errEl.style.display = 'flex';
      document.getElementById('login-err-txt').textContent = d.error || 'Invalid credentials';
    }
  } catch {
    errEl.style.display = 'flex';
    document.getElementById('login-err-txt').textContent = 'Cannot connect to backend — is it running?';
  }
}

function onAdminLogin(email) {
  const btn = document.getElementById('admin-hbtn');
  if (btn) { btn.classList.add('active'); btn.innerHTML = `<i class="ti ti-shield-check"></i> ${email}`; }
  const st = document.getElementById('settings-tab');
  if (st) st.style.display = '';
  showAdminContent();
}

async function doLogout() {
  await fetch(`${API}/admin/logout`, { method: 'POST', credentials: 'include' });
  isAdmin = false;
  const btn = document.getElementById('admin-hbtn');
  if (btn) { btn.classList.remove('active'); btn.innerHTML = '<i class="ti ti-shield"></i> Admin'; }
  const st = document.getElementById('settings-tab');
  if (st) st.style.display = 'none';
  showAdminLocked();
  goTab('search');
  toast('Logged out successfully', 'info');
}

function showAdminLocked() {
  setEl('admin-locked-msg', true);
  setEl('admin-content',    false);
}

function showAdminContent() {
  setEl('admin-locked-msg', false);
  setEl('admin-content',    true);
  loadStats(); loadRequests(); loadLog();
}

function onAdminBtnClick() {
  if (isAdmin) goTab('settings');
  else         openLoginModal();
}

/* ══════════════════════════════════════════
   SOURCES
══════════════════════════════════════════ */
async function loadSources() {
  const el = document.getElementById('sources-grid');
  if (!el) return;
  el.innerHTML = '<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>';
  try {
    const sources = await fetch(`${API}/sources`).then(r => r.json());
    el.innerHTML = sources.map(s => `
      <article class="source-card">
        <div class="source-name">${s.name}</div>
        <div class="source-url">${(s.url || '').replace(/^https?:\/\//, '').split('/')[0]}</div>
        <div class="source-footer">
          <span class="status-badge status-${s.status}">
            <i class="ti ${s.status === 'active' ? 'ti-circle-check' : s.status === 'pending' ? 'ti-clock' : 'ti-circle-x'}"></i>
            ${s.status}
          </span>
          ${isAdmin ? `<button class="btn btn-sm ${s.status === 'active' ? 'btn-danger' : 'btn-success'}" onclick="toggleSource('${s.id}')">
            ${s.status === 'active' ? 'Disable' : 'Enable'}
          </button>` : ''}
        </div>
      </article>`).join('');
  } catch {
    el.innerHTML = '<p class="text-muted text-sm">Cannot load sources — is backend running?</p>';
  }
}

async function toggleSource(id) {
  await fetch(`${API}/sources/${id}/toggle`, { method: 'POST', credentials: 'include' });
  loadSources(); loadStats();
}

/* ══════════════════════════════════════════
   STATS
══════════════════════════════════════════ */
async function loadStats() {
  try {
    const d = await fetch(`${API}/stats`).then(r => r.json());
    setText('st-jobs',  d.total_jobs || 0);
    setText('st-src',   d.active_sources || 0);
    setText('st-pr',    d.pending_requests || 0);
    setText('st-new',   d.last_scrape_new || 0);
    setText('inf-be',   '✅ Running');
    setText('inf-src',  `${d.active_sources || 0} / ${d.total_sources || 0}`);
    setText('inf-jobs', d.total_jobs || 0);
    setText('inf-ls',   d.last_scrape ? new Date(d.last_scrape).toLocaleString() : 'Never');
    setText('inf-pr',   d.pending_requests || 0);
    const pb = document.getElementById('pending-badge');
    if (pb) { pb.textContent = d.pending_requests; pb.style.display = d.pending_requests ? '' : 'none'; }
  } catch {
    setText('inf-be', '❌ Offline');
  }
}

/* ══════════════════════════════════════════
   CACHE INFO
══════════════════════════════════════════ */
async function loadCacheInfo() {
  try {
    const d = await fetch(`${API}/cache/size`).then(r => r.json());
    setText('cache-size-txt', `${d.mb} MB / 10 MB`);
    const fill = document.getElementById('cache-bar-fill');
    if (fill) fill.style.width = Math.min(d.mb / 10 * 100, 100) + '%';
  } catch {}
}

/* ══════════════════════════════════════════
   ADMIN: SCRAPE
══════════════════════════════════════════ */
async function triggerScrape() {
  const btn = document.getElementById('scrape-all-btn');
  if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Starting…'; }
  setEl('scrape-admin-status', true);
  showProgressBar(true);
  try {
    const r = await fetch(`${API}/scrape`, {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
    const d = await r.json();
    if (!d.ok) throw new Error(d.message || 'Failed to start scrape');
    toast('Scrape started — watch progress in Results tab', 'info');
  } catch (e) {
    resetSearchBtns();
    setEl('scrape-admin-status', false);
    showProgressBar(false);
    toast('Error: ' + e.message, 'error');
  }
}

async function clearCache() {
  if (!confirm('Clear all cached jobs? They will be re-collected on next scrape.')) return;
  await fetch(`${API}/jobs/clear`, { method: 'POST', credentials: 'include' });
  loadStats(); loadCacheInfo();
  toast('Cache cleared', 'info');
}

async function loadLog() {
  const el = document.getElementById('log-list');
  if (!el) return;
  try {
    const logs = await fetch(`${API}/scrape/log`).then(r => r.json());
    if (!logs.length) {
      el.innerHTML = '<p class="text-muted text-sm">No scrapes run yet. Click "Scrape All Sources Now" to start.</p>';
      return;
    }
    el.innerHTML = logs.slice(0, 10).map(l => `
      <div class="log-item">
        <div class="log-meta">
          <span class="text-sm">
            <strong style="color:var(--primary)">${l.new_added}</strong> new &nbsp;·&nbsp;
            ${l.total_scraped} scraped &nbsp;·&nbsp; ${l.sources_checked} sources &nbsp;·&nbsp;
            <span style="color:${l.errors ? 'var(--danger)' : 'var(--success)'}">${l.errors} errors</span>
          </span>
          <span class="log-time">${new Date(l.time).toLocaleString()}</span>
        </div>
        ${l.error_details && l.error_details.length
          ? `<div class="log-errors">${l.error_details.slice(0, 3).map(e => e.source + ': ' + e.error).join(' · ')}</div>`
          : ''}
      </div>`).join('');
  } catch {}
}

/* ══════════════════════════════════════════
   ADMIN: REQUESTS
══════════════════════════════════════════ */
async function loadRequests() {
  const el = document.getElementById('requests-list');
  if (!el) return;
  try {
    const reqs = await fetch(`${API}/requests`, { credentials: 'include' }).then(r => r.json());
    if (!Array.isArray(reqs)) { showAdminLocked(); return; }
    const pending = reqs.filter(r => r.status === 'pending');
    const pb = document.getElementById('pending-badge');
    if (pb) { pb.textContent = pending.length; pb.style.display = pending.length ? '' : 'none'; }
    if (!reqs.length) {
      el.innerHTML = `<div class="empty-state" style="padding:2rem">
        <span class="icon"><i class="ti ti-inbox"></i></span>
        <h3>No requests yet</h3>
        <p>User-submitted source requests will appear here.</p>
      </div>`;
      return;
    }
    el.innerHTML = reqs.slice().reverse().map(r => `
      <article class="req-card ${r.status === 'pending' ? 'pending' : ''}">
        <div class="flex gap-3">
          <div style="width:44px;height:44px;border-radius:var(--r-md);background:${r.status === 'pending' ? 'var(--warning-light)' : 'var(--primary-light)'};display:flex;align-items:center;justify-content:center;flex-shrink:0">
            <i class="ti ti-world" style="font-size:22px;color:${r.status === 'pending' ? 'var(--warning)' : 'var(--primary)'}"></i>
          </div>
          <div style="flex:1;min-width:0">
            <div style="font-family:'Poppins',sans-serif;font-size:15px;font-weight:700;margin-bottom:5px">${r.name}</div>
            <div class="flex flex-wrap gap-2 text-sm text-muted">
              <span><i class="ti ti-link"></i> ${r.url}</span>
              <span><i class="ti ti-tag"></i> ${r.source_type}</span>
              ${r.country ? `<span><i class="ti ti-map-pin"></i> ${r.country}</span>` : ''}
              ${r.email   ? `<span><i class="ti ti-mail"></i> ${r.email}</span>` : ''}
            </div>
            ${r.notes ? `<p class="text-sm text-muted mt-1">${r.notes}</p>` : ''}
          </div>
          <span class="status-badge status-${r.status === 'pending' ? 'pending' : r.status === 'approved' ? 'active' : 'inactive'}">${r.status}</span>
        </div>
        <div class="flex items-center gap-2" style="margin-top:12px;padding-top:10px;border-top:1px solid var(--border);flex-wrap:wrap;justify-content:space-between">
          <span class="text-xs text-faint">${r.submitted_at}</span>
          ${r.status === 'pending' ? `
          <div class="flex gap-2">
            <button class="btn btn-success btn-sm" onclick="adminAction('${r.id}','approve')"><i class="ti ti-check"></i> Approve</button>
            <button class="btn btn-danger btn-sm"  onclick="adminAction('${r.id}','reject')"><i class="ti ti-x"></i> Reject</button>
          </div>` : ''}
        </div>
      </article>`).join('');
  } catch {
    el.innerHTML = '<p class="text-muted text-sm">Cannot load requests.</p>';
  }
}

async function adminAction(id, act) {
  const r = await fetch(`${API}/requests/${id}/${act}`, { method: 'POST', credentials: 'include' });
  if (r.ok) {
    loadRequests(); loadSources(); loadStats();
    toast(act === 'approve' ? '✅ Source approved and added!' : 'Source rejected.', act === 'approve' ? 'success' : 'info');
  }
}

/* ══════════════════════════════════════════
   REQUEST FORM
══════════════════════════════════════════ */
async function submitRequest() {
  const name = document.getElementById('req-name').value.trim();
  const url  = document.getElementById('req-url').value.trim();
  const type = document.getElementById('req-type').value;
  if (!name || !url || !type) { toast('Fill in name, URL and type', 'warning'); return; }
  if (!url.startsWith('http')) { toast('URL must start with https://', 'warning'); return; }
  try {
    const r = await fetch(`${API}/requests`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name, url, source_type: type,
        country: document.getElementById('req-country').value,
        email:   document.getElementById('req-email').value,
        notes:   document.getElementById('req-notes').value
      })
    });
    if (!r.ok) throw new Error();
    ['req-name','req-url','req-email','req-notes'].forEach(id => { const el = document.getElementById(id); if (el) el.value = ''; });
    const ta = document.getElementById('req-type'); if (ta) ta.value = '';
    const alertEl = document.getElementById('req-alert');
    if (alertEl) { alertEl.style.display = 'flex'; setTimeout(() => alertEl.style.display = 'none', 6000); }
    toast('Request submitted! Admin will review shortly.', 'success');
  } catch {
    toast('Submission failed — is backend running?', 'error');
  }
}

/* ══════════════════════════════════════════
   SEARCH
══════════════════════════════════════════ */
async function doSearch(cacheOnly = false) {
  const positions = getSelected('position-chips');
  const fields    = getSelected('field-chips');
  if (!positions.length) { toast('Select at least one position type', 'warning'); return; }
  if (!fields.length)    { toast('Select at least one research field', 'warning'); return; }

  const sb = document.getElementById('search-btn');
  const cb = document.getElementById('cache-btn');
  if (sb) { sb.disabled = true; sb.innerHTML = `<span class="spinner"></span> ${cacheOnly ? 'Loading…' : 'Scraping…'}`; }
  if (cb) cb.disabled = true;

  goTab('results');
  if (!cacheOnly) showProgressBar(true);

  const cont = document.getElementById('results-content');
  if (cont) cont.innerHTML = Array(4).fill('<div class="skeleton"></div>').join('');

  try {
    const r = await fetch(`${API}/search`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        positions,
        fields,
        country:    document.getElementById('f-country').value,
        deadline:   document.getElementById('f-deadline').value,
        count:      document.getElementById('f-count').value,
        keywords:   document.getElementById('search-input').value.trim(),
        sort:       document.getElementById('f-sort').value,
        cache_only: cacheOnly
      })
    });
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
    allJobs = Array.isArray(data) ? data : [];
    currentPage = 1;
    renderResults();
    if (cacheOnly) { resetSearchBtns(); showProgressBar(false); }
  } catch (e) {
    if (cont) cont.innerHTML = `
      <div class="empty-state">
        <span class="icon" style="color:var(--danger)"><i class="ti ti-alert-triangle"></i></span>
        <h3>Search failed</h3>
        <p>${e.message}</p>
        <div class="empty-action"><button class="btn btn-secondary btn-sm" onclick="goTab('settings')"><i class="ti ti-settings"></i> Check Settings</button></div>
      </div>`;
    resetSearchBtns(); showProgressBar(false);
  }
}

/* ══════════════════════════════════════════
   RENDER RESULTS
══════════════════════════════════════════ */
const JOB_ICONS = {
  postdoctoral:     { icon: 'ti-microscope', bg: '#EEF2FF', color: '#4338CA' },
  phd:              { icon: 'ti-school',     bg: '#E0F2FE', color: '#0369A1' },
  internship:       { icon: 'ti-briefcase',  bg: '#FEF3C7', color: '#92400E' },
  fellowship:       { icon: 'ti-award',      bg: '#D1FAE5', color: '#065F46' },
  faculty:          { icon: 'ti-user-star',  bg: '#FEE2E2', color: '#991B1B' },
  research_scientist:{ icon: 'ti-atom',      bg: '#F0FDEF', color: '#166534' },
};
const JOB_LABELS = {
  postdoctoral: 'Postdoctoral', phd: 'PhD Position', internship: 'Internship',
  fellowship: 'Fellowship', faculty: 'Faculty', research_scientist: 'Research Scientist',
};

function renderResults() {
  const cont = document.getElementById('results-content');
  if (!cont) return;

  if (!allJobs.length) {
    cont.innerHTML = `<div class="empty-state">
      <span class="icon"><i class="ti ti-mood-empty"></i></span>
      <h3>No positions found</h3>
      <p>Try broader filters, or use <strong>Scrape All Sources</strong> in Admin to collect fresh jobs.</p>
    </div>`;
    return;
  }

  const total = allJobs.length;
  const pages = Math.ceil(total / PER_PAGE);
  const slice = allJobs.slice((currentPage - 1) * PER_PAGE, currentPage * PER_PAGE);

  // Update tab badge
  const rct = document.getElementById('results-badge');
  if (rct) { rct.textContent = total; rct.style.display = ''; }

  let jobsHtml = '';
  if (viewMode === 'card') {
    jobsHtml = slice.map(j => {
      const ic = JOB_ICONS[j.position_type] || { icon: 'ti-briefcase', bg: '#EEF2FF', color: '#4338CA' };
      return `
      <article class="job-card">
        <div class="job-card-top">
          <div class="job-icon" style="background:${ic.bg}">
            <i class="ti ${ic.icon}" style="color:${ic.color}"></i>
          </div>
          <div class="job-info">
            <h3 class="job-title">${j.job_title}</h3>
            <div class="job-meta">
              ${j.university || j.institute ? `<span class="job-meta-item"><i class="ti ti-building"></i> ${j.university || j.institute}</span>` : ''}
              ${j.location ? `<span class="job-meta-item"><i class="ti ti-map-pin"></i> ${j.location}</span>` : ''}
              ${j.pi       ? `<span class="job-meta-item"><i class="ti ti-user"></i> PI: ${j.pi}</span>` : ''}
            </div>
            <div class="job-badges">
              <span class="badge badge-type">${JOB_LABELS[j.position_type] || j.position_type || 'Position'}</span>
              ${j.field   ? `<span class="badge badge-field">${j.field.replace(/_/g, ' ')}</span>` : ''}
              ${j.country ? `<span class="badge badge-country">🌍 ${j.country}</span>` : ''}
            </div>
          </div>
        </div>
        ${j.summary ? `<p class="job-summary">${j.summary}</p>` : ''}
        <div class="job-footer">
          <span class="job-deadline"><i class="ti ti-calendar"></i> ${j.last_date ? 'Deadline: ' + j.last_date : 'Open / rolling'}</span>
          <div class="flex items-center gap-2">
            <span class="job-source">${j.source || ''}</span>
            <a class="job-link" href="${j.link}" target="_blank" rel="noopener">
              View <i class="ti ti-external-link" style="font-size:13px"></i>
            </a>
          </div>
        </div>
      </article>`;
    }).join('');
  } else {
    jobsHtml = `
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr>
            <th>Title</th><th>Institution</th><th>Type</th>
            <th>Country</th><th>Deadline</th><th>Source</th><th>Link</th>
          </tr></thead>
          <tbody>
            ${slice.map(j => `<tr>
              <td><strong>${j.job_title}</strong>${j.pi ? `<br><small class="text-faint">PI: ${j.pi}</small>` : ''}</td>
              <td>${j.university || j.institute || '—'}<br><small class="text-faint">${j.location || ''}</small></td>
              <td><span class="badge badge-type">${JOB_LABELS[j.position_type] || j.position_type}</span></td>
              <td>${j.country || '—'}</td>
              <td style="white-space:nowrap">${j.last_date || 'Open'}</td>
              <td class="text-faint text-xs">${j.source || ''}</td>
              <td><a href="${j.link}" target="_blank" class="job-link btn-xs">View</a></td>
            </tr>`).join('')}
          </tbody>
        </table>
      </div>`;
  }

  // Build pagination
  let pagerHtml = '';
  if (pages > 1) {
    const nums = Array.from({ length: pages }, (_, i) => i + 1)
      .filter(n => Math.abs(n - currentPage) <= 2 || n === 1 || n === pages)
      .reduce((a, n, i, arr) => { if (i > 0 && n - arr[i - 1] > 1) a.push('…'); a.push(n); return a; }, []);
    pagerHtml = `<nav class="pagination" aria-label="Pagination">
      ${currentPage > 1 ? `<button class="page-btn" onclick="goPage(${currentPage - 1})"><i class="ti ti-chevron-left"></i></button>` : ''}
      ${nums.map(n => n === '…'
        ? `<button class="page-btn" disabled>…</button>`
        : `<button class="page-btn ${n === currentPage ? 'active' : ''}" onclick="goPage(${n})">${n}</button>`
      ).join('')}
      ${currentPage < pages ? `<button class="page-btn" onclick="goPage(${currentPage + 1})"><i class="ti ti-chevron-right"></i></button>` : ''}
    </nav>`;
  }

  cont.innerHTML = `
    <div class="results-header">
      <div class="results-count">${total} positions found <span>· page ${currentPage} of ${pages || 1}</span></div>
      <div class="results-actions">
        <div class="view-toggle">
          <button class="view-btn ${viewMode === 'card' ? 'active' : ''}" onclick="setView('card')" title="Card view"><i class="ti ti-layout-cards"></i></button>
          <button class="view-btn ${viewMode === 'table' ? 'active' : ''}" onclick="setView('table')" title="Table view"><i class="ti ti-table"></i></button>
        </div>
        <button class="btn btn-secondary btn-sm" onclick="downloadCSV()"><i class="ti ti-download"></i> CSV</button>
        <button class="btn btn-secondary btn-sm" onclick="downloadJSON()"><i class="ti ti-download"></i> JSON</button>
        <button class="btn btn-secondary btn-sm" onclick="goTab('search')"><i class="ti ti-adjustments"></i> Edit</button>
      </div>
    </div>
    ${jobsHtml}
    ${pagerHtml}`;
}

function setView(mode) { viewMode = mode; renderResults(); }
function goPage(n) { currentPage = n; renderResults(); window.scrollTo({ top: 0, behavior: 'smooth' }); }

/* ══════════════════════════════════════════
   DOWNLOADS
══════════════════════════════════════════ */
function downloadCSV() {
  const cols = ['job_title','position_type','field','university','location','country','pi','last_date','source','link','summary'];
  const rows = allJobs.map(j => cols.map(c => `"${(j[c] || '').toString().replace(/"/g, '""')}"`).join(','));
  triggerDownload(new Blob([[cols.join(','), ...rows].join('\n')], { type: 'text/csv' }), 'academiq_jobs.csv');
}
function downloadJSON() {
  triggerDownload(new Blob([JSON.stringify(allJobs, null, 2)], { type: 'application/json' }), 'academiq_jobs.json');
}
function triggerDownload(blob, name) {
  const a = Object.assign(document.createElement('a'), { href: URL.createObjectURL(blob), download: name });
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/* ══════════════════════════════════════════
   SETTINGS
══════════════════════════════════════════ */
async function loadConfigForm() {
  try {
    const c = await fetch(`${API}/config`, { credentials: 'include' }).then(r => r.json());
    setVal('cfg-ae',   c.admin_email || '');
    setVal('cfg-sh',   c.smtp_host   || 'smtp-mail.outlook.com');
    setVal('cfg-sp',   c.smtp_port   || 587);
    setVal('cfg-su',   c.smtp_user   || '');
    const pwEl = document.getElementById('cfg-pw');
    if (pwEl) pwEl.placeholder = c.smtp_configured ? '(saved — enter to change)' : 'Your SMTP password';
    setVal('cfg-int',  c.auto_scrape_interval_minutes || 180);
    const autoEl = document.getElementById('cfg-auto');
    if (autoEl) autoEl.value = c.auto_scrape === false ? 'false' : 'true';
    setVal('cfg-max',  c.max_jobs_per_source || 50);
  } catch {}
}

async function saveConfig() {
  const data = {
    admin_email:   getVal('cfg-ae'),
    smtp_host:     getVal('cfg-sh'),
    smtp_port:     parseInt(getVal('cfg-sp')) || 587,
    smtp_user:     getVal('cfg-su'),
    auto_scrape:   getVal('cfg-auto') !== 'false',
    auto_scrape_interval_minutes: parseInt(getVal('cfg-int')) || 180,
    max_jobs_per_source: parseInt(getVal('cfg-max')) || 50,
  };
  const pw = getVal('cfg-pw');
  if (pw) data.smtp_password = pw;
  try {
    await fetch(`${API}/config`, {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data)
    });
    const alertEl = document.getElementById('cfg-alert');
    if (alertEl) { alertEl.style.display = 'flex'; setTimeout(() => alertEl.style.display = 'none', 4000); }
    loadConfigForm();
    toast('Settings saved', 'success');
  } catch { toast('Save failed — is backend running?', 'error'); }
}

async function testEmail() {
  const r = await fetch(`${API}/test-email`, { method: 'POST', credentials: 'include' });
  const d = await r.json();
  const el = document.getElementById('email-result');
  if (!el) return;
  el.style.display = 'flex';
  el.className = `alert ${d.ok ? 'alert-success' : 'alert-error'}`;
  el.innerHTML = `<i class="ti ${d.ok ? 'ti-circle-check' : 'ti-alert-circle'}"></i>
    ${d.ok ? 'Test email sent! Check your inbox.' : (d.error || 'Failed — check SMTP settings.')}`;
}

async function changePassword() {
  const cur = getVal('pw-current');
  const nw  = getVal('pw-new');
  const cnf = getVal('pw-confirm');
  const el  = document.getElementById('pw-result');
  if (!el) return;
  el.style.display = 'flex';

  if (nw !== cnf) { el.className = 'alert alert-error'; el.innerHTML = '<i class="ti ti-alert-circle"></i> Passwords do not match'; return; }
  if (nw.length < 6) { el.className = 'alert alert-error'; el.innerHTML = '<i class="ti ti-alert-circle"></i> Minimum 6 characters required'; return; }

  try {
    const r = await fetch(`${API}/admin/change-password`, {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ current: cur, new: nw })
    });
    const d = await r.json();
    el.className = `alert ${d.ok ? 'alert-success' : 'alert-error'}`;
    el.innerHTML = `<i class="ti ${d.ok ? 'ti-circle-check' : 'ti-alert-circle'}"></i> ${d.ok ? 'Password changed successfully!' : d.error || 'Failed'}`;
    if (d.ok) { ['pw-current','pw-new','pw-confirm'].forEach(id => setVal(id, '')); toast('Password changed', 'success'); }
  } catch { el.className = 'alert alert-error'; el.innerHTML = '<i class="ti ti-alert-circle"></i> Request failed'; }
}

/* ══════════════════════════════════════════
   HELPERS
══════════════════════════════════════════ */
function setText(id, val) { const el = document.getElementById(id); if (el) el.textContent = val; }
function setVal(id, val)  { const el = document.getElementById(id); if (el) el.value = val; }
function getVal(id)        { const el = document.getElementById(id); return el ? el.value.trim() : ''; }
function setEl(id, show)   { const el = document.getElementById(id); if (el) el.style.display = show ? '' : 'none'; }

/* ══════════════════════════════════════════
   INIT
══════════════════════════════════════════ */
async function init() {
  initTheme();
  connectSSE();

  // Restore admin session
  try {
    const me = await fetch(`${API}/admin/me`, { credentials: 'include' }).then(r => r.json());
    if (me.logged_in) { isAdmin = true; onAdminLogin(me.email); }
  } catch {}

  loadSources();
  loadStats();
  setInterval(loadStats, 30000);

  // Modal close on overlay click
  const overlay = document.getElementById('login-modal');
  if (overlay) overlay.addEventListener('click', e => { if (e.target === overlay) closeLoginModal(); });

  // Enter key on password field
  const pwField = document.getElementById('login-pw');
  if (pwField) pwField.addEventListener('keydown', e => { if (e.key === 'Enter') doLogin(); });
}

document.addEventListener('DOMContentLoaded', init);

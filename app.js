// The endless feed: tonight's films, then "Coming soon" and the next day's, for as long as theaters have announced.
// The templates and date rules are in listing.js.
const API_BASE = window.RERUN_API_BASE || '';
const apiUrl = (pathname) => `${API_BASE}${pathname}`;
const $ = (selector, root = document) => root.querySelector(selector);
const page = document.body.dataset.page;
const params = new URLSearchParams(location.search);
const calm = matchMedia('(prefers-reduced-motion: reduce)');
// A film opened by link: ?screening= (older links and the weekly email), or the film's own page.
let linkedScreening = params.get('screening') || '';
let screenings = [];
let feedMeta = null;

const stored = (key, fallback) => { try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch (error) { return fallback; } };
const store = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch (error) { /* private mode */ } };

// Where this visit came from: a ?src= link we posted, or the referring site. Kept for the tab, never tied to a person.
const REFERRERS = { 'instagram.com': 'instagram', 'reddit.com': 'reddit', 'letterboxd.com': 'letterboxd', 'google.com': 'search', 'bing.com': 'search', 'duckduckgo.com': 'search', 'facebook.com': 'facebook', 'tiktok.com': 'tiktok', 't.co': 'x' };
const visitSource = (() => {
  try {
    const stored = sessionStorage.getItem('rerun-source');
    if (stored) return stored;
    let source = (new URLSearchParams(location.search).get('src') || '').toLowerCase();
    if (!/^[a-z0-9-]{1,24}$/.test(source)) {
      const host = document.referrer ? new URL(document.referrer).hostname.replace(/^(www|l|m|old|lm)\./, '') : '';
      source = host === location.hostname ? 'direct' : REFERRERS[host] || (host ? 'other' : 'direct');
    }
    sessionStorage.setItem('rerun-source', source);
    track('visit');
    return source;
  } catch (error) { return 'direct'; }
})();
function track(event, venue = '') {
  if (!navigator.sendBeacon) return;
  let source = 'direct';
  try { source = sessionStorage.getItem('rerun-source') || source; } catch (error) { /* private mode */ }
  navigator.sendBeacon(apiUrl('/api/event'), new Blob([JSON.stringify({ event, source, venue: slug(venue) })], { type: 'application/json' }));
}

const savedIds = stored('rerun-saved', []);
const state = {
  view: params.get('view') === 'saved' ? 'saved' : 'browse',
  start: (location.pathname.match(/^\/day\/(\d{4}-\d{2}-\d{2})/) || [])[1] || '',
  query: '', venue: '', filmOnly: false,
  showOc: stored('rerun-show-oc', 0) === 1,
  saved: new Set(Array.isArray(savedIds) ? savedIds : [])
};

const feed = $('#feed');
const rail = $('#rail');
const sentinel = $('#sentinel');
const intermission = $('#intermission');
const dialog = $('#screening-dialog');
const dialogContent = $('#dialog-content');
const toast = $('#toast');

// "Satantango" finds "Sátántangó", and a straight apostrophe finds a curly one.
function fold(value) {
  return String(value || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[‘’]/g, "'").toLowerCase();
}

const matchesQuery = (item, query) => !query || [item.title, item.director, item.venue, item.genre, item.format, item.notes, item.sourceName].some((field) => fold(field).includes(query));

function visibleItems() {
  const upcoming = screenings.filter((item) => isUpcoming(item));
  if (state.view === 'saved') return upcoming.filter((item) => state.saved.has(item.id));
  const query = fold(state.query.trim());
  return upcoming.filter((item) => (state.showOc || !OC_VENUES.has(item.venue))
    && (!state.filmOnly || FILM_PRINT.test(item.format || ''))
    && (!state.venue || item.venue === state.venue) && matchesQuery(item, query));
}

// ---- The feed -------------------------------------------------------------------------------------------------

let days = new Map();
let waiting = []; // days not on the page yet
const filtered = () => Boolean(state.query.trim() || state.venue || state.filmOnly);
const plainFeed = () => state.view === 'browse' && !filtered();

function renderFeed() {
  if (!feed || !feedMeta) return;
  const today = todayKey();
  days = groupByDay(visibleItems());
  const keys = [...days.keys()];
  // A search or filter looks at everything; otherwise start at the chosen day.
  waiting = plainFeed() && state.start ? keys.filter((key) => key >= state.start) : [...keys];
  $('.browse').after(intermission); // keep the form while the feed around it is replaced
  $('#next-day')?.remove();
  const pageHead = page === 'day' && $('.page-head');
  if (pageHead) {
    pageHead.hidden = !plainFeed();
    if (waiting[0]) pageHead.innerHTML = `<h1>${dayText(waiting[0], { weekday: 'long' })}, <em>${dayText(waiting[0], { month: 'long', day: 'numeric' })}</em></h1><p>${daySummary(days.get(waiting[0]))} in Los Angeles</p>`;
  }
  feed.replaceChildren();
  if (state.view === 'saved') feed.insertAdjacentHTML('beforeend', `<header class="page-head"><h1>Saved <em>for later.</em></h1><p>${keys.length ? 'Kept on this device, soonest first.' : 'Tap the heart on any film and it waits for you here.'}</p></header>`);
  else if (!keys.length) feed.insertAdjacentHTML('beforeend', '<div class="empty"><h2>Nothing matches that.</h2><p>Try another film or theater, or clear the filters.</p><button class="button" type="button" id="clear-filters">Clear the filters</button></div>');
  else if (filtered()) feed.insertAdjacentHTML('beforeend', `<p class="matches">${plural([...days.values()].flat().length, 'listing')} on ${plural(keys.length, 'day')}</p>`);
  else if (!state.start && keys[0] !== today) feed.insertAdjacentHTML('beforeend', '<p class="matches">That’s everything for tonight.</p>');
  appendDay({ head: !(pageHead && plainFeed()), enter: false });
  rail.innerHTML = railHtml(keys, today);
  rail.hidden = state.view === 'saved' || !keys.length;
  setActiveDay(waiting.length || keys.length ? feed.querySelector('.day')?.dataset.day : '');
  document.body.dataset.view = state.view;
  document.querySelectorAll('[data-nav="saved"]').forEach((link) => (state.view === 'saved' ? link.setAttribute('aria-current', 'page') : link.removeAttribute('aria-current')));
  watchEnd();
}

function appendDay({ head = true, enter = true } = {}) {
  const key = waiting.shift();
  $('#feed-end').hidden = waiting.length > 0 || !days.size || state.view === 'saved';
  if (!key) return;
  const soon = Boolean(feed.querySelector('.day')) && state.view === 'browse';
  feed.insertAdjacentHTML('beforeend', dayHtml(key, days.get(key), { today: todayKey(), saved: state.saved, soon, head }));
  const section = feed.lastElementChild;
  if (enter) {
    section.classList.add('is-entering');
    section.querySelectorAll('.day-head, .film').forEach((element) => arrivals.observe(element));
  }
  dayWatch.observe(section);
  // The newsletter is the intermission after the second day, so an endless page never buries it.
  if (plainFeed() && feed.querySelectorAll('.day').length === 2) section.after(intermission);
}

// Fetch the next day a screen early, so the scroll never stops.
const endWatch = new IntersectionObserver(([entry]) => {
  if (!entry.isIntersecting || !waiting.length) return;
  appendDay();
  watchEnd();
}, { rootMargin: '0px 0px 900px' });
// Observing again reports the sentinel afresh, so a short day pulls in the one after it.
function watchEnd() { endWatch.unobserve(sentinel); endWatch.observe(sentinel); }

const arrivals = new IntersectionObserver((entries) => entries.forEach((entry) => {
  if (!entry.isIntersecting) return;
  entry.target.classList.add('is-in');
  arrivals.unobserve(entry.target);
}), { rootMargin: '0px 0px -8%' });

// The day under the middle of the screen is the day you're on: the strip and the address follow it.
const dayWatch = new IntersectionObserver((entries) => {
  const current = entries.find((entry) => entry.isIntersecting && entry.target.isConnected);
  if (current) setActiveDay(current.target.dataset.day, true);
}, { rootMargin: '-45% 0px -54%' });

function setActiveDay(key, scrolled = false) {
  if (!key) return;
  rail.querySelector('[aria-current]')?.removeAttribute('aria-current');
  const link = rail.querySelector(`[data-day="${key}"]`);
  if (!link) return;
  link.setAttribute('aria-current', 'date');
  rail.scrollTo({ left: link.offsetLeft - rail.clientWidth / 2 + link.offsetWidth / 2, behavior: scrolled && !calm.matches ? 'smooth' : 'auto' });
  if (scrolled && plainFeed() && !dialog.open) history.replaceState(null, '', key === todayKey() ? '/' : dayPath(key));
}

function goToDay(key) {
  const section = document.getElementById(`day-${key}`);
  if (!section) { state.start = key; renderFeed(); }
  (section || $('.browse')).scrollIntoView({ behavior: section && !calm.matches ? 'smooth' : 'auto' });
  setActiveDay(key, true);
}

// ---- The next film to start -----------------------------------------------------------------------------------

function renderNextUp() {
  const box = $('#next-up');
  if (!box) return;
  const items = screenings.filter((item) => state.showOc || !OC_VENUES.has(item.venue));
  const html = nextUpHtml(items, todayKey(), new Date());
  if (box.dataset.html !== html) { box.dataset.html = html; box.innerHTML = html; }
  const label = $('[data-starts]', box);
  if (!label) return;
  const minutes = Math.ceil((new Date(label.dataset.starts) - Date.now()) / 60000);
  const hours = Math.floor(minutes / 60);
  label.textContent = minutes > 720 ? 'Next up' : `Next up in ${hours ? `${hours} hr ` : ''}${minutes % 60 || !hours ? `${minutes % 60} min` : ''}`.trim();
}

// ---- Status ---------------------------------------------------------------------------------------------------

function formatCheckedAt(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const minutes = Math.max(0, Math.round((Date.now() - date.getTime()) / 60000));
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.round(hours / 24)}d ago`;
}

// Hourly builds only redeploy when listings change or every 3 hours, so a healthy feed can be up to ~4h old.
const FEED_STALE_MS = 4 * 36e5;
function feedIsOld(meta = {}) {
  const at = Date.parse(meta.lastRefresh || meta.updatedAt || '');
  return Number.isFinite(at) && Date.now() - at > FEED_STALE_MS;
}

function feedStatus(meta = {}) {
  const checked = formatCheckedAt(meta.lastRefresh);
  const lastVerified = formatCheckedAt(meta.lastVerifiedAt);
  if (meta.servingLastVerifiedSnapshot) return `Listings from ${lastVerified || 'the last update'} · updating now`;
  if (feedIsOld(meta)) return `Listings may be out of date · last updated ${checked}`;
  if (meta.refreshStatus === 'ok' && !meta.stale) return checked ? `Updated ${checked}` : 'Live listings';
  if (meta.refreshStatus === 'degraded') return `Some theaters not updated${checked ? ` · ${checked}` : ''}`;
  if (meta.refreshStatus === 'error') return `Listings may be out of date${checked ? ` · last updated ${checked}` : ''}`;
  return 'Live listings';
}

function showFeedStatus() {
  const element = $('#status');
  if (!element || !feedMeta) return;
  element.textContent = feedStatus(feedMeta);
  element.dataset.tone = feedMeta.servingLastVerifiedSnapshot || feedIsOld(feedMeta) || feedMeta.stale ? 'stale' : '';
}

function updateSavedCount() {
  const count = screenings.filter((item) => state.saved.has(item.id) && isUpcoming(item)).length;
  document.querySelectorAll('.saved-count').forEach((element) => { element.textContent = count; element.hidden = !count; });
}

let toastTimer;
function showToast(message) {
  toast.textContent = message;
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 2400);
}

// ---- One screening --------------------------------------------------------------------------------------------

const screeningById = (id) => screenings.find((item) => item.id === id);
const showsWith = (item) => (groupByDay(screenings).get(dayKey(item)) || []).find((shows) => shows.includes(item)) || [item];

/** Runs a change as a view transition, so the poster grows out of its place in the feed. */
function morph(from, change, to) {
  if (!document.startViewTransition || calm.matches || !from) { change(); return; }
  from.style.viewTransitionName = 'poster';
  const transition = document.startViewTransition(() => {
    from.style.viewTransitionName = '';
    change();
    const target = to();
    if (target) target.style.viewTransitionName = 'poster';
  });
  transition.finished.finally(() => { const target = to(); if (target) target.style.viewTransitionName = ''; });
}

let openedFrom = null; // where the open film sits, and the address to go back to
function openDetails(id, card) {
  const item = screeningById(id);
  if (!item) return false;
  const shows = showsWith(item);
  openedFrom = { id: shows[0].id, url: /^\/screening\//.test(location.pathname) || linkedScreening ? '/' : location.pathname + location.search };
  morph(card && $('.poster', card), () => {
    dialogContent.innerHTML = detailHtml(shows, { saved: state.saved, items: screenings.filter((show) => isUpcoming(show)) });
    dialog.showModal();
    dialog.scrollTop = 0;
  }, () => $('.poster', dialog));
  history.replaceState(null, '', screeningPath(item));
  return true;
}

function closeDetails() {
  const card = feed && [...feed.querySelectorAll('.film .poster')].find((poster) => poster.dataset.open === openedFrom?.id);
  morph(card && $('.poster', dialog), () => dialog.close(), () => card);
}

function toggleSaved(id) {
  const item = screeningById(id);
  if (!item) return;
  const isSaved = !state.saved.has(id);
  if (isSaved) { state.saved.add(id); track('save', item.venue); } else state.saved.delete(id);
  store('rerun-saved', [...state.saved]);
  showToast(isSaved ? `${item.title} saved` : `${item.title} removed`);
  document.querySelectorAll('[data-save]').forEach((button) => {
    if (button.dataset.save !== id) return;
    button.setAttribute('aria-pressed', String(isSaved));
    if (button.matches('.button')) button.textContent = isSaved ? 'Saved' : 'Save';
  });
  updateSavedCount();
  if (state.view === 'saved') renderFeed();
}

function calendarValue(date) {
  return date.toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, '');
}

function icsEscape(value) {
  return String(value ?? '')
    .replace(/\\/g, '\\\\')
    .replace(/\r?\n/g, '\\n')
    .replace(/;/g, '\\;')
    .replace(/,/g, '\\,');
}

function downloadCalendar(id) {
  const item = screeningById(id);
  if (!item) return;
  // startAt carries Los Angeles time with its offset, so it is right wherever the visitor is.
  const start = new Date(item.startAt);
  const times = hasTime(item)
    ? [`DTSTART:${calendarValue(start)}`, `DTEND:${calendarValue(new Date(start.getTime() + (item.runtime || 120) * 60000))}`]
    : [`DTSTART;VALUE=DATE:${dayKey(item).replace(/-/g, '')}`, `DTEND;VALUE=DATE:${addDays(dayKey(item), 1).replace(/-/g, '')}`];
  const ics = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Rerun//Screening//EN', 'BEGIN:VEVENT', `UID:${icsEscape(item.id)}@rerun.app`, `DTSTAMP:${calendarValue(new Date())}`, ...times, `SUMMARY:${icsEscape(`${item.title} at ${item.venue}`)}`, `LOCATION:${icsEscape(item.address ? `${item.venue}, ${item.address}` : item.venue)}`, `DESCRIPTION:${icsEscape(`${known(item.synopsis)} Tickets: ${ticketUrl(item)}`.trim())}`, 'END:VEVENT', 'END:VCALENDAR'].join('\r\n');
  const url = URL.createObjectURL(new Blob([ics], { type: 'text/calendar' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = `${item.id}-rerun.ics`;
  link.click();
  URL.revokeObjectURL(url);
  track('calendar_add', item.venue);
  showToast('Calendar file downloaded');
}

async function shareScreening(id) {
  const item = screeningById(id);
  if (!item) return;
  const url = `${SITE}${screeningPath(item)}`;
  try {
    if (navigator.share) await navigator.share({ title: `${item.title} · Rerun`, text: `${item.title} is playing at ${item.venue}.`, url });
    else { await navigator.clipboard.writeText(url); showToast('Link copied'); }
    track('share', item.venue);
  } catch (error) {
    if (error.name !== 'AbortError') showToast('Could not share this screening');
  }
}

// ---- Wiring ---------------------------------------------------------------------------------------------------

document.addEventListener('click', (event) => {
  const target = event.target;
  const plain = !event.ctrlKey && !event.metaKey && !event.shiftKey && event.button === 0;
  const ticket = target.closest('[data-ticket]');
  if (ticket) { track('ticket_click', ticket.dataset.ticket); return; }
  const save = target.closest('[data-save]');
  if (save) { toggleSaved(save.dataset.save); return; }
  const add = target.closest('[data-calendar]');
  if (add) { downloadCalendar(add.dataset.calendar); return; }
  const share = target.closest('[data-share]');
  if (share) { shareScreening(share.dataset.share); return; }
  // Links open their own page in a new tab, without scripts, or where there is no feed.
  const open = target.closest('[data-open]');
  if (open && plain && feed && openDetails(open.dataset.open, open.closest('.film') || open.parentElement)) { event.preventDefault(); return; }
  const day = target.closest('#rail [data-day]');
  if (day && plain && feedMeta) { event.preventDefault(); goToDay(day.dataset.day); return; }
  const saved = target.closest('[data-nav="saved"]');
  if (saved && plain && feed && feedMeta) {
    event.preventDefault();
    state.view = state.view === 'saved' ? 'browse' : 'saved';
    history.replaceState(null, '', state.view === 'saved' ? '/?view=saved' : '/');
    renderFeed();
    scrollTo(0, 0);
    return;
  }
  const toggle = target.closest('[data-toggle]');
  if (toggle) {
    state[toggle.dataset.toggle] = !state[toggle.dataset.toggle];
    store('rerun-show-oc', state.showOc ? 1 : 0);
    syncFilters();
    renderFeed();
    return;
  }
  if (target.closest('#clear-filters')) {
    Object.assign(state, { query: '', venue: '', filmOnly: false });
    $('#search').value = '';
    syncFilters();
    renderFeed();
    return;
  }
  if (target.closest('.dialog-close') || target === dialog) closeDetails();
});

function syncFilters() {
  document.querySelectorAll('[data-toggle]').forEach((button) => button.setAttribute('aria-pressed', String(state[button.dataset.toggle])));
  const select = $('#venue');
  if (!select) return;
  const venues = [...new Set(screenings.filter((item) => isUpcoming(item) && (state.showOc || !OC_VENUES.has(item.venue))).map((item) => item.venue))].sort();
  if (!venues.includes(state.venue)) state.venue = '';
  select.replaceChildren(new Option('All theaters', ''), ...venues.map((venue) => new Option(venue, venue)));
  select.value = state.venue;
}

$('#search')?.addEventListener('input', (event) => { state.query = event.target.value; renderFeed(); });
$('#venue')?.addEventListener('change', (event) => { state.venue = event.target.value; renderFeed(); });
dialog.addEventListener('cancel', (event) => { event.preventDefault(); closeDetails(); });
dialog.addEventListener('close', () => { if (openedFrom) history.replaceState(null, '', openedFrom.url); });

$('#newsletter-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = $('#form-message');
  message.textContent = 'Joining the list…';
  try {
    const response = await fetch(apiUrl('/api/notify'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ email: form.email.value, website: form.website.value })
    });
    const payload = await response.json();
    message.textContent = response.ok ? payload.message : payload.error || 'That didn’t go through. Try again in a minute.';
    if (!response.ok) return;
    track('signup');
    form.reset();
  } catch (error) {
    message.textContent = 'That didn’t go through. Try again in a minute.';
  }
});

let retryDelay = 5000;
async function loadScreenings() {
  try {
    const response = await fetch(apiUrl('/api/screenings?city=los-angeles&limit=500'), { headers: { Accept: 'application/json' } });
    if (!response.ok) throw new Error(`Listings answered ${response.status}`);
    const payload = await response.json();
    screenings = (payload.data || []).filter((item) => item.startAt && item.title);
    feedMeta = payload.meta || {};
  } catch (error) {
    if ($('#status')) $('#status').textContent = 'Reconnecting to the listings';
    setTimeout(loadScreenings, retryDelay);
    retryDelay = Math.min(retryDelay * 2, 300000);
    return;
  }
  syncFilters();
  showFeedStatus();
  updateSavedCount();
  renderNextUp();
  renderFeed();
  document.querySelectorAll('[data-page] main:not(:has(#feed)) [data-save]').forEach((button) => {
    button.setAttribute('aria-pressed', String(state.saved.has(button.dataset.save)));
    if (state.saved.has(button.dataset.save) && button.matches('.button')) button.textContent = 'Saved';
  });
  if (page === 'calendar' && state.showOc) $('#calendar').innerHTML = calendarHtml(visibleItems(), todayKey());
  if (linkedScreening) { openDetails(linkedScreening); linkedScreening = ''; }
}
loadScreenings();

// Pages built an hour ago can still list a show that has started since.
function dropStarted() {
  if (feed) return; // the feed redraws itself
  document.querySelectorAll('[data-until]').forEach((entry) => {
    if (new Date(entry.dataset.until) >= Date.now()) return;
    const list = entry.closest('.day');
    entry.remove();
    if (list && !list.querySelector('.film, .pair')) list.remove();
  });
}
dropStarted();
setInterval(() => { showFeedStatus(); renderNextUp(); dropStarted(); }, 60000);

if ('serviceWorker' in navigator && location.protocol !== 'file:') {
  addEventListener('load', () => navigator.serviceWorker.register('/service-worker.js?v=20261102-logo'));
}

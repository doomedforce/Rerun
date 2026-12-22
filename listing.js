// What a listing looks like and which day it belongs to. The browser and prerender.js both use this file,
// so the pages Google reads and the ones people see are the same.
const SITE = 'https://1rerun.com';
const LA = 'America/Los_Angeles';
// Off by default: Rerun is a Los Angeles guide; these venues are a drive away.
const OC_VENUES = new Set(['The Frida Cinema', 'Lido Theater']);
// Theaters whose neighborhoods touch, so two films can share an evening on foot.
const WALKABLE = { 'East Hollywood': 'Los Feliz' };
const FILM_PRINT = /\b(?:35|70)\s?mm\b/i;

const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
// The feed fills gaps with placeholders ("Not listed", "—"); show nothing instead.
const known = (value) => { const text = String(value || '').trim(); return /^(?:—|(?:director |format )?not listed)$/i.test(text) ? '' : text; };
const slug = (text) => String(text || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 48);
// The same film, however a theater types its apostrophes.
const filmKey = (item) => item.title.toLowerCase().replace(/['’]/g, '');
const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;

const todayKey = (now = new Date()) => new Intl.DateTimeFormat('en-CA', { timeZone: LA, year: 'numeric', month: '2-digit', day: '2-digit' }).format(now);
const dayKey = (item) => String(item.startAt || '').slice(0, 10);
// Days are plain calendar dates, so they are read and printed in UTC: no zone can move them.
const dayDate = (key) => new Date(`${key}T12:00:00Z`);
const addDays = (key, count) => new Date(dayDate(key).getTime() + count * 864e5).toISOString().slice(0, 10);
const dayText = (key, options) => dayDate(key).toLocaleDateString('en-US', { timeZone: 'UTC', ...options });
const longDate = (key) => dayText(key, { weekday: 'long', month: 'long', day: 'numeric' });
function dayName(key, today) {
  return key === today ? 'Tonight' : key === addDays(today, 1) ? 'Tomorrow' : dayText(key, { weekday: 'long' });
}

const hasTime = (item) => /^\d/.test(item.time || '');
// A show without a posted time is stored at noon, so it stays up until its day ends.
const isUpcoming = (item, now = new Date()) => (hasTime(item) ? new Date(item.startAt) >= now : dayKey(item) >= todayKey(now));

/** Same film, same theater, same day: one listing with several times. Returns Map(day → listings), in order,
    with shows that have no posted time at the end of their day. */
function groupByDay(items) {
  const days = new Map();
  const order = (a, b) => dayKey(a).localeCompare(dayKey(b)) || hasTime(b) - hasTime(a) || new Date(a.startAt) - new Date(b.startAt);
  [...items].sort(order).forEach((item) => {
    const key = dayKey(item);
    if (!days.has(key)) days.set(key, new Map());
    const day = days.get(key);
    const film = `${item.venue}|${item.title.toLowerCase()}`;
    if (day.has(film)) day.get(film).push(item); else day.set(film, [item]);
  });
  return new Map([...days].map(([key, films]) => [key, [...films.values()]]));
}

const screeningPath = (item) => `/screening/${encodeURIComponent(item.id)}`;
const theaterPath = (venue) => `/theater/${slug(venue)}`;
const dayPath = (key) => `/day/${key}`;
const ticketUrl = (item) => item.ticketUrl || item.sourceUrl || '#';
const credits = (item) => [known(item.director), known(item.year)].filter(Boolean).join(', ');

function ticketLabel(item) {
  const noAdvance = /\b(?:no advance (?:tickets?|reservations?)|first[- ]come|sold out|tickets? unavailable)\b/i.test(`${item.notes || ''} ${item.synopsis || ''}`);
  return noAdvance || item.ticketStatus === 'details' ? 'Event details' : 'Get tickets';
}

// With no artwork the title is the poster.
function posterHtml(item, eager = false) {
  if (item.image) return `<img src="${escapeHtml(item.image)}" alt="${escapeHtml(item.title)} film still"${eager ? '' : ' loading="lazy"'} decoding="async">`;
  const size = item.title.length > 44 ? ' is-long' : item.title.length > 18 ? '' : ' is-short';
  return `<span class="poster-type${size}"><b>${escapeHtml(item.title).replaceAll("/", "/<wbr>")}</b><i>${escapeHtml(item.venue)}</i></span>`;
}

/** Minutes from the end of one film to the start of another, or null when you couldn't do both. Uses only posted
    run times and leaves room for trailers: 15 minutes in the same building, 30 on foot. */
function gapBetween(first, second) {
  if (!first.runtime || !hasTime(first) || !hasTime(second) || filmKey(first) === filmKey(second)) return null;
  const area = (item) => WALKABLE[item.neighborhood] || item.neighborhood;
  const sameTheater = first.venue === second.venue;
  if (!sameTheater && (OC_VENUES.has(first.venue) || !area(first) || area(first) !== area(second))) return null;
  const gap = Math.round((new Date(second.startAt) - new Date(first.startAt)) / 60000) - first.runtime;
  return gap >= (sameTheater ? 15 : 30) && gap <= 90 ? gap : null;
}

/** Every pair of films in one day that can be seen back to back, each pair once, at its shortest wait. */
function doubleFeatures(items) {
  const best = new Map();
  for (const first of items) for (const second of items) {
    const gap = gapBetween(first, second);
    if (gap === null) continue;
    const key = [filmKey(first), filmKey(second)].sort().join('|');
    if (!best.has(key) || gap < best.get(key).gap) best.set(key, { first, second, gap });
  }
  return [...best.values()].sort((a, b) => new Date(a.first.startAt) - new Date(b.first.startAt) || a.gap - b.gap);
}

function pairHtml({ first, second, gap }) {
  const film = (item) => `<a class="pair-film" href="${screeningPath(item)}" data-open="${escapeHtml(item.id)}"><span class="poster" style="--tone:${escapeHtml(item.color || '#a92f23')}">${posterHtml(item)}</span><strong>${escapeHtml(item.title)}</strong><span>${escapeHtml(item.time)}, ${escapeHtml(item.venue)}</span></a>`;
  return `<li class="pair" data-until="${escapeHtml(first.startAt)}">${film(first)}<span class="pair-gap"><b>${gap}</b> min between</span>${film(second)}</li>`;
}

/** What to see before or after one film, for its dialog and its page. */
function pairingsHtml(shows, items) {
  const day = items.filter((item) => dayKey(item) === dayKey(shows[0]));
  const pairs = doubleFeatures(day.filter((item) => shows.includes(item) || shows.some((show) => gapBetween(show, item) !== null || gapBetween(item, show) !== null)))
    .filter(({ first, second }) => shows.includes(first) || shows.includes(second)).sort((a, b) => a.gap - b.gap).slice(0, 3);
  if (!pairs.length) return '';
  return `<section class="pairings"><h3>Make it a double feature</h3><ul>${pairs.map(({ first, second, gap }) => {
    const after = shows.includes(first);
    const other = after ? second : first;
    return `<li><a href="${screeningPath(other)}" data-open="${escapeHtml(other.id)}"><strong>${escapeHtml(other.title)}</strong> ${escapeHtml(other.time)}<span>${after ? 'After' : 'Before'} this one, ${gap} min between${other.venue === shows[0].venue ? '' : `, at ${escapeHtml(other.venue)}`}</span></a></li>`;
  }).join('')}</ul></section>`;
}

const LAST_CHANCE = '<span class="last-chance" title="The last showing announced so far">Last chance</span>';

function filmHtml(shows, saved = new Set(), index = 0) {
  const [item] = shows;
  const isSaved = shows.some((show) => saved.has(show.id));
  const title = escapeHtml(item.title);
  const id = escapeHtml(item.id);
  const format = known(item.format);
  const times = shows.map((show) => `<a class="time" href="${escapeHtml(ticketUrl(show))}" target="_blank" rel="noopener noreferrer" data-ticket="${escapeHtml(show.venue)}" aria-label="${ticketLabel(show)}: ${title}, ${escapeHtml(show.time)}">${escapeHtml(hasTime(show) ? show.time : 'See time')}</a>`).join('');
  const last = shows[shows.length - 1];
  return `<li class="film" style="--i:${index % 6}"${hasTime(last) ? ` data-until="${escapeHtml(last.startAt)}"` : ''}><a class="poster" href="${screeningPath(item)}" data-open="${id}" tabindex="-1" style="--tone:${escapeHtml(item.color || '#a92f23')}">${posterHtml(item)}</a>`
    + `<button class="heart" type="button" data-save="${id}" aria-pressed="${isSaved}" aria-label="Save ${title}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20s-7.5-4.6-7.5-10.2A4.3 4.3 0 0 1 12 7.2a4.3 4.3 0 0 1 7.5 2.6C19.5 15.4 12 20 12 20Z"/></svg></button>`
    + `<div class="film-text"><h3><a href="${screeningPath(item)}" data-open="${id}">${title}</a></h3>`
    + `${credits(item) ? `<p class="film-by">${escapeHtml(credits(item))}</p>` : ''}<p class="film-where"><a href="${theaterPath(item.venue)}">${escapeHtml(item.venue)}</a></p>`
    + `<p class="times">${times}${format ? `<span class="format${FILM_PRINT.test(format) ? ' is-print' : ''}">${escapeHtml(format)}</span>` : ''}${shows.some((show) => show.lastChance) ? LAST_CHANCE : ''}</p></div></li>`;
}

const daySummary = (films) => `${plural(films.length, 'film')} at ${plural(new Set(films.map(([item]) => item.venue)).size, 'theater')}`;

/** One day of the feed. Every day after the first opens with a "Coming soon" card; head: false leaves the heading to the page. */
function dayHtml(key, films, { today, saved, soon = false, head = true, count = true } = {}) {
  const name = dayName(key, today);
  const date = name === 'Tonight' || name === 'Tomorrow' ? longDate(key) : dayText(key, { month: 'long', day: 'numeric' });
  const doubles = doubleFeatures(films.flat()).length;
  const summary = !count ? '' : `${daySummary(films)}${doubles ? `, <a href="/double-features#day-${key}">${plural(doubles, 'double feature')}</a>` : ''}`;
  const heading = soon
    ? `<header class="day-head is-soon"><span class="bulbs" aria-hidden="true"></span><h2><em>Coming soon</em> <span>${name}, ${date}</span></h2><p>${summary}</p><span class="bulbs" aria-hidden="true"></span></header>`
    : `<header class="day-head"><h2>${name}<span class="sr-only">,</span> <span>${date}</span></h2><p>${summary}</p></header>`;
  return `<section class="day" id="day-${key}" data-day="${key}" aria-label="${longDate(key)}">${head ? heading : ''}<ol class="films">${films.map((shows, index) => filmHtml(shows, saved, index)).join('')}</ol></section>`;
}

/** The strip of days above the feed. Real links, so every day can be crawled and opened on its own. */
function railHtml(keys, today) {
  let month = '';
  return keys.map((key) => {
    const thisMonth = dayText(key, { month: 'short' });
    const label = thisMonth === month ? '' : `<span class="rail-month">${thisMonth}</span>`;
    month = thisMonth;
    return `${label}<a href="${key === today ? '/' : dayPath(key)}" data-day="${key}" aria-label="${longDate(key)}"><span>${key === today ? 'Today' : dayText(key, { weekday: 'short' })}</span><b>${dayDate(key).getUTCDate()}</b></a>`;
  }).join('');
}

/** The next films to start, as a queue of posters. */
function nextUp(items, now = new Date()) {
  const seen = new Set();
  return items.filter((item) => item.image && hasTime(item) && new Date(item.startAt) >= now)
    .sort((a, b) => new Date(a.startAt) - new Date(b.startAt))
    .filter((item) => !seen.has(item.title) && seen.add(item.title)).slice(0, 4);
}

function nextUpHtml(items, today, now) {
  const queue = nextUp(items, now);
  if (!queue.length) return '';
  const [first] = queue;
  const when = dayKey(first) === today ? first.time : `${dayName(dayKey(first), today)}, ${first.time}`;
  return `<img class="hero-glow" src="${escapeHtml(first.image)}" alt="" aria-hidden="true"><div class="queue">${queue.map((item, index) => `<a class="poster" href="${screeningPath(item)}" data-open="${escapeHtml(item.id)}" style="--n:${index}" aria-label="${escapeHtml(`${item.title}, ${item.time} at ${item.venue}`)}">${posterHtml(item, true)}</a>`).join('')}</div>`
    + `<p class="queue-text"><span data-starts="${escapeHtml(first.startAt)}">Next up</span><strong>${escapeHtml(first.title)}</strong>${escapeHtml(when)} at ${escapeHtml(first.venue)}</p>`;
}

/** Every month from this week to the last announced show. Each day opens the feed at that day. */
function calendarHtml(items, today) {
  const days = groupByDay(items);
  const last = [...days.keys()].pop() || today;
  const weekday = (key) => dayDate(key).getUTCDay();
  const cell = (key) => {
    const films = days.get(key) || [];
    const number = `<b>${dayDate(key).getUTCDate()}</b>`;
    if (!films.length || key < today) return `<li class="cell">${number}</li>`;
    const stills = films.filter(([item]) => item.image).slice(0, 3).map(([item]) => `<img src="${escapeHtml(item.image)}" alt="" loading="lazy">`).join('');
    return `<li class="cell${key === today ? ' is-today' : ''}"><a href="${key === today ? '/' : dayPath(key)}" aria-label="${longDate(key)}, ${plural(films.length, 'film')}">${number}<span class="cell-count">${plural(films.length, 'film')}</span><span class="cell-stills">${stills}</span><span class="cell-titles">${films.slice(0, 2).map(([item]) => escapeHtml(item.title)).join('<br>')}</span></a></li>`;
  };
  let html = '';
  let key = addDays(today, -weekday(today));
  if (key.slice(0, 7) < today.slice(0, 7)) key = `${today.slice(0, 7)}-01`;
  while (key <= last) {
    const month = key.slice(0, 7);
    html += `<h2 id="${month}">${dayText(key, { month: 'long' })} <span>${key.slice(0, 4)}</span></h2><ol class="month">${'<li class="cell is-blank" aria-hidden="true"></li>'.repeat(weekday(key))}`;
    for (; key.startsWith(month); key = addDays(key, 1)) html += cell(key);
    html += '</ol>';
  }
  return html;
}

/** One screening in full: the dialog and the screening's own page. */
function detailHtml(shows, { tag = 'h2', saved = new Set(), items = [] } = {}) {
  const [item] = shows;
  const id = escapeHtml(item.id);
  const facts = [credits(item), known(item.format), item.runtime && `${item.runtime} min`].filter(Boolean).join(' · ');
  const times = shows.length > 1 ? shows.map((show) => show.time).join(', ') : hasTime(item) ? item.time : 'time not posted yet';
  const note = known(item.notes) && !/^official time not posted$/i.test(item.notes) ? `<p class="detail-note">${escapeHtml(item.notes)}</p>` : '';
  return `<div class="detail"><div class="poster" style="--tone:${escapeHtml(item.color || '#a92f23')}">${posterHtml(item, true)}</div><div class="detail-text"><${tag}>${escapeHtml(item.title)}</${tag}>`
    + `${facts ? `<p class="detail-facts">${escapeHtml(facts)}</p>` : ''}<p class="detail-when"><strong>${longDate(dayKey(item))}</strong>, ${escapeHtml(times)}${shows.some((show) => show.lastChance) ? ` ${LAST_CHANCE}` : ''}<br><a href="${theaterPath(item.venue)}">${escapeHtml(item.venue)}</a>${item.address ? `<br><a href="https://www.google.com/maps/search/?api=1&amp;query=${encodeURIComponent(`${item.venue}, ${item.address}`)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.address)}</a>` : ''}</p>`
    + `${known(item.synopsis) ? `<p class="detail-synopsis">${escapeHtml(item.synopsis)}</p>` : ''}${note}`
    + `<div class="detail-actions"><a class="button is-main" href="${escapeHtml(ticketUrl(item))}" target="_blank" rel="noopener noreferrer" data-ticket="${escapeHtml(item.venue)}">${ticketLabel(item)}</a><button class="button" type="button" data-save="${id}" aria-pressed="${saved.has(item.id)}"><span>${saved.has(item.id) ? 'Saved' : 'Save'}</span></button><button class="button" type="button" data-calendar="${id}">Add to calendar</button><button class="button" type="button" data-share="${id}">Share</button></div>`
    + `<p class="detail-source">Listing from <a href="${escapeHtml(item.sourceUrl || ticketUrl(item))}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.sourceName || item.venue)}</a>. Check the theater’s page before you go.</p>${pairingsHtml(shows, items)}</div></div>`;
}

if (typeof module !== 'undefined') {
  module.exports = { SITE, OC_VENUES, escapeHtml, known, plural, todayKey, dayKey, addDays, dayText, longDate, dayName, hasTime, isUpcoming, groupByDay, slug, filmKey, theaterPath, doubleFeatures, pairHtml, screeningPath, dayPath, ticketUrl, daySummary, dayHtml, filmHtml, railHtml, nextUp, nextUpHtml, calendarHtml, detailHtml };
}

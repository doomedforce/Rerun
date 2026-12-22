// Writes every page people and Google can land on, from public/api/screenings.json. build_static.py runs it:
//   node prerender.js public
// One page per screening carries Event markup, and one page per day carries the next stretch of the feed, because
// Google reads neither events on a list page nor anything that only loads on scroll.
const fs = require('node:fs');
const path = require('node:path');
const L = require('./listing.js');

const e = L.escapeHtml;
const fill = (html, name, content) => {
  const marker = new RegExp(`<!--${name}-->[\\s\\S]*?<!--/${name}-->`);
  if (!marker.test(html)) throw new Error(`index.html has no ${name} marker`);
  return html.replace(marker, () => content);
};
const jsonLd = (data) => `<script type="application/ld+json">${JSON.stringify(data).replace(/</g, '\\u003c')}</script>`;
const clip = (text, max) => (text.length <= max ? text : `${text.slice(0, max).replace(/\s+\S*$/, '')}…`);

function meta({ title, description, url, image = '/assets/rerun-mark.png?v=20261102-logo', index = true, ld }) {
  const card = image.startsWith('/img/') ? 'summary_large_image' : 'summary';
  return [
    `<title>${e(title)}</title>`,
    `<meta name="description" content="${e(description)}" />`,
    index ? `<link rel="canonical" href="${L.SITE}${url}" />` : '<meta name="robots" content="noindex" />',
    '<meta property="og:type" content="website" />', '<meta property="og:site_name" content="Rerun" />',
    `<meta property="og:title" content="${e(title)}" />`, `<meta property="og:description" content="${e(description)}" />`,
    `<meta property="og:url" content="${L.SITE}${url}" />`, `<meta property="og:image" content="${L.SITE}${image}" />`,
    `<meta name="twitter:card" content="${card}" />`, ld ? jsonLd(ld) : ''
  ].filter(Boolean).join('\n  ');
}

/** Google's Event markup for one performance. Anything the theater hasn't said is left out, never guessed. */
function eventLd(item) {
  const [, street, city, region, zip] = (item.address || '').match(/^(.*), ([^,]+), ([A-Z]{2}) (\d{5})$/) || [];
  const page = L.SITE + L.screeningPath(item);
  return {
    '@context': 'https://schema.org', '@type': 'ScreeningEvent', name: item.title, url: page,
    startDate: L.hasTime(item) ? item.startAt : L.dayKey(item),
    eventStatus: 'https://schema.org/EventScheduled', eventAttendanceMode: 'https://schema.org/OfflineEventAttendanceMode',
    location: { '@type': 'Place', name: item.venue, address: street ? { '@type': 'PostalAddress', streetAddress: street, addressLocality: city, addressRegion: region, postalCode: zip, addressCountry: 'US' } : item.address },
    ...(item.image && { image: [L.SITE + item.image] }),
    ...(L.known(item.synopsis) && { description: item.synopsis }),
    organizer: { '@type': 'Organization', name: item.sourceName, url: item.sourceUrl },
    ...(item.ticketUrl && item.ticketUrl !== item.sourceUrl && { offers: { '@type': 'Offer', url: item.ticketUrl } }),
    workPresented: { '@type': 'Movie', name: item.title, ...(L.known(item.director) && { director: { '@type': 'Person', name: item.director } }) }
  };
}

function build(out, now = new Date()) {
  const shell = fs.readFileSync(path.join(out, 'index.html'), 'utf8');
  const { data, meta: feed = {} } = JSON.parse(fs.readFileSync(path.join(out, 'api', 'screenings.json'), 'utf8'));
  const fragment = (name) => fs.readFileSync(path.join(__dirname, 'pages', name), 'utf8');
  const today = L.todayKey(now);
  const upcoming = data.filter((item) => L.isUpcoming(item, now));
  const local = upcoming.filter((item) => !L.OC_VENUES.has(item.venue)); // what the site shows by default
  const days = L.groupByDay(local);
  const keys = [...days.keys()];
  const paths = [];
  const write = (url, html, index = true) => {
    const file = path.join(out, url === '/' ? 'index.html' : `${decodeURIComponent(url)}.html`);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, html);
    if (index) paths.push(url);
  };
  const page = (name, main, details) => fill(fill(shell, 'main', main), 'meta', meta(details)).replace('data-page="home"', `data-page="${name}"`);
  const feedPage = (key, options) => {
    const after = keys[keys.indexOf(key) + 1];
    let html = fill(shell, 'rail', L.railHtml(keys, today).replace(`data-day="${key}"`, `data-day="${key}" aria-current="date"`));
    html = fill(html, 'feed', key ? L.dayHtml(key, days.get(key), { today, ...options }) : '');
    return fill(html, 'next-day', after ? `<a class="next-day" id="next-day" href="${L.dayPath(after)}"><em>Coming soon</em> ${L.longDate(after)}</a>` : '');
  };

  let home = feedPage(keys[0]);
  home = fill(home, 'theaters', `${new Set(local.map((item) => item.venue)).size} theaters`);
  home = fill(home, 'next-up', L.nextUpHtml(local, today, now));
  write('/', fill(home, 'meta', meta({
    title: 'Los Angeles repertory film screenings tonight | Rerun', url: '/',
    description: 'What’s playing tonight at the New Beverly, Vidiots, the Academy Museum, the Aero, the Egyptian and more. Every repertory and revival screening in Los Angeles, day by day.',
    ld: { '@context': 'https://schema.org', '@type': 'WebSite', name: 'Rerun', url: `${L.SITE}/` }
  })));

  for (const [key, films] of days) {
    const date = L.longDate(key);
    const titles = films.slice(0, 3).map(([item]) => item.title);
    const html = fill(feedPage(key, { head: false }), 'hero', `<header class="page-head"><h1>${e(L.dayText(key, { weekday: 'long' }))}, <em>${e(L.dayText(key, { month: 'long', day: 'numeric' }))}</em></h1><p>${L.daySummary(films)} in Los Angeles</p></header>`);
    write(L.dayPath(key), fill(html, 'meta', meta({
      title: `Films playing in Los Angeles on ${date} | Rerun`, url: L.dayPath(key), image: films.map(([item]) => item.image).find(Boolean),
      description: clip(`${L.daySummary(films)} on ${date}, including ${titles.join(', ')}. Showtimes and tickets for repertory and revival screenings in Los Angeles.`, 200)
    })).replace('data-page="home"', 'data-page="day"'));
  }

  const byTitle = new Map();
  upcoming.forEach((item) => { const name = L.filmKey(item); byTitle.set(name, [...(byTitle.get(name) || []), item]); });
  for (const item of upcoming) {
    const key = L.dayKey(item);
    const when = `${L.longDate(key)}${L.hasTime(item) ? ` at ${item.time}` : ''}`;
    const others = byTitle.get(L.filmKey(item)).filter((other) => other !== item).slice(0, 12);
    const night = (days.get(key) || []).filter(([other]) => other.title !== item.title).slice(0, 6);
    const more = others.length ? `<section class="more-times"><h2>More times for ${e(item.title)}</h2><ul>${others.map((other) => `<li><a href="${L.screeningPath(other)}"><strong>${e(L.dayText(L.dayKey(other), { weekday: 'short', month: 'short', day: 'numeric' }))}</strong> ${e(other.time)}<span>${e(other.venue)}</span></a></li>`).join('')}</ul></section>` : '';
    const also = night.length ? `<section class="day"><header class="day-head"><h2>Also playing <span>${e(L.longDate(key))}</span></h2><p><a href="${key === today ? '/' : L.dayPath(key)}">See the whole day</a></p></header><ol class="films">${night.map((shows, index) => L.filmHtml(shows, undefined, index)).join('')}</ol></section>` : '';
    write(L.screeningPath(item), page('screening', `<main id="main" class="screening">${L.detailHtml([item], { tag: 'h1', items: upcoming })}${more}${also}</main>`, {
      title: `${item.title} at ${item.venue}, ${L.dayText(key, { month: 'short', day: 'numeric' })} | Rerun`, url: L.screeningPath(item), image: item.image || undefined, ld: eventLd(item),
      description: clip(`${item.title} plays at ${item.venue} on ${when}. ${L.known(item.synopsis)}`.trim(), 200)
    }));
  }

  // Every theater has a page, even in a quiet week; an empty one stays out of Google until there is something on it.
  const byVenue = new Map((feed.venues || []).map((venue) => [venue.name, { ...venue, shows: [] }]));
  upcoming.forEach((item) => {
    if (!byVenue.has(item.venue)) byVenue.set(item.venue, { name: item.venue, neighborhood: item.neighborhood, address: item.address, shows: [] });
    byVenue.get(item.venue).shows.push(item);
  });
  const theaters = [...byVenue.values()].sort((a, b) => b.shows.length - a.shows.length || a.name.localeCompare(b.name))
    .map((theater) => ({ ...theater, days: L.groupByDay(theater.shows), films: new Set(theater.shows.map(L.filmKey)).size }));
  for (const { name, neighborhood, address, shows, days: theirs, films } of theaters) {
    const url = L.theaterPath(name);
    const last = [...theirs.keys()].pop();
    const summary = films ? `${L.plural(films, 'film')} announced through ${L.dayText(last, { month: 'long', day: 'numeric' })}` : 'Nothing announced right now';
    const sources = [...new Map(shows.map((item) => [item.sourceName, item.sourcePageUrl || item.sourceUrl])).entries()];
    const list = [...theirs].map(([key, day]) => L.dayHtml(key, day, { today, count: false })).join('');
    write(url, page('theater', `<main id="main" class="theater"><header class="page-head"><h1>${e(name)}</h1><p>${summary}. ${e(neighborhood)}, <a href="https://www.google.com/maps/search/?api=1&amp;query=${encodeURIComponent(`${name}, ${address}`)}" target="_blank" rel="noopener noreferrer">${e(address)}</a></p>${sources.length ? `<p class="small">Listings from ${sources.map(([source, link]) => `<a href="${e(link)}" target="_blank" rel="noopener noreferrer">${e(source)}</a>`).join(' and ')}.</p>` : ''}</header>${list || '<div class="empty"><p>When Rerun finds a screening here, it will be on this page.</p><a class="button" href="/theaters">See the other theaters</a></div>'}</main>`, {
      title: `${name} schedule and showtimes | Rerun`, url, image: shows.map((item) => item.image).find(Boolean), index: films > 0,
      description: clip(`${summary} at ${name} in ${neighborhood}${films ? `, including ${[...new Set(shows.map((item) => item.title))].slice(0, 3).join(', ')}` : ''}. Repertory and revival showtimes, formats and tickets.`, 200),
      ld: { '@context': 'https://schema.org', '@type': 'MovieTheater', name, address, url: L.SITE + url }
    }), films > 0);
  }
  const card = ({ name, neighborhood, shows, films }) => {
    const stills = [...new Set(shows.map((item) => item.image).filter(Boolean))].slice(0, 4);
    return `<li><a href="${L.theaterPath(name)}"><span class="theater-stills">${stills.map((still) => `<img src="${e(still)}" alt="" loading="lazy">`).join('')}</span><strong>${e(name)}</strong><span>${e(neighborhood)}, ${films ? L.plural(films, 'film') : 'nothing announced right now'}</span></a></li>`;
  };
  write('/theaters', page('theaters', `<main id="main"><header class="page-head"><h1>Los Angeles’s <em>repertory theaters.</em></h1><p>Every theater Rerun follows, and everything each one has announced.</p></header><ul class="theaters">${theaters.map(card).join('')}</ul></main>`, {
    title: 'Repertory and revival movie theaters in Los Angeles | Rerun', url: '/theaters', description: clip(`Schedules for ${theaters.length} repertory and revival theaters in and around Los Angeles, including ${theaters.slice(0, 4).map(({ name }) => name).join(', ')}.`, 200)
  }));

  const doubles = keys.map((key) => [key, L.doubleFeatures(days.get(key).flat())]).filter(([, pairs]) => pairs.length);
  write('/double-features', page('double-features', `<main id="main"><header class="page-head"><h1>Make it a <em>double feature.</em></h1><p>Two films you can see back to back, at the same theater or a short walk apart. The wait is worked out from posted run times, so leave room for trailers. Each film needs its own ticket.</p></header>${doubles.map(([key, pairs]) => `<section class="day" id="day-${key}"><header class="day-head"><h2>${L.dayName(key, today)} <span>${L.dayText(key, { month: 'long', day: 'numeric' })}</span></h2><p>${L.plural(pairs.length, 'pair')}</p></header><ul class="pairs">${pairs.map(L.pairHtml).join('')}</ul></section>`).join('') || '<div class="empty"><p>No two films line up right now. New films are added every hour.</p></div>'}</main>`, {
    title: 'Double features in Los Angeles: films to see back to back | Rerun', url: '/double-features', description: 'Repertory films in Los Angeles you can see back to back on the same day, at the same theater or a short walk apart, with the wait between them.'
  }));

  write('/calendar', page('calendar', `<main id="main" class="calendar"><header class="page-head"><h1>Pick <em>a night.</em></h1><p>Every day with a repertory screening in Los Angeles.</p></header><div id="calendar">${L.calendarHtml(local, today)}</div></main>`, {
    title: 'Los Angeles repertory film calendar | Rerun', url: '/calendar', description: 'Every upcoming repertory and revival film screening in Los Angeles on one calendar. Pick a day to see the films, theaters and showtimes.'
  }));
  write('/about', page('about', fragment('about.html'), {
    title: 'About Rerun, the Los Angeles repertory film guide', url: '/about', description: 'Rerun gathers repertory and revival film screenings from the calendars of Los Angeles theaters, checked every hour, with every listing linked to its source.'
  }));
  write('/privacy', page('privacy', fragment('privacy.html'), {
    title: 'Privacy policy | Rerun', url: '/privacy', description: 'What Rerun collects when you visit or join the email list, who receives it, and how to have it deleted.'
  }));
  write('/404', page('lost', fragment('404.html'), { title: 'Page not found | Rerun', url: '/', description: 'This page is no longer here.', index: false }), false);

  fs.writeFileSync(path.join(out, 'sitemap.xml'), `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${paths.map((url) => `<url><loc>${L.SITE}${e(url)}</loc></url>`).join('\n')}\n</urlset>\n`);
  return paths;
}

module.exports = { build, eventLd };
if (require.main === module) console.log(`[prerender] ${build(path.resolve(process.argv[2] || 'public')).length} pages`);

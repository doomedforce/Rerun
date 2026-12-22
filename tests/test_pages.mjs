// Builds the site's pages from a tiny feed and checks what people and Google land on: node tests/test_pages.mjs
import assert from 'node:assert/strict';
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import listing from '../listing.js';
import prerender from '../prerender.js';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const now = new Date('2026-12-22T05:30:00Z'); // 9:30 PM on December 21 in Los Angeles
const show = (id, title, startAt, extra = {}) => ({
  id, title, startAt, time: '7:30 PM', venue: 'New Beverly Cinema', address: '7165 Beverly Blvd, Los Angeles, CA 90036', director: 'Not listed',
  ticketUrl: `https://tickets.example/${id}`, sourceUrl: 'https://thenewbev.com/', sourceName: 'New Beverly Cinema', ...extra
});
const early = show('early', 'Already Started', '2026-12-21T19:30:00-08:00');
const late = show('late', 'Late Show', '2026-12-21T23:59:00-08:00', { time: '11:59 PM' });
const untimed = show('untimed', 'No Time <Yet>', '2026-12-21T12:00:00-08:00', { time: 'Time TBA' });
const first = show('first', 'Carol', '2026-12-23T16:00:00-08:00', { time: '4:00 PM', image: '/img/carol.webp' });
const second = show('second', 'Carol', '2026-12-23T19:30:00-08:00');
const orange = show('orange', 'Far Away', '2026-12-24T19:30:00-08:00', { venue: 'Lido Theater' });
const feed = [second, untimed, orange, first, early, late];

// Which shows are still to come, and which day they sit on.
assert.deepEqual(feed.filter((item) => listing.isUpcoming(item, now)).map((item) => item.id).sort(), ['first', 'late', 'orange', 'second', 'untimed']);
const days = listing.groupByDay([untimed, late, second, first]);
assert.deepEqual([...days.keys()], ['2026-12-21', '2026-12-23']);
assert.deepEqual(days.get('2026-12-21').map(([item]) => item.id), ['late', 'untimed'], 'shows with no time go last');
assert.deepEqual(days.get('2026-12-23').map((shows) => shows.map((item) => item.id)), [['first', 'second']], 'one listing, two times');

// Double features: posted run time, time for trailers, and somewhere you can walk to.
const film = (title, clock, extra = {}) => show(title, title, `2026-12-23T${clock}:00-08:00`, { runtime: 90, neighborhood: 'Fairfax', ...extra });
const gaps = (...items) => listing.doubleFeatures(items).map(({ first, second, gap }) => `${first.title}+${second.title} ${gap}`);
assert.deepEqual(gaps(film('A', '16:00'), film('B', '18:00')), ['A+B 30']);
assert.deepEqual(gaps(film('A', '16:00'), film('B', '17:40')), [], 'ten minutes is too tight');
assert.deepEqual(gaps(film('A', '16:00'), film('B', '20:00')), [], 'too long a wait');
assert.deepEqual(gaps(film('A', '16:00', { runtime: 0 }), film('B', '18:00')), [], 'no posted run time, no guess');
assert.deepEqual(gaps(film('A', '16:00'), film('A', '18:00')), [], 'not the same film twice');
assert.deepEqual(gaps(film('A', '16:00'), film('B', '18:00', { venue: 'Brain Dead Studios' })), ['A+B 30'], 'a walk away');
assert.deepEqual(gaps(film('A', '16:00'), film('B', '17:50', { venue: 'Brain Dead Studios' })), [], 'no time for the walk');
assert.deepEqual(gaps(film('A', '16:00'), film('B', '18:00', { venue: 'Vidiots', neighborhood: 'Eagle Rock' })), [], 'too far');
assert.ok(listing.filmHtml([{ ...late, lastChance: true }]).includes('Last chance') && !listing.filmHtml([late]).includes('Last chance'));

// Google's event markup says only what the theater said.
assert.equal(prerender.eventLd(late).startDate, late.startAt);
assert.equal(prerender.eventLd(untimed).startDate, '2026-12-21');
assert.equal(prerender.eventLd(late).location.address.postalCode, '90036');
assert.equal(prerender.eventLd(late).workPresented.director, undefined);

const out = mkdtempSync(path.join(tmpdir(), 'rerun-pages-'));
try {
  cpSync(path.join(root, 'index.html'), path.join(out, 'index.html'));
  mkdirSync(path.join(out, 'api'));
  writeFileSync(path.join(out, 'api', 'screenings.json'), JSON.stringify({ data: feed, meta: { venues: [{ name: 'Quiet Theater', neighborhood: 'Westwood', address: '1 Main St, Los Angeles, CA 90024' }] } }));
  prerender.build(out, now);
  const read = (name) => readFileSync(path.join(out, name), 'utf8');
  const file = (url) => (url === '/' ? 'index.html' : `${url.slice(1)}.html`);

  const urls = [...read('sitemap.xml').matchAll(/<loc>https:\/\/1rerun\.com([^<]*)<\/loc>/g)].map((match) => match[1]);
  assert.equal(urls.length, 15); // home, two days, five screenings, two theaters and their list, double features, calendar, about, privacy
  for (const url of urls) {
    const html = read(file(url));
    assert.ok(html.includes(`<link rel="canonical" href="https://1rerun.com${url}" />`), `${url} is its own canonical`);
    assert.equal(html.match(/<h1[\s>]/g)?.length, 1, `${url} has one main heading`);
    // Every link between our own pages goes somewhere.
    for (const [, href] of html.matchAll(/<a [^>]*href="(\/(?!assets|api|\?)[^"#?]*)"/g)) assert.ok(existsSync(path.join(out, file(href))), `${url} links to ${href}`);
  }

  assert.match(read('index.html'), /id="next-day" href="\/day\/2026-12-23"/, 'the feed carries on without script');
  assert.ok(!read('index.html').includes('Already Started'));
  assert.ok(read('screening/untimed.html').includes('No Time &lt;Yet&gt;') && !read('screening/untimed.html').includes('<Yet>'));
  assert.ok(read('screening/first.html').includes('"@type":"ScreeningEvent"') && !read('day/2026-12-23.html').includes('ScreeningEvent'));
  assert.ok(read('theater/quiet-theater.html').includes('content="noindex"') && !urls.includes('/theater/quiet-theater'));
  assert.ok(read('404.html').includes('content="noindex"') && !urls.includes('/404'));
} finally {
  rmSync(out, { recursive: true, force: true });
}
console.log('pages ok');

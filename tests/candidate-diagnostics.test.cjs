'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../linkcheck/static/app.js'), 'utf8');
const section = (start, end) => source.slice(source.indexOf('function ' + start), source.indexOf('function ' + end));
const requests = [];
const view = { openChecks: new Set(), generation: 0 };
const state = { scanGeneration: 0, allowWrites: true };
const { render, searchResultGroups, confirmedGroupLabel, showNfoListing, nfoActionText } = vm.runInNewContext(section('formatBytes(', 'formatDate(')
  + section('confirmedShare(', 'orderedSearchCandidates(') + '\n({ render: searchCandidateCard, searchResultGroups, confirmedGroupLabel, showNfoListing, nfoActionText })', {
  el(tag, className, text) {
    return { tag, className, text, children: [], dataset: {}, append(...nodes) { this.children.push(...nodes); },
      replaceChildren(...nodes) { this.children = nodes; },
      setAttribute() {}, addEventListener(name, callback) { this[name] = callback; } };
  },
  async api(path, method, body) {
    requests.push({ path, method, body: { ...body } });
    if (body.history_id) return { release: 'Example.2004-GRP', files: [] };
    return { release: 'Example.2004-GRP', files: [{ name: 'movie.nfo', size: 6146, crc: '12345678',
      url: 'https://www.srrdb.com/download/file/Example.2004-GRP/movie.nfo' }] };
  },
  state, quiSearchView: view, addDetail() {}, pendingImportForMovie: () => null,
  torrentImportAvailable: () => state.allowWrites && !state.pending,
  render() {}, async loadQuiSearchState(force) { view.reloaded = force; }, async refresh() { state.refreshed = true; }
});
const row = (kind, status, length, verified_bytes, source, candidates = 1, ordinal = 1) =>
  ({ kind, status, length, verified_bytes, source, candidates, ordinal });
const candidate = (...files) => ({ id: 'check', import_available: true, verification: {
  status: 'unverifiable', diagnostics: { files, total_bytes: files.reduce((n, file) => n + file.length, 0),
    checked_bytes: files.reduce((n, file) => n + file.verified_bytes, 0) }
} });
const text = node => [node.text, ...node.children.map(text)].filter(Boolean).join(' ');
const video = row('video', 'verified', 5000000, 5000000, 'library');
const descendants = node => [node, ...node.children.flatMap(descendants)];
function conflict(id, level = 'confirmed') {
  const result = candidate(video, row('nfo', 'size_mismatch', 6146, 0, 'none'));
  result.verification.nfo_conflict = level;
  return { ...result, id, title: 'Example 2004-GRP' };
}

test('NFO filter counts each film or pack once, omits unrelated candidates and leaves the original job intact', () => {
  const missing = candidate(video, row('nfo', 'missing', 6146, 0, 'none', 0));
  const stale = conflict('stale');
  stale.verification.status = 'matched';
  const probably = conflict('b', 'probable');
  probably.verification.status = 'mismatch';
  const original = [
    { movie: { movie_id: 1 }, candidates: [missing, conflict('a'), probably] },
    { movie: { movie_id: 2 }, candidates: [stale, missing, conflict('c', 'unknown')] },
    { movie: { movie_id: 3, pack_title: 'S03' }, candidates: [probably] }
  ];
  const { visibleMovies: filtered, verifiedCount, conflictCount } = searchResultGroups(original, 'nfo');
  assert.equal(verifiedCount, 0);
  assert.equal(conflictCount, 2);
  assert.equal(filtered.length, 2);
  assert.equal(filtered[0].candidates.length, 2);
  assert.equal(filtered[1].movie.pack_title, 'S03');
  assert.equal(original[0].candidates.length, 3);
  assert.doesNotMatch(text(render(missing)), /srrDB|NFO-Konflikt/);
  assert.match(text(render(probably)), /NFO-Konflikt wahrscheinlich.*auch im Video/);
});

test('confirmed releases appear first, with counts per candidate and no changes to the original search', () => {
  const matched = id => ({ id, verification: { status: 'matched', film_complete: true, complete: false } });
  const original = [
    { movie: { movie_id: 1 }, candidates: [conflict('nfo')] },
    { movie: { movie_id: 2, title: 'Fright Night 2' }, candidates: [conflict('other'), matched('a')] },
    { movie: { movie_id: 3 }, candidates: [{ verification: { status: 'matched', film_complete: false } }] },
    { movie: { movie_id: 4, pack_title: 'S04' }, candidates: [
      { verification: { status: 'matched', film_complete: true, video_count: 7, season_count: 1 } }, matched('b'), {}] }
  ];
  const before = structuredClone(original);
  const { visibleMovies, verifiedCount, conflictCount } = searchResultGroups(original);
  assert.equal(verifiedCount, 3);
  assert.equal(conflictCount, 2);
  assert.deepEqual(Array.from(visibleMovies, entry => entry.movie.movie_id), [2, 4, 1, 3]);
  const label = row => confirmedGroupLabel(row.movie, row.candidates, row.matches);
  assert.equal(label(visibleMovies[0]), 'Inhalt bestätigt · 1 von 2');
  assert.equal(label(visibleMovies[1]), 'Inhalt bestätigt · 2 von 3 · Staffelpack');
  const checked = searchResultGroups(original, 'verified');
  assert.equal(checked.filter, 'verified');
  assert.equal(checked.verifiedCount, 3);
  assert.deepEqual(Array.from(checked.visibleMovies, entry => entry.candidates.length), [1, 2]);
  assert.equal(checked.visibleMovies[0].candidates[0].id, 'a');
  assert.equal(label(checked.visibleMovies[0]), 'Inhalt bestätigt');
  const nfos = searchResultGroups(original, 'nfo');
  assert.equal(nfos.verifiedCount, 3);
  assert.equal(nfos.visibleMovies[1].candidates[0].id, 'other');
  assert.ok(nfos.visibleMovies.every(row => !row.matches));
  assert.deepEqual(original, before);
});

test('a filter without remaining results clears and never hides the entire new result', () => {
  const current = [{ movie: { movie_id: 1 }, candidates: [{ verification: { status: 'checking' } }] }];
  for (const filter of ['verified', 'nfo']) {
    const result = searchResultGroups(current, filter);
    assert.equal(result.filter, 'all');
    assert.equal(result.verifiedCount, 0);
    assert.equal(result.conflictCount, 0);
    assert.equal(result.visibleMovies.length, 1);
  }
});

test('srrDB requests need a click and send only a live or archived candidate reference', async () => {
  const live = render(conflict('ref'), { movie_id: 7 }, { job_id: 'job', library: 'sonarr' });
  const saved = render(conflict('archived'), null, null, { id: 21, library: 'radarr' }, 3);
  assert.equal(requests.length, 0);
  assert.match(text(live), /NFO-Konflikt bestätigt/);
  for (const card of [live, saved]) {
    const search = descendants(card).find(node => node.text === 'Auf srrDB suchen');
    await search.click();
    assert.equal(search.disabled, false);
    assert.match(text(card), /Release-Namen kopieren/);
  }
  assert.deepEqual(requests, [
    { path: '/api/qui/search/srrdb', method: 'POST', body: { job_id: 'job', candidate_id: 'ref' } },
    { path: '/api/qui/search/srrdb', method: 'POST', body: { history_id: 21, position: 3 } }
  ]);
  assert.match(text(live), /movie.nfo 6\.146 Byte · CRC32 12345678 Größe passt Inhalt ungeprüft/);
  assert.match(text(saved), /Keine NFO.*andere Quelle/);
  assert.equal(live.children.find(n => n.tag === 'button').disabled, true);
  assert.equal(descendants(live).find(n => n.tag === 'a').rel, 'noopener noreferrer');
});

test('srrDB keeps the indexer title visible and preserves edits without automatic requests', async () => {
  const entry = conflict('release');
  entry.title = 'Nebel am 13. Teil VIII - Der Leuchtturm 1989 UNCUT GERMAN DL 1080p BluRay DTS 2.0 x264-DEMOHD';
  const original = 'Nebel.Am.13.Teil.8.Der.Leuchtturm.GERMAN.1989.UNCUT.DL.1080p.BluRay.x264-DEMOHD';
  entry.verification.srrdb_release = original;
  const draw = () => render(entry, { movie_id: 1 }, { job_id: 'new', library: 'radarr' });
  const field = card => descendants(card).find(node => node.tag === 'textarea');
  const search = card => descendants(card).find(node => node.text === 'Auf srrDB suchen');
  const before = requests.length;
  const live = draw();
  assert.ok(text(live).includes(entry.title));
  assert.equal(field(live).value, original);
  assert.equal(requests.length, before);
  await search(live).click();
  assert.deepEqual(requests.at(-1).body, { job_id: 'new', candidate_id: 'release' });
  assert.match(text(live), /movie\.nfo/);
  const correction = original.replace('1989.UNCUT', 'UNCUT.1989');
  field(live).value = correction;
  field(live).input();
  assert.doesNotMatch(text(live), /movie\.nfo/);
  const next = draw();
  assert.equal(field(next).value, correction);
  assert.equal(requests.length, before + 1);
  await search(next).click();
  assert.deepEqual(requests.at(-1).body, { job_id: 'new', candidate_id: 'release', release: correction });
  assert.equal(entry.verification.srrdb_release, original);
  const legacy = { ...entry, verification: { ...entry.verification, srrdb_release: undefined } };
  const saved = render(legacy, null, null, { id: 22, library: 'radarr' }, 0);
  assert.equal(field(saved).value, entry.title);
  field(saved).value = original;
  field(saved).input();
  await search(saved).click();
  assert.deepEqual(requests.at(-1).body, { history_id: 22, position: 0, release: original });
});

test('srrDB size conflicts are hints and links cannot leave the expected download path', () => {
  const card = render(conflict('no-ref'), null, null, { id: 8 }, 0);
  const output = descendants(card).find(node => node.className === 'qui-nfo-output small muted');
  const file = { name: 'movie.nfo', size: 100, crc: '12345678', url: 'https://www.srrdb.com/download/file/Example.2004-GRP/movie.nfo' };
  const listing = { release: 'Example.2004-GRP', files: [file] };
  const diagnostics = conflict('no-ref').verification.diagnostics;
  showNfoListing(output, listing, diagnostics);
  assert.match(text(card), /Größe weicht ab.*Inhalt ungeprüft/);
  showNfoListing(output, listing, { ...diagnostics, truncated: true });
  assert.doesNotMatch(text(output), /Größe weicht ab/);
  file.url = 'https://example.org/fake.nfo';
  assert.throws(() => showNfoListing(output, listing, diagnostics), /Ungültiger NFO-Link/);
  assert.equal(descendants(output).some(n => n.tag === 'a'), false);
});

test('only a current writable Radarr conflict offers an explicit, single NFO replacement request', async () => {
  const entry = { ...conflict('file', 'probable'), srrdb_available: true };
  const movie = { movie_id: 8, candidates: [entry], title: 'Nebel am 13.' };
  const job = { library: 'radarr', job_id: 'download', running: false, movies: [movie] };
  const find = (card, label) => descendants(card).find(node => node.text === label);
  const label = 'NFO laden und prüfen';
  const show = async (item, context, history) => {
    const card = render(item, movie, context, history);
    await find(card, 'Auf srrDB suchen').click();
    return card;
  };
  const wrongSize = { ...conflict('bad'), srrdb_available: true };
  wrongSize.verification.diagnostics.files[1].length = 6147;
  for (const [item, context, history] of [
    [entry, { ...job, library: 'sonarr' }], [entry, job, { id: 21 }], [entry, { ...job, running: true }],
    [wrongSize, job], [{ ...entry, srrdb_available: false }, job]
  ]) {
    const card = await show(item, context, history);
    assert.equal(find(card, label), undefined);
    assert.match(text(card), /movie\.nfo/);
  }
  state.allowWrites = false;
  assert.equal(find(await show(entry, job), label), undefined);
  state.allowWrites = true;
  const card = await show(entry, job);
  const notice = text(descendants(card).find(node => node.className === 'qui-nfo-guard'));
  assert.match(notice, /automatisch.*gesamte Torrent zu 100 % bestätigt.*keine weiteren Hardlinks/);
  assert.match(notice, /Filmordner.*angezeigten srrDB-Dateinamen.*bisherigen Namen entsprechen.*Andere Dateien bleiben unverändert/);
  assert.match(notice, /späteren Import.*Hardlink.*Namen aus dem Torrent/);
  const button = find(card, label);
  assert.ok(button);
  const before = requests.length;
  view.reviewing = true;
  view.data = { ...job, job_id: 'newer' };
  await button.click();
  assert.equal(requests.length, before);
  view.data = job;
  await Promise.all([button.click(), button.click()]);
  assert.equal(requests.length, before + 1);
  assert.deepEqual(requests.at(-1), { path: '/api/qui/search/srrdb/replace', method: 'POST', body: {
    job_id: 'download', candidate_id: 'file', release: 'Example.2004-GRP', filename: 'movie.nfo', size: 6146, crc: '12345678'
  } });
  assert.ok(view.reloaded && state.refreshed);
  assert.ok(!view.pending && !state.pending);
});

test('NFO status uses the full job even after the film leaves the conflict filter', () => {
  const movies = [{ title: 'Nebel am 13.', candidates: [{ id: 'ref', verification: { status: 'matched', film_complete: true } }] }];
  const action = { candidate_id: 'ref', status: 'running', message: 'Torrent prüfen', bytes_done: 12, bytes_total: 24 };
  assert.match(nfoActionText(action, movies), /Nebel am 13\. · Torrent prüfen · 12 B.* \/ 24 B/);
  assert.equal(nfoActionText({ ...action, status: 'success', message: 'NFO ersetzt.' }, movies), 'Nebel am 13. · NFO ersetzt.');
  assert.equal(nfoActionText(null, movies), '');
});

test('Radarr shows the confirmed share and distinguishes video, extras and import permission', () => {
  const result = candidate(video, row('nfo', 'missing', 42, 0, 'none', 0));
  const card = render(result, { movie_id: 1 }, { job_id: 'a', library: 'radarr' });
  assert.match(text(card), /über 99,99 % bestätigt · Hauptfilm bestätigt/);
  assert.doesNotMatch(text(card), /100 %/);
  assert.match(text(card), /NFO Fehlt 42 Byte 0 Kandidaten/);
  assert.match(text(card), /5\.000\.000 Byte/);
  assert.match(text(card), /allein reichen für den Import nicht aus/);
  assert.match(text(card), /Treffer prüfen/);
});

test('Sonarr keeps imports blocked on a partial pack, including an archived result', () => {
  const result = candidate(video, row('video', 'partial', 500, 300, 'library', 1, 2),
    row('sample', 'ambiguous', 100, 0, 'none', 2));
  const live = render(result, { movie_id: 1 }, { job_id: 'b', library: 'sonarr' });
  const archived = render(result, null, null, { library: 'sonarr' });
  for (const card of [live, archived]) {
    assert.match(text(card), /1 von 2 Episodendateien bestätigt/);
    assert.match(text(card), /Episodendatei 2 Teilweise bestätigt · 60 %/);
    assert.match(text(card), /Sample Nicht eindeutig 100 Byte 2 Kandidaten/);
  }
  assert.equal(live.children.find(n => n.tag === 'button').disabled, true);
  assert.equal(archived.children.some(n => n.tag === 'button'), false);
});

test('confirmed companion sources and mismatches are labelled without exposing paths', () => {
  const result = candidate(video, row('subtitle', 'verified', 20, 20, 'renamed'),
    row('nfo', 'verified', 12, 12, 'torrent'));
  result.verification.status = 'matched';
  result.verification.film_complete = true;
  assert.match(text(render(result)), /100 % bestätigt/);
  assert.match(text(render(result)), /anderer Dateiname/);
  assert.match(text(render(result)), /qBittorrent/);
  const shared = candidate(row('video', 'mismatch', 100, 50, 'library'), row('nfo', 'mismatch', 5, 0, 'torrent'));
  shared.verification.status = 'mismatch';
  assert.match(text(render(shared)), /Prüfblock weicht ab/);
  assert.match(text(render(shared)), /Welche davon abweicht, bleibt dann offen/);
  const old = render({ verification: { status: 'unverifiable' } });
  const invalid = render(candidate(row('nfo', 'unchecked', 10, 0, '/private/secret')));
  assert.doesNotMatch(text(old) + text(invalid), /Dateiprüfung|private/);
});

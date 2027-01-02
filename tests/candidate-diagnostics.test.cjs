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
const sonarr = readFileSync(join(__dirname, '../linkcheck/static/sonarr.js'), 'utf8');
const { render, seriesSearchLabel, searchResultGroups, confirmedGroupLabel, showNfoListing, nfoActionText } = vm.runInNewContext(sonarr + '\n' + section('formatBytes(', 'formatDate(')
  + section('confirmedShare(', 'orderedSearchCandidates(') + '\n({ render: searchCandidateCard, seriesSearchLabel, searchResultGroups, confirmedGroupLabel, showNfoListing, nfoActionText })', {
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

test('Sonarr shows the TVDB search and any subsequent titles only when available', () => {
  const queries = ['TVDB-ID 999991'];
  assert.equal(seriesSearchLabel('sonarr', queries), 'TVDB-ID 999991');
  queries.push('Leuchtfeuer Die verschollene Insel');
  assert.equal(seriesSearchLabel('sonarr', queries), 'TVDB-ID 999991 · Leuchtfeuer Die verschollene Insel');
  assert.equal(seriesSearchLabel('radarr', queries), '');
  for (const empty of [undefined, null, [], 'invalid', [null, 1, ' ']]) assert.equal(seriesSearchLabel('sonarr', empty), '');
});

const { sonarrResultGroups, sonarrResultSummary, sonarrResultScope, sonarrResultLabel, candidateVerification,
  sonarrSearchProgress, sonarrReleaseSummary } =
  vm.runInNewContext(readFileSync(join(__dirname, '../linkcheck/static/release-groups.js'), 'utf8') +
    '\n' + sonarr +
    '\n' + section('candidateVerification(', 'orderedSearchCandidates(') +
    '\n({ sonarrResultGroups, sonarrResultSummary, sonarrResultScope, sonarrResultLabel, candidateVerification, sonarrSearchProgress, sonarrReleaseSummary })');

test('Sonarr progress follows the current search phase without changing the selected file count', () => {
  const job = { library: 'sonarr', running: true, current: 0, total: 5719 };
  assert.equal(sonarrSearchProgress(job), null);
  job.series_progress = { kind: 'pack', current: 3, total: 27 };
  assert.deepEqual({ ...sonarrSearchProgress(job) }, { current: 3, total: 27, text: '3 / 27 Staffeln' });
  const packs = { ...job, running: false, status: 'completed', packs_only: true, series_progress: { kind: 'pack', current: 27, total: 27 } };
  assert.equal(sonarrSearchProgress(packs).text, '27 / 27 Staffeln');
  assert.equal(sonarrSearchProgress({ ...packs, packs_only: false }), null);
  assert.equal(sonarrSearchProgress({ ...packs, status: 'cancelled' }), null);
  job.series_progress = { kind: 'episode', current: 35, total: 1042 };
  assert.equal(sonarrSearchProgress(job).text, '35 / 1.042 Einzelfolgen');
  assert.equal(job.total, 5719);
  assert.equal(sonarrSearchProgress({ ...job, running: false }), null);
  assert.equal(sonarrSearchProgress({ ...job, library: 'radarr' }), null);
  for (const [kind, label] of [['pack', 'Staffel'], ['episode', 'Einzelfolge']]) {
    job.series_progress = { kind, current: 0, total: 1 };
    assert.equal(sonarrSearchProgress(job).text, '0 / 1 ' + label);
    for (const invalid of [{ kind: 'other' }, { current: 2 }, { current: -1 }, { total: 0 }, { total: '4' }]) {
      assert.equal(sonarrSearchProgress({ ...job, series_progress: { ...job.series_progress, ...invalid } }), null);
    }
  }
});

test('Sonarr keeps the full release title visible in the collapsed row, including episode context', () => {
  const movie = { resultKind: 'pack', season: 1, episode_numbers: [1, 2] };
  const pack = { title: 'Die Reise zum Nordkap 2025 S01 GERMAN ML 1080p WEB-DL AAC 2.0 H.265-BeispielHD' };
  assert.equal(sonarrReleaseSummary(movie, pack), pack.title);
  const ep = { ...movie, resultKind: 'episode' };
  assert.equal(sonarrReleaseSummary(ep, { title: 'Test.S01E01E02.720p.WEB.x264-GRP' }),
    'S01E01–E02 · Test.S01E01E02.720p.WEB.x264-GRP');
  assert.equal(sonarrReleaseSummary(ep, { title: 'Ohne Gruppe' }), 'S01E01–E02 · Ohne Gruppe');
  assert.equal(sonarrReleaseSummary({ ...ep, episode_numbers: [2] }, { title: 'Test.s01e02.German-GRP' }), 'Test.s01e02.German-GRP');
  assert.equal(sonarrReleaseSummary({}, {}), 'Treffer ohne Titel');
});

test('Sonarr separates packs from episodes on a shared file without changing the import data', () => {
  const hit = (search_kind, matched = false) => ({ search_kind, episode_count: matched ? 8 : undefined,
    verification: { status: matched ? 'matched' : 'mismatch', film_complete: matched, video_count: search_kind === 'pack' ? 8 : 1 } });
  const info = { series_title: 'Nordlicht', series_id: 2, season: 2 };
  const original = [
    { movie: { movie_id: 1, series_title: 'Leuchtfeuer', series_id: 1, season: 1, pack_title: 'Leuchtfeuer · Staffel 1' },
      candidates: Array.from({ length: 7 }, (_, i) => hit('pack', i === 6)) },
    ...Array.from({ length: 11 }, (_, i) => ({
      movie: { ...info, movie_id: i + 2, episode_numbers: [i + 1], pack_title: i ? null : 'Nordlicht · Staffel 2' },
      candidates: [...(i === 0 ? [hit('pack')] : []), hit('episode'), hit('episode')]
    }))
  ];
  const before = structuredClone(original);
  const groups = sonarrResultGroups(original);
  const totals = sonarrResultSummary(groups, candidateVerification);
  const counts = bucket => [bucket.groups, bucket.candidates, bucket.confirmed];
  assert.deepEqual(counts(totals.total), [13, 30, 1]);
  assert.deepEqual(counts(totals.pack), [2, 8, 1]);
  assert.deepEqual(counts(totals.episode), [11, 22, 0]);
  assert.equal(sonarrResultLabel(totals.pack.rows.get('1:1'), 'pack'), '1 Pack bestätigt · 8 Folgen');
  assert.equal(sonarrResultScope(totals.episode.rows.get('2:2')), 'S02E01–E11');
  assert.equal(groups[1].movie.pack_title, 'Nordlicht · Staffel 2');
  assert.equal(groups[2].movie.pack_title, null);
  const filtered = searchResultGroups(groups, 'verified');
  assert.equal(filtered.visibleMovies.length, 1);
  assert.equal(filtered.visibleMovies[0].candidates[0], original[0].candidates[6]);
  const visible = sonarrResultSummary(filtered.visibleMovies, candidateVerification);
  assert.deepEqual(counts(visible.total), [1, 1, 1]);
  assert.equal(visible.pack.rows.get('1:1').entries[0].candidates.length, 1);
  assert.equal(visible.pack.rows.get('1:1').entries[0].candidates[0], original[0].candidates[6]);
  assert.equal(totals.episode.rows.get('2:2').entries.length, 11);
  assert.equal(totals.episode.rows.get('2:2').entries[0].candidates[0], original[1].candidates[1]);
  assert.deepEqual(original, before);
});

test('Sonarr handles overlapping packs, episode gaps, unfinished checks and ambiguous older jobs', () => {
  const pack = { verification: { status: 'matched', film_complete: true, video_count: 3, season_count: 2 }, episode_count: 4 };
  const incomplete = { search_kind: 'episode', verification: { status: 'matched', film_complete: false } };
  const movie = { series_id: 8, series_title: 'Show', season: 0, movie_id: 7, episode_numbers: [1, 2, 4], pack_title: 'Show · Serie' };
  const groups = sonarrResultGroups([{ movie, candidates: [pack, pack, incomplete, {}, {search_kind: 'episode', verification: {status: 'pending'}}] }]);
  const stats = sonarrResultSummary(groups, candidateVerification);
  assert.equal(stats.total.candidates, 5);
  assert.equal(stats.total.confirmed, 2);
  assert.equal(stats.unknown.candidates, 1);
  const row = stats.pack.rows.get('8:0');
  assert.equal(sonarrResultScope(row), 'Specials');
  assert.equal(sonarrResultLabel(row, 'pack'), '2 Packs bestätigt');
  assert.equal(sonarrResultScope(stats.episode.rows.get('8:0')), 'S00E01–E02, E04');
  assert.equal(sonarrResultLabel(stats.episode.rows.get('8:0'), 'episode'), 'Prüfung läuft');
  assert.equal(sonarrResultSummary([], candidateVerification).total.groups, 0);
});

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

test('Sonarr file tiles use actual episode numbers, keep double episodes together and reveal file details', () => {
  const result = candidate(...[3, 5, 9].map((n, i) => ({ ...video, ordinal: i + 1, season: 2, episode_numbers: i === 1 ? [5, 6] : [n] })));
  Object.assign(result.verification, { status: 'matched', film_complete: true, reason: 'Alle 3 Videodateien stimmen überein.' });
  result.id = 'scope';
  const live = () => render(result, { movie_id: 1 }, { job_id: 'pack', library: 'sonarr' });
  const card = live();
  const check = card.children.find(n => n.tag === 'details');
  assert.equal(text(check.children[0]), 'Dateiprüfung 3 von 3 Dateien · 100 %');
  assert.equal(text(check.children[1]), result.verification.reason);
  const buttons = check.children.find(n => n.className === 'series-file-grid').children;
  assert.deepEqual(buttons.map(text), ['✓ E03', '✓ E05–E06', '✓ E09']);
  const rows = tree => descendants(tree).filter(n => n.tag === 'li' && !n.hidden).map(text);
  assert.deepEqual(rows(card), []);
  buttons[1].click();
  assert.match(rows(card)[0], /^E05–E06 Bestätigt .*Mediathek/);
  assert.deepEqual(rows(live()), rows(card));
  buttons[2].click();
  assert.equal(rows(card).length, 1);
  assert.match(rows(card)[0], /^E09 /);
  buttons[2].click();
  assert.deepEqual(rows(card), []);
  const archived = () => render(result, null, null, { library: 'sonarr' });
  result.verification.diagnostics.files[2].season = 0;
  assert.match(text(archived()), /Staffel 2 2 \/ 2 bestätigt ✓ E03 ✓ E05–E06 .*Specials 1 \/ 1 bestätigt ✓ S00E09/);
  result.verification.diagnostics.truncated = true;
  result.verification.diagnostics.files[0].episode_numbers = ['private'];
  assert.match(text(archived()), /Auszug · 100 % .*✓ Datei 1/);
  assert.doesNotMatch(text(archived()), /private|3 von 3/);
  assert.doesNotMatch(text(render(result, null, null, { library: 'radarr' })), /✓|S02E/);
});

test('A mixed season pack groups all regular episodes before Specials, retaining original file identities and NFOs', () => {
  const result = candidate({ ...video, season: 0, episode_numbers: [1] },
    ...Array.from({ length: 12 }, (_, i) => ({ ...video, ordinal: i + 2, season: 1, episode_numbers: [i + 1] })),
    row('nfo', 'verified', 39, 39, 'library'));
  Object.assign(result, { id: 'mixed', search_kind: 'pack', episode_count: 13 });
  Object.assign(result.verification, { status: 'matched', film_complete: true, video_count: 13, season_count: 1 });
  const movie = { movie_id: 2, series_title: 'Nordlicht', series_id: 34, season: 1 };
  const original = structuredClone(result);
  const groups = sonarrResultGroups([{ movie, candidates: [result] }]);
  const summary = sonarrResultSummary(groups, candidateVerification);
  assert.equal(summary.total.confirmed, 1);
  assert.equal(candidateVerification(result).packLabel, 'Staffelpack');
  assert.equal(sonarrResultLabel(summary.pack.rows.get('34:1'), 'pack'), '1 Pack bestätigt · 12 Folgen + 1 Special');
  const live = () => render(result, movie, { job_id: 'pack', library: 'sonarr' });
  const grids = card => descendants(card).filter(n => n.className === 'series-file-grid');
  const visible = card => descendants(card).filter(n => n.tag === 'li' && !n.hidden).map(text);
  const card = live();
  const [regular, specials, nfos] = grids(card);
  assert.match(text(card), /14 von 14 Dateien · 100 %.*Staffel 1 12 \/ 12 bestätigt.*Specials 1 \/ 1 bestätigt/);
  assert.equal(regular.dataset.season, '1');
  assert.equal(regular.children.length, 12);
  assert.equal(text(regular.children[0]), '✓ E01');
  assert.equal(specials.dataset.season, '0');
  assert.deepEqual(specials.children.map(text), ['✓ S00E01']);
  assert.deepEqual(nfos.children.map(text), ['✓ NFO']);
  regular.children[0].click();
  assert.match(visible(card)[0], /^E01 /);
  specials.children[0].click();
  assert.equal(visible(card).length, 1);
  assert.match(visible(card)[0], /^S00E01 /);
  assert.deepEqual(visible(live()), visible(card));
  nfos.children[0].click();
  assert.deepEqual(visible(card), ['NFO Bestätigt 39 Byte Mediathek · 1 Kandidat']);
  nfos.children[0].click();
  assert.deepEqual(result, original);
});

test('Specials in a partial pack keep separate file counts without implying complete coverage in an excerpt', () => {
  const result = candidate({ ...video, season: 2, episode_numbers: [1, 2] },
    { ...video, ordinal: 2, season: 0, episode_numbers: [1], status: 'mismatch', verified_bytes: 0 });
  const archived = () => render(result, null, null, { library: 'sonarr' });
  assert.match(text(archived()), /Staffel 2 1 \/ 1 bestätigt ✓ E01–E02 .*Specials 0 \/ 1 bestätigt ✕ S00E01/);
  result.verification.diagnostics.truncated = true;
  assert.match(text(archived()), /Staffel 2 Auszug ✓ S02E01–E02 .*Specials Auszug ✕ S00E01/);
  assert.doesNotMatch(text(archived()), /1 \/ 1 bestätigt/);
});

test('Sonarr groups NFOs below the videos and remembers only the selected file across refreshes', () => {
  const files = Array.from({ length: 8 }, (_, i) => {
    const bytes = i === 6 ? 514 : i === 7 ? 507 : 498;
    return [row('nfo', 'verified', bytes, bytes, 'renamed', 1, i + 1),
      { ...video, ordinal: i + 1, season: 2, episode_numbers: [i + 1] }];
  }).flat();
  const result = candidate(...files);
  Object.assign(result.verification, { status: 'matched', film_complete: true });
  result.id = 'nfo-tiles';
  const live = () => render(result, { movie_id: 1 }, { job_id: 'pack', library: 'sonarr' });
  const groups = card => descendants(card).filter(n => n.className === 'series-file-grid');
  const visible = card => descendants(card).filter(n => n.tag === 'li' && !n.hidden).map(text);
  const card = live();
  assert.match(text(card), /16 von 16 Dateien · 100 %/);
  const [episodes, nfos] = groups(card);
  assert.equal(episodes.children.length, 8);
  assert.deepEqual(nfos.children.map(text), Array.from({ length: 8 }, (_, i) => '✓ NFO ' + (i + 1)));
  assert.deepEqual(visible(card), []);
  episodes.children[0].click();
  assert.match(visible(card)[0], /^E01 Bestätigt/);
  nfos.children[0].click();
  assert.deepEqual(visible(card), ['NFO 1 Bestätigt 498 Byte Mediathek · anderer Dateiname · 1 Kandidat']);
  const refreshed = live();
  assert.deepEqual(visible(refreshed), visible(card));
  const seventh = groups(refreshed)[1].children[6];
  seventh.click();
  assert.deepEqual(visible(refreshed), ['NFO 7 Bestätigt 514 Byte Mediathek · anderer Dateiname · 1 Kandidat']);
  seventh.click();
  assert.deepEqual(visible(refreshed), []);
  assert.equal(groups(render(result, null, null, { library: 'radarr' })).length, 0);
});

test('Archived NFO tiles keep their own numbering, warn about missing files and leave subtitles visible', () => {
  const result = candidate({ ...video, season: 3, episode_numbers: [7] },
    row('nfo', 'size_mismatch', 41, 0, 'none'), row('nfo', 'missing', 48, 0, 'none', 0, 2),
    { ...video, ordinal: 2, season: 3, episode_numbers: [11] }, row('subtitle', 'verified', 20, 20, 'library'));
  const card = render(result, null, null, { library: 'sonarr' });
  const [episodes, nfos] = descendants(card).filter(n => n.className === 'series-file-grid');
  assert.deepEqual(episodes.children.map(text), ['✓ E07', '✓ E11']);
  assert.deepEqual(nfos.children.map(text), ['✕ NFO 1', '? NFO 2']);
  assert.equal(nfos.children[0].title, 'NFO 1 · Größe weicht ab');
  assert.equal(nfos.children[1].title, 'NFO 2 · Fehlt');
  nfos.children[1].click();
  assert.deepEqual(descendants(card).filter(n => n.tag === 'li' && !n.hidden).map(text),
    ['NFO 2 Fehlt 48 Byte 0 Kandidaten', 'Untertitel Bestätigt 20 Byte Mediathek · 1 Kandidat']);
  const single = render(candidate(video, row('nfo', 'missing', 48, 0, 'none', 0)), null, null, { library: 'sonarr' });
  assert.match(text(single), /NFO Fehlt 48 Byte/);
  assert.equal(descendants(single).some(n => n.className === 'series-file-grid'), false);
});

test('Sonarr keeps imports blocked on a partial pack, including an archived result', () => {
  const result = candidate(video, row('video', 'partial', 500, 300, 'library', 1, 2),
    row('sample', 'ambiguous', 100, 0, 'none', 2));
  const live = render(result, { movie_id: 1 }, { job_id: 'b', library: 'sonarr' });
  const archived = render(result, null, null, { library: 'sonarr' });
  for (const card of [live, archived]) {
    assert.match(text(card), /1 von 3 Dateien · /);
    assert.match(text(card), /✓ Datei 1 ◐ Datei 2/);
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

const incompleteSearchNote = vm.runInNewContext(section('batchNumber(', 'openQuiBatch(')
  + section('searchScopeCount(', 'searchAutoAllowed(')
  + section('incompleteSearchNote(', 'seriesFileGrid(') + '\nincompleteSearchNote', {
  el(tag, className, text) {
    return { tag, className, text, children: [], append(child) { this.children.push(child); } };
  }
});

test('Sonarr groups rate limits per affected file despite different phases and verification counts', () => {
  const limit = 'Suche unvollständig oder Ergebnisgrenze erreicht. Qui: Suchlimit erreicht.';
  const old = 'Einzelfolge · ' + limit + ' Später ausdrücklich erneut suchen.';
  const pack = 'Staffelpack · ' + limit + ' Bitte später erneut suchen.';
  const files = Array.from({ length: 135 }, (_, i) => Object.freeze({ message:
    (i === 0 ? pack + ' ' + old : i === 1 ? 'Nur Staffelpacks geprüft. ' + pack : old)
    + ' Dateiprüfung: 0 passend, ' + i + ' abweichend, 1 nicht prüfbar.' }));
  const note = incompleteSearchNote(files, { library: 'sonarr', total: 5719 });
  assert.deepEqual(note.children.map(n => n.text), [
    'Suche unvollständig · 135 von 5.719 Episodendateien',
    '135 Episodendateien · Qui-Suchlimit erreicht (HTTP 429)',
    'Details findest du in der History.'
  ]);
});

test('Radarr groups matching warnings by frequency without merging unrelated failures', () => {
  const files = ['Andere Meldung.', 'Suche unvollständig oder Ergebnisgrenze erreicht. Indexer fehlt.',
    'Indexer fehlt. Dateiprüfung: 0 passend, 2 abweichend, 0 nicht prüfbar.', 'Qui: Suchlimit erreicht. Bitte später erneut suchen.']
    .map(message => ({ message }));
  const note = incompleteSearchNote(files, { library: 'radarr', total: 12 });
  assert.deepEqual(note.children.map(n => n.text), [
    'Suche unvollständig · 4 von 12 Filmen', '2 Filme · Indexer fehlt.',
    '1 Film · Andere Meldung.', '1 Film · Qui-Suchlimit erreicht (HTTP 429)',
    'Details findest du in der History.'
  ]);
});

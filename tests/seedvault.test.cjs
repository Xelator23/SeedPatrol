'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = ['release-groups', 'seedvault'].map(name =>
  readFileSync(join(__dirname, '../linkcheck/static/' + name + '.js'), 'utf8')).join('\n');
const { selectSeedVaultSource: select, seedVaultRequest: request, seedVaultTargetChoices, appendSeedVaultFiles, appendSeedVaultMovieMatch, seedVaultRetryLabel,
  seedVaultReady, seedVaultSettings, seedVaultCanTransfer, seedVaultSourcePrompt, seedVaultResultsPath, seedVaultChanges, seedVaultPendingHeading,
  seedVaultRetryRequest, renderSeedVaultStats, seedVaultSeederText, seedVaultMediaRows, seedVaultDiscRows,
  seedVaultCoverRows, seedVaultMultiReleaseMovies, seedVaultMultiReleaseSeasons, seedVaultReleaseRows, seedVaultReleaseMenu, seedVaultSwarm,
  seedVaultPosters, seedVaultTorrentRows, seedVaultFilterTorrents, seedVaultResolutionOptions, seedVaultFilterParts } =
  vm.runInNewContext(source + '\n({selectSeedVaultSource, seedVaultRequest, seedVaultTargetChoices, appendSeedVaultFiles, appendSeedVaultMovieMatch, seedVaultRetryLabel,' +
    'seedVaultReady, seedVaultSettings, seedVaultCanTransfer, seedVaultSourcePrompt, seedVaultResultsPath, seedVaultChanges, seedVaultPendingHeading,' +
    'seedVaultRetryRequest, renderSeedVaultStats, seedVaultSeederText, seedVaultMediaRows, seedVaultDiscRows,' +
    'seedVaultCoverRows, seedVaultMultiReleaseMovies, seedVaultMultiReleaseSeasons, seedVaultReleaseRows, seedVaultReleaseMenu, seedVaultSwarm,' +
    'seedVaultPosters, seedVaultTorrentRows, seedVaultFilterTorrents, seedVaultResolutionOptions, seedVaultFilterParts})',
    { Option: class { constructor(text, value) { this.text = text; this.value = value; } } });
const single = { id: 'a', key: 'series', library: 'sonarr', season: 1, episodes: [2], category: 'A' };
const anime = { profile_id: 7, root: '/library/anime', series_type: 'anime', name: 'Anime' };

const el = (tag, css, text) => ({ tag, css, text, dataset: {}, setAttribute(name, value) { this[name] = value; },
  children: [], append(...nodes) { this.children.push(...nodes); },
  replaceChildren() { this.children.length = 0; } });

test('old settings stay category-only and each active source group needs a selection', () => {
  const legacy = { enabled: true, categories: ['Archiv'] };
  assert.equal(seedVaultReady(legacy), true);
  assert.equal(seedVaultReady({ ...legacy, enabled: false }), false);
  assert.equal(seedVaultReady({ enabled: true, tags: ['HD'] }), false);
  assert.equal(seedVaultReady({ ...legacy, source_mode: 'tags' }), false);
  assert.equal(seedVaultReady({ enabled: true, source_mode: 'tags', categories: [], tags: ['HD'] }), true);
  for (const source_mode of ['any', 'both']) {
    const config = { ...legacy, source_mode, tags: ['HD', 'UHD'] };
    assert.equal(seedVaultReady(config), true);
    assert.equal(seedVaultReady({ ...config, categories: [] }), false);
    assert.equal(seedVaultReady({ ...config, tags: [] }), false);
    assert.match(seedVaultSourcePrompt({ ...legacy, source_mode }), /mindestens einen Tag/);
    assert.match(seedVaultSourcePrompt({ ...config, categories: [] }), /mindestens eine Kategorie/);
    assert.match(seedVaultSourcePrompt({ ...config, categories: [], tags: [] }), /eine Kategorie und einen Tag/);
  }
});

test('saving ignores hidden source and transfer choices without mutating the draft', () => {
  const draft = { enabled: true, source_mode: 'tags', tags: ['HD'], categories: ['Filme'],
    radarr_category: 'Filme', radarr_keep_category: true, radarr_add_tags: ['Geprüft'], radarr_remove_tags: ['HD'],
    sonarr_category: '', sonarr_add_tags: ['Serie'], sonarr_remove_tags: ['Neu'] };
  const saved = structuredClone(seedVaultSettings(draft));
  assert.deepEqual(saved.categories, []);
  assert.deepEqual(saved.tags, ['HD']);
  assert.equal(saved.radarr_category, '');
  assert.equal(seedVaultCanTransfer(saved, 'radarr'), true);
  assert.deepEqual(saved.radarr_add_tags, ['Geprüft']);
  assert.deepEqual(saved.radarr_remove_tags, ['HD']);
  assert.equal(seedVaultCanTransfer(saved, 'sonarr'), false);
  assert.deepEqual(saved.sonarr_add_tags, []);
  assert.deepEqual(saved.sonarr_remove_tags, []);
  assert.equal(draft.radarr_category, 'Filme');
  assert.deepEqual(draft.sonarr_add_tags, ['Serie']);
  const categoriesOnly = seedVaultSettings({ ...draft, source_mode: 'categories', sonarr_category: 'Serien' });
  assert.deepEqual([...categoriesOnly.tags], []);
  assert.deepEqual([...categoriesOnly.categories], ['Filme']);
  assert.equal(seedVaultCanTransfer(categoriesOnly, 'sonarr'), true);
  assert.deepEqual([...categoriesOnly.sonarr_add_tags], ['Serie']);
  for (const source_mode of ['any', 'both']) {
    const both = seedVaultSettings({ ...draft, source_mode });
    assert.deepEqual([...both.categories], ['Filme']);
    assert.deepEqual([...both.tags], ['HD']);
  }
});

test('inventory requests distinguish all, no tag, no category and encoded names', () => {
  assert.equal(seedVaultResultsPath(null, null), 'results?covers=1');
  assert.equal(seedVaultResultsPath('', ''), 'results?covers=1&category=&tag=');
  assert.equal(seedVaultResultsPath(null, '4K & HDR'), 'results?covers=1&tag=4K%20%26%20HDR');
  assert.equal(seedVaultResultsPath('TV/DE', null), 'results?covers=1&category=TV%2FDE');
  assert.equal(seedVaultResultsPath('A+B', 'Prüfen#2'), 'results?covers=1&category=A%2BB&tag=Pr%C3%BCfen%232');
});

test('only an inferred movie gets a review link with the confirmed year and TMDB ID', () => {
  const el = (tag, style, text) => ({ tag, text, children: [], append(child) { this.children.push(child); } });
  const panel = el('div');
  const row = { year: 2024, external_id: 1033462 };
  appendSeedVaultMovieMatch(el, panel, row);
  assert.equal(panel.children.length, 0);
  appendSeedVaultMovieMatch(el, panel, { ...row, inferred_movie: 'Secret Division 749' });
  const [line] = panel.children;
  assert.match(line.text, /Automatisch zugeordnet · Secret Division 749 \(2024\)/);
  const [link] = line.children;
  assert.equal(link.href, 'https://www.themoviedb.org/movie/1033462?language=de-DE');
  assert.equal(link.rel, 'noopener noreferrer');
  appendSeedVaultMovieMatch(el, panel, { year: 2015, external_id: 42, inferred_movie: '4 Koenige', display_title: '4 Könige' });
  assert.match(panel.children[1].text, /Automatisch zugeordnet · 4 Könige \(2015\)/);
  appendSeedVaultMovieMatch(el, panel, { year: 2024, external_id: 1181546, inferred_movie: 'Rohbau', torrent_year: 2023 });
  assert.match(panel.children[3].text, /2023.*alternatives Jahr.*2024/);
  appendSeedVaultMovieMatch(el, panel, { year: 2025, external_id: 77, inferred_movie: 'Träume leben weiter',
    display_title: 'Träume leben weiter – Die Geschichte von Emilia und Yuna', review_movie: true });
  assert.match(panel.children[4].text, /Vorschlag prüfen · Träume leben weiter – Die Geschichte von Emilia und Yuna/);
  assert.match(panel.children[5].text, /Jahr und Untertitel/);
});

test('transfer previews show the actual tag changes and never announce changes for partial packs', () => {
  const entry = { category: '', destination: '', keep_category: true, complete: true,
    add_tags: ['Geprüft', 'Archiv'], remove_tags: ['Neu'] };
  assert.deepEqual([...seedVaultChanges(entry)], [
    'Kategorie · Ohne Kategorie (unverändert)', 'Tags hinzufügen · Geprüft, Archiv', 'Tags entfernen · Neu'
  ]);
  assert.deepEqual([...seedVaultChanges({ ...entry, category: 'A', destination: 'B', keep_category: false, complete: false })],
    ['Kategorie · A (unverändert)']);
  assert.deepEqual([...seedVaultChanges({ category: 'A', destination: 'B' })], ['Kategorie · A → B']);
});

test('tag retries are distinguishable from mixed transfers and pending category changes', () => {
  assert.equal(seedVaultPendingHeading([{ tags_pending: true }]), 'Offene Tag-Änderungen');
  assert.equal(seedVaultPendingHeading([{ tags_pending: true }, { naming_pending: true }]), 'Offene Übernahmen');
  assert.equal(seedVaultPendingHeading([{}]), 'Offene Kategoriewechsel');
  assert.equal(seedVaultPendingHeading([{ keep_category: true }]), 'Offene Übernahmen');
  assert.equal(seedVaultRetryLabel({ keep_category: true }), 'Übernahme erneut prüfen');
  assert.equal(seedVaultRetryLabel({ keep_category: true, tags_pending: true }), 'Tags erneut prüfen');
  assert.equal(seedVaultRetryLabel({ tags_pending: true }), 'Tags erneut prüfen');
  assert.deepEqual({ ...seedVaultRetryRequest({ retry_id: 'tags', tags_pending: true }) }, { retry_id: 'tags' });
});

function posterGrid() {
  const requests = [];
  const posters = seedVaultPosters('/api/seedvault/posters/', () => ({
    set src(url) { this.url = url; requests.push(url); },
    getAttribute(name) { if (name === 'src') return this.url; },
    remove() { if (this.parentNode) this.parentNode.image = null; this.parentNode = null; }
  }));
  const card = () => ({
    querySelector() { return this.image; },
    append(image) { image.remove(); this.image = image; image.parentNode = this; }
  });
  const render = (node, token) => {
    node.visible = false;
    posters.render(node, token, { lazy: true, onLoad: () => { node.visible = true; } });
  };
  const rebuild = (nodes, draw) => posters.rebuild({ querySelectorAll: () => nodes.map(n => n.image).filter(Boolean) }, draw);
  return { requests, card, render, rebuild };
}

test('a refreshed inventory reuses each loaded image once, only for a newly confirmed token', () => {
  const { requests, card, render, rebuild } = posterGrid();
  const token = 'a'.repeat(64), changed = 'b'.repeat(64);
  const old = card(), same = card(), other = card(), duplicate = card();
  render(old, token);
  const image = old.image;
  image.complete = true;
  image.naturalWidth = 500;
  image.onload();
  assert.equal(image.onload, null);
  render(old, token);
  assert.equal(old.visible, true);
  rebuild([old], () => {
    render(other, changed);
    assert.notEqual(other.image, image);
    render(same, token);
    assert.equal(same.image, image);
    assert.equal(same.visible, true);
    render(duplicate, token);
    assert.notEqual(duplicate.image, image);
  });
  assert.deepEqual(requests, [token, changed, token].map(t => '/api/seedvault/posters/' + t));
  render(same, undefined);
  assert.equal(same.image, null);
  assert.equal(same.visible, false);
});

test('pending, failed and retired grid images cannot leak into later inventories', () => {
  const { card, render, rebuild } = posterGrid();
  const token = 'a'.repeat(64);
  const old = card(), fresh = card(), later = card();
  render(old, token);
  rebuild([old], () => render(fresh, token));
  assert.notEqual(fresh.image, old.image);
  fresh.image.onerror();
  assert.equal(fresh.image, null);
  old.image.complete = true;
  old.image.naturalWidth = 500;
  old.image.onload();
  rebuild([old], () => render(later, 'invalid'));
  assert.equal(later.image, undefined);
  render(later, token);
  assert.notEqual(later.image, old.image);
  assert.equal(later.visible, false);
});

test('default covers group versions and seasons, preserving the original selections and explicit filters', () => {
  const movie = { key: 'film', id: 'm', library: 'radarr', season: null, episodes: [] };
  const sources = [movie, { ...movie, id: 'm2' }, single, { ...single, id: 'b', pack: true, episodes: [2, 3] },
    { ...single, id: 'c', season: 2 }, { key: '', id: 'u' }, { key: '', id: 'v' }]
    .map(item => ({ items: [item], source: [item] }));
  const all = seedVaultCoverRows(sources, '');
  assert.equal(all.length, 4);
  assert.equal(all[0].parts.length, 2);
  assert.equal(all[1].parts.length, 3);
  assert.equal(seedVaultCoverRows(sources, 'series').length, 1);
  assert.equal(seedVaultCoverRows(sources, 'season').length, 2);
  const episodes = seedVaultCoverRows(sources, 'episodes');
  assert.equal(episodes.length, 3);
  assert.equal(episodes[0].parts.length, 2);
  assert.equal(episodes[1].parts[0].items[0].id, 'b');
  assert.equal(episodes[1].number, 3);
});

test('multiple movie releases require distinct torrents and the same identified film', () => {
  const movie = { library: 'radarr', key: 'radarr:1', title: 'Film', id: 'm', hash: 'a' };
  const source = (...items) => ({ items, source: items });
  const sources = [
    source(movie, { ...movie, id: 'm2' }),
    source({ ...movie, id: 'm3' }),
    source({ ...movie, key: 'radarr:2', hash: 'b' }),
    source({ ...movie, key: '', hash: 'c' }),
    source({ ...movie, key: '', hash: 'd' }),
    source({ ...movie, hash: '' }),
    source({ ...single, hash: 'e' }), source({ ...single, hash: 'f' })
  ];
  assert.equal(seedVaultMultiReleaseMovies(sources, () => true).length, 0);
});

test('searching one release keeps all sources of the matching film together for covers and list', () => {
  const source = (key, hash) => {
    const items = [{ library: 'radarr', key, hash }];
    return { items, source: items };
  };
  const sources = [source('film', 'a'), source('other', 'b'), source('film', 'c'), source('other', 'd')];
  assert.equal(seedVaultMultiReleaseMovies(sources, () => true).length, 2);
  const matches = seedVaultMultiReleaseMovies(sources, item => item.hash === 'c');
  assert.equal(matches.length, 1);
  assert.equal(matches[0].first.key, 'film');
  assert.deepEqual([...matches[0].parts], [sources[0], sources[2]]);
  assert.equal(seedVaultMultiReleaseMovies(sources, () => false).length, 0);
  assert.equal(seedVaultMultiReleaseMovies(sources.slice(0, 2), () => true).length, 0);
});

function seasonSource(hash, season, episodes, key = 'series') {
  const items = episodes.map((number, i) => ({ ...single, key, season, hash, id: hash + ':' + i,
    pack: episodes.length > 1, episodes: [number].flat() }));
  return { items, source: items };
}

test('group counts follow the actual film rows in multi-release cover, list and search views', () => {
  const menu = { value: '', replaceChildren(...options) { this.options = options; } };
  const sources = ['Alpha', 'Alpha', 'Beta'].map((release_group, hash) => {
    const items = [{ hash: 'movie' + hash, key: 'id', library: 'radarr', release_group }];
    return { items, source: items };
  });
  const movies = seedVaultMultiReleaseMovies(sources, () => true);
  const options = (covers, match) => {
    const rows = seedVaultReleaseRows(movies, [], 'movie', covers);
    seedVaultReleaseMenu(menu, rows, match, covers ? [] : movies);
    return menu.options.map(o => o.text);
  };
  assert.deepEqual(options(true), ['Alle Release-Gruppen (1)', 'Alpha (1)', 'Beta (1)']);
  assert.deepEqual(options(false), ['Alle Release-Gruppen (3)', 'Alpha (2)', 'Beta (1)']);
  const search = item => item.hash === 'movie0';
  menu.value = 'beta';
  assert.deepEqual(options(true, search), ['Alle Release-Gruppen (1)', 'Alpha (1)']);
  assert.equal(menu.value, '');
  assert.deepEqual(options(false, search), ['Alle Release-Gruppen (3)', 'Alpha (2)']);
});

test('one multi-episode file counts once per visible episode and once in a season or series', () => {
  const menu = { value: '', replaceChildren(...options) { this.options = options; } };
  const sources = [seasonSource('a', 1, [[1, 2], 3]), seasonSource('b', 1, [1, 2]), seasonSource('c', 2, [1])];
  for (const part of sources) for (const file of part.items) file.release_group = part === sources[1] ? 'Beta' : 'Alpha';
  const options = type => {
    seedVaultReleaseMenu(menu, seedVaultCoverRows(sources, type), null, []);
    return menu.options.map(o => o.text);
  };
  assert.deepEqual(options('series'), ['Alle Release-Gruppen (1)', 'Alpha (1)', 'Beta (1)']);
  assert.deepEqual(options('season'), ['Alle Release-Gruppen (2)', 'Alpha (2)', 'Beta (1)']);
  assert.deepEqual(options('episodes'), ['Alle Release-Gruppen (4)', 'Alpha (4)', 'Beta (2)']);
});

test('resolution filter keeps only matching releases and episodes after deciding which titles have alternatives', () => {
  const films = ['4K', '1080p'].map((resolution, i) => {
    const items = [{ hash: 'film' + i, library: 'radarr', key: 'film', resolution }];
    return { items, source: items };
  });
  const [movie] = seedVaultMultiReleaseMovies(films, () => true, '1080p');
  assert.equal(movie.first.hash, 'film1');
  assert.equal(movie.parts.length, 1);
  assert.equal(seedVaultMultiReleaseMovies(films, item => item.hash === 'film0', '1080p').length, 0);
  const packs = [seasonSource('a', 1, [1, 2]), seasonSource('b', 1, [1, 2])];
  packs[0].items[0].resolution = '720p';
  packs[0].items[1].resolution = '1080p';
  const [season] = seedVaultMultiReleaseSeasons(packs, () => true, '1080p');
  assert.equal(season.parts.length, 1);
  assert.deepEqual(season.first.episodes, [2]);
  assert.equal(season.parts[0].items.length, 1);
  assert.equal(seedVaultFilterParts(packs, 'unknown')[0].items.length, 2);
  assert.equal(seedVaultFilterParts(packs, ''), packs);
  assert.equal(packs[0].items.length, 2);
});

test('release group narrows alternative movies and season packs without changing the source selection', () => {
  const movies = ['ALPHA', 'Beta'].map(hash => {
    const items = [{ hash, library: 'radarr', key: 'film', torrent: 'Film.2023.1080p-' + hash }];
    return { items, source: items };
  });
  const [movie] = seedVaultMultiReleaseMovies(movies, () => true, '', 'beta');
  assert.equal(movie.first.hash, 'Beta');
  assert.equal(movie.parts.length, 1);
  const packs = [seasonSource('one', 1, [1, 2]), seasonSource('two', 1, [1, 2])];
  packs[0].items[0].torrent = 'Show.S01.720p-Alpha';
  packs[0].items[1].torrent = 'Show.S01.1080p-BETA';
  const [season] = seedVaultMultiReleaseSeasons(packs, () => true, '', 'beta');
  assert.equal(season.parts.length, 1);
  assert.equal(season.parts[0].items.length, 1);
  assert.deepEqual(season.first.episodes, [2]);
  assert.equal(season.parts[0].source.length, 2);
});

test('inventory combines group and resolution on one file and includes discs and skipped torrents', () => {
  const disc = { kind: 'iso', path: 'Movie.iso', torrent_name: 'Film.2010.DVD-XYZ', categories: ['Archiv'] };
  const items = [{ hash: 'a', resolution: '720p', relative_path: 'Show.S01E01.720p-Alpha.mkv' },
    { hash: 'a', resolution: '1080p', relative_path: 'Show.S01E02.1080p-Beta.mkv' }];
  const torrents = [{ hash: 'a', name: 'Pack', discs: [] }, { hash: 'b', name: disc.torrent_name, discs: [disc] },
    { hash: 'c', name: 'Sternen.Stadt.S10.German.WS.dTV.XviD-dEm', status: 'skipped', discs: [] }];
  const rows = seedVaultTorrentRows(torrents, items, [disc]);
  const find = (group, res = '', status = 'total') => seedVaultFilterTorrents(rows, status, '', null, null, res, group);
  assert.equal(find('beta', '1080p')[0].torrent.hash, 'a');
  assert.equal(find('beta', '720p').length, 0);
  assert.equal(find('dem', 'unknown', 'skipped')[0].torrent.hash, 'c');
  assert.equal(find('xyz')[0].torrent.hash, 'b');
  assert.equal(seedVaultDiscRows([disc], 'discs', '', undefined, '', 'xyz').length, 1);
  assert.equal(seedVaultDiscRows([disc], 'discs', '', undefined, '', 'alpha').length, 0);
});

test('the inventory uses each torrent label when two releases share a disc path', () => {
  const disc = { kind: 'iso', path: 'Movie.iso' };
  const rows = seedVaultTorrentRows(['XYZ', 'Alpha'].map(hash => ({
    hash, name: 'Film.2010.DVD-' + hash, discs: [disc]
  })), [], [disc]);
  const matches = seedVaultFilterTorrents(rows, 'total', '', null, null, '', 'xyz');
  assert.equal(matches.length, 1);
  assert.equal(matches[0].torrent.hash, 'XYZ');
  assert.equal(disc.torrent, undefined);
});

test('resolutions distinguish scan types, use torrent sources and include discs and unidentified torrents', () => {
  const disc = { kind: 'iso', path: 'Movie.iso', resolution: '2160p', categories: ['Archiv'] };
  const items = ['1080i', '1080p', '720p', '4K', 'UHD'].map(resolution => ({ resolution, hash: 'a' }));
  const torrents = [{ hash: 'a', name: 'Pack', discs: [] }, { hash: 'b', name: 'Movie', discs: [{ path: disc.path }] },
    { hash: 'c', name: 'Other', discs: [] }];
  const rows = seedVaultTorrentRows(torrents, items, [disc]);
  assert.deepEqual([...seedVaultResolutionOptions(items, [disc], rows)], ['2160p', '1080p', '1080i', '720p', 'unknown']);
  const filter = value => seedVaultFilterTorrents(rows, 'total', '', () => '', () => '', value);
  assert.equal(filter('2160p').length, 2);
  assert.equal(filter('720p')[0].torrent.hash, 'a');
  assert.equal(filter('unknown')[0].torrent.hash, 'c');
  assert.equal(seedVaultDiscRows([disc], 'discs', '', undefined, '1080p').length, 0);
  assert.equal(seedVaultDiscRows([disc], 'discs', '', undefined, '2160p').length, 1);
});

test('only distinct packs of the same identified series and season count as multiple releases', () => {
  const pack = seasonSource('a', 1, [1, 2]);
  const mixed = seasonSource('mixed', 1, [2]);
  mixed.items[0].pack = true; // Other files in that torrent belong to a different season.
  const sources = [pack, seasonSource('a', 1, [1, 2]), mixed, seasonSource('b', 2, [1, 2]),
    seasonSource('c', 1, [1]), seasonSource('d', 1, [1]), seasonSource('e', 1, [[1, 2]]),
    seasonSource('f', 1, [2, 2]), seasonSource('g', 1, [1, 2], 'other'), seasonSource('', 1, [1, 2]),
    seasonSource('h', 1, [1, 2], ''), seasonSource('i', 1, [1, 2], '')];
  assert.equal(seedVaultMultiReleaseSeasons(sources, () => true).length, 0);
});

test('season comparison keeps open pack files and searches only the matching seasons', () => {
  const partial = seasonSource('a', 0, [1, 2]);
  partial.items = partial.source.slice(1); // One file remains after filtering by status.
  const alternative = seasonSource('b', 0, [[1, 2], 3]);
  const sources = [partial, alternative, seasonSource('single', 0, [2]), seasonSource('solo', 1, [1, 2]),
    seasonSource('c', 2, [1, 2]), seasonSource('d', 2, [1, 2])];
  const seasons = seedVaultMultiReleaseSeasons(sources, () => true);
  assert.deepEqual(Array.from(seasons, row => row.first.season), [0, 2]);
  const series = seedVaultMediaRows(seasons.flatMap(row => row.parts), 'series');
  assert.equal(series.length, 1);
  assert.equal(series[0].parts.length, 4);
  const results = seedVaultMultiReleaseSeasons(sources, item => item.hash === 'b');
  assert.equal(results.length, 1);
  assert.deepEqual([...results[0].parts], [partial, alternative]);
  assert.equal(results[0].parts[0].items.length, 1);
  assert.equal(seedVaultMultiReleaseSeasons(sources, item => item.hash === 'single').length, 0);
  assert.equal(seedVaultMultiReleaseSeasons(sources, item => item.id === partial.source[0].id).length, 0);
});

test('overview combines multi-release films and seasons and preserves the list actions of each source', () => {
  const sources = ['a', 'b'].map(hash => {
    const items = [{ title: 'Nordlicht', library: 'radarr', key: 'radarr:1', hash }];
    return { items, source: items };
  });
  for (const pack of [seasonSource('c', 1, [1, 2]), seasonSource('d', 1, [1, 2]), seasonSource('e', 2, [1, 2])]) {
    for (const item of pack.items) item.title = 'Abendrot';
    sources.push(pack);
  }
  const movies = seedVaultMultiReleaseMovies(sources, () => true);
  const seasons = seedVaultMultiReleaseSeasons(sources, () => true);
  assert.deepEqual([...seedVaultReleaseRows(movies, seasons, '', true)], [seasons[0], movies[0]]);
  assert.deepEqual([...seedVaultReleaseRows(movies, seasons, '', false)], [seasons[0], sources[0], sources[1]]);
  assert.deepEqual([...seasons[0].parts], [sources[2], sources[3]]);
  assert.deepEqual([...seedVaultReleaseRows([], seasons, '', true)], [seasons[0]]);
  assert.deepEqual([...seedVaultReleaseRows([], [], '', false)], []);
});

test('cover swarms never add seeders across sources or episodes', () => {
  const sources = (...counts) => counts.map(seeders => ({ items: [{ seeders }, { seeders }] }));
  assert.equal(seedVaultSwarm(sources(0)), '0 Seeder');
  assert.equal(seedVaultSwarm(sources(2, 2)), '2 Seeder');
  assert.equal(seedVaultSwarm(sources(3, 0, 7)), '0–7 Seeder');
  assert.equal(seedVaultSwarm(sources(2, null)), 'Seeder je Quelle');
});

test('seeder labels distinguish reported zero, connected seeds and snapshots without swarm data', () => {
  const pack = { seeders: 7, connected_seeders: 0 };
  assert.equal(seedVaultSeederText(pack), '7 Seeder');
  assert.equal(seedVaultSeederText(pack, true), '7 Seeder im Schwarm · 0 verbunden');
  assert.equal(seedVaultSeederText({ seeders: 0 }), '0 Seeder');
  assert.equal(seedVaultSeederText({ seeders: 1234 }, true), '1.234 Seeder im Schwarm');
  assert.equal(seedVaultSeederText({}), 'Seeder unbekannt');
  assert.equal(seedVaultSeederText({ seeders: null, connected_seeders: 1 }, true), 'Seeder unbekannt · 1 verbunden');
  assert.equal(seedVaultSeederText({ seeders: -1, connected_seeders: -1 }, true), 'Seeder unbekannt');
});

test('inventory shows independent torrent, media and disc counts and resets older reports', () => {
  const fields = { 'sv-movies': {}, 'sv-series': {}, 'sv-seasons': {}, 'sv-episodes': {}, 'sv-disc-stats': el('div'),
    'sv-disc-total': {}, 'sv-torrents': {}, 'sv-torrent-filters': el('div') };
  const render = stats => renderSeedVaultStats(id => fields[id], el, stats);
  render({ torrents: { total: 297, recognized: 270, unknown: 22, skipped: 5, error: 0 },
    movies: { total: 168, linked: 2 }, series: { total: 32 }, seasons: { total: 83 },
    episodes: { total: 1881, linked: 6 }, discs: { iso: 5, unknown: 1 } });
  assert.equal(fields['sv-torrents'].textContent, '297');
  assert.equal(fields['sv-disc-total'].textContent, '6');
  const filters = fields['sv-torrent-filters'].children;
  assert.deepEqual(filters.map(node => node.dataset.status), ['total', 'recognized', 'unknown', 'skipped', 'error']);
  assert.deepEqual(filters.map(node => node.children[0].text), ['297', '270', '22', '5', '0']);
  const totals = () => ['sv-movies', 'sv-series', 'sv-seasons', 'sv-episodes'].map(id => fields[id].textContent);
  assert.deepEqual(totals(), ['168', '32', '83', '1.881']);
  const discs = fields['sv-disc-stats'].children;
  assert.deepEqual(discs.map(row => row.children[1].text), ['5', '0', '0', '0', '1']);
  assert.deepEqual(discs.map(row => row.dataset.kind), ['disc-iso', 'disc-bluray', 'disc-uhd', 'disc-dvd', 'disc-unknown']);
  assert.ok(discs.every(row => row.tag === 'button' && row['aria-controls'] === 'sv-list'));
  render({ movies: { total: 0 }, series: { total: 0 }, seasons: { total: 0 }, episodes: { total: 0 }, discs: {} });
  assert.deepEqual(totals(), ['0', '0', '0', '0']);
  assert.equal(discs.length, 4);
  assert.equal(fields['sv-torrents'].textContent, '–');
  assert.equal(filters.length, 0);
});

test('torrent inventory retains releases, linked files, packs, discs and rows without usable files', () => {
  const torrents = [
    { hash: 'a', name: 'Film.1080p' }, { hash: 'b', name: 'Film.2160p' }, { hash: 'c', name: 'Pack' },
    { hash: 'd', name: 'Disc', discs: [{ kind: 'uhd', path: 'Folder/BDMV' }] },
    { hash: 'e', name: 'Trailer', status: 'skipped', reason: 'Nur Samples', tags: ['Archiviert', 'Prüfen'] },
    { hash: 'f', name: 'Ohne Jahr', status: 'unknown' },
    { hash: '', name: 'Film', status: 'error' }, { hash: '', name: 'Fehler', status: 'error' }
  ].map(t => ({ status: 'recognized', discs: [], category: 'Archiv', ...t }));
  const movie = { key: 'radarr:1', library: 'radarr', title: 'Movie' };
  const items = [
    { ...movie, hash: 'a', status: 'linked' }, { ...movie, hash: 'b', status: 'other' },
    { ...movie, hash: 'b', status: 'other' },
    { hash: 'c', title: 'Show', episode: 'S01E01' }, { hash: 'c', title: 'Show', episode: 'S01E02' }
  ];
  const rows = seedVaultTorrentRows(torrents, items);
  const find = (search = '', status = 'total') => seedVaultFilterTorrents(rows, status, search,
    item => item.title === 'Movie' ? 'Übersetzung' : item.title, item => item.episode);
  assert.equal(find().length, 8);
  assert.equal(find('übersetzung').length, 2);
  assert.equal(find('movie').length, 2);
  assert.ok(find('movie').every(row => row.releases === 2));
  assert.equal(find('movie')[0].first.status, 'linked');
  assert.equal(find('s01e02')[0].items.length, 2);
  assert.equal(find('show').length, 1);
  assert.equal(find('uhd')[0].torrent.hash, 'd');
  assert.equal(find('samples', 'skipped').length, 1);
  assert.equal(find('prüfen', 'skipped')[0].torrent.hash, 'e');
  assert.equal(find('prüfen', 'recognized').length, 0);
  assert.equal(find('film', 'error').length, 1);
  assert.equal(find('', 'error').length, 2);
  assert.equal(find('', 'unknown').length, 1);
  assert.equal(find('archiv', 'recognized').length, 4);
  assert.equal(find('movie', 'skipped').length, 0);
  assert.equal(seedVaultTorrentRows([], items).length, 0);
});

test('series and season views combine packs and singles without mixing title keys or losing sources', () => {
  const pack = { ...single, id: 'b', pack: true, episodes: [2, 3] };
  const rows = [single, pack, { ...single, season: 2 }, { ...single, key: 'other' },
    { ...single, library: 'radarr' }, { ...single, key: '' }].map(item => ({ items: [item], source: [item] }));
  const series = seedVaultMediaRows(rows, 'series');
  assert.equal(series.length, 2);
  assert.equal(series[0].parts.length, 3);
  const seasons = seedVaultMediaRows(rows, 'season');
  assert.equal(seasons.length, 3);
  assert.equal(seasons[0].parts[0].items[0], single);
  assert.equal(seasons[0].parts[1].items[0], pack);
  assert.equal(seasons[1].first.season, 2);
  assert.equal(seedVaultMediaRows(rows, 'pack'), rows);
});

test('episode view keeps only matching pack files, duplicate choices and a single selection for doubles', () => {
  const double = { ...single, id: 'b', episodes: [2, 3], pack: true };
  const other = { ...single, id: 'c', episodes: [4], pack: true };
  const source = [single, double, other];
  const rows = seedVaultMediaRows([{ source, items: [double, other] }, { source: [single], items: [single] }], 'episodes');
  assert.equal(rows.length, 3);
  assert.equal(rows[0].parts.length, 2);
  assert.equal(rows[0].parts[0].items.length, 1);
  assert.equal(rows[1].items[0], double);
  assert.equal(rows[2].items[0], other);
  const selected = new Map();
  select(selected, rows[0].parts[0].items[0], true);
  select(selected, rows[1].items[0], true);
  assert.equal(selected.size, 1);
  assert.equal(selected.get('b'), double);
});

test('disc view filters by format, category, label and path independently of open media', () => {
  const iso = { kind: 'iso', categories: ['Archiv'], tags: ['Qualität'], path: 'Folder/Film.iso' };
  const dvd = { kind: 'dvd', categories: ['Movies'], path: 'Release/VIDEO_TS' };
  const discs = [iso, dvd];
  assert.deepEqual(seedVaultDiscRows(discs, 'discs', ''), discs);
  assert.deepEqual(seedVaultDiscRows(discs, 'disc-iso', 'archiv'), [iso]);
  assert.deepEqual(seedVaultDiscRows(discs, 'discs', 'qualität'), [iso]);
  assert.deepEqual(seedVaultDiscRows(discs, 'disc-dvd', 'release'), [dvd]);
  assert.deepEqual(seedVaultDiscRows(discs, 'discs', 'dvd'), [dvd]);
  assert.deepEqual(seedVaultDiscRows(discs, 'disc-unknown', ''), []);
});

test('disc search includes localized and original titles, release names, year, season and disc number', () => {
  const first = { kind: 'uhd', path: 'Folder/D1/BDMV', categories: ['Archiv'], title: 'The Example',
    torrent_name: 'The.Example.2020.S02.COMPLETE', year: 2020, season: 2, disc_number: 1 };
  const second = { ...first, path: 'Folder/D2/BDMV', disc_number: 2 };
  const discs = [second, first];
  for (const search of ['das beispiel', 'the example', '2020', 'staffel 2', 's02.complete']) {
    assert.deepEqual(seedVaultDiscRows(discs, 'discs', search, () => 'Das Beispiel'), [first, second]);
  }
  assert.deepEqual(seedVaultDiscRows(discs, 'disc-uhd', 'disc 2'), [second]);
  assert.deepEqual(discs, [second, first]);
});

function preview(files) {
  const panel = el('article');
  appendSeedVaultFiles(el, panel, files);
  return panel.children;
}

test('new MKV shows a provisional library name, with the initial path and rule under details', () => {
  const naming = { enabled: true, service: 'Radarr', pattern: '{Movie Title} ({Release Year}) [{Quality Full}]', suggestion: 'Film (2024) […].mkv' };
  const file = { kind: 'video', action: 'link', source: '/seed/Film.2024.mkv', target: '/library/Film/Film.2024.mkv', naming };
  const [intro, row] = preview([file]);
  assert.match(intro.text, /Radarr.*nach dem Scan.*….*NFO/);
  assert.equal(row.children[0].text, 'MKV · Hardlink erstellen');
  const texts = row.children.map(node => node.text);
  assert.ok(texts.includes(file.source));
  assert.ok(texts.includes('→ /library/Film/'));
  assert.ok(texts.includes('Vorläufiger Dateiname · Radarr'));
  assert.equal(row.children.find(node => node.css === 'sv-name').text, naming.suggestion);
  assert.ok(!texts.some(text => text?.includes(file.target)));
  const details = row.children.find(node => node.tag === 'details');
  assert.deepEqual(details.children.slice(1).map(node => node.text), [naming.pattern, file.target]);
});

test('single movie shows original subtitle path after Radarr naming and distinguishes skipped files', () => {
  const naming = { enabled: true, service: 'Radarr', suggestion: 'Film (2010).mkv' };
  const movie = { kind: 'video', action: 'link', target: '/library/Film/Original.mkv', naming };
  const subtitle = { kind: 'subtitle', action: 'link', target: '/library/Film/Subs/de/release.srt' };
  const [intro, , row] = preview([movie, subtitle]);
  assert.match(intro.text, /NFOs und Untertitel behalten ihre Originalnamen/);
  assert.equal(row.children.at(-1).text, '→ ' + subtitle.target);
  assert.doesNotMatch(preview([movie, { ...subtitle, action: 'skip' }])[0].text, /und Untertitel/);
});

test('mixed Sonarr pack labels each format and explains naming without assuming a file type', () => {
  const naming = { enabled: true, service: 'Sonarr', suggestion: 'Serie - S01E01.mkv' };
  const episode = { kind: 'video', action: 'link', target: '/tv/Serie/A.mkv', naming };
  const rows = preview([episode, { ...episode, source: '/seed/B.MP4', target: '/tv/Serie/B.MP4', naming: { ...naming, suggestion: 'Serie - S01E02.MP4' } },
    { action: 'link', kind: 'subtitle', follows_naming: true, target: '/tv/Serie/A.de.srt' },
    { action: 'link', kind: 'nfo', target: '/tv/Serie/A.nfo' }]);
  assert.equal(rows.length, 5);
  assert.match(rows[0].text, /Sonarr/);
  assert.doesNotMatch(rows[0].text, /MKV|MP4/);
  assert.equal(rows[1].children[0].text, 'MKV · Hardlink erstellen');
  assert.equal(rows[2].children[0].text, 'MP4 · Hardlink erstellen');
  assert.equal(rows[2].children.find(node => node.css === 'sv-name').text, 'Serie - S01E02.MP4');
  assert.match(rows[3].children.at(-1).text, /endgültigen Namen der Videodatei/);
  assert.equal(rows[4].children.at(-1).text, '→ /tv/Serie/A.nfo');
});

test('Radarr MP4 without renaming preserves the source and target names', () => {
  const file = { kind: 'video', action: 'link', source: '/seed/Film.mp4', target: '/movies/Film/Film.mp4',
    naming: { enabled: false, service: 'Radarr' } };
  const [intro, row] = preview([file]);
  assert.doesNotMatch(intro.text, /MKV/);
  assert.deepEqual(row.children.map(node => node.text), ['MP4 · Hardlink erstellen', file.source, '→ ' + file.target]);
});

test('disabled naming, existing videos and old plans keep the exact target', () => {
  const file = { kind: 'video', action: 'link', target: '/library/Film.mkv' };
  const rows = preview([{ ...file, naming: { enabled: false, service: 'Radarr' } }, file, { ...file, action: 'replace', naming: { enabled: true } }]);
  assert.match(rows[0].text, /deaktiviert/);
  for (const row of rows.slice(1)) assert.equal(row.children.at(-1).text, '→ ' + file.target);
});

test('retry labels distinguish incomplete naming from a pending category change', () => {
  const missing = { retry_id: 'missing', naming_pending: true, restore_link: true };
  assert.equal(seedVaultRetryLabel(missing), 'Hardlink wiederherstellen und fortsetzen');
  assert.deepEqual({ ...seedVaultRetryRequest(missing) }, { retry_id: 'missing', restore_link: true });
  assert.equal(seedVaultRetryLabel({ naming_pending: true }), 'Benennung fortsetzen');
  assert.equal(seedVaultRetryLabel({}), 'Kategoriewechsel wiederholen');
  const legacy = { retry_id: 'old', confirm_move: true, destination: 'Movies', title: 'Example' };
  assert.equal(seedVaultRetryLabel(legacy), 'Kategoriewechsel erlauben');
  assert.deepEqual({ ...seedVaultRetryRequest(legacy) }, { retry_id: 'old', allow_move: true });
  assert.deepEqual({ ...seedVaultRetryRequest({ retry_id: 'new' }) }, { retry_id: 'new' });
});

test('only one source can supply each episode, including doubles in a different category', () => {
  const selected = new Map();
  select(selected, single, true);
  select(selected, { ...single, episodes: [3], id: 'b' }, true);
  select(selected, { ...single, season: 2, id: 'c' }, true);
  select(selected, { ...single, episodes: [2, 3], category: 'B', id: 'pack' }, true);
  assert.deepEqual([...selected.keys()], ['c', 'pack']);
  select(selected, single, true);
  select(selected, single, false);
  assert.deepEqual([...selected.keys()], ['c']);
});

test('choosing a second version replaces the source and never changes the profile of a listed film', () => {
  const selected = new Map();
  const movie = { key: 'movie', library: 'radarr', arr_id: 41 };
  select(selected, { ...movie, id: 'first' }, true);
  select(selected, { ...movie, id: 'second' }, true);
  const items = request(selected, new Map([['movie', anime]]));
  assert.deepEqual(structuredClone(items), [{ id: 'second' }]);
});

test('one choice spans all seasons and never supplies settings for another title', () => {
  const selected = new Map();
  select(selected, single, true);
  select(selected, { ...single, season: 2, id: 'b' }, true);
  select(selected, { ...single, key: 'another', id: 'c' }, true);
  const items = request(selected, new Map([['series', anime]]));
  assert.deepEqual(structuredClone(items), [
    { id: 'a', profile_id: 7, root: '/library/anime', series_type: 'anime' },
    { id: 'b', profile_id: 7, root: '/library/anime', series_type: 'anime' },
    { id: 'c' }
  ]);
});

test('only an alternate instance can receive linked files and other versions of the same library', () => {
  const instances = [{ id: 'one', name: 'HD' }, { id: 'two', name: '4K' }];
  for (const status of ['other', 'linked']) {
    const items = [{ library: 'radarr', status }, { ...single, status: 'unlisted' }];
    const movie = seedVaultTargetChoices(items, 'radarr', instances, 'one');
    assert.equal(movie.required, true);
    assert.deepEqual(structuredClone(movie.choices), [['two', '4K']]);
    const series = seedVaultTargetChoices(items, 'sonarr', instances, 'one');
    assert.equal(series.required, false);
    assert.equal(series.choices.length, 2);
  }
});

test('profile choices follow an alternate target even when the scanned server knows the title', () => {
  const selected = new Map(), defaults = { radarr: 'main', sonarr: 'main' };
  select(selected, { ...single, arr_id: 7 }, true);
  select(selected, { key: 'movie', library: 'radarr', id: 'film', arr_id: 7 }, true);
  const drafts = new Map([['series', anime], ['movie', { profile_id: 7, root: '/library/film' }]]);
  const items = request(selected, drafts, { radarr: 'main', sonarr: 'other' }, defaults);
  assert.deepEqual(structuredClone(items), [
    { id: 'a', profile_id: 7, root: '/library/anime', series_type: 'anime' }, { id: 'film' }
  ]);
});

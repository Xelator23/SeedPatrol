'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../linkcheck/static/release-groups.js'), 'utf8');
const groups = vm.runInNewContext(source + '\nReleaseGroups', {
  Option: class { constructor(text, value) { this.text = text; this.value = value; } }
});

test('Arr metadata wins over names, old scans fall back to the file in either path format', () => {
  const path = '/movies/Film (2024) [tmdbid-123]/Film (2024) [German][WEBDL-1080p][x265]-DemoOne.mkv';
  assert.equal(groups.name({ path, release_group: '  Other-Group  ' }), 'Other-Group');
  assert.equal(groups.name({ path }), 'DemoOne');
  assert.equal(groups.name({ path: String.raw`C:\Series\Show - S02E03 [Bluray-1080p]-ABC.mp4`, release_group: 'N/A' }), 'ABC');
  assert.equal(groups.name({ path: '/tv/Show.S01.WEB-GRP/E03.mkv' }), '');
});

test('SeedVault prefers the qBittorrent label and handles abbreviated scene files and anime', () => {
  assert.equal(groups.name({ torrent: 'The.Forest.2012.German.DL.1080p.BluRay.x264-EXaMPLE',
    relative_path: 'ex-forest.1080p.mkv' }), 'EXaMPLE');
  assert.equal(groups.name({ torrent: 'Polar.Night.S02.GERMAN.DOKU.1080p.WEB.x264-MOCK',
    relative_path: 'Polar.Night.S02E01.WEB-Other/mock-polarnight-s02e01-1080p.mkv' }), 'MOCK');
  assert.equal(groups.name({ relative_path: 'Film.2009.BluRay.x264-DEMO/d-code-1080p.mkv' }), 'DEMO');
  assert.equal(groups.name({ torrent_name: 'Film.1985.4K.BluRay.AVC.Remux-TEST.iso' }), 'TEST');
  assert.equal(groups.name({ name: '[Anime-Team] Name - 01 (1080p) [ABCD0123].mkv' }), 'Anime-Team');
});

test('titles, technical suffixes and placeholders do not create spurious groups', () => {
  for (const name of ['Spider-Man.mkv', 'Film.2022.WEB-DL.mp4', 'Film.2021.Blu-ray.iso',
    'Series.S03E01.DTS-HD', 'Series.S03E01-1080p.mkv', 'Movie.2160p-HDR', 'Film.2023-NOGROUP',
    '[WEB-DL] Film.2019.720p', '[tvdbid-1234] Show.S03E01', 'Film.2019 [tmdbid-1234].mkv']) {
    assert.equal(groups.name({ name }), '', name);
  }
  assert.ok(groups.matches({ release_group: 'Unknown' }, '?'));
  assert.ok(groups.matches({}, ''));
  assert.ok(!groups.matches({ release_group: 'ALPHABET' }, 'alpha'));
});

test('menu combines case variants, keeps a valid choice and resets a missing or empty group', () => {
  const select = { value: '', replaceChildren(...options) { this.options = options; } };
  const files = ['Group10', 'Group2', 'GROUP2', ''].map(release_group => ({ release_group }));
  groups.populate(select, files);
  assert.deepEqual(select.options.map(o => o.text),
    ['Alle Release-Gruppen (4)', 'Group2 (2)', 'Group10 (1)', 'Unbekannt (1)']);
  select.value = 'group2';
  assert.equal(groups.populate(select, files.slice(2)), 'group2');
  assert.equal(select.options[1].text, 'GROUP2 (1)');
  assert.equal(groups.populate(select, files.slice(3)), '');
  assert.deepEqual(select.options.map(o => o.text), ['Alle Release-Gruppen (1)', 'Unbekannt (1)']);
  assert.equal(groups.populate(select, []), '');
  assert.deepEqual(select.options.map(o => o.text), ['Alle Release-Gruppen (0)']);
  assert.equal(select.disabled, true);
});

test('series count once per group and once overall even if several files match', () => {
  const select = { value: '', replaceChildren(...options) { this.options = options; } };
  const files = [
    { series_id: 1, release_group: 'ALPHA' }, { series_id: 1, release_group: 'alpha' },
    { series_id: 1, release_group: 'Beta' }, { series_id: 2, release_group: 'Beta' }
  ];
  groups.populate(select, files, file => file.series_id);
  assert.deepEqual(select.options.map(o => o.text), ['Alle Release-Gruppen (2)', 'ALPHA (1)', 'Beta (2)']);
  const initial = select.options;
  select.value = 'alpha';
  groups.populate(select, files.slice(), file => file.series_id);
  assert.equal(select.options, initial);
  groups.populate(select, files, file => file);
  assert.deepEqual(select.options.map(o => o.text), ['Alle Release-Gruppen (4)', 'ALPHA (2)', 'Beta (2)']);
  assert.equal(select.value, 'alpha');
});

test('a different status removes groups with no hits even if the group was selected', () => {
  const select = { value: '', replaceChildren(...options) { this.options = options; } };
  const film = { release_group: 'DEMOGROUP', linked: true };
  const movies = [film, { release_group: 'Beta', linked: false }];
  groups.populate(select, movies);
  select.value = 'demogroup';
  assert.equal(groups.populate(select, movies.filter(m => !m.linked)), '');
  assert.deepEqual(select.options.map(o => o.text), ['Alle Release-Gruppen (1)', 'Beta (1)']);
});

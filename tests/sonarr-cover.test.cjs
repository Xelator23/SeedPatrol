'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../linkcheck/static/sonarr.js'), 'utf8');
const releaseGroups = readFileSync(join(__dirname, '../linkcheck/static/release-groups.js'), 'utf8');
const { seriesForRelease, seriesBeforeRelease } = vm.runInNewContext(
  releaseGroups + '\n' + source + '\n({seriesForRelease, seriesBeforeRelease})');
const seriesCoverFormats = vm.runInNewContext(source + '\nseriesCoverFormats');
const cover = files => seriesCoverFormats(files, file => file);
const labels = files => Array.from(cover(files).resolutions);

test('mixed local files include linked episodes once, highest resolution first', () => {
  const files = [
    { resolution: '720p', video: 'AVC', range: 'SDR' },
    { resolution: '4K', linked: true, video: 'HEVC', range: 'SDR' },
    { resolution: '1080p', video: 'AVC', range: 'SDR' },
    { resolution: '720P', video: 'AVC', range: 'SDR' },
    { resolution: '2160p', video: 'HEVC', range: 'SDR' },
    { noFile: true, resolution: '480p' },
  ];
  assert.deepEqual(labels(files), ['4K', '1080p', '720p']);
  assert.deepEqual(labels(files.reverse()), ['4K', '1080p', '720p']);
  assert.equal(cover(files).video, '');
  assert.equal(cover(files).range, 'SDR');
});

test('DVD keeps actual dimensions or scan type where known and never assumes one', () => {
  assert.deepEqual(labels([{ quality: 'DVD' }, { quality: 'DVD-R' }, { quality: 'DvDRip' }]), ['DVD']);
  assert.deepEqual(labels([{ quality: 'DVD', resolution: '576i' }]), ['576i']);
  assert.deepEqual(labels([{ quality: 'DVD', resolution: '720×480' }]), ['720×480']);
  assert.deepEqual(labels([{ resolution: '576p' }, { resolution: '1920×800' }, { quality: 'DVD' }]),
    ['1920×800', '576p', 'DVD']);
});

test('unknown metadata does not suppress existing labels or invent missing ones', () => {
  assert.deepEqual(labels([{ quality: 'Unbekannt' }, {}, { quality: 'Unknown' }]), []);
  assert.deepEqual(labels([{ resolution: '1080p' }, {}, { quality: 'SDTV' }]), ['1080p', 'SDTV']);
  assert.equal(cover([{ video: 'HEVC' }, { noFile: true }]).video, 'HEVC');
  assert.equal(cover([]).range, '');
});

test('release group selects episode files across seasons and preserves the full scope for series actions', () => {
  const first = { id: 1, season: 1, release_group: 'Beta', resolution: '4K' };
  const double = { id: 2, season: 2, release_group: 'ALPHA', resolution: '720p', episodes: [{ number: 1 }, { number: 2 }] };
  const linked = { id: 3, season: 2, release_group: 'Alpha', resolution: '1080p' };
  const series = { info: first, files: [first, double, linked], matches: [first, double] };
  const filtered = seriesForRelease(series, 'alpha');
  assert.equal(filtered.info, double);
  assert.deepEqual(filtered.files, [double, linked]);
  assert.deepEqual(filtered.matches, [double]);
  assert.deepEqual(labels(filtered.files), ['1080p', '720p']);
  assert.equal(filtered.scopeFiles, series.files);
  assert.deepEqual(series.matches, [first, double]);
  assert.equal(seriesForRelease(series, 'gamma'), null);
  assert.equal(seriesForRelease(series, ''), series);
});

test('unknown group includes linked files without a group but excludes episodes without a file', () => {
  const unassigned = { noFile: true, season: 1 };
  const linked = { id: 1, season: 2, release_group: '' };
  const series = { info: linked, files: [linked, unassigned], matches: [] };
  const filtered = seriesForRelease(series, '?');
  assert.deepEqual(filtered.files, [linked]);
  assert.deepEqual(filtered.matches, []);
  assert.equal(seriesForRelease({ files: [unassigned], matches: [] }, '?'), null);
});

test('release choices use the active trackers, status and title before narrowing to an episode group', () => {
  const first = { series_id: 1, release_group: 'ALPHA', a: 'missing', b: 'candidate' };
  const second = { series_id: 1, release_group: 'Alpha', a: 'missing', b: 'missing' };
  const copy = { series_id: 1, release_group: 'Beta', a: 'copy', b: 'missing' };
  const linked = { series_id: 2, release_group: 'Gamma', a: 'linked', b: 'linked' };
  const groups = [
    { info: { series_title: 'Südlicht' }, files: [first, second, copy, { noFile: true }], matches: [first, second, copy] },
    { info: { series_title: 'Polarlicht' }, files: [linked], matches: [] }
  ];
  const choices = (filter, query = '', tracks = ['a']) => seriesBeforeRelease(groups, filter, query,
    tracks.map(id => ({ id })), (file, id) => ({ status: file[id] }));
  const { candidates, files } = choices('missing');
  assert.deepEqual([...files], [first, second]);
  assert.deepEqual([...candidates[0].matches], [first, second]);
  assert.equal(candidates[0].files, groups[0].files);
  assert.deepEqual([...choices('missing', '', ['b']).files], [second, copy]);
  assert.deepEqual([...choices('all').files], [first, second, copy]);
  assert.deepEqual([...choices('library', 'süd').files], [first, second, copy]);
  assert.deepEqual([...choices('library', 'polar').files], [linked]);
  assert.equal(choices('all', 'polar').files.length, 0);
  assert.equal(choices('library', '', []).files.length, 0);
});

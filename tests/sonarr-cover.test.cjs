'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../linkcheck/static/sonarr.js'), 'utf8');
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

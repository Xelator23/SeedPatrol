'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../linkcheck/static/library-tags.js'), 'utf8');
const { libraryTagRules, libraryImportTags, runLibraryTags } = vm.runInNewContext(
  source + '\n({libraryTagRules, libraryImportTags, runLibraryTags})'
);
const options = {
  tags: ['Film & Ton', 'HD', 'Anime', 'HD'],
  tag_rules: {
    radarr: { add_tags: ['Film & Ton'], remove_tags: ['Anime'] },
    sonarr: { add_tags: ['Anime'], remove_tags: ['HD'] }
  }
};

test('a settings draft keeps unavailable labels without mutating the saved instance', () => {
  const saved = { add_tags: ['Old'], remove_tags: ['Hidden'] };
  const draft = libraryTagRules(saved);
  assert.deepEqual([...draft.add_tags], ['Old']);
  draft.add_tags.push('HD');
  draft.remove_tags.length = 0;
  assert.deepEqual(saved, { add_tags: ['Old'], remove_tags: ['Hidden'] });
  assert.equal(libraryTagRules({}).add_tags.length, 0);
});

test('both import dialogs lock the active instance tags and allow additional exact matches', () => {
  const movie = libraryImportTags(options, 'radarr');
  assert.equal(movie.tags.length, 3);
  assert.deepEqual({ ...movie.tags[0] }, { name: 'Film & Ton', selected: true, locked: true });
  assert.deepEqual({ ...movie.tags[1] }, { name: 'HD', selected: false, locked: false });
  assert.deepEqual({ ...movie.tags[2] }, { name: 'Anime', selected: false, locked: true });
  const series = libraryImportTags(options, 'sonarr');
  assert.deepEqual({ ...series.tags[0] }, { name: 'Film & Ton', selected: false, locked: false });
  assert.deepEqual({ ...series.tags[1] }, { name: 'HD', selected: false, locked: true });
  assert.deepEqual({ ...series.tags[2] }, { name: 'Anime', selected: true, locked: true });
});

test('imports keep old defaults and reject a missing required tag', () => {
  const legacy = libraryImportTags({ tags: ['HD'] }, 'sonarr');
  assert.equal(legacy.hint, '');
  assert.equal(legacy.tags[0].locked, false);
  assert.throws(() => libraryImportTags({ ...options, tags: ['anime'] }, 'sonarr'), /fehlt/);
});

test('preview never applies tags and only polls the returned job', async () => {
  const requests = [], progress = [];
  const replies = [{ job: 'id/1' }, { running: true, current: 2, total: 3 }, { running: false, token: 'ok' }];
  const api = async (...args) => { requests.push(args); return replies.shift(); };
  const result = await runLibraryTags(api, 'preview', { library: 'sonarr' }, p => progress.push(p.current), async () => {});
  assert.equal(result.token, 'ok');
  assert.deepEqual(progress, [2]);
  assert.deepEqual(requests, [
    ['/api/library-tags/preview?background=1', 'POST', { library: 'sonarr' }],
    ['/api/library-tags/status?job=id%2F1'], ['/api/library-tags/status?job=id%2F1']
  ]);
});

test('a lost confirmation never repeats the write request', async () => {
  const requests = [];
  const api = async (...args) => {
    requests.push(args);
    if (args[1] === 'POST') return { job: 'id' };
    throw new Error('Offline');
  };
  await assert.rejects(runLibraryTags(api, 'apply', { token: 'ok' }, () => {}), /Offline/);
  assert.deepEqual(requests, [
    ['/api/library-tags/apply?background=1', 'POST', { token: 'ok' }],
    ['/api/library-tags/status?job=id']
  ]);
});

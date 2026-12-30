'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../linkcheck/static/app.js'), 'utf8');
const section = (start, end) => source.slice(source.indexOf(start), source.indexOf(end));
const controls = section('function currentLibrary(', 'const releaseView =')
  + section('function trackerChangesBlocked(', 'function usingQuiBackend(')
  + section('function singleScanButton(', 'function createMovieCard(')
  + section('async function startScan(', 'async function cancelScan(');

function dashboard() {
  const state = { data: { config: { configured: true, sonarr_configured: true }, scan: {} }, scanGeneration: 0 };
  const requests = [], buttons = [], quiSearchView = { data: {} };
  const ui = vm.runInNewContext(controls + '\n({ singleScanButton, updateSingleScanButton, startScan })', {
    state, quiSearchView,
    el() {
      return { dataset: {}, setAttribute(k, v) { this[k] = v; }, getAttribute(k) { return this[k]; },
        addEventListener(event, callback) { this[event] = callback; } };
    },
    render() { buttons.forEach(ui.updateSingleScanButton); },
    showNotice(text) { state.notice = text; }, errorText: error => error.message,
    async refresh() { state.refreshed = true; },
    async api(path, method, body) {
      requests.push({ path, method, body: { ...body } });
      if (state.fail) throw new Error('belegt');
    }
  });
  const movie = ui.singleScanButton('radarr', 17, 'Film');
  const series = ui.singleScanButton('sonarr', 17, 'Serie');
  buttons.push(movie, series);
  return { state, requests, movie, series, quiSearchView, ...ui };
}

test('a card targets only its own movie or entire series, even with identical IDs', async () => {
  for (const library of ['radarr', 'sonarr']) {
    const { state, requests, movie, series } = dashboard();
    const [target, other] = library === 'sonarr' ? [series, movie] : [movie, series];
    assert.equal(target.textContent, 'Jetzt scannen');
    assert.match(series['aria-label'], /alle Staffeln/);
    const pending = target.click();
    assert.ok(target.disabled && other.disabled);
    assert.equal(target['aria-busy'], 'true');
    assert.equal(other['aria-busy'], 'false');
    await other.click();
    await pending;
    assert.deepEqual(requests, [{ path: '/api/scan/single', method: 'POST', body: { library, id: 17 } }]);
    assert.equal(state.data.scan.movie_id, library === 'radarr' ? 17 : null);
    assert.equal(state.data.scan.series_scope?.series_id, library === 'sonarr' ? 17 : undefined);
    assert.equal(state.scanGeneration, 1);
    assert.ok(state.refreshed);
    assert.equal(target['aria-busy'], 'true');
  }
});

test('single scans observe busy, configuration and ID guards and recover from API errors', async () => {
  const { state, requests, movie, series, quiSearchView, startScan, updateSingleScanButton } = dashboard();
  for (const id of [-1, 0, '17', 2.5]) await startScan(false, id, 'radarr');
  for (const lock of [state.data.scan, quiSearchView.data]) {
    lock.running = true;
    updateSingleScanButton(movie);
    assert.equal(movie.disabled, true);
    await movie.click();
    lock.running = false;
  }
  state.data.config.sonarr_configured = false;
  updateSingleScanButton(series);
  assert.equal(series.disabled, true);
  await series.click();
  assert.equal(requests.length, 0);
  state.fail = true;
  await movie.click();
  assert.match(state.notice, /belegt/);
  assert.equal(movie.disabled, false);
  assert.equal(movie['aria-busy'], 'false');
  assert.equal(state.scanGeneration, 0);
});

test('full and SHA scans keep their original requests and never activate the single-scan buttons', async () => {
  for (const [args, body] of [
    [[false], { deep: false }],
    [[true, 17], { deep: true, movie_id: 17 }],
    [[true, 17, 'sonarr'], { deep: true, library: 'sonarr', movie_id: 17 }],
    [[true, null, 'sonarr', { series_id: 17 }], { deep: true, library: 'sonarr', series_scope: { series_id: 17 } }]
  ]) {
    const { requests, movie, series, startScan } = dashboard();
    await startScan(...args);
    assert.deepEqual(requests, [{ path: '/api/scan', method: 'POST', body }]);
    assert.equal(movie['aria-busy'], 'false');
    assert.equal(series['aria-busy'], 'false');
  }
});

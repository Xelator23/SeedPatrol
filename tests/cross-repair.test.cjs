'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../linkcheck/static/cross-repair.js'), 'utf8');
const { crossRepairSettings, crossRepairReview } = vm.runInNewContext(
  source + '\n({crossRepairSettings, crossRepairReview})'
);
const target = 'sonarr:anime';
const item = { id: target, enabled: false, hours: 6, min_progress: 99.7, nfo: true, subtitles: false };
const schedule = { ...item, available: true, repair_hint: '', last_status: 'success' };
const plan = { target_id: target, id: 'preview', files: [{ kind: 'nfo' }] };
const data = { target_id: target, schedules: [schedule], plan };
const review = changes => crossRepairReview({ ...data, ...changes }, target, plan.id, () => false);

test('only editable repair options are included in settings comparisons', () => {
  const [clean] = crossRepairSettings([schedule]);
  assert.deepEqual({ ...clean }, item);
  assert.equal(schedule.last_status, 'success');
});

test('a manual repair can be confirmed while the automatic interval is disabled', () => {
  assert.equal(review().canApply, true);
  for (const changes of [{ available: false }, { repair_hint: 'Schreibzugriff fehlt.' }]) {
    const state = review({ schedules: [{ ...schedule, ...changes }] });
    assert.equal(state.canApply, false);
    assert.equal(state.plan, plan);
  }
});

test('busy, failed, empty, expired or superseded plans cannot be applied', () => {
  for (const changes of [{ running: true }, { error: 'Fehler' }, { plan: null }, { plan: { ...plan, files: [] } },
    { plan: { ...plan, id: 'replaced' } }, { result: { target_id: target } }]) {
    assert.equal(review(changes).canApply, false);
  }
  assert.equal(crossRepairReview(data, target, plan.id, () => true).canApply, false);
});

test('a second instance never sees the preview, error or result of another instance', () => {
  for (const id of ['radarr:default', 'sonarr:default']) {
    const state = crossRepairReview({ ...data, schedules: [{ ...schedule, id }], error: 'Fehler',
      result: { target_id: target } }, id, '', () => false);
    assert.equal(state.plan, null);
    assert.equal(state.result, null);
    assert.equal(state.error, '');
    assert.equal(state.canApply, false);
  }
});

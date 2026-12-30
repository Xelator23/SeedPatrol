'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = ['library-tags.js', 'automation.js']
  .map(name => readFileSync(join(__dirname, '../linkcheck/static', name), 'utf8')).join('\n');
const { automationSchedule, automationTagChoices, automationTargetIssue } = vm.runInNewContext(
  source + '\n({ automationSchedule, automationTagChoices, automationTargetIssue })'
);

test('existing schedules remain opt-in and server-owned status fields are excluded from saves', () => {
  const row = { id: 'radarr:4k', enabled: true, mode: 'daily', time: '02:15', hours: 12, deep: false,
    auto_search: true, auto_repair: true, last_run: 'sample', import_hint: 'blocked', tag_rules: { add_tags: ['4K'] } };
  const schedule = automationSchedule(row);
  assert.equal(schedule.auto_import, false);
  assert.equal(schedule.import_category, '');
  assert.equal(schedule.import_tags.length, 0);
  assert.equal(schedule.auto_search, true);
  assert.equal(schedule.auto_repair, true);
  for (const key of ['last_run', 'import_hint', 'tag_rules']) assert.ok(!(key in schedule));
});

test('turning off a schedule or its search revokes auto-import while retaining category and tag choices', () => {
  const row = { id: 'sonarr:anime', enabled: true, auto_search: true, auto_import: true,
    import_category: 'cross-seed-anime', import_tags: ['HD', 'Anime'] };
  assert.equal(automationSchedule(row).auto_import, true);
  for (const key of ['enabled', 'auto_search']) {
    const disabled = automationSchedule({ ...row, [key]: false });
    assert.equal(disabled.auto_import, false);
    assert.equal(disabled.import_category, 'cross-seed-anime');
    assert.deepEqual(disabled.import_tags, row.import_tags);
    assert.equal(automationSchedule({ ...disabled, [key]: true }).auto_import, false);
  }
});

test('tag choices use each scheduled instance and retain unavailable selections for removal', () => {
  const tags = ['4K', 'Film', 'Serie', 'HD', 'HD'];
  const movies = automationTagChoices(tags, { add_tags: ['Film'], remove_tags: ['Serie'] }, ['4K', 'old']);
  const series = automationTagChoices(tags, { add_tags: ['Serie'], remove_tags: ['Film'] }, []);
  assert.deepEqual(Array.from(movies.chips, tag => tag.name), ['4K', 'old', 'HD']);
  assert.ok(movies.chips[0].selected && movies.chips[1].missing);
  assert.match(movies.hint, /Fest vorgegeben · Film.*Ausgeschlossen · Serie/);
  assert.match(series.hint, /Fest vorgegeben · Serie.*Ausgeschlossen · Film/);
  assert.equal(series.chips.some(tag => tag.selected), false);
  const offline = automationTagChoices(undefined, {}, ['HD']);
  assert.equal(offline.chips[0].name, 'HD');
  assert.equal(offline.chips[0].selected, true);
});

test('large catalogs only render selected chips and list the remaining optional tags separately', () => {
  const tags = Array.from({ length: 30 }, (_, index) => 'Tag ' + index);
  const view = automationTagChoices(tags, { remove_tags: [tags[1]] }, [tags[2], tags[1]]);
  assert.equal(view.chips.length, 2);
  assert.ok(view.chips[1].excluded);
  assert.equal(view.more.length, 28);
  assert.ok(!view.more.includes(tags[1]) && !view.more.includes(tags[2]));
});

test('only new or modified import authorizations require a live category and tag selection', () => {
  const disabled = { auto_import: false, import_category: 'cross', import_tags: ['HD'] };
  const enabled = { ...disabled, auto_import: true };
  const catalog = { categories: ['cross'], tags: ['HD', 'Film'] };
  assert.equal(automationTargetIssue(disabled, enabled, null), '');
  assert.equal(automationTargetIssue(enabled, enabled, null), '');
  assert.match(automationTargetIssue(enabled, disabled, null), /laden/);
  assert.equal(automationTargetIssue(enabled, disabled, catalog), '');
  assert.match(automationTargetIssue({ ...enabled, import_category: 'old' }, enabled, catalog), /Kategorie/);
  assert.match(automationTargetIssue({ ...enabled, import_tags: ['removed'] }, enabled, catalog), /Tags/);
  assert.match(automationTargetIssue(enabled, { ...disabled, tag_rules: { remove_tags: ['HD'] } }, catalog), /Tags/);
  assert.match(automationTargetIssue(enabled, { ...disabled, tag_rules: { add_tags: ['unknown'] } }, catalog), /fester Tag/);
});

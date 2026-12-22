import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';

const oldSha = '94f4715e688d36a18f605417fc893da6bec6d48e5939771258a644f91a684697';
const observation = '[data-indicator-id="legacy:dry"]';
const timedNote = '合成额外测量备注';
const r2Note = '合成旧版回写身体记录';

export async function verifyRound3(qa) {
  const { baseline, client, floating, day, previous, openWorkbench, exit, tab, until, screenshot, record,
    api, health, state, setField, snapshot, text, visible } = qa;
  const plan = (window, action, payload) => api(window, `/api/plan/${action}`, payload);
  const items = (window, date) => plan(window, 'list', { date });
  const row = id => `[data-plan-id="${id}"]`;
  const planRange = await client.evaluate('({today: localDay(), tomorrow: dateShift(localDay(), 1)})');
  assert.equal(planRange.today, day);
  const tomorrow = planRange.tomorrow;
  const originalTimer = await snapshot(floating.client);
  assert.equal(originalTimer.running, false);

  async function addPlan(title, priority, date = day) {
    await client.click('#daily-plan-add');
    await setField(client, '#daily-plan-title', title);
    await setField(client, '#daily-plan-time', '16:10');
    await setField(client, '#daily-plan-date', date);
    await client.click(`#daily-plan-quadrant-${priority}`);
    await client.click('#daily-plan-save');
    return until(`plan item is saved: ${title}`, async () => (await items(client, date)).items.find(item => item.title === title));
  }

  await until('daily planner is visible on Today', () => visible(client, '#daily-plan'));
  assert.deepEqual((await items(client, day)).items, []);
  assert.equal((await state(client)).data.care.appointment, true);
  const timedPlan = await addPlan('合成优先待办', 'important-urgent');
  const nextPlan = await addPlan('合成次日待办', 'important');
  assert.equal(await client.evaluate(`document.querySelector(${JSON.stringify(row(timedPlan.id))}).dataset.quadrant`), 'important-urgent');
  await client.click(`${row(timedPlan.id)} [data-plan-action="more"]`);
  await client.click('#daily-plan-edit');
  await setField(client, '#daily-plan-title', '合成优先待办 · 已改名');
  await setField(client, '#daily-plan-notes', '合成每日计划备注');
  await client.click('#daily-plan-save');
  await client.click(`${row(timedPlan.id)} input[type=checkbox]`);
  assert((await items(client, day)).items.find(item => item.id === timedPlan.id).done);
  await client.click('#daily-plan-undo');
  assert(!(await items(client, day)).items.find(item => item.id === timedPlan.id).done);
  const gray = await addPlan('合成可稍后做的待办', 'neither');
  const blue = await addPlan('合成先处理的短待办', 'urgent');
  const priorityColors = await client.evaluate(`Object.fromEntries(
    [...document.querySelectorAll('#daily-plan [data-plan-id] .plan-priority')]
      .map(badge => [badge.dataset.quadrant, getComputedStyle(badge).color])
  )`);
  assert.deepEqual(priorityColors, {
    'important-urgent': 'rgb(166, 50, 57)', neither: 'rgb(84, 93, 89)',
    important: 'rgb(36, 104, 78)', urgent: 'rgb(35, 102, 153)',
  });
  await screenshot(client, '07-每日计划与习惯.png');
  for (const tempItem of [gray, blue]) {
    await client.click(`${row(tempItem.id)} [data-plan-action="more"]`);
    await client.click('#daily-plan-delete');
    await client.click('#daily-plan-delete-confirm');
  }
  await client.click(`${row(timedPlan.id)} input[type=checkbox]`);
  await client.click('#daily-plan-toggle-done');
  assert(await visible(client, row(timedPlan.id)));
  await client.click(`${row(nextPlan.id)} [data-plan-action="more"]`);
  await client.click('#daily-plan-shift');
  assert(!(await items(client, day)).items.some(item => item.id === nextPlan.id));
  await client.click('#daily-plan-history');
  await client.click('#daily-plan-jump-tomorrow');
  assert(await visible(client, row(nextPlan.id)));
  assert.equal((await items(client, tomorrow)).items[0].id, nextPlan.id);
  await client.click('#daily-plan-history');
  await client.click('#daily-plan-jump-today');
  record('Windows planner saves priority and time, renders all four priority colors, edits title and notes, completes with undo, and moves an item to the next date.',
    { priorityColors });

  assert.equal((await items(client, day)).items.length, 1);
  await client.click('#daily-plan-archive');
  const transfer = '[data-care-id="appointment"] [data-plan-action="transfer"]';
  assert.match(await text(client, '[data-care-id="appointment"]'), /已完成/);
  await client.click(transfer);
  await until('the archive marks the imported item and disables duplicate transfer', () => client.evaluate(`
    document.querySelector(${JSON.stringify(transfer)})?.disabled === true
  `));
  const afterTransfer = (await items(client, day)).items;
  const archivedPlan = afterTransfer.find(item => item.id !== timedPlan.id);
  assert.equal(afterTransfer.length, 2);
  assert.equal(archivedPlan.done, true);
  assert.match(archivedPlan.notes, /泪液/);
  assert.equal((await state(client)).data.care.appointment, true);
  await screenshot(client, '08-旧待办归档手动转入.png');
  await client.click('#daily-plan-archive-dialog [aria-label="关闭就医待办归档"]');
  record('Old care completion stays in its original archive until manual transfer; a transferred item keeps its checked state and cannot duplicate on the same day.');

  const priorPlan = await addPlan('合成历史已完成待办', 'neither', previous);
  await client.click(`${row(priorPlan.id)} input[type=checkbox]`);
  assert.equal((await items(client, previous)).items.find(item => item.id === priorPlan.id).done, true);
  if (!await visible(client, row(priorPlan.id))) await client.click('#daily-plan-toggle-done');
  await client.click('#daily-plan-history');
  const history = await text(client, '#daily-plan-history-dialog');
  assert(history.includes(previous) && history.includes('完成 1 / 1') && history.includes('完成 2 / 2'));
  await screenshot(client, '12-历史日程与完成.png');
  await client.click('#daily-plan-jump-today');

  await client.click('#tab-diary');
  assert(await visible(client, '#health-legacy-body'));
  assert(!await visible(client, '#health-record-form'));
  assert(!await visible(client, '#health-day-records'));
  assert(!await visible(client, '#health-care-card'));
  await client.click('#openCare');
  assert(await visible(client, '#health-notice-dialog'));
  assert(!await visible(client, '#daily-plan-archive-dialog'));
  await client.click('#health-notice-dialog button');
  await screenshot(client, '09-健康记录独立录入.png');
  await client.click('#health-daily-fields-manage');
  await client.click('[aria-label="启用额外记录眼睛干涩"]');
  await tab(client, 'trends');
  await until('dashboard shows the original same-day archive', async () =>
    (await text(client, '#health-day-records'))?.includes('原有合成身体档案'));
  await setField(client, '#health-board-record-day', previous);
  await until('dashboard switches to the earlier saved date', async () =>
    (await text(client, '#health-day-records'))?.includes('合成历史身体记录'));
  await client.click('#health-board-backfill-daily');
  assert(await visible(client, '#health-legacy-body'));
  assert.equal(await text(client, '#recordDate'), previous);
  await tab(client, 'trends');
  await until('the board offers timed backfill on the same historical date', () => visible(client, '#health-board-backfill-timed'));
  await client.click('#health-board-backfill-timed');
  assert(!await visible(client, '#health-legacy-body'));
  assert(await visible(client, observation));
  await setField(client, '#health-record-time', '08:20');
  await setField(client, observation, '0');
  await setField(client, '#health-record-note', timedNote);
  await client.click('#health-record-save');
  await until('the backdated item reappears on the dashboard', async () =>
    (await text(client, '#health-day-records'))?.includes(timedNote));
  await client.click('[aria-label="编辑 08:20 的健康记录"]');
  await setField(client, observation, '2');
  await client.click('#health-record-save');
  await until('edited reading appears', async () => (await text(client, '#health-day-records'))?.includes('眼睛干涩（额外测量） 2 分'));
  const trend = await health(client, 'trend', { from: previous, to: day, ids: ['legacy:dry'] });
  assert.deepEqual(trend.series.map(item => [item.source, item.points.map(point => point.value)]),
    [['legacy', [5, 4]], ['manual', [2]]]);
  await until('chart labels the independently plotted reading as extra', async () =>
    (await text(client, '#health-panel-trends'))?.includes('额外测量 · 分'));
  await screenshot(client, '10-记录与趋势看板.png');

  // Confirm deletion only inside this isolated application's renderer.
  await client.evaluate(`window.qaConfirm = window.confirm; window.confirm = prompt => {window.qaPrompt = prompt; return true;}`);
  await client.click('[aria-label="删除 按日身体记录 的健康记录"]');
  assert.match(await client.evaluate('window.qaPrompt'), /习惯打卡、休息和按时间记录会保留/);
  await until('only the timed record remains after clearing the original one', async () => {
    const list = await text(client, '#health-day-records');
    return list?.includes(timedNote) && list.includes('已删除记录。') && !list.includes('合成历史身体记录');
  });
  await client.evaluate('window.confirm = window.qaConfirm; delete window.qaConfirm; delete window.qaPrompt;');
  const untouched = (await state(client)).data.days[previous];
  assert.equal(untouched.breaks, 2);
  assert.equal(untouched.values.h1, 2);
  await setField(client, '#health-board-record-day', day);
  await until('dashboard returns to today', async () => (await text(client, '#health-day-records-date')) === day);
  await tab(client, 'review');
  await until('the daily review shows the completed plan counts', async () =>
    (await text(client, '#health-panel-review'))?.includes('每日安排2 / 2'));
  await screenshot(client, '11-每日回顾计划汇总.png');
  record('Health entry stays separate; the dashboard backfills and edits by date, plots original and timed observations separately, and deletes body fields without removing habits, rest, or timed data.');

  const archive = (await api(client, '/api/data/backup', {})).latestBackup;
  const activePlan = (await items(client, day)).items.find(item => item.id === timedPlan.id);
  await plan(client, 'delete', { id: activePlan.id, version: activePlan.version });
  assert(!(await items(client, day)).items.some(item => item.id === timedPlan.id));
  const preview = await api(client, '/api/data/restore-preview', { id: archive.id });
  assert((await api(client, '/api/data/restore', { id: archive.id, token: preview.token })).ok);
  assert.equal((await items(client, day)).items.find(item => item.id === timedPlan.id).notes, '合成每日计划备注');
  assert((await api(client, '/api/data/check', {})).ok);
  const storedPlan = (await items(client, day)).items;
  const storedHistory = (await items(client, previous)).items;
  const storedReadings = (await health(client, 'list', { from: previous, to: previous })).records;
  assert.equal((await snapshot(floating.client)).clock, originalTimer.clock);
  await exit(floating);
  record('SQLite backup restores the removed planner item while preserving timed health history and the paused timer.');

  if (baseline) {
    const baselineDigest = createHash('sha256').update(await readFile(baseline)).digest('hex');
    const older = await openWorkbench(baseline);
    const oldState = await state(older.client);
    assert(!oldState.dailyPlan);
    oldState.data.days[day].note = r2Note;
    await api(older.client, '/api/save', { revision: oldState.revision, data: oldState.data });
    assert.equal((await state(older.client)).data.days[day].note, r2Note);
    await exit(older.floating);
    const reopened = await openWorkbench();
    assert.equal((await state(reopened.client)).data.days[day].note, r2Note);
    assert.deepEqual((await items(reopened.client, day)).items, storedPlan);
    assert.deepEqual((await items(reopened.client, previous)).items, storedHistory);
    assert.deepEqual((await health(reopened.client, 'list', { from: previous, to: previous })).records, storedReadings);
    assert.equal((await snapshot(reopened.floating.client)).clock, originalTimer.clock);
    assert((await api(reopened.client, '/api/data/check', {})).ok);
    await exit(reopened.floating);
    record('R3 → R2 ordinary health save → R3 preserves the planner, timed readings, new body edit and paused timer.',
      { baselineDigest, exactR2: baselineDigest === oldSha });
  }
}

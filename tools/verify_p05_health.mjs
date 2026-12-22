import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { verifyRound3 } from './verify_p05_round3.mjs';

const publishedP04Sha = '6e0b51f56c6af050a13b15ed770933b5fccd12db2dd0b9b2b468b77166236964';
const group = '合成健康指标';
const bodyNote = '合成身体记录备注';
const diaryBody = '私密日记正文，仅用于合成验收';
const draftBody = '跨版本保留的合成日记草稿';
const localDay = (now = new Date()) => {
  return [now.getFullYear(), now.getMonth() + 1, now.getDate()].map(part => String(part).padStart(2, '0')).join('-');
};
const api = (client, route, payload) => client.evaluate(`localApi(${JSON.stringify(route)}, ${JSON.stringify(payload)})`);
const health = (client, action, payload = {}) => api(client, `/api/health/${action}`, payload);
const state = client => api(client, '/api/state');
const snapshot = client => client.evaluate('window.pywebview.api.snapshot()');
const text = (client, selector) => client.evaluate(`document.querySelector(${JSON.stringify(selector)})?.textContent`);
const visible = (client, selector) => client.evaluate(`Boolean(document.querySelector(${JSON.stringify(selector)})?.getClientRects().length)`);
const setField = (client, selector, value) => client.evaluate(`(() => {
  const field = document.querySelector(${JSON.stringify(selector)});
  if (!field?.getClientRects().length) throw new Error('Health field is unavailable');
  field.value = ${JSON.stringify(value)};
  field.dispatchEvent(new Event('input', {bubbles: true}));
  field.dispatchEvent(new Event('change', {bubbles: true}));
})()`);
const observation = id => `[data-indicator-id="${id}"]`;

export async function verifyHealth(qa) {
  const { baseline, refinements, round3, profile, launchFloat, processExited, listPages, connect, until, workbenchPage, screenshot, record } = qa;
  const day = localDay();
  const range = { from: day, to: day };
  const oldHabit = { id: 'qa-water', n: '合成喝水', g: '合成习惯', type: 'count', goal: 2, u: '次', freq: 'daily' };
  const restHabit = { id: 'h1', n: '工间休息', g: '护眼', type: 'count', goal: 3, u: '次', freq: 'daily' };
  const sourceDay = { dry: '4', sleep: '7.5', breaks: 2, timedRestSeconds: 90, lids: [], habits: [], warm: false,
    values: { h1: 2, 'qa-water': 2 }, note: '原有合成身体档案' };
  const care = refinements || round3 ? { appointment: true, internal: false } : {};
  const past = new Date(`${day}T12:00:00`);
  past.setDate(past.getDate() - 1);
  const previous = localDay(past);
  const days = { [day]: sourceDay };
  if (round3) days[previous] = { ...sourceDay, dry: '5', note: '合成历史身体记录' };
  const seed = { revision: 8, data: { habits: [restHabit, oldHabit], days, care,
    settings: { work: 37, rest: 8, sound: false } },
  timer: { phase: 'work', remaining: 720, deadline: null, seq: 2, message: '', event: null, parkedRemaining: null } };
  const dataFolder = path.join(profile, 'data');
  await mkdir(dataFolder, { recursive: true });
  await writeFile(path.join(dataFolder, 'health.json'), JSON.stringify(seed), { flag: 'wx' });

  async function openWorkbench(executable) {
    const floating = await launchFloat(executable);
    await floating.client.click('#expand');
    await until('float workbench shortcut appears', () => visible(floating.client, '#show-main'));
    await floating.client.click('#show-main');
    const client = await until('packaged health workbench is ready', async () => {
      const target = (await listPages(floating.port)).find(workbenchPage);
      if (!target) return false;
      const current = await connect(floating.port, target);
      try {
        if ((await state(current)).dataManagement) return current;
      } catch (error) {
        current.close();
        throw error;
      }
      current.close();
      return false;
    }, 35000);
    return { floating, client };
  }

  async function exit(floating) {
    await floating.client.click('#exit').catch(error => assert.match(error.message, /target closed/));
    await processExited(floating.child);
  }

  async function tab(client, name) {
    await client.click(`#health-tab-${name}`);
    await until(`health ${name} panel opens`, () => visible(client, `#health-panel-${name}`));
  }

  const { floating, client } = await openWorkbench();
  const original = await state(client);
  assert(original.healthProfile);
  assert(!Object.hasOwn(original.data, 'healthProfile'));
  assert.equal(original.data.days[day].note, sourceDay.note);
  await until('health tab switches to the initialized archive', async () => {
    const ready = await client.evaluate(`({installer: typeof window.installHealthWorkbench,
      initialized: typeof window.healthWorkbench, tab: document.querySelector('#tab-diary')?.textContent})`);
    if (ready.installer !== 'function' || ready.initialized !== 'object') throw new Error(JSON.stringify(ready));
    return ready.tab === '健康档案';
  });
  if (round3) {
    await verifyRound3({ baseline, client, floating, day, previous, openWorkbench, exit, tab, until, screenshot, record,
      api, health, state, setField, snapshot, text, visible });
    return;
  }
  await client.click('#tab-diary');
  if (refinements) {
    await verifyHealthRefinements({ client, floating, day, range, openWorkbench, exit, tab, until, screenshot, record });
    return;
  }
  await tab(client, 'definitions');
  await client.click('#health-indicator-add');
  await setField(client, '#health-indicator-name', '合成舒适评分');
  await setField(client, '#health-indicator-group', group);
  await setField(client, '#health-indicator-type', 'score');
  await setField(client, '#health-indicator-unit', '分');
  await client.click('#health-indicator-form button[type=submit]');
  const score = await until('Windows form saves custom score', async () =>
    (await health(client, 'list', range)).indicators.find(item => item.name === '合成舒适评分'));

  const specs = [
    { type: 'number', name: '合成饮水量', unit: '毫升', min: 0, max: 3000, precision: 1, initial: 12.5, control: 'number' },
    { type: 'duration', name: '合成活动时长', unit: '分钟', initial: 15, control: 'number' },
    { type: 'time', name: '合成起床时间', initial: '07:15', control: 'time' },
    { type: 'count', name: '合成训练次数', unit: '次', initial: 3, control: 'number' },
    { type: 'option', name: '合成餐后感受', options: ['舒服', '一般'], initial: '一般', control: 'select' },
    { type: 'check', name: '合成是否拉伸', initial: false, control: 'select' },
    { type: 'text', name: '合成自由文本', initial: '=2+2', control: 'textarea' },
  ];
  const fields = [{ ...score, initial: 0, control: 'number' }];
  for (const { initial, control, ...spec } of specs) {
    const { indicator } = await health(client, 'indicator-save', { ...spec, group });
    fields.push({ ...indicator, initial, control });
  }
  // Reopen the tab to refresh the definition catalog after protected service calls.
  await tab(client, 'record');
  const savedValues = {};
  for (const field of fields) {
    const selector = observation(field.id);
    const control = await until(`${field.type} has a visible input`, () => client.evaluate(`(() => {
      const input = document.querySelector(${JSON.stringify(selector)});
      return input?.getClientRects().length && (input.tagName === 'INPUT' ? input.type : input.tagName.toLowerCase());
    })()`));
    assert.equal(control, field.control);
    const value = field.type === 'option' ? field.options.find(option => option.label === field.initial).id : field.initial;
    savedValues[field.id] = { value, formatVersion: 1 };
    await setField(client, selector, value === false ? 'no' : String(value));
  }
  await setField(client, '#health-record-time', '09:15');
  await setField(client, '#health-record-note', bodyNote);
  await screenshot(client, '01-健康档案记录.png');
  await client.click('#health-record-save');
  const early = await until('saved manual record appears at the chosen time', async () =>
    (await health(client, 'list', range)).records.find(item => item.recordedAt === `${day}T09:15`));
  assert.deepEqual(early.values, savedValues);
  assert.equal(early.note, bodyNote);
  record('Windows form saves all eight measurement types, including numeric zero and boolean false.');

  const { record: later } = await health(client, 'record-save', { recordedAt: `${day}T13:30`, note: '合成下午记录',
    values: { [score.id]: 6, [fields[1].id]: 14.5 } });
  assert.notEqual(later.id, early.id);
  assert.equal((await health(client, 'list', range)).records.filter(item => item.source === 'manual').length, 2);
  const legacy = (await health(client, 'list', range)).records.find(item => item.source === 'legacy');
  assert.equal(legacy.values['legacy:dry'].value, 4);
  await client.click('[aria-label="编辑 09:15 的健康记录"]');
  await setField(client, observation(fields[1].id), '');
  await client.click('#health-record-save');
  const cleared = (await health(client, 'list', range)).records.find(item => item.id === early.id);
  assert(!Object.hasOwn(cleared.values, fields[1].id));
  assert.equal(cleared.values[score.id].value, 0);
  record('Editing removes an empty measurement, preserves zero and same-day entries, and keeps the legacy body record.');

  await tab(client, 'definitions');
  await client.click(`[aria-label="停用${fields[5].name}"]`);
  const archived = (await health(client, 'list', range)).indicators.find(item => item.id === fields[5].id);
  assert.equal(archived.enabled, false);
  assert(Object.hasOwn(cleared.values, archived.id));
  await screenshot(client, '02-指标管理.png');
  const { indicator: reformatted } = await health(client, 'indicator-save', { id: score.id, version: score.version, unit: '级' });
  assert.equal(reformatted.formatVersion, 2);
  const { record: evening } = await health(client, 'record-save', { recordedAt: `${day}T18:00`, values: { [score.id]: 8 } });
  assert.equal(evening.values[score.id].formatVersion, 2);
  record('Archiving an indicator keeps earlier values and changing a unit versions new measurements separately.');

  await api(client, '/api/mood/save', { mood: 4, energy: 6, body: diaryBody, recordedAt: `${day}T12:00` });
  const moodBefore = await api(client, '/api/mood/list', {});
  await api(client, '/api/mood/draft', { id: 'new', version: null, expectedDraftToken: moodBefore.draftTokens.new ?? null,
    draft: { mood: 3, body: draftBody, recordedAt: `${day}T17:00` } });
  const daily = await health(client, 'day', { date: day });
  assert.deepEqual(daily.rest, { count: 2, seconds: 90 });
  assert.deepEqual(daily.habits, { done: 1, total: 2 });
  assert.deepEqual(daily.mood, { count: 1, latest: 4, average: 4, energyAverage: 6 });
  assert(daily.records.some(item => item.note === bodyNote));
  assert(!JSON.stringify(daily).includes(diaryBody));
  assert(!JSON.stringify(daily).includes(draftBody));

  const { series } = await health(client, 'trend', { ...range, ids: [score.id, 'source:rest-count', 'source:rest-duration',
    'source:habit:qa-water', 'source:mood', 'source:energy', fields[7].id] });
  const scoreSeries = series.filter(item => item.id === score.id);
  assert.deepEqual(scoreSeries.map(item => [item.formatVersion, item.unit, item.points[0].value, item.points[0].readings]),
    [[1, '分', 3, [0, 6]], [2, '级', 8, [8]]]);
  for (const [id, expected] of [['source:rest-count', 2], ['source:rest-duration', 1.5], ['source:habit:qa-water', 2],
    ['source:mood', 4], ['source:energy', 6]]) {
    assert.equal(series.find(item => item.id === id).points[0].value, expected);
  }
  assert(!JSON.stringify(series).includes(diaryBody));
  assert(!JSON.stringify(series).includes(bodyNote));

  await tab(client, 'trends');
  const labels = [score.name, fields[7].name];
  await until('trend selector includes the synthetic indicators', () => client.evaluate(`(() => {
    const section = document.querySelector('#health-panel-trends');
    const labels = [...section.querySelectorAll('label')];
    const names = ${JSON.stringify(labels)};
    if (names.some(name => !labels.some(label => label.textContent.includes(name)))) return false;
    for (const label of labels) {
      const option = label.querySelector('input[type=checkbox]');
      if (!option) continue;
      option.checked = names.some(name => label.textContent.includes(name));
      option.dispatchEvent(new Event('change', {bubbles: true}));
    }
    section.querySelector('button[type=submit], form button').click();
    return true;
  })()`));
  await until('two separate trend cards render both scoring units', () => client.evaluate(`(() => {
    const cards = [...document.querySelectorAll('#health-panel-trends section')].filter(card =>
      card.querySelector('h3')?.textContent === ${JSON.stringify(score.name)});
    return cards.length === 2 && cards.some(card => card.textContent.includes('分')) &&
      cards.some(card => card.textContent.includes('级') && card.textContent.includes('定义版本 2'));
  })()`));
  await screenshot(client, '03-健康趋势与历史.png');

  // Capture the browser-created bytes while suppressing the external download picker.
  await client.evaluate(`(() => {
    const original = URL.createObjectURL;
    const originalClick = HTMLAnchorElement.prototype.click;
    URL.createObjectURL = function(blob) {
      if (blob.type.startsWith('text/csv')) {
        URL.createObjectURL = original;
        blob.arrayBuffer().then(bytes => window.qaHealthCsv = new TextDecoder('utf-8', {ignoreBOM: true}).decode(bytes));
      }
      return original.call(URL, blob);
    };
    HTMLAnchorElement.prototype.click = function() {
      if (!this.download.endsWith('.csv')) return originalClick.call(this);
      HTMLAnchorElement.prototype.click = originalClick;
      window.qaHealthCsvName = this.download;
    };
    document.querySelector('#health-panel-trends button[type=button]').click();
  })()`);
  const csv = await until('WebView trend export creates the CSV bytes', () => client.evaluate('window.qaHealthCsv'));
  assert.equal(await client.evaluate('window.qaHealthCsvName'), '慢一点-健康趋势.csv');
  assert(csv.startsWith('\uFEFF"日期","指标","来源","定义版本"'));
  assert(csv.includes(`"${score.name}","健康记录","1","分","3","2"`));
  assert(csv.includes(`"${score.name}","健康记录","2","级","8","1"`));
  assert(csv.includes(`"'=2+2"`));
  for (const privateText of [diaryBody, draftBody, bodyNote]) assert(!csv.includes(privateText));
  record('Separate format versions appear in charts and UTF-8 CSV; CSV formula text is escaped and private diary/record notes are omitted.');

  await tab(client, 'review');
  const reviewText = await until('daily review renders cross-source totals', async () => {
    const value = await text(client, '#health-panel-review');
    return value?.includes('1.5 分钟完成计时') && value.includes('1 条日记') && value.includes(bodyNote) && value;
  });
  assert(!reviewText.includes(diaryBody));
  assert(!reviewText.includes(draftBody));
  const reviewWidth = await client.evaluate(`(() => {
    const records = document.querySelector('#health-panel-review .scroll');
    return { available: records.clientWidth, content: records.scrollWidth };
  })()`);
  assert(reviewWidth.content <= reviewWidth.available + 2, 'Daily record text and row actions should fit without sideways scrolling');
  await screenshot(client, '04-健康档案每日回顾.png');
  record('Daily review combines health observations, confirmed rest time, habits and aggregate mood without revealing diary text.');

  const portable = (await api(client, '/api/data/export', {})).record;
  assert.equal(portable.data.healthProfile.records[early.id].values[score.id].value, 0);
  assert.equal(portable.data.moodJournal.drafts.new.body, draftBody);
  const backup = (await api(client, '/api/data/backup', {})).latestBackup;
  await health(client, 'record-delete', { id: evening.id, version: evening.version });
  assert(!(await health(client, 'list', range)).records.some(item => item.id === evening.id));
  const preview = await api(client, '/api/data/restore-preview', { id: backup.id });
  assert((await api(client, '/api/data/restore', { id: backup.id, token: preview.token })).ok);
  const recovered = await health(client, 'list', range);
  assert.equal(recovered.records.find(item => item.id === evening.id).values[score.id].formatVersion, 2);
  assert.equal((await api(client, '/api/mood/list', {})).drafts.new.body, draftBody);
  assert((await api(client, '/api/data/check', {})).ok);
  record('Portable backup includes full local health and diary data; restoring an SQLite backup recovers the deleted format-versioned measurement.');

  // The restore changes the sequence used by native timer buttons. Wait for the float to render the new snapshot.
  await until('the floating timer has synchronized to the restored archive', async () =>
    (await text(floating.client, '#status'))?.includes('已从备份恢复'));
  await floating.client.click('[data-action=toggle]');
  await until('the shared timer starts and advances', async () => {
    const timer = await snapshot(floating.client);
    return timer.running && timer.remaining < 719;
  });
  await floating.client.click('[data-action=toggle]');
  const paused = await until('shared timer has paused', async () => {
    const timer = await snapshot(floating.client);
    const label = await floating.client.evaluate(`document.querySelector('[data-action=toggle]').getAttribute('aria-label')`);
    return !timer.running && label === timer.button && timer;
  });
  await exit(floating);

  if (baseline) {
    const digest = createHash('sha256').update(await readFile(baseline)).digest('hex');
    const old = await openWorkbench(baseline);
    const oldState = await state(old.client);
    assert.equal(oldState.version, '2.6.0');
    assert.equal(oldState.timer.clock, paused.clock);
    assert.equal((await api(old.client, '/api/mood/list', {})).drafts.new.body, draftBody);
    const oldData = oldState.data;
    oldData.days[day].note = '正式 P04 回写的合成身体记录';
    await api(old.client, '/api/save', { revision: oldState.revision, data: oldData });
    await exit(old.floating);
    const reopened = await openWorkbench();
    const current = await state(reopened.client);
    assert.equal(current.data.days[day].note, oldData.days[day].note);
    assert.equal(current.timer.clock, paused.clock);
    assert.equal(current.timer.running, false);
    const after = await health(reopened.client, 'list', range);
    assert.deepEqual(after.indicators, recovered.indicators);
    assert.deepEqual(after.records.filter(item => item.source === 'manual'), recovered.records.filter(item => item.source === 'manual'));
    assert.equal((await api(reopened.client, '/api/mood/list', {})).drafts.new.body, draftBody);
    assert((await api(reopened.client, '/api/data/check', {})).ok);
    await exit(reopened.floating);
    record('P05 → P04 ordinary record save → P05 preserves health formats, mood draft, old body edit and paused timer.',
      { baselineSha256: digest, exactPublishedP04: digest === publishedP04Sha, pausedClock: paused.clock });
  }
}

async function verifyHealthRefinements(qa) {
  const { client, floating, day, range, openWorkbench, exit, tab, until, screenshot, record } = qa;
  const dry = '[data-daily-field="dry"]';
  const sleep = '[data-daily-field="sleep"]';
  const management = '#health-daily-fields-manage';
  const dryStatus = async window => {
    const summary = await health(window, 'list', range);
    const indicator = summary.indicators.find(item => item.id === 'legacy:dry');
    const oldRecord = summary.records.find(item => item.source === 'legacy');
    assert.equal(oldRecord.values['legacy:dry'].value, 4);
    assert.equal((await state(window)).data.days[day].dry, '4');
    return { showInDaily: indicator.showInDaily, enabled: indicator.enabled };
  };

  async function openDaily(window) {
    await tab(window, 'record');
    if (!await visible(window, management)) await window.click('#health-legacy-toggle');
    await until('the original day form is expanded', () => visible(window, management));
    assert(await visible(window, sleep));
  }

  async function openManagement(window) {
    await openDaily(window);
    await window.click(management);
    await until('Manage body items opens expanded original definitions', () => window.evaluate(`
      document.querySelector('#health-tab-definitions').getAttribute('aria-selected') === 'true' &&
      document.querySelector('#health-daily-indicators')?.open === true
    `));
  }

  await openDaily(client);
  assert(await visible(client, dry));
  assert.deepEqual(await dryStatus(client), { showInDaily: true, enabled: false });
  await openManagement(client);
  await client.click('[aria-label="从按日表单隐藏眼睛干涩"]');
  assert.deepEqual(await dryStatus(client), { showInDaily: false, enabled: false });
  await client.click('[aria-label="启用额外记录眼睛干涩"]');
  assert.deepEqual(await dryStatus(client), { showInDaily: false, enabled: true });
  await screenshot(client, '05-管理原有身体项目.png');
  await openDaily(client);
  assert(!await visible(client, dry));
  assert(await visible(client, observation('legacy:dry')));
  assert.match(await text(client, '#health-day-records'), /眼睛干涩\s*4\s*分/);
  record('Manage body items opens the original definitions. Hiding a field and enabling its extra measurement are independent, and its old value stays in history.');

  const archived = '#care-item-show-archived';
  const preset = '[data-care-id="appointment"]';
  const customTitle = '合成护理准备';
  const updatedTitle = '合成护理准备 · 已修改';
  const updatedNote = '合成护理备注第一行\n第二行';
  const careAction = (row, action) => `${row} [data-care-action="${action}"]`;
  const checkState = (window, row) => window.evaluate(`(() => {
    const input = document.querySelector(${JSON.stringify(`${row} input[type=checkbox]`)});
    return input && { checked: input.checked, disabled: input.disabled };
  })()`);

  async function openCare(window) {
    await window.click('#openCare');
    await until('care plans show their editable list', () => visible(window, '#care-item-add'));
  }

  await openCare(client);
  assert.deepEqual(await checkState(client, preset), { checked: true, disabled: false });
  await client.click('#care-item-add');
  await setField(client, '#care-item-title', customTitle);
  await setField(client, '#care-item-details', '合成初始备注');
  await client.click('#care-item-save');
  const id = await until('new local care item appears with stable identity', () => client.evaluate(`
    [...document.querySelectorAll('[data-care-id]')].find(row => row.textContent.includes(${JSON.stringify(customTitle)}))?.dataset.careId
  `));
  assert.match(id, /^custom:[0-9a-f-]{36}$/i);
  const custom = `[data-care-id="${id}"]`;
  await client.click(careAction(custom, 'edit'));
  await setField(client, '#care-item-title', updatedTitle);
  await setField(client, '#care-item-details', updatedNote);
  await client.click('#care-item-save');
  await client.click(`${custom} input[type=checkbox]`);
  const saved = (await state(client)).data.care.items[id];
  assert.deepEqual({ title: saved.title, details: saved.details, checked: saved.checked },
    { title: updatedTitle, details: updatedNote, checked: true });
  await client.click(careAction(custom, 'archive'));
  await client.click(careAction(preset, 'archive'));
  assert(!await visible(client, custom));
  assert(!await visible(client, preset));
  assert(await visible(client, '[data-care-id="internal"]'));
  await client.click(archived);
  assert.match(await text(client, preset), /已隐藏/);
  assert.match(await text(client, custom), /已归档/);
  assert.deepEqual(await checkState(client, custom), { checked: true, disabled: true });
  assert.deepEqual(await checkState(client, preset), { checked: true, disabled: true });
  await screenshot(client, '06-护理待办与归档.png');
  await exit(floating);
  record('Care plans allow creating and editing a custom item, checking it off, and separately archiving it and hiding a checked supplied item.');

  const reopened = await openWorkbench();
  const after = reopened.client;
  await after.click('#tab-diary');
  await openDaily(after);
  assert.deepEqual(await dryStatus(after), { showInDaily: false, enabled: true });
  assert(!await visible(after, dry));
  assert(await visible(after, observation('legacy:dry')));
  await openManagement(after);
  await after.click('[aria-label="在按日表单显示眼睛干涩"]');
  assert.deepEqual(await dryStatus(after), { showInDaily: true, enabled: true });
  await openDaily(after);
  assert(await visible(after, dry));
  assert(await visible(after, observation('legacy:dry')));
  await openCare(after);
  assert(!await visible(after, custom));
  assert(!await visible(after, preset));
  await after.click(archived);
  assert.deepEqual(await checkState(after, custom), { checked: true, disabled: true });
  assert.deepEqual(await checkState(after, preset), { checked: true, disabled: true });
  await after.click(careAction(custom, 'restore'));
  await after.click(careAction(preset, 'restore'));
  assert(!await visible(after, archived));
  assert.deepEqual(await checkState(after, custom), { checked: true, disabled: false });
  assert.deepEqual(await checkState(after, preset), { checked: true, disabled: false });
  const restored = (await state(after)).data.care;
  assert.equal(restored.appointment, true);
  assert.equal(restored.items.appointment.archived, false);
  assert.deepEqual(restored.items[id], { ...saved, archived: false });
  assert((await api(after, '/api/data/check', {})).ok);
  await exit(reopened.floating);
  record('After a real restart, the body field stays hidden until restored and each care item restores with its name, note and original completion status.');
}

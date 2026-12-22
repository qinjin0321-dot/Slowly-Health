import assert from 'node:assert/strict';
import { copyFile, mkdir, readFile } from 'node:fs/promises';
import path from 'node:path';
import { verifyRichDiary } from './verify_p04_rich_diary.mjs';

// Run via verify_p01_exe.mjs with --journal-baseline for the full round trip or --journal-linkage for the focused check.
export async function verifyDiary(qa) {
  const { baseline, previous, rich, profile, launchFloat, processExited, listPages, connect, until,
    workbenchPage, screenshot, record } = qa;
  const marker = 'P04 合成日记正文';
  const edited = 'P04 合成草稿已编辑';
  const title = '合成日记 · 散步';
  const fixture = path.resolve('交接/P03-SQLite数据基础与隐私保护/合成验收档案.json');
  const dataDir = path.join(profile, 'data');
  await mkdir(dataDir, { recursive: true });
  await copyFile(fixture, path.join(dataDir, 'health.json'));
  const seed = JSON.parse(await readFile(fixture, 'utf8'));

  const api = (client, route, payload) => client.evaluate(`localApi(${JSON.stringify(route)}, ${JSON.stringify(payload)})`);
  const journal = client => api(client, '/api/mood/list', {});
  const state = client => api(client, '/api/state');
  const value = (client, selector) => client.evaluate(`document.querySelector(${JSON.stringify(selector)}).value`);
  const text = (client, selector) => client.evaluate(`document.querySelector(${JSON.stringify(selector)}).textContent`);
  const select = (client, selector, value, event = 'input') => client.evaluate(`(() => {
    const field = document.querySelector(${JSON.stringify(selector)});
    field.value = ${JSON.stringify(value)};
    field.dispatchEvent(new Event(${JSON.stringify(event)}, {bubbles:true}));
  })()`);
  const visible = (client, selector) => client.evaluate(`Boolean(document.querySelector(${JSON.stringify(selector)})?.getClientRects().length)`);
  const floatSnapshot = float => float.client.evaluate('window.pywebview.api.snapshot()');
  const clickTitled = (client, selector, name) => client.evaluate(`(() => {
    const button = Array.from(document.querySelectorAll(${JSON.stringify(selector)})).find(el => el.textContent.includes(${JSON.stringify(name)}));
    if (!button?.getClientRects().length) throw new Error('Test entry was not found in the expected list');
    button.click();
  })()`);

  async function expand(float) {
    await float.client.click('#expand');
    await until('expanded float controls', () => visible(float.client, '#show-main'));
  }

  async function checkFloatMoodCount(float, count) {
    assert.equal((await floatSnapshot(float)).moodCount, count);
    await until(`expanded float shows today's ${count} saved moods`, async () =>
      (await visible(float.client, '#mood-count')) && (await text(float.client, '#mood-count')) === `今日心情 ${count} 次`);
  }

  async function getWorkbench(float, open = true) {
    if (open) await float.client.click('#show-main');
    return until('packaged workbench and desktop session loaded', async () => {
      const targets = (await listPages(float.port)).filter(workbenchPage);
      let lastError;
      for (const target of targets) {
        let client;
        try {
          client = await connect(float.port, target);
          const status = await client.evaluate(`({url: location.href, ready: document.readyState,
            api: typeof localApi === 'function', workbench: Boolean(document.querySelector('#tab-today'))})`);
          if (status.api && status.workbench && (await state(client)).dataManagement) return client;
          throw new Error(JSON.stringify(status));
        } catch (error) {
          client?.close();
          lastError = error;
        }
      }
      if (lastError) throw lastError;
    }, 35000);
  }

  async function exit(float) {
    if (!await visible(float.client, '#exit')) await expand(float);
    try {
      await float.client.click('#exit');
    } catch (error) {
      if (!String(error.message).includes('target closed')) throw error;
    }
    await processExited(float.child);
  }

  if (rich) {
    await verifyRichDiary({ baseline, previous, launchFloat, until, screenshot, record, api, journal,
      state, value, text, select, visible, floatSnapshot, clickTitled, expand, checkFloatMoodCount,
      getWorkbench, exit });
    return;
  }

  if (!baseline) {
    const floating = await launchFloat();
    await expand(floating);
    const client = await getWorkbench(floating);
    await verifyLinkage(client);
    await exit(floating);
    return;
  }

  const old = await launchFloat(baseline);
  await expand(old);
  const oldClient = await getWorkbench(old);
  await oldClient.click('#manageGroups');
  await select(oldClient, '#habitGroupName', 'P03 合成分组');
  await oldClient.click('#habitGroupSave');
  await oldClient.click('#habitGroupClose');
  await api(oldClient, '/api/data/backup', {});
  const original = await state(oldClient);
  assert.equal(original.version, '2.5.0');
  for (const [day, records] of Object.entries(seed.data.days)) assert.deepEqual(original.data.days[day], records);
  await exit(old);

  const current = await launchFloat();
  assert(!await visible(current.client, '#record-mood'));
  assert(!await visible(current.client, '#mood-count'));
  assert(!('moodCount' in await floatSnapshot(current)));
  await expand(current);
  await checkFloatMoodCount(current, 0);
  await current.client.click('[data-action=toggle]');
  const beforeRecord = await floatSnapshot(current);
  await current.client.click('#record-mood');
  await screenshot(current.client, '05-浮窗快捷记录.png');
  await current.client.click('[data-mood="4"]');
  await until('float confirms only the save result', async () => (await text(current.client, '#record-mood')) === '已记录');
  await checkFloatMoodCount(current, 1);
  const floatState = await until('countdown progresses after recording a mood', async () => {
    const snapshot = await floatSnapshot(current);
    return snapshot.remaining < beforeRecord.remaining && snapshot;
  });
  assert(floatState.running);
  assert.equal(floatState.phase, 'work');
  await screenshot(current.client, '06-浮窗今日心情.png');
  await current.client.click('[data-action=toggle]');
  await current.client.click('#record-mood');
  await current.client.click('#write-mood');
  if (await current.client.evaluate("Boolean(document.querySelector('#open-mood-workbench'))")) {
    await until('the inline handoff control opens', () => visible(current.client, '#open-mood-workbench'));
    await current.client.click('#open-mood-workbench');
  }
  const client = await getWorkbench(current, false);
  await until('float opens diary view', async () => (await visible(client, '#moodBody')) ||
    (await visible(client, '#moodRichBody .ql-editor')));
  const migrated = await state(client);
  assert.equal(migrated.version, '2.6.0');
  assert.deepEqual(migrated.data.days, original.data.days);
  assert(migrated.data.habitGroups.includes('P03 合成分组'));
  assert.equal(migrated.data.habits.find(habit => habit.id === 'p03-drink').n, '喝水');
  assert.equal(migrated.data.settings.work, seed.data.settings.work);
  assert((await api(client, '/api/data/info', {})).backups.some(backup => backup.reason === 'manual'));
  const first = await journal(client);
  assert.equal(first.entries.length, 1);
  assert.equal(first.entries[0].mood, 4);
  assert.equal(first.entries[0].source, 'float');
  record('P03 Windows profile retains habits, history, group, settings and backup. Float records with shared timer running.');

  // The float opens the full editor; switch to quick record for the first workbench entry.
  if (await visible(client, '#moodRecordedAt')) await client.click('#moodExpand');
  await screenshot(client, '01-快速心情记录.png');
  await client.click('#moodOptions button[data-score="5"]');
  await client.click('#moodSave');
  await until('both same-day entries saved separately', async () => (await journal(client)).entries.length === 2);
  await checkFloatMoodCount(current, 2);
  await client.evaluate("document.querySelector('#moodTagForm').closest('details').open = true");
  await select(client, '#moodTagName', '微小成就');
  await client.click('#moodTagSave');
  const tag = (await journal(client)).tags.find(item => item.name === '微小成就');
  assert(tag);
  await client.evaluate("document.querySelector('#moodTagForm').closest('details').open = false");
  await client.evaluate("document.querySelector('#moodHabitForm').closest('details').open = true");
  await select(client, '#moodHabitSelect', 'p03-drink', 'change');
  await client.click('#moodHabitForm button[type=submit]');
  await client.evaluate("document.querySelector('#moodHabitForm').closest('details').open = false");
  assert.equal((await journal(client)).settings.habitId, 'p03-drink');
  record('Workbench saves another entry on the same day and creates a stable custom tag.');

  await client.click('#moodExpand');
  await select(client, '#moodTitle', title);
  await select(client, '#moodBody', marker);
  await select(client, '#moodEnergy', '0', 'change');
  await clickTitled(client, '#moodTags button', tag.name);
  assert.equal(await client.evaluate('window.flushMoodDraft()'), true);
  assert.equal((await journal(client)).drafts.new.body, marker);
  await checkFloatMoodCount(current, 2);
  await screenshot(client, '02-完整日记.png');
  await exit(current);

  const restarted = await launchFloat();
  await expand(restarted);
  await checkFloatMoodCount(restarted, 2);
  const newClient = await getWorkbench(restarted);
  await newClient.click('#tab-mood');
  await until('draft restored in actual restarted EXE', async () => (await value(newClient, '#moodBody')) === marker);
  await newClient.click('#moodSave');
  await checkFloatMoodCount(restarted, 3);
  const savedJournal = await journal(newClient);
  const entry = savedJournal.entries.find(item => item.title === title);
  assert(entry);
  assert.equal(entry.body, marker);
  assert.equal(entry.energy, 0);
  assert(entry.tagIds.includes(tag.id));
  const entryDate = entry.recordedAt.slice(0, 10);
  assert.equal((await state(newClient)).data.days[entryDate].values['p03-drink'], 1);
  assert(!JSON.stringify(await state(newClient)).includes(marker));
  assert(!JSON.stringify(await floatSnapshot(restarted)).includes(marker));
  record('Full draft survives native app shutdown and restart. Saving credits the selected habit, and routine state omits diary text.');

  await newClient.click('button[data-mood-view="history"]');
  await newClient.click(`#moodCalendar button[data-date=${JSON.stringify(entryDate)}]`);
  assert.equal(await newClient.evaluate('document.querySelectorAll("#moodHistoryList button").length'), 3);
  await screenshot(newClient, '03-心情日历.png');
  await select(newClient, '#moodSearch', '散步');
  await until('keyword limits the same-day history list', async () => (await newClient.evaluate('document.querySelectorAll("#moodHistoryList button").length')) === 1);
  await clickTitled(newClient, '#moodHistoryList button', '散步');
  assert.equal(await text(newClient, '#moodDetailBody'), marker);
  await newClient.click('#moodDetailEdit');
  await select(newClient, '#moodBody', edited);
  await newClient.click('#moodSave');
  assert.equal((await journal(newClient)).entries.find(item => item.id === entry.id).body, edited);
  record('Calendar shows three same-day entries, keyword finds the intended diary, and history edit preserves its ID.');

  const backDay = await newClient.evaluate(`dateShift(${JSON.stringify(entryDate)}, -2)`);
  await newClient.click('button[data-mood-view="history"]');
  if (entryDate.slice(0, 7) !== backDay.slice(0, 7)) await newClient.click('#moodMonthPrev');
  await newClient.click(`#moodCalendar button[data-date=${JSON.stringify(backDay)}]`);
  await newClient.click('#moodBackdate');
  assert((await value(newClient, '#moodRecordedAt')).startsWith(backDay));
  await newClient.click('#moodOptions button[data-score="2"]');
  await newClient.click('#moodSave');
  assert((await journal(newClient)).entries.some(item => item.recordedAt.startsWith(backDay) && item.mood === 2));
  await checkFloatMoodCount(restarted, 3);
  await newClient.click('button[data-mood-view="trend"]');
  await until('trend has two scored days without an extra point for the gap', async () =>
    (await newClient.evaluate('document.querySelectorAll("#moodTrendChart circle").length')) === 2);
  assert.match(await text(newClient, '#moodTrendDaily'), /4\.50/);
  await select(newClient, '#moodTrendRange', 'custom');
  await select(newClient, '#moodTrendStart', backDay);
  await select(newClient, '#moodTrendEnd', backDay);
  assert.equal(await newClient.evaluate('document.querySelectorAll("#moodTrendChart circle").length'), 1);
  await select(newClient, '#moodTrendRange', '30');
  await screenshot(newClient, '04-心情趋势.png');
  await newClient.click('#moodCover');
  assert(await visible(newClient, '#moodReveal'));
  assert(!await visible(newClient, '#moodTrendChart'));
  await newClient.click('#moodReveal');
  record('Calendar supports backdating. Trend shows daily means, leaves a gap for unrated days, and supports custom ranges and a privacy cover.');

  const exported = (await api(newClient, '/api/data/export', {})).record;
  assert(JSON.stringify(exported).includes(edited));
  assert((await api(newClient, '/api/data/check', {})).ok);
  const backup = (await api(newClient, '/api/data/backup', {})).latestBackup;
  assert.equal(backup.reason, 'manual');
  const finalEntry = (await journal(newClient)).entries.find(item => item.id === entry.id);
  await api(newClient, '/api/mood/delete', {id: finalEntry.id, version: finalEntry.version});
  assert(!(await journal(newClient)).entries.some(item => item.id === entry.id));
  await checkFloatMoodCount(restarted, 2);
  assert.equal((await state(newClient)).data.days[entryDate].values['p03-drink'], 1);
  const preview = await api(newClient, '/api/data/restore-preview', {id: backup.id});
  assert.match(preview.message, /心情日记/);
  assert((await api(newClient, '/api/data/restore', {id: backup.id, token: preview.token})).ok);
  assert.equal((await journal(newClient)).entries.find(item => item.id === entry.id).body, edited);
  await checkFloatMoodCount(restarted, 3);
  record('Deleting a diary leaves the habit credit intact. A complete SQLite backup restores the edited diary.');
  await exit(restarted);

  const rollback = await launchFloat(baseline);
  await expand(rollback);
  const legacy = await getWorkbench(rollback);
  const legacyState = await state(legacy);
  legacyState.data.care.internal = true;
  await api(legacy, '/api/save', { revision: legacyState.revision, data: legacyState.data });
  await exit(rollback);

  const restored = await launchFloat();
  await expand(restored);
  await checkFloatMoodCount(restored, 3);
  const finalClient = await getWorkbench(restored);
  assert.equal((await state(finalClient)).data.care.internal, true);
  assert.equal((await journal(finalClient)).entries.find(item => item.id === entry.id).body, edited);
  assert((await journal(finalClient)).tags.some(item => item.id === tag.id));

  await verifyLinkage(finalClient);

  await exit(restored);
  record('Full export contains the diary, SQLite integrity passes, and a P03 return-and-write preserves P04 diaries when reopened.');
  record('Expanded float counts today’s saved diary entries from both windows, excludes drafts and backdates, follows delete and restore, and keeps the countdown running.');

  async function verifyLinkage(finalClient) {
    await finalClient.click('#tab-today');
    await finalClient.click('#today');
    const linkageDay = await value(finalClient, '#day');
    const createHabit = async (name, type, target) => {
      await finalClient.click('#addHabit');
      await select(finalClient, '#hn', name);
      await select(finalClient, '#ht', type, 'change');
      if (target) await select(finalClient, '#hv', String(target));
      await finalClient.click('#saveHabit');
      return until(`created ${type} habit is already saved`, async () =>
        (await state(finalClient)).data.habits.find(habit => habit.n === name));
    };
    const checkbox = await createHabit('合成联动完成型', 'check');
    const counter = await createHabit('合成联动次数型', 'count', 3);
    const duration = await createHabit('合成联动时长型', 'time', 15);
    const number = await createHabit('合成联动数值型', 'number', 25);
    const countRow = `Array.from(document.querySelectorAll('#tasks .habit-row')).find(row => row.querySelector('b').textContent === ${JSON.stringify(counter.n)})`;
    await finalClient.evaluate(`Array.from((${countRow}).querySelectorAll('button')).find(button => button.textContent === '+1').click()`);
    const today = async () => (await state(finalClient)).data.days[linkageDay].values;
    assert.equal((await today())[counter.id], 1);
    await finalClient.click('#tab-mood');
    await finalClient.evaluate("document.querySelector('#moodHabitForm').closest('details').open = true");
    const options = await finalClient.evaluate("Object.fromEntries(Array.from(document.querySelectorAll('#moodHabitSelect option'), option => [option.value, {label: option.textContent, disabled: option.disabled}]))");
    assert.equal(options[checkbox.id].disabled, false);
    assert.equal(options[counter.id].disabled, false);
    assert.match(options[checkbox.id].label, /自动勾选/);
    assert.match(options[counter.id].label, /1 次/);
    for (const [id, note] of [[duration.id, /时长/], [number.id, /数值/], ['h1', /计时器/]]) {
      assert.equal(options[id].disabled, true);
      assert.match(options[id].label, note);
    }

    const linkHabit = async id => {
      await select(finalClient, '#moodHabitSelect', id, 'change');
      await finalClient.click('#moodHabitForm button[type=submit]');
      assert.equal((await journal(finalClient)).settings.habitId, id);
    };
    const saveLinkedMood = async score => {
      const before = (await journal(finalClient)).entries.length;
      await finalClient.click(`#moodOptions button[data-score="${score}"]`);
      await finalClient.click('#moodSave');
      await until('linked mood is persisted', async () => (await journal(finalClient)).entries.length === before + 1);
    };
    await linkHabit(checkbox.id);
    await saveLinkedMood(3);
    await saveLinkedMood(4);
    assert.equal((await today())[checkbox.id], 1);
    await linkHabit(counter.id);
    await finalClient.evaluate("document.querySelector('#moodHabitForm').scrollIntoView({block: 'nearest'})");
    await screenshot(finalClient, '07-习惯联动选项.png');
    await saveLinkedMood(3);
    await saveLinkedMood(4);
    assert.equal((await today())[counter.id], 2);
    await finalClient.click('#tab-today');
    const checkboxSelector = JSON.stringify(`#tasks input[aria-label=${JSON.stringify(checkbox.n)}]`);
    await until('daily check-ins display the linked checkbox and updated count', () => finalClient.evaluate(`
      document.querySelector(${checkboxSelector})?.checked &&
      (${countRow})?.textContent.includes('2 / 3 次')
    `));
    await finalClient.evaluate(`(${countRow}).scrollIntoView({block: 'nearest'})`);
    await screenshot(finalClient, '08-习惯联动打卡.png');
    record('New custom habits appear in the linkage picker immediately, checkbox marks done once, and a count habit adds one to manual progress despite two diary saves.');
  }
}

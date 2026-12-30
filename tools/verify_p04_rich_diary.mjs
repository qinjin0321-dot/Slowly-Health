import assert from 'node:assert/strict';

// Use verify_p01_exe.mjs --journal-rich --journal-baseline <P03-exe>
// optionally with --journal-previous <P04-r3-exe> to verify old plain edits.
export async function verifyRichDiary(qa) {
  const { baseline, previous, launchFloat, until, screenshot, record, api, journal, state,
    value, text, select, visible, floatSnapshot, clickTitled, expand, checkFloatMoodCount, getWorkbench, exit } = qa;
  const supplement = '合成记录补写第一行\n补写第二行';
  const note = '合成正文第一行\n第二行原文';
  const tail = '\n浮窗补写第三行';
  const oldTail = '\n旧版追加第四行';
  const floatBody = '#float-mood-body';
  const richEditor = '#moodRichBody .ql-editor';
  const quill = "Quill.find(document.querySelector('#moodRichBody'))";

  async function showMood(float) {
    await float.client.click('#record-mood');
    await until('five moods appear in the current float', () => visible(float.client, '[data-mood="4"]'));
  }

  async function writeInFloat(float, text) {
    await until('expanded float textarea is ready', () => float.client.evaluate(`
      document.querySelector(${JSON.stringify(floatBody)})?.getClientRects().length &&
      !document.querySelector(${JSON.stringify(floatBody)}).readOnly
    `));
    await float.client.evaluate(`document.querySelector(${JSON.stringify(floatBody)}).focus()`);
    await float.client.evaluate(`document.querySelector(${JSON.stringify(floatBody)}).select()`);
    await float.client.call('Input.insertText', { text });
    await until('float accepts plain multiline input', async () => (await value(float.client, floatBody)) === text);
  }

  async function openWorkbenchMood(float, { fromFloat = false } = {}) {
    if (fromFloat) await float.client.click('#open-mood-workbench');
    const client = await getWorkbench(float, !fromFloat);
    if (!fromFloat) await client.click('#tab-mood');
    return client;
  }

  if (baseline) {
    const old = await launchFloat(baseline);
    await expand(old);
    const workbench = await getWorkbench(old);
    const original = await state(workbench);
    assert.match(original.version, /^2\.5\./);
    original.data.habitGroups = ['P03 往返合成分组'];
    await api(workbench, '/api/save', { revision: original.revision, data: original.data });
    await exit(old);
    record('P03 initializes and writes the isolated archive before upgrade.');
  }

  const current = await launchFloat();
  await expand(current);
  await checkFloatMoodCount(current, 0);
  const client = await openWorkbenchMood(current);
  if (baseline) assert((await state(client)).data.habitGroups.includes('P03 往返合成分组'));
  await api(client, '/api/mood/config', { habitId: 'p03-drink' });
  await current.client.click('[data-action=toggle]');
  const activeTimer = await floatSnapshot(current);
  assert(activeTimer.running);
  await showMood(current);
  await current.client.click('[data-mood="4"]');
  await until('quick mood is saved and stays visibly selected on the same panel', () => current.client.evaluate(`
    !document.querySelector('#float-mood').hidden &&
    document.querySelector('[data-mood="4"]').getAttribute('aria-pressed') === 'true' &&
    !document.querySelector('#supplement-mood').hidden &&
    document.querySelector('#mood-error').textContent === '已记录'
  `));
  await screenshot(current.client, '08-选择心情后留在原页.png');
  await until('feedback clears without closing the panel or losing the selection', () => current.client.evaluate(`
    !document.querySelector('#float-mood').hidden &&
    document.querySelector('[data-mood="4"]').getAttribute('aria-pressed') === 'true' &&
    document.querySelector('#mood-error').textContent === ''
  `));
  await current.client.click('[data-mood="4"]');
  const quick = (await journal(client)).entries[0];
  assert.equal(quick.mood, 4);
  assert.equal((await floatSnapshot(current)).moodCount, 1);
  const day = quick.recordedAt.slice(0, 10);
  assert.equal((await state(client)).data.days[day].values['p03-drink'], 1);

  const compactHeight = await current.client.evaluate('innerHeight');
  await current.client.click('#supplement-mood');
  await until('supplement leaves the mood controls visible with the chosen mood', () => current.client.evaluate(`
    document.querySelectorAll('[data-mood]').length === 5 &&
    document.querySelector('[data-mood="4"]').getAttribute('aria-pressed') === 'true' &&
    document.querySelector('${floatBody}').getClientRects().length > 0
  `));
  await until('the desktop float grows for the inline editor', async () => (await current.client.evaluate('innerHeight')) > compactHeight);
  await writeInFloat(current, supplement);
  await until('existing note draft synced by ID', async () => {
    const { drafts } = await journal(client);
    if (drafts[quick.id]?.body === supplement) return true;
    const savedState = await text(current.client, '#mood-draft-state');
    const input = await current.client.evaluate(`({active: Boolean(moodEditor), busy: moodEditorBusy,
      composing, dirty: draftChanged(), pending: Boolean(draftWrite), length: moodBody.value.length,
      queued: draftTimer !== undefined, visibility: document.visibilityState})`);
    throw new Error(`float status: ${savedState}, draft for selected record: ${quick.id in drafts}, editor: ${JSON.stringify(input)}`);
  });
  await screenshot(current.client, '09-浮窗补写原心情.png');
  await current.client.click('#save-float-mood');
  await until('the supplement updates exactly the existing record', async () => {
    const { entries } = await journal(client);
    return entries.length === 1 && entries[0].id === quick.id && entries[0].body === supplement;
  });
  await checkFloatMoodCount(current, 1);
  await until('the desktop float returns to its previous height', async () => (await current.client.evaluate('innerHeight')) === compactHeight);
  const timer = await floatSnapshot(current);
  assert(timer.running && timer.remaining < activeTimer.remaining);
  assert.equal((await state(client)).data.days[day].values['p03-drink'], 1);
  record('Quick saving stays on the mood panel with a selected emoji, repeated selection does not add a duplicate, and supplementing preserves the ID and running countdown.');

  await showMood(current);
  await current.client.click('#write-mood');
  await writeInFloat(current, note);
  assert(await visible(current.client, '[data-mood="5"]'));
  await current.client.click('#collapse-float-mood');
  await until('float textarea collapses', async () => !(await visible(current.client, floatBody)));
  await current.client.click('#write-mood');
  await until('inline draft survives collapse', async () => (await value(current.client, floatBody)) === note);
  const workbench = await openWorkbenchMood(current, { fromFloat: true });
  await until('workbench resumes exactly the draft typed in the float', async () =>
    (await visible(workbench, richEditor)) && (await value(workbench, '#moodBody')) === note);
  await checkFloatMoodCount(current, 1);
  record('An unfinished float note remains in place on collapse/reopen and is visible in the same workbench draft.');

  await workbench.evaluate(`${quill}.setSelection(0, 4, 'api')`);
  await workbench.click('#moodToolbar .ql-bold');
  await until('toolbar writes a bold segment to the shared draft', async () => {
    await workbench.evaluate('window.flushMoodDraft()');
    return (await journal(workbench)).drafts.new?.bodyDelta?.ops.some(op => op.attributes?.bold && op.insert === note.slice(0, 4));
  });
  await workbench.evaluate(`${quill}.setSelection(4, 2, 'api')`);
  await workbench.click('#moodToolbar .ql-italic');
  await until('italic toolbar formats the selected text', () => workbench.evaluate(`${quill}.getContents().ops.some(op => op.attributes?.italic)`));
  await workbench.evaluate(`${quill}.setSelection(${quill}.getLength() - 1, 0, 'api')`);
  await workbench.evaluate(`${quill}.history.cutoff()`);
  await workbench.call('Input.imeSetComposition', { text: '草稿', selectionStart: 2, selectionEnd: 2 });
  await workbench.call('Input.insertText', { text: '草稿' });
  await until('Chinese composition text is captured by the editor', async () => (await value(workbench, '#moodBody')).includes('草稿'));
  await workbench.evaluate(`${quill}.setSelection(${quill}.getLength() - 1, 0, 'api')`);
  await workbench.evaluate(`${quill}.history.cutoff()`);
  await workbench.evaluate(`(() => {
    const clipboardData = new DataTransfer();
    clipboardData.setData('text/plain', '粘贴');
    clipboardData.setData('text/html', '<em>粘贴</em>');
    document.querySelector(${JSON.stringify(richEditor)}).dispatchEvent(new ClipboardEvent('paste', {clipboardData, bubbles:true, cancelable:true}));
  })()`);
  await until('clipboard provides text without importing external markup', () => workbench.evaluate(`${quill}.getContents().ops.some(op => !op.attributes?.italic && op.insert.includes('粘贴'))`));
  const withPaste = await value(workbench, '#moodBody');
  await workbench.click('[data-mood-edit="undo"]');
  await until('undo removes pasted text', async () => !(await value(workbench, '#moodBody')).includes('粘贴'));
  await workbench.click('[data-mood-edit="redo"]');
  await until('redo restores pasted text', async () => (await value(workbench, '#moodBody')) === withPaste);
  assert.equal(await workbench.evaluate('window.flushMoodDraft()'), true);
  const styled = (await journal(workbench)).drafts.new;
  const styledHead = styled.bodyDelta.ops.find(op => op.attributes?.bold);
  assert(styledHead);
  await screenshot(workbench, '10-工作台富文本.png');
  record('Real WebView2 toolbar, Chinese composition, plain clipboard paste, undo and redo update the shared formatted draft.');

  // Make the stale draft write compete with a committed edit of the same slot.
  let draftData = await journal(workbench);
  const version = draftData.draftTokens.new;
  assert.equal(typeof version, 'string');
  const advanced = await api(workbench, '/api/mood/draft', {
    id: 'new', version: null, expectedDraftToken: version, draft: {...styled, mood: 3},
  });
  assert.notEqual(advanced.draftToken, version);
  await assert.rejects(api(workbench, '/api/mood/draft', {
    id: 'new', version: null, expectedDraftToken: version, draft: {...styled, mood: 1},
  }));
  draftData = await journal(workbench);
  assert.equal(draftData.drafts.new.mood, 3);
  assert.deepEqual(draftData.drafts.new.bodyDelta, styled.bodyDelta);
  if (!(await visible(current.client, floatBody))) {
    if (!(await visible(current.client, '#write-mood'))) await showMood(current);
    await current.client.click('#write-mood');
  }
  await until('float editor reloads current rich draft body', async () => (await value(current.client, floatBody)) === styled.body);
  await writeInFloat(current, styled.body + tail);
  await until('append updates shared draft without dropping existing bold', async () => {
    const draft = (await journal(workbench)).drafts.new;
    return draft?.body === styled.body + tail && draft.bodyDelta?.ops.some(op => op.attributes?.bold && op.insert === styledHead.insert);
  });
  await screenshot(current.client, '11-浮窗继续同一草稿.png');
  await current.client.click('#save-float-mood');
  const formatted = await until('float saves the shared draft as a single new rich record', async () => {
    const { entries, drafts } = await journal(workbench);
    return !drafts.new && entries.length === 2 && entries.find(entry => entry.body === styled.body + tail);
  });
  assert(formatted.bodyDelta.ops.some(op => op.attributes?.bold && op.insert === styledHead.insert));
  await checkFloatMoodCount(current, 2);
  record('A stale concurrent draft write is rejected and plain float appending preserves existing rich formatting.');

  await current.client.click('[data-action=toggle]');
  await until('timer pauses before restoring the synthetic backup', async () => !(await floatSnapshot(current)).running);
  const portable = (await api(workbench, '/api/data/export', {})).record;
  assert.deepEqual(portable.data.moodJournal.entryFormats[formatted.id], formatted.bodyDelta);
  const backup = (await api(workbench, '/api/data/backup', {})).latestBackup;
  await api(workbench, '/api/mood/delete', { id: formatted.id, version: formatted.version });
  const preview = await api(workbench, '/api/data/restore-preview', { id: backup.id });
  assert((await api(workbench, '/api/data/restore', { id: backup.id, token: preview.token })).ok);
  assert.deepEqual((await journal(workbench)).entries.find(entry => entry.id === formatted.id).bodyDelta, formatted.bodyDelta);
  assert((await api(workbench, '/api/data/check', {})).ok);
  await exit(current);
  record('Rich SQLite backup and restore keep the exact formatting and the stable diary ID.');

  if (baseline) {
    const old = await launchFloat(baseline);
    await expand(old);
    const older = await getWorkbench(old);
    const legacyProfile = await state(older);
    legacyProfile.data.care.internal = true;
    await api(older, '/api/save', { revision: legacyProfile.revision, data: legacyProfile.data });
    await exit(old);
  }
  if (previous) {
    const old = await launchFloat(previous);
    await expand(old);
    const older = await getWorkbench(old);
    const legacyDiary = (await journal(older)).entries.find(entry => entry.id === formatted.id);
    assert.equal(legacyDiary.body, formatted.body);
    await api(older, '/api/mood/save', { ...legacyDiary, body: legacyDiary.body + oldTail });
    await exit(old);
  }
  const reopened = await launchFloat();
  await expand(reopened);
  await checkFloatMoodCount(reopened, 2);
  const final = await openWorkbenchMood(reopened);
  if (baseline) assert.equal((await state(final)).data.care.internal, true);
  const persisted = (await journal(final)).entries.find(entry => entry.id === formatted.id);
  assert.equal(persisted.body, formatted.body + (previous ? oldTail : ''));
  assert(persisted.bodyDelta.ops.some(op => op.attributes?.bold && op.insert === styledHead.insert));
  await final.click('button[data-mood-view="history"]');
  await select(final, '#moodSearch', '补写第三行');
  await until('search finds appended diary text after reopening', () => visible(final, '#moodHistoryList button'));
  await clickTitled(final, '#moodHistoryList button', '日记');
  await until('reopened detail renders formatted bold text', () => visible(final, '#moodDetailRichBody strong'));
  await screenshot(final, '12-往返后富文本回读.png');
  record('Reopening r4 after older Windows EXE writes preserves the formatted note, old plain text, and legacy profile updates.');
  await exit(reopened);
  record('The final explicit desktop shutdown completes without a process error.');
}

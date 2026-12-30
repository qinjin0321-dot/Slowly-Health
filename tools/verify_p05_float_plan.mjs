import assert from 'node:assert/strict';

const pressEnter = async client => {
  const key = { key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 };
  await client.call('Input.dispatchKeyEvent', { ...key, type: 'keyDown', text: '\r', unmodifiedText: '\r' });
  await client.call('Input.dispatchKeyEvent', { ...key, type: 'keyUp' });
};
const visible = (client, selector) => client.evaluate(`Boolean(document.querySelector(${JSON.stringify(selector)})?.getClientRects().length)`);
const text = (client, selector) => client.evaluate(`document.querySelector(${JSON.stringify(selector)})?.textContent`);
const snapshot = client => client.evaluate('window.pywebview.api.snapshot()');
const floatPlan = client => client.evaluate("window.pywebview.api.plan('list', {}).then(reply => reply.data)");
const route = (client, path, body) => client.evaluate(`localApi(${JSON.stringify(path)}, ${JSON.stringify(body)})`);
const dimensions = client => client.evaluate(`({width: innerWidth, height: innerHeight})`);
const position = client => client.evaluate(`(() => {
  const {x, y, width, height} = document.querySelector('#clock').getBoundingClientRect();
  return {x, y, width, height};
})()`);
const taskBox = id => `[data-task-id="${id}"]`;
const taskRow = id => `.task-row:has(${taskBox(id)})`;
const floatPalette = client => client.evaluate(`Object.fromEntries([...document.querySelectorAll('#task-active .task-row')]
  .map(row => {
    const style = getComputedStyle(row);
    return [row.dataset.taskPriority, [style.color, style.backgroundColor, style.borderLeftColor]];
  }))`);

async function fill(client, selector, value) {
  await client.evaluate(`(() => {
    const field = document.querySelector(${JSON.stringify(selector)});
    if (!field?.getClientRects().length) throw new Error('Unreachable field');
    field.focus();
    field.value = ${JSON.stringify(value)};
    field.dispatchEvent(new Event('input', {bubbles: true}));
  })()`);
}

export async function verifyFloatPlan(qa) {
  const { launchFloat, processExited, listPages, connect, until, workbenchPage, screenshot, record } = qa;
  const floating = await launchFloat();
  const client = floating.client;
  async function openTasks() {
    await until('today task shortcut is visible on the timer view', () => visible(client, '#today-tasks'));
    await client.click('#today-tasks');
    await until('explicit task opening gives keyboard focus without a resize', () => client.evaluate(`
      !document.querySelector('#float-tasks').hidden && document.hasFocus() && document.activeElement.id === 'task-input'
    `));
  }

  async function leaveTasks() {
    await client.click('#task-back');
    await until('the ordinary timer view restores after releasing task input', () => visible(client, '#today-tasks'));
  }

  const collapsedSize = await dimensions(client);
  assert(!await visible(client, '#today-tasks'));
  await client.click('[data-action=toggle]');
  const started = await until('collapsed native countdown starts', async () => {
    const state = await snapshot(client);
    return state.running && state;
  });
  await client.click('#expand');
  await until('expanded timer has both mood and task shortcuts', async () =>
    await visible(client, '#today-tasks') && await visible(client, '#record-mood'));
  const expandedSize = await until('native window adopts the existing expanded size', async () => {
    const size = await dimensions(client);
    return size.height > collapsedSize.height && size;
  });
  const expandedClock = await position(client);
  assert(await client.evaluate(`['#record-mood', '#today-tasks'].every(selector =>
    document.querySelector(selector).getBoundingClientRect().right <= innerWidth)`));
  await screenshot(client, '01-浮窗展开与今日待办入口.png');
  await client.click('#show-main');
  const workbench = await until('native workbench connects', async () => {
    const item = (await listPages(floating.port)).find(workbenchPage);
    if (!item) return false;
    const connection = await connect(floating.port, item);
    try {
      if (await visible(connection, '#daily-plan')) return connection;
    } catch (error) {
      connection.close();
      throw error;
    }
    connection.close();
    return false;
  }, 35000);
  const day = await workbench.evaluate('localDay()');
  const planItems = async () => (await route(workbench, '/api/plan/list', { date: day })).items;
  assert.deepEqual(await planItems(), []);

  await openTasks();
  assert.deepEqual(await dimensions(client), expandedSize);
  assert.deepEqual(await position(client), expandedClock);
  assert(!await visible(client, '#float-timer'));
  assert(!await visible(client, '#float-mood'));
  assert.equal(await client.evaluate('document.activeElement.id'), 'task-input');
  assert.equal(await client.evaluate(`document.querySelector('.task-priorities [aria-pressed="true"]').dataset.taskPriority`), 'important');
  const priorities = await client.evaluate(`Object.fromEntries([...document.querySelectorAll('.task-priorities button')]
    .map(button => [button.dataset.taskPriority, [button.getAttribute('aria-label'), button.title, getComputedStyle(button).color]]))`);
  assert.deepEqual(Object.keys(priorities).sort(), ['important', 'important-urgent', 'neither', 'urgent']);
  assert.equal(new Set(Object.values(priorities).map(row => row[2])).size, 4);
  for (const [label, title] of Object.values(priorities)) assert.equal(label, title);

  const firstTitle = '浮窗添加的合成待办';
  await fill(client, '#task-input', firstTitle);
  await client.evaluate(`document.querySelector('#task-input').dispatchEvent(new CompositionEvent('compositionstart'));
    document.querySelector('#task-quick-form').requestSubmit()`);
  assert.deepEqual(await planItems(), []);
  await client.evaluate(`document.querySelector('#task-input').dispatchEvent(new CompositionEvent('compositionend'))`);
  await pressEnter(client);
  const first = await until('Return adds the default green task to the workbench', async () =>
    (await planItems()).find(item => item.title === firstTitle));
  assert.equal(first.quadrant, 'important');
  const reduced = (await floatPlan(client)).items.find(item => item.id === first.id);
  assert.deepEqual(Object.keys(reduced).sort(), ['done', 'id', 'quadrant', 'title', 'version']);
  record('Collapsed and expanded timer sizes stay stable, keyboard submission accepts the default green priority, and no submit occurs during composition.',
    { collapsedSize, expandedSize, priorities });

  const workbenchTitle = '工作台添加的合成待办';
  const privateNote = '只留在工作台的合成备注';
  await workbench.click('#daily-plan-add');
  await fill(workbench, '#daily-plan-title', workbenchTitle);
  await fill(workbench, '#daily-plan-notes', privateNote);
  await workbench.click('#daily-plan-quadrant-urgent');
  await workbench.click('#daily-plan-save');
  const second = await until('workbench saves an ordinary timed-plan item', async () =>
    (await planItems()).find(item => item.title === workbenchTitle));
  await until('float picks up a workbench add through shared revisions', () => visible(client, taskBox(second.id)));
  assert(!(await text(client, '#float-tasks')).includes(privateNote));
  const beforeRowClick = await floatPlan(client);
  await client.evaluate(`(() => {
    const api = window.pywebview.api;
    const original = api.plan;
    const mutations = [];
    const row = document.querySelector(${JSON.stringify(taskRow(first.id))});
    const {right, top, height} = row.getBoundingClientRect();
    const emptyPart = document.elementFromPoint(right - 4, top + height / 2);
    if (emptyPart !== row) throw new Error('The test must click the empty part of the task row');
    api.plan = (...args) => {
      if (args[0] === 'complete') mutations.push(args[1]);
      return original.apply(api, args);
    };
    try {
      row.querySelector('.task-label').click();
      emptyPart.click();
      if (mutations.length) throw new Error('Clicking a task without its checkbox triggered a write');
    } finally {
      api.plan = original;
    }
  })()`);
  await workbench.click(`[data-plan-id="${second.id}"] .plan-title`);
  assert.equal((await floatPlan(client)).revision, beforeRowClick.revision);
  assert((await planItems()).every(item => !item.done));
  record('Task title and empty row clicks do not complete items in the float or workbench.');
  await client.click(taskBox(first.id));
  await until('float completion reaches the workbench', async () => (await planItems()).find(item => item.id === first.id)?.done);
  await until('freshly completed tasks enter the collapsed group', async () => {
    const details = await client.evaluate(`(() => {
      const completed = document.querySelector('#task-done');
      const selector = ${JSON.stringify(taskBox(first.id))};
      return {
        hidden: completed.hidden, open: completed.open,
        checked: completed.querySelector(selector)?.checked,
        active: Boolean(document.querySelector('#task-active ' + selector)),
      };
    })()`);
    assert.deepEqual(details, { hidden: false, open: false, checked: true, active: false });
    return true;
  });
  assert.equal(await text(client, '#task-count'), '完成 1 / 2');
  await client.click('#task-done-summary');
  await until('completed tasks expand on request', () => visible(client, taskBox(first.id)));
  await screenshot(client, '02-浮窗今日待办与已完成.png');
  await until('workbench has refreshed its completed-item controls', () => visible(workbench, '#daily-plan-toggle-done'));
  await workbench.click('#daily-plan-toggle-done');
  await workbench.click(`[data-plan-id="${first.id}"] input[type=checkbox]`);
  await until('workbench unchecking makes it active in the float', () => client.evaluate(`
    document.querySelector('#task-active ${taskBox(first.id)}')?.checked === false
  `));
  assert(!await visible(client, '#task-done-summary'));
  record('The workbench and float share the same records in both directions, with no notes in the narrow float response.');

  const markup = '<img src=x>合成普通文字';
  await client.evaluate(`(() => {
    const api = window.pywebview.api;
    const original = api.plan;
    const requests = [];
    window.floatPlanQA = { original, requests };
    api.plan = async (action, payload) => {
      if (action !== 'add') return original.call(api, action, payload);
      requests.push(payload.requestId);
      const result = await original.call(api, action, payload);
      if (requests.length === 1) throw new Error('Synthetic lost response after durable add');
      return result;
    };
  })()`);
  await client.click('.task-priorities [data-task-priority="important-urgent"]');
  await fill(client, '#task-input', markup);
  await pressEnter(client);
  await until('lost mutation response is presented as a retry', async () =>
    (await text(client, '#task-status'))?.includes('请重试'));
  assert.equal(await client.evaluate("document.querySelector('#task-input').value"), markup);
  await pressEnter(client);
  await until('retry clears the input when durable save is acknowledged', () =>
    client.evaluate("document.querySelector('#task-input').value === ''"));
  const retries = await client.evaluate('window.floatPlanQA.requests');
  assert.equal(retries.length, 2);
  assert.match(retries[0], /^[a-f0-9]{32}$/);
  assert.equal(retries[0], retries[1]);
  const addedMarkup = (await planItems()).filter(item => item.title === markup);
  assert.equal(addedMarkup.length, 1);
  assert.equal(addedMarkup[0].quadrant, 'important-urgent');
  assert.equal(await client.evaluate(`document.querySelector('.task-priorities [aria-pressed="true"]').dataset.taskPriority`), 'important');
  assert(await client.evaluate(`document.querySelector('#task-active').textContent.includes(${JSON.stringify(markup)}) &&
    !document.querySelector('#float-tasks img')`));
  await client.evaluate('window.pywebview.api.plan = window.floatPlanQA.original; delete window.floatPlanQA;');
  record('A lost native save acknowledgement keeps the same request ID through retry, stores one task, and renders markup literally.');

  for (let index = 0; index < 12; index += 1) {
    await route(workbench, '/api/plan/save', { date: day, title: `合成长列表待办 ${index + 1}`, quadrant: 'neither' });
  }
  const palette = await until('all four stored quadrants are visible in the float data', async () => {
    const current = await floatPalette(client);
    return Object.keys(current).length === 4 && current;
  });
  const workbenchPalette = await until('workbench displays all four quadrant badges', async () => {
    const current = await workbench.evaluate(`Object.fromEntries([...document.querySelectorAll('#daily-plan-pending .plan-priority')]
      .map(badge => [badge.dataset.quadrant, [getComputedStyle(badge).color, getComputedStyle(badge).backgroundColor]]))`);
    return Object.keys(current).length === 4 && current;
  });
  assert.equal(new Set(Object.values(palette).map(colors => colors[1])).size, 4);
  for (const [key, [ink, background, stripe]] of Object.entries(palette)) {
    assert.equal(stripe, ink);
    assert.deepEqual(workbenchPalette[key], [ink, background]);
  }
  const savedPriorities = (await floatPlan(client)).items.map(item => [item.id, item.quadrant]);
  const scroll = await until('long task list scrolls internally', async () => {
    const result = await client.evaluate(`(() => {
      const list = document.querySelector('#task-scroll');
      list.scrollTop = list.scrollHeight;
      return {
        rows: document.querySelector('#task-active').childElementCount,
        scrollHeight: list.scrollHeight, clientHeight: list.clientHeight, scrollTop: list.scrollTop,
        listBottom: list.getBoundingClientRect().bottom,
        inputTop: document.querySelector('#task-quick-form').getBoundingClientRect().top,
        panelBottom: document.querySelector('#float-tasks').getBoundingClientRect().bottom,
        viewportHeight: innerHeight,
      };
    })()`);
    assert(result.rows >= 12 && result.scrollHeight > result.clientHeight && result.scrollTop > 0 &&
      result.listBottom <= result.inputTop && result.panelBottom <= result.viewportHeight + 1, JSON.stringify(result));
    return result;
  });
  assert.deepEqual(await dimensions(client), expandedSize);
  await leaveTasks();
  assert.equal(await client.evaluate('document.activeElement.id'), 'today-tasks');
  await client.click('#record-mood');
  await client.click('#write-mood');
  const diary = '浮窗来回切换期间保留的合成草稿';
  await until('mood editor appears at its existing editor size', () => visible(client, '#float-mood-body'));
  await fill(client, '#float-mood-body', diary);
  await client.click('#back-to-timer');
  await until('return from mood flushes the shared draft', async () =>
    (await route(workbench, '/api/mood/list', {})).drafts.new?.body === diary);
  await openTasks();
  await until('task panel uses the normal expanded size after leaving the mood editor', async () =>
    (await dimensions(client)).height === expandedSize.height);
  assert.deepEqual(await dimensions(client), expandedSize);
  await leaveTasks();
  await client.click('#record-mood');
  await client.click('#write-mood');
  await until('mood draft opens again without losing its text', () => client.evaluate(`
    document.querySelector('#float-mood-body').value === ${JSON.stringify(diary)}
  `));
  await client.click('#back-to-timer');
  await openTasks();
  const running = await snapshot(client);
  assert(running.running && running.remaining < started.remaining && running.seq === started.seq);
  await client.click('[data-action=toggle]');
  await until('header pauses while tasks are open', async () => {
    const pending = await snapshot(client);
    return !pending.running && (await text(client, '[data-action=toggle]')) === pending.button;
  });
  await client.click('#expand');
  await until('collapsed size returns while closing tasks', async () => !await visible(client, '#float-tasks') &&
    (await dimensions(client)).height === collapsedSize.height);
  assert.deepEqual(await dimensions(client), collapsedSize);
  await client.click('#expand');
  await until('expansion returns to existing timer controls', () => visible(client, '#exit'));
  await client.click('#exit').catch(error => assert.match(error.message, /target closed/));
  await processExited(floating.child);
  record('Long lists scroll inside the unchanged float; returning restores focus, the countdown continues, and the shared diary draft survives switching.',
    { scroll });

  const reopened = await launchFloat();
  await reopened.client.click('#expand');
  await until('restored float has task controls', () => visible(reopened.client, '#today-tasks'));
  await reopened.client.click('#today-tasks');
  const reopenedPalette = await until('the restarted float renders all four quadrants', async () => {
    const current = await floatPalette(reopened.client);
    return Object.keys(current).length === 4 && current;
  });
  assert.deepEqual(reopenedPalette, palette);
  assert.deepEqual((await floatPlan(reopened.client)).items.map(item => [item.id, item.quadrant]), savedPriorities);
  record('The four row colors match the workbench badges and preserve the same priority assignments after restart.', { palette });
  await reopened.client.click('#task-back');
  await until('return restores the timer controls after restart', () => visible(reopened.client, '#exit'));
  await reopened.client.click('#exit').catch(error => assert.match(error.message, /target closed/));
  await processExited(reopened.child);
}

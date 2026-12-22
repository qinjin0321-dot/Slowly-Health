(function () {
  'use strict';

  const QUADRANTS = {
    'important-urgent': '重要且紧急',
    neither: '不重要也不紧急',
    important: '重要但不紧急',
    urgent: '紧急但不重要',
  };

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function button(text, action, id) {
    const node = el('button', text);
    node.type = 'button';
    if (id) node.id = id;
    node.onclick = action;
    return node;
  }

  function label(text, field) {
    const node = el('label', null, 'plan-field');
    node.append(el('span', text), field);
    return node;
  }

  function input(type, id) {
    const node = el('input');
    node.type = type;
    node.id = id;
    return node;
  }

  function choices(values) {
    const node = el('select');
    node.replaceChildren(...Object.entries(values).map(([value, name]) => new Option(name, value)));
    return node;
  }

  function dateOffset(day, amount) {
    const date = new Date(day + 'T12:00:00');
    date.setDate(date.getDate() + amount);
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
  }

  function badge(quadrant) {
    const node = el('span', QUADRANTS[quadrant], 'plan-priority');
    node.dataset.quadrant = quadrant;
    return node;
  }

  function feedback(id) {
    const node = el('p', '', 'plan-feedback');
    node.id = id;
    node.setAttribute('role', 'status');
    return node;
  }

  function showFeedback(node, text, error = false) {
    node.dataset.error = String(error);
    node.textContent = text;
  }

  function dialog(id) {
    const node = el('dialog', null, 'plan-dialog');
    node.id = id;
    node.setAttribute('aria-labelledby', id + '-heading');
    document.body.append(node);
    return node;
  }

  function startDialog(node, title) {
    const header = el('div', null, 'plan-bar plan-between');
    const heading = el('h2', title);
    heading.id = node.id + '-heading';
    const close = button('关闭', () => node.close());
    close.setAttribute('aria-label', '关闭' + title);
    header.append(heading, close);
    node.replaceChildren(header);
  }

  function submitButton(title, id) {
    const save = el('button', title, 'primary');
    save.type = 'submit';
    save.id = id;
    return save;
  }

  window.installDailyPlan = function ({request, selectedDate, today, setDate}) {
    const host = document.getElementById('daily-plan');
    const heading = el('h2', '今日日程');
    const dateButton = button('', openHistory, 'daily-plan-history');
    const add = button('＋ 新增', () => openEditor(), 'daily-plan-add');
    add.className = 'primary';
    const titleBar = el('div', null, 'plan-bar plan-between');
    const primary = el('div', null, 'plan-bar');
    primary.append(dateButton, add);
    titleBar.append(heading, primary);

    const count = el('span', '', 'plan-muted');
    count.id = 'daily-plan-count';
    const filter = choices({all: '全部优先级', ...QUADRANTS});
    filter.id = 'daily-plan-filter';
    filter.setAttribute('aria-label', '按优先级筛选');
    filter.onchange = render;
    const toggleDone = button('', () => {
      completedVisible = !completedVisible;
      render();
    }, 'daily-plan-toggle-done');
    toggleDone.setAttribute('aria-controls', 'daily-plan-completed');
    const actions = el('div', null, 'plan-bar');
    actions.append(filter, toggleDone);
    const toolbar = el('div', null, 'plan-bar plan-between plan-toolbar');
    toolbar.append(count, actions);

    const pending = el('ul', null, 'plan-list');
    pending.id = 'daily-plan-pending';
    const completed = el('ul', null, 'plan-list plan-completed');
    completed.id = 'daily-plan-completed';
    const placeholder = el('p', '', 'plan-empty plan-muted');
    const status = feedback('daily-plan-status');
    const undo = button('撤销完成', undoCompletion, 'daily-plan-undo');
    undo.hidden = true;
    const statusLine = el('div', null, 'plan-bar plan-feedback-line');
    statusLine.append(status, undo);
    const reminder = feedback('daily-plan-reminder-status');
    const settingsButton = button('计划时段', openSettings, 'daily-plan-settings');
    const archiveButton = button('就医待办归档', openArchive, 'daily-plan-archive');
    const footer = el('div', null, 'plan-bar plan-footer');
    footer.append(settingsButton, archiveButton);

    const editor = dialog('daily-plan-editor');
    const itemMenu = dialog('daily-plan-item-menu');
    const history = dialog('daily-plan-history-dialog');
    const archive = dialog('daily-plan-archive-dialog');
    const settingsDialog = dialog('daily-plan-settings-dialog');
    let data;
    let lastGlobalDate = selectedDate();
    let viewDate = lastGlobalDate || today();
    let completedVisible = false;
    let lastCompleted;
    let rendered;

    function chooseDate(day) {
      if (day !== viewDate) {
        viewDate = day;
        lastCompleted = undefined;
        showFeedback(status, '');
      }
      if (day <= today() && day !== selectedDate()) {
        lastGlobalDate = day;
        setDate(day);
      }
      refresh();
    }

    function refresh(dateOverride) {
      const appDate = selectedDate();
      if (dateOverride || appDate !== lastGlobalDate) {
        const next = dateOverride || appDate;
        lastGlobalDate = appDate;
        if (next && next !== viewDate) {
          viewDate = next;
          lastCompleted = undefined;
          showFeedback(status, '');
        }
      }
      dateButton.textContent = (viewDate === today() ? '今天' : viewDate) + ' · 历史 ▾';
      heading.textContent = viewDate === today() ? '今日日程' : '日程安排';
      dateButton.setAttribute('aria-label', '日期与历史，当前 ' + viewDate);
      try {
        data = request('list', {date: viewDate});
        render();
      } catch (error) {
        data = undefined;
        render();
        showFeedback(status, error.message || '暂时无法读取日程。', true);
      }
    }

    function write(action, payload, node = status) {
      try {
        return request(action, payload);
      } catch (error) {
        showFeedback(node, error.message || '操作失败，请重试。', true);
        return null;
      }
    }

    function renderItem(item) {
      const row = el('li', null, 'plan-item');
      row.dataset.planId = item.id;
      row.dataset.quadrant = item.quadrant;
      row.dataset.done = String(item.done);
      const task = el('label', null, 'plan-task');
      const check = input('checkbox', 'daily-plan-check-' + item.id);
      check.checked = item.done;
      check.setAttribute('aria-label', (item.done ? '取消完成' : '完成') + '「' + item.title + '」');
      check.onchange = () => {
        check.checked = item.done;
        changeCompletion(item, !item.done);
      };
      const title = el('span', item.title, 'plan-title');
      task.append(check, title);
      const meta = el('div', null, 'plan-bar plan-item-meta');
      if (item.time) {
        const clock = el('time', item.time, 'plan-item-time');
        clock.dateTime = item.time;
        meta.append(clock);
      }
      meta.append(badge(item.quadrant));
      const menu = button('更多', () => openItemMenu(item.id));
      menu.dataset.planAction = 'more';
      menu.setAttribute('aria-label', '「' + item.title + '」的更多操作');
      menu.setAttribute('aria-haspopup', 'dialog');
      row.append(task, meta, menu);
      if (item.notes) {
        const note = el('small', item.notes, 'plan-note plan-muted');
        note.title = item.notes;
        row.append(note);
      }
      return row;
    }

    function render() {
      const items = data?.items ?? [];
      const focusId = document.activeElement?.closest('[data-plan-id]')?.dataset.planId;
      const focusAction = document.activeElement?.dataset.planAction;
      const filtered = items.filter(item => filter.value === 'all' || item.quadrant === filter.value);
      const active = filtered.filter(item => !item.done);
      const done = filtered.filter(item => item.done);
      count.textContent = '已完成 ' + (data?.stats?.done ?? 0) + ' / ' + items.length;
      toggleDone.hidden = !done.length;
      toggleDone.textContent = (completedVisible ? '收起已完成' : '显示已完成') + '（' + done.length + '）';
      toggleDone.setAttribute('aria-expanded', String(completedVisible));
      undo.hidden = !lastCompleted || lastCompleted.date !== viewDate;
      const settings = data?.settings;
      settingsButton.disabled = !settings;
      settingsButton.textContent = settings?.enabled ? '计划提醒 ' + settings.start + '–' + settings.end : '计划时段';
      const state = JSON.stringify([viewDate, data?.revision, filter.value, completedVisible]);
      if (state === rendered) return;
      rendered = state;
      pending.replaceChildren(...active.map(renderItem));
      completed.replaceChildren(...(completedVisible ? done.map(renderItem) : []));
      completed.hidden = !completedVisible || !done.length;
      placeholder.hidden = active.length > 0 || (completedVisible && done.length > 0) || !data;
      placeholder.textContent = filtered.length ? '没有未完成待办。' : items.length ? '当前优先级没有待办。' : '这天还没有计划。';
      if (focusId) {
        const next = [...host.querySelectorAll('[data-plan-id]')].find(node => node.dataset.planId === focusId);
        (next?.querySelector(focusAction === 'more' ? '[data-plan-action=more]' : 'input') || (undo.hidden ? add : undo)).focus();
      }
    }

    function changeCompletion(item, done) {
      const result = write('complete', {id: item.id, version: item.version, done});
      if (!result) return;
      lastCompleted = done ? result.item : undefined;
      showFeedback(status, done ? '已完成待办。' : '已恢复为未完成。');
      refresh();
    }

    function undoCompletion() {
      if (!lastCompleted) return;
      changeCompletion(lastCompleted, false);
      if (undo.hidden) add.focus();
    }

    function openEditor(item) {
      startDialog(editor, item ? '编辑待办' : '新增待办');
      const form = el('form', null, 'plan-form');
      const title = input('text', 'daily-plan-title');
      title.required = true;
      title.maxLength = 100;
      title.value = item?.title || '';
      const time = input('time', 'daily-plan-time');
      time.value = item?.time || '';
      const date = input('date', 'daily-plan-date');
      date.required = true;
      date.value = item?.date || viewDate;
      const when = el('div', null, 'plan-grid');
      when.append(label('计划日期', date), label('时间（选填）', time));
      const priorities = el('fieldset', null, 'plan-choices');
      priorities.append(el('legend', '优先级'));
      for (const quadrant of Object.keys(QUADRANTS)) {
        const control = input('radio', 'daily-plan-quadrant-' + quadrant);
        control.name = 'plan-quadrant';
        control.value = quadrant;
        control.checked = (item?.quadrant || 'neither') === quadrant;
        const option = el('label', null, 'plan-choice');
        option.append(control, badge(quadrant));
        priorities.append(option);
      }
      const notes = el('textarea');
      notes.id = 'daily-plan-notes';
      notes.rows = 2;
      notes.value = item?.notes || '';
      notes.maxLength = 1000;
      const formStatus = feedback('daily-plan-editor-status');
      const buttons = el('div', null, 'plan-bar');
      buttons.append(submitButton('保存待办', 'daily-plan-save'), button('取消', () => editor.close()));
      form.append(label('待办名称', title), when, priorities, label('备注（选填）', notes), buttons, formStatus);
      form.onsubmit = event => {
        event.preventDefault();
        if (!title.value.trim()) {
          showFeedback(formStatus, '请输入待办名称。', true);
          title.focus();
          return;
        }
        const payload = {title: title.value.trim(), date: date.value, time: time.value || null,
          notes: notes.value.trim(), quadrant: form.elements['plan-quadrant'].value};
        if (item) Object.assign(payload, {id: item.id, version: item.version});
        if (!write('save', payload, formStatus)) return;
        editor.close();
        chooseDate(date.value);
        showFeedback(status, '已保存待办。');
      };
      editor.append(form);
      editor.showModal();
      title.focus();
      if (item) title.select();
    }

    function itemPosition(item) {
      const peers = data.items.filter(row => row.quadrant === item.quadrant && row.done === item.done);
      const index = peers.findIndex(row => row.id === item.id);
      return {peers, index};
    }

    function openItemMenu(id) {
      const item = data?.items.find(row => row.id === id);
      if (!item) return;
      startDialog(itemMenu, '待办操作');
      const buttons = el('div', null, 'plan-bar');
      const menuStatus = feedback('daily-plan-menu-status');
      const {peers, index} = itemPosition(item);
      const edit = button('编辑', () => { itemMenu.close(); openEditor(item); }, 'daily-plan-edit');
      const shift = button('移到次日', () => {
        if (!write('move-next', {id, version: item.version}, menuStatus)) return;
        itemMenu.close();
        refresh();
        showFeedback(status, '已移到 ' + dateOffset(item.date, 1) + '。');
      }, 'daily-plan-shift');
      shift.disabled = item.done;
      const order = delta => {
        const ids = peers.map(row => row.id);
        [ids[index], ids[index + delta]] = [ids[index + delta], ids[index]];
        if (!write('reorder', {date: item.date, quadrant: item.quadrant, ids, revision: data.revision}, menuStatus)) return;
        refresh();
        openItemMenu(id);
        const next = itemMenu.querySelector(delta === -1 ? '#daily-plan-up' : '#daily-plan-down');
        if (next && !next.disabled) next.focus();
        showFeedback(itemMenu.querySelector('.plan-feedback'), '已更新顺序。');
      };
      const up = button('上移', () => order(-1), 'daily-plan-up');
      up.disabled = index <= 0;
      const down = button('下移', () => order(1), 'daily-plan-down');
      down.disabled = index >= peers.length - 1;
      const remove = button('删除', () => {
        const confirm = el('div', null, 'plan-bar');
        const removeConfirmed = button('确认删除', () => {
          if (!write('delete', {id, version: item.version}, menuStatus)) return;
          if (lastCompleted?.id === id) lastCompleted = undefined;
          itemMenu.close();
          refresh();
          showFeedback(status, '已删除待办。');
        }, 'daily-plan-delete-confirm');
        removeConfirmed.className = 'plan-danger';
        confirm.append(el('span', '删除「' + item.title + '」？'), removeConfirmed,
          button('取消', () => openItemMenu(id)));
        buttons.replaceChildren(confirm);
        removeConfirmed.focus();
      }, 'daily-plan-delete');
      remove.className = 'plan-danger';
      buttons.append(edit, up, down, shift, remove);
      itemMenu.append(el('p', item.title, 'plan-dialog-item'), buttons, menuStatus);
      if (!itemMenu.open) itemMenu.showModal();
    }

    function openHistory() {
      startDialog(history, '日期与历史');
      const form = el('form', null, 'plan-bar');
      const date = input('date', 'daily-plan-history-date');
      date.value = viewDate;
      date.required = true;
      form.append(label('查看计划日期', date), submitButton('打开日期', 'daily-plan-history-open'));
      form.onsubmit = event => {
        event.preventDefault();
        history.close();
        chooseDate(date.value);
      };
      const quick = el('div', null, 'plan-bar');
      const open = day => { history.close(); chooseDate(day); };
      quick.append(button('今天', () => open(today()), 'daily-plan-jump-today'),
        button('明天', () => open(dateOffset(today(), 1)), 'daily-plan-jump-tomorrow'));
      const list = el('div', null, 'plan-history-list');
      try {
        const end = today();
        const result = request('list', {from: dateOffset(end, -29), to: end});
        const days = new Map();
        for (const item of result.items) {
          const info = days.get(item.date) || {done: 0, total: 0};
          info.total++;
          if (item.done) info.done++;
          days.set(item.date, info);
        }
        const entries = [...days.entries()].sort(([a], [b]) => b.localeCompare(a));
        list.append(el('h3', '近 30 天有计划的日期'));
        if (!entries.length) list.append(el('p', '近 30 天没有计划。', 'plan-muted'));
        entries.forEach(([day, info]) => {
          const row = el('div', null, 'plan-bar plan-between');
          row.append(el('span', day), el('span', '完成 ' + info.done + ' / ' + info.total, 'plan-muted'),
            button('查看', () => open(day)));
          list.append(row);
        });
      } catch (error) {
        list.append(el('p', error.message || '暂时无法读取日期历史。', 'plan-muted'));
      }
      history.append(form, quick, list);
      history.showModal();
      date.focus();
    }

    function openArchive() {
      if (archive.open) return;
      startDialog(archive, '就医待办归档');
      const targets = el('div', null, 'plan-bar');
      const date = input('date', 'daily-plan-archive-date');
      date.value = viewDate;
      date.required = true;
      const quadrant = choices(QUADRANTS);
      quadrant.id = 'daily-plan-archive-priority';
      quadrant.value = 'neither';
      targets.append(label('转入日期', date), label('优先级', quadrant), button('选今天', () => {
        date.value = today();
        loadArchive();
      }));
      const rows = el('ul', null, 'plan-archive-items');
      const archiveStatus = feedback('daily-plan-archive-status');
      function loadArchive() {
        rows.replaceChildren();
        if (!date.value || !date.checkValidity()) {
          showFeedback(archiveStatus, '请选择有效的转入日期。', true);
          return;
        }
        try {
          const result = request('archive', {date: date.value});
          for (const item of result.items) {
            const row = el('li', null, 'plan-archive-row');
            row.dataset.careId = item.id;
            const description = el('div');
            description.append(el('strong', item.title));
            if (item.details) description.append(el('p', item.details, 'plan-muted'));
            const marks = [item.preset ? '旧预设' : '旧自定义', item.done ? '已完成' : '未完成'];
            if (item.hidden) marks.push('旧列表中已隐藏或归档');
            description.append(el('small', marks.join(' · '), 'plan-muted'));
            const transfer = button(item.imported ? '已转入' : '转入', () => {
              const response = write('import-care', {id: item.id, date: date.value, quadrant: quadrant.value}, archiveStatus);
              if (!response) return;
              showFeedback(archiveStatus, response.imported ? '已转入 ' + date.value + ' 的计划。' : '该待办已转入过这一天。');
              loadArchive();
              transferFocus(item.id);
              if (date.value === viewDate) refresh();
            });
            transfer.dataset.planAction = 'transfer';
            transfer.disabled = item.imported;
            transfer.setAttribute('aria-label', transfer.textContent + '「' + item.title + '」');
            row.append(description, transfer);
            rows.append(row);
          }
          if (!result.items.length) rows.append(el('li', '未找到原有就医待办。', 'plan-muted'));
        } catch (error) {
          showFeedback(archiveStatus, error.message || '暂时无法读取归档。', true);
        }
      }
      function transferFocus(id) {
        const buttons = [...rows.querySelectorAll('[data-plan-action=transfer]')];
        const next = buttons.find(button => !button.disabled && button.closest('li').dataset.careId !== id);
        (next || date).focus();
      }
      date.onchange = () => { showFeedback(archiveStatus, ''); loadArchive(); };
      archive.append(targets, rows, archiveStatus);
      loadArchive();
      archive.showModal();
      date.focus();
    }

    function openSettings() {
      const current = data?.settings;
      if (!current) return;
      startDialog(settingsDialog, '计划时段');
      const form = el('form', null, 'plan-form');
      const start = input('time', 'daily-plan-start');
      const end = input('time', 'daily-plan-end');
      start.value = current.start;
      end.value = current.end;
      start.required = end.required = true;
      const reminderEnabled = input('checkbox', 'daily-plan-reminder-toggle');
      reminderEnabled.checked = current.enabled;
      const fields = el('div', null, 'plan-grid');
      fields.append(label('开始', start), label('结束', end));
      const reminderLabel = el('label', null, 'plan-bar');
      reminderLabel.append(reminderEnabled, '在这段时间提醒我安排今日日程');
      const formStatus = feedback('daily-plan-settings-status');
      form.append(fields, reminderLabel, submitButton('保存时段', 'daily-plan-settings-save'), formStatus);
      form.onsubmit = event => {
        event.preventDefault();
        if (!write('settings', {enabled: reminderEnabled.checked, start: start.value, end: end.value,
          version: current.version}, formStatus)) return;
        settingsDialog.close();
        refresh();
        showFeedback(status, '已保存计划时段。');
      };
      settingsDialog.append(form);
      settingsDialog.showModal();
    }

    function showReminder(message) {
      showFeedback(reminder, message || '');
    }

    host.classList.add('card', 'plan-shell');
    host.setAttribute('aria-label', '日程安排');
    host.replaceChildren(titleBar, toolbar, pending, completed, placeholder, statusLine, reminder, footer);
    host.hidden = false;
    refresh();
    return {refresh, openArchive, showReminder};
  };
}());

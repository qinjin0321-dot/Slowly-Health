(function () {
  'use strict';

  const TYPES = {
    score: '评分', number: '数值', duration: '时长', time: '时间',
    count: '次数', option: '选项', check: '完成', text: '文本',
  };
  const NUMERIC = new Set(['score', 'number', 'duration', 'count']);
  const DIRECTIONS = {
    neutral: '中性刻度', 'higher-better': '越高越好', 'higher-worse': '越高越不适',
  };
  const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
  const DAY_ORDER = [1, 2, 3, 4, 5, 6, 0];

  function el(tag, label, className) {
    const element = document.createElement(tag);
    if (label != null) element.textContent = label;
    if (className) element.className = className;
    return element;
  }

  function button(label, handler, title = '') {
    const element = el('button', label);
    element.type = 'button';
    if (title) {
      element.title = title;
      element.setAttribute('aria-label', title);
    }
    element.onclick = handler;
    return element;
  }

  function formatFrom(indicator, reading) {
    return indicator?.formats?.[String(reading?.formatVersion)] || indicator;
  }

  function formatValue(indicator, reading) {
    if (!reading) return '';
    const {value} = reading;
    const format = formatFrom(indicator, reading);
    if (format?.type === 'option') return format.options?.find(option => option.id === value)?.label || String(value);
    if (typeof value === 'boolean') return value ? '是' : '否';
    return format?.unit && NUMERIC.has(format.type) ? String(value) + ' ' + format.unit : String(value);
  }

  function selection(control, choices) {
    control.replaceChildren(...Object.entries(choices).map(([value, name]) => new Option(name, value)));
  }

  function status(element, message = '', error = false) {
    element.dataset.error = String(error);
    element.textContent = message;
  }

  function frequencyLabel(frequency) {
    const {mode, days = []} = frequency;
    if (mode === 'daily') return '每日';
    if (mode === 'anytime') return '随时记录';
    if (mode === 'weekly') return '每' + WEEKDAYS[days[0] ?? 1];
    return DAY_ORDER.filter(day => days.includes(day)).map(day => WEEKDAYS[day]).join('、');
  }

  function isScheduled(indicator, day) {
    const {mode, days = []} = indicator.frequency;
    if (mode === 'daily' || mode === 'anytime') return true;
    const weekday = new Date(day + 'T12:00:00').getDay();
    return mode === 'weekly' ? weekday === (days[0] ?? 1) : days.includes(weekday);
  }

  function fieldValue(input, type) {
    if (input.value === '') return undefined;
    if (NUMERIC.has(type)) return input.valueAsNumber;
    if (type === 'check') return input.value === 'yes';
    return input.value;
  }

  function fieldInput(format) {
    if (format.type === 'option') {
      const control = el('select');
      control.append(new Option('未记录', ''), ...format.options.map(row => new Option(row.label, row.id)));
      return control;
    }
    if (format.type === 'check') {
      const control = el('select');
      control.append(new Option('未记录', ''), new Option('是', 'yes'), new Option('否', 'no'));
      return control;
    }
    if (format.type === 'text') {
      const control = el('textarea');
      control.rows = 2;
      control.maxLength = 1200;
      return control;
    }
    const input = el('input');
    input.type = format.type === 'time' ? 'time' : 'number';
    if (input.type === 'number') {
      if (format.min != null) input.min = format.min;
      else if (format.type === 'count' || format.type === 'duration') input.min = '0';
      if (format.max != null) input.max = format.max;
      input.step = String(10 ** -(format.precision || 0));
      // Enforce decimal precision without anchoring step increments to a fractional lower bound.
      if (format.min != null && Math.abs(Number(input.min) / Number(input.step) - Math.round(Number(input.min) / Number(input.step))) > 1e-8) input.step = 'any';
    }
    return input;
  }

  function setInputValue(input, value) {
    input.value = typeof value === 'boolean' ? (value ? 'yes' : 'no') : (value ?? '');
  }

  window.installHealthWorkbench = function ({request, selectedDate, setDate, today, showPage, clearLegacyRecord}) {
    const byId = id => document.getElementById(id);
    const root = byId('health-workbench');
    const tabs = [...root.querySelectorAll('[data-health-view]')];
    const legacyBody = byId('health-legacy-body');
    const dailyManage = byId('health-daily-fields-manage');
    const recordForm = byId('health-record-form');
    const recordStatus = byId('health-record-status');
    const recordDate = byId('health-record-date');
    const recordTime = byId('health-record-time');
    const recordNote = byId('health-record-note');
    const valueFields = byId('health-value-fields');
    const legacyToggle = byId('health-legacy-toggle');
    const showAll = byId('health-record-all');
    const definitionStatus = byId('health-definitions-status');
    const indicatorDialog = byId('health-indicator-dialog');
    const indicatorForm = byId('health-indicator-form');
    const indicatorStatus = byId('health-indicator-status');
    const indicatorType = byId('health-indicator-type');
    const indicatorFrequency = byId('health-indicator-frequency');
    const weekdayList = byId('health-indicator-weekdays');
    let currentView = 'record';
    let legacyOpen = true;
    let activeData;
    let editedIndicator;
    let editedRecord;
    let fieldNodes = new Map();
    let formDate;
    let recordViewDate;
    let definitionKey;
    let pendingReadings = new Map();
    let recordReturnView;
    let historyNotice;

    function getData() {
      const date = selectedDate();
      activeData = request('list', {from: date, to: date});
      return activeData;
    }

    function refresh() {
      if (currentView === 'trends' || currentView === 'review') {
        window.healthReports?.render(currentView, context);
        return;
      }
      try {
        getData();
        if (currentView === 'definitions') renderDefinitions();
        else renderRecord();
      } catch (error) {
        status(currentView === 'record' ? recordStatus : definitionStatus, error.message, true);
      }
    }

    function applyLegacyVisibility() {
      legacyBody.hidden = currentView !== 'record' || !legacyOpen;
      legacyToggle.setAttribute('aria-expanded', String(legacyOpen));
      legacyToggle.textContent = legacyOpen ? '切换到按时间记录' : '切换到按日身体记录';
      if (!activeData) return;
      const hiddenFields = new Set(activeData.indicators
        .filter(indicator => indicator.legacy && indicator.showInDaily === false)
        .map(indicator => indicator.id.slice('legacy:'.length)));
      for (const field of legacyBody.querySelectorAll('[data-daily-field]')) {
        field.hidden = hiddenFields.has(field.dataset.dailyField);
      }
      for (const heading of ['score-heading', 'diary-details-heading']) {
        const section = byId(heading).closest('section');
        section.hidden = !section.querySelector('[data-daily-field]:not([hidden])');
      }
    }

    function open(view, options = {}) {
      if (!tabs.some(tab => tab.dataset.healthView === view)) return;
      currentView = view;
      tabs.forEach(tab => {
        const active = tab.dataset.healthView === view;
        tab.setAttribute('aria-selected', String(active));
        tab.tabIndex = active ? 0 : -1;
        byId(tab.getAttribute('aria-controls')).hidden = !active;
      });
      if (Object.prototype.hasOwnProperty.call(options, 'legacy')) legacyOpen = options.legacy;
      applyLegacyVisibility();
      refresh();
    }

    function editRecord(record) {
      if (!record?.id) return;
      if (record.source === 'legacy') {
        startRecord(record.date, true);
        return;
      }
      if (editedRecord?.id !== record.id) {
        if (isDirtyRecord() && !window.confirm('当前记录尚未保存。要改为编辑所选记录吗？')) return;
        editedRecord = record;
        resetRecordForm(record);
      }
      recordReturnView = currentView === 'record' ? recordReturnView : currentView;
      showPage();
      open('record', {legacy: false});
      recordDate.focus();
    }

    function startRecord(date, legacy) {
      if (!legacy) {
        if (isDirtyRecord() && !window.confirm('当前记录尚未保存。要补记另一条记录吗？')) return;
        recordReturnView = currentView;
        editedRecord = undefined;
      }
      if (date !== selectedDate()) setDate(date);
      if (!legacy) resetRecordForm();
      showPage();
      open('record', {legacy});
      if (legacy) legacyBody.scrollIntoView({block: 'nearest'});
      else recordTime.focus();
    }

    function newTimeFor(date) {
      if (date !== today()) return '';
      const now = new Date();
      return String(now.getHours()).padStart(2, '0') + ':' + String(now.getMinutes()).padStart(2, '0');
    }

    function stashFields() {
      for (const [id, field] of fieldNodes) {
        if (!field.stale) pendingReadings.set(id, {value: field.input.value, formatVersion: field.formatVersion});
      }
    }

    function isDirtyRecord() {
      if (recordNote.value !== (editedRecord?.note || '')) return true;
      if (editedRecord && formDate + 'T' + recordTime.value !== editedRecord.recordedAt) return true;
      for (const [id, {input, spec}] of fieldNodes) {
        if (fieldValue(input, spec.type) !== editedRecord?.values[id]?.value) return true;
      }
      return false;
    }

    function resetRecordForm(record) {
      recordViewDate = selectedDate();
      formDate = record?.date || record?.recordedAt?.slice(0, 10) || selectedDate();
      recordDate.value = formDate;
      recordDate.max = today();
      recordTime.value = record?.recordedAt?.slice(11, 16) ?? newTimeFor(formDate);
      recordNote.value = record?.note || '';
      fieldNodes.clear();
      pendingReadings = new Map();
      definitionKey = undefined;
      if (record) {
        for (const [id, {value, formatVersion}] of Object.entries(record.values)) {
          pendingReadings.set(id, {value, formatVersion});
        }
      }
    }

    function appendValueField(indicator, fields) {
      const original = editedRecord?.values[indicator.id];
      const formatVersion = original?.formatVersion ?? indicator.formatVersion;
      const spec = formatFrom(indicator, original);
      const input = fieldInput(spec);
      input.dataset.indicatorId = indicator.id;
      const label = el('label', null, 'health-value-field');
      const name = indicator.legacy ? indicator.name + '（额外测量）' : indicator.name;
      const enabled = indicator.enabled ? '' : ' · 已停用';
      label.append(el('span', name + enabled));
      if (spec.unit && NUMERIC.has(spec.type)) label.append(el('span', spec.unit, 'health-muted'));
      label.append(input);
      const pending = pendingReadings.get(indicator.id);
      let stale = false;
      if (pending?.formatVersion === formatVersion) setInputValue(input, pending.value);
      else if (pending && pending.value !== '') {
        setInputValue(input, pending.value);
        stale = true;
        const warning = el('span', '规格已修改，请核对后重新填写。', 'health-muted');
        label.append(warning);
        input.oninput = () => {
          fieldNodes.get(indicator.id).stale = false;
          warning.remove();
        };
      }
      fields.append(label);
      fieldNodes.set(indicator.id, {input, spec, formatVersion, stale});
    }

    function buildRecordFields(indicators) {
      stashFields();
      fieldNodes.clear();
      const groups = new Map();
      for (const indicator of indicators) {
        const group = indicator.group || '未分组';
        if (!groups.has(group)) groups.set(group, []);
        groups.get(group).push(indicator);
      }
      const contents = [...groups].map(([name, indicatorsInGroup]) => {
        const group = el('fieldset', null, 'health-value-group');
        const fields = el('div', null, 'health-grid');
        group.append(el('legend', name), fields);
        for (const indicator of indicatorsInGroup) appendValueField(indicator, fields);
        return group;
      });
      valueFields.replaceChildren(...contents);
    }

    function renderRecord() {
      if (!formDate || (!editedRecord && recordViewDate !== selectedDate() && !isDirtyRecord())) resetRecordForm();
      stashFields();
      const all = activeData.indicators;
      const allEnabled = all.filter(indicator => indicator.enabled);
      const showEvery = showAll.getAttribute('aria-pressed') === 'true';
      const base = all.filter(indicator => {
        const pending = pendingReadings.get(indicator.id)?.value;
        return editedRecord?.values[indicator.id] ||
          (indicator.enabled && (showEvery || isScheduled(indicator, formDate) || (pending != null && pending !== '')));
      });
      const indicators = [...base.filter(indicator => indicator.favorite), ...base.filter(indicator => !indicator.favorite)];
      applyLegacyVisibility();
      showAll.hidden = legacyOpen || !allEnabled.length;
      recordForm.hidden = legacyOpen || (indicators.length === 0 && !editedRecord);
      byId('health-record-empty').hidden = legacyOpen || !recordForm.hidden;
      byId('health-record-empty-text').textContent = allEnabled.length
        ? '这天没有安排需填写的指标。' : '启用想记录的指标后，可按日期和时间保存多次记录。';
      byId('health-record-cancel').hidden = !editedRecord && !recordReturnView;
      byId('health-record-heading').textContent = legacyOpen ? '健康记录' : editedRecord ? '编辑健康记录' : '按时间记录';
      byId('health-record-save').textContent = editedRecord ? '保存修改' : '保存记录';
      const fingerprint = JSON.stringify([indicators.map(row => [row.id, row.version]), editedRecord?.id, formDate]);
      if (fingerprint !== definitionKey) {
        buildRecordFields(indicators);
        definitionKey = fingerprint;
      }
    }

    function renderHistory(host, records, indicators) {
      const feedback = el('p', null, 'health-status');
      feedback.setAttribute('role', 'status');
      if (historyNotice?.date === selectedDate()) status(feedback, historyNotice.text);
      historyNotice = undefined;
      const definitions = new Map(indicators.map(indicator => [indicator.id, indicator]));
      const rows = records.map(record => {
        const row = el('div', null, 'health-list-row health-observation');
        row.dataset.healthRecordId = record.id;
        const details = el('div');
        const time = record.source === 'legacy' ? '按日身体记录' : record.recordedAt.slice(11, 16);
        details.append(el('strong', time));
        const values = Object.entries(record.values).map(([key, reading]) => {
          const indicator = definitions.get(key);
          const extra = record.source !== 'legacy' && indicator?.legacy ? '（额外测量）' : '';
          return (indicator?.name || key) + extra + ' ' + formatValue(indicator, reading);
        });
        if (values.length) details.append(el('p', values.join(' · ')));
        if (record.note) details.append(el('p', record.note, 'health-muted health-remark'));
        const actions = el('div', null, 'health-row');
        actions.append(button('编辑', () => editRecord(record), '编辑 ' + time + ' 的健康记录'));
        actions.append(button('删除', () => deleteHistoryRecord(record, feedback), '删除 ' + time + ' 的健康记录'));
        row.append(details, actions);
        return row;
      });
      host.replaceChildren(...(rows.length ? rows : [el('p', '这天还没有健康记录。', 'health-muted')]), feedback);
    }

    function deleteHistoryRecord(record, feedback) {
      const legacy = record.source === 'legacy';
      const prompt = legacy ? '确定清除这天的按日身体记录？习惯打卡、休息和按时间记录会保留。' : '确定删除这条健康记录？';
      if (!window.confirm(prompt)) return;
      try {
        if (legacy) {
          if (!clearLegacyRecord(record)) throw new Error('未能清除按日身体记录，请刷新后重试。');
        } else {
          request('record-delete', {id: record.id, version: record.version});
          if (editedRecord?.id === record.id) {
            editedRecord = undefined;
            recordReturnView = undefined;
            resetRecordForm();
          }
        }
        historyNotice = {date: record.date, text: '已删除记录。'};
        refresh();
      } catch (error) {
        status(feedback, error.message, true);
      }
    }

    function saveRecord(event) {
      event.preventDefault();
      const values = {};
      for (const [id, {input, spec, formatVersion, stale}] of fieldNodes) {
        if (stale) {
          status(recordStatus, '规格已修改，请核对标记的指标再保存。', true);
          input.focus();
          return;
        }
        const value = fieldValue(input, spec.type);
        if (value !== undefined) values[id] = {value, formatVersion};
      }
      if (Object.keys(values).length === 0 && !recordNote.value.trim()) {
        status(recordStatus, '填写至少一个指标或备注再保存。', true);
        return;
      }
      try {
        const payload = {
          recordedAt: recordDate.value + 'T' + recordTime.value, note: recordNote.value, values,
        };
        if (editedRecord) Object.assign(payload, {id: editedRecord.id, version: editedRecord.version});
        request('record-save', payload);
        const savedDate = recordDate.value;
        editedRecord = undefined;
        if (savedDate !== selectedDate()) setDate(savedDate);
        resetRecordForm();
        const nextView = recordReturnView;
        recordReturnView = undefined;
        if (nextView) {
          if (nextView === 'trends') historyNotice = {date: savedDate, text: '已保存健康记录。'};
          open(nextView);
        } else {
          refresh();
          status(recordStatus, '已保存健康记录。');
        }
      } catch (error) {
        status(recordStatus, error.message, true);
      }
    }

    function renderDefinitions() {
      const {indicators, templates = []} = activeData;
      const custom = indicators.filter(indicator => !indicator.legacy);
      const groups = [...new Set(indicators.map(item => item.group).filter(Boolean))];
      byId('health-indicator-groups').replaceChildren(...groups.map(group => elOption(group)));
      const available = templates.filter(template =>
        !custom.some(item => item.templateId === template.id && item.enabled));
      byId('health-template-form').hidden = !available.length;
      const templateSelect = byId('health-template-select');
      const chosenTemplate = templateSelect.value;
      templateSelect.replaceChildren(new Option('选择模板', ''),
        ...available.map(template => new Option(template.name, template.id)));
      if (available.some(template => template.id === chosenTemplate)) templateSelect.value = chosenTemplate;
      const host = byId('health-indicators');
      const contents = [];
      if (custom.length) {
        const rows = el('div', null, 'health-indicator-list');
        rows.append(...custom.map((indicator, index) => definitionRow(indicator, index, custom)));
        contents.push(rows);
      } else contents.push(el('p', '新增指标或启用常用模板后，即可开始记录。', 'health-muted'));
      const legacy = indicators.filter(indicator => indicator.legacy);
      if (legacy.length) {
        const details = el('details', null, 'health-indicator-list');
        details.open = Boolean(host.querySelector('details')?.open);
        details.id = 'health-daily-indicators';
        details.append(el('summary', '原有身体指标'), el('p',
          '可选择按日表单显示哪些项目，也可以单独启用额外测量。隐藏字段后，历史仍可回顾。', 'health-muted'));
        details.append(...legacy.map(indicator => definitionRow(indicator)));
        contents.push(details);
      }
      host.replaceChildren(...contents);
    }

    function elOption(value) {
      const option = el('option');
      option.value = value;
      return option;
    }

    function definitionRow(indicator, index, custom) {
      const row = el('div', null, 'health-list-row health-row health-between');
      const label = el('div', null, 'health-indicator-description');
      label.append(el('strong', indicator.name));
      const details = [indicator.group || '未分组', TYPES[indicator.type], indicator.unit, frequencyLabel(indicator.frequency)];
      if (indicator.legacy) details.push(indicator.showInDaily === false ? '按日隐藏' : '按日显示');
      else if (!indicator.enabled) details.push('停用');
      if (indicator.favorite) details.push('常用');
      label.append(el('p', details.filter(Boolean).join(' · '), 'health-muted'));
      if (indicator.description) label.append(el('p', indicator.description, 'health-muted'));
      const actions = el('div', null, 'health-row');
      if (!indicator.legacy) {
        const up = button('↑', () => moveIndicator(custom, index, -1), '上移' + indicator.name);
        up.disabled = index === 0;
        const down = button('↓', () => moveIndicator(custom, index, 1), '下移' + indicator.name);
        down.disabled = index === custom.length - 1;
        actions.append(up, down, button('编辑', () => editIndicator(indicator), '编辑' + indicator.name));
      } else {
        const dailyShown = indicator.showInDaily !== false;
        const dailyAction = dailyShown ? '从按日表单隐藏' : '在按日表单显示';
        actions.append(button(dailyAction, () => changeIndicator(indicator, {showInDaily: !dailyShown}),
          dailyAction + indicator.name));
        actions.append(button(indicator.favorite ? '取消常用' : '设为常用', () =>
          changeIndicator(indicator, {favorite: !indicator.favorite}), indicator.name + (indicator.favorite ? '取消常用' : '设为常用')));
      }
      const extraAction = indicator.legacy ? (indicator.enabled ? '停用额外记录' : '启用额外记录') :
        (indicator.enabled ? '停用' : '启用');
      actions.append(button(extraAction, () => changeIndicator(indicator, {enabled: !indicator.enabled}),
        extraAction + indicator.name));
      row.append(label, actions);
      return row;
    }

    function definitionAction(action, payload, message) {
      try {
        request(action, payload);
        refresh();
        status(definitionStatus, message);
        return true;
      } catch (error) {
        status(definitionStatus, error.message, true);
        return false;
      }
    }

    function changeIndicator(indicator, updates) {
      definitionAction('indicator-save', {id: indicator.id, version: indicator.version, ...updates}, '已更新指标。');
    }

    function moveIndicator(items, index, delta) {
      const ids = items.map(item => item.id);
      [ids[index], ids[index + delta]] = [ids[index + delta], ids[index]];
      definitionAction('indicator-order', {ids, revision: activeData.revision}, '已保存顺序。');
    }

    function setWeekdays(selected) {
      const legend = weekdayList.querySelector('legend');
      const inputType = indicatorFrequency.value === 'weekly' ? 'radio' : 'checkbox';
      weekdayList.replaceChildren(legend, ...DAY_ORDER.map(day => {
        const label = el('label');
        const input = el('input');
        input.type = inputType;
        input.name = 'health-indicator-weekday';
        input.value = String(day);
        input.checked = selected.includes(day);
        label.append(input, document.createTextNode(WEEKDAYS[day]));
        return label;
      }));
      weekdayList.hidden = !['weekly', 'custom'].includes(indicatorFrequency.value);
    }

    function indicatorTypeChanged() {
      const type = indicatorType.value;
      byId('health-indicator-numbers').hidden = !NUMERIC.has(type);
      byId('health-indicator-direction-field').hidden = type !== 'score';
      byId('health-indicator-unit-field').hidden = !NUMERIC.has(type) && type !== 'time';
      byId('health-indicator-options-field').hidden = type !== 'option';
      byId('health-indicator-precision').disabled = type === 'count';
    }

    function editIndicator(indicator) {
      indicatorForm.reset();
      editedIndicator = indicator;
      byId('health-indicator-heading').textContent = indicator ? '编辑指标' : '新增指标';
      byId('health-indicator-name').value = indicator?.name || '';
      byId('health-indicator-group').value = indicator?.group || '';
      byId('health-indicator-unit').value = indicator?.unit || '';
      byId('health-indicator-min').value = indicator?.min ?? '';
      byId('health-indicator-max').value = indicator?.max ?? '';
      byId('health-indicator-precision').value = indicator?.precision ?? 0;
      byId('health-indicator-options').value = (indicator?.options || []).map(row => row.label).join('\n');
      byId('health-indicator-direction').value = indicator?.direction || 'neutral';
      byId('health-indicator-description').value = indicator?.description || '';
      byId('health-indicator-enabled').checked = indicator?.enabled ?? true;
      byId('health-indicator-favorite').checked = indicator?.favorite ?? false;
      byId('health-indicator-version-note').hidden = !indicator;
      indicatorType.value = indicator?.type || 'score';
      indicatorFrequency.value = indicator?.frequency.mode || 'anytime';
      setWeekdays(indicator?.frequency.days || [1]);
      indicatorTypeChanged();
      status(indicatorStatus);
      indicatorDialog.showModal();
      byId('health-indicator-name').focus();
    }

    function saveIndicator(event) {
      event.preventDefault();
      const entered = key => byId('health-indicator-' + key).value.trim();
      const number = key => entered(key) === '' ? null : Number(entered(key));
      const type = indicatorType.value;
      const frequency = indicatorFrequency.value;
      const days = weekdayList.hidden ? [] : [...weekdayList.querySelectorAll('input:checked')].map(input => Number(input.value));
      const payload = {
        name: entered('name'), group: entered('group'), description: entered('description'), type,
        unit: NUMERIC.has(type) || type === 'time' ? entered('unit') : '',
        min: NUMERIC.has(type) ? number('min') : null, max: NUMERIC.has(type) ? number('max') : null,
        precision: NUMERIC.has(type) && type !== 'count' ? (number('precision') ?? 0) : 0,
        direction: type === 'score' ? entered('direction') : 'neutral',
        options: type === 'option' ? entered('options').split(/\r?\n/).map(label => label.trim()).filter(Boolean) : [],
        frequency: {mode: frequency, days},
        enabled: byId('health-indicator-enabled').checked, favorite: byId('health-indicator-favorite').checked,
      };
      if (editedIndicator) Object.assign(payload, {id: editedIndicator.id, version: editedIndicator.version});
      try {
        request('indicator-save', payload);
        indicatorDialog.close();
        refresh();
        status(definitionStatus, '已保存指标。');
      } catch (error) {
        status(indicatorStatus, error.message, true);
      }
    }

    const context = {request, selectedDate, setDate, today, open, editRecord, startRecord, renderHistory, formatValue, refresh};
    tabs.forEach((tab, index) => {
      tab.onclick = () => open(tab.dataset.healthView, tab.dataset.healthView === 'record' ? {legacy: true} : {});
      tab.onkeydown = event => {
        const {key} = event;
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(key)) return;
        event.preventDefault();
        const next = key === 'Home' ? 0 : key === 'End' ? tabs.length - 1
          : (index + (key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
        const view = tabs[next].dataset.healthView;
        open(view, view === 'record' ? {legacy: true} : {});
        tabs[next].focus();
      };
    });
    selection(indicatorType, TYPES);
    selection(byId('health-indicator-direction'), DIRECTIONS);
    byId('health-indicator-name').maxLength = 60;
    byId('health-indicator-group').maxLength = 48;
    byId('health-indicator-description').maxLength = 300;
    byId('health-indicator-unit').maxLength = 24;
    byId('health-indicator-precision').max = 6;
    recordNote.maxLength = 2000;
    indicatorType.onchange = indicatorTypeChanged;
    indicatorFrequency.onchange = () => setWeekdays([1]);
    indicatorForm.onsubmit = saveIndicator;
    byId('health-indicator-add').onclick = () => editIndicator();
    byId('health-indicator-cancel').onclick = () => indicatorDialog.close();
    byId('health-template-form').onsubmit = event => {
      event.preventDefault();
      definitionAction('template-enable', {id: byId('health-template-select').value}, '已启用模板。');
    };
    byId('health-record-go-definitions').onclick = () => open('definitions');
    dailyManage.hidden = false;
    dailyManage.onclick = () => {
      open('definitions');
      const list = byId('health-daily-indicators');
      if (list) {
        list.open = true;
        list.querySelector('summary').focus();
        list.scrollIntoView({block: 'nearest'});
      }
    };
    byId('health-record-cancel').onclick = () => {
      if (isDirtyRecord() && !window.confirm('当前修改尚未保存。要结束编辑吗？')) return;
      editedRecord = undefined;
      resetRecordForm();
      const nextView = recordReturnView;
      recordReturnView = undefined;
      if (nextView) open(nextView);
      else renderRecord();
    };
    recordForm.onsubmit = saveRecord;
    recordDate.onchange = () => {
      if (!recordDate.validity.valid || !recordDate.value) return;
      formDate = recordDate.value;
      if (!editedRecord) recordTime.value = newTimeFor(formDate);
      renderRecord();
    };
    legacyToggle.onclick = () => {
      legacyOpen = !legacyOpen;
      renderRecord();
      if (legacyOpen) legacyBody.scrollIntoView({block: 'nearest'});
    };
    showAll.onclick = () => {
      const expanded = showAll.getAttribute('aria-pressed') === 'true';
      showAll.setAttribute('aria-pressed', String(!expanded));
      showAll.textContent = expanded ? '显示所有启用指标' : '只显示已安排指标';
      renderRecord();
    };
    root.hidden = false;
    legacyBody.hidden = true;
    return context;
  };
}());

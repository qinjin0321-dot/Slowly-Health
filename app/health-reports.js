'use strict';

window.healthReports = (() => {
  const svgNamespace = 'http://www.w3.org/2000/svg';
  const maxTrendItems = 16;
  const maxTrendDates = 3660;
  const numberFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3 });
  const numericTypes = new Set(['score', 'number', 'duration', 'count']);
  const moodLabels = ['', '很低落', '有点低落', '平静', '不错', '很开心'];
  const sourceLabels = {
    legacy: '原有按日记录',
    custom: '健康记录',
    manual: '健康记录',
    timer: '护眼计时',
    rest: '护眼计时',
    mood: '心情日记',
    habit: '习惯打卡',
  };
  const sourceLabel = series => series.source === 'manual' && series.id.startsWith('legacy:')
    ? '额外测量' : sourceLabels[series.source] || series.source;
  const trendState = { range: '30', from: '', to: '', ids: null };
  const requestId = new Map();

  function element(tag, content, className) {
    const node = document.createElement(tag);
    if (content !== undefined) node.textContent = content;
    if (className) node.className = className;
    return node;
  }

  function dateOffset(date, days) {
    const value = new Date(date + 'T12:00:00');
    value.setDate(value.getDate() + days);
    return [value.getFullYear(), value.getMonth() + 1, value.getDate()]
      .map((part, index) => String(part).padStart(index === 0 ? 4 : 2, '0')).join('-');
  }

  function lastDate() {
    const value = new Date();
    return [value.getFullYear(), value.getMonth() + 1, value.getDate()]
      .map((part, index) => String(part).padStart(index === 0 ? 4 : 2, '0')).join('-');
  }

  function spanDays(from, to) {
    return Math.round((Date.parse(to) - Date.parse(from)) / 86400000);
  }

  const amount = value => Number.isFinite(value) ? numberFormat.format(value) : '—';

  function formatValue(value, type, definition) {
    if (value === null || value === undefined || value === '') return '—';
    if (type === 'check') return value ? '已完成' : '未完成';
    if (type === 'option') {
      const format = definition && (definition.format || definition);
      const option = format && (format.options || []).find(item => item && item.id === value);
      return option ? option.label : String(value);
    }
    if (Array.isArray(value)) return value.join('、');
    return typeof value === 'number' ? amount(value) : String(value);
  }

  function allDefinitions(catalog) {
    return [...(catalog.indicators || []), ...(catalog.sources || [])];
  }

  const labelOf = definition => definition.label || definition.name || definition.id;

  function table(headers, rows) {
    const scroll = element('div', undefined, 'scroll');
    const grid = element('table');
    grid.style.whiteSpace = 'normal';
    grid.style.overflowWrap = 'anywhere';
    const header = grid.createTHead().insertRow();
    for (const label of headers) {
      const cell = element('th', label);
      cell.scope = 'col';
      header.append(cell);
    }
    const body = grid.createTBody();
    for (const row of rows) {
      const line = body.insertRow();
      for (const value of row) {
        const cell = line.insertCell();
        if (value instanceof Node) cell.append(value);
        else cell.textContent = value;
      }
    }
    scroll.append(grid);
    return scroll;
  }

  function svgShape(tag, attrs, content) {
    const shape = document.createElementNS(svgNamespace, tag);
    for (const [name, value] of Object.entries(attrs)) shape.setAttribute(name, value);
    if (content !== undefined) shape.textContent = content;
    return shape;
  }

  function drawChart(series, from, to) {
    const svg = svgShape('svg', { viewBox: '0 0 680 200', role: 'img',
      'aria-label': series.label + (series.unit ? '，' + series.unit : '') + '每日趋势' });
    svg.style.cssText = 'width:100%;height:auto;display:block;max-height:230px';
    const days = spanDays(from, to);
    const x = date => days > 0 ? 65 + (spanDays(from, date) / days) * 590 : 360;
    const values = series.points.map(point => point.value).filter(Number.isFinite);
    let low = Math.min(...values);
    let high = Math.max(...values);
    if (low === high) {
      const padding = Math.max(1, Math.abs(low) * 0.1);
      low -= padding;
      high += padding;
    }
    const y = value => 158 - ((value - low) / (high - low)) * 125;
    for (let row = 0; row <= 4; row++) {
      const value = low + ((high - low) * row) / 4;
      svg.append(svgShape('line', { x1: 65, x2: 655, y1: y(value), y2: y(value), stroke: '#dce8e0' }),
        svgShape('text', { x: 55, y: y(value) + 4, 'text-anchor': 'end', fill: '#526b61', 'font-size': 11 }, amount(value)));
    }
    const groups = [...new Set([from, dateOffset(from, Math.floor(days / 2)), to])];
    for (const date of groups) {
      svg.append(svgShape('text', { x: x(date), y: 182, 'text-anchor': 'middle', fill: '#526b61', 'font-size': 11 }, date.slice(5)));
    }
    let previous = null;
    for (const point of series.points) {
      if (!Number.isFinite(point.value)) continue;
      if (previous && spanDays(previous.date, point.date) === 1) {
        svg.append(svgShape('line', { x1: x(previous.date), x2: x(point.date), y1: y(previous.value),
          y2: y(point.value), stroke: '#3c7d63', 'stroke-width': 2 }));
      }
      const dot = svgShape('circle', { cx: x(point.date), cy: y(point.value), r: 3.5, fill: '#2d634f' });
      dot.append(svgShape('title', {}, [point.date, amount(point.value), series.unit].filter(Boolean).join(' ')));
      svg.append(dot);
      previous = point;
    }
    return svg;
  }

  const csvQuote = value => {
    let text = String(value ?? '');
    if (typeof value !== 'number' && /^[\s\uFEFF]*[=+@-]/.test(text)) text = "'" + text;
    return '"' + text.replaceAll('"', '""') + '"';
  };

  function exportTrend(series) {
    const rows = [['日期', '指标', '来源', '定义版本', '单位', '当天汇总', '记录条数', '原始记录']];
    for (const item of series) {
      for (const point of item.points) {
        rows.push([point.date, item.label, sourceLabel(item), item.formatVersion,
          item.unit, typeof point.value === 'number' ? point.value : formatValue(point.value, item.type, item), point.count,
          point.readings.map(value => formatValue(value, item.type, item)).join(' | ')]);
      }
    }
    const csv = '\uFEFF' + rows.map(row => row.map(csvQuote).join(',')).join('\r\n');
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
    const link = element('a');
    link.href = url;
    link.download = '慢一点-健康趋势.csv';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function chartCard(series, response) {
    const card = element('section', undefined, 'card health-card');
    const header = element('div', undefined, 'row between');
    header.append(element('h3', series.label),
      element('small', [sourceLabel(series), series.unit,
        series.formatVersion > 1 ? '定义版本 ' + series.formatVersion : ''].filter(Boolean).join(' · ')));
    card.append(header);
    if (!series.points.length) {
      card.append(element('p', '这段时间没有记录。', 'health-muted'));
      return card;
    }
    const stats = series.stats;
    if (numericTypes.has(series.type) && series.points.some(point => Number.isFinite(point.value))) {
      const summary = ['记录 ' + stats.count + ' 条', '单次平均 ' + amount(stats.average),
        '最高 ' + amount(stats.max)];
      if (series.aggregation === 'sum') summary.push('累计 ' + amount(stats.sum));
      card.append(element('p', summary.join(' · '), 'health-muted'), drawChart(series, response.from, response.to));
    }
    const details = element('details');
    details.append(element('summary', '查看每天的原始记录'));
    const aggregation = { mean: '当日平均', average: '当日平均', sum: '当日累计', last: '当天最后一次' };
    details.append(table(['日期', aggregation[series.aggregation] || '当日汇总', '原始记录'],
      [...series.points].reverse().map(point => [
        point.date,
        formatValue(point.value, series.type, series),
        point.readings.map(value => formatValue(value, series.type, series)).join(' / '),
      ])));
    card.append(details);
    return card;
  }

  function dateInput(label, value, max) {
    const container = element('label', label + ' ');
    const input = element('input');
    input.type = 'date';
    input.value = value;
    input.max = max;
    input.required = true;
    container.append(input);
    return { container, input };
  }

  function recordBoard(context, catalog, date, recentDates) {
    const card = element('section', undefined, 'card health-card');
    card.setAttribute('aria-labelledby', 'health-day-records-heading');
    const heading = element('div', undefined, 'health-row health-between');
    const title = element('h3', date === context.today() ? '当天记录' : '历史记录');
    title.id = 'health-day-records-heading';
    const dateLabel = element('span', date, 'health-muted');
    dateLabel.id = 'health-day-records-date';
    heading.append(title, dateLabel);

    const controls = element('div', undefined, 'health-controls health-board-controls');
    const day = dateInput('记录日期', date, context.today());
    day.input.id = 'health-board-record-day';
    day.input.addEventListener('change', () => {
      if (day.input.validity.valid && day.input.value) context.setDate(day.input.value);
    });
    controls.append(day.container);
    if (recentDates.length) {
      const label = element('label', '近期已有记录');
      const choose = element('select');
      choose.id = 'health-board-recent-day';
      choose.append(new Option('选择日期', ''), ...recentDates.map(value => new Option(value, value)));
      if (recentDates.includes(date)) choose.value = date;
      choose.addEventListener('change', () => { if (choose.value) context.setDate(choose.value); });
      label.append(choose);
      controls.append(label);
    }
    const daily = element('button', date === context.today() ? '填写按日记录' : '补记按日记录');
    daily.id = 'health-board-backfill-daily';
    daily.type = 'button';
    daily.addEventListener('click', () => context.startRecord(date, true));
    controls.append(daily);
    if (catalog.indicators.some(indicator => indicator.enabled)) {
      const timed = element('button', date === context.today() ? '添加按时间记录' : '补记按时间记录');
      timed.id = 'health-board-backfill-timed';
      timed.type = 'button';
      timed.addEventListener('click', () => context.startRecord(date, false));
      controls.append(timed);
    }
    const records = element('div', undefined, 'health-board-records');
    records.id = 'health-day-records';
    context.renderHistory(records, catalog.records.filter(record => record.date === date), catalog.indicators);
    card.append(heading, controls, records);
    return card;
  }

  function trendControls(context, catalog, panel) {
    const today = lastDate();
    const selected = context.selectedDate() || today;
    if (!trendState.to || trendState.range !== 'custom') {
      trendState.to = selected;
      trendState.from = dateOffset(selected, 1 - Number(trendState.range));
    }
    const values = allDefinitions(catalog);
    if (!trendState.ids) {
      trendState.ids = new Set(['legacy:dry', 'legacy:sleep', 'source:rest-count'].filter(id =>
        values.some(item => item.id === id)));
    }
    const card = element('section', undefined, 'card health-card');
    const header = element('div', undefined, 'row between');
    header.append(element('h3', '健康趋势'));
    const controls = element('form', undefined, 'health-controls');
    const rangeLabel = element('label', '时间范围 ');
    const range = element('select');
    for (const [value, text] of [['7', '最近 7 天'], ['30', '最近 30 天'], ['90', '最近 90 天'], ['custom', '自定义']]) {
      const option = element('option', text);
      option.value = value;
      range.add(option);
    }
    range.value = trendState.range;
    rangeLabel.append(range);
    const start = dateInput('开始', trendState.from, today);
    const end = dateInput('结束', trendState.to, today);
    const apply = element('button', '查询', 'primary');
    const dates = element('div', undefined, 'health-row');
    dates.hidden = range.value !== 'custom';
    dates.append(start.container, end.container);
    const selectedInfo = element('span', '', 'health-muted');
    const selector = element('details');
    const selectorSummary = element('summary', '选择指标');
    const options = element('div', undefined, 'health-grid');
    selector.append(selectorSummary, options);
    for (const item of values) {
      const label = element('label');
      const input = element('input');
      input.type = 'checkbox';
      input.checked = trendState.ids.has(item.id);
      input.addEventListener('change', () => {
        if (input.checked) trendState.ids.add(item.id);
        else trendState.ids.delete(item.id);
        selectorSummary.textContent = '选择指标 · 已选 ' + trendState.ids.size + ' 项';
      });
      label.append(input, ' ' + labelOf(item), item.unit ? '（' + item.unit + '）' : '');
      options.append(label);
    }
    selectorSummary.textContent = '选择指标 · 已选 ' + trendState.ids.size + ' 项';
    range.addEventListener('change', () => { dates.hidden = range.value !== 'custom'; });
    controls.append(rangeLabel, dates, apply, selectedInfo, selector);
    card.append(header, controls, element('small', '曲线只显示已记录日期。不同指标和不同定义版本使用各自的刻度。'));
    panel.append(card);
    const output = element('div');
    output.style.cssText = 'display:grid;gap:12px';
    panel.append(output);
    let queryId = 0;
    let result = [];
    const exportButton = element('button', '导出当前趋势 CSV');
    exportButton.id = 'health-trend-export';
    exportButton.type = 'button';
    exportButton.disabled = true;
    header.append(exportButton);
    exportButton.addEventListener('click', () => exportTrend(result));
    async function updateTrend() {
      const serial = ++queryId;
      const period = range.value;
      const to = period === 'custom' ? end.input.value : selected;
      const from = period === 'custom' ? start.input.value : dateOffset(to, 1 - Number(period));
      trendState.range = period;
      trendState.from = from;
      trendState.to = to;
      exportButton.disabled = true;
      selectedInfo.textContent = from + ' 至 ' + to;
      if (!from || !to || from > to || spanDays(from, to) >= maxTrendDates) {
        output.replaceChildren(element('p', '请选择有效的日期，最多查询 ' + maxTrendDates + ' 天。', 'health-status'));
        return;
      }
      const ids = values.filter(item => trendState.ids.has(item.id)).map(item => item.id);
      if (!ids.length) {
        output.replaceChildren(element('p', '从「选择指标」勾选想回顾的项目，再点「查询」。', 'health-status'));
        return;
      }
      if (ids.length > maxTrendItems) {
        output.replaceChildren(element('p', '一次最多查询 ' + maxTrendItems + ' 项指标。', 'health-status'));
        return;
      }
      output.replaceChildren(element('p', '正在读取趋势…', 'health-status'));
      try {
        const response = await context.request('trend', { from, to, ids });
        if (serial !== queryId || !output.isConnected) return;
        result = response.series || [];
        exportButton.disabled = !result.some(item => item.points.length);
        output.replaceChildren(...result.map(item => chartCard(item, response)));
        if (!result.length) output.append(element('p', '这段时间没有记录。', 'health-status'));
      } catch (error) {
        if (serial === queryId && output.isConnected) {
          output.replaceChildren(element('p', error.message || '暂时无法读取趋势。', 'health-status'));
        }
      }
    }
    controls.addEventListener('submit', event => { event.preventDefault(); void updateTrend(); });
    void updateTrend();
  }

  function durationText(seconds) {
    if (!Number.isFinite(seconds)) return '时长未记录';
    return amount(seconds / 60) + ' 分钟完成计时';
  }

  function reviewTiles(day) {
    const rest = day.rest || {};
    const habits = day.habits || {};
    const mood = day.mood || {};
    const plan = day.plan || {};
    const latest = typeof mood.latest === 'number' ? mood.latest : mood.latest?.mood;
    const tiles = element('div', undefined, 'health-grid');
    const cards = [
      ['护眼休息', Number.isFinite(rest.count) ? amount(rest.count) + ' 次' : '暂无记录', durationText(rest.seconds)],
      ['习惯完成', Number.isFinite(habits.total) && habits.total > 0 ? habits.done + ' / ' + habits.total : '无必做习惯', '按当天计划统计'],
      ['心情日记', moodLabels[latest] || (mood.count > 0 ? '已有记录' : '暂无记录'),
        (mood.count || 0) + ' 条日记' + (Number.isFinite(mood.energyAverage) ? ' · 平均精力 ' + amount(mood.energyAverage) : '')],
      ['每日安排', Number.isFinite(plan.total) && plan.total > 0 ? plan.done + ' / ' + plan.total : '暂无安排', '按所选日期统计'],
    ];
    for (const [title, value, detail] of cards) {
      const tile = element('div', undefined, 'card health-card');
      tile.append(element('small', title), element('h3', value), element('small', detail));
      tiles.append(tile);
    }
    return tiles;
  }

  function definitionFor(definition, formatVersion) {
    if (!definition) return null;
    const formats = definition.formats || definition.versions;
    if (Array.isArray(formats)) return formats.find(format => format.version === formatVersion) || definition;
    if (formats && formats[formatVersion]) return formats[formatVersion];
    return definition;
  }

  function reviewRows(records, catalog, context) {
    const definitions = new Map(allDefinitions(catalog).map(definition => [definition.id, definition]));
    return records.map(record => {
      const readings = Object.entries(record.values || {}).map(([id, reading]) => {
        const definition = definitions.get(id);
        const version = definitionFor(definition, reading.formatVersion);
        return (definition ? labelOf(definition) : id) + ' ' +
          [formatValue(reading.value, version?.type, version), version?.unit].filter(Boolean).join(' ');
      });
      if (record.note) readings.push(record.note);
      const action = element('button', '查看记录');
      action.type = 'button';
      action.style.whiteSpace = 'nowrap';
      action.addEventListener('click', () => context.editRecord(record));
      return [record.recordedAt?.slice(11, 16) || '按日记录', readings.join(' · '), action];
    });
  }

  async function render(view, context) {
    const panel = document.getElementById('health-panel-' + view);
    if (!panel || !['trends', 'review'].includes(view)) return;
    const serial = (requestId.get(view) || 0) + 1;
    requestId.set(view, serial);
    const date = context.selectedDate() || lastDate();
    const focused = ['health-board-record-day', 'health-board-recent-day'].includes(document.activeElement?.id)
      ? document.activeElement.id : null;
    panel.replaceChildren(element('p', '正在读取本机记录…', 'health-status'));
    try {
      if (view === 'trends') {
        const today = context.today();
        const recentStart = dateOffset(today, -29);
        const recent = await context.request('list', { from: recentStart, to: today });
        const catalog = date < recentStart ? await context.request('list', { from: date, to: date }) : recent;
        if (requestId.get(view) !== serial) return;
        const recentDates = [...new Set(recent.records.map(record => record.date))].sort().reverse();
        const title = element('h3', '记录与趋势看板', 'health-board-title');
        panel.replaceChildren(title, recordBoard(context, catalog, date, recentDates));
        trendControls(context, catalog, panel);
        if (focused && document.activeElement === document.body) {
          document.getElementById(focused)?.focus({preventScroll: true});
        }
        return;
      }
      const catalog = await context.request('list', { from: date, to: date });
      if (requestId.get(view) !== serial) return;
      panel.replaceChildren();
      const daily = await context.request('day', { date });
      if (requestId.get(view) !== serial) return;
      const heading = element('section', undefined, 'card health-card');
      heading.append(element('h2', '我的一天'), element('p', date, 'health-muted'));
      const records = element('section', undefined, 'card health-card');
      records.append(element('h3', '身体状态'));
      const rows = reviewRows(daily.records || [], catalog, context);
      records.append(rows.length ? table(['记录时间', '健康记录', '操作'], rows) :
        element('p', '这天没有健康记录。', 'health-muted'));
      panel.append(heading, reviewTiles(daily), records);
    } catch (error) {
      if (requestId.get(view) === serial) {
        panel.replaceChildren(element('p', error.message || '暂时无法读取本机数据。', 'health-status'));
      }
    }
  }

  return { render };
})();

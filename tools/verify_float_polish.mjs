import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { parseArgs } from 'node:util';

const { values } = parseArgs({ options: { exe: { type: 'string' }, out: { type: 'string' }, probe: { type: 'boolean' } } });
assert(process.platform === 'win32' && typeof WebSocket === 'function', 'Use Windows and Node 22+, or Node 20 --experimental-websocket.');
assert(values.exe && values.out, 'Provide --exe <candidate> --out <evidence directory>.');
const exe = await realpath(values.exe);
const out = path.resolve(values.out);
const temp = await realpath(tmpdir());
const profile = await mkdtemp(path.join(temp, 'slowly-float-scale-'));
const report = {
  status: 'failed', executable: exe, binarySha256: createHash('sha256').update(await readFile(exe)).digest('hex'),
  started: new Date().toISOString(), profile: 'Synthetic, separate Windows profile', scales: [],
  scope: 'Real native host and installed WebView2. The current Windows display scale is captured natively; other samples use CDP device-scale emulation at the same logical viewport. Windows display settings are not changed.',
};

async function until(label, test, timeout = 18000) {
  const deadline = Date.now() + timeout;
  let error;
  do {
    try {
      const value = await test();
      if (value) return value;
    } catch (exception) { error = exception; }
    await delay(100);
  } while (Date.now() < deadline);
  throw new Error(`${label}${error ? ` (${error.message})` : ''}`);
}

const listener = createServer();
await new Promise((resolve, reject) => { listener.once('error', reject); listener.listen(0, '127.0.0.1', resolve); });
const port = listener.address().port;
await new Promise((resolve, reject) => listener.close(error => error ? reject(error) : resolve()));

const nativeProbe = Buffer.from(String.raw`
$ErrorActionPreference = 'Stop'
$boot = [uint32]$env:SLOWLY_DPI_QA_PID
$ids = [uint32[]](@($boot) + @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $boot" |
  Where-Object Name -eq 'SlowlyHealth.exe' | ForEach-Object ProcessId))
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class SlowlyDpiProbe {
  [StructLayout(LayoutKind.Sequential)] private struct Rect { public int Left, Top, Right, Bottom; }
  private delegate bool WindowCallback(IntPtr hwnd, IntPtr data);
  [DllImport("user32.dll")] private static extern bool EnumWindows(WindowCallback callback, IntPtr data);
  [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint process);
  [DllImport("user32.dll")] private static extern bool GetClientRect(IntPtr hwnd, out Rect rect);
  [DllImport("user32.dll")] private static extern uint GetDpiForWindow(IntPtr hwnd);
  [DllImport("user32.dll")] private static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern int GetWindowText(IntPtr hwnd, StringBuilder title, int size);
  public static string Find(uint[] ids, string expected) {
    SetThreadDpiAwarenessContext(new IntPtr(-4));
    string result = "";
    EnumWindows(delegate(IntPtr hwnd, IntPtr data) {
      uint pid;
      GetWindowThreadProcessId(hwnd, out pid);
      if (Array.IndexOf(ids, pid) < 0) return true;
      var name = new StringBuilder(128);
      GetWindowText(hwnd, name, name.Capacity);
      if (name.ToString() != expected) return true;
      Rect rect;
      if (GetClientRect(hwnd, out rect)) {
        result = string.Format("{0},{1},{2}", GetDpiForWindow(hwnd), rect.Right - rect.Left, rect.Bottom - rect.Top);
      }
      return false;
    }, IntPtr.Zero);
    return result;
  }
}
'@
[SlowlyDpiProbe]::Find($ids, $env:SLOWLY_DPI_QA_TITLE)
`, 'utf16le').toString('base64');

async function nativeGeometry(pid) {
  const probe = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-EncodedCommand', nativeProbe], {
    windowsHide: true, env: { ...process.env, SLOWLY_DPI_QA_PID: String(pid), SLOWLY_DPI_QA_TITLE: '慢一点 · 悬浮计时' },
  });
  let stdout = '';
  let stderr = '';
  probe.stdout.setEncoding('utf8').on('data', value => { stdout += value; });
  probe.stderr.setEncoding('utf8').on('data', value => { stderr += value; });
  const exit = await new Promise((resolve, reject) => { probe.once('error', reject); probe.once('close', resolve); });
  assert.equal(exit, 0, stderr);
  assert.match(stdout.trim(), /^\d+,\d+,\d+$/);
  const [dpi, width, height] = stdout.trim().split(',').map(Number);
  assert(dpi > 0 && width > 0 && height > 0);
  return { dpi, clientWidth: width, clientHeight: height };
}

let ws;
let child;
const replies = new Map();
let id = 0;
function call(method, params = {}) {
  return new Promise((resolve, reject) => {
    const sequence = ++id;
    const timeout = setTimeout(() => { replies.delete(sequence); reject(new Error(`CDP timeout ${method}`)); }, 6000);
    replies.set(sequence, { resolve, reject, timeout });
    ws.send(JSON.stringify({ id: sequence, method, params }));
  });
}

async function evaluate(expression) {
  const { result, exceptionDetails } = await call('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true, userGesture: true });
  if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

const geometry = () => evaluate(`(() => {
  const $ = selector => document.querySelector(selector);
  const bounds = element => {
    const r = element.getBoundingClientRect();
    return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height};
  };
  const input = $('#task-input');
  const style = getComputedStyle(input);
  return {
    viewport: {width:innerWidth, height:innerHeight, dpr:devicePixelRatio}, input:bounds(input),
    panel:bounds($('#float-tasks')), form:bounds($('#task-quick-form')), add:bounds($('#task-add')),
    focused:document.activeElement === input, outline:{width:parseFloat(style.outlineWidth),offset:parseFloat(style.outlineOffset),
      style:style.outlineStyle, color:style.outlineColor},
    border:{left:parseFloat(style.borderLeftWidth),right:parseFloat(style.borderRightWidth),color:style.borderLeftColor},
    rows:[...document.querySelectorAll('#task-active .task-row')].map(row => {
      const style = getComputedStyle(row);
      return {priority:row.dataset.taskPriority, background:style.backgroundColor, side:style.borderLeftColor,
        sideWidth:parseFloat(style.borderLeftWidth), text:getComputedStyle(row.querySelector('.task-label')).color};
    }),
  };
})()`);

async function comparePaint(data, input, viewport, expectedColor) {
  return evaluate(`(async () => {
    const img = new Image();
    img.src = 'data:image/png;base64,' + ${JSON.stringify(data)};
    await img.decode();
    const canvas = document.createElement('canvas');
    canvas.width=img.width; canvas.height=img.height;
    const context=canvas.getContext('2d', {willReadFrequently:true});
    context.drawImage(img,0,0);
    const border = ${JSON.stringify(input)}, viewport = ${JSON.stringify(viewport)};
    const rgb = ${JSON.stringify(expectedColor)}.match(/\\d+/g).slice(0, 3).map(Number);
    const sx = img.width / viewport.width, sy = img.height / viewport.height;
    const center = Math.round((border.top + border.bottom) * sy / 2);
    const near = (x, y) => {
      const pixels = context.getImageData(x,y,1,1).data;
      return rgb.every((color,index)=>Math.abs(color-pixels[index])<38);
    };
    return [border.left*sx,border.right*sx].map(edge => {
      const x = Math.round(edge);
      return [-2,-1,0,1,2].some(dx=>near(x+dx,center));
    });
  })()`);
}

const cases = [
  ['important-urgent', '核对票据', 'rgb(250, 226, 227)', 'rgb(135, 40, 47)'],
  ['neither', '整理桌面', 'rgb(232, 235, 237)', 'rgb(66, 75, 80)'],
  ['important', '梳理周计划', 'rgb(218, 238, 225)', 'rgb(27, 89, 64)'],
  ['urgent', '回复同事消息', 'rgb(222, 235, 251)', 'rgb(22, 79, 128)'],
];

try {
  await mkdir(out, { recursive: true });
  child = spawn(exe, ['--data-dir', profile, '--no-update-check'], { windowsHide: true, stdio: 'ignore', env: {
    ...process.env,
    SLOWLY_HEALTH_INSTANCE_ISOLATED: '1',
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-address=127.0.0.1 --remote-debugging-port=${port}`,
    WEBVIEW2_USER_DATA_FOLDER: path.join(profile, 'qa-webview'),
  } });
  child.on('error', error => { child.launchError = error; });
  const endpoint = new URL(await until('ready floating WebView target', async () => {
    if (child.launchError || child.exitCode !== null) throw child.launchError || new Error(`Candidate exited ${child.exitCode}`);
    const response = await fetch(`http://127.0.0.1:${port}/json/list`, { redirect: 'error', signal: AbortSignal.timeout(1500) });
    return (await response.json()).find(item => item.type === 'page' && item.title.includes('悬浮计时'))?.webSocketDebuggerUrl;
  }, 40000));
  assert.equal(endpoint.protocol, 'ws:');
  assert(['127.0.0.1', 'localhost'].includes(endpoint.hostname));
  assert.equal(Number(endpoint.port), port);
  ws = new WebSocket(endpoint);
  ws.addEventListener('message', ({ data }) => {
    const message = JSON.parse(data);
    const reply = replies.get(message.id);
    if (!reply) return;
    replies.delete(message.id);
    clearTimeout(reply.timeout);
    if (message.error) reply.reject(new Error(message.error.message));
    else reply.resolve(message.result);
  });
  await new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error('The loopback WebView socket did not open')), 5000);
    ws.addEventListener('open', () => { clearTimeout(timeout); resolve(); }, { once: true });
    ws.addEventListener('error', () => { clearTimeout(timeout); reject(new Error('Loopback WebView socket failed')); }, { once: true });
  });
  await until('float bridge', () => evaluate(`!document.querySelector('#expand').disabled`));
  await evaluate(`document.querySelector('#expand').click()`);
  await until('expanded timer controls', () => evaluate(`!document.querySelector('#details').hidden`));
  await evaluate(`document.querySelector('#today-tasks').click()`);
  await until('today tasks panel', () => evaluate(`!document.querySelector('#float-tasks').hidden && innerWidth >= 320 && innerHeight >= 250`));
  for (const [index, [priority, title]] of cases.entries()) {
    await evaluate(`(() => {
      document.querySelector('.task-priorities [data-task-priority="${priority}"]').click();
      document.querySelector('#task-input').value=${JSON.stringify(title)};
      document.querySelector('#task-quick-form').requestSubmit();
    })()`);
    await until(`added ${priority}`, () => evaluate(`document.querySelectorAll('#task-active .task-row').length === ${index + 1}`));
  }
  const native = await nativeGeometry(child.pid);
  const baseline = await geometry();
  report.native = { ...native, viewport: baseline.viewport };
  const { width, height } = baseline.viewport;
  assert.equal(Math.round(baseline.viewport.dpr * 96), native.dpi);
  assert(Math.abs(width * baseline.viewport.dpr - native.clientWidth) <= 2);
  assert(Math.abs(height * baseline.viewport.dpr - native.clientHeight) <= 2);
  assert.deepEqual([width, height], [328, 260], 'Expanded float must keep its existing logical size');
  for (const scale of [1, 1.25, 1.5]) {
    const emulated = Math.abs(scale - baseline.viewport.dpr) > 0.001;
    if (emulated) {
      await call('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: scale, mobile: false });
    } else {
      await call('Emulation.clearDeviceMetricsOverride');
    }
    await evaluate(`document.querySelector('#task-input').focus({preventScroll:true})`);
    const result = await until(`WebView at ${scale * 100}%`, async () => {
      const measured = await geometry();
      return measured.focused && Math.abs(measured.viewport.dpr - scale) < 0.001 &&
        measured.viewport.width === width && measured.viewport.height === height && measured;
    });
    if (values.probe) console.log(JSON.stringify({ scale, emulated, viewport: result.viewport, focus: result.focused, input: result.input, outline: result.outline }));
    const outside = Math.max(0, result.outline.width + result.outline.offset);
    const capture = await call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true,
      clip: { x: 0, y: 0, width, height, scale: 1 } });
    const bytes = Buffer.from(capture.data, 'base64');
    const actualPixels = [bytes.readUInt32BE(16), bytes.readUInt32BE(20)];
    const file = `待办-缩放-${scale * 100}.png`;
    await writeFile(path.join(out, file), bytes);
    const visibleEdges = await comparePaint(capture.data, result.input, result.viewport, result.outline.color);
    report.scales.push({ scale, emulated, ...result, pngWidth: actualPixels[0], pngHeight: actualPixels[1], screenshot: file, visibleEdges });
    if (!values.probe) {
      assert(result.input.width > 100 && result.input.height > 20);
      assert(result.border.left > 0 && result.border.right > 0);
      assert(result.input.left - outside >= result.panel.left);
      assert(result.input.right + outside <= result.add.left);
      assert(result.input.top - outside >= result.panel.top && result.input.bottom + outside <= result.panel.bottom);
      assert(result.panel.right <= width && result.panel.bottom <= height);
      assert.equal(result.rows.length, cases.length);
      assert.deepEqual(actualPixels, [Math.round(width * scale), Math.round(height * scale)]);
      assert.equal(result.outline.style, 'solid');
      assert.deepEqual(visibleEdges, [true, true], 'Input focus paint missing from left or right edge');
      for (const [priority, , background, foreground] of cases) {
        const { sideWidth, ...colors } = result.rows.find(row => row.priority === priority);
        assert(sideWidth >= 2, 'Quadrant stripe must remain visible after device-pixel rounding');
        assert.deepEqual(colors, { priority, background, side: foreground, text: foreground });
      }
    }
    const status = values.probe ? 'PROBE' : 'PASS';
    console.log(`${status} ${scale * 100}%: DPR ${result.viewport.dpr}, CSS ${width}×${height}, PNG ${actualPixels.join('×')}, focus edges ${visibleEdges}`);
  }
  report.status = values.probe ? 'probe' : 'passed';
} catch (error) {
  report.error = error.stack;
  console.error(error);
  process.exitCode = 1;
} finally {
  if (ws?.readyState === WebSocket.OPEN) {
    await call('Emulation.clearDeviceMetricsOverride').catch(() => {});
    await evaluate(`document.querySelector('#task-back')?.click()`).catch(() => {});
    await until('closing the isolated float', () => evaluate(`(() => {
      const exit = document.querySelector('#exit');
      if (!exit.getClientRects().length) return false;
      exit.click();
      return true;
    })()`), 1500).catch(() => {});
    ws.close();
  }
  if (child?.pid && child.exitCode === null && child.signalCode === null) {
    await until('test-owned application exit', () => child.exitCode !== null, 3000).catch(async () => {
      const task = spawn('taskkill.exe', ['/PID', String(child.pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' });
      await new Promise(resolve => { task.once('error', resolve); task.once('close', resolve); });
    });
  }
  const resolved = await realpath(profile);
  if (path.dirname(resolved) === temp && resolved === profile && path.basename(resolved).startsWith('slowly-float-scale-')) {
    await rm(resolved, { recursive: true, force: true, maxRetries: 3, retryDelay: 200 }).catch(() => {});
  }
  report.finished = new Date().toISOString();
  await writeFile(path.join(out, '浮窗显示缩放.json'), JSON.stringify(report, null, 2) + '\n');
}

import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { parseArgs } from 'node:util';

// Node 20 uses: node --experimental-websocket tools/verify_p01_exe.mjs --out <directory>
const { values } = parseArgs({ options: {
  exe: { type: 'string', default: 'dist/P01/SlowlyHealth.exe' },
  out: { type: 'string' },
  screenshots: { type: 'string' },
  'official-update': { type: 'boolean' },
  'stage-switch': { type: 'boolean' },
} });

if (process.platform !== 'win32' || typeof WebSocket !== 'function') {
  throw new Error('Run this Windows test with Node 22+ or Node 20 --experimental-websocket.');
}

const exe = await realpath(values.exe);
const parent = await realpath(tmpdir());
const profile = await mkdtemp(path.join(parent, 'slowly-p01-exe-qa-'));
const out = path.resolve(values.out || `${profile}-evidence`);
const owned = new Set();
const connections = new Set();
const report = {
  status: 'running',
  executable: exe,
  sha256: createHash('sha256').update(await readFile(exe)).digest('hex'),
  profile,
  started: new Date().toISOString(),
  methods: ['isolated Windows EXE processes', 'test-only loopback WebView2 CDP', 'read-only native HWND visibility'],
  limits: 'Screenshots show WebView content. Native focus and physical display behavior require separate evidence.',
  checks: [],
};

function record(name, details = {}) {
  report.checks.push({ name, result: 'pass', ...details });
  console.log(`PASS ${name}`);
}

async function until(description, test, timeout = 18000) {
  const limit = Date.now() + timeout;
  let lastError;
  do {
    try {
      const result = await test();
      if (result) return result;
    } catch (error) { lastError = error; }
    await delay(160);
  } while (Date.now() < limit);
  throw new Error(`Timed out: ${description}${lastError ? ` (${lastError.message})` : ''}`);
}

async function localPort() {
  const listener = createServer();
  await new Promise((resolve, reject) => {
    listener.once('error', reject);
    listener.listen(0, '127.0.0.1', resolve);
  });
  const port = listener.address().port;
  await new Promise((resolve, reject) => listener.close(error => error ? reject(error) : resolve()));
  return port;
}

function start(port) {
  const child = spawn(exe, ['--data-dir', profile, '--no-update-check'], {
    windowsHide: true,
    stdio: 'ignore',
    env: {
      ...process.env,
      WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-address=127.0.0.1 --remote-debugging-port=${port}`,
    },
  });
  owned.add(child);
  child.on('error', error => { child.launchError = error; });
  return child;
}

async function processExited(child, timeout = 18000) {
  await until('the owned executable exited', () => child.launchError || child.exitCode !== null, timeout);
  if (child.launchError) throw child.launchError;
  assert.equal(child.exitCode, 0, 'EXE exit code');
}

// WebView2's document visibility need not reflect its native form's visibility.
const probeCommand = Buffer.from(String.raw`
$ErrorActionPreference = 'Stop'
$boot = [uint32]$env:SLOWLY_P01_QA_BOOT_PID
$ids = [uint32[]](@($boot) + @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $boot" |
    Where-Object Name -eq 'SlowlyHealth.exe' | ForEach-Object ProcessId))
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class SlowlyP01WindowProbe {
    private delegate bool WindowCallback(IntPtr window, IntPtr arg);
    [DllImport("user32.dll")] private static extern bool EnumWindows(WindowCallback callback, IntPtr arg);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(IntPtr window, StringBuilder title, int limit);
    public static string Find(uint[] ids, string expected) {
        string result = "";
        EnumWindows(delegate(IntPtr window, IntPtr _) {
            uint pid;
            GetWindowThreadProcessId(window, out pid);
            if (Array.IndexOf(ids, pid) < 0) return true;
            var title = new StringBuilder(256);
            GetWindowText(window, title, title.Capacity);
            if (title.ToString() != expected) return true;
            result = window.ToInt64() + "/" + (IsWindowVisible(window) ? "1" : "0");
            return false;
        }, IntPtr.Zero);
        return result;
    }
}
'@
[SlowlyP01WindowProbe]::Find($ids, $env:SLOWLY_P01_QA_FLOAT_TITLE)
`, 'utf16le').toString('base64');

function nativeFloat(child) {
  return new Promise((resolve, reject) => {
    const probe = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-EncodedCommand', probeCommand], {
      windowsHide: true,
      env: {
        ...process.env,
        SLOWLY_P01_QA_BOOT_PID: String(child.pid),
        SLOWLY_P01_QA_FLOAT_TITLE: '慢一点 · 悬浮计时',
      },
    });
    let stdout = '';
    let stderr = '';
    probe.stdout.setEncoding('utf8').on('data', value => { stdout += value; });
    probe.stderr.setEncoding('utf8').on('data', value => { stderr += value; });
    const timeout = setTimeout(() => probe.kill(), 10000);
    probe.once('error', reject);
    probe.once('close', code => {
      clearTimeout(timeout);
      if (code !== 0) return reject(new Error(`Native window probe failed: ${stderr.trim()}`));
      const [handle, visible] = stdout.trim().split('/');
      resolve(handle ? { handle, visible: visible === '1' } : null);
    });
  });
}

async function listPages(port) {
  const response = await fetch(`http://127.0.0.1:${port}/json/list`, {
    signal: AbortSignal.timeout(1600), redirect: 'error',
  });
  assert(response.ok);
  return (await response.json()).filter(item => item.type === 'page');
}

function floatPage(item) {
  return item.title?.includes('悬浮计时');
}

function workbenchPage(item) {
  return /^http:\/\/127\.0\.0\.1:\d+\/$/.test(item.url);
}

async function connect(port, item) {
  const endpoint = new URL(item.webSocketDebuggerUrl);
  assert.equal(endpoint.protocol, 'ws:');
  assert(['127.0.0.1', 'localhost'].includes(endpoint.hostname));
  assert.equal(Number(endpoint.port), port);
  const ws = new WebSocket(endpoint);
  connections.add(ws);
  const pending = new Map();
  ws.addEventListener('message', ({ data }) => {
    const message = JSON.parse(data);
    if (!pending.has(message.id)) return;
    const reply = pending.get(message.id);
    pending.delete(message.id);
    clearTimeout(reply.timeout);
    if (message.error) reply.reject(new Error(message.error.message));
    else reply.resolve(message.result);
  });
  ws.addEventListener('close', () => {
    connections.delete(ws);
    for (const reply of pending.values()) {
      clearTimeout(reply.timeout);
      reply.reject(new Error('Local WebView target closed'));
    }
    pending.clear();
  });
  await new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error('Local WebView socket did not open')), 5000);
    ws.addEventListener('open', () => { clearTimeout(timeout); resolve(); }, { once: true });
    ws.addEventListener('error', () => { clearTimeout(timeout); reject(new Error('Local WebView socket failed')); }, { once: true });
  });
  let nextId = 0;
  function call(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = ++nextId;
      const timeout = setTimeout(() => {
        pending.delete(id);
        reject(new Error(`Local WebView request did not finish: ${method}`));
      }, 6000);
      pending.set(id, { resolve, reject, timeout });
      try { ws.send(JSON.stringify({ id, method, params })); }
      catch (error) { clearTimeout(timeout); pending.delete(id); reject(error); }
    });
  }
  async function evaluate(expression) {
    const { result, exceptionDetails } = await call('Runtime.evaluate', {
      expression, returnByValue: true, awaitPromise: true, userGesture: true,
    });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  }
  return {
    call,
    evaluate,
    click: selector => evaluate(`(() => {
      const element = document.querySelector(${JSON.stringify(selector)});
      if (!element || element.disabled || !element.getClientRects().length) throw new Error('Unavailable control');
      element.click();
      return true;
    })()`),
  };
}

async function launchFloat() {
  const port = await localPort();
  const child = start(port);
  const item = await until('only the float is available on cold start', async () => {
    if (child.launchError || child.exitCode !== null) throw child.launchError || new Error(`EXE stopped at ${child.exitCode}`);
    const pages = await listPages(port);
    return pages.length === 1 && floatPage(pages[0]) && pages[0];
  }, 40000);
  const client = await connect(port, item);
  await until('the collapsed float is connected', () => client.evaluate(`
    document.querySelector('#details').hidden && !document.querySelector('#expand').disabled &&
    /^[0-9]+:[0-9]{2}$/.test(document.querySelector('#clock').textContent)
  `));
  return { port, child, client, item };
}

async function clock(client) {
  const text = await client.evaluate(`document.querySelector('#clock').textContent.trim()`);
  assert.match(text, /^[0-9]+:[0-9]{2}$/);
  const [minutes, seconds] = text.split(':').map(Number);
  return { text, seconds: minutes * 60 + seconds };
}

async function screenshot(client, name) {
  if (!values.screenshots) return;
  const dir = path.resolve(values.screenshots);
  await mkdir(dir, { recursive: true });
  const { data } = await client.call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  const file = path.join(dir, name);
  await writeFile(file, Buffer.from(data, 'base64'));
  (report.screenshots ??= []).push(file);
}

async function cleanup() {
  for (const ws of connections) ws.close();
  for (const child of owned) {
    if (!child.pid || child.exitCode !== null || child.signalCode !== null) continue;
    await new Promise(resolve => {
      const task = spawn('taskkill.exe', ['/PID', String(child.pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' });
      task.once('error', resolve);
      task.once('close', resolve);
    });
    await until('test-owned process cleanup finished', () => child.exitCode !== null || child.signalCode !== null, 8000);
  }
  const resolved = await realpath(profile);
  if (path.dirname(resolved) === parent && path.basename(resolved).startsWith('slowly-p01-exe-qa-')) {
    await rm(resolved, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 });
  }
}

try {
  const first = await launchFloat();
  record('Cold start creates only the collapsed float', { clock: (await clock(first.client)).text });
  await screenshot(first.client, '01-collapsed-float.png');
  await first.client.click('#expand');
  await until('expanded controls are visible', () => first.client.evaluate(`!document.querySelector('#details').hidden`));
  await screenshot(first.client, '02-expanded-float.png');
  const initial = await clock(first.client);
  await first.client.click('[data-action=toggle]');
  await until('the timer has started', async () => (await clock(first.client)).seconds < initial.seconds);
  await first.client.click('#show-main');
  const workbenchItem = await until('the requested workbench target', async () => (await listPages(first.port)).find(workbenchPage));
  const workbench = await connect(first.port, workbenchItem);
  await until('workbench reflects a running shared timer', () => workbench.evaluate(`document.querySelector('#start')?.textContent.trim() === '暂停'`));
  const left = await clock(first.client);
  const right = await clock(workbench);
  assert(Math.abs(left.seconds - right.seconds) <= 2, 'Both windows display the same countdown');
  record('Expand, start and open workbench synchronized with the float', { float: left.text, workbench: right.text });
  await screenshot(workbench, '03-workbench.png');

  if (values['stage-switch']) {
    await first.client.click('[data-action=switch]');
    const parked = await until('manual switch confirms the preserved work countdown', () => first.client.evaluate(`(() => {
      const status = document.querySelector('#status').textContent;
      if (document.querySelector('#clock').textContent.trim() !== '05:00') return false;
      return status.match(/工作剩余 ([0-9]{2}:[0-9]{2})/)?.[1];
    })()`));
    await until('workbench shows the switch confirmation', () => workbench.evaluate(`document.querySelector('#timerStatus').textContent.includes('工作剩余')`));
    await screenshot(first.client, '05-stage-switch-feedback.png');
    await workbench.click('#switch');
    await until('restoring work preserves the exact elapsed countdown', async () => (await clock(first.client)).text === parked);
    assert.equal(await workbench.evaluate(`document.querySelector('#start').textContent.trim()`), '继续');
    await first.client.click('[data-action=toggle]');
    await until('the restored work countdown continues', () => workbench.evaluate(`document.querySelector('#start').textContent.trim() === '暂停'`));
    record('Switch between windows retains in-progress work and displays a clear status', { resumed: parked });
  }

  if (values['official-update']) {
    await workbench.click('#updateOpen');
    await workbench.click('#updateCheck');
    const update = await until('official version information or offline feedback', () => workbench.evaluate(`(() => {
      const message = document.querySelector('#updateMessage').textContent.trim();
      const version = document.querySelector('#updateVersion').textContent.trim();
      const install = document.querySelector('#updateInstall');
      return message && !message.includes('正在检查') && { message, version, installHidden: install.hidden };
    })()`), 45000);
    assert(update.installHidden, 'No official signed Windows release is expected for the P01 test build');
    record('Manual official update check or offline response', update);
    await screenshot(workbench, '04-update-dialog.png');
    await workbench.click('#updateClose');
  }

  const native = await until('the native float is visible', async () => {
    const window = await nativeFloat(first.child);
    return window?.visible && window;
  });
  await first.client.click('#hide');
  await until('the native float becomes hidden', async () => {
    const window = await nativeFloat(first.child);
    return window?.handle === native.handle && !window.visible;
  });
  const duplicate = start(first.port);
  await processExited(duplicate);
  await until('the same native float becomes visible after repeat launch', async () => {
    const window = await nativeFloat(first.child);
    return window?.handle === native.handle && window.visible;
  });
  const afterWake = (await listPages(first.port)).filter(floatPage);
  assert.deepEqual(afterWake.map(page => page.id), [first.item.id]);
  assert((await clock(first.client)).seconds <= left.seconds);
  record('Second executable wakes the original float after hiding it', { target: first.item.id, handle: native.handle });

  await first.client.click('[data-action=toggle]');
  await until('both windows display pause', () => workbench.evaluate(`document.querySelector('#start').textContent.trim() === '继续'`));
  const paused = await clock(first.client);
  await first.client.click('#exit').catch(error => {
    if (!String(error.message).includes('target closed')) throw error;
  });
  await processExited(first.child);
  const stored = JSON.parse(await readFile(path.join(profile, 'data', 'health.json'), 'utf8')).timer;
  assert.equal(stored.deadline, null);
  assert.equal(Math.ceil(stored.remaining), paused.seconds);
  record('Explicit exit closes the application with a saved paused timer', { clock: paused.text });

  const reopened = await launchFloat();
  assert.equal((await clock(reopened.client)).text, paused.text);
  await delay(1200);
  assert.equal((await clock(reopened.client)).text, paused.text);
  record('Reopen retains the exact paused countdown', { clock: paused.text });
  await reopened.client.click('#expand');
  await until('reopened float can exit', () => reopened.client.evaluate(`!document.querySelector('#details').hidden`));
  await reopened.client.click('#exit').catch(error => {
    if (!String(error.message).includes('target closed')) throw error;
  });
  await processExited(reopened.child);
  report.status = 'pass';
} catch (error) {
  report.status = 'fail';
  report.error = error.stack;
  console.error(error.stack);
  process.exitCode = 1;
} finally {
  try { await cleanup(); }
  catch (error) {
    report.status = 'fail';
    report.cleanupError = error.stack;
    console.error(error.stack);
    process.exitCode = 1;
  }
  report.finished = new Date().toISOString();
  await mkdir(out, { recursive: true });
  const evidence = path.join(out, 'packaged-exe-qa.json');
  await writeFile(evidence, `${JSON.stringify(report, null, 2)}\n`);
  console.log(`Evidence: ${evidence}`);
}

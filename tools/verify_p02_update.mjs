import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash, randomBytes } from 'node:crypto';
import { copyFile, mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { parseArgs } from 'node:util';

// Only use EXEs built with the P02 fixture hook and an ephemeral QA signing key.
const { values } = parseArgs({ options: {
  old: { type: 'string' }, new: { type: 'string' }, signature: { type: 'string' },
  out: { type: 'string' }, screenshots: { type: 'string' }, scenario: { type: 'string' },
} });
assert(process.platform === 'win32' && typeof WebSocket === 'function', 'Use Windows with Node 22+, or Node 20 --experimental-websocket');
assert(values.old && values.new && values.signature && values.out, 'Provide --old, --new, --signature and --out');
assert(!values.scenario || ['upgrade', 'rollback'].includes(values.scenario), 'Unknown fixture scenario');

const oldVersion = '2.4.0';
const newVersion = '2.4.1';
const releasesUrl = 'https://github.com/qinjin0321-dot/Slowly-Health/releases';
const exeName = 'SlowlyHealth.exe';
const sigName = `${exeName}.sig`;
const parent = await realpath(tmpdir());
const oldExe = await realpath(values.old);
const [oldBytes, newBytes, signature] = await Promise.all([readFile(oldExe), readFile(values.new), readFile(values.signature)]);
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const oldSha = sha(oldBytes);
const newSha = sha(newBytes);
assert.notEqual(oldSha, newSha, 'Two different fixture programs are required');
const report = {
  status: 'running', started: new Date().toISOString(),
  builds: { [oldVersion]: oldSha, [newVersion]: newSha },
  method: 'Two PyInstaller Windows EXEs, WebView2 DevTools, loopback HTTP fixture, synthetic Windows desktop profile',
  scope: 'Uses the production updater and Windows RSA verification to replace and relaunch an actual EXE. Release metadata and assets come from a loopback GitHub fixture.',
  checks: [],
};

function pass(name, details = {}) {
  report.checks.push({ name, result: 'pass', ...details });
  console.log(`PASS ${name}`);
}

async function until(description, test, timeout = 18000) {
  const expires = Date.now() + timeout;
  let lastError;
  do {
    try {
      const answer = await test();
      if (answer) return answer;
    } catch (error) { lastError = error; }
    await delay(150);
  } while (Date.now() < expires);
  throw new Error(`Timed out: ${description}${lastError ? ` (${lastError.message})` : ''}`);
}

async function listen(server) {
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  return server.address().port;
}

function closeServer(server) {
  server.closeAllConnections();
  return new Promise((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
}

function release(version, executable, sig) {
  const tag = `desktop-v${version}`;
  return {
    tag_name: tag, draft: false, prerelease: false, html_url: `${releasesUrl}/tag/${tag}`,
    body: `P02 隔离验收 · 桌面版 ${version}\n验证完整 Windows 程序更新与本机备份。`,
    assets: [[exeName, executable], [sigName, sig]].map(([name, bytes]) => ({
      name, size: bytes.length, state: 'uploaded', digest: `sha256:${sha(bytes)}`,
      browser_download_url: `${releasesUrl}/download/${tag}/${name}`,
    })),
  };
}

function damaged(bytes) {
  const changed = Buffer.from(bytes);
  changed[changed.length >> 1] ^= 1;
  return changed;
}

function send(response, bytes, contentType) {
  response.writeHead(200, { 'Content-Type': contentType, 'Content-Length': bytes.length });
  response.end(bytes);
}

function releaseFixture(token) {
  const control = { mode: 'available', events: [] };
  const legacy = { tag_name: 'v9.9.9', draft: false, prerelease: false, assets: [] };
  const older = release(oldVersion, oldBytes, signature);
  const fresh = release(newVersion, newBytes, signature);
  const falseSignature = damaged(signature);
  const invalid = release(newVersion, newBytes, falseSignature);
  const corruptPackage = damaged(newBytes);
  const server = createServer((request, response) => {
    if (request.socket.remoteAddress !== '127.0.0.1' || request.method !== 'GET' || request.headers['x-slowly-qa-fixture'] !== token) {
      response.writeHead(403).end();
      return;
    }
    const { mode } = control;
    control.events.push({ mode, url: request.url });
    if (mode === 'offline') {
      request.socket.destroy();
    } else if (mode === 'timeout') {
      // Leave the connection unanswered until the client reaches its deadline.
    } else if (request.url === '/releases') {
      const newest = mode === 'badSignature' ? invalid : fresh;
      const entries = mode === 'current' ? [legacy, older] : [legacy, newest, older];
      send(response, Buffer.from(JSON.stringify(entries)), 'application/json');
    } else if (request.url === '/latest') {
      send(response, Buffer.from(JSON.stringify(legacy)), 'application/json');
    } else if (request.url === `/assets/${sigName}`) {
      send(response, mode === 'badSignature' ? falseSignature : signature, 'application/octet-stream');
    } else if (request.url === `/assets/${exeName}`) {
      if (mode === 'interrupted') {
        response.writeHead(200, { 'Content-Length': newBytes.length, 'Content-Type': 'application/octet-stream' });
        response.write(newBytes.subarray(0, 65536), () => response.destroy());
      } else {
        send(response, mode === 'corrupt' ? corruptPackage : newBytes, 'application/octet-stream');
      }
    } else {
      response.writeHead(404).end();
    }
  });
  return { server, control };
}

async function pages(port) {
  const response = await fetch(`http://127.0.0.1:${port}/json/list`, { signal: AbortSignal.timeout(1200), redirect: 'error' });
  assert(response.ok);
  return await response.json();
}

async function connect(context, target) {
  const endpoint = new URL(target.webSocketDebuggerUrl);
  assert.equal(endpoint.protocol, 'ws:');
  assert(['localhost', '127.0.0.1'].includes(endpoint.hostname));
  assert.equal(Number(endpoint.port), context.debugPort);
  const ws = new WebSocket(endpoint);
  context.sockets.add(ws);
  const pending = new Map();
  const events = new Map();
  ws.addEventListener('message', ({ data }) => {
    const message = JSON.parse(data);
    events.get(message.method)?.(message.params);
    const request = pending.get(message.id);
    if (!request) return;
    clearTimeout(request.timeout);
    pending.delete(message.id);
    if (message.error) request.reject(new Error(message.error.message));
    else request.resolve(message.result);
  });
  ws.addEventListener('close', () => {
    context.sockets.delete(ws);
    for (const request of pending.values()) {
      clearTimeout(request.timeout);
      request.reject(new Error('Local WebView target closed'));
    }
    pending.clear();
  });
  await new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error('WebView socket did not open')), 4500);
    ws.addEventListener('open', () => { clearTimeout(timeout); resolve(); }, { once: true });
    ws.addEventListener('error', () => { clearTimeout(timeout); reject(new Error('Local WebView socket failed')); }, { once: true });
  });
  let next = 0;
  const call = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++next;
    const timeout = setTimeout(() => {
      pending.delete(id);
      reject(new Error(`DevTools request did not finish: ${method}`));
    }, 8000);
    pending.set(id, { resolve, reject, timeout });
    ws.send(JSON.stringify({ id, method, params }));
  });
  async function evaluate(expression) {
    const { result, exceptionDetails } = await call('Runtime.evaluate', {
      expression, returnByValue: true, awaitPromise: true, userGesture: true,
    });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  }
  return {
    call, evaluate, events, id: target.id,
    click: selector => evaluate(`(() => {
      const element = document.querySelector(${JSON.stringify(selector)});
      if (!element || element.disabled || !element.getClientRects().length) throw new Error('Control unavailable');
      element.click();
      return true;
    })()`),
  };
}

async function float(context, previousId) {
  const target = await until('new native float appears in the isolated WebView', async () =>
    (await pages(context.debugPort)).find(item => item.type === 'page' && item.id !== previousId && item.title?.includes('悬浮计时')), 55000);
  const client = await connect(context, target);
  await until('float initialized', () => client.evaluate(`!!document.querySelector('#clock')?.textContent.match(/^[0-9]+:[0-9]{2}$/)`));
  return client;
}

async function workbench(context, floating) {
  await floating.click('#expand');
  await until('expanded workbench control', () => floating.evaluate(`!!document.querySelector('#show-main')?.getClientRects().length`));
  await floating.click('#show-main');
  const target = await until('workbench created', async () => (await pages(context.debugPort)).find(item =>
    item.type === 'page' && /^http:\/\/127\.0\.0\.1:\d+\/$/.test(item.url)));
  const client = await connect(context, target);
  await until('workbench initialized', () => client.evaluate(`!!window.pywebview?.api?.apply_desktop_update`));
  await client.call('Page.enable');
  return client;
}

const content = (client, selector) => client.evaluate(`document.querySelector(${JSON.stringify(selector)})?.textContent.trim()`);
const visible = (client, selector) => client.evaluate(`!!document.querySelector(${JSON.stringify(selector)})?.getClientRects().length`);
const message = (client, pattern) => until(String(pattern), async () => {
  const note = await content(client, '#updateMessage');
  return pattern.test(note) && note;
});

async function check(client, pattern) {
  await until('检查更新 is enabled', () => client.evaluate(`!document.querySelector('#updateCheck')?.disabled`));
  await client.click('#updateCheck');
  const response = await until('检查更新 returns a result', () => client.evaluate(`
    document.querySelector('#updateCheck').disabled ? '' : document.querySelector('#updateMessage').textContent.trim()
  `));
  assert.match(response, pattern);
  return response;
}

async function confirmInstall(client, accept) {
  const confirmation = new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error('安装确认框未出现')), 6000);
    client.events.set('Page.javascriptDialogOpening', async event => {
      client.events.delete('Page.javascriptDialogOpening');
      clearTimeout(timeout);
      try {
        await client.call('Page.handleJavaScriptDialog', { accept: accept && event.type === 'confirm' });
        assert.equal(event.type, 'confirm');
        assert.match(event.message, /2\.4\.1.*备份.*重新启动/);
        resolve(event.message);
      } catch (error) { reject(error); }
    });
  });
  const [text] = await Promise.all([confirmation, client.click('#updateInstall')]);
  return text;
}

async function screenshot(client, name) {
  if (!values.screenshots) return;
  await mkdir(values.screenshots, { recursive: true });
  const { data } = await client.call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  await writeFile(path.join(values.screenshots, name), Buffer.from(data, 'base64'));
  (report.screenshots ??= []).push(name);
}

const healthyFiles = {
  'data/health.json': {
    revision: 18,
    data: {
      settings: { work: 37, rest: 8, sound: false }, care: {},
      habits: [{ id: 'h1', n: '工间休息', g: '合成验收', desc: '', type: 'count', goal: 3, u: '次', freq: 'daily', week: [0, 1, 2, 3, 4, 5, 6] }],
      days: {
        '2026-12-13': { breaks: 2, values: { h1: 2 }, dry: '4', mouth: '2', lids: [1], note: 'P02 合成身体记录', habits: [], warm: false },
        '2026-12-14': { breaks: 3, values: { h1: 3 }, dry: '1', lids: [], note: 'P02 合成历史记录', habits: [], warm: false },
      },
    },
    timer: { phase: 'work', remaining: 720, deadline: null, seq: 2, message: '', event: null, parkedRemaining: null },
  },
  'desktop-window.json': { position: [240, 180], topmost: false },
  'desktop-update.json': { auto: true },
  'data/auxiliary-fixture.json': { comment: 'P02 合成档案，验证备份覆盖 data 目录' },
};

async function fileHashes(profile) {
  return Object.fromEntries(await Promise.all(Object.keys(healthyFiles).map(async filename => [filename,
    sha(await readFile(path.join(profile, filename))),
  ])));
}

async function fixtureContext(scenario) {
  const root = await mkdtemp(path.join(parent, 'slowly-p02-update-qa-'));
  const profile = path.join(root, 'profile');
  const installation = path.join(root, 'application');
  const executable = path.join(installation, exeName);
  const token = randomBytes(16).toString('hex');
  const { server, control } = releaseFixture(token);
  const web = createServer();
  const debugPort = await listen(web);
  await closeServer(web);
  const port = await listen(server);
  await Promise.all([mkdir(path.join(profile, 'data'), { recursive: true }), mkdir(installation)]);
  await Promise.all(Object.entries(healthyFiles).map(([filename, content]) => writeFile(path.join(profile, filename), JSON.stringify(content))));
  await writeFile(path.join(root, 'fixture.json'), JSON.stringify({ token, port, scenario }));
  await copyFile(oldExe, executable);
  const child = spawn(executable, ['--data-dir', profile], {
    windowsHide: true, stdio: 'ignore', env: { ...process.env,
      SLOWLY_P02_FIXTURE_ROOT: root, SLOWLY_P02_FIXTURE_TOKEN: token,
      WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-address=127.0.0.1 --remote-debugging-port=${debugPort}`,
    },
  });
  child.on('error', error => { child.launchError = error; });
  return { root, profile, executable, child, debugPort, sockets: new Set(), server, control };
}

const cleanupCommand = Buffer.from(String.raw`
$install = [IO.Path]::GetFullPath($env:SLOWLY_P02_QA_INSTALL)
$prefix = $install + [IO.Path]::DirectorySeparatorChar
Get-CimInstance -ClassName Win32_Process -Filter "Name = 'SlowlyHealth.exe' OR Name = 'update-worker.exe'" |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
`, 'utf16le').toString('base64');

async function cleanup(context, passed) {
  for (const ws of context.sockets) ws.close();
  await closeServer(context.server);
  const installation = path.dirname(context.executable);
  assert.equal(path.dirname(context.root), parent);
  assert(path.basename(context.root).startsWith('slowly-p02-update-qa-'));
  assert.equal(installation, path.join(context.root, 'application'));
  await new Promise(resolve => {
    const processProbe = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-EncodedCommand', cleanupCommand], {
      windowsHide: true, stdio: 'ignore', env: { ...process.env, SLOWLY_P02_QA_INSTALL: installation },
    });
    processProbe.once('error', resolve);
    processProbe.once('close', resolve);
  });
  if (passed) {
    assert.equal(await realpath(context.root), context.root);
    await rm(context.root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  } else {
    report.failedFixture = context.root;
    console.error(`Synthetic failed fixture retained: ${context.root}`);
  }
}

async function errorCase(context, client, mode, pattern) {
  context.control.mode = mode;
  await check(client, /发现桌面版 2\.4\.1/);
  await confirmInstall(client, true);
  const note = await message(client, pattern);
  assert.equal(sha(await readFile(context.executable)), oldSha);
  assert(context.control.events.some(event => event.mode === mode && event.url.startsWith('/assets/')));
  pass(mode, { message: note });
}

async function verify(scenario) {
  const context = await fixtureContext(scenario);
  let verified = false;
  try {
    const floating = await float(context);
    if (context.child.launchError) throw context.child.launchError;
    const automatic = await until('automatic GitHub metadata request before opening the workbench', () =>
      context.control.events.find(event => event.url === '/releases'));
    assert.equal(automatic.mode, 'available');
    pass(`${scenario}: automatic release check started before opening the workbench`);

    const client = await workbench(context, floating);
    await client.click('#updateOpen');
    await message(client, /发现桌面版 2\.4\.1/);
    assert.equal(await content(client, '#updateVersion'), `当前桌面版 ${oldVersion}`);
    assert.match(await content(client, '#updateDialog'), /最新桌面版 2\.4\.1/);
    assert.match(await content(client, '#updateNotes'), /P02 隔离验收/);
    assert.equal(await visible(client, '#updateInstall'), true);
    if (scenario === 'upgrade') {
      pass('Current version, newest desktop version and release notes ignore the higher web-only release');
      await screenshot(client, '01-发现桌面新版.png');

      context.control.mode = 'current';
      await check(client, /已是最新/);
      assert.equal(await visible(client, '#updateInstall'), false);
      pass('Manual check finds no newer desktop version');

      context.control.mode = 'offline';
      const offline = await check(client, /检查失败.*离线使用/);
      assert.equal(await visible(client, '#updateInstall'), false);
      await client.click('#updateClose');
      assert.equal(await client.evaluate(`document.querySelector('#work').value`), '37');
      await client.click('#updateOpen');
      pass('Network failure keeps the local application usable', { message: offline });

      context.control.mode = 'timeout';
      const timeout = await check(client, /检查失败.*超时/);
      assert.equal(await visible(client, '#updateInstall'), false);
      pass('Unanswered release request times out with a Chinese message', { message: timeout });

      await errorCase(context, client, 'badSignature', /操作失败.*签名/);
      await errorCase(context, client, 'corrupt', /操作失败.*完整性|操作失败.*校验/);
      await errorCase(context, client, 'interrupted', /操作失败.*下载|操作失败.*完整性|操作失败.*校验|操作失败.*网络/);

      context.control.mode = 'available';
      await check(client, /发现桌面版 2\.4\.1/);
      const requests = context.control.events.filter(event => event.url.startsWith('/assets/')).length;
      await confirmInstall(client, false);
      await delay(500);
      assert.equal(context.control.events.filter(event => event.url.startsWith('/assets/')).length, requests);
      pass('Cancelling the confirmation avoids downloading');

      await client.click('#updateClose');
      await client.click('#start');
      await until('workbench timer running', async () => /暂停/.test(await content(client, '#start')));
      await client.click('#updateOpen');
      await check(client, /发现桌面版 2\.4\.1/);
      await client.click('#updateInstall');
      await message(client, /暂停或完成后再更新/);
      assert.equal(context.control.events.filter(event => event.url.startsWith('/assets/')).length, requests);
      await screenshot(client, '02-计时中拦截更新.png');
      await client.click('#updateClose');
      await client.click('#start');
      await until('workbench timer paused', async () => !/暂停/.test(await content(client, '#start')));
      await client.click('#updateOpen');
      await check(client, /发现桌面版 2\.4\.1/);
      pass('Running timer blocks update and paused timer permits it');
    }

    const positionName = 'desktop-window.json';
    const positionFile = path.join(context.profile, positionName);
    const position = JSON.parse(await readFile(positionFile, 'utf8'));
    const before = await fileHashes(context.profile);
    await confirmInstall(client, true);
    const expectedVersion = scenario === 'rollback' ? oldVersion : newVersion;
    const expectedStatus = scenario === 'rollback' ? 'rolled-back' : 'installed';
    const result = await until('updater records its final result', async () =>
      JSON.parse(await readFile(path.join(context.profile, 'desktop-update-result.json'), 'utf8')), 90000);
    assert.equal(result.status, expectedStatus, result.message);
    assert.equal(sha(await readFile(context.executable)), scenario === 'rollback' ? oldSha : newSha);
    const after = await fileHashes(context.profile);
    for (const filename of Object.keys(before)) {
      if (filename !== positionName) assert.equal(after[filename], before[filename], `Active profile bytes changed for ${filename}`);
    }
    // The float serializes its latest native position at shutdown, before the updater takes its backup.
    assert.deepEqual(JSON.parse(await readFile(positionFile, 'utf8')), position);
    const backup = await realpath(result.backup);
    assert.equal(path.dirname(backup), path.join(context.profile, 'backup', 'desktop-updates'));
    const manifest = JSON.parse(await readFile(path.join(backup, 'files.json'), 'utf8'));
    for (const [filename, hash] of Object.entries(after)) {
      assert.equal(manifest[filename], hash);
      assert.equal(sha(await readFile(path.join(backup, 'files', filename))), hash);
    }
    if (scenario === 'rollback') {
      assert.equal(await readFile(path.join(context.root, 'simulated-startup-failure'), 'ascii'), newVersion);
    } else {
      assert.equal(await readFile(path.join(path.dirname(context.executable), path.basename(backup), 'ready'), 'ascii'), newVersion);
    }
    pass(`${scenario}: binary, synthetic record bytes, settings and stored float position verified against the backup`, {
      installedVersion: expectedVersion, updaterResult: result.status, message: result.message,
      profileFiles: after, floatPosition: position.position,
    });

    const reopenedFloat = await float(context, floating.id);
    const reopened = await workbench(context, reopenedFloat);
    await reopened.click('#updateOpen');
    await until('result with restarted version is visible in the workbench', async () =>
      (await content(reopened, '#updateVersion')) === `当前桌面版 ${expectedVersion}` &&
      (await content(reopened, '#updateDialog')).includes(result.message));
    pass(`${scenario}: restarted Windows workbench confirms version and result`);
    await screenshot(reopened, scenario === 'rollback' ? '04-新版未启动已回退.png' : '03-桌面新版安装确认.png');
    if (scenario === 'upgrade') {
      await check(reopened, /已是最新/);
      assert.equal(await visible(reopened, '#updateInstall'), false);
      pass('The installed version does not offer itself again');
    }
    await reopened.click('#updateClose');
    await reopenedFloat.click('#exit').catch(error => {
      assert.match(error.message, /target closed|socket/);
    });
    await until('restarted application exits after the float shutdown action', async () => {
      try { return !(await pages(context.debugPort)).length; }
      catch { return true; }
    });
    verified = true;
  } catch (error) {
    const log = await readFile(path.join(context.profile, 'desktop.log'), 'utf8').catch(() => '');
    if (log) report.desktopLog = log.slice(-6000);
    report.processExit = context.child.exitCode;
    report.lastFixtureRequests = context.control.events.slice(-20);
    throw error;
  } finally {
    await cleanup(context, verified);
  }
}

try {
  for (const scenario of values.scenario ? [values.scenario] : ['upgrade', 'rollback']) await verify(scenario);
  report.status = 'passed';
} catch (error) {
  report.status = 'failed';
  report.error = error.stack;
  process.exitCode = 1;
  console.error(error.stack);
} finally {
  report.finished = new Date().toISOString();
  await mkdir(values.out, { recursive: true });
  await writeFile(path.join(values.out, 'p02-windows-update-fixture.json'), JSON.stringify(report, null, 2) + '\n');
}

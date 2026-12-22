import assert from 'node:assert/strict';
import { execFile, spawn } from 'node:child_process';
import { createHash, randomBytes } from 'node:crypto';
import { access, copyFile, mkdir, mkdtemp, readFile, realpath, rm, unlink, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { parseArgs, promisify } from 'node:util';
import { fileURLToPath } from 'node:url';
import { queryWindows, runQaInstaller, uninstallExecutable, uninstallQaFixture, verifyQaPackage } from './setup_qa_common.mjs';

// Fixture mode uses the QA hook. Official mode downloads signed GitHub releases.
const { values } = parseArgs({ options: {
  old: { type: 'string' }, new: { type: 'string' }, signature: { type: 'string' },
  out: { type: 'string' }, screenshots: { type: 'string' }, scenario: { type: 'string' },
  official: { type: 'string' }, session: { type: 'string' }, python: { type: 'string' },
  'from-version': { type: 'string' }, 'to-version': { type: 'string' },
  'expect-sqlite-migration': { type: 'boolean' }, 'expect-diary': { type: 'boolean' },
  p03: { type: 'boolean' }, p04: { type: 'boolean' }, p05: { type: 'boolean' },
  'formal-old': { type: 'string' }, 'acceptance-exe': { type: 'string' },
  'fixture-installer': { type: 'string' },
  'official-installer': { type: 'string' },
} });
assert(process.platform === 'win32' && typeof WebSocket === 'function', 'Use Windows with Node 22+, or Node 20 --experimental-websocket');
assert(values.out, 'Provide --out');
const official = values.official;
const direct = official === 'direct';
const expectMigration = values['expect-sqlite-migration'];
const expectDiary = values['expect-diary'];
const directOptions = [values['from-version'], values['to-version'], expectMigration, expectDiary];
const p03 = values.p03 === true;
const p04 = values.p04 === true;
const p05 = values.p05 === true;
const fixtureInstaller = values['fixture-installer'];
const officialInstaller = values['official-installer'];
assert(!fixtureInstaller || (!official && p05), 'Installer scenarios use only the synthetic P05 fixture');
assert(!officialInstaller || (direct && expectDiary && !expectMigration),
  'Use --official-installer with an existing SQLite/diary release in --official direct --expect-diary mode');
const setupAssetName = 'SlowlyHealth-Setup.exe';
assert([p03, p04, p05].filter(Boolean).length <= 1, 'Select one fixture stage');
const stageName = p05 ? 'P05' : p04 ? 'P04' : p03 ? 'P03' : 'P02';
const existingSqlite = p04 || p05;
const fixtureScenarios = {
  P02: ['upgrade', 'rollback'],
  P03: ['upgrade', 'rollback-before-migration', 'rollback-after-migration'],
  P04: ['upgrade', 'rollback-after-profile-write'],
  P05: ['upgrade', 'rollback-after-profile-write'],
}[stageName];
if (official) {
  assert(values.python, 'Official mode requires --python');
  assert(!(values.old || values.new || values.signature || values.scenario || p03 || p04 || p05 || values['formal-old'] || values['acceptance-exe']),
    'Official mode obtains all assets from GitHub');
  if (direct) {
    const semver = /^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$/;
    const [from, to] = directOptions;
    assert(from && to && semver.test(from) && semver.test(to) && !values.session,
      'Use --official direct with --from-version, --to-version and --python');
    assert(from.localeCompare(to, 'en', { numeric: true }) < 0, 'Direct target must be newer than the baseline');
  } else {
    assert(['first', 'upgrade'].includes(official) && values.session, 'Use --official first|upgrade with --session and --python');
  }
} else {
  assert(values.old && values.new && values.signature, 'Provide --old, --new and --signature');
  assert(!values.scenario || fixtureScenarios.includes(values.scenario), 'Unknown fixture scenario');
  assert(!(values['formal-old'] || values['acceptance-exe']) || (p03 && values['formal-old'] && values['acceptance-exe']),
    'Formal baseline validation requires both EXEs in the P03 harness');
}
assert(direct || !directOptions.some(Boolean), 'Version and feature flags require --official direct');

const [oldVersion, newVersion] = direct ? directOptions :
  { P02: ['2.4.0', '2.4.1'], P03: ['2.4.1', '2.5.0'], P04: ['2.5.0', '2.6.0'], P05: ['2.6.0', '2.7.0'] }[stageName];
const versionPattern = newVersion.replaceAll('.', '\\.');
const candidatePattern = new RegExp(`发现桌面版 ${versionPattern}`);
const releasesUrl = 'https://github.com/qinjin0321-dot/Slowly-Health/releases';
const exeName = 'SlowlyHealth.exe';
const sigName = `${exeName}.sig`;
const parent = await realpath(tmpdir());
const oldExe = !official && await realpath(values.old);
const [oldBytes, newBytes, signature] = official ? [] : await Promise.all([readFile(oldExe), readFile(values.new), readFile(values.signature)]);
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const oldSha = !official && sha(oldBytes);
const newSha = !official && sha(newBytes);
if (!official) assert.notEqual(oldSha, newSha, 'Two different fixture programs are required');
if (fixtureInstaller) await verifyQaPackage(fixtureInstaller);
const report = {
  status: 'running', started: new Date().toISOString(),
  builds: official ? {} : { [oldVersion]: oldSha, [newVersion]: newSha },
  method: official ? 'Published GitHub Releases, Windows RSA verification, WebView2 DevTools, synthetic profile' :
    'Two PyInstaller Windows EXEs, WebView2 DevTools, loopback HTTP fixture, synthetic Windows desktop profile',
  scope: official ? 'Uses the production updater to discover, download, verify and relaunch against the real GitHub repository.' :
    'Uses the production updater and Windows RSA verification to replace and relaunch an actual EXE. Release metadata and assets come from a loopback GitHub fixture.',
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
  const binaries = [[exeName, executable], [sigName, sig]];
  if (fixtureInstaller) binaries.push([setupAssetName, Buffer.from('Unused third release asset for the installation fixture')]);
  return {
    tag_name: tag, draft: false, prerelease: false, html_url: `${releasesUrl}/tag/${tag}`,
    body: `${stageName} 隔离验收 · 桌面版 ${version}\n验证完整 Windows 程序更新与本机备份。`,
    assets: binaries.map(([name, bytes]) => ({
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

async function check(client, pattern, timeout) {
  await until('检查更新 is enabled', () => client.evaluate(`!document.querySelector('#updateCheck')?.disabled`));
  await client.click('#updateCheck');
  const response = await until('检查更新 returns a result', () => client.evaluate(`
    document.querySelector('#updateCheck').disabled ? '' : document.querySelector('#updateMessage').textContent.trim()
  `), timeout);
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
        assert.match(event.message, new RegExp(`${versionPattern}.*备份.*重新启动`));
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
  const startingFiles = structuredClone(healthyFiles);
  if (existingSqlite) startingFiles['data/health.json'].data.habitGroups = ['合成验收', '合成空分组'];
  await Promise.all(Object.entries(startingFiles).map(([filename, content]) => writeFile(path.join(profile, filename), JSON.stringify(content))));
  await writeFile(path.join(root, 'fixture.json'), JSON.stringify({ token, port, scenario, stage: stageName }));
  try {
    if (fixtureInstaller) {
      await runQaInstaller(fixtureInstaller, root, installation, path.join(root, 'qa-setup.log'));
      assert.equal(sha(await readFile(executable)), oldSha);
      await uninstallExecutable(installation);
      pass(`${scenario}: Inno Setup installed the original executable into the disposable application directory`);
    } else {
      await copyFile(oldExe, executable);
    }
  } catch (error) {
    await closeServer(server);
    throw error;
  }
  const env = { ...process.env,
      SLOWLY_HEALTH_INSTANCE_ISOLATED: '1',
      SLOWLY_P02_FIXTURE_ROOT: root, SLOWLY_P02_FIXTURE_TOKEN: token,
      WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-address=127.0.0.1 --remote-debugging-port=${debugPort}`,
  };
  const child = spawn(executable, ['--data-dir', profile], { windowsHide: true, stdio: 'ignore', env });
  child.on('error', error => { child.launchError = error; });
  return { root, profile, executable, child, debugPort, sockets: new Set(), server, control, env };
}

const cleanupCommand = Buffer.from(String.raw`
$install = [IO.Path]::GetFullPath($env:SLOWLY_P02_QA_INSTALL)
$prefix = $install + [IO.Path]::DirectorySeparatorChar
Get-CimInstance -ClassName Win32_Process -Filter "Name = 'SlowlyHealth.exe' OR Name = 'update-worker.exe'" |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
`, 'utf16le').toString('base64');

async function cleanup(context, passed, preserve = false) {
  for (const ws of context.sockets) ws.close();
  if (context.server) await closeServer(context.server);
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
  if (context.server && fixtureInstaller && passed) {
    const archives = await fileHashes(context.profile);
    const database = path.join(context.profile, 'data', 'health.sqlite3');
    const databaseHash = sha(await readFile(database));
    await uninstallQaFixture(context.root, installation, path.join(context.root, 'qa-uninstall.log'));
    await assert.rejects(access(context.executable), error => error.code === 'ENOENT');
    assert.deepEqual(await fileHashes(context.profile), archives);
    assert.equal(sha(await readFile(database)), databaseHash);
    pass('Installer uninstalls the replaced executable and preserves its SQLite database and synthetic profile');
  }
  if (context.ownsOfficialSetup) {
    const archives = passed ? await fileHashes(context.profile) : null;
    await uninstallQaFixture(context.root, installation, path.join(context.root, 'qa-uninstall.log'));
    if (passed) {
      await assert.rejects(access(context.executable), error => error.code === 'ENOENT');
      assert.deepEqual(await setupRegistration(), []);
      assert.deepEqual(await fileHashes(context.profile), archives);
      assert.equal(sha(await readFile(path.join(context.profile, 'data', 'health.sqlite3'))), context.sqliteBeforeUninstall);
      pass('Windows uninstall removes the updated program and registration while retaining the complete synthetic SQLite archive');
    }
  }
  if (passed && !preserve) {
    assert.equal(await realpath(context.root), context.root);
    await rm(context.root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  } else if (!passed) {
    report.failedFixture = official ? path.basename(context.root) : context.root;
    console.error(`Synthetic failed fixture retained: ${context.root}`);
  }
}

async function errorCase(context, client, mode, pattern) {
  context.control.mode = mode;
  await check(client, candidatePattern);
  await confirmInstall(client, true);
  const note = await message(client, pattern);
  assert.equal(sha(await readFile(context.executable)), oldSha);
  assert(context.control.events.some(event => event.mode === mode && event.url.startsWith('/assets/')));
  pass(mode, { message: note });
}

async function dataApi(client, action, payload = {}) {
  return client.evaluate(`updateApi(${JSON.stringify('/api/data/' + action)}, ${JSON.stringify(payload)})`);
}

async function updateSyntheticRecord(client, state, day, note) {
  const data = structuredClone(state.data);
  data.days[day] = { ...data.days['2026-12-13'], note };
  return client.evaluate(`updateApi('/api/save', ${JSON.stringify({ revision: state.revision, data })})`);
}

async function desktopState(client) {
  return client.evaluate(`fetch('/api/state').then(response => response.json())`);
}

async function exerciseStorage(context, client) {
  await client.click('#tab-privacy');
  await until('SQLite privacy panel refreshes', async () => /SQLite/.test(await content(client, '#privacyStorage')));
  const info = await dataApi(client, 'info');
  assert.equal(info.storage, 'SQLite');
  assert.equal(info.stats.days, 2);
  assert.equal(info.stats.rests, 5);
  assert(info.backups.some(backup => backup.reason === 'migration'));
  assert.equal((await dataApi(client, 'check')).ok, true);
  await screenshot(client, '05-数据与隐私.png');
  await client.click('#privacyBackup');
  const saved = await until('manual backup appears', async () =>
    (await dataApi(client, 'info')).backups.find(backup => backup.reason === 'manual'));
  const current = (await dataApi(client, 'export')).record;
  await updateSyntheticRecord(client, current, '2026-12-15', '等待恢复的合成记录');
  const preview = await dataApi(client, 'restore-preview', { id: saved.id });
  assert.equal(preview.stats.days, 2);
  const restored = await dataApi(client, 'restore', { id: preview.id, token: preview.token });
  assert.equal(restored.ok, true);
  const result = (await dataApi(client, 'export')).record;
  assert.deepEqual(result.data, current.data);
  assert.equal(result.timer.deadline, null);
  assert((await dataApi(client, 'info')).backups.some(backup => backup.reason === 'before-restore'));
  await updateSyntheticRecord(client, result, '2026-12-15', '新版写入的合成身体记录');
  assert.equal((await dataApi(client, 'export')).record.data.days['2026-12-15'].note, '新版写入的合成身体记录');
  assert.equal(JSON.parse(await readFile(path.join(context.profile, 'data', 'health.json'), 'utf8'))
    .data.days['2026-12-15'].note, '新版写入的合成身体记录');
  pass('SQLite panel, statistics, full export, integrity, manual backup and verified restore on the updated EXE');
}

async function stopFloat(floating, context) {
  await floating.click('#exit').catch(error => assert.match(error.message, /target closed|socket/));
  await until('isolated application closes after the float exit action', async () => {
    try { return !(await pages(context.debugPort)).length; }
    catch { return true; }
  });
}

async function showFixtureVersion(context, executable, version) {
  await until(`installation can be switched to ${version}`, async () => {
    await copyFile(executable, context.executable);
    return true;
  });
  const child = spawn(context.executable, ['--data-dir', context.profile, '--no-update-check'], {
    windowsHide: true, stdio: 'ignore', env: context.env,
  });
  child.on('error', error => { child.launchError = error; });
  const floating = await float(context);
  if (child.launchError) throw child.launchError;
  const client = await workbench(context, floating);
  const state = await desktopState(client);
  assert.equal(state.version, version);
  return { floating, client, state };
}

async function verifyLegacyReturn(context) {
  const legacy = await showFixtureVersion(context, oldExe, oldVersion);
  assert.equal(legacy.state.data.days['2026-12-15'].note, '新版写入的合成身体记录');
  await updateSyntheticRecord(legacy.client, legacy.state, '2026-12-17', '回到旧版后写入的合成记录');
  await stopFloat(legacy.floating, context);
  const reused = await showFixtureVersion(context, values.new, newVersion);
  assert.equal(reused.state.data.days['2026-12-15'].note, '新版写入的合成身体记录');
  assert.equal(reused.state.data.days['2026-12-17'].note, '回到旧版后写入的合成记录');
  await stopFloat(reused.floating, context);
  pass('Older EXE reopens new P03 records and P03 preserves subsequent legacy writes');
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
    await message(client, candidatePattern);
    assert.equal(await content(client, '#updateVersion'), `当前桌面版 ${oldVersion}`);
    assert.match(await content(client, '#updateDialog'), new RegExp(`最新桌面版 ${versionPattern}`));
    assert((await content(client, '#updateNotes')).includes(`${stageName} 隔离验收`));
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
      await check(client, candidatePattern);
      const requests = context.control.events.filter(event => event.url.startsWith('/assets/')).length;
      await confirmInstall(client, false);
      await delay(500);
      assert.equal(context.control.events.filter(event => event.url.startsWith('/assets/')).length, requests);
      pass('Cancelling the confirmation avoids downloading');

      await client.click('#updateClose');
      await client.click('#start');
      await until('workbench timer running', async () => /暂停/.test(await content(client, '#start')));
      await client.click('#updateOpen');
      await check(client, candidatePattern);
      await client.click('#updateInstall');
      await message(client, /暂停或完成后再更新/);
      assert.equal(context.control.events.filter(event => event.url.startsWith('/assets/')).length, requests);
      await screenshot(client, '02-计时中拦截更新.png');
      await client.click('#updateClose');
      await client.click('#start');
      await until('workbench timer paused', async () => !/暂停/.test(await content(client, '#start')));
      await client.click('#updateOpen');
      await check(client, candidatePattern);
      pass('Running timer blocks update and paused timer permits it');
    }

    const positionName = 'desktop-window.json';
    const positionFile = path.join(context.profile, positionName);
    const position = JSON.parse(await readFile(positionFile, 'utf8'));
    if (p05) {
      const form = {
        recordedAt: '2026-12-13T12:00', body: '合成升级日记',
        bodyDelta: { ops: [{ insert: '合成升级日记', attributes: { bold: true } }, { insert: '\n' }] },
      };
      await client.evaluate(`updateApi('/api/mood/save', ${JSON.stringify(form)})`);
    }
    const sqliteBaseline = existingSqlite ? (await dataApi(client, 'export')).record : null;
    const before = await fileHashes(context.profile);
    await confirmInstall(client, true);
    const rolledBack = scenario.startsWith('rollback');
    const expectedVersion = rolledBack ? oldVersion : newVersion;
    const expectedStatus = rolledBack ? 'rolled-back' : 'installed';
    const result = await until('updater records its final result', async () =>
      JSON.parse(await readFile(path.join(context.profile, 'desktop-update-result.json'), 'utf8')), 90000);
    assert.equal(result.status, expectedStatus, result.message);
    assert.equal(sha(await readFile(context.executable)), rolledBack ? oldSha : newSha);
    if (fixtureInstaller) {
      assert(!context.control.events.some(event => event.url.includes(setupAssetName)));
      await uninstallExecutable(path.dirname(context.executable));
      pass(`${scenario}: release offers a Setup attachment while updating the installed application executable in place`);
    }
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
    if (rolledBack) {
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
    await screenshot(reopened, p03 && rolledBack ? `${scenario}.png` :
      rolledBack ? '04-新版未启动已回退.png' : '03-桌面新版安装确认.png');
    if (scenario === 'upgrade') {
      await check(reopened, /已是最新/);
      assert.equal(await visible(reopened, '#updateInstall'), false);
      pass('The installed version does not offer itself again');
    }
    await reopened.click('#updateClose');
    if (p03) {
      const database = path.join(context.profile, 'data', 'health.sqlite3');
      const databasePresent = await access(database).then(() => true, () => false);
      assert.equal(databasePresent, scenario !== 'rollback-before-migration');
      pass(`${scenario}: migration boundary and legacy snapshot verified`, { databasePresent });
      if (!rolledBack) await exerciseStorage(context, reopened);
    }
    if (existingSqlite) {
      const sqlite = 'data/health.sqlite3';
      assert.match(manifest[sqlite], /^[0-9a-f]{64}$/);
      assert.equal(sha(await readFile(path.join(backup, 'files', sqlite))), manifest[sqlite]);
      const exported = (await dataApi(reopened, 'export')).record;
      assert.equal(exported.revision, sqliteBaseline.revision);
      assert.deepEqual(exported.data, sqliteBaseline.data);
      assert.deepEqual(exported.data.habitGroups, ['合成验收', '合成空分组']);
      assert.equal(exported.timer.deadline, null);
      assert.equal(exported.timer.remaining, sqliteBaseline.timer.remaining);
      assert.equal((await dataApi(reopened, 'check')).ok, true);
      pass(`${scenario}: verified SQLite snapshot, historical data, habit groups, paused timer and database integrity`);
    }
    if (p05) {
      const journal = await reopened.evaluate(`updateApi('/api/mood/list', {})`);
      assert.equal(journal.entries.length, 1);
      assert.equal(journal.entries[0].body, '合成升级日记');
      assert(journal.entries[0].bodyDelta.ops.some(op => op.attributes?.bold));
      if (!rolledBack) {
        assert((await reopened.evaluate(`updateApi('/api/health/list', {})`)).indicators.length > 0);
      }
      pass(`${scenario}: rich diary survives and the selected health profile version starts cleanly`);
    }
    await stopFloat(reopenedFloat, context);
    if (p03 && !rolledBack) await verifyLegacyReturn(context);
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

const downloadOfficialRelease = String.raw`
import json
import sys
from pathlib import Path

from desktop_build import TRUSTED_RELEASE_KEYS
from desktop_update import (EXE_NAME, MAX_EXE_BYTES, OFFICIAL_REPO, SIGNATURE_NAME, download_asset,
                            exact_asset, signed_payload, verify_signature)
from launcher import open_remote, read_remote
from tools.desktop_release_artifact import read_artifact

version, destination = sys.argv[1:]
tag = f'desktop-v{version}'
api = f'https://api.github.com/repos/{OFFICIAL_REPO}/releases'
release = json.loads(read_remote(f'{api}/tags/{tag}'))
if release.get('tag_name') != tag or release.get('draft') is not False or release.get('prerelease') is not False:
    raise ValueError(f'The public stable GitHub release {tag} is unavailable')
package = exact_asset(release, tag, EXE_NAME, MAX_EXE_BYTES)
signature = exact_asset(release, tag, SIGNATURE_NAME, 1024)
setup = exact_asset(release, tag, 'SlowlyHealth-Setup.exe', MAX_EXE_BYTES)
if not package or not signature or len(release['assets']) != (3 if setup else 2):
    raise ValueError(f'The released attachments for {tag} are invalid')
legacy = json.loads(read_remote(f'{api}/latest'))
if legacy.get('tag_name') != 'v2.3.1' or [asset['name'] for asset in legacy['assets']] != ['slowly-health.html']:
    raise ValueError('The prior web Release or its Latest status has changed')
path = Path(destination)
path.mkdir(parents=True, exist_ok=False)
download_asset(signature, open_remote, path / SIGNATURE_NAME)
if not verify_signature(signed_payload(version, package.size, package.digest),
                        (path / SIGNATURE_NAME).read_bytes(), TRUSTED_RELEASE_KEYS):
    raise ValueError(f'Windows CNG rejected the signature on {tag}')
download_asset(package, open_remote, path / EXE_NAME)
artifact = read_artifact(path / EXE_NAME, version, production_public_keys=Path('desktop_release_keys.json'))
if artifact['digest'] != package.digest:
    raise ValueError(f'The verified executable does not match the published SHA-256 for {tag}')
print(json.dumps({'tag': tag, 'releaseUrl': release['html_url'], 'sha256': artifact['digest'],
                  'signatureSha256': signature.digest, 'releaseNotes': release.get('body') or '',
                  'setupSha256': setup.digest if setup else None,
                  'webLatest': legacy['tag_name']}))
`;

async function officialAsset(root, version) {
  const download = await mkdtemp(path.join(root, `github-${version}-`));
  const folder = path.join(download, 'release');
  let stdout;
  try {
    ({ stdout } = await promisify(execFile)(values.python, ['-X', 'utf8', '-c', downloadOfficialRelease, version, folder], {
      cwd: fileURLToPath(new URL('..', import.meta.url)), windowsHide: true, timeout: 240000, maxBuffer: 1024 * 1024,
    }));
  } catch (error) {
    const lastLine = error.stderr?.trim().split('\n').at(-1)?.trim();
    throw new Error(`Could not verify public GitHub release desktop-v${version}: ${lastLine || error.code || 'download failed'}`);
  }
  const metadata = JSON.parse(stdout);
  assert.equal(metadata.releaseUrl, `${releasesUrl}/tag/desktop-v${version}`);
  report.builds[version] = metadata;
  pass(`${metadata.tag}: official GitHub assets, Windows signature and unchanged web Latest verified`);
  return { ...metadata, executable: path.join(folder, exeName) };
}

async function launchOfficial(root, noUpdateCheck = false) {
  const profile = path.join(root, 'profile');
  const executable = path.join(root, 'application', exeName);
  const reservation = createServer();
  const debugPort = await listen(reservation);
  await closeServer(reservation);
  const args = ['--data-dir', profile];
  if (noUpdateCheck) args.push('--no-update-check');
  const child = spawn(executable, args, {
    windowsHide: true, stdio: 'ignore', env: { ...process.env,
      SLOWLY_HEALTH_INSTANCE_ISOLATED: '1',
      WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-address=127.0.0.1 --remote-debugging-port=${debugPort}`,
    },
  });
  child.on('error', error => { child.launchError = error; });
  return { root, profile, executable, child, debugPort, sockets: new Set() };
}

async function verifyFormalMigration() {
  const root = await mkdtemp(path.join(parent, 'slowly-p02-update-qa-'));
  const profile = path.join(root, 'profile');
  const installation = path.join(root, 'application');
  const executable = path.join(installation, exeName);
  const formal = await readFile(values['formal-old']);
  assert.equal(sha(formal), 'f904128a8a7eb14bcf3c327b47948e26d3f6fea6a7f008d56d5d1cdb9808b96e');
  await Promise.all([mkdir(installation), mkdir(path.join(profile, 'data'), { recursive: true })]);
  await Promise.all(Object.entries(healthyFiles).map(([filename, content]) =>
    writeFile(path.join(profile, filename), JSON.stringify(content), { flag: 'wx' })));
  await writeFile(executable, formal, { flag: 'wx' });
  let context = await launchOfficial(root, true);
  let passed = false;
  try {
    let floating = await float(context);
    let workbenchClient = await workbench(context, floating);
    const original = await desktopState(workbenchClient);
    assert.equal(original.version, '2.4.1');
    assert.equal(original.data.days['2026-12-13'].note, 'P02 合成身体记录');
    await stopFloat(floating, context);
    await until('the official baseline EXE exits', () => context.child.exitCode === 0);
    await cleanup(context, true, true);
    await copyFile(values['acceptance-exe'], executable);
    context = await launchOfficial(root, true);
    floating = await float(context);
    workbenchClient = await workbench(context, floating);
    const upgraded = await desktopState(workbenchClient);
    assert.equal(upgraded.version, newVersion);
    assert.equal(upgraded.dataManagement, true);
    assert.deepEqual(upgraded.data, original.data);
    assert.equal(upgraded.timer.remaining, original.timer.remaining);
    const summary = await dataApi(workbenchClient, 'info');
    assert(summary.backups.some(backup => backup.reason === 'migration'));
    assert.equal((await dataApi(workbenchClient, 'check')).ok, true);
    await stopFloat(floating, context);
    pass('Downloaded official 2.4.1 EXE profile migrates when started with the clean 2.5.0 candidate', {
      baselineSha256: sha(formal), version: upgraded.version, days: summary.stats.days,
    });
    passed = true;
  } finally {
    await cleanup(context, passed);
  }
}

async function closeOfficial(context, floating, client) {
  await client.click('#updateClose');
  await floating.click('#exit').catch(error => assert.match(error.message, /target closed|socket/));
  await until('the isolated application closes after the float exit action', async () => {
    try { return !(await pages(context.debugPort)).length; }
    catch { return true; }
  });
}

async function setupRegistration() {
  return queryWindows(String.raw`
    $id = '{D2E50573-4B9F-4E6C-BD3C-656BE019452A}_is1'
    $keys = @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
      'HKCU:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall')
    $matches = @($keys | ForEach-Object {
      $entry = Join-Path $_ $id
      if (Test-Path -LiteralPath $entry) {
        Get-ItemProperty -LiteralPath $entry | Select-Object InstallLocation, UninstallString, DisplayVersion
      }
    })
    ConvertTo-Json -InputObject $matches -Compress
  `);
}

async function setupEntries(installation) {
  const registration = await setupRegistration();
  assert.equal(registration.length, 1, 'Expected one disposable HKCU uninstall entry');
  assert.equal(path.normalize(registration[0].InstallLocation).replace(/[\\/]+$/, ''), installation);
  const uninstaller = await uninstallExecutable(installation);
  assert(registration[0].UninstallString.toLowerCase().includes(uninstaller.toLowerCase()));
  const shortcuts = await Promise.all(['Desktop', 'StartMenu'].map(async folder => {
    const shortcut = path.join(installation, 'qa-shell', folder, '慢一点 安装测试.lnk');
    const link = await queryWindows(`
      [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
      $link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:SLOWLY_SETUP_QA_SHORTCUT)
      $link | Select-Object TargetPath, Arguments | ConvertTo-Json -Compress
    `, { SLOWLY_SETUP_QA_SHORTCUT: shortcut });
    assert.equal(link.TargetPath, path.join(installation, exeName));
    assert.equal(link.Arguments, '', `Unexpected arguments on ${folder} shortcut`);
    return [folder, sha(await readFile(shortcut))];
  }));
  return { registration: registration[0], shortcuts: Object.fromEntries(shortcuts), uninstaller: sha(await readFile(uninstaller)) };
}

async function verifyOfficial() {
  const first = official === 'first';
  const freshProfile = first || direct;
  if (first) {
    const existing = await access(values.session).then(() => true, error => {
      if (error.code === 'ENOENT') return false;
      throw error;
    });
    assert(!existing, 'An official first-install session already exists. Keep it for --official upgrade.');
  }
  const stored = freshProfile ? null : JSON.parse(await readFile(values.session, 'utf8'));
  const root = freshProfile ? await mkdtemp(path.join(parent, 'slowly-p02-update-qa-')) : stored.root;
  assert.equal(path.dirname(root), parent);
  assert(path.basename(root).startsWith('slowly-p02-update-qa-'));
  assert.equal(await realpath(root), root);
  const installation = path.join(root, 'application');
  const executable = path.join(installation, exeName);
  const profile = path.join(root, 'profile');
  let context;
  let ownsOfficialSetup = false;
  let installEntries;
  let verified = false;
  try {
    if (freshProfile) {
      const original = await officialAsset(root, oldVersion);
      await mkdir(path.join(profile, 'data'), { recursive: true });
      await Promise.all(Object.entries(healthyFiles).map(([filename, content]) =>
        writeFile(path.join(profile, filename), JSON.stringify(content), { flag: 'wx' })));
      if (officialInstaller) {
        const setup = await verifyQaPackage(officialInstaller);
        assert([oldVersion, `${oldVersion}.0`].includes(setup.version), 'The test Setup must describe the old version');
        assert.deepEqual(await setupRegistration(), [], 'Clear existing installer QA registration before starting another test');
        await runQaInstaller(setup.executable, root, installation, path.join(root, 'qa-setup.log'));
        ownsOfficialSetup = true;
        assert.equal(sha(await readFile(executable)), original.sha256, 'Setup installed the exact signed old public executable');
        installEntries = await setupEntries(installation);
        report.method = 'Real Inno Setup in a disposable Windows namespace, real GitHub Releases, Windows RSA verification and WebView2';
        report.setup = { oldVersion, sha256: sha(await readFile(setup.executable)), payloadSha256: original.sha256 };
        pass('Old official release installed from a QA Setup with working desktop, Start menu and uninstall entries');
      } else {
        await mkdir(installation);
        await copyFile(original.executable, executable);
      }
    } else {
      assert.deepEqual(await fileHashes(profile), stored.profileFiles, 'Use the same synthetic profile from the first official launch');
      assert.equal(sha(await readFile(executable)), stored.release.sha256, 'Use the original GitHub download for the update');
      report.builds[oldVersion] = stored.release;
    }
    if (!first) await officialAsset(root, newVersion);

    context = await launchOfficial(root);
    context.ownsOfficialSetup = ownsOfficialSetup;
    const floating = await float(context);
    if (context.child.launchError) throw context.child.launchError;
    const client = await workbench(context, floating);
    const offeredVersion = first ? oldVersion : newVersion;
    const detected = await until('automatic release check records an official result without clicking Check', async () => {
      const state = await client.evaluate(`fetch('/api/state').then(response => response.json())`);
      return state.desktopUpdate?.latestVersion === offeredVersion && state.desktopUpdate;
    }, 55000);
    assert.equal(detected.currentVersion, oldVersion);
    assert.equal(detected.available, !first);
    assert.equal(detected.releaseUrl, report.builds[offeredVersion].releaseUrl);
    pass(`Startup automatically found official ${offeredVersion}`, { message: detected.message });

    await client.click('#updateOpen');
    const pattern = first ? /已是最新/ : candidatePattern;
    await message(client, pattern);
    const manual = await check(client, pattern, 55000);
    assert.equal(await content(client, '#updateVersion'), `当前桌面版 ${oldVersion}`);
    assert.match(await content(client, '#updateDialog'), new RegExp(`最新桌面版 ${offeredVersion.replaceAll('.', '\\.')}`));
    assert.equal(await content(client, '#updateNotes'), report.builds[offeredVersion].releaseNotes.trim());
    assert.equal(await visible(client, '#updateInstall'), !first);
    pass('Manual check and GitHub release notes verified', { message: manual });
    await screenshot(client, direct ? `正式版${oldVersion}-发现${newVersion}.png` :
      first ? '正式版240-已是最新.png' : '正式版240-发现241.png');

    if (first) {
      await closeOfficial(context, floating, client);
      await until('the downloaded EXE has ended cleanly', () => context.child.exitCode === 0);
      const state = { root, release: report.builds[oldVersion], profileFiles: await fileHashes(profile) };
      await writeFile(values.session, JSON.stringify(state, null, 2) + '\n', { flag: 'wx' });
      pass('Downloaded 2.4.0 starts and preserves the synthetic profile for online upgrade', { profileFiles: state.profileFiles });
    } else {
      const syntheticDiary = '正式在线升级合成日记';
      let diaryBefore;
      if (ownsOfficialSetup) {
        const entry = {
          recordedAt: '2026-12-13T12:00', body: syntheticDiary,
          bodyDelta: { ops: [{ insert: syntheticDiary, attributes: { bold: true } }, { insert: '\n' }] },
        };
        await client.evaluate(`updateApi('/api/mood/save', ${JSON.stringify(entry)})`);
        diaryBefore = (await client.evaluate(`updateApi('/api/mood/list', {})`)).entries;
        assert.equal(diaryBefore.length, 1);
        assert.equal((await dataApi(client, 'info')).storage, 'SQLite');
        assert.equal((await dataApi(client, 'check')).ok, true);
      }
      const original = direct ? await desktopState(client) : null;
      if (direct) {
        assert.equal(original.version, oldVersion);
        assert.equal(original.data.days['2026-12-13'].note, 'P02 合成身体记录');
        assert.equal(original.data.days['2026-12-14'].values.h1, 3);
        assert.equal(original.timer.running, false, 'The seeded work timer must be paused before installing');
        if (expectMigration) {
          assert(!original.dataManagement);
          await assert.rejects(access(path.join(profile, 'data', 'health.sqlite3')), { code: 'ENOENT' });
        }
      }
      const positionFile = path.join(profile, 'desktop-window.json');
      const position = JSON.parse(await readFile(positionFile, 'utf8'));
      const before = await fileHashes(profile);
      await confirmInstall(client, true);
      const result = await until('official online updater finishes the actual Windows replacement', async () =>
        JSON.parse(await readFile(path.join(profile, 'desktop-update-result.json'), 'utf8')), 180000);
      assert.equal(result.status, 'installed', result.message);
      assert.equal(sha(await readFile(executable)), report.builds[newVersion].sha256, 'Installed EXE equals authentic GitHub attachment');
      const after = await fileHashes(profile);
      for (const filename of Object.keys(before)) {
        if (filename === 'desktop-window.json' || (expectMigration && filename === 'data/health.json')) continue;
        assert.equal(after[filename], before[filename], filename);
      }
      assert.deepEqual(JSON.parse(await readFile(positionFile, 'utf8')), position);
      const backup = await realpath(result.backup);
      assert.equal(path.dirname(backup), path.join(profile, 'backup', 'desktop-updates'));
      const manifest = JSON.parse(await readFile(path.join(backup, 'files.json'), 'utf8'));
      for (const [filename, hash] of Object.entries(direct ? before : after)) {
        const backupBytes = await readFile(path.join(backup, 'files', filename));
        assert.equal(sha(backupBytes), manifest[filename], filename);
        if (direct && filename === 'desktop-window.json') {
          // The old app flushes native placement on exit and can reformat the JSON.
          assert.deepEqual(JSON.parse(backupBytes), position);
        } else {
          assert.equal(manifest[filename], hash, filename);
        }
      }
      if (ownsOfficialSetup) {
        const database = 'data/health.sqlite3';
        assert.match(manifest[database], /^[a-f0-9]{64}$/);
        assert.equal(sha(await readFile(path.join(backup, 'files', database))), manifest[database]);
      }
      assert.equal(await readFile(path.join(installation, path.basename(backup), 'ready'), 'ascii'), newVersion);
      pass('Online installation uses the exact published EXE, preserves float position and backs up the previous profile', {
        before, after, installedSha256: report.builds[newVersion].sha256, floatPosition: position.position,
        updaterResult: result.status, message: result.message,
      });

      const reopenedFloat = await float(context, floating.id);
      const reopened = await workbench(context, reopenedFloat);
      if (ownsOfficialSetup) {
        assert.deepEqual(await setupEntries(installation), installEntries);
        assert.equal((await dataApi(reopened, 'info')).storage, 'SQLite');
        assert.equal((await dataApi(reopened, 'check')).ok, true);
        pass('In-place GitHub update preserves both program shortcuts, the Windows uninstall entry and SQLite integrity');
      }
      await reopened.click('#updateOpen');
      await until('restarted application reports installed version and update result', async () =>
        (await content(reopened, '#updateVersion')) === `当前桌面版 ${newVersion}` &&
        (await content(reopened, '#updateDialog')).includes(result.message));
      const latest = await check(reopened, /已是最新/, 55000);
      assert.equal(await visible(reopened, '#updateInstall'), false);
      pass(`Restarted ${newVersion} verifies official status again and offers no duplicate installation`, { message: latest });
      await screenshot(reopened, direct ? `正式版${newVersion}-在线更新成功.png` : '正式版241-在线更新成功.png');
      if (direct) {
        const upgraded = await desktopState(reopened);
        assert.equal(upgraded.version, newVersion);
        assert.deepEqual(upgraded.data, original.data);
        for (const field of ['phase', 'running', 'remaining', 'deadline', 'seq', 'clock', 'sound']) {
          assert.equal(upgraded.timer[field], original.timer[field], `Timer ${field}`);
        }
        pass('Restarted application preserves synthetic habits, body history, timer and settings', {
          habits: upgraded.data.habits.length, days: Object.keys(upgraded.data.days).length,
          timerRemaining: upgraded.timer.remaining,
        });
        if (expectMigration) {
          await access(path.join(profile, 'data', 'health.sqlite3'));
          assert.equal(upgraded.dataManagement, true);
          const info = await dataApi(reopened, 'info');
          assert.equal(info.storage, 'SQLite');
          assert(info.backups.some(backup => backup.reason === 'migration'));
          assert.equal((await dataApi(reopened, 'check')).ok, true);
          pass('Migrated SQLite archive has a migration backup and passes integrity checking', { days: info.stats.days });
        }
        if (expectDiary) {
          assert.equal(upgraded.moodJournal, true);
          await reopened.click('#updateClose');
          await reopened.click('#tab-mood');
          const diary = await reopened.evaluate(`localApi('/api/mood/list', {})`);
          assert.deepEqual(diary.entries, diaryBefore ?? []);
          if (diaryBefore) {
            assert.equal(diary.entries[0].body, syntheticDiary);
            assert.equal(diary.entries[0].bodyDelta.ops[0].attributes.bold, true);
          }
          await screenshot(reopened, `正式版${newVersion}-心情日记.png`);
          await reopened.click('#updateOpen');
          pass(diaryBefore ? 'Updated application preserves the nonempty synthetic rich-text journal' :
            'Mood diary opens on the updated application with an empty synthetic journal');
        }
      }
      await closeOfficial(context, reopenedFloat, reopened);
      if (ownsOfficialSetup) context.sqliteBeforeUninstall = sha(await readFile(path.join(profile, 'data', 'health.sqlite3')));
      if (!direct) await unlink(values.session);
    }
    verified = true;
  } finally {
    if (context || ownsOfficialSetup) await cleanup(context || { root, executable, profile, sockets: new Set(), ownsOfficialSetup }, verified, first);
    else if (!verified) report.failedFixture = path.basename(root);
  }
}

try {
  if (official) await verifyOfficial();
  else {
    if (values['formal-old']) await verifyFormalMigration();
    for (const scenario of values.scenario ? [values.scenario] : fixtureScenarios) await verify(scenario);
  }
  report.status = 'passed';
} catch (error) {
  report.status = 'failed';
  report.error = error.stack;
  process.exitCode = 1;
  console.error(error.stack);
} finally {
  report.finished = new Date().toISOString();
  await mkdir(values.out, { recursive: true });
  const filename = direct ? `github-${officialInstaller ? 'setup' : 'desktop'}-update-${oldVersion}-to-${newVersion}.json` :
    official ? `p02-github-update-${official}.json` : {
    P02: 'p02-windows-update-fixture.json', P03: 'p03-windows-migration.json', P04: 'p04-windows-update-fixture.json',
    P05: 'p05-windows-update-fixture.json',
  }[stageName];
  await writeFile(path.join(values.out, filename), JSON.stringify(report, null, 2) + '\n');
}

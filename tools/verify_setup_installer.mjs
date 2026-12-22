import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { access, mkdir, mkdtemp, readFile, readdir, realpath, rm, unlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { parseArgs } from 'node:util';
import { fileURLToPath } from 'node:url';

import { execute, queryWindows, runQaInstaller, uninstallQaFixture, verifyDisposableRoot, verifyQaPackage } from './setup_qa_common.mjs';

const { values } = parseArgs({ options: {
  setup: { type: 'string' }, shipping: { type: 'string' }, missing: { type: 'string' },
  application: { type: 'string' }, 'application-sha256': { type: 'string' },
  out: { type: 'string' }, screenshots: { type: 'string' },
} });
assert.equal(process.platform, 'win32');
assert(values.setup && values.shipping && values.missing && values.application && values.out,
  'Provide --setup, --shipping, --missing, --application, --application-sha256, and --out');
assert.match(values['application-sha256'], /^[0-9a-f]{64}$/);

const sha = buffer => createHash('sha256').update(buffer).digest('hex');
const hash = async file => sha(await readFile(file));
const root = await mkdtemp(path.join(await realpath(tmpdir()), 'slowly-setup-qa-'));
const install = path.join(root, 'application');
const executable = path.join(install, 'SlowlyHealth.exe');
const profile = path.join(root, 'profile');
const out = path.resolve(values.out);
const screenshots = values.screenshots ? path.resolve(values.screenshots) : null;
const setup = await verifyQaPackage(values.setup);
const missing = await verifyQaPackage(values.missing, true);
const shipping = await realpath(values.shipping);
assert.equal(path.basename(shipping), 'SlowlyHealth-Setup.exe');
const report = {
  status: 'running', started: new Date().toISOString(),
  method: 'Real Inno Setup in a disposable current-user QA namespace; shipping EXE payload runs in a separate blank profile.',
  checks: [], screenshots: [],
};

function pass(name, details = {}) {
  report.checks.push({ name, result: 'pass', ...details });
  console.log(`PASS ${name}`);
}

const absent = file => assert.rejects(access(file), error => error.code === 'ENOENT');

async function uninstallEntry() {
  return queryWindows(String.raw`
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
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

async function shortcutIn(folder) {
  const directory = path.join(install, 'qa-shell', folder);
  const entries = (await readdir(directory, { withFileTypes: true })).filter(entry => entry.isFile() && entry.name.endsWith('.lnk'));
  assert.equal(entries.length, 1, `Expected one shortcut in the disposable ${folder} folder`);
  const shortcut = path.join(directory, entries[0].name);
  return queryWindows(`
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:SLOWLY_SETUP_QA_SHORTCUT)
    $link | Select-Object TargetPath, Arguments, WorkingDirectory | ConvertTo-Json -Compress
  `, { SLOWLY_SETUP_QA_SHORTCUT: shortcut });
}

async function noShortcutIn(folder) {
  const directory = path.join(install, 'qa-shell', folder);
  const entries = await readdir(directory).catch(error => {
    if (error.code === 'ENOENT') return [];
    throw error;
  });
  assert.equal(entries.filter(name => name.endsWith('.lnk')).length, 0);
}

async function wizardScreenshot() {
  if (!screenshots) return;
  const name = '中文安装向导.png';
  const file = path.join(screenshots, name);
  const wizard = spawn(setup.executable, ['/SP-', `/DIR=${path.join(root, 'wizard-preview')}`], { stdio: 'ignore' });
  const capture = String.raw`
    $ids = @([uint32]$env:SLOWLY_SETUP_QA_PID)
    Add-Type -AssemblyName System.Drawing
    Add-Type -ReferencedAssemblies System.Drawing -TypeDefinition @'
using System;
using System.IO;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Text;
public static class IsolatedInstallerScreenshot {
    private delegate bool Visit(IntPtr handle, IntPtr ignoring);
    [StructLayout(LayoutKind.Sequential)] private struct Size { public int left, top, right, bottom; }
    [DllImport("user32.dll")] private static extern bool EnumWindows(Visit visit, IntPtr ignore);
    [DllImport("user32.dll")] private static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr handle);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr handle, out uint processId);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern int GetClassName(IntPtr handle, StringBuilder result, int max);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(IntPtr handle, out Size size);
    [DllImport("user32.dll")] private static extern bool PrintWindow(IntPtr handle, IntPtr hdc, uint mode);
    public static bool Save(uint[] processes, string destination) {
        SetProcessDPIAware();
        IntPtr window = IntPtr.Zero;
        EnumWindows(delegate(IntPtr candidate, IntPtr ignore) {
            uint pid;
            GetWindowThreadProcessId(candidate, out pid);
            if (Array.IndexOf(processes, pid) < 0 || !IsWindowVisible(candidate)) return true;
            StringBuilder name = new StringBuilder(64);
            GetClassName(candidate, name, name.Capacity);
            if (name.ToString() != "TWizardForm") return true;
            window = candidate;
            return false;
        }, IntPtr.Zero);
        Size size;
        if (window == IntPtr.Zero || !GetWindowRect(window, out size)) return false;
        using (Bitmap bitmap = new Bitmap(size.right - size.left, size.bottom - size.top)) {
            using (Graphics graphics = Graphics.FromImage(bitmap)) {
                IntPtr context = graphics.GetHdc();
                try { if (!PrintWindow(window, context, 2)) return false; }
                finally { graphics.ReleaseHdc(context); }
            }
            bitmap.Save(destination, ImageFormat.Png);
            return true;
        }
    }
}
'@
    $saved = $false
    for ($try = 0; $try -lt 20 -and -not $saved; $try++) {
      $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($ids[0])" | ForEach-Object { [uint32]$_.ProcessId })
      $saved = [IsolatedInstallerScreenshot]::Save([uint32[]]($ids + $children), $env:SLOWLY_SETUP_QA_IMAGE)
      if (-not $saved) { Start-Sleep -Milliseconds 300 }
    }
    $saved | ConvertTo-Json -Compress
  `;
  try {
    await new Promise((resolve, reject) => { wizard.once('spawn', resolve); wizard.once('error', reject); });
    assert(await queryWindows(capture, { SLOWLY_SETUP_QA_PID: String(wizard.pid), SLOWLY_SETUP_QA_IMAGE: file }));
    report.screenshots.push(name);
  } finally {
    if (wizard.pid && wizard.exitCode === null && wizard.signalCode === null) {
      await execute('taskkill.exe', ['/PID', String(wizard.pid), '/T', '/F'], { windowsHide: true, timeout: 12000 });
      await delay(300);
    }
  }
}

const expected = values['application-sha256'];
let installed = false;
let ownsRegistration = false;
try {
  await verifyDisposableRoot(root);
  assert.equal(await hash(values.application), expected, 'Public payload must match the trusted published digest');
  const shippingIdentity = await queryWindows(`
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $file = Get-Item -LiteralPath $env:SLOWLY_SETUP_QA_PACKAGE
    $file.VersionInfo | Select-Object ProductName, ProductVersion | ConvertTo-Json -Compress
  `, { SLOWLY_SETUP_QA_PACKAGE: shipping });
  assert.equal(shippingIdentity.ProductName.trimEnd(), '慢一点');
  assert.equal(shippingIdentity.ProductVersion.trimEnd(), setup.version);
  assert.equal((await uninstallEntry()).length, 0, 'A separate installer QA run already owns its unique registry entry');
  ownsRegistration = true;
  report.artifacts = { shippingSetupSha256: await hash(shipping), payloadSha256: expected, installerVersion: setup.version };
  if (screenshots) {
    await mkdir(screenshots, { recursive: true });
    try { await wizardScreenshot(); }
    catch (error) { report.screenshotWarning = `Wizard capture unavailable: ${error.message.split('\n')[0]}`; }
  }

  await runQaInstaller(setup.executable, root, install, path.join(root, 'fresh.log'));
  installed = true;
  assert.equal(await hash(executable), expected);
  const installedFiles = (await readdir(install)).filter(name => name !== 'qa-shell');
  assert(installedFiles.includes('SlowlyHealth.ico'));
  assert(installedFiles.every(name => ['SlowlyHealth.exe', 'SlowlyHealth.ico'].includes(name) || /^unins\d+\.(?:exe|dat|msg)$/i.test(name)));
  const entry = await uninstallEntry();
  assert.equal(entry.length, 1);
  assert.equal(path.normalize(entry[0].InstallLocation).replace(/[\\/]+$/, ''), install);
  assert.match(entry[0].UninstallString.toLowerCase(), /unins\d+\.exe/);
  for (const folder of ['Desktop', 'StartMenu']) {
    const link = await shortcutIn(folder);
    assert.equal(link.TargetPath, executable);
    assert.equal(link.Arguments, '');
  }
  await noShortcutIn('Startup');
  pass('New per-user QA install writes only the verified application, uninstall metadata and isolated shortcuts with startup off');

  const nativeOut = path.join(out, 'installed-launch');
  const nativeArgs = [fileURLToPath(new URL('./verify_p01_exe.mjs', import.meta.url)),
    '--exe', executable, '--setup-distribution', '--out', nativeOut];
  if (screenshots) nativeArgs.push('--screenshots', screenshots);
  const { stdout } = await execute(process.execPath, [...process.execArgv, ...nativeArgs], { windowsHide: true, timeout: 120000 });
  console.log(stdout.trim());
  const native = JSON.parse(await readFile(path.join(nativeOut, 'packaged-exe-qa.json'), 'utf8'));
  assert.equal(native.status, 'pass');
  assert.equal(native.sha256, expected);
  report.checks.push(...native.checks);
  if (screenshots) report.screenshots.push('安装后首次启动.png');

  await mkdir(path.join(profile, 'data'), { recursive: true });
  const record = path.join(profile, 'data', 'health.json');
  const synthetic = JSON.stringify({ revision: 7, data: { days: { '2026-12-22': { note: '安装专项合成记录' } } } });
  await writeFile(record, synthetic, { flag: 'wx' });
  const pendingProfile = path.join(install, 'qa-profile');
  const pending = path.join(pendingProfile, 'desktop-update-pending.json');
  await mkdir(pendingProfile);
  await writeFile(pending, '{}', { flag: 'wx' });
  try {
    await runQaInstaller(setup.executable, root, install, path.join(root, 'pending-repair.log'), { expect: 'blocked' });
    await assert.rejects(uninstallQaFixture(root, install, path.join(root, 'pending-uninstall.log')),
      error => typeof error.code === 'number' && error.code !== 0);
    assert.equal(await hash(executable), expected);
    assert.equal(await readFile(record, 'utf8'), synthetic);
    pass('A pending update prevents both installer replacement and uninstall');
  } finally {
    await unlink(pending);
  }
  await runQaInstaller(setup.executable, root, install, path.join(root, 'repair.log'), { autostart: true });
  assert.equal(await hash(executable), expected);
  assert.equal(await readFile(record, 'utf8'), synthetic);
  assert.equal((await shortcutIn('Startup')).TargetPath, executable);
  pass('Same-version reinstall preserves the profile and enables startup only when requested');

  await runQaInstaller(setup.executable, root, install, path.join(root, 'disable-startup.log'));
  await noShortcutIn('Startup');
  await uninstallQaFixture(root, install, path.join(root, 'uninstall.log'));
  installed = false;
  await absent(executable);
  assert.equal((await uninstallEntry()).length, 0);
  for (const folder of ['Desktop', 'StartMenu', 'Startup']) await noShortcutIn(folder);
  assert.equal(await readFile(record, 'utf8'), synthetic);
  pass('Uninstall removes the executable, registration and program shortcuts while retaining synthetic profile bytes');

  await runQaInstaller(setup.executable, root, install, path.join(root, 'after-uninstall.log'));
  installed = true;
  assert.equal(await hash(executable), expected);
  assert.equal(await readFile(record, 'utf8'), synthetic);
  await uninstallQaFixture(root, install, path.join(root, 'final-uninstall.log'));
  installed = false;
  pass('A new install after uninstall sees the same untouched synthetic profile');

  const missingLog = path.join(root, 'missing-webview.log');
  const missingCode = await runQaInstaller(missing.executable, root, install, missingLog, { expect: 'missing-runtime' });
  assert.match(await readFile(missingLog, 'utf8'), /WebView2 Runtime is missing\./);
  await absent(executable);
  assert.equal((await uninstallEntry()).length, 0);
  pass('Simulated missing WebView2 aborts before installing files or registering the app', { installerExitCode: missingCode });
  report.status = 'passed';
} catch (error) {
  report.status = 'failed';
  report.error = error.stack;
  console.error(error.stack);
  process.exitCode = 1;
} finally {
  try {
    if (installed && ownsRegistration) await uninstallQaFixture(root, install, path.join(root, 'cleanup.log'));
    await verifyDisposableRoot(root);
    if (report.status === 'passed') await rm(root, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
    else console.error(`Synthetic setup fixture retained: ${root}`);
  } catch (error) {
    report.status = 'failed';
    report.cleanupError = error.message;
    process.exitCode = 1;
  }
  report.finished = new Date().toISOString();
  await mkdir(out, { recursive: true });
  await writeFile(path.join(out, 'windows-setup-lifecycle.json'), `${JSON.stringify(report, null, 2)}\n`);
}

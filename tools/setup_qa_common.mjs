import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { readdir, realpath } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { promisify } from 'node:util';

export const execute = promisify(execFile);

export async function queryWindows(script, environment = {}) {
  const command = Buffer.from(script, 'utf16le').toString('base64');
  const { stdout } = await execute('powershell.exe', [
    '-NoProfile', '-NonInteractive', '-EncodedCommand', command,
  ], { windowsHide: true, timeout: 15000, env: { ...process.env, ...environment }, encoding: 'utf8' });
  return JSON.parse(stdout);
}

export async function verifyQaPackage(file, missingWebView = false) {
  const executable = await realpath(file);
  const expected = missingWebView ? 'SlowlyHealth-Setup-QA-MissingWebView2.exe' : 'SlowlyHealth-Setup-QA.exe';
  assert.equal(path.basename(executable), expected, 'Use the separately compiled Windows installer QA package');
  const metadata = await queryWindows(`
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $file = Get-Item -LiteralPath $env:SLOWLY_SETUP_QA_PACKAGE
    $file.VersionInfo | Select-Object ProductName, ProductVersion | ConvertTo-Json -Compress
  `, { SLOWLY_SETUP_QA_PACKAGE: executable });
  assert.equal(metadata.ProductName.trimEnd(), '慢一点 安装测试', 'Refusing to execute any installer with the production product identity');
  return { executable, version: metadata.ProductVersion.trimEnd() };
}

export async function verifyDisposableRoot(root) {
  const canonical = await realpath(root);
  const temporary = await realpath(tmpdir());
  assert.equal(canonical, root);
  assert.equal(path.dirname(root), temporary);
  assert.match(path.basename(root), /^slowly-(?:p02-update|setup)-qa-[\w-]+$/);
}

export async function uninstallExecutable(directory) {
  const fileNames = await readdir(directory, { withFileTypes: true });
  const executables = fileNames.filter(file => file.isFile() && /^unins\d+\.exe$/i.test(file.name));
  assert.equal(executables.length, 1, 'Expected one generated Inno Setup uninstaller');
  return path.join(directory, executables[0].name);
}

export async function runQaInstaller(packagePath, root, directory, logFile, { autostart = false, expect = 'successful' } = {}) {
  assert(['successful', 'blocked', 'missing-runtime'].includes(expect));
  await verifyDisposableRoot(root);
  assert.equal(path.dirname(directory), root);
  assert.equal(path.dirname(logFile), root);
  const { executable } = await verifyQaPackage(packagePath, expect === 'missing-runtime');
  const tasks = `desktopicon,startmenu${autostart ? ',autostart' : ''}`;
  const args = ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', `/DIR=${directory}`, `/TASKS=${tasks}`, `/LOG=${logFile}`];
  try {
    await execute(executable, args, { windowsHide: true, timeout: 90000 });
    assert.equal(expect, 'successful', 'Installer should have stopped before replacing the program');
    assert.equal(await realpath(directory), directory);
    return 0;
  } catch (error) {
    if (expect === 'successful' || typeof error.code !== 'number' || error.code === 0) throw error;
    return error.code;
  }
}

export async function uninstallQaFixture(root, directory, logFile) {
  await verifyDisposableRoot(root);
  assert.equal(path.dirname(directory), root);
  assert.equal(path.dirname(logFile), root);
  assert.equal(await realpath(directory), directory);
  const uninstaller = await uninstallExecutable(directory);
  await execute(uninstaller, ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', `/LOG=${logFile}`], {
    windowsHide: true, timeout: 60000,
  });
}

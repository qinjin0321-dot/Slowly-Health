import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { access, copyFile, mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';

const dialogProbe = Buffer.from(String.raw`
$ErrorActionPreference = 'Stop'
$boot = [uint32]$env:SLOWLY_QA_DIALOG_PID
$ids = [uint32[]](@($boot) + @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $boot" |
    Where-Object Name -eq 'SlowlyHealth.exe' | ForEach-Object ProcessId))
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class InstanceDialogProbe {
  private delegate bool WindowCallback(IntPtr window, IntPtr arg);
  [DllImport("user32.dll")] private static extern bool EnumWindows(WindowCallback callback, IntPtr arg);
  [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
  [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(IntPtr window, StringBuilder title, int size);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(IntPtr window, StringBuilder name, int size);
  [DllImport("user32.dll")] private static extern IntPtr GetDlgItem(IntPtr window, int id);
  [DllImport("user32.dll")] private static extern bool PostMessage(IntPtr window, uint message, IntPtr id, IntPtr button);
  public static bool Act(uint[] owners, int id, bool requireSwitchTitle) {
    bool handled = false;
    EnumWindows(delegate(IntPtr window, IntPtr ignored) {
      uint pid;
      GetWindowThreadProcessId(window, out pid);
      if (!IsWindowVisible(window) || Array.IndexOf(owners, pid) < 0) return true;
      var name = new StringBuilder(32);
      var title = new StringBuilder(256);
      GetClassName(window, name, name.Capacity);
      GetWindowText(window, title, title.Capacity);
      if (name.ToString() != "#32770" || !title.ToString().StartsWith("慢一点")) return true;
      if (requireSwitchTitle && title.ToString() != "慢一点 · 版本切换") return true;
      IntPtr button = GetDlgItem(window, id);
      if (button == IntPtr.Zero) return true;
      handled = PostMessage(window, 0x111, new IntPtr(id), button);
      return !handled;
    }, IntPtr.Zero);
    return handled;
  }
}
'@
[InstanceDialogProbe]::Act($ids, [int]$env:SLOWLY_QA_DIALOG_BUTTON, $env:SLOWLY_QA_SWITCH_TITLE -eq '1')
`, 'utf16le').toString('base64');

function respond(child, id, switchTitle = true) {
  if (!child.pid || child.exitCode !== null) return Promise.resolve(false);
  return new Promise((resolve, reject) => {
    const probe = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-EncodedCommand', dialogProbe], {
      windowsHide: true,
      env: { ...process.env, SLOWLY_QA_DIALOG_PID: String(child.pid), SLOWLY_QA_DIALOG_BUTTON: String(id),
        SLOWLY_QA_SWITCH_TITLE: switchTitle ? '1' : '0' },
    });
    let output = '';
    let error = '';
    probe.stdout.on('data', chunk => { output += chunk; });
    probe.stderr.on('data', chunk => { error += chunk; });
    probe.on('error', reject);
    probe.on('close', code => {
      if (code !== 0) reject(new Error(error));
      else resolve(output.trim() === 'True');
    });
  });
}

async function seed(directory, minutes) {
  await mkdir(path.join(directory, 'data'), { recursive: true });
  const habits = [{ id: 'h1', n: '合成休息', type: 'count', goal: 6, freq: 'daily' }];
  const data = { days: {}, habits, care: {}, settings: { work: minutes, rest: 5, sound: false } };
  await writeFile(path.join(directory, 'data', 'health.json'), JSON.stringify({ revision: 1, data }), { flag: 'wx' });
}

export async function verifyInstances({
  exe, root, profile, start, localPort, attachFloat, launchFloat, processExited,
  listPages, connect, until, nativeFloat, workbenchPage, record,
}) {
  const alternateProfile = path.join(root, 'acceptance-b');
  const duplicateLocation = path.join(root, 'copy');
  await seed(profile, 12);
  await mkdir(duplicateLocation);
  const copiedExe = path.join(duplicateLocation, 'SlowlyHealth.exe');
  await copyFile(exe, copiedExe);
  const first = await launchFloat();
  await first.client.click('#expand');
  await until('expanded instance controls are visible', () => first.client.evaluate('!document.querySelector("#details").hidden'));
  const originalWindow = await until('first instance has a native float', async () => {
    const window = await nativeFloat(first.child);
    return window?.visible && window;
  });
  await first.client.click('#hide');
  await until('native float is hidden to tray', async () => {
    const current = await nativeFloat(first.child);
    return current?.handle === originalWindow.handle && !current.visible;
  });
  const duplicate = start(await localPort(), copiedExe);
  await processExited(duplicate, 22000);
  await until('same executable image and profile wake the original native float', async () => {
    const current = await nativeFloat(first.child);
    return current?.handle === originalWindow.handle && current.visible;
  });
  record('The same build and profile wake the existing float, even from another EXE path.');

  const cancelled = start(await localPort(), exe, alternateProfile);
  await until('new profile asks before switching and accepts No', () => respond(cancelled, 7), 30000);
  await processExited(cancelled, 22000);
  await assert.rejects(() => access(path.join(alternateProfile, 'data', 'health.sqlite3')));
  assert.equal(first.child.exitCode, null);
  record('Declining the switch keeps the old version running and does not initialize the other archive.');

  if (await first.client.evaluate('document.querySelector("#details").hidden')) await first.client.click('#expand');
  await first.client.click('#show-main');
  const workbenchTarget = await until('old workbench opens', async () => (await listPages(first.port)).find(workbenchPage));
  const workbench = await connect(first.port, workbenchTarget);
  await until('old workbench evaluates its save bridge', () => workbench.evaluate(`
    typeof window.flushDesktopSwitch === "function" && typeof window.flushMoodDraft === "function"`));
  await workbench.evaluate('window.qaOriginalFlushMoodDraft = window.flushMoodDraft; window.flushMoodDraft = () => false; true');
  const blocked = start(await localPort(), exe, alternateProfile);
  await until('switch dialog allows confirming the failure case', () => respond(blocked, 6), 30000);
  await until('failed switch returns or shows a notice', async () =>
    blocked.exitCode !== null || await respond(blocked, 1, false) || await respond(blocked, 2, false), 45000);
  await processExited(blocked, 22000, 1);
  await assert.rejects(() => access(path.join(alternateProfile, 'data', 'health.sqlite3')));
  assert.equal(first.child.exitCode, null);
  await workbench.evaluate('window.flushMoodDraft = window.qaOriginalFlushMoodDraft; true');
  record('An unflushed workbench draft prevents the switch, preserving the old application and untouched target archive.');

  await first.client.click('[data-action=toggle]');
  await until('the old countdown runs before switching', () => first.client.evaluate('window.pywebview.api.snapshot().then(value => value.running)'));
  await first.client.click('#record-mood');
  await until('the original diary controls appear', () => first.client.evaluate('!document.querySelector("#float-mood").hidden'));
  await first.client.click('#write-mood');
  await until('the float diary textarea appears', () => first.client.evaluate('!document.querySelector("#float-mood-editor").hidden'));
  const note = '仅用于合成版本切换的未完成草稿';
  await first.client.evaluate('document.querySelector("#float-mood-body").focus()');
  await first.client.call('Input.insertText', { text: note });
  await until('draft text is present before switching', () => first.client.evaluate(
    `document.querySelector("#float-mood-body").value === ${JSON.stringify(note)}`));
  const counter = await first.client.evaluate('window.pywebview.api.snapshot().then(value => value.remaining)');
  await seed(alternateProfile, 23);
  const otherPort = await localPort();
  const switched = start(otherPort, exe, alternateProfile);
  await until('confirmed switch selects the second profile', () => respond(switched, 6), 30000);
  await processExited(first.child, 35000);
  const second = await attachFloat(otherPort, switched);
  const snapshot = await second.client.evaluate('window.pywebview.api.snapshot()');
  assert.equal(snapshot.remaining, 23 * 60);
  const stopped = JSON.parse(await readFile(path.join(profile, 'data', 'health.json'), 'utf8'));
  assert.equal(stopped.timer.deadline, null);
  assert(stopped.timer.remaining > 0 && stopped.timer.remaining <= counter);
  assert.equal(stopped.data.moodJournal.drafts.new.body, note);
  const kept = JSON.parse(await readFile(path.join(alternateProfile, 'data', 'health.json'), 'utf8'));
  assert.equal(kept.data.moodJournal, undefined);
  record('Confirmed switch waits for a normal exit, saves the running timer and inline draft, and opens only the other archive.');

  await second.client.click('#expand');
  await until('second profile can exit', () => second.client.evaluate('!document.querySelector("#details").hidden'));
  await second.client.click('#exit').catch(error => assert.match(error.message, /target closed|socket/));
  await processExited(second.child);
  const racePort = await localPort();
  const left = start(racePort);
  const right = start(racePort, copiedExe);
  const loser = await until('one of two simultaneous launches exits', () =>
    left.exitCode !== null ? left : right.exitCode !== null ? right : false, 30000);
  await processExited(loser);
  const winner = await attachFloat(racePort, loser === left ? right : left);
  const restored = await winner.client.evaluate('window.pywebview.api.snapshot()');
  assert.equal(restored.running, false);
  assert.equal(restored.remaining, stopped.timer.remaining);
  record('Rapid simultaneous launches leave one instance, and reopening restores the previous paused timer.');
  await winner.client.click('#expand');
  await until('winning profile can exit', () => winner.client.evaluate('!document.querySelector("#details").hidden'));
  await winner.client.click('#exit').catch(error => assert.match(error.message, /target closed|socket/));
  await processExited(winner.child);
}

# 慢一点 · 健康习惯

## Windows 桌面版

首次安装请在 GitHub Releases 的桌面版中下载 `SlowlyHealth-Setup.exe`。已有桌面版可打开「软件更新」，检查并确认安装新版。程序依赖 Windows 上的 Microsoft Edge WebView2 Runtime。[Windows 桌面版发布列表](https://github.com/qinjin0321-dot/Slowly-Health/releases?q=desktop-v&expanded=true)

启动默认显示折叠浮窗。展开可控制计时、记录心情、查看和快速添加今日待办，或者打开工作台。浮窗待办与工作台同步。关闭工作台和隐藏浮窗都保留计时服务，右下角托盘可恢复浮窗和退出应用。重复启动当前版本会唤醒原浮窗。运行中的旧版可能需要按提示从自己的托盘退出。

在工作台「健康档案」可自定义健康指标、记录身体感受和测量值，在「记录与趋势看板」查看历史。「心情日记」支持草稿、富文本及日历回顾。「今日打卡」提供四色日程，旧就医事项可在归档中查看并手动转入。

正式档案保存在 `%LOCALAPPDATA%\SlowlyHealthDesktop`。在「数据与隐私」可备份和恢复 SQLite 档案。档案及普通备份以明文保存在本机。「软件更新」支持手动及可选的启动检查，会验证完整 EXE 的签名，备份档案后安装并重启。[桌面发布与签名操作](交接/P02-GitHub桌面版持续更新链路建设/桌面发布与签名操作.md)

如需从源码运行，在项目根目录打开 PowerShell，创建虚拟环境并安装依赖。

```powershell
py -3 -m venv .venv
$desktopPython = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $desktopPython -m pip install -r desktop-requirements.txt
```

修改代码后，用 PowerShell 7 的预览脚本运行独立的临时数据目录。

```powershell
pwsh -NoProfile -File .\Preview-P05.ps1 -Python $desktopPython
```

通过托盘退出预览后，可以运行回归测试并打包桌面候选版。

```powershell
& $desktopPython -m unittest discover -s tests -v
.\build-desktop.ps1 -Python $desktopPython -Version '2.7.1' -DistPath 'dist\desktop' -WorkPath 'build\desktop'
```

`desktop.py` 管理单实例和本机服务生命周期。`desktop_windows.py` 和 `windows_shell.py` 管理桌面窗口与托盘。`timer_service.py` 持有共享计时状态，`launcher.py` 读写记录，`desktop_update.py` 管理桌面更新。
以下是 V2.3.1 网页版使用说明。

基于实际 V2.2 悬浮窗 HTML 改造。保留每日打卡、自定义习惯、身体记录、周历、趋势、工间计时及浮窗。新增固定启动入口、本地独立记录、GitHub Releases 更新与回退。

## 1. 先使用（无需 GitHub 账号）

1. 将整个 ZIP 解压到固定的个人目录，例如 `D:\Slowly-Health`。不要在压缩包内运行，也不要放入同步到公开仓库的目录。
2. Windows 需 Python 3.9 或更高版本（标准库，无需 pip 安装）。已有 Python 的电脑直接双击 `Start.bat`；没有时在公司许可下从 https://www.python.org/downloads/ 安装。不要绕过公司限制。
3. 启动器默认打开 `http://127.0.0.1:8765/`。建议 Chrome/Edge；保持启动器窗口及主网页打开。端口冲突时先确认是否已有慢一点在运行；不要随意结束其他程序。可手动用 `py -3 launcher.py --port 8766` 改端口（NC 地址也需改）。
4. 旧版打开「历史与备份」→备份 JSON。新版本打开同一页签→导入备份。确认记录正确后再停用旧版。首次导入会替换当前记录，务必留好旧备份。
5. 以后使用固定 Start.bat，不再反复下载 HTML。也可以将本机地址添加到 NC 工作台，但实际兼容性需要在自己的 NC 中验证，且必须符合单位政策。

不启动服务也可直接打开 `app/index.html` 预览界面，但该模式仍使用浏览器 localStorage，不支持安装更新，且与启动器模式数据不自动互通。正式使用请选择 Start.bat。

## 2. GitHub 首次配置（需要本人账号）

- 创建本人持有的公开仓库 `Slowly-Health`（仅公开软件源代码，不公开健康数据）。若不希望公开源码，暂不启用本版的 GitHub 更新；私有仓库授权尚未实现。
- 推荐用 GitHub Desktop 或 Codex 将工程源码提交并推送到仓库。只能提交源码、测试、说明、工作流；确认没有 `data/`、`backup/`、`runtime/`、`config.local.json` 或凭据。`.gitignore` 已提供，但不能替代人工核查。
- 从仓库创建 `v2.3.0` 正式发布。使用 GitHub 网页时，将 `app/index.html` 复制并重命名为 `slowly-health.html`，作为 Release 附件上传；tag 必须与网页 meta 中的版本相同。不要上传整个运行目录。首次发布不需要自动工作流；使用手工发布或下面的自动发布二选一。
- 在慢一点右上角「软件更新」中填 `你的用户名/Slowly-Health`（真实用户名），保存设置，再点检查更新。当前已是 2.3.0 时会提示无新版。

## 3. 今后发布新版

- Codex 在 `app/index.html` 修改功能，更新 `<meta name="slowly-version" content="2.4.0">` 及界面版本标识。兼容合同保持 1，数据结构必须保持向后兼容。先测试再提交。
- `python -m unittest discover -s tests -v`。还要在 Windows 浏览器人工验收打卡、计时、浮窗及数据迁移。
- 自动发布方式：工程含 `.github/workflows/release.yml`。推送对应 tag（例如 `git tag v2.4.0`、`git push origin v2.4.0`）触发测试和 Release 创建，附件固定名 `slowly-health.html`。请先确认仓库允许 Actions 和 contents:write，审核工作流。若选择手动发布则不同时触发自动发布。
- 客户端启动时自动检查（可关闭），发现新版提示；用户确认后才下载。下载仅来自配置仓库的 GitHub 正式 Release，使用 GitHub 返回的 SHA-256 digest 校验附件内容、大小及版本标识。校验失败不切换当前程序。没有 digest 时拒绝安装。
- 更新只替换 HTML，不更新 launcher.py 本身。需要改变本地服务接口、数据合同或启动器时，另行发布完整升级包并安排迁移，禁止直接用新 ZIP 覆盖整个用户目录。
- 如果新页面出现问题，可关闭启动器，双击 `Rollback.bat` 回退网页版本，然后重新启动。正常情况下也可在软件更新界面回退。只回退程序，不回退用户记录；仅支持兼容合同内的版本。

## 4. 数据存放

```
Slowly-Health/
  Start.bat             固定入口
  Rollback.bat          应急回退（先关闭启动器）
  launcher.py           本机服务与更新器
  app/index.html        原始程序基线
  runtime/              已下载的网页版本和当前版本指针（运行时产生）
  data/health.json      本地记录（首次修改后产生）
  backup/               跨日首次保存、导入、更新和回退前备份
  config.local.json     更新仓库配置（保存后产生）
  tests/                自动测试
```

数据保存采用临时文件加原子替换，避免写到一半损坏原文件；不同页面修改的版本冲突会拒绝覆盖，出现保存失败请立即导出 JSON，再重新打开应用。备份目录的 JSON 也能从页面导入。所有数据默认明文，不是加密保险箱。请在个人权限目录保存并定期另存备份；共用或公司电脑应谨慎保存敏感健康数据。更新仅联网获取 GitHub 版本和附件，不上传记录；校验哈希不等于独立数字签名，信任仓库及其维护者是必要前提。运行时不要随意改数据文件。服务仅监听 127.0.0.1，不开放到局域网；本机其他程序/同一用户仍可能访问本地数据。

## 5. 验收状态

- 13 项 Python 自动化测试通过（含本机 HTTP API、保存重读、版本冲突、导入备份、模拟 2.4.0 升级和回退、损坏包拒绝、断网、错误来源、非正式版本）。
- JavaScript 语法检查通过。Chromium 实际页面访问尝试被当前环境策略拒绝（ERR_BLOCKED_BY_ADMINISTRATOR），尚未完成浏览器交互、Windows BAT、NC、桌面画中画或真实 GitHub 发布端到端测试。
- 已配置专属仓库 qinjin0321-dot/Slowly-Health；真实在线验收结果见 Actions，Windows、NC 和桌面浮窗仍需人工验证。
- 本工具用于个人记录，不替代眼科或内科评估。

## 6. 本仓库后续发布

源码变更并提交后，在 Actions → Publish web release → Run workflow 发布当前 main 的版本；先更新 app/index.html 中的版本号，禁止覆盖已经发布的标签。旧 Publish.bat 仅用于历史 V2.3.0 初始导入，不用于后续迭代。

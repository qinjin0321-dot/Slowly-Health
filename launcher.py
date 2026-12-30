"""Slowly Health local server. Python 3.9+, standard library only."""
import argparse, datetime as dt, hashlib, json, os, re, secrets, ssl, sys, threading, urllib.request, urllib.parse, webbrowser
from collections import deque
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from xml.etree import ElementTree
import daily_plan
import health_profile
import mood_journal
from timer_service import TimerService, preserve_rest_durations

try:
    import certifi
except ImportError:
    certifi = None

ROOT = Path(__file__).resolve().parent
BASE = ROOT/'app'/'index.html'
VERSION = re.compile(r'\d+\.\d+\.\d+\Z')
REPO = re.compile(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+\Z')
LIMIT = 8*1024*1024
ASSET = 'slowly-health.html'
OFFICIAL_REPO = 'qinjin0321-dot/Slowly-Health'
OFFICIAL_RELEASES = f'https://github.com/{OFFICIAL_REPO}/releases'
DESKTOP_ASSET = 'SlowlyHealth.exe'
CONTRACT = '<meta name="slowly-contract" content="1">'

def ver(s):
    if not isinstance(s,str) or not VERSION.fullmatch(s): raise ValueError('版本号不正确')
    return tuple(map(int,s.split('.')))

def html_version(raw):
    s=raw.decode('utf-8'); m=re.search(r'<meta name="slowly-version" content="([0-9.]+)">',s)
    if not m or CONTRACT not in s: raise ValueError('更新包不是兼容的慢一点网页')
    ver(m[1]); return m[1]

def atomic(path, raw):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+'.'+secrets.token_hex(6)+'.tmp')
    try:
        with tmp.open('wb') as f: f.write(raw); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if tmp.exists(): tmp.unlink()

def dump(path, obj): atomic(path,json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False).encode())
def load(path,default): return json.loads(path.read_text('utf-8')) if path.exists() else default

def validate_timer(timer):
    if timer is None:
        return None
    if not isinstance(timer, dict):
        raise ValueError('计时状态格式不正确')
    phase = timer.get('phase')
    remaining = timer.get('remaining')
    deadline = timer.get('deadline')
    if (
        phase not in ('work', 'rest')
        or type(remaining) not in (int, float)
        or not 0 <= remaining <= 180 * 60
        or 'deadline' not in timer
        or (deadline is not None and (type(deadline) is not int or not 0 < deadline <= 8_640_000_000_000_000))
    ):
        raise ValueError('计时状态格式不正确')
    return {'phase': phase, 'remaining': remaining, 'deadline': deadline}

def open_remote(url, accept, *, timeout=20):
    context = ssl.create_default_context()
    if certifi is not None:
        context.load_verify_locations(cafile=certifi.where())
    request = urllib.request.Request(url, headers={'User-Agent': 'Slowly-Health-Updater/1', 'Accept': accept})
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context), GitHubRedirects(),
    ).open(request, timeout=timeout)


class GitHubRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urllib.parse.urlsplit(newurl)
        if (dest.scheme != 'https' or dest.hostname not in {
                'api.github.com', 'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com',
        } or dest.username or dest.password or dest.port not in (None, 443)):
            raise ValueError('拒绝非官方 GitHub 重定向')
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def read_remote(url, max_bytes=LIMIT):
    accept = 'application/vnd.github+json' if 'api.github.com/' in url else 'application/octet-stream'
    with open_remote(url, accept) as res:
        dest=urllib.parse.urlsplit(res.geturl())
        if dest.scheme!='https' or dest.hostname not in {'api.github.com','github.com','release-assets.githubusercontent.com','objects.githubusercontent.com'}: raise ValueError('拒绝非 GitHub 下载地址')
        raw=res.read(max_bytes+1)
        if len(raw)>max_bytes: raise ValueError('下载文件超过大小限制')
        return raw

def latest_release(repo):
    release = json.loads(read_remote(f'https://api.github.com/repos/{repo}/releases/latest', 2*1024*1024))
    tag = release['tag_name']
    version = tag.removeprefix('v')
    ver(version)
    if release.get('draft') or release.get('prerelease'):
        raise ValueError('拒绝非正式版')
    return release, tag, version

def latest_desktop_release():
    from desktop_update import TAG_PREFIX, version_parts

    latest = None
    page_size = 40
    for page in range(1, 4):
        url = f'https://api.github.com/repos/{OFFICIAL_REPO}/releases?per_page={page_size}&page={page}'
        releases = json.loads(read_remote(url, 4 * LIMIT))
        if not isinstance(releases, list):
            raise ValueError('GitHub 返回的桌面发布信息格式不正确。')
        for release in releases:
            if not isinstance(release, dict) or release.get('draft') or release.get('prerelease'):
                continue
            tag = release.get('tag_name')
            if not isinstance(tag, str) or not tag.startswith(TAG_PREFIX):
                continue
            version = tag[len(TAG_PREFIX):]
            try:
                parts = version_parts(version)
            except ValueError:
                continue
            if latest is None or parts > version_parts(latest[2]):
                latest = release, tag, version
        if len(releases) < page_size:
            break
    return latest

def latest_desktop_manifest(keys):
    from desktop_update_manifest import MANIFEST_URL, MAX_MANIFEST_SIZE, read_desktop_manifest

    with open_remote(MANIFEST_URL, 'application/json', timeout=6) as response:
        if response.geturl() != MANIFEST_URL or response.status != 200:
            raise ValueError('桌面更新清单地址不正确。')
        raw = response.read(MAX_MANIFEST_SIZE + 1)
    return read_desktop_manifest(raw, keys)


def desktop_release_feed():
    from desktop_update import TAG_PREFIX, VERSION_PATTERN, version_parts
    from desktop_release_web import readable_atom_notes

    feed = read_remote(OFFICIAL_RELEASES + '.atom', 256 * 1024).decode('utf-8')
    if '<!DOCTYPE' in feed or '<!ENTITY' in feed:
        raise ValueError('GitHub 发布动态格式不正确。')
    root = ElementTree.fromstring(feed)
    prefix = f'{OFFICIAL_RELEASES}/tag/{TAG_PREFIX}'
    namespace = {'atom': 'http://www.w3.org/2005/Atom'}
    releases = {}
    for entry in root.findall('atom:entry', namespace):
        for link in entry.findall('atom:link', namespace):
            url = link.get('href', '')
            if link.get('rel', 'alternate') == 'alternate' and url.startswith(prefix):
                version = url[len(prefix):]
                if VERSION_PATTERN.fullmatch(version):
                    releases[version] = entry
    if not releases:
        return None
    version = max(releases, key=version_parts)
    notes = readable_atom_notes(releases[version].findtext('atom:content', default='', namespaces=namespace))
    return {'body': notes}, TAG_PREFIX + version, version


def desktop_asset_size(url, max_size):
    from desktop_update import validate_asset_url

    with open_remote(url, 'application/octet-stream') as response:
        validate_asset_url(response.geturl())
        lengths = response.headers.get_all('Content-Length', [])
        if (response.status != 200 or response.headers.get('Content-Encoding') not in (None, 'identity')
                or len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,9}', lengths[0])
                or not 0 < int(lengths[0]) <= max_size):
            raise ValueError('无法读取官方更新附件的准确大小。')
        return int(lengths[0])


def desktop_release_page():
    with open_remote(f'{OFFICIAL_RELEASES}/latest', 'text/html') as response:
        url = response.geturl()
    tag_prefix = f'{OFFICIAL_RELEASES}/tag/'
    if not url.startswith(tag_prefix):
        raise ValueError('GitHub 发布页地址不正确')
    version = url[len(tag_prefix):].removeprefix('v')
    ver(version)
    return {
        'available': False,
        'version': version,
        'notes': '',
        'releaseUrl': url,
        'message': f'GitHub 发布页显示最新版本 {version}。API 暂时限流，桌面更新包请在发布页确认。',
    }

class State:
    def __init__(self, root=ROOT, verify=True, *, local_root=None, updates_enabled=True,
                 timer_enabled=False, shared_timer=False, desktop_updater=None,
                 sqlite_enabled=False, validating_startup=False):
        local_root = root if local_root is None else Path(local_root)
        self.root = root
        self.root_id = hashlib.sha256(str(local_root.resolve()).encode()).hexdigest()[:24]
        self.service = 'slowly-health-browser' if updates_enabled else 'slowly-health-desktop'
        self.base = root / 'app' / 'index.html'
        self.runtime = local_root / 'runtime'
        self.data = local_root / 'data' / 'health.json'
        self.backups = local_root / 'backup'
        self.config = local_root / 'config.local.json'
        self.pointer = self.runtime / 'active.json'
        self.lock = threading.RLock()
        self.update_lock = threading.RLock()
        self.token = secrets.token_urlsafe(32)
        self.candidate = None
        self.updates_enabled = updates_enabled
        self.desktop_updater = desktop_updater
        self._desktop_update_pending = False
        self._validating_startup = validating_startup
        self.mood_only_revisions = deque(maxlen=64)
        self.health_only_revisions = deque(maxlen=64)
        self.plan_only_revisions = deque(maxlen=64)
        self.plan_notice_file = self.runtime / 'planning-reminder.json'
        try:
            notice = load(self.plan_notice_file, {}) if sqlite_enabled else {}
            self._last_planning_notice = notice.get('date') if isinstance(notice, dict) else None
        except (OSError, ValueError):
            self._last_planning_notice = None
        self.timer_enabled = timer_enabled or shared_timer
        self.base_version = html_version(self.base.read_bytes())
        self.active = {'current': self.base_version, 'previous': None}
        self.settings = {'repo': '', 'auto': False}
        if self.updates_enabled:
            self.settings = load(self.config, {'repo': 'qinjin0321-dot/Slowly-Health', 'auto': True})
            self.active = load(self.pointer, self.active)
        self.data_management = None
        if sqlite_enabled:
            from data_service import DataManagement

            self.data_management = DataManagement(self, local_root)
            self.record = self.data_management.store.load()
        else:
            self.record = load(self.data, {'revision': 0, 'data': None})
        if not isinstance(self.record,dict) or not isinstance(self.record.get('revision'),int): raise ValueError('数据文件异常，请从备份恢复')
        self.timer = TimerService(self) if shared_timer else None
        if verify: self.page()  # fail loudly, never silently overwrite damaged data
    def path(self,v):
        ver(v); return self.base if v==self.base_version else self.runtime/'versions'/v/'index.html'
    def page(self):
        raw=self.path(self.active['current']).read_bytes()
        if html_version(raw)!=self.active['current']: raise ValueError('当前程序版本校验失败')
        return raw
    def info(self):
        details = {
            'version': self.active['current'],
            'previous': self.active.get('previous'),
            'repo': self.settings.get('repo', ''),
            'auto': bool(self.settings.get('auto', True)),
        }
        if not self.updates_enabled:
            details.update(
                updatesEnabled=False, updatesMode='desktop-check',
                repo=OFFICIAL_REPO, releasesUrl=OFFICIAL_RELEASES,
            )
        if self.desktop_updater is not None:
            details.update(version=self.desktop_updater.version, updatesMode='desktop-full', auto=self.desktop_updater.auto,
                           desktopUpdate=self.desktop_updater.latest, desktopUpdateResult=self.desktop_updater.result())
        if self.data_management is not None:
            details['dataManagement'] = True
            details['moodJournal'] = True
            details['healthProfile'] = True
            details['dailyPlan'] = True
        return details
    def backup(self,reason):
        if self.data.exists():
            name=dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'-'+reason+'.json'; atomic(self.backups/name,self.data.read_bytes())
    def persist_record(self, record, *, importing=False):
        if self.data_management is not None:
            if self._validating_startup:
                raise ValueError('桌面程序正在核对升级后的数据，请稍等。')
            self.record = self.data_management.save(record, importing=importing)
            return
        if importing or (self.data.exists() and dt.date.fromtimestamp(self.data.stat().st_mtime) != dt.date.today()):
            self.backup('import' if importing else 'daily')
        dump(self.data, record)
        self.record = record

    def start_timer(self):
        if self.timer is not None:
            self.timer.start()

    def stop_timer(self):
        if self.timer is not None:
            self.timer.stop()

    @property
    def update_pending(self):
        return self._desktop_update_pending or self._validating_startup

    def start_services(self):
        if self._validating_startup:
            return
        self.start_timer()
        if self.data_management is not None:
            self.data_management.start()

    def confirm_startup(self, mark_ready):
        with self.lock:
            self.timer.preview()
            if self.data_management is not None:
                self.data_management.store.check_integrity()
            mark_ready()
            self._validating_startup = False
            self.start_services()

    def stop_services(self):
        if self.data_management is not None:
            self.data_management.stop()
        self.stop_timer()

    def timer_snapshot(self):
        if self._validating_startup:
            return self.timer.preview()
        return self.timer.snapshot()

    def timer_command(self, action, seq=None):
        with self.lock:
            self.require_writable()
            return self.timer.command(action, seq)

    def interrupt_timer(self, reason):
        if self._validating_startup:
            return self.timer.preview()
        return self.timer.interrupt(reason)

    def mood_operation(self, action, payload):
        if self.data_management is None:
            return None
        return mood_journal.operation(self, action, payload)

    def health_operation(self, action, payload):
        if self.data_management is None:
            return None
        with self.lock:
            result = health_profile.operation(self, action, payload)
            if action == 'day' and result is not None:
                result['plan'] = daily_plan.day_stats(self.record['data'] or {}, result['date'])
            return result

    def plan_operation(self, action, payload):
        if self.data_management is None:
            return None
        return daily_plan.operation(self, action, payload)

    def float_plan_operation(self, action, payload):
        if self.data_management is None:
            raise ValueError('今日待办需要桌面档案。')
        return daily_plan.float_operation(self, action, payload)

    def float_plan_revision(self):
        with self.lock:
            return daily_plan.revision(self.record['data'])

    def claim_planning_reminder(self, now=None):
        with self.lock:
            if self.data_management is None or self.update_pending:
                return False
            settings = daily_plan.plan_settings(self.record['data'] or {})
            if not settings['enabled']:
                return False
            now = now or dt.datetime.now()
            day, minute = now.date().isoformat(), now.strftime('%H:%M')
            if day == self._last_planning_notice or not settings['start'] <= minute < settings['end']:
                return False
            self._last_planning_notice = day
            try:
                dump(self.plan_notice_file, {'date': day})
            except OSError:
                pass
            return True

    def mood_count_today(self):
        with self.lock:
            today = dt.date.today().isoformat()
            data = self.record['data'] or {}
            entries = data.get(mood_journal.KEY, {}).get('entries', {})
            return sum(entry['recordedAt'][:10] == today for entry in entries.values())

    def save(self, payload):
        with self.lock:
            self.require_writable()
            importing = bool(payload.get('import'))
            data = payload.get('data')
            if not isinstance(data,dict) or not isinstance(data.get('days'),dict) or not isinstance(data.get('habits'),list) or not isinstance(data.get('settings'),dict):
                raise ValueError('数据格式不正确')
            credits = []
            if payload.get('revision') != self.record['revision']:
                merged = None
                if self.timer and not importing:
                    domain_revisions = (*self.mood_only_revisions, *self.health_only_revisions,
                                        *self.plan_only_revisions)
                    merged = self.timer.rebase_automatic_credits(data, payload.get('revision'), domain_revisions)
                if merged is None:
                    raise ValueError('记录已在其他页面修改，请先导出当前记录，再刷新页面')
                data, credits = merged
            if self.data_management is not None:
                data = mood_journal.preserve_existing(data, self.record['data'], replace=False)
                data = health_profile.preserve_existing(data, self.record['data'], replace=False)
                data = daily_plan.preserve_existing(data, self.record['data'], replace=False)
            timer = self.record.get('timer')
            if self.timer is not None:
                if not importing:
                    data = preserve_rest_durations(data, self.record['data'])
                timer = self.timer.settings_transition(data, importing)
            elif self.timer_enabled and 'timer' in payload:
                timer = validate_timer(payload['timer'])
            record = {**self.record, 'revision': self.record['revision'] + 1, 'data': data}
            if timer is not None:
                record['timer'] = timer
            else:
                record.pop('timer', None)
            self.persist_record(record, importing=importing)
            result = {'revision': record['revision']}
            if credits:
                result['restCredits'] = credits
            return result
    def configure(self,payload):
        if self.desktop_updater is not None:
            with self.lock:
                self.require_writable()
                self.desktop_updater.configure(payload.get('auto'), dump)
                return self.info()
        repo=str(payload.get('repo','')).strip()
        if repo and (not REPO.fullmatch(repo) or repo.split('/')[1] in {'.','..'}): raise ValueError('请输入 GitHub 用户名/仓库名（公开仓库）')
        obj={'repo':repo,'auto':bool(payload.get('auto'))}; dump(self.config,obj); self.settings=obj; self.candidate=None; return self.info()
    def check(self):
        if not self.updates_enabled:
            if self.desktop_updater is not None:
                return self.desktop_updater.manual_check(self.check_desktop)
            return self.check_desktop()
        repo=self.settings.get('repo','')
        if not repo: return {'available':False,'message':'尚未配置 GitHub 仓库；本地使用不受影响。'}
        if not REPO.fullmatch(repo): raise ValueError('仓库配置无效')
        rel, tag, v = latest_release(repo)
        if ver(v)<=ver(self.active['current']): self.candidate=None; return {'available':False,'message':'当前已是最新版本或更高版本。'}
        assets=[a for a in rel.get('assets',[]) if a.get('name')==ASSET and a.get('state')=='uploaded']
        if len(assets)!=1: raise ValueError('正式版本缺少唯一的 '+ASSET+' 发布附件')
        a=assets[0]; digest=a.get('digest') or ''; url='https://github.com/'+repo+'/releases/download/'+tag+'/'+ASSET
        if a.get('browser_download_url','').lower()!=url.lower() or not re.fullmatch('sha256:[a-fA-F0-9]{64}',digest) or not 0<a.get('size',0)<=LIMIT: raise ValueError('发布附件来源、大小或 SHA-256 信息不完整')
        self.candidate={'version':v,'url':url,'digest':digest.split(':')[1].lower(),'size':a['size'],'notes':str(rel.get('body') or '')[:4000]}
        return {'available':True,'version':v,'notes':self.candidate['notes'],'message':'发现正式版本 '+v}
    def check_public_desktop_release(self, *, api_error=None):
        from desktop_release_web import web_release_assets
        from desktop_update import NETWORK_ERRORS, network_error, version_parts

        try:
            latest = desktop_release_feed()
        except NETWORK_ERRORS + (ValueError, ElementTree.ParseError):
            latest = None
        updater = self.desktop_updater
        if latest is None:
            if api_error is not None:
                message = network_error(api_error)
                result = updater.unavailable(message)
                if updater.last_release:
                    return result
                raise ValueError(message) from api_error
            return updater.unavailable('暂时无法确认最新桌面版。可以继续离线使用，或打开 GitHub 发布页手动下载。')

        release, tag, version = latest
        if version_parts(version) > version_parts(updater.version):
            try:
                release['assets'] = web_release_assets(tag, read_remote, desktop_asset_size)
            except NETWORK_ERRORS + (ValueError,):
                result = updater.consider(release, tag, version, from_public_page=True)
                result['confirmed'] = False
                return result
        result = updater.consider(release, tag, version, from_public_page=True)
        return updater.record_release_check(result, source='public')

    def check_desktop(self):
        if self.desktop_updater is not None:
            from desktop_update import NETWORK_ERRORS, rate_limit_wait, version_parts

            updater = self.desktop_updater
            if updater.keys:
                try:
                    manifest = latest_desktop_manifest(updater.keys)
                except NETWORK_ERRORS + (ValueError,):
                    manifest = None
                prior_version = updater.last_release['version'] if updater.last_release else updater.version
                minimum = max(version_parts(updater.version), version_parts(prior_version))
                if manifest and version_parts(manifest[2]) >= minimum:
                    return updater.record_release_check(updater.consider(*manifest), source='manifest')
            if updater.api_check_deferred():
                return self.check_public_desktop_release()
            try:
                latest = latest_desktop_release()
            except NETWORK_ERRORS as error:
                wait = rate_limit_wait(error)
                if wait is not None:
                    updater.defer_api_check(wait)
                    return self.check_public_desktop_release()
                return self.check_public_desktop_release(api_error=error)
            except ValueError:
                return self.check_public_desktop_release()
            if latest is None:
                return updater.unavailable('GitHub 上暂无桌面版发布，当前版本可继续使用。')
            return updater.record_release_check(updater.consider(*latest), source='rest')
        try:
            release, tag, version = latest_release(OFFICIAL_REPO)
        except HTTPError as error:
            if error.code == 429 or (error.code == 403 and error.headers and (
                error.headers.get('X-RateLimit-Remaining') == '0' or error.headers.get('Retry-After')
            )):
                try:
                    return desktop_release_page()
                except (URLError, TimeoutError, ValueError) as page_error:
                    raise ValueError('GitHub API 暂时限流。可打开 GitHub 发布页查看。') from page_error
            raise ValueError(f'GitHub 返回 HTTP {error.code}。可打开 GitHub 发布页查看。') from error
        except (URLError, TimeoutError) as error:
            if isinstance(getattr(error, 'reason', None), ssl.SSLCertVerificationError):
                raise ValueError('无法验证 GitHub 的 HTTPS 证书。可打开 GitHub 发布页查看。') from error
            raise ValueError('暂时无法连接 GitHub。可打开 GitHub 发布页查看。') from error
        expected_url = f'{OFFICIAL_RELEASES}/download/{tag}/{DESKTOP_ASSET}'
        has_desktop_package = any(
            asset.get('name') == DESKTOP_ASSET
            and asset.get('state') == 'uploaded'
            and asset.get('browser_download_url') == expected_url
            and re.fullmatch(r'sha256:[a-fA-F0-9]{64}', asset.get('digest') or '')
            for asset in release.get('assets', [])
        )
        available = has_desktop_package and ver(version) > ver(self.base_version)
        if available:
            message = f'发现桌面版 {version}。请前往 GitHub 发布页下载 {DESKTOP_ASSET}。'
        elif not has_desktop_package:
            message = f'GitHub 最新发布为 {version}，其中没有可用的 Windows 桌面更新包。'
        else:
            message = f'当前桌面版 {self.base_version} 已是最新或高于 GitHub 上的桌面版。'
        return {
            'available': available,
            'version': version,
            'notes': str(release.get('body') or '')[:4000],
            'releaseUrl': f'{OFFICIAL_RELEASES}/tag/{tag}',
            'message': message,
        }
    def require_writable(self):
        if self._validating_startup:
            raise ValueError('桌面程序正在核对升级后的数据，请稍等。')
        if self._desktop_update_pending:
            raise ValueError('桌面更新已开始，请等待应用重启后再修改。')

    def require_idle_update(self):
        self.require_writable()
        if self.timer is not None and self.timer_snapshot()['running']:
            raise ValueError('计时正在进行，请暂停计时后再安装更新。')

    def prepare_desktop_update(self, version):
        with self.lock:
            self.require_idle_update()
        return self.desktop_updater.prepare(version, open_remote)

    def launch_desktop_update(self):
        with self.update_lock, self.lock:
            self.require_idle_update()
            self.desktop_updater.launch()
            self._desktop_update_pending = True
            return True

    def install(self,v):
        c=self.candidate
        if not c or c['version']!=v or ver(v)<=ver(self.active['current']): raise ValueError('请重新检查更新')
        raw=read_remote(c['url']);
        if len(raw)!=c['size'] or hashlib.sha256(raw).hexdigest()!=c['digest'] or html_version(raw)!=v: raise ValueError('更新校验失败，旧版未改动')
        with self.lock:
            self.backup('before-update'); atomic(self.path(v),raw)
            pointer={'current':v,'previous':self.active['current']}; dump(self.pointer,pointer); self.active=pointer; self.candidate=None; return self.info()
    def rollback(self):
        v=self.active.get('previous')
        if not v: raise ValueError('没有可回退的版本')
        if html_version(self.path(v).read_bytes())!=v: raise ValueError('旧版文件异常')
        self.backup('before-rollback'); pointer={'current':v,'previous':self.active['current']}; dump(self.pointer,pointer); self.active=pointer; self.candidate=None; return self.info()

class Handler(BaseHTTPRequestHandler):
    vendor_assets = {'/vendor/quill.js': 'text/javascript; charset=utf-8',
                     '/vendor/quill.snow.css': 'text/css; charset=utf-8'}
    workbench_assets = {'/health-workbench.js': 'text/javascript; charset=utf-8',
                     '/health-workbench.css': 'text/css; charset=utf-8',
                     '/health-reports.js': 'text/javascript; charset=utf-8',
                     '/daily-plan.js': 'text/javascript; charset=utf-8',
                     '/daily-plan.css': 'text/css; charset=utf-8'}

    def log_message(self,*args): pass
    def send(self,status,data,ctype='application/json; charset=utf-8'):
        raw=data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(raw))); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('X-Frame-Options','DENY'); self.send_header('Referrer-Policy','no-referrer'); self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"); self.end_headers(); self.wfile.write(raw)
    def trusted(self):
        return self.headers.get('Host')==self.server.host and self.headers.get('Sec-Fetch-Site','') not in ('cross-site','same-site') and (not self.headers.get('Origin') or self.headers.get('Origin')=='http://'+self.server.host)
    def do_GET(self):
        if not self.trusted():
            return self.send(403, {'code': 'origin_denied', 'error': '仅允许本机访问'})
        s = self.server.state
        try:
            if self.path in self.vendor_assets:
                asset = s.base.parent / 'vendor' / self.path.rsplit('/', 1)[-1]
                if asset.is_file():
                    return self.send(200, asset.read_bytes(), self.vendor_assets[self.path])
                return self.send(404, {'error': '未找到编辑器资源'})
            if self.path in self.workbench_assets:
                asset = s.base.parent / self.path[1:]
                if asset.is_file():
                    return self.send(200, asset.read_bytes(), self.workbench_assets[self.path])
                return self.send(404, {'error': '未找到工作台资源'})
            if self.path == '/api/ping':
                return self.send(200, {'service': s.service, 'root_id': s.root_id})
            if self.path == '/api/timer' and s.timer is not None:
                return self.send(200, s.timer_snapshot())
            with s.lock:
                if self.path in ('/', '/index.html'):
                    return self.send(200, s.page(), 'text/html; charset=utf-8')
                if self.path == '/api/state':
                    snapshot = s.timer_snapshot() if s.timer is not None else None
                    record = {
                        **s.record, 'token': s.token, 'service': s.service, 'root_id': s.root_id, **s.info(),
                    }
                    private = {mood_journal.KEY, health_profile.KEY, daily_plan.KEY}
                    if s.data_management is not None and private.intersection(record.get('data') or {}):
                        record['data'] = {key: value for key, value in record['data'].items() if key not in private}
                    if snapshot is not None:
                        record.update(sharedTimer=True, timer=snapshot)
                    elif s.timer_enabled:
                        record.setdefault('timer', None)
                    else:
                        record.pop('timer', None)
                    return self.send(200, record)
            self.send(404,{'error':'未找到'})
        except Exception as e: self.send(500,{'error':str(e)})
    def rollback_locked(self,s):
        with s.lock: return s.rollback()
    def do_POST(self):
        s=self.server.state
        if not self.trusted():
            return self.send(403, {'code': 'origin_denied', 'error': '请求来源未授权'})
        token = self.headers.get('X-Slowly-Token', '')
        if not secrets.compare_digest(token.encode(), s.token.encode()):
            return self.send(403, {'code': 'session_expired', 'error': '本地会话已失效，请重新连接'})
        if self.headers.get_content_type() != 'application/json':
            return self.send(415, {'error': '请求必须使用 JSON'})
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=LIMIT: raise ValueError('请求大小不正确')
            p=json.loads(self.rfile.read(size));
            if not isinstance(p,dict): raise ValueError('请求格式不正确')
            if self.path == '/api/save':
                return self.send(200, s.save(p))
            if self.path == '/api/timer' and s.timer is not None:
                if type(p.get('seq')) is not int:
                    raise ValueError('缺少计时状态序号，请刷新后重试')
                return self.send(200, s.timer_command(p.get('action'), p['seq']))
            if self.path.startswith('/api/data/') and s.data_management is not None:
                result = s.data_management.operation(self.path.removeprefix('/api/data/'), p)
                return self.send(200, result) if result is not None else self.send(404, {'error': '未找到'})
            if self.path.startswith('/api/mood/'):
                result = s.mood_operation(self.path.removeprefix('/api/mood/'), p)
                return self.send(200, result) if result is not None else self.send(404, {'error': '未找到'})
            if self.path.startswith('/api/health/'):
                result = s.health_operation(self.path.removeprefix('/api/health/'), p)
                return self.send(200, result) if result is not None else self.send(404, {'error': '未找到'})
            if self.path.startswith('/api/plan/'):
                result = s.plan_operation(self.path.removeprefix('/api/plan/'), p)
                return self.send(200, result) if result is not None else self.send(404, {'error': '未找到'})
            operations = {
                '/api/config': lambda: s.configure(p), '/api/check': s.check,
                '/api/install': lambda: s.install(p.get('version')), '/api/rollback': lambda: self.rollback_locked(s),
            }
            if s.desktop_updater is not None and not s.updates_enabled:
                operations['/api/desktop-install'] = lambda: s.prepare_desktop_update(p.get('version'))
            fn = operations.get(self.path)
            if fn is None:
                return self.send(404, {'error': '未找到'})
            desktop_operations = {'/api/check'}
            if s.desktop_updater is not None:
                desktop_operations.update(('/api/config', '/api/desktop-install'))
            if not s.updates_enabled and self.path not in desktop_operations:
                return self.send(403, {'error': '桌面版请通过 GitHub 发布页下载完整更新包'})
            with s.update_lock:
                result=fn()
            self.send(200,result)
        except Exception as e: self.send(400,{'error':str(e)})

def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--port',type=int,default=8765); parser.add_argument('--no-browser',action='store_true'); parser.add_argument('--rollback',action='store_true'); a=parser.parse_args()
    try:
        server=ThreadingHTTPServer(('127.0.0.1',a.port),Handler); s=State(verify=not a.rollback); server.state=s; server.host=f'127.0.0.1:{server.server_port}'
        if a.rollback:
            print('已回退至',s.rollback()['version']); server.server_close(); return 0
    except Exception as e: print('无法启动：',e); return 1
    url='http://'+server.host+'/'; print('慢一点正在运行：'+url+'\n请保持此窗口打开；关闭窗口后服务停止。',flush=True)
    if not a.no_browser: webbrowser.open(url)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()
    return 0
if __name__=='__main__': sys.exit(main())

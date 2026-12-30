"""Signed, full-program updates for the Windows desktop build."""

import ctypes
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import time
from contextlib import contextmanager
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from http.client import HTTPException
from socket import timeout as SocketTimeout
from ssl import SSLCertVerificationError

from desktop_build import DESKTOP_VERSION, TRUSTED_RELEASE_KEYS

OFFICIAL_REPO = 'qinjin0321-dot/Slowly-Health'
RELEASES = f'https://github.com/{OFFICIAL_REPO}/releases'
TAG_PREFIX = 'desktop-v'
EXE_NAME = 'SlowlyHealth.exe'
SIGNATURE_NAME = EXE_NAME + '.sig'
SETUP_NAME = 'SlowlyHealth-Setup.exe'
MAX_EXE_BYTES = 256 * 1024 * 1024
MAX_DOWNLOAD_SECONDS = 180
STARTUP_CHECK_INTERVAL = 6 * 60 * 60
RUNNING_CHECK_INTERVAL = 12 * 60 * 60
MANUAL_CHECK_INTERVAL = 15
INITIAL_CHECK_RETRY = 5 * 60
MAX_CHECK_RETRY = 60 * 60
VERSION_PATTERN = re.compile(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}\Z')
SHA256 = re.compile(r'[a-f0-9]{64}\Z')

STAGE_PREFIX = '.SlowlyHealth-update-'
STAGED = 'payload.exe'
HELPER = 'update-worker.exe'
BACKUP = 'previous.exe'
READY = 'ready'
RECEIPT = 'receipt.json'
PENDING = 'desktop-update-pending.json'
RESULT = 'desktop-update-result.json'
MANIFEST = 'files.json'
PROFILE_FILES = ('config.local.json', 'desktop-update.json', 'desktop-window.json', 'data/health.json')
DATABASE_FILE = 'data/health.sqlite3'
DATABASE_SIDECARS = tuple(DATABASE_FILE + suffix for suffix in ('-wal', '-shm', '-journal'))
ADDITIONAL_PROFILE_FILES = ('data-backup.json', DATABASE_FILE, *DATABASE_SIDECARS)
NETWORK_ERRORS = (OSError, HTTPException)


def rate_limit_wait(error):
    if not isinstance(error, HTTPError) or error.code not in (403, 429):
        return None
    headers = error.headers or {}
    retry_after = headers.get('Retry-After', '')
    exhausted = headers.get('X-RateLimit-Remaining') == '0'
    if error.code == 403 and not exhausted and not retry_after:
        return None
    retry = int(retry_after) if re.fullmatch(r'[0-9]{1,12}', retry_after) else 0
    reset_at = headers.get('X-RateLimit-Reset', '') if exhausted else ''
    remaining = int(reset_at) - time.time() if re.fullmatch(r'[0-9]{1,12}', reset_at) else 0
    return max(0, retry, remaining) or 60


def network_error(error, *, download=False):
    reason = error.reason if isinstance(error, URLError) else error
    action = '下载更新包' if download else '检查桌面更新'
    if isinstance(reason, SSLCertVerificationError):
        return f'{action}失败，无法验证 GitHub 的 HTTPS 证书。'
    if isinstance(reason, (TimeoutError, SocketTimeout)):
        return f'{action}超时，请检查网络后重试。'
    if isinstance(error, HTTPError):
        if rate_limit_wait(error) is not None:
            return f'{action}暂不可用，GitHub 暂时限制了访问频率。可打开 GitHub 发布页查看。'
        if error.code == 403:
            return f'{action}暂不可用，GitHub 拒绝了本次请求。可打开 GitHub 发布页查看。'
        return f'{action}失败，GitHub 返回 HTTP {error.code}。请稍后重试。'
    if download:
        return '更新下载中断，请检查网络或安装目录的可用空间后重试。当前版本仍可使用。'
    return '暂时无法连接 GitHub，请检查网络后重试。当前版本可离线使用。'


def version_parts(version):
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise ValueError('桌面版本号不正确')
    return tuple(map(int, version.split('.')))


def signed_payload(version, size, digest):
    version_parts(version)
    if (type(size) is not int or not 0 < size <= MAX_EXE_BYTES
            or not isinstance(digest, str) or not SHA256.fullmatch(digest)):
        raise ValueError('桌面更新包大小或摘要无效')
    return f'SlowlyHealth Windows release v1\n{OFFICIAL_REPO}\n{version}\n{EXE_NAME}\n{size}\n{digest}\n'.encode('ascii')


def verify_signature(payload, signature, keys):
    """Verify RSA PKCS#1 v1.5 / SHA-256 using Windows CNG."""
    if not keys:
        return False

    class Padding(ctypes.Structure):
        _fields_ = [('algorithm', ctypes.c_wchar_p)]

    cng = ctypes.WinDLL('bcrypt')
    handle = ctypes.c_void_p
    uint = ctypes.c_ulong
    pointer = ctypes.c_void_p
    for name, args in (
        ('BCryptOpenAlgorithmProvider', [ctypes.POINTER(handle), ctypes.c_wchar_p, ctypes.c_wchar_p, uint]),
        ('BCryptImportKeyPair', [handle, handle, ctypes.c_wchar_p, ctypes.POINTER(handle), pointer, uint, uint]),
        ('BCryptVerifySignature', [handle, pointer, pointer, uint, pointer, uint, uint]),
        ('BCryptDestroyKey', [handle]),
        ('BCryptCloseAlgorithmProvider', [handle, uint]),
    ):
        function = getattr(cng, name)
        function.argtypes = args
        function.restype = ctypes.c_long

    algorithm = handle()
    if cng.BCryptOpenAlgorithmProvider(ctypes.byref(algorithm), 'RSA', None, 0) != 0:
        raise OSError('无法初始化 Windows RSA 验证')
    try:
        digest = ctypes.create_string_buffer(hashlib.sha256(payload).digest())
        signed = ctypes.create_string_buffer(signature)
        padding = Padding('SHA256')
        for exponent_hex, modulus_hex in keys:
            exponent, modulus = bytes.fromhex(exponent_hex), bytes.fromhex(modulus_hex)
            if len(modulus) < 256 or len(signature) != len(modulus):
                continue
            header = struct.pack('<6I', 0x31415352, len(modulus) * 8, len(exponent), len(modulus), 0, 0)
            data = header + exponent + modulus
            key = handle()
            if cng.BCryptImportKeyPair(algorithm, None, 'RSAPUBLICBLOB', ctypes.byref(key),
                                       ctypes.create_string_buffer(data), len(data), 0) != 0:
                continue
            try:
                if cng.BCryptVerifySignature(key, ctypes.byref(padding), digest, 32,
                                             signed, len(signature), 2) == 0:
                    return True
            finally:
                cng.BCryptDestroyKey(key)
        return False
    finally:
        cng.BCryptCloseAlgorithmProvider(algorithm, 0)


@dataclass(frozen=True)
class Asset:
    url: str
    size: int
    digest: str


def exact_asset(release, tag, name, max_size):
    entries = release.get('assets')
    if not isinstance(entries, list):
        return None
    assets = [item for item in entries if isinstance(item, dict) and item.get('name') == name]
    if len(assets) != 1:
        return None
    asset = assets[0]
    url = f'{RELEASES}/download/{tag}/{name}'
    size = asset.get('size')
    digest = asset.get('digest') or ''
    if (asset.get('state') != 'uploaded' or asset.get('browser_download_url') != url
            or type(size) is not int or not 0 < size <= max_size
            or not isinstance(digest, str) or not digest.startswith('sha256:')
            or not SHA256.fullmatch(digest[7:].lower())):
        return None
    return Asset(url, size, digest[7:].lower())


def validate_asset_url(url):
    dest = urlsplit(url)
    if (dest.scheme != 'https' or dest.hostname not in ('github.com', 'release-assets.githubusercontent.com',
                                                      'objects.githubusercontent.com')
            or dest.username or dest.password or dest.port not in (None, 443)):
        raise ValueError('拒绝非官方 GitHub 附件地址')


def download_asset(asset, op, target, timeout=MAX_DOWNLOAD_SECONDS):
    digest = hashlib.sha256()
    length = 0
    deadline = time.monotonic() + timeout
    partial = target.with_name(target.name + '.part')
    with op(asset.url, 'application/octet-stream') as response, partial.open('xb') as file:
        validate_asset_url(response.geturl())
        read = getattr(response, 'read1', response.read)
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError('更新下载超过时限')
            chunk = read(1024 * 1024)
            if not chunk:
                break
            length += len(chunk)
            if length > asset.size:
                raise ValueError('桌面更新附件大小不符')
            digest.update(chunk)
            file.write(chunk)
        file.flush()
        os.fsync(file.fileno())
    if length != asset.size or digest.hexdigest() != asset.digest:
        raise ValueError('桌面更新附件完整性校验失败')
    partial.replace(target)


class DesktopUpdater:
    def __init__(self, data_dir, executable=None, *, keys=None, version=DESKTOP_VERSION):
        self.data_dir = Path(data_dir).resolve()
        self.executable = Path(executable).resolve() if executable else None
        self.keys = TRUSTED_RELEASE_KEYS if keys is None else keys
        self.version = version
        version_parts(version)
        self.config = self.data_dir / 'desktop-update.json'
        self.check_cache_file = self.data_dir / 'desktop-update-check.json'
        self.candidate = None
        self.latest = None
        self.staged = None
        self.retry_api_after = 0
        self.retry_api_at = 0
        self.manual_retry_after = 0
        self.check_retry = INITIAL_CHECK_RETRY
        self.last_checked = 0
        self.last_release = None
        self.auto = True
        if self.config.exists():
            try:
                saved = json.loads(self.config.read_text(encoding='utf-8')).get('auto')
                if type(saved) is bool:
                    self.auto = saved
            except (OSError, ValueError, AttributeError):
                pass
        self.load_check_cache()

    def load_check_cache(self):
        try:
            saved = read_json(self.check_cache_file)
        except (OSError, ValueError):
            return
        retry_at = saved.get('retryApiAt')
        if type(retry_at) is int and retry_at > time.time():
            self.retry_api_at = retry_at
            self.retry_api_after = time.monotonic() + retry_at - time.time()
        known = saved.get('lastRelease')
        if not isinstance(known, dict):
            return
        try:
            version_parts(known.get('version'))
        except ValueError:
            return
        checked = known.get('checkedAt')
        if type(checked) is not int or not 0 < checked <= time.time() or not isinstance(known.get('notes'), str):
            return
        self.last_checked = checked
        self.last_release = {'version': known['version'], 'checkedAt': checked, 'notes': known['notes'][:4000]}
        self.unavailable('已保留上次确认的版本信息，可手动检查更新。')

    def save_check_cache(self):
        try:
            write_json(self.check_cache_file, {'lastRelease': self.last_release, 'retryApiAt': self.retry_api_at})
        except OSError:
            pass  # Version checks still work if the temporary metadata cache cannot be saved.

    def record_release_check(self, result, *, source):
        result.update(confirmed=True, source=source)
        self.check_retry = INITIAL_CHECK_RETRY
        version = result['latestVersion']
        if version:
            self.last_checked = int(time.time())
            self.last_release = {'version': version, 'notes': result['notes'], 'checkedAt': self.last_checked}
            self.save_check_cache()
        return result

    def next_automatic_check(self, *, startup=False):
        interval = STARTUP_CHECK_INTERVAL if startup else RUNNING_CHECK_INTERVAL
        return max(0, self.last_checked + interval - time.time()) if self.last_checked else 0

    def retry_automatic_check(self):
        delay = self.check_retry
        if delay == RUNNING_CHECK_INTERVAL:
            self.check_retry = INITIAL_CHECK_RETRY
        else:
            self.check_retry = RUNNING_CHECK_INTERVAL if delay == MAX_CHECK_RETRY else min(delay * 2, MAX_CHECK_RETRY)
        return delay

    def manual_check(self, check):
        if self.latest is not None and time.monotonic() < self.manual_retry_after:
            return self.latest
        try:
            return check()
        finally:
            self.manual_retry_after = time.monotonic() + MANUAL_CHECK_INTERVAL

    def configure(self, auto, write_json):
        new_auto = auto is True
        write_json(self.config, {'auto': new_auto})
        self.auto = new_auto

    def consider(self, release, tag, version, *, from_public_page=False):
        self.candidate = None
        if tag != TAG_PREFIX + version:
            return self.unavailable('GitHub 上暂无桌面版发布。')
        package = exact_asset(release, tag, EXE_NAME, MAX_EXE_BYTES)
        signature = exact_asset(release, tag, SIGNATURE_NAME, 1024)
        setup = exact_asset(release, tag, SETUP_NAME, MAX_EXE_BYTES)
        newer = version_parts(version) > version_parts(self.version)
        installable = bool(package and signature and newer and self.keys and self.executable)
        if installable:
            self.candidate = (version, package, signature)
            message = f'发现桌面版 {version}。请检查更新内容后确认安装。'
        elif from_public_page and not newer:
            message = f'当前桌面版 {self.version} 已是最新或高于 GitHub 发布动态中的桌面版。'
        elif from_public_page and not (package and signature):
            message = f'GitHub 发布动态显示桌面版 {version}，暂时无法读取更新附件，请稍后重试。'
        elif not (package and signature):
            message = f'GitHub 最新发布为 {version}，该发布尚无可验证的完整 Windows 更新包。'
        elif not newer:
            message = f'当前桌面版 {self.version} 已是最新或高于 GitHub 上的桌面版。'
        else:
            message = '当前构建缺少正式发布签名信任配置，安装入口已停用。'
        self.latest = {
            'available': installable,
            'version': version,
            'latestVersion': version,
            'currentVersion': self.version,
            'notes': str(release.get('body') or '')[:4000],
            'releaseUrl': f'{RELEASES}/tag/{tag}',
            'message': message,
        }
        if setup:
            self.latest['setupUrl'] = setup.url
        return self.latest

    def unavailable(self, message):
        self.candidate = None
        known = self.last_release
        version = known['version'] if known else None
        self.latest = {'available': False, 'version': version, 'latestVersion': version, 'currentVersion': self.version,
                       'notes': known['notes'] if known else '', 'releaseUrl': f'{RELEASES}/tag/{TAG_PREFIX}{version}' if known else RELEASES,
                       'message': message, 'cached': bool(known), 'confirmed': False}
        return self.latest

    def api_check_deferred(self):
        return time.monotonic() < self.retry_api_after

    def defer_api_check(self, seconds):
        self.retry_api_after = time.monotonic() + seconds
        self.retry_api_at = int(time.time() + seconds + 0.999)
        self.save_check_cache()

    def result(self):
        try:
            return read_json(self.data_dir / RESULT)
        except (OSError, ValueError):
            return None

    def prepare(self, version, op):
        if not self.candidate or self.candidate[0] != version or not self.executable or not self.keys:
            raise ValueError('请先检查可安装的正式桌面版本')
        if self.staged is not None:
            if read_json(self.staged / RECEIPT)['version'] == version:
                return {'prepared': True, 'version': version}
            raise ValueError('另一份桌面更新正在等待安装')
        if self.executable.name.lower() != EXE_NAME.lower():
            raise ValueError(f'请以 {EXE_NAME} 作为桌面程序文件名')
        _, package, signature = self.candidate
        try:
            stage = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=self.executable.parent))
        except OSError as error:
            raise ValueError('无法在软件目录暂存更新，请检查写入权限和磁盘空间。当前版本仍可使用。') from error
        try:
            signature_file = stage / SIGNATURE_NAME
            download_asset(signature, op, signature_file)
            if not verify_signature(signed_payload(version, package.size, package.digest),
                                    signature_file.read_bytes(), self.keys):
                raise ValueError('桌面更新签名无效，已保留原版本')
            download_asset(package, op, stage / STAGED)
            receipt = {'version': version, 'package': asdict(package), 'data_dir': str(self.data_dir)}
            write_json(stage / RECEIPT, receipt)
            shutil.copy2(self.executable, stage / HELPER)
        except BaseException as error:
            # All entries are known files under the new sibling staging directory.
            for name in (SIGNATURE_NAME, STAGED, RECEIPT, HELPER):
                (stage / name).unlink(missing_ok=True)
                (stage / (name + '.part')).unlink(missing_ok=True)
            stage.rmdir()
            if isinstance(error, NETWORK_ERRORS):
                raise ValueError(network_error(error, download=True)) from error
            raise
        self.staged = stage
        return {'prepared': True, 'version': version}

    def launch(self):
        pending = self.data_dir / PENDING
        if pending.exists():
            raise ValueError('桌面更新已在安装，请等待完成。')
        stage = self.staged
        if stage is None:
            raise ValueError('桌面更新包尚未校验完成')
        helper = stage / HELPER
        reservation = {'stage': str(stage), 'phase': 'waiting', 'parent': os.getpid()}
        write_json(pending, reservation)
        try:
            helper_process = start_helper(helper, stage)
        except OSError as error:
            pending.unlink(missing_ok=True)
            raise ValueError('无法启动桌面更新程序，当前版本仍可使用。') from error
        # The worker refreshes the owner after this app exits and releases its lock.
        try:
            write_json(pending, {**reservation, 'worker': helper_process.pid})
        except OSError:
            pass
        self.staged = None


def read_json(path):
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('桌面更新状态格式不正确')
    return value


def write_json(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + '-', delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(json.dumps(value, ensure_ascii=False).encode('utf-8'))
            file.flush()
            os.fsync(file.fileno())
            file.close()
            temp.replace(path)
        finally:
            file.close()
            temp.unlink(missing_ok=True)


def atomic_copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=target.name + '-', delete=False) as file:
        temp = Path(file.name)
        try:
            with source.open('rb') as incoming:
                shutil.copyfileobj(incoming, file, 1024 * 1024)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            temp.replace(target)
        finally:
            file.close()
            temp.unlink(missing_ok=True)


def start_helper(helper, stage):
    return subprocess.Popen(
        [str(helper), '--desktop-update-worker', str(stage), '--desktop-update-parent', str(os.getpid())],
        close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW, env=fresh_process_env(),
    )


def protected_path(root, relative):
    parts = relative.split('/')
    if any(not part or part in ('.', '..') or ':' in part or '\\' in part for part in parts):
        raise ValueError('备份含无效文件路径')
    path = root
    for part in parts:
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('更新备份拒绝链接或重解析目录，请检查数据目录后重试。')
    return path


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open('rb') as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def archive_path(profile, stage):
    return protected_path(profile, f'backup/desktop-updates/{stage.name}')


def snapshot_profile(profile, stage):
    """Back up the active data and its configuration while the profile lock is held."""
    from data_store import copy_database

    archive = archive_path(profile, stage)
    archive.parent.mkdir(parents=True, exist_ok=True)
    files = set(PROFILE_FILES + ADDITIONAL_PROFILE_FILES)
    data = protected_path(profile, 'data')

    def inaccessible(error):
        raise error

    entries_to_walk = os.walk(data, onerror=inaccessible, followlinks=False) if data.exists() else ()
    for directory, children, names in entries_to_walk:
        for name in children:
            protected_path(profile, (Path(directory) / name).relative_to(profile).as_posix())
        for name in names:
            relative = (Path(directory) / name).relative_to(profile).as_posix()
            source = protected_path(profile, relative)
            if source.is_file():
                files.add(relative)
    with tempfile.TemporaryDirectory(prefix='.preparing-', dir=archive.parent) as directory:
        temporary = Path(directory)
        entries = {}
        for relative in sorted(files):
            source = protected_path(profile, relative)
            if not source.exists() or relative in DATABASE_SIDECARS:
                # SQLite's backup API incorporates committed journal pages.
                # A rollback quarantines any journals left by the new program.
                entries[relative] = None
            elif not source.is_file():
                raise ValueError('无法备份个人数据，更新已取消。')
            else:
                copy = temporary / 'files' / relative
                if relative == DATABASE_FILE:
                    copy_database(source, copy)
                else:
                    atomic_copy(source, copy)
                entries[relative] = fingerprint(copy)
        write_json(temporary / MANIFEST, entries)
        temporary.replace(archive)
    return archive


def restore_profile(profile, archive):
    entries = read_json(protected_path(archive, MANIFEST))
    if not set(PROFILE_FILES) <= entries.keys():
        raise ValueError('个人数据备份清单不完整')
    copies = {}
    for relative, digest in entries.items():
        if relative not in PROFILE_FILES + ADDITIONAL_PROFILE_FILES and not relative.startswith('data/'):
            raise ValueError('个人数据备份清单路径无效')
        target = protected_path(profile, relative)
        if target.exists() and not target.is_file():
            raise ValueError('回退发现异常数据路径，请保留更新备份。')
        if digest is None:
            copies[relative] = (None, target)
            continue
        source = protected_path(archive, 'files/' + relative)
        if not isinstance(digest, str) or not SHA256.fullmatch(digest) or fingerprint(source) != digest:
            raise ValueError('个人数据备份校验失败')
        copies[relative] = (source, target)
    # Clear journals from the failed candidate before restoring the backup
    # database. All paths and digests above are checked before applying changes.
    order = sorted(copies, key=lambda relative: relative not in DATABASE_SIDECARS)
    for relative in order:
        source, target = copies[relative]
        if source is not None:
            atomic_copy(source, target)
        elif target.exists():
            # Preserve files created by the failed version while returning the
            # active profile to its pre-upgrade state.
            quarantine = protected_path(archive, 'failed-version/' + relative)
            quarantine.parent.mkdir(parents=True, exist_ok=True)
            target.replace(quarantine)


def fresh_process_env():
    # The copied worker and the new executable own their bootloader lifetime.
    return {**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'}


def stage_target(stage):
    stage = Path(stage).resolve()
    if not stage.name.startswith(STAGE_PREFIX) or not (stage / RECEIPT).is_file():
        raise ValueError('桌面更新暂存目录无效')
    return stage, stage.parent / EXE_NAME


def process_alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.WaitForSingleObject.restype = ctypes.c_ulong
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 5
    try:
        return kernel.WaitForSingleObject(handle, 0) == 258
    finally:
        kernel.CloseHandle(handle)


def finish_update(profile, stage, status, message, backup=None, *, release=True):
    result = {'status': status, 'message': message}
    if backup is not None:
        result['backup'] = str(backup)
    write_json(profile / RESULT, result)
    if stage is not None:
        try:
            (stage / 'result.txt').write_text(message, encoding='utf-8')
        except OSError:
            pass  # The profile result is the authoritative outcome.
    if release:
        (profile / PENDING).unlink(missing_ok=True)


def startup_update_permitted(data_dir, ready_path, *, executable=None):
    """Run under desktop.single_instance before opening the local data service."""
    profile = Path(data_dir).resolve()
    pending = profile / PENDING
    if not pending.exists():
        return ready_path is None
    reservation = read_json(pending)
    phase = reservation['phase']
    if ready_path is None:
        if process_alive(reservation.get('worker')) or process_alive(reservation.get('parent')):
            return False
        if phase == 'waiting':
            finish_update(profile, None, 'failed', '上次更新在安装前中断，已保留原版本。')
            return True
    try:
        stage, target = stage_target(reservation['stage'])
    except ValueError as error:
        raise ValueError('上次更新中断，无法读取安装目录中的更新事务。请保留个人数据目录内的更新备份。') from error
    receipt = read_json(stage / RECEIPT)
    if Path(receipt['data_dir']).resolve() != profile:
        raise ValueError('桌面更新记录与当前数据目录不匹配')
    same_exe = executable is not None and Path(executable).resolve() == target
    if ready_path is not None:
        return bool(same_exe and phase == 'verifying' and Path(ready_path).absolute() == stage / READY
                    and process_alive(reservation.get('worker')))
    if not same_exe:
        return False
    ready = stage / READY
    if phase == 'verifying' and ready.is_file() and ready.read_text(encoding='ascii') == receipt['version']:
        check_file(target, Asset(**receipt['package']))
        finish_update(profile, stage, 'installed', f"已安装并确认桌面版 {receipt['version']}。",
                      archive_path(profile, stage))
        return True
    if phase not in ('replacing', 'verifying', 'restoring'):
        raise ValueError('桌面更新状态无法识别，请查看更新备份。')
    helper = stage / HELPER
    if not helper.is_file() or not (stage / BACKUP).is_file():
        raise ValueError('上次更新中断，回退程序缺失，请保留更新备份。')
    recovery = {**reservation, 'phase': 'restoring', 'parent': os.getpid(), 'worker': None}
    write_json(pending, recovery)
    try:
        process = start_helper(helper, stage)
    except OSError as error:
        raise ValueError('上次更新中断，无法启动回退程序，请保留更新备份。') from error
    try:
        write_json(pending, {**recovery, 'worker': process.pid})
    except OSError:
        pass
    return False


def mark_ready(executable, ready):
    ready = Path(ready).absolute()
    stage, target = stage_target(ready.parent)
    if ready != stage / READY or Path(executable).resolve() != target:
        raise ValueError('桌面更新验证路径无效')
    temporary = ready.with_suffix('.tmp')
    try:
        with temporary.open('x', encoding='ascii') as file:
            file.write(DESKTOP_VERSION)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(ready)
    finally:
        temporary.unlink(missing_ok=True)


def replace_while_unlocked(source, target, timeout=30):
    end = time.monotonic() + timeout
    while True:
        try:
            source.replace(target)
            return
        except PermissionError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.25)


def wait_for_parent(pid):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.WaitForSingleObject.restype = ctypes.c_ulong
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:  # process already exited
            return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.WaitForSingleObject(handle, 30_000) != 0:
            raise TimeoutError('慢一点尚未退出，更新已取消')
    finally:
        kernel.CloseHandle(handle)


def check_staged(stage, keys):
    receipt = json.loads((stage / RECEIPT).read_text(encoding='utf-8'))
    version = receipt['version']
    package = Asset(**receipt['package'])
    if version_parts(version) <= version_parts(DESKTOP_VERSION):
        raise ValueError('拒绝安装旧版桌面程序')
    signature = stage / SIGNATURE_NAME
    if signature.stat().st_size > 1024 or not verify_signature(
            signed_payload(version, package.size, package.digest), signature.read_bytes(), keys):
        raise ValueError('桌面更新签名无效')
    check_file(stage / STAGED, package)
    return receipt


def check_file(path, package):
    if path.stat().st_size != package.size:
        raise ValueError('桌面更新附件大小不符')
    if fingerprint(path) != package.digest:
        raise ValueError('桌面更新附件完整性校验失败')


def await_ready(process, ready, version, timeout=45):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if ready.is_file() and ready.read_text(encoding='ascii') == version:
            return True
        if process.poll() is not None:
            break
        time.sleep(0.1)
    return False


@contextmanager
def idle_profile(profile, timeout=15):
    # Use the same lock as the actual desktop process, including during rollback.
    from desktop import AlreadyRunning, single_instance

    expires = time.monotonic() + timeout
    while True:
        lock = single_instance(profile)
        try:
            lock.__enter__()
        except AlreadyRunning as error:
            if time.monotonic() >= expires:
                raise ValueError('数据仍在使用，暂时无法安全更新或回退。') from error
            time.sleep(0.2)
        else:
            break
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def owned_reservation(profile, stage, parent_pid):
    result = read_json(profile / PENDING)
    if Path(result['stage']).resolve() != stage or result['parent'] != parent_pid:
        raise ValueError('该桌面更新未获得当前实例确认')
    return result


def stop_candidate(process):
    if process is None or process.poll() is not None:
        return
    system = Path(os.environ['SystemRoot']) / 'System32'
    try:
        subprocess.run([str(system / 'taskkill.exe'), '/pid', str(process.pid), '/t', '/f'],
                       timeout=15, check=False, creationflags=subprocess.CREATE_NO_WINDOW)
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass  # Rollback is still gated on acquiring the now-idle data lock.


def rollback_update(profile, stage, target, reservation):
    archive = archive_path(profile, stage)
    backup = stage / BACKUP
    if fingerprint(backup) != reservation['backupSha256']:
        raise ValueError('旧程序备份校验失败')
    write_json(profile / PENDING, {**reservation, 'phase': 'restoring', 'worker': os.getpid()})
    restore_profile(profile, archive)
    replacement = stage / 'rollback.exe'
    atomic_copy(backup, replacement)
    replace_while_unlocked(replacement, target)
    return archive


def restart_previous(profile, stage, target, status, message, archive=None):
    finish_update(profile, stage, status, message, archive)
    try:
        subprocess.Popen([str(target), '--data-dir', str(profile)], close_fds=True, env=fresh_process_env())
    except OSError:
        finish_update(profile, stage, status, message + '请重新打开慢一点。', archive)
        return 2
    return 1


def run_worker(executable, stage, parent_pid, *, keys=TRUSTED_RELEASE_KEYS):
    """Install an authorized package and restart from a consistent profile."""
    reservation = profile = archive = candidate = None
    owns_update = False
    try:
        stage, target = stage_target(stage)
        if Path(executable).resolve() != stage / HELPER or not target.is_file():
            raise ValueError('桌面更新执行路径无效')
        receipt = read_json(stage / RECEIPT)
        profile = Path(receipt['data_dir']).resolve()
        reservation = owned_reservation(profile, stage, parent_pid)
        # Only the bootloader process registered by the exiting application
        # may enter this transaction. It refreshes the marker after locking.
        worker_pid = reservation.get('worker')
        if worker_pid is not None and worker_pid not in (os.getpid(), os.getppid()):
            raise ValueError('桌面更新已经由另一进程接管')
        owns_update = True
        recovering = reservation['phase'] == 'restoring'
        wait_for_parent(parent_pid)
        if not recovering:
            if reservation['phase'] != 'waiting':
                raise ValueError('桌面更新已处理，正在等待验证')
            receipt = check_staged(stage, keys)
        args = [str(target), '--data-dir', str(profile)]
        ready = stage / READY
        with idle_profile(profile):
            reservation = owned_reservation(profile, stage, parent_pid)
            if recovering:
                archive = rollback_update(profile, stage, target, reservation)
            else:
                if ready.exists() or reservation['phase'] != 'waiting':
                    raise ValueError('此桌面更新已经执行')
                backup = stage / BACKUP
                atomic_copy(target, backup)
                archive = snapshot_profile(profile, stage)
                package = Asset(**receipt['package'])
                check_file(stage / STAGED, package)
                reservation = {**reservation, 'phase': 'replacing', 'worker': os.getpid(),
                               'backupSha256': fingerprint(backup)}
                write_json(profile / PENDING, reservation)
                replace_while_unlocked(stage / STAGED, target)
                check_file(target, package)
                reservation['phase'] = 'verifying'
                write_json(profile / PENDING, reservation)
        if not recovering:
            candidate = subprocess.Popen(args + ['--desktop-update-ready', str(ready)], close_fds=True,
                                         env=fresh_process_env())
            if not await_ready(candidate, ready, receipt['version']):
                raise RuntimeError('新版本未能完成启动验证')
    except Exception as error:
        if not owns_update:
            return 1
        if reservation['phase'] == 'waiting':
            message = str(error) if isinstance(error, ValueError) else '更新准备失败，已保留原程序和个人记录。'
            if not process_alive(parent_pid):
                return restart_previous(profile, stage, target, 'failed', message, archive)
            finish_update(profile, stage, 'failed', message, archive)
            return 1
        stop_candidate(candidate)
        try:
            with idle_profile(profile):
                archive = rollback_update(profile, stage, target, reservation)
        except (OSError, ValueError, KeyError):
            finish_update(profile, stage, 'recovery-needed', '更新回退未完成，原程序和个人数据备份已保留。',
                          archive or archive_path(profile, stage), release=False)
            return 2
        return restart_previous(profile, stage, target, 'rolled-back',
                                '更新未能完成，已恢复旧程序和更新前的个人记录。', archive)
    if recovering:
        return restart_previous(profile, stage, target, 'rolled-back', '已恢复上次更新前的程序和个人记录。', archive)
    try:
        finish_update(profile, stage, 'installed', f"已安装并确认桌面版 {receipt['version']}。", archive)
    except OSError:
        # The next normal startup can finalize an independently verified ready marker.
        return 2
    return 0

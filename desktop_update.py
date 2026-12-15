"""Signed, full-program updates for the Windows desktop build."""

import ctypes
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import time
from urllib.parse import urlsplit


DESKTOP_VERSION = '2.4.0'
OFFICIAL_REPO = 'qinjin0321-dot/Slowly-Health'
RELEASES = f'https://github.com/{OFFICIAL_REPO}/releases'
EXE_NAME = 'SlowlyHealth.exe'
SIGNATURE_NAME = EXE_NAME + '.sig'
MAX_EXE_BYTES = 256 * 1024 * 1024
VERSION_PATTERN = re.compile(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}\Z')
SHA256 = re.compile(r'[a-f0-9]{64}\Z')

# Populate only with the release owner's authenticated RSA public exponent and
# modulus (big-endian hexadecimal). The preview has no production trust anchor.
TRUSTED_RELEASE_KEYS = ()

STAGE_PREFIX = '.SlowlyHealth-update-'
STAGED = 'payload.exe'
HELPER = 'update-worker.exe'
BACKUP = 'previous.exe'
READY = 'ready'
RECEIPT = 'receipt.json'


def version_parts(version):
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise ValueError('桌面版本号不正确')
    return tuple(map(int, version.split('.')))


def signed_payload(version, size, digest):
    version_parts(version)
    if type(size) is not int or not 0 < size <= MAX_EXE_BYTES or not SHA256.fullmatch(digest):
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
    assets = [item for item in release.get('assets', []) if item.get('name') == name]
    if len(assets) != 1:
        return None
    asset = assets[0]
    url = f'{RELEASES}/download/{tag}/{name}'
    size = asset.get('size')
    digest = asset.get('digest') or ''
    if (asset.get('state') != 'uploaded' or asset.get('browser_download_url') != url
            or type(size) is not int or not 0 < size <= max_size or not digest.startswith('sha256:')
            or not SHA256.fullmatch(digest[7:].lower())):
        return None
    return Asset(url, size, digest[7:].lower())


def download_asset(asset, op, target):
    digest = hashlib.sha256()
    length = 0
    with op(asset.url, 'application/octet-stream') as response, target.open('xb') as file:
        dest = urlsplit(response.geturl())
        if (dest.scheme != 'https' or dest.hostname not in ('github.com', 'release-assets.githubusercontent.com',
                                                          'objects.githubusercontent.com')
                or dest.username or dest.password or dest.port not in (None, 443)):
            raise ValueError('拒绝非官方 GitHub 附件地址')
        while True:
            chunk = response.read(1024 * 1024)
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


class DesktopUpdater:
    def __init__(self, data_dir, executable=None, *, keys=TRUSTED_RELEASE_KEYS):
        self.data_dir = Path(data_dir).resolve()
        self.executable = Path(executable).resolve() if executable else None
        self.keys = keys
        self.config = self.data_dir / 'desktop-update.json'
        self.candidate = None
        self.latest = None
        self.staged = None
        self.auto = False
        if self.config.exists():
            try:
                self.auto = json.loads(self.config.read_text(encoding='utf-8')).get('auto') is True
            except (OSError, ValueError, AttributeError):
                pass

    def configure(self, auto, write_json):
        new_auto = auto is True
        write_json(self.config, {'auto': new_auto})
        self.auto = new_auto

    def consider(self, release, tag, version):
        self.candidate = None
        package = exact_asset(release, tag, EXE_NAME, MAX_EXE_BYTES)
        signature = exact_asset(release, tag, SIGNATURE_NAME, 1024)
        newer = version_parts(version) > version_parts(DESKTOP_VERSION)
        installable = bool(package and signature and newer and self.keys and self.executable)
        if installable:
            self.candidate = (version, package, signature)
            message = f'发现桌面版 {version}。请检查更新内容后确认安装。'
        elif not (package and signature):
            message = f'GitHub 最新发布为 {version}，该发布尚无可验证的完整 Windows 更新包。'
        elif not newer:
            message = f'当前桌面版 {DESKTOP_VERSION} 已是最新或高于 GitHub 上的桌面版。'
        else:
            message = '当前构建缺少正式发布签名信任配置，安装入口已停用。'
        self.latest = {
            'available': installable,
            'version': version,
            'notes': str(release.get('body') or '')[:4000],
            'releaseUrl': f'{RELEASES}/tag/{tag}',
            'message': message,
        }
        return self.latest

    def prepare(self, version, op):
        if not self.candidate or self.candidate[0] != version or not self.executable or not self.keys:
            raise ValueError('请先检查可安装的正式桌面版本')
        if self.staged is not None:
            if json.loads((self.staged / RECEIPT).read_text(encoding='utf-8'))['version'] == version:
                return {'prepared': True, 'version': version}
            raise ValueError('另一份桌面更新正在等待安装')
        if self.executable.name.lower() != EXE_NAME.lower():
            raise ValueError(f'请以 {EXE_NAME} 作为桌面程序文件名')
        _, package, signature = self.candidate
        stage = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=self.executable.parent))
        try:
            signature_file = stage / SIGNATURE_NAME
            download_asset(signature, op, signature_file)
            if not verify_signature(signed_payload(version, package.size, package.digest),
                                    signature_file.read_bytes(), self.keys):
                raise ValueError('桌面更新签名无效，已保留原版本')
            download_asset(package, op, stage / STAGED)
            receipt = {'version': version, 'package': asdict(package), 'data_dir': str(self.data_dir)}
            (stage / RECEIPT).write_text(json.dumps(receipt), encoding='utf-8')
            shutil.copy2(self.executable, stage / HELPER)
        except BaseException:
            # All entries are known files under the new sibling staging directory.
            for name in (SIGNATURE_NAME, STAGED, RECEIPT, HELPER):
                (stage / name).unlink(missing_ok=True)
            stage.rmdir()
            raise
        self.staged = stage
        return {'prepared': True, 'version': version}

    def launch(self):
        stage = self.staged
        if stage is None:
            raise ValueError('桌面更新包尚未校验完成')
        self.staged = None
        helper = stage / HELPER
        try:
            subprocess.Popen([str(helper), '--desktop-update-worker', str(stage), '--desktop-update-parent', str(os.getpid())],
                             close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW, env=fresh_process_env())
        except OSError:
            self.staged = stage
            raise


def fresh_process_env():
    # The copied worker and the new executable own their bootloader lifetime.
    return {**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'}


def stage_target(stage):
    stage = Path(stage).resolve()
    if not stage.name.startswith(STAGE_PREFIX) or not (stage / RECEIPT).is_file():
        raise ValueError('桌面更新暂存目录无效')
    return stage, stage.parent / EXE_NAME


def mark_ready(executable, ready):
    ready = Path(ready).absolute()
    stage, target = stage_target(ready.parent)
    if ready != stage / READY or Path(executable).resolve() != target:
        raise ValueError('桌面更新验证路径无效')
    with ready.open('x', encoding='ascii') as file:
        file.write(DESKTOP_VERSION)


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
    digest = hashlib.sha256()
    with path.open('rb') as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b''):
            digest.update(chunk)
    if digest.hexdigest() != package.digest:
        raise ValueError('桌面更新附件完整性校验失败')


def await_ready(process, ready, version, timeout=45):
    end = time.monotonic() + timeout
    while time.monotonic() < end and process.poll() is None:
        if ready.is_file() and ready.read_text(encoding='ascii') == version:
            return True
        time.sleep(0.1)
    return False


def run_worker(executable, stage, parent_pid, *, keys=TRUSTED_RELEASE_KEYS):
    """Install an already confirmed package and restart, restoring the old binary on failure."""
    try:
        stage, target = stage_target(stage)
        if Path(executable).resolve() != stage / HELPER or not target.is_file():
            raise ValueError('桌面更新执行路径无效')
        receipt = check_staged(stage, keys)
        wait_for_parent(parent_pid)
        backup = stage / BACKUP
        shutil.copy2(target, backup)
        ready = stage / READY
        if ready.exists():
            raise ValueError('此桌面更新已经执行')
        check_file(stage / STAGED, Asset(**receipt['package']))
        replace_while_unlocked(stage / STAGED, target)
    except Exception as error:
        if isinstance(stage, Path) and stage.name.startswith(STAGE_PREFIX):
            (stage / 'result.txt').write_text(str(error), encoding='utf-8')
        return 1

    process = None
    args = [str(target), '--data-dir', receipt['data_dir']]
    try:
        check_file(target, Asset(**receipt['package']))
        process = subprocess.Popen(args + ['--desktop-update-ready', str(ready)], close_fds=True,
                                   env=fresh_process_env())
        if not await_ready(process, ready, receipt['version']):
            raise RuntimeError('新版本未能完成启动验证')
    except Exception as error:
        if process is not None and process.poll() is None:
            system = Path(os.environ['SystemRoot']) / 'System32'
            try:
                subprocess.run([str(system / 'taskkill.exe'), '/pid', str(process.pid), '/t', '/f'],
                               timeout=15, check=False, creationflags=subprocess.CREATE_NO_WINDOW)
            except (OSError, subprocess.TimeoutExpired):
                pass
        try:
            replace_while_unlocked(backup, target)
        except OSError as rollback_error:
            (stage / 'result.txt').write_text(f'{error}。回退遇到错误，旧程序已保存于 {backup.name}。\n{rollback_error}',
                                              encoding='utf-8')
            return 2
        (stage / 'result.txt').write_text(f'{error}，已恢复旧版本。', encoding='utf-8')
        subprocess.Popen(args, close_fds=True, env=fresh_process_env())
        return 1
    (stage / 'result.txt').write_text('已安装并验证新版本。', encoding='utf-8')
    return 0

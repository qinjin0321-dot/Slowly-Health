"""PyInstaller hook for disposable Windows update QA executables only."""

import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


def _argument(name):
    if sys.argv.count(name) != 1:
        return None
    position = sys.argv.index(name) + 1
    return sys.argv[position] if position < len(sys.argv) else None


def _fixture():
    root_value = os.environ['SLOWLY_P02_FIXTURE_ROOT']
    token = os.environ['SLOWLY_P02_FIXTURE_TOKEN']
    if not getattr(sys, 'frozen', False) or not re.fullmatch(r'[0-9a-f]{32}', token):
        raise ValueError('This QA executable requires an isolated fixture')
    root = Path(root_value).resolve(strict=True)
    if root.parent != Path(tempfile.gettempdir()).resolve() or not root.name.startswith('slowly-p02-update-qa-'):
        raise ValueError('QA root must be a unique child of the temporary directory')
    profile = root / 'profile'
    installation = root / 'application'
    if profile.resolve(strict=True) != profile or installation.resolve(strict=True) != installation:
        raise ValueError('QA fixture directories must not redirect outside the fixture')
    marker = root / 'fixture.json'
    if marker.resolve(strict=True) != marker:
        raise ValueError('QA marker must be local to the fixture')
    config = json.loads(marker.read_text(encoding='utf-8'))
    port = config['port']
    if config['token'] != token or type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError('Invalid QA fixture marker')

    executable = Path(sys.executable).resolve(strict=True)
    worker_arg = _argument('--desktop-update-worker')
    if worker_arg is not None:
        stage = Path(worker_arg).resolve(strict=True)
        if stage.parent != installation or not stage.name.startswith('.SlowlyHealth-update-') or executable != stage / 'update-worker.exe':
            raise ValueError('QA worker must target the isolated installation')
        receipt_file = stage / 'receipt.json'
        if receipt_file.resolve(strict=True) != receipt_file:
            raise ValueError('QA receipt must be inside its stage')
        receipt = json.loads(receipt_file.read_text(encoding='utf-8'))
        if Path(receipt['data_dir']).resolve(strict=True) != profile:
            raise ValueError('QA worker receipt must target the isolated profile')
    else:
        data_arg = _argument('--data-dir')
        if executable != installation / 'SlowlyHealth.exe' or data_arg is None or Path(data_arg).resolve(strict=True) != profile:
            raise ValueError('QA executable must run from the isolated installation and profile')
    return root, profile, installation, token, port, config


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _mock_target(url, version):
    request = urlsplit(url)
    if request.scheme == 'https' and not request.fragment:
        if request.netloc == 'api.github.com':
            base = '/repos/qinjin0321-dot/Slowly-Health/releases'
            if request.path == base and re.fullmatch(r'(?:per_page=[0-9]+(?:&page=[0-9]+)?|page=[0-9]+(?:&per_page=[0-9]+)?)?', request.query):
                return '/releases'
            if request.path == base + '/latest' and not request.query:
                return '/latest'
        if request.netloc == 'github.com' and not request.query:
            prefix = f'/qinjin0321-dot/Slowly-Health/releases/download/desktop-v{version}/'
            for asset in ('SlowlyHealth.exe', 'SlowlyHealth.exe.sig'):
                if request.path == prefix + asset:
                    return '/assets/' + asset
    raise ValueError('QA intercepted an unexpected GitHub request')


def _activate():
    root, profile, installation, token, port, config = _fixture()
    import launcher
    from desktop_build import DESKTOP_VERSION

    stage_name = config.get('stage')
    new_version, failures = {
        'P02': ('2.4.1', ('rollback',)),
        'P03': ('2.5.0', ('rollback-before-migration', 'rollback-after-migration')),
        'P04': ('2.6.0', ('rollback-after-profile-write',)),
        'P05': ('2.7.0', ('rollback-after-profile-write',)),
    }[stage_name]
    scenario = config.get('scenario')
    ready_arg = _argument('--desktop-update-ready')
    if scenario in failures and DESKTOP_VERSION == new_version and ready_arg is not None:
        ready = Path(ready_arg).resolve()
        if ready.name != 'ready' or ready.parent.parent != installation or not ready.parent.name.startswith('.SlowlyHealth-update-'):
            raise ValueError('QA readiness signal must target the isolated stage')
        if scenario in ('rollback-after-migration', 'rollback-after-profile-write'):
            from data_store import DatabaseStore
            store = DatabaseStore(profile)
            before = store.load()
            store.check_integrity()
            if scenario == 'rollback-after-profile-write':
                data = before['data']
                synthetic_day = {**data['days']['2026-12-13'], 'note': 'synthetic failed startup write'}
                changed = {**data, 'days': {**data['days'], '2026-12-18': synthetic_day}}
                if stage_name == 'P05':
                    from health_profile import KEY, empty_profile
                    changed[KEY] = empty_profile()
                store.save({**before, 'revision': before['revision'] + 1, 'data': changed}, expected_record=before)
        health = profile / 'data' / 'health.json'
        if health.resolve(strict=True) != health:
            raise ValueError('QA health fixture must be inside the isolated profile')
        data = json.loads(health.read_text(encoding='utf-8'))
        data['p02FixtureInterrupted'] = True
        health.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        (root / 'simulated-startup-failure').write_text(DESKTOP_VERSION, encoding='ascii')
        os._exit(42)

    loopback = build_opener(ProxyHandler({}), _NoRedirect())

    def open_remote(url, accept):
        target = _mock_target(url, new_version)
        request = Request(f'http://127.0.0.1:{port}{target}', headers={
            'Accept': accept,
            'X-Slowly-QA-Fixture': token,
        })
        response = loopback.open(request, timeout=6)
        response.url = url
        return response

    launcher.open_remote = open_remote


try:
    _activate()
except Exception:
    # A fixture executable without its verified workspace must never reach the app.
    os._exit(64)

"""Import the reviewed ZIP and validate public releases without using real health data."""
import hashlib
import pathlib
import sys
import tempfile
import time
import zipfile

ARCHIVE = pathlib.Path('Slowly-Health-V2.3-publish.zip')
SHA = 'c6a39a34437da4bb8aacde361641a8e98260ffa17d17a1fd11307b1f4116cac5'
PREFIX = 'Slowly-Health-V2.3/'
FILES = ('README.md','CHANGELOG.md','Start.bat','Rollback.bat','launcher.py','app/index.html',
         'tests/test_http.py','tests/test_launcher.py','publish.ps1','Publish.bat','.gitignore')
REPO = 'qinjin0321-dot/Slowly-Health'

def reviewed():
    raw = ARCHIVE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA:
        raise ValueError('ZIP SHA-256 mismatch; no source will be imported')
    with zipfile.ZipFile(ARCHIVE) as z:
        return {name: z.read(PREFIX + name) for name in FILES}

def patched(files):
    result = dict(files)
    page = files['app/index.html'].decode('utf-8')
    target = "updateCandidate=null;$('updateInstall').hidden=true;$('updateNotes').textContent='';"
    assert page.count(target) == 2, 'Unexpected V2.3.0 update UI'
    page = page.replace(target, target + "$('updateOpen').textContent='软件更新';").replace('2.3.0','2.3.1')
    result['app/index.html'] = page.encode('utf-8')
    t = files['tests/test_launcher.py'].decode('utf-8')
    t = t.replace("self.raw=l.BASE.read_bytes().replace(b'content=\"2.3.0\"',b'content=\"2.4.0\"',1)",
        "self.base_version=l.html_version(l.BASE.read_bytes()); a,b,c=l.ver(self.base_version); self.next_version=f'{a}.{b}.{c+1}'\n        self.raw=l.BASE.read_bytes().replace(f'content=\"{self.base_version}\"'.encode(),f'content=\"{self.next_version}\"'.encode(),1)")
    t = t.replace("'v2.4.0'", "'v'+self.next_version").replace("'https://github.com/owner/Slowly-Health/releases/download/v2.4.0/'", "'https://github.com/owner/Slowly-Health/releases/download/v'+self.next_version+'/'")
    t = t.replace("'2.4.0'", 'self.next_version').replace("'2.3.0'", 'self.base_version').replace("'v2.3.0'", "'v'+self.base_version")
    result['tests/test_launcher.py'] = t.encode('utf-8')
    result['CHANGELOG.md'] = ('# 版本记录\n\n## 2.3.1\n- 修复重新检查更新或切换更新仓库时，顶部旧的“有新版”提示未清除的问题。\n- 更新测试按当前版本动态生成下一版本，便于持续发布。\n- 使用合成记录进行真实 GitHub 下载、安装与回退验收（结果见 Actions）。\n\n' + files['CHANGELOG.md'].decode('utf-8').split('\n\n',1)[1]).replace('当前为试用工程，尚未连接实际 GitHub 仓库。','首次版本基线；Windows/NC/桌面悬浮窗仍需人工验收。').encode('utf-8')
    readme = files['README.md'].decode('utf-8').replace('V2.3.0（试用工程）','V2.3.1（试用版，正式更新渠道）',1).replace('未建立真实 GitHub 仓库；测试版本 2.4.0 仅为模拟，不是已发布新版。','已配置专属仓库 qinjin0321-dot/Slowly-Health；真实在线验收结果见 Actions，Windows、NC 和桌面浮窗仍需人工验证。')
    readme += '\n## 6. 本仓库后续发布\n\n源码变更并提交后，在 Actions → Publish web release → Run workflow 发布当前 main 的版本；先更新 app/index.html 中的版本号，禁止覆盖已经发布的标签。旧 Publish.bat 仅用于历史 V2.3.0 初始导入，不用于后续迭代。\n'
    result['README.md'] = readme.encode('utf-8')
    return result

def write_source(files):
    for name, raw in files.items():
        path = pathlib.Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)

def main():
    mode = sys.argv[1]
    base = reviewed()
    new = patched(base)
    path = pathlib.Path('app/index.html')
    current = path.read_bytes() if path.exists() else None
    if mode == 'baseline':
        if current is None:
            write_source(base)
        elif current not in (base['app/index.html'],new['app/index.html']):
            raise ValueError('Existing source is not the reviewed baseline/patch; refusing to overwrite')
    elif mode == 'patch':
        if current == base['app/index.html']:
            write_source({p:new[p] for p in ('app/index.html','tests/test_launcher.py','CHANGELOG.md','README.md')})
        elif current != new['app/index.html']:
            raise ValueError('Unexpected source; refusing to overwrite')
    elif mode == 'verify':
        sys.path.insert(0,str(pathlib.Path.cwd()))
        import launcher as l
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d); (root/'app').mkdir()
            url=f'https://github.com/{REPO}/releases/download/v2.3.0/{l.ASSET}'
            baseline = l.read_remote(url)
            assert baseline == base['app/index.html'], 'Published baseline differs from reviewed file'
            (root/'app/index.html').write_bytes(baseline)
            s=l.State(root); s.configure({'repo':REPO,'auto':True})
            fake={'days':{'2000-01-01':{'values':{'synthetic-habit':2}}},'habits':[{'id':'synthetic-habit'}],'settings':{'work':30,'rest':5}}
            s.save({'revision':0,'data':fake}); data_before=s.data.read_bytes()
            for attempt in range(8):
                try:
                    checked=s.check(); assert checked['available'] and checked['version']=='2.3.1', checked
                    break
                except Exception as e:
                    if attempt==7: raise
                    print('Waiting for public release API:',e,flush=True); time.sleep(5)
            s.install('2.3.1')
            assert s.page()==new['app/index.html'] and s.data.read_bytes()==data_before
            s=l.State(root); assert s.info()['version']=='2.3.1' and s.record['data']==fake
            assert not s.check()['available']
            s.rollback(); assert s.info()['version']=='2.3.0' and s.page()==baseline and s.data.read_bytes()==data_before
            assert len(list(s.backups.glob('*.json')))==2
            print('PASS: real GitHub v2.3.0 download, latest release detection, SHA-256/size/contract checks, v2.3.1 installation, restart, data preservation, no-update check, rollback and backups.')
    else:
        raise ValueError('Unknown mode')

if __name__ == '__main__': main()

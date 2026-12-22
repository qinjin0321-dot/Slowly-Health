import json, shutil, tempfile, threading, unittest, urllib.request, urllib.error
from pathlib import Path
import launcher as l
class HttpTests(unittest.TestCase):
    def test_local_api(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); (root/'app').mkdir(); shutil.copy(l.BASE,root/'app/index.html'); s=l.State(root)
            server=l.ThreadingHTTPServer(('127.0.0.1',0),l.Handler); server.state=s; server.host=f'127.0.0.1:{server.server_port}'; thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start(); url='http://'+server.host
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(url+'/',timeout=5) as r: self.assertIn(b'slowly-version',r.read())
                with opener.open(url+'/api/state',timeout=5) as r: state=json.load(r)
                def post(token): return opener.open(urllib.request.Request(url+'/api/save',data=json.dumps({'revision':0,'data':{'days':{},'habits':[],'settings':{}}}).encode(),headers={'Content-Type':'application/json','X-Slowly-Token':token,'Origin':url}),timeout=5)
                with self.assertRaises(urllib.error.HTTPError) as e: post('bad')
                self.assertEqual(e.exception.code,403)
                with post(state['token']) as r:self.assertEqual(json.load(r)['revision'],1)
                with self.assertRaises(urllib.error.HTTPError) as e: opener.open(urllib.request.Request(url+'/api/state',headers={'Host':'evil.example'}),timeout=5)
                self.assertEqual(e.exception.code,403)
            finally: server.shutdown();server.server_close();thread.join()

    def test_workbench_serves_only_allowlisted_local_editor_assets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            vendor = root / 'app' / 'vendor'
            vendor.mkdir(parents=True)
            shutil.copy(l.BASE, root / 'app' / 'index.html')
            files = {'quill.js': b'window.Quill = {}', 'quill.snow.css': b'.ql-editor {}'}
            for name, body in files.items():
                (vendor / name).write_bytes(body)
            (vendor / 'unlisted.txt').write_bytes(b'synthetic')

            with l.ThreadingHTTPServer(('127.0.0.1', 0), l.Handler) as server:
                server.state = l.State(root)
                server.host = f'127.0.0.1:{server.server_port}'
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                url = f'http://{server.host}/vendor/'
                try:
                    for name, content_type in (('quill.js', 'text/javascript'), ('quill.snow.css', 'text/css')):
                        with opener.open(url + name, timeout=5) as response:
                            self.assertEqual(response.headers.get_content_type(), content_type)
                            self.assertEqual(response.read(), files[name])
                    with self.assertRaises(urllib.error.HTTPError) as error:
                        opener.open(url + 'unlisted.txt', timeout=5)
                    self.assertEqual(error.exception.code, 404)
                finally:
                    server.shutdown()
                    worker.join()

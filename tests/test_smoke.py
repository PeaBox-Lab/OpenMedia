import json, os, shutil, subprocess, tempfile, time, unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
ROOT=Path(__file__).resolve().parents[1]
class OpenMediaSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port='18093';cls.data_dir=tempfile.mkdtemp(prefix='openmedia-test-')
        env={**os.environ,'OPENMEDIA_PORT':cls.port,'OPENMEDIA_DATA':cls.data_dir}
        cls.proc=subprocess.Popen(['python',str(ROOT/'server.py')],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(.7)
    @classmethod
    def tearDownClass(cls):cls.proc.terminate();cls.proc.wait(timeout=5);shutil.rmtree(cls.data_dir,ignore_errors=True)
    def get(self,path):return json.load(urlopen(f'http://127.0.0.1:{self.port}'+path,timeout=5))
    def post(self,path,data):
        req=Request(f'http://127.0.0.1:{self.port}'+path,data=json.dumps(data).encode(),headers={'Content-Type':'application/json'},method='POST')
        return json.load(urlopen(req,timeout=5))
    def raw_status(self,path,method='GET',data=None,headers=None):
        req=Request(f'http://127.0.0.1:{self.port}'+path,data=data,headers=headers or {},method=method)
        try:
            with urlopen(req,timeout=5) as r:r.read();return r.status
        except HTTPError as e:e.read();return e.code
    def test_health(self):
        data=self.get('/api/health');self.assertEqual(data['version'],'3.6.0');self.assertTrue(data['cache']['persistent'])
    def test_state_and_progress(self):
        item={'id':'Smoke:video:1','name':'Smoke item','type':'video','source':'Smoke','sourceUrl':'https://example.invalid','favorite':False,'library':'Tests'}
        self.post('/api/state',{'libraries':['Tests'],'items':[item]});self.post('/api/progress',{'id':item['id'],'position':12,'duration':60})
        data=self.get('/api/state');self.assertIn('Tests',data['libraries']);self.assertEqual(data['progress'][item['id']]['position'],12)
    def test_queue_history_preferences(self):
        payload={'libraries':[],'items':[],'queue':['Smoke:video:1'],'history':[{'id':'Smoke:video:1','playedAt':123}],'preferences':{'repeatMode':'all','shuffleOn':True}}
        self.post('/api/state',payload);data=self.get('/api/state')
        self.assertEqual(data['queue'],['Smoke:video:1']);self.assertEqual(data['history'][0]['playedAt'],123);self.assertEqual(data['preferences']['repeatMode'],'all')
    def test_backup_diagnostics_and_restore(self):
        backup=self.get('/api/backup');self.assertEqual(backup['version'],'3.6.0');self.assertIn('state',backup)
        diagnostics=self.get('/api/diagnostics');self.assertEqual(diagnostics['version'],'3.6.0');self.assertIn('databaseBytes',diagnostics)
        restored=self.post('/api/restore',{'state':{'libraries':['Restored'],'items':[],'progress':{},'queue':[],'history':[],'preferences':{}}})
        self.assertTrue(restored['restored']);self.assertIn('Restored',restored['state']['libraries'])
    def test_authoritative_deletion_and_maintenance(self):
        first={'id':'Delete:video:1','name':'Delete me','type':'video','source':'Test','sourceUrl':'https://example.invalid/delete'}
        self.post('/api/state',{'libraries':['Temp'],'items':[first],'replaceItems':True,'replaceLibraries':True})
        self.post('/api/state',{'libraries':[],'items':[],'replaceItems':True,'replaceLibraries':True})
        state=self.get('/api/state');self.assertEqual(state['items'],[]);self.assertEqual(state['libraries'],[])
        result=self.post('/api/maintenance',{'action':'clear-cache'});self.assertEqual(result['completed'],'clear-cache')
    def test_personal_metadata_and_subscriptions(self):
        item={'id':'Personal:video:1','name':'Personal','type':'video','source':'Test','sourceUrl':'https://example.invalid/personal','watchLater':True,'rating':5,'notes':'Review chapter 3'}
        prefs={'subscriptions':[{'id':'sub-1','name':'Creator','provider':'YouTube','url':'https://example.invalid/creator'}]}
        self.post('/api/state',{'items':[item],'libraries':[],'preferences':prefs,'replaceItems':True,'replaceLibraries':True})
        state=self.get('/api/state');self.assertTrue(state['items'][0]['watchLater']);self.assertEqual(state['items'][0]['rating'],5);self.assertEqual(state['items'][0]['notes'],'Review chapter 3');self.assertEqual(state['preferences']['subscriptions'][0]['name'],'Creator')
    def test_playlists_tags_reminders_accessibility(self):
        item={'id':'Tagged:video:1','name':'Tagged','type':'video','source':'Test','sourceUrl':'https://example.invalid/tagged','tags':['research','demo']}
        prefs={'playlists':[{'id':'p1','name':'Research','items':['Tagged:video:1']}],'reminders':[{'id':'r1','itemId':'Tagged:video:1','title':'Tagged','due':9999999999999,'notified':False}],'reducedMotion':True,'highContrast':True,'largeText':True}
        self.post('/api/state',{'items':[item],'libraries':[],'preferences':prefs,'replaceItems':True,'replaceLibraries':True})
        state=self.get('/api/state');self.assertEqual(state['items'][0]['tags'],['research','demo']);self.assertEqual(state['preferences']['playlists'][0]['items'],['Tagged:video:1']);self.assertTrue(state['preferences']['reducedMotion']);self.assertTrue(state['preferences']['highContrast']);self.assertTrue(state['preferences']['largeText'])
    def test_bookmarks_and_session_recovery(self):
        item={'id':'Recover:video:1','name':'Recover','type':'video','source':'Test','sourceUrl':'https://example.invalid/recover'}
        prefs={'bookmarks':[{'id':'b1','itemId':'Recover:video:1','position':33.5,'label':'Key point','note':'Review'}],'lastSession':{'itemId':'Recover:video:1','position':33.5,'playedAt':12345}}
        self.post('/api/state',{'items':[item],'libraries':[],'preferences':prefs,'replaceItems':True,'replaceLibraries':True})
        state=self.get('/api/state');self.assertEqual(state['preferences']['bookmarks'][0]['position'],33.5);self.assertEqual(state['preferences']['lastSession']['itemId'],'Recover:video:1')
    def test_provider_catalog(self):
        data=self.get('/api/providers');self.assertEqual(data['version'],'3.6.0')
        ids=[p['id'] for p in data['providers']]
        for expected in ('youtube','vimeo','dailymotion','peertube','soundcloud','twitch','tiktok','reddit','bilibili','rumble','odysee','archive','ccc','kick','niconico','piped'):
            self.assertIn(expected,ids)
        yt=next(p for p in data['providers'] if p['id']=='youtube')
        self.assertTrue(yt['keyless']);self.assertIn('apiConsole',yt);self.assertIn('signIn',yt)
    def test_static_allowlist_blocks_code_and_data(self):
        for path in ('/server.py','/data/openmedia.db','/data/.vault-key','/tests/test_smoke.py','/docs/MARKET-AUDIT.md'):
            self.assertEqual(self.raw_status(path),404,path)
        self.assertEqual(self.raw_status('/'),200);self.assertEqual(self.raw_status('/icons/icon-192.png'),200)
    def test_host_and_origin_guards(self):
        self.assertEqual(self.raw_status('/api/backup',headers={'Host':'evil.example'}),403)
        body=json.dumps({'items':[]}).encode()
        self.assertEqual(self.raw_status('/api/state','POST',body,{'Content-Type':'application/json','Origin':'https://evil.example'}),403)
        self.assertEqual(self.raw_status('/api/state','POST',body,{'Content-Type':'text/plain'}),415)
    def test_search_provider_validation_and_paste_only(self):
        self.assertEqual(self.raw_status('/api/search?q=x&provider=nope'),400)
        data=self.get('/api/search?q=test&provider=odysee');self.assertEqual(data['results'],[]);self.assertTrue(any('paste-link only' in w for w in data['warnings']))
    def test_feed_requires_url(self):
        self.assertEqual(self.raw_status('/api/feed'),400)
    def test_security_headers_present(self):
        req=Request(f'http://127.0.0.1:{self.port}/')
        with urlopen(req,timeout=5) as r:
            self.assertIn('default-src',r.headers.get('Content-Security-Policy',''));self.assertEqual(r.headers.get('X-Content-Type-Options'),'nosniff')
    def test_downloads_status_and_validation(self):
        data=self.get('/api/downloads');self.assertIsInstance(data['tool']['available'],bool);self.assertIsInstance(data['jobs'],list)
        # invalid / private URLs are rejected before any tool/network use
        for bad in ('not-a-url','ftp://example.com/x.mp4','http://127.0.0.1/movie.mp4','http://169.254.169.254/latest/meta-data','https://user:pass@example.com/x.mp4'):
            req=Request(f'http://127.0.0.1:{self.port}/api/downloads',data=json.dumps({'url':bad}).encode(),headers={'Content-Type':'application/json'},method='POST')
            try:
                urlopen(req,timeout=5);self.fail(bad)
            except HTTPError as e:self.assertEqual(e.code,400,bad);e.read()
        self.assertEqual(self.raw_status('/api/downloads/files/%2e%2e%2fserver.py'),404)
        self.assertEqual(self.raw_status('/api/downloads/files/nope.mp4'),404)
    def test_download_cancel_delete_unknown(self):
        for action in ('cancel','delete'):
            req=Request(f'http://127.0.0.1:{self.port}/api/downloads',data=json.dumps({'action':action,'id':'does-not-exist'}).encode(),headers={'Content-Type':'application/json'},method='POST')
            try:
                urlopen(req,timeout=5);self.fail(action)
            except HTTPError as e:self.assertEqual(e.code,404,action);e.read()
    def test_sync_status_and_guards(self):
        data=self.get('/api/sync/status');self.assertIn('configured',data)
        body=json.dumps({'passphrase':'long-enough-passphrase'}).encode()
        for path in ('/api/sync/push','/api/sync/preview','/api/sync/apply'):
            self.assertEqual(self.raw_status(path,'POST',body,{'Content-Type':'application/json'}),400,path)
        self.post('/api/settings',{'SYNC_CONFIG':json.dumps({'url':'http://127.0.0.1:59999/openmedia-sync.enc','username':'u','remotePath':'openmedia-sync.enc'}),'SYNC_PASSWORD':'dav-pass'})
        data=self.get('/api/sync/status');self.assertTrue(data['configured']);self.assertTrue(data['hasPassword']);self.assertNotIn('dav-pass',json.dumps(data))
        self.assertEqual(self.raw_status('/api/sync/push','POST',body,{'Content-Type':'application/json'}),502)
    def test_shares_and_vault_rotation(self):
        made=self.post('/api/shares',{'name':'Test share','items':[{'id':'S:1','name':'Shared','source':'Test'},{'id':'S:2','name':'Blob','url':'blob:http://x'}]})
        self.assertEqual(made['count'],1)
        data=self.get('/api/shares/'+made['token']);self.assertEqual(data['items'][0]['id'],'S:1')
        listed=self.get('/api/shares');self.assertIn(made['token'],[s['token'] for s in listed['shares']])
        deleted=self.post('/api/shares/delete',{'token':made['token']});self.assertTrue(deleted['deleted'])
        self.assertEqual(self.raw_status('/api/shares/'+made['token']),404)
        rotated=self.post('/api/vault/rotate',{});self.assertTrue(rotated['rotated'])
        self.assertEqual(self.raw_status('/api/resolve'),400)
    def test_version_consistency(self):
        self.assertIn('v3.6.0',(ROOT/'sw.js').read_text(encoding='utf-8'))
        manifest=json.loads((ROOT/'manifest.webmanifest').read_text(encoding='utf-8'));self.assertEqual(manifest['version'],'3.6.0');self.assertTrue(manifest['icons'])
        self.assertIn('3.6',(ROOT/'index.html').read_text(encoding='utf-8'))

if __name__=='__main__':unittest.main()
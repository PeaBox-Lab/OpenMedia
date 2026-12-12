#!/usr/bin/env python3
import base64, concurrent.futures, hashlib, hmac, ipaddress, json, mimetypes, os, re, secrets, shutil, sqlite3, subprocess, sys, threading, time, urllib.parse
import xml.etree.ElementTree as ET
from contextlib import contextmanager
try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except Exception:
    AESGCM=None  # stdlib HMAC-CTR fallback below keeps zero-dependency installs working
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen
ROOT=Path(__file__).resolve().parent; DATA=Path(os.getenv('OPENMEDIA_DATA', ROOT/'data')); DATA.mkdir(exist_ok=True); STARTED=time.time()
HOST='127.0.0.1'; PORT=int(os.getenv('OPENMEDIA_PORT','8080')); DB=DATA/'openmedia.db'; VAULT=DATA/'provider-secrets.json'; KEY=DATA/'.vault-key'; TTL=600
DOWNLOADS=DATA/'downloads'; DOWNLOADS.mkdir(exist_ok=True)
VERSION='3.6.0'
SCHEMA_VERSION=1  # bump + add a migration step below when table shapes change
MAX_BODY=25*1024*1024
STATIC_FILES={'index.html','styles.css','app.js','sw.js','manifest.webmanifest','icons/icon-192.png','icons/icon-512.png'}
LOCAL_HOSTS={'127.0.0.1','localhost','::1'}
CSP="default-src 'self'; script-src 'self' https://embed.reddit.com https://platform.twitter.com; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; media-src 'self' blob: https:; frame-src https:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'; worker-src 'self'"
def db():
    con=sqlite3.connect(DB,timeout=10);con.row_factory=sqlite3.Row
    con.executescript('''
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY,payload TEXT NOT NULL,created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS libraries(name TEXT PRIMARY KEY,created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS items(id TEXT PRIMARY KEY,payload TEXT NOT NULL,library TEXT DEFAULT '',favorite INTEGER DEFAULT 0,updated REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS progress(id TEXT PRIMARY KEY,position REAL NOT NULL,duration REAL NOT NULL,updated REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS app_state(key TEXT PRIMARY KEY,value TEXT NOT NULL,updated REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS downloads(id TEXT PRIMARY KEY,url TEXT NOT NULL,title TEXT DEFAULT '',status TEXT NOT NULL,file TEXT DEFAULT '',size INTEGER DEFAULT 0,progress REAL DEFAULT 0,error TEXT DEFAULT '',created REAL NOT NULL,updated REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS shares(token TEXT PRIMARY KEY,name TEXT DEFAULT '',created REAL NOT NULL,payload TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_items_updated ON items(updated);
    CREATE INDEX IF NOT EXISTS idx_items_library ON items(library);
    CREATE INDEX IF NOT EXISTS idx_downloads_created ON downloads(created);
    CREATE INDEX IF NOT EXISTS idx_cache_created ON cache(created);
    ''')
    version=con.execute('PRAGMA user_version').fetchone()[0]
    if version<SCHEMA_VERSION:con.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
    return con
@contextmanager
def db_conn():
    con=db()
    try:
        yield con;con.commit()
    except Exception:
        con.rollback();raise
    finally:
        con.close()
def init_db():
    with db_conn() as con:con.execute('DELETE FROM cache WHERE created<?',(time.time()-86400*30,))
def vault_key():
    if not KEY.exists():
        KEY.write_bytes(secrets.token_bytes(32))
        try:os.chmod(KEY,0o600)
        except OSError:pass
    return KEY.read_bytes()
def stream(key,nonce,n):
    out=b'';counter=0
    while len(out)<n:
        out+=hmac.new(key,nonce+counter.to_bytes(8,'big'),hashlib.sha256).digest();counter+=1
    return out[:n]
def hkdf(key,salt,info,length=32):
    if isinstance(info,str):info=info.encode()
    if not salt:salt=b'\x00'*32
    prk=hmac.new(salt,key,hashlib.sha256).digest();out=b'';t=b'';c=1
    while len(out)<length:
        t=hmac.new(prk,t+info+bytes([c]),hashlib.sha256).digest();out+=t;c+=1
    return out[:length]
def xor_bytes(a,b):
    if not a:return b''
    return (int.from_bytes(a,'big')^int.from_bytes(b[:len(a)],'big')).to_bytes(len(a),'big')
def aead_encrypt(master,plaintext):
    if AESGCM:
        nonce=secrets.token_bytes(12);ct=AESGCM(hkdf(master,b'','openmedia-aesgcm-key')).encrypt(nonce,plaintext,b'openmedia-v2')
        return 'v2gcm.'+base64.urlsafe_b64encode(nonce+ct).decode()
    enc=hkdf(master,b'','openmedia-enc-v2');mac=hkdf(master,b'','openmedia-mac-v2');nonce=secrets.token_bytes(16)
    cipher=xor_bytes(plaintext,stream(enc,nonce,len(plaintext)));tag=hmac.new(mac,b'OMv2\x00'+nonce+cipher,hashlib.sha256).digest()
    return 'v2hmac.'+base64.urlsafe_b64encode(nonce+tag+cipher).decode()
def aead_decrypt(master,token):
    if token.startswith('v2gcm.'):
        if not AESGCM:raise ValueError('This payload needs the cryptography library (pip install cryptography)')
        blob=base64.urlsafe_b64decode(token[6:]);nonce,cipher=blob[:12],blob[12:]
        try:return AESGCM(hkdf(master,b'','openmedia-aesgcm-key')).decrypt(nonce,cipher,b'openmedia-v2')
        except Exception:return None
    if token.startswith('v2hmac.'):
        blob=base64.urlsafe_b64decode(token[7:]);nonce,tag,cipher=blob[:16],blob[16:48],blob[48:]
        mac=hkdf(master,b'','openmedia-mac-v2')
        if not hmac.compare_digest(tag,hmac.new(mac,b'OMv2\x00'+nonce+cipher,hashlib.sha256).digest()):return None
        return xor_bytes(cipher,stream(hkdf(master,b'','openmedia-enc-v2'),nonce,len(cipher)))
    # legacy v1 vault tokens: raw key used for both stream and tag
    blob=base64.urlsafe_b64decode(token);nonce,tag,cipher=blob[:16],blob[16:48],blob[48:]
    if not hmac.compare_digest(tag,hmac.new(master,nonce+cipher,hashlib.sha256).digest()):return None
    return xor_bytes(cipher,stream(master,nonce,len(cipher)))
def protect(obj):
    return aead_encrypt(vault_key(),json.dumps(obj).encode())
def unprotect(token):
    try:
        raw=aead_decrypt(vault_key(),token)
        return json.loads(raw) if raw is not None else {}
    except Exception:return {}
def read_secrets():
    return unprotect(VAULT.read_text()) if VAULT.exists() else {}
def write_secrets(values):
    current=read_secrets();current.update({k:v for k,v in values.items() if isinstance(v,str) and v.strip()});VAULT.write_text(protect(current))
    try:os.chmod(VAULT,0o600)
    except OSError:pass
    return current
def secret(env):return os.getenv(env,'') or read_secrets().get(env,'')
def fetch_json(url,headers=None,retries=3):
    last=None
    for attempt in range(retries):
        try:
            req=Request(url,headers={'User-Agent':'OpenMedia-Lite/3.6',**(headers or {})})
            with urlopen(req,timeout=15) as res:return json.loads(res.read().decode())
        except (HTTPError,URLError,TimeoutError) as e:
            last=e
            if isinstance(e,HTTPError) and e.code<500 and e.code!=429:break
            time.sleep(.35*(2**attempt))
    raise last
def fetch_text(url,headers=None,timeout=15):
    req=Request(url,headers={'User-Agent':'OpenMedia-Lite/3.6',**(headers or {})})
    with urlopen(req,timeout=timeout) as res:return res.read()
def cached(key,fn):
    with db_conn() as con:
        row=con.execute('SELECT payload,created FROM cache WHERE key=?',(key,)).fetchone()
        if row and time.time()-row['created']<TTL:return json.loads(row['payload']),True
    value=fn()
    with db_conn() as con:con.execute('INSERT OR REPLACE INTO cache VALUES(?,?,?)',(key,json.dumps(value),time.time()))
    return value,False
def result(provider,ident,title,kind,thumb,url,embed='',duration=None,published=None,description=''):
    return {'id':f'{provider}:{kind}:{ident}','provider':provider,'type':kind,'title':title or 'Untitled','thumbnail':thumb or '','sourceUrl':url or '','embedUrl':embed or '','duration':duration,'publishedAt':published,'description':description or ''}
def published_after(key):
    days={'today':1,'week':7,'month':30,'year':365}.get(key);return (datetime.now(timezone.utc)-timedelta(days=days)).isoformat().replace('+00:00','Z') if days else None

PROVIDER_CATALOG=[
 {'id':'youtube','name':'YouTube','category':'video','keyless':True,'signIn':'https://accounts.google.com/','apiConsole':'https://console.cloud.google.com/apis/library/youtube.googleapis.com','credentials':'YOUTUBE_API_KEY','credentialHelp':'Create a project → enable YouTube Data API v3 → Credentials → API key','docs':'https://developers.google.com/youtube/v3','search':'keyless via Piped; API key optional upgrade','embed':True,'capabilities':['search','embed','channels','playlists']},
 {'id':'vimeo','name':'Vimeo','category':'video','keyless':False,'signIn':'https://vimeo.com/log_in','apiConsole':'https://developer.vimeo.com/apps','credentials':'VIMEO_ACCESS_TOKEN','credentialHelp':'Create an app → Personal access token (public scope)','docs':'https://developer.vimeo.com/api/start','search':'API token required','embed':True,'capabilities':['search','embed']},
 {'id':'dailymotion','name':'Dailymotion','category':'video','keyless':True,'signIn':'https://www.dailymotion.com/login','apiConsole':'https://www.dailymotion.com/settings/api','credentials':'DAILYMOTION_ACCESS_TOKEN','credentialHelp':'Not required for search; optional OAuth token for higher limits','docs':'https://developer.dailymotion.com/','search':'keyless public search','embed':True,'capabilities':['search','embed']},
 {'id':'peertube','name':'PeerTube','category':'video','keyless':True,'signIn':'https://sepiasearch.org/login','apiConsole':'','credentials':'PEERTUBE_INSTANCE','credentialHelp':'Pick any instance; no account needed for search','docs':'https://joinpeertube.org/','search':'keyless federated search','embed':True,'capabilities':['search','embed']},
 {'id':'soundcloud','name':'SoundCloud','category':'audio','keyless':True,'signIn':'https://soundcloud.com/signin','apiConsole':'https://soundcloud.com/you/apps','credentials':'','credentialHelp':'Paste track/playlist links; embedded player needs no key','docs':'https://developers.soundcloud.com/','search':'paste links (API key optional, not required)','embed':True,'capabilities':['embed','playlists']},
 {'id':'twitch','name':'Twitch','category':'live','keyless':True,'signIn':'https://www.twitch.tv/login','apiConsole':'https://dev.twitch.tv/console/apps','credentials':'','credentialHelp':'Optional: register an app for Helix API (client id/secret)','docs':'https://dev.twitch.tv/docs/api/','search':'browse channels in-app; paste clip/video URLs','embed':True,'capabilities':['embed','live']},
 {'id':'tiktok','name':'TikTok','category':'short','keyless':True,'signIn':'https://www.tiktok.com/login','apiConsole':'https://developers.tiktok.com/','credentials':'','credentialHelp':'Display API requires approval; links play via embed','docs':'https://developers.tiktok.com/doc/','search':'paste video links','embed':True,'capabilities':['embed']},
 {'id':'reddit','name':'Reddit','category':'short','keyless':True,'signIn':'https://www.reddit.com/login','apiConsole':'https://www.reddit.com/prefs/apps','credentials':'','credentialHelp':'Paste r/… or v.redd.it links; embed via redditplayer','docs':'https://www.reddit.com/r/redditdev/wiki/api','search':'paste links','embed':True,'capabilities':['embed']},
 {'id':'bilibili','name':'Bilibili','category':'video','keyless':True,'signIn':'https://passport.bilibili.com/login','apiConsole':'https://openhome.bilibili.com/','credentials':'','credentialHelp':'Paste BV/av links; embedded player needs no key','docs':'https://passport.bilibili.com/login','search':'paste links','embed':True,'capabilities':['embed']},
 {'id':'rumble','name':'Rumble','category':'video','keyless':True,'signIn':'https://rumble.com/login','apiConsole':'','credentials':'','credentialHelp':'Paste video links; no public search API','docs':'https://rumble.com/','search':'paste links','embed':True,'capabilities':['embed']},
 {'id':'odysee','name':'Odysee','category':'video','keyless':True,'signIn':'https://odysee.com/$/signin','apiConsole':'','credentials':'','credentialHelp':'Paste video links; embedded player needs no key','docs':'https://odysee.com/','search':'paste links','embed':True,'capabilities':['embed']},
 {'id':'archive','name':'Internet Archive','category':'video','keyless':True,'signIn':'https://archive.org/account/login','apiConsole':'','credentials':'','credentialHelp':'Fully open; advancedsearch API, no key','docs':'https://archive.org/developers/','search':'keyless advancedsearch.php','embed':True,'capabilities':['search','embed']},
 {'id':'ccc','name':'media.ccc.de','category':'video','keyless':True,'signIn':'https://media.ccc.de/','apiConsole':'','credentials':'','credentialHelp':'Fully open frab API','docs':'https://media.ccc.de/api/help','search':'keyless frab search','embed':True,'capabilities':['search','embed']},
 {'id':'kick','name':'Kick','category':'live','keyless':True,'signIn':'https://kick.com/login','apiConsole':'','credentials':'','credentialHelp':'Paste channel/video links; embed player','docs':'https://kick.com/','search':'paste links','embed':True,'capabilities':['embed','live']},
 {'id':'niconico','name':'Niconico','category':'video','keyless':True,'signIn':'https://account.nicovideo.jp/login','apiConsole':'','credentials':'','credentialHelp':'Paste sm-numbered links; embedded player','docs':'https://www.nicovideo.jp/','search':'paste links','embed':True,'capabilities':['embed']},
 {'id':'x','name':'X (Twitter)','category':'short','keyless':True,'signIn':'https://x.com/i/flow/login','apiConsole':'https://developer.x.com/en/portal/dashboard','credentials':'','credentialHelp':'Paste status links; twitframe embed, no key','docs':'https://docs.x.com/','search':'paste links','embed':True,'capabilities':['embed']},
 {'id':'instagram','name':'Instagram','category':'short','keyless':True,'signIn':'https://www.instagram.com/accounts/login/','apiConsole':'https://developers.facebook.com/','credentials':'','credentialHelp':'Paste post/reel links; /embed endpoint','docs':'https://developers.facebook.com/docs/instagram-platform','search':'paste links','embed':True,'capabilities':['embed']},
 {'id':'piped','name':'Piped / Invidious','category':'video','keyless':True,'signIn':'https://piped.video/','apiConsole':'','credentials':'','credentialHelp':'Keyless YouTube frontends; instance list auto-failover','docs':'https://github.com/TeamPiped/Piped','search':'keyless YouTube search (used automatically)','embed':True,'capabilities':['search','embed','channels']},
]
PIPED_INSTANCES=[u.rstrip('/') for u in os.getenv('OPENMEDIA_PIPED','https://api.piped.private.coffee https://pipedapi.kavin.rocks').split()]
def piped_result(x):
    url=x.get('url') or '';ident=url.rsplit('v=',1)[-1].split('&')[0] if 'v=' in url else (x.get('id') or '')
    if not ident:return None
    thumb=x.get('thumbnail') or ''
    if isinstance(thumb,dict):thumb=thumb.get('url','')
    return result('YouTube',ident,x.get('title'),'video',thumb,f'https://www.youtube.com/watch?v={ident}',f'https://www.youtube-nocookie.com/embed/{ident}?autoplay=1',x.get('duration'),x.get('uploadedDate') or x.get('uploaded'),x.get('shortDescription') or '')
def piped_search(q,limit,order):
    sort={'date':'upload_date','title':'relevance'}.get(order,'relevance');last=None
    for base in PIPED_INSTANCES:
        try:
            data=fetch_json(base+'/search?'+urlencode({'q':q,'filter':'videos','sort_by':sort}),retries=1)
            out=[r for x in (data if isinstance(data,list) else data.get('items',[]))[:limit] if (r:=piped_result(x))]
            return out,[]
        except Exception as e:last=e
    raise last or ValueError('No Piped instance reachable')

def piped_playlist(pid,limit=50):
    last=None
    for base in PIPED_INSTANCES:
        try:
            data=fetch_json(base+'/playlists/'+urllib.parse.quote(pid,safe=''),retries=1)
            out=[r for x in (data.get('relatedStreams') or data.get('videos') or [])[:limit] if (r:=piped_result(x))]
            return out,[]
        except Exception as e:last=e
    raise last or ValueError('No Piped instance reachable')

def piped_channel(cid,limit=12):
    last=None
    for base in PIPED_INSTANCES:
        try:
            data=fetch_json(base+'/channels/'+urllib.parse.quote(cid,safe=''),retries=1)
            out=[r for x in (data.get('relatedStreams') or [])[:limit] if (r:=piped_result(x))]
            return out,[]
        except Exception as e:last=e
    raise last or ValueError('No Piped instance reachable')

def piped_channel_id(handle):
    last=None
    for base in PIPED_INSTANCES:
        try:
            data=fetch_json(base+'/search?'+urlencode({'q':handle,'filter':'channels'}),retries=1)
            for x in (data if isinstance(data,list) else data.get('items',[])):
                url=x.get('url') or '';cid=x.get('id') or (url.rstrip('/').rsplit('/',1)[-1] if url else '')
                if cid and ('channel' in url or len(cid)>10):return cid
            return None
        except Exception as e:last=e
    raise last or ValueError('No Piped instance reachable')

def youtube_rss(cid):
    raw=fetch_text('https://www.youtube.com/feeds/videos.xml?'+urlencode({'channel_id':cid}))
    root=ET.fromstring(raw);ns={'atom':'http://www.w3.org/2005/Atom','media':'http://search.yahoo.com/mrss/'};out=[]
    for entry in root.findall('atom:entry',ns)[:12]:
        ident=(entry.findtext('atom:id','',ns).rsplit(':',1)[-1] or '').strip()
        if not ident:continue
        link='';author=entry.findtext('atom:author/atom:name','',ns)
        for el in entry.findall('atom:link',ns):
            if el.get('rel') in (None,'alternate'):link=el.get('href','');break
        thumb_el=entry.find('media:group/media:thumbnail',ns);thumb=thumb_el.get('url','') if thumb_el is not None else ''
        out.append(result('YouTube',ident,entry.findtext('atom:title','',ns).strip() or 'Untitled','video',thumb,link or f'https://www.youtube.com/watch?v={ident}',f'https://www.youtube-nocookie.com/embed/{ident}?autoplay=1',None,entry.findtext('atom:published','',ns) or None,f'By {author}' if author else ''))
    return out

def youtube_channel_feed(cid):
    try:return piped_channel(cid)
    except Exception:return youtube_rss(cid),[]

def youtube_search(q,kind,limit,duration,published,order):
    key=secret('YOUTUBE_API_KEY')
    if not key:
        if kind!='video':return [],['YouTube channel/playlist search needs an optional API key']
        try:return piped_search(q,limit,order)
        except Exception:return [],['YouTube keyless search unavailable — set a key in API setup for guaranteed results']
    params={'part':'snippet','type':kind,'maxResults':limit,'q':q,'order':order if order in ('date','title') else 'relevance','key':key}
    if kind=='video' and duration!='any':params['videoDuration']=duration
    after=published_after(published)
    if after:params['publishedAfter']=after
    data=fetch_json('https://www.googleapis.com/youtube/v3/search?'+urlencode(params));out=[]
    for x in data.get('items',[]):
        s=x.get('snippet',{});ident=x.get('id',{}).get({'video':'videoId','channel':'channelId','playlist':'playlistId'}[kind]);thumb=s.get('thumbnails',{}).get('medium',{}).get('url','')
        if not ident:continue
        if kind=='video':out.append(result('YouTube',ident,s.get('title'),kind,thumb,f'https://www.youtube.com/watch?v={ident}',f'https://www.youtube-nocookie.com/embed/{ident}?autoplay=1',published=s.get('publishedAt'),description=s.get('description')))
        elif kind=='channel':out.append(result('YouTube',ident,s.get('title'),kind,thumb,f'https://www.youtube.com/channel/{ident}',published=s.get('publishedAt'),description=s.get('description')))
        else:out.append(result('YouTube',ident,s.get('title'),kind,thumb,f'https://www.youtube.com/playlist?list={ident}',published=s.get('publishedAt'),description=s.get('description')))
    return out,[]
def youtube_playlist(pid,limit=50):
    key=secret('YOUTUBE_API_KEY')
    if not key:
        try:return piped_playlist(pid,limit)
        except Exception:return [],['Playlist expansion needs an optional API key (or a reachable Piped instance)']
    data=fetch_json('https://www.googleapis.com/youtube/v3/playlistItems?'+urlencode({'part':'snippet,contentDetails','playlistId':pid,'maxResults':min(limit,50),'key':key}));out=[]
    for x in data.get('items',[]):
        s=x.get('snippet',{});ident=x.get('contentDetails',{}).get('videoId') or s.get('resourceId',{}).get('videoId')
        if ident:out.append(result('YouTube',ident,s.get('title'),'video',s.get('thumbnails',{}).get('medium',{}).get('url',''),f'https://www.youtube.com/watch?v={ident}',f'https://www.youtube-nocookie.com/embed/{ident}?autoplay=1',published=s.get('publishedAt'),description=s.get('description')))
    return out,[]
def vimeo(q,limit,order):
    token=secret('VIMEO_ACCESS_TOKEN')
    if not token:return [],['Vimeo needs setup']
    data=fetch_json('https://api.vimeo.com/videos?'+urlencode({'query':q,'per_page':limit,'sort':'date' if order=='date' else 'relevant','direction':'desc'}),{'Authorization':f'Bearer {token}','Accept':'application/vnd.vimeo.*+json;version=3.4'});out=[]
    for x in data.get('data',[]):
        ident=(x.get('uri') or '').split('/')[-1];pics=x.get('pictures',{}).get('sizes',[])
        if ident:out.append(result('Vimeo',ident,x.get('name'),'video',pics[-1].get('link') if pics else '',x.get('link'),f'https://player.vimeo.com/video/{ident}?autoplay=1',x.get('duration'),x.get('created_time'),x.get('description')))
    return out,[]
def dailymotion(q,limit):
    token=secret('DAILYMOTION_ACCESS_TOKEN')
    fields='id,title,description,thumbnail_360_url,url,duration,created_time';headers={'Authorization':f'Bearer {token}'} if token else None
    data=fetch_json('https://api.dailymotion.com/videos?'+urlencode({'search':q,'limit':limit,'fields':fields}),headers);out=[]
    for x in data.get('list',[]):
        ident=x.get('id')
        if ident:out.append(result('Dailymotion',ident,x.get('title'),'video',x.get('thumbnail_360_url'),x.get('url') or f'https://www.dailymotion.com/video/{ident}',f'https://www.dailymotion.com/embed/video/{ident}?autoplay=1',x.get('duration'),x.get('created_time'),x.get('description')))
    return out,[]
def peertube(q,limit,order):
    base=(secret('PEERTUBE_INSTANCE') or 'https://sepiasearch.org').rstrip('/');sort={'date':'-publishedAt','title':'name'}.get(order,'-match');data=fetch_json(base+'/api/v1/search/videos?'+urlencode({'search':q,'count':limit,'sort':sort}));out=[]
    for x in data.get('data',[]):
        ident=x.get('uuid') or x.get('shortUUID') or x.get('id');host=x.get('account',{}).get('host') or urlparse(base).netloc;thumb=x.get('thumbnailPath') or ''
        if thumb.startswith('/'):thumb=f'https://{host}{thumb}'
        if ident:out.append(result('PeerTube',str(ident),x.get('name'),'video',thumb,x.get('url') or f'https://{host}/w/{ident}',f'https://{host}/videos/embed/{ident}?autoplay=1',x.get('duration'),x.get('publishedAt'),x.get('description')))
    return out,[]
def archive(q,limit,order):
    sort={'date':'-addeddate','title':'titleSorter'}.get(order,'-downloads')
    data=fetch_json('https://archive.org/advancedsearch.php?'+urlencode({'q':f'mediatype:(movies OR audio) AND ({q})','fl[]':['identifier','title','description','downloads','addeddate','length'],'rows':limit,'output':'json','sort[]':sort},doseq=True));out=[]
    for x in data.get('response',{}).get('docs',[]):
        ident=x.get('identifier')
        if ident:out.append(result('Internet Archive',ident,x.get('title'),'video',f'https://archive.org/services/img/{ident}',f'https://archive.org/details/{ident}',f'https://archive.org/embed/{ident}',None,x.get('addeddate'),x.get('description') if isinstance(x.get('description'),str) else ''))
    return out,[]

def _int_or_none(v):
    try:return int(v)
    except (TypeError,ValueError):return None
def _ccc_result(x):
    # frab API shape: identity/links/thumbs live on the EVENT; recordings carry only files.
    # Event pages send X-Frame-Options: SAMEORIGIN, so playback uses the direct MP4 natively.
    ident=x.get('guid') or x.get('slug')
    if not ident:return None
    recs=[v for v in (x.get('recordings') or []) if v.get('recording_url')]
    rec=next((v for v in recs if v.get('mime_type')=='video/mp4' and v.get('high_quality')),next((v for v in recs if v.get('mime_type')=='video/mp4'),recs[0] if recs else None))
    page=x.get('frontend_link') or f'https://media.ccc.de/v/{ident}'
    title=x.get('title') or 'Untitled'
    if x.get('subtitle'):title=f"{title} — {x['subtitle']}"
    r=result('media.ccc.de',ident,title,'video',x.get('poster_url') or x.get('thumb_url') or '',page,'',_int_or_none(x.get('duration')) or _int_or_none(rec.get('length')) if rec else _int_or_none(x.get('duration')),x.get('release_date') or x.get('date'),x.get('description') or '')
    if rec:r['url']=(rec['recording_url'].rsplit('/',1)[0]+'/'+rec['filename']) if rec.get('filename') else rec['recording_url']+'.mp4'
    return r
def ccc(q,limit,order):
    data=fetch_json('https://media.ccc.de/public/events/search?'+urlencode({'q':q,'sort':'date' if order=='date' else 'relevance'}))
    return [r for x in (data.get('events') or [])[:limit] if (r:=_ccc_result(x))],[]
def ccc_resolve(url):
    slug=urlparse(url or '').path.rstrip('/').rsplit('/',1)[-1]
    if not slug or 'media.ccc.de' not in (urlparse(url or '').hostname or ''):raise ValueError('Not a media.ccc.de recording URL')
    data=fetch_json('https://media.ccc.de/public/events/search?'+urlencode({'q':urllib.parse.unquote(slug).replace('-',' '),'sort':'relevance'}))
    for x in data.get('events') or []:
        if (x.get('frontend_link') or '').rstrip('/').rsplit('/',1)[-1]==slug:
            r=_ccc_result(x)
            if r:return r
    raise ValueError('Recording not found via media.ccc.de API')

def duration_ok(seconds,key):
    if key=='any' or seconds is None:return True
    return seconds<240 if key=='short' else 240<=seconds<=1200 if key=='medium' else seconds>1200
FEED_PROVIDER_ALIASES={'internetarchive':'archive','media.ccc.de':'ccc','x(twitter)':'x','twitter':'x','other':''}
def canon_provider(provider):
    p=(provider or '').strip().lower()
    return FEED_PROVIDER_ALIASES.get(p.replace(' ',''),FEED_PROVIDER_ALIASES.get(p,p.replace(' ','')))
def parse_feed_target(provider,url):
    """Pure URL parser for subscription feeds. Returns (kind,key,extra) or None; no network calls."""
    try:u=urlparse((url or '').strip());h=(u.hostname or '').lower();parts=[urllib.parse.unquote(p) for p in u.path.split('/') if p]
    except Exception:return None
    if not h:return None
    prov=canon_provider(provider)
    if not prov:
        if 'youtube.com' in h or h=='youtu.be':prov='youtube'
        elif 'archive.org' in h:prov='archive'
        elif 'media.ccc.de' in h:prov='ccc'
        else:prov=''
    if prov=='youtube':
        if 'channel' in parts:
            i=parts.index('channel')
            if i+1<len(parts) and parts[i+1].startswith('UC'):return ('youtube-channel',parts[i+1],None)
            return None
        for p in parts:
            if p.startswith('@') and len(p)>1:return ('youtube-handle',p,None)
        return None
    if prov=='peertube':
        base=f'{u.scheme or "https"}://{u.netloc}'
        if parts and parts[0]=='a' and len(parts)>1:return ('peertube-account',parts[1].lstrip('@'),base)
        if parts and parts[0].startswith('@'):return ('peertube-account',parts[0].lstrip('@'),base)
        if parts and parts[0]=='join' and len(parts)>1:return ('peertube-channel',parts[-1].lstrip('@'),base)
        if parts and parts[0] in ('c','video-channels') and len(parts)>1:return ('peertube-channel',parts[1].lstrip('@'),base)
        return None
    if prov=='archive':
        if 'details' in parts:
            i=parts.index('details')
            if i+1<len(parts):return ('archive-collection',parts[i+1].lstrip('@'),None)
        return None
    if prov=='ccc':
        if parts and parts[0]=='c' and len(parts)>1:return ('ccc-conference',parts[1],None)
        return None
    return None

def peertube_named(base,kind,name,limit=12):
    path=('/api/v1/accounts/' if kind=='peertube-account' else '/api/v1/video-channels/')+urllib.parse.quote(name,safe='@')
    data=fetch_json(base+path+'?'+urlencode({'count':limit,'sort':'-publishedAt','start':0}));out=[]
    for x in data.get('data',[]):
        ident=x.get('uuid') or x.get('shortUUID') or x.get('id');host=x.get('account',{}).get('host') or urlparse(base).netloc;thumb=x.get('thumbnailPath') or ''
        if thumb.startswith('/'):thumb=f'https://{host}{thumb}'
        if ident:out.append(result('PeerTube',str(ident),x.get('name'),'video',thumb,x.get('url') or f'https://{host}/w/{ident}',f'https://{host}/videos/embed/{ident}?autoplay=1',x.get('duration'),x.get('publishedAt'),x.get('description')))
    return out

def feed(provider,url):
    target=parse_feed_target(provider,url)
    if not target:
        prov=canon_provider(provider)
        return {'provider':prov,'results':[],'warnings':['Could not find a keyless feed for this subscription URL — paste the channel page in the Browser Hub, or use a YouTube channel URL, PeerTube account/channel URL, or Internet Archive collection URL'],'source':url}
    kind,key,extra=target
    if kind=='youtube-channel':found,w=youtube_channel_feed(key)
    elif kind=='youtube-handle':
        cid=piped_channel_id(key)
        if not cid:return {'provider':'youtube','results':[],'warnings':[f'No YouTube channel found for {key} via keyless search'],'source':url}
        found,w=youtube_channel_feed(cid)
    elif kind in ('peertube-account','peertube-channel'):
        try:found=peertube_named(extra,kind,key);w=[]
        except Exception:
            other='peertube-channel' if kind=='peertube-account' else 'peertube-account'
            found=peertube_named(extra,other,key);w=[]
    elif kind=='archive-collection':
        data=fetch_json('https://archive.org/advancedsearch.php?'+urlencode({'q':f'collection:({key})','fl[]':['identifier','title','description','addeddate'],'rows':12,'output':'json','sort[]':'-addeddate'},doseq=True));found=[];w=[]
        for x in data.get('response',{}).get('docs',[]):
            ident=x.get('identifier')
            if ident:found.append(result('Internet Archive',ident,x.get('title'),'video',f'https://archive.org/services/img/{ident}',f'https://archive.org/details/{ident}',f'https://archive.org/embed/{ident}',None,x.get('addeddate'),x.get('description') if isinstance(x.get('description'),str) else ''))
    elif kind=='ccc-conference':
        return {'provider':'ccc','results':[],'warnings':['media.ccc.de conferences have no public feed endpoint — use API Discovery search for this conference instead'],'source':url}
    else:found,w=[],[]
    return {'provider':canon_provider(provider) or kind.split('-')[0],'results':found,'warnings':w,'source':url}

def search(params):
    q=params.get('q',[''])[0].strip();provider=params.get('provider',['all'])[0];kind=params.get('type',['video'])[0];duration=params.get('duration',['any'])[0];published=params.get('published',['any'])[0];order=params.get('order',['relevance'])[0]
    if not q:raise ValueError('Search query is required')
    searchable={'youtube','vimeo','dailymotion','peertube','archive','ccc'}
    paste_only={'soundcloud','twitch','tiktok','reddit','bilibili','rumble','odysee','kick','niconico','x','instagram','piped'}
    if provider!='all' and provider not in searchable|paste_only:raise ValueError(f'Unknown provider: {provider}')
    if provider in paste_only:
        label=next((p['name'] for p in PROVIDER_CATALOG if p['id']==provider),provider)
        return {'query':q,'results':[],'warnings':[f'{label} is paste-link only (no keyless search API) — paste a link in the Browser Hub instead']}
    names=['youtube','vimeo','dailymotion','peertube','archive','ccc'] if provider=='all' else [provider];out=[];warnings=[]
    for name in names:
        if kind!='video' and name!='youtube':continue
        try:
            if name=='youtube':found,w=youtube_search(q,kind,12,duration,published,order)
            elif name=='vimeo':found,w=vimeo(q,12,order)
            elif name=='dailymotion':found,w=dailymotion(q,12)
            elif name=='peertube':found,w=peertube(q,12,order)
            elif name=='archive':found,w=archive(q,12,order)
            elif name=='ccc':found,w=ccc(q,12,order)
            else:continue
            out.extend(x for x in found if kind!='video' or duration_ok(x.get('duration'),duration));warnings+=w
        except Exception:warnings.append(f'{name} request failed')
    if order=='title':out.sort(key=lambda x:(x.get('title') or '').lower())
    elif order=='date':out.sort(key=lambda x:x.get('publishedAt') or '',reverse=True)
    return {'query':q,'results':out,'warnings':warnings}
def saved_state():
    with db_conn() as con:
        libs=[r['name'] for r in con.execute('SELECT name FROM libraries ORDER BY created')]
        items=[]
        for r in con.execute('SELECT payload,library,favorite FROM items ORDER BY updated DESC'):
            x=json.loads(r['payload']);x['library']=r['library'];x['favorite']=bool(r['favorite']);items.append(x)
        progress={r['id']:{'position':r['position'],'duration':r['duration'],'updated':r['updated']} for r in con.execute('SELECT * FROM progress')}
        extra={r['key']:json.loads(r['value']) for r in con.execute('SELECT key,value FROM app_state')}
    return {'libraries':libs,'items':items,'progress':progress,'queue':extra.get('queue',[]),'history':extra.get('history',[]),'preferences':extra.get('preferences',{})}
def save_state(payload):
    libs=payload.get('libraries',[]);items=payload.get('items',[])
    with db_conn() as con:
        if payload.get('replaceItems'):
            keep=[x.get('id') for x in items if x.get('id')]
            if keep:con.execute('DELETE FROM items WHERE id NOT IN ('+','.join('?'*len(keep))+')',keep)
            else:con.execute('DELETE FROM items')
        if payload.get('replaceLibraries'):
            keep_libs=[x.strip() for x in libs if isinstance(x,str) and x.strip()]
            if keep_libs:con.execute('DELETE FROM libraries WHERE name NOT IN ('+','.join('?'*len(keep_libs))+')',keep_libs)
            else:con.execute('DELETE FROM libraries')
        for name in libs:
            if isinstance(name,str) and name.strip():con.execute('INSERT OR IGNORE INTO libraries VALUES(?,?)',(name.strip(),time.time()))
        for x in items:
            ident=x.get('id')
            if ident and x.get('source')!='Local file':con.execute('INSERT OR REPLACE INTO items VALUES(?,?,?,?,?)',(ident,json.dumps(x),x.get('library',''),int(bool(x.get('favorite'))),time.time()))
        for key in ('queue','history','preferences'):
            if key in payload:con.execute('INSERT OR REPLACE INTO app_state VALUES(?,?,?)',(key,json.dumps(payload[key]),time.time()))
def diagnostics():
    with db_conn() as con:
        counts={name:con.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0] for name in ('libraries','items','progress','cache','app_state','downloads','shares')}
    tool=download_tool()
    return {'version':VERSION,'uptimeSeconds':round(time.time()-STARTED,1),'databaseBytes':DB.stat().st_size if DB.exists() else 0,'tables':counts,'vaultConfigured':VAULT.exists(),'host':HOST,'port':PORT,'pipedInstances':PIPED_INSTANCES,'offlineDownloads':{'available':tool['available'],'label':tool['label'],'directory':'data/downloads'},'syncConfigured':bool(get_sync_config().get('url'))}
def restore_state(payload):
    state=payload.get('state',payload)
    with db_conn() as con:
        for table in ('libraries','items','progress','app_state'):con.execute(f'DELETE FROM {table}')
    save_state(state)
    with db_conn() as con:
        for ident,value in (state.get('progress') or {}).items():
            con.execute('INSERT OR REPLACE INTO progress VALUES(?,?,?,?)',(ident,float(value.get('position',0)),float(value.get('duration',0)),float(value.get('updated',time.time()))))
    return saved_state()

class ToolUnavailable(Exception):pass
ACTIVE_DOWNLOADS={};DOWNLOAD_SLOTS=threading.Semaphore(2)
def download_tool():
    exe=shutil.which('yt-dlp')
    if exe:return {'available':True,'command':[exe],'label':f'yt-dlp ({exe})'}
    try:
        import importlib.util
        if importlib.util.find_spec('yt_dlp'):return {'available':True,'command':[sys.executable,'-m','yt_dlp'],'label':'yt-dlp (Python module)'}
    except Exception:pass
    return {'available':False,'command':[],'label':'yt-dlp not found — install with: pip install yt-dlp'}
def validate_download_url(url):
    u=urlparse((url or '').strip())
    if u.scheme not in ('http','https') or not u.hostname:raise ValueError('A valid http(s) URL is required')
    if u.username or u.password:raise ValueError('URLs with embedded credentials are not allowed')
    h=u.hostname.lower()
    if h=='localhost' or h.endswith('.local'):raise ValueError('Local addresses are not allowed for downloads')
    try:
        ip=ipaddress.ip_address(h)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:raise ValueError('Private or reserved addresses are not allowed for downloads')
    except ValueError as e:
        if 'not allowed' in str(e):raise
    return u
def yt_dlp_args(template,url):
    return ['--no-playlist','--restrict-filenames','--newline','--no-warnings','-o',template,url]
def download_update(jid,**fields):
    allowed={'status','file','size','progress','error','title'}
    items=[(k,v) for k,v in fields.items() if k in allowed]
    if not items:return
    with db_conn() as con:con.execute(f"UPDATE downloads SET {','.join(k+'=?' for k,_ in items)},updated=? WHERE id=?",[v for _,v in items]+[time.time(),jid])
def download_rows():
    with db_conn() as con:rows=[dict(r) for r in con.execute('SELECT * FROM downloads ORDER BY created DESC')]
    for r in rows:r['fileUrl']=f"/api/downloads/files/{urllib.parse.quote(r['file'])}" if r.get('file') else ''
    return rows
def adopt_download_files(rows):
    known_files={r['file'] for r in rows if r.get('file')};known_dirs={r['id'] for r in rows}
    for p in sorted(DOWNLOADS.rglob('*')):
        if not p.is_file():continue
        rel=p.relative_to(DOWNLOADS).as_posix()
        if rel in known_files or rel.split('/')[0] in known_dirs:continue
        try:size=p.stat().st_size
        except OSError:continue
        jid=secrets.token_hex(6)
        with db_conn() as con:con.execute('INSERT OR IGNORE INTO downloads VALUES(?,?,?,?,?,?,?,?,?,?)',(jid,'',p.stem,'done',rel,size,100,'',time.time(),time.time()))
def list_downloads():
    adopt_download_files(download_rows());return download_rows()
def run_download(jid,url,prefix,title=''):
    with DOWNLOAD_SLOTS:
        download_update(jid,status='running');jobdir=DOWNLOADS/jid;jobdir.mkdir(parents=True,exist_ok=True)
        template=str(jobdir/'%(title).80s.%(ext)s');tail='';last_pct=-1;last_t=0
        try:proc=subprocess.Popen(prefix+yt_dlp_args(template,url),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1)
        except OSError as e:download_update(jid,status='error',error=str(e)[:500]);return
        ACTIVE_DOWNLOADS[jid]=proc
        try:
            for line in proc.stdout or []:
                tail=(tail+line)[-1200:]
                if '[download]' not in line:continue
                m=re.search(r'(\d+(?:\.\d+)?)%',line)
                if m:
                    pct=float(m.group(1))
                    if abs(pct-last_pct)>=1 or time.time()-last_t>2:download_update(jid,progress=pct);last_pct=pct;last_t=time.time()
            rc=proc.wait()
        finally:ACTIVE_DOWNLOADS.pop(jid,None)
        files=[p for p in jobdir.glob('*') if p.is_file()]
        if rc==0 and files:
            f=max(files,key=lambda p:p.stat().st_size);rel=f.relative_to(DOWNLOADS).as_posix()
            download_update(jid,status='done',progress=100,file=rel,size=f.stat().st_size,error='',title=title or f.stem.replace('_',' '))
        else:download_update(jid,status='error',error=(tail.strip()[-500:] or f'yt-dlp exited with code {rc}'))
def start_download(url,title=''):
    validate_download_url(url);tool=download_tool()
    if not tool['available']:raise ToolUnavailable(tool['label'])
    jid=secrets.token_hex(6);now=time.time()
    with db_conn() as con:con.execute('INSERT INTO downloads VALUES(?,?,?,?,?,?,?,?,?,?)',(jid,url,(title or '')[:200],'queued','',0,0,'',now,now))
    threading.Thread(target=run_download,args=(jid,url,tool['command'],title or ''),daemon=True).start()
    return next(r for r in download_rows() if r['id']==jid)
def find_download(jid):
    return next((r for r in download_rows() if r['id']==jid),None)
def cancel_download(jid):
    if not find_download(jid):return False
    proc=ACTIVE_DOWNLOADS.get(jid)
    if proc:
        try:proc.terminate()
        except Exception:pass
    download_update(jid,status='cancelled',error='Cancelled by user');return True
def delete_download(jid):
    row=find_download(jid)
    if not row:return False
    proc=ACTIVE_DOWNLOADS.get(jid)
    if proc:
        try:proc.terminate()
        except Exception:pass
    with db_conn() as con:con.execute('DELETE FROM downloads WHERE id=?',(jid,))
    jobdir=DOWNLOADS/jid
    if jobdir.is_dir():shutil.rmtree(jobdir,ignore_errors=True)
    elif row.get('file'):
        p=(DOWNLOADS/row['file']).resolve()
        try:
            p.relative_to(DOWNLOADS.resolve())
            if p.is_file():p.unlink()
        except (ValueError,OSError):pass
    return True
def parse_range(header,size):
    if size<=0:return (0,-1)
    if not header:return (0,size-1)
    m=re.match(r'bytes=(\d*)-(\d*)$',header.strip())
    if not m:return (0,size-1)
    a,b=m.groups()
    if a=='':
        n=int(b) if b else 0
        return (max(0,size-n),size-1) if n>0 else (0,size-1)
    start=int(a);end=int(b) if b else size-1
    if start>end or start>=size:return None
    return (start,min(end,size-1))

EMBED_PROBES=[
 ('YouTube','https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ','Playable embed'),
 ('Vimeo','https://player.vimeo.com/video/76979871','Playable embed'),
 ('Dailymotion','https://www.dailymotion.com/embed/video/x8w2k8h','Playable embed'),
 ('SoundCloud','https://w.soundcloud.com/player/?url=https%3A%2F%2Fsoundcloud.com%2Fartist%2Ftrack','Playable embed'),
 ('Twitch','https://player.twitch.tv/?channel=twitch&parent=127.0.0.1','Playable embed (live/channel)'),
 ('TikTok','https://www.tiktok.com/embed/v2/7253584121514927361','Playable embed'),
 ('Reddit','https://www.reddit.com/comments/1abc/?embed=true','Suspect — posts often refuse framing; external fallback'),
 ('Bilibili','https://player.bilibili.com/player.html?bvid=BV1xx411c7mD','Playable embed'),
 ('Odysee','https://odysee.com/$/embed/example','Playable embed'),
 ('Internet Archive','https://archive.org/embed/example','Playable embed'),
 ('Niconico','https://embed.nicovideo.jp/watch/sm9','Playable embed'),
 ('Kick','https://player.kick.com/example','Playable embed (live/channel)'),
 ('X (Twitter)','https://twitframe.com/show?url=https%3A%2F%2Fx.com%2Fexample%2Fstatus%2F1','Third-party intermediary (Twitframe)'),
 ('Instagram','https://www.instagram.com/p/example/embed','Playable embed'),
 ('Rumble','https://rumble.com/embed/vexample/','Playable embed'),
 ('media.ccc.de','https://media.ccc.de/v/2026-9-isochronenkarte-mit-python','Event pages refuse framing (SAMEORIGIN); search plays direct MP4 instead'),
]
def frame_policy(headers):
    xfo=(headers.get('x-frame-options') or '').strip().upper()
    if xfo.startswith('DENY') or xfo.startswith('SAMEORIGIN'):return 'blocked'
    csp=headers.get('content-security-policy') or '';fa=None
    for part in csp.split(';'):
        part=part.strip()
        if part.startswith('frame-ancestors '):fa=part.split(None,1)[1]
    if fa is None:return 'allowed'  # per CSP spec, frame-ancestors never falls back to default-src
    eff=fa
    toks=eff.split()
    if '*' in toks or any('127.0.0.1' in t or 'localhost' in t for t in toks):return 'allowed'
    return 'blocked'
def probe_embed(name,url,note):
    base={'provider':name,'url':url,'note':note}
    try:
        req=Request(url,headers={'User-Agent':'OpenMedia-Lite/3.6','Range':'bytes=0-2048'})
        with urlopen(req,timeout=8) as res:
            hdrs={k.lower():v for k,v in res.headers.items()}
            return {**base,'reachable':True,'status':res.status,'framePolicy':frame_policy(hdrs),'finalUrl':res.geturl()}
    except HTTPError as e:
        hdrs={k.lower():v for k,v in e.headers.items()} if e.headers else {}
        return {**base,'reachable':True,'status':e.code,'framePolicy':frame_policy(hdrs),'finalUrl':url,'error':f'HTTP {e.code}'}
    except Exception as e:
        return {**base,'reachable':False,'status':None,'framePolicy':'unknown','finalUrl':url,'error':type(e).__name__}
def embed_health():
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:results=list(ex.map(lambda t:probe_embed(*t),EMBED_PROBES))
    return {'providers':results,'checkedAt':datetime.now(timezone.utc).isoformat()}
def order_instances(instances,healthy):
    hs=set(healthy);return [u for u in instances if u in hs]+[u for u in instances if u not in hs]
def refresh_instance_order():
    global PIPED_INSTANCES
    if len(PIPED_INSTANCES)<2:return
    def ok(base):
        try:fetch_json(base+'/search?'+urlencode({'q':'test','filter':'videos'}),retries=1);return True
        except Exception:return False
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4,len(PIPED_INSTANCES))) as ex:results=dict(zip(PIPED_INSTANCES,ex.map(ok,PIPED_INSTANCES)))
    healthy=[u for u,v in results.items() if v]
    if healthy:PIPED_INSTANCES=order_instances(PIPED_INSTANCES,healthy)
    print('[OpenMedia] Piped instances:',', '.join(f"{u} ({'ok' if results.get(u) else 'down'})" for u in PIPED_INSTANCES),flush=True)

def provider_catalog(configured):
    cat=[]
    for p in PROVIDER_CATALOG:
        cred=p.get('credentials') or ''
        ready=True if not cred else bool(configured.get(p['id'],False))
        cat.append({**p,'ready':ready})
    return cat

def provider_status():
    configured={'youtube':bool(secret('YOUTUBE_API_KEY')),'vimeo':bool(secret('VIMEO_ACCESS_TOKEN')),'dailymotion':True,'peertube':True}
    with db_conn() as con:entries=con.execute('SELECT COUNT(*) FROM cache').fetchone()[0];saved=con.execute('SELECT COUNT(*) FROM items').fetchone()[0]
    return {'version':VERSION,'firstRun':not VAULT.exists() and not configured['youtube'] and not configured['vimeo'],'storage':{'database':'Ready','savedItems':saved},'cache':{'entries':entries,'ttlSeconds':TTL,'persistent':True},'providers':{k:{'ready':v} for k,v in configured.items()}}
class SyncConflict(Exception):pass
def get_sync_config():
    try:cfg=json.loads(secret('SYNC_CONFIG') or '{}')
    except Exception:cfg={}
    return cfg if isinstance(cfg,dict) else {}
def save_sync_config(patch):
    cfg={**get_sync_config(),**patch};write_secrets({'SYNC_CONFIG':json.dumps(cfg)});return cfg
def sync_remote_url(cfg):
    url=(cfg.get('url') or '').strip()
    if not url:return ''
    if url.endswith('/'):return url+(cfg.get('remotePath') or 'openmedia-sync.enc').lstrip('/')
    return url
def require_sync_target():
    cfg=get_sync_config();url=sync_remote_url(cfg)
    u=urlparse(url)
    if u.scheme not in ('http','https') or not u.hostname:raise ValueError('Set a valid http(s) sync URL in Sync & share setup first')
    return cfg,url
def webdav_request(method,url,cfg,body=None,headers=None):
    req=Request(url,headers={'User-Agent':'OpenMedia-Lite/3.6',**(headers or {})},method=method,data=body)
    if cfg.get('username'):
        creds=base64.b64encode(f"{cfg['username']}:{secret('SYNC_PASSWORD')}".encode()).decode();req.add_header('Authorization',f'Basic {creds}')
    with urlopen(req,timeout=25) as res:return res.status,{k.lower():v for k,v in res.headers.items()},res.read()
def sync_etag(headers):
    return headers.get('etag') or headers.get('last-modified') or ''
def encrypt_sync(state,passphrase):
    if len(passphrase or '')<8:raise ValueError('Sync passphrase must be at least 8 characters')
    salt=secrets.token_bytes(16);iterations=600000
    master=hashlib.pbkdf2_hmac('sha256',passphrase.encode(),salt,iterations,32)
    plain=json.dumps(state).encode()
    return {'format':'openmedia-sync','version':2,'kdf':'pbkdf2-sha256','iterations':iterations,'salt':base64.urlsafe_b64encode(salt).decode(),'cipher':aead_encrypt(master,plain),'plainSha256':hashlib.sha256(plain).hexdigest(),'created':datetime.now(timezone.utc).isoformat(),'appVersion':VERSION}
def decrypt_sync(blob,passphrase):
    if not isinstance(blob,dict) or blob.get('format')!='openmedia-sync':raise ValueError('Remote file is not an OpenMedia sync file')
    iterations=int(blob.get('iterations') or 0)
    if iterations<100000 or iterations>2000000:raise ValueError('Unsupported sync KDF parameters')
    master=hashlib.pbkdf2_hmac('sha256',(passphrase or '').encode(),base64.urlsafe_b64decode(blob.get('salt','')),iterations,32)
    raw=aead_decrypt(master,blob.get('cipher',''))
    if raw is None:raise ValueError('Wrong passphrase or corrupted sync data')
    if blob.get('plainSha256') and hashlib.sha256(raw).hexdigest()!=blob['plainSha256']:raise ValueError('Sync data corrupted (checksum mismatch)')
    state=json.loads(raw)
    if not isinstance(state,dict) or 'items' not in state:raise ValueError('Sync payload does not contain an OpenMedia library')
    return state
def _hmac256(key,msg):
    return hmac.new(key,msg.encode() if isinstance(msg,str) else msg,hashlib.sha256).digest()
def s3_auth_headers(method,url,access_key,secret_key,region,body,now):
    u=urlparse(url);amzdate=now.strftime('%Y%m%dT%H%M%SZ');datestamp=now.strftime('%Y%m%d')
    payload_hash=hashlib.sha256(body or b'').hexdigest()
    hdrs={'x-amz-content-sha256':payload_hash,'x-amz-date':amzdate}
    header_map={'host':u.netloc.lower(),**hdrs};signed_keys=sorted(header_map.keys())
    canonical_headers=''.join(f'{k}:{header_map[k]}\n' for k in signed_keys);signed_headers=';'.join(signed_keys)
    canonical_request='\n'.join([method,u.path or '/',u.query or '',canonical_headers,signed_headers,payload_hash])
    scope=f'{datestamp}/{region}/s3/aws4_request'
    string_to_sign='\n'.join(['AWS4-HMAC-SHA256',amzdate,scope,hashlib.sha256(canonical_request.encode()).hexdigest()])
    k=_hmac256(('AWS4'+secret_key).encode(),datestamp);k=_hmac256(k,region);k=_hmac256(k,'s3');k=_hmac256(k,'aws4_request')
    signature=hmac.new(k,string_to_sign.encode(),hashlib.sha256).hexdigest()
    return {**hdrs,'Authorization':f'AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed_headers}, Signature={signature}'}
def s3_request(method,url,cfg,body=None,headers=None):
    hdrs=s3_auth_headers(method,url,cfg.get('accessKey') or cfg.get('username') or '',secret('SYNC_PASSWORD'),cfg.get('region') or 'us-east-1',body,datetime.now(timezone.utc))
    req=Request(url,headers={'User-Agent':'OpenMedia-Lite/3.6',**hdrs,**(headers or {})},method=method,data=body)
    with urlopen(req,timeout=25) as res:return res.status,{k.lower():v for k,v in res.headers.items()},res.read()
def sync_request(method,url,cfg,body=None,headers=None):
    if cfg.get('transport')=='s3':return s3_request(method,url,cfg,body,headers)
    return webdav_request(method,url,cfg,body,headers)
def sync_push(passphrase,force=False):
    cfg,url=require_sync_target();etag=''
    try:_,hdrs,_=sync_request('HEAD',url,cfg);etag=sync_etag(hdrs)
    except HTTPError as e:
        if e.code!=404:etag=''
    if etag and cfg.get('lastEtag') and etag!=cfg['lastEtag'] and not force:raise SyncConflict('The remote sync file changed since your last sync. Pull first, or push again with “overwrite” to replace it.')
    raw=json.dumps(encrypt_sync(saved_state(),passphrase)).encode()
    _,hdrs,_=sync_request('PUT',url,cfg,body=raw,headers={'Content-Type':'application/json'});new_etag=sync_etag(hdrs)
    if not new_etag:
        try:_,hdrs,_=sync_request('HEAD',url,cfg);new_etag=sync_etag(hdrs)
        except Exception:new_etag=''
    save_sync_config({'lastEtag':new_etag,'lastSyncAt':time.time(),'lastDirection':'push'})
    return {'pushed':True,'bytes':len(raw),'etag':new_etag,'syncedAt':time.time()}
def sync_fetch_state(passphrase):
    cfg,url=require_sync_target();_,hdrs,raw=sync_request('GET',url,cfg)
    blob=json.loads(raw.decode())
    state=decrypt_sync(blob,passphrase)
    summary={'items':len(state.get('items') or []),'libraries':len(state.get('libraries') or []),'queue':len(state.get('queue') or []),'history':len(state.get('history') or []),'created':blob.get('created'),'appVersion':blob.get('appVersion')}
    return summary,state,sync_etag(hdrs)
def sync_preview(passphrase):
    summary,_,_=sync_fetch_state(passphrase);return summary
def merge_state(local,remote):
    def by_id(items):return {x['id']:x for x in (items or []) if isinstance(x,dict) and x.get('id')}
    li,ri=by_id(local.get('items')),by_id(remote.get('items'))
    items=list(ri.values())+[x for k,x in li.items() if k not in ri]
    libs=list(dict.fromkeys([*(remote.get('libraries') or []),*(local.get('libraries') or [])]))
    progress={}
    for src in (local.get('progress') or {},remote.get('progress') or {}):
        for k,v in src.items():
            if k not in progress or (isinstance(v,dict) and v.get('updated',0)>(progress[k].get('updated',0) if isinstance(progress[k],dict) else 0)):progress[k]=v
    rqueue=remote.get('queue') or []
    queue=list(rqueue)+[q for q in (local.get('queue') or []) if q not in rqueue]
    hist={}
    for h in (local.get('history') or [])+(remote.get('history') or []):
        if isinstance(h,dict) and h.get('id') and (h['id'] not in hist or h.get('playedAt',0)>hist[h['id']].get('playedAt',0)):hist[h['id']]=h
    history=sorted(hist.values(),key=lambda h:h.get('playedAt',0),reverse=True)[:100]
    lp,rp=(local.get('preferences') or {}),(remote.get('preferences') or {})
    prefs={**lp,**rp}
    subs={}
    for s in (lp.get('subscriptions') or [])+(rp.get('subscriptions') or []):
        if isinstance(s,dict) and s.get('url'):subs[s['url']]=s
    if subs:prefs['subscriptions']=list(subs.values())
    def union_by(key,entries):
        seen={}
        for entry in entries:
            if isinstance(entry,dict) and entry.get(key):seen[entry[key]]=entry
        return list(seen.values())
    for pref in ('reminders','bookmarks'):
        merged_union=union_by('id',(lp.get(pref) or [])+(rp.get(pref) or []))
        if merged_union:prefs[pref]=merged_union
    playlists={}
    for p in (lp.get('playlists') or []):
        if isinstance(p,dict) and p.get('name'):playlists[p['name']]={'id':p.get('id') or secrets.token_hex(4),'name':p['name'],'items':list(p.get('items') or [])}
    for p in (rp.get('playlists') or []):
        if isinstance(p,dict) and p.get('name'):
            if p['name'] in playlists:playlists[p['name']]['items']=list(dict.fromkeys(playlists[p['name']]['items']+(p.get('items') or [])))
            else:playlists[p['name']]={'id':p.get('id') or secrets.token_hex(4),'name':p['name'],'items':list(p.get('items') or [])}
    if playlists:prefs['playlists']=list(playlists.values())
    return {'libraries':libs,'items':items,'progress':progress,'queue':queue,'history':history,'preferences':prefs}
def sync_apply(passphrase,mode='replace'):
    if mode not in ('replace','merge'):raise ValueError('Sync apply mode must be replace or merge')
    summary,state,etag=sync_fetch_state(passphrase)
    backups=DATA/'backups';backups.mkdir(exist_ok=True);fname=f'pre-sync-{int(time.time())}.json'
    (backups/fname).write_text(json.dumps({'app':'OpenMedia Lite','version':VERSION,'exportedAt':datetime.now(timezone.utc).isoformat(),'state':saved_state()},indent=2),encoding='utf-8')
    restore_state({'state':merge_state(saved_state(),state) if mode=='merge' else state})
    save_sync_config({'lastEtag':etag,'lastSyncAt':time.time(),'lastDirection':'pull'})
    return {'restored':True,'summary':summary,'backupFile':fname,'syncedAt':time.time()}
def create_share(name,items):
    if not isinstance(items,list):raise ValueError('items must be a list')
    clean=[]
    for x in items[:500]:
        if not isinstance(x,dict) or not x.get('id') or not x.get('name'):continue
        if str(x.get('url','')).startswith('blob:'):continue
        clean.append(x)
    payload={'app':'OpenMedia Lite','version':VERSION,'sharedAt':datetime.now(timezone.utc).isoformat(),'name':(name or 'OpenMedia snapshot')[:120],'items':clean}
    if len(json.dumps(payload))>2*1024*1024:raise ValueError('Share snapshot is too large (2 MB limit)')
    token=secrets.token_urlsafe(12);now=time.time()
    with db_conn() as con:con.execute('INSERT INTO shares VALUES(?,?,?,?)',(token,payload['name'],now,json.dumps(payload)))
    return {'token':token,'name':payload['name'],'created':now,'count':len(clean),'url':f'/api/shares/{token}'}
def list_shares():
    with db_conn() as con:rows=[dict(r) for r in con.execute('SELECT token,name,created,payload FROM shares ORDER BY created DESC')]
    return [{'token':r['token'],'name':r['name'],'created':r['created'],'count':len(json.loads(r['payload']).get('items') or [])} for r in rows]
def get_share(token):
    with db_conn() as con:row=con.execute('SELECT payload FROM shares WHERE token=?',(token,)).fetchone()
    return json.loads(row['payload']) if row else None
def delete_share(token):
    with db_conn() as con:cur=con.execute('DELETE FROM shares WHERE token=?',(token,));return cur.rowcount>0
def rotate_vault_key():
    current=read_secrets();newkey=secrets.token_bytes(32);token=aead_encrypt(newkey,json.dumps(current).encode())
    key_bak=DATA/'.vault-key.bak';vault_bak=DATA/'provider-secrets.json.bak';tmpkey=DATA/'.vault-key.tmp';tmpvault=DATA/'provider-secrets.json.tmp'
    had_key=KEY.exists();had_vault=VAULT.exists()
    try:
        if had_key:shutil.copyfile(KEY,key_bak)
        if had_vault:shutil.copyfile(VAULT,vault_bak)
        tmpkey.write_bytes(newkey);os.replace(tmpkey,KEY)
        tmpvault.write_text(token);os.replace(tmpvault,VAULT)
        if read_secrets()!=current:raise RuntimeError('verification failed')
        for p in (key_bak,vault_bak):
            try:p.unlink()
            except OSError:pass
    except Exception:
        try:
            if had_key and key_bak.exists():os.replace(key_bak,KEY)
            if had_vault and vault_bak.exists():os.replace(vault_bak,VAULT)
        except OSError:pass
        raise
    return {'rotated':True,'format':'v2gcm' if AESGCM else 'v2hmac'}

def sync_status():
    cfg=get_sync_config()
    return {'configured':bool((cfg.get('url') or '').strip()),'url':cfg.get('url',''),'username':cfg.get('username',''),'remotePath':cfg.get('remotePath','openmedia-sync.enc'),'hasPassword':bool(secret('SYNC_PASSWORD')),'transport':cfg.get('transport','webdav'),'region':cfg.get('region','us-east-1'),'lastSyncAt':cfg.get('lastSyncAt',0),'lastDirection':cfg.get('lastDirection','')}

class Handler(SimpleHTTPRequestHandler):
    def translate_path(self,path):
        rel=urllib.parse.unquote(urlparse(path).path).lstrip('/') or 'index.html'
        candidate=(ROOT/rel).resolve();allowed={(ROOT/f).resolve() for f in STATIC_FILES}
        if candidate in allowed:return str(candidate)
        if '.' in Path(rel).name:return str(ROOT/'__not_found__')
        return str(ROOT/'index.html')
    def end_headers(self):
        self.send_header('Content-Security-Policy',CSP);self.send_header('X-Content-Type-Options','nosniff');self.send_header('X-Frame-Options','DENY');self.send_header('Referrer-Policy','strict-origin-when-cross-origin');self.send_header('Permissions-Policy','camera=(), microphone=(), geolocation=()')
        super().end_headers()
    def _host_ok(self):
        host=(self.headers.get('Host') or '').strip().lower();name=host.rsplit(':',1)[0].strip('[]') if not host.startswith('[') else host[1:].split(']',1)[0]
        return name in LOCAL_HOSTS
    def _origin_ok(self):
        origin=self.headers.get('Origin')
        if not origin:return True
        u=urlparse(origin);return u.scheme in ('http','https') and (u.hostname or '').lower() in LOCAL_HOSTS
    def serve_download_file(self,rel):
        candidate=(DOWNLOADS/rel).resolve()
        try:candidate.relative_to(DOWNLOADS.resolve())
        except ValueError:return self.send_json({'error':'Not found'},404)
        if not candidate.is_file():return self.send_json({'error':'File not found'},404)
        size=candidate.stat().st_size;rng=parse_range(self.headers.get('Range'),size)
        if rng is None:
            self.send_response(416);self.send_header('Content-Range',f'bytes */{size}');self.send_header('Content-Length','0');return self.end_headers()
        start,end=rng;length=end-start+1;ctype=mimetypes.guess_type(candidate.name)[0] or 'application/octet-stream'
        self.send_response(206 if self.headers.get('Range') else 200);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(length));self.send_header('Accept-Ranges','bytes');self.send_header('Content-Disposition',f"inline; filename*=UTF-8''{urllib.parse.quote(candidate.name)}")
        if self.headers.get('Range'):self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
        self.end_headers()
        with candidate.open('rb') as f:
            f.seek(start);remaining=length
            while remaining>0:
                chunk=f.read(min(65536,remaining))
                if not chunk:break
                self.wfile.write(chunk);remaining-=len(chunk)
    def send_json(self,data,status=200):
        raw=json.dumps(data,ensure_ascii=False).encode();self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Content-Length',str(len(raw)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(raw)
    def body(self):
        try:length=max(0,int(self.headers.get('Content-Length','0') or 0))
        except ValueError:length=0
        if length>MAX_BODY:return None
        try:return json.loads(self.rfile.read(length) or b'{}')
        except Exception:return {}
    def do_GET(self):
        if not self._host_ok():return self.send_json({'error':'Host not allowed'},403)
        u=urlparse(self.path);p=parse_qs(u.query)
        if u.path=='/api/health':return self.send_json(provider_status())
        if u.path=='/api/providers':
            configured={'youtube':bool(secret('YOUTUBE_API_KEY')),'vimeo':bool(secret('VIMEO_ACCESS_TOKEN')),'dailymotion':True,'peertube':True}
            return self.send_json({'version':VERSION,'providers':provider_catalog(configured)})
        if u.path=='/api/state':return self.send_json(saved_state())
        if u.path=='/api/diagnostics':return self.send_json(diagnostics())
        if u.path=='/api/backup':return self.send_json({'app':'OpenMedia Lite','version':VERSION,'exportedAt':datetime.now(timezone.utc).isoformat(),'state':saved_state()})
        if u.path=='/api/search':
            try:
                data,hit=cached('search:'+u.query,lambda:search(p));return self.send_json({**data,'cacheHit':hit})
            except ValueError as e:return self.send_json({'error':str(e)},400)
        if u.path=='/api/playlist':
            pid=(p.get('id') or [''])[0]
            if not pid:return self.send_json({'error':'Playlist id is required'},400)
            try:
                (res,w),hit=cached('playlist:'+pid,lambda:youtube_playlist(pid));return self.send_json({'results':res,'warnings':w,'cacheHit':hit})
            except (HTTPError,URLError,TimeoutError,ValueError):return self.send_json({'error':'Playlist request failed after retries'},502)
        if u.path=='/api/feed':
            furl=(p.get('url') or [''])[0].strip()
            if not furl:return self.send_json({'error':'Subscription URL is required'},400)
            fprov=(p.get('provider') or [''])[0]
            try:
                data,hit=cached('feed:'+fprov+':'+furl,lambda:feed(fprov,furl));return self.send_json({**data,'cacheHit':hit})
            except (HTTPError,URLError,TimeoutError,ValueError):return self.send_json({'provider':fprov,'results':[],'warnings':['Feed request failed — provider unreachable or unsupported'],'source':furl,'cacheHit':False},502)
            except ET.ParseError:return self.send_json({'provider':fprov,'results':[],'warnings':['Feed request failed — provider unreachable or unsupported'],'source':furl,'cacheHit':False},502)
        if u.path=='/api/sync/status':return self.send_json(sync_status())
        if u.path=='/api/downloads':
            tool=download_tool();return self.send_json({'tool':{'available':tool['available'],'label':tool['label']},'jobs':list_downloads()})
        if u.path=='/api/embed-health':
            try:
                data,hit=cached('embed-health',embed_health);return self.send_json({**data,'cacheHit':hit})
            except Exception:return self.send_json({'error':'Embed health check failed'},502)
        if u.path=='/api/shares':return self.send_json({'shares':list_shares()})
        if u.path.startswith('/api/shares/'):
            payload=get_share(urllib.parse.unquote(u.path[len('/api/shares/'):]))
            return self.send_json(payload) if payload else self.send_json({'error':'Share not found'},404)
        if u.path=='/api/resolve':
            rurl=(p.get('url') or [''])[0]
            if not rurl:return self.send_json({'error':'URL is required'},400)
            try:
                data,hit=cached('resolve:'+rurl,lambda:ccc_resolve(rurl));return self.send_json({**data,'cacheHit':hit})
            except ValueError as e:return self.send_json({'error':str(e)},404)
            except (HTTPError,URLError,TimeoutError):return self.send_json({'error':'Resolve request failed'},502)
        if u.path.startswith('/api/downloads/files/'):return self.serve_download_file(urllib.parse.unquote(u.path[len('/api/downloads/files/'):]))
        return super().do_GET()
    def do_POST(self):
        if not self._host_ok() or not self._origin_ok():return self.send_json({'error':'Forbidden origin'},403)
        if not (self.headers.get('Content-Type') or '').lower().startswith('application/json'):return self.send_json({'error':'Content-Type must be application/json'},415)
        u=urlparse(self.path);data=self.body()
        if data is None:return self.send_json({'error':'Request body too large'},413)
        if u.path=='/api/state':save_state(data);return self.send_json({'saved':True})
        if u.path=='/api/progress':
            if not data.get('id'):return self.send_json({'error':'Media id is required'},400)
            with db_conn() as con:con.execute('INSERT OR REPLACE INTO progress VALUES(?,?,?,?)',(data['id'],float(data.get('position',0)),float(data.get('duration',0)),time.time()))
            return self.send_json({'saved':True})
        if u.path=='/api/maintenance':
            action=data.get('action')
            with db_conn() as con:
                if action=='clear-history':con.execute("DELETE FROM app_state WHERE key='history'")
                elif action=='clear-progress':con.execute('DELETE FROM progress')
                elif action=='clear-cache':con.execute('DELETE FROM cache')
                else:return self.send_json({'error':'Unsupported maintenance action'},400)
            return self.send_json({'completed':action,'diagnostics':diagnostics()})
        if u.path=='/api/restore':
            try:return self.send_json({'restored':True,'state':restore_state(data)})
            except Exception:return self.send_json({'error':'Backup restore failed'},400)
        if u.path=='/api/settings':
            if isinstance(data.get('SYNC_CONFIG'),str) and data['SYNC_CONFIG'].strip():
                try:
                    newcfg=json.loads(data['SYNC_CONFIG']);merged={**get_sync_config(),**{k:newcfg[k] for k in ('url','username','remotePath','transport','accessKey','region') if isinstance(newcfg,dict) and k in newcfg}};data={**data,'SYNC_CONFIG':json.dumps(merged)}
                except Exception:return self.send_json({'error':'Invalid sync configuration'},400)
            allowed={k:data.get(k,'') for k in ('YOUTUBE_API_KEY','VIMEO_ACCESS_TOKEN','DAILYMOTION_ACCESS_TOKEN','PEERTUBE_INSTANCE','SYNC_PASSWORD','SYNC_CONFIG')};write_secrets(allowed);return self.send_json({'saved':True,'health':provider_status()})
        if u.path in ('/api/sync/push','/api/sync/preview','/api/sync/apply'):
            try:
                if u.path.endswith('/push'):return self.send_json(sync_push(str(data.get('passphrase','')),bool(data.get('force'))))
                if u.path.endswith('/preview'):return self.send_json({'summary':sync_preview(str(data.get('passphrase','')))})
                return self.send_json(sync_apply(str(data.get('passphrase','')),str(data.get('mode','replace'))))
            except SyncConflict as e:return self.send_json({'error':str(e),'remoteChanged':True},409)
            except ValueError as e:return self.send_json({'error':str(e)},400)
            except (HTTPError,URLError,TimeoutError) as e:return self.send_json({'error':f'Sync server unreachable ({type(e).__name__})'},502)
        if u.path=='/api/shares':
            try:return self.send_json(create_share(str(data.get('name','')),data.get('items')),201)
            except ValueError as e:return self.send_json({'error':str(e)},400)
        if u.path=='/api/shares/delete':
            return self.send_json({'deleted':True}) if delete_share(str(data.get('token',''))) else self.send_json({'error':'Share not found'},404)
        if u.path=='/api/vault/rotate':
            try:return self.send_json(rotate_vault_key())
            except Exception:return self.send_json({'error':'Vault rotation failed; previous vault restored'},500)
        if u.path=='/api/downloads':
            action=data.get('action','create')
            if action=='cancel':
                return self.send_json({'cancelled':True}) if cancel_download(str(data.get('id',''))) else self.send_json({'error':'Download not found'},404)
            if action=='delete':
                return self.send_json({'deleted':True}) if delete_download(str(data.get('id',''))) else self.send_json({'error':'Download not found'},404)
            if action!='create':return self.send_json({'error':'Unsupported download action'},400)
            try:job=start_download(str(data.get('url','')),str(data.get('title','')))
            except ToolUnavailable as e:return self.send_json({'error':str(e)},409)
            except ValueError as e:return self.send_json({'error':str(e)},400)
            return self.send_json({'job':job},201)
        return self.send_json({'error':'Not found'},404)
    def log_message(self,fmt,*args):print('[OpenMedia]',fmt%args)
if __name__=='__main__':
    init_db();os.chdir(ROOT);threading.Thread(target=refresh_instance_order,daemon=True).start();print(f'OpenMedia Lite v{VERSION} running at http://{HOST}:{PORT}')
    try:ThreadingHTTPServer((HOST,PORT),Handler).serve_forever()
    except KeyboardInterrupt:pass

"""Baidu official OpenAPI archive client. Credentials stay in local config.

No deletes or overwrites; upload existing files only after full SHA-256 comparison.
"""
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import requests


class BaiduError(RuntimeError):
    pass


class BaiduArchive:
    def __init__(self,config_path):
        self.config_path=Path(config_path)
        self.cfg=json.loads(self.config_path.read_text(encoding='utf-8-sig'))
        self.refresh_if_needed()
        self.local=threading.local()
        self.dir_lock=threading.Lock()
        self.dirs={'/'}
        self.stats={'uploaded':0,'existing_verified':0}

    def refresh_if_needed(self):
        if self.cfg.get('access_token') and float(self.cfg.get('expires_at',0))>time.time()+300:
            return
        required=['client_id','client_secret','refresh_token']
        if not all(self.cfg.get(k) for k in required):
            raise BaiduError('Local OAuth configuration incomplete; authorize the account first')
        try:
            r=requests.post('https://openapi.baidu.com/oauth/2.0/token',data={
                'grant_type':'refresh_token','refresh_token':self.cfg['refresh_token'],
                'client_id':self.cfg['client_id'],'client_secret':self.cfg['client_secret']},timeout=(15,30))
            result=r.json()
        except (requests.RequestException,ValueError):
            raise BaiduError('Token refresh failed; credential values and URL hidden') from None
        if not r.ok or not result.get('access_token'):
            raise BaiduError('Token refresh rejected; authorize the account again')
        self.cfg.update({k:result[k] for k in ['access_token','refresh_token','expires_in','scope'] if k in result})
        self.cfg['expires_at']=time.time()+int(result['expires_in'])
        temporary=self.config_path.with_name(self.config_path.name+'.refresh-tmp')
        temporary.write_text(json.dumps(self.cfg,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        os.replace(temporary,self.config_path)

    @property
    def session(self):
        if not hasattr(self.local,'session'):
            s=requests.Session();s.headers['User-Agent']='pan.baidu.com'
            self.local.session=s
        return self.local.session

    def api(self,method,params=None,data=None,endpoint='file'):
        query={'method':method,'access_token':self.cfg['access_token'],**(params or {})}
        for attempt in range(4):
            try:
                url='https://pan.baidu.com/rest/2.0/xpan/'+endpoint
                r=self.session.request('POST' if data is not None else 'GET',url,params=query,
                                       data=data,timeout=(15,90))
                try:v=r.json()
                except ValueError:raise BaiduError('Non-JSON API reply, HTTP '+str(r.status_code))
                code=v.get('errno',v.get('error_code',0))
                if code==0 and r.ok:return v
                if attempt<3 and (r.status_code>=500 or code in (31034,31066,31326,-9,4)):
                    time.sleep(min(2**attempt,5));continue
                raise BaiduError('Baidu '+method+' errno='+str(code)+' HTTP='+str(r.status_code))
            except requests.RequestException:
                if attempt==3:raise BaiduError('Network request failed for '+method+'; credential URL hidden') from None
                time.sleep(min(2**attempt,5))

    def mkdir(self,path):
        path=path.rstrip('/') or '/'
        with self.dir_lock:
            parts=path.strip('/').split('/')
            current=''
            for part in parts:
                if not part:continue
                current+='/'+part
                if current in self.dirs:continue
                try:self.api('create',data={'path':current,'isdir':1,'rtype':0})
                except BaiduError as e:
                    if 'errno=-8 ' not in str(e):raise
                    row=self.metadata(current)
                    if row is None or not row.get('isdir'):raise BaiduError('Directory path is occupied')
                self.dirs.add(current)

    def list_dir(self,path):
        rows=[];offset=0
        while True:
            v=self.api('list',{'dir':path,'start':offset,'limit':1000,'order':'name'})
            part=v.get('list',[]);rows.extend(part)
            if len(part)<1000:break
            offset+=len(part)
        return rows

    def metadata(self,path):
        parent,name=path.rsplit('/',1)
        return next((x for x in self.list_dir(parent or '/') if x['server_filename']==name),None)

    def download_hash(self,fs_id,destination=None):
        v=self.api('filemetas',{'fsids':json.dumps([int(fs_id)]),'dlink':1},endpoint='multimedia')
        link=v['list'][0].get('dlink')
        if not link:raise BaiduError('Download permission did not return dlink')
        try:
            with self.session.get(link,params={'access_token':self.cfg['access_token']},
                                  stream=True,timeout=(15,180)) as r:
                if not r.ok:raise BaiduError('Download HTTP '+str(r.status_code)+'; credential URL hidden')
                h=hashlib.sha256();size=0
                handle=Path(destination).open('wb') if destination else None
                try:
                    for block in r.iter_content(1024*1024):
                        if block:h.update(block);size+=len(block)
                        if handle and block:handle.write(block)
                finally:
                    if handle:handle.close()
                return size,h.hexdigest()
        except requests.RequestException:
            raise BaiduError('Download network error; credential URL hidden') from None

    def upload(self,local_path,remote_path,expected_sha=None):
        p=Path(local_path);size=p.stat().st_size
        self.mkdir(remote_path.rsplit('/',1)[0])
        block_size=4*1024*1024
        md5=[];sha=hashlib.sha256()
        with p.open('rb') as f:
            while True:
                b=f.read(block_size)
                if not b:break
                sha.update(b);md5.append(hashlib.md5(b).hexdigest())
        digest=sha.hexdigest()
        if expected_sha and expected_sha!=digest:raise BaiduError('Local source changed: '+p.name)
        if not md5:md5=[hashlib.md5(b'').hexdigest()]
        old=self.metadata(remote_path)
        if old:
            n,h=self.download_hash(old['fs_id'])
            if n!=size or h!=digest:raise BaiduError('Refusing different existing file: '+remote_path)
            self.stats['existing_verified']+=1
            return {'path':remote_path,'bytes':size,'sha256':digest,'fs_id':old['fs_id'],'verified':True,'existed':True}
        block_list=json.dumps(md5,separators=(',',':'))
        v=self.api('precreate',data={'path':remote_path,'size':size,'isdir':0,'autoinit':1,
                                     'rtype':0,'block_list':block_list})
        uploadid=v.get('uploadid')
        if not uploadid:raise BaiduError('No upload ID returned')
        required=v.get('block_list',list(range(len(md5))))
        with p.open('rb') as f:
            for ix in required:
                ix=int(ix);f.seek(ix*block_size);b=f.read(block_size)
                ok=False
                for attempt in range(4):
                    try:
                        r=self.session.post('https://d.pcs.baidu.com/rest/2.0/pcs/superfile2',
                            params={'method':'upload','access_token':self.cfg['access_token'],
                                    'type':'tmpfile','path':remote_path,'uploadid':uploadid,'partseq':ix},
                            files={'file':('block',b,'application/octet-stream')},timeout=(15,180))
                        result=r.json()
                        if r.ok and result.get('md5')==md5[ix]:ok=True;break
                    except (requests.RequestException,ValueError):pass
                    time.sleep(min(2**attempt,5))
                if not ok:raise BaiduError('Block upload failed for '+p.name+' part '+str(ix)+'; credentials hidden')
        created=self.api('create',data={'path':remote_path,'size':size,'isdir':0,'rtype':0,
                                       'uploadid':uploadid,'block_list':block_list})
        actual_path=created.get('path',remote_path)
        if actual_path!=remote_path:raise BaiduError('Unexpected renamed destination: '+actual_path)
        n,h=self.download_hash(created['fs_id'])
        if n!=size or h!=digest:raise BaiduError('Full readback mismatch: '+remote_path)
        self.stats['uploaded']+=1
        return {'path':remote_path,'bytes':size,'sha256':digest,'fs_id':created['fs_id'],'verified':True,'existed':False}

#!/usr/bin/env python3
"""Upload a closed experiment directory to Baidu Netdisk and verify every file.

OAuth config is local and outside Git. No deletion, overwriting or ROS actions.
"""
import argparse
import concurrent.futures
import datetime
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys
import tempfile


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        while True:
            b=f.read(1024*1024)
            if not b:break
            h.update(b)
    return h.hexdigest()


def validate_remote(root,remote):
    if '\\' in root+remote or '..' in PurePosixPath(remote).parts:
        raise ValueError('Remote path must be absolute POSIX path without traversal')
    root='/'+root.strip('/')
    remote='/'+remote.strip('/')
    if remote==root or not remote.startswith(root+'/'):
        raise ValueError('Use a new experiment subdirectory within configured remote_root')
    return remote


def inventory(source):
    source=Path(source).resolve()
    if not source.is_dir():raise ValueError('Source directory missing')
    files=[]
    for p in sorted(source.rglob('*')):
        if p.is_symlink():raise ValueError('Symlinks are not accepted in experiment archives')
        if not p.is_file():continue
        name=p.relative_to(source).as_posix()
        if name in ('.archive-manifest.json','.archive-complete.json'):
            raise ValueError('Reserved archive filenames in source')
        if (p.name in ('.env','baidu.local.json','credentials') or
                p.suffix.lower() in ('.pem','.key') or p.name.startswith('.env.')):
            raise ValueError('Possible credential file in source: '+name)
        files.append({'path':name,'bytes':p.stat().st_size,'sha256':digest(p)})
    if not files:raise ValueError('Source directory has no files')
    return files


def archive(client,source,remote,files,receipt_path=None):
    source=Path(source).resolve()
    manifest={'schema_version':1,'provider':'Baidu Netdisk','remote_directory':remote,
              'verification':'full download SHA-256 and byte count','files':files}
    results=[]
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        pending=[pool.submit(client.upload,source/x['path'],remote+'/'+x['path'],x['sha256']) for x in files]
        for future in concurrent.futures.as_completed(pending):
            row=future.result();results.append(row)
            print('Verified',len(results),'/',len(files),row['path'],flush=True)
    with tempfile.TemporaryDirectory(prefix='baidu-archive-') as temp:
        p=Path(temp)/'manifest.json';p.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        manifest_result=client.upload(p,remote+'/.archive-manifest.json')
        existing=client.metadata(remote+'/.archive-complete.json')
        if existing:
            q=Path(temp)/'old-complete.json';client.download_hash(existing['fs_id'],q)
            old=json.loads(q.read_text(encoding='utf-8'))
            if old.get('manifest_sha256')!=manifest_result['sha256']:
                raise ValueError('Existing completion marker belongs to different manifest')
            complete=old
        else:
            complete={'schema_version':1,'provider':'Baidu Netdisk','remote_directory':remote,
                      'manifest_sha256':manifest_result['sha256'],'payload_objects':len(files),
                      'payload_bytes':sum(x['bytes'] for x in files),'all_sha256_verified':True,
                      'completed_at_china':datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(),
                      'source_files_deleted':False}
            q=Path(temp)/'complete.json';q.write_text(json.dumps(complete,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            client.upload(q,remote+'/.archive-complete.json')
    receipt={**complete,'files':results}
    if receipt_path:
        receipt_path=Path(receipt_path).expanduser();receipt_path.parent.mkdir(parents=True,exist_ok=True)
        receipt_path.write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return receipt


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',type=Path,default=Path.home()/'.config/limo-storage/baidu.local.json')
    sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('info')
    listing=sub.add_parser('list');listing.add_argument('--remote-dir')
    for action in ('plan','upload-tree'):
        cmd=sub.add_parser(action);cmd.add_argument('--source',required=True,type=Path)
        cmd.add_argument('--remote-dir',required=True)
        if action=='upload-tree':cmd.add_argument('--receipt',type=Path)
    args=p.parse_args(argv)
    try:
        cfg=json.loads(args.config.expanduser().read_text(encoding='utf-8-sig'))
        root='/'+cfg.get('remote_root','LIMO实验数据').strip('/')
        if args.command in ('plan','upload-tree'):
            remote=validate_remote(root,args.remote_dir)
            files=inventory(args.source)
            if args.command=='plan':
                print(json.dumps({'remote_directory':remote,'objects':len(files),'bytes':sum(x['bytes'] for x in files),
                                  'files':files,'uploaded':False},ensure_ascii=False,indent=2))
                return 0
        from baidu_archive import BaiduArchive
        client=BaiduArchive(args.config.expanduser())
        if args.command=='info':
            user=client.api('uinfo',endpoint='nas')
            print(json.dumps({'authorized':True,'vip_type':user.get('vip_type'),'remote_root':root,
                              'token_saved_locally':True,'credentials_hidden':True},ensure_ascii=False,indent=2))
        elif args.command=='list':
            remote=args.remote_dir or root
            if remote!=root:remote=validate_remote(root,remote)
            print(json.dumps([{'path':r['path'],'isdir':r['isdir'],'bytes':r.get('size')}
                              for r in client.list_dir(remote)],ensure_ascii=False,indent=2))
        else:
            result=archive(client,args.source,remote,files,args.receipt)
            print(json.dumps({k:v for k,v in result.items() if k!='files'},ensure_ascii=False,indent=2))
        return 0
    except Exception as exc:
        # requests exceptions may embed credential query strings: never print them verbatim.
        if type(exc).__module__.startswith('requests'):
            print('Network request failed; credentials hidden',file=sys.stderr)
        else:print(type(exc).__name__+': '+str(exc),file=sys.stderr)
        return 1


if __name__=='__main__':
    for stream in (sys.stdout,sys.stderr):
        if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8')
    sys.exit(main())

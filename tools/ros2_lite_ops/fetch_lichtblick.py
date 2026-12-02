#!/usr/bin/env python3
"""Fetch and verify a pinned upstream web build. Python 3.8+, no ROS/npm needed."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.request


LOCK = Path(__file__).with_name('third_party.lock.json')


def digest(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def download(opener, url, target, size, sha256, attempts=8):
    """Resume interrupted bodies only when a validated Range response is returned."""
    target = Path(target)
    if target.exists():
        if target.stat().st_size == size and digest(target) == sha256:
            return
        raise ValueError('Existing file failed verification; preserve for inspection: ' + str(target))
    partial = target.with_name(target.name + '.part')
    for attempt in range(attempts):
        offset = partial.stat().st_size if partial.exists() else 0
        if offset == size:
            break
        if offset > size:
            raise ValueError('Partial file exceeds expected size')
        headers = {'User-Agent': 'ros2-lite-ops-pinned-fetch', 'Cache-Control': 'no-cache'}
        if offset:
            headers['Range'] = 'bytes={}-'.format(offset)
        try:
            with opener.open(urllib.request.Request(url, headers=headers), timeout=30) as response:
                if offset:
                    expected = 'bytes {}-{}/{}'.format(offset, size - 1, size)
                    if response.status != 206 or response.headers.get('Content-Range') != expected:
                        raise ValueError('Server did not honor the requested resume range')
                elif response.status != 200:
                    raise ValueError('Unexpected download status: ' + str(response.status))
                with partial.open('ab' if offset else 'wb') as output:
                    while True:
                        chunk = response.read(512 * 1024)
                        if not chunk:
                            break
                        if output.tell() + len(chunk) > size:
                            raise ValueError('Downloaded body exceeds pinned size')
                        output.write(chunk)
        except (OSError, urllib.error.URLError) as error:
            if attempt == attempts - 1:
                raise RuntimeError('Download interrupted; partial file retained') from error
    if not partial.exists() or partial.stat().st_size != size or digest(partial) != sha256:
        raise ValueError('Download size/SHA-256 mismatch; partial file retained, not extracted')
    partial.replace(target)


def extract_verified(archive, destination):
    """Do not trust archive paths, links, device entries, duplicate names or sizes."""
    destination = Path(destination).resolve()
    if destination.exists():
        raise FileExistsError(str(destination))
    with tarfile.open(archive, 'r:gz') as source:
        members = source.getmembers()
        total = 0
        names = set()
        for member in members:
            if member.name == '.' and member.isdir():
                continue
            if '\\' in member.name or ':' in member.name:
                raise ValueError('Invalid archive path')
            path = (destination / member.name).resolve()
            if destination not in path.parents or path in names:
                raise ValueError('Unsafe or duplicate archive path')
            names.add(path)
            if not member.isfile() and not member.isdir():
                raise ValueError('Only regular files/directories are accepted')
            total += member.size
        if total > 1024 ** 3 or len(members) > 10000:
            raise ValueError('Archive outside expected web build size')
        destination.mkdir()
        for member in members:
            if member.name == '.' and member.isdir():
                continue
            path = destination / member.name
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as content, path.open('xb') as output:
                    shutil.copyfileobj(content, output)
    if not (destination / 'index.html').is_file():
        raise ValueError('Web build has no root index.html')


def install(cache, opener):
    lock = json.loads(LOCK.read_text(encoding='utf-8'))['lichtblick']
    cache = Path(cache).expanduser().resolve()
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / ('lichtblick-' + lock['version'] + '-web.tar.gz')
    download(opener, lock['archive_url'], archive, lock['archive_bytes'], lock['archive_sha256'])
    destination = cache / ('lichtblick-' + lock['version'])
    if destination.exists():
        manifest = json.loads((destination / 'installation.json').read_text(encoding='utf-8'))
        if manifest['archive_sha256'] != lock['archive_sha256']:
            raise ValueError('Installed build does not match lock')
        for item in manifest['files']:
            path = destination / item['path']
            if destination not in path.resolve().parents or path.is_symlink() or digest(path) != item['sha256']:
                raise ValueError('Installed file changed: ' + item['path'])
        return destination
    # Keep an unsuccessful staging directory as diagnostic evidence, never overwrite an installation.
    staging = Path(tempfile.mkdtemp(prefix='lichtblick-staging-', dir=str(cache)))
    extract_verified(archive, staging / 'web')
    with opener.open(lock['license_url'], timeout=30) as response:
        license_data = response.read(1024 * 1024)
    if hashlib.sha256(license_data).hexdigest() != lock['license_sha256']:
        raise ValueError('License verification failed')
    (staging / 'LICENSE').write_bytes(license_data)
    files = [{'path': path.relative_to(staging).as_posix(), 'sha256': digest(path),
              'bytes': path.stat().st_size}
             for path in sorted(staging.rglob('*')) if path.is_file()]
    manifest = dict(lock, files=files)
    (staging / 'installation.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    staging.rename(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', required=True, type=Path, help='External cache, not the Git checkout')
    parser.add_argument('--proxy', help='Optional HTTP proxy for this download process only')
    args = parser.parse_args()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(
        {'http': args.proxy, 'https': args.proxy})) if args.proxy else urllib.request.build_opener()
    path = install(args.cache, opener)
    print(json.dumps({'installation': str(path), 'web_root': str(path / 'web')}, ensure_ascii=False))


if __name__ == '__main__':
    main()

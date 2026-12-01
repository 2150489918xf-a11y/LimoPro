"""Session ownership, rosbag2 subprocesses and bounded, non-destructive shutdown."""

from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid

import yaml

from .artifacts import environment, export_schemas, resolve_message, write_json, write_manifest
from .validation import inspect_bag, validate_session


def timestamp():
    return datetime.now().astimezone().isoformat(timespec='milliseconds')


def write_yaml(path, value):
    path = Path(path)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False), encoding='utf-8')
    tmp.replace(path)


def load_config(path):
    cfg = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    if not isinstance(cfg, dict):
        raise ValueError('配置必须是 YAML 字典')
    for key in ['min_free_gib', 'stop_timeout_sec']:
        if not math.isfinite(float(cfg[key])) or float(cfg[key]) <= 0:
            raise ValueError(key + ' 必须为正数')
    if int(cfg['max_bag_size_bytes']) < 1048576:
        raise ValueError('bag 分卷必须至少为 1 MiB')
    if not cfg['topics'] or any(not isinstance(t, str) or not t.startswith('/')
                                for t in cfg['topics']):
        raise ValueError('topics 必须包含绝对话题名称')
    camera = cfg['camera']
    if not 0 < float(camera['fps']) <= 30 or not 1 <= int(camera['jpeg_quality']) <= 100:
        raise ValueError('相机帧率应为 0–30，JPEG 质量为 1–100')
    if not camera['output'].startswith('/') or camera['input'] == camera['output']:
        raise ValueError('相机输出必须是独立的绝对话题名称')
    return cfg


class SessionStore:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.pending = self.root / 'pending'
        self.saved = self.root / 'saved'
        for path in [self.pending, self.saved]:
            if path.is_symlink():
                raise ValueError('记录目录不能是符号链接: ' + str(path))
            path.mkdir(parents=True, exist_ok=True)

    def begin(self, label):
        label = re.sub(r'[^\w.-]+', '_', label.strip())[:60].strip('._') or 'test'
        identity = uuid.uuid4().hex
        name = datetime.now().strftime('%Y-%m-%d_%H-%M-%S') + '_' + label + '_' + identity[:8]
        path = self.pending / name
        path.mkdir()
        for child in ['logs', 'config']:
            (path / child).mkdir()
        meta = {'schema_version': 1, 'session_id': identity, 'label': label,
                'started_at': timestamp(), 'state': 'recording', 'warnings': []}
        write_yaml(path / 'session.yaml', meta)
        return path, meta

    def check_owned(self, path, identity):
        path = Path(path)
        if path.is_symlink() or path.parent != self.pending or path.resolve().parent != self.pending:
            raise ValueError('拒绝处理本次 pending 目录以外的路径')
        meta = yaml.safe_load((path / 'session.yaml').read_text(encoding='utf-8'))
        if meta.get('session_id') != identity:
            raise ValueError('会话身份不符，目录保持不变')

    def save(self, path, meta):
        self.check_owned(path, meta['session_id'])
        write_yaml(path / 'session.yaml', meta)
        destination = self.saved / path.name
        if destination.exists():
            raise FileExistsError(str(destination))
        path.rename(destination)
        return destination

    def discard(self, path, identity):
        self.check_owned(path, identity)
        # rmtree does not follow directory symlinks. Only this owned session is removed.
        shutil.rmtree(path)


class RecordingLock:
    """One operator per output directory; kernel releases the lock on a crash."""
    def __init__(self, root):
        import fcntl  # Vehicle runs Linux; keep data handling importable on Windows.
        self.stream = (root / '.recorder.lock').open('a+')
        try:
            fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.stream.close()
            raise RuntimeError('这个记录目录已有采集程序运行')
        self.stream.seek(0)
        self.stream.truncate()
        self.stream.write(str(os.getpid()))
        self.stream.flush()

    def close(self):
        self.stream.close()


class Child:
    def __init__(self, args, log_path, env=None):
        self.log = Path(log_path).open('ab')
        try:
            if sys.platform.startswith('linux'):
                args = [sys.executable, '-m', 'limo_recording.child', str(os.getpid())] + args
            self.process = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT,
                env=env, start_new_session=True)
        except BaseException:
            self.log.close()
            raise

    def stop(self, timeout):
        clean = True
        requested = False
        try:
            if self.process.poll() is None:
                requested = True
                os.killpg(self.process.pid, signal.SIGINT)
                try:
                    self.process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    clean = False
                    os.killpg(self.process.pid, signal.SIGTERM)
                    try:
                        self.process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(self.process.pid, signal.SIGKILL)
                        self.process.wait(timeout=3)
        finally:
            self.log.close()
        # Foxy ros2cli converts KeyboardInterrupt to a positive SIGINT (2).
        # Accept it only after our own stop request, not for startup failures.
        return clean and (self.process.returncode in (0, -signal.SIGINT) or
                          requested and self.process.returncode == signal.SIGINT)


class Recorder:
    def __init__(self, config, config_path, qos_path, observer):
        self.cfg = config
        self.config_path = Path(config_path)
        self.qos_path = Path(qos_path)
        self.observer = observer
        self.store = SessionStore(config['output_root'])
        self.lock = RecordingLock(self.store.root)
        self.path = None
        self.meta = None
        self.bag = None
        self.resources = None
        self.started = 0
        self.last_disk_check = 0
        self.last_result = None

    @property
    def active(self):
        return self.path is not None

    def start(self, label='test'):
        if self.active:
            raise RuntimeError('已经在录制，请先保存或丢弃本次')
        if shutil.disk_usage(self.store.root).free < self.cfg['min_free_gib'] * 1024 ** 3:
            raise RuntimeError('剩余磁盘不足，未开始录制')
        self.path, self.meta = self.store.begin(label)
        self.started = time.monotonic()
        self.meta['ros_environment'] = {k: os.environ.get(k, '') for k in
                                       ['ROS_DOMAIN_ID', 'RMW_IMPLEMENTATION', 'ROS_DISTRO']}
        self.meta['profile'] = self.cfg.get('profile', 'legacy')
        self.meta['environment'] = environment()
        self.meta['topics'] = list(self.cfg['topics'])
        if self.cfg['camera']['enabled']:
            self.meta['topics'].append(self.cfg['camera']['output'])
        try:
            inputs = self.observer.discover_inputs()
            self.meta['observation_inputs'] = inputs['sources']
            self.meta['input_warnings'] = inputs['warnings']
            self.meta['topics'] = list(dict.fromkeys(self.meta['topics'] + inputs['topics']))
            shutil.copy2(self.config_path, self.path / 'config/source-topics.yaml')
            effective = dict(self.cfg, topics=self.meta['topics'])
            write_yaml(self.path / 'config/topics.yaml', effective)
            qos = yaml.safe_load(self.qos_path.read_text(encoding='utf-8'))
            # Custom camera topic names must retain sensor QoS, too.
            qos[self.cfg['camera']['output']] = {
                'reliability': 'best_effort', 'durability': 'volatile',
                'history': 'keep_last', 'depth': 5}
            write_yaml(self.path / 'config/qos.yaml', qos)
            self.observer.begin(self.path, self.cfg['camera'])
            env = dict(os.environ, ROS_LOG_DIR=str(self.path / 'logs/recorder'))
            args = ['ros2', 'bag', 'record', '-o', str(self.path / 'bag'),
                    '--max-bag-size', str(self.cfg['max_bag_size_bytes']),
                    '--qos-profile-overrides-path', str(self.path / 'config/qos.yaml')]
            # Explicit hidden action topics are included; never subscribe to every topic.
            args += ['--include-hidden-topics'] + list(dict.fromkeys(self.meta['topics']))
            self.bag = Child(args, self.path / 'logs/rosbag.log', env)
            if shutil.which('tegrastats'):
                self.resources = Child([sys.executable, '-u', '-m', 'limo_recording.resources',
                                        '--raw', str(self.path / 'logs/tegrastats.log')],
                                       self.path / 'logs/tegrastats.jsonl')
            else:
                self.meta['warnings'].append('tegrastats 不可用，未记录硬件资源状态')
            self.meta['snapshot_start'] = self.observer.snapshot(
                self.path / 'config/start', self.cfg['snapshot_nodes'])
            self.meta['bag_pid'] = self.bag.process.pid
            self.meta['camera'] = dict(self.cfg['camera'])
            write_yaml(self.path / 'session.yaml', self.meta)
            deadline = time.monotonic() + 10
            while not list((self.path / 'bag').glob('*.db3')):
                if self.bag.process.poll() is not None:
                    raise RuntimeError('rosbag2 启动失败，请检查 logs/rosbag.log')
                if time.monotonic() > deadline:
                    raise RuntimeError('rosbag2 未能在 10 秒内创建数据库')
                time.sleep(.1)
        except BaseException:
            # Keep diagnostics rather than silently deleting failed starts.
            self.finish(reason='start_failed')
            raise

    def mark(self, note):
        if not self.active:
            raise RuntimeError('当前没有录制')
        with (self.path / 'events.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'time': timestamp(), 'elapsed_sec': round(
                time.monotonic() - self.started, 3), 'note': note}, ensure_ascii=False) + '\n')

    def tick(self):
        if not self.active:
            return None
        if self.bag and self.bag.process.poll() is not None:
            return self.finish(reason='recorder_exited')
        now = time.monotonic()
        if now - self.last_disk_check > 2:
            self.last_disk_check = now
            if shutil.disk_usage(self.store.root).free < self.cfg['min_free_gib'] * 1024 ** 3:
                return self.finish(reason='low_disk')
        return None

    def status(self):
        result = {'recording': self.active, 'free_gib': round(
            shutil.disk_usage(self.store.root).free / 1024 ** 3, 2)}
        if self.active:
            result.update(directory=str(self.path), elapsed_sec=int(time.monotonic()-self.started),
                          bytes=sum(p.stat().st_size for p in self.path.rglob('*') if p.is_file()),
                          inputs=self.observer.health())
        return result

    def finish(self, discard=False, reason='operator_save'):
        if not self.active:
            raise RuntimeError('当前没有录制')
        path, meta = self.path, self.meta
        try:
            meta['stop_requested_at'] = timestamp()
            meta['stop_reason'] = reason
            if reason not in ['operator_save', 'operator_discard', 'duration']:
                meta['warnings'].append('采集结束原因: ' + reason)
            self.observer.stop_camera()
            bag_clean = self.bag.stop(self.cfg['stop_timeout_sec']) if self.bag else False
            meta['bag_return_code'] = self.bag.process.returncode if self.bag else None
            self.bag = None
            if self.resources:
                self.resources.stop(3)
                self.resources = None
            meta['health_at_stop'] = self.observer.health()
            if not discard:
                try:
                    meta['snapshot_end'] = self.observer.snapshot(
                        path / 'config/end', self.cfg['snapshot_nodes'])
                except Exception as exc:
                    meta['warnings'].append('结束快照失败: ' + str(exc))
            self.observer.end()
            if discard:
                self.store.discard(path, meta['session_id'])
                result = {'discarded': True, 'directory': None}
            else:
                report = inspect_bag(path / 'bag')
                meta['bag_check'] = report
                meta['clean_shutdown'] = bag_clean
                meta['ended_at'] = timestamp()
                meta['duration_sec'] = round(time.monotonic() - self.started, 3)
                meta['state'] = 'saved' if bag_clean and report['valid'] else 'incomplete'
                try:
                    schemas = export_schemas(report['topic_types'].values(), resolve_message)
                    write_json(path / 'config/ros2-schemas.json', schemas)
                except Exception as exc:
                    meta['warnings'].append('消息定义导出失败: ' + str(exc))
                # Persist final context before read-only validation; state still
                # describes file closure, validation_status describes data usability.
                write_yaml(path / 'session.yaml', meta)
                try:
                    effective = dict(self.cfg, topics=meta['topics'])
                    validation = validate_session(path, effective, structural=report)
                    write_json(path / 'validation.json', validation)
                    meta['validation_status'] = validation['status']
                    meta['validation_file'] = 'validation.json'
                    meta['warnings'] += [item['code'] + (': ' + item['topic'] if item['topic'] else '')
                                         for item in validation['findings']]
                except Exception as exc:
                    meta['validation_status'] = 'error'
                    meta['warnings'].append('数据检查未完成: ' + str(exc))
                destination = self.store.save(path, meta)
                manifest_error = None
                try:
                    write_manifest(destination)
                except Exception as exc:
                    manifest_error = str(exc)
                result = {'discarded': False, 'directory': str(destination),
                          'state': meta['state'], 'warnings': meta['warnings'],
                          'message_counts': report['message_counts'],
                          'validation_status': meta['validation_status'],
                          'manifest': 'manifest.json' if manifest_error is None else None,
                          'manifest_error': manifest_error}
            self.last_result = result
            return result
        except BaseException as exc:
            # Never delete a failed session or lose the location of its diagnostics.
            for child in [self.bag, self.resources]:
                if child:
                    try:
                        child.stop(3)
                    except Exception:
                        pass
            self.bag = self.resources = None
            self.observer.end()
            meta['state'] = 'incomplete'
            meta['finalize_error'] = str(exc)
            write_yaml(path / 'session.yaml', meta)
            raise
        finally:
            self.path = None
            self.meta = None

    def close(self):
        try:
            if self.active:
                self.finish(reason='operator_exit')
        finally:
            self.lock.close()


def copy_map(yaml_path, destination):
    """Preserve the actual image plus a relocatable YAML and hashes."""
    source = Path(yaml_path).expanduser().resolve()
    cfg = yaml.safe_load(source.read_text(encoding='utf-8'))
    image = Path(cfg['image'])
    if not image.is_absolute():
        image = source.parent / image
    image = image.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / ('map' + image.suffix)
    shutil.copy2(image, target)
    shutil.copy2(source, destination / 'original.yaml')
    cfg['image'] = target.name
    write_yaml(destination / 'map.yaml', cfg)
    return {'source': str(source), 'image_source': str(image), 'sha256': {
        'yaml': hashlib.sha256(source.read_bytes()).hexdigest(),
        'image': hashlib.sha256(image.read_bytes()).hexdigest()}}

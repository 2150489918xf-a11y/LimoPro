"""Terminal menu; recording is deliberately independent of Nav2 lifecycle."""

import argparse
import codecs
from collections import deque
from contextlib import nullcontext
import json
import os
from pathlib import Path
import select
import signal
import sys
import time

from .recorder import Recorder, load_config
from .shutdown import ShutdownWatchdog


MENU = '''
LIMO 实验记录（不控制小车运动）
  1 [备注名]  开始录制
  2           结束并保存
  3           丢弃本次录制（需输入 discard 确认）
  4           查看录制状态
  5 [说明]    标记事件
  6           查看未收尾的 pending 目录
  0           退出；正在录制时会先保存
'''


class TerminalLines:
    """Read all available lines without TextIO buffering hiding queued commands."""
    def __init__(self, stream):
        self.fd = stream.fileno()
        self.decoder = codecs.getincrementaldecoder(stream.encoding or 'utf-8')()
        self.buffer = ''
        self.lines = deque()
        self.eof = False

    def read(self, timeout):
        if self.lines:
            return self.lines.popleft()
        if self.eof:
            raise EOFError
        ready, _, _ = select.select([self.fd], [], [], timeout)
        if not ready:
            return None
        chunk = os.read(self.fd, 4096)
        self.buffer += self.decoder.decode(chunk, final=not chunk)
        parts = self.buffer.split('\n')
        self.lines.extend(parts[:-1])
        self.buffer = parts[-1]
        if not chunk:
            self.eof = True
            if self.buffer:
                self.lines.append(self.buffer)
                self.buffer = ''
        if self.lines:
            return self.lines.popleft()
        if self.eof:
            raise EOFError
        return None


def show_result(result):
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


def main():
    from ament_index_python.packages import get_package_share_directory
    import rclpy
    from .ros_support import Observer
    share = Path(get_package_share_directory('limo_recording'))
    parser = argparse.ArgumentParser(description='独立控制导航实验的录制、保存与丢弃')
    parser.add_argument('--config', default=str(share / 'config/topics.yaml'))
    parser.add_argument('--qos', default=str(share / 'config/qos.yaml'))
    parser.add_argument('--output-root')
    parser.add_argument('--no-camera', action='store_true')
    parser.add_argument('--duration', type=float, help='非交互录制指定秒数后自动保存')
    parser.add_argument('--label', default='test')
    parser.add_argument('--discard', action='store_true', help='配合 --duration，结束后丢弃')
    args = parser.parse_args()
    if args.duration is not None and (not 0 < args.duration < 86400):
        parser.error('--duration 必须大于 0 且小于 86400 秒')
    if args.discard and args.duration is None:
        parser.error('--discard 仅用于 --duration 模式')
    cfg = load_config(args.config)
    if args.output_root:
        cfg['output_root'] = args.output_root
    if args.no_camera:
        cfg['camera']['enabled'] = False
    rclpy.init(args=[])
    stopping = False

    def request_exit(signum, frame):
        nonlocal stopping
        stopping = True

    # Keep rclpy alive during final snapshots and orderly bag shutdown.
    signal.signal(signal.SIGINT, request_exit)
    signal.signal(signal.SIGTERM, request_exit)
    observer = Observer(cfg['required_topics'])
    recorder = None
    exit_code = 0
    try:
        recorder = Recorder(cfg, args.config, args.qos, observer)
        leftovers = list(recorder.store.pending.iterdir())
        if leftovers:
            print('发现上次未收尾的临时记录，保持不动；输入 6 查看。', flush=True)
        if args.duration is not None:
            recorder.start(args.label)
            print('录制已启动', flush=True)
            deadline = time.monotonic() + args.duration
            while not stopping and recorder.active and time.monotonic() < deadline:
                result = recorder.tick()
                if result:
                    show_result(result)
                    exit_code = 1
                time.sleep(.2)
            if recorder.active:
                result = recorder.finish(discard=args.discard and not stopping,
                                         reason='signal' if stopping else 'duration')
                show_result(result)
                exit_code = int(result.get('state', 'saved') != 'saved' or
                                result.get('validation_status') in ['fail', 'error'])
        else:
            print(MENU, flush=True)
            print('命令 > ', end='', flush=True)
            awaiting_discard = False
            last_notice = time.monotonic()
            terminal = TerminalLines(sys.stdin)
            while not stopping:
                result = recorder.tick()
                if result:
                    print('\n录制异常，已停止并保留数据：', flush=True)
                    show_result(result)
                    awaiting_discard = False
                if recorder.active and time.monotonic() - last_notice > 15:
                    status = recorder.status()
                    print('\n录制中 {} 秒，{:.1f} MiB，磁盘剩余 {:.1f} GiB；输入 4 查看接收状态。'.format(
                        status['elapsed_sec'], status['bytes']/1024**2, status['free_gib']), flush=True)
                    last_notice = time.monotonic()
                try:
                    line = terminal.read(.3)
                except EOFError:
                    break
                if line is None:
                    continue
                line = line.strip()
                try:
                    if awaiting_discard:
                        awaiting_discard = False
                        if line == 'discard':
                            show_result(recorder.finish(discard=True, reason='operator_discard'))
                        else:
                            print('已取消丢弃，继续录制。')
                    else:
                        parts = line.split(maxsplit=1)
                        command = parts[0] if parts else ''
                        text = parts[1] if len(parts) > 1 else ''
                        if command == '1':
                            print('正在启动采集并保存参数快照…', flush=True)
                            recorder.start(text or args.label)
                            print('录制已启动。相机和关键话题接收情况请用 4 检查。')
                        elif command == '2':
                            print('正在结束并检查数据，请稍候…', flush=True)
                            show_result(recorder.finish())
                        elif command == '3':
                            if not recorder.active:
                                raise RuntimeError('当前没有录制')
                            awaiting_discard = True
                            print('只删除本次临时记录。输入 discard 确认；其他输入取消。')
                        elif command == '4':
                            show_result(recorder.status())
                        elif command == '5':
                            recorder.mark(text or '事件标记')
                            print('已标记')
                        elif command == '6':
                            show_result([str(p) for p in recorder.store.pending.iterdir()])
                        elif command == '0':
                            break
                        else:
                            print(MENU)
                except Exception as exc:
                    print('操作失败：' + str(exc), flush=True)
                print('命令 > ', end='', flush=True)
    except Exception as exc:
        print('采集错误：' + str(exc), file=sys.stderr, flush=True)
        exit_code = 1
    finally:
        files_closed = False
        try:
            if recorder:
                try:
                    if recorder.active:
                        print('\n正在保存当前记录后退出…', flush=True)
                        show_result(recorder.finish(reason='operator_exit'))
                finally:
                    recorder.close()
            files_closed = True
        finally:
            # Never impose the DDS deadline on bag finalization or snapshots.
            # A helper process can still terminate us if native teardown holds
            # the GIL, unlike a Python timer or another SIGINT handler.
            if files_closed:
                print('录制已停止，正在释放 ROS/DDS 资源（最多 10 秒）…', flush=True)
            with ShutdownWatchdog() if files_closed else nullcontext():
                observer.close()
                if rclpy.ok():
                    rclpy.shutdown()
    return exit_code

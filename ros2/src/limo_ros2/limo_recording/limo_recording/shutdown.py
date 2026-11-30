"""Bound native DDS teardown only after the recorder has closed its files."""

import os
import select
import signal
import subprocess
import sys


class ShutdownWatchdog:
    """Use a separate process: a blocked C extension may hold Python's GIL."""

    def __init__(self, timeout_sec=10):
        if timeout_sec <= 0:
            raise ValueError('shutdown timeout must be positive')
        self.process = subprocess.Popen(
            [sys.executable, '-m', 'limo_recording.shutdown',
             str(os.getpid()), str(timeout_sec)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            start_new_session=True)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        # EOF cancels the helper, including when the parent exits unexpectedly.
        self.process.stdin.close()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=3)


def watch_parent(parent_pid, timeout_sec):
    ready, _, _ = select.select([sys.stdin.buffer], [], [], timeout_sec)
    if ready or os.getppid() != parent_pid:
        return
    message = ('\nROS/DDS 资源清理超过 {} 秒，终止当前录制菜单进程。'
               '录制文件已完成收尾；不停止导航或底盘。\n').format(timeout_sec)
    try:
        os.write(2, message.encode('utf-8'))
    except OSError:
        pass  # A closed terminal must not disable the timeout.
    try:
        # Never signal a process group: Nav2 and the terminal are independent.
        os.kill(parent_pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


if __name__ == '__main__':
    watch_parent(int(sys.argv[1]), float(sys.argv[2]))

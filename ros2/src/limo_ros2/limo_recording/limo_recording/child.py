"""Set Linux parent-death handling before exec, without unsafe preexec_fn."""

import ctypes
import os
import signal
import sys


def main():
    parent = int(sys.argv[1])
    if ctypes.CDLL(None).prctl(1, signal.SIGINT, 0, 0, 0) != 0:
        raise OSError('Could not set parent-death signal')
    if os.getppid() != parent:
        return 1
    os.execvp(sys.argv[2], sys.argv[2:])


if __name__ == '__main__':
    sys.exit(main())

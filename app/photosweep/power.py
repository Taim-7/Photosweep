"""Windows power requests for a single unattended scan."""
import os
from pathlib import Path
import subprocess
import sys


def supported():
    return sys.platform == 'win32'


def keep_awake(active):
    if not supported():
        return False
    from ctypes import WinDLL, c_uint32
    request = WinDLL('kernel32', use_last_error=True).SetThreadExecutionState
    request.argtypes = [c_uint32]
    request.restype = c_uint32
    continuous, system_required = 0x80000000, 0x00000001
    return bool(request(continuous | system_required if active else continuous))


def shutdown():
    if not supported():
        raise OSError('Shutdown after scanning is available on Windows.')
    executable = Path(os.environ.get('SystemRoot', r'C:\Windows'))/'System32'/'shutdown.exe'
    result = subprocess.run([str(executable), '/s', '/t', '0'],
                            capture_output=True, text=True, errors='replace', timeout=8,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise OSError((result.stderr or result.stdout).strip() or 'Windows declined the shutdown request.')

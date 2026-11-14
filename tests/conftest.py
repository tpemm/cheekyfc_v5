"""Opt-in process-wide safety boundary for offline refresh regression suites.

Set FANTRAX_OFFLINE_TESTS=1. Audit hooks also cover default-bound subprocess
functions that an ordinary monkeypatch can miss. No production writes or child
process/network escapes are permitted in this mode.
"""
import os
from pathlib import Path
import sys


if os.environ.get('FANTRAX_OFFLINE_TESTS')=='1':
    _root=Path(__file__).resolve().parents[1]
    _protected=(_root/'data',_root/'.git')

    def _production(path):
        if not isinstance(path,(str,bytes,os.PathLike)):
            return False
        resolved=Path(os.fsdecode(path)).resolve()
        return any(resolved==base or resolved.is_relative_to(base) for base in _protected)

    def _offline_audit(event,args):
        if event in {'subprocess.Popen','os.system','socket.connect','socket.connect_ex','socket.getaddrinfo','socket.bind'}:
            raise RuntimeError(f'Offline test boundary: {event} forbidden')
        if event=='open':
            path,mode,flags=args
            write=bool(flags & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND))
            if write and _production(path):
                raise RuntimeError('Offline test boundary: production write forbidden')
        if event in {'os.remove','os.rmdir','os.mkdir','os.utime','os.chmod','os.truncate'} and args and _production(args[0]):
            raise RuntimeError('Offline test boundary: production mutation forbidden')
        if event in {'os.rename','os.link','os.symlink'} and any(_production(p) for p in args[:2]):
            raise RuntimeError('Offline test boundary: production mutation forbidden')

    sys.addaudithook(_offline_audit)

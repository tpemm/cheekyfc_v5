"""Validated request boundary for the existing soccerdata Understat reader."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlparse


class ProviderUnavailable(RuntimeError):
    def __init__(self, reason, url):
        super().__init__(reason)
        self.reason, self.url = reason, url

    def result(self):
        return {'status': 'PROVIDER_UNAVAILABLE', 'reason': self.reason, 'endpoint': self.url}


def validate_response(payload, url):
    if not payload.strip():
        raise ProviderUnavailable('Empty response', url)
    if payload.lstrip().startswith(b'<'):
        reason = 'HTML maintenance response' if b'we will come back soon' in payload.lower() else 'HTML response'
        raise ProviderUnavailable(reason, url)
    try:
        value = json.loads(payload)
    except (ValueError, UnicodeError):
        raise ProviderUnavailable('Malformed JSON', url) from None
    path = urlparse(url).path
    valid = isinstance(value, dict)
    if valid and path == '/getStatData':
        valid = isinstance(value.get('stat'), list) and bool(value['stat']) and all(
            isinstance(r, dict) and {'league_id', 'league', 'year', 'month'} <= r.keys() for r in value['stat'])
    elif valid and path.startswith('/getLeagueData/'):
        valid = (isinstance(value.get('dates'), list) and bool(value['dates'])
                 and isinstance(value.get('players'), list) and isinstance(value.get('teams'), dict)
                 and all(isinstance(r, dict) and {'id', 'h', 'a', 'datetime', 'isResult'} <= r.keys()
                         and isinstance(r['h'], dict) and isinstance(r['a'], dict)
                         and {'id', 'title'} <= r['h'].keys() and {'id', 'title'} <= r['a'].keys()
                         for r in value['dates']))
    elif valid and path.startswith('/getMatchData/'):
        valid = (isinstance(value.get('rosters'), dict) and isinstance(value.get('shots'), dict)
                 and isinstance(value.get('tmpl'), dict)
                 and all(isinstance(value['rosters'].get(s), dict) and bool(value['rosters'][s])
                         and all(isinstance(p, dict) and 'team_id' in p for p in value['rosters'][s].values())
                         and isinstance(value['shots'].get(s), list) for s in ('h', 'a'))
                 and all(isinstance(value['tmpl'].get(s), str) and value['tmpl'][s] for s in ('home', 'away')))
    else:
        valid = False
    if not valid:
        raise ProviderUnavailable('Invalid or unexpected JSON schema', url)
    return value


def atomic_bytes(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


class ValidatedUnderstatRequests:
    """Mixin: preserve soccerdata selection and parsing, replace only API I/O.

    Maintenance/403/schema failures get one attempt. Transport/5xx failures get
    at most two attempts with a two-second backoff. Evidence is content-addressed
    outside the provider cache so repeated outages do not duplicate response bodies.
    """
    response_sleep = staticmethod(time.sleep)

    def _reject(self, payload, url, reason, origin):
        if self.no_store:
            return
        digest = hashlib.sha256(payload).hexdigest()
        base = Path(self.data_dir).parent / 'understat_rejected_responses'
        atomic_bytes(base / (digest + '.body'), payload)
        atomic_bytes(base / (digest + '.json'), json.dumps({
            'endpoint': url, 'reason': reason, 'origin': origin,
            'sha256': digest, 'observed_at': time.time(),
        }, indent=2).encode())

    def _request_api(self, url, filepath=None, no_cache=False):
        path = Path(filepath) if filepath is not None else None
        if path is not None and path.exists():
            cached = path.read_bytes()
            try:
                validate_response(cached, url)
            except ProviderUnavailable as exc:
                # Preserve evidence; never consume invalid cached content. Only a
                # newly validated response may replace it at its original path.
                self._reject(cached, url, exc.reason, 'existing_cache')
            else:
                if not no_cache and not self.no_cache:
                    return io.BytesIO(cached)
        for attempt in range(2):
            try:
                response = self._session.get(url, headers=self.response_headers)
            except Exception as exc:
                if attempt == 0:
                    self.response_sleep(2)
                    continue
                raise ProviderUnavailable('Transport error: ' + type(exc).__name__, url) from exc
            payload = response.content
            status = response.status_code
            if not 200 <= status < 300:
                maintenance = b'we will come back soon' in payload.lower()
                reason = 'HTML maintenance response' if maintenance else f'HTTP {status}'
                self._reject(payload, url, reason, 'http_response')
                if status >= 500 and attempt == 0 and not maintenance:
                    self.response_sleep(2)
                    continue
                raise ProviderUnavailable(reason, url)
            try:
                validate_response(payload, url)
            except ProviderUnavailable as exc:
                self._reject(payload, url, exc.reason, 'http_response')
                raise
            if path is not None and not self.no_store:
                atomic_bytes(path, payload)
            return io.BytesIO(payload)

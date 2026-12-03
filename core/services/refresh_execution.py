"""Offline planning, checkpoints and gates shared by commissioner orchestration.

This module does not acquire provider data or implement model builders.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
import shutil
from contextlib import contextmanager
from pathlib import Path

import pandas as pd

from integrations.whoscored.workflows import atomic_json, atomic_csv
from fantrax.live.weekly_acquisition import period_state, read_period_metadata, valid_cached_period


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        return {}


def relevant_periods(league, raw_root, *, now=None):
    """All missing/unfinished periods, including nonadjacent overlapping weeks.

    Explicitly finalized facts are never automatically overwritten. Current
    periods are polled hourly, ended but unfinalized periods daily.
    """
    now = pd.Timestamp(now or pd.Timestamp.now(tz='UTC'))
    now = now.tz_localize('UTC') if now.tzinfo is None else now.tz_convert('UTC')
    current, completed = period_state(league, now=now)
    relevant = set(completed)
    for item in league.get('scoringPeriods', []):
        start = pd.to_datetime(item.get('startDate'), utc=True, errors='coerce')
        end = pd.to_datetime(item.get('endDate'), utc=True, errors='coerce')
        if pd.notna(start) and pd.notna(end) and start <= now <= end:
            relevant.add(int(item['number']))
    targets = []
    for period in sorted(relevant):
        meta = read_period_metadata(raw_root, period)
        valid = valid_cached_period(raw_root, period)
        checked = pd.to_datetime(meta.get('retrieved_at'), utc=True, errors='coerce')
        hours = 24 if period in completed else 1
        if valid and meta.get('finalized'):
            continue
        if not valid or pd.isna(checked) or now - checked >= pd.Timedelta(hours=hours):
            targets.append(period)
    return {'current': current, 'periods': sorted(relevant), 'targets': targets,
            'completed': completed}


def match_states(manifest, *, now=None):
    """Do not infer confirmed completion solely from kickoff or a stale flag."""
    now = pd.Timestamp(now or pd.Timestamp.now(tz='UTC'))
    now = now.tz_localize('UTC') if now.tzinfo is None else now.tz_convert('UTC')
    counts = dict(scheduled=0, live_or_recent=0, completed_validated=0,
                  awaiting_provider=0, postponed_or_unknown=0)
    for row in manifest.to_dict('records'):
        kickoff = pd.to_datetime(row.get('kickoff'), utc=True, errors='coerce')
        if row.get('cache_status') in {'HISTORICAL_VALIDATED', 'STABLE','PRELIMINARY'} and row.get('quality_status') == 'VALID' and pd.notna(row.get('cache_validated_at')):
            key = 'completed_validated'
        elif pd.isna(kickoff) or row.get('schedule_state') == 'POSTPONED_TBD':
            key = 'postponed_or_unknown'
        elif kickoff > now:
            key = 'scheduled'
        elif now - kickoff < pd.Timedelta(minutes=210):
            key = 'live_or_recent'
        else:
            key = 'awaiting_provider'
        counts[key] += 1
    return counts


def fingerprint(paths):
    """Content-based checkpoint; neither mtimes nor a previous exit code suffice."""
    digest = hashlib.sha256()
    for path in sorted(set(map(Path, paths))):
        digest.update(str(path).encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest() if path.is_file() else b'MISSING')
    return digest.hexdigest()


@contextmanager
def refresh_lock(path):
    """OS releases the exclusive lock even after an interrupted process."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        handle.seek(0)
        if path.stat().st_size == 0:
            handle.write(b'0'); handle.flush()
        handle.seek(0)
        if __import__('os').name == 'nt':
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError('Another smart refresh holds the season lock') from exc
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            handle.seek(0)
            if __import__('os').name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


class ProductCheckpoint:
    """Restore the prior model generation if a dependency or gate fails.

    Acquired raw caches and diagnostic reports are retained. Only generated
    model files and the builders' known identity references are in scope.
    The durable manifest supports recovery on the next run after interruption.
    """
    def __init__(self, root, season):
        self.root = Path(root).resolve()
        self.model = self.root / f'data/models/season_{season}'
        self.references = [self.root / f'data/reference/{name}' for name in
                           (f'player_registry_{season}.csv', f'understat_match_identity_{season}.csv',
                            'whoscored_player_identity.csv', f'manager_observations_{season}.csv')]
        self.folder = self.root / f'.test_artifacts/refresh_recovery/{season}'
        self.manifest = self.folder / 'checkpoint.json'

    def files(self):
        return [p for p in self.model.rglob('*') if p.is_file()] + [p for p in self.references if p.is_file()]

    def begin(self):
        if read_json(self.manifest).get('active'):
            raise RuntimeError('An interrupted model checkpoint must be recovered first')
        names = []
        for path in self.files():
            relative = path.relative_to(self.root)
            backup = self.folder / 'files' / relative
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, backup)
            names.append(str(relative))
        atomic_json({'active': True, 'files': names}, self.manifest)

    def restore(self):
        state = read_json(self.manifest)
        if not state.get('active'):
            return False
        names = set(state['files'])
        for name in names:
            target = (self.root / name).resolve()
            if not (target.is_relative_to(self.model) or target in self.references):
                raise ValueError('Invalid recovery path')
            backup = self.folder / 'files' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(backup, target)
        for target in self.files():
            if str(target.relative_to(self.root)) not in names:
                # Exact generated files only; no recursive deletion or Git operations.
                target.unlink()
        self.commit()
        return True

    def commit(self):
        atomic_json({'active': False}, self.manifest)


class StageRunner:
    """Bounded subprocesses, logs, and durable progress after every stage."""
    def __init__(self, root, report_path, report, *, execute=None, sleep=time.sleep):
        self.root, self.report_path, self.report = Path(root), Path(report_path), report
        self.execute, self.sleep = execute or subprocess.run, sleep

    def run(self, name, command, *, retry=False, timeout=1800):
        log = self.root / '.test_artifacts/refresh_logs' / f'{name}.log'
        log.parent.mkdir(parents=True, exist_ok=True)
        stage = {'stage': name, 'status': 'RUNNING', 'log': str(log)}
        self.report['stages'].append(stage)
        atomic_json(self.report, self.report_path)
        for attempt in range(2 if retry else 1):
            try:
                with log.open('a', encoding='utf-8') as handle:
                    result = self.execute(command, cwd=self.root, stdin=subprocess.DEVNULL,
                                          stdout=handle, stderr=subprocess.STDOUT,
                                          check=False, timeout=timeout)
                code = result.returncode
            except subprocess.TimeoutExpired:
                code = 124
            except OSError as exc:
                code = 127
                stage['error'] = type(exc).__name__
            if not code or not retry or attempt:
                break
            self.sleep(2)
        stage.update(returncode=code, status='PASS' if code == 0 else 'FAIL', attempts=attempt + 1)
        atomic_json(self.report, self.report_path)
        return code == 0


def quality_checks(root, season, periods, manager_count=12, *, club_expected_alternate=False):
    """Read produced gate artifacts; a builder returning zero is insufficient."""
    root = Path(root)
    quality = root / f'data/quality/season_{season}'
    model = root / f'data/models/season_{season}'
    failures = []
    raw=root/f'data/raw/fantrax/{season}'
    for period in periods:
        if not valid_cached_period(raw,period):
            failures.append(f'Fantrax period {period}: missing or invalid source checksum/manager coverage')
    manifest_path=root/f'data/reference/whoscored_season_manifest_{season}.csv'
    lineup_path=model/f'advanced/whoscored_lineup_{season}.csv'
    if manifest_path.exists() and lineup_path.exists():
        manifest=pd.read_csv(manifest_path)
        expected=set(manifest.loc[manifest.acquisition_status.eq('ACQUIRED')&manifest.quality_status.eq('VALID'),'canonical_match_id'].astype(str))
        lineup=pd.read_csv(lineup_path)
        actual=set(lineup.get('canonical_match_id',pd.Series(dtype=str)).dropna().astype(str))
        if actual!=expected:
            failures.append(f'WhoScored propagation: {len(expected-actual)} cached matches missing, {len(actual-expected)} unexpected matches')
    else:
        failures.append('WhoScored propagation: missing manifest or lineup product')
    for name, field, expected in [
        (f'player_participation_summary_{season}.json', 'starter_gate_pass', True),
        (f'understat_live_latest_{season}.json', 'status', 'CURRENT'),
        (f'live_ui_propagation_latest_{season}.json', 'status', 'PASS'),
    ]:
        if club_expected_alternate and name==f'understat_live_latest_{season}.json':
            continue
        if read_json(quality / name).get(field) != expected:
            failures.append(f'{name}: {field} must equal {expected}')
    for name, column, accepted in [
        ('live_season_quality_summary.csv', 'error_count', {'0'}),
        (f'team_match_reciprocal_validation_{season}.csv', 'validation_status', {'PASS'}),
        (f'understat_gw1_quality_gates_{season}.csv', 'passed', {'true'}),
        (f'fantrax_matchup_three_way_reconciliation_{season}.csv', 'status', {'EXACT_ALL','SOURCE_STATE_DIFFERENCE'}),
    ]:
        if club_expected_alternate and name==f'understat_gw1_quality_gates_{season}.csv':
            continue
        path = quality / name
        frame = pd.read_csv(path) if path.exists() else pd.DataFrame()
        if name.startswith('fantrax_matchup_three_way') and 'period' in frame:
            frame=frame[pd.to_numeric(frame.period,errors='coerce').isin(periods)]
            # The existing reconciliation distinguishes a stale detailed CSV
            # from disagreement between the official score and live player facts.
            # Only independently agreeing official/live authority is promotable.
            if not pd.to_numeric(frame.get('diff_matchup_vs_live'),errors='coerce').abs().le(.01).all():
                failures.append(f'{name}: official/live authority disagreement')
            for period in periods:
                if len(frame[pd.to_numeric(frame.period,errors='coerce').eq(period)]) != manager_count:
                    failures.append(f'{name}: period {period} missing manager reconciliation rows')
        if frame.empty or column not in frame or not frame[column].astype(str).str.lower().isin({x.lower() for x in accepted}).all():
            failures.append(f'{name}: missing or failed integrity gate')
    identity = read_json(quality / f'current_player_identity_audit_summary_{season}.json')
    if not identity or identity.get('blank_display_names_after', 1) or identity.get('ambiguous_mappings', 1):
        failures.append('Player display/identity gate failed')
    for name, count, keys in [
        ('manager_week_summary', manager_count, ['manager_id']),
        ('league_active_player_weekly', manager_count * 11, ['manager_id', 'fantrax_player_id']),
        ('fantrax_matchups', manager_count // 2, []),
    ]:
        path = model / f'{name}_{season}.csv'
        frame = pd.read_csv(path) if path.exists() else pd.DataFrame()
        for period in periods:
            selected = frame.loc[pd.to_numeric(frame.get('period', pd.Series(index=frame.index, dtype=float)), errors='coerce').eq(period)]
            if name=='league_active_player_weekly':
                authority_path=model/f'fantrax_live_player_scoring_{season}.csv'
                authority=pd.read_csv(authority_path) if authority_path.exists() else pd.DataFrame()
                authority=authority.loc[pd.to_numeric(authority.get('period',pd.Series(dtype=float)),errors='coerce').eq(period)]
                authority=authority.loc[authority.get('lineup_status',pd.Series(dtype=str)).eq('ACTIVE')]
                if not authority.empty:
                    expected_keys=set(zip(authority.fantrax_team_id.astype(str),authority.fantrax_player_id.astype(str)))
                    actual_keys=set(zip(selected.manager_id.astype(str),selected.fantrax_player_id.astype(str)))
                    if (actual_keys!=expected_keys or selected.duplicated(keys).any()
                            or authority.fantrax_team_id.nunique()!=manager_count
                            or authority.groupby('fantrax_team_id').size().gt(11).any()):
                        failures.append(f'{name}: period {period} active lineup differs from independent live authority')
                    continue
            if len(selected) != count or any(k not in selected for k in keys) or (keys and selected.duplicated(keys).any()):
                failures.append(f'{name}: period {period} expected {count} unique rows')
            elif name == 'league_active_player_weekly' and not selected.groupby('manager_id').size().eq(11).all():
                failures.append(f'{name}: period {period} requires 11 per manager')
    return failures


def write_fixture_coverage(root,season):
    """Persist fixture-level availability separately from structural integrity."""
    root=Path(root)
    path=root/f'data/reference/whoscored_season_manifest_{season}.csv'
    if not path.exists():return None
    manifest=pd.read_csv(path)
    eligible=manifest.loc[manifest.planner_status.isin([
        'ELIGIBLE_MISSING','ELIGIBLE_PRELIMINARY','FAILED_RETRYABLE','STABLE','HISTORICAL_VALIDATED'])].copy()
    model=root/f'data/models/season_{season}'
    def represented(name):
        p=model/name
        return set(pd.read_csv(p).canonical_match_id.dropna()) if p.exists() else set()
    ws=represented(f'advanced/whoscored_match_{season}.csv')
    us=represented(f'understat_team_match_{season}.csv')
    bz=represented(f'bzzoiro_match_{season}.csv')
    result=eligible[['canonical_match_id','date','home_club_id','away_club_id']].copy()
    result['whoscored']=result.canonical_match_id.isin(ws).map({True:'VALIDATED',False:'MISSING_OR_QUARANTINED'})
    result['understat']=result.canonical_match_id.isin(us).map({True:'AVAILABLE',False:'MISSING'})
    result['bzzoiro']=result.canonical_match_id.isin(bz).map({True:'AVAILABLE',False:'MISSING'})
    destination=root/f'data/quality/season_{season}/refresh_fixture_coverage_{season}.csv'
    atomic_csv(result,destination)
    return str(destination)

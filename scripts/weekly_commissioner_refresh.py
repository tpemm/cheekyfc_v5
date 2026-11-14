#!/usr/bin/env python3
"""Local-only orchestration for Fantrax + WhoScored current weekly data."""
from __future__ import annotations
import argparse,importlib.util,json,os,subprocess,sys,time
from datetime import datetime,timezone
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from fantrax.live.config import load_live_season_config
from fantrax.live.normalization import load_cached_json
from fantrax.live.weekly_acquisition import _auth_path,plan_periods,read_period_metadata
from integrations.whoscored.live_refresh import acquisition_plan,build_live_manifest,cached_provider_schedule,validated_cache_manifest
from integrations.whoscored.workflows import atomic_csv,atomic_json
from core.services.refresh_status import team_model_status
from scripts.refresh_understat_live import refresh_plan as understat_plan
from fantrax.live.provider_maturity import provider_plan
from core.services.machine_role import require_commissioner_writer
from analytics.teams.schedule_sync import read_sync_guard
import pandas as pd

def command(script,*args):return [sys.executable,str(ROOT/'scripts'/script),*map(str,args)]
def browser_command(script,*args):
    executable=os.environ.get('FANTRAX_BROWSER_PYTHON','').strip()
    if not executable:executable=sys.executable if importlib.util.find_spec('playwright') else 'python'
    return [executable,str(ROOT/'scripts'/script),*map(str,args)]

def finalization_gate(period:int,period_rows:pd.DataFrame,matchup_meta:dict,reconciliation:pd.DataFrame)->tuple[bool,list[str]]:
    """Validate only Fantrax evidence for the period being finalized.

    Official matchup totals and summed live scoring are the scoring authority.
    Detailed manager CSV totals remain audit evidence, but a stale CSV difference
    must not override two agreeing Fantrax authorities.
    """
    problems=[]
    if period_rows.empty:
        problems.append('period model rows are missing')
    elif not period_rows.get('period_complete',pd.Series(False,index=period_rows.index)).fillna(False).astype(bool).all():
        problems.append('period model rows are not complete')
    if matchup_meta.get('validation_status')!='valid':problems.append('matchup metadata is not valid')
    if int(matchup_meta.get('matchup_rows') or 0)!=6:problems.append('matchup coverage is not 6')
    if int(matchup_meta.get('team_coverage') or 0)!=12:problems.append('matchup team coverage is not 12')
    required={'period','fantrax_team_id','diff_matchup_vs_live'}
    if not required.issubset(reconciliation.columns):
        problems.append('reconciliation schema is incomplete')
    else:
        scoped=reconciliation[pd.to_numeric(reconciliation['period'],errors='coerce').eq(int(period))]
        if len(scoped)!=12 or scoped['fantrax_team_id'].astype(str).nunique()!=12:
            problems.append('period reconciliation does not contain 12 unique teams')
        delta=pd.to_numeric(scoped['diff_matchup_vs_live'],errors='coerce')
        if len(delta)!=12 or delta.isna().any() or not delta.abs().le(.01).all():
            problems.append('official matchup and live scoring totals do not agree')
    return not problems,problems

def blocking_stage_failures(stages:list[dict])->list[dict]:
    return [stage for stage in stages if stage.get('returncode') and not stage.get('optional')]


def finalized_period_status(status:pd.DataFrame,period:int,metadata:dict)->pd.DataFrame:
    """Synchronize the publishable period index with finalized raw metadata."""
    columns=("period","status","row_count","checksum","retrieved_at","finalized","unresolved_players","validation_status")
    out=status.reindex(columns=columns).copy() if not status.empty else pd.DataFrame(columns=columns)
    for key in ("status","checksum","retrieved_at","validation_status"):
        out[key]=out[key].astype(object)
    mask=pd.to_numeric(out.get('period'),errors='coerce').eq(int(period))
    row={"period":int(period),"status":metadata.get("status","ACQUIRED"),"row_count":metadata.get("row_count",0),
         "checksum":metadata.get("checksum"),"retrieved_at":metadata.get("retrieved_at"),"finalized":True,
         "unresolved_players":metadata.get("unresolved_players",0),"validation_status":metadata.get("validation_status","valid")}
    if mask.any():
        for key,value in row.items():out.loc[mask,key]=value
    else:out=pd.concat([out,pd.DataFrame([row])],ignore_index=True)
    return out.sort_values('period').reset_index(drop=True)


def finalization_manifest(metadata:dict,season:str,period:int)->dict:
    """Create an audit manifest whose terminal status cannot be shadowed."""
    return {**metadata,"season":str(season),"period":int(period),"status":"FINALIZED"}
def bzzoiro_plan(season):
    root=ROOT/f'data/raw/bzzoiro/{season}';events_path=root/'events.json'
    try:events=json.loads(events_path.read_text(encoding='utf-8')).get('results',[])
    except Exception:events=[]
    cached=sum(all((root/'events'/str(e.get('id'))/f'{name}.json').exists() for name in ('stats','player_stats','lineups')) for e in events if not e.get('replaced_by'))
    expected=sum(not e.get('replaced_by') for e in events)
    return {'completed_matches':expected,'cached_completed_matches':cached,'missing_matches':max(expected-cached,0),
            'status':'CURRENT' if expected and cached==expected else 'PARTIAL' if cached else 'MISSING'}
def plan(season):
    config=load_live_season_config();league_path=config.raw_root/f'league/league_metadata_{season}_latest.json';league=load_cached_json(league_path);fp=plan_periods(league,config.raw_root);period=fp['current_period'];meta=read_period_metadata(config.raw_root,period) if period else {}
    fixtures=pd.read_csv(config.model_root/f'team_matches_{season}.csv');manifest_path=ROOT/f'data/reference/whoscored_season_manifest_{season}.csv';existing=pd.read_csv(manifest_path) if manifest_path.exists() else pd.DataFrame();provider=cached_provider_schedule(ROOT/f'data/raw/whoscored/{season}/poc/_soccerdata_native');wm=build_live_manifest(fixtures,existing=existing,provider_schedule=provider);wm,ws_meta=validated_cache_manifest(wm,ROOT/f'data/raw/whoscored/{season}/poc');wp=acquisition_plan(wm)
    up=understat_plan(season);bp=bzzoiro_plan(season)
    weekly_path=config.model_root/f'current_player_weekly_{season}.csv';weekly=pd.read_csv(weekly_path,low_memory=False) if weekly_path.exists() else pd.DataFrame();period_rows=weekly[pd.to_numeric(weekly.get('period'),errors='coerce').eq(period)] if period and not weekly.empty else pd.DataFrame();fantrax_maturity='FINALIZED' if meta.get('finalized') else 'COMPLETE_PENDING_CORRECTIONS' if len(period_rows) and period_rows.get('period_complete',pd.Series(False,index=period_rows.index)).fillna(False).astype(bool).all() else meta.get('maturity','MISSING')
    eligible_ws=wp.get('stable',0)+wp.get('preliminary',0)+wp.get('missing_eligible',0)+wp.get('failed_retryable',0)
    matchup_meta_path=config.raw_root/f'matchups/period_{int(period or 1):02d}/metadata.json'
    try:matchup_meta=json.loads(matchup_meta_path.read_text(encoding='utf-8'))
    except Exception:matchup_meta={}
    team_path=config.model_root/f'team_match_analytics_{season}.csv';team=pd.read_csv(team_path,low_memory=False) if team_path.exists() else pd.DataFrame();fantasy_path=config.model_root/f'team_fantasy_allowed_position_match_{season}.csv';fantasy=pd.read_csv(fantasy_path,low_memory=False) if fantasy_path.exists() else pd.DataFrame()
    tactical_path=ROOT/f'data/models/season_{season}/team_tactical_profile_{season}.csv';tactical=pd.read_csv(tactical_path) if tactical_path.exists() else pd.DataFrame();tactical_version=tactical.get('methodology_version',pd.Series(dtype=object)).dropna().astype(str).mode()
    team_status={'rows':len(team),'completed_matches':int(team.get('canonical_match_id',pd.Series(dtype=object)).nunique()),'clubs':int(team.get('club_id',pd.Series(dtype=object)).nunique()),'whoscored_team_coverage':int(team.get('event_count',pd.Series(dtype=float)).notna().sum()),'understat_xg_coverage':int(team.get('xg',pd.Series(dtype=float)).notna().sum()),'formation_coverage':int(team.get('formation',pd.Series(dtype=object)).notna().sum()),'manager_coverage':int(team.get('manager_id',pd.Series(dtype=object)).notna().sum()),'fantasy_position_rows':len(fantasy),'historical_reference_available':(ROOT/'data/models/season_2526/team_tactical_profile_2526.csv').exists(),'tactical_methodology_version':None if tactical_version.empty else tactical_version.iat[0],'current_tactical_rows':len(tactical),'current_tactical_clubs':int(tactical.get('club_id',pd.Series(dtype=object)).nunique()),'trait_confidence_state':None if tactical.empty else tactical.get('confidence',pd.Series(dtype=object)).mode().iat[0],'tactical_products_status':'CURRENT' if len(tactical)==20 else 'STALE_OR_MISSING','status':team_model_status(team)}
    previous=int(period)-1 if period and int(period)>1 else None;previous_meta=read_period_metadata(config.raw_root,previous) if previous else {};previous_status=previous_meta.get('maturity','FINALIZED' if previous is None else 'MISSING')
    marker_path=ROOT/f'data/quality/season_{season}/desktop_source_refresh_latest.json'
    try:marker=json.loads(marker_path.read_text(encoding='utf-8'))
    except Exception:marker={}
    previous_checked=bool(previous and marker.get('previous_gw')==previous and marker.get('previous_correction_check')=='PASS')
    try:
        safe=read_sync_guard(ROOT,season,allow_partial=True);schedule_state='PARTIAL' if safe.attrs.get('blocked_fixtures') else 'CURRENT'
    except (ValueError,OSError):
        schedule_state='BLOCKED';team_status['status']='SCHEDULE_BLOCKED';team_status['tactical_products_status']='SCHEDULE_BLOCKED'
    return {'schedule_sync':schedule_state,'season':season,'fantrax_current_period':period,'previous_gw_status':previous_status,'previous_correction_checked':previous_checked,'fantrax_maturity':fantrax_maturity,'pending_correction_confirmation':fantrax_maturity=='COMPLETE_PENDING_CORRECTIONS','manager_csv_expected':len(league.get('teamInfo',{})),'manager_csv_current':meta.get('manager_exports_acquired',0),'all_player_state':'CURRENT' if meta.get('all_player_rows',0) else 'MISSING','matchup_data':{'status':'AUTHORITATIVE_CURRENT' if matchup_meta.get('validation_status')=='valid' else 'MISSING','matchups':matchup_meta.get('matchup_rows',0),'teams':matchup_meta.get('team_coverage',0),'acquired_at':matchup_meta.get('acquired_at')},'team_models':team_status,'fantrax_targets':fp['targets'],'fantrax_auth_state_present':_auth_path(ROOT).exists(),'whoscored':{**wp,'maturity':provider_plan('whoscored',ws_meta,eligible_ws)},'understat':{**up,'maturity':up['maturity']},'bzzoiro':bp,'model_rebuild_required':bool(fp['targets']) or matchup_meta.get('validation_status')!='valid' or wp['would_acquire']+wp['would_recheck']+up['would_acquire']+bp['missing_matches']>0}
def main():
    p=argparse.ArgumentParser();p.add_argument('--season',default='2627');p.add_argument('--plan',action='store_true');p.add_argument('--skip-whoscored',action='store_true');p.add_argument('--period',type=int);p.add_argument('--finalize',action='store_true',help='Commissioner confirmation after the correction window closes');a=p.parse_args()
    if a.season!='2627':raise SystemExit('Commissioner refresh currently supports season 2627 only')
    if not a.finalize and not a.skip_whoscored:
        if a.plan:print(json.dumps({'mode':'PLAN_ONLY',**smart_plan(a.season)},indent=2));return 0
        return run_smart_commissioner(a.season,no_publish=True)
    started=time.perf_counter();initial=plan(a.season)
    if a.plan:print(json.dumps({'mode':'PLAN_ONLY',**initial},indent=2));return 0
    require_commissioner_writer("weekly commissioner refresh")
    if not initial['fantrax_auth_state_present']:print('Fantrax authentication required',file=sys.stderr);return 2
    stages=[]
    for name,cmd in [('fantrax_weekly',browser_command('refresh_live_fantrax.py','--source','weekly_stats')),
                     ('fantrax_matchups',browser_command('refresh_live_fantrax.py','--source','matchup_scores','--period',a.period or initial.get('fantrax_current_period') or 1))]:
        done=subprocess.run(cmd,cwd=ROOT,check=False);stages.append({'stage':name,'returncode':done.returncode})
        if done.returncode:continue
    schedule_done=subprocess.run(command('sync_fixture_schedule.py','--season',a.season,'--fresh','--apply'),cwd=ROOT,check=False)
    stages.append({'stage':'schedule_sync','returncode':schedule_done.returncode})
    if schedule_done.returncode:
        report={'status':'BLOCKED','stages':stages,'reason':'Schedule synchronization dependency failed'}
        atomic_json(report,ROOT/f'data/quality/season_{a.season}/weekly_commissioner_refresh_latest.json')
        subprocess.run(command('build_refresh_status.py','--season',a.season),cwd=ROOT,check=False)
        print(json.dumps(report,indent=2));return 2
    for name,cmd in [('understat_acquisition',command('refresh_understat_live.py','--season',a.season)),('core_build',command('build_live_season.py')),('understat_products',command('build_understat_live_products.py'))]:
        done=subprocess.run(cmd,cwd=ROOT,check=False);stage={'stage':name,'returncode':done.returncode}
        if name=='understat_acquisition' and done.returncode==75:stage.update(optional=True,detail='supplemental provider unavailable; Fantrax finalization remains eligible')
        stages.append(stage)
    if not a.skip_whoscored:
        done=subprocess.run(command('weekly_advanced_refresh.py','--season',a.season,'--session-backed'),cwd=ROOT,check=False);stages.append({'stage':'whoscored_advanced','returncode':done.returncode})
    else:
        done=subprocess.run(command('build_current_player_participation.py','--season',a.season),cwd=ROOT,check=False);stages.append({'stage':'canonical_player_participation','returncode':done.returncode})
    done=subprocess.run(command('build_live_weekly_unified.py','--season',a.season),cwd=ROOT,check=False);stages.append({'stage':'unified_models','returncode':done.returncode})
    done=subprocess.run(command('build_team_analytics_2627.py','--season',a.season),cwd=ROOT,check=False);stages.append({'stage':'team_analytics','returncode':done.returncode})
    done=subprocess.run(command('build_team_tactical_99c.py','--season',a.season),cwd=ROOT,check=False);stages.append({'stage':'team_tactical','returncode':done.returncode})
    period=a.period or initial.get('fantrax_current_period') or 1
    done=subprocess.run(command('build_current_data_integrity.py','--season',a.season,'--period',period),cwd=ROOT,check=False);stages.append({'stage':'correction_and_identity_reconciliation','returncode':done.returncode})
    done=subprocess.run(command('build_fantrax_whoscored_semantic_audit.py','--season',a.season,'--period',period),cwd=ROOT,check=False);stages.append({'stage':'cumulative_semantic_validation','returncode':done.returncode})
    done=subprocess.run(command('build_live_ui_propagation.py'),cwd=ROOT,check=False);stages.append({'stage':'propagation_audit','returncode':done.returncode})
    if a.finalize and done.returncode==0 and not blocking_stage_failures(stages):
        weekly_path=ROOT/f'data/models/season_{a.season}/current_player_weekly_{a.season}.csv';weekly=pd.read_csv(weekly_path,low_memory=False) if weekly_path.exists() else pd.DataFrame()
        selected=weekly[pd.to_numeric(weekly.get('period'),errors='coerce').eq(int(period))] if not weekly.empty else pd.DataFrame()
        matchup_meta_path=load_live_season_config().raw_root/f'matchups/period_{int(period):02d}/metadata.json'
        try:matchup_meta=json.loads(matchup_meta_path.read_text(encoding='utf-8'))
        except Exception:matchup_meta={}
        recon_path=ROOT/f'data/quality/season_{a.season}/fantrax_matchup_three_way_reconciliation_{a.season}.csv';recon=pd.read_csv(recon_path) if recon_path.exists() else pd.DataFrame()
        eligible,gate_problems=finalization_gate(int(period),selected,matchup_meta,recon)
        if not eligible:
            stages.append({'stage':'commissioner_finalization','returncode':2,'detail':'period or authoritative matchup reconciliation gate failed: '+'; '.join(gate_problems)});done=subprocess.CompletedProcess([],2)
        else:
            metadata_path=load_live_season_config().raw_root/f'player_stats/period_{int(period):02d}/metadata.json'
            metadata=read_period_metadata(load_live_season_config().raw_root,int(period));metadata['finalized']=True;metadata['period_complete']=True;metadata['maturity']='FINALIZED';metadata['finalized_at']=datetime.now(timezone.utc).isoformat();metadata['finalization_method']='explicit commissioner confirmation after final refresh and reconciliation';atomic_json(metadata,metadata_path)
            status_path=ROOT/f'data/quality/season_{a.season}/weekly_period_status_{a.season}.csv';status_frame=pd.read_csv(status_path) if status_path.exists() else pd.DataFrame();atomic_csv(finalized_period_status(status_frame,int(period),metadata),status_path)
            final_path=ROOT/f'data/quality/season_{a.season}/finalization_gw{period}_{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")}.json';atomic_json(finalization_manifest(metadata,a.season,period),final_path);stages.append({'stage':'commissioner_finalization','returncode':0,'manifest':str(final_path)})
    elif a.finalize:
        details=', '.join(stage['stage'] for stage in blocking_stage_failures(stages)) or 'propagation audit failed'
        stages.append({'stage':'commissioner_finalization','returncode':2,'detail':'blocking refresh stages failed: '+details})
    done=subprocess.run(command('build_refresh_status.py','--season',a.season),cwd=ROOT,check=False);stages.append({'stage':'refresh_status','returncode':done.returncode})
    final=plan(a.season);failed=blocking_stage_failures(stages);status='SUCCESS' if not failed else 'PARTIAL' if any(x['returncode']==0 for x in stages) else 'FAILED';report={'status':status,'started_at':datetime.now(timezone.utc).isoformat(),'elapsed_seconds':round(time.perf_counter()-started,3),'stages':stages,'final_plan':final};atomic_json(report,ROOT/f'data/quality/season_{a.season}/weekly_commissioner_refresh_latest.json');print(json.dumps(report,indent=2));return 0 if status=='SUCCESS' else 2
def smart_plan(season, *, now=None):
    """Read-only unified view, using the existing source planners and validators."""
    from core.services.refresh_execution import relevant_periods, match_states
    config=load_live_season_config()
    league=load_cached_json(config.raw_root/f'league/league_metadata_{season}_latest.json')
    periods=relevant_periods(league,config.raw_root,now=now)
    state=plan(season)
    fixtures=pd.read_csv(config.model_root/f'team_matches_{season}.csv')
    manifest=pd.read_csv(ROOT/f'data/reference/whoscored_season_manifest_{season}.csv')
    manifest=build_live_manifest(fixtures,existing=manifest,now=now)
    manifest,_=validated_cache_manifest(manifest,ROOT/f'data/raw/whoscored/{season}/poc')
    return {**state,'period_selection':periods,'match_states':match_states(manifest,now=now),
            'fantrax_targets':periods['targets']}


def build_commands(season, periods):
    """Single dependency order for the commissioner and refresh_all entry points."""
    stages=[('core_build',command('build_live_season.py')),
            ('understat_products',command('build_understat_live_products.py')),
            ('bzzoiro_products',command('build_bzzoiro_live_products.py','--season',season)),
            ('whoscored_products',command('build_whoscored_live_products.py','--season',season))]
    # The identity audit can add deterministic registry entries. Refresh the
    # dependants after that mutation, before participation/unified/UI products.
    stages += [(f'identity_corrections_gw{p}',command('build_current_data_integrity.py','--season',season,'--period',p)) for p in periods]
    stages += [('core_identity_propagation',command('build_live_season.py')),
               ('understat_identity_propagation',command('build_understat_live_products.py')),
               ('whoscored_identity_propagation',command('build_whoscored_live_products.py','--season',season)),
               ('participation',command('build_current_player_participation.py','--season',season)),
               ('provider_aware_advanced',command('build_provider_aware_advanced.py','--season',season)),
               ('unified_models',command('build_live_weekly_unified.py','--season',season)),
               ('team_analytics',command('build_team_analytics_2627.py','--season',season)),
               ('team_tactical',command('build_team_tactical_99c.py','--season',season))]
    stages += [(f'semantic_validation_gw{p}',command('build_fantrax_whoscored_semantic_audit.py','--season',season,'--period',p)) for p in periods]
    stages += [('propagation_audit',command('build_live_ui_propagation.py')),
               ('refresh_status',command('build_refresh_status.py','--season',season))]
    return stages


def build_fingerprint(season):
    """Conservative dependency hashing; omit logs, snapshots and check timestamps."""
    from core.services.refresh_execution import fingerprint
    import hashlib
    paths=[]
    for base in (ROOT/'fantrax/live',ROOT/'analytics',ROOT/'integrations',ROOT/'core',ROOT/'scripts',ROOT/'config'):
        paths.extend(p for p in base.rglob('*') if p.suffix in {'.py','.json','.yaml','.yml'} and '__pycache__' not in p.parts)
    for provider in ('fantrax','understat','bzzoiro'):
        paths.extend(p for p in (ROOT/f'data/raw/{provider}/{season}').rglob('*')
                     if p.suffix in {'.csv','.json'} and 'snapshots' not in p.parts)
    paths.extend((ROOT/f'data/raw/whoscored/{season}/poc').glob('match_*/*.json'))
    paths.extend(p for p in (ROOT/'data/reference').glob('*.csv')
                 if 'manifest' not in p.name and 'schedule_history' not in p.name)
    volatile={'retrieved_at','last_checked_at','cache_validated_at','elapsed_seconds','built_at','last_refreshed','acquired_at'}
    stable_paths=[];digest=hashlib.sha256()
    for path in sorted(set(paths)):
        if path.name.endswith('metadata.json'):
            value=json.loads(path.read_text(encoding='utf-8'))
            digest.update(str(path).encode())
            digest.update(json.dumps({k:v for k,v in value.items() if k not in volatile},sort_keys=True).encode())
        elif path.suffix=='.csv' and 'understat' in path.parts:
            frame=pd.read_csv(path,low_memory=False)
            digest.update(str(path).encode())
            digest.update(frame.drop(columns=list(volatile),errors='ignore').to_csv(index=False).encode())
        else:stable_paths.append(path)
    digest.update(fingerprint(stable_paths).encode())
    frame=pd.read_csv(ROOT/f'data/models/season_{season}/team_matches_{season}.csv')
    fields=[c for c in frame if c not in {'schedule_checked_at','schedule_revision'}]
    digest.update(frame[fields].to_csv(index=False).encode())
    return digest.hexdigest()


def run_smart_commissioner(season, *, cache_only=False, no_publish=False, runner_factory=None,
                           planner=None, publisher=None):
    """Run existing providers/builders with durable gates and dependency ordering."""
    from dataclasses import asdict
    from core.services.refresh_execution import (StageRunner,ProductCheckpoint,refresh_lock,
        read_json,fingerprint,quality_checks,write_fixture_coverage)
    from core.services.refresh_publisher import publish_refresh
    planner=planner or smart_plan
    runner_factory=runner_factory or StageRunner
    publisher=publisher or publish_refresh
    require_commissioner_writer('smart commissioner refresh')
    config=load_live_season_config()
    quality=ROOT/f'data/quality/season_{season}'
    report_path=quality/'smart_refresh_latest.json'
    checkpoint_path=ROOT/f'.test_artifacts/smart_refresh_build_checkpoint_{season}.json'
    report={'season':season,'mode':'CACHE_ONLY' if cache_only else 'SMART_REFRESH',
            'started_at':datetime.now(timezone.utc).isoformat(),'quality':'RUNNING',
            'stages':[],'problems':[],'optional_warnings':[],'models_rebuilt':[],'models_skipped':[],
            'publication':{'status':'NOT_ATTEMPTED'}}
    with refresh_lock(ROOT/f'.test_artifacts/refresh_{season}.lock'):
        products=ProductCheckpoint(ROOT,season)
        report['recovered_interrupted_build']=products.restore()
        runner=runner_factory(ROOT,report_path,report)
        try:
            if not cache_only:
                # Fantrax scoring-period metadata is the schedule attribution input.
                if not runner.run('fantrax_calendar',command('refresh_live_fantrax.py','--source','league_metadata'),retry=True):
                    raise RuntimeError('Fantrax scoring-period calendar acquisition failed')
                schedule_ok=runner.run('schedule_sync',command('sync_fixture_schedule.py','--season',season,'--fresh','--apply'))
                sync=read_json(quality/'schedule_sync_latest.json')
                report['schedule_sync']=sync.get('status','CURRENT' if schedule_ok else 'BLOCKED')
                report['schedule_detail']=sync
                if sync.get('error') or not schedule_ok:
                    report['problems'].append('Schedule synchronization: '+str(sync.get('error') or 'stage failed; inspect '+str(ROOT/'.test_artifacts/refresh_logs/schedule_sync.log')))
            else:
                report['schedule_sync']='CACHED_ONLY_NOT_REFRESHED'
            if not runner.run('cache_reconciliation',command('reconcile_whoscored_cache.py','--season',season,'--apply')):
                raise RuntimeError('WhoScored local cache reconciliation failed')
            initial=planner(season);report['initial_plan']=initial
            selection=initial['period_selection'];periods=selection['periods']
            report['periods']=periods
            if not cache_only:
                for source in ('standings','rosters'):
                    runner.run(f'fantrax_{source}',command('refresh_live_fantrax.py','--source',source),retry=True)
                for period in selection['targets']:
                    runner.run(f'fantrax_weekly_gw{period}',browser_command('refresh_live_fantrax.py','--source','weekly_stats','--weekly-mode','force_current','--period',period),retry=True)
                    runner.run(f'fantrax_matchups_gw{period}',browser_command('refresh_live_fantrax.py','--source','matchup_scores','--period',period),retry=True)
                # Providers are independent. Preserve successful acquisition when
                # the other provider fails; do not promote a mixed model generation.
                if report['schedule_sync'] in {'CURRENT','PARTIAL'}:
                    runner.run('understat_acquisition',command('refresh_understat_live.py','--season',season,'--allow-provider-delay'))
                    understat_result=read_json(quality/'understat_acquisition_latest.json')
                    if understat_result.get('checked_at','')>=report['started_at']:
                        report['understat_result']=understat_result
                        if understat_result.get('status')=='PROVIDER_UNAVAILABLE':
                            report['problems'].append('Understat: PROVIDER_UNAVAILABLE; Reason: '+understat_result['reason'])
                    # Bzzoiro is optional and provider-isolated. Its outage must
                    # never prevent Fantrax/WhoScored acquisition or promotion.
                    runner.run('bzzoiro_acquisition',command('refresh_bzzoiro_live.py','--season',season))
                    bzz_result=read_json(quality/'bzzoiro_acquisition_latest.json')
                    report['bzzoiro_result']=bzz_result
                    if bzz_result.get('status')=='PROVIDER_UNAVAILABLE':
                        report['optional_warnings'].append('Bzzoiro optional provider unavailable: '+bzz_result.get('error','unknown error'))
                    runner.run('whoscored_acquisition',command('weekly_advanced_refresh.py','--season',season,'--session-backed','--acquire-only'),timeout=14400)
            final=planner(season);report['final_plan']=final
            report['match_states']=final['match_states']
            report['coverage']={k:final[k] for k in ('manager_csv_current','manager_csv_expected','whoscored','understat')}
            report['coverage']['bzzoiro']=final.get('bzzoiro',{})
            if cache_only:
                report['understat_result']=read_json(quality/'understat_acquisition_latest.json')
                if report['understat_result'].get('status')=='PROVIDER_UNAVAILABLE':
                    report['problems'].append('Last Understat acquisition: PROVIDER_UNAVAILABLE; '+report['understat_result']['reason'])
            failed=[s['stage'] for s in report['stages'] if s['status']=='FAIL']
            if failed:
                report['problems'].append('Acquisition stages failed; validated caches retained: '+', '.join(failed))
            if final['schedule_sync']=='BLOCKED':
                raise RuntimeError('Schedule has no safe fixture partition; dependent promotion withheld')
            if final['schedule_sync']=='PARTIAL':
                safe=read_sync_guard(ROOT,season,allow_partial=True)
                report['quarantined_fixtures']=safe.attrs.get('blocked_fixtures',[])
            pending=final['whoscored']['missing_eligible']+final['whoscored']['failed_retryable']+final['understat']['missing_matches']
            if pending or final['match_states']['live_or_recent']:
                report['problems'].append('Provider data is incomplete or still preliminary; full completion and publication withheld')
            if final['whoscored']['preliminary'] or final['understat']['maturity']['preliminary']:
                report['problems'].append('Provider correction window remains preliminary')
            if final['manager_csv_current']!=final['manager_csv_expected'] or final['all_player_state']!='CURRENT':
                report['problems'].append('Current Fantrax period is not fully available')
            if final['schedule_sync']!='CURRENT':
                report['problems'].append('Schedule evidence is not globally current; cached build only')
            # Before a first match there are no advanced products to build.
            available=final['whoscored']['stable']+final['whoscored']['preliminary']
            if not available or not final['understat']['cached_completed_matches']:
                products.begin()
                if not runner.run('core_build',command('build_live_season.py')):
                    raise RuntimeError('Core Fantrax build failed')
                report['models_rebuilt'].append('core_build')
                core=pd.read_csv(quality/'live_season_quality_summary.csv')
                if pd.to_numeric(core.error_count,errors='coerce').fillna(1).gt(0).any():
                    raise RuntimeError('Core Fantrax integrity failed')
                products.commit()
                report['quality']='PARTIAL';report['problems'].append('Waiting for usable provider match data; advanced models retained')
            else:
                inputs=build_fingerprint(season)
                outputs=lambda: [p for p in config.model_root.rglob('*') if p.is_file() and p.name not in {f'team_matches_{season}.csv',f'team_fixtures_{season}.csv'}]
                checkpoint=read_json(checkpoint_path)
                if checkpoint.get('inputs')==inputs and checkpoint.get('outputs')==fingerprint(outputs()):
                    report['models_skipped']=[name for name,_ in build_commands(season,periods)]
                else:
                    products.begin()
                    for name,cmd in build_commands(season,periods):
                        # Participation denominators and match-attributed fantasy
                        # totals require complete WhoScored coverage. Retain those
                        # dependants when a fixture is quarantined; core and validated
                        # provider facts can still advance independently.
                        ws_missing=final['whoscored']['missing_eligible']+final['whoscored']['failed_retryable']
                        if ws_missing and name in {'participation','unified_models','team_analytics','team_tactical','propagation_audit'}:
                            report['models_skipped'].append(name)
                            continue
                        if name=='bzzoiro_products' and not (ROOT/f'data/raw/bzzoiro/{season}/events.json').exists():
                            report['models_skipped'].append(name)
                            report['optional_warnings'].append('Bzzoiro products skipped: no valid provider cache')
                            continue
                        if not runner.run(name,cmd):
                            if name=='bzzoiro_products':
                                report['models_skipped'].append(name)
                                report['optional_warnings'].append('Bzzoiro product build failed; other analytics continued')
                                continue
                            raise RuntimeError(f'{name} failed; dependent builds stopped')
                        report['models_rebuilt'].append(name)
                        if name=='core_build':
                            core=pd.read_csv(quality/'live_season_quality_summary.csv')
                            if pd.to_numeric(core.error_count,errors='coerce').fillna(1).gt(0).any():
                                raise RuntimeError('Core Fantrax integrity failed')
                            products.commit()
                            report['core_promoted']=True
                            products.begin()
                errors=quality_checks(ROOT,season,selection['completed'],config.manager_count)
                if errors:
                    report['problems'].extend(errors)
                    raise RuntimeError('Produced quality gates failed')
                products.commit()
                reconciliation_path=quality/f'fantrax_matchup_three_way_reconciliation_{season}.csv'
                if reconciliation_path.exists():
                    reconciliation=pd.read_csv(reconciliation_path)
                    differences=int(reconciliation.status.eq('SOURCE_STATE_DIFFERENCE').sum())
                    if differences:
                        report['problems'].append(f'{differences} manager-period detailed CSV totals differ from agreeing official/live authority; see three-way reconciliation')
                atomic_json({'inputs':build_fingerprint(season),'outputs':fingerprint(outputs())},checkpoint_path)
                report['quality']='PARTIAL' if report['problems'] else 'PASS'
            report['corrections']={str(p):read_json(quality/f'fantrax_gw{p}_corrections_summary_{season}.json') for p in periods}
            report['sections']={
                'League Hub / Managers': 'CURRENT',
                'Players / Player Pitch / Teams WhoScored': 'INCOMPLETE' if final['whoscored']['missing_eligible']+final['whoscored']['failed_retryable'] else 'CURRENT',
                'Players / Teams Understat': 'PARTIAL' if final['understat']['missing_matches'] else 'CURRENT',
                'Bzzoiro Provider Products': final.get('bzzoiro',{}).get('status','MISSING'),
            }
            report['final_plan']=planner(season)
            report['fixture_coverage_path']=write_fixture_coverage(ROOT,season)
            report['finished_at']=datetime.now(timezone.utc).isoformat()
            atomic_json(report,report_path)
            if not runner.run('final_refresh_status',command('build_refresh_status.py','--season',season)):
                raise RuntimeError('Final app refresh-status propagation failed')
            if report['quality']=='PASS' and not no_publish and not cache_only:
                atomic_json(report,report_path)
                published=publisher(ROOT,season=season,current_gw=selection['current'] or (max(periods) if periods else None),refresh_status='PASS',periods=tuple(periods))
                report['publication']=asdict(published)
            else:
                report['publication']={'status':'SKIPPED','reason':'cache-only / no-publish / quality is not PASS'}
        except Exception as exc:
            report['quality']='FAIL';report['problems'].append(str(exc))
            report['previous_models_restored']=products.restore()
        finally:
            report['finished_at']=datetime.now(timezone.utc).isoformat()
            atomic_json(report,report_path)
            if report['quality']=='FAIL' and not any(s['stage']=='final_refresh_status' for s in report['stages']):
                runner.run('final_refresh_status',command('build_refresh_status.py','--season',season))
    print(f"SMART REFRESH: {report['quality']} | season {season} | periods {report.get('periods',[])}")
    print('Schedule:',report.get('schedule_sync','NOT_COMPLETED'))
    understat_result=report.get('understat_result',{})
    if understat_result.get('status')=='PROVIDER_UNAVAILABLE':
        print('Understat: PROVIDER_UNAVAILABLE')
        print('Reason:',understat_result['reason'])
        print('Existing valid matches preserved:',understat_result['existing_valid_matches_preserved'])
        print('Missing matches:',understat_result['missing_matches'])
    print('Matches:',json.dumps(report.get('match_states',{})))
    print('Coverage:',json.dumps(report.get('coverage',{})))
    print('Models:',len(report['models_rebuilt']),'rebuilt,',len(report['models_skipped']),'skipped')
    print('Corrections:',sum(x.get('players_changed',0) for x in report.get('corrections',{}).values()),'player changes across checked periods')
    print('Publication:',json.dumps(report['publication']))
    for problem in report['problems']:print(' -',problem)
    print('Report:',report_path)
    return 2 if report['quality']=='FAIL' else 0


def smart_main(argv=None):
    parser=argparse.ArgumentParser(description='Smart refresh using the commissioner pipeline')
    parser.add_argument('--plan',action='store_true',help='Read-only cache inspection; no writes or network')
    parser.add_argument('--cache-only',action='store_true',help='Build from local caches only; never publish')
    parser.add_argument('--no-publish',action='store_true')
    args=parser.parse_args(argv)
    season=load_live_season_config().season_id
    if season!='2627':raise SystemExit('The registered live builders currently support season 2627 only')
    if args.plan:
        print(json.dumps({'mode':'PLAN_ONLY','cache_only':args.cache_only,**smart_plan(season)},indent=2))
        return 0
    return run_smart_commissioner(season,cache_only=args.cache_only,no_publish=args.no_publish)


if __name__=='__main__':raise SystemExit(main())

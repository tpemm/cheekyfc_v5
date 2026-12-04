"""Reusable, cache-only league-level analytics for the live League Hub."""
from __future__ import annotations
from typing import Any
import json
from pathlib import Path
import numpy as np
import pandas as pd


def completed_manager_weeks(frame:pd.DataFrame)->pd.DataFrame:
    if frame.empty:return frame.copy()
    score="fantasy_points" if "fantasy_points" in frame else "total_score"
    output=frame.copy();output["period"]=pd.to_numeric(output.get("period"),errors="coerce");output[score]=pd.to_numeric(output.get(score),errors="coerce")
    if "result" in output:output=output[output["result"].notna()]
    return output.dropna(subset=["period",score]).sort_values(["period","manager_id"] if "manager_id" in output else ["period"])


def format_movement(current:Any,previous:Any)->str:
    current=pd.to_numeric(current,errors="coerce");previous=pd.to_numeric(previous,errors="coerce")
    if pd.isna(current) or pd.isna(previous):return "\u2014"
    change=int(previous)-int(current)
    return f"\u25b2{change}" if change>0 else f"\u25bc{abs(change)}" if change<0 else "\u2014"


def build_live_league_summary(teams:pd.DataFrame,standings:pd.DataFrame,weeks:pd.DataFrame,managers:pd.DataFrame)->pd.DataFrame:
    """One row per manager; reuse manager analytics and add league-table context."""
    base=managers.copy() if not managers.empty else teams.copy()
    if base.empty:return pd.DataFrame()
    if not teams.empty and "manager_id" in base and "manager_id" in teams:
        current=teams.drop_duplicates("manager_id").set_index(teams.drop_duplicates("manager_id").manager_id.astype(str))
        ids=base.manager_id.astype(str)
        for column in ("manager_name","fantasy_team_name","fantasy_team_id"):
            if column in current:base[column]=ids.map(current[column]).fillna(base.get(column))
    complete=completed_manager_weeks(weeks);rows=[]
    for manager in base.to_dict("records"):
        manager_id=str(manager.get("manager_id"));name=manager.get("manager_name")
        own=complete[complete.get("manager_id",pd.Series(index=complete.index,dtype=object)).astype(str).eq(manager_id)] if "manager_id" in complete else complete[complete.get("manager",pd.Series(index=complete.index,dtype=object)).eq(name)]
        if "period" in own:own=own.sort_values("period")
        current_rank=own.iloc[-1].get("rank_after_week") if not own.empty else manager.get("current_rank",manager.get("rank"))
        previous_rank=own.iloc[-2].get("rank_after_week") if len(own)>=2 else pd.NA
        results=own.get("result",pd.Series(dtype=object)).dropna().astype(str).str.upper().tail(5).tolist()
        score_col="fantasy_points" if "fantasy_points" in own else "total_score"
        scores=pd.to_numeric(own.get(score_col),errors="coerce").dropna() if score_col in own else pd.Series(dtype=float)
        wins=int(own.get("result",pd.Series(dtype=object)).eq("W").sum());draws=int(own.get("result",pd.Series(dtype=object)).isin(["D","T"]).sum());losses=int(own.get("result",pd.Series(dtype=object)).eq("L").sum())
        row=dict(manager);row.update({"wins":wins,"draws":draws,"losses":losses,"current_rank":current_rank,"previous_rank":previous_rank,"rank_change":pd.to_numeric(previous_rank,errors="coerce")-pd.to_numeric(current_rank,errors="coerce"),"movement":format_movement(current_rank,previous_rank),"current_form":" ".join("T" if value=="D" else value for value in results) if results else pd.NA,"average_weekly_score":scores.mean(),"median_weekly_score":scores.median(),"scoring_std_dev":scores.std(),"high_score":scores.max(),"low_score":scores.min()})
        rows.append(row)
    result=pd.DataFrame(rows)
    return result.sort_values("current_rank",kind="stable",na_position="last").reset_index(drop=True)


def completed_matchups(frame:pd.DataFrame)->pd.DataFrame:
    if frame.empty:return frame.copy()
    output=frame.copy();home=pd.to_numeric(output.get("home_score",pd.Series(index=output.index,dtype=float)),errors="coerce");away=pd.to_numeric(output.get("away_score",pd.Series(index=output.index,dtype=float)),errors="coerce");period=pd.to_numeric(output.get("period",pd.Series(index=output.index,dtype=float)),errors="coerce");margin=pd.to_numeric(output.get("margin",pd.Series(index=output.index,dtype=float)),errors="coerce")
    status=output.get("status",pd.Series(index=output.index,dtype=object)).astype(str).str.lower()
    complete_status=status.isin({"completed","final","complete"});mask=complete_status&((home.notna()&away.notna())|margin.notna())
    output=output[mask].copy();output["margin"]=(home[mask]-away[mask]).abs().fillna(margin[mask].abs());return output


def league_highlights(weeks:pd.DataFrame,matchups:pd.DataFrame)->list[dict[str,Any]]:
    complete=completed_manager_weeks(weeks);games=completed_matchups(matchups)
    if complete.empty:return []
    score="fantasy_points" if "fantasy_points" in complete else "total_score";latest_period=complete["period"].max();latest=complete[complete["period"].eq(latest_period)];scores=pd.to_numeric(latest[score],errors="coerce")
    high=latest.loc[scores.idxmax()];low=latest.loc[scores.idxmin()];manager_key="manager_name" if "manager_name" in latest else "manager"
    result=[{"label":"Manager of the Week","value":high.get(manager_key),"detail":f"GW {int(latest_period)} \u00b7 {high.get(score):.1f} pts"},{"label":"Weekly Jester","value":low.get(manager_key),"detail":f"GW {int(latest_period)} \u00b7 {low.get(score):.1f} pts"},{"label":"Highest Score","value":high.get(manager_key),"detail":f"GW{int(latest_period)} \u00b7 {high.get(score):.1f} pts"},{"label":"Lowest Score","value":low.get(manager_key),"detail":f"GW{int(latest_period)} \u00b7 {low.get(score):.1f} pts"}]
    # Season records span every included completed week; weekly awards stay latest-only.
    season_scores=pd.to_numeric(complete[score],errors="coerce")
    for label,row in (("Highest Score",complete.loc[season_scores.idxmax()]),("Lowest Score",complete.loc[season_scores.idxmin()])):
        record=next(item for item in result if item["label"]==label)
        record.update(value=row.get(manager_key),detail=f"GW{int(row['period'])} \u00b7 {row.get(score):.1f} pts")
    if not games.empty:
        closest=games.loc[games["margin"].idxmin()];blowout=games.loc[games["margin"].idxmax()]
        def matchup(row:pd.Series)->tuple[str,str]:
            home_score=pd.to_numeric(row.get("home_score"),errors="coerce");away_score=pd.to_numeric(row.get("away_score"),errors="coerce")
            if pd.isna(home_score) or pd.isna(away_score):return f"{row.get('home_manager')} vs {row.get('away_manager')}",f"{row.margin:.1f}-point margin"
            home_win=home_score>away_score;tie=home_score==away_score
            marker=" (T)" if tie else " (W)"
            winner=row.get("home_manager") if home_win or tie else row.get("away_manager");winner_score=home_score if home_win or tie else away_score
            loser=row.get("away_manager") if home_win or tie else row.get("home_manager");loser_score=away_score if home_win or tie else home_score
            period=pd.to_numeric(row.get("period"),errors="coerce");gw=f"GW{int(period)} \u00b7 " if pd.notna(period) else ""
            return f"{winner} {winner_score:.1f}{marker}",f"vs {loser} {loser_score:.1f} \u00b7 {gw}{row.margin:.1f}-point margin"
        closest_value,closest_detail=matchup(closest);blowout_value,blowout_detail=matchup(blowout)
        result.extend([{"label":"Closest Match","value":closest_value,"detail":closest_detail},{"label":"Biggest Blowout","value":blowout_value,"detail":blowout_detail}])
    return result


def scoring_frames(weeks:pd.DataFrame)->tuple[pd.DataFrame,pd.DataFrame]:
    complete=completed_manager_weeks(weeks)
    if complete.empty:return pd.DataFrame(),pd.DataFrame()
    manager="manager_name" if "manager_name" in complete else "manager";score="fantasy_points" if "fantasy_points" in complete else "total_score"
    scoring=complete.pivot_table(index="period",columns=manager,values=score,aggfunc="last");scoring["League Average"]=complete.groupby("period")[score].mean()
    history=complete.pivot_table(index="period",columns=manager,values="rank_after_week",aggfunc="last") if "rank_after_week" in complete else pd.DataFrame()
    return scoring,history


def jester_history(weeks:pd.DataFrame)->pd.DataFrame:
    complete=completed_manager_weeks(weeks)
    columns=("period","manager_id","manager_name","fantasy_team_name","weekly_score","awarded")
    if complete.empty:return pd.DataFrame(columns=columns)
    score="fantasy_points" if "fantasy_points" in complete else "total_score";rows=[]
    for period,group in complete.groupby("period"):
        values=pd.to_numeric(group[score],errors="coerce");minimum=values.min()
        for _,row in group[values.eq(minimum)].iterrows():rows.append({"period":period,"manager_id":row.get("manager_id"),"manager_name":row.get("manager_name",row.get("manager")),"fantasy_team_name":row.get("fantasy_team_name"),"weekly_score":minimum,"awarded":True})
    return pd.DataFrame(rows,columns=columns)


def official_award_weeks(weeks, matchups, manager_ids):
    """Require the full finished slate and exact manager-to-matchup score parity."""
    if weeks.empty or matchups.empty:
        return weeks.iloc[:0].copy()
    manager_ids = set(map(str, manager_ids))
    games = matchups.assign(period=pd.to_numeric(matchups.period, errors="coerce"))
    scores = completed_manager_weeks(weeks)
    eligible = []
    for period, group in games.groupby("period"):
        if group.matchup_id.duplicated().any() or len(completed_matchups(group)) != len(group):
            continue
        sides = pd.concat([group[[f"{side}_team_id", f"{side}_score"]].set_axis(
            ["manager_id", "score"], axis=1) for side in ("home", "away")])
        sides["manager_id"] = sides.manager_id.astype(str)
        if sides.manager_id.duplicated().any() or set(sides.manager_id) != manager_ids:
            continue
        actual = scores.loc[scores.period.eq(period)].copy()
        actual["manager_id"] = actual.manager_id.astype(str)
        if actual.manager_id.duplicated().any() or set(actual.manager_id) != manager_ids:
            continue
        official = actual.manager_id.map(pd.to_numeric(sides.set_index("manager_id").score, errors="coerce"))
        if (official - actual.fantasy_points).abs().le(.01).all():
            eligible.append(actual)
    return pd.concat(eligible, ignore_index=True) if eligible else scores.iloc[:0]


def jester_awards(weeks):
    history = jester_history(weeks).sort_values("period", ascending=False, kind="stable")
    if history.empty:
        return history, pd.DataFrame(columns=["manager_id", "manager_name", "count", "gameweeks",
                                             "provisional_count", "provisional_gameweeks"])
    names = weeks.sort_values("period", kind="stable").drop_duplicates("manager_id", keep="last")
    provisional = weeks.get("source_coverage", pd.Series("", index=weeks.index)).str.startswith(
        "Provisional Fantrax scoring", na=False)
    history["provisional"] = history.period.isin(weeks.loc[provisional, "period"])
    history["tied"] = history.period.duplicated(keep=False)
    leaderboard = names[["manager_id", "manager_name"]].copy()
    for is_provisional, prefix in ((False, ""), (True, "provisional_")):
        ids = history.loc[history.provisional.eq(is_provisional)].groupby("manager_id").period.agg(
            lambda values: sorted(set(values)))
        games = leaderboard.manager_id.map(ids).map(lambda value: value if isinstance(value, list) else [])
        leaderboard[f"{prefix}gameweeks"] = games
        leaderboard[f"{prefix}count"] = games.map(len)
    return history, leaderboard.sort_values(["count", "manager_name"], ascending=[False, True])


def latest_manager_of_month(weeks:pd.DataFrame,*,as_of:object=None)->dict[str,Any]|None:
    """Best monthly record, then points; award only a completed calendar month."""
    complete=completed_manager_weeks(weeks)
    date_col=next((c for c in ("period_completed_at","completed_at","period_end") if c in complete),None)
    if complete.empty or date_col is None:return None
    complete["_date"]=pd.to_datetime(complete[date_col],errors="coerce",utc=True);complete=complete.dropna(subset=["_date"])
    today=pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.now(tz="UTC")
    if today.tzinfo is None:today=today.tz_localize("UTC")
    complete["_month"]=complete["_date"].dt.tz_convert(None).dt.to_period("M").astype(str);current=today.tz_convert(None).to_period("M").strftime("%Y-%m");complete=complete[complete["_month"].ne(current)]
    if complete.empty:return None
    month=complete["_month"].max();part=complete[complete["_month"].eq(month)].copy();score="fantasy_points" if "fantasy_points" in part else "total_score"
    if "fantasy_team_name" not in part:part["fantasy_team_name"]=part.get("manager_name",part.get("manager"))
    part["_win"]=part.get("result",pd.Series(index=part.index,dtype=object)).eq("W").astype(int);part["_draw"]=part.get("result",pd.Series(index=part.index,dtype=object)).eq("D").astype(int);part["_loss"]=part.get("result",pd.Series(index=part.index,dtype=object)).eq("L").astype(int)
    grouped=part.groupby(["manager_id","manager_name","fantasy_team_name"],dropna=False).agg(wins=("_win","sum"),draws=("_draw","sum"),losses=("_loss","sum"),points=(score,"sum")).reset_index().sort_values(["wins","draws","losses","points"],ascending=[False,False,True,False],kind="stable")
    best=grouped.iloc[0];tied=grouped[(grouped.wins.eq(best.wins))&(grouped.draws.eq(best.draws))&(grouped.losses.eq(best.losses))&(grouped.points.eq(best.points))]
    return {"month":month,"leaders":tied.to_dict("records")}


def first_league_kickoffs(fixtures):
    """One Premier League kickoff per Fantrax gameweek, independent of scoring close."""
    required = {"competition", "fantrax_period", "kickoff_time"}
    if not required.issubset(fixtures):
        return pd.DataFrame(columns=["period", "first_kickoff"])
    league = fixtures.loc[fixtures.competition.eq("Premier League")]
    dated = pd.DataFrame({
        "period": pd.to_numeric(league.fantrax_period, errors="coerce"),
        "first_kickoff": pd.to_datetime(league.kickoff_time, utc=True, errors="coerce"),
    }).dropna()
    return dated.groupby("period", as_index=False).first_kickoff.min()


def _monthly_rankings(part):
    score = "fantasy_points" if "fantasy_points" in part else "total_score"
    part = part.assign(wins=part.result.eq("W"), draws=part.result.isin(["D", "T"]), losses=part.result.eq("L"))
    names = part.sort_values("period").drop_duplicates("manager_id", keep="last").set_index("manager_id").manager_name
    grouped = part.groupby("manager_id").agg(wins=("wins", "sum"), draws=("draws", "sum"),
        losses=("losses", "sum"), points=(score, "sum")).sort_values(
            ["wins", "draws", "losses", "points"], ascending=[False, False, True, False], kind="stable")
    grouped["manager_name"] = names
    return grouped


def monthly_race_preview(current, award_weeks):
    """Rank reconciled scores for display without changing official awards."""
    if current is None:
        return None
    eligible = completed_manager_weeks(award_weeks)
    part = eligible.loc[eligible.period.isin(current["expected_gameweeks"])] if not eligible.empty else eligible
    coverage = part.get("source_coverage", pd.Series("", index=part.index))
    return {
        **current,
        "leaderboard": _monthly_rankings(part).reset_index().to_dict("records") if not part.empty else [],
        "preview_gameweeks": sorted(set(part.get("period", []))),
        "provisional": bool(coverage.str.startswith("Provisional Fantrax scoring", na=False).any()),
    }


def manager_of_month_awards(weeks, *, as_of=None, config_path=None, calendar=None):
    """Rank each configured window and hold closed races with missing scoring."""
    path=config_path or Path(__file__).resolve().parents[2]/"config"/"league_award_periods_2627.json"
    if not path.exists():return []
    config=json.loads(path.read_text(encoding="utf-8"));today=pd.Timestamp(as_of or pd.Timestamp.now(tz="UTC"))
    if today.tzinfo is None:today=today.tz_localize("UTC")
    today = today.tz_convert("Europe/London").tz_localize(None).normalize()
    complete = completed_manager_weeks(weeks)
    dates = calendar if calendar is not None else weeks
    date_col = ("first_kickoff" if "first_kickoff" in dates else
                next((c for c in ("period_completed_at", "completed_at") if c in dates), None) if calendar is None else None)
    dated = dates[["period", date_col]].assign(_date=pd.to_datetime(
        dates[date_col], utc=True, errors="coerce").dt.tz_convert("Europe/London").dt.tz_localize(None)) if date_col else pd.DataFrame(columns=["period", "_date"])
    if not complete.empty:
        provisional = complete.get("source_coverage", pd.Series("", index=complete.index)).str.startswith(
            "Provisional Fantrax scoring", na=False)
        complete = complete.loc[~provisional]
    output = []
    for award in config.get("manager_of_month", []):
        start = pd.Timestamp(award["start_date"])
        end = pd.Timestamp(award["end_date"]) + pd.Timedelta(days=1)
        expected = set(pd.to_numeric(dated.loc[dated._date.between(start, end, inclusive="left"), "period"]).dropna().astype(int)) if not dated.empty else set()
        part = complete.loc[complete["period"].isin(expected)].copy() if "period" in complete else complete.copy()
        counted = sorted(set(part.get("period", [])))
        leaderboard = []
        leaders = []
        if not part.empty:
            grouped = _monthly_rankings(part)
            leaderboard = grouped.reset_index().to_dict("records")
            fields = ["wins", "draws", "losses", "points"]
            leaders = grouped.loc[grouped[fields].eq(grouped.iloc[0][fields]).all(axis=1)].reset_index().to_dict("records")
        closed = today >= end
        verified = calendar is not None and bool(expected) and expected == set(counted)
        state = ("complete" if verified else "awaiting scoring") if closed else ("in progress" if today >= start else "upcoming")
        output.append({**award, "current": start <= today < end, "completion_state": state,
                       "current_leaders": leaders, "leaderboard": leaderboard,
                       "winner": leaders if closed and verified else None,
                       "included_completed_gws": counted, "expected_gameweeks": sorted(expected)})
    return output


def configured_manager_of_month(weeks, *, as_of=None, config_path=None, calendar=None):
    return next((award for award in manager_of_month_awards(
        weeks, as_of=as_of, config_path=config_path, calendar=calendar) if award["current"]), None)


LIVE_TABLE_COLUMNS=("Rank","Team","Movement","Record","Form","Pts / GW","Ghost / GW","Efficiency","Lineup Changes")


def active_ghost_per_gameweek(weeks, active_weekly):
    """Rate only when every included week has complete active-lineup evidence."""
    required = {"manager_id", "period", "fantrax_player_id", "period_complete",
                "active_start", "fantrax_points", "ghost_points"}
    if weeks.empty or not required.issubset(active_weekly):
        return pd.NA
    selected = active_weekly.loc[active_weekly.period_complete.eq(True)
        & active_weekly.active_start.eq(True) & active_weekly.period.isin(weeks.period)]
    if selected.empty or selected.duplicated(["period", "fantrax_player_id"]).any():
        return pd.NA
    if not pd.to_numeric(selected.ghost_points, errors="coerce").notna().all():
        return pd.NA
    score_field = "fantasy_points" if "fantasy_points" in weeks else "total_score"
    official = weeks.set_index("period")[score_field]
    played = pd.to_numeric(selected.fantrax_points, errors="coerce")
    if official.index.has_duplicates or not played.notna().all():
        return pd.NA
    active_scores = played.groupby(selected.period).sum()
    if set(active_scores.index) != set(official.index) or not (active_scores - official).abs().le(.01).all():
        return pd.NA
    return pd.to_numeric(selected.ghost_points).sum() / len(official)


def covered_active_ghost(weeks, active_weekly):
    """Apply the existing reconciliation gate independently to each manager-week."""
    verified = {}
    groups = dict(tuple(active_weekly.groupby("period"))) if "period" in active_weekly else {}
    for period, week in weeks.groupby("period") if "period" in weeks else ():
        if period in groups:
            total = active_ghost_per_gameweek(week, groups[period])
            if pd.notna(total):
                verified[int(period)] = float(total)
    return verified


def compact_league_table(summary:pd.DataFrame,weeks:pd.DataFrame,*,active_weekly=None)->pd.DataFrame:
    rows=[];forms=[];ghost_coverage=[];complete=completed_manager_weeks(weeks)
    for manager in summary.to_dict("records"):
        manager_id=str(manager.get("manager_id"));own=complete[complete.get("manager_id",pd.Series(index=complete.index,dtype=object)).astype(str).eq(manager_id)] if not complete.empty else complete
        periods=own["period"].nunique() if not own.empty else 0
        ghost=pd.to_numeric(own.get("ghost_points"),errors="coerce") if "ghost_points" in own else pd.Series(dtype=float);ghost_rate=ghost.sum()/periods if periods and len(ghost)==len(own) and ghost.notna().all() else pd.NA
        if active_weekly is not None:
            active_ids = active_weekly.get("manager_id", pd.Series("",index=active_weekly.index)).astype(str)
            verified = covered_active_ghost(own, active_weekly.loc[active_ids.eq(manager_id)])
            numerator = sum(verified.values())
            ghost_rate = numerator / len(verified) if verified else pd.NA
            ghost_coverage.append((tuple(verified), periods, numerator))
        form = own.loc[own.result.isin(["W", "D", "T", "L"]), ["period", "result"]].tail(5) if "result" in own else pd.DataFrame()
        forms.append(tuple(form.itertuples(index=False, name=None)))
        efficiency=pd.to_numeric(own.get("lineup_efficiency_pct"),errors="coerce").mean() if "lineup_efficiency_pct" in own and own["lineup_efficiency_pct"].notna().all() and not own.empty else pd.NA
        transitions=own.sort_values("period").iloc[1:] if not own.empty else own
        changes=pd.to_numeric(transitions["lineup_changes"],errors="coerce").sum() if "lineup_changes" in transitions and not transitions.empty and transitions["lineup_changes"].notna().all() else pd.NA
        def count(key:str)->int:
            value=pd.to_numeric(manager.get(key),errors="coerce");return 0 if pd.isna(value) else int(value)
        record=f"{count('wins')}-{count('draws')}-{count('losses')}"
        rows.append({"Rank":manager.get("current_rank"),"Team":manager.get("fantasy_team_name") or manager.get("manager_name"),"Movement":manager.get("movement","\u2014"),"Record":record,"Form":manager.get("current_form") if periods else pd.NA,"Pts / GW":pd.to_numeric(manager.get("average_weekly_score"),errors="coerce") if periods else pd.NA,"Ghost / GW":ghost_rate,"Efficiency":efficiency,"Lineup Changes":changes})
    table = pd.DataFrame(rows,columns=LIVE_TABLE_COLUMNS)
    table.attrs["form_gameweeks"] = forms
    table.attrs["ghost_coverage"] = ghost_coverage
    return table


def player_leaderboards(weekly:pd.DataFrame,*,include_live:bool=False)->dict[str,pd.DataFrame]:
    """Top-three current player facts, including an explicitly live period."""
    names=("Golden Boot","Playmaker","Golden Glove","Highest Weekly Points")
    if weekly.empty:return {name:pd.DataFrame() for name in names}
    frame=weekly.copy()
    if not include_live and "period_complete" in frame:frame=frame[frame.period_complete.fillna(False).astype(bool)]
    if frame.empty:return {name:pd.DataFrame() for name in names}
    player="player_name" if "player_name" in frame else "canonical_name";manager=next((column for column in ("fantasy_team_name","manager_name") if column in frame),None)
    def season(metric:str,label:str)->pd.DataFrame:
        if metric not in frame:return pd.DataFrame()
        groups=[player]+([manager] if manager else []);result=frame.assign(_value=pd.to_numeric(frame[metric],errors="coerce")).groupby(groups,as_index=False)["_value"].sum(min_count=1).dropna().sort_values(["_value",player],ascending=[False,True],kind="stable")
        result["Rank"]=result["_value"].rank(method="min",ascending=False).astype(int);result["Tie Count"]=result.groupby("_value")["_value"].transform("size");result=result[result["Rank"].le(3)].head(3).reset_index(drop=True)
        rename={player:"Player","_value":label};rename.update({manager:"Manager"} if manager else {});return result.rename(columns=rename)
    points=frame.assign(_value=pd.to_numeric(frame.get("fantrax_points",frame.get("fantasy_points")),errors="coerce"),_period=pd.to_numeric(frame.get("period"),errors="coerce")).dropna(subset=["_value","_period"]).sort_values(["_value",player],ascending=[False,True],kind="stable");points["Rank"]=points["_value"].rank(method="min",ascending=False).astype(int);points["Tie Count"]=points.groupby("_value")["_value"].transform("size");points=points[points.Rank.le(3)].head(3).reset_index(drop=True)
    point_columns=["Rank",player]+([manager] if manager else [])+["_period","_value","Tie Count"];rename={player:"Player","_period":"GW","_value":"Fantasy Points"};rename.update({manager:"Manager"} if manager else {});points=points[point_columns].rename(columns=rename)
    return {"Golden Boot":season("goals","Goals"),"Playmaker":season("assists","Assists"),"Golden Glove":season("clean_sheets","Clean Sheets"),"Highest Weekly Points":points}


def manager_active_season_totals(active_weekly:pd.DataFrame)->pd.DataFrame:
    """Cumulative completed-period production attributed to its historical manager."""
    columns=("season_id","manager_id","manager_name","fantasy_team_name","periods_counted","active_starts","goals","assists","clean_sheets","ghost_points")
    if active_weekly.empty:return pd.DataFrame(columns=columns)
    frame=active_weekly.copy()
    if "period_complete" in frame:frame=frame[frame.period_complete.fillna(False).astype(bool)]
    if "active_start" in frame:frame=frame[frame.active_start.fillna(False).astype(bool)]
    frame=frame[frame.get("manager_id",pd.Series(index=frame.index,dtype=object)).notna()]
    if frame.empty:return pd.DataFrame(columns=columns)
    keys=[column for column in ("season_id","manager_id") if column in frame]
    for metric in ("goals","assists","clean_sheets","ghost_points"):frame[metric]=pd.to_numeric(frame.get(metric),errors="coerce")
    grouped=frame.groupby(keys,dropna=False)
    result=grouped.agg(periods_counted=("period","nunique"),active_starts=("fantrax_player_id","size"),goals=("goals",lambda values:values.sum(min_count=1)),assists=("assists",lambda values:values.sum(min_count=1)),clean_sheets=("clean_sheets",lambda values:values.sum(min_count=1)),ghost_points=("ghost_points",lambda values:values.sum(min_count=len(values)))).reset_index()
    labels=frame.sort_values("period",kind="stable").groupby(keys,dropna=False).tail(1)[[*keys,*[c for c in ("manager_name","fantasy_team_name") if c in frame]]]
    result=result.merge(labels,on=keys,how="left")
    if "season_id" not in result:result["season_id"]=pd.NA
    if "fantasy_team_name" not in result:result["fantasy_team_name"]=result.get("manager_name")
    return result.reindex(columns=columns).sort_values("manager_id",kind="stable").reset_index(drop=True)


def manager_award_leaderboards(totals:pd.DataFrame,*,display_limit:int=3)->dict[str,pd.DataFrame]:
    """Competition-ranked manager awards with compact, disclosed large ties."""
    awards={"Golden Boot":("goals","Goals"),"Playmaker":("assists","Assists"),"Golden Glove":("clean_sheets","Clean Sheets"),"Ghost King":("ghost_points","Ghost Points")};output={}
    for label,(metric,display) in awards.items():
        if totals.empty or metric not in totals:output[label]=pd.DataFrame();continue
        frame=totals.assign(_value=pd.to_numeric(totals[metric],errors="coerce")).dropna(subset=["_value"]).copy()
        frame["Rank"]=frame["_value"].rank(method="min",ascending=False).astype(int);frame["Tie Count"]=frame.groupby("_value")["_value"].transform("size")
        frame=frame[frame.Rank.le(3)].sort_values(["Rank","manager_name","manager_id"],kind="stable")
        selected=frame.head(display_limit).copy();selected["Hidden Ties"]=(selected["Tie Count"]-selected.groupby(["Rank","_value"])["manager_id"].transform("size")).clip(lower=0)
        output[label]=selected[["Rank","manager_id","manager_name","fantasy_team_name","_value","Tie Count","Hidden Ties"]].rename(columns={"manager_name":"Manager","fantasy_team_name":"Fantasy Team","_value":display}).reset_index(drop=True)
    return output

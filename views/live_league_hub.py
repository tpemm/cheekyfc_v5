"""Concise 2026/27 League Hub using registered live datasets only."""
from __future__ import annotations
from typing import Any
from html import escape
import numpy as np
import pandas as pd
import streamlit as st

from components.presentation import SHARED_COMPONENT_CSS, page_header, section_header
from core.models.data_result import DataStatus
from core.services.data_manager import DataManager,DatasetNotFoundError,DatasetValidationError,UnsupportedFormatError
from core.services.season_manager import SeasonManager
from fantrax.live.league_analytics import (
    build_live_league_summary,compact_league_table,jester_awards,official_award_weeks,
    first_league_kickoffs,manager_of_month_awards,monthly_race_preview,league_highlights,manager_active_season_totals,manager_award_leaderboards,scoring_frames,
)
from fantrax.live.league_lineups import manager_performance_weeks
from fantrax.live.current_state import get_current_state, freshness_caption, overlay_current_standings

LIVE_DATASET_KEYS=("league_teams","league_standings","weekly_matchups","manager_week_summary","cup_configuration","cup_matchups","league_active_player_weekly","current_player_weekly","team_matches")
HEADLINE_CARD_CSS="""<style>.hub-headline-card{min-height:112px;height:100%;display:flex;flex-direction:column;justify-content:flex-start}.hub-headline-card .ft-kpi-value{font-size:1.15rem}.hub-leaderboard{min-height:165px}.hub-leader-row{display:grid;grid-template-columns:1.2rem 1fr auto;gap:.35rem;padding:.3rem 0;border-bottom:1px solid var(--ft-border);font-size:.78rem}.hub-leader-row:first-of-type{font-weight:800}</style>"""

HUB_POLISH_CSS = """<style>
.hub-season{display:grid;gap:.2rem;margin:0 0 .4rem}
.hub-season h1{font-size:clamp(1.5rem,4vw,2.2rem);margin:0;padding:0}
.hub-season small,.hub-defending{font-size:.82rem;color:var(--ft-muted,#526475)}
.hub-season small{margin-left:.08em;font-weight:600;white-space:nowrap}
.hub-defending{line-height:1.35}
.st-key-hub_home_cards [data-testid="stHorizontalBlock"]{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:.75rem}
.st-key-hub_home_cards [data-testid="stColumn"]{width:100%;min-width:0}
.st-key-hub_home_cards button,.hub-cup{width:100%;height:126px;padding:11px 13px;border:1px solid var(--ft-border,#d4dde5);
  border-radius:.75rem;background:var(--ft-card,#fff);color:inherit;text-align:left;box-sizing:border-box}
.st-key-hub_home_cards button{position:relative;display:block!important}
.st-key-hub_home_cards button [data-testid="stMarkdownContainer"]{position:absolute;inset:11px 13px auto;width:auto!important;max-width:none;margin:0!important;text-align:left}
.st-key-hub_home_cards button p,.hub-cup p{margin:0 0 .22rem;line-height:1.22}
.hub-cup p,.st-key-hub_home_cards button p{font-size:.84rem}
.st-key-hub_home_cards button p:first-child,.hub-cup p:first-child{margin-bottom:.48rem;font-size:1rem}
.st-key-hub_home_cards button p:first-child strong{font-size:inherit}
.st-key-hub_home_cards button:is([data-testid]):has(p:nth-child(3):last-child) p:nth-child(3) strong{font-size:1.25rem;color:var(--ft-text,inherit)}
.hub-award-row{display:flex;align-items:center;justify-content:space-between;gap:.65rem;padding:.43rem .1rem;border-bottom:1px solid var(--ft-border,#d4dde5);font-size:.9rem}
.hub-award-row small,.hub-award-meta{display:block;color:var(--ft-muted,#526475);font-size:.77rem}
.hub-award-row strong{overflow-wrap:anywhere}
.hub-award-value{flex:none;white-space:nowrap;font-variant-numeric:tabular-nums;font-size:1.12rem;font-weight:800}
.hub-award-feature{padding:.65rem .7rem;border-left:3px solid #287b79;background:rgba(40,123,121,.08);border-radius:.35rem}
.hub-award-feature .hub-award-value{font-size:1.4rem}
.hub-award-section{margin:.85rem 0 .2rem;font-size:.95rem}
.hub-award-meta{margin:.2rem 0 .35rem}
.hub-month-calendar{font-size:.81rem}
.hub-month-calendar [role="row"]{display:grid;grid-template-columns:1.1fr 1.15fr .65fr .82fr;gap:.35rem;padding:.32rem 0;border-bottom:1px solid var(--ft-border,#d4dde5)}
.hub-month-calendar [role="row"] > :last-child{text-align:right}
.hub-month-calendar small{display:block;color:var(--ft-muted,#526475)}
.hub-schedule-row{display:flex;justify-content:space-between;gap:.5rem;padding:.23rem 0;border-bottom:1px solid var(--ft-border,#d4dde5);font-size:.82rem}
.hub-schedule-row span{white-space:nowrap;color:var(--ft-muted,#526475)}
.st-key-hub_home_cards button:hover{border-color:#176b87;background:#eef5f8}
.st-key-hub_home_cards button::after{content:"›";position:absolute;right:10px;top:8px;color:#4c7476;font-size:1.05rem;pointer-events:none}
.st-key-hub_home_cards button [data-testid="stMarkdownContainer"]{right:22px}
.st-key-hub_award_monthly p:nth-child(n+4){color:var(--ft-muted,#526475);font-size:.78rem}
.hub-award-zero .hub-award-value{color:var(--ft-muted,#526475);font-size:.91rem;font-weight:500}
.hub-jester-round{font-size:.77rem;color:var(--ft-muted,#526475);white-space:nowrap}
.hub-jester-history .hub-award-row{display:grid;grid-template-columns:3.5rem minmax(0,1fr) auto}
.hub-jester-columns{font-size:.77rem;color:var(--ft-muted,#526475)}
.hub-award-value{text-align:right}
[data-testid="stDialog"] > div:has(> [role="dialog"] .hub-dialog-body){--hub-dialog-width:600px;width:min(var(--hub-dialog-width), calc(100vw - 24px))!important;max-width:calc(100vw - 24px)!important;margin-inline:auto!important}
[data-testid="stDialog"] > div:has(> [role="dialog"] .hub-dialog-monthly){--hub-dialog-width:760px}
[role="dialog"]:has(.hub-dialog-body){width:100%!important}
[role="dialog"]:has(.hub-dialog-body) > h2{padding-block:16px 4px}
[role="dialog"]:has(.hub-dialog-body) > div:has(.hub-dialog-body){padding-top:.25rem}
[role="dialog"]:has(.hub-dialog-body) > button[aria-label="Close"]{top:16px}
.hub-dialog-body{max-height:calc(100dvh - 150px);overflow-y:auto;overscroll-behavior:contain;scrollbar-gutter:stable;padding-right:.35rem}
@media(max-width:600px){.hub-jester-history .hub-award-row{grid-template-columns:minmax(0,1fr) auto;column-gap:.5rem;row-gap:0}.hub-jester-history .hub-jester-columns{display:none}.hub-jester-history .hub-jester-round{grid-column:1;grid-row:2}.hub-jester-history .hub-award-value{grid-column:2;grid-row:1 / span 2}}
.hub-score{display:grid;grid-template-columns:minmax(0,1fr) auto minmax(0,1fr);gap:clamp(.55rem,2vw,1.4rem);align-items:center;
  border-bottom:1px solid var(--ft-border,#d4dde5);padding:.45rem .2rem;font-size:.9rem}
.hub-score-team:first-child{text-align:right}
.hub-score-team:last-child{text-align:left}
.hub-score-team{overflow-wrap:anywhere}
.hub-score-value{text-align:center;font-weight:800;font-variant-numeric:tabular-nums;white-space:nowrap}
.hub-score-winner{font-weight:750}
.hub-score-winner [aria-label="winner"]{color:#287b79;display:inline-block;margin-inline:.3em}
.hub-calendar{width:100%;border-collapse:collapse;font-size:.88rem}
.hub-calendar th,.hub-calendar td{text-align:left;vertical-align:top;padding:.55rem;border-bottom:1px solid var(--ft-border,#d4dde5)}
.hub-month-calendar th:nth-child(3),.hub-month-calendar td:nth-child(3){white-space:nowrap}
.hub-calendar small{display:block;color:var(--ft-muted,#526475);margin-top:.2rem}
@media(max-width:850px){.st-key-hub_home_cards [data-testid="stHorizontalBlock"]{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:600px){.st-key-hub_home_cards button,.hub-cup{height:145px;padding:9px 11px}.st-key-hub_home_cards button [data-testid="stMarkdownContainer"]{inset:9px 11px auto}.hub-award-row{padding-block:.32rem}.hub-award-section{margin-top:.65rem}}
@media(max-width:340px){.st-key-hub_home_cards [data-testid="stHorizontalBlock"]{grid-template-columns:minmax(0,1fr)}}
</style>"""

def movement_style(value:Any)->str:
    text=str(value)
    if text.startswith("\u25b2"):return "color: #16a34a; font-weight: 700"
    if text.startswith("\u25bc"):return "color: #dc2626; font-weight: 700"
    return ""


def form_presentation(value:Any, gameweeks=())->str:
    if gameweeks:
        labels = {"W":"Win", "D":"Draw", "T":"Draw", "L":"Loss"}
        return " ".join(
            f'<span class="hub-form hub-form-{("D" if result == "T" else result).lower()}" '
            f'title="GW{int(period)} · {labels[result]}" aria-label="GW{int(period)} {labels[result]}">'
            f'{"D" if result == "T" else result}</span>' for period, result in gameweeks)
    if pd.isna(value):return ""
    badges=[]
    for token in str(value).split():
        letter="D" if token=="T" else token
        badges.append(f'<span class="hub-form hub-form-{letter.lower()}">{letter}</span>' if letter in {"W","L","D"} else escape(letter))
    return " ".join(badges)


TABLE_HELP={
    "Pts / GW":"Average Fantrax fantasy points scored per included gameweek.",
    "Ghost / GW":"Average Ghost Points over verified active-lineup gameweeks. Ghost Points are Fantrax points excluding points generated by Goals, Assists, and Clean Sheets.",
    "Efficiency":"Actual active-lineup Fantrax points as a percentage of the optimal eligible XI score.",
    "Lineup Changes":"Number of active-lineup changes between consecutive included gameweeks. The first gameweek has no prior lineup and is excluded.",
    "Movement":"Change in league-table position from the previous included gameweek.",
    "Form":"Most recent league matchup results, ordered from oldest to newest within the displayed form window.",
}
TABLE_WIDTHS={"Rank":"42px","Team":"200px","Movement":"82px","Record":"70px","Form":"150px",
              "Pts / GW":"90px","Ghost / GW":"96px","Efficiency":"94px","Lineup Changes":"120px"}
TABLE_CSS="""<style>
.hub-table-wrap{overflow-x:auto}
.hub-table-wrap table{border-collapse:collapse;width:auto;font-size:.9rem}
.hub-table-wrap th,.hub-table-wrap td{padding:8px 10px;border-bottom:1px solid var(--ft-border);white-space:nowrap;text-align:right}
.hub-table-wrap th:nth-child(2),.hub-table-wrap td:nth-child(2){text-align:left;white-space:normal;min-width:180px}
.hub-table-wrap th[scope=col]{font-weight:600}
.hub-form{display:inline-flex;align-items:center;justify-content:center;width:22px;height:24px;border-radius:5px;font-size:.8rem;font-weight:700;margin-right:2px}
.hub-form:last-child{outline:2px solid #287b79;outline-offset:1px}
.hub-form-cue{font-size:.69rem;color:var(--ft-muted,#526475);font-weight:500;margin-left:.45rem}
.hub-form-w{background:#dcfce7;color:#166534;border:1px solid #86efac}
.hub-form-l{background:#fee2e2;color:#991b1b;border:1px solid #fca5a5}
.hub-form-d{background:#fef3c7;color:#92400e;border:1px solid #fcd34d}
</style>"""


def style_league_table(table:pd.DataFrame):
    styled=table.copy().style.format(escape="html",na_rep="—").map(movement_style,subset=["Movement"])
    styled=styled.format(form_presentation,subset=["Form"],na_rep="—")
    for index, gameweeks in zip(table.index, table.attrs.get("form_gameweeks", ())):
        if gameweeks:
            styled.format(lambda value, games=gameweeks: form_presentation(value, games),
                          subset=([index], ["Form"]), na_rep="—")
    for column in ("Pts / GW","Ghost / GW","Efficiency","Lineup Changes"):
        if column not in table:continue
        styled=styled.format("{:.1f}%" if column=="Efficiency" else "{:.1f}",subset=[column],na_rep="—")
    for index, (games, requested, total) in zip(table.index, table.attrs.get("ghost_coverage", ())):
        if not games:
            styled.format(lambda value: "", subset=([index], ["Ghost / GW"]), na_rep="")
            continue
        label = f"{len(games)} of {requested} GWs"
        evidence = f"{total:.1f} Ghost points ÷ {len(games)} verified weeks · " + ", ".join(f"GW{gw}" for gw in games)
        styled.format(lambda value, label=label, evidence=evidence:
                      f'<span title="{escape(evidence, quote=True)}">{value:.1f} <small>{label}</small></span>',
                      subset=([index], ["Ghost / GW"]), na_rep="")
    if "Rank" in table:
        styled=styled.format("{:.0f}",subset=["Rank"],na_rep="—")
    def header(column):
        label=escape(str(column));help_text=TABLE_HELP.get(column)
        if column == "Form":
            label += '<span class="hub-form-cue">Most recent →</span>'
        return f'<span title="{escape(help_text,quote=True)}">{label}</span>' if help_text else label
    return styled.format_index(header,axis=1).hide(axis="index").set_table_styles([
        {"selector":f"th.col{i},td.col{i}","props":[("min-width",TABLE_WIDTHS.get(column,"90px"))]}
        for i,column in enumerate(table.columns)])


def league_table_html(table:pd.DataFrame)->str:
    # Native title tooltips and HTML badges; no JavaScript/tooltip framework.
    return TABLE_CSS+'<div class="hub-table-wrap">'+style_league_table(table).to_html()+'</div>'


def _load(data:DataManager,key:str,season_id:str,namespace:str,ui:Any)->pd.DataFrame:
    try:result=data.load_frame(key,season_id,namespace)
    except DatasetNotFoundError:return pd.DataFrame()
    except (DatasetValidationError,UnsupportedFormatError) as exc:ui.warning(str(exc));return pd.DataFrame()
    if result.status in {DataStatus.MISSING,DataStatus.EMPTY}:return pd.DataFrame()
    return result.data.copy() if isinstance(result.data,pd.DataFrame) else pd.DataFrame()

def _number(value:Any,digits:int=1)->str:
    numeric=pd.to_numeric(pd.Series([value]),errors="coerce").iat[0]
    return "\u2014" if pd.isna(numeric) else f"{numeric:,.{digits}f}"

def _numeric_column(frame:pd.DataFrame,column:str)->pd.Series:
    return pd.to_numeric(frame[column] if column in frame else pd.Series(index=frame.index,dtype=float),errors="coerce")

@st.cache_data(show_spinner=False)
def build_live_hub_model(teams:pd.DataFrame,standings:pd.DataFrame,matchups:pd.DataFrame,weeks:pd.DataFrame)->dict[str,Any]:
    periods=_numeric_column(standings,"period");latest_period=periods.max() if periods.notna().any() else np.nan
    latest=standings[periods.eq(latest_period)].copy() if pd.notna(latest_period) else standings.copy()
    if latest.empty and not teams.empty:latest=teams.rename(columns={"manager_name":"manager","fantasy_team_name":"team"}).copy();latest["rank"]=pd.NA
    identities=teams.copy()
    if identities.empty:identities=latest.rename(columns={"manager":"manager_name","team":"fantasy_team_name","rank":"current_rank"})
    seed=latest.rename(columns={"rank":"current_rank","manager":"manager_name","team":"fantasy_team_name","fantasy_points_for":"points_for","fantasy_points_against":"points_against"})
    summary=build_live_league_summary(identities,latest,weeks,seed);scoring,history=scoring_frames(weeks)
    highlights=[(item["label"],item["value"],item["detail"]) for item in league_highlights(weeks,matchups) if item["label"] in {"Highest Score","Lowest Score","Closest Match","Biggest Blowout"}]
    managers=pd.DataFrame({"manager":summary.get("manager_name",pd.Series(dtype=object)),"average_score_numeric":summary.get("average_weekly_score",pd.Series(dtype=float))})
    return {"standings":latest,"summary":summary,"managers":managers,"highlights":highlights,"position_history":history,"weekly_scoring":scoring}

def _headline(ui:Any,label:str,value:str,detail:str)->None:
    ui.markdown(f'<div class="ft-card hub-headline-card"><div class="ft-label">{label}</div><div class="ft-kpi-value">{value}</div><div class="ft-detail">{detail}</div></div>',unsafe_allow_html=True)


def _games(periods):
    return ", ".join(f"GW{int(period)}" for period in periods) or "None"


def _game_range(periods):
    ordered = sorted(set(int(value) for value in periods))
    if not ordered:
        return ""
    if ordered == list(range(ordered[0], ordered[-1] + 1)) and len(ordered) > 1:
        return f"GW{ordered[0]}–{ordered[-1]}"
    return _games(ordered)


def displayed_jesters(counts):
    """Count all displayed weekly outcomes, including the current provisional awards."""
    shown = counts.copy()
    shown["gameweeks"] = [
        sorted(set(confirmed) | set(provisional))
        for confirmed, provisional in zip(counts.gameweeks, counts.provisional_gameweeks)
    ]
    shown["count"] = shown.gameweeks.map(len)
    return shown.sort_values(["count", "manager_name"], ascending=[False, True], kind="stable")


def monthly_card_values(current):
    if current is None:
        return ["No active race"]
    top = current["leaderboard"][:3]
    return [f"{i}. {row['manager_name']}" for i, row in enumerate(top, 1)] or ["No eligible results yet"]


def _calendar_html(awards):
    lines = []
    for award in awards:
        winners = award["winner"] or ()
        names = "<br>".join(escape(str(row["manager_name"])) for row in winners)
        records = "<br>".join(f"{int(row['wins'])}–{int(row['draws'])}–{int(row['losses'])}" for row in winners)
        totals = "<br>".join(_number(row["points"]) for row in winners)
        period = escape(str(award["label"]))
        games = escape(_game_range(award["expected_gameweeks"]))
        lines.append(f"<div role='row'><strong role='rowheader'>{period}<small>{games}</small></strong>"
                     f"<span role='cell'>{names}</span><span role='cell'>{records}</span>"
                     f"<span role='cell'>{totals}</span></div>")
    headers = "".join(f"<strong role='columnheader'>{label}</strong>"
                      for label in ("Period", "Winner", "W–D–L", "Total points"))
    return ("<div role='table' class='hub-month-calendar' aria-label='Past winners'>"
            f"<div role='row'>{headers}</div>" + "".join(lines) + "</div>")


def _award_row(name, detail, value, *, featured=False, muted=False):
    feature = " hub-award-feature" if featured else ""
    if muted:
        feature += " hub-award-zero"
    return (
        f'<div class="hub-award-row{feature}"><div><strong>{escape(str(name))}</strong>'
        f'<small>{escape(detail)}</small></div><span class="hub-award-value">'
        f'{escape(value)}</span></div>'
    )


def _jester_count(count):
    return f"{count} Jester" if count == 1 else f"{count} Jesters"


def _latest_jester_row(row, newest):
    feature = " hub-award-feature" if row.period == newest else ""
    return (
        f'<div class="hub-award-row{feature}"><span class="hub-jester-round">GW{row.period}</span>'
        f'<strong>{escape(str(row.manager_name))}</strong>'
        f'<span class="hub-award-value">{_number(row.weekly_score)} pts</span></div>'
    )


def latest_monthly_winner(awards):
    award = max((award for award in awards if award["winner"]),
                key=lambda award: award["end_date"], default=None)
    if award is None:
        return ""
    names = ", ".join(str(row["manager_name"]) for row in award["winner"])
    return f"{award['label']} Manager of the Month: {names}"


def _show_award(ui, key, title, history, counts, awards, current):
    @ui.dialog(title, width="large")
    def details():
        if key == "latest":
            newest = history.period.max() if not history.empty else None
            rows = ""
            if newest is not None:
                rows = ('<div class="hub-jester-history"><div class="hub-award-row hub-jester-columns">'
                        '<span>Gameweek</span><span>Manager</span><span>Score</span></div>'
                        + "".join(_latest_jester_row(row, newest) for row in history.itertuples()) + "</div>")
        elif key == "leader":
            rows = "".join(
                _award_row(row.manager_name, _games(row.gameweeks), _jester_count(row.count),
                           featured=i == 0, muted=row.count == 0)
                for i, row in enumerate(counts.itertuples())
            )
        else:
            rows = ""
            if current:
                status = " · Provisional" if current["provisional"] else ""
                label = escape(current["label"])
                games = escape(_game_range(current["expected_gameweeks"]))
                rows = f'<h3 class="hub-award-section">Current · {label} · {games}{status}</h3>'
                if current["leaderboard"]:
                    games = escape(_games(current["preview_gameweeks"]))
                    rows += f'<p class="hub-award-meta">Gameweeks in preview · {games}</p>'
                    rows += "".join(
                        _award_row(f"{i}. {row['manager_name']}",
                                   f"{row['wins']}–{row['draws']}–{row['losses']}",
                                   f"{_number(row['points'])} pts", featured=i == 1)
                        for i, row in enumerate(current["leaderboard"][:3], 1)
                    )
                else:
                    rows += '<p class="hub-award-meta">No eligible results yet</p>'
            past = [award for award in awards if award["completion_state"] in {"complete", "awaiting scoring"}]
            schedule = [award for award in awards if award["completion_state"] == "upcoming"]
            if past:
                rows += '<h3 class="hub-award-section">Past winners</h3>' + _calendar_html(past)
            if schedule:
                rows += '<h3 class="hub-award-section">Upcoming schedule</h3>'
                rows += "".join(
                    f'<div class="hub-schedule-row"><strong>{escape(award["label"])}</strong>'
                    f'<span>{escape(_game_range(award["expected_gameweeks"]))}</span></div>'
                    for award in schedule
                )
        if rows:
            ui.html(f'<div class="hub-dialog-body hub-dialog-{key}" tabindex="0" aria-label="Award details">{rows}</div>')
        else:
            ui.info("No eligible results yet.")

    details()


def _render_award_cards(ui, history, counts, awards, cup, award_weeks):
    latest = history.loc[history.period.eq(history.period.max())] if not history.empty else history
    latest_name = ", ".join(latest.manager_name.astype(str)) if not latest.empty else "Not awarded yet"
    latest_score = f"{_number(latest.weekly_score.iat[0])} pts" if not latest.empty else ""
    shown = displayed_jesters(counts)
    leaders = shown.loc[shown["count"].gt(0) & shown["count"].eq(shown["count"].max())]
    leader_name = ", ".join(leaders.manager_name.astype(str)) if not leaders.empty else "Not awarded yet"
    leader_count = _jester_count(int(leaders["count"].iat[0])) if not leaders.empty else ""
    current = monthly_race_preview(next((award for award in awards if award["current"]), None), award_weeks)
    monthly = [f"Current · {current['label']}"] if current else []
    if current and current["provisional"]:
        monthly[0] += " · Provisional"
    rankings = monthly_card_values(current)
    if current and current["leaderboard"]:
        rankings[0] = f"**{rankings[0]}**"
    monthly.extend(rankings)
    cards = (
        ("latest", "Latest Jester", [latest_name, f"**{latest_score}**" if latest_score else ""]),
        ("leader", "Jester Leader", [leader_name, f"**{leader_count}**" if leader_count else ""]),
        ("monthly", "Manager of the Month", monthly),
    )
    with ui.container(key="hub_home_cards"):
        columns = ui.columns(4, gap="small")
        for column, (key, title, lines) in zip(columns, cards):
            label = "\n\n".join([f"**{title}**", *(line for line in lines if line)])
            if column.button(label, key=f"hub_award_{key}", width="stretch"):
                _show_award(ui, key, title, history, shown, awards, current)
        columns[3].markdown(f'<div class="hub-cup"><p><strong>Cup Status</strong></p>'
                            f'<p><strong>{escape(cup[0])}</strong></p><p>{escape(cup[1])}</p></div>', unsafe_allow_html=True)


def hub_period(weeks, live_state):
    score = "fantasy_points" if "fantasy_points" in weeks else "total_score"
    represented = _numeric_column(weeks.loc[_numeric_column(weeks, score).notna()], "period").dropna()
    if not represented.empty:
        return int(represented.max())
    active = live_state.get("current_period") if live_state.get("healthy") else None
    return int(active) if active is not None else None


def _score_rows(matchups, *, completed):
    rows = []
    for game in matchups.itertuples():
        home, away = pd.to_numeric(game.home_score, errors="coerce"), pd.to_numeric(game.away_score, errors="coerce")
        has_scores = completed and pd.notna(home) and pd.notna(away)
        def team(name, wins):
            label = escape(str(name))
            return f'<strong class="hub-score-winner">{label} <span aria-label="winner">✓</span></strong>' if wins else label
        rows.append(f'<div class="hub-score"><span class="hub-score-team">{team(game.home_manager, has_scores and home > away)}</span>'
                    f'<span class="hub-score-value">{_number(home)} – {_number(away)}</span>'
                    f'<span class="hub-score-team">{team(game.away_manager, has_scores and away > home)}</span></div>')
    return "".join(rows)


def _manager_award(ui:Any,label:str,frame:pd.DataFrame)->None:
    rows=[]
    for _,row in frame.iterrows():
        metric=next(column for column in frame.columns if column not in {"Rank","manager_id","Manager","Fantasy Team","Tie Count","Hidden Ties"});detail=f"{_number(row[metric],1 if metric=='Ghost Points' else 0)} {metric.lower()}"
        rows.append(f'<div class="hub-leader-row"><span>{int(row["Rank"])}.</span><span>{row["Manager"]}</span><span>{detail}</span></div>')
    hidden=int(pd.to_numeric(frame.get("Hidden Ties"),errors="coerce").max()) if not frame.empty else 0
    if hidden:rows.append(f'<div class="ft-detail">+{hidden} tied</div>')
    body="".join(rows) if rows else '<div class="ft-detail">Not available yet</div>'
    ui.markdown(f'<div class="ft-card hub-leaderboard"><div class="ft-label">{label}</div>{body}</div>',unsafe_allow_html=True)

def render(season_id:str,*,data_manager:DataManager|None=None,season_manager:SeasonManager|None=None,ui:Any=st)->None:
    seasons=season_manager or SeasonManager();namespace=seasons.resolve_namespace(season_id);data=data_manager or DataManager(season_manager=seasons)
    ui.markdown(SHARED_COMPONENT_CSS+HEADLINE_CARD_CSS,unsafe_allow_html=True)
    ui.html(HUB_POLISH_CSS)
    frames={key:_load(data,key,season_id,namespace,ui) for key in LIVE_DATASET_KEYS}
    if frames["league_standings"].empty and frames["league_teams"].empty:ui.info("Live league data is not available yet.");return
    live_state=get_current_state()
    if not live_state["teams"].empty:frames["league_teams"]=live_state["teams"].copy()
    if not live_state["standings"].empty:frames["league_standings"]=live_state["standings"].copy()
    weeks=manager_performance_weeks(frames["manager_week_summary"],frames["current_player_weekly"])
    current_period = hub_period(weeks, live_state)
    heading = f"Cheeky FC Season 2: GW {current_period}" if current_period else "Cheeky FC Season 2"
    total = "<small>/38</small>" if current_period else ""
    model=build_live_hub_model(frames["league_teams"],frames["league_standings"],frames["weekly_matchups"],weeks)
    model["summary"]=overlay_current_standings(model["summary"],live_state["standings"])
    ids = frames["league_teams"].get("manager_id", pd.Series(dtype=str))
    award_weeks = official_award_weeks(weeks, frames["weekly_matchups"], ids)
    jesters, counts = jester_awards(award_weeks)
    monthly = manager_of_month_awards(award_weeks, calendar=first_league_kickoffs(frames["team_matches"]))
    last_winner = latest_monthly_winner(monthly)
    award_line = f'<div class="hub-defending">{escape(last_winner)}</div>' if last_winner else ""
    ui.html(f'<header class="hub-season"><h1>{heading}{total}</h1>'
            '<div class="hub-defending">🏆 25/26 winner: Oscar Berkshire</div>'
            f'{award_line}</header>')
    ui.caption(freshness_caption(live_state))
    cfg=frames["cup_configuration"].iloc[0] if not frames["cup_configuration"].empty else pd.Series(dtype=object);cup_value="Seeding" if frames["cup_matchups"].empty else "Opening Round";opening=int(cfg.get("opening_round_week")) if pd.notna(cfg.get("opening_round_week")) else 22;byes=int(cfg.get("byes")) if pd.notna(cfg.get("byes")) else 4;cup_detail=f"1st Round: GW{opening} \u00b7 Top {byes} get byes"
    _render_award_cards(ui, jesters, counts, monthly, (cup_value, cup_detail), award_weeks)
    section_header(ui,"League Table")
    table=compact_league_table(model["summary"],weeks,active_weekly=frames["league_active_player_weekly"])
    ui.markdown(league_table_html(table),unsafe_allow_html=True)
    current_matchups=frames["weekly_matchups"][pd.to_numeric(frames["weekly_matchups"].get("period"),errors="coerce").eq(current_period)].copy() if current_period else pd.DataFrame()
    completed=not current_matchups.empty and current_matchups.get("status",pd.Series(index=current_matchups.index,dtype=object)).astype(str).str.lower().isin({"completed","complete","final"}).all()
    provisional = bool(current_period and weeks.loc[pd.to_numeric(weeks.period).eq(current_period),
        "source_coverage"].astype(str).str.startswith("Provisional Fantrax scoring").any()) if "source_coverage" in weeks else False
    title = (f"GW{current_period} Provisional Results" if provisional else f"GW{current_period} Results"
             if completed else f"GW{current_period} Live Matchups" if current_period else "Current GW")
    subtitle = ("Reconciled Fantrax scores. Scoring close and correction checks are pending." if provisional
                else "Completed Fantrax results." if completed else "Current Fantrax active-lineup scores. Results remain provisional until the period finalizes.")
    section_header(ui,title,subtitle)
    if current_matchups.empty:ui.info("Current matchup scores are not available yet.")
    else:
        ui.html(_score_rows(current_matchups, completed=completed))
    section_header(ui,"League Highlights")
    ui.caption("Season records across all included completed league gameweeks; provisional results are excluded.")
    highlight_columns=ui.columns(4,gap="small");by_label={label:(value,detail) for label,value,detail in model["highlights"]}
    for column,label in zip(highlight_columns,("Highest Score","Lowest Score","Closest Match","Biggest Blowout")):
        with column:_headline(ui,label,*by_label.get(label,("Not available yet","")))
    with ui.expander("Season Trends", expanded=False):
        scoring_column,position_column=ui.columns(2,gap="large")
        with scoring_column:
            section_header(ui,"Weekly Scoring")
            if not model["weekly_scoring"].empty:ui.line_chart(model["weekly_scoring"],use_container_width=True)
        with position_column:
            section_header(ui,"League Position History")
            if not model["position_history"].empty:
                history=model["position_history"].reset_index().melt("period",var_name="Manager",value_name="Rank").dropna();ui.vega_lite_chart(history,{"mark":{"type":"line","point":True},"encoding":{"x":{"field":"period","type":"ordinal"},"y":{"field":"Rank","type":"quantitative","scale":{"reverse":True}},"color":{"field":"Manager","type":"nominal"},"tooltip":[{"field":"Manager"},{"field":"period"},{"field":"Rank"}]}},use_container_width=True)
    section_header(ui,"Manager Awards","Active XI season totals")
    active = frames["league_active_player_weekly"]
    if {"period_complete", "period"}.issubset(active):
        award_periods = _game_range(active.loc[active.period_complete.eq(True), "period"])
        if award_periods:
            ui.caption(f"Award totals cover {award_periods}. Ghost / GW uses the verified active-lineup weeks shown in each table row.")
    boards=manager_award_leaderboards(manager_active_season_totals(active));columns=ui.columns(4,gap="small")
    for column,label in zip(columns,("Golden Boot","Playmaker","Golden Glove","Ghost King")):
        with column:_manager_award(ui,label,boards[label])

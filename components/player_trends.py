"""Presentation of the shared Player Research Trends records."""
from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

import plotly.graph_objects as go

from components.player_overview import CSS, scope_period_label


CARDS = (
    ("fantasy_points_per_start", "FPts / Start"),
    ("ghost_points_per_start", "Ghost / Start"),
    ("minutes_per_start", "Minutes / Start"),
    ("fantasy_points_per_gw", "FPts / GW"),
    ("starts", "Starts"),
    ("substitute_appearances", "Sub appearances"),
)
ROLES = {"starter": "Start", "substitute": "Sub", "DNP": "DNP", "unused_sub": "Unused sub",
         "unknown": "Unknown"}
QUALITY = {"exact": "Exact", "estimated": "Estimated", "frozen_historical": "Frozen historical"}


def _number(value):
    return "—" if value is None else f"{value:.2f}".rstrip("0").rstrip(".")


def _opponent(fixture):
    club = fixture["opponent_abbreviation"] or fixture["opponent_id"] or "Unknown opponent"
    return f"{club} {fixture['home_away'] or '—'}"


def recent_html(form, playing):
    metrics = {item["metric"]: item for item in form["metrics"]}
    cards = []
    for key, label in CARDS:
        item = metrics[key]
        record = item["recent"]
        delta = item["comparable_difference"]
        detail = f"{delta:+.2f} vs season" if delta is not None else ""
        if key not in {"starts", "substitute_appearances"} and delta is None:
            detail = "Season comparison unavailable"
        if record["status"] not in {"complete", "available"} or record["exactness"] == "estimated":
            detail = " · ".join(filter(None, (detail, "Estimated" if record["exactness"] == "estimated"
                                              else record["status"].capitalize())))
        cards.append(f'<div class="overview-card"><div class="overview-label">{escape(label)}</div>'
                     f'<div class="overview-value">{_number(record["value"])}</div>'
                     f'<div class="overview-detail">{escape(detail)}</div></div>')
    tiles = []
    for row in playing["periods"]:
        status = "Blank" if row["status"] == "blank" else "Unknown"
        children = [f"{_opponent(child)} · {ROLES[child['role']]}" for child in row["fixtures"]] or [status]
        if row["acquisition_status"] == "pending":
            children.append("Scoring pending")
        tiles.append(f'<div class="overview-tile overview-unknown"><b>GW{row["gameweek"]}</b>'
                     + "".join(f'<div class="overview-detail">{escape(text)}</div>' for text in children)
                     + '</div>')
    return ('<div class="overview-kpis">' + "".join(cards) + '</div>'
            '<div class="overview-periods">' + "".join(tiles) + '</div>')


def season_figure(scoring, *, estimates=False, rolling=0, labels=False):
    rows = scoring["periods"]
    weeks = [f"GW{row['gameweek']}" for row in rows]
    totals, ghost, returns, total_only, hover = [], [], [], [], []
    for row in rows:
        total = row["official_total"]
        quality = row["ghost_quality"]
        component = row["exact_ghost"]
        if quality == "frozen_historical":
            component = row["frozen_ghost"]
        elif quality == "estimated" and estimates:
            component = row["estimated_ghost"]
        split = total is not None and component is not None and row["non_ghost_residual"] is not None
        totals.append(total)
        ghost.append(component if split else None)
        returns.append(row["non_ghost_residual"] if split else None)
        total_only.append(total if not split else None)
        opponents = ", ".join(escape(_opponent(fixture)) for fixture in row["fixtures"]) or "Opponent unknown"
        detail = QUALITY[quality] if split else "Official total only" if total is not None else "Scoring unavailable"
        hover.append(f"{opponents}<br>{detail}")
    figure = go.Figure()
    for name, values, color in (("Ghost", ghost, "#214a78"), ("Returns", returns, "#81b7e6"),
                                ("Official total only", total_only, "#8190a1")):
        if any(value is not None for value in values):
            figure.add_bar(name=name, x=weeks, y=values, marker_color=color, customdata=hover,
                           hovertemplate=f"%{{x}} · {name} %{{y:g}}<br>%{{customdata}}<extra></extra>")
    figure.add_scatter(name="Official points", x=weeks, y=totals, mode="markers+text" if labels else "markers",
                       marker={"color":"#278a78", "size":9}, text=[_number(v) if v is not None else "" for v in totals],
                       textposition="top center", customdata=hover,
                       hovertemplate="%{x} · Official %{y:g}<br>%{customdata}<extra></extra>")
    if rolling:
        points = scoring["rolling"][rolling]
        qualified = any(point["value"] is None and point["observed_average"] is not None for point in points)
        values = [point["observed_average"] if qualified else point["value"] for point in points]
        figure.add_scatter(name=f"{rolling}-GW {'observed ' if qualified else ''}rolling avg",
                           x=weeks, y=values, mode="lines+markers", connectgaps=False,
                           line={"color":"#8962a8", "width":2})
    season_mean = scoring["season_average"]["value"]
    reference = scoring["acquired_through_reference"]
    if season_mean is not None:
        figure.add_hline(y=season_mean, line_dash="dot", line_color="#526171", annotation_text="Season avg")
    elif reference:
        figure.add_hline(y=reference["value"], line_dash="dot", line_color="#526171",
                         annotation_text=f"Observed avg · through GW{reference['through_period']}")
    figure.update_layout(barmode="relative", height=410, margin=dict(l=20, r=20, t=26, b=18),
                         legend=dict(orientation="h", y=-0.26), yaxis_title="Fantasy points")
    figure.update_xaxes(type="category", categoryorder="array", categoryarray=weeks, tickmode="array", tickvals=weeks,
                        tickangle=-45 if len(weeks) > 20 else 0)
    return figure


def coverage_text(data_quality):
    metrics = {item["metric"]: item for item in data_quality["metrics"]}
    parts = []
    for key, label in (("official_points", "Official points"), ("ghost", "Ghost evidence")):
        record = metrics[key]
        cutoff = record["last_verified_data_cutoff"]
        date = datetime.fromisoformat(cutoff).astimezone(ZoneInfo("America/Chicago")).strftime("%b %d") if cutoff else None
        detail = (f" · verified GW{record['last_verified_period']} on {date}" if date else " · freshness unknown")
        if record["freshness"] == "stale_evidence_present":
            detail += " · stale evidence flagged"
        parts.append(f"{label}: {record['covered_observations']} covered of {len(record['requested_periods'])} requested GWs{detail}")
    if data_quality["scoring_conflicts"]:
        weeks = sorted({r["gameweek"] for r in data_quality["scoring_conflicts"]})
        parts.append(f"Scoring review: {scope_period_label(weeks)}")
    if "missing" in data_quality["supplemental_inputs"].values():
        parts.append("Supplemental input missing")
    return " | ".join(parts)


def render_trends(ui, research, player_id, *, historical_id=None):
    ui.markdown(CSS, unsafe_allow_html=True)
    season = ui.segmented_control("Trends season", ["2627", "2526"], default="2627",
                                  format_func=lambda s: "2026/27" if s == "2627" else "2025/26",
                                  key="trends_season") or "2627"
    ui.subheader("Recent Form")
    recent = ui.segmented_control("Recent gameweeks", [3, 5, 10], default=5,
                                  format_func=lambda n: f"Last {n}", key="trends_recent") or 5
    selected_id = (historical_id or player_id) if season == "2526" else player_id
    records = research.performance_trends(selected_id, season=season, recent=recent)
    scoring = records["scoring_periods"]
    ui.caption(scope_period_label(records["recent_form"]["context"]["requested_periods"]))
    ui.markdown(recent_html(records["recent_form"], records["playing_time_periods"]), unsafe_allow_html=True)
    ui.subheader("Season Scoring")
    ui.caption(coverage_text(records["data_quality"]))
    rolling_col, estimates_col, labels_col = ui.columns([2, 1, 1])
    rolling = rolling_col.segmented_control("Rolling average", [0, 3, 5, 10], default=0,
                                           format_func=lambda n: "Off" if not n else str(n), key="trends_rolling") or 0
    estimates = estimates_col.toggle("Show estimates", key="trends_estimates")
    labels = labels_col.toggle("Point labels", key="trends_labels")
    if scoring["periods"]:
        ui.plotly_chart(season_figure(scoring, estimates=estimates, rolling=rolling, labels=labels),
                        width="stretch", key="trends_scoring_chart")
        pending = [row["gameweek"] for row in scoring["periods"] if row["official_total"] is None]
        if pending:
            ui.caption(f"No official score: {scope_period_label(pending)}")
    else:
        ui.info("No completed scoring periods in this season.")

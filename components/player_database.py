"""Compact, locally sortable current-player Database table."""
from html import escape
from urllib.parse import urlencode

import pandas as pd

from analytics.players.metric_contracts import finite


SCOUTING = ("Player", "Club", "Position", "Availability", "Form", "GP", "Starts", "Minutes",
            "FPts", "FPts/App", "FPts/Start", "FPts/90", "FPts/GW")
CSS = """<style>
.st-key-player_database_filters [data-testid="stHorizontalBlock"]{gap:.55rem}
.pdb-scroll{overflow:auto;max-height:65vh;border:1px solid #cad4df;border-radius:.6rem;background:var(--background-color,#fff)}
.pdb{border-collapse:separate;border-spacing:0;min-width:100%;font-size:.8rem;white-space:nowrap}
.pdb th,.pdb td{padding:.32rem .48rem;border-bottom:1px solid #dbe3ec;text-align:left;background:var(--background-color,#fff)}
.pdb th{position:sticky;top:0;z-index:2;background:var(--secondary-background-color,#edf3f8)}
.pdb th:first-child,.pdb td:first-child{position:sticky;left:0;border-right:1px solid #cad4df;min-width:8.5rem;max-width:12.5rem;white-space:normal;overflow-wrap:anywhere}
.pdb td:first-child{z-index:1}
.pdb th:first-child{z-index:3}
.pdb th button{color:inherit;background:none;border:0;padding:0;font:inherit;font-weight:650;cursor:pointer}
.pdb th[aria-sort="ascending"] button::after{content:" ↑"}
.pdb th[aria-sort="descending"] button::after{content:" ↓"}
.pdb td[data-numeric]{text-align:right;font-variant-numeric:tabular-nums}
.pdb-form{display:grid;grid-template-columns:repeat(3,2.65rem);gap:.18rem;text-align:center}
.pdb-tile{display:grid;place-content:center;min-height:2rem;line-height:1.05;border-radius:.28rem;background:#e9eef4;color:#283646;white-space:nowrap}
.pdb-tile strong{font-size:.78rem}
.pdb-tile small{font-size:.66rem}
.pdb-top{background:#def3e4;color:#164b32}.pdb-mid{background:#fff0c4;color:#573d09}.pdb-bottom{background:#fbe2e0;color:#782e2e}
.pdb a{color:var(--primary-color,#075d79);font-weight:600}
.pdb-coverage{min-width:14rem}
.pdb-coverage summary{cursor:pointer}
.pdb-coverage span{display:block;max-width:22rem;white-space:normal}
@media(max-width:650px){
.st-key-player_database_filters [data-testid="stHorizontalBlock"]{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
.st-key-player_database_filters [data-testid="stColumn"]{min-width:0;width:100%}
.pdb th:first-child,.pdb td:first-child{min-width:6.25rem;max-width:7rem}
}
</style>"""
SORT = """<script>
(() => {
 const table = document.querySelector(".pdb");
 if (!table || table.dataset.sortReady) return;
 table.dataset.sortReady = "true";
 const head = table.tHead.rows[0], body = table.tBodies[0];
 head.addEventListener("click", event => {
   const button = event.target.closest("button");
   if (!button) return;
   const th = button.closest("th"), i = th.cellIndex;
   const ascending = th.getAttribute("aria-sort") !== "ascending";
   for (const cell of head.cells) cell.removeAttribute("aria-sort");
   th.setAttribute("aria-sort", ascending ? "ascending" : "descending");
   const rows = Array.from(body.rows);
   rows.sort((a, b) => {
     const x = a.cells[i].dataset, y = b.cells[i].dataset;
     if (!x.sort || !y.sort) return Number(!x.sort) - Number(!y.sort);
     const difference = "numeric" in x
       ? Number(x.sort) - Number(y.sort)
       : x.sort.localeCompare(y.sort, undefined, {sensitivity: "base"});
     return ascending ? difference : -difference;
   });
   body.append(...rows);
 });
})();
</script>"""


def number(value):
    return "—" if value is None else f"{value:.2f}".rstrip("0").rstrip(".")


def form_tile(period, record):
    if not record:
        return f'<span class="pdb-tile" title="GW{period} · Participation, official points and verified minutes unavailable">—</span>'
    if record["appearances"] == 0:
        reason = "Confirmed nonappearance"
        if record["role"] == "unused_bench":
            reason = "Confirmed unused Premier League substitute"
        elif record.get("fixture_observations") and all(
            fixture["role"] == "nonappearance" for fixture in record["fixture_observations"]
        ):
            reason = "Confirmed outside the Premier League squad"
        score = record.get("official_period_points", record.get("official_appearance_points"))
        if score is None:
            reason += " · Official points unavailable"
            content = "DNP"
        else:
            content = f"<strong>{number(score)}</strong><small>DNP</small>"
        return f'<span class="pdb-tile" title="GW{period} · {reason}">{content}</span>'
    percentile = record["percentile"]
    band = ("top" if percentile > 75 else "bottom" if percentile <= 25 else "mid") if percentile is not None else "neutral"
    count = record["appearances"]
    if count is None:
        participation = "Participation unknown"
    elif record["starts"] is None:
        participation = f"{count} verified appearance(s); start/substitute status unknown"
    else:
        participation = f"{record['starts']} starts, {record['substitutes']} substitute appearances"
    details = f"GW{period} · {participation} · {record['source']}"
    mins = record.get("minutes")
    score = record.get("official_appearance_points")
    if score is None:
        details += " · Official points unavailable"
    if mins is None:
        details += " · Verified period minutes unavailable"
    details += f" · {record['position'] or 'Unknown position'} · {record['peers']} peers"
    details += f" · {percentile:.1f} percentile" if percentile is not None else " · Percentile unavailable"
    points = number(score)
    minutes = "—" if mins is None else f"{number(mins)}′"
    if record["role"] == "substitute" and mins is not None:
        minutes = f"↑ {minutes}"
    return (f'<span class="pdb-tile pdb-{band}" title="{escape(details, quote=True)}">'
            f'<strong>{points}</strong><small>{minutes}</small></span>')


def database_html(frame, player_ids, periods, form):
    table = frame.rename(columns={"Fantasy Manager / Available": "Availability", "FPts/Game": "FPts/App"})
    table = table.assign(Form="")
    columns = [column for column in SCOUTING if column in table] + [column for column in table if column not in SCOUTING]
    table = table[columns]
    keys = set(table.select_dtypes(include="number").columns)
    period_labels = "".join(f"<span>GW{gw}</span>" for gw in periods)
    header = "".join(f'<th scope="col">{escape(column)}<div class="pdb-form">{period_labels}</div></th>'
                     if column == "Form" else f'<th scope="col"><button type="button">{escape(column)}</button></th>'
                     for column in columns)
    rows = []
    for pid, values in zip(player_ids, table.itertuples(index=False, name=None)):
        cells = []
        for column, value in zip(columns, values):
            if column == "Form":
                tiles = "".join(form_tile(gw, form.get(pid, {}).get(gw)) for gw in periods)
                cells.append(f'<td><div class="pdb-form">{tiles}</div></td>')
                continue
            if column in keys:
                raw = finite(value)
                sort = "" if raw is None else str(raw)
                cells.append(f'<td data-numeric data-sort="{sort}">{number(raw)}</td>')
                continue
            text = "" if pd.isna(value) else str(value)
            shown = escape(text) or "—"
            if column == "Player":
                url = escape("?" + urlencode({"page": "Players", "player": pid}), quote=True)
                shown = f'<a href="{url}" target="_self">{shown}</a>'
            cls = ""
            if column == "Research coverage" and text:
                cls = ' class="pdb-coverage"'
                shown = f'<details><summary>Coverage details</summary><span>{shown}</span></details>'
            cells.append(f'<td{cls} data-sort="{escape(text, quote=True)}">{shown}</td>')
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return (CSS + '<div class="pdb-scroll" tabindex="0" aria-label="Player Database table">'
            f'<table class="pdb"><thead><tr>{header}</tr></thead><tbody>{"".join(rows)}</tbody></table>'
            '</div>' + SORT)

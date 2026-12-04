# League Hub visual release

The League Hub uses the published scoring period for its season heading and the latest finalized monthly award for the winner callout. The current monthly race can display reconciled provisional scores with a Provisional label. Official monthly eligibility and Jester source rules are unchanged.

The desktop award dialogs use centered 600 px panels for Latest Jester and Jester Leader, and a 760 px panel for Manager of the Month. Phone layouts retain the full award content with an internal scroll area and visible close control. The homepage keeps four matching cards, an outlined newest Form badge, and centered matchup scores.

Run the focused offline check with `python -m pytest -q tests/test_live_league_hub.py tests/test_live_league_analytics.py`. The retained GW13 release data verifies the December provisional race and the finalized November winner.

## Cleanup candidate for visual review

The League Hub homepage omits the results and Season Trends panels. Their registered datasets and the existing trend model remain available. The current monthly race displays name, W–D–L and points, with provisional evidence still used by the preview under the same rules. The label is omitted on this surface. Past winners and official eligibility are unchanged. The Team cell includes movement and the Form heading names the latest displayed gameweek.

Ghost / GW shows the numeric rate only. Its tooltip lists covered weeks, numerator and included gameweeks.

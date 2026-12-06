# Forecast: backtested signals, a probability per prospect, a monitor that watches it

Marc's direction, 2026-12-06: "I want it to look for signals, backtest on them to
predict the future occurrences, and allow a monitor moving forward. These are
dynamic and rely on scraped information." Extends
`2026-12-05-goal-signals-design.md` (the scraped signals) and
`2026-12-05-prospecting-design.md` (the tables and the verdict).

## What it does

For every prospect, Prospect states the probability that the goal's outcome
happens in the next twelve months, against the base rate, with the features
that moved it. The number comes from a model fit on what actually happened to
30,268 researchers in the atlas over ten years. The monitor re-forecasts each
prospect as new papers, moves and scraped evidence arrive, and fires when the
outlook changes or evidence lands.

## Outcomes, read off the atlas papers

The atlas holds 1.1M papers with authorships and positions. A researcher's
"next year" is observable in it:

| goal | outcome in year Y+1 | definition |
|---|---|---|
| supervisor | `intake` | a first author new to their papers, with at most 2 prior papers anywhere: a student joined |
| job | `hire` | a first author new to their papers, with 3+ prior papers elsewhere: an established person joined (postdoc or staff) |
| collaboration | `collab` | a first joint paper with an author who has 10+ prior papers and is not first author |

## Features at the end of year Y, from papers dated at or before Y

papers this year, growth, share as last author, career age, new first
authors this year, departures (first authors with 2+ joint papers whose last
was Y-1), active group size, a new topic, institution move, intake and hire and
new collaborators this year, log total papers. Nothing dated after Y is used.

## Backtest (`pipeline/backtest.py`, 2026-12-06)

Panel: 118,247 researcher-years, 30,268 researchers who were last author with
8+ papers. Train 2015 to 2023, test features at 2024 predicting 2025
(100,422 / 17,825 rows). Logistic regression per outcome.

| outcome | base rate | AUC | top decile | bottom decile |
|---|---|---|---|---|
| intake | 30.3% | 0.743 | 75.0% (2.5x) | 10.8% |
| hire | 8.7% | 0.716 | 25.3% (2.9x) | 2.0% |
| collab | 22.9% | 0.696 | 54.9% (2.4x) | 8.5% |

Single-signal lift on the test year (outcome rate with the signal on versus
the base rate):

| signal | intake | hire | collab |
|---|---|---|---|
| moved institution this year | 1.53x | 1.52x | 1.41x |
| brought in an established person this year | 1.20x | 1.73x | 1.38x |
| took on a student this year | 1.41x | 1.36x | 1.27x |
| a first author left last year | 1.30x | 1.31x | 1.18x |
| above-median output this year | 1.49x | 1.56x | 1.45x |
| new topic this year | 1.26x | 1.25x | 1.18x |

Reading: a move is the strongest single sign for every goal; hiring begets
hiring; a departure raises the odds of the next intake by a third. Last-author
share lowers the hire odds (coefficient -0.38): pure PIs with large output
take students more than postdocs.

Scraped signals (postings, prospective-student notes, talks) are not in the
backtest because there is no history of them. They enter as evidence beside
the forecast, and the monitor fires on them directly.

## Applying it (`pipeline/forecast.py`, `prospect.py`)

`forecast_model.json` carries intercepts, coefficients, base rates, AUC and
deciles. For a live prospect the same features are computed from their papers
of the last four years (atlas rows when there are ten or more, else OpenAlex
works with authorships) plus career start and total output from the author
record. `forecast.target_features` matches `backtest.build_panel` exactly on a
sampled cross-check (25/25 targets), which `backtest.py` is expected to keep.

Stored on `prospects.forecast`: outcome, p, base rate, lift, AUC, horizon,
drivers (the three largest contributions), the other outcomes' p, as-of date.
Shown as a bar with the base-rate tick on `/prospects` cards and on the matches
`When` pane, and spoken in the action line when no dated evidence exists.

## Monitor

Every pipeline prospect is armed with a rule unless the user set one. With a
forecast the trigger is `forecast`, armed at today's p. On each refresh
(`prospect.py --stale`, a command until a scheduler exists) it fires when:

- an opening, talk, funding or intake note landed since arming, or
- p rose to at least twice the base rate and 15 points above the armed value.

Firing writes the reason and a drafted note to the first hop. Refresh upserts
signal rows so `created_at` survives; the first version re-inserted rows and
fired ten watches on papers that were not new.

## Known limits

- The outcomes are proxies: a new first author stands in for a hire. Someone
  hired who never publishes first-authored is missed; a visiting student
  counts.
- Features stop at the end of the year; a forecast made in December uses an
  almost complete year, one made in January a nearly empty one. The fix is a
  rolling twelve-month window on both sides; not done.
- AUC 0.70 to 0.74 is a useful ranking, not a prediction of an individual. The
  page says "typical" next to every number for that reason.

## Shown on the page, and in person (added 2026-12-06, later)

The forecast block on `/matches` ("When to approach") and on `/prospects`
cards leads with the number, what it is the chance of, the typical rate and
the lift, over a bar with the base-rate tick. "How this is calculated" opens
a card with every parameter: its value this year, the weight the model
learned, and its contribution to the log-odds as a bar, then the intercept,
the log-odds and the resulting probability, with the model's provenance (rows,
years, AUC, top decile) and what it cannot see. The pipeline stores all terms
on `prospects.forecast` for that card.

`pipeline/irl.py` adds an in-person layer per prospect, stored on
`prospects.irl` and shown as "Meet in person":

| kind | source |
|---|---|
| talk | a dated talk or seminar the scraped signals found |
| conference | the two meetings they publish at most in the last two years, each venue's next edition looked up once through the web plugin and cached for everyone in `venue_events`, dated only when the organisers have announced it |
| your event | an `attending` row of the user's that overlaps a talk or a shared venue |
| your city | their institution is in the user's city |

A journal is not a meeting: a venue counts only when its name reads like one.
When a dated meeting falls within four months and no posting exists, the action
line becomes "Meet them at X", with the usual advice to write two weeks ahead.

# Jev decides, the LLM writes: the analyst's fast path

A question's plan is a handful of choices from a known list: what kind of question, which measure, broken down by
which column, over which period. A reasoning model spends tens of seconds making them (the "Reading the question"
step). Jev, TypeSafe's System One model, answers typed questions with calibrated probabilities in about 0.1 s. With
`ANALYST_PLANNER=jev`, Jev makes those choices, code turns them into the analyst's steps, the engine (ontiq or the
layer) computes them, and one LLM call (`gpt-5.4`, `ANALYST_ANSWER_MODEL`) writes the answer from the numbers. A
question Jev is not sure of goes to today's planner, unchanged. Without the setting nothing changes.

## The decision contract (written once per model, at extraction)

`python -m insurance_context.bijev <capture> [--model gpt-5.4]` writes `<capture>/jev/contract.json`:

- **Options, from the capture by code.**
  - **Question kinds:** `level`, `rank`, `movement`, `why`, `definition`, `compare_values`, `follow_up`, `other`.
  - **Measures:** every captured measure that is not hidden, retired (`zz_…`, `…_old`), a time variant (`_pm`,
    `_py`, `_yoy_pct`, ...) or a segment copy. A segment copy is another measure's key plus a suffix that at least
    five measures share (`total_pmpm_hmo`, `rx_pmpm_government`); `admits_per_1_000` stays, three measures share
    its suffix. The period and the filters pick those. plains-large: 236 captured, 38 options.
  - **Columns:** the analyst's columns, with up to ten of their values, plus `none`.
  - **Periods:** `latest_month`, `last_vs_prior_month`, `vs_year_ago`, `trend_12m`, `year_to_date`, `all`.
- **Descriptions, by the LLM, once.** `gpt-5.4` writes one line per measure and column: what it is, then "Also
  called:" and the words people use for it. It may not invent options.
- **Checked by code.** Every option is a captured measure or a mapped column, every description is a string, and none
  is missing. A contract that fails is not written.
- **Calibrated on questions made from the model.** Code makes test questions from templates, each with its answer
  known by construction:
  - which `<column>` has the highest `<measure>`; where is `<measure>` highest (and how has it moved);
  - why did `<measure>` change last month;
  - `<measure>` over the last 12 months;
  - compare `<measure>` in `<value>` and `<value>`;
  - what is `<measure>` made of;
  - greetings.

  `gpt-5.4` rewrites each in an analyst's own words, keeping the answer. Jev answers them all. The **cut-off** is
  the lowest confidence in {0.6, 0.65, …, 0.95} at which no question Jev decides is wrong. The contract records
  it, with the coverage (how many it decides) and the misses above lower cut-offs. A contract with no cut-off at
  which it decides at least a third of the questions is written with `"enabled": false`.
- **Versioned.** The contract holds the capture's hash, the LLM, the date and its own hash. A capture that changes
  makes it stale; a stale contract is not used.

## Per question

1. **Jev reads the question** with the contract's four choices and two yes/no questions: does it ask *where* (a
   place), and does it *also* ask how the measure moved over time (state: the question and the latest month with
   data). The measure options are a shortlist: the measures sharing words with the question (descriptions included),
   then the headline measures, at most 250, which is Jev's limit.
2. **Rules, in code:**
   - every decision at or above the cut-off, and the kind's top at least 0.8;
   - a question of two kinds is answered whole: a ranking whose "also asks how it moved" is at or above the cut-off
     (or rank and movement together at least 0.95) is `rank_movement`; between 1 - cut-off and the cut-off it falls
     back;
   - "where" at or above the cut-off, with no breakdown chosen, breaks down by the model's geography (a member's
     State or Region column, found by code and kept in the contract);
   - `follow_up` and `other` fall back: today's planner has the conversation;
   - a value the question names (Texas, Medicaid) is a filter, matched against the column's values in code; then
     a breakdown below the cut-off counts as `none`, and is not scored. Words of the chosen measure and breakdown
     are not values ("pharmacy paid" names no claim status, "provider specialty" no drug specialty);
   - `compare_values`: the column holding two or more named values is the breakdown;
   - `definition`: only the measure is scored (a definition has no breakdown and no period);
   - a question with no period words takes the latest month, whatever Jev says of the period. Periods that give
     the kind the same answer count together: for a level, rank or comparison "latest month" and "last vs prior
     month" (both are last month's number); for a ranking's movement, "vs year ago", "trend 12m" and "year to date"
     (compared with a year earlier);
   - a level asked over many months ("by month this year": a period of 12 months or the year to date at or above
     the cut-off), with level and movement together at least 0.8, is a `movement`.
3. **The steps, by kind**, under the owner's scope and through `BIToolkit.measure` as every step is:

   | Kind | Steps |
   |---|---|
   | `level` | the measure, by the breakdown if any, for the period |
   | `rank` | the measure by the breakdown, ordered high to low, for the period (a breakdown is required, else fall back) |
   | `movement` | the measure by month over the period's months, and by the breakdown if any |
   | `why` | the measure for the two periods, then `explain` one layer down |
   | `rank_movement` | the ranking, and the same breakdown for the latest month against a year earlier (or the month before, when asked) |
   | `compare_values` | the measure by the column, filtered to the named values |
   | `definition` | the measure's description (`describe`), no numbers |

4. **The answer:** one call to `gpt-5.4` with the analyst's answer rules, the question, the results (as the tools
   return them, footnotes included) and the reading. It is streamed to the page as the planner's answer is.
5. **The page:** the same events (`agent_tool_call` for each tool, `pbi_result`, `chunk`, `result`). A first
   activity item says "Jev read it as: Total PMPM, by State, September 2026 (0.94)", or why it handed over.
6. **The trace:** the reading, the probabilities, the rules applied and the times, in the server log.

## Years, and a measure's own date column

- **Two periods at year grain.** `named_year` ("in 2024", "last year", "the full year") filters the date column at
  `:year` to the year meant: the last year the question names, else the one before the latest for "last year", else
  the latest's. `by_year` ("by year", "each year") puts every year side by side. A level by year is a series, so it
  plans as a movement; a why compares the year with the one before through `explain` at `:year`. The calibration set
  asks both of every headline measure.
- **A measure's own date column.** The model's date column is the headline PMPM's. A measure that does not reach it
  (a snapshot fact keyed by an anchor date, such as claimants) is planned, carded and read by the date column it does
  reach, with that column's latest month (`Analyst.date_for`, `latest_for`). The planner's facts name those columns
  and their measures.
- **One year named.** A decided reading of a question that names exactly one year, and no span ("by year", "since",
  "vs"), is about that year (`one_year`), read fresh or as a follow-up.
- **Only measures that answer.** A measure behind a report toggle with no default (Allowed / Net Plan Paid, PMPM /
  PEPM) is not among Jev's options (`askable`): the planner can bind the toggle, Jev cannot.
- **Naming the period.** The writer names the period at the grain the results show: a month as "September 2025", a
  quarter as "Q3 2025", a year as "2025", never a month for a yearly figure.

## Display names (`binames.py`)

What answers, cards, Jev's read-out and the planner's catalog call a measure: `names.yaml` beside `capture.yaml`,
written once by an LLM from each measure's Power BI name, definition and Jev's description
(`python -m insurance_context.binames <capture>`), editable by owners; a measure it does not name falls back to
`humanize` (Total_PMPMNetPaid_Medical -> "PMPM net paid, medical"; a name already written for people is kept). The
writer and the planner are told never to write a key or a Power BI field name.

## Acceptance

Tests in `tests/test_bijev.py`. Jev itself is faked in unit tests; a live test runs with `TYPESAFE_API_KEY`.

1. The contract has every option from the capture and no other, rejects an LLM reply that invents or drops one, and
   is stale when the capture changes.
2. The cut-off is the lowest with no wrong decision on the calibration set, and the coverage is recorded.
3. Each rule: a split kind, `follow_up`, `other`, a low decision fall back; a named value becomes a filter; no period
   words means the latest month.
4. Each kind's steps are as in the table, and their numbers equal the planner's steps for the same reading.
5. With `ANALYST_PLANNER=jev`, a question the contract decides streams the same event types as today, with one LLM
   call, and a question it does not decide runs today's planner unchanged.

## Follow-ups (the previous answer)

The analyst keeps, per conversation, its last answer's question, reading and closing offer. When the fast path
answered, the reading is Jev's. When the planner did, the reading is derived from the step it showed (measure,
breakdown, filters, period), so a planner answer does not break the chain. The answer writer always closes with
one offer, "Would you like …?", which the user may answer "yes".

**State:** the next message is read with the previous answer:
- its question;
- its reading;
- its offer;
- the values of the columns it used (`values_of`: "Texas" is one of `Member[State]`'s).

**Two more questions:**
- yes/no: does the message accept the offer?
- `change`: what the message asks of the previous answer: another `value`, `measure`, `period` or `breakdown`, a
  `new` question, or a `decline`.

**Rules:**
- **The offer accepted (at or above the cut-off):** the offer is read as its own question ("Would you like what is
  driving X in OK?" is "What is driving X in OK?"), with that reading's rules and confidence.
- **`new`:** the message is read as any other question.
- **`value`, `measure`, `period`, `breakdown`:** the previous reading with that one thing changed.
  - **A value:** named values come from code. A value that was the breakdown turns a ranking into that value's level.
  - **A measure, a period, a breakdown:** Jev's choice for it must clear the cut-off. A movement period turns a
    ranking into `rank_movement`.
- **An unsure change, or a change that cannot be applied** (a "value" naming none, a measure below the cut-off): the
  message is read on its own, as a new question. Read alone, a message that only makes sense as a follow-up is
  `follow_up` and goes to the planner.
- **`decline`, or a follow-up to an answer with no reading:** goes to the planner.

**The answer writer** (`WRITER` in `analyst.py`; the planner's rules in `METHOD` and `desk_harness._SAY` say the
same) writes for the actuarial and medical-economics team, in payer terms (PMPM, member months, utilization per
1,000, unit cost, ALOS, MLR, risk-adjusted PMPM, trend, mix):
- **The finding first:** the metric, the cell and the incurred month.
- **Two to four sentences, at most six figures:** a summary, never a recital. A ranking gives the top, the next and
  the gap. A trend gives the last month against the prior month and a year earlier, and the 12-month high and low.
- **Changes in two forms:** absolute and percent, attributed to utilization, unit cost or mix when the drivers are
  given.
- **Figures:** PMPM to two decimals, percents to one. With no cell filter, the cell is "total book".
- **Nothing the results do not give:** no share, significance, cause, seasonality or claims completion. No list of
  what is missing, no filler, no reference to the chart.
- **One offer** of the analytic next step, beginning "Would you like".

**Periods:** `trend_12m` is thirteen months, the last twelve and the same month a year earlier, so a trend has its
year over year.

**A value that matches several columns** (OK: a member's state and a provider's) goes to the model's geography, else
to the column the previous answer used. Otherwise it is left out as unclear. Matches are grouped by the words in the
question, so "Oklahoma" (a state, and a county of that name) counts once.

**Calibration:** follow-up checks, made from a ranking by the geography. Each takes one of: "what about `<value>`",
"same for `<measure>`", "break that down by `<column>` instead", "yes please" to its offer, "no thanks". They keep their
exact words, and count in the cut-off like every other check.

## Logging and tracing (`insurance_context/telemetry.py`)

The same settings as tigerclaw's `backend/orchestrator/tracing.py`, so one collector serves both.

- **Logging, always on.** `LOG_LEVEL` (INFO), `LOG_FORMAT` (`text` or `json`), `LOG_FILE` (also written there).
  Each question logs an `answered` line with the seconds, the path (`fast` or `planner`), Jev's kind and confidence
  or why it handed over, and the tools run. In json, each line carries the trace and span ids it was written in.
  The full trace of a question follows unless `DESK_TRACE=off`.
- **Tracing, where the spans go is a setting:**
  - `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:6006`: any OTLP/HTTP collector (Arize Phoenix, Jaeger).
  - `OTEL_TRACES_EXPORTER=console`: spans to the log, without a collector.
  - Neither: tracing is off and costs nothing.

  Also: `OTEL_SERVICE_NAME` (ctx-studio), `OTEL_PROJECT_NAME` (tce-analyst), `APP_ENV` (local).
- **One question, one tree:**
  - `analyst.turn` (path, ms, tool calls)
    - `jev.read` (decided, kind, measure, by, period, filters, confidence, fallback, ms)
    - `tool.compute`, `tool.explain`, `tool.describe`
      - `ontiq.run` (metrics, by, filters, rows, ms, pool wait, refusal)
    - `llm.write` (`gen_ai.request.model`, ms, characters)

  The planner's tools are traced the same way.
- **No text on spans by default.** The question and the answer stay in the log. `OTEL_CAPTURE_TEXT=on` adds them.

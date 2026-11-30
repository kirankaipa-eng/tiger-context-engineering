# Power BI to ontiq

The analyst answers from governed Power BI measures. This spec makes ontiq, the Apache Ossie engine, able to compute
them: a Power BI model (.pbix, .pbit, model.bim or TMDL) becomes an Ossie model with ontiq's `ONTIQ` extensions, plus
the map the agent needs to ask it, plus data to run it on when the warehouse is not at hand.

DAX is read once, by `daxcapture`, into `capture.yaml` (`ictx pbi import`). This converter (`biossie`) reads only
the capture. It never parses DAX, so the capture's coverage is the ceiling and its reasons carry through.

## Contract

```
python -m insurance_context.biossie <capture dir> --out DIR [--ontiq BIN] [--check DIM ...] [--param NAME=VALUE]
python -m insurance_context.bisynth <capture dir> [--rows N] [--seed S]
```

`biossie` writes three files to `DIR`:

| File | What it is |
|---|---|
| `<model>.ontiq.yaml` | The model ontiq serves: Ossie 0.3.0.dev0 with `ONTIQ` extensions. |
| `<model>.ossie.yaml` | The portable part alone: no `nonportable_extensions`; a metric or relationship that needs one is left out. |
| `conversion.yaml` | How to ask it (below). |

`bisynth` writes `pilot.duckdb` beside `capture.yaml`: synthetic rows for every table, at the warehouse names the
capture assumes (`pilot.<schema>.<table>`), so `ontiq --db` and the capture's own compiler read the same data.

`conversion.yaml` holds:
- `metrics`: each capture key maps to one of `{metric}`, `{metric, variation}` (a rank), `{value_of}` (a display measure), `{inlined}` (a what-if value carried by the formulas that read it) or `{skipped: reason}`.
- `fields`: maps `"Table[Column]"` to `dataset.field`.
- `parameters`: each what-if parameter's ontiq declaration, with `default_assumed: true` when Power BI has no default.
- `connect`: how ontiq reaches the data.
  - `duckdb`: `db` and the `ontiq serve` line, when `pilot.duckdb` exists.
  - `databricks`: catalog, schema and the `ontiq serve` line.
- `ossie` and `portable`: the two model file names.
- `notes`: tables and relationships not converted, and why.

With `--ontiq` (or `ONTIQ_BIN`), ontiq checks the model, and the converter does three things with the result:
1. It loads the model (`validate`) and plans every metric once (`serve`, `dimensions`).
2. It drops a refused metric, with ontiq's code and message as its `skipped` reason. It repeats this until the model loads clean.
3. Where ontiq's K1427 refusal carries the expected portable expression as a `fix`, it applies the fix instead of dropping the metric. The engine is the authority on what a compose or filter metric expands to.

The portable file must then load on its own; if it does not, that is an error, never a drop.

`--check DIM ...` then asks every converted metric, alone and by each dimension, of ontiq and of the capture's own
compiler on the capture's `pilot.duckdb`, and prints the counts:
- `match` and `mismatch`
- `both_refuse`
- `only_ontiq_refuses` and `only_layer_refuses`, with each problem listed

What-if parameters take their ontiq default unless `--param` gives a value. The command exits non-zero on any
outcome other than a match or both refusing.

## Mapping

| Capture | Ossie / ONTIQ |
|---|---|
| table | dataset over the warehouse table; fields keep the Power BI column name as `label`; date columns `is_time` |
| join, many-to-one or one-to-one | relationship; the one side's column becomes the table's `primary_key` (more become `unique_keys`) |
| inactive join | relationship with `ONTIQ {active: false}`; left out of the portable file |
| many-to-many join | not converted (note) |
| aggregation, filters on its own table | `AGG(x) FILTER (WHERE …)` |
| aggregation, a filter on another table | `ONTIQ filter {base, where}`. The base is the aggregation with its own-table filters, emitted once per distinct expression as a hidden metric named `<key>_base`. `where` holds the other-table conditions as `dataset.field`. ontiq refuses at load (K1428) a condition it cannot reach along exactly one many-to-one path. |
| COUNTROWS | a dataset-scoped metric, `COUNT(*)` over its own dataset |
| previous period, DATEADD, SAMEPERIODLASTYEAR | `ONTIQ window {type: offset, periods, unit, calculation: value}` |
| year, quarter or month to date | `ONTIQ window {type: cumulative, reset}` |
| ALL / REMOVEFILTERS (no date level) | `ONTIQ lod {type: exclude, dimensions}`; removing a whole table expands to the fields it reaches |
| ALLSELECTED (no date level) | the same exclude level of detail. `conversion.yaml` `removals` records which of the two each metric is (`keep: none` or `filters`), since ontiq tells them apart by the channel a question's filter comes through (below) |
| a removal and a filter on another table | `ONTIQ lod {type: exclude, dimensions, base}` over a hidden filter metric `<key>_filtered` |
| formula over metrics | `ONTIQ compose {expr, fill: 0}` (BLANK + x = x, as DAX) |
| `{$p}` what-if value | `PARAM('p')` with `params` on the metric; numbers take `min`/`max`, a text slicer takes `type: string` and `allowed` |
| formula with no metric | inlined into the formulas that read it |
| RANKX(ALL(T[C]), [m]) | model variation `{rank: {function, over}}`; `conversion.yaml` gives `{metric, variation}` |
| display measure | `value_of` the metric it shows |

Every `ONTIQ` entry carries the envelope `v: "1.0"` and `requires`: its payload keys, sorted byte-wise, all of which
change a number.

**Not converted, with the reason:**
- ISINSCOPE scope switches
- latest-period VARs
- per-row iterators over a measure
- ALLSELECTED
- date-level removals and ALLEXCEPT
- an aggregate over another table's column (RELATED)
- a period shift together with a filter removal, or together with a filter on another table
- a formula that reads a rank
- anything that reads one of these

## Synthetic data

`bisynth` makes data on which every converted metric returns a non-trivial number. It is deterministic for a given
seed.

- **Order:** a table's rows are made after the tables its joins point to, so every foreign key draws from the keys
  that exist. A small share of facts are orphans, to exercise NULL joins.
- **Keys:** one-side keys are unique. Integer keys are `1..n`. A key column named `…DayId`/`…DateId` takes
  `yyyymmdd` of a month end in the data's 36-month range. Text keys take the values the measures compare them to.
- **Values from the measures:** every literal a captured filter or formula compares a column to (`= 'Y'`,
  `IN (2, 3)`, `<> 'X'`) is among that column's values, together with one value that matches none, so filters both
  pass and fail.
- **Dates:** dateTime columns take month ends in the range. Columns named Year, Month or MonthName are derived from
  the row's date when the table has one.
- **Numbers:** amounts are positive with cents, counts small integers, scores between 0 and 3.
- **Size:** dimensions get `min(n, distinct literals + 5)` rows; facts get `--rows` (default 2,000).

## Acceptance

Each criterion is a test in `tests/test_biossie.py` or `tests/test_bisynth.py`. Tests that need ontiq run when
`ONTIQ_BIN` is set.

1. The shop model's shapes are as mapped above, including a cross-table filter as `ONTIQ filter` over a hidden base,
   a text slicer as a `string` parameter, and the envelope on every entry.
2. The portable file has no `nonportable_extensions`, loads in ontiq, and holds only metrics that need no extension.
3. `conversion.yaml` `connect` names the DuckDB file when one exists and always the Databricks catalog and schema.
4. On the shop model with data, every converted metric, alone and by each dimension, equals the capture's own
   compiler on DuckDB (relative 1e-9). This includes the cross-table filter metric.
5. On the sample .pbix, the same holds for at least 60 answers.
6. `bisynth` is deterministic: the same seed gives byte-identical tables. Every join's foreign key either matches a
   key or is a deliberate orphan. Every literal a captured filter compares a column to occurs in that column.
7. On `model.bim` (MetricStore) with `bisynth` data, every converted metric, alone and by each sampled dimension,
   equals the capture's compiler (`biossie --check`, since the model is not in the repo). No mismatches; the only
   queries refused by one side are the known difference below.

## Known differences

Both differences are on ontiq's side of the comparison and are reported, not converted around.

- **A formula mixing a fact that reaches the dimension with one that does not.** For example, pharmacy paid over
  member months, by a member-coverage column. DAX (and the layer) repeat the unrelated part's grand total in every
  group. ontiq refuses with K2014.
- **A cumulative window in the undated bucket.** Facts with a NULL or orphan date land in a NULL month. There
  ontiq's cumulative gives that bucket's own sum, where DAX gives BLANK. ontiq's offsets give NULL there, as DAX
  does. `test_on_synthetic_rows_ontiq_answers_what_the_layer_computes` pins this, so it fails when ontiq changes.
- **A (blank) row under a filter on its own table.** Example: sales whose store is unknown, grouped by store
  name, with a filter on store type, for a measure that removes the store-type filter (ALL). The layer keeps a
  (blank) store row. Power BI does not, because the filter on `Store[Type]` removes Store's blank row (its type is
  blank), and ontiq does not either. This one is on the layer's side; the test pins it.
- **A window cell for a period in which its group has no rows.** Example: year-to-date by store type and month,
  where one type had sales in January and February but none in March. Power BI takes the periods from the calendar,
  so it shows the running total in March. ontiq takes them from the group's own rows, so it leaves March out.
  Offsets behave the same way. Every cell both engines return is equal.

Each of these differences would be closed in ontiq behind a model opt-in (Power BI semantics on, today's
behaviour by default); the converter turns it on, so Power BI stays the ground truth.

## Answering through ontiq (the analyst's engine)

With `ENGINE=ontiq`, the analyst's numbers come from ontiq; without it (the default), from the capture's compiler,
as today. The model, the tools, the prompts and the page are unchanged: only what turns a query into rows changes.

**Setup.** The converted model is in `<capture>/ontiq/` (`biossie <capture> --out <capture>/ontiq --ontiq BIN`).
`ONTIQ_BIN` names the binary. ontiq reads the same data as the warehouse the analyst already opened:
- the local stand-in: `--db <capture>/<catalog>.duckdb`;
- Databricks: `--databricks $ONTIQ_DATABRICKS_PROFILE` (default `DEFAULT`) and `--warehouse` set to the id at the end
  of `DATABRICKS_HTTP_PATH`.

A missing model, binary or warehouse is an error when the toolkit opens, never a silent fall back to the layer.

**The seam.** `BIToolkit.measure(metrics, by, where, top, order_by, ascending, params, limit)` returns
`(columns, rows, text)`. Every place that compiled and ran metrics calls it:
- `compute` and `explain` in `bi_agent`
- `_one`, `_why_empty`, `_latest_of` and `_warm` in `analyst`

`text` is the SQL (layer) or the ontiq request (ontiq), kept in the step's record and the trace. Column-value
lookups (`_values_sql`) stay on the warehouse.

**One ontiq session per toolkit.** `ontiq serve --stdio` is started once and kept. Requests are one line each,
under a lock, since the analyst runs steps in parallel. A session that dies is restarted once for the next request.

**Translating a query.** Results come back in the layer's shape:
- columns `Table[Column]` (or `Table[Column]:grain`) and the metric keys;
- periods as the layer writes them: `2024`, `2024-Q1`, `2024-03`, dates for week and day.

| Layer | ontiq request |
|---|---|
| metric key | `{metric, alias: key}` from `conversion.yaml`. A rank is `{metric, variation, alias}`; a display measure asks the metric it shows. |
| `by` `T[C]` / `T[C]:grain` | dimension `{field, grain?, alias}` |
| `where` on a column | a conjunct of `ontiq.context_filter`: `field = v`, `field IN (…)`, `field IS NULL`. It applies to each part of the query that reaches the field (Power BI: a filter leaves an unrelated table alone). An exclude level of detail keeps such a filter, as ALLSELECTED does. |
| `where` on a column that a requested metric removes as ALL does | ontiq's row `filter`, which an exclude level of detail ignores, as DAX drops it. It must read one dataset. If another requested metric removes the same column as ALLSELECTED does, the query is refused, with a request to ask them in separate steps. |
| `where` on `T[C]:grain` | `ontiq.time_range` from the first period's start to the last period's end, so windows read the periods before it. When the periods are not contiguous and the dimension is grouped, `ontiq.result_filter` also keeps only the asked periods. When they are not contiguous and it is not grouped, the query is a context condition per period (windows then see only those periods; the result says so). |
| a window metric under one period of `T[C]:grain`, not grouped by it | that period is added as a dimension (alias `t0`) and its column dropped from the result: the answer for that period, as Power BI gives it in a cell filtered to it |
| a window metric under several periods that are not one run, not grouped | refused by ontiq (K2021), the message saying to group by that period column: adding up per-period windows is right only for some measures |
| `top`, `order_by`, `ascending` | `ontiq.order_by` on the alias (`desc` unless ascending), `ontiq.limit` |
| `params` | `ontiq.params`, only the parameters a requested metric declares (through its members and bases) |
| `row_filters` (RLS) | further conjuncts of `ontiq.context_filter`, `{T[C]}` written as fields: it narrows every part whose rows reach the table, as the layer's row filters do |

**What ontiq cannot answer.** A step whose metrics are not all converted is answered by the layer. Its result says
`computed by the capture's compiler: <metric> has no ontiq form (<reason>)`, so the answer and the trace show which
engine gave each number. A refusal by ontiq of a converted metric is returned as the step's refusal, with ontiq's
code and message, never retried on the layer: ground truth means one engine per number, said.

**One engine per number, everywhere.** Besides the analyst's tools, these all go through `measure`:
- the page's own `/compute`, which draws and redraws the charts beside an answer;
- the team space and briefs (`pbi_team`, `pbi_brief`).

So a chart never comes from another engine than the words beside it. A run's query budget (`pbi_watch.Budgeted`)
counts ontiq's queries as it counts the warehouse's. Row listings (`explore`, rows behind a cell) and column values
stay on the warehouse: they read rows, not measures.

**Footnotes.** Every result carries `footnotes`: short sentences, made by code (never by the model), about what shaped
its numbers. The analyst's result text, the `pbi_result` event and `/compute` all carry them. The page lists them
under the result's chart, always visible. They are, in this order:

1. The engine.
   - With ontiq: "Computed by ontiq from the converted Power BI model."
   - When the layer answers instead: "Computed by the capture's compiler: X has no ontiq form (reason)."
2. The data, when it is not real: "Synthetic data, not real rows", from the warehouse's `.about`.
3. (Not a footnote: a refusal.) A what-if value nobody chose is never assumed. When a metric reads a parameter
   Power BI has no default for and the question does not bind it, the query is refused, naming the parameter and
   its choices, as the layer refuses it. The model's default is the converter's placeholder, which exists only so
   ontiq loads.
4. Power BI behaviour ontiq applied (its warnings), in its words. For example, a measure repeated across a grouping
   its table cannot reach, or periods filled from the calendar.
5. How periods were read: windows that saw only the periods asked.

The model is told that footnotes are on screen, and to mention one only when it changes what a number means.

**Acceptance (A).** Each criterion is a test in `tests/test_biontiq.py`.

1. The translation of every row of the table above, as unit tests on request JSON.
2. On the shop model with `bisynth` data, `measure` answers the same through both engines, cell for cell, for each
   combination of:
   - metrics: plain, cross-table filter, window, compose, rank;
   - grouping: none, a column, a month;
   - filters: none, a column, a list, a month, two non-contiguous months, a row filter.

   Allowed exceptions:
   - the known differences;
   - the two rows above where one engine answers and the other refuses:
     - year-to-date under one month, not grouped by month: the layer refuses, and ontiq's answer equals the layer's
       grouped answer for that month;
     - an offset under two non-contiguous months: ontiq refuses, saying how to ask.
3. `Analyst._one` with `ENGINE=ontiq` returns the same text as with the layer for a plain step, apart from the
   engine note. Its record holds the ontiq request.
4. A step mixing a converted and an unconverted metric is answered by the layer, with the note.
5. Footnotes:
   - The engine footnote leads every result through ontiq.
   - Synthetic data is footnoted.
   - A parameter with no Power BI default, unbound, is refused; bound, it answers.
   - The page's `/compute` answers through `measure`, footnotes included.

## Proof against Power BI (planned; needs access)

Everything above proves ontiq against the capture's compiler on synthetic rows: the same logic, not yet Power BI's
own numbers. The proof against Power BI needs Power BI to answer the same questions on the same data. That means
the published model, through the `executeQueries` REST API or the XMLA endpoint (or, by hand, a DAX script run in
Power BI Desktop with its results exported to CSV), and ontiq on the Databricks tables that model imports, at the
same refresh.

The check will be:
- every converted measure, alone and by each sampled column, as a DAX `EVALUATE SUMMARIZECOLUMNS(...)`;
- compared cell for cell with ontiq (relative 1e-9);
- reported like `biossie --check`: match, mismatch, refused by one side.

Each difference is either fixed or added to "Known differences" with its footnote. Until then, every answer says
which engine computed it.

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

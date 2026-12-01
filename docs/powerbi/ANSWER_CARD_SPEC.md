# The answer card: what the page draws beside a fast-path answer

A fast-path answer (JEV_SPEC.md) streams one `pbi_card` event before its words. The card is built by code from
queries the engine ran (`insurance_context/answer_card.py`); the LLM writes only the answer paragraph, and is given the
card's comparisons so the two agree. `ANSWER_CARD=off` turns it off; the page then draws as before.

## Every answer, whichever path answered

The page has one layout. Neither Jev deciding nor the planner answering changes it.

- **Fast path:** the card comes from Jev's reading, before the words.
- **Planner:** the card comes from what the planner computed, sent just before its final `result`, so the page
  receives both together. The reading is taken, in order, from:
  1. its explain call (a why: the measure, the cell, the two months);
  2. the step it showed (`reading_of_steps`: rank, movement or level, with its measure, breakdown, filters, period);
  3. one structured-output LLM call (`llm.complete(..., schema=)`, a JSON schema with strict enums). It classifies the
     answer into a kind, a measure, a column, a period and filters, each from the model's own options. A reply outside
     them gives no card, and values not in the data are dropped. `CARD_CLASSIFIER_MODEL` (gpt-5.4).

  The card says which in `via` (`planner steps` | `classifier`), and the trace's `answer.card` span records it.
- **No card** (a greeting, a definition, a reply outside the options): the same frame. The answer is full width, and
  the answer's own chart, if any, sits below it in the visuals' card style, never beside it.
- **Offers** become buttons whether the answer puts them in their own paragraph or closes its last one with "Would
  you like …?".

## The card

```
{kind, metric, label, unit: money|percent|number, format, cell: "Texas" | "the total book", filters,
 month, value, [before, after] (a why), [leader] (a rank),
 comparisons: [{basis: MoM|YoY, month, value, change, pct}],
 blocks: {trend?, table?, index?, rank?, leader_trend?, bridge?, mix?, rect?}}
```

Each block holds its rows and two titles: `title` for the standard visual and `fused` for the fused one. Both are
findings worded from the block's own numbers.

| Block | Rows | Standard title | Fused title |
|---|---|---|---|
| `trend` | 25 months of the cell. The window is the last 13; `ribbon` pairs each of the last 12 with the same month a year before | "{metric} in {cell} rose 28.7% / more than doubled / held flat in a year" (no "in the total book") | "Every month / n of 12 months ran above the same month last year[, and the gap doubled / tripled / grew N-fold]" |
| `table` | latest, prior month, a year earlier, 12-month high and low | "{month} against its own history" | – |
| `index` | the cell's segments by a line of business (else plan, product, funding ...) against the cell | "{top} runs at {n}× the {cell} level" | "{Cell} rose {Δ} in a year" |
| `rank` | the ranking, with leader, runner-up, gap and floor | "{leader} leads {runner-up} by {gap} ({%})" | "{near} sit within {gap} of {leader}; {floor} is {gap} back" (near: within 10% of the leader) |
| `leader_trend` | the leader's 25 months | as `trend` | as `trend` |
| `bridge`, `mix` | explain's first split: the driver's share of the change (`carries`) and of the base (`held`). Later levels are shares of their parent's change, so they are not drawn in dollars | "{driver} added {part} of the {change}" or "All of the increase came through {driver}" / "{held}% of the base, {carries}% of the increase" | "{driver} carries {share} of the increase" |
| `rect` | utilization per 1,000 and unit cost in both months. Drawn only when their product / 12,000 is within 1.5% of the PMPM in both months; the change splits exactly into price, volume and both | "Mostly price: {cost} added {price} of the {Δ}" | "The rectangle grew upward: price, not volume" |

## Year grain

A reading about a year or about years (`named_year`, `by_year`) gets the card at year grain (`build_years`): `month`
is the year ("2025"), `grain` is `year`, the trend holds one point per year with no ribbon (the page draws it as a
line), the table sets the year against each earlier one, and the comparison is year over year. A year still under way
carries `through` (its latest month) and its titles say so, so a part year is never read as a whole one. Rank, index
and why blocks are cut by that year. The writer's summary tells it to name the year, never a month.

## Which blocks the page draws

| Kind | Standard (default) | Fused (`NEXT_PUBLIC_FUSED_VISUALS=on`, then chosen in Settings) |
|---|---|---|
| level | annotated trend · index dot plot | ghost and arrow (index + a year ago) · year-over-year ribbon |
| movement | annotated trend · comparison table | year-over-year ribbon · comparison table |
| rank, rank_movement | leader-gap-floor bars · leader's trend | gap to leader · leader's ribbon |
| why | bridge · mix shift (else trend · table) | area = PMPM rectangle (else bridge) · ribbon |
| compare_values | bars of the values · trend | gap to leader · ribbon |

Above the visuals, both modes show:
- **the strip:** the figure, its cell and month, the comparisons, and a 13-month spark. A why shows before → after.
- **the answer** and its offers as buttons.
- **a footer:** the time and the link to the steps.

**Layout:**
- The card's visuals sit two to a row. A single visual takes the whole row.
- In any two-column grid of charts on the page ("More views", supporting charts), an odd last chart spans the
  whole row, so none is left dangling beside a gap.
- Labels on a dot line take the first of three rows (two below, one above) where they clear their neighbour.

**The setting:** `NEXT_PUBLIC_FUSED_VISUALS=on` offers "Answer visuals: Standard / Fused (beta)" in Settings. The
choice is remembered per browser and switches the visuals of answers already on the page. Without the flag, every
answer is standard.

## Acceptance

`tests/test_answer_card.py`:
1. Figures are said with units: $952.03, $16,746, $934.0K, 16.8%, 155.1.
2. Each title states its block's numbers: year over year, months above, the gap's multiple, the index, leader and gap,
   the bridge (including "all of"), mix.
3. The rectangle's three parts sum exactly to the change, and no rectangle is drawn when the PMPM is not the product.
4. `build` asks for the cell's rows only (every step carries the reading's filters) and returns the blocks of its
   kind; a definition has no card.

`tests/test_bijev.py`: a fast-path answer streams `pbi_card` before its words, and the writer's prompt carries the
card's comparisons.

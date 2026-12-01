"use client";
/* The answer card (docs/powerbi/ANSWER_CARD_SPEC.md): the strip over a fast-path answer (the figure, its cell and
   month, the month before and a year earlier, a 13-month spark) and two visuals chosen by the question's kind.
   Every title is a finding the server worded from the visual's own numbers. Two sets of visuals draw the same
   blocks: standard (the default) and fused (behind NEXT_PUBLIC_FUSED_VISUALS, then chosen in Settings), which fold
   several facts into one picture: where it is and where it was, this year over last, area as PMPM. */

import type { ReactNode } from "react";

export type Unit = "money" | "percent" | "number";
type Point = { month: string; value: number };
type Trend = { series: Point[]; window: string[]; now: Point; base: Point | null; high: Point; low: Point; yoy: number | null;
  title: string; fused: string; ribbon: { month: string; value: number; year_before: number }[] };
type Index = { column: string; rows: { name: string; value: number; index: number }[]; reference: { name: string; value: number };
  year_ago: number | null; title: string; fused: string };
type Rank = { column: string; rows: { name: string; label: string; value: number; behind: number }[];
  leader: { name: string; label: string; value: number }; runner_up: { name: string; label: string; value: number; gap: number };
  floor: { name: string; label: string; value: number }; near: string[]; title: string; fused: string };
type Bridge = { before: number; after: number; change: number; driver: { name: string; column: string; part: number; carries: number; held: number };
  rest: number; title: string; fused: string };
type Mix = { name: string; held: number; carries: number; title: string; fused: string };
type Rect = { months: [string, string]; pmpm: [number, number]; util: { label: string; values: [number, number] };
  cost: { label: string; values: [number, number] }; effects: { price: number; volume: number; both: number; total: number };
  title: string; fused: string };
type Table = { rows: { label: string; value: number; pct?: number | null; basis?: string }[]; title: string };
export type Card = {
  kind: string; metric: string; label: string; unit: Unit; format?: string; cell: string; month: string; value: number | null;
  before?: Point; after?: Point; leader?: string;
  comparisons: { basis: "MoM" | "YoY"; month: string; value: number; change: number; pct: number | null }[];
  blocks: { trend?: Trend; table?: Table; index?: Index; rank?: Rank; leader_trend?: Trend; bridge?: Bridge; mix?: Mix; rect?: Rect };
};
export type VisualSet = "standard" | "fused";

const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export const monthName = (m: string, short = false) => /^\d{4}-\d{2}/.test(m) ? `${MON[Number(m.slice(5, 7)) - 1]} ${short ? `'${m.slice(2, 4)}` : m.slice(0, 4)}` : m;
/** $952.03 · $16,746 · $934.0K · 16.8% · 155.1 */
export function say(v: number | null | undefined, unit: Unit): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "–";
  if (unit === "percent") return `${(v * 100).toFixed(1)}%`;
  const a = Math.abs(v), sign = v < 0 ? "-" : "";
  if (unit === "money") return sign + "$" + (a < 1000 ? a.toFixed(2).replace(/\B(?=(\d{3})+(?!\d))/g, ",") : a < 1e5 ? Math.round(a).toLocaleString("en-US")
    : a < 1e6 ? `${(a / 1e3).toFixed(1)}K` : `${(a / 1e6).toFixed(1)}M`);
  return sign + (a < 1000 && !Number.isInteger(v) ? a.toFixed(1) : Math.round(a).toLocaleString("en-US"));
}
/** An axis tick: whole dollars, whole percents ($100, 25%). */
const tick = (v: number, unit: Unit) => unit === "money" ? `$${Math.round(v).toLocaleString("en-US")}` : unit === "percent" ? `${Math.round(v * 100)}%` : say(v, unit);
const change = (v: number, unit: Unit) => unit === "percent" ? `${v >= 0 ? "+" : ""}${(v * 100).toFixed(1)} pts` : `${v >= 0 ? "+" : "-"}${say(Math.abs(v), unit)}`;
const pctText = (p: number | null | undefined) => p === null || p === undefined ? "–" : `${p >= 0 ? "+" : ""}${(p * 100).toFixed(1)}%`;

const C = { mark: "var(--d-chart-1)", other: "var(--d-chart-2)", ink: "var(--d-ink)", ink2: "var(--d-ink-2)", muted: "var(--d-muted)",
  rule: "var(--d-rule)", soft: "var(--d-slate)", rise: "var(--d-rise)", fall: "var(--d-fall)", sheet: "var(--d-sheet)" };
const T = (size = 12, weight = 500, fill = C.muted) => ({ fontSize: size, fontWeight: weight, fill, fontFamily: "inherit" });

/** A nice upper bound for an axis from 0. */
function niceMax(v: number) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v)), f = v / p;
  return ([1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((s) => f <= s) ?? 10) * p;
}

// ------------------------------------------------------------------ the strip

export function Spark({ trend }: { trend: Trend }) {
  const pts = trend.series.filter((p) => trend.window.includes(p.month));
  if (pts.length < 3) return null;
  const lo = Math.min(...pts.map((p) => p.value)), hi = Math.max(...pts.map((p) => p.value)), span = hi - lo || 1;
  const xy = pts.map((p, i) => [3 + (i * 154) / (pts.length - 1), 36 - ((p.value - lo) / span) * 31] as const);
  const base = trend.base ? 36 - ((trend.base.value - lo) / span) * 31 : null;
  return (
    <svg width="168" height="44" viewBox="0 0 160 40" role="img" aria-label={`${pts.length} months, ${say(pts[0].value, "number")} to ${say(pts.at(-1)!.value, "number")}`}>
      {base !== null && <line x1="3" x2="157" y1={base} y2={base} style={{ stroke: C.rise, strokeOpacity: 0.55 }} strokeDasharray="2 3" />}
      <polyline points={xy.map((p) => p.join(",")).join(" ")} fill="none" style={{ stroke: C.mark }} strokeWidth="2" strokeLinejoin="round" />
      <circle cx={xy.at(-1)![0]} cy={xy.at(-1)![1]} r="3" style={{ fill: C.mark }} />
    </svg>
  );
}

export function Strip({ card }: { card: Card }) {
  const t = card.blocks.trend, why = card.kind === "why" && card.before && card.after;
  return (
    <div className="flex flex-wrap items-center gap-x-8 gap-y-4 border-b border-[var(--d-rule)] px-7 py-6">
      {why ? (
        <>
          <div className="flex flex-col"><span className="text-[12.5px] text-[var(--d-muted)]">{card.label} · {card.cell} · {monthName(card.before!.month)}</span>
            <span className="num text-[30px] font-medium leading-tight text-[var(--d-ink-2)]">{say(card.before!.value, card.unit)}</span></div>
          <svg width="56" height="20" viewBox="0 0 56 20" aria-hidden><path d="M2 10 H48 M41 3 L50 10 L41 17" fill="none" style={{ stroke: C.rise }} strokeWidth="2" /></svg>
          <div className="flex flex-col"><span className="text-[12.5px] text-[var(--d-muted)]">{monthName(card.after!.month)}, incurred</span>
            <span className="num text-[44px] font-semibold leading-none tracking-tight text-[var(--d-ink)]">{say(card.after!.value, card.unit)}</span></div>
          <span className="num ml-auto rounded-xl bg-[var(--d-rise-soft)] px-3.5 py-2 text-[16px] font-semibold text-[var(--d-rise-ink)]">
            {change(card.after!.value - card.before!.value, card.unit)} · {pctText(card.before!.value ? card.after!.value / card.before!.value - 1 : null)}
          </span>
        </>
      ) : (
        <>
          <div className="flex min-w-[200px] flex-col">
            <span className="text-[12.5px] text-[var(--d-muted)]">{card.label} · {card.leader ? `highest: ${card.blocks.rank?.leader.label}` : card.cell} · {monthName(card.month)}, incurred</span>
            <span className="num text-[48px] font-semibold leading-none tracking-tight text-[var(--d-ink)]">{say(card.value, card.unit)}</span>
          </div>
          {card.comparisons.length > 0 && !card.leader && (
            <table className="num text-[14px]"><tbody>
              {card.comparisons.map((c) => (
                <tr key={c.basis}>
                  <th scope="row" className="py-0.5 pr-4 text-left font-normal text-[var(--d-muted)]">{monthName(c.month)}</th>
                  <td className="pr-3 text-right text-[var(--d-ink-2)]">{say(c.value, card.unit)}</td>
                  <td className={`font-semibold ${(c.pct ?? 0) >= 0 ? "text-[var(--d-rise-ink)]" : "text-[var(--d-fall)]"}`}>{(c.pct ?? 0) >= 0 ? "▲" : "▼"} {pctText(c.pct)} {c.basis}</td>
                </tr>
              ))}
            </tbody></table>
          )}
          {card.leader && card.blocks.rank && (
            <div className="num text-[14px] text-[var(--d-ink-2)]">ahead of {card.blocks.rank.runner_up.label} by <b className="text-[var(--d-ink)]">{say(card.blocks.rank.runner_up.gap, card.unit)}</b></div>
          )}
          {t && <div className="ml-auto"><Spark trend={card.leader && card.blocks.leader_trend ? card.blocks.leader_trend : t} /></div>}
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ standard visuals

function TrendLine({ t, unit }: { t: Trend; unit: Unit }) {
  const pts = t.series.filter((p) => t.window.includes(p.month));
  const W = 640, H = 250, L = 12, R = 70, top = 34, bot = 214;
  const max = niceMax(Math.max(...pts.map((p) => p.value)) * 1.05);
  const x = (i: number) => L + (i * (W - L - R)) / Math.max(1, pts.length - 1), y = (v: number) => bot - (v / max) * (bot - top);
  const line = pts.map((p, i) => `${x(i)},${y(p.value)}`).join(" ");
  const hiI = pts.findIndex((p) => p.month === t.high.month), loI = pts.findIndex((p) => p.month === t.low.month);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={t.title}>
      {[0.25, 0.5, 0.75, 1].map((f) => <g key={f}><line x1={L} x2={W - R} y1={y(max * f)} y2={y(max * f)} style={{ stroke: C.rule }} /><text x={W - R + 6} y={y(max * f) + 4} style={T(11)}>{tick(max * f, unit)}</text></g>)}
      <line x1={L} x2={W - R} y1={bot} y2={bot} style={{ stroke: C.muted, strokeOpacity: 0.5 }} />
      <polygon points={`${L},${bot} ${line} ${x(pts.length - 1)},${bot}`} style={{ fill: C.mark, fillOpacity: 0.08 }} />
      {t.base && <line x1={L} x2={W - R} y1={y(t.base.value)} y2={y(t.base.value)} style={{ stroke: C.rise, strokeOpacity: 0.6 }} strokeDasharray="3 4" />}
      <polyline points={line} fill="none" style={{ stroke: C.mark }} strokeWidth="2.4" strokeLinejoin="round" />
      {t.base && <><circle cx={x(0)} cy={y(t.base.value)} r="4.5" style={{ fill: C.sheet, stroke: C.rise }} strokeWidth="2" />
        <text x={x(0) + 10} y={y(t.base.value) + (y(t.base.value) > bot - 24 || (loI > 0 && loI <= 2) ? -10 : 18)} style={T(12, 600, C.rise)}>Year-ago base {say(t.base.value, unit)}</text></>}
      {hiI > 0 && hiI < pts.length - 1 && <><circle cx={x(hiI)} cy={y(t.high.value)} r="3.5" style={{ fill: C.ink }} /><text x={x(hiI)} y={y(t.high.value) - 9} textAnchor="middle" style={T(11.5, 600, C.ink)}>High {say(t.high.value, unit)}</text></>}
      {loI > 0 && loI < pts.length - 1 && <><circle cx={x(loI)} cy={y(t.low.value)} r="3.5" style={{ fill: C.muted }} />
        <text x={x(loI) + (loI <= 2 ? 8 : 0)} y={y(t.low.value) + 18} textAnchor={loI <= 2 ? "start" : "middle"} style={T(11.5, 600)}>Low {say(t.low.value, unit)}</text></>}
      <circle cx={x(pts.length - 1)} cy={y(t.now.value)} r="5" style={{ fill: C.mark }} />
      <text x={x(pts.length - 1)} y={y(t.now.value) + (hiI >= pts.length - 4 && hiI < pts.length - 1 ? 22 : -12)} textAnchor="end" style={T(13, 700, C.ink)}>{say(t.now.value, unit)}{t.yoy !== null ? ` · ${pctText(t.yoy)} YoY` : ""}</text>
      <text x={L} y={H - 8} style={T(11)}>{monthName(pts[0].month, true)}</text>
      <text x={(L + W - R) / 2} y={H - 8} textAnchor="middle" style={T(11)}>{monthName(pts[Math.floor(pts.length / 2)].month, true)}</text>
      <text x={W - R} y={H - 8} textAnchor="end" style={T(11)}>{monthName(pts.at(-1)!.month, true)}</text>
    </svg>
  );
}

/** Values on one line with labels set in two rows below, so neighbours do not collide. */
function DotLine({ rows, at, unit, y0, max, min = 0, W, L, R, refLabel }: { rows: { name: string; value: number; index?: number }[]; at?: number; unit: Unit;
  y0: number; max: number; min?: number; W: number; L: number; R: number; refLabel?: string }) {
  const x = (v: number) => L + ((v - min) / (max - min)) * (W - L - R);
  const sorted = [...rows].sort((a, b) => a.value - b.value);
  // each label takes the first row where it does not touch the one before it: two below the line, then one above
  const name = (n: string) => (n.length > 18 ? n.slice(0, 17) + "…" : n);
  const width = (r: { name: string; value: number; index?: number }) => Math.max(name(r.name).length, (say(r.value, unit) + (r.index !== undefined ? " · 0.0×" : "")).length) * 6.6 + 10;
  const ROWS = [28, 64, -46], ends = ROWS.map(() => -Infinity);
  const rowsAt = sorted.map((r) => {
    const left = x(r.value) - width(r) / 2;
    const k = Math.max(0, ROWS.findIndex((_, j) => left > ends[j]));
    ends[k] = x(r.value) + width(r) / 2;
    return ROWS[k];
  });
  return (
    <g>
      <line x1={L} x2={W - R} y1={y0} y2={y0} style={{ stroke: C.rule }} strokeWidth="2" />
      {/* the reference's label sits above the row of labels over the line, so the two never meet */}
      {at !== undefined && <><line x1={x(at)} x2={x(at)} y1={y0 - 66} y2={y0 + 12} style={{ stroke: C.ink }} strokeWidth="1.5" strokeDasharray="4 3" />
        <text x={x(at)} y={y0 - 72} textAnchor="middle" style={T(12.5, 700, C.ink)}>{refLabel} {say(at, unit)}</text></>}
      {sorted.map((r, i) => {
        const top = sorted.length - 1 === i, dy = rowsAt[i];
        return (
          <g key={r.name}>
            <circle cx={x(r.value)} cy={y0} r={top ? 10 : 8} style={{ fill: top ? C.mark : C.mark, fillOpacity: top ? 1 : 0.45 }} />
            <text x={x(r.value)} y={y0 + dy} textAnchor="middle" style={T(12, top ? 700 : 500, C.ink)}>{name(r.name)}</text>
            <text x={x(r.value)} y={y0 + dy + 15} textAnchor="middle" style={T(11.5)}>{say(r.value, unit)}{r.index !== undefined ? ` · ${r.index.toFixed(1)}×` : ""}</text>
          </g>
        );
      })}
    </g>
  );
}

function IndexDots({ b, unit }: { b: Index; unit: Unit }) {
  const W = 680;
  // values close together (the lowest above 60% of the highest) get an axis around them, not from zero, so they spread
  const vals = [...b.rows.map((r) => r.value), b.reference.value], hi = Math.max(...vals), lo = Math.min(...vals);
  const near = lo > 0.6 * hi, pad = near ? Math.max((hi - lo) * 0.35, hi * 0.02) : 0;
  const min = near ? Math.max(0, lo - pad) : 0, max = near ? hi + pad : niceMax(hi * 1.08);
  return (
    <svg viewBox={`0 0 ${W} 210`} width="100%" role="img" aria-label={b.title}>
      <DotLine rows={b.rows} at={b.reference.value} refLabel={cap(b.reference.name)} unit={unit} y0={116} min={min} max={max} W={W} L={60} R={60} />
    </svg>
  );
}

function RankBars({ b, unit }: { b: Rank; unit: Unit }) {
  const shown = b.rows.length <= 6 ? b.rows : [...b.rows.slice(0, 4), b.rows.at(-1)!];
  const more = b.rows.length - shown.length;
  const W = 640, L = 120, R = 130, max = niceMax(b.leader.value * 1.02), h = 26, gap = 22;
  const x = (v: number) => (v / max) * (W - L - R);
  const ys = shown.map((_, i) => 18 + i * (h + gap) + (more > 0 && i === shown.length - 1 ? 30 : 0));
  return (
    <svg viewBox={`0 0 ${W} ${shown.length * (h + gap) + (more ? 30 : 0) + 24}`} width="100%" role="img" aria-label={b.title}>
      {shown.map((r, i) => {
        const last = more > 0 && i === shown.length - 1;
        const y = ys[i];
        const lead = i === 0;
        return (
          <g key={r.name}>
            {last && <text x={L} y={y - 14} style={T(12)}>⋯ {more} more</text>}
            <text x={L - 10} y={y + 18} textAnchor="end" style={T(13, lead ? 700 : 500, C.ink)}>{r.label}</text>
            <rect x={L} y={y} width={x(r.value)} height={h} rx="4" style={{ fill: C.mark, fillOpacity: lead ? 1 : last ? 0.25 : 0.45 }} />
            <text x={L + x(r.value) + 8} y={y + 18} style={T(13, lead ? 700 : 500, C.ink)}>{say(r.value, unit)}{last ? " · lowest" : ""}</text>
            {i === 1 && <><path d={`M${L + x(r.value)} ${y - 4} V${y - 11} H${L + x(b.leader.value)} V${y - 15}`} fill="none" style={{ stroke: C.rise }} strokeWidth="1.5" />
              <text x={L + x(b.leader.value) + 8} y={y - 6} style={T(12, 600, C.rise)}>gap {say(b.runner_up.gap, unit)}</text></>}
          </g>
        );
      })}
    </svg>
  );
}

function BridgeBars({ b, unit, from, to }: { b: Bridge; unit: Unit; from?: string; to?: string }) {
  const W = 600, H = 270, base = 228, max = niceMax(Math.max(b.before, b.after) * 1.12), y = (v: number) => base - (v / max) * 190;
  const bars: [string, number, number, string, string][] = [  // label, from, to, fill, value text
    [from ? monthName(from) : "Before", 0, b.before, C.soft, say(b.before, unit)],
    [b.driver.name, b.before, b.before + b.driver.part, C.rise, change(b.driver.part, unit)],
    ...(Math.abs(b.rest) > Math.abs(b.change) * 0.005 ? [["Everything else", b.before + b.driver.part, b.after, C.mark, change(b.rest, unit)] as [string, number, number, string, string]] : []),
    [to ? monthName(to) : "After", 0, b.after, C.mark, say(b.after, unit)],
  ];
  const w = 90, step = (W - 80) / bars.length;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={b.title}>
      <line x1="30" x2={W - 20} y1={base} y2={base} style={{ stroke: C.rule }} />
      {bars.map(([label, from, to, fill, text], i) => {
        const x0 = 50 + i * step, top = y(Math.max(from, to)), hgt = Math.max(2, Math.abs(y(from) - y(to)));
        return (
          <g key={i}>
            <rect x={x0} y={top} width={w} height={hgt} rx="3" style={{ fill, fillOpacity: i === bars.length - 1 ? 1 : i === 0 ? 1 : 0.85 }} />
            {i < bars.length - 1 && <line x1={x0 + w} x2={x0 + step} y1={y(to)} y2={y(to)} style={{ stroke: C.muted }} strokeDasharray="2 2" />}
            <text x={x0 + w / 2} y={top - 8} textAnchor="middle" style={T(12.5, 700, i === 1 ? C.rise : C.ink)}>{text}</text>
            <text x={x0 + w / 2} y={base + 18} textAnchor="middle" style={T(12, 500, C.ink2)}>{label.length > 16 ? label.slice(0, 15) + "…" : label}</text>
          </g>
        );
      })}
    </svg>
  );
}

function MixShift({ b }: { b: Mix }) {
  const row = (label: string, share: number, strong: boolean) => (
    <>
      <span className="text-[13px] text-[var(--d-ink-2)]">{label}</span>
      <span className="flex h-8 overflow-hidden rounded-md bg-[var(--d-paper)] text-[12px] font-semibold">
        <span className="flex items-center pl-2.5 text-white" style={{ width: `${Math.max(1, Math.min(100, share * 100))}%`, background: "var(--d-rise)" }}>{strong && share >= 0.12 ? `${(share * 100).toFixed(1)}%` : ""}</span>
        {(!strong || share < 0.12) && <span className="flex items-center pl-2.5 text-[var(--d-ink-2)]">{(share * 100).toFixed(1)}%</span>}
      </span>
    </>
  );
  return (
    <div className="mt-6 grid grid-cols-[150px_1fr] items-center gap-x-3.5 gap-y-4">
      {row("Share of the base", b.held, false)}
      {row("Share of the change", b.carries, true)}
      <p className="col-span-2 mt-2 text-[13px] text-[var(--d-ink-2)]"><span aria-hidden style={{ color: "var(--d-rise)" }}>■</span> {b.name}</p>
    </div>
  );
}

function CompareTable({ b, unit }: { b: Table; unit: Unit }) {
  return (
    <table className="num mt-2 w-full text-[14px]">
      <tbody>
        {b.rows.map((r, i) => (
          <tr key={r.label} className="border-b border-[var(--d-rule)]">
            <th scope="row" className={`py-2.5 text-left ${i === 0 ? "font-semibold text-[var(--d-ink)]" : "font-normal text-[var(--d-ink-2)]"}`}>{r.label}</th>
            <td className={`text-right ${i === 0 ? "font-semibold text-[var(--d-ink)]" : "text-[var(--d-ink-2)]"}`}>{say(r.value, unit)}</td>
            <td className="w-32 text-right text-[var(--d-muted)]">{r.pct !== undefined && r.pct !== null ? `${pctText(r.pct)} ${r.basis}` : ""}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// ------------------------------------------------------------------ fused visuals

function GhostArrow({ b, unit }: { b: Index; unit: Unit }) {
  const W = 680, L = 28, R = 28, max = niceMax(Math.max(...b.rows.map((r) => r.value), b.reference.value, b.year_ago ?? 0) * 1.08);
  const x = (v: number) => L + (v / max) * (W - L - R), now = b.reference.value, was = b.year_ago;
  const p = was ? now / was - 1 : null;
  return (
    <svg viewBox={`0 0 ${W} 300`} width="100%" role="img" aria-label={b.fused}>
      <defs><marker id="ga-head" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="8" markerHeight="8" orient="auto"><path d="M0 0 L10 5 L0 10 z" style={{ fill: C.rise }} /></marker></defs>
      <line x1={L} x2={W - R} y1="120" y2="120" style={{ stroke: C.ink }} strokeWidth="2" />
      {[0, 0.5, 1].map((f) => <g key={f}><line x1={x(max * f)} x2={x(max * f)} y1="114" y2="126" style={{ stroke: C.ink }} /><text x={x(max * f)} y="142" textAnchor="middle" style={T(11)}>{tick(max * f, unit)}</text></g>)}
      {was !== null && was !== undefined && <>
        <circle cx={x(was)} cy="86" r="15" fill="none" style={{ stroke: C.rise }} strokeWidth="1.5" strokeDasharray="3 3" />
        <text x={x(was)} y="58" textAnchor="middle" style={T(12, 600, C.rise)}>a year ago · {say(was, unit)}</text>
        {Math.abs(x(now) - x(was)) > 40 && <path d={`M${x(was) + (now > was ? 18 : -18)} 86 L ${x(now) + (now > was ? -22 : 22)} 86`} style={{ stroke: C.rise }} strokeWidth="2.2" markerEnd="url(#ga-head)" />}
        {p !== null && <text x={(x(was) + x(now)) / 2} y="78" textAnchor="middle" style={T(12, 700, C.rise)}>{pctText(p)}</text>}
      </>}
      <circle cx={x(now)} cy="86" r="17" style={{ fill: C.mark }} />
      <text x={x(now)} y="44" textAnchor="middle" style={T(15, 700, C.ink)}>{say(now, unit)}</text>
      <line x1={x(now)} x2={x(now)} y1="104" y2="190" style={{ stroke: C.ink }} strokeDasharray="2 3" />
      <DotLine rows={b.rows} unit={unit} y0={190} max={max} W={W} L={L} R={R} />
      <text x={L} y="292" style={T(11.5)}>inside {b.reference.name}, by {b.column.toLowerCase()}</text>
    </svg>
  );
}

function Ribbon({ t, unit }: { t: Trend; unit: Unit }) {
  const r = t.ribbon;
  if (r.length < 6) return <TrendLine t={t} unit={unit} />;
  const W = 600, L = 46, R = 78, top = 34, bot = 212, max = niceMax(Math.max(...r.flatMap((p) => [p.value, p.year_before])) * 1.08);
  const x = (i: number) => L + (i * (W - L - R)) / (r.length - 1), y = (v: number) => bot - (v / max) * (bot - top);
  const cur = r.map((p, i) => `${x(i)},${y(p.value)}`), pri = r.map((p, i) => `${x(i)},${y(p.year_before)}`);
  const g0 = r[0].value - r[0].year_before, g1 = r.at(-1)!.value - r.at(-1)!.year_before;
  return (
    <svg viewBox={`0 0 ${W} 250`} width="100%" role="img" aria-label={t.fused}>
      {[0.25, 0.5, 0.75].map((f) => <g key={f}><line x1={L} x2={W - R} y1={y(max * f)} y2={y(max * f)} style={{ stroke: C.rule }} /><text x={L - 8} y={y(max * f) + 4} textAnchor="end" style={T(11)}>{tick(max * f, unit)}</text></g>)}
      <line x1={L} x2={W - R} y1={bot} y2={bot} style={{ stroke: C.muted, strokeOpacity: 0.5 }} />
      <polygon points={[...cur, ...[...pri].reverse()].join(" ")} style={{ fill: g1 >= 0 ? C.rise : C.fall, fillOpacity: 0.2 }} />
      <polyline points={pri.join(" ")} fill="none" style={{ stroke: C.muted }} strokeWidth="1.8" strokeDasharray="4 3" />
      <polyline points={cur.join(" ")} fill="none" style={{ stroke: C.mark }} strokeWidth="2.6" strokeLinejoin="round" />
      <line x1={x(0)} x2={x(0)} y1={y(r[0].value)} y2={y(r[0].year_before)} style={{ stroke: C.rise }} strokeWidth="2" />
      <text x={x(0) + 8} y={(y(r[0].value) + y(r[0].year_before)) / 2 + 4} style={T(12, 600, C.rise)}>{change(g0, unit)}</text>
      <line x1={x(r.length - 1)} x2={x(r.length - 1)} y1={y(r.at(-1)!.value)} y2={y(r.at(-1)!.year_before)} style={{ stroke: C.rise }} strokeWidth="2" />
      <text x={x(r.length - 1) + 8} y={Math.min(y(r.at(-1)!.value), y(r.at(-1)!.year_before)) + Math.max(4, Math.abs(y(r.at(-1)!.value) - y(r.at(-1)!.year_before)) / 2 + 4)} style={T(12.5, 700, C.rise)}>{change(g1, unit)}</text>
      {/* which line is which: a legend, so the end of the lines stays clear for the gap */}
      <line x1={L} x2={L + 22} y1="10" y2="10" style={{ stroke: C.mark }} strokeWidth="2.6" /><text x={L + 28} y="14" style={T(11.5, 600, C.ink)}>{`${MON[Number(r[0].month.slice(5, 7)) - 1]} '${r[0].month.slice(2, 4)} – ${MON[Number(r.at(-1)!.month.slice(5, 7)) - 1]} '${r.at(-1)!.month.slice(2, 4)}`}</text>
      <line x1={L + 150} x2={L + 172} y1="10" y2="10" style={{ stroke: C.muted }} strokeWidth="1.8" strokeDasharray="4 3" /><text x={L + 178} y="14" style={T(11.5)}>the year before</text>
      {r.map((p, i) => (i % 3 === 0 || i === r.length - 1) && <text key={p.month} x={x(i)} y="236" textAnchor="middle" style={T(11)}>{MON[Number(p.month.slice(5, 7)) - 1]}</text>)}
    </svg>
  );
}

function GapToLeader({ b, unit }: { b: Rank; unit: Unit }) {
  const W = 600, L = 28, R = 40, lo = Math.min(...b.rows.map((r) => r.value)), hi = b.leader.value;
  const from = Math.max(0, lo - (hi - lo) * 0.15), to = hi + (hi - lo) * 0.06 || hi * 1.05;
  const x = (v: number) => L + ((v - from) / (to - from || 1)) * (W - L - R);
  const near = b.rows.filter((r) => b.near.includes(r.name));
  const others = b.rows.slice(1).filter((r) => !b.near.includes(r.name));
  return (
    <svg viewBox={`0 0 ${W} 250`} width="100%" role="img" aria-label={b.fused}>
      {near.length > 0 && <><rect x={x(near.at(-1)!.value) - 16} y="66" width={x(hi) - x(near.at(-1)!.value) + 32} height="60" rx="8" style={{ fill: C.mark, fillOpacity: 0.08 }} />
        <text x={(x(near.at(-1)!.value) + x(hi)) / 2} y="60" textAnchor="middle" style={T(11.5, 500, C.ink2)}>within {say(hi - near.at(-1)!.value, unit)}</text></>}
      <line x1={L} x2={W - R} y1="126" y2="126" style={{ stroke: C.ink }} strokeWidth="2" />
      <text x={L} y="146" style={T(11)}>{tick(from, unit)}</text><text x={W - R} y="146" textAnchor="end" style={T(11)}>{tick(to, unit)}</text>
      {from > 0 && <text x={L} y="164" style={T(11)}>axis starts at {tick(from, unit)}</text>}
      {[...others, ...near].map((r) => <g key={r.name}><circle cx={x(r.value)} cy="100" r="11" style={{ fill: C.mark, fillOpacity: b.near.includes(r.name) ? 0.5 : 0.25 }} />
        <text x={x(r.value)} y="104" textAnchor="middle" style={T(9, 700, C.ink)}>{r.name.slice(0, 3)}</text></g>)}
      <circle cx={x(hi)} cy="100" r="15" style={{ fill: C.mark }} /><text x={x(hi)} y="104" textAnchor="middle" style={T(10, 700, C.sheet)}>{b.leader.name.slice(0, 3)}</text>
      <text x={x(hi)} y="80" textAnchor="middle" style={T(13, 700, C.ink)}>{say(hi, unit)}</text>
      {[b.rows[1], ...(others.length ? [b.floor] : [])].filter((r, i, a) => a.findIndex((z) => z.name === r.name) === i).map((r, i) => {
        const yy = 196 + i * 30;
        return <g key={r.name}><path d={`M${x(r.value)} ${yy - 10} L${x(r.value)} ${yy} L${x(hi)} ${yy} L${x(hi)} ${yy - 10}`} fill="none" style={{ stroke: C.rise, strokeOpacity: i ? 0.6 : 1 }} strokeWidth="1.4" />
          <text x={(x(r.value) + x(hi)) / 2} y={yy + 16} textAnchor="middle" style={T(12, 600, C.rise)}>{r.label} −{say(hi - r.value, unit)}</text></g>;
      })}
    </svg>
  );
}

function AreaRect({ b }: { b: Rect }) {
  const [u0, u1] = b.util.values, [c0, c1] = b.cost.values, e = b.effects;
  const W = 600, ox = 54, oy = 250, sw = 300 / Math.max(u0, u1), sh = 200 / Math.max(c0, c1);
  const w0 = u0 * sw, w1 = u1 * sw, h0 = c0 * sh, h1 = c1 * sh;
  const share = (v: number) => e.total ? `${Math.round((v / e.total) * 100)}%` : "";
  return (
    <svg viewBox={`0 0 ${W} 300`} width="100%" role="img" aria-label={`${b.fused}. ${b.util.label} ${say(u0, "number")} to ${say(u1, "number")}; ${b.cost.label} ${say(c0, "money")} to ${say(c1, "money")}.`}>
      <line x1={ox} x2={ox + 330} y1={oy} y2={oy} style={{ stroke: C.ink }} /><line x1={ox} x2={ox} y1={oy} y2={oy - 222} style={{ stroke: C.ink }} />
      <rect x={ox} y={oy - h1} width={w1} height={h1} style={{ fill: C.mark, fillOpacity: 0.1 }} />
      <rect x={ox} y={oy - h0} width={w0} height={h0} style={{ fill: C.mark, fillOpacity: 0.22, stroke: C.mark }} strokeWidth="1.5" strokeDasharray="5 4" />
      {h1 > h0 && <rect x={ox} y={oy - h1} width={w0} height={h1 - h0} style={{ fill: C.rise }} />}
      {w1 > w0 && <rect x={ox + w0} y={oy - h0} width={w1 - w0} height={h0} style={{ fill: C.other }} />}
      {h1 > h0 && w1 > w0 && <rect x={ox + w0} y={oy - h1} width={w1 - w0} height={h1 - h0} style={{ fill: C.soft }} />}
      <text x={ox + w0 / 2} y={oy - h0 / 2 - 6} textAnchor="middle" style={T(12.5, 600, C.ink2)}>{monthName(b.months[0])}</text>
      <text x={ox + w0 / 2} y={oy - h0 / 2 + 16} textAnchor="middle" style={T(20, 700, C.ink)}>{say(b.pmpm[0], "money")}</text>
      {h1 - h0 > 18 && <text x={ox + w0 / 2} y={oy - h0 - (h1 - h0) / 2 + 5} textAnchor="middle" style={T(13, 700, "#ffffff")}>{change(e.price, "money")} {b.cost.label.toLowerCase()}</text>}
      <text x={ox + w1 + 14} y={oy - h1 + 4} style={T(12.5, 700, C.ink)}>{monthName(b.months[1])} {say(b.pmpm[1], "money")}</text>
      <text x={ox + w1 + 14} y={oy - h0 / 2} style={T(13, 700, C.other)}>{change(e.volume, "money")}</text>
      <text x={ox + w1 + 14} y={oy - h0 / 2 + 16} style={T(12)}>{b.util.label.toLowerCase()}</text>
      <text x={ox + 165} y={oy + 22} textAnchor="middle" style={T(12)}>{b.util.label} → {say(u0, "number")} → {say(u1, "number")}</text>
      <text x={ox - 18} y={oy - 110} textAnchor="middle" transform={`rotate(-90 ${ox - 18} ${oy - 110})`} style={T(12)}>{b.cost.label} →</text>
      {[["price", e.price, C.rise], ["volume", e.volume, C.other], ["both", e.both, C.soft]].map(([k, v, fill], i) => (
        <g key={k as string}><rect x="452" y={208 + i * 22} width="12" height="12" style={{ fill: fill as string }} /><text x="470" y={218 + i * 22} style={T(12, 500, C.ink)}>{k as string} {share(v as number)}</text></g>
      ))}
    </svg>
  );
}

// ------------------------------------------------------------------ the two visuals, by kind

type Pick = { key: string; title: string; draw: ReactNode; cell?: string };
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** The two visuals for the card's kind, in the chosen set (ANSWER_CARD_SPEC.md, "Which blocks the page draws"). */
export function visualsOf(card: Card, set: VisualSet): Pick[] {
  const b = card.blocks, u = card.unit, f = set === "fused";
  // the ribbon pairs months with the same month a year before; a yearly trend has none, so it draws as a line
  const trend = (t: Trend | undefined, key = "trend", cell?: string): Pick | null => t ? { key, cell, title: f ? t.fused : t.title, draw: f && t.ribbon.length > 1 ? <Ribbon t={t} unit={u} /> : <TrendLine t={t} unit={u} /> } : null;
  const table: Pick | null = b.table ? { key: "table", title: b.table.title, draw: <CompareTable b={b.table} unit={u} /> } : null;
  const out: (Pick | null)[] = [];
  if (card.kind === "level") {
    const idx: Pick | null = b.index ? { key: "index", title: f ? b.index.fused : b.index.title, draw: f ? <GhostArrow b={b.index} unit={u} /> : <IndexDots b={b.index} unit={u} /> } : null;
    out.push(...(f ? [idx, trend(b.trend)] : [trend(b.trend), idx]));
    if (!idx) out.push(table);
  } else if (card.kind === "movement") {
    out.push(trend(b.trend), table);
  } else if (["rank", "rank_movement", "compare_values"].includes(card.kind)) {
    out.push(b.rank ? { key: "rank", title: f ? b.rank.fused : b.rank.title, draw: f ? <GapToLeader b={b.rank} unit={u} /> : <RankBars b={b.rank} unit={u} /> } : null,
      trend(b.leader_trend, "leader_trend", b.rank?.leader.label) ?? trend(b.trend));
  } else if (card.kind === "why") {
    if (f && b.rect) out.push({ key: "rect", title: b.rect.fused, draw: <AreaRect b={b.rect} /> });
    else if (b.bridge) out.push({ key: "bridge", title: f ? b.bridge.fused : b.bridge.title, draw: <BridgeBars b={b.bridge} unit={u} from={card.before?.month} to={card.after?.month} /> });
    if (f) out.push(trend(b.trend));
    else if (b.mix) out.push({ key: "mix", title: b.mix.title, draw: <MixShift b={b.mix} /> });
    else if (b.rect) out.push({ key: "rect", title: b.rect.title, draw: <AreaRect b={b.rect} /> });
    if (!out.some(Boolean)) out.push(trend(b.trend), table);
  } else out.push(trend(b.trend), table);
  return out.filter((x): x is Pick => !!x).slice(0, 2);
}

/** The visuals' row: each in its own card, titled by its finding. */
export function CardVisuals({ card, set }: { card: Card; set: VisualSet }) {
  const picks = visualsOf(card, set);
  if (!picks.length) return null;
  return (
    <div className={`mt-5 grid grid-cols-1 gap-5 ${picks.length > 1 ? "lg:grid-cols-2" : ""}`}>
      {picks.map((p) => (
        <section key={p.key} className="flex min-w-0 flex-col rounded-2xl bg-[var(--d-sheet)] p-5 shadow-[0_1px_2px_rgba(20,35,56,.06)] ring-1 ring-[var(--d-rule)]">
          <h2 className="cond text-[16.5px] font-semibold leading-snug text-[var(--d-ink)]">{p.title}</h2>
          <p className="mt-0.5 text-[12.5px] text-[var(--d-muted)]">{card.label} · {p.cell ?? (p.key === "rank" ? `by ${card.blocks.rank?.column.toLowerCase()}` : card.cell)} · {monthName(card.month)}</p>
          <div className="mt-3 min-w-0">{p.draw}</div>
        </section>
      ))}
    </div>
  );
}

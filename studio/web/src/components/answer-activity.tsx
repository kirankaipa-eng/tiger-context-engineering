"use client";
/* What the analyst did for an answer, as it happens: a timer that runs until the answer is in, and a bullet list
   of the work (reading the question, each tool call with the steps it ran, writing the answer), each with its
   time. Times are taken in the browser as the events arrive. */

import { Check, ChevronDown, ChevronRight, Loader2, Timer } from "lucide-react";
import { useEffect, useState } from "react";

export type Activity = {
  label: string;
  start: number;
  end?: number;
  /** a tool's steps as it reported them: "R1 ok · Total PMPM by Member[State] · filters: …" */
  steps?: string[];
  /** where the numbers came from, from the step's footnotes */
  engine?: string;
};

const secs = (ms: number) => (ms < 10_000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms / 1000)}s`);

/** Ticks while `end` is unset. */
export function Elapsed({ start, end }: { start: number; end?: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (end) return;
    const t = setInterval(() => setNow(Date.now()), 100);
    return () => clearInterval(t);
  }, [end]);
  return <span className="tabular-nums">{secs((end ?? now) - start)}</span>;
}

/** A tool's summary as its step heads and the engine its footnotes name. */
export function stepsOf(summary: string): Pick<Activity, "steps" | "engine"> {
  const lines = summary.split("\n");
  let steps = lines.filter((l) => /^\s*R\d+ /.test(l)).map((l) => l.trim().split(" | ")[0].slice(0, 160));
  if (!steps.length && lines[0]?.trim()) steps = [lines[0].trim().slice(0, 200)];  // e.g. Jev's reading
  const foot = lines.find((l) => l.includes("footnotes (on screen under the chart):"));
  const engine = foot?.match(/Computed by [^.]+\./)?.[0];
  return { ...(steps.length ? { steps } : {}), ...(engine ? { engine } : {}) };
}

function Item({ a, last }: { a: Activity; last: boolean }) {
  const [open, setOpen] = useState(false);
  const more = !!(a.steps?.length || a.engine);
  return (
    <li className="relative pl-6">
      {!last && <span className="absolute left-[7px] top-5 h-[calc(100%-8px)] w-px bg-[var(--d-rule)]" />}
      <span className="absolute left-0 top-[3px] grid h-[15px] w-[15px] place-items-center">
        {a.end ? <Check size={13} className="text-[var(--d-teal)]" /> : <Loader2 size={13} className="animate-spin text-[var(--d-muted)]" />}
      </span>
      <button type="button" disabled={!more} onClick={() => setOpen((o) => !o)}
        className="flex w-full items-baseline gap-2 text-left disabled:cursor-default">
        <span className={a.end ? "text-[var(--d-ink)]" : "pulse-soft text-[var(--d-ink)]"}>{a.label}</span>
        {more && (open ? <ChevronDown size={12} className="self-center" /> : <ChevronRight size={12} className="self-center" />)}
        <span className="ml-auto shrink-0 text-[var(--d-muted)]"><Elapsed start={a.start} end={a.end} /></span>
      </button>
      {open && more && (
        <div className="mb-1 mt-1 space-y-0.5 text-[12px] text-[var(--d-muted)]">
          {a.steps?.map((s, i) => <p key={i} className="font-mono [overflow-wrap:anywhere]">{s}</p>)}
          {a.engine && <p>{a.engine}</p>}
        </div>
      )}
    </li>
  );
}

/** The timer, and the activity list under it (open while the answer is coming, folded once it is in). */
export function AnswerActivity({ items, started, took, live }: { items: Activity[]; started?: number; took?: number; live: boolean }) {
  const [shown, setShown] = useState<boolean | null>(null);
  if (!started) return null;
  const open = shown ?? live;
  const now = items.find((a) => !a.end);
  return (
    <div className="mt-2 text-[13px]">
      <button type="button" onClick={() => setShown(!open)} className="flex items-center gap-1.5 text-[var(--d-muted)] hover:text-[var(--d-ink)]">
        <Timer size={13} />
        {live ? <>Working · <Elapsed start={started} />{now ? ` · ${now.label}` : ""}</>
          : <>Answered in <Elapsed start={started} end={started + (took ?? 0)} /></>}
        {items.length > 0 && <span>· {open ? "hide" : "show"} the steps ({items.length})</span>}
      </button>
      {open && items.length > 0 && (
        <ol className="mt-2 max-w-2xl space-y-1.5 border-l-0">{items.map((a, i) => <Item key={i} a={a} last={i === items.length - 1} />)}</ol>
      )}
    </div>
  );
}

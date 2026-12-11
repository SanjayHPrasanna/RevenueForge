import { useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import { Award, BookOpen, Boxes, ChevronDown, ChevronRight, Cpu, FileText, Rocket, Search, Users } from "lucide-react";
import { Fragment, useMemo, useState } from "react";
import { Empty, PageLoader } from "../components/ui";
import { api } from "../lib/api";

type Row = {
  technology: string; status: string; capabilities: string[]; people: number; roles: { role: string; people: number }[];
  certifications: string[]; case_studies: string[]; accelerators: string[]; asked: number; unmet: number; deals: number;
};
type Dim = "technologies" | "capabilities" | "roles" | "certifications" | "case_studies" | "accelerators";

const STATUS: Record<string, { cls: string; help: string }> = {
  Proven: { cls: "bg-ok/[.13] text-ok", help: "People with the skill and a past project that used it" },
  Covered: { cls: "bg-fit-strong-soft text-fit-strong-ink", help: "People with the skill, plus a capability or certificate" },
  "Skills only": { cls: "bg-fit-partial-soft text-fit-partial-ink", help: "People have it, but no capability, certificate or project on record" },
  "No people": { cls: "bg-fit-confirm-soft text-ink-soft", help: "On paper (capability, project or certificate) but nobody lists the skill" },
  Gap: { cls: "bg-fit-gap-soft text-fit-gap-ink", help: "RFPs ask for it and you have nothing on record" },
};
const ORDER = ["Gap", "No people", "Skills only", "Covered", "Proven"];

// The star: Technology in the middle, each library table around it, joined on technology.
const POINTS: { dim: Dim | "requirements"; label: string; icon: any; join: string; count: (c: any) => number; sub?: (c: any) => string; x: number; y: number }[] = [
  { dim: "capabilities", label: "Capabilities", icon: Boxes, join: "uses technology", count: (c) => c.capabilities, x: 100, y: 50 },
  { dim: "roles", label: "People & roles", icon: Users, join: "skilled in", count: (c) => c.people, sub: (c) => `${c.roles} roles`, x: 300, y: 50 },
  { dim: "certifications", label: "Certifications", icon: Award, join: "certifies", count: (c) => c.certifications, x: 500, y: 50 },
  { dim: "case_studies", label: "Case studies", icon: BookOpen, join: "used technology", count: (c) => c.case_studies, x: 100, y: 250 },
  { dim: "accelerators", label: "Accelerators", icon: Rocket, join: "speeds up", count: (c) => c.accelerators, x: 300, y: 250 },
  { dim: "requirements", label: "RFP requirements", icon: FileText, join: "asks for", count: (c) => c.requirements, x: 500, y: 250 },
];

function Chip({ s }: { s: string }) {
  return <span className={clsx("chip", STATUS[s]?.cls)} title={STATUS[s]?.help}>{s}</span>;
}

function List({ items, empty = "None" }: { items: string[]; empty?: string }) {
  if (!items.length) return <span className="text-ink-faint">{empty}</span>;
  return <ul className="space-y-0.5">{items.map((x) => <li key={x} className="leading-snug">{x}</li>)}</ul>;
}

function Num({ n, names }: { n: number; names?: string[] }) {
  return <span className={clsx("num", n ? "text-ink font-semibold" : "text-ink-faint")} title={names?.length ? names.join("\n") : undefined}>{n || "–"}</span>;
}

function TechTable({ rows, dealId }: { rows: Row[]; dealId: string }) {
  const [q, setQ] = useState("");
  const [only, setOnly] = useState<string>("");
  const [open, setOpen] = useState<string | null>(null);
  const counts = useMemo(() => rows.reduce((m: Record<string, number>, r) => ({ ...m, [r.status]: (m[r.status] || 0) + 1 }), {}), [rows]);
  const shown = rows.filter((r) => (!q || r.technology.toLowerCase().includes(q.toLowerCase()) || r.capabilities.some((c) => c.toLowerCase().includes(q.toLowerCase())))
    && (!only || r.status === only));
  return (
    <div>
      <div className="flex flex-wrap items-center gap-2 px-5 py-3 border-b border-line-soft">
        <div className="relative w-full sm:w-64"><Search className="h-4 w-4 absolute left-3 top-1/2 -translate-y-1/2 text-ink-faint" />
          <input className="input h-9 w-full pl-9" placeholder="Find a technology or capability" value={q} onChange={(e) => setQ(e.target.value)} /></div>
        <button onClick={() => setOnly("")} className={clsx("chip border h-7 px-2.5", !only ? "bg-brand-600 text-white border-brand-600" : "bg-surface border-line text-ink-soft")}>All {rows.length}</button>
        {ORDER.filter((s) => counts[s]).map((s) => (
          <button key={s} onClick={() => setOnly(only === s ? "" : s)} title={STATUS[s].help}
            className={clsx("chip border h-7 px-2.5", only === s ? "bg-brand-600 text-white border-brand-600" : "bg-surface border-line text-ink-soft")}>{s} {counts[s]}</button>
        ))}

      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[900px] text-[13px]">
          <thead><tr>
            <th className="th w-8" /><th className="th">Technology</th><th className="th">Status</th>
            <th className="th text-right">Capabilities</th><th className="th text-right">People</th><th className="th text-right">Certifications</th>
            <th className="th text-right">Case studies</th><th className="th text-right">Accelerators</th>
            {dealId && <th className="th text-right">Asked in this RFP</th>}
          </tr></thead>
          <tbody>
            {shown.map((r) => {
              const isOpen = open === r.technology;
              return (
                <Fragment key={r.technology}>
                  <tr className={clsx("border-t border-line-soft cursor-pointer hover:bg-paper", isOpen && "bg-paper")} onClick={() => setOpen(isOpen ? null : r.technology)}>
                    <td className="td text-ink-muted">{isOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}</td>
                    <td className="td font-semibold text-ink">{r.technology}</td>
                    <td className="td"><Chip s={r.status} /></td>
                    <td className="td text-right"><Num n={r.capabilities.length} names={r.capabilities} /></td>
                    <td className="td text-right"><Num n={r.people} /></td>
                    <td className="td text-right"><Num n={r.certifications.length} names={r.certifications} /></td>
                    <td className="td text-right"><Num n={r.case_studies.length} names={r.case_studies} /></td>
                    <td className="td text-right"><Num n={r.accelerators.length} names={r.accelerators} /></td>
                    {dealId && <td className="td text-right">{r.asked ? <span className="num font-semibold">{r.asked} {r.asked === 1 ? "requirement" : "requirements"}
                      {r.unmet ? <span className="text-fit-gap-ink font-normal"> · {r.unmet} not fully met</span> : null}</span> : <span className="text-ink-faint">–</span>}</td>}
                  </tr>
                  {isOpen && (
                    <tr className="bg-paper">
                      <td />
                      <td colSpan={dealId ? 8 : 7} className="px-3 pb-4 pt-1">
                        <div className="text-[12.5px] text-ink-muted mb-3">{STATUS[r.status]?.help}.</div>
                        <div className="grid sm:grid-cols-2 lg:grid-cols-5 gap-4 text-[12.5px]">
                          <div><div className="font-semibold text-ink-soft mb-1">Capabilities</div><List items={r.capabilities} /></div>
                          <div><div className="font-semibold text-ink-soft mb-1">People by role</div>
                            <List items={r.roles.map((x) => `${x.role} · ${x.people}`)} empty="Nobody lists this skill" /></div>
                          <div><div className="font-semibold text-ink-soft mb-1">Certifications</div><List items={r.certifications} /></div>
                          <div><div className="font-semibold text-ink-soft mb-1">Case studies</div><List items={r.case_studies} /></div>
                          <div><div className="font-semibold text-ink-soft mb-1">Accelerators</div><List items={r.accelerators} /></div>
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
        {!shown.length && <div className="px-5 py-8 text-[13px] text-ink-muted">Nothing matches.</div>}
      </div>
    </div>
  );
}

function DimTable({ dim, t }: { dim: Dim; t: any }) {
  const [q, setQ] = useState("");
  const COLS: Record<string, { head: string[]; cells: (x: any) => any[]; key: (x: any) => string; text: (x: any) => string }> = {
    capabilities: { head: ["Capability", "Service line", "Technologies", "Proven by case studies"], key: (x) => x.name, text: (x) => `${x.name} ${x.technologies.join(" ")}`,
      cells: (x) => [<b key="n">{x.name}</b>, x.service_line || "–", x.technologies.join(", ") || "–", x.case_studies.length ? <List key="c" items={x.case_studies} /> : <span key="c" className="text-fit-partial-ink">None yet</span>] },
    roles: { head: ["Role", "People", "Top skills", "Certifications held", "Day rate"], key: (x) => x.role, text: (x) => `${x.role} ${x.top_skills.join(" ")}`,
      cells: (x) => [<b key="r">{x.role}</b>, <span key="h" className="num">{x.headcount}</span>, x.top_skills.join(", ") || "–", x.certifications.join(", ") || "–",
        x.rates.length ? <RateRange key="d" rates={x.rates} /> : <span key="d" className="text-fit-partial-ink">Not on the rate card</span>] },
    certifications: { head: ["Certification", "Kind", "Issuer", "Technologies", "People holding it"], key: (x) => x.name, text: (x) => `${x.name} ${x.issuer}`,
      cells: (x) => [<b key="n">{x.name}</b>, x.kind || "–", x.issuer || "–", x.technologies.join(", ") || "–", <span key="h" className="num">{x.holders || "–"}</span>] },
    case_studies: { head: ["Case study", "Industry", "Technologies", "Proves capability"], key: (x) => x.title, text: (x) => `${x.title} ${x.industry} ${x.technologies.join(" ")}`,
      cells: (x) => [<b key="n">{x.title}</b>, x.industry || "–", x.technologies.join(", ") || "–", x.proves.length ? <List key="p" items={x.proves} /> : "–"] },
    accelerators: { head: ["Accelerator", "Effort saving", "Technologies"], key: (x) => x.name, text: (x) => `${x.name} ${x.technologies.join(" ")}`,
      cells: (x) => [<b key="n">{x.name}</b>, x.saving ? `${x.saving}%` : "–", x.technologies.join(", ") || "–"] },
  };
  const c = COLS[dim];
  const rows = (t[dim] || []).filter((x: any) => !q || c.text(x).toLowerCase().includes(q.toLowerCase()));
  return (
    <div>
      <div className="px-5 py-3 border-b border-line-soft">
        <div className="relative w-full sm:w-64"><Search className="h-4 w-4 absolute left-3 top-1/2 -translate-y-1/2 text-ink-faint" />
          <input className="input h-9 w-full pl-9" placeholder="Search" value={q} onChange={(e) => setQ(e.target.value)} /></div>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[760px] text-[13px]">
          <thead><tr>{c.head.map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
          <tbody>{rows.map((x: any) => <tr key={c.key(x)} className="border-t border-line-soft align-top">{c.cells(x).map((v, i) => <td key={i} className="td">{v}</td>)}</tr>)}</tbody>
        </table>
        {!rows.length && <div className="px-5 py-8 text-[13px] text-ink-muted">Nothing here yet. Add it in the Knowledge library.</div>}
      </div>
    </div>
  );
}

export default function StarView() {
  const { data: deals } = useQuery({ queryKey: ["deals"], queryFn: () => api.get<any[]>("/deals") });
  const [dealId, setDealId] = useState("");
  const [dim, setDim] = useState<Dim>("technologies");
  const { data, isLoading } = useQuery({ queryKey: ["graph-star", dealId], queryFn: () => api.get<any>(`/graph/star${dealId ? `?deal_id=${dealId}` : ""}`) });
  const pick = (d: Dim | "requirements") => setDim(d === "requirements" ? "technologies" : d);
  const TABS: [Dim, string][] = [["technologies", dealId ? "Technologies in this RFP" : "Technologies (hub)"], ["capabilities", "Capabilities"], ["roles", "People & roles"],
    ["certifications", "Certifications"], ["case_studies", "Case studies"], ["accelerators", "Accelerators"]];
  return (
    <div className="px-4 lg:px-8 py-4 max-w-[1500px] space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div>
          <h1 className="font-display font-semibold text-[26px] md:text-[30px] leading-[1.05] tracking-[-0.025em] text-brand-950">Knowledge graph</h1>
          <p className="text-ink-muted text-sm mt-0.5">{dealId
            ? "Only this RFP: every technology it asks for, and what your library has for each. The tabs show just the capabilities, people, certificates, case studies and accelerators that match it."
            : "Your knowledge library as a table. Technology is the hub: every library table joins to it, so each row shows what you have for one technology. No deal or RFP data here."}</p>
        </div>
        <div className="flex-1" />
        <select className="input h-9 w-auto max-w-[320px]" value={dealId} onChange={(e) => { setDealId(e.target.value); setDim("technologies"); }} aria-label="Focus on a deal">
          <option value="">Whole company</option>
          {(deals || []).map((d: any) => <option key={d.id} value={d.id}>{d.name}</option>)}
        </select>
      </div>

      {isLoading || !data ? <PageLoader /> : !data.rows.length ? (
        <div className="card"><Empty icon={<Cpu className="h-8 w-8" />} title={dealId ? "No technologies found in this RFP" : "Nothing to show yet"}>
          {dealId ? "Its requirements don't name specific technologies, or it hasn't finished processing." : "Import your company pack in the Knowledge library to fill this in."}</Empty></div>
      ) : (
        <>
          {/* the star */}
          <section className="card p-4 md:p-5">
            <div className="relative">
              <svg className="absolute inset-0 w-full h-full pointer-events-none hidden md:block" viewBox="0 0 600 300" preserveAspectRatio="none" aria-hidden>
                {POINTS.filter((p) => dealId || p.dim !== "requirements").map((p) => <line key={p.dim} x1="300" y1="150" x2={p.x} y2={p.y} stroke="rgb(var(--b500) / .35)" strokeWidth="1.5" strokeDasharray="4 4" vectorEffect="non-scaling-stroke" />)}
              </svg>
              <div className="relative grid grid-cols-2 md:grid-cols-3 md:grid-rows-3 gap-3 md:gap-x-10 md:gap-y-4">
                {POINTS.slice(0, 3).map((p) => <Point key={p.dim} p={p} c={data.counts} on={dim === p.dim} onClick={() => pick(p.dim)} />)}
                <button onClick={() => setDim("technologies")}
                  className={clsx("col-span-2 md:col-span-1 md:col-start-2 md:row-start-2 rounded-2xl border-2 px-4 py-3 text-left transition",
                    "bg-surface shadow-lg", dim === "technologies" ? "border-brand-500 ring-2 ring-brand-500/30" : "border-brand-500/60 hover:border-brand-500")}>
                  <div className="flex items-center gap-2 text-[12px] font-semibold uppercase tracking-wide text-brand-700"><Cpu className="h-4 w-4" /> Hub</div>
                  <div className="font-bold text-[16px] mt-0.5">Technology</div>
                  <div className="num text-[22px] font-bold leading-tight">{data.counts.technologies}</div>
                  <div className="text-[12px] text-ink-muted">{dealId ? "asked for in this RFP" : "in your knowledge library"}</div>
                </button>
                {POINTS.slice(3).filter((p) => dealId || p.dim !== "requirements").map((p, i) => <Point key={p.dim} p={p} c={data.counts} on={p.dim !== "requirements" && dim === p.dim} onClick={() => pick(p.dim)}
                  className={clsx("md:row-start-3", ["md:col-start-1", "md:col-start-2", "md:col-start-3"][i])} />)}
              </div>
            </div>
            <div className="mt-4 flex flex-wrap gap-x-4 gap-y-1.5 text-[12px] text-ink-muted">
              {ORDER.slice().reverse().filter((s) => dealId || s !== "Gap").map((s) => <span key={s} className="inline-flex items-center gap-1.5"><Chip s={s} /> {STATUS[s].help}</span>)}
            </div>
          </section>

          {/* the tables */}
          <section className="card overflow-hidden">
            <div className="flex flex-wrap gap-1 px-4 pt-3 border-b border-line" role="tablist">
              {TABS.map(([k, l]) => (
                <button key={k} role="tab" aria-selected={dim === k} onClick={() => setDim(k)}
                  className={clsx("px-3 py-2 text-[13px] font-semibold border-b-2 -mb-px", dim === k ? "border-brand-600 text-ink" : "border-transparent text-ink-muted hover:text-ink")}>{l}</button>
              ))}
            </div>
            {dim === "technologies" ? <TechTable rows={data.rows} dealId={dealId} /> : <DimTable dim={dim} t={data.tables} />}
          </section>
        </>
      )}
    </div>
  );
}

function Point({ p, c, on, onClick, className }: { p: (typeof POINTS)[number]; c: any; on: boolean; onClick: () => void; className?: string }) {
  const I = p.icon;
  return (
    <button onClick={onClick} className={clsx("rounded-2xl border px-4 py-3 text-left bg-surface transition", on ? "border-brand-500 ring-2 ring-brand-500/30" : "border-line hover:border-brand-500/60", className)}>
      <div className="flex items-center gap-2 text-[12.5px] font-semibold text-ink-soft"><I className="h-4 w-4 text-brand-600" /> {p.label}</div>
      <div className="num text-[20px] font-bold leading-tight mt-0.5">{p.count(c)}</div>
      <div className="text-[11.5px] text-ink-muted">{p.sub ? `${p.sub(c)} · ` : ""}{p.join} → Technology</div>
    </button>
  );
}

/** A role usually has several rate-card lines (by level): show one range per location. */
function RateRange({ rates }: { rates: { location: string; day_rate: number; currency: string }[] }) {
  const by: Record<string, { cur: string; lo: number; hi: number }> = {};
  for (const r of rates) {
    const k = r.location || "Any";
    const v = Number(r.day_rate) || 0;
    by[k] = by[k] ? { ...by[k], lo: Math.min(by[k].lo, v), hi: Math.max(by[k].hi, v) } : { cur: r.currency, lo: v, hi: v };
  }
  return (
    <ul className="space-y-0.5 whitespace-nowrap">
      {Object.entries(by).map(([k, v]) => (
        <li key={k}><span className="text-ink-muted">{k}</span> <span className="num">{v.cur} {v.lo.toLocaleString()}{v.hi !== v.lo ? `–${v.hi.toLocaleString()}` : ""}</span></li>
      ))}
    </ul>
  );
}

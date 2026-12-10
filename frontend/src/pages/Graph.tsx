import { useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import { Network, X } from "lucide-react";
import StarView from "./GraphStar";
import { useEffect, useMemo, useRef, useState } from "react";
import ForceGraph2D from "react-force-graph-2d";
import { Empty, PageLoader } from "../components/ui";
import { api } from "../lib/api";

// Fixed categorical order (validated reference palette); never cycled.
const TYPES: { key: string; label: string; color: string }[] = [
  { key: "Requirement", label: "Requirement", color: "#2a78d6" },
  { key: "Capability", label: "Capability", color: "#eb6834" },
  { key: "Technology", label: "Technology", color: "#1baf7a" },
  { key: "Skill", label: "Skill", color: "#eda100" },
  { key: "CaseStudy", label: "Case study", color: "#e87ba4" },
  { key: "Architecture", label: "Architecture", color: "#008300" },
  { key: "Resource", label: "Resource", color: "#6250d6" },
  { key: "Cost", label: "Cost", color: "#e34948" },
  { key: "Accelerator", label: "Accelerator", color: "#8A99A3" },
  { key: "Certification", label: "Certification", color: "#8A99A3" },
  { key: "Deal", label: "Deal", color: "#4f7bff" },
];
const COLOR = Object.fromEntries(TYPES.map((t) => [t.key, t.color]));

function gravity(strength: number) {
  let nodes: any[] = [];
  const force = (alpha: number) => {
    for (const n of nodes) {
      n.vx -= (n.x || 0) * strength * alpha;
      n.vy -= (n.y || 0) * strength * alpha;
    }
  };
  force.initialize = (ns: any[]) => { nodes = ns; };
  return force;
}

// Labels are drawn after the nodes, most-connected first, skipping any that would overlap one already drawn.
function drawLabels(ctx: CanvasRenderingContext2D, scale: number, nodes: any[], sel: string | null, near: Set<string>) {
  const fs = 11 / scale;
  ctx.font = `500 ${fs}px Hanken Grotesk, sans-serif`;
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  const order = nodes.filter((n) => n.x != null).sort((a, b) =>
    Number(b.id === sel) - Number(a.id === sel) || Number(near.has(b.id)) - Number(near.has(a.id)) || b.degree - a.degree);
  const limit = scale < 1.5 ? 22 : scale < 3 ? 60 : 400;
  const boxes: number[][] = [];
  let drawn = 0;
  for (const n of order) {
    const must = n.id === sel || near.has(n.id);
    if (!must && (drawn >= limit || (sel && !near.has(n.id)))) continue;
    const label = n.label.length > 34 ? n.label.slice(0, 32) + "…" : n.label;
    const w = ctx.measureText(label).width, pad = 2 / scale;
    const x = n.x - w / 2 - pad, y = n.y + (n.type === "Deal" ? 14 : 7) / scale, h = fs + pad * 2;
    if (boxes.some(([bx, by, bw, bh]) => x < bx + bw && x + w + pad * 2 > bx && y < by + bh && y + h > by)) continue;
    boxes.push([x, y, w + pad * 2, h]);
    ctx.fillStyle = CANVAS().label;
    ctx.fillRect(x, y, w + pad * 2, h);
    ctx.fillStyle = n.id === sel ? CANVAS().ink : CANVAS().ink2;
    ctx.fillText(label, n.x, y + pad);
    drawn++;
  }
}

// the canvas can't read CSS variables, so it gets the current theme's colours
const dark = () => document.documentElement.getAttribute("data-theme") !== "light";
const CANVAS = () => dark()
  ? { bg: "rgba(0,0,0,0)", label: "rgba(11,19,42,0.8)", ink: "#eef3ff", ink2: "#cdd6ec", link: "rgba(170,190,255,0.22)", hot: "#6a93ff" }
  : { bg: "rgba(0,0,0,0)", label: "rgba(250,252,255,0.85)", ink: "#0d1630", ink2: "#29344f", link: "rgba(20,40,90,0.2)", hot: "#2f5cf0" };

function NetworkView() {
  const { data: deals } = useQuery({ queryKey: ["deals"], queryFn: () => api.get("/deals") });
  const [dealId, setDealId] = useState("");
  const [hidden, setHidden] = useState<Set<string>>(new Set(["Cost", "Requirement"]));
  const fg = useRef<any>(null);
  useEffect(() => { setHidden(new Set(dealId ? ["Cost"] : ["Cost", "Requirement"])); }, [dealId]);
  const [sel, setSel] = useState<string | null>(null);
  const { data, isLoading } = useQuery({ queryKey: ["graph", dealId], queryFn: () => api.get(`/graph${dealId ? `?deal_id=${dealId}` : ""}`) });
  const { data: detail } = useQuery({ queryKey: ["node", sel], queryFn: () => api.get(`/graph/node?key=${encodeURIComponent(sel!)}`), enabled: !!sel });
  const wrap = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 800, h: 600 });
  useEffect(() => {
    const ro = new ResizeObserver(([e]) => setSize({ w: e.contentRect.width, h: Math.max(480, e.contentRect.height) }));
    if (wrap.current) ro.observe(wrap.current);
    return () => ro.disconnect();
  }, []);
  const gd = useMemo(() => {
    if (!data) return { nodes: [], links: [] };
    const nodes = data.nodes.filter((n: any) => !hidden.has(n.type)).map((n: any) => ({ ...n }));
    const ids = new Set(nodes.map((n: any) => n.id));
    return { nodes, links: data.edges.filter((e: any) => ids.has(e.source) && ids.has(e.target)).map((e: any) => ({ ...e })) };
  }, [data, hidden]);
  const near = useMemo(() => {
    const s = new Set<string>();
    if (!sel) return s;
    for (const l of gd.links as any[]) {
      const a = typeof l.source === "object" ? l.source.id : l.source, b = typeof l.target === "object" ? l.target.id : l.target;
      if (a === sel) s.add(b);
      if (b === sel) s.add(a);
    }
    return s;
  }, [gd, sel]);
  // Forces are set once the graph is mounted with data: repel nodes, and pull every group gently toward the
  // centre so small groups that share nothing with the rest don't drift to the edges and shrink the view.
  useEffect(() => {
    const t = setTimeout(() => {
      const g = fg.current;
      if (!g?.d3Force) return;
      g.d3Force("charge")?.strength(-90);
      g.d3Force("link")?.distance(38);
      g.d3Force("gravity", gravity(0.07));
      g.d3ReheatSimulation?.();
    }, 0);
    return () => clearTimeout(t);
  }, [gd]);

  return (
    <div className="px-4 lg:px-8 py-6 max-w-[1500px]">
      <div className="flex flex-wrap items-end gap-3 mb-4">
        <div>
          <h1 className="font-display font-semibold text-[26px] md:text-[30px] leading-[1.05] tracking-[-0.025em] text-brand-950">Knowledge graph</h1>
          <p className="text-ink-muted text-sm mt-0.5">How your requirements, capabilities, technologies, skills, references, architecture, people and costs connect. It grows with every deal.</p>
        </div>
        <div className="flex-1" />
        <select className="input h-9 w-auto max-w-[320px]" value={dealId} onChange={(e) => { setDealId(e.target.value); setSel(null); }} aria-label="Focus on a deal">
          <option value="">Whole company</option>
          {(deals || []).map((d: any) => <option key={d.id} value={d.id}>{d.name}</option>)}
        </select>
      </div>
      <div className="flex flex-wrap gap-1.5 mb-3">
        {TYPES.map((t) => {
          const n = data?.counts?.[t.key] || 0;
          const off = hidden.has(t.key);
          return (
            <button key={t.key} disabled={!n} onClick={() => { const s = new Set(hidden); off ? s.delete(t.key) : s.add(t.key); setHidden(s); }}
              className={clsx("chip border h-7 px-2.5 text-[12px]", off || !n ? "bg-surface border-line text-ink-faint" : "bg-surface border-line text-ink")}>
              <span className="h-2.5 w-2.5 rounded-full" style={{ background: off || !n ? "rgb(var(--line) / .2)" : t.color }} />{t.label} <span className="num text-ink-muted">{n}</span>
            </button>
          );
        })}
      </div>
      <div className="grid lg:grid-cols-[minmax(0,1fr)_320px] gap-4">
        <div ref={wrap} className="card overflow-hidden h-[calc(100vh-240px)] min-h-[480px] bg-paper">
          {isLoading ? <PageLoader /> : gd.nodes.length === 0 ? (
            <Empty icon={<Network className="h-8 w-8" />} title="The graph is empty">Import your company pack in the Knowledge library to build it.</Empty>
          ) : (
            <ForceGraph2D
              ref={fg}
              graphData={gd}
              onEngineStop={() => fg.current?.zoomToFit(400, 40)}
              width={size.w}
              height={size.h}
              backgroundColor={CANVAS().bg}
              nodeRelSize={4}
              nodeVal={(n: any) => (n.type === "Deal" ? 10 : 1 + Math.min(6, n.degree / 3))}
              nodeColor={(n: any) => (sel && n.id !== sel ? COLOR[n.type] + "55" : COLOR[n.type])}
              linkColor={(l: any) => (sel && (l.source.id === sel || l.target.id === sel) ? CANVAS().hot : CANVAS().link)}
              linkWidth={(l: any) => (sel && (l.source.id === sel || l.target.id === sel) ? 1.6 : 0.6)}
              cooldownTicks={120}
              onNodeClick={(n: any) => setSel(n.id)}
              onBackgroundClick={() => setSel(null)}
              nodeLabel={(n: any) => `${n.type}: ${n.label}`}
              onRenderFramePost={(ctx: CanvasRenderingContext2D, scale: number) => drawLabels(ctx, scale, gd.nodes, sel, near)}
            />
          )}
        </div>
        <aside className="card p-5 h-fit">
          {!sel || !detail ? (
            <div className="text-sm text-ink-muted">
              <div className="font-bold text-ink text-[14px] mb-2">Explore</div>
              Click any node to see what it connects to. Focus on a deal to see the path from its requirements to your capabilities, people and costs.
              <div className="mt-4 num text-[13px] text-ink-soft">{data?.totals?.nodes ?? 0} nodes · {data?.totals?.edges ?? 0} connections in total</div>
            </div>
          ) : (
            <div>
              <div className="flex items-start gap-2">
                <span className="h-3 w-3 rounded-full mt-1.5 shrink-0" style={{ background: COLOR[detail.type] }} />
                <div className="min-w-0 flex-1">
                  <div className="text-[12px] text-ink-muted">{TYPES.find((t) => t.key === detail.type)?.label}</div>
                  <div className="font-bold leading-snug">{detail.label}</div>
                </div>
                <button className="btn-ghost h-7 px-1.5" onClick={() => setSel(null)} aria-label="Close"><X className="h-4 w-4" /></button>
              </div>
              {Object.keys(detail.props || {}).filter((k) => !["id", "deal_id"].includes(k)).length > 0 && (
                <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1 text-[12.5px]">
                  {Object.entries(detail.props).filter(([k]) => !["id", "deal_id"].includes(k)).map(([k, v]: any) => (
                    <div key={k} className="contents"><dt className="text-ink-muted capitalize">{k.replace(/_/g, " ")}</dt><dd className="num text-ink truncate">{String(v)}</dd></div>
                  ))}
                </dl>
              )}
              <div className="mt-4 text-[12.5px] font-semibold text-ink-soft">{detail.links.length} connections</div>
              <ul className="mt-2 space-y-1 max-h-[50vh] overflow-auto scroll-thin">
                {detail.links.map((l: any, i: number) => (
                  <li key={i}>
                    <button className="w-full text-left text-[12.5px] rounded px-2 py-1 hover:bg-paper flex gap-2" onClick={() => setSel(l.id)}>
                      <span className="h-2 w-2 rounded-full mt-1.5 shrink-0" style={{ background: COLOR[l.type] }} />
                      <span className="min-w-0"><span className="text-ink-muted">{l.rel.replace(/_/g, " ")} · </span><span className="text-ink">{l.label}</span></span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}

export default function GraphPage() {
  const [view, setView] = useState<"star" | "network">(() => {
    try { return (localStorage.getItem("rf-graph-view") as any) || "star"; } catch { return "star"; }
  });
  const pick = (v: "star" | "network") => { setView(v); try { localStorage.setItem("rf-graph-view", v); } catch { /* ignore */ } };
  return (
    <div>
      <div className="px-4 lg:px-8 pt-6 flex justify-end">
        <div className="inline-flex rounded-xl border border-line p-0.5 bg-surface" role="tablist" aria-label="Graph view">
          {([["star", "Table view"], ["network", "Network view"]] as const).map(([k, l]) => (
            <button key={k} role="tab" aria-selected={view === k} onClick={() => pick(k)}
              className={clsx("px-3 h-8 rounded-[10px] text-[13px] font-semibold", view === k ? "bg-brand-600 text-white" : "text-ink-muted hover:text-ink")}>{l}</button>
          ))}
        </div>
      </div>
      {view === "star" ? <StarView /> : <NetworkView />}
    </div>
  );
}

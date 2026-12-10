"""Management dashboard and the knowledge-graph API."""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select

from ..models import Capability, CaseStudy, Deal, DealStage, Employee, GraphEdge, GraphNode, Requirement
from ..security import Ctx, current_ctx
from ..services.solution import FX_PER_USD
from ..services import graph, llm
from ..services.masking import deal_masker

router = APIRouter(prefix="/api", tags=["insights"])


_AGG: dict[str, tuple] = {}  # tenant -> (fingerprint, saved at, aggregates)


def _req_aggregates(ctx, tid: str, deals) -> dict:
    """Counts over every requirement of the company. Reading them means decoding each one's match details, which grows
    with every deal, so the result is kept until a requirement or deal changes (checked with one cheap query), or 5 min."""
    from sqlalchemy import case
    fp = tuple(ctx.db.execute(select(func.count(), func.sum(case((Requirement.verified, 1), else_=0)), func.count(Requirement.match_status),
                                     func.sum(case((Requirement.category == Requirement.original_category, 1), else_=0)),
                                     func.sum(func.length(Requirement.category)),
                                     *[func.sum(case((Requirement.match_status == m, 1), else_=0)) for m in ("strong", "partial", "gap", "confirm")])
                              .where(Requirement.tenant_id == tid)).one())
    fp += (len(deals), max((str(d.updated_at) for d in deals), default=""))
    hit = _AGG.get(tid)
    if hit and hit[0] == fp and time.time() - hit[1] < 300:
        return hit[2]
    # Only the columns this page counts: loading whole requirement rows decoded every JSON field of every requirement.
    reqs = ctx.db.execute(select(Requirement.deal_id, Requirement.category, Requirement.original_category, Requirement.match_status,
                                 Requirement.verified, Requirement.match).where(Requirement.tenant_id == tid)).all()
    per_deal = defaultdict(Counter)
    for r in reqs:
        if r.match_status:
            per_deal[r.deal_id][r.match_status] += 1
    cat = Counter(r.category for r in reqs)
    match = Counter(r.match_status for r in reqs if r.match_status)
    reviewed = [r for r in reqs if r.verified]
    acc = round(sum(1 for r in reviewed if r.category == r.original_category) / len(reviewed) * 100, 1) if reviewed else None
    missing = Counter()
    for r in reqs:
        for t in (r.match or {}).get("technologies_missing", []):
            missing[t] += 1
    demand = Counter()
    for r in reqs:
        for e in (r.match or {}).get("evidence", [])[:1]:
            if e["type"] == "Capability":
                demand[e["name"]] += 1

    per_deal = {k: dict(v) for k, v in per_deal.items()}
    out = {"per_deal": per_deal, "cat": dict(cat), "match": dict(match), "missing": missing, "demand": demand, "total": len(reqs),
           "reviewed": len(reviewed), "acc": acc}
    _AGG[tid] = (fp, time.time(), out)
    return out


@router.get("/dashboard")
def dashboard(ctx: Ctx = Depends(current_ctx)):
    tid = ctx.tenant_id
    deals = ctx.db.scalars(select(Deal).where(Deal.tenant_id == tid).order_by(Deal.created_at.desc())).all()
    from .deals import _summaries
    pre = _summaries(ctx, [d.id for d in deals])  # statuses for every stage, content only for pricing and gaps
    pipeline_value = 0.0
    weighted = 0.0
    rows = []
    status_counts = Counter(d.status for d in deals)
    readiness = []
    first_draft = []
    for d in deals:
        st = pre[d.id]["stages"]
        pr = pre[d.id]["pricing"]
        g = pre[d.id]["gaps"]
        sel = next((s for s in pr.get("scenarios", []) if s["name"] == pr.get("selected", "Target")), None) if pr else None
        base = pr.get("currency") or ctx.tenant.currency or "USD"
        price = sel["price"] if sel else 0
        # pipeline totals in the company's currency; each deal shown in its RFP's currency
        val_usd = price / FX_PER_USD.get(base, 1) * FX_PER_USD.get(ctx.tenant.currency or "USD", 1)
        deal_val, deal_ccy = price * pr.get("fx_to_rfp", 1), pr.get("rfp_currency") or base
        if d.status not in ("won", "lost", "no_bid"):  # the pipeline is open deals; a decided deal has left it
            pipeline_value += val_usd
            weighted += val_usd * (g.get("readiness", 0) / 100)  # weighted by what the company can show today
        if g.get("readiness") is not None:
            readiness.append(g["readiness"])
        if (d.meta or {}).get("first_draft_seconds"):
            first_draft.append(d.meta["first_draft_seconds"])
        approved = sum(1 for s in st.values() if s.status == "approved")
        mask = deal_masker(d)
        rows.append({"id": d.id, "name": mask(d.name), "client": d.client_alias if d.confidential else d.client_name, "status": d.status,
                     "industry": d.industry, "engagement_type": d.engagement_type, "value": deal_val if sel else 0, "value_currency": deal_ccy if sel else None, "margin_pct": sel["margin_pct"] if sel else None,
                     "coverage_pct": g.get("coverage_pct"), "readiness": g.get("readiness"), "mitigated_readiness": g.get("mitigated_readiness"), "verdict": g.get("verdict"),
                     "approved_stages": approved, "created_at": d.created_at, "due_date": d.due_date})
    from ..models import User
    names = {u.id: u.name for u in ctx.db.scalars(select(User).where(User.tenant_id == tid))}
    owner_of = {d.id: d.owner_id for d in deals}
    for row in rows:
        oid = owner_of.get(row["id"])
        row["owner"] = {"id": oid, "name": names[oid]} if oid in names else None
    agg = _req_aggregates(ctx, tid, deals)
    for row in rows:
        row["match_mix"] = agg["per_deal"].get(row["id"], {})
    cat, match, missing, demand = agg["cat"], agg["match"], agg["missing"], agg["demand"]
    reviewed_n, acc, req_total = agg["reviewed"], agg["acc"], agg["total"]
    won = status_counts.get("won", 0)
    lost = status_counts.get("lost", 0)
    team = ctx.db.scalar(select(func.count()).select_from(Employee).where(Employee.tenant_id == tid))
    bench = ctx.db.scalar(select(func.count()).select_from(Employee).where(Employee.tenant_id == tid, Employee.availability >= 50))
    return {
        "kpis": {"deals": len(deals), "active": sum(1 for d in deals if d.status in ("processing", "in_review", "submitted")),
                 "pipeline_value": round(pipeline_value, 2), "weighted_pipeline": round(weighted, 2), "currency": ctx.tenant.currency,
                 "requirements": req_total, "avg_readiness": round(sum(readiness) / len(readiness)) if readiness else None,
                 "avg_first_draft_seconds": round(sum(first_draft) / len(first_draft), 1) if first_draft else None,
                 "win_rate": round(won / (won + lost) * 100) if (won + lost) else None, "won": won, "lost": lost,
                 "classification_accuracy": acc, "reviewed": reviewed_n, "people": team, "available_people": bench},
        "deals": rows[:50],
        "status_counts": dict(status_counts),
        "requirement_categories": dict(cat),
        "match_mix": dict(match),
        "skill_gaps": [{"technology": t, "requirements": n} for t, n in missing.most_common(10)],
        "capability_demand": [{"capability": c, "requirements": n} for c, n in demand.most_common(8)],
        "llm": llm.status(),
    }


@router.get("/graph")
def get_graph(deal_id: str | None = None, types: str = "", ctx: Ctx = Depends(current_ctx)):
    tl = [t for t in types.split(",") if t] or None
    data = graph.subgraph(ctx.db, ctx.tenant_id, deal_id, tl)
    counts = Counter(n["type"] for n in data["nodes"])
    total_nodes = ctx.db.scalar(select(func.count()).select_from(GraphNode).where(GraphNode.tenant_id == ctx.tenant_id))
    total_edges = ctx.db.scalar(select(func.count()).select_from(GraphEdge).where(GraphEdge.tenant_id == ctx.tenant_id))
    return {**data, "counts": dict(counts), "totals": {"nodes": total_nodes, "edges": total_edges}}


_VENDOR = ("google ", "microsoft ", "dell ", "ibm ", "amazon ", "aws ")


def _bare(t: str) -> str:
    """'Google Apigee' -> 'apigee', 'Dell Boomi' -> 'boomi', 'Microsoft Azure' -> 'azure' (for matching product families)."""
    v = " ".join(str(t).lower().replace("-", " ").split())
    for p in _VENDOR:
        if v.startswith(p) and len(v) > len(p) + 2:
            return v[len(p):]
    return v


@router.get("/graph/star")
def graph_star(deal_id: str = "", ctx: Ctx = Depends(current_ctx)):
    """The knowledge graph as a star schema: one row per technology (the hub) with what the company has for it in each
    dimension (capabilities, people, certifications, case studies, accelerators) and how often RFPs asked for it.
    Counts and names only: no employee names, no day costs."""
    from ..models import Accelerator, CaseStudy, Capability, Certification, Deal, Employee, RateCard, Requirement
    from ..services import knowledge as K
    tid = ctx.tenant_id
    canon = lambda t: K.canonical_tech(str(t or "").strip()) if str(t or "").strip() else ""  # noqa: E731
    rows: dict[str, dict] = {}

    def row(t: str) -> dict:
        return rows.setdefault(t, {"technology": t, "capabilities": [], "people": 0, "roles": {}, "certifications": [],
                                   "case_studies": [], "accelerators": [], "asked": 0, "unmet": 0, "deals": set()})

    caps = ctx.db.scalars(select(Capability).where(Capability.tenant_id == tid)).all()
    cap_techs = {c.id: {canon(t) for t in c.technologies or []} - {""} for c in caps}
    for c in caps:
        for t in cap_techs[c.id]:
            row(t)["capabilities"].append(c.name)
    roles: dict[str, dict] = {}
    cert_holders: dict[str, int] = {}
    emps: list[tuple[str, set[str]]] = []
    for e in ctx.db.scalars(select(Employee).where(Employee.tenant_id == tid)):
        role = K.normalize_role(e.role)
        rd = roles.setdefault(role, {"role": role, "headcount": 0, "skills": Counter(), "certifications": Counter()})
        rd["headcount"] += 1
        for cn in e.certifications or []:
            cn = str(cn).strip()
            if cn:
                rd["certifications"][cn] += 1
                cert_holders[cn.lower()] = cert_holders.get(cn.lower(), 0) + 1
        skills = {canon((s or {}).get("name") if isinstance(s, dict) else s) for s in e.skills or []} - {""}
        for t in skills:
            row(t)
            rd["skills"][t] += 1
        emps.append((role, {_bare(t) for t in skills}))
    certs = ctx.db.scalars(select(Certification).where(Certification.tenant_id == tid)).all()
    cert_techs = {}
    for c in certs:
        cert_techs[c.id] = K.find_technologies(f"{c.name} {c.issuer}")
        for t in cert_techs[c.id]:
            row(t)["certifications"].append(c.name)
    studies = ctx.db.scalars(select(CaseStudy).where(CaseStudy.tenant_id == tid)).all()
    study_caps: dict[str, list[str]] = {}
    for cs in studies:
        techs = {canon(t) for t in cs.technologies or []} - {""}
        for t in techs:
            row(t)["case_studies"].append(cs.title)
        core = techs - K.COMMODITY_TECH
        study_caps[cs.id] = [c.name for c in caps if (ct := cap_techs[c.id] - K.COMMODITY_TECH) and len(core & ct) >= min(2, len(ct))]
    accs = ctx.db.scalars(select(Accelerator).where(Accelerator.tenant_id == tid)).all()
    for a in accs:
        for t in {canon(t) for t in a.technologies or []} - {""}:
            row(t)["accelerators"].append(a.name)

    # Whole company: only what is in the knowledge library. A deal: only the technologies that deal's RFP asks for.
    asked_in_deal: set[str] = set()
    q = select(Requirement).join(Deal, Deal.id == Requirement.deal_id).where(Deal.tenant_id == tid, Deal.id == deal_id)
    for r in (ctx.db.scalars(q) if deal_id else []):
        if r.category == "Commercial" or r.match_status == "confirm":
            continue
        for t in {canon(t) for t in r.technologies or []} - {""} - K.COMMODITY_TECH:
            x = row(t)
            x["asked"] += 1
            x["deals"].add(r.deal_id)
            asked_in_deal.add(t)
            if r.match_status in ("gap", "partial"):
                x["unmet"] += 1

    # People count for a technology includes its product family: "Boomi" counts everyone skilled in "Boomi AtomSphere",
    # "Microsoft Azure" everyone in "Azure Data Factory". A more specific skill never counts toward an unrelated one.
    for t, x in rows.items():
        b = _bare(t)
        for role, sk in emps:
            if any(v == b or v.startswith(b + " ") for v in sk):
                x["people"] += 1
                x["roles"][role] = x["roles"].get(role, 0) + 1

    def status(x: dict) -> str:
        """Plain words for what the company has. Proven: people and a past project. Covered: people and a capability or
        certificate. Skills only: people, nothing else on record. No people: on paper only. Gap: RFPs ask, nothing on record."""
        if not x["people"] and not x["capabilities"] and not x["case_studies"] and (x["asked"] or not (x["certifications"] or x["accelerators"])):
            return "Gap"
        if x["people"] and x["case_studies"]:
            return "Proven"
        if x["people"] and (x["capabilities"] or x["certifications"]):
            return "Covered"
        if x["people"]:
            return "Skills only"
        return "No people"

    out = []
    for t, x in rows.items():
        if deal_id and t not in asked_in_deal:
            continue
        out.append({"technology": t, "status": status(x), "capabilities": sorted(set(x["capabilities"])), "people": x["people"],
                    "roles": [{"role": k, "people": v} for k, v in sorted(x["roles"].items(), key=lambda kv: -kv[1])],
                    "certifications": sorted(set(x["certifications"])), "case_studies": sorted(set(x["case_studies"])),
                    "accelerators": sorted(set(x["accelerators"])), "asked": x["asked"], "unmet": x["unmet"], "deals": len(x["deals"])})
    out.sort(key=lambda r: (-r["asked"], {"Gap": 0, "No people": 1, "Skills only": 2, "Covered": 3, "Proven": 4}[r["status"]], r["technology"].lower()))
    rates = {}
    for rc in ctx.db.scalars(select(RateCard).where(RateCard.tenant_id == tid)):
        rates.setdefault(K.normalize_role(rc.role), []).append({"location": rc.location, "day_rate": rc.day_rate, "currency": rc.currency})
    tables = {
        "capabilities": [{"name": c.name, "service_line": c.service_line, "technologies": sorted(cap_techs[c.id]),
                          "case_studies": [cs.title for cs in studies if c.name in study_caps.get(cs.id, [])]} for c in caps],
        "roles": [{"role": r["role"], "headcount": r["headcount"], "top_skills": [s for s, _ in r["skills"].most_common(6)],
                   "certifications": [c for c, _ in r["certifications"].most_common(4)], "rates": rates.get(r["role"], [])}
                  for r in sorted(roles.values(), key=lambda r: -r["headcount"])],
        "certifications": [{"name": c.name, "kind": c.kind, "issuer": c.issuer, "technologies": cert_techs[c.id],
                            "holders": cert_holders.get(c.name.lower(), 0)} for c in certs],
        "case_studies": [{"title": cs.title, "industry": cs.industry, "technologies": sorted({canon(t) for t in cs.technologies or []} - {""}),
                          "proves": study_caps.get(cs.id, [])} for cs in studies],
        "accelerators": [{"name": a.name, "saving": a.effort_saving_pct, "technologies": sorted({canon(t) for t in a.technologies or []} - {""})} for a in accs],
    }
    if deal_id:  # every table narrowed to what touches this RFP's technologies
        want = {_bare(t) for t in asked_in_deal}
        hit = lambda techs: any(_bare(t) in want or any(_bare(t).startswith(w + " ") for w in want) for t in techs)  # noqa: E731
        tables["capabilities"] = [x for x in tables["capabilities"] if hit(x["technologies"])]
        tables["certifications"] = [x for x in tables["certifications"] if hit(x["technologies"])]
        tables["case_studies"] = [x for x in tables["case_studies"] if hit(x["technologies"])]
        tables["accelerators"] = [x for x in tables["accelerators"] if hit(x["technologies"])]
        rel_roles = {r["role"] for x in out for r in x["roles"]}
        tables["roles"] = [x for x in tables["roles"] if x["role"] in rel_roles]
        people = sum(1 for _, sk in emps if any(v in want or any(v.startswith(w + " ") for w in want) for v in sk))
    else:
        people = sum(r["headcount"] for r in roles.values())
    counts = {"technologies": len(out), "capabilities": len(tables["capabilities"]), "people": people,
              "roles": len(tables["roles"]), "certifications": len(tables["certifications"]), "case_studies": len(tables["case_studies"]),
              "accelerators": len(tables["accelerators"]), "requirements": sum(r["asked"] for r in out)}
    return {"rows": out, "tables": tables, "counts": counts, "scope": "deal" if deal_id else "company",
            "status_counts": dict(Counter(r["status"] for r in out))}


@router.get("/graph/node")
def node_detail(key: str, ctx: Ctx = Depends(current_ctx)):
    n = ctx.db.scalar(select(GraphNode).where(GraphNode.tenant_id == ctx.tenant_id, GraphNode.key == key))
    if not n:
        return None
    edges = ctx.db.scalars(select(GraphEdge).where(GraphEdge.tenant_id == ctx.tenant_id, (GraphEdge.src == key) | (GraphEdge.dst == key))).all()
    other = {e.dst if e.src == key else e.src for e in edges}
    labels = {x.key: (x.type, x.label) for x in ctx.db.scalars(select(GraphNode).where(GraphNode.tenant_id == ctx.tenant_id, GraphNode.key.in_(other)))}
    return {"id": n.key, "type": n.type, "label": n.label, "props": n.props,
            "links": [{"rel": e.rel, "direction": "out" if e.src == key else "in", "id": e.dst if e.src == key else e.src,
                       "type": labels.get(e.dst if e.src == key else e.src, ("", ""))[0],
                       "label": labels.get(e.dst if e.src == key else e.src, ("", ""))[1]} for e in edges][:80]}


# --------------------------------------------------------------------------- win / loss
def _rate(won: int, lost: int):
    return round(won / (won + lost) * 100) if (won + lost) else None


@router.get("/insights/winloss")
def win_loss(ctx: Ctx = Depends(current_ctx)):
    """How decided deals (won or lost) break down by margin, size, industry, engagement type and readiness."""
    tid = ctx.tenant_id
    ccy = ctx.tenant.currency or "USD"
    deals = ctx.db.scalars(select(Deal).where(Deal.tenant_id == tid)).all()
    stages = defaultdict(dict)
    for s in ctx.db.scalars(select(DealStage).where(DealStage.tenant_id == tid, DealStage.stage.in_(("gaps", "pricing")))):
        stages[s.deal_id][s.stage] = s.data or {}
    rows = []
    for d in deals:
        g, pr = stages[d.id].get("gaps", {}), stages[d.id].get("pricing", {})
        sel = next((s for s in pr.get("scenarios", []) if s["name"] == pr.get("selected", "Target")), None) if pr else None
        base = pr.get("currency") or ccy
        if d.final_value and d.status in ("won", "lost"):
            # the contract value recorded at the outcome (entered in the RFP's currency) beats the price we proposed
            rccy = pr.get("rfp_currency") or base
            value = d.final_value / FX_PER_USD.get(rccy, 1) * FX_PER_USD.get(ccy, 1)
        else:
            value = (sel["price"] / FX_PER_USD.get(base, 1) * FX_PER_USD.get(ccy, 1)) if sel else (d.final_value or 0)
        mask = deal_masker(d)
        rows.append({"id": d.id, "name": mask(d.name), "client": d.client_alias if d.confidential else d.client_name, "status": d.status,
                     "industry": d.industry or "Not set", "engagement_type": d.engagement_type or "not_set", "value": round(value),
                     "margin_pct": sel["margin_pct"] if sel else None, "readiness": g.get("readiness"), "coverage": g.get("coverage_pct"),
                     "updated_at": d.updated_at, "notes": mask(d.outcome_notes or "")[:200]})
    decided = [r for r in rows if r["status"] in ("won", "lost")]

    def breakdown(key_fn, order=None):
        b = defaultdict(lambda: [0, 0, 0.0])
        for r in decided:
            k = key_fn(r)
            if k is None:
                continue
            b[k][0 if r["status"] == "won" else 1] += 1
            if r["status"] == "won":
                b[k][2] += r["value"]
        keys = order or sorted(b, key=lambda k: -(b[k][0] + b[k][1]))
        return [{"label": k, "won": b[k][0], "lost": b[k][1], "win_rate": _rate(b[k][0], b[k][1]), "won_value": round(b[k][2])} for k in keys if k in b]

    def margin_band(r):
        m = r["margin_pct"]
        return None if m is None else "Under 20%" if m < 20 else "20–30%" if m < 30 else "30% and above"

    def size_band(r):
        v = r["value"]
        return None if not v else f"Under {ccy} 0.5M" if v < 5e5 else f"{ccy} 0.5–2M" if v < 2e6 else f"{ccy} 2M and above"

    def avg(xs):
        xs = [x for x in xs if x is not None]
        return round(sum(xs) / len(xs)) if xs else None

    won = [r for r in decided if r["status"] == "won"]
    lost = [r for r in decided if r["status"] == "lost"]
    return {
        "currency": ccy,
        "totals": {"decided": len(decided), "won": len(won), "lost": len(lost), "win_rate": _rate(len(won), len(lost)),
                   "won_value": round(sum(r["value"] for r in won)), "open": sum(1 for r in rows if r["status"] in ("in_review", "submitted", "processing")),
                   "no_bid": sum(1 for r in rows if r["status"] == "no_bid")},
        "won_vs_lost": {"readiness": [avg(r["readiness"] for r in won), avg(r["readiness"] for r in lost)],
                        "margin": [avg(r["margin_pct"] for r in won), avg(r["margin_pct"] for r in lost)],
                        "coverage": [avg(r["coverage"] for r in won), avg(r["coverage"] for r in lost)],
                        "value": [avg(r["value"] for r in won), avg(r["value"] for r in lost)]},
        "by_margin": breakdown(margin_band, ["Under 20%", "20–30%", "30% and above"]),
        "by_size": breakdown(size_band, [f"Under {ccy} 0.5M", f"{ccy} 0.5–2M", f"{ccy} 2M and above"]),
        "by_industry": breakdown(lambda r: r["industry"]),
        "by_engagement": breakdown(lambda r: r["engagement_type"]),
        "recent": sorted(decided, key=lambda r: r["updated_at"] or 0, reverse=True)[:10],
    }


@router.get("/insights/market")
def market_insights(ctx: Ctx = Depends(current_ctx)):
    """Where the company's capabilities and products are in demand, counted from public tenders the radar has read."""
    if (ctx.tenant.kind or "vendor") == "buyer":
        raise HTTPException(403, "Market insights are for supplier workspaces.")
    from ..services import market
    return market.market(ctx.db, ctx.tenant)



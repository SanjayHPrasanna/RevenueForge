import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Building2, Pencil, Plus, Trash2, Users } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { Modal, Spinner, useToast } from "./ui";

export type OrgUnit = { id: string; name: string; description: string; lead_user_id: string; member_ids: string[] };
export type OrgCategory = { id: string; name: string; units: OrgUnit[] };

export function useOrg() {
  return useQuery({ queryKey: ["org"], queryFn: () => api.get<{ categories: OrgCategory[] }>("/org") });
}

const SUGGESTIONS = ["COE", "BU", "Department", "Practice"];

/** Checkboxes for every group, grouped by category. Used when adding a person and when changing someone's groups. */
export function GroupPicker({ categories, value, onChange }: { categories: OrgCategory[]; value: string[]; onChange: (ids: string[]) => void }) {
  const withUnits = categories.filter((c) => c.units.length);
  if (!withUnits.length) return <div className="text-[12.5px] text-ink-muted">No groups yet. An admin can add them under Organisation.</div>;
  const toggle = (id: string) => onChange(value.includes(id) ? value.filter((x) => x !== id) : [...value, id]);
  return (
    <div className="space-y-3">
      {withUnits.map((c) => (
        <div key={c.id}>
          <div className="text-[12px] font-semibold uppercase tracking-wide text-ink-muted mb-1.5">{c.name}</div>
          <div className="flex flex-wrap gap-x-4 gap-y-1.5">
            {c.units.map((u) => (
              <label key={u.id} className="flex items-center gap-2 text-[13.5px]">
                <input type="checkbox" className="h-4 w-4 accent-[#118AC3]" checked={value.includes(u.id)} onChange={() => toggle(u.id)} />
                {u.name}
              </label>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

function UnitEditor({ unit, category, users, onClose }: { unit: OrgUnit | null; category: OrgCategory | null; users: any[]; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [f, setF] = useState({ name: "", description: "", lead_user_id: "", member_ids: [] as string[] });
  useEffect(() => {
    setF(unit ? { name: unit.name, description: unit.description, lead_user_id: unit.lead_user_id, member_ids: unit.member_ids }
      : { name: "", description: "", lead_user_id: "", member_ids: [] });
  }, [unit?.id, category?.id]);
  const save = useMutation({
    mutationFn: async () => {
      let id = unit?.id;
      if (id) await api.patch(`/org/units/${id}`, { name: f.name, description: f.description });
      else id = (await api.post<{ id: string }>("/org/units", { category_id: category!.id, name: f.name, description: f.description })).id;
      const members = f.lead_user_id && !f.member_ids.includes(f.lead_user_id) ? [...f.member_ids, f.lead_user_id] : f.member_ids;
      await api.put(`/org/units/${id}/members`, { user_ids: members });
      await api.patch(`/org/units/${id}`, { lead_user_id: f.lead_user_id });
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["org"] }); qc.invalidateQueries({ queryKey: ["users"] }); toast("ok", `${f.name} saved.`); onClose(); },
    onError: (e: any) => toast("error", e.message),
  });
  const active = users.filter((u) => u.active);
  const toggle = (id: string) => setF({ ...f, member_ids: f.member_ids.includes(id) ? f.member_ids.filter((x) => x !== id) : [...f.member_ids, id] });
  return (
    <Modal open={!!category} onClose={onClose} title={unit ? `Edit ${unit.name}` : `Add a ${category?.name || "group"}`}>
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        <div><label className="label" htmlFor="unit-name">Name</label>
          <input id="unit-name" className="input" required maxLength={120} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder={category?.name === "COE" ? "e.g. TIBCO CoE" : "e.g. Data & Analytics"} /></div>
        <div><label className="label" htmlFor="unit-desc">What it covers (optional)</label>
          <input id="unit-desc" className="input" maxLength={400} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} /></div>
        <div><label className="label" htmlFor="unit-lead">Lead (optional)</label>
          <select id="unit-lead" className="input" value={f.lead_user_id} onChange={(e) => setF({ ...f, lead_user_id: e.target.value })}>
            <option value="">No lead</option>
            {active.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}
          </select></div>
        <div>
          <div className="label">People in this {category?.name || "group"}</div>
          <div className="max-h-56 overflow-auto rounded-lg border border-line divide-y divide-line-soft">
            {active.map((u) => (
              <label key={u.id} className="flex items-center gap-2.5 px-3 py-2 text-[13.5px]">
                <input type="checkbox" className="h-4 w-4 accent-[#118AC3]" checked={f.member_ids.includes(u.id) || f.lead_user_id === u.id}
                  disabled={f.lead_user_id === u.id} onChange={() => toggle(u.id)} />
                <span className="font-medium">{u.name}</span><span className="text-ink-muted text-[12.5px] capitalize">{u.role}</span>
              </label>
            ))}
          </div>
        </div>
        <button className="btn-primary" disabled={save.isPending || !f.name.trim()}>{save.isPending && <Spinner />} Save</button>
      </form>
    </Modal>
  );
}

/** Settings → Organisation: the admin names the kinds of group (COE, BU, ...), adds the groups and binds people to them. */
export default function OrgStructure({ users, isAdmin }: { users: any[]; isAdmin: boolean }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useOrg();
  const [catName, setCatName] = useState("");
  const [tab, setTab] = useState("");
  const [edit, setEdit] = useState<{ unit: OrgUnit | null; category: OrgCategory } | null>(null);
  const [confirm, setConfirm] = useState("");
  const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);
  const cats = data?.categories || [];
  const current = cats.find((c) => c.id === tab) || cats[0];
  const refresh = () => { qc.invalidateQueries({ queryKey: ["org"] }); qc.invalidateQueries({ queryKey: ["users"] }); };
  const err = (e: any) => toast("error", e.message);
  const addCat = useMutation({
    mutationFn: (name: string) => api.post<{ id: string }>("/org/categories", { name }),
    onSuccess: (r) => { setCatName(""); setTab(r.id); refresh(); }, onError: err,
  });
  const renameCat = useMutation({
    mutationFn: ({ id, name }: { id: string; name: string }) => api.patch(`/org/categories/${id}`, { name }),
    onSuccess: () => { setRenaming(null); refresh(); }, onError: err,
  });
  const delCat = useMutation({ mutationFn: (id: string) => api.del(`/org/categories/${id}`), onSuccess: () => { setConfirm(""); setTab(""); refresh(); }, onError: err });
  const delUnit = useMutation({ mutationFn: (id: string) => api.del(`/org/units/${id}`), onSuccess: () => { setConfirm(""); refresh(); }, onError: err });
  const name = (id: string) => users.find((u) => u.id === id)?.name || "";
  if (!data) return null;
  if (!isAdmin && !cats.length) return null;

  return (
    <section className="card">
      <div className="px-5 py-3.5 border-b border-line flex flex-wrap items-center gap-3">
        <Building2 className="h-5 w-5 text-brand-600" />
        <div className="flex-1 min-w-[220px]">
          <div className="font-bold">Organisation</div>
          <div className="text-[13px] text-ink-muted">Your COEs, BUs or departments, and who is in each. Groups are labels: they don't limit what anyone can see.</div>
        </div>
      </div>

      {isAdmin && (
        <form className="px-5 py-3 border-b border-line-soft flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); if (catName.trim()) addCat.mutate(catName.trim()); }}>
          <label className="text-[13px] font-medium" htmlFor="cat-name">Register a category</label>
          <input id="cat-name" className="input h-9 w-44" maxLength={60} value={catName} onChange={(e) => setCatName(e.target.value)} placeholder="COE, BU, anything" />
          <button className="btn-outline h-9" disabled={addCat.isPending || !catName.trim()}>{addCat.isPending ? <Spinner /> : <Plus className="h-4 w-4" />} Add</button>
          {!cats.length && SUGGESTIONS.map((s) => (
            <button type="button" key={s} className="chip bg-paper text-ink-soft hover:bg-brand-50" onClick={() => addCat.mutate(s)}>{s}</button>
          ))}
        </form>
      )}

      {!cats.length ? (
        <div className="px-5 py-6 text-[13.5px] text-ink-muted">No categories yet. Register one (for example <b>COE</b>), add its groups, then put people in them.</div>
      ) : (
        <>
          <div className="px-5 pt-3 flex flex-wrap gap-1.5" role="tablist">
            {cats.map((c) => (
              <button key={c.id} role="tab" aria-selected={current?.id === c.id} onClick={() => setTab(c.id)}
                className={current?.id === c.id ? "chip bg-brand-600 text-white" : "chip bg-paper text-ink-soft hover:bg-brand-50"}>
                {c.name} <span className="opacity-70">{c.units.length}</span>
              </button>
            ))}
          </div>
          {current && (
            <div className="px-5 py-4">
              <div className="flex flex-wrap items-center gap-2 mb-3">
                {renaming?.id === current.id ? (
                  <form className="flex items-center gap-2" onSubmit={(e) => { e.preventDefault(); renameCat.mutate(renaming); }}>
                    <input className="input h-8 w-40" autoFocus maxLength={60} value={renaming.name} onChange={(e) => setRenaming({ ...renaming, name: e.target.value })} aria-label="Category name" />
                    <button className="btn-outline h-8" disabled={!renaming.name.trim()}>Save</button>
                    <button type="button" className="btn-ghost h-8" onClick={() => setRenaming(null)}>Cancel</button>
                  </form>
                ) : <div className="font-semibold text-[15px]">{current.name}</div>}
                <div className="flex-1" />
                {isAdmin && renaming?.id !== current.id && <>
                  <button className="btn-ghost h-8" onClick={() => setRenaming({ id: current.id, name: current.name })}><Pencil className="h-3.5 w-3.5" /> Rename</button>
                  {confirm === current.id
                    ? <button className="btn-outline h-8 text-fit-gap-ink" onClick={() => delCat.mutate(current.id)} disabled={delCat.isPending}>Delete {current.name} and its {current.units.length} groups?</button>
                    : <button className="btn-ghost h-8" onClick={() => setConfirm(current.id)}><Trash2 className="h-3.5 w-3.5" /> Delete</button>}
                  <button className="btn-primary h-8" onClick={() => setEdit({ unit: null, category: current })}><Plus className="h-4 w-4" /> Add {current.name}</button>
                </>}
              </div>
              {!current.units.length ? (
                <div className="text-[13.5px] text-ink-muted">No {current.name} groups yet.</div>
              ) : (
                <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-3">
                  {current.units.map((u) => (
                    <div key={u.id} className="rounded-xl border border-line p-3.5">
                      <div className="flex items-start gap-2">
                        <div className="flex-1 min-w-0">
                          <div className="font-semibold truncate">{u.name}</div>
                          {u.description && <div className="text-[12.5px] text-ink-muted line-clamp-2">{u.description}</div>}
                        </div>
                        {isAdmin && <button className="btn-ghost h-7 px-2" aria-label={`Edit ${u.name}`} onClick={() => setEdit({ unit: u, category: current })}><Pencil className="h-3.5 w-3.5" /></button>}
                      </div>
                      <div className="mt-2 text-[12.5px] text-ink-soft flex items-center gap-1.5"><Users className="h-3.5 w-3.5" /> {u.member_ids.length} {u.member_ids.length === 1 ? "person" : "people"}
                        {u.lead_user_id && name(u.lead_user_id) && <span className="text-ink-muted">· Lead: {name(u.lead_user_id)}</span>}</div>
                      {u.member_ids.length > 0 && <div className="mt-1.5 text-[12px] text-ink-muted line-clamp-2">{u.member_ids.map(name).filter(Boolean).join(", ")}</div>}
                      {isAdmin && (confirm === u.id
                        ? <button className="mt-2 text-[12px] font-semibold text-fit-gap-ink" onClick={() => delUnit.mutate(u.id)}>Confirm: remove {u.name}</button>
                        : <button className="mt-2 text-[12px] text-ink-muted hover:text-fit-gap-ink" onClick={() => setConfirm(u.id)}>Remove</button>)}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </>
      )}
      <UnitEditor unit={edit?.unit || null} category={edit?.category || null} users={users} onClose={() => setEdit(null)} />
    </section>
  );
}

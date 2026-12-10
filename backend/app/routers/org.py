"""Organisation structure: the admin names the kinds of group the company uses (COE, BU, Department, ...), creates the groups,
and binds people to them. Everyone in the company can see the structure; only admins change it.

Groups are labels for people (shown in the team list and usable as a filter). They do not limit what anyone can see.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from ..models import OrgCategory, OrgMember, OrgUnit, User
from ..security import Ctx, current_ctx, require_roles

router = APIRouter(prefix="/api/org", tags=["organisation"])

MAX_CATEGORIES = 10
MAX_UNITS = 200


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class UnitIn(BaseModel):
    category_id: str = ""
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=400)
    lead_user_id: str = ""


class MembersIn(BaseModel):
    user_ids: list[str] = Field(default_factory=list, max_length=2000)


class UserUnitsIn(BaseModel):
    unit_ids: list[str] = Field(default_factory=list, max_length=200)


def _clean(s: str) -> str:
    return " ".join((s or "").split())


def _category(ctx: Ctx, cid: str) -> OrgCategory:
    c = ctx.db.get(OrgCategory, cid)
    if not c or c.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "Category not found.")
    return c


def _unit(ctx: Ctx, uid: str) -> OrgUnit:
    u = ctx.db.get(OrgUnit, uid)
    if not u or u.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "Group not found.")
    return u


def _own_user_ids(ctx: Ctx, ids: list[str]) -> set[str]:
    ids = [i for i in dict.fromkeys(ids) if isinstance(i, str) and i]
    if not ids:
        return set()
    found = set(ctx.db.scalars(select(User.id).where(User.tenant_id == ctx.tenant_id, User.id.in_(ids))))
    if len(found) != len(ids):
        raise HTTPException(400, "One or more people aren't in your company.")
    return found


def units_by_user(db, tenant_id: str) -> dict[str, list[dict]]:
    """user id -> [{id, name, category}] for the team list."""
    rows = db.execute(select(OrgMember.user_id, OrgUnit.id, OrgUnit.name, OrgCategory.name)
                      .join(OrgUnit, OrgUnit.id == OrgMember.unit_id).join(OrgCategory, OrgCategory.id == OrgUnit.category_id)
                      .where(OrgMember.tenant_id == tenant_id).order_by(OrgCategory.name, OrgUnit.name)).all()
    out: dict[str, list[dict]] = {}
    for user_id, unit_id, unit_name, cat_name in rows:
        out.setdefault(user_id, []).append({"id": unit_id, "name": unit_name, "category": cat_name})
    return out


def set_user_units(ctx: Ctx, user_id: str, unit_ids: list[str]) -> None:
    unit_ids = [i for i in dict.fromkeys(unit_ids) if isinstance(i, str) and i]
    if unit_ids:
        found = set(ctx.db.scalars(select(OrgUnit.id).where(OrgUnit.tenant_id == ctx.tenant_id, OrgUnit.id.in_(unit_ids))))
        if len(found) != len(unit_ids):
            raise HTTPException(400, "One or more groups don't exist.")
    ctx.db.execute(delete(OrgMember).where(OrgMember.tenant_id == ctx.tenant_id, OrgMember.user_id == user_id))
    for uid in unit_ids:
        ctx.db.add(OrgMember(tenant_id=ctx.tenant_id, unit_id=uid, user_id=user_id))


@router.get("")
def structure(ctx: Ctx = Depends(current_ctx)):
    tid = ctx.tenant_id
    cats = ctx.db.scalars(select(OrgCategory).where(OrgCategory.tenant_id == tid).order_by(OrgCategory.created_at)).all()
    units = ctx.db.scalars(select(OrgUnit).where(OrgUnit.tenant_id == tid).order_by(OrgUnit.name)).all()
    members: dict[str, list[str]] = {}
    for unit_id, user_id in ctx.db.execute(select(OrgMember.unit_id, OrgMember.user_id).where(OrgMember.tenant_id == tid)):
        members.setdefault(unit_id, []).append(user_id)
    return {"categories": [{
        "id": c.id, "name": c.name,
        "units": [{"id": u.id, "name": u.name, "description": u.description, "lead_user_id": u.lead_user_id,
                   "member_ids": members.get(u.id, [])} for u in units if u.category_id == c.id],
    } for c in cats]}


# --------------------------------------------------------------------------- categories (COE, BU, ...)
@router.post("/categories")
def add_category(body: CategoryIn, ctx: Ctx = Depends(require_roles())):
    name = _clean(body.name)
    if not name:
        raise HTTPException(400, "Give the category a name, for example COE or BU.")
    n = ctx.db.scalar(select(func.count()).select_from(OrgCategory).where(OrgCategory.tenant_id == ctx.tenant_id))
    if n >= MAX_CATEGORIES:
        raise HTTPException(400, f"A company can have up to {MAX_CATEGORIES} categories.")
    if ctx.db.scalar(select(OrgCategory.id).where(OrgCategory.tenant_id == ctx.tenant_id, func.lower(OrgCategory.name) == name.lower())):
        raise HTTPException(409, f"There is already a category called {name}.")
    c = OrgCategory(tenant_id=ctx.tenant_id, name=name)
    ctx.db.add(c)
    ctx.audit("org.category_add", name)
    ctx.db.commit()
    return {"id": c.id}


@router.patch("/categories/{cid}")
def rename_category(cid: str, body: CategoryIn, ctx: Ctx = Depends(require_roles())):
    c = _category(ctx, cid)
    name = _clean(body.name)
    if not name:
        raise HTTPException(400, "Give the category a name.")
    if ctx.db.scalar(select(OrgCategory.id).where(OrgCategory.tenant_id == ctx.tenant_id, func.lower(OrgCategory.name) == name.lower(),
                                                 OrgCategory.id != c.id)):
        raise HTTPException(409, f"There is already a category called {name}.")
    ctx.audit("org.category_rename", c.name, after=name)
    c.name = name
    ctx.db.commit()
    return {"ok": True}


@router.delete("/categories/{cid}")
def delete_category(cid: str, ctx: Ctx = Depends(require_roles())):
    c = _category(ctx, cid)
    unit_ids = list(ctx.db.scalars(select(OrgUnit.id).where(OrgUnit.category_id == c.id)))
    if unit_ids:
        ctx.db.execute(delete(OrgMember).where(OrgMember.unit_id.in_(unit_ids)))
        ctx.db.execute(delete(OrgUnit).where(OrgUnit.id.in_(unit_ids)))
    ctx.audit("org.category_delete", c.name, groups=len(unit_ids))
    ctx.db.delete(c)
    ctx.db.commit()
    return {"ok": True, "groups_removed": len(unit_ids)}


# --------------------------------------------------------------------------- groups (TIBCO CoE, Workato CoE, ...)
@router.post("/units")
def add_unit(body: UnitIn, ctx: Ctx = Depends(require_roles())):
    c = _category(ctx, body.category_id)
    name = _clean(body.name)
    if not name:
        raise HTTPException(400, "Give the group a name.")
    n = ctx.db.scalar(select(func.count()).select_from(OrgUnit).where(OrgUnit.tenant_id == ctx.tenant_id))
    if n >= MAX_UNITS:
        raise HTTPException(400, f"A company can have up to {MAX_UNITS} groups.")
    if ctx.db.scalar(select(OrgUnit.id).where(OrgUnit.category_id == c.id, func.lower(OrgUnit.name) == name.lower())):
        raise HTTPException(409, f"{c.name} already has a group called {name}.")
    lead = body.lead_user_id.strip()
    if lead:
        _own_user_ids(ctx, [lead])
    u = OrgUnit(tenant_id=ctx.tenant_id, category_id=c.id, name=name, description=_clean(body.description), lead_user_id=lead)
    ctx.db.add(u)
    ctx.db.flush()
    if lead:  # the lead is a member too
        ctx.db.add(OrgMember(tenant_id=ctx.tenant_id, unit_id=u.id, user_id=lead))
    ctx.audit("org.group_add", name, category=c.name)
    ctx.db.commit()
    return {"id": u.id}


@router.patch("/units/{uid}")
def update_unit(uid: str, body: dict, ctx: Ctx = Depends(require_roles())):
    u = _unit(ctx, uid)
    if not isinstance(body, dict):
        raise HTTPException(400, "Send the changes.")
    if "name" in body:
        name = _clean(str(body["name"] or ""))[:120]
        if not name:
            raise HTTPException(400, "Give the group a name.")
        if ctx.db.scalar(select(OrgUnit.id).where(OrgUnit.category_id == u.category_id, func.lower(OrgUnit.name) == name.lower(),
                                                 OrgUnit.id != u.id)):
            raise HTTPException(409, f"There is already a group called {name}.")
        u.name = name
    if "description" in body:
        u.description = _clean(str(body["description"] or ""))[:400]
    if "lead_user_id" in body:
        lead = str(body["lead_user_id"] or "").strip()
        if lead:
            _own_user_ids(ctx, [lead])
            if not ctx.db.scalar(select(OrgMember.id).where(OrgMember.unit_id == u.id, OrgMember.user_id == lead)):
                ctx.db.add(OrgMember(tenant_id=ctx.tenant_id, unit_id=u.id, user_id=lead))
        u.lead_user_id = lead
    ctx.audit("org.group_update", u.name)
    ctx.db.commit()
    return {"ok": True}


@router.delete("/units/{uid}")
def delete_unit(uid: str, ctx: Ctx = Depends(require_roles())):
    u = _unit(ctx, uid)
    ctx.db.execute(delete(OrgMember).where(OrgMember.unit_id == u.id))
    ctx.audit("org.group_delete", u.name)
    ctx.db.delete(u)
    ctx.db.commit()
    return {"ok": True}


@router.put("/units/{uid}/members")
def set_members(uid: str, body: MembersIn, ctx: Ctx = Depends(require_roles())):
    """Replace the group's members with this list."""
    u = _unit(ctx, uid)
    ids = _own_user_ids(ctx, body.user_ids)
    ctx.db.execute(delete(OrgMember).where(OrgMember.unit_id == u.id))
    for i in ids:
        ctx.db.add(OrgMember(tenant_id=ctx.tenant_id, unit_id=u.id, user_id=i))
    if u.lead_user_id and u.lead_user_id not in ids:
        u.lead_user_id = ""  # the lead was taken out of the group
    ctx.audit("org.group_members", u.name, count=len(ids))
    ctx.db.commit()
    return {"ok": True, "members": len(ids)}


@router.put("/users/{user_id}/units")
def set_person_units(user_id: str, body: UserUnitsIn, ctx: Ctx = Depends(require_roles())):
    """Replace the groups one person belongs to."""
    _own_user_ids(ctx, [user_id])
    set_user_units(ctx, user_id, body.unit_ids)
    for u in ctx.db.scalars(select(OrgUnit).where(OrgUnit.tenant_id == ctx.tenant_id, OrgUnit.lead_user_id == user_id)):
        if u.id not in body.unit_ids:
            u.lead_user_id = ""
    ctx.audit("org.person_groups", user_id, count=len(body.unit_ids))
    ctx.db.commit()
    return {"ok": True}

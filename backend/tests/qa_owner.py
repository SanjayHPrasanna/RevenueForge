"""Super admin: the person who creates a workspace. Run: python tests/qa_owner.py"""
import logging, os, secrets, sys, tempfile, time

os.environ.update(RF_DATA_DIR=tempfile.mkdtemp(), LLM_PROVIDER="none", RADAR_REFRESH_HOURS="0", DEMO_VENDORS="false",
                  PLATFORM_ADMINS="ops@platform.example")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
logging.disable(logging.WARNING)
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

fails = 0


def ok(name, cond, extra=""):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


def pw():
    return "Qa-" + secrets.token_hex(8) + "!A1"


def H(t):
    return {"Authorization": "Bearer " + t}


with TestClient(app) as c:
    p0 = pw()
    reg = c.post("/api/auth/register", json={"company_name": "iSteer Technologies", "name": "Founder Admin", "email": "founder@isteer.example", "password": p0}).json()
    F, fid = H(reg["token"]), reg["user"]["id"]
    ok("creator is super admin", reg["user"]["owner"] is True and reg["user"]["role"] == "admin", reg["user"])
    ok("/me says super admin", c.get("/api/auth/me", headers=F).json().get("owner") is True)

    p1 = pw()
    aid = c.post("/api/auth/users", json={"name": "Second Admin", "email": "admin2@isteer.example", "role": "admin", "password": p1}, headers=F).json()["id"]
    pid = c.post("/api/auth/users", json={"name": "Pre Sales", "email": "pre@isteer.example", "role": "presales", "password": p1}, headers=F).json()["id"]
    A = H(c.post("/api/auth/login", json={"email": "admin2@isteer.example", "password": p1}).json()["token"])
    users = {u["id"]: u for u in c.get("/api/auth/users", headers=F).json()}
    ok("only one super admin in the list", [u["id"] for u in users.values() if u["owner"]] == [fid])

    # other admins can't touch the super admin
    ok("admin can't demote super admin", c.patch(f"/api/auth/users/{fid}", json={"role": "viewer"}, headers=A).status_code == 403)
    ok("admin can't disable super admin", c.patch(f"/api/auth/users/{fid}", json={"active": False}, headers=A).status_code == 403)
    ok("super admin can't demote self", c.patch(f"/api/auth/users/{fid}", json={"role": "viewer"}, headers=F).status_code == 403)
    ok("admin can't hand over super admin", c.post(f"/api/auth/users/{aid}/make-owner", headers=A).status_code == 403)
    ok("admin can't delete the company", c.post("/api/company/delete", json={"confirm_name": "iSteer Technologies", "password": p1}, headers=A).status_code == 403)
    ok("super admin can manage others", c.patch(f"/api/auth/users/{pid}", json={"role": "architect"}, headers=F).status_code == 200)

    # removing people
    vid = c.post("/api/auth/users", json={"name": "Viewer Person", "email": "v@isteer.example", "role": "viewer", "password": p1}, headers=F).json()["id"]
    ok("viewer can't remove people", c.delete(f"/api/auth/users/{vid}", headers=H(c.post("/api/auth/login", json={"email": "v@isteer.example", "password": p1}).json()["token"])).status_code == 403)
    ok("admin can remove a person", c.delete(f"/api/auth/users/{vid}", headers=A).status_code == 200
       and c.post("/api/auth/login", json={"email": "v@isteer.example", "password": p1}).status_code != 200)
    ok("admin can't remove the super admin", c.delete(f"/api/auth/users/{fid}", headers=A).status_code == 403)
    ok("can't remove yourself", c.delete(f"/api/auth/users/{fid}", headers=F).status_code == 400)
    ok("other company's person -> 404", c.delete(f"/api/auth/users/{vid}", headers=F).status_code == 404)

    # workspace features (super admin only)
    fs = c.get("/api/company/features", headers=A).json()
    ok("features listed, admin can't change", fs["can_change"] is False and all(f["enabled"] for f in fs["features"]), fs)
    ok("admin can't switch features off", c.put("/api/company/features", json={"disabled": ["market"]}, headers=A).status_code == 403)
    ok("unknown feature refused", c.put("/api/company/features", json={"disabled": ["deals"]}, headers=F).status_code == 400)
    ok("before: radar and market open", c.get("/api/radar", headers=A).status_code == 200 and c.get("/api/insights/market", headers=A).status_code == 200)
    r = c.put("/api/company/features", json={"disabled": ["opportunities", "market"]}, headers=F)
    ok("super admin switches off opportunities and market", r.status_code == 200 and {f["key"] for f in r.json()["features"] if not f["enabled"]} == {"opportunities", "market"}, r.text[:200])
    ok("radar API blocked for admin", c.get("/api/radar", headers=A).status_code == 403)
    ok("radar API blocked for super admin too", c.get("/api/radar/sources", headers=F).status_code == 403)
    ok("market API blocked", c.get("/api/insights/market", headers=A).status_code == 403)
    ok("other features still on", c.get("/api/insights/winloss", headers=A).status_code == 200 and c.get("/api/deals", headers=A).status_code == 200)
    ok("/me carries the switched-off list", sorted(c.get("/api/auth/me", headers=A).json()["tenant"]["disabled_features"]) == ["market", "opportunities"])
    ok("calendar leaves tenders out", all(e["kind"] != "tender" for e in c.get("/api/calendar", headers=A).json()["events"]))
    o2 = c.post("/api/auth/register", json={"company_name": "Other Co", "name": "Other Admin", "email": "o@other.example", "password": pw()}).json()
    ok("other companies unaffected", c.get("/api/radar", headers=H(o2["token"])).status_code == 200)
    ok("switch back on", c.put("/api/company/features", json={"disabled": []}, headers=F).status_code == 200 and c.get("/api/radar", headers=A).status_code == 200)

    # hand over
    ok("can't hand over to a disabled person", c.patch(f"/api/auth/users/{pid}", json={"active": False}, headers=F).status_code == 200
       and c.post(f"/api/auth/users/{pid}/make-owner", headers=F).status_code == 400)
    c.patch(f"/api/auth/users/{pid}", json={"active": True}, headers=F)
    ok("hand over to presales person", c.post(f"/api/auth/users/{pid}/make-owner", headers=F).status_code == 200)
    users = {u["id"]: u for u in c.get("/api/auth/users", headers=F).json()}
    ok("new super admin is an admin; old one stays admin", users[pid]["owner"] and users[pid]["role"] == "admin" and not users[fid]["owner"] and users[fid]["role"] == "admin", users)
    ok("old super admin can now be demoted by the new one",
       c.patch(f"/api/auth/users/{fid}", json={"role": "viewer"}, headers=H(c.post("/api/auth/login", json={"email": "pre@isteer.example", "password": p1}).json()["token"])).status_code == 200)

    # platform console
    ops = c.post("/api/auth/register", json={"company_name": "Platform Ops", "name": "Ops Person", "email": "ops@platform.example", "password": pw()}).json()
    O = H(ops["token"])
    tid = reg["user"]["tenant"]["id"]
    people = c.get(f"/api/platform/companies/{tid}", headers=O).json()["people_list"]
    ok("console marks super admin", [p["id"] for p in people if p["owner"]] == [pid])
    ok("console can't pause super admin", c.post(f"/api/platform/users/{pid}/pause", headers=O).status_code == 400)
    ok("console can't delete super admin", c.delete(f"/api/platform/users/{pid}", headers=O).status_code == 400)
    ok("console can't demote super admin", c.post(f"/api/platform/users/{pid}/role", json={"role": "viewer"}, headers=O).status_code == 400)
    ok("console can make someone else super admin", c.post(f"/api/platform/users/{aid}/make-owner", headers=O).status_code == 200
       and [p["id"] for p in c.get(f"/api/platform/companies/{tid}", headers=O).json()["people_list"] if p["owner"]] == [aid])
    r = c.post("/api/platform/companies", json={"name": "New Co", "admin_name": "New Admin", "admin_email": "n@new.example"}, headers=O).json()
    ok("company made in the console has a super admin", any(p["owner"] for p in c.get(f"/api/platform/companies/{r['id']}", headers=O).json()["people_list"]))

    # older workspaces get one at start-up
    from app.db import SessionLocal
    from app.models import User
    from app.routers.auth import ensure_owners
    with SessionLocal() as db:
        for u in db.query(User).filter(User.tenant_id == tid):
            u.is_owner = False
        db.commit()
        ensure_owners(db)
        owners = [u.email for u in db.query(User).filter(User.tenant_id == tid, User.is_owner.is_(True))]
    ok("existing workspace: earliest active admin becomes super admin", owners == ["admin2@isteer.example"], owners)

print(f"\n{'ALL PASS' if not fails else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)

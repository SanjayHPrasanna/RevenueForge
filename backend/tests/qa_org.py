"""Organisation: categories (COE, BU, ...), groups, and binding people to them. Run: python tests/qa_org.py"""
import io, json, os, sys, tempfile, uuid, zipfile

os.environ["RF_DATA_DIR"] = tempfile.mkdtemp(); os.environ["RADAR_REFRESH_HOURS"] = "0"; os.environ["DEMO_VENDORS"] = "false"
os.environ.pop("GEMINI_API_KEY", None); os.environ["LLM_PROVIDER"] = "none"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import logging; logging.disable(logging.WARNING)
from fastapi.testclient import TestClient
from app.main import app

fails = 0


def ok(name, cond, extra=""):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


with TestClient(app) as c:
    pw = uuid.uuid4().hex
    reg = c.post("/api/auth/register", json={"company_name": "iSteer Technologies", "name": "Admin", "email": "admin@isteer.example", "password": pw}).json()
    h = {"Authorization": "Bearer " + reg["token"]}
    other = c.post("/api/auth/register", json={"company_name": "Other Co", "name": "Other Admin", "email": "o@other.example", "password": uuid.uuid4().hex}).json()
    ho = {"Authorization": "Bearer " + other["token"]}

    ok("empty structure", c.get("/api/org", headers=h).json() == {"categories": []})
    coe = c.post("/api/org/categories", json={"name": "  COE "}, headers=h).json()["id"]
    bu = c.post("/api/org/categories", json={"name": "BU"}, headers=h).json()["id"]
    ok("duplicate category refused (any case)", c.post("/api/org/categories", json={"name": "coe"}, headers=h).status_code == 409)
    ok("empty category refused", c.post("/api/org/categories", json={"name": "   "}, headers=h).status_code == 400)

    pwd = uuid.uuid4().hex
    arch = c.post("/api/auth/users", json={"name": "Architect", "email": "arch@isteer.example", "role": "architect", "password": pwd}, headers=h).json()["id"]
    tib = c.post("/api/org/units", json={"category_id": coe, "name": "TIBCO CoE", "description": "BW, EBX", "lead_user_id": arch}, headers=h).json()["id"]
    wk = c.post("/api/org/units", json={"category_id": coe, "name": "Workato CoE"}, headers=h).json()["id"]
    bfsi = c.post("/api/org/units", json={"category_id": bu, "name": "BFSI"}, headers=h).json()["id"]
    ok("duplicate group in a category refused", c.post("/api/org/units", json={"category_id": coe, "name": "tibco coe"}, headers=h).status_code == 409)
    ok("same name allowed in another category", c.post("/api/org/units", json={"category_id": bu, "name": "TIBCO CoE"}, headers=h).status_code == 200)

    s = c.get("/api/org", headers=h).json()
    t = next(u for cat in s["categories"] for u in cat["units"] if u["id"] == tib)
    ok("lead becomes a member", t["member_ids"] == [arch] and t["lead_user_id"] == arch, t)

    pres = c.post("/api/auth/users", json={"name": "Presales", "email": "pre@isteer.example", "role": "presales", "password": pwd, "unit_ids": [wk, bfsi]}, headers=h).json()["id"]
    users = {u["id"]: u for u in c.get("/api/auth/users", headers=h).json()}
    ok("invite puts the person in groups", sorted(g["name"] for g in users[pres]["units"]) == ["BFSI", "Workato CoE"], users[pres])
    ok("team list shows category", {"category": "COE", "name": "Workato CoE", "id": wk} in users[pres]["units"])
    ok("invite with a bad group fails and adds nobody",
       c.post("/api/auth/users", json={"name": "X", "email": "x@isteer.example", "role": "viewer", "unit_ids": ["nope"]}, headers=h).status_code == 400
       and not any(u["email"] == "x@isteer.example" for u in c.get("/api/auth/users", headers=h).json()))

    ok("set members", c.put(f"/api/org/units/{wk}/members", json={"user_ids": [pres, arch]}, headers=h).json()["members"] == 2)
    ok("set person's groups", c.put(f"/api/org/users/{arch}/units", json={"unit_ids": [wk]}, headers=h).status_code == 200)
    s = c.get("/api/org", headers=h).json()
    t = next(u for cat in s["categories"] for u in cat["units"] if u["id"] == tib)
    ok("removing the lead from the group clears the lead", t["lead_user_id"] == "" and t["member_ids"] == [], t)

    # roles and company boundaries
    lp = c.post("/api/auth/login", json={"email": "pre@isteer.example", "password": pwd}).json()
    hp = {"Authorization": "Bearer " + lp["token"]}
    ok("non-admin can read the structure", c.get("/api/org", headers=hp).status_code == 200)
    ok("non-admin can't add a category", c.post("/api/org/categories", json={"name": "Dept"}, headers=hp).status_code == 403)
    ok("non-admin can't change members", c.put(f"/api/org/units/{wk}/members", json={"user_ids": []}, headers=hp).status_code == 403)
    ok("other company can't see groups", c.get("/api/org", headers=ho).json() == {"categories": []})
    ok("other company can't edit a group", c.patch(f"/api/org/units/{wk}", json={"name": "hijack"}, headers=ho).status_code == 404)
    ok("other company can't delete a category", c.delete(f"/api/org/categories/{coe}", headers=ho).status_code == 404)
    oid = other["user"]["id"]
    ok("can't add another company's user to a group", c.put(f"/api/org/units/{wk}/members", json={"user_ids": [oid]}, headers=h).status_code == 400)
    ok("can't put own user in another company's group", c.put(f"/api/org/users/{oid}/units", json={"unit_ids": [wk]}, headers=ho).status_code == 400)

    ok("rename group", c.patch(f"/api/org/units/{wk}", json={"name": "Workato & SnapLogic CoE"}, headers=h).status_code == 200)
    ok("rename category", c.patch(f"/api/org/categories/{bu}", json={"name": "Business Unit"}, headers=h).status_code == 200)
    users = {u["id"]: u for u in c.get("/api/auth/users", headers=h).json()}
    ok("renames show in the team list", {"Business Unit: BFSI", "COE: Workato & SnapLogic CoE"} <= {f"{g['category']}: {g['name']}" for g in users[pres]["units"]}, users[pres])

    r = c.get("/api/company/export", headers=h)
    z = zipfile.ZipFile(io.BytesIO(r.content)) if r.status_code == 200 else None
    ok("export includes the organisation", z is not None and len(json.loads(z.read("organisation.json"))["units"]) == 4)

    ok("delete category removes its groups", c.delete(f"/api/org/categories/{coe}", headers=h).json()["groups_removed"] == 2)
    users = {u["id"]: u for u in c.get("/api/auth/users", headers=h).json()}
    ok("memberships of deleted groups are gone", [g["name"] for g in users[pres]["units"]] == ["BFSI"], users[pres])
    ok("delete group", c.delete(f"/api/org/units/{bfsi}", headers=h).status_code == 200 and c.get("/api/auth/users", headers=h).json()[1]["units"] == [])

print(f"\n{'ALL PASS' if not fails else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)

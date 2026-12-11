"""Platform console: full control for platform admins (create/edit/delete companies and people, data clean-up).
Run: python tests/qa_platform_control.py"""
import logging, os, secrets, sys, tempfile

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


with TestClient(app) as c:
    ops = c.post("/api/auth/register", json={"company_name": "Platform Ops", "name": "Ops Person", "email": "ops@platform.example", "password": pw()}).json()
    H = {"Authorization": "Bearer " + ops["token"]}
    p_acme = pw()
    acme = c.post("/api/auth/register", json={"company_name": "Acme Integrations", "name": "Acme Admin", "email": "admin@acme.example", "password": p_acme}).json()
    HA = {"Authorization": "Bearer " + acme["token"]}
    tid = acme["user"]["tenant"]["id"] if "id" in acme["user"]["tenant"] else None
    if not tid:
        tid = next(x["id"] for x in c.get("/api/platform/companies", headers=H).json() if x["name"] == "Acme Integrations")

    # ---- only platform admins
    for m, path, body in [("post", "/api/platform/companies", {"name": "X Co", "admin_name": "X Admin", "admin_email": "x@x.example"}),
                          ("patch", f"/api/platform/companies/{tid}", {"name": "hacked"}),
                          ("post", f"/api/platform/companies/{tid}/delete", {"confirm_name": "Acme Integrations"}),
                          ("post", f"/api/platform/companies/{tid}/users", {"name": "Evil", "email": "e@e.example"}),
                          ("get", f"/api/platform/companies/{tid}/data", None), ("post", "/api/platform/radar/clear", {})]:
        r = getattr(c, m)(path, headers=HA, **({"json": body} if body is not None else {}))
        ok(f"company admin refused: {m.upper()} {path.split('/api/platform')[1]}", r.status_code == 403, r.status_code)

    # ---- create a company with its first admin
    np = pw()
    r = c.post("/api/platform/companies", json={"name": "iSteer Technologies", "admin_name": "iSteer Admin", "admin_email": "Admin@iSteer.example",
                                                "password": np, "industry": "IT services"}, headers=H)
    ok("create company", r.status_code == 200, r.text)
    nid = r.json()["id"]
    ok("its admin can sign in", c.post("/api/auth/login", json={"email": "admin@isteer.example", "password": np}).status_code == 200)
    ok("duplicate admin email refused", c.post("/api/platform/companies", json={"name": "Dup Co", "admin_name": "Dup Admin", "admin_email": "admin@isteer.example"}, headers=H).status_code == 409)
    ok("short password refused", c.post("/api/platform/companies", json={"name": "Dup Co", "admin_name": "Dup Admin", "admin_email": "n@d.example", "password": "123"}, headers=H).status_code == 400)

    # ---- edit company
    r = c.patch(f"/api/platform/companies/{nid}", json={"name": "iSteer Technologies Pvt Ltd", "headquarters": "Bengaluru", "headcount": "450", "currency": "inr"}, headers=H).json()
    ok("edit company", set(r["changed"]) == {"name", "headquarters", "headcount", "currency"}, r)
    d = c.get(f"/api/platform/companies/{nid}/data", headers=H).json()
    ok("edits saved", d["profile"]["currency"] == "INR" and d["profile"]["headcount"] == 450 and d["profile"]["headquarters"] == "Bengaluru", d["profile"])
    ok("empty name refused", c.patch(f"/api/platform/companies/{nid}", json={"name": " "}, headers=H).status_code == 400)

    # ---- people
    p1 = pw()
    uid = c.post(f"/api/platform/companies/{nid}/users", json={"name": "Priya Presales", "email": "priya@isteer.example", "role": "presales", "password": p1}, headers=H).json()["id"]
    ok("added person can sign in", c.post("/api/auth/login", json={"email": "priya@isteer.example", "password": p1}).status_code == 200)
    ok("bad role refused", c.post(f"/api/platform/companies/{nid}/users", json={"name": "Bad Role", "email": "b@isteer.example", "role": "god"}, headers=H).status_code == 400)
    tok = c.post("/api/auth/login", json={"email": "priya@isteer.example", "password": p1}).json()["token"]
    import time as _t; _t.sleep(1.2)  # sessions are cut off by the second
    ok("edit email", c.patch(f"/api/platform/users/{uid}", json={"email": "priya.k@isteer.example", "name": "Priya K"}, headers=H).json()["changed"] == ["name", "email"])
    ok("old sessions end after email change", c.get("/api/auth/me", headers={"Authorization": "Bearer " + tok}).status_code == 401)
    ok("email already used refused", c.patch(f"/api/platform/users/{uid}", json={"email": "admin@acme.example"}, headers=H).status_code == 409)
    p2 = pw()
    ok("set temporary password", c.post(f"/api/platform/users/{uid}/password", json={"password": p2}, headers=H).status_code == 200)
    ok("new password works, old doesn't", c.post("/api/auth/login", json={"email": "priya.k@isteer.example", "password": p2}).status_code == 200
       and c.post("/api/auth/login", json={"email": "priya.k@isteer.example", "password": p1}).status_code != 200)

    # groups: the person is in a group, then is moved -> membership dropped
    iadm = c.post("/api/auth/login", json={"email": "admin@isteer.example", "password": np}).json()
    HI = {"Authorization": "Bearer " + iadm["token"]}
    cat = c.post("/api/org/categories", json={"name": "COE"}, headers=HI).json()["id"]
    unit = c.post("/api/org/units", json={"category_id": cat, "name": "TIBCO CoE", "lead_user_id": uid}, headers=HI).json()["id"]
    d = c.get(f"/api/platform/companies/{nid}/data", headers=H).json()
    ok("console sees groups with counts", d["groups"][0]["units"][0] == {"id": unit, "name": "TIBCO CoE", "members": 1}, d["groups"])
    ok("move person to Acme", c.post(f"/api/platform/users/{uid}/move", json={"tenant_id": tid, "role": "viewer"}, headers=H).status_code == 200)
    people = c.get(f"/api/platform/companies/{tid}", headers=H).json()["people_list"]
    ok("now in Acme as viewer", any(p["id"] == uid and p["role"] == "viewer" for p in people))
    org = c.get("/api/org", headers=HI).json()
    ok("group membership and lead dropped on move", org["categories"][0]["units"][0]["member_ids"] == [] and org["categories"][0]["units"][0]["lead_user_id"] == "", org)
    ok("delete a group from the console", c.delete(f"/api/platform/companies/{nid}/groups/{cat}", headers=H).status_code == 200
       and c.get("/api/org", headers=HI).json() == {"categories": []})

    # last admin protections
    iadm_id = next(p["id"] for p in c.get(f"/api/platform/companies/{nid}", headers=H).json()["people_list"] if p["email"] == "admin@isteer.example")
    ok("can't delete the only admin", c.delete(f"/api/platform/users/{iadm_id}", headers=H).status_code == 400)
    ok("can't move the only admin", c.post(f"/api/platform/users/{iadm_id}/move", json={"tenant_id": tid}, headers=H).status_code == 400)
    ok("can't delete yourself", c.delete(f"/api/platform/users/{ops['user']['id']}", headers=H).status_code == 400)
    ok("delete a person", c.delete(f"/api/platform/users/{uid}", headers=H).status_code == 200
       and c.post("/api/auth/login", json={"email": "priya.k@isteer.example", "password": p2}).status_code != 200)

    # ---- data clean-up: deals, projects, library
    r = c.post("/api/deals", files=[("files", ("rfp.txt", ("The bidder shall provide an API gateway with OAuth2 and rate limiting.\n" * 20).encode()))],
               data={"name": "Harborline API platform", "client_name": "Harborline", "client_alias": "Client H", "confidential": "true"}, headers=HA).json()
    did = r["id"]
    import time
    for _ in range(200):
        if c.get(f"/api/deals/{did}", headers=HA).json()["status"] != "processing":
            break
        time.sleep(0.3)
    d = c.get(f"/api/platform/companies/{tid}/data", headers=H).json()
    row = next(x for x in d["deals"] if x["id"] == did)
    ok("confidential client stays masked in the console", "Harborline" not in str(d["deals"]) and row["client"] == "Client H", row)
    ok("delete deal", c.delete(f"/api/platform/companies/{tid}/deals/{did}", headers=H).status_code == 200
       and c.get(f"/api/deals/{did}", headers=HA).status_code == 404)
    ok("deal of another company -> 404", c.delete(f"/api/platform/companies/{nid}/deals/{did}", headers=H).status_code == 404)
    c.post("/api/library/capabilities", json={"name": "API management", "description": "Apigee and Kong"}, headers=HA)
    lib = c.get(f"/api/platform/companies/{tid}/data", headers=H).json()["library"]
    ok("library counts", lib.get("capabilities", 0) >= 1, lib)
    r = c.delete(f"/api/platform/companies/{tid}/library/capabilities", headers=H).json()
    ok("clear library section", r["removed"] >= 1 and c.get(f"/api/platform/companies/{tid}/data", headers=H).json()["library"]["capabilities"] == 0, r)
    ok("unknown section -> 404", c.delete(f"/api/platform/companies/{tid}/library/secrets", headers=H).status_code == 404)

    # ---- company AI reset
    ok("reset company AI", c.post(f"/api/platform/companies/{tid}/ai-reset", headers=H).status_code == 200)

    # ---- opportunities
    ok("refresh opportunities", c.post("/api/platform/radar/refresh", headers=H).status_code == 200)
    ok("clear opportunities", "removed" in c.post("/api/platform/radar/clear", headers=H).json())

    # ---- delete a company
    ok("wrong confirmation refused", c.post(f"/api/platform/companies/{nid}/delete", json={"confirm_name": "iSteer"}, headers=H).status_code == 400)
    own = ops["user"]["tenant"].get("id") or next(x["id"] for x in c.get("/api/platform/companies", headers=H).json() if x["is_mine"])
    ok("can't delete own company", c.post(f"/api/platform/companies/{own}/delete", json={"confirm_name": "Platform Ops"}, headers=H).status_code == 400)
    r = c.post(f"/api/platform/companies/{nid}/delete", json={"confirm_name": "iSteer Technologies Pvt Ltd"}, headers=H)
    ok("delete company", r.status_code == 200 and r.json()["deleted"], r.text)
    ok("its people can't sign in", c.post("/api/auth/login", json={"email": "admin@isteer.example", "password": np}).status_code != 200)
    ok("gone from the list", not any(x["id"] == nid for x in c.get("/api/platform/companies", headers=H).json()))
    ev = c.get("/api/platform/security", headers=H).json()
    ok("actions show in security events", any(e["label"] == "Platform: deal deleted" for e in ev["events"]), [e["label"] for e in ev["events"]][:10])

print(f"\n{'ALL PASS' if not fails else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)

"""Folder import: a company profile is never turned into library records. Run: python tests/qa_profile_import.py"""
import io, logging, os, sys, tempfile, time, uuid
os.environ.update(RF_DATA_DIR=tempfile.mkdtemp(), LLM_PROVIDER="none", RADAR_REFRESH_HOURS="0", DEMO_VENDORS="false")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
logging.disable(logging.WARNING)
import openpyxl  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

fails = 0


def ok(name, cond, extra=""):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


def caps_xlsx():
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(["Capability", "Service line", "Description", "Technologies", "Industries", "Maturity"])
    ws.append(["API Integration", "Integration", "APIs on MuleSoft.", "MuleSoft", "Retail", "Proven"])
    b = io.BytesIO(); wb.save(b); return b.getvalue()


PROFILE = b"Company name: Mini Demo Co\n\nMini Demo Co builds APIs on MuleSoft and reporting on Power BI.\n"


def run(c, h, files):
    b = c.post("/api/library/folder", files=[("files", (n, d)) for n, d in files], data={"paths": [f"lib/{n}" for n, _ in files], "batch": uuid.uuid4().hex[:12]}, headers=h).json()["batch"]
    for _ in range(100):
        st = c.get(f"/api/library/folder/{b}", headers=h).json()
        if not st.get("pending"):
            break
        time.sleep(0.3)
    return st, c.post(f"/api/library/folder/{b}/import", json={}, headers=h).json()


with TestClient(app) as c:
    h = {"Authorization": "Bearer " + c.post("/api/auth/register", json={"company_name": "Mini Demo Co", "name": "Admin User", "email": "a@mini.example", "password": uuid.uuid4().hex}).json()["token"]}
    st, r = run(c, h, [("Capabilities.xlsx", caps_xlsx()), ("Company profile.txt", PROFILE)])
    caps = c.get("/api/library/capabilities", headers=h).json()
    names = [x["name"] for x in (caps if isinstance(caps, list) else caps.get("items", caps.get("rows", [])))]
    ok("profile is not a capability", names == ["API Integration"], names)
    ok("profile fills an empty About", c.get("/api/company", headers=h).json()["about"].startswith("Mini Demo Co builds APIs"))
    ok("'Company name:' line left out, nothing added", "Company name" not in c.get("/api/company", headers=h).json()["about"])
    ok("result says the profile was used", r["counts"].get("profile") == 1 and r["counts"].get("capabilities") == 1, r["counts"])

    c.put("/api/company", json={"about": "Our own words."}, headers=h)
    st, r = run(c, h, [("About us.txt", b"We are a different description that must not overwrite.\n")])
    ok("existing About is never overwritten", c.get("/api/company", headers=h).json()["about"] == "Our own words.")
    ok("second profile skipped, not imported as anything", not r["counts"], r["counts"])
    caps = c.get("/api/library/capabilities", headers=h).json()
    names = [x["name"] for x in (caps if isinstance(caps, list) else caps.get("items", caps.get("rows", [])))]
    ok("still no extra capability", names == ["API Integration"], names)

print(f"\n{'ALL PASS' if not fails else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)

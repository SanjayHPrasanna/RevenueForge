"""Opportunity radar, part 1: reading tender notices from RFPMart.

Opportunities come only from RFPMart (rfpmart.com), through the RSS feeds it publishes for each category, e.g.
https://www.rfpmart.com/software-system-and-application-rfp-bids.xml. One request per category feed per refresh
(every RADAR_REFRESH_HOURS, default 12); listing pages are never crawled. Which categories are read is set with
RFPMART_FEEDS (comma-separated category slugs); the default is the IT categories below.

Each item gives the RFPMart reference (SW-122697), location, title, deadline, a scope summary and the link to the
RFPMart page, where the full notice and documents are. RFPMart's terms allow use of its data for a company's own
internal business; offering it inside a product used by other companies needs a commercial agreement with RFPMart.

Personal contact details in notices (names, emails, phone numbers) are never stored.
"""
from __future__ import annotations

import html
import io
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET

import httpx

from ..config import settings

log = logging.getLogger("revenueforge.tenders")
UA = {"User-Agent": "RevenueForge opportunity radar (RSS reader; one request per feed, twice a day)", "Accept": "application/json"}
LOOKBACK_DAYS = 21

# Every source's reuse terms, shown on each tender and on the Sources panel. Summaries are shortened and contact details
# removed before storing, which the attribution line says (CC BY and the Open Government Licences ask for changes to be noted).
SOURCES = {
    "rfpmart": {"name": "RFPMart", "covers": "Government and private RFPs from the USA, Canada, India and other countries, "
                "in the RFPMart categories this workspace reads", "url": "https://www.rfpmart.com",
                "licence": "RFPMart terms of use (internal business use)", "licence_url": "https://www.rfpmart.com/terms-of-use.html",
                "attribution": "Source: RFPMart (rfpmart.com). Summary shortened and contact details removed; open the RFPMart page for the full notice."},
}
NOT_COVERED: list[dict] = []  # everything comes from RFPMart; its own category list decides the coverage

# RFPMart category feeds read by default: the IT ones. Slug -> the category's name on RFPMart.
RFPMART_CATEGORIES = {
    "software-system-and-application": "Software, System and Application",
    "it-services-computer-maintenance-and-technical-services": "IT Services",
    "artificial-intelligence-and-machine-learning": "Artificial Intelligence and Machine Learning",
    "data-research-analytics": "Data Research and Analytics",
    "web-design-and-development": "Web Design and Development",
    "mobile-application-development": "Mobile Application Development",
}

# --------------------------------------------------------------------------- regions
_REGION_ISO2 = {
    "Europe": "AL AD AT BY BE BA BG HR CY CZ DK EE FO FI FR DE GI GR HU IS IE IT XK LV LI LT LU MT MD MC ME NL MK NO PL PT RO RU SM RS SK SI ES SE CH UA VA",
    "United Kingdom": "GB",
    "North America": "US CA",
    "Latin America & Caribbean": "AR BO BR CL CO CR CU DO EC SV GT HT HN JM MX NI PA PY PE PR TT UY VE BB BZ GY SR LC VC GD DM AG KN BS",
    "Middle East & North Africa": "DZ BH EG IR IQ IL JO KW LB LY MA OM PS QA SA SY TN AE YE DJ",
    "Sub-Saharan Africa": "AO BJ BW BF BI CV CM CF TD KM CD CG CI GQ ER SZ ET GA GM GH GN GW KE LS LR MG MW ML MR MU MZ NA NE NG RW ST SN SC SL SO ZA SS SD TZ TG UG ZM ZW",
    "South Asia": "AF BD BT IN MV NP PK LK",
    "East Asia & Pacific": "AU BN KH CN FJ HK ID JP KI KR LA MO MY MH FM MN MM NR NZ PW PG PH WS SG SB TH TL TO TV VU VN TW",
    "Central Asia & Caucasus": "AM AZ GE KZ KG TJ TM UZ TR",
}
REGION_OF = {c: r for r, codes in _REGION_ISO2.items() for c in codes.split()}
REGIONS = list(_REGION_ISO2)
ISO3_TO_2 = {
    "AUT": "AT", "BEL": "BE", "BGR": "BG", "HRV": "HR", "CYP": "CY", "CZE": "CZ", "DNK": "DK", "EST": "EE", "FIN": "FI", "FRA": "FR",
    "DEU": "DE", "GRC": "GR", "HUN": "HU", "IRL": "IE", "ITA": "IT", "LVA": "LV", "LTU": "LT", "LUX": "LU", "MLT": "MT", "NLD": "NL",
    "POL": "PL", "PRT": "PT", "ROU": "RO", "SVK": "SK", "SVN": "SI", "ESP": "ES", "SWE": "SE", "NOR": "NO", "ISL": "IS", "LIE": "LI",
    "CHE": "CH", "GBR": "GB", "MKD": "MK", "SRB": "RS", "MNE": "ME", "ALB": "AL", "BIH": "BA", "MDA": "MD", "UKR": "UA", "GEO": "GE",
    "TUR": "TR", "USA": "US", "CAN": "CA",
}
COUNTRY_NAME = {
    "AT": "Austria", "BE": "Belgium", "BG": "Bulgaria", "HR": "Croatia", "CY": "Cyprus", "CZ": "Czechia", "DK": "Denmark", "EE": "Estonia",
    "FI": "Finland", "FR": "France", "DE": "Germany", "GR": "Greece", "HU": "Hungary", "IE": "Ireland", "IT": "Italy", "LV": "Latvia",
    "LT": "Lithuania", "LU": "Luxembourg", "MT": "Malta", "NL": "Netherlands", "PL": "Poland", "PT": "Portugal", "RO": "Romania",
    "SK": "Slovakia", "SI": "Slovenia", "ES": "Spain", "SE": "Sweden", "NO": "Norway", "IS": "Iceland", "LI": "Liechtenstein",
    "CH": "Switzerland", "GB": "United Kingdom", "MK": "North Macedonia", "RS": "Serbia", "ME": "Montenegro", "AL": "Albania",
    "BA": "Bosnia and Herzegovina", "MD": "Moldova", "UA": "Ukraine", "GE": "Georgia", "TR": "Türkiye", "US": "United States", "CA": "Canada",
}


def region_for(iso2: str = "", country_name: str = "") -> str:
    if iso2 and iso2.upper() in REGION_OF:
        return REGION_OF[iso2.upper()]
    n = (country_name or "").lower()
    for word, reg in (("africa", "Sub-Saharan Africa"), ("asia", "East Asia & Pacific"), ("latin america", "Latin America & Caribbean"),
                      ("caribbean", "Latin America & Caribbean"), ("middle east", "Middle East & North Africa"), ("europe", "Europe"),
                      ("pacific", "East Asia & Pacific"), ("south asia", "South Asia"), ("central asia", "Central Asia & Caucasus")):
        if word in n:
            return reg
    return "Other"


# --------------------------------------------------------------------------- helpers
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?<![A-Za-z0-9/])(?:\+|\b00|\()?\d[\d\s().-]{7,}\d")  # not inside a code such as W8486-123456


def _phone(m) -> str:
    raw = m.group(0)
    digits = sum(ch.isdigit() for ch in raw)
    if digits < 9 or re.fullmatch(r"\d{4}\s*[-–]\s*\d{2,4}", raw.strip()):  # years, date ranges, amounts
        return raw
    if re.fullmatch(r"\d{5,}-\d{5,}", raw.strip()):  # a solicitation or contract reference (24062-250123), not a phone number
        return raw
    if re.fullmatch(r"\d{8}(?:-\d)?(?:[,;\s]+\d{8}(?:-\d)?)*", raw.strip()):  # EU CPV codes (72262000-9), alone or listed
        return raw
    before = m.string[max(0, m.start() - 12):m.start()].lower()
    if "cpv" in before:  # "CPV: 72262000-9, 48000000-8"
        return raw
    return "[phone removed]"


def _clean(text: str, n: int = 6000) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    # notices often embed the procurement officer's email and phone number: never stored
    text = PHONE_RE.sub(_phone, EMAIL_RE.sub("[email removed]", text))
    return re.sub(r"\s+", " ", text).strip()[:n]


def _date(s: str | None) -> datetime | None:
    """Dates as the sources write them: 2026-11-30T00:00:00Z, 2026-11-09+02:00, 2026-11-23Z, 2026-11-30, 30/11/2026."""
    if not s:
        return None
    s = str(s).strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?", s)
    if m:
        y, mo, d, hh, mm, ss = m.groups()
        try:
            return datetime(int(y), int(mo), int(d), int(hh or 23), int(mm or 59), int(ss or 0), tzinfo=timezone.utc)
        except ValueError:
            return None
    m = re.match(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", s)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), 23, 59, tzinfo=timezone.utc)
        except ValueError:
            return None
    try:
        return datetime.strptime(s, "%d-%b-%Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _num(v) -> float | None:
    try:
        f = float(str(v).replace(",", ""))
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _first(v):
    if isinstance(v, list):
        return v[0] if v else None
    return v


def _lang_text(obj, prefer=("eng",)) -> tuple[str, str]:
    """TED multilingual field {"eng": "...", "deu": [...]} -> (text, 3-letter language)."""
    if not obj:
        return "", ""
    if isinstance(obj, str):
        return obj, "eng"
    if isinstance(obj, dict):
        for lang in list(prefer) + list(obj):
            if lang in obj:
                v = obj[lang]
                return (" ".join(v) if isinstance(v, list) else str(v)), lang
    return "", ""


def tender(source: str, source_id: str, **kw) -> dict:
    return {"source": source, "source_id": str(source_id)[:120], **kw}


# --------------------------------------------------------------------------- RFPMart (RSS)
RFPMART_FEED = "https://www.rfpmart.com/{slug}-rfp-bids.xml"
MAX_FEED_BYTES = 8 * 1024 * 1024
_RFPMART_TITLE = re.compile(r"^\s*(?P<ref>[A-Z]{1,6}-\d{2,9})\s*-\s*(?P<loc>[^-]+?(?:\([^)]*\))?)\s*-\s*(?P<title>.+?)"
                            r"(?:\s*-\s*Deadline\s+(?P<deadline>[A-Za-z]+\s+\d{1,2}\s*,\s*\d{4}))?\s*$")


def rfpmart_slugs() -> list[str]:
    raw = (settings.rfpmart_feeds or "").strip()
    if not raw:
        return list(RFPMART_CATEGORIES)
    slugs = [re.sub(r"[^a-z0-9-]", "", x.strip().lower()) for x in raw.split(",")]
    return [x for x in dict.fromkeys(slugs) if x][:40]


def _deadline(text: str) -> datetime | None:
    """'January 29,2027' -> end of that day (RFPMart gives the date only)."""
    try:
        d = datetime.strptime(re.sub(r"\s*,\s*", ", ", text.strip()), "%B %d, %Y")
    except ValueError:
        return None
    return d.replace(hour=23, minute=59, tzinfo=timezone.utc)


def parse_rfpmart_item(title: str, link: str, description: str, pub_date: str, category: str) -> dict | None:
    title = html.unescape(re.sub(r"\s+", " ", title or "")).strip()
    m = _RFPMART_TITLE.match(title)
    if not m:
        return None
    loc, name = m.group("loc").strip(), m.group("title").strip()
    if name.upper().startswith("GLOBAL - "):  # "USA (Washington, DC) - GLOBAL - Website ...": open to bidders anywhere
        name, scope = name[9:].strip(), "Open to global bidders"
    else:
        scope = ""
    country = re.sub(r"\s*\(.*\)\s*$", "", loc).strip()  # "USA (New Jersey)" -> "USA"
    iso = {"usa": "US", "united states": "US", "canada": "CA", "india": "IN", "uk": "GB", "united kingdom": "GB",
           "australia": "AU", "south africa": "ZA", "uae": "AE", "singapore": "SG"}.get(country.lower(), "")
    published = None
    if pub_date:
        try:
            published = parsedate_to_datetime(pub_date).astimezone(timezone.utc)
        except (TypeError, ValueError):
            published = None
    url = (link or "").strip()
    if url.startswith("http://www.rfpmart.com/") or url.startswith("http://rfpmart.com/"):
        url = "https://" + url[len("http://"):]
    if not url.startswith("https://www.rfpmart.com/") and not url.startswith("https://rfpmart.com/"):
        url = ""  # only ever link back to RFPMart itself
    return tender("rfpmart", m.group("ref"), title=name[:600], description=_clean(description, 4000), language="en",
                  buyer="", country=loc[:120], region=region_for(iso, country), categories=[category] if category else [],
                  notice_type=scope or "RFP", deadline=_deadline(m.group("deadline") or ""), published=published, url=url)


def parse_rfpmart_feed(xml_bytes: bytes, category: str = "") -> list[dict]:
    if len(xml_bytes) > MAX_FEED_BYTES:
        raise ValueError("RFPMart feed larger than expected")
    if b"<!DOCTYPE" in xml_bytes[:2000].upper() or b"<!ENTITY" in xml_bytes.upper():
        raise ValueError("RFPMart feed contains a document type declaration")  # never expand entities from a remote file
    root = ET.fromstring(xml_bytes)
    out = []
    for item in root.iter("item"):
        t = parse_rfpmart_item(item.findtext("title") or "", item.findtext("link") or item.findtext("guid") or "",
                               item.findtext("description") or "", item.findtext("pubDate") or "", category)
        if t:
            out.append(t)
    return out


def fetch_rfpmart(client: httpx.Client, since: datetime) -> list[dict]:
    """Every configured category feed once. A feed that fails is reported; the others are still read."""
    items: dict[str, dict] = {}
    failed = []
    for slug in rfpmart_slugs():
        try:
            r = client.get(RFPMART_FEED.format(slug=slug), headers={"Accept": "application/rss+xml, application/xml, text/xml"})
            r.raise_for_status()
            for t in parse_rfpmart_feed(r.content, RFPMART_CATEGORIES.get(slug, slug.replace("-", " ").capitalize())):
                if t["published"] and t["published"] < since and not t["deadline"]:
                    continue
                prev = items.get(t["source_id"])
                if prev:  # the same RFP in two categories: one row, both categories
                    prev["categories"] = sorted(set(prev["categories"]) | set(t["categories"]))
                else:
                    items[t["source_id"]] = t
        except Exception as e:
            failed.append(f"{slug}: {str(e)[:80]}")
        time.sleep(1)  # gentle on RFPMart: one feed a second
    if failed and not items:
        raise ConnectionError("RFPMart feeds unreachable (" + "; ".join(failed[:3]) + ")")
    if failed:
        log.warning("RFPMart feeds failed: %s", failed)
    return list(items.values())


FETCHERS = {"rfpmart": fetch_rfpmart}


def purge_retired_sources(db) -> int:
    """Notices from the sources used before RFPMart (TED, Find a Tender, World Bank, CanadaBuys, SAM.gov) are removed,
    with each company's fit scores for them."""
    from sqlalchemy import delete, select

    from ..models import Tender, TenderFit, TenderSource
    old = select(Tender.id).where(Tender.source.not_in(list(SOURCES)))
    db.execute(delete(TenderFit).where(TenderFit.tender_id.in_(old)))
    n = db.execute(delete(Tender).where(Tender.source.not_in(list(SOURCES)))).rowcount or 0
    db.execute(delete(TenderSource).where(TenderSource.key.in_(["ted", "uk_fts", "worldbank", "canadabuys", "sam"])))
    db.commit()
    return n


def enabled_sources() -> list[str]:
    return [k for k in FETCHERS if k in SOURCES]


# --------------------------------------------------------------------------- storing
_STORE_KEYS = {"title", "description", "language", "buyer", "country", "region", "categories", "notice_type", "value", "currency",
               "published", "deadline", "url"}


def store(db, items: list[dict]) -> int:
    from sqlalchemy import select

    from ..models import Tender
    now = datetime.now(timezone.utc)
    cols = Tender.__table__.columns
    n = 0
    seen: dict = {}
    for it in items:
        if not isinstance(it, dict) or not it.get("source_id") or not str(it.get("title") or "").strip():
            continue  # a notice without an id or a title can't be shown or de-duplicated
        for k in ("published", "deadline"):
            v = it.get(k)
            if v is not None and not isinstance(v, datetime):
                it[k] = None
            elif v is not None and v.tzinfo is None:
                it[k] = v.replace(tzinfo=timezone.utc)
        if it.get("deadline") and it["deadline"] < now:
            continue  # closed already
        if it.get("value") is not None:
            try:
                it["value"] = float(it["value"])
                if it["value"] != it["value"] or it["value"] < 0 or it["value"] > 1e13:
                    it["value"] = None
            except (TypeError, ValueError):
                it["value"] = None
        sid = str(it["source_id"])[:120]
        row = seen.get((it["source"], sid)) or db.scalar(select(Tender).where(Tender.source == it["source"], Tender.source_id == sid))
        if row is None:
            row = Tender(source=it["source"], source_id=sid)
            db.add(row)
        seen[(it["source"], sid)] = row  # the same notice twice in one batch (e.g. across pages) updates one row
        for k in _STORE_KEYS:
            if k in it:
                v = it[k]
                length = getattr(cols[k].type, "length", None)
                if isinstance(v, str) and length:
                    v = v[:length]  # PostgreSQL refuses over-long text; SQLite doesn't care
                setattr(row, k, v)
        row.fetched_at = now
        n += 1
        if n % 200 == 0:
            db.commit()  # short transactions: the database is never locked for long, and a failure loses little
    db.commit()
    return n


def prune(db, keep_days_after_deadline: int = 120) -> int:
    """Closed tenders are kept for a few months (they are history for market insights), then removed."""
    from sqlalchemy import delete

    from ..models import Tender
    cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days_after_deadline)
    res = db.execute(delete(Tender).where(Tender.deadline.is_not(None), Tender.deadline < cutoff))
    db.commit()
    return res.rowcount or 0


_run_lock = threading.Lock()
_state = {"running": False, "current": "", "started": None}


def status() -> dict:
    return dict(_state)


def refresh(sources: list[str] | None = None) -> dict:
    """Read every enabled source once. Safe to call from a thread; only one refresh runs at a time."""
    from ..db import SessionLocal
    from ..models import TenderSource
    from ..db import DB_STATE
    if not DB_STATE["ok"]:
        return {"started": False, "reason": "The database needs repairing first (see DEPLOY.md), so nothing is written."}
    if not _run_lock.acquire(blocking=False):
        return {"started": False, "reason": "A refresh is already running."}
    if not _take_lease():
        _run_lock.release()
        return {"started": False, "reason": "Another copy of the app is refreshing right now."}
    _state.update(running=True, started=datetime.now(timezone.utc).isoformat())
    result = {}
    db = SessionLocal()
    try:
        result["retired_removed"] = purge_retired_sources(db)
        since = datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)
        with httpx.Client(timeout=60, headers=UA, follow_redirects=True) as client:
            for key in sources or enabled_sources():
                _state["current"] = key
                src = db.get(TenderSource, key) or TenderSource(key=key)
                db.add(src)
                src.last_run = datetime.now(timezone.utc)
                try:
                    items = FETCHERS[key](client, since)
                    src.fetched = store(db, items)
                    src.last_ok, src.error = datetime.now(timezone.utc), ""
                    result[key] = src.fetched
                except Exception as e:  # one source failing never stops the others
                    log.warning("Tender source %s failed: %s", key, e)
                    db.rollback()
                    src = db.get(TenderSource, key) or TenderSource(key=key)
                    db.add(src)
                    src.last_run = datetime.now(timezone.utc)
                    src.error = str(e)[:500]
                    result[key] = f"failed: {str(e)[:120]}"
                db.commit()
            if sources is None or any(k in sources for k in ("awards",)):
                from . import award_feeds
                result.update(award_feeds.refresh(db, client, _state))
        prune(db)
    finally:
        db.close()
        _release_lease()
        _state.update(running=False, current="")
        _run_lock.release()
    return {"started": True, "result": result}


def refresh_in_background(sources: list[str] | None = None) -> bool:
    if _state["running"]:
        return False
    threading.Thread(target=refresh, args=(sources,), daemon=True, name="tender-refresh").start()
    return True


LEASE_KEY, LEASE_MINUTES = "_refresh_lease", 45


def _take_lease() -> bool:
    """During a restart Azure briefly runs the old and new copy of the app side by side. Only one of them may refresh:
    whoever writes a fresh lease row first wins, the other skips this round."""
    from ..db import SessionLocal
    from ..models import TenderSource
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        row = db.get(TenderSource, LEASE_KEY)
        if row and row.last_run:
            held = row.last_run if row.last_run.tzinfo else row.last_run.replace(tzinfo=timezone.utc)
            if now - held < timedelta(minutes=LEASE_MINUTES) and row.error != "released":
                return False
        row = row or TenderSource(key=LEASE_KEY)
        row.last_run, row.error = now, ""
        db.add(row)
        db.commit()
        return True
    except Exception:
        db.rollback()
        return False
    finally:
        db.close()


def _release_lease() -> None:
    from ..db import SessionLocal
    from ..models import TenderSource
    db = SessionLocal()
    try:
        row = db.get(TenderSource, LEASE_KEY)
        if row:
            row.error = "released"
            db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()


def start_schedule() -> None:
    """Read the sources a minute after start-up, then every RADAR_REFRESH_HOURS hours (default 12). RADAR_REFRESH_HOURS=0 turns it off."""
    hours = settings.radar_refresh_hours
    if hours <= 0:
        return

    def loop():
        time.sleep(300)  # well after start-up, once Azure has stopped the previous copy of the app
        while True:
            try:
                refresh()
            except Exception as e:
                log.warning("Tender refresh failed: %s", e)
            time.sleep(hours * 3600)

    threading.Thread(target=loop, daemon=True, name="tender-schedule").start()

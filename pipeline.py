import hashlib, json, os, re, sqlite3
from difflib import SequenceMatcher
import requests
from bs4 import BeautifulSoup

BASE_URL = "https://" + "-".join(["analyst", "assessment", "production"]) + ".up." + "railway" + ".app"
API_BASE = f"{BASE_URL}/api/v1"
TOKEN = os.getenv("CRM_API_TOKEN", "bh_aStENRzDWmdgE3DlR3vXoQ")
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
BELLHAVEN_PARENT_ID = "0015QAPLGS3FVYEEEM"
DB_PATH = "bellhaven_sync.db"

STREET_MAP = {"street":"st","st":"st","avenue":"ave","ave":"ave","boulevard":"blvd","blvd":"blvd","road":"rd","rd":"rd","drive":"dr","dr":"dr","lane":"ln","ln":"ln","court":"ct","ct":"ct","parkway":"pkwy","north":"n","south":"s","east":"e","west":"w","northwest":"nw","northeast":"ne","southwest":"sw","southeast":"se"}

def norm_text(s): return re.sub(r"[^a-z0-9\s]", "", (s or "").lower()).strip()
def norm_street(s): return " ".join(STREET_MAP.get(t, t) for t in norm_text(s).split())
def sim(a, b): return SequenceMatcher(None, norm_text(a), norm_text(b)).ratio()

def map_care_type(offerings):
    j = " | ".join(offerings).lower()
    if "rehab" in j or "nursing" in j: return "Skilled Nursing"
    if "memory" in j and "assisted" not in j: return "Memory Care"
    if "assisted" in j: return "Assisted Living"
    return offerings[0] if offerings else "Assisted Living"

def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS proposals (proposal_key TEXT PRIMARY KEY, action_type TEXT, title TEXT, summary TEXT, evidence_json TEXT, api_plan_json TEXT, status TEXT DEFAULT 'PENDING', created_at DATETIME DEFAULT CURRENT_TIMESTAMP, decided_at DATETIME)")
    conn.commit()
    return conn

def scrape_website():
    locs, seen = [], set()
    for page in range(1, 10):
        resp = requests.get(f"{BASE_URL}/communities?page={page}", timeout=20)
        if resp.status_code != 200: break
        soup = BeautifulSoup(resp.text, "html.parser")
        new_links = [a["href"] for a in soup.select(".card h3 a") if a.get("href") and a["href"] not in seen]
        if not new_links: break
        for href in new_links:
            seen.add(href)
            ds = BeautifulSoup(requests.get(BASE_URL + href, timeout=20).text, "html.parser")
            name = ds.select_one("h1").get_text(strip=True)
            fields = {dt.get_text(strip=True).lower(): dt.find_next_sibling("dd") for dt in ds.select("dl.detail dt")}
            lines = [x.strip() for x in fields["address"].stripped_strings] if fields.get("address") else ["", ""]
            m = re.match(r"^(.*?),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)$", lines[1] if len(lines) > 1 else "")
            city, state, zc = (m.group(1), m.group(2), m.group(3)) if m else ("", "", "")
            off = [b.get_text(strip=True) for b in fields["care offerings"].select(".badge")] if fields.get("care offerings") else []
            locs.append({"slug": href, "url": BASE_URL + href, "name": name, "street": lines[0], "city": city, "state": state, "zip": zc, "care_offerings": off, "care_type": map_care_type(off), "phone": fields["phone"].get_text(strip=True) if fields.get("phone") else "", "administrator": fields["administrator"].get_text(strip=True) if fields.get("administrator") else ""})
    return locs

def fetch_all_accounts():
    accs, page = [], 1
    while True:
        data = requests.get(f"{API_BASE}/accounts", params={"page": page, "page_size": 100}, headers=HEADERS, timeout=20).json()
        items = data.get("data", data.get("items", []))
        accs.extend(items)
        if len(accs) >= data.get("total", 0) or not items: break
        page += 1
    return accs

def score_match(loc, acc):
    if acc.get("account_id") == BELLHAVEN_PARENT_ID or "(Parent Account)" in acc.get("name", ""): return 0.0
    cs = acc.get("billing_street", "")
    cm = 1.0 if norm_text(loc["city"]) == norm_text(acc.get("billing_city", "")) else 0.0
    sm = 1.0 if norm_text(loc["state"]) == norm_text(acc.get("billing_state", "")) else 0.0
    zm = 1.0 if (loc["zip"][:5] and loc["zip"][:5] == str(acc.get("billing_zip", ""))[:5]) else 0.0
    ns = sim(loc["name"], acc.get("name", ""))
    if "po box" in norm_text(cs) and cm == 1.0 and sm == 1.0 and ns >= 0.80: return 0.85
    return 0.45 * sim(norm_street(loc["street"]), norm_street(cs)) + 0.20 * cm + 0.10 * sm + 0.10 * zm + 0.15 * ns

def queue_proposal(conn, atype, title, summary, ev, plan):
    target_id = (ev.get("crm_account") or {}).get("account_id") or (ev.get("duplicate") or {}).get("account_id") or (ev.get("website") or {}).get("slug") or title
    pkey = hashlib.sha256(f"{atype}|{target_id}".encode()).hexdigest()[:24]
    if conn.execute("SELECT status FROM proposals WHERE proposal_key = ?", (pkey,)).fetchone():
        return False
    if conn.execute("SELECT status FROM proposals WHERE title = ? AND status != 'PENDING'", (title,)).fetchone():
        return False
    conn.execute("INSERT INTO proposals (proposal_key, action_type, title, summary, evidence_json, api_plan_json) VALUES (?, ?, ?, ?, ?, ?)", (pkey, atype, title, summary, json.dumps(ev), json.dumps(plan)))
    return True

def run_pipeline():
    conn = init_db()
    locs, accs = scrape_website(), fetch_all_accounts()
    matched, added = set(), 0
    for loc in locs:
        cands = [a for s, a in sorted([(score_match(loc, a), a) for a in accs], key=lambda x: x[0], reverse=True) if s >= 0.72 and a.get("status") != "Inactive"]
        if not cands:
            body = {"name": loc["name"], "parent_id": BELLHAVEN_PARENT_ID, "billing_street": loc["street"], "billing_city": loc["city"], "billing_state": loc["state"], "billing_zip": loc["zip"], "care_type": loc["care_type"], "phone": loc["phone"], "status": "Active", "note": f"Added from Bellhaven website ({loc['url']})."}
            if queue_proposal(conn, "CREATE_NEW", f"Create New: {loc['name']} ({loc['city']}, {loc['state']})", "On website but missing from CRM.", {"website": loc, "crm_account": None}, [{"method": "POST", "path": "/accounts", "body": body}]): added += 1
            continue
        cands.sort(key=lambda a: (a.get("parent_id") == BELLHAVEN_PARENT_ID, (a.get("lifetime_revenue", 0) or 0) > 0, sim(loc["name"], a.get("name", ""))), reverse=True)
        pri, dups = cands[0], cands[1:]
        matched.add(pri["account_id"])
        for d in dups:
            matched.add(d["account_id"])
            if d.get("duplicate_of_account") != pri["account_id"] or d.get("status") != "Inactive":
                plan = [{"method": "PATCH", "path": f"/accounts/{d['account_id']}", "body": {"duplicate_of_account": pri["account_id"], "status": "Inactive", "note": f"{d.get('note','')} | Duplicate of {pri['account_id']} ({pri['name']}).".strip(" |")}}]
                if queue_proposal(conn, "DEDUPLICATE", f"Duplicate: {d['name']} ({d['account_id']}) -> {pri['name']} ({pri['account_id']})", f"Duplicate facility at {loc['street']}, {loc['city']}.", {"website": loc, "surviving": pri, "duplicate": d}, plan): added += 1
        if pri.get("parent_id") != BELLHAVEN_PARENT_ID:
            rev, ar = pri.get("lifetime_revenue", 0) or 0, pri.get("outstanding_ar", 0) or 0
            if rev > 0 and ar > 0:
                plan = [{"method": "CHOW_FLOW", "old_account_id": pri["account_id"], "create_body": {"name": loc["name"], "parent_id": BELLHAVEN_PARENT_ID, "billing_street": loc["street"], "billing_city": loc["city"], "billing_state": loc["state"], "billing_zip": loc["zip"], "care_type": loc["care_type"], "phone": loc["phone"] or pri.get("phone", ""), "status": "Active", "note": f"CHOW successor to {pri['account_id']} ({pri.get('parent_name','')})."}, "old_note": f"{pri.get('note','')} | CHOW: Acquired by Bellhaven; rev=${rev:,.2f} & open AR=${ar:,.2f} preserved.".strip(" |")}]
                if queue_proposal(conn, "CHOW_REPARENT", f"CHOW Re-Parent: {pri['name']} -> Bellhaven", f"Rev=${rev:,.2f} AND AR=${ar:,.2f}. SOP: preserve old account, create new Bellhaven account, set chow_current_account.", {"website": loc, "crm_account": pri}, plan): added += 1
            else:
                body = {"parent_id": BELLHAVEN_PARENT_ID, "name": loc["name"], "billing_street": loc["street"], "billing_city": loc["city"], "billing_state": loc["state"], "billing_zip": loc["zip"], "care_type": loc["care_type"], "status": "Active", "note": f"{pri.get('note','')} | Re-parented to Bellhaven (rev=${rev}, AR=${ar}).".strip(" |")}
                if queue_proposal(conn, "DIRECT_REPARENT", f"Direct Re-Parent: {pri['name']} -> {loc['name']}", f"Prev parent: '{pri.get('parent_name') or 'None'}' (rev=${rev:,.2f}, AR=${ar:,.2f}).", {"website": loc, "crm_account": pri}, [{"method": "PATCH", "path": f"/accounts/{pri['account_id']}", "body": body}]): added += 1
        elif norm_text(pri.get("name")) != norm_text(loc["name"]) or norm_street(pri.get("billing_street")) != norm_street(loc["street"]) or str(pri.get("billing_zip", ""))[:5] != loc["zip"][:5]:
            body = {"name": loc["name"], "billing_street": loc["street"], "billing_city": loc["city"], "billing_state": loc["state"], "billing_zip": loc["zip"], "care_type": loc["care_type"], "note": f"{pri.get('note','')} | Updated details from Bellhaven website.".strip(" |")}
            if queue_proposal(conn, "UPDATE_FIELDS", f"Update Details: {pri['name']} -> {loc['name']}", f"Website shows updated name/address ({loc['name']}, {loc['street']}).", {"website": loc, "crm_account": pri}, [{"method": "PATCH", "path": f"/accounts/{pri['account_id']}", "body": body}]): added += 1
    for acc in accs:
        if acc.get("account_id") != BELLHAVEN_PARENT_ID and acc.get("parent_id") == BELLHAVEN_PARENT_ID and acc["account_id"] not in matched and acc.get("status") != "Inactive":
            plan = [{"method": "PATCH", "path": f"/accounts/{acc['account_id']}", "body": {"status": "Needs Review", "note": f"{acc.get('note','')} | Under Bellhaven in CRM but absent from website (possible divestiture).".strip(" |")}}]
            if queue_proposal(conn, "MISSING_FROM_WEB", f"Missing From Website: {acc['name']} ({acc.get('billing_city')}, {acc.get('billing_state')})", "Under Bellhaven in CRM but absent from website directory.", {"website": None, "crm_account": acc}, plan): added += 1
    conn.commit()
    print(f"Scraped {len(locs)} locations, scanned {len(accs)} CRM accounts, queued {added} proposals.")

if __name__ == "__main__":
    run_pipeline()

import json, sqlite3
from datetime import datetime
import requests, streamlit as st
from pipeline import API_BASE, HEADERS, DB_PATH, run_pipeline, init_db

st.set_page_config(page_title="Bellhaven CRM Sync", layout="wide")
st.title("Bellhaven Senior Living — CRM Sync & Ownership Review")
init_db()
conn = sqlite3.connect(DB_PATH)
conn.row_factory = sqlite3.Row

if st.button("🔄 Run Daily Sync Pipeline"):
    with st.spinner("Syncing..."): run_pipeline()
    st.rerun()

def execute_plan(plan):
    logs = []
    for s in plan:
        if s["method"] == "POST":
            r = requests.post(f"{API_BASE}{s['path']}", headers=HEADERS, json=s["body"], timeout=20); r.raise_for_status()
            logs.append(f"POST {s['path']} -> {r.status_code}")
        elif s["method"] == "PATCH":
            r = requests.patch(f"{API_BASE}{s['path']}", headers=HEADERS, json=s["body"], timeout=20); r.raise_for_status()
            logs.append(f"PATCH {s['path']} -> {r.status_code}")
        elif s["method"] == "CHOW_FLOW":
            rc = requests.post(f"{API_BASE}/accounts", headers=HEADERS, json=s["create_body"], timeout=20); rc.raise_for_status()
            nid = rc.json().get("account_id") or rc.json().get("id")
            rp = requests.patch(f"{API_BASE}/accounts/{s['old_account_id']}", headers=HEADERS, json={"chow_current_account": nid, "note": s["old_note"]}, timeout=20); rp.raise_for_status()
            logs.append(f"CHOW Created {nid} & linked old {s['old_account_id']}")
    return logs

rows = conn.execute("SELECT * FROM proposals ORDER BY status='PENDING' DESC, created_at ASC").fetchall()
pending, decided = [r for r in rows if r["status"] == "PENDING"], [r for r in rows if r["status"] != "PENDING"]
c1, c2, c3 = st.columns(3)
c1.metric("Pending", len(pending)); c2.metric("Approved", len([r for r in decided if r["status"] == "APPROVED"])); c3.metric("Rejected", len([r for r in decided if r["status"] == "REJECTED"]))
st.divider()

for r in pending:
    with st.container(border=True):
        left, right = st.columns([4, 1])
        with left:
            st.markdown(f"### `{r['action_type']}` · {r['title']}")
            st.write(r["summary"])
            with st.expander("Supporting Evidence & API Payload", expanded=True):
                e1, e2 = st.columns(2)
                e1.markdown("**Evidence**"); e1.json(json.loads(r["evidence_json"]))
                e2.markdown("**API Calls**"); e2.json(json.loads(r["api_plan_json"]))
        with right:
            if st.button("✅ Approve", key=f"a_{r['proposal_key']}", type="primary", use_container_width=True):
                logs = execute_plan(json.loads(r["api_plan_json"]))
                conn.execute("UPDATE proposals SET status='APPROVED', decided_at=? WHERE proposal_key=?", (datetime.utcnow().isoformat(), r["proposal_key"])); conn.commit()
                st.success("; ".join(logs)); st.rerun()
            if st.button("❌ Reject", key=f"r_{r['proposal_key']}", use_container_width=True):
                conn.execute("UPDATE proposals SET status='REJECTED', decided_at=? WHERE proposal_key=?", (datetime.utcnow().isoformat(), r["proposal_key"])); conn.commit()
                st.rerun()

if decided:
    st.divider(); st.subheader("Decision Log")
    for r in decided: st.write(f"- **{r['status']}** · `{r['action_type']}` · {r['title']}")

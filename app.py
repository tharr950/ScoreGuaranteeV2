"""
Score Guarantee Dashboard
─────────────────────────
Standalone dashboard for Score Guarantee tracking and compliance.
"""

import streamlit as st
import pandas as pd
import numpy as np
import psycopg2
import plotly.graph_objects as go
import os
import requests
import base64
from datetime import date



# ── Clickable students (link to the student's Orbit admin page) ─────────
STUDENT_URL = "https://admin.revolutionprep.com/students/{sid}"
STUDENT_LINK_COL = st.column_config.LinkColumn("Student", display_text=r"#(.*)$")


def student_url(sid, suffix=""):
    try:
        return STUDENT_URL.format(sid=int(float(sid))) + suffix
    except (TypeError, ValueError):
        return None


def student_link(name, sid, suffix=""):
    """HTML link for the alert cards."""
    import html as _h
    url = student_url(sid, suffix)
    text = _h.escape(str(name))
    if not url:
        return text
    return f"<a href='{url}' target='_blank' style='color:#1e293b; text-decoration:underline dotted;'>{text}</a>"


def with_student_links(df, id_col="student_id", name_col="student", suffix=""):
    """Copy of df whose name column holds '<admin url>#<name>', for a LinkColumn that displays just the name."""
    out = df.copy()
    urls = [student_url(i, suffix) for i in out[id_col]]
    out[name_col] = [f"{u}#{n}" if u and pd.notna(n) else n for u, n in zip(urls, out[name_col])]
    return out


# ── Password gate ────────────────────────────────────────────────────────
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if not st.session_state.authenticated:
    st.set_page_config(page_title="Sales Dashboard", layout="wide")
    st.title("Sales Dashboard")
    pw = st.text_input("Password", type="password")
    if st.button("Log in"):
        if pw == st.secrets["auth"]["password"]:
            st.session_state.authenticated = True
            st.rerun()
        else:
            st.error("Incorrect password")
    st.stop()

st.set_page_config(page_title="Sales Dashboard", layout="wide")



# ── Custom CSS ────────────────────────────────────────────────────────────
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Source+Serif+4:wght@400;600;700&family=DM+Sans:wght@300;400;500;600;700&display=swap');

html, body, [class*="css"] { font-family: 'DM Sans', sans-serif; }

.stApp {
    background: linear-gradient(180deg, #f7f9fc 0%, #ffffff 300px);
}

[data-testid="stSidebar"] {
    background: #ffffff !important;
    border-right: 1px solid #e5e9f0;
}

h1, h2, h3 { font-family: 'Source Serif 4', serif !important; color: #1e293b !important; }

[data-testid="metric-container"] {
    background: #ffffff;
    border: 1px solid #e5e9f0;
    border-radius: 12px;
    padding: 18px 22px;
    box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
}
[data-testid="metric-container"] label {
    color: #64748b !important; font-size: 0.72rem !important;
    letter-spacing: 0.1em; text-transform: uppercase; font-weight: 600;
}
[data-testid="metric-container"] [data-testid="stMetricValue"] {
    color: #0f172a !important; font-size: 1.9rem !important;
    font-family: 'Source Serif 4', serif !important;
}

[data-testid="stDataFrame"] {
    border: 1px solid #e5e9f0;
    border-radius: 10px;
    overflow: hidden;
}

[data-testid="stExpander"] {
    border: 1px solid #e5e9f0 !important;
    border-radius: 10px !important;
    background: #ffffff;
}

.stButton > button {
    background: #2563eb;
    color: white;
    border-radius: 8px;
    border: none;
    font-weight: 500;
    padding: 0.5rem 1.25rem;
}
.stButton > button:hover {
    background: #1d4ed8;
    color: white;
}

.stTextInput input, .stMultiSelect [data-baseweb="select"] {
    border-radius: 8px !important;
    border: 1px solid #d6dbe3 !important;
}

hr { border-color: #e5e9f0 !important; }

.section-label {
    font-family: 'DM Sans', sans-serif; font-size: 0.7rem; font-weight: 600;
    letter-spacing: 0.15em; text-transform: uppercase; color: #94a3b8; margin-bottom: 4px;
}
.section-title {
    font-family: 'Source Serif 4', serif; font-size: 1.7rem;
    color: #0f172a; margin-bottom: 18px;
}

[data-baseweb="tab-list"] {
    gap: 4px;
    background: #f1f5f9;
    padding: 4px;
    border-radius: 10px;
}
[data-baseweb="tab"] {
    border-radius: 8px !important;
    font-weight: 500;
    color: #64748b;
}
[aria-selected="true"][data-baseweb="tab"] {
    background: white !important;
    color: #0f172a !important;
    box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}

#MainMenu {visibility: hidden;} footer {visibility: hidden;} header {visibility: hidden;}
</style>
""", unsafe_allow_html=True)

# ── Redshift connection ──────────────────────────────────────────────────
def get_redshift_connection():
    creds = st.secrets["redshift"]
    if "rs_conn" not in st.session_state or st.session_state.rs_conn.closed:
        st.session_state.rs_conn = psycopg2.connect(
            host=creds["host"], port=int(creds["port"]),
            dbname=creds["database"], user=creds["user"], password=creds["password"],
        )
    return st.session_state.rs_conn

# ── Data loaders ─────────────────────────────────────────────────────────
@st.cache_data(ttl=300)
def load_team_roster():
    query = """
    SELECT DISTINCT
        e1.id AS tutor_id,
        t_users.first_name||' '||t_users.last_name AS tutor,
        m_users.first_name||' '||m_users.last_name AS manager
    FROM dw.employees e1
        JOIN dw.team_members ON team_members.member_id = e1.id
        JOIN dw.teams ON teams.id = team_members.team_id
        JOIN dw.users t_users ON e1.user_id = t_users.id
        JOIN dw.employees e2 ON e2.id = teams.manager_id
        JOIN dw.users m_users ON e2.user_id = m_users.id
    WHERE e1.type = 'Tutor' AND e1.end_date IS NULL
        AND e1.tier_id IS NOT NULL AND t_users.title = 'Tutor'
    """
    conn = get_redshift_connection()
    return pd.read_sql(query, conn)

@st.cache_data(ttl=300)
def load_score_guarantee():
    token = st.secrets.get("github", {}).get("token", "")
    repo = st.secrets.get("github", {}).get("repo", "")
    path = "data/score_guarantee.csv"
    if not token or not repo:
        return pd.DataFrame()
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"}
    r = requests.get(url, headers=headers, timeout=15)
    if r.status_code != 200:
        return pd.DataFrame()
    import io
    decoded = base64.b64decode(r.json()["content"]).decode("utf-8")
    return pd.read_csv(io.StringIO(decoded))

@st.cache_data(ttl=300)
def load_parent_progress_updates(course_ids):
    if not course_ids:
        return pd.DataFrame()
    course_ids_str = ",".join(str(int(c)) for c in course_ids if pd.notna(c))
    if not course_ids_str:
        return pd.DataFrame()
    query = f"""
    SELECT
        ca.id AS update_id,
        ca.created_at AS sent_at,
        ca.message_type,
        ca.body,
        tutor_users.first_name||' '||tutor_users.last_name AS tutor,
        student_users.first_name||' '||student_users.last_name AS student_name,
        COALESCE(s.course_id, ca.regarding_id) AS course_id
    FROM dw.contact_activities ca
        JOIN dw.employees e_tutor ON e_tutor.id = ca.employee_id
        JOIN dw.users tutor_users ON e_tutor.user_id = tutor_users.id
        LEFT JOIN dw.sessions s ON (ca.regarding_type = 'Session' AND ca.regarding_id = s.id)
        LEFT JOIN dw.enrollments enr ON enr.course_id = COALESCE(s.course_id, ca.regarding_id)
        LEFT JOIN dw.students stu ON enr.enrollee_id = stu.id
        LEFT JOIN dw.users student_users ON stu.user_id = student_users.id
    WHERE ca.type = 'Contact::Message'
        AND ca.message_type IN ('Parent Update', 'Progress Update')
        AND ca.body IS NOT NULL
        AND ca.body != ''
        AND ca.created_at >= DATEADD(year, -2, GETDATE())
        AND COALESCE(s.course_id, ca.regarding_id) IN ({course_ids_str})
    ORDER BY ca.created_at DESC
    """
    try:
        conn = get_redshift_connection()
        df = pd.read_sql(query, conn)
        df["sent_at"] = pd.to_datetime(df["sent_at"], errors="coerce")
        return df
    except Exception:
        return pd.DataFrame()

@st.cache_data(ttl=300)
def load_sg_sessions():
    token = st.secrets.get("github", {}).get("token", "")
    repo = st.secrets.get("github", {}).get("repo", "")
    path = "data/score_guarantee_sessions.csv"
    if not token or not repo:
        return pd.DataFrame()
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"}
    r = requests.get(url, headers=headers, timeout=15)
    if r.status_code != 200:
        return pd.DataFrame()
    import io
    return pd.read_csv(io.StringIO(base64.b64decode(r.json()["content"]).decode("utf-8")))

@st.cache_data(ttl=300)
def load_sg_exams():
    token = st.secrets.get("github", {}).get("token", "")
    repo = st.secrets.get("github", {}).get("repo", "")
    path = "data/score_guarantee_exams.csv"
    if not token or not repo:
        return pd.DataFrame()
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"}
    r = requests.get(url, headers=headers, timeout=15)
    if r.status_code != 200:
        return pd.DataFrame()
    import io
    return pd.read_csv(io.StringIO(base64.b64decode(r.json()["content"]).decode("utf-8")))

def load_sg_notes():
    token = st.secrets.get("github", {}).get("token", "")
    repo = st.secrets.get("github", {}).get("repo", "")
    path = "data/score_guarantee_v2_notes.csv"
    if not token or not repo:
        return pd.DataFrame(columns=["student_id", "note", "color", "updated_at"])
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"}
    r = requests.get(url, headers=headers, timeout=15)
    if r.status_code != 200:
        return pd.DataFrame(columns=["student_id", "note", "color", "updated_at"])
    import io
    decoded = base64.b64decode(r.json()["content"]).decode("utf-8")
    return pd.read_csv(io.StringIO(decoded))

def save_sg_notes(notes_df):
    token = st.secrets.get("github", {}).get("token", "")
    repo = st.secrets.get("github", {}).get("repo", "")
    path = "data/score_guarantee_v2_notes.csv"
    if not token or not repo:
        return False
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"}
    csv_bytes = notes_df.to_csv(index=False).encode("utf-8")
    encoded = base64.b64encode(csv_bytes).decode("utf-8")
    r = requests.get(url, headers=headers, timeout=15)
    payload = {
        "message": f"Update SG notes — {pd.Timestamp.now().strftime('%Y-%m-%d %H:%M')}",
        "content": encoded,
    }
    if r.status_code == 200:
        payload["sha"] = r.json().get("sha")
    r2 = requests.put(url, headers=headers, json=payload, timeout=30)
    return r2.status_code in (200, 201)

def load_sg_legend():
    token = st.secrets.get("github", {}).get("token", "")
    repo = st.secrets.get("github", {}).get("repo", "")
    path = "data/score_guarantee_v2_legend.csv"
    if not token or not repo:
        return {}
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"}
    r = requests.get(url, headers=headers, timeout=15)
    if r.status_code != 200:
        return {}
    import io
    decoded = base64.b64decode(r.json()["content"]).decode("utf-8")
    df = pd.read_csv(io.StringIO(decoded))
    return dict(zip(df["color"], df["label"]))

def save_sg_legend(legend_dict):
    token = st.secrets.get("github", {}).get("token", "")
    repo = st.secrets.get("github", {}).get("repo", "")
    path = "data/score_guarantee_v2_legend.csv"
    if not token or not repo:
        return False
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"}
    df = pd.DataFrame([{"color": k, "label": v} for k, v in legend_dict.items()])
    csv_bytes = df.to_csv(index=False).encode("utf-8")
    encoded = base64.b64encode(csv_bytes).decode("utf-8")
    r = requests.get(url, headers=headers, timeout=15)
    payload = {
        "message": f"Update SG legend — {pd.Timestamp.now().strftime('%Y-%m-%d %H:%M')}",
        "content": encoded,
    }
    if r.status_code == 200:
        payload["sha"] = r.json().get("sha")
    r2 = requests.put(url, headers=headers, json=payload, timeout=30)
    return r2.status_code in (200, 201)

@st.cache_data(ttl=300)
def load_sg_bookings_and_refunds():
    """All booking-level rows for SG packages: net revenue + real refunds."""
    conn = get_redshift_connection()
    query = """
    WITH sg_packages AS (
        SELECT id AS package_id, student_id, won_at
        FROM dw.tutor_packages
        WHERE name ILIKE '%%Score Guarantee%%'
    )
    SELECT
        sg.package_id, sg.student_id, sg.won_at,
        b.amount, b.booked_at
    FROM sg_packages sg
        LEFT JOIN dw.bookings b ON b.item_type = 'TutorPackage' AND b.item_id = sg.package_id
    """
    df = pd.read_sql(query, conn)
    df["won_at"] = pd.to_datetime(df["won_at"], errors="coerce")
    df["booked_at"] = pd.to_datetime(df["booked_at"], errors="coerce")
    df["amount"] = pd.to_numeric(df["amount"], errors="coerce").fillna(0)
    return df


@st.cache_data(ttl=300)
def load_awarded_hours():
    """Free hours given through Score Guarantee coupon codes (line item discounts tied to those codes)."""
    conn = get_redshift_connection()
    query = """
    SELECT tp.id AS package_id, tp.student_id, tp.won_at, tp.duration/60.0 AS package_hours,
           tp.name, cc.code AS coupon_code, -d.amount AS discount_amount
    FROM dw.line_item_discounts d
        JOIN dw.coupon_codes cc ON cc.id = d.coupon_code_id
        JOIN dw.line_items li ON li.id = d.line_item_id
        JOIN dw.tutor_packages tp ON li.item_type = 'TutorPackage' AND tp.id = li.item_id
    WHERE cc.code IN ('SG1','SG2','SG3','SG4','SG5','SG6','SG7','SG8','SG9','SG10',
                      'COLLIER-1794','REDMOND-597','STEELE-SCORE-GUARANTEE-3588',
                      'WELLENIUS-1794','STEELE-897')
    """
    df = pd.read_sql(query, conn)
    df["won_at"] = pd.to_datetime(df["won_at"], errors="coerce")
    for c in ["package_hours", "discount_amount"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


@st.cache_data(ttl=300)
def load_sg_refunds():
    """Refund requests on Score Guarantee packages, with money re-collected after the refund."""
    conn = get_redshift_connection()
    query = """
    WITH sg_pkgs AS (
        SELECT id AS package_id FROM dw.tutor_packages WHERE name ILIKE '%%Score Guarantee%%'
    ),
    rr AS (
        SELECT r.id AS request_id, r.status, r.amount, r.reason, r.notes, r.created_at AS requested_at,
               li.student_id, li.item_id AS package_id
        FROM dw.refund_requests r
            JOIN dw.line_items li ON li.id = r.line_item_id
        WHERE li.item_type = 'TutorPackage' AND li.item_id IN (SELECT package_id FROM sg_pkgs)
    ),
    refund_pay AS (
        SELECT refund_request_id AS request_id, MIN("date") AS refunded_at
        FROM dw.payments
        WHERE refund_request_id IS NOT NULL AND successful
        GROUP BY 1
    ),
    repaid AS (
        SELECT rr.request_id, SUM(op.amount) AS repaid_after
        FROM rr
            JOIN refund_pay rp ON rp.request_id = rr.request_id
            JOIN dw.orders o ON o.student_id = rr.student_id
            JOIN dw.order_payments op ON op.order_id = o.id
            JOIN dw.payments p ON p.id = op.payment_id
                AND p.successful AND p."type" NOT ILIKE '%%Refund%%' AND p."date" > rp.refunded_at
        GROUP BY rr.request_id
    )
    SELECT rr.*, rp.refunded_at, COALESCE(rep.repaid_after, 0) AS repaid_after
    FROM rr
        LEFT JOIN refund_pay rp ON rp.request_id = rr.request_id
        LEFT JOIN repaid rep ON rep.request_id = rr.request_id
    """
    df = pd.read_sql(query, conn)
    df["refunded_at"] = pd.to_datetime(df["refunded_at"], errors="coerce")
    for c in ["amount", "repaid_after"]:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)
    return df


@st.cache_data(ttl=300)
def load_premium_vs_sg_monthly():
    """
    Monthly net revenue for SG packages vs. all other Premium packages,
    for the Guarantee-vs-Premium comparison chart.
    """
    conn = get_redshift_connection()
    query = """
    WITH premium_packages AS (
        SELECT tp.id AS package_id, tp.student_id, tp.won_at, tp.name,
            CASE WHEN tp.name ILIKE '%%Score Guarantee%%' THEN 1 ELSE 0 END AS is_sg
        FROM dw.tutor_packages tp
        WHERE tp.name ILIKE '%%Premium%%'
            AND tp.name NOT ILIKE '%%Transcript Adjustment%%'
            AND tp.status = 'won'
    )
    SELECT
        pp.package_id, pp.student_id, pp.won_at, pp.is_sg,
        SUM(b.amount) AS net_revenue
    FROM premium_packages pp
        LEFT JOIN dw.bookings b ON b.item_type = 'TutorPackage' AND b.item_id = pp.package_id
    GROUP BY pp.package_id, pp.student_id, pp.won_at, pp.is_sg
    """
    df = pd.read_sql(query, conn)
    df["won_at"] = pd.to_datetime(df["won_at"], errors="coerce")
    df["net_revenue"] = pd.to_numeric(df["net_revenue"], errors="coerce").fillna(0)
    return df


@st.cache_data(ttl=300)
def load_premium_advisor_lookup(student_ids):
    """Redshift: advisor per student, restricted to the given student_ids.
    Uses dw only — this app has never had live MySQL access configured."""
    if not student_ids:
        return pd.DataFrame(columns=["student_id", "advisor"])
    conn = get_redshift_connection()
    ids_str = ",".join(str(int(s)) for s in student_ids if pd.notna(s))
    query = f"""
    SELECT DISTINCT
        s.id AS student_id,
        adv_users.first_name||' '||adv_users.last_name AS advisor
    FROM dw.students s
        JOIN dw.parents p ON s.parent_id = p.id
        JOIN dw.employees adv_emp ON p.advisor_id = adv_emp.id
        JOIN dw.users adv_users ON adv_emp.user_id = adv_users.id
    WHERE s.id IN ({ids_str})
    """
    return pd.read_sql(query, conn)


@st.cache_data(ttl=300)
def load_qualifying_premium_sales():
    """
    Full qualifying-Premium population for sales tracking: same
    definition established in the earlier Premium-vs-SG revenue
    analysis (name matches Premium, >=20 hours, real revenue > 0) —
    NOT narrowed to literal 'Score Guarantee' naming, since SG is a
    subset of this population, not a separate product.
    """
    conn = get_redshift_connection()
    query = """
    WITH qualifying AS (
        SELECT
            tp.id AS package_id, tp.student_id, tp.won_at, tp.name,
            tp.duration/60.0 AS package_hours,
            CASE WHEN tp.name ILIKE '%%Score Guarantee%%' THEN 1 ELSE 0 END AS is_sg
        FROM dw.tutor_packages tp
        WHERE tp.name ILIKE '%%Premium%%'
            AND tp.name NOT ILIKE '%%Transcript Adjustment%%'
            AND tp.status = 'won'
            AND tp.duration/60.0 >= 10
    )
    SELECT
        q.package_id, q.student_id, q.won_at, q.name, q.package_hours, q.is_sg,
        SUM(b.amount) AS net_revenue
    FROM qualifying q
        LEFT JOIN dw.bookings b ON b.item_type = 'TutorPackage' AND b.item_id = q.package_id
    GROUP BY q.package_id, q.student_id, q.won_at, q.name, q.package_hours, q.is_sg
    HAVING SUM(b.amount) > 0
    """
    df = pd.read_sql(query, conn)
    df["won_at"] = pd.to_datetime(df["won_at"], errors="coerce")
    df["net_revenue"] = pd.to_numeric(df["net_revenue"], errors="coerce").fillna(0)
    return df

# ── Load data ─────────────────────────────────────────────────────────────
try:
    df_roster = load_team_roster()
    df_sg = load_score_guarantee()
    df_sg_sessions = load_sg_sessions()
    df_sg_exams = load_sg_exams()
    _sg_course_ids = df_sg["course_id"].dropna().unique().tolist() if "course_id" in df_sg.columns else []
    df_progress = load_parent_progress_updates(_sg_course_ids)
    # Attendance has been taken for a session only when attendance_taken_at (from the sync) is filled in.
    if "attendance_taken_at" in df_sg_sessions.columns:
        _at = df_sg_sessions["attendance_taken_at"]
        df_sg_sessions["attendance_taken"] = _at.notna() & ~_at.astype(str).str.strip().isin(["", "nan", "NaT", "None"])
    else:
        df_sg_sessions["attendance_taken"] = True
        st.warning("Session data does not have attendance_taken_at yet (the sync needs to run). Until then every past session is treated as attendance taken.")
    # Remove exam entries with blank/null scores
    if not df_sg_exams.empty:
        df_sg_exams["score"] = pd.to_numeric(df_sg_exams["score"], errors="coerce")
        df_sg_exams = df_sg_exams[df_sg_exams["score"].notna()].reset_index(drop=True)
    if "sg_notes" not in st.session_state:
        st.session_state.sg_notes = load_sg_notes()
    if "sg_legend" not in st.session_state:
        st.session_state.sg_legend = load_sg_legend()
except Exception as e:
    st.error(f"Could not load data: {e}")
    st.stop()

# ── Sidebar ───────────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown(
        "<p style='font-family: Source Serif 4, serif; font-size:1.4rem; "
        "color:#1e293b; margin-bottom:0;'>Sales Dashboard</p>"
        "<p style='color:#64748b; font-size:0.8rem; margin-top:0;'>Score Guarantee</p>",
        unsafe_allow_html=True,
    )
    st.divider()
    if st.button("🔄 Refresh Data", use_container_width=True):
        st.cache_data.clear()
        st.rerun()
    _fa = df_sg["fetched_at"].iloc[0] if (not df_sg.empty and "fetched_at" in df_sg.columns) else "unknown"
    st.caption(f"Student, session & exam data last synced: {_fa}")
    st.caption("Sales, revenue, refund & award data is live from Redshift (refreshes every 5 minutes, or click Refresh).")

# ── Score Guarantee Content ──────────────────────────────────────────────
st.markdown(
    "<p class='section-label'>Test Prep</p>"
    "<p class='section-title'>Score Guarantee Overview</p>",
    unsafe_allow_html=True,
)

tab1, tab2, tab3 = st.tabs(["📋 Overview", "🎓 Student Data", "💰 Financial Data"])

if df_sg.empty:
    with tab1:
        st.warning("Score guarantee data not available. Check GitHub secrets.")
else:
    with tab1:
        # ── Missing Baseline Scores (front and center for advisors) ─────
        st.markdown(
            "<p class='section-label'>Action Needed</p>"
            "<p class='section-title'>Missing Baseline Scores</p>",
            unsafe_allow_html=True,
        )
        try:
            _mb_df = df_sg.copy()
            _mb_df["_no_baseline"] = _mb_df["starting_score"].isna() | _mb_df["starting_test_taken"].isna()
            _mb_missing = _mb_df[_mb_df["_no_baseline"]]
            mbm1, mbm2 = st.columns(2)
            mbm1.metric("Students Missing Baseline", len(_mb_missing))
            mbm2.metric("Total Score Guarantee Students", len(_mb_df))
            if len(_mb_missing) > 0:
                st.dataframe(
                    with_student_links(_mb_missing)[["student", "advisor", "tutor", "won_at", "first_test_prep_session"]]
                    .rename(columns={"student": "Student", "advisor": "Advisor", "tutor": "Tutor", "won_at": "Won Date", "first_test_prep_session": "First Session"})
                    .sort_values("Won Date", ascending=False),
                    hide_index=True, use_container_width=True, column_config={"Student": STUDENT_LINK_COL},
                )
            else:
                st.success("All Score Guarantee students have a baseline score on file.")
        except Exception as e:
            st.error(f"Could not compute missing baselines: {e}")

        st.markdown("---")

        # ── Sales Tracking ───────────────────────────────────────────────
        st.markdown(
            "<p class='section-label'>Sales</p>"
            "<p class='section-title'>Score Guarantee — Eligible Premium Sales</p>",
            unsafe_allow_html=True,
        )
        st.markdown(
            "<p style='color:#94a3b8; font-size:0.78rem;'>Includes any Premium-tier package "
            "of 10+ hours with real revenue collected — the full population eligible for the "
            "guarantee, not just packages explicitly named Score Guarantee.</p>",
            unsafe_allow_html=True,
        )
        try:
            _sales_df = load_qualifying_premium_sales()
            _dr = st.date_input("Sales date range", value=(date(2023, 1, 1), date.today()), key="sales_date_range")
            if isinstance(_dr, (tuple, list)) and len(_dr) == 2:
                _sales_df = _sales_df[(_sales_df["won_at"].dt.date >= _dr[0]) & (_sales_df["won_at"].dt.date <= _dr[1])].copy()
            _sales_df["week"] = _sales_df["won_at"].dt.to_period("W-SAT").apply(lambda p: p.start_time)
            _sales_df["month"] = _sales_df["won_at"].dt.to_period("M").astype(str)

            _this_week = pd.Timestamp.now().to_period("W-SAT").start_time
            _last_week = _this_week - pd.Timedelta(days=7)
            _new_this_week = _sales_df[_sales_df["week"] == _this_week]
            _new_last_week = _sales_df[_sales_df["week"] == _last_week]

            # This week is only the days so far, so compare it with the SAME days of last week (not all of last week).
            _last_wtd = _sales_df[(_sales_df["won_at"] >= _last_week) &
                                  (_sales_df["won_at"] <= pd.Timestamp.now() - pd.Timedelta(days=7))]

            def _sd(d, money=False):
                # Streamlit picks the arrow/color from a leading "-", so the sign must come BEFORE the "$"
                sign = "-" if d < 0 else "+"
                return f"{sign}${abs(d):,.0f}" if money else f"{sign}{abs(int(d))}"

            sm1, sm2, sm3 = st.columns(3)
            sm1.metric("New Sales This Week", len(_new_this_week),
                        f"{_sd(len(_new_this_week) - len(_last_wtd))} vs same days last week")
            sm2.metric("Revenue This Week", f"${_new_this_week['net_revenue'].sum():,.0f}",
                        f"{_sd(_new_this_week['net_revenue'].sum() - _last_wtd['net_revenue'].sum(), True)} vs same days last week")
            sm3.metric("Total Qualifying Sales (selected range)", len(_sales_df))

            st.markdown("")
            st.markdown("**Weekly Trend**")
            _weekly = _sales_df.groupby("week").agg(sales=("package_id", "count"), revenue=("net_revenue", "sum")).reset_index().sort_values("week")
            fig_weekly = go.Figure()
            fig_weekly.add_trace(go.Bar(x=_weekly["week"], y=_weekly["sales"], name="Sales Count", marker_color="#2563eb"))
            fig_weekly.update_layout(
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                font=dict(family="DM Sans", color="#475569"),
                margin=dict(l=20, r=20, t=20, b=20),
                xaxis=dict(title="Week Of", gridcolor="rgba(226,232,240,0.8)"),
                yaxis=dict(title="Sales Count", gridcolor="rgba(226,232,240,0.8)"),
                height=300, showlegend=False,
            )
            st.plotly_chart(fig_weekly, use_container_width=True)

            st.markdown("**Monthly Trend**")
            _monthly = _sales_df.groupby("month").agg(sales=("package_id", "count"), revenue=("net_revenue", "sum")).reset_index().sort_values("month")
            fig_monthly = go.Figure()
            fig_monthly.add_trace(go.Bar(x=_monthly["month"], y=_monthly["sales"], name="Sales Count", marker_color="#8b5cf6"))
            fig_monthly.update_layout(
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                font=dict(family="DM Sans", color="#475569"),
                margin=dict(l=20, r=20, t=20, b=20),
                xaxis=dict(title="Month", gridcolor="rgba(226,232,240,0.8)"),
                yaxis=dict(title="Sales Count", gridcolor="rgba(226,232,240,0.8)"),
                height=300, showlegend=False,
            )
            st.plotly_chart(fig_monthly, use_container_width=True)

            st.markdown("")
            st.markdown("**By Advisor**")
            _sales_student_ids = _sales_df["student_id"].dropna().unique().tolist()
            _sales_advisor_lookup = load_premium_advisor_lookup(_sales_student_ids)
            _sales_with_advisor = _sales_df.merge(_sales_advisor_lookup, on="student_id", how="left")
            _by_advisor = _sales_with_advisor.groupby("advisor").agg(
                sales=("package_id", "count"),
                revenue=("net_revenue", "sum"),
                sg_named=("is_sg", "sum"),
            ).reset_index().sort_values("revenue", ascending=False)
            _by_advisor = _by_advisor.rename(columns={
                "advisor": "Advisor", "sales": "Qualifying Sales",
                "revenue": "Revenue", "sg_named": "Explicitly Tagged SG",
            })
            _by_advisor["Revenue"] = _by_advisor["Revenue"].apply(lambda x: f"${x:,.0f}")
            st.dataframe(_by_advisor, hide_index=True, use_container_width=True)

        except Exception as e:
            st.error(f"Could not load sales tracking data: {e}")

    with tab2:
        # ── New Student Alert ─────────────────────────────────────────────
        sg_new_check = df_sg.copy()
        sg_new_check["won_at"] = pd.to_datetime(sg_new_check["won_at"], errors="coerce")
        seven_days_ago = pd.Timestamp.now() - pd.DateOffset(days=7)
        new_students = sg_new_check[sg_new_check["won_at"] >= seven_days_ago].sort_values("student")

        if len(new_students) > 0:
            items = ""
            for _, row in new_students.iterrows():
                student = row.get("student", "Unknown")
                advisor = row.get("advisor", "Unknown")
                tutor = row.get("tutor", "Unknown") or "Not assigned"
                fl = row.get("faculty_leader", "—") or "—"
                won = row["won_at"].strftime("%b %d, %Y") if pd.notna(row.get("won_at")) else "—"
                pkg = f"{row['package_hours']:.0f} hrs" if pd.notna(row.get("package_hours")) else "—"
                items += (
                    f"<div style='background:white; border:1px solid #bae6fd; border-radius:6px; padding:8px 12px; margin:6px 0;'>"
                    f"<p style='color:#1e293b; font-weight:600; font-size:0.85rem; margin:0;'>{student_link(student, row.get('student_id'))}</p>"
                    f"<table style='width:100%; font-size:0.78rem; color:#64748b; margin-top:4px;'>"
                    f"<tr><td style='padding:1px 0;'>Advisor</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{advisor}</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Tutor</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{tutor}</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Faculty Leader</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{fl}</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Package</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{pkg}</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Won Date</td><td style='padding:1px 0; text-align:right; color:#0369a1; font-weight:600;'>{won}</td></tr>"
                    f"</table></div>"
                )
            st.markdown(
                f"<div style='background:#f0f9ff; border:1px solid #bae6fd; border-radius:10px; padding:14px 16px; margin-bottom:16px;'>"
                f"<p style='color:#0369a1; font-weight:600; font-size:0.85rem; margin:0 0 8px 0;'>"
                f"🆕 NEW SCORE GUARANTEE STUDENTS THIS WEEK ({len(new_students)})</p>"
                f"{items}</div>",
                unsafe_allow_html=True,
            )
            st.markdown("")

        # ── Compute hidden tags ───────────────────────────────────────────
        legend_for_hide = st.session_state.sg_legend
        hide_tags_alert = set()
        for emoji, label in legend_for_hide.items():
            if str(label).strip().lower() in ["not score guarantee", "completed", "refunded"]:
                hide_tags_alert.add(emoji)

        hidden_sids_alert = set()
        if not st.session_state.sg_notes.empty and "color" in st.session_state.sg_notes.columns:
            for _, nr in st.session_state.sg_notes.iterrows():
                if str(nr.get("color", "")) in hide_tags_alert:
                    hidden_sids_alert.add(str(nr["student_id"]).split(".")[0])

        # ── Score Guarantee Alerts ────────────────────────────────────────
        sg_alert_data = df_sg.copy()
        for col in ["starting_score", "starting_test_taken", "latest_test_score", "last_test_taken"]:
            if col in sg_alert_data.columns:
                sg_alert_data[col] = sg_alert_data[col].astype(object)
        # Apply test type overrides to alert data too
        if not st.session_state.sg_notes.empty and "test_type_override" in st.session_state.sg_notes.columns:
            for _, nr in st.session_state.sg_notes.iterrows():
                ov = str(nr.get("test_type_override", "") or "")
                if ov not in ["SAT", "ACT"]:
                    continue
                ov_sid = str(nr["student_id"]).split(".")[0]
                for a_idx in sg_alert_data.index:
                    if str(sg_alert_data.at[a_idx, "student_id"]).split(".")[0] == ov_sid:
                        if not df_sg_exams.empty:
                            stu_ex = df_sg_exams[df_sg_exams["student_id"].astype(str).str.split(".").str[0] == ov_sid].copy()
                            stu_ex["exam_date"] = pd.to_datetime(stu_ex["exam_date"], errors="coerce")
                            stu_ex["score"] = pd.to_numeric(stu_ex["score"], errors="coerce")
                            if ov == "SAT":
                                typed = stu_ex[stu_ex["exam_type"].isin(["SAT", "Digital SAT"])]
                            else:
                                typed = stu_ex[stu_ex["exam_type"].isin(["ACT", "Digital ACT"])]
                            typed = typed.dropna(subset=["score"])
                            before = typed[typed["before_or_after_tutoring"] == "before"].sort_values("exam_date", ascending=False)
                            sg_alert_data.at[a_idx, "starting_score"] = float(before.iloc[0]["score"]) if len(before) > 0 else np.nan
                            sg_alert_data.at[a_idx, "starting_test_taken"] = before.iloc[0]["exam_date"] if len(before) > 0 else pd.NaT
                        break
        sg_alert_data["_sid_str"] = sg_alert_data["student_id"].astype(str).str.split(".").str[0]
        sg_alert_data = sg_alert_data[~sg_alert_data["_sid_str"].isin(hidden_sids_alert)]
        sg_alert_data.drop(columns=["_sid_str"], inplace=True)
        for col in ["first_test_prep_session", "starting_test_taken", "won_at"]:
            if col in sg_alert_data.columns:
                sg_alert_data[col] = pd.to_datetime(sg_alert_data[col], errors="coerce")
        for col in ["package_hours", "completed_test_prep_hours", "starting_score"]:
            if col in sg_alert_data.columns:
                sg_alert_data[col] = pd.to_numeric(sg_alert_data[col], errors="coerce")

        # Alert 1: No baseline score
        no_baseline = sg_alert_data[
            sg_alert_data["first_test_prep_session"].notna()
            & (sg_alert_data["starting_score"].isna()
               | sg_alert_data["starting_test_taken"].isna()
               | (sg_alert_data["starting_test_taken"] > sg_alert_data["first_test_prep_session"]))
        ].sort_values("first_test_prep_session", ascending=True, na_position="first")

        no_baseline_html = ""
        if len(no_baseline) > 0:
            items = ""
            for _, row in no_baseline.iterrows():
                student = row.get("student", "Unknown")
                advisor = row.get("advisor", "Unknown")
                first_sess = row["first_test_prep_session"].strftime("%Y-%m-%d") if pd.notna(row.get("first_test_prep_session")) else "—"
                items += (
                    f"<div style='background:white; border:1px solid #fecaca; border-radius:6px; padding:8px 12px; margin:6px 0;'>"
                    f"<p style='color:#1e293b; font-weight:600; font-size:0.85rem; margin:0;'>{student_link(student, row.get('student_id'))}</p>"
                    f"<table style='width:100%; font-size:0.78rem; color:#64748b; margin-top:4px;'>"
                    f"<tr><td style='padding:1px 0;'>Advisor</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{advisor}</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Tutoring Since</td><td style='padding:1px 0; text-align:right; color:#991b1b; font-weight:600;'>{first_sess}</td></tr>"
                    f"</table></div>"
                )
            no_baseline_html = (
                    "<p style='color:#64748b; font-size:0.78rem; margin-bottom:10px; font-style:italic;'>"
                    "Students who have started tutoring but do not have a test score recorded before their first session. "
                    "A baseline is required to measure improvement and determine the score guarantee target.</p>"
                ) + items

        # Alert 2: Behind on exams
        behind_on_exams = []
        if not df_sg_sessions.empty and not df_sg_exams.empty:
            for _, row in sg_alert_data.iterrows():
                sid = row["student_id"]
                pkg_hrs = row["package_hours"]
                if pd.isna(pkg_hrs) or pd.isna(row.get("first_test_prep_session")):
                    continue
                required_total = 4
                milestone_hours = [5, 10, 15, 20]
                completed = row["completed_test_prep_hours"] if pd.notna(row.get("completed_test_prep_hours")) else 0
                exams_expected = sum(1 for mh in milestone_hours if completed >= mh)
                exams_taken = 0
                if sid in df_sg_exams["student_id"].values:
                    alert_exams = df_sg_exams[(df_sg_exams["student_id"] == sid) & (df_sg_exams["before_or_after_tutoring"] == "after")].copy()
                    alert_exams["score"] = pd.to_numeric(alert_exams["score"], errors="coerce")
                    # Detect test type for this student
                    alert_baseline = row.get("starting_score")
                    if pd.notna(alert_baseline):
                        if alert_baseline > 100:
                            alert_exams = alert_exams[alert_exams["exam_type"].isin(["SAT", "Digital SAT"])]
                        else:
                            alert_exams = alert_exams[alert_exams["exam_type"].isin(["ACT", "Digital ACT"])]
                    exams_taken = len(alert_exams)
                if exams_expected > 0 and exams_taken < exams_expected:
                    behind_on_exams.append({
                        "student": row.get("student", "Unknown"),
                        "student_id": row.get("student_id"),
                        "advisor": row.get("advisor", "Unknown"),
                        "tutor": row.get("tutor", "Unknown"),
                        "exams_taken": exams_taken,
                        "exams_expected": exams_expected,
                        "completed": completed,
                        "pkg_hrs": pkg_hrs,
                        "required_total": required_total,
                    })
            behind_on_exams.sort(key=lambda x: x["student"])

        behind_html = ""
        if len(behind_on_exams) > 0:
            items = ""
            for b in behind_on_exams:
                items += (
                    f"<div style='background:white; border:1px solid #fde68a; border-radius:6px; padding:8px 12px; margin:6px 0;'>"
                    f"<p style='color:#1e293b; font-weight:600; font-size:0.85rem; margin:0;'>{student_link(b['student'], b.get('student_id'))}</p>"
                    f"<table style='width:100%; font-size:0.78rem; color:#64748b; margin-top:4px;'>"
                    f"<tr><td style='padding:1px 0;'>Advisor</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{b['advisor']}</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Tutor</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{b['tutor']}</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Exams</td><td style='padding:1px 0; text-align:right; color:#92400e; font-weight:600;'>{b['exams_taken']}/{b['exams_expected']} taken</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Hours</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{b['completed']:.0f}/20 hrs</td></tr>"
                    f"</table></div>"
                )
            behind_html = (
                    "<p style='color:#64748b; font-size:0.78rem; margin-bottom:10px; font-style:italic;'>"
                    "Students who should have taken more practice tests based on hours completed. "
                    "4 tests are required, spaced at 25%, 50%, 75%, and 100% of package hours.</p>"
                ) + items

        # Alert 3: No score improvement
        score_concerns = []
        if not df_sg_exams.empty:
            for _, row in sg_alert_data.iterrows():
                sid = row["student_id"]
                baseline = row["starting_score"]
                if pd.isna(baseline) or sid not in df_sg_exams["student_id"].values:
                    continue
                stu_exams = df_sg_exams[df_sg_exams["student_id"] == sid].copy()
                stu_exams["exam_date"] = pd.to_datetime(stu_exams["exam_date"], errors="coerce")
                stu_exams["score"] = pd.to_numeric(stu_exams["score"], errors="coerce")
                # Filter by test type
                if pd.notna(baseline):
                    if baseline > 100:
                        stu_exams = stu_exams[stu_exams["exam_type"].isin(["SAT", "Digital SAT"])]
                    else:
                        stu_exams = stu_exams[stu_exams["exam_type"].isin(["ACT", "Digital ACT"])]
                after_exams = stu_exams[
                    (stu_exams["before_or_after_tutoring"] == "after") & stu_exams["score"].notna()
                ].sort_values("exam_date")
                if len(after_exams) == 0:
                    continue
                most_recent = after_exams.iloc[-1]["score"]
                avg_score = after_exams["score"].mean()
                recent_vs_baseline = most_recent - baseline
                # Check against target, not just baseline
                if baseline > 100:  # SAT
                    target = baseline + 150 if baseline < 1350 else 1500
                else:  # ACT
                    target = baseline + 2 if baseline < 29 else 31
                points_to_target = target - most_recent

                # Check if on pace toward target
                on_pace = False
                if len(after_exams) >= 2 and points_to_target > 0:
                    total_needed = target - baseline
                    expected = (total_needed / 4.0) * len(after_exams)
                    actual = most_recent - baseline
                    if total_needed > 0 and actual >= expected * 0.75:
                        on_pace = True

                if (recent_vs_baseline <= 0 or points_to_target > 0) and not on_pace:
                    if len(after_exams) >= 2:
                        first_after = after_exams.iloc[0]["score"]
                        trend = "📈 up" if most_recent > first_after else ("📉 down" if most_recent < first_after else "➡️ flat")
                    else:
                        trend = "—"
                    score_concerns.append({
                        "student": row.get("student", "Unknown"),
                        "student_id": row.get("student_id"),
                        "advisor": row.get("advisor", "Unknown"),
                        "tutor": row.get("tutor", "Unknown"),
                        "baseline": baseline,
                        "most_recent": most_recent,
                        "recent_change": recent_vs_baseline,
                        "target": target,
                        "points_to_target": points_to_target,
                        "avg_score": avg_score,
                        "num_exams": len(after_exams),
                        "trend": trend,
                    })
            score_concerns.sort(key=lambda x: x["student"])

        score_html = ""
        if len(score_concerns) > 0:
            items = ""
            for sc in score_concerns:
                items += (
                    f"<div style='background:white; border:1px solid #fecaca; border-radius:6px; padding:8px 12px; margin:6px 0;'>"
                    f"<p style='color:#1e293b; font-weight:600; font-size:0.85rem; margin:0;'>{student_link(sc['student'], sc.get('student_id'))}</p>"
                    f"<table style='width:100%; font-size:0.78rem; color:#64748b; margin-top:4px;'>"
                    f"<tr><td style='padding:1px 0;'>Advisor</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{sc['advisor']}</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Tutor</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{sc['tutor']}</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Scores</td><td style='padding:1px 0; text-align:right; color:#991b1b; font-weight:600;'>{sc['baseline']:.0f} → {sc['most_recent']:.0f} ({sc['recent_change']:+.0f})</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Target</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{sc['target']:.0f} ({sc['points_to_target']:+.0f} needed)</td></tr>"
                    f"<tr><td style='padding:1px 0;'>Exams / Trend</td><td style='padding:1px 0; text-align:right; color:#1e293b;'>{sc['num_exams']} exams {sc['trend']}</td></tr>"
                    f"</table></div>"
                )
            score_html = (
                    "<p style='color:#64748b; font-size:0.78rem; margin-bottom:10px; font-style:italic;'>"
                    "Students whose latest score has not improved over baseline or who are not on pace to meet their target. "
                    "SAT: &lt;1350 needs +150, 1350+ needs 1500. ACT: &lt;29 needs +2, 29+ needs 31. "
                    "Students making proportional progress are not flagged.</p>"
                ) + items

        # Render alerts horizontally
        alert_configs = [
            ("⚠️ No Baseline Score", no_baseline_html, len(no_baseline) if len(no_baseline) > 0 else 0),
            ("⚠️ Behind on Practice Tests", behind_html, len(behind_on_exams)),
            ("⚠️ Off Target / No Improvement", score_html, len(score_concerns)),
        ]
        alert_configs = [a for a in alert_configs if "Off Target" not in a[0]]
        active_alerts = [(label, html, cnt) for label, html, cnt in alert_configs if html]
        if active_alerts:
            cols = st.columns(len(active_alerts))
            for i, (label, html, cnt) in enumerate(active_alerts):
                with cols[i]:
                    with st.expander(f"{label} ({cnt})", expanded=False):
                        st.markdown(html, unsafe_allow_html=True)
            st.markdown("")
        sg = df_sg.copy()
        for col in ["won_at", "first_test_prep_session", "starting_test_taken", "last_test_taken"]:
            if col in sg.columns:
                sg[col] = pd.to_datetime(sg[col], errors="coerce")
        for col in ["package_hours", "completed_test_prep_hours", "starting_score", "latest_test_score"]:
            if col in sg.columns:
                sg[col] = pd.to_numeric(sg[col], errors="coerce")
        sg["score_change"] = sg["latest_test_score"] - sg["starting_score"]

        # Add Faculty Leader from team roster based on tutor name
        tutor_to_fl = df_roster[["tutor", "manager"]].drop_duplicates().rename(
            columns={"tutor": "_tutor_match", "manager": "faculty_leader"}
        )
        # Match on first tutor if multiple
        sg["_tutor_match"] = sg["tutor"].apply(
            lambda x: x.split(",")[1].strip() if pd.notna(x) and "," in x else (x.split(",")[0].strip() if pd.notna(x) else None)
        )
        sg = sg.merge(tutor_to_fl, on="_tutor_match", how="left")
        sg.drop(columns=["_tutor_match"], inplace=True)

        # Score improvement targets (SAT: 400-1600 range, ACT: 1-36 range)
        def calc_target_with_type(score, test_type):
            if pd.isna(score):
                return np.nan
            if test_type == "SAT":
                return score + 150 if score < 1350 else 1500
            else:
                return score + 2 if score < 29 else 31

        def calc_target(score):
            if pd.isna(score):
                return np.nan
            if score > 100:  # SAT
                return score + 150 if score < 1350 else 1500
            else:  # ACT
                return score + 2 if score < 29 else 31
        sg["test_type"] = sg["starting_score"].apply(
            lambda x: "SAT" if pd.notna(x) and x > 100 else ("ACT" if pd.notna(x) else None)
        )
        sg["target_score"] = sg["starting_score"].apply(calc_target)
        sg["points_to_target"] = sg["target_score"] - sg["latest_test_score"]
        sg["on_track"] = sg["latest_test_score"] >= sg["target_score"]

        # ── Missed Sessions (last 7 days) ────────────────────────────────
        try:
            _ms = df_sg_sessions.copy()
            _ms["starts_at"] = pd.to_datetime(_ms["starts_at"], errors="coerce")
            _now = pd.Timestamp.now()
            _ms = _ms[(_ms["starts_at"] <= _now) & (_ms["starts_at"] >= _now - pd.Timedelta(days=7))]
            if "attendance_taken" in _ms.columns:
                _ms = _ms[_ms["attendance_taken"]]
            _ms = _ms[_ms["attended"] == 0].copy()
            _ms["_sid"] = _ms["student_id"].astype(str).str.split(".").str[0]
            _ms = _ms[~_ms["_sid"].isin(hidden_sids_alert)]
            _ms = _ms.merge(df_sg[["student_id", "student", "advisor"]].drop_duplicates("student_id"), on="student_id", how="left")
            with st.expander(f"⚠️ Missed Sessions — Last 7 Days ({len(_ms)})", expanded=False):
                st.caption("Only sessions where attendance has been taken. Excludes students tagged Not Score Guarantee, Completed, or Refunded.")
                if len(_ms) > 0:
                    st.dataframe(
                        with_student_links(_ms)[["student", "advisor", "tutor", "starts_at"]]
                        .rename(columns={"student": "Student", "advisor": "Advisor", "tutor": "Tutor", "starts_at": "Session"})
                        .sort_values("Session", ascending=False),
                        hide_index=True, use_container_width=True, column_config={"Student": STUDENT_LINK_COL},
                    )
                else:
                    st.success("No missed sessions in the last 7 days.")
        except Exception as e:
            st.error(f"Could not compute missed sessions: {e}")

    # ── Apply test type overrides directly to sg ──────────────────────
    # ── Re-derive scores per student based on test_type ─────────────
    # Build set of overridden student IDs so we don't overwrite them
    overridden_sids = set()
    if not st.session_state.sg_notes.empty and "test_type_override" in st.session_state.sg_notes.columns:
        for _, nr in st.session_state.sg_notes.iterrows():
            ov = str(nr.get("test_type_override", "") or "")
            if ov in ["SAT", "ACT"]:
                overridden_sids.add(str(nr["student_id"]).split(".")[0])

    if not df_sg_exams.empty:
        for sg_idx in sg.index:
            sid = sg.at[sg_idx, "student_id"]
            # Skip students with manual overrides — already handled
            if str(sid).split(".")[0] in overridden_sids:
                continue
            tt = sg.at[sg_idx, "test_type"]
            if tt not in ["SAT", "ACT"]:
                continue
            stu_exams = df_sg_exams[df_sg_exams["student_id"] == sid].copy()
            if stu_exams.empty:
                continue
            stu_exams["exam_date"] = pd.to_datetime(stu_exams["exam_date"], errors="coerce")
            stu_exams["score"] = pd.to_numeric(stu_exams["score"], errors="coerce")
            if tt == "SAT":
                typed = stu_exams[stu_exams["exam_type"].isin(["SAT", "Digital SAT"])]
            else:
                typed = stu_exams[stu_exams["exam_type"].isin(["ACT", "Digital ACT"])]
            typed = typed.dropna(subset=["score"])
            before = typed[typed["before_or_after_tutoring"] == "before"].sort_values("exam_date", ascending=False)
            after = typed[typed["before_or_after_tutoring"] == "after"].sort_values("exam_date", ascending=False)
            if len(before) > 0:
                sg.at[sg_idx, "starting_score"] = float(before.iloc[0]["score"])
                sg.at[sg_idx, "starting_test_taken"] = before.iloc[0]["exam_date"]
            if len(after) > 0:
                sg.at[sg_idx, "latest_test_score"] = float(after.iloc[0]["score"])
                sg.at[sg_idx, "last_test_taken"] = after.iloc[0]["exam_date"]
            else:
                sg.at[sg_idx, "latest_test_score"] = np.nan
                sg.at[sg_idx, "last_test_taken"] = pd.NaT
            s = sg.at[sg_idx, "starting_score"]
            l = sg.at[sg_idx, "latest_test_score"]
            sg.at[sg_idx, "score_change"] = float(l - s) if pd.notna(l) and pd.notna(s) else np.nan
            sg.at[sg_idx, "target_score"] = float(calc_target_with_type(s, tt)) if pd.notna(s) else np.nan
            t = sg.at[sg_idx, "target_score"]
            sg.at[sg_idx, "points_to_target"] = float(t - l) if pd.notna(l) and pd.notna(t) else np.nan

    # Convert columns to object type so we can assign mixed types
    for col in ["on_track", "test_type", "starting_score", "latest_test_score",
                 "score_change", "target_score", "points_to_target",
                 "starting_test_taken", "last_test_taken"]:
        if col in sg.columns:
            sg[col] = sg[col].astype(object)

    if not st.session_state.sg_notes.empty and "test_type_override" in st.session_state.sg_notes.columns:
        for _, nr in st.session_state.sg_notes.iterrows():
            ov = str(nr.get("test_type_override", "") or "")
            if ov not in ["SAT", "ACT"]:
                continue
            ov_sid = str(nr["student_id"]).split(".")[0]
            # Find matching row in sg
            for sg_idx in sg.index:
                if str(sg.loc[sg_idx, "student_id"]).split(".")[0] == ov_sid:
                    # Re-derive scores from exam data for this test type
                    if not df_sg_exams.empty:
                        stu_exams = df_sg_exams[df_sg_exams["student_id"].astype(str).str.split(".").str[0] == ov_sid].copy()
                        stu_exams["exam_date"] = pd.to_datetime(stu_exams["exam_date"], errors="coerce")
                        stu_exams["score"] = pd.to_numeric(stu_exams["score"], errors="coerce")
                        if ov == "SAT":
                            typed = stu_exams[stu_exams["exam_type"].isin(["SAT", "Digital SAT"])]
                        else:
                            typed = stu_exams[stu_exams["exam_type"].isin(["ACT", "Digital ACT"])]
                        typed = typed.dropna(subset=["score"])
                        before = typed[typed["before_or_after_tutoring"] == "before"].sort_values("exam_date", ascending=False)
                        after = typed[typed["before_or_after_tutoring"] == "after"].sort_values("exam_date", ascending=False)
                        # Clear all scores first
                        sg.at[sg_idx, "starting_score"] = np.nan
                        sg.at[sg_idx, "starting_test_taken"] = pd.NaT
                        sg.at[sg_idx, "latest_test_score"] = np.nan
                        sg.at[sg_idx, "last_test_taken"] = pd.NaT
                        if len(before) > 0:
                            sg.at[sg_idx, "starting_score"] = float(before.iloc[0]["score"])
                            sg.at[sg_idx, "starting_test_taken"] = before.iloc[0]["exam_date"]
                        if len(after) > 0:
                            sg.at[sg_idx, "latest_test_score"] = float(after.iloc[0]["score"])
                            sg.at[sg_idx, "last_test_taken"] = after.iloc[0]["exam_date"]
                    sg.at[sg_idx, "test_type"] = ov
                    # Recalculate derived fields
                    s_score = sg.at[sg_idx, "starting_score"]
                    l_score = sg.at[sg_idx, "latest_test_score"]
                    sg.at[sg_idx, "score_change"] = float(l_score - s_score) if pd.notna(l_score) and pd.notna(s_score) else np.nan
                    sg.at[sg_idx, "target_score"] = float(calc_target_with_type(s_score, ov)) if pd.notna(s_score) else np.nan
                    t_score = sg.at[sg_idx, "target_score"]
                    sg.at[sg_idx, "points_to_target"] = float(t_score - l_score) if pd.notna(l_score) and pd.notna(t_score) else np.nan
                    if pd.notna(l_score) and pd.notna(t_score):
                        sg.at[sg_idx, "on_track"] = bool(l_score >= t_score)
                    else:
                        sg.at[sg_idx, "on_track"] = None
                    break

    # DEBUG: show what overrides were found
    # ── Build compliance checklist per student ─────────────────────────
    compliance_rows = []
    for _, row in sg.iterrows():
        sid = row["student_id"]
        checks = {}

        # Check for 2+ week gaps in tutoring sessions
        checks["session_gap"] = None
        checks["max_session_gap"] = None
        if not df_sg_sessions.empty and sid in df_sg_sessions["student_id"].values:
            stu_sess_gap = df_sg_sessions[df_sg_sessions["student_id"] == sid].copy()
            stu_sess_gap["starts_at"] = pd.to_datetime(stu_sess_gap["starts_at"], errors="coerce")
            stu_sess_gap = stu_sess_gap.dropna(subset=["starts_at"])
            stu_sess_gap = stu_sess_gap[stu_sess_gap["starts_at"] <= pd.Timestamp.now()].sort_values("starts_at")
            if len(stu_sess_gap) >= 2:
                gaps = stu_sess_gap["starts_at"].diff().dt.days.dropna()
                max_gap = int(gaps.max()) if len(gaps) > 0 else 0
                checks["max_session_gap"] = max_gap
                checks["session_gap"] = max_gap >= 14

        # 1. Package 20+ hours
        checks["1_pkg_20hrs"] = row["package_hours"] >= 20 if pd.notna(row["package_hours"]) else False

        # 2. Used 20+ hours of test prep tutoring
        checks["2_hours_used"] = (
            row["completed_test_prep_hours"] >= 20
            if pd.notna(row["completed_test_prep_hours"])
            else False
        )

        # 3. Pace 1-2 hrs/week — need session detail
        if not df_sg_sessions.empty and sid in df_sg_sessions["student_id"].values:
            stu_sess = df_sg_sessions[df_sg_sessions["student_id"] == sid].copy()
            stu_sess["starts_at"] = pd.to_datetime(stu_sess["starts_at"], errors="coerce")
            stu_sess = stu_sess.dropna(subset=["starts_at"]).sort_values("starts_at")
            if len(stu_sess) >= 2:
                first_s = stu_sess["starts_at"].min()
                last_s = stu_sess["starts_at"].max()
                weeks = max((last_s - first_s).days / 7.0, 1)
                total_hrs = stu_sess["session_hours"].sum()
                hrs_per_week = total_hrs / weeks
                checks["3_pace_ok"] = 0.5 <= hrs_per_week <= 3.0
                checks["3_pace_val"] = round(hrs_per_week, 2)
            else:
                checks["3_pace_ok"] = None
                checks["3_pace_val"] = None
        else:
            checks["3_pace_ok"] = None
            checks["3_pace_val"] = None

        # 4. Baseline score before first session
        has_baseline = pd.notna(row["starting_test_taken"]) and pd.notna(row["starting_score"])
        has_started = pd.notna(row["first_test_prep_session"])
        if has_baseline and not has_started:
            # Has baseline, hasn't started tutoring yet — requirement met
            checks["4_baseline"] = True
        elif has_baseline and has_started:
            # Has baseline and started — check if baseline was before first session
            checks["4_baseline"] = row["starting_test_taken"] <= row["first_test_prep_session"]
        elif not has_baseline and has_started:
            # Started tutoring without a baseline — fail
            checks["4_baseline"] = False
        else:
            # No baseline, no tutoring — not applicable
            checks["4_baseline"] = None

        # 5. No missed sessions (past sessions only)
        if not df_sg_sessions.empty and sid in df_sg_sessions["student_id"].values:
            stu_sess_all = df_sg_sessions[df_sg_sessions["student_id"] == sid].copy()
            stu_sess_all["starts_at"] = pd.to_datetime(stu_sess_all["starts_at"], errors="coerce")
            stu_sess = stu_sess_all[stu_sess_all["starts_at"] <= pd.Timestamp.now()]
            if "attendance_taken" in stu_sess.columns:
                stu_sess = stu_sess[stu_sess["attendance_taken"]]
            total_sessions = len(stu_sess)
            attended_sessions = int(stu_sess["attended"].sum())
            checks["5_attendance"] = attended_sessions == total_sessions
            checks["5_attended"] = attended_sessions
            checks["5_total"] = total_sessions
        else:
            checks["5_attendance"] = None
            checks["5_attended"] = None
            checks["5_total"] = None

        # 7. Minimum 4 practice tests (excluding baseline)
        required_tests = 4

        if not df_sg_exams.empty and sid in df_sg_exams["student_id"].values:
            stu_exams = df_sg_exams[df_sg_exams["student_id"] == sid].copy()
            stu_exams["exam_date"] = pd.to_datetime(stu_exams["exam_date"], errors="coerce")
            # Filter by test type
            _tt = str(sg.loc[sg["student_id"] == sid, "test_type"].iloc[0]) if sid in sg["student_id"].values else ""
            if _tt == "SAT":
                stu_exams = stu_exams[stu_exams["exam_type"].isin(["SAT", "Digital SAT"])]
            elif _tt == "ACT":
                stu_exams = stu_exams[stu_exams["exam_type"].isin(["ACT", "Digital ACT"])]
            after_exams = stu_exams[stu_exams["before_or_after_tutoring"] == "after"]
            # Exclude Official Exams from practice test count
            practice_exams = after_exams[after_exams["exam_code"] != "Official Exam"] if "exam_code" in after_exams.columns else after_exams
            checks["7_practice_tests"] = len(practice_exams) >= required_tests
            checks["7_taken"] = len(practice_exams)
            checks["7_required"] = required_tests

            # 8. At least 1 week gap between practice tests
            if len(after_exams) >= 2:
                exam_dates = after_exams["exam_date"].dropna().sort_values().reset_index(drop=True)
                gaps = exam_dates.diff().dt.days.dropna()
                checks["8_week_gaps"] = bool((gaps >= 7).all()) if len(gaps) > 0 else None
                checks["8_min_gap"] = int(gaps.min()) if len(gaps) > 0 else None
            elif len(practice_exams) < 2:
                checks["8_week_gaps"] = None
                checks["8_min_gap"] = None
        else:
            checks["7_practice_tests"] = None
            checks["7_taken"] = 0
            checks["7_required"] = required_tests
            checks["8_week_gaps"] = None
            checks["8_min_gap"] = None

        # 9. Official exam within 14 days of last session
        #    Only counts "Official Exam" in exam_code, taken after all tutoring hours complete
        checks["9_final_14days"] = None
        checks["9_days_after"] = None
        if not df_sg_exams.empty and sid in df_sg_exams["student_id"].values:
            stu_exams_all = df_sg_exams[df_sg_exams["student_id"] == sid].copy()
            stu_exams_all["exam_date"] = pd.to_datetime(stu_exams_all["exam_date"], errors="coerce")
            official_after = stu_exams_all[
                (stu_exams_all["exam_code"] == "Official Exam")
                & (stu_exams_all["before_or_after_tutoring"] == "after")
            ]
            if len(official_after) > 0 and not df_sg_sessions.empty and sid in df_sg_sessions["student_id"].values:
                stu_sess_9 = df_sg_sessions[df_sg_sessions["student_id"] == sid].copy()
                stu_sess_9["starts_at"] = pd.to_datetime(stu_sess_9["starts_at"], errors="coerce")
                last_session = stu_sess_9["starts_at"].max()
                official_date = official_after["exam_date"].max()
                if pd.notna(official_date) and pd.notna(last_session):
                    days_after = (official_date - last_session).days
                    checks["9_final_14days"] = 0 <= days_after <= 14
                    checks["9_days_after"] = int(days_after)

        # Score target tracking
        checks["target_score"] = row.get("target_score")
        checks["points_to_target"] = row.get("points_to_target")
        checks["on_track"] = row.get("on_track")

        checks["student_id"] = sid
        checks["student"] = row.get("student", "")
        checks["tutor"] = row.get("tutor", "")
        checks["advisor"] = row.get("advisor", "")
        checks["faculty_leader"] = row.get("faculty_leader", "")
        checks["test_type_override"] = row.get("test_type_override", "")
        checks["package_hours"] = row.get("package_hours")
        checks["completed_hours"] = row.get("completed_test_prep_hours")
        checks["starting_score"] = row.get("starting_score")
        checks["latest_score"] = row.get("latest_test_score")
        checks["score_change"] = row.get("score_change")
        checks["won_at"] = row.get("won_at")
        checks["first_session"] = row.get("first_test_prep_session")
        compliance_rows.append(checks)

    comp_df = pd.DataFrame(compliance_rows)

    with tab2:
        # ── Compliance summary metrics ────────────────────────────────────
        def pct_pass(col):
            valid = comp_df[col].dropna()
            if len(valid) == 0:
                return "—"
            return f"{(valid.sum() / len(valid) * 100):.0f}%"

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Total Packages", len(comp_df))
        c2.metric("Pkg ≥ 20hrs", pct_pass("1_pkg_20hrs"))
        c3.metric("Hours Completed", pct_pass("2_hours_used"))
        c4.metric("Baseline Before Start", pct_pass("4_baseline"))

        c5, c6, c7, c8 = st.columns(4)
        c5.metric("Pace 1-2 hrs/wk", pct_pass("3_pace_ok"))
        c6.metric("100% Attendance", pct_pass("5_attendance"))
        c7.metric("Enough Practice Tests", pct_pass("7_practice_tests"))
        c8.metric("1-Week Test Gaps", pct_pass("8_week_gaps"))

        st.markdown("")

        # ── Compliance matrix ─────────────────────────────────────────────
        st.markdown(
            "<p class='section-label'>Compliance</p>"
            "<p class='section-title'>Score Guarantee Requirements Checklist</p>",
            unsafe_allow_html=True,
        )

        with st.expander("📖 What does each column check?", expanded=False):
            st.markdown("""
    | Column | Requirement |
    |--------|------------|
    | **Pkg ≥20hr** | Package size must be at least 20 hours |
    | **Hrs Used** | Student must complete at least 20 hours of test prep tutoring |
    | **Pace** | Tutoring hours should be completed at a pace of roughly 1–2 hours per week (shown as hrs/wk) |
    | **Baseline** | Student must have a baseline score recorded before their first tutoring session |
    | **Attend** | Student must attend all scheduled sessions — no cancellations or no-shows (shown as attended/total) |
    | **Tests** | Student must take a minimum of 4 practice tests during their program (excluding baseline) |
    | **Gaps ≥7d** | There must be at least 1 week (7 days) between each practice test (shows minimum gap) |
    | **Final ≤14d** | Student must take the official exam within 14 days of their last tutoring session |
    | **Score** | Starting score → latest score (with change). Not a pass/fail check — shown for reference |
    | **Test** | SAT or ACT, auto-detected from baseline score. Can be overridden in Edit Tags |
    | **Target** | SAT: below 1350 baseline needs +150 points; 1350+ needs to reach 1500. ACT: below 29 needs +2; 29+ needs 31 |
    | **To Target** | Whether the student's latest score meets or exceeds the target (✅ ahead / ❌ points needed) |
    | **Sess Gap** | Flags if there is a gap of 2+ weeks (14 days) between any consecutive tutoring sessions |
    | **Tag** | Custom color tag for tracking purposes |
    | **Notes** | Custom notes — persists across sessions |
    """)

        # Filters
        fc1, fc2, fc3, fc4 = st.columns(4)
        with fc1:
            sg_students = sorted(comp_df["student"].dropna().unique())
            sel_students = st.multiselect("Filter by Student", sg_students, key="sg_filter_student")
        with fc2:
            sg_tutors = sorted(comp_df["tutor"].dropna().unique())
            sel_tutors = st.multiselect("Filter by Tutor", sg_tutors, key="sg_filter_tutor")
        with fc3:
            sg_advisors = sorted(comp_df["advisor"].dropna().unique())
            sel_advisors = st.multiselect("Filter by Advisor", sg_advisors, key="sg_filter_advisor")
        with fc4:
            sg_fls = sorted(comp_df["faculty_leader"].dropna().unique())
            sel_fls = st.multiselect("Filter by Faculty Leader", sg_fls, key="sg_filter_fl")

        filtered_comp = comp_df.copy()

        # Blank field filters
        bf1, bf2 = st.columns(2)
        with bf1:
            show_blank_fl = st.checkbox("Show only blank Faculty Leader", key="sg_blank_fl")
        with bf2:
            show_blank_tutor = st.checkbox("Show only blank Tutor", key="sg_blank_tutor")
        if show_blank_fl:
            filtered_comp = filtered_comp[filtered_comp["faculty_leader"].isna() | (filtered_comp["faculty_leader"] == "") | (filtered_comp["faculty_leader"] == "—")]
        if show_blank_tutor:
            filtered_comp = filtered_comp[filtered_comp["tutor"].isna() | (filtered_comp["tutor"] == "") | (filtered_comp["tutor"].str.strip() == "")]

        if sel_students:
            filtered_comp = filtered_comp[filtered_comp["student"].isin(sel_students)]
        if sel_tutors:
            filtered_comp = filtered_comp[filtered_comp["tutor"].isin(sel_tutors)]
        if sel_advisors:
            filtered_comp = filtered_comp[filtered_comp["advisor"].isin(sel_advisors)]
        if sel_fls:
            filtered_comp = filtered_comp[filtered_comp["faculty_leader"].isin(sel_fls)]
        filtered_comp = filtered_comp.sort_values("student")

        def status_icon(val):
            if val is True:
                return "✅"
            elif val is False:
                return "❌"
            return "—"

        # Merge notes into comp data
        notes_merged = st.session_state.sg_notes.copy() if not st.session_state.sg_notes.empty else pd.DataFrame(columns=["student_id", "note", "color"])
        if "color" not in notes_merged.columns:
            notes_merged["color"] = ""
        if "test_type_override" not in notes_merged.columns:
            notes_merged["test_type_override"] = ""
        merge_cols = ["student_id", "note", "color", "test_type_override"]
        # Ensure student_id types match for merge
        notes_merged["student_id"] = pd.to_numeric(notes_merged["student_id"], errors="coerce")
        filtered_comp["student_id"] = pd.to_numeric(filtered_comp["student_id"], errors="coerce")
        filtered_comp = filtered_comp.merge(notes_merged[merge_cols], on="student_id", how="left")
        filtered_comp["note"] = filtered_comp["note"].fillna("")
        filtered_comp["color"] = filtered_comp["color"].fillna("")
        if "test_type_override" not in filtered_comp.columns:
            filtered_comp["test_type_override"] = ""
        filtered_comp["test_type_override"] = filtered_comp["test_type_override"].fillna("")

        # Hide students tagged as "Not Score Guarantee" or "Completed"
        legend = st.session_state.sg_legend
        hide_tags = set()
        for emoji, label in legend.items():
            if str(label).strip().lower() in ["not score guarantee", "completed", "refunded"]:
                hide_tags.add(emoji)

        show_hidden = st.checkbox("Show hidden students (Not Score Guarantee / Completed / Refunded)", value=False, key="sg_show_hidden")
        if not show_hidden and hide_tags:
            filtered_comp = filtered_comp[~filtered_comp["color"].isin(hide_tags)]

        # Color tag filter
        active_tags = [c for c in filtered_comp["color"].unique() if c and str(c).strip()]
        if active_tags:
            legend = st.session_state.sg_legend
            tag_display = {t: f"{t} {legend[t]}" if legend.get(t) else t for t in sorted(active_tags)}
            tag_options = list(tag_display.values())
            tag_reverse = {v: k for k, v in tag_display.items()}
            tag_selection = st.multiselect("Filter by Tag", tag_options, key="sg_filter_tag")
            if tag_selection:
                selected_raw_tags = [tag_reverse[s] for s in tag_selection]
                filtered_comp = filtered_comp[filtered_comp["color"].isin(selected_raw_tags)]

        filtered_comp = filtered_comp.reset_index(drop=True)

        matrix = filtered_comp[["student", "tutor", "advisor", "faculty_leader"]].copy()
        matrix = matrix.rename(columns={"faculty_leader": "Faculty Leader"})
        matrix["Pkg ≥20hr"] = filtered_comp.apply(
            lambda r: f"{status_icon(r['1_pkg_20hrs'])} {r['package_hours']:.0f}hr" if pd.notna(r.get("package_hours")) else "—", axis=1
        )
        matrix["Hrs Used"] = filtered_comp.apply(
            lambda r: f"{status_icon(r['2_hours_used'])} {r['completed_hours']:.1f}/20" if pd.notna(r.get("completed_hours")) else "—", axis=1
        )
        matrix["Pace"] = filtered_comp.apply(
            lambda r: f"{status_icon(r['3_pace_ok'])} ({r['3_pace_val']:.1f}/wk)" if pd.notna(r.get("3_pace_val")) else status_icon(r["3_pace_ok"]), axis=1
        )
        matrix["Baseline"] = filtered_comp.apply(
            lambda r: f"{status_icon(r['4_baseline'])} {r['starting_score']:.0f}" if pd.notna(r.get("starting_score")) else f"{status_icon(r['4_baseline'])}", axis=1
        )
        matrix["Attend"] = filtered_comp.apply(
            lambda r: f"{status_icon(r['5_attendance'])} ({int(r['5_attended'])}/{int(r['5_total'])})" if pd.notna(r.get("5_attended")) else "—", axis=1
        )
        matrix["Tests"] = filtered_comp.apply(
            lambda r: f"{status_icon(r['7_practice_tests'])} ({int(r['7_taken'])}/{int(r['7_required'])})" if pd.notna(r.get("7_taken")) else "—", axis=1
        )
        matrix["Gaps ≥7d"] = filtered_comp.apply(
            lambda r: f"{status_icon(r['8_week_gaps'])} (min {int(r['8_min_gap'])}d)" if pd.notna(r.get("8_min_gap")) else status_icon(r["8_week_gaps"]), axis=1
        )
        matrix["Final ≤14d"] = filtered_comp.apply(
            lambda r: f"{status_icon(r['9_final_14days'])} ({int(r['9_days_after'])}d)" if pd.notna(r.get("9_days_after")) else "—", axis=1
        )
        matrix["Score"] = filtered_comp.apply(
            lambda r: f"{r['starting_score']:.0f}→{r['latest_score']:.0f} ({r['score_change']:+.0f})"
            if pd.notna(r.get("starting_score")) and pd.notna(r.get("latest_score")) else "—", axis=1
        )
        matrix["Test"] = filtered_comp.apply(
            lambda r: "SAT" if pd.notna(r.get("starting_score")) and r["starting_score"] > 100 else ("ACT" if pd.notna(r.get("starting_score")) else "—"), axis=1
        )
        matrix["Target"] = filtered_comp.apply(
            lambda r: f"{r['target_score']:.0f}" if pd.notna(r.get("target_score")) else "—", axis=1
        )
        matrix["To Target"] = filtered_comp.apply(
            lambda r: (
                f"✅ +{abs(r['points_to_target']):.0f} ahead" if pd.notna(r.get("on_track")) and bool(r["on_track"])
                else f"❌ {r['points_to_target']:.0f} needed" if pd.notna(r.get("points_to_target"))
                else "—"
            ), axis=1
        )
        matrix = matrix.rename(columns={"student": "Student", "tutor": "Tutor", "advisor": "Advisor"})

        # Color tag and notes — always last
        color_options = ["", "🔴", "🟠", "🟡", "🟢", "🔵", "🟣", "⚫", "🟤"]
        matrix["Sess Gap"] = filtered_comp.apply(
            lambda r: f"⚠️ {int(r['max_session_gap'])}d" if pd.notna(r.get("session_gap")) and bool(r.get("session_gap")) else (
                f"✅ {int(r['max_session_gap'])}d" if pd.notna(r.get("max_session_gap")) else "—"
            ), axis=1
        )
        matrix["First Purchase"] = pd.to_datetime(filtered_comp["won_at"], errors="coerce").dt.strftime("%Y-%m-%d").fillna("—")
        matrix["First Test Prep Session"] = pd.to_datetime(filtered_comp["first_session"], errors="coerce").dt.strftime("%Y-%m-%d").fillna("—")
        matrix["Tag"] = filtered_comp["color"]
        matrix["Notes"] = filtered_comp["note"]

        # Editable notes in table
        disabled_cols = [c for c in matrix.columns if c not in ["Notes", "Tag"]]
        # Reorder: Tag first, Notes last
        col_order = ["Tag"] + [c for c in matrix.columns if c not in ["Tag", "Notes"]] + ["Notes"]
        matrix = matrix[col_order]

        col_config = {
            "Student": st.column_config.TextColumn("Student", width=140),
            "Tutor": st.column_config.TextColumn("Tutor", width=140),
            "Advisor": st.column_config.TextColumn("Advisor", width=130),
            "Pkg ≥20hr": st.column_config.TextColumn("Pkg ≥20hr", width=90),
            "Hrs Used": st.column_config.TextColumn("Hrs Used", width=100),
            "Pace": st.column_config.TextColumn("Pace", width=110),
            "Baseline": st.column_config.TextColumn("Baseline", width=85),
            "Attend": st.column_config.TextColumn("Attend", width=90),
            "Tests": st.column_config.TextColumn("Tests", width=75),
            "Gaps ≥7d": st.column_config.TextColumn("Gaps ≥7d", width=90),
            "Final ≤14d": st.column_config.TextColumn("Final ≤14d", width=70),
            "Score": st.column_config.TextColumn("Score", width=130),
            "Test": st.column_config.TextColumn("Test", width=50),
            "Target": st.column_config.TextColumn("Target", width=60),
            "To Target": st.column_config.TextColumn("To Target", width=130),
            "Tag": st.column_config.SelectboxColumn(
                    "Tag",
                    options=["", "🔴", "🟠", "🟡", "🟢", "🔵", "🟣"],
                    width=60,
                ),
                "Notes": st.column_config.TextColumn("Notes", width="large"),
        }
        # Color map for row shading
        color_bg_map = {
            "🔴": "rgba(239,68,68,0.12)",
            "🟠": "rgba(249,115,22,0.12)",
            "🟡": "rgba(234,179,8,0.12)",
            "🟢": "rgba(34,197,94,0.12)",
            "🔵": "rgba(59,130,246,0.12)",
            "🟣": "rgba(168,85,247,0.12)",
                "⚫": "rgba(0,0,0,0.08)",
                "🟤": "rgba(180,83,9,0.12)",
        }

        def shade_rows(row):
            tag = row.get("Tag", "")
            bg = color_bg_map.get(str(tag).strip(), "")
            if bg:
                return [f"background-color: {bg}"] * len(row)
            return [""] * len(row)

        _matrix_disp = matrix.copy()
        _matrix_disp["Student"] = with_student_links(filtered_comp[["student_id", "student"]])["student"].values
        styled = _matrix_disp.style.apply(shade_rows, axis=1)
        st.dataframe(
            styled,
            hide_index=True,
            use_container_width=True,
            height=min(700, len(matrix) * 38 + 60),
            column_config={
                "Tag": st.column_config.TextColumn("Tag", width=50),
                "Student": st.column_config.LinkColumn("Student", width=140, display_text=r"#(.*)$"),
                "Tutor": st.column_config.TextColumn("Tutor", width=150),
                "Advisor": st.column_config.TextColumn("Advisor", width=130),
                "Faculty Leader": st.column_config.TextColumn("Faculty Leader", width=140),
                "Pkg ≥20hr": st.column_config.TextColumn("Pkg ≥20hr", width=95),
                "Hrs Used": st.column_config.TextColumn("Hrs Used", width=105),
                "Pace": st.column_config.TextColumn("Pace", width=120),
                "Baseline": st.column_config.TextColumn("Baseline", width=90),
                "Attend": st.column_config.TextColumn("Attend", width=95),
                "Tests": st.column_config.TextColumn("Tests", width=80),
                "Gaps ≥7d": st.column_config.TextColumn("Gaps ≥7d", width=95),
                "Final ≤14d": st.column_config.TextColumn("Final ≤14d", width=75),
                "Score": st.column_config.TextColumn("Score", width=140),
                "Test": st.column_config.TextColumn("Test", width=55),
                "Target": st.column_config.TextColumn("Target", width=65),
                "To Target": st.column_config.TextColumn("To Target", width=140),
                "Notes": st.column_config.TextColumn("Notes", width="large"),
            },
        )

        # Download options
        dl1, dl2 = st.columns(2)
        with dl1:
            csv_data = matrix.to_csv(index=False).encode("utf-8")
            st.download_button(
                "📥 Download as CSV",
                data=csv_data,
                file_name=f"score_guarantee_checklist_{date.today().isoformat()}.csv",
                mime="text/csv",
                key="sg_csv_download",
            )
        with dl2:
            # Build a clean Excel export
            import io as _io
            excel_buffer = _io.BytesIO()
            with pd.ExcelWriter(excel_buffer, engine="openpyxl") as writer:
                matrix.to_excel(writer, index=False, sheet_name="Checklist")
                # Auto-size columns
                ws = writer.sheets["Checklist"]
                for col_idx, col_name in enumerate(matrix.columns, 1):
                    max_len = max(
                        len(str(col_name)),
                        matrix[col_name].astype(str).str.len().max() if len(matrix) > 0 else 0
                    )
                    ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = min(max_len + 3, 40)
            excel_buffer.seek(0)
            st.download_button(
                "📥 Download as Excel",
                data=excel_buffer,
                file_name=f"score_guarantee_checklist_{date.today().isoformat()}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key="sg_xlsx_download",
            )

        # Editable tag and notes in expander
        with st.expander("✏️ Edit Tags, Test Type & Notes", expanded=False):
            legend = st.session_state.sg_legend
            tag_emojis = ["🔴", "🟠", "🟡", "🟢", "🔵", "🟣", "⚫", "🟤"]
            tag_to_labeled = {"": "— None —"}
            for e in tag_emojis:
                tag_to_labeled[e] = f"{e} {legend[e]}" if legend.get(e) else e
            labeled_to_tag = {v: k for k, v in tag_to_labeled.items()}
            labeled_options = list(tag_to_labeled.values())

            eq_students = sorted(sg["student"].dropna().unique())
            default_idx = 0
            if "sg_active_student" in st.session_state and st.session_state["sg_active_student"] in eq_students:
                default_idx = eq_students.index(st.session_state["sg_active_student"])
            eq_selected = st.selectbox("Select student:", eq_students, index=default_idx, key="eq_student_select")

            if eq_selected:
                eq_row = sg[sg["student"] == eq_selected].iloc[0]
                eq_sid = eq_row["student_id"]
                sid_str = str(eq_sid).split(".")[0]

                # Load existing values
                eq_existing_note = ""
                eq_existing_color = ""
                eq_existing_test = ""
                eq_updated = ""
                eq_notes_df = st.session_state.sg_notes
                if not eq_notes_df.empty:
                    mask = eq_notes_df["student_id"].astype(str).str.split(".").str[0] == sid_str
                    if mask.any():
                        row_data = eq_notes_df.loc[mask].iloc[0]
                        eq_existing_note = str(row_data.get("note", ""))
                        if eq_existing_note == "nan":
                            eq_existing_note = ""
                        eq_existing_color = str(row_data.get("color", ""))
                        if eq_existing_color == "nan":
                            eq_existing_color = ""
                        eq_existing_test = str(row_data.get("test_type_override", ""))
                        if eq_existing_test == "nan":
                            eq_existing_test = ""
                        eq_updated = str(row_data.get("updated_at", ""))
                        if eq_updated == "nan":
                            eq_updated = ""

                # Show current student info
                st.markdown(f"**Tutor:** {eq_row.get('tutor', '—')} | **Advisor:** {eq_row.get('advisor', '—')} | **FL:** {eq_row.get('faculty_leader', '—')}")
                if eq_updated:
                    st.markdown(f"<p style='color:#94a3b8; font-size:0.75rem;'>Last updated: {eq_updated}</p>", unsafe_allow_html=True)

                ec1, ec2 = st.columns(2)
                with ec1:
                    current_tag_label = tag_to_labeled.get(eq_existing_color, "— None —")
                    tag_idx = labeled_options.index(current_tag_label) if current_tag_label in labeled_options else 0
                    eq_tag = st.selectbox("Tag:", labeled_options, index=tag_idx, key=f"eq_tag_{sid_str}")
                with ec2:
                    test_options = ["Auto", "SAT", "ACT"]
                    current_test = eq_existing_test if eq_existing_test in ["SAT", "ACT"] else "Auto"
                    eq_test = st.selectbox("Test Type:", test_options, index=test_options.index(current_test), key=f"eq_test_{sid_str}")

                eq_note = st.text_area("Notes:", value=eq_existing_note, height=150, key=f"eq_note_{eq_sid}")

                if st.button("💾 Save Changes", key=f"eq_save_{eq_sid}", use_container_width=True):
                    now_str = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M")
                    save_color = labeled_to_tag.get(eq_tag, "")
                    save_test = "" if eq_test == "Auto" else eq_test

                    save_notes = st.session_state.sg_notes.copy()
                    for col in ["note", "color", "updated_at"]:
                        if col in save_notes.columns:
                            save_notes[col] = save_notes[col].astype(str).replace("nan", "")
                    if "test_type_override" not in save_notes.columns:
                        save_notes["test_type_override"] = ""
                    save_notes["test_type_override"] = save_notes["test_type_override"].astype(str).replace("nan", "")
                    save_notes["student_id"] = save_notes["student_id"].astype(str)

                    m = save_notes["student_id"].str.split(".").str[0] == sid_str
                    if m.any():
                        save_notes.loc[m, "note"] = eq_note
                        save_notes.loc[m, "color"] = save_color
                        save_notes.loc[m, "test_type_override"] = save_test
                        save_notes.loc[m, "updated_at"] = now_str
                    else:
                        new_r = pd.DataFrame([{"student_id": sid_str, "note": eq_note, "color": save_color, "test_type_override": save_test, "updated_at": now_str}])
                        save_notes = pd.concat([save_notes, new_r], ignore_index=True)

                    if save_sg_notes(save_notes):
                        st.session_state.sg_notes = save_notes
                        st.rerun()

            # Set edited_matrix to None so the old change detection doesn't run
            edited_matrix = None

                # ── Color Legend ───────────────────────────────────────────────────
        legend = st.session_state.sg_legend
        with st.expander("🎨 Color Legend — click to edit", expanded=False):
            st.markdown("<p style='color:#64748b; font-size:0.82rem;'>Define what each color tag means:</p>", unsafe_allow_html=True)
            st.markdown("<p style='color:#94a3b8; font-size:0.75rem; font-style:italic;'>💡 Students tagged with labels named exactly \"Not Score Guarantee\", \"Completed\", or \"Refunded\" will be automatically hidden from all tables and alerts. Use the checkbox above the table to show them again.</p>", unsafe_allow_html=True)
            legend_colors = ["🔴", "🟠", "🟡", "🟢", "🔵", "🟣", "⚫", "🟤"]
            new_legend = {}
            lc1, lc2 = st.columns(2)
            for idx, color in enumerate(legend_colors):
                col = lc1 if idx < 4 else lc2
                with col:
                    label = st.text_input(
                        f"{color}",
                        value=legend.get(color, ""),
                        key=f"legend_{color}",
                        placeholder="Enter label...",
                    )
                    new_legend[color] = label

            if st.button("💾 Save Legend", key="save_legend"):
                if save_sg_legend(new_legend):
                    st.session_state.sg_legend = new_legend
                    st.rerun()

        # Show active legend inline
        active_legend = {k: v for k, v in st.session_state.sg_legend.items() if v}
        if active_legend:
            legend_str = " &nbsp;&nbsp;|&nbsp;&nbsp; ".join(
                [f"{k} {v}" for k, v in active_legend.items()]
            )
            st.markdown(
                f"<p style='font-size:0.78rem; color:#64748b; margin-bottom:8px;'>{legend_str}</p>",
                unsafe_allow_html=True,
            )

        # Detect and save note/tag changes from expander
        if edited_matrix is not None and False:  # disabled — handled in expander
            changed = False
            notes_df = st.session_state.sg_notes.copy()
            if "color" not in notes_df.columns:
                notes_df["color"] = ""
            # Ensure all columns are string type to avoid dtype errors
            for col in ["note", "color", "updated_at"]:
                if col in notes_df.columns:
                    notes_df[col] = notes_df[col].astype(str).replace("nan", "")
            notes_df["student_id"] = notes_df["student_id"].astype(str)

            if "test_type_override" not in notes_df.columns:
                notes_df["test_type_override"] = ""
            for col in ["test_type_override"]:
                if col in notes_df.columns:
                    notes_df[col] = notes_df[col].astype(str).replace("nan", "")

            for i in range(len(edited_matrix)):
                new_note = str(edited_matrix.iloc[i].get("Notes", "") or "")
                new_color_raw = str(edited_matrix.iloc[i].get("Tag", "") or "")
                new_color = new_color_raw.split(" ")[0].strip() if new_color_raw else ""
                new_test_type = str(edited_matrix.iloc[i].get("Test Type", "") or "")
                if new_test_type == "Auto":
                    new_test_type = ""
                old_note = str(filtered_comp.iloc[i].get("note", "") or "")
                old_color = str(filtered_comp.iloc[i].get("color", "") or "")
                old_test_type = str(filtered_comp.iloc[i].get("test_type_override", "") or "")

                if new_note != old_note or new_color != old_color or new_test_type != old_test_type:
                    sid = str(student_ids_ordered[i])
                    now_str = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M")
                    mask = notes_df["student_id"] == sid
                    if mask.any():
                        notes_df.loc[mask, "note"] = new_note
                        notes_df.loc[mask, "color"] = new_color
                        notes_df.loc[mask, "test_type_override"] = new_test_type
                        notes_df.loc[mask, "updated_at"] = now_str
                    else:
                        new_row = pd.DataFrame([{"student_id": sid, "note": new_note, "color": new_color, "test_type_override": new_test_type, "updated_at": now_str}])
                        notes_df = pd.concat([notes_df, new_row], ignore_index=True)
                    changed = True
            if changed:
                if save_sg_notes(notes_df):
                    st.session_state.sg_notes = notes_df
                    st.rerun()

        st.markdown("<div id='student-detail-anchor'></div>", unsafe_allow_html=True)
        # ── Student Detail Drilldown ──────────────────────────────────────
        st.markdown("")
        st.markdown(
            "<p class='section-label'>Drilldown</p>"
            "<p class='section-title'>Student Detail</p>",
            unsafe_allow_html=True,
        )

        student_names = sorted(sg["student"].dropna().unique())
        detail_default_idx = 0
        if "sg_active_student" in st.session_state and st.session_state["sg_active_student"] in student_names:
            detail_default_idx = student_names.index(st.session_state["sg_active_student"])
        selected_student = st.selectbox("Select a student:", student_names, index=detail_default_idx, key="sg_student_select")

        if selected_student:
            stu_row = sg[sg["student"] == selected_student].iloc[0]
            sid = stu_row["student_id"]

            # Package info
            st.markdown("---")
            st.markdown(f"### {selected_student}")
            p1, p2, p3, p4 = st.columns(4)
            p1.metric("Tutor", stu_row.get("tutor", "—") or "—")
            p2.metric("Advisor", stu_row.get("advisor", "—") or "—")
            st.markdown(f"**Faculty Leader:** {stu_row.get('faculty_leader', '—') or '—'}")
            p3.metric("Package Hours", f"{stu_row['package_hours']:.0f}" if pd.notna(stu_row.get("package_hours")) else "—")
            p4.metric("Won Date", stu_row["won_at"].strftime("%Y-%m-%d") if pd.notna(stu_row.get("won_at")) else "—")

            p5, p6, p7, p8 = st.columns(4)
            p5.metric("Completed Hours", f"{stu_row['completed_test_prep_hours']:.1f}" if pd.notna(stu_row.get("completed_test_prep_hours")) else "—")
            p6.metric("Starting Score", f"{stu_row['starting_score']:.0f}" if pd.notna(stu_row.get("starting_score")) else "—")
            p7.metric("Latest Score", f"{stu_row['latest_test_score']:.0f}" if pd.notna(stu_row.get("latest_test_score")) else "—")
            score_ch = stu_row.get("score_change")
            p8.metric("Score Change", f"{score_ch:+.0f}" if pd.notna(score_ch) else "—")

            # Target score info
            test_type = stu_row.get("test_type", "—")
            target_score = stu_row.get("target_score")
            points_to = stu_row.get("points_to_target")
            if pd.notna(target_score):
                t1, t2, t3 = st.columns(3)
                t1.metric("Test Type", test_type or "—")
                t2.metric("Target Score", f"{target_score:.0f}")
                if pd.notna(points_to):
                    if points_to <= 0:
                        t3.metric("Status", f"✅ Target reached (+{abs(points_to):.0f} ahead)")
                    else:
                        t3.metric("Status", f"❌ {points_to:.0f} points needed")

            # Compliance summary for this student
            stu_comp = comp_df[comp_df["student_id"] == sid]
            if len(stu_comp) > 0:
                sc = stu_comp.iloc[0]
                st.markdown("")
                st.markdown("**Compliance Status:**")

                def check_line(label, passed, detail=""):
                    icon = "✅" if pd.notna(passed) and bool(passed) else ("❌" if pd.notna(passed) and not bool(passed) else "⚪")
                    return f"{icon} **{label}** {detail}"

                lines = []
                lines.append(check_line("Package ≥ 20 hours", sc.get("1_pkg_20hrs"),
                    f"— {sc.get('package_hours', 0):.0f} hours" if pd.notna(sc.get("package_hours")) else ""))
                lines.append(check_line("Used 20+ hours of test prep tutoring", sc.get("2_hours_used"),
                    f"— {sc.get('completed_hours', 0):.1f} / 20 hrs" if pd.notna(sc.get("completed_hours")) else ""))
                lines.append(check_line("Pace 1-2 hrs/week", sc.get("3_pace_ok"),
                    f"— {sc.get('3_pace_val', 0):.1f} hrs/wk" if pd.notna(sc.get("3_pace_val")) else ""))
                lines.append(check_line("Baseline score before first session", sc.get("4_baseline")))
                lines.append(check_line("100% session attendance", sc.get("5_attendance"),
                    f"— {int(sc.get('5_attended', 0))}/{int(sc.get('5_total', 0))} attended" if pd.notna(sc.get("5_attended")) else ""))
                lines.append("⚪ **Homework completion** — not yet tracked")
                lines.append(check_line("Minimum 4 practice tests", sc.get("7_practice_tests"),
                    f"— {int(sc.get('7_taken', 0))}/{int(sc.get('7_required', 0))} taken" if pd.notna(sc.get("7_taken")) else ""))
                lines.append(check_line("≥ 1 week between practice tests", sc.get("8_week_gaps"),
                    f"— min gap {int(sc.get('8_min_gap'))} days" if pd.notna(sc.get("8_min_gap")) else ""))
                lines.append(check_line("Official exam within 14 days of last session", sc.get("9_final_14days"),
                    f"— {int(sc.get('9_days_after'))} days after last session" if pd.notna(sc.get("9_days_after")) else "— no official exam taken yet"))

                for line in lines:
                    st.markdown(line)

            # Sessions table
            st.markdown("")
            st.markdown("**Sessions:**")
            if not df_sg_sessions.empty and sid in df_sg_sessions["student_id"].values:
                stu_sess = df_sg_sessions[df_sg_sessions["student_id"] == sid].copy()
                stu_sess["starts_at"] = pd.to_datetime(stu_sess["starts_at"], errors="coerce")
                stu_sess = stu_sess.sort_values("starts_at")
                sess_cols = ["starts_at", "session_hours", "attended", "tutor"]
                if "subjects_covered" in stu_sess.columns:
                    sess_cols.append("subjects_covered")
                if "session_notes" in stu_sess.columns:
                    sess_cols.append("session_notes")
                sess_display = stu_sess[sess_cols].copy()
                sess_display["starts_at"] = sess_display["starts_at"].dt.strftime("%Y-%m-%d %I:%M %p")
                now_str = pd.Timestamp.now().strftime("%Y-%m-%d %I:%M %p")
                def format_attended(row):
                    try:
                        sess_time = pd.to_datetime(row["starts_at"])
                        if sess_time > pd.Timestamp.now():
                            return "⏳"
                    except:
                        pass
                    return "✅" if row["attended"] == 1 else "❌"
                sess_display["attended"] = sess_display.apply(format_attended, axis=1)
                sess_display["session_hours"] = sess_display["session_hours"].round(2)
                rename_map = {
                    "starts_at": "Date", "session_hours": "Hours",
                    "attended": "Attended", "tutor": "Tutor",
                    "subjects_covered": "Subjects", "session_notes": "Notes",
                }
                sess_display = sess_display.rename(columns={k: v for k, v in rename_map.items() if k in sess_display.columns})
                if "Subjects" in sess_display.columns:
                    sess_display["Subjects"] = sess_display["Subjects"].fillna("—")
                if "Notes" in sess_display.columns:
                    sess_display["Notes"] = sess_display["Notes"].fillna("")
                st.dataframe(sess_display, hide_index=True, use_container_width=True)

                st.markdown(f"**Total sessions:** {len(stu_sess)} | "
                            f"**Total hours:** {stu_sess['session_hours'].sum():.1f} | "
                            f"**Attended:** {int(stu_sess['attended'].sum())}/{len(stu_sess)}")
            else:
                st.info("No session data available for this student.")

            # Notes
            st.markdown("")
            st.markdown("**Notes:**")
            existing_note = ""
            notes_df = st.session_state.sg_notes
            if not notes_df.empty and sid in notes_df["student_id"].values:
                existing_note = notes_df[notes_df["student_id"] == sid]["note"].iloc[0]
                if pd.isna(existing_note):
                    existing_note = ""
                last_updated = notes_df[notes_df["student_id"] == sid]["updated_at"].iloc[0]
                if pd.notna(last_updated):
                    st.markdown(f"<p style='color:#94a3b8; font-size:0.75rem;'>Last updated: {last_updated}</p>", unsafe_allow_html=True)

            note_input = st.text_area("Add or edit notes for this student (use new lines for each entry):", value=existing_note, height=150, key=f"note_{sid}")

            if st.button("💾 Save Note", key=f"save_note_{sid}"):
                now_str = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M")
                notes_df = st.session_state.sg_notes.copy()
                for col in ["note", "color", "updated_at"]:
                    if col in notes_df.columns:
                        notes_df[col] = notes_df[col].astype(str).replace("nan", "")
                notes_df["student_id"] = notes_df["student_id"].astype(str)
                sid_str = str(sid)
                mask = notes_df["student_id"] == sid_str
                if mask.any():
                    notes_df.loc[mask, "note"] = note_input
                    notes_df.loc[mask, "updated_at"] = now_str
                else:
                    new_row = pd.DataFrame([{"student_id": sid_str, "note": note_input, "updated_at": now_str}])
                    notes_df = pd.concat([notes_df, new_row], ignore_index=True)
                if save_sg_notes(notes_df):
                    st.session_state.sg_notes = notes_df
                    st.rerun()
                else:
                    st.error("Failed to save note. Check GitHub credentials.")


            # Homework / Parent Updates
            st.markdown("")
            st.markdown("**Parent Updates & Homework:**")
            if not df_progress.empty:
                student_name = stu_row.get("student", "")
                stu_updates = df_progress[df_progress["student_name"].fillna("").str.strip() == student_name.strip()].copy()
                stu_course = stu_row.get("course_id")
                if len(stu_updates) == 0 and pd.notna(stu_course):
                    stu_updates = df_progress[df_progress["course_id"] == stu_course].copy()

                if len(stu_updates) > 0:
                    stu_updates = stu_updates.sort_values("sent_at", ascending=False)

                    hw_keywords = ["homework", "hw", "assignment", "assigned", "practice test",
                                   "practice exam", "worksheet", "workbook", "practice problem",
                                   "practice section", "bluebook", "khan academy", "khan",
                                   "practice at home", "work at home", "independent practice"]
                    completion_positive = ["completed", "finished", "did the", "did his", "did her",
                                           "turned in", "submitted", "done with", "worked on",
                                           "completed all", "great job on", "nice work on"]
                    completion_negative = ["did not complete", "didn't complete", "hasn't completed",
                                           "has not completed", "didn't do", "did not do",
                                           "hasn't done", "has not done", "forgot", "missing",
                                           "incomplete", "not completed", "didn't finish",
                                           "did not finish", "hasn't finished", "skipped"]

                    # Smarter homework detection — sentence-level analysis
                    def analyze_homework(body_text, hw_kws, pos_kws, neg_kws):
                        """Analyze body at sentence level for homework context."""
                        if not body_text or body_text == "nan":
                            return False, None, []
                        lower = body_text.lower()
                        import re as _re
                        sentences = _re.split(r'[.!?\n]+', lower)

                        # Assignment context words — keyword must appear near these
                        assign_context = ["assign", "this week", "next week", "weekend",
                                          "before our", "complete", "work on", "practice",
                                          "please", "should", "need to", "will be", "includes",
                                          "i want you", "i'd like you", "try to", "make sure"]

                        hw_sentences = []
                        has_hw = False
                        completed = None

                        for sent in sentences:
                            sent = sent.strip()
                            if not sent:
                                continue

                            # Check for core homework keywords (not "practice exam" alone)
                            core_hw = ["homework", "hw ", "home work", "assignment",
                                       "worksheet", "workbook", "independent practice",
                                       "practice at home", "work at home"]
                            # Contextual keywords — only count if in assignment context
                            contextual_hw = ["practice test", "practice exam", "bluebook",
                                             "khan academy", "khan", "practice section",
                                             "practice problems"]

                            has_core = any(kw in sent for kw in core_hw)
                            has_contextual = any(kw in sent for kw in contextual_hw)
                            has_context = any(ctx in sent for ctx in assign_context)

                            if has_core or (has_contextual and has_context):
                                has_hw = True
                                # Check completion in this sentence
                                has_neg = any(kw in sent for kw in neg_kws)
                                has_pos = any(kw in sent for kw in pos_kws)
                                # Also check for praise patterns indicating completion
                                praise = any(p in sent for p in [
                                    "great job", "incredible job", "nice work",
                                    "well done", "excellent", "good job",
                                    "did a great", "did an amazing", "did an incredible",
                                    "did a wonderful", "did a fantastic",
                                    "all of the", "all the", "every"])
                                if has_neg:
                                    completed = "not_completed"
                                elif has_pos or (praise and has_core):
                                    if completed != "not_completed":
                                        completed = "completed"
                                elif completed is None:
                                    completed = "assigned"
                                hw_sentences.append(sent)

                        return has_hw, completed, hw_sentences

                    hw_results = []
                    for _, upd in stu_updates.iterrows():
                        body_raw = str(upd.get("body", ""))
                        date_val = upd["sent_at"].strftime("%Y-%m-%d") if pd.notna(upd.get("sent_at")) else "—"
                        tutor_val = upd.get("tutor", "—")
                        msg_type = upd.get("message_type", "—")

                        hw_found, hw_status, hw_sents = analyze_homework(
                            body_raw, hw_keywords, completion_positive, completion_negative
                        )

                        if hw_found:
                            if hw_status == "not_completed":
                                status_str = "❌ Not completed"
                            elif hw_status == "completed":
                                status_str = "✅ Completed"
                            else:
                                status_str = "📝 Assigned (no status)"
                        else:
                            status_str = "—"

                        hw_results.append({
                            "Date": date_val,
                            "Type": msg_type,
                            "Tutor": tutor_val,
                            "HW Mentioned": "✅" if hw_found else "❌",
                            "Status": status_str,
                        })

                    hw_df = pd.DataFrame(hw_results)

                    total_updates = len(hw_df)
                    hw_mentioned_count = len(hw_df[hw_df["HW Mentioned"] == "✅"])
                    hw_completed_count = len(hw_df[hw_df["Status"].str.contains("Completed", na=False) & ~hw_df["Status"].str.contains("Not completed", na=False)])
                    hw_not_completed_count = len(hw_df[hw_df["Status"].str.contains("Not completed", na=False)])

                    hm1, hm2, hm3, hm4 = st.columns(4)
                    hm1.metric("Total Updates", total_updates)
                    hm2.metric("HW Mentioned", f"{hw_mentioned_count}/{total_updates}")
                    hm3.metric("HW Completed", hw_completed_count)
                    hm4.metric("HW Not Completed", hw_not_completed_count)

                    import html as _html

                    def highlight_body(body_text, hw_kws, pos_kws, neg_kws):
                        if not body_text or body_text == "nan":
                            return ""
                        text = str(body_text)
                        lower = text.lower()

                        core_hw = ["homework", "home work", "assignment", "worksheet",
                                   "workbook", "independent practice", "practice at home"]
                        contextual_hw = ["practice test", "practice exam", "bluebook",
                                         "khan academy", "practice section", "practice problems"]
                        assign_ctx = ["assign", "this week", "next week", "weekend",
                                      "before our", "complete", "work on", "please",
                                      "should", "need to", "will be", "includes"]
                        praise = ["great job", "incredible job", "nice work", "well done",
                                  "excellent work", "good job", "did a great", "did an amazing",
                                  "did an incredible", "did a wonderful", "did a fantastic"]
                        all_neg = ["did not complete", "didn\'t complete", "hasn\'t completed",
                                   "has not completed", "didn\'t do", "did not do",
                                   "hasn\'t done", "has not done", "forgot", "missing",
                                   "incomplete", "not completed", "didn\'t finish",
                                   "did not finish", "hasn\'t finished", "skipped"]
                        all_pos = ["completed", "finished", "did the", "did his", "did her",
                                   "turned in", "submitted", "done with", "worked on",
                                   "completed all"] + praise

                        # Collect (start, end, color) — no overlaps
                        marks = []
                        used = set()

                        def add_mark(s, e, c):
                            for pos in range(s, e):
                                if pos in used:
                                    return
                            marks.append((s, e, c))
                            for pos in range(s, e):
                                used.add(pos)

                        # Red first
                        for kw in all_neg:
                            i = 0
                            while True:
                                i = lower.find(kw, i)
                                if i == -1: break
                                add_mark(i, i + len(kw), "r")
                                i += len(kw)

                        # Green — only near core hw
                        core_locs = []
                        for kw in core_hw:
                            i = 0
                            while True:
                                i = lower.find(kw, i)
                                if i == -1: break
                                core_locs.append(i)
                                i += len(kw)

                        for kw in all_pos:
                            i = 0
                            while True:
                                i = lower.find(kw, i)
                                if i == -1: break
                                if any(abs(i - cp) < 200 for cp in core_locs):
                                    add_mark(i, i + len(kw), "g")
                                i += len(kw)

                        # Yellow — core always
                        for kw in core_hw:
                            i = 0
                            while True:
                                i = lower.find(kw, i)
                                if i == -1: break
                                add_mark(i, i + len(kw), "y")
                                i += len(kw)

                        # Yellow — contextual only near assign context
                        for kw in contextual_hw:
                            i = 0
                            while True:
                                i = lower.find(kw, i)
                                if i == -1: break
                                window = lower[max(0,i-200):i+len(kw)+200]
                                if any(ctx in window for ctx in assign_ctx):
                                    add_mark(i, i + len(kw), "y")
                                i += len(kw)

                        if not marks:
                            return text.replace("\n", "<br>")

                        # Build output by walking through text
                        styles = {
                            "r": "background-color:#fecaca;color:#991b1b;padding:1px 3px;border-radius:3px;font-weight:600",
                            "g": "background-color:#dcfce7;color:#166534;padding:1px 3px;border-radius:3px;font-weight:600",
                            "y": "background-color:#fef9c3;color:#854d0e;padding:1px 3px;border-radius:3px;font-weight:600",
                        }
                        marks.sort(key=lambda x: x[0])
                        parts = []
                        pos = 0
                        for s, e, c in marks:
                            if s > pos:
                                parts.append(text[pos:s])
                            sty = styles[c]
                            parts.append('<span style="' + sty + '">' + text[s:e] + '</span>')
                            pos = e
                        if pos < len(text):
                            parts.append(text[pos:])
                        result = "".join(parts)
                        return result.replace("\n", "<br>")

                    # Render updates in expander
                    with st.expander(f"📄 View All Updates ({len(stu_updates)})", expanded=False):
                        for _, upd in stu_updates.iterrows():
                            date_val = upd["sent_at"].strftime("%Y-%m-%d") if pd.notna(upd.get("sent_at")) else "—"
                            tutor_val = upd.get("tutor", "—")
                            msg_type = upd.get("message_type", "—")
                            body_raw = str(upd.get("body", ""))

                            hw_found, hw_status, hw_sents = analyze_homework(
                                body_raw, hw_keywords, completion_positive, completion_negative
                            )

                            if hw_found:
                                if hw_status == "not_completed":
                                    border = "#fecaca"
                                    badge = "<span style='background:#fef2f2; color:#991b1b; padding:2px 8px; border-radius:4px; font-size:0.75rem; font-weight:600;'>❌ HW Not Completed</span>"
                                elif hw_status == "completed":
                                    border = "#bbf7d0"
                                    badge = "<span style='background:#f0fdf4; color:#166534; padding:2px 8px; border-radius:4px; font-size:0.75rem; font-weight:600;'>✅ HW Completed</span>"
                                else:
                                    border = "#fde68a"
                                    badge = "<span style='background:#fffbeb; color:#854d0e; padding:2px 8px; border-radius:4px; font-size:0.75rem; font-weight:600;'>📝 HW Assigned</span>"
                            else:
                                border = "#e2e8f0"
                                badge = "<span style='background:#f1f5f9; color:#64748b; padding:2px 8px; border-radius:4px; font-size:0.75rem;'>No HW mention</span>"

                            highlighted = highlight_body(body_raw, hw_keywords, completion_positive, completion_negative)

                            st.markdown(
                                f"<div style='border:1px solid {border}; border-radius:8px; padding:12px 16px; margin:8px 0;'>"
                                f"<div style='display:flex; justify-content:space-between; align-items:center; margin-bottom:8px;'>"
                                f"<span style='font-weight:600; color:#1e293b;'>{date_val} — {tutor_val}</span>"
                                f"<span>{badge} <span style='color:#94a3b8; font-size:0.75rem; margin-left:8px;'>{msg_type}</span></span>"
                                f"</div>"
                                f"<div style='font-size:0.82rem; color:#374151; line-height:1.5;'>{highlighted}</div>"
                                f"</div>",
                                unsafe_allow_html=True,
                            )
                else:
                    st.info("No parent/progress updates found for this student.")
            else:
                st.warning("Parent update data not available.")

            # Exams table
            st.markdown("")
            st.markdown("**Exams:**")
            if not df_sg_exams.empty and sid in df_sg_exams["student_id"].values:
                stu_exams = df_sg_exams[df_sg_exams["student_id"] == sid].copy()
                stu_exams["exam_date"] = pd.to_datetime(stu_exams["exam_date"], errors="coerce")
                stu_exams = stu_exams.sort_values("exam_date")
                stu_exams["score"] = pd.to_numeric(stu_exams["score"], errors="coerce")

                # Calculate gaps between exams
                stu_exams["days_since_prev"] = stu_exams["exam_date"].diff().dt.days

                exam_display = stu_exams[["exam_date", "exam_type", "exam_code", "score",
                                          "before_or_after_tutoring", "source", "days_since_prev"]].copy()
                exam_display["exam_date"] = exam_display["exam_date"].dt.strftime("%Y-%m-%d")
                exam_display["score"] = exam_display["score"].apply(lambda x: f"{x:.0f}" if pd.notna(x) else "—")
                exam_display["days_since_prev"] = exam_display["days_since_prev"].apply(
                    lambda x: f"{int(x)}d" if pd.notna(x) else "—")
                exam_display = exam_display.rename(columns={
                    "exam_date": "Date", "exam_type": "Type", "exam_code": "Code",
                    "score": "Score", "before_or_after_tutoring": "Timing",
                    "source": "Source", "days_since_prev": "Gap",
                })
                st.dataframe(exam_display, hide_index=True, use_container_width=True)
            else:
                st.info("No exam data available for this student.")

        # ── Score improvement chart ───────────────────────────────────────
        has_scores = filtered_comp.dropna(subset=["starting_score", "latest_score"])
        if len(has_scores) > 0:
            st.markdown("")
            st.markdown(
                "<p class='section-label'>Results</p>"
                "<p class='section-title'>Score Changes by Student</p>",
                unsafe_allow_html=True,
            )

            # Determine test type per student
            has_scores["_test"] = has_scores.apply(
                lambda r: "SAT" if pd.notna(r.get("starting_score")) and r["starting_score"] > 100 else "ACT", axis=1
            )

            sat_scores = has_scores[has_scores["_test"] == "SAT"]
            act_scores = has_scores[has_scores["_test"] == "ACT"]

            sc_col1, sc_col2 = st.columns(2)

            with sc_col1:
                if len(sat_scores) > 0:
                    plot_sat = sat_scores[["student", "score_change"]].sort_values("score_change", ascending=True)
                    colors_sat = ["#10b981" if x >= 0 else "#ef4444" for x in plot_sat["score_change"]]
                    fig_sat = go.Figure()
                    fig_sat.add_trace(go.Bar(
                        y=plot_sat["student"], x=plot_sat["score_change"], orientation="h",
                        marker_color=colors_sat,
                        text=plot_sat["score_change"].apply(lambda x: f"{x:+.0f}"),
                        textposition="outside", textfont=dict(size=11),
                    ))
                    fig_sat.update_layout(
                        title=dict(text="SAT", font=dict(size=14, color="#1e293b"), x=0.5, xanchor="center"),
                        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                        font=dict(family="DM Sans", color="#475569"),
                        margin=dict(l=10, r=40, t=40, b=40),
                        xaxis=dict(gridcolor="rgba(226,232,240,0.8)", title="Score Change"),
                        yaxis=dict(automargin=True),
                        height=max(300, len(plot_sat) * 30 + 80),
                        showlegend=False,
                    )
                    st.plotly_chart(fig_sat, use_container_width=True)
                else:
                    st.info("No SAT students with score changes.")

            with sc_col2:
                if len(act_scores) > 0:
                    plot_act = act_scores[["student", "score_change"]].sort_values("score_change", ascending=True)
                    colors_act = ["#10b981" if x >= 0 else "#ef4444" for x in plot_act["score_change"]]
                    fig_act = go.Figure()
                    fig_act.add_trace(go.Bar(
                        y=plot_act["student"], x=plot_act["score_change"], orientation="h",
                        marker_color=colors_act,
                        text=plot_act["score_change"].apply(lambda x: f"{x:+.0f}"),
                        textposition="outside", textfont=dict(size=11),
                    ))
                    fig_act.update_layout(
                        title=dict(text="ACT", font=dict(size=14, color="#1e293b"), x=0.5, xanchor="center"),
                        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                        font=dict(family="DM Sans", color="#475569"),
                        margin=dict(l=10, r=40, t=40, b=40),
                        xaxis=dict(gridcolor="rgba(226,232,240,0.8)", title="Score Change"),
                        yaxis=dict(automargin=True),
                        height=max(300, len(plot_act) * 30 + 80),
                        showlegend=False,
                    )
                    st.plotly_chart(fig_act, use_container_width=True)
                else:
                    st.info("No ACT students with score changes.")

        # Fetched at
        if "fetched_at" in df_sg.columns:
            st.markdown(
                f"<p style='color:#94a3b8; font-size:0.75rem; margin-top:16px;'>"
                f"Data last synced: {df_sg['fetched_at'].iloc[0]}</p>",
                unsafe_allow_html=True,
            )
with tab3:


    # ══════════════════════════════════════════════════════════════════════════
    # NEW SECTIONS — Refunds, Goal Attainment, Guarantee vs Premium Revenue
    # ══════════════════════════════════════════════════════════════════════════

    st.markdown("---")
    st.markdown(
        "<p class='section-label'>Advisor Filter</p>"
        "<p class='section-title'>Filter Everything Below by Advisor</p>",
        unsafe_allow_html=True,
    )

    _all_advisors = sorted(df_sg["advisor"].dropna().unique().tolist()) if "advisor" in df_sg.columns else []
    selected_advisors = st.multiselect(
        "Advisor (leave blank to show all)",
        _all_advisors,
        default=[],
        key="new_sections_advisor_filter",
    )

    def _filter_by_advisor(df, advisor_col="advisor"):
        if selected_advisors and advisor_col in df.columns:
            return df[df[advisor_col].isin(selected_advisors)]
        return df

    _sg_students_filtered = _filter_by_advisor(df_sg)
    _sg_student_ids_filtered = set(_sg_students_filtered["student_id"].dropna().astype(int).tolist())

    # ── Refund Revenue ────────────────────────────────────────────────────────
    st.markdown("")
    st.markdown(
        "<p class='section-label'>Revenue</p>"
        "<p class='section-title'>Refund Revenue</p>",
        unsafe_allow_html=True,
    )

    try:
        _bookings_df = load_sg_bookings_and_refunds()
        _bookings_df = _bookings_df[_bookings_df["student_id"].isin(_sg_student_ids_filtered)]
        _rf_all = load_sg_refunds()
        _rf = _rf_all[(_rf_all["status"] == "processed") & (_rf_all["student_id"].isin(_sg_student_ids_filtered))].copy()
        _rf["net_refunded"] = _rf["amount"] - _rf["repaid_after"]
        _rf = _rf[_rf["net_refunded"] > 0]
        _refund_rows = pd.DataFrame({"student_id": _rf["student_id"], "package_id": _rf["package_id"],
                                     "amount": -_rf["net_refunded"], "booked_at": _rf["refunded_at"],
"reason": _rf["reason"], "notes": _rf["notes"]})
        _pending_cb = _rf_all[(_rf_all["status"] == "pending") & (_rf_all["student_id"].isin(_sg_student_ids_filtered))]
        _total_refunded = abs(_refund_rows["amount"].sum())
        _net_revenue_all = _bookings_df["amount"].sum()

        rf1, rf2, rf3 = st.columns(3)
        rf1.metric("Total Refunded", f"${_total_refunded:,.2f}")
        rf2.metric("Refund Transactions", f"{len(_refund_rows)}")
        rf3.metric("Net SG Revenue (after refunds)", f"${_net_revenue_all:,.2f}")
        st.caption(
            "Counts processed refunds where the money was not collected again afterward. "
            f"Not included: {len(_pending_cb)} pending chargeback(s) totaling ${_pending_cb['amount'].sum():,.2f}."
        )

        if len(_refund_rows) > 0:
            with st.expander("View refund transactions", expanded=False):
                _refund_display = _refund_rows.merge(
                    df_sg[["student_id", "student", "advisor"]], on="student_id", how="left"
                )
                st.dataframe(
                    with_student_links(_refund_display, suffix="/orders")[["student", "advisor", "package_id", "amount", "booked_at", "reason", "notes"]]
                    .rename(columns={"amount": "Refund Amount", "booked_at": "Date", "package_id": "Package ID", "reason": "Reason", "notes": "Note"})
                    .sort_values("Date", ascending=False),
                    hide_index=True, use_container_width=True, column_config={"student": STUDENT_LINK_COL},
                )
    except Exception as e:
        st.error(f"Could not load refund data: {e}")

    # ── Goal Attainment: First Test & After Awarded Hours ─────────────────────
    st.markdown("")
    st.markdown(
        "<p class='section-label'>Outcomes</p>"
        "<p class='section-title'>Goal Attainment</p>",
        unsafe_allow_html=True,
    )

    try:
        _awarded_df = load_awarded_hours()
        _awarded_by_student = (
    _awarded_df.groupby("student_id")
    .agg(awarded_at=("won_at", "min"), hours_awarded=("package_hours", "sum"), value_awarded=("discount_amount", "sum"))
    .reset_index()
)

        def _calc_target(score, test_type):
            if pd.isna(score):
                return np.nan
            if test_type == "SAT":
                return score + 150 if score < 1350 else 1500
            return score + 2 if score < 29 else 31

        SAT_TYPES = ["SAT", "Digital SAT"]
        ACT_TYPES = ["ACT", "Digital ACT"]

        _goal_rows = []
        _tp_sess = df_sg_sessions.copy()
        _tp_sess["starts_at"] = pd.to_datetime(_tp_sess["starts_at"], errors="coerce")
        _tp_sess = _tp_sess[(_tp_sess["starts_at"] <= pd.Timestamp.now()) & (_tp_sess["attended"] > 0)]
        if "subjects_covered" in _tp_sess.columns:
            _tp_sess = _tp_sess[_tp_sess["subjects_covered"].fillna("").str.contains(r"\b(?:SAT|ACT|PSAT)\b", regex=True)]
        _tp_sess = _tp_sess.sort_values(["student_id", "starts_at"])
        _tp_sess["cum_hours"] = _tp_sess.groupby("student_id")["session_hours"].cumsum()
        _hit20 = _tp_sess[_tp_sess["cum_hours"] >= 20].groupby("student_id")["starts_at"].min()
        _hours20_dates = {k: v.normalize() for k, v in _hit20.items()}
        _bb_excluded = 0
        _not_at_20 = 0

        def _is_bluebook(df):
            m = pd.Series(False, index=df.index)
            for c in ["exam_code", "source", "exam_type"]:
                if c in df.columns:
                    m = m | df[c].fillna("").astype(str).str.contains("bluebook", case=False)
            return m

        for _, sg_row in _sg_students_filtered.iterrows():
            sid = sg_row["student_id"]
            stu_exams = df_sg_exams[df_sg_exams["student_id"] == sid].copy()
            if stu_exams.empty:
                continue
            stu_exams["exam_date"] = pd.to_datetime(stu_exams["exam_date"], errors="coerce")
            before_all = stu_exams[stu_exams["before_or_after_tutoring"] == "before"].sort_values("exam_date", ascending=False)
            if before_all.empty:
                continue
            baseline = before_all.iloc[0]["score"]
            test_type = "SAT" if baseline > 100 else "ACT"
            target = _calc_target(baseline, test_type)
            type_filter = SAT_TYPES if test_type == "SAT" else ACT_TYPES

            typed_after = stu_exams[
                stu_exams["exam_type"].isin(type_filter) & (stu_exams["before_or_after_tutoring"] == "after")
            ].sort_values("exam_date")
            _bb_mask = _is_bluebook(typed_after)
            _bb_excluded += int(_bb_mask.sum())
            typed_after = typed_after[~_bb_mask]
            _h20 = _hours20_dates.get(sid)
            if _h20 is None:
                _not_at_20 += 1
                continue
            typed_after = typed_after[typed_after["exam_date"].dt.normalize() >= _h20]
            if typed_after.empty:
                continue

            first_score = typed_after.iloc[0]["score"]
            row = {
                "student_id": sid, "student": sg_row.get("student"), "advisor": sg_row.get("advisor"),
                "test_type": test_type, "baseline": baseline, "target": target,
                "first_test_score": first_score, "reached_goal_first_test": first_score >= target,
            }

            aw = _awarded_by_student[_awarded_by_student["student_id"] == sid]
            if len(aw) > 0:
                awarded_at = aw.iloc[0]["awarded_at"]
                after_award = typed_after[typed_after["exam_date"] > awarded_at]
                row["awarded_hours"] = True
                row["hours_awarded"] = aw.iloc[0]["hours_awarded"]
                row["value_awarded"] = aw.iloc[0]["value_awarded"]
                if len(after_award) > 0:
                    second_score = after_award.iloc[0]["score"]
                    row["second_test_score"] = second_score
                    row["reached_goal_after_award"] = second_score >= target
            else:
                row["awarded_hours"] = False

            _goal_rows.append(row)

        _goal_df = pd.DataFrame(_goal_rows)
        st.caption(f"First test counted only after 20 test prep hours, excluding Bluebook exams. Excluded {_bb_excluded} Bluebook exam(s); {_not_at_20} student(s) haven't reached 20 test prep hours yet.")

        if len(_goal_df) > 0:
            gm1, gm2, gm3 = st.columns(3)
            _n_first = len(_goal_df)
            _reached_first = int(_goal_df["reached_goal_first_test"].sum())
            gm1.metric("Reached Goal — First Test", f"{_reached_first} of {_n_first}",
                        f"{_reached_first/_n_first*100:.0f}%" if _n_first > 0 else None)

            _with_award = _goal_df[_goal_df.get("awarded_hours", False) == True] if "awarded_hours" in _goal_df.columns else pd.DataFrame()
            _n_award = len(_with_award)
            _aw_f = _awarded_df[_awarded_df["student_id"].isin(_sg_student_ids_filtered)]
            gm2.metric("Students Awarded Extra Hours", f"{_aw_f['student_id'].nunique()}")
            gm2.caption(f"{_aw_f['package_hours'].sum():,.0f} hours awarded · ${_aw_f['discount_amount'].sum():,.0f} in value")

            if _n_award > 0 and "reached_goal_after_award" in _with_award.columns:
                _has_second = _with_award["second_test_score"].notna().sum() if "second_test_score" in _with_award.columns else 0
                _reached_second = int(_with_award["reached_goal_after_award"].fillna(False).sum())
                gm3.metric("Reached Goal — After Award", f"{_reached_second} of {_has_second}",
                            f"{_reached_second/_has_second*100:.0f}%" if _has_second > 0 else None)

            if len(_aw_f) > 0:
                with st.expander("View awarded hours", expanded=False):
                    _aw_tbl = _aw_f.merge(df_sg[["student_id", "student", "advisor"]].drop_duplicates("student_id"), on="student_id", how="left")
                    st.dataframe(
                        with_student_links(_aw_tbl)[["student", "advisor", "coupon_code", "package_hours", "discount_amount", "won_at"]]
                        .rename(columns={"student": "Student", "advisor": "Advisor", "coupon_code": "Coupon",
                                         "package_hours": "Hours Awarded", "discount_amount": "Value ($)", "won_at": "Date"})
                        .sort_values("Date", ascending=False),
                        hide_index=True, use_container_width=True, column_config={"Student": STUDENT_LINK_COL},
                    )
            with st.expander("View student-level goal detail", expanded=False):
                _display_cols = ["student", "advisor", "test_type", "baseline", "target",
                                  "first_test_score", "reached_goal_first_test",
                                  "awarded_hours", "hours_awarded", "value_awarded", "second_test_score", "reached_goal_after_award"]
                _display_cols = [c for c in _display_cols if c in _goal_df.columns]
                st.dataframe(with_student_links(_goal_df)[_display_cols], hide_index=True, use_container_width=True, column_config={"student": STUDENT_LINK_COL})
        else:
            st.info("No students with usable baseline + post-tutoring test data for this filter.")

    except Exception as e:
        st.error(f"Could not compute goal attainment: {e}")

    # ── Guarantee vs Other Premium Revenue ────────────────────────────────────
    st.markdown("")
    st.markdown(
        "<p class='section-label'>Revenue Comparison</p>"
        "<p class='section-title'>Guarantee vs. Other Premium Revenue</p>",
        unsafe_allow_html=True,
    )

    try:
        _pvp_df = load_premium_vs_sg_monthly()
        _pvp_range = st.date_input("Revenue time period", value=(date(2025, 1, 1), date.today()), key="pvp_date_range")
        if isinstance(_pvp_range, (tuple, list)) and len(_pvp_range) == 2:
            _pvp_df = _pvp_df[(_pvp_df["won_at"].dt.date >= _pvp_range[0]) & (_pvp_df["won_at"].dt.date <= _pvp_range[1])].copy()
        if selected_advisors:
            _pvp_student_ids = _pvp_df["student_id"].dropna().unique().tolist()
            _advisor_lookup = load_premium_advisor_lookup(_pvp_student_ids)
            _pvp_df = _pvp_df.merge(_advisor_lookup, on="student_id", how="left")
            _pvp_df = _pvp_df[_pvp_df["advisor"].isin(selected_advisors)]

        _pvp_df["month"] = _pvp_df["won_at"].dt.to_period("M").astype(str)
        _monthly = _pvp_df.groupby(["month", "is_sg"])["net_revenue"].sum().reset_index()
        _monthly_pivot = _monthly.pivot(index="month", columns="is_sg", values="net_revenue").fillna(0)
        _monthly_pivot.columns = ["Other Premium Revenue" if c == 0 else "Guarantee Revenue" for c in _monthly_pivot.columns]
        _monthly_pivot = _monthly_pivot.reset_index().sort_values("month")

        pv1, pv2 = st.columns(2)
        pv1.metric("Total Guarantee Revenue", f"${_pvp_df[_pvp_df['is_sg']==1]['net_revenue'].sum():,.2f}")
        pv2.metric("Total Other Premium Revenue", f"${_pvp_df[_pvp_df['is_sg']==0]['net_revenue'].sum():,.2f}")

        fig_pvp = go.Figure()
        fig_pvp.add_trace(go.Scatter(
            x=_monthly_pivot["month"], y=_monthly_pivot["Guarantee Revenue"],
            name="Guarantee Revenue", mode="lines+markers", marker_color="#2563eb",
        ))
        fig_pvp.add_trace(go.Scatter(
            x=_monthly_pivot["month"], y=_monthly_pivot["Other Premium Revenue"],
            name="Other Premium Revenue", mode="lines+markers", marker_color="#94a3b8",
            yaxis="y2",
        ))
        fig_pvp.update_layout(
            plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
            font=dict(family="DM Sans", color="#475569"),
            legend=dict(orientation="h", y=1.1, x=0.5, xanchor="center"),
            margin=dict(l=40, r=40, t=40, b=40),
            xaxis=dict(title="Month", gridcolor="rgba(226,232,240,0.8)"),
            yaxis=dict(title="Guarantee Revenue ($)", gridcolor="rgba(226,232,240,0.8)"),
            yaxis2=dict(title="Other Premium Revenue ($)", overlaying="y", side="right"),
            height=420,
        )
        st.plotly_chart(fig_pvp, use_container_width=True)
        st.markdown(
            "<p style='color:#94a3b8; font-size:0.75rem;'>Guarantee Revenue plotted against the left axis, "
            "Other Premium Revenue against the right axis (different scales — Guarantee volume is much smaller).</p>",
            unsafe_allow_html=True,
        )
    except Exception as e:
        st.error(f"Could not build revenue comparison: {e}")

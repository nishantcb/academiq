"""
AcademiQ v2 — Production Backend
- Admin login with hashed password (no API key needed)
- Server-Sent Events (SSE) for real-time scrape progress + notifications
- Full job scraping from 28 real sources
- Email approval workflow
"""

import hashlib, json, os, queue, re, secrets, smtplib, ssl
import sys, threading, time, uuid, socket
from datetime import date, datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from functools import wraps
from html import unescape
from pathlib import Path
from urllib.error import URLError, HTTPError
from urllib.parse import urljoin, quote_plus
from urllib.request import Request, urlopen

from flask import (Flask, Response, jsonify, redirect, request as freq,
                   send_from_directory, session, stream_with_context, url_for)
from flask_cors import CORS

# ── .env loader ───────────────────────────────────────────────────────────────
_env = Path(__file__).parent.parent / ".env"
if _env.exists():
    for _l in _env.read_text().splitlines():
        _l = _l.strip()
        if _l and not _l.startswith("#") and "=" in _l:
            k, v = _l.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

# ── Paths ─────────────────────────────────────────────────────────────────────
ROOT         = Path(__file__).parent.parent
DATA_DIR     = ROOT / "data"
FRONTEND_DIR = ROOT / "frontend"
DATA_DIR.mkdir(exist_ok=True)

SOURCES_F  = DATA_DIR / "sources.json"
JOBS_F     = DATA_DIR / "jobs.json"
REQS_F     = DATA_DIR / "requests.json"
CFG_F      = DATA_DIR / "config.json"
LOG_F      = DATA_DIR / "scrape_log.json"
ADMIN_F    = DATA_DIR / "admin.json"

# ── Flask ─────────────────────────────────────────────────────────────────────
app = Flask(__name__,
    static_folder=str(FRONTEND_DIR / "static"),
    static_url_path="/static")
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
CORS(app, supports_credentials=True, resources={r"/api/*": {"origins": "*"}})

_write_lock = threading.Lock()

# ── Real-time SSE event bus ───────────────────────────────────────────────────
_sse_clients: list[queue.Queue] = []
_sse_lock = threading.Lock()

def sse_push(event: str, data: dict):
    """Broadcast an SSE event to all connected clients."""
    payload = f"event: {event}\ndata: {json.dumps(data)}\n\n"
    dead = []
    with _sse_lock:
        for q in _sse_clients:
            try:
                q.put_nowait(payload)
            except queue.Full:
                dead.append(q)
        for q in dead:
            _sse_clients.remove(q)

# ── JSON helpers ──────────────────────────────────────────────────────────────
def load_json(path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default

CACHE_LIMIT_BYTES = 10 * 1024 * 1024  # 10 MB

def save_json(path, data):
    with _write_lock:
        serialized = json.dumps(data, indent=2, ensure_ascii=False)
        # Enforce 10 MB cache limit for jobs file
        if path == JOBS_F and len(serialized.encode()) > CACHE_LIMIT_BYTES:
            # Trim oldest jobs until under limit
            if isinstance(data, list):
                while data and len(json.dumps(data, ensure_ascii=False).encode()) > CACHE_LIMIT_BYTES:
                    data = data[:int(len(data)*0.8)]
                serialized = json.dumps(data, indent=2, ensure_ascii=False)
                print(f"  ⚠  Cache trimmed to {len(data)} jobs (10 MB limit)")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(serialized, encoding="utf-8")
        tmp.replace(path)

# ── Admin auth ────────────────────────────────────────────────────────────────
DEFAULT_ADMIN = {
    "email":    "nishant.kk@outlook.in",
    "password": hashlib.sha256(b"admin123").hexdigest(),  # change on first login
}

def load_admin():
    return load_json(ADMIN_F, DEFAULT_ADMIN)

def hash_pw(pw: str) -> str:
    return hashlib.sha256(pw.encode()).hexdigest()

def check_admin(email: str, password: str) -> bool:
    a = load_admin()
    return (email.strip().lower() == a["email"].strip().lower()
            and hash_pw(password) == a["password"])

def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("admin_logged_in"):
            return jsonify({"error": "Unauthorized", "login_required": True}), 401
        return f(*args, **kwargs)
    return wrapper

# ── Config ────────────────────────────────────────────────────────────────────
DEFAULTS = {
    "admin_email": "nishant.kk@outlook.in",
    "smtp_host":   "smtp-mail.outlook.com",
    "smtp_port":   587,
    "smtp_user":   "nishant.kk@outlook.in",
    "smtp_password": "",
    "auto_scrape": True,
    "auto_scrape_interval_minutes": 180,
    "max_jobs_per_source": 50,
    "server_url": "http://localhost:5000",
}

def load_config():
    cfg = {**DEFAULTS, **load_json(CFG_F, {})}
    for ek, ck in [("ADMIN_EMAIL","admin_email"),("SMTP_HOST","smtp_host"),
                   ("SMTP_PORT","smtp_port"),("SMTP_USER","smtp_user"),
                   ("SMTP_PASSWORD","smtp_password"),("SERVER_URL","server_url")]:
        v = os.environ.get(ek)
        if v:
            cfg[ck] = int(v) if ck == "smtp_port" else v
    return cfg

def save_config(cfg):
    save_json(CFG_F, cfg)

# ── Email ─────────────────────────────────────────────────────────────────────
def send_email(to: str, subject: str, html_body: str):
    cfg  = load_config()
    user = cfg.get("smtp_user","").strip()
    pw   = cfg.get("smtp_password","").strip()
    host = cfg.get("smtp_host","smtp-mail.outlook.com").strip()
    port = int(cfg.get("smtp_port", 587))
    if not user or not pw:
        return False, "SMTP not configured — set username and password in Admin Settings."
    if not to:
        return False, "No recipient."
    msg = MIMEMultipart("alternative")
    msg["Subject"]    = subject
    msg["From"]       = user
    msg["To"]         = to
    msg["Message-ID"] = f"<{uuid.uuid4()}@academiq>"
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    raw = msg.as_bytes()
    def _starttls():
        with smtplib.SMTP(host, port, timeout=15) as s:
            s.ehlo(); s.starttls(); s.ehlo()
            s.login(user, pw)
            s.sendmail(user, [to], raw)
    def _ssl():
        with smtplib.SMTP_SSL(host, 465, timeout=15,
                               context=ssl.create_default_context()) as s:
            s.login(user, pw); s.sendmail(user, [to], raw)
    last = ""
    for fn in (_starttls, _ssl):
        try:
            fn(); print(f"✉  → {to}: {subject}"); return True, ""
        except smtplib.SMTPAuthenticationError as e:
            last = f"Auth failed: {e.smtp_error.decode() if isinstance(e.smtp_error,bytes) else e}"
            break
        except Exception as e:
            last = str(e)
    print(f"✘ email: {last}", file=sys.stderr)
    return False, last

def mail_admin_new_req(req):
    cfg  = load_config()
    admin = cfg.get("admin_email","")
    if not admin: return
    base = cfg.get("server_url","http://localhost:5000").rstrip("/")
    ok_url  = f"{base}/api/requests/{req['id']}/approve"
    no_url  = f"{base}/api/requests/{req['id']}/reject"
    html = f"""<!DOCTYPE html><html><body style="font-family:sans-serif;max-width:600px;margin:0 auto">
    <div style="background:linear-gradient(135deg,#7C3AED,#2563EB);padding:24px;border-radius:12px 12px 0 0">
      <h2 style="color:#fff;margin:0">📋 New Source Request</h2>
      <p style="color:rgba(255,255,255,.8);margin:4px 0 0">AcademiQ Admin Panel</p>
    </div>
    <div style="border:1px solid #e5e7eb;border-top:none;border-radius:0 0 12px 12px;padding:24px">
      <table style="width:100%;border-collapse:collapse;font-size:14px">
        {"".join(f'<tr style="border-bottom:1px solid #f3f4f6"><td style="padding:10px 8px;color:#6b7280;width:140px">{k}</td><td style="padding:10px 8px;font-weight:500">{v}</td></tr>'
          for k,v in [("Organization",req['name']),("URL",f'<a href="{req["url"]}">{req["url"]}</a>'),
                      ("Type",req.get("source_type","—")),("Country",req.get("country","—")),
                      ("Requester",req.get("email","—")),("Notes",req.get("notes","—")),
                      ("Submitted",req["submitted_at"])])}
      </table>
      <div style="margin-top:28px;text-align:center;display:flex;gap:12px;justify-content:center">
        <a href="{ok_url}" style="background:#059669;color:#fff;padding:14px 36px;border-radius:8px;text-decoration:none;font-weight:700;font-size:15px">✓ Approve</a>
        <a href="{no_url}" style="background:#dc2626;color:#fff;padding:14px 36px;border-radius:8px;text-decoration:none;font-weight:700;font-size:15px">✗ Reject</a>
      </div>
      <p style="text-align:center;color:#9ca3af;font-size:12px;margin-top:20px">AcademiQ · <a href="{base}">{base}</a></p>
    </div></body></html>"""
    send_email(admin, f"[AcademiQ] New source request: {req['name']}", html)

def mail_requester(req, approved):
    email = req.get("email","").strip()
    if not email: return
    color = "#059669" if approved else "#dc2626"
    label = "Approved ✅" if approved else "Rejected ❌"
    body  = (f"<strong>{req['name']}</strong> has been approved and added to the AcademiQ index."
             if approved else
             f"<strong>{req['name']}</strong> was not added. You may submit a different source.")
    html = f"""<!DOCTYPE html><html><body style="font-family:sans-serif;max-width:520px;margin:0 auto">
    <div style="background:{color};padding:20px 24px;border-radius:12px 12px 0 0">
      <h2 style="color:#fff;margin:0">Source Request {label}</h2>
    </div>
    <div style="border:1px solid #e5e7eb;border-top:none;border-radius:0 0 12px 12px;padding:24px">
      <p style="font-size:15px">{body}</p>
      <p style="color:#6b7280;font-size:13px">Source: <strong>{req['name']}</strong></p>
      <p style="color:#9ca3af;font-size:12px;margin-top:16px">AcademiQ Research Portal</p>
    </div></body></html>"""
    send_email(email, f"[AcademiQ] Source request {label}", html)

# ── Default sources ───────────────────────────────────────────────────────────
DEFAULT_SOURCES = [
    {"id":"s1", "name":"Nature Careers",        "url":"https://www.nature.com/naturecareers/jobs/",           "country":"Global",         "type":"job_board",  "status":"active","scrape_type":"madgex",       "base":"https://www.nature.com"},
    {"id":"s2", "name":"Science Careers",        "url":"https://jobs.sciencecareers.org",                      "country":"Global",         "type":"job_board",  "status":"active","scrape_type":"madgex",       "base":"https://jobs.sciencecareers.org"},
    {"id":"s3", "name":"Bioinformatics.ca",       "url":"https://bioinformatics.ca/job_types/postdoctoral/",   "country":"Canada",         "type":"job_board",  "status":"active","scrape_type":"bioca",        "base":"https://bioinformatics.ca"},
    {"id":"s4", "name":"EurAxess",               "url":"https://euraxess.ec.europa.eu/jobs/search",            "country":"Europe",         "type":"job_board",  "status":"active","scrape_type":"euraxess",     "base":"https://euraxess.ec.europa.eu"},
    {"id":"s5", "name":"jobs.ac.uk",             "url":"https://www.jobs.ac.uk",                               "country":"United Kingdom", "type":"job_board",  "status":"active","scrape_type":"jobsacuk",     "base":"https://www.jobs.ac.uk"},
    {"id":"s6", "name":"FindAPostDoc",           "url":"https://www.findapostdoc.com",                         "country":"Global",         "type":"job_board",  "status":"active","scrape_type":"findapostdoc", "base":"https://www.findapostdoc.com"},
    {"id":"s7", "name":"Academic Positions EU",  "url":"https://academicpositions.eu/jobs",                    "country":"Europe",         "type":"job_board",  "status":"active","scrape_type":"generic",      "base":"https://academicpositions.eu"},
    {"id":"s8", "name":"Academic Jobs Online",   "url":"https://academicjobsonline.org/ajo/jobs",              "country":"United States",  "type":"job_board",  "status":"active","scrape_type":"generic",      "base":"https://academicjobsonline.org"},
    {"id":"s9", "name":"Find A PhD",             "url":"https://www.findaphd.com/phds/",                       "country":"United Kingdom", "type":"job_board",  "status":"active","scrape_type":"generic",      "base":"https://www.findaphd.com"},
    {"id":"s10","name":"EMBL Jobs",              "url":"https://www.embl.org/jobs/",                           "country":"Germany",        "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.embl.org"},
    {"id":"s11","name":"NIH Jobs",               "url":"https://jobs.nih.gov/vacancies/scientific.htm",        "country":"United States",  "type":"government", "status":"active","scrape_type":"generic",      "base":"https://jobs.nih.gov"},
    {"id":"s12","name":"Max Planck Careers",     "url":"https://www.mpg.de/en/jobboard",                       "country":"Germany",        "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.mpg.de"},
    {"id":"s13","name":"Broad Institute",        "url":"https://www.broadinstitute.org/careers",               "country":"United States",  "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.broadinstitute.org"},
    {"id":"s14","name":"Sanger Institute",       "url":"https://www.sanger.ac.uk/about/careers/",              "country":"United Kingdom", "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.sanger.ac.uk"},
    {"id":"s15","name":"Francis Crick Institute","url":"https://www.crick.ac.uk/careers/vacancies",            "country":"United Kingdom", "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.crick.ac.uk"},
    {"id":"s16","name":"Helmholtz Careers",      "url":"https://www.helmholtz.de/en/career/job-vacancies/",    "country":"Germany",        "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.helmholtz.de"},
    {"id":"s17","name":"Chan Zuckerberg Biohub", "url":"https://www.czbiohub.org/careers/",                    "country":"United States",  "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.czbiohub.org"},
    {"id":"s18","name":"IISc Bangalore",         "url":"https://iisc.ac.in/opportunities/",                    "country":"India",          "type":"university", "status":"active","scrape_type":"generic",      "base":"https://iisc.ac.in"},
    {"id":"s19","name":"NCBS Bangalore",         "url":"https://www.ncbs.res.in/career",                       "country":"India",          "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.ncbs.res.in"},
    {"id":"s20","name":"TIFR Mumbai",            "url":"https://www.tifr.res.in/tifr/website/jobs.jsp",        "country":"India",          "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.tifr.res.in"},
    {"id":"s21","name":"IndiaBioscience Jobs",   "url":"https://indiabioscience.org/jobs",                     "country":"India",          "type":"job_board",  "status":"active","scrape_type":"generic",      "base":"https://indiabioscience.org"},
    {"id":"s22","name":"Oxford Careers",         "url":"https://www.jobs.ox.ac.uk/vacancies",                  "country":"United Kingdom", "type":"university", "status":"active","scrape_type":"generic",      "base":"https://www.jobs.ox.ac.uk"},
    {"id":"s23","name":"Cambridge Jobs",         "url":"https://www.jobs.cam.ac.uk/vacancies",                 "country":"United Kingdom", "type":"university", "status":"active","scrape_type":"generic",      "base":"https://www.jobs.cam.ac.uk"},
    {"id":"s24","name":"Karolinska Institutet",  "url":"https://ki.se/en/jobs-and-career",                     "country":"Sweden",         "type":"university", "status":"active","scrape_type":"generic",      "base":"https://ki.se"},
    {"id":"s25","name":"CRG Barcelona",          "url":"https://www.crg.eu/en/job-opportunities",              "country":"Spain",          "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.crg.eu"},
    {"id":"s26","name":"Weizmann Institute",     "url":"https://www.weizmann.ac.il/pages/careers",             "country":"Israel",         "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.weizmann.ac.il"},
    {"id":"s27","name":"Pasteur Institute",      "url":"https://www.pasteur.fr/en/work-us",                    "country":"France",         "type":"institute",  "status":"active","scrape_type":"generic",      "base":"https://www.pasteur.fr"},
    {"id":"s28","name":"ResearchGate Jobs",      "url":"https://www.researchgate.net/jobs",                    "country":"Global",         "type":"job_board",  "status":"active","scrape_type":"generic",      "base":"https://www.researchgate.net"},
]

def ensure_sources():
    if not SOURCES_F.exists():
        save_json(SOURCES_F, DEFAULT_SOURCES)

# ── HTTP ──────────────────────────────────────────────────────────────────────
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

def fetch_url(url, timeout=25):
    req = Request(url, headers=HEADERS)
    with urlopen(req, timeout=timeout) as r:
        raw = r.read()
        enc = r.headers.get_content_charset("utf-8") or "utf-8"
        try:    return raw.decode(enc, errors="replace")
        except: return raw.decode("utf-8", errors="replace")

def clean_html(v):
    v = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", v, flags=re.I)
    v = re.sub(r"<[^>]+>", " ", v)
    v = unescape(v)
    return re.sub(r"[ \t]+", " ", v).strip()

# ── Detection ─────────────────────────────────────────────────────────────────
CC = {"AU":"Australia","BE":"Belgium","CA":"Canada","CH":"Switzerland","CN":"China",
      "DE":"Germany","DK":"Denmark","ES":"Spain","FI":"Finland","FR":"France",
      "GB":"United Kingdom","IE":"Ireland","IN":"India","IT":"Italy","JP":"Japan",
      "LU":"Luxembourg","NL":"Netherlands","NO":"Norway","SE":"Sweden","SG":"Singapore",
      "US":"United States","IL":"Israel","AT":"Austria","PL":"Poland","CZ":"Czech Republic"}
CN = sorted(set(CC.values()), key=len, reverse=True)
CITIES = {"New Jersey":"United States","Connecticut":"United States","Maryland":"United States",
          "Texas":"United States","California":"United States","Massachusetts":"United States",
          "New York":"United States","Illinois":"United States","North Carolina":"United States",
          "Luxembourg":"Luxembourg","Milan":"Italy","Ghent":"Belgium","Leuven":"Belgium",
          "Aarhus":"Denmark","Umeå":"Sweden","Umea":"Sweden","Shanghai":"China","Beijing":"China",
          "Munich":"Germany","Berlin":"Germany","Heidelberg":"Germany","Hamburg":"Germany",
          "Paris":"France","Lyon":"France","Barcelona":"Spain","Madrid":"Spain",
          "Amsterdam":"Netherlands","Utrecht":"Netherlands","Zurich":"Switzerland",
          "Geneva":"Switzerland","Copenhagen":"Denmark","Stockholm":"Sweden","Oslo":"Norway",
          "Helsinki":"Finland","Singapore":"Singapore","Tokyo":"Japan","Toronto":"Canada",
          "Vancouver":"Canada","Montreal":"Canada","Sydney":"Australia","Melbourne":"Australia",
          "Bangalore":"India","Mumbai":"India","Delhi":"India","Chennai":"India",
          "Hyderabad":"India","Pune":"India","Tel Aviv":"Israel","London":"United Kingdom",
          "Cambridge":"United Kingdom","Oxford":"United Kingdom","Edinburgh":"United Kingdom"}

def find_country(text):
    if not text: return ""
    m = re.search(r"\(([A-Z]{2})\)", text)
    if m and m.group(1) in CC: return CC[m.group(1)]
    for name in CN:
        if re.search(rf"\b{re.escape(name)}\b", text, re.I): return name
    for city, country in CITIES.items():
        if re.search(rf"\b{re.escape(city)}\b", text, re.I): return country
    return ""

FIELDS = {
    "computational_biology": [r"computational bio\w*", r"computational genomics"],
    "bioinformatics":        [r"bioinformatics", r"bioinfo"],
    "machine_learning":      [r"machine learning", r"deep learning", r"neural network",
                               r"artificial intelligence", r"large language model"],
    "computer_science":      [r"computer science", r"software engineer"],
    "genomics":              [r"genomics", r"\bgenome\b", r"single.cell", r"sequencing",
                               r"transcriptomics", r"proteomics", r"metagenomics", r"multi.?omics"],
    "systems_biology":       [r"systems biology", r"network biology", r"gene regulatory"],
    "neuroscience":          [r"neuroscience", r"neurobiology", r"connectome", r"neuroimaging"],
    "structural_biology":    [r"structural bio\w*", r"cryo.?em", r"protein structure", r"alphafold"],
    "mathematics":           [r"mathematics", r"biostatistics", r"mathematical bio", r"\bbayesian\b"],
    "chemistry":             [r"chemistry", r"chemical bio", r"cheminformatics", r"drug discovery"],
    "physics":               [r"biophysics", r"\bphysics\b"],
    "ecology":               [r"ecology", r"evolutionary bio\w*", r"environmental", r"conservation"],
    "immunology":            [r"immunology", r"\bimmune\b", r"\bvaccine\b"],
    "data_science":          [r"data science", r"data analysis", r"big data"],
}
POSITIONS = {
    "postdoctoral":       [r"postdoc", r"post.doctoral", r"research associate"],
    "phd":                [r"\bphd\b", r"ph\.d", r"doctoral student", r"graduate student"],
    "internship":         [r"\bintern\b", r"internship", r"summer research"],
    "faculty":            [r"assistant professor", r"associate professor", r"group leader",
                           r"faculty position", r"\blecturer\b"],
    "fellowship":         [r"fellowship", r"\bfellow\b", r"marie curie", r"\bembo\b"],
    "research_scientist": [r"research scientist", r"staff scientist", r"research engineer"],
}

def detect_pos(text):
    tl = text.lower()
    for p, pats in POSITIONS.items():
        if any(re.search(r, tl) for r in pats): return p
    return "research_scientist"

def detect_field(text):
    tl = text.lower()
    for f, pats in FIELDS.items():
        if any(re.search(r, tl) for r in pats): return f
    return ""

def is_relevant(title, summary, fields, positions):
    text = f"{title} {summary}".lower()
    if fields and not any(any(re.search(p, text) for p in FIELDS.get(f, [])) for f in fields):
        return False
    if positions and not any(any(re.search(p, text) for p in POSITIONS.get(pos, [])) for pos in positions):
        return False
    return True

def extract_pi(text):
    for pat in [r"\b(?:Dr\.?|Prof\.?|Professor)\s+([A-Z][A-Za-z'\-]+(?:\s+[A-Z][A-Za-z'\-]+){1,3})",
                r"\b([A-Z][A-Za-z'\-]+ [A-Z][A-Za-z'\-]+)'s\s+(?:group|lab)"]:
        m = re.search(pat, text)
        if m:
            n = m.group(1).strip()
            if not {"assistant","institute","project","research","university"}.intersection(n.lower().split()):
                return n
    return ""

def extract_deadline(text):
    D = r"([A-Za-z]+ \d{1,2},?\s*\d{4}|\d{1,2}[./]\d{1,2}[./]\d{2,4}|\d{4}-\d{2}-\d{2})"
    for pat in [rf"(?:application\s+)?(?:closing\s+date|deadline)[:\s]+{D}",
                rf"apply\s+by[:\s]+{D}", rf"closes?\s*[:\-]\s*{D}"]:
        m = re.search(pat, text, re.I)
        if m:
            v = m.group(1).strip(" ,.:;")
            for fmt in ("%B %d, %Y","%d %B %Y","%d.%m.%Y","%d/%m/%Y","%Y-%m-%d","%b %d, %Y"):
                try: return datetime.strptime(v, fmt).date().isoformat()
                except: pass
            return v
    m = re.search(r"(\d+)\s+days?\s+left", text, re.I)
    if m: return (date.today() + timedelta(days=int(m.group(1)))).isoformat()
    return ""

def make_job(src, title, link, summary, location="", institute="", detail=""):
    return {
        "id":            str(uuid.uuid4()),
        "date_added":    date.today().isoformat(),
        "source":        src,
        "job_title":     title.strip(),
        "link":          link,
        "institute":     institute.strip(),
        "university":    institute.strip(),
        "location":      location.strip(),
        "country":       find_country(f"{location} {summary} {detail}"),
        "pi":            extract_pi(detail or summary),
        "position_type": detect_pos(f"{title} {summary}"),
        "field":         detect_field(f"{title} {summary}"),
        "last_date":     extract_deadline(detail or summary),
        "summary":       re.sub(r"\s+", " ", summary or "").strip()[:500],
    }

# ── Scrapers ──────────────────────────────────────────────────────────────────
def scrape_madgex(name, base, url, fields, positions):
    try: html = fetch_url(url)
    except Exception as e: print(f"✘ {name}: {e}",file=sys.stderr); return []
    jobs, seen = [], set()
    for m in re.finditer(
        r'<h3[^>]*>\s*<a[^>]+href="(?P<href>[^"]+)"[^>]*>(?P<title>[\s\S]*?)</a>'
        r'[\s\S]*?</h3>(?P<body>[\s\S]*?)(?=<h3[^>]*>\s*<a|</(?:ol|ul|main)>)', html, re.I):
        title = clean_html(m.group("title"))
        link  = urljoin(base, m.group("href").split("?")[0])
        if not title or link in seen: continue
        seen.add(link)
        body = m.group("body")
        bullets = [clean_html(li) for li in re.findall(r"<li[^>]*>([\s\S]*?)</li>", body, re.I)]
        bullets = [b for b in bullets if b and len(b)>2 and not b.lower().startswith(("save ","sign in","you need"))]
        loc  = bullets[0] if bullets else ""
        inst = bullets[2] if len(bullets)>2 else (bullets[1] if len(bullets)>1 else "")
        summ = clean_html(re.sub(r"<li[\s\S]*?</li>", " ", body, re.I))
        if not is_relevant(title, summ, fields, positions): continue
        jobs.append(make_job(name, title, link, summ, loc, inst))
    return jobs

def scrape_bioca(name, base, url, fields, positions):
    try: html = fetch_url(url)
    except Exception as e: print(f"✘ {name}: {e}",file=sys.stderr); return []
    jobs, seen = [], set()
    for href, raw in re.findall(r'href="(https://bioinformatics\.ca/jobs/[^"]+/)"[^>]*>([\s\S]*?)</a>', html, re.I):
        link = href.split("?")[0]; title = clean_html(raw)
        if not title or link in seen: continue
        seen.add(link)
        if not is_relevant(title, "bioinformatics postdoctoral", fields, positions): continue
        try:    detail = clean_html(fetch_url(link))
        except: detail = ""
        def lv(label, det=detail):
            stops = "Institution/Company|Location|Job Type|Description|Posted on|Keywords"
            m2 = re.search(rf"{re.escape(label)}:\s*(.*?)(?=\s*(?:{stops}):|$)", det, re.I|re.S)
            return re.sub(r"\s+"," ",m2.group(1)).strip(" ,") if m2 else ""
        jobs.append(make_job(name,title,link,lv("Description") or detail[:400],lv("Location"),lv("Institution/Company"),detail))
        if len(jobs)>=30: break
    return jobs

def scrape_jobsacuk(name, base, url, fields, positions, kw=""):
    q = quote_plus(kw or " ".join(f.replace("_"," ") for f in (fields or ["computational biology"])[:2]))
    url = f"https://www.jobs.ac.uk/search/?keywords={q}&sort=date&type=research"
    try: html = fetch_url(url)
    except Exception as e: print(f"✘ {name}: {e}",file=sys.stderr); return []
    jobs, seen = [], set()
    for m in re.finditer(r'<a[^>]+href="(/job/[^"]+)"[^>]*>\s*<h2[^>]*>([\s\S]*?)</h2>', html, re.I):
        title = clean_html(m.group(2))
        if len(title)<8: continue
        link = f"https://www.jobs.ac.uk{m.group(1).split('?')[0]}"
        if link in seen: continue
        seen.add(link)
        ctx = clean_html(html[m.start():m.start()+1000])
        if not is_relevant(title, ctx, fields, positions): continue
        lm = re.search(r"(?:Location|Place of work)[:\s]+([^\n<]{5,60})", ctx, re.I)
        im = re.search(r"(?:Employer|Institution)[:\s]+([^\n<]{5,80})", ctx, re.I)
        jobs.append(make_job(name, title, link, ctx[:400],
                             lm.group(1).strip() if lm else "",
                             im.group(1).strip() if im else ""))
        if len(jobs)>=40: break
    return jobs

def scrape_euraxess(name, base, url, fields, positions, kw=""):
    q = quote_plus(kw or " ".join(f.replace("_"," ") for f in (fields or ["computational biology"])[:2]))
    url2 = f"https://euraxess.ec.europa.eu/jobs/search?keywords={q}"
    try: html = fetch_url(url2)
    except Exception as e: print(f"✘ {name}: {e}",file=sys.stderr); return []
    jobs, seen = [], set()
    for m in re.finditer(r'<(?:h2|h3|h4)[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>([\s\S]*?)</a>', html, re.I):
        title = clean_html(m.group(2))
        if len(title)<10: continue
        link = urljoin("https://euraxess.ec.europa.eu", m.group(1).split("?")[0])
        if link in seen: continue
        seen.add(link)
        ctx = clean_html(html[m.start():m.start()+800])
        if not is_relevant(title, ctx, fields, positions): continue
        jobs.append(make_job(name, title, link, ctx[:400], find_country(ctx)))
        if len(jobs)>=30: break
    return jobs

def scrape_findapostdoc(name, base, url, fields, positions, kw=""):
    q = quote_plus(kw or " ".join(f.replace("_"," ") for f in (fields or ["computational biology"])[:2]))
    url2 = f"https://www.findapostdoc.com/search/?keywords={q}"
    try: html = fetch_url(url2)
    except Exception as e: print(f"✘ {name}: {e}",file=sys.stderr); return []
    jobs, seen = [], set()
    for m in re.finditer(r'href="(/jobs/[^"]+)"[^>]*>([\s\S]{10,150}?)</a>', html, re.I):
        title = clean_html(m.group(2))
        if len(title)<10: continue
        link = f"https://www.findapostdoc.com{m.group(1).split('?')[0]}"
        if link in seen: continue
        seen.add(link)
        ctx = clean_html(html[m.start():m.start()+700])
        if not is_relevant(title, ctx, fields, positions): continue
        jobs.append(make_job(name, title, link, ctx[:400], find_country(ctx)))
        if len(jobs)>=30: break
    return jobs

def scrape_generic(name, base, url, fields, positions, kw=""):
    try: html = fetch_url(url)
    except Exception as e: print(f"✘ {name}: {e}",file=sys.stderr); return []
    domain = base.split("//")[-1].split("/")[0].lstrip("www.")
    skip = re.compile(r'\b(home|about|contact|login|register|cookie|privacy|terms|news|blog|faq|help|sitemap|subscribe|menu)\b', re.I)
    jobs, seen = [], set()
    for m in re.finditer(r'<a[^>]+href="([^"#][^"]*)"[^>]*>\s*([\s\S]{10,200}?)\s*</a>', html, re.I):
        title = clean_html(m.group(2))
        if len(title)<10 or len(title)>200 or skip.search(title): continue
        link = urljoin(base, m.group(1))
        if domain not in link or link in seen: continue
        seen.add(link)
        ctx = clean_html(html[max(0,m.start()-150):m.end()+600])
        if not is_relevant(title, ctx, fields, positions): continue
        jobs.append(make_job(name, title, link, ctx[:400], find_country(ctx)))
        if len(jobs)>=30: break
    return jobs

SCRAPER_MAP = {
    "madgex": scrape_madgex, "bioca": scrape_bioca,
    "jobsacuk": scrape_jobsacuk, "euraxess": scrape_euraxess,
    "findapostdoc": scrape_findapostdoc, "generic": scrape_generic,
}

def build_url(src, fields, positions, kw):
    parts = ([kw] if kw else []) + [f.replace("_"," ") for f in fields[:2]]
    q = quote_plus(" ".join(parts) or "research postdoc")
    st = src.get("scrape_type","generic")
    if st == "madgex":
        if "nature.com"     in src.get("base",""): return f"https://www.nature.com/naturecareers/jobs/?keywords={q}&sort=Date"
        if "sciencecareers" in src.get("base",""): return f"https://jobs.sciencecareers.org/jobs/?keywords={q}&sort=Date"
        return src["url"]
    if st == "bioca":        return "https://bioinformatics.ca/job_types/postdoctoral/"
    if st == "jobsacuk":    return f"https://www.jobs.ac.uk/search/?keywords={q}&sort=date"
    if st == "euraxess":    return f"https://euraxess.ec.europa.eu/jobs/search?keywords={q}"
    if st == "findapostdoc":return f"https://www.findapostdoc.com/search/?keywords={q}"
    return src["url"]

# ── Scrape runner (pushes SSE events) ─────────────────────────────────────────
def run_scrape(fields=None, positions=None, kw="", country=None, src_ids=None):
    ensure_sources()
    sources = load_json(SOURCES_F, [])
    active  = [s for s in sources if s.get("status")=="active"
               and (not src_ids or s["id"] in src_ids)]
    cfg     = load_config()
    max_per = int(cfg.get("max_jobs_per_source", 50))
    total   = len(active)
    all_new, errors = [], []

    sse_push("scrape_start", {"total_sources": total, "message": f"Scraping {total} sources…"})

    for i, src in enumerate(active, 1):
        st  = src.get("scrape_type","generic")
        fn  = SCRAPER_MAP.get(st, scrape_generic)
        url = build_url(src, fields or [], positions or [], kw or "")
        sse_push("scrape_progress", {
            "current": i, "total": total,
            "source": src["name"],
            "pct": round(i/total*100),
        })
        print(f"  [{i}/{total}] {src['name']} …")
        try:
            found = fn(src["name"], src.get("base", src["url"]), url, fields or [], positions or [])
            if country and country.lower() != "all":
                found = [j for j in found if j.get("country","").lower() == country.lower()]
            all_new.extend(found[:max_per])
            sse_push("scrape_source_done", {"source": src["name"], "count": len(found)})
        except Exception as e:
            errors.append({"source": src["name"], "error": str(e)})
            sse_push("scrape_error", {"source": src["name"], "error": str(e)})
            print(f"  ✘ {e}", file=sys.stderr)

    existing  = load_json(JOBS_F, [])
    known     = {j["link"] for j in existing}
    truly_new = [j for j in all_new if j.get("link","") not in known]
    combined  = sorted(existing + truly_new, key=lambda j: j.get("date_added",""), reverse=True)[:5000]
    save_json(JOBS_F, combined)

    log = load_json(LOG_F, [])
    entry = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "total_scraped": len(all_new), "new_added": len(truly_new),
        "sources_checked": len(active), "errors": len(errors),
        "error_details": errors[:10],
    }
    log.insert(0, entry)
    save_json(LOG_F, log[:200])

    sse_push("scrape_done", {
        "total_scraped": len(all_new),
        "new_added": len(truly_new),
        "errors": len(errors),
        "message": f"Done — {len(truly_new)} new jobs added from {len(active)} sources",
    })
    print(f"  ✔ {len(truly_new)} new / {len(all_new)} total / {len(errors)} errors")
    return {"scraped": len(all_new), "new": len(truly_new), "errors": errors}

_scraping = False

def start_scheduler():
    def _loop():
        time.sleep(15)
        while True:
            cfg = load_config()
            if cfg.get("auto_scrape", True):
                global _scraping
                if not _scraping:
                    _scraping = True
                    try:    run_scrape()
                    except Exception as e: print(f"Scheduler error: {e}", file=sys.stderr)
                    finally: _scraping = False
            interval = max(int(cfg.get("auto_scrape_interval_minutes",180)),30)*60
            time.sleep(interval)
    threading.Thread(target=_loop, daemon=True, name="scheduler").start()

# ════════════════════════════════════════════════════════════
# Routes
# ════════════════════════════════════════════════════════════

@app.route("/")
def index():
    return send_from_directory(FRONTEND_DIR, "index.html")

@app.route("/<path:filename>")
def serve_file(filename):
    # Only serve known safe files (prevent path traversal)
    safe = {"index.html"}
    if filename not in safe:
        from flask import abort
        abort(404)
    return send_from_directory(FRONTEND_DIR, filename)

@app.route("/api/cache/size", methods=["GET"])
def cache_size():
    size = JOBS_F.stat().st_size if JOBS_F.exists() else 0
    return jsonify({"bytes": size, "mb": round(size/1024/1024, 2), "limit_mb": 10})

# ── SSE stream ────────────────────────────────────────────────────────────────
@app.route("/api/events")
def sse_stream():
    q = queue.Queue(maxsize=100)
    with _sse_lock:
        _sse_clients.append(q)
    def gen():
        try:
            yield f"data: {json.dumps({'type':'connected'})}\n\n"
            while True:
                try:
                    msg = q.get(timeout=25)
                    yield msg
                except queue.Empty:
                    yield ": heartbeat\n\n"   # keep-alive
        except GeneratorExit:
            pass
        finally:
            with _sse_lock:
                if q in _sse_clients:
                    _sse_clients.remove(q)
    return Response(stream_with_context(gen()),
                    mimetype="text/event-stream",
                    headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})

# ── Auth ──────────────────────────────────────────────────────────────────────
@app.route("/api/admin/login", methods=["POST"])
def admin_login():
    body = freq.get_json(silent=True) or {}
    email = (body.get("email") or "").strip()
    pw    = (body.get("password") or "").strip()
    if not email or not pw:
        return jsonify({"ok": False, "error": "Email and password required"}), 400
    if check_admin(email, pw):
        session["admin_logged_in"] = True
        session["admin_email"]     = email
        session.permanent = True
        return jsonify({"ok": True, "email": email})
    return jsonify({"ok": False, "error": "Invalid email or password"}), 401

@app.route("/api/admin/logout", methods=["POST"])
def admin_logout():
    session.clear()
    return jsonify({"ok": True})

@app.route("/api/admin/me", methods=["GET"])
def admin_me():
    if session.get("admin_logged_in"):
        return jsonify({"logged_in": True, "email": session.get("admin_email","")})
    return jsonify({"logged_in": False})

@app.route("/api/admin/change-password", methods=["POST"])
@admin_required
def change_password():
    body = freq.get_json(silent=True) or {}
    cur  = (body.get("current") or "").strip()
    new  = (body.get("new") or "").strip()
    if not cur or not new:
        return jsonify({"ok": False, "error": "Both current and new password required"}), 400
    a = load_admin()
    if hash_pw(cur) != a["password"]:
        return jsonify({"ok": False, "error": "Current password is wrong"}), 401
    if len(new) < 6:
        return jsonify({"ok": False, "error": "New password must be at least 6 characters"}), 400
    a["password"] = hash_pw(new)
    save_json(ADMIN_F, a)
    return jsonify({"ok": True})

# ── Config ────────────────────────────────────────────────────────────────────
@app.route("/api/config", methods=["GET"])
def get_config_route():
    cfg = load_config()
    safe = {k:v for k,v in cfg.items() if k != "smtp_password"}
    safe["smtp_configured"] = bool(cfg.get("smtp_password"))
    return jsonify(safe)

@app.route("/api/config", methods=["POST"])
@admin_required
def update_config():
    cfg = load_config()
    cfg.update(freq.get_json(silent=True) or {})
    save_config(cfg)
    return jsonify({"ok": True})

# ── Sources ───────────────────────────────────────────────────────────────────
@app.route("/api/sources", methods=["GET"])
def get_sources():
    ensure_sources()
    return jsonify(load_json(SOURCES_F, []))

@app.route("/api/sources/<sid>/toggle", methods=["POST"])
@admin_required
def toggle_source(sid):
    sources = load_json(SOURCES_F, [])
    for s in sources:
        if s["id"] == sid:
            s["status"] = "inactive" if s["status"]=="active" else "active"
            break
    save_json(SOURCES_F, sources)
    return jsonify({"ok": True})

# ── Jobs ──────────────────────────────────────────────────────────────────────
@app.route("/api/search", methods=["POST"])
def search_jobs():
    body      = freq.get_json(silent=True) or {}
    positions = body.get("positions") or []
    fields    = body.get("fields")    or []
    country   = (body.get("country") or "all").strip()
    kw        = (body.get("keywords") or "").strip()
    sort_by   = body.get("sort","date")
    limit     = min(int(body.get("count",50)),200)
    cache_only= bool(body.get("cache_only", False))

    if not cache_only:
        run_scrape(fields=fields, positions=positions, kw=kw,
                   country=country if country.lower()!="all" else None)

    jobs = load_json(JOBS_F, [])

    def ok(j):
        text = " ".join([j.get("job_title",""),j.get("summary",""),j.get("field","")]).lower()
        if fields and not any(any(re.search(p,text) for p in FIELDS.get(f,[])) for f in fields):
            return False
        if positions and not any(any(re.search(p,text) for p in POSITIONS.get(pos,[])) for pos in positions):
            if not any(j.get("position_type","")==pos for pos in positions):
                return False
        if country and country.lower()!="all" and j.get("country","").lower()!=country.lower():
            return False
        if kw and kw.lower() not in " ".join([j.get(k,"") for k in ("job_title","summary","institute","location","pi")]).lower():
            return False
        return True

    filtered = [j for j in jobs if ok(j)]
    if sort_by=="deadline": filtered.sort(key=lambda j: j.get("last_date","") or "9999-12-31")
    elif sort_by=="country":  filtered.sort(key=lambda j: j.get("country",""))
    elif sort_by=="institute":filtered.sort(key=lambda j: j.get("institute",""))
    else:                     filtered.sort(key=lambda j: j.get("date_added",""), reverse=True)
    return jsonify(filtered[:limit])

@app.route("/api/jobs/clear", methods=["POST"])
@admin_required
def clear_jobs():
    save_json(JOBS_F, [])
    sse_push("jobs_cleared", {"message":"Job cache cleared"})
    return jsonify({"ok": True})

@app.route("/api/scrape", methods=["POST"])
@admin_required
def manual_scrape():
    global _scraping
    if _scraping:
        return jsonify({"ok": False, "message": "Scrape already running"}), 409
    body = freq.get_json(silent=True) or {}
    def _do():
        global _scraping
        _scraping = True
        try:
            run_scrape(fields=body.get("fields"), positions=body.get("positions"),
                       kw=body.get("keywords",""), country=body.get("country"))
        finally:
            _scraping = False
    threading.Thread(target=_do, daemon=True, name="manual-scrape").start()
    return jsonify({"ok": True})

@app.route("/api/scrape/status", methods=["GET"])
def scrape_status():
    return jsonify({"running": _scraping})

@app.route("/api/scrape/log", methods=["GET"])
def scrape_log():
    return jsonify(load_json(LOG_F, []))

# ── Stats ─────────────────────────────────────────────────────────────────────
@app.route("/api/stats", methods=["GET"])
def get_stats():
    jobs    = load_json(JOBS_F,    [])
    sources = load_json(SOURCES_F, [])
    reqs    = load_json(REQS_F,    [])
    log     = load_json(LOG_F,     [])
    return jsonify({
        "total_jobs":       len(jobs),
        "active_sources":   sum(1 for s in sources if s.get("status")=="active"),
        "total_sources":    len(sources),
        "pending_requests": sum(1 for r in reqs  if r.get("status")=="pending"),
        "last_scrape":      log[0]["time"]      if log else None,
        "last_scrape_new":  log[0]["new_added"] if log else 0,
        "scraping":         _scraping,
    })

# ── Page requests ─────────────────────────────────────────────────────────────
@app.route("/api/requests", methods=["GET"])
@admin_required
def get_requests():
    return jsonify(load_json(REQS_F, []))

@app.route("/api/requests", methods=["POST"])
def submit_request():
    body = freq.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    url  = (body.get("url")  or "").strip()
    typ  = (body.get("source_type") or "").strip()
    if not name or not url or not typ:
        return jsonify({"error": "name, url and source_type are required"}), 400
    req = {
        "id": str(uuid.uuid4()), "name": name, "url": url,
        "source_type": typ, "country": body.get("country",""),
        "email": body.get("email",""), "notes": body.get("notes",""),
        "status": "pending",
        "submitted_at": datetime.now().isoformat(timespec="seconds"),
    }
    reqs = load_json(REQS_F, [])
    reqs.append(req)
    save_json(REQS_F, reqs)
    # Push real-time notification to admin
    sse_push("new_request", {
        "id": req["id"], "name": req["name"],
        "url": req["url"], "submitted_at": req["submitted_at"],
        "message": f"New source request from {req.get('email','anonymous')}: {req['name']}"
    })
    threading.Thread(target=mail_admin_new_req, args=(req,), daemon=True).start()
    return jsonify({"ok": True, "id": req["id"]})

@app.route("/api/requests/<rid>/approve", methods=["GET","POST"])
def approve_req(rid):
    # Allow both: clicking email link (GET, no session) or admin panel button (POST, session)
    if freq.method == "POST" and not session.get("admin_logged_in"):
        return jsonify({"error":"Unauthorized"}), 401
    reqs = load_json(REQS_F, [])
    req  = next((r for r in reqs if r["id"]==rid), None)
    if not req: return "<h2>Request not found.</h2>", 404
    req["status"] = "approved"
    save_json(REQS_F, reqs)
    sources = load_json(SOURCES_F, [])
    sources.append({"id":str(uuid.uuid4()),"name":req["name"],"url":req["url"],
                    "base":req["url"],"country":req.get("country",""),
                    "type":req.get("source_type",""),"scrape_type":"generic",
                    "status":"active","added":date.today().isoformat()})
    save_json(SOURCES_F, sources)
    sse_push("request_approved", {"id":rid,"name":req["name"]})
    threading.Thread(target=mail_requester, args=(req,True), daemon=True).start()
    base = load_config().get("server_url","http://localhost:5000")
    if freq.method == "GET":
        return f"""<!DOCTYPE html><html><body style='font-family:sans-serif;text-align:center;padding:80px 20px;background:#f0fdf4'>
        <div style='background:#fff;border-radius:16px;padding:40px;max-width:480px;margin:0 auto;box-shadow:0 4px 24px rgba(0,0,0,.08)'>
        <div style='font-size:48px;margin-bottom:16px'>✅</div>
        <h2 style='color:#059669;margin:0 0 8px'>Source Approved!</h2>
        <p style='color:#6b7280'><strong>{req['name']}</strong> has been added to the AcademiQ index.</p>
        <a href='{base}' style='display:inline-block;margin-top:24px;background:#7C3AED;color:#fff;padding:12px 28px;border-radius:8px;text-decoration:none;font-weight:600'>← Back to AcademiQ</a>
        </div></body></html>"""
    return jsonify({"ok": True})

@app.route("/api/requests/<rid>/reject", methods=["GET","POST"])
def reject_req(rid):
    if freq.method == "POST" and not session.get("admin_logged_in"):
        return jsonify({"error":"Unauthorized"}), 401
    reqs = load_json(REQS_F, [])
    req  = next((r for r in reqs if r["id"]==rid), None)
    if not req: return "<h2>Request not found.</h2>", 404
    req["status"] = "rejected"
    save_json(REQS_F, reqs)
    sse_push("request_rejected", {"id":rid,"name":req["name"]})
    threading.Thread(target=mail_requester, args=(req,False), daemon=True).start()
    base = load_config().get("server_url","http://localhost:5000")
    if freq.method == "GET":
        return f"""<!DOCTYPE html><html><body style='font-family:sans-serif;text-align:center;padding:80px 20px;background:#fef2f2'>
        <div style='background:#fff;border-radius:16px;padding:40px;max-width:480px;margin:0 auto;box-shadow:0 4px 24px rgba(0,0,0,.08)'>
        <div style='font-size:48px;margin-bottom:16px'>✗</div>
        <h2 style='color:#dc2626;margin:0 0 8px'>Source Rejected</h2>
        <p style='color:#6b7280'><strong>{req['name']}</strong> was not added.</p>
        <a href='{base}' style='display:inline-block;margin-top:24px;background:#7C3AED;color:#fff;padding:12px 28px;border-radius:8px;text-decoration:none;font-weight:600'>← Back to AcademiQ</a>
        </div></body></html>"""
    return jsonify({"ok": True})

# ── Email test ────────────────────────────────────────────────────────────────
@app.route("/api/test-email", methods=["POST"])
@admin_required
def test_email():
    cfg = load_config()
    to  = cfg.get("admin_email","")
    if not to: return jsonify({"ok":False,"error":"admin_email not set"}), 400
    ok, err = send_email(to,"✅ AcademiQ email test",
        """<!DOCTYPE html><html><body style='font-family:sans-serif;padding:24px'>
        <h2 style='color:#7C3AED'>✅ Email is working!</h2>
        <p>Your AcademiQ SMTP configuration is correct.</p>
        </body></html>""")
    return jsonify({"ok":ok,"error":err})

# ── Port + main ───────────────────────────────────────────────────────────────
def free_port(preferred):
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0: return preferred
    with socket.socket() as s:
        s.bind(("",0)); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        return s.getsockname()[1]

if __name__ == "__main__":
    ensure_sources()
    preferred = int(os.environ.get("PORT",5000))
    port      = free_port(preferred)
    if port != preferred: print(f"  ⚠  Port {preferred} busy → using {port}")
    url = f"http://localhost:{port}"
    cfg = load_config(); cfg["server_url"] = url; save_config(cfg)

    print("="*58)
    print(f"  AcademiQ v2  —  {url}")
    print("="*58)
    admin = load_admin()
    print(f"  Admin email : {admin['email']}")
    print(f"  Admin pass  : (set in data/admin.json or Settings)")
    print(f"  Default pw  : admin123  ← CHANGE THIS!")
    print()
    start_scheduler()
    import webbrowser
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)

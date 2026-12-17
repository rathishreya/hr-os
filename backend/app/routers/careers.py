"""Public careers pages — server-rendered HTML with schema.org JobPosting structured
data so Google for Jobs (and other crawlers) can index published roles automatically.

These routes are intentionally public (no /api prefix, no auth) and only expose jobs
whose status is 'published'.
"""
from __future__ import annotations

import html as _html
import json
import re
from datetime import date, datetime, timezone
from email.utils import format_datetime

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..config import settings
from ..database import get_db
from ..services import recruitment, resume_parser
from ..services.salary import canonicalize_salary, canonicalize_salary_list, parse_budget_ctc

router = APIRouter(tags=["careers"])

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Where a public applicant came from. The apply link carries a ?src= tag (e.g. the
# "Apply on LinkedIn" link is /careers/{id}/apply?src=linkedin) so an applicant lands
# in the pipeline already attributed to the channel that referred them. Whitelisted so
# a crafted query param can't inject an arbitrary source string into the data.
_KNOWN_SOURCES = {
    "careers", "linkedin", "indeed", "naukri", "referral",
    "google", "adzuna", "twitter", "facebook", "instagram",
}

# When True, salary/CTC is never exposed on any PUBLIC surface — the careers page chip + body,
# schema.org baseSalary, and the job-board feeds — even if a Budget/CTC is set. Internal recruiter
# views still show it. ("Hide salary while posting anywhere on all the links.")
HIDE_PUBLIC_SALARY = True


def _norm_source(src: str) -> str:
    s = (src or "").strip().lower()
    return s if s in _KNOWN_SOURCES else "careers"


# Applicant-entered compensation is free text ("12 LPA", "₹18", "1200000"). Stamp a ₹/LPA
# label on it so the Talent Pool / profile cards show a consistent currency for typed values,
# matching how the résumé extractor (_norm_money) formats parsed figures. India-centric: a
# single currency (INR ₹). Anything already carrying a currency token is left as-is.
_CTC_NUM_RE = re.compile(
    r"^\s*(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)\s*(lpa|lac|lakh|lakhs|cr|crore|l)?\s*$",
    re.IGNORECASE,
)


def _norm_applicant_ctc(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    # Already has an explicit currency token → trust the applicant's formatting.
    if re.search(r"₹|\brs\b|\binr\b", s, re.IGNORECASE):
        return s
    m = _CTC_NUM_RE.match(s)
    if not m:
        return s
    try:
        val = float(m.group(1).replace(",", ""))
    except ValueError:
        return s
    unit = (m.group(2) or "").lower()
    if unit in ("cr", "crore"):
        return f"₹{val:g} Cr"
    if unit in ("lpa", "lac", "lakh", "lakhs", "l"):
        return f"₹{val:g} LPA"
    # No unit: small numbers read as lakhs/annum, large absolute figures as plain ₹.
    if val >= 100000:
        return f"₹{val:,.0f}"
    return f"₹{val:g} LPA"


# Applicant gender (optional; "prefer not to say" keeps it inclusive). Stored in parsed.gender.
GENDER_OPTIONS = [
    ("", "Select…"),
    ("male", "Male"),
    ("female", "Female"),
    ("other", "Other"),
    ("prefer_not_to_say", "Prefer not to say"),
]

# Compensation currency. Number + currency are captured separately on the form, then combined.
# INR figures are read as LPA (lakhs/annum, the India-centric convention the rest of the app uses);
# every other currency is stored as an absolute annual figure with its symbol.
CURRENCY_OPTIONS = [
    ("INR", "₹ INR"),
    ("USD", "$ USD"),
    ("EUR", "€ EUR"),
    ("GBP", "£ GBP"),
    ("AED", "AED"),
    ("SGD", "S$ SGD"),
    ("AUD", "A$ AUD"),
    ("CAD", "C$ CAD"),
]
_CURRENCY_SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "SGD": "S$", "AUD": "A$", "CAD": "C$"}


def _gender_options(selected: str) -> str:
    sel = (selected or "").strip()
    return "".join(
        f'<option value="{_e(k)}"{" selected" if k == sel else ""}>{_e(label)}</option>'
        for k, label in GENDER_OPTIONS
    )


def _currency_options(selected: str) -> str:
    sel = (selected or "INR").strip().upper()
    return "".join(
        f'<option value="{_e(k)}"{" selected" if k == sel else ""}>{_e(label)}</option>'
        for k, label in CURRENCY_OPTIONS
    )


def _compose_ctc(amount: str, currency: str) -> str:
    """Combine the separate amount + currency form fields into one stored compensation string
    the talent pool / résumé extractor already understand (₹…LPA for INR, symbol+figure else)."""
    amt = (amount or "").strip()
    if not amt:
        return ""
    cur = (currency or "INR").strip().upper()
    if cur == "INR":
        return f"₹{amt} LPA"
    sym = _CURRENCY_SYMBOLS.get(cur, "")
    return f"{sym}{amt}" if sym else f"{amt} {cur}"


def _compose_phone(code: str, number: str) -> str:
    """Combine the country-code dropdown + number into one stored phone string ('+91 98765…')."""
    number = (number or "").strip()
    if not number:
        return ""
    code = (code or "").strip()
    # If the applicant already typed a leading '+<code>', don't double-prefix it.
    if number.startswith("+") or not code:
        return number
    return f"{code} {number}"


def _compose_location(city: str, country: str, pin: str) -> str:
    """Single-line location for the talent-pool 'Location' column from the split fields."""
    city, country, pin = (city or "").strip(), (country or "").strip(), (pin or "").strip()
    loc = ", ".join(p for p in [city, country] if p)
    return f"{loc} {pin}".strip() if pin else loc


def _published_titles(db: Session) -> list[str]:
    """Distinct published-role titles, for the general form's 'role you're interested in' list."""
    titles: list[str] = []
    seen: set[str] = set()
    for j in _published(db):
        hr = j.hiring_request
        title = (hr.position if hr and hr.position else j.title) or ""
        key = title.strip().lower()
        if title.strip() and key not in seen:
            seen.add(key)
            titles.append(title.strip())
    return titles


_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB cap on public résumé uploads


def _e(text) -> str:
    return _html.escape(str(text or ""))


def _cdata(text) -> str:
    """Wrap text in a CDATA section, neutralising any embedded ']]>' terminator."""
    return f"<![CDATA[{str(text or '').replace(']]>', ']]]]><![CDATA[>')}]]>"


def _base_url(request: Request) -> str:
    """Absolute origin used in feeds. Prefers the configured public URL (required by
    aggregators in prod); falls back to the request host for local previewing."""
    return settings.PUBLIC_BASE_URL or str(request.base_url).rstrip("/")


def _published(db: Session) -> list[models.Job]:
    return db.scalars(
        select(models.Job).where(models.Job.status == "published").order_by(models.Job.created_at.desc())
    ).all()


def _date_posted(job: models.Job) -> str:
    dt = job.created_at or datetime.now(timezone.utc)
    return dt.date().isoformat() if isinstance(dt, datetime) else str(dt)


def _valid_through(hr: models.HiringRequest) -> str | None:
    d = (hr.hiring_deadline or "").strip()
    return d if _DATE_RE.match(d) else None


# ── Lightweight, SAFE formatting subset (bold/italic/underline + nested bullets) ──
# Everything is HTML-escaped first, then only these known tokens become tags, so no
# user input can inject markup. Matches the editor toolbar in the frontend.
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_UNDER = re.compile(r"__(.+?)__")
_ITAL = re.compile(r"\*([^*\n]+?)\*")


def _fmt_inline(text: str) -> str:
    s = _e(text)
    s = _BOLD.sub(r"<strong>\1</strong>", s)
    s = _UNDER.sub(r"<u>\1</u>", s)
    s = _ITAL.sub(r"<em>\1</em>", s)
    return s


def _render_list(items) -> str:
    """Render a list of line-strings as a (one-level) nested <ul>. An item indented by
    2+ spaces nests under the previous top-level item; leading '- '/'* ' is stripped."""
    items = [str(i) for i in (items or []) if str(i).strip()]
    if not items:
        return ""
    out: list[str] = ["<ul>"]
    li_open = sub_open = False
    for it in items:
        indent = len(it) - len(it.lstrip())
        body = it.strip()
        if body[:2] in ("- ", "* "):
            body = body[2:].strip()
        content = _fmt_inline(body)
        if indent >= 2:
            if not sub_open:
                out.append("<ul>")
                sub_open = True
            out.append(f"<li>{content}</li>")
        else:
            if sub_open:
                out.append("</ul>")
                sub_open = False
            if li_open:
                out.append("</li>")
            out.append(f"<li>{content}")
            li_open = True
    if sub_open:
        out.append("</ul>")
    if li_open:
        out.append("</li>")
    out.append("</ul>")
    return "".join(out)


def _markdown_block(text: str) -> str:
    """Render free text: blank line = paragraph break, '- '/'* ' lines = bullets
    (2-space indent = sub-bullet), everything else = paragraph. Inline formatting applied."""
    out: list[str] = []
    depth = 0

    def close_to(target: int) -> None:
        nonlocal depth
        while depth > target:
            out.append("</ul>")
            depth -= 1

    for raw in str(text or "").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            close_to(0)
            continue
        m = re.match(r"^(\s*)[-*]\s+(.*)$", line)
        if m:
            want = 2 if len(m.group(1)) >= 2 else 1
            while depth < want:
                out.append("<ul>")
                depth += 1
            close_to(want)
            out.append(f"<li>{_fmt_inline(m.group(2).strip())}</li>")
        else:
            close_to(0)
            out.append(f"<p>{_fmt_inline(line.strip())}</p>")
    close_to(0)
    return "".join(out)


def _description_html(job: models.Job) -> str:
    # The recruiter's budget_ctc is the single source of truth for salary. Rewrite any salary
    # figure the AI baked into the body so it can never contradict the chip (or strip it when
    # no budget is set). Non-salary numbers (years, head-counts, %) are left untouched.
    hr = job.hiring_request
    # Passing an empty budget makes canonicalize_salary strip any salary figure from the copy.
    budget = "" if HIDE_PUBLIC_SALARY else ((hr.budget_ctc or "").strip() if hr else "")
    parts: list[str] = []
    if job.description:
        parts.append(_markdown_block(canonicalize_salary(job.description, budget)))

    def section(title: str, items) -> None:
        body = _render_list(canonicalize_salary_list(items, budget))
        if body:
            parts.append(f"<h3>{_e(title)}</h3>{body}")

    section("Responsibilities", job.responsibilities)
    section("Requirements", job.requirements)
    section("Benefits", job.benefits)
    # Opt-in: shown only when the recruiter added an About block to THIS job (no global fallback).
    about = (job.company_description or "").strip()
    if about:
        # Preserve paragraph/line breaks (the About block carries multi-line links).
        parts.append(f"<h3>About {_e(settings.COMPANY_NAME)}</h3><p>{_e(about).replace(chr(10), '<br>')}</p>")
    if job.culture:
        parts.append(f"<h3>Culture</h3><p>{_e(job.culture)}</p>")
    return "".join(parts)


def _job_posting_ld(job: models.Job) -> dict:
    hr = job.hiring_request
    ld: dict = {
        "@context": "https://schema.org/",
        "@type": "JobPosting",
        "title": job.title or (hr.position if hr else "Job"),
        "description": _description_html(job),
        "datePosted": _date_posted(job),
        "employmentType": "FULL_TIME",
        "hiringOrganization": {"@type": "Organization", "name": settings.COMPANY_NAME},
        "identifier": {"@type": "PropertyValue", "name": settings.COMPANY_NAME, "value": str(job.id)},
        "directApply": False,
    }
    if hr:
        valid = _valid_through(hr)
        if valid:
            ld["validThrough"] = valid
        ld["jobLocation"] = {
            "@type": "Place",
            "address": {
                "@type": "PostalAddress",
                "addressLocality": hr.location or "",
                "addressCountry": "IN",
            },
        }
        if (hr.work_mode or "").lower() == "remote":
            ld["jobLocationType"] = "TELECOMMUTE"
            ld["applicantLocationRequirements"] = {"@type": "Country", "name": "India"}
        # baseSalary derives from the SAME budget_ctc shown in the chip — never the AI estimate,
        # so Google for Jobs can't index a salary that differs from the visible page. Omitted
        # entirely when no budget is set (no fabricated figure).
        lo, hi = parse_budget_ctc(hr.budget_ctc or "")
        if lo and not HIDE_PUBLIC_SALARY:
            value: dict = {
                "@type": "QuantitativeValue",
                "minValue": lo,
                "unitText": "YEAR",
            }
            if hi and hi != lo:
                value["maxValue"] = hi
            ld["baseSalary"] = {
                "@type": "MonetaryAmount",
                "currency": "INR",
                "value": value,
            }
    return ld


def _ld_script(ld: dict) -> str:
    # Escape '<' to avoid breaking out of the <script> context.
    return json.dumps(ld, default=str).replace("<", "\\u003c")


_STYLE = """
:root{--brand:#7c3aed;--ink:#1f2430;--muted:#64748b;--line:#e2e8f0;--bg:#f6f7fb}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font-family:ui-sans-serif,system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;line-height:1.6}
.wrap{max-width:760px;margin:0 auto;padding:32px 20px 64px}
.top{display:flex;align-items:center;gap:10px;margin-bottom:28px}
.logo{width:38px;height:38px;border-radius:10px;background:linear-gradient(135deg,#7c3aed,#d946ef);
color:#fff;font-weight:800;display:flex;align-items:center;justify-content:center}
.card{background:#fff;border:1px solid var(--line);border-radius:18px;padding:28px;
box-shadow:0 1px 3px rgba(0,0,0,.05)}
h1{font-size:28px;margin:0 0 6px;letter-spacing:-.5px}
.sub{color:var(--muted);font-size:14px;margin:0 0 18px}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 8px}
.chip{font-size:12px;font-weight:600;background:#ede9fe;color:#6d28d9;border-radius:999px;padding:4px 12px}
.chip.alt{background:#f1f5f9;color:#475569}
h3{font-size:15px;margin:22px 0 8px}ul{margin:0;padding-left:20px}li{margin:4px 0}
p{margin:10px 0}.apply{display:inline-block;margin-top:24px;background:var(--brand);color:#fff;
text-decoration:none;font-weight:600;padding:12px 22px;border-radius:12px}
.apply:hover{background:#6d28d9}.foot{color:var(--muted);font-size:12px;margin-top:28px;text-align:center}
a.jobcard{display:block;text-decoration:none;color:inherit;margin-bottom:12px}
a.jobcard .card{transition:border-color .15s,box-shadow .15s}
a.jobcard:hover .card{border-color:#c4b5fd;box-shadow:0 4px 14px rgba(124,58,237,.08)}
.muted{color:var(--muted);font-size:13px}
.jobrow{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:12px;
transition:border-color .15s,box-shadow .15s}
.jobrow:hover{border-color:#c4b5fd;box-shadow:0 4px 14px rgba(124,58,237,.08)}
.rowtitle{font-size:18px;font-weight:600;color:var(--ink);text-decoration:none}
.rowtitle:hover{color:var(--brand)}
.applysm{flex-shrink:0;background:var(--brand);color:#fff;text-decoration:none;font-weight:600;
font-size:13px;padding:9px 18px;border-radius:10px;white-space:nowrap}
.applysm:hover{background:#6d28d9}
.field{margin:16px 0}
label.lbl{display:block;font-size:13px;font-weight:600;color:#334155;margin:0 0 6px}
label.lbl .req{color:#e11d48}
.hint{font-size:12px;color:var(--muted);margin:4px 0 0}
input.inp,textarea.inp,select.inp{width:100%;border:1px solid var(--line);border-radius:10px;padding:10px 12px;
font-size:14px;font-family:inherit;color:var(--ink);background:#fff;outline:none}
input.inp:focus,textarea.inp:focus,select.inp:focus{border-color:var(--brand);box-shadow:0 0 0 3px rgba(124,58,237,.12)}
input[type=file].inp{padding:8px}
textarea.inp{resize:vertical}
.row2{display:flex;gap:8px;align-items:stretch}
.row2 select.cur{flex:0 0 auto;width:auto;min-width:96px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}
@media(max-width:520px){.grid2{grid-template-columns:1fr}}
.err{background:#fef2f2;border:1px solid #fecaca;color:#b91c1c;border-radius:10px;padding:10px 12px;font-size:13px;margin:0 0 16px}
button.apply{border:0;cursor:pointer;font-size:15px}
.back{display:inline-block;margin-bottom:16px;color:var(--brand);text-decoration:none;font-size:13px;font-weight:600}
.back:hover{text-decoration:underline}
.success{width:46px;height:46px;border-radius:50%;background:#dcfce7;color:#16a34a;display:flex;
align-items:center;justify-content:center;font-size:24px;font-weight:800;margin:0 0 14px}
"""


def _page(title: str, body: str, head_extra: str = "") -> str:
    return f"""<!doctype html><html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)}</title><style>{_STYLE}</style>{head_extra}</head>
<body><div class="wrap">
<div class="top"><div class="logo">{_e((settings.COMPANY_NAME or 'H')[0])}</div>
<strong>{_e(settings.COMPANY_NAME)} — Careers</strong></div>
{body}
<div class="foot">Published via HR-OS · structured for Google for Jobs</div>
</div></body></html>"""


@router.get("/careers", response_class=HTMLResponse)
def careers_index(request: Request, db: Session = Depends(get_db)):
    jobs = _published(db)
    if not jobs:
        body = '<div class="card"><h1>No open roles right now</h1><p class="muted">Check back soon.</p></div>'
        return HTMLResponse(_page(f"Careers — {settings.COMPANY_NAME}", body))
    cards = []
    for j in jobs:
        hr = j.hiring_request
        meta = " · ".join(filter(None, [hr.location if hr else "", (hr.work_mode if hr else ""), hr.department if hr else ""]))
        cards.append(
            f'<div class="card jobrow">'
            f'<div style="min-width:0">'
            f'<a class="rowtitle" href="/careers/{j.id}">{_e(j.title or (hr.position if hr else "Role"))}</a>'
            f'<div class="muted" style="margin-top:4px">{_e(meta)}</div>'
            f'</div>'
            f'<a class="applysm" href="/careers/{j.id}/apply">Apply →</a>'
            f'</div>'
        )
    body = f'<h1 style="margin-bottom:18px">Open roles ({len(jobs)})</h1>{"".join(cards)}'
    return HTMLResponse(_page(f"Careers — {settings.COMPANY_NAME}", body))


@router.get("/careers/{job_id}.json")
def career_structured_data(job_id: int, db: Session = Depends(get_db)):
    """Raw JobPosting structured data (handy to test in Google's Rich Results tool).

    Declared BEFORE the HTML route so `/careers/5.json` matches here rather than being
    parsed as an int job_id by the page route.
    """
    job = db.get(models.Job, job_id)
    if not job or job.status != "published":
        return JSONResponse({"error": "not found or not published"}, status_code=404)
    return JSONResponse(_job_posting_ld(job))


# ───────────────────────── Free job-board distribution ──────────────────────
# A standard job feed (the de-facto "source/job" XML that Indeed, Adzuna, Jooble,
# Careerjet, Talent.com, Jora, WhatJobs … all ingest) + an RSS mirror + a sitemap.
# Register the feed URL once with each free aggregator and they crawl it on a
# schedule — no paid API, no ToS-violating bots. See GET /api/distribution/channels.

def _salary_text(hr: models.HiringRequest | None) -> str:
    # Job-board feeds get the SAME salary as the page chip — the recruiter's budget_ctc — so an
    # aggregator never advertises a different figure. (The AI suggested_salary is advisory only.)
    if not hr or HIDE_PUBLIC_SALARY:
        return ""
    return (hr.budget_ctc or "").strip()


def _job_xml(job: models.Job, base: str) -> str:
    hr = job.hiring_request
    title = job.title or (hr.position if hr else "Role")
    url = f"{base}/careers/{job.id}"
    location = (hr.location if hr else "") or ""
    remote = "Yes" if hr and (hr.work_mode or "").lower() == "remote" else "No"
    exp = ""
    if hr and (hr.yoe_min or hr.yoe_max):
        exp = f"{int(hr.yoe_min or 0)}-{int(hr.yoe_max or 0)} years"
    fields = {
        "title": title,
        "date": format_datetime(job.created_at or datetime.now(timezone.utc)),
        "referencenumber": str(job.id),
        "requisitionid": str(job.id),
        "url": url,
        "company": settings.COMPANY_NAME,
        "city": location,
        "country": settings.COMPANY_COUNTRY,
        "description": _description_html(job),
        "salary": _salary_text(hr),
        "jobtype": "fulltime",
        "category": (hr.department if hr else "") or "",
        "remote": remote,
        "experience": exp,
        "applyurl": url,
    }
    inner = "".join(f"<{k}>{_cdata(v)}</{k}>" for k, v in fields.items() if v != "")
    return f"<job>{inner}</job>"


@router.get("/careers/feed.xml")
def jobs_feed(request: Request, db: Session = Depends(get_db)):
    """Standard aggregator XML feed of all published roles (Indeed/Adzuna/Jooble/…)."""
    base = _base_url(request)
    jobs = _published(db)
    body = "".join(_job_xml(j, base) for j in jobs)
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n<source>'
        f"<publisher>{_cdata(settings.COMPANY_NAME)}</publisher>"
        f"<publisherurl>{_cdata(settings.COMPANY_WEBSITE or base)}</publisherurl>"
        f"<lastBuildDate>{_cdata(format_datetime(datetime.now(timezone.utc)))}</lastBuildDate>"
        f"{body}</source>"
    )
    return Response(content=xml, media_type="application/xml")


@router.get("/careers/rss.xml")
def jobs_rss(request: Request, db: Session = Depends(get_db)):
    """RSS 2.0 mirror of the job feed (for readers / boards that prefer RSS)."""
    base = _base_url(request)
    items = []
    for j in _published(db):
        hr = j.hiring_request
        link = f"{base}/careers/{j.id}"
        items.append(
            "<item>"
            f"<title>{_cdata(j.title or (hr.position if hr else 'Role'))}</title>"
            f"<link>{_e(link)}</link>"
            f'<guid isPermaLink="true">{_e(link)}</guid>'
            f"<pubDate>{_e(format_datetime(j.created_at or datetime.now(timezone.utc)))}</pubDate>"
            f"<description>{_cdata(_description_html(j))}</description>"
            "</item>"
        )
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n<rss version="2.0"><channel>'
        f"<title>{_cdata(settings.COMPANY_NAME + ' — Careers')}</title>"
        f"<link>{_e(base + '/careers')}</link>"
        f"<description>{_cdata('Open roles at ' + settings.COMPANY_NAME)}</description>"
        f"<lastBuildDate>{_e(format_datetime(datetime.now(timezone.utc)))}</lastBuildDate>"
        f"{''.join(items)}</channel></rss>"
    )
    return Response(content=xml, media_type="application/rss+xml")


@router.get("/careers/sitemap.xml")
def careers_sitemap(request: Request, db: Session = Depends(get_db)):
    """Sitemap of careers pages — submit in Google Search Console so Google for Jobs
    (and Indeed's crawler) discover new roles fast."""
    base = _base_url(request)
    urls = [f"<url><loc>{_e(base)}/careers</loc><changefreq>daily</changefreq></url>"]
    for j in _published(db):
        urls.append(
            f"<url><loc>{_e(base)}/careers/{j.id}</loc>"
            f"<lastmod>{_e(_date_posted(j))}</lastmod></url>"
        )
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{''.join(urls)}</urlset>"
    )
    return Response(content=xml, media_type="application/xml")


def _channels(base: str) -> list[dict]:
    feed = f"{base}/careers/feed.xml"
    rss = f"{base}/careers/rss.xml"
    sitemap = f"{base}/careers/sitemap.xml"
    careers = f"{base}/careers"
    return [
        {
            "key": "google_jobs", "name": "Google for Jobs", "free": True,
            "method": "Structured data (JSON-LD)", "auto": True, "needs": "careers page",
            "submit_url": "https://search.google.com/search-console",
            "submit_value": sitemap,
            "note": "Already wired — every published role carries schema.org JobPosting data. "
                    "Submit the sitemap in Search Console so Google indexes new roles within hours.",
        },
        {
            "key": "indeed", "name": "Indeed", "free": True,
            "method": "Crawls your public careers site", "auto": True, "needs": "careers page",
            "submit_url": "https://www.indeed.com/hire/free-job-posting",
            "submit_value": careers,
            "note": "Indeed still scrapes public career sites for free (their free single-source "
                    "XML feed retires 2026). Keep the careers page public and roles appear organically.",
        },
        {
            "key": "adzuna", "name": "Adzuna", "free": True,
            "method": "Free organic XML feed", "auto": False, "needs": "feed",
            "submit_url": "https://www.adzuna.com/hire",
            "submit_value": feed,
            "note": "Adzuna advertises your organic jobs for free from an XML feed. Send them this feed URL.",
        },
        {
            "key": "jooble", "name": "Jooble", "free": True,
            "method": "Free publisher XML feed", "auto": False, "needs": "feed",
            "submit_url": "https://jooble.org/employers",
            "submit_value": feed,
            "note": "Apply to Jooble's publisher program and register this feed URL.",
        },
        {
            "key": "careerjet", "name": "Careerjet", "free": True,
            "method": "Free publisher XML feed", "auto": False, "needs": "feed",
            "submit_url": "https://www.careerjet.com/partners/",
            "submit_value": feed,
            "note": "Careerjet aggregates partner feeds for free — register this feed URL.",
        },
        {
            "key": "talent", "name": "Talent.com", "free": True,
            "method": "Free organic XML feed", "auto": False, "needs": "feed",
            "submit_url": "https://www.talent.com/employers",
            "submit_value": feed,
            "note": "Submit this feed URL for free organic listings (sponsored slots are optional/paid).",
        },
        {
            "key": "jora", "name": "Jora", "free": True,
            "method": "Free job posting / feed", "auto": False, "needs": "feed",
            "submit_url": "https://employer.jora.com/",
            "submit_value": feed,
            "note": "Jora (SEEK) offers free postings; for bulk, register this feed URL.",
        },
        {
            "key": "whatjobs", "name": "WhatJobs", "free": True,
            "method": "Free publisher XML feed", "auto": False, "needs": "feed",
            "submit_url": "https://www.whatjobs.com/employer",
            "submit_value": feed,
            "note": "Register this feed URL with WhatJobs' free organic program.",
        },
    ]


@router.get("/api/distribution/channels")
def distribution_channels(request: Request, db: Session = Depends(get_db)):
    """Everything the UI needs to distribute roles for free: the feed/sitemap URLs and
    the list of free aggregators with where to register them."""
    base = _base_url(request)
    jobs = _published(db)
    is_public = bool(settings.PUBLIC_BASE_URL) or not (
        "localhost" in base or "127.0.0.1" in base
    )
    roles = []
    for j in jobs:
        hr = j.hiring_request
        roles.append({
            "id": j.id,
            "hiring_request_id": j.hiring_request_id,
            "title": j.title or (hr.position if hr else "Role"),
            "location": (hr.location if hr else "") or "",
            "work_mode": (hr.work_mode if hr else "") or "",
            "department": (hr.department if hr else "") or "",
            "url": f"{base}/careers/{j.id}",
            "json_url": f"{base}/careers/{j.id}.json",
            "date_posted": _date_posted(j),
            "distribution": j.distribution or {},
        })
    return {
        "base_url": base,
        "is_public": is_public,
        "company": settings.COMPANY_NAME,
        "published_count": len(jobs),
        "feeds": {
            "careers": f"{base}/careers",
            "apply": f"{base}/careers/apply",
            "xml": f"{base}/careers/feed.xml",
            "rss": f"{base}/careers/rss.xml",
            "sitemap": f"{base}/careers/sitemap.xml",
        },
        "roles": roles,
        "channels": _channels(base),
    }


# ───────────────────────── Public job application form ──────────────────────
# "Apply now" → a public, no-auth form that creates a Candidate + Application
# (auto-scored, source="careers") so the applicant lands directly in that job's
# pipeline in the portal. `/careers/{id}/apply` is two-segment so it never clashes
# with the single-segment `/careers/{job_id}` catch-all below.
_NOT_OPEN = ('<div class="card"><h1>Role not found</h1>'
             '<p class="muted">This role isn\'t accepting applications.</p>'
             '<a class="apply" href="/careers">View open roles</a></div>')


def _question_fields(hr: models.HiringRequest | None, v: dict) -> str:
    """Render the role's extra application questions as form fields, prefilled on re-render."""
    questions = (hr.application_questions if hr else None) or []
    if not questions:
        return ""
    parts = ['<div style="border-top:1px solid var(--line);margin:24px 0 4px;padding-top:8px"></div>']
    for q in questions:
        qid = str(q.get("id") or "")
        if not qid:
            continue
        label = _e(q.get("label"))
        req = ' <span class="req">*</span>' if q.get("required") else ""
        name = f"aq_{_e(qid)}"
        prev = _e(v.get(f"aq_{qid}"))
        if q.get("type") == "text":
            ctrl = f'<input class="inp" name="{name}" value="{prev}"{" required" if q.get("required") else ""}>'
        else:
            ctrl = f'<textarea class="inp" name="{name}" rows="4"{" required" if q.get("required") else ""}>{prev}</textarea>'
        parts.append(f'<div class="field"><label class="lbl">{label}{req}</label>{ctrl}</div>')
    return "".join(parts)


APPLICANT_SOURCES = ["direct", "referral", "internal"]


def _source_options(selected: str) -> str:
    sel = selected if selected in APPLICANT_SOURCES else "direct"
    labels = {"direct": "Direct", "referral": "Referral", "internal": "Internal"}
    return "".join(
        f'<option value="{k}"{" selected" if k == sel else ""}>{labels[k]}</option>' for k in APPLICANT_SOURCES
    )


def _gender_field(v: dict, *, required: bool = False) -> str:
    req = ' <span class="req">*</span>' if required else ""
    req_attr = " required" if required else ""
    return (
        f'<div class="field"><label class="lbl">Gender{req}</label>'
        f'<select class="inp" name="gender"{req_attr}>{_gender_options(v.get("gender"))}</select></div>'
    )


# Common dialling codes for the phone country-code dropdown (India default).
_PHONE_CODES = ["+91", "+1", "+44", "+971", "+65", "+61", "+49", "+33", "+81", "+86",
                "+92", "+880", "+960", "+977", "+94", "+27", "+55", "+7", "+62", "+63"]


def _phone_code_options(selected: str) -> str:
    sel = selected if selected in _PHONE_CODES else "+91"
    return "".join(
        f'<option value="{c}"{" selected" if c == sel else ""}>{c}</option>' for c in _PHONE_CODES
    )


def _phone_field(v: dict) -> str:
    return (
        '<div class="field"><label class="lbl">Phone <span class="req">*</span></label>'
        '<div class="row2">'
        f'<select class="inp cur" name="phone_code">{_phone_code_options(v.get("phone_code"))}</select>'
        f'<input class="inp" type="tel" name="phone" value="{_e(v.get("phone"))}" placeholder="phone number" required>'
        '</div></div>'
    )


def _linkedin_field(v: dict) -> str:
    """Asked here rather than on the onboarding form, because onboarding wants it on day one and
    by then nobody wants to chase a link the applicant already had to hand. Optional: a good
    candidate without a LinkedIn profile should not be stopped at the door."""
    return (
        '<div class="field"><label class="lbl">LinkedIn profile</label>'
        # NOT type="url": the browser then refuses "linkedin.com/in/asha" and blocks the whole
        # application over a missing "https://", which is not a reason to lose a candidate.
        f'<input class="inp" type="text" name="linkedin" value="{_e(v.get("linkedin"))}" '
        'placeholder="linkedin.com/in/your-profile"></div>'
    )


def _location_fields(v: dict) -> str:
    """City / Country / PIN — captured separately, combined into one stored Location."""
    return (
        '<div class="grid2">'
        '<div class="field"><label class="lbl">City <span class="req">*</span></label>'
        f'<input class="inp" name="city" value="{_e(v.get("city"))}" placeholder="e.g. Bengaluru" required></div>'
        '<div class="field"><label class="lbl">Country <span class="req">*</span></label>'
        f'<input class="inp" name="country" value="{_e(v.get("country"))}" placeholder="e.g. India" required></div>'
        '</div>'
        '<div class="field"><label class="lbl">PIN / Postal code</label>'
        f'<input class="inp" name="pin" value="{_e(v.get("pin"))}" placeholder="e.g. 560001"></div>'
    )


def _comp_field(label: str, name: str, v: dict, *, required: bool) -> str:
    """One compensation control: a currency dropdown + a numeric amount."""
    req = ' <span class="req">*</span>' if required else ""
    req_attr = " required" if required else ""
    return (
        f'<div class="field"><label class="lbl">{label}{req}</label>'
        '<div class="row2">'
        f'<select class="inp cur" name="{name}_currency">{_currency_options(v.get(name + "_currency"))}</select>'
        f'<input class="inp" type="number" min="0" step="any" name="{name}_amount" '
        f'value="{_e(v.get(name + "_amount"))}" placeholder="e.g. 12"{req_attr}></div>'
        '<p class="hint">For INR, enter the figure in LPA (lakhs per annum).</p></div>'
    )


def _apply_form(job: models.Job, *, values: dict | None = None, error: str = "", src: str = "") -> str:
    hr = job.hiring_request
    title = job.title or (hr.position if hr else "Role")
    v = values or {}
    err_html = f'<div class="err">{_e(error)}</div>' if error else ""
    norm_src = _norm_source(src)
    src_field = f'<input type="hidden" name="src" value="{_e(norm_src)}">' if norm_src != "careers" else ""
    body = (
        f'<a class="back" href="/careers/{job.id}">&larr; Back to role</a>'
        f'<div class="card"><h1>Apply: {_e(title)}</h1>'
        f'<p class="sub">{_e(settings.COMPANY_NAME)}</p>{err_html}'
        f'<form method="post" action="/careers/{job.id}/apply" enctype="multipart/form-data">{src_field}'
        f'<div class="field"><label class="lbl">Full name <span class="req">*</span></label>'
        f'<input class="inp" name="name" value="{_e(v.get("name"))}" required></div>'
        f'<div class="field"><label class="lbl">Email <span class="req">*</span></label>'
        f'<input class="inp" type="email" name="email" value="{_e(v.get("email"))}" required></div>'
        f'{_phone_field(v)}'
        f'{_linkedin_field(v)}'
        f'{_gender_field(v, required=True)}'
        f'{_location_fields(v)}'
        f'{_comp_field("Current Annual Total Compensation", "current_ctc", v, required=True)}'
        f'{_comp_field("Expected Annual Total Compensation", "expected_ctc", v, required=True)}'
        f'<div class="field"><label class="lbl">Notice Period (Days) <span class="req">*</span></label>'
        f'<input class="inp" type="number" min="0" name="notice_period" value="{_e(v.get("notice_period"))}" placeholder="e.g. 30" required></div>'
        f'<div class="field"><label class="lbl">Source <span class="req">*</span></label>'
        f'<select class="inp" name="source_choice">{_source_options(v.get("source_choice") or "direct")}</select></div>'
        f'<div class="field"><label class="lbl">Resume</label>'
        f'<input class="inp" type="file" name="file" accept=".pdf,.docx,.doc,.txt">'
        f'<p class="hint">PDF, DOCX or TXT — we parse it automatically to match you to the role.</p></div>'
        f'<div class="field"><label class="lbl">Or paste your resume / a short note</label>'
        f'<textarea class="inp" name="resume_text" rows="6">{_e(v.get("resume_text"))}</textarea></div>'
        f'{_question_fields(hr, v)}'
        f'<div class="field" style="flex-direction:row;align-items:flex-start;gap:8px">'
        f'<input type="checkbox" name="consent" id="consent" required style="margin-top:4px">'
        f'<label for="consent" class="hint" style="margin:0">I consent to {_e(settings.COMPANY_NAME)} storing and reviewing my application '
        f'and resume, and to my data being processed by AI tools for screening. *</label></div>'
        f'<button class="apply" type="submit">Submit application</button>'
        f'</form></div>'
    )
    return _page(f"Apply — {title} · {settings.COMPANY_NAME}", body)


@router.get("/careers/{job_id}/apply", response_class=HTMLResponse)
def apply_form(job_id: int, src: str = "", db: Session = Depends(get_db)):
    job = db.get(models.Job, job_id)
    if not job or job.status != "published":
        return HTMLResponse(_page("Not found", _NOT_OPEN), status_code=404)
    return HTMLResponse(_apply_form(job, src=src))


@router.post("/careers/{job_id}/apply", response_class=HTMLResponse)
async def submit_application(
    job_id: int,
    request: Request,
    name: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    phone_code: str = Form("+91"),
    gender: str = Form(""),
    city: str = Form(""),
    country: str = Form(""),
    pin: str = Form(""),
    linkedin: str = Form(""),
    resume_text: str = Form(""),
    current_ctc_amount: str = Form(""),
    current_ctc_currency: str = Form("INR"),
    expected_ctc_amount: str = Form(""),
    expected_ctc_currency: str = Form("INR"),
    notice_period: str = Form(""),
    source_choice: str = Form("direct"),
    src: str = Form(""),
    file: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    job = db.get(models.Job, job_id)
    if not job or job.status != "published":
        return HTMLResponse(_page("Not found", _NOT_OPEN), status_code=404)
    hr = job.hiring_request
    current_ctc = _compose_ctc(current_ctc_amount, current_ctc_currency)
    expected_ctc = _compose_ctc(expected_ctc_amount, expected_ctc_currency)
    full_phone = _compose_phone(phone_code, phone)
    values = {
        "name": name, "email": email, "phone": phone, "phone_code": phone_code, "gender": gender,
        "city": city, "country": country, "pin": pin, "linkedin": linkedin, "resume_text": resume_text,
        "current_ctc_amount": current_ctc_amount, "current_ctc_currency": current_ctc_currency,
        "expected_ctc_amount": expected_ctc_amount, "expected_ctc_currency": expected_ctc_currency,
        "notice_period": notice_period, "source_choice": source_choice,
    }

    # Collect answers to the role's extra application questions from the multipart form.
    form = await request.form()
    answers: list[dict] = []
    missing_required = False
    for q in (hr.application_questions if hr else None) or []:
        qid = str(q.get("id") or "")
        if not qid:
            continue
        raw = form.get(f"aq_{qid}")
        ans = (raw if isinstance(raw, str) else "").strip()
        values[f"aq_{qid}"] = ans
        if q.get("required") and not ans:
            missing_required = True
        answers.append({"id": qid, "label": q.get("label") or "", "answer": ans})

    if not name.strip() or not email.strip():
        return HTMLResponse(_apply_form(job, values=values, error="Please enter your name and email.", src=src), status_code=400)
    if not phone.strip():
        return HTMLResponse(_apply_form(job, values=values, error="Please enter your phone number.", src=src), status_code=400)
    if not gender.strip():
        return HTMLResponse(_apply_form(job, values=values, error="Please select your gender.", src=src), status_code=400)
    if not city.strip() or not country.strip():
        return HTMLResponse(_apply_form(job, values=values, error="Please enter your city and country.", src=src), status_code=400)
    if not current_ctc_amount.strip() or not expected_ctc_amount.strip() or not notice_period.strip():
        return HTMLResponse(_apply_form(job, values=values, error="Please fill current & expected compensation and notice period.", src=src), status_code=400)
    if missing_required:
        return HTMLResponse(_apply_form(job, values=values, error="Please answer all required questions.", src=src), status_code=400)

    # The applicant-declared source (direct / referral / internal); falls back to the channel tag.
    chosen_source = source_choice if source_choice in APPLICANT_SOURCES else _norm_source(src)

    file_bytes = None
    filename = mime = ""
    text = resume_text or ""
    if file is not None and file.filename:
        # Public, unauthenticated endpoint — bound the read so an oversized upload can't
        # exhaust memory. Read one byte past the cap to detect (without loading) overflow.
        file_bytes = file.file.read(_MAX_UPLOAD_BYTES + 1)
        if len(file_bytes) > _MAX_UPLOAD_BYTES:
            return HTMLResponse(
                _apply_form(job, values=values, error="Resume file is too large (max 10 MB).", src=src),
                status_code=400,
            )
        filename = file.filename
        mime = file.content_type or ""
        extracted = resume_parser.extract_text(filename, file_bytes)
        if extracted.strip():
            text = extracted

    # Public, unauthenticated endpoint — never surface a raw 500 to an applicant if parsing
    # or scoring chokes on an odd résumé; roll back and show a friendly retry instead.
    try:
        cand = recruitment.ingest_candidate(
            db, name=name.strip(), email=email.strip(), phone=full_phone,
            source=chosen_source, resume_text=text,
            file_bytes=file_bytes, filename=filename, mime=mime,
        )
        # Persist the applicant-entered compensation & notice into the parsed fields the talent
        # pool / pipeline read (reassign so SQLAlchemy detects the JSON change).
        cand.parsed = {
            **(cand.parsed or {}),
            "current_ctc": _norm_applicant_ctc(current_ctc),
            "salary_expectation": _norm_applicant_ctc(expected_ctc),
            "notice_period": notice_period.strip(),
            "gender": gender.strip(),
            "city": city.strip(),
            "country": country.strip(),
            "pin": pin.strip(),
            # Only overwrite when they typed one: an empty box must not erase a
            # profile the resume parser already found.
            **({"linkedin": linkedin.strip()} if linkedin.strip() else {}),
            "location": _compose_location(city, country, pin) or (cand.parsed or {}).get("location") or "",
        }
        # "Applied by" for a public application = the channel they came through (Careers,
        # Referral, LinkedIn, ...), since the candidate applied themselves.
        app = recruitment.apply_candidate(
            db, cand, hr, auto_score=True, applied_by=(chosen_source or "careers").replace("_", " ").title(),
        )
        if answers:
            app.application_answers = answers
        db.commit()
    except Exception:
        db.rollback()
        return HTMLResponse(
            _apply_form(job, values=values, error="Something went wrong submitting your application — please try again.", src=src),
            status_code=500,
        )

    title = job.title or (hr.position if hr else "the role")
    thanks = (
        '<div class="card"><div class="success">&#10003;</div>'
        '<h1>Application received</h1>'
        f'<p class="sub">Thanks, {_e(name.strip())} — your application for <strong>{_e(title)}</strong> '
        f'at {_e(settings.COMPANY_NAME)} has been submitted.</p>'
        f'<p class="muted">Our team will review it and reach out at {_e(email.strip())}.</p>'
        '<a class="apply" href="/careers">View other open roles</a></div>'
    )
    return HTMLResponse(_page(f"Application received — {settings.COMPANY_NAME}", thanks))


# ──────────────── General (non-role) talent-pool application form ────────────
# A public form NOT tied to any job: it builds the talent pool directly. Submitting
# creates a Candidate (source="careers") with NO Application — recruiters then match
# them to roles from the portal. The same form is meant to live on the EZ careers page.
# Declared BEFORE the /careers/{job_id} int catch-all so "apply" isn't parsed as a job id
# (mirrors how /careers/{job_id}/apply is a separate two-segment route).
def _role_datalist(roles: list[str] | None) -> str:
    opts = "".join(f'<option value="{_e(t)}">' for t in (roles or []))
    return f'<datalist id="role_list">{opts}</datalist>'


def _general_apply_form(*, values: dict | None = None, error: str = "", src: str = "", roles: list[str] | None = None) -> str:
    v = values or {}
    err_html = f'<div class="err">{_e(error)}</div>' if error else ""
    norm_src = _norm_source(src)
    src_field = f'<input type="hidden" name="src" value="{_e(norm_src)}">' if norm_src != "careers" else ""
    body = (
        f'<a class="back" href="/careers">&larr; Back to open roles</a>'
        f'<div class="card"><h1>Join our talent pool</h1>'
        f'<p class="sub">Not seeing the right role at {_e(settings.COMPANY_NAME)}? Share your details and résumé and '
        f'our team will reach out when something matches.</p>{err_html}'
        f'<form method="post" action="/careers/apply" enctype="multipart/form-data">{src_field}'
        f'<div class="field"><label class="lbl">Full name <span class="req">*</span></label>'
        f'<input class="inp" name="name" value="{_e(v.get("name"))}" required></div>'
        f'<div class="field"><label class="lbl">Email <span class="req">*</span></label>'
        f'<input class="inp" type="email" name="email" value="{_e(v.get("email"))}" required></div>'
        f'{_phone_field(v)}'
        f'{_linkedin_field(v)}'
        f'{_gender_field(v, required=True)}'
        f'<div class="field"><label class="lbl">Role you&rsquo;re interested in</label>'
        f'<input class="inp" name="desired_role" list="role_list" value="{_e(v.get("desired_role"))}" '
        f'placeholder="Pick an open role or type your own">'
        f'{_role_datalist(roles)}'
        f'<p class="hint">Optional — choose from our open roles or tell us the kind of role you want.</p></div>'
        f'{_location_fields(v)}'
        f'{_comp_field("Current Annual Total Compensation", "current_ctc", v, required=True)}'
        f'{_comp_field("Expected Annual Total Compensation", "expected_ctc", v, required=True)}'
        f'<div class="field"><label class="lbl">Notice Period (Days) <span class="req">*</span></label>'
        f'<input class="inp" type="number" min="0" name="notice_period" value="{_e(v.get("notice_period"))}" placeholder="e.g. 30" required></div>'
        f'<div class="field"><label class="lbl">Résumé <span class="req">*</span></label>'
        f'<input class="inp" type="file" name="file" accept=".pdf,.docx,.doc,.txt">'
        f'<p class="hint">PDF, DOCX or TXT — we parse it automatically so recruiters can match you to open roles. '
        f'Attach a file <strong>or</strong> paste your details below.</p></div>'
        f'<div class="field"><label class="lbl">Or paste your résumé / a short note</label>'
        f'<textarea class="inp" name="resume_text" rows="6">{_e(v.get("resume_text"))}</textarea></div>'
        f'<div class="field" style="flex-direction:row;align-items:flex-start;gap:8px">'
        f'<input type="checkbox" name="consent" id="consent" required style="margin-top:4px">'
        f'<label for="consent" class="hint" style="margin:0">I consent to {_e(settings.COMPANY_NAME)} storing and reviewing my application '
        f'and résumé, and to my data being processed by AI tools for screening. *</label></div>'
        f'<button class="apply" type="submit">Join talent pool</button>'
        f'</form></div>'
    )
    return _page(f"Join our talent pool — {settings.COMPANY_NAME}", body)


@router.get("/careers/apply", response_class=HTMLResponse)
def general_apply_form(src: str = "", db: Session = Depends(get_db)):
    return HTMLResponse(_general_apply_form(src=src, roles=_published_titles(db)))


@router.post("/careers/apply", response_class=HTMLResponse)
async def submit_general_application(
    request: Request,
    name: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    phone_code: str = Form("+91"),
    gender: str = Form(""),
    desired_role: str = Form(""),
    city: str = Form(""),
    country: str = Form(""),
    pin: str = Form(""),
    linkedin: str = Form(""),
    resume_text: str = Form(""),
    current_ctc_amount: str = Form(""),
    current_ctc_currency: str = Form("INR"),
    expected_ctc_amount: str = Form(""),
    expected_ctc_currency: str = Form("INR"),
    notice_period: str = Form(""),
    src: str = Form(""),
    file: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    roles = _published_titles(db)
    current_ctc = _compose_ctc(current_ctc_amount, current_ctc_currency)
    expected_ctc = _compose_ctc(expected_ctc_amount, expected_ctc_currency)
    full_phone = _compose_phone(phone_code, phone)
    values = {
        "name": name, "email": email, "phone": phone, "phone_code": phone_code, "gender": gender,
        "desired_role": desired_role, "city": city, "country": country, "pin": pin, "linkedin": linkedin,
        "resume_text": resume_text,
        "current_ctc_amount": current_ctc_amount, "current_ctc_currency": current_ctc_currency,
        "expected_ctc_amount": expected_ctc_amount, "expected_ctc_currency": expected_ctc_currency,
        "notice_period": notice_period,
    }
    if not name.strip() or not email.strip():
        return HTMLResponse(_general_apply_form(values=values, error="Please enter your name and email.", src=src, roles=roles), status_code=400)
    if not phone.strip():
        return HTMLResponse(_general_apply_form(values=values, error="Please enter your phone number.", src=src, roles=roles), status_code=400)
    if not gender.strip():
        return HTMLResponse(_general_apply_form(values=values, error="Please select your gender.", src=src, roles=roles), status_code=400)
    if not city.strip() or not country.strip():
        return HTMLResponse(_general_apply_form(values=values, error="Please enter your city and country.", src=src, roles=roles), status_code=400)
    if not current_ctc_amount.strip() or not expected_ctc_amount.strip() or not notice_period.strip():
        return HTMLResponse(_general_apply_form(values=values, error="Please fill current & expected compensation and notice period.", src=src, roles=roles), status_code=400)

    file_bytes = None
    filename = mime = ""
    text = resume_text or ""
    if file is not None and file.filename:
        # Public, unauthenticated endpoint — bound the read so an oversized upload can't
        # exhaust memory. Read one byte past the cap to detect (without loading) overflow.
        file_bytes = file.file.read(_MAX_UPLOAD_BYTES + 1)
        if len(file_bytes) > _MAX_UPLOAD_BYTES:
            return HTMLResponse(
                _general_apply_form(values=values, error="Résumé file is too large (max 10 MB).", src=src, roles=roles),
                status_code=400,
            )
        filename = file.filename
        mime = file.content_type or ""
        extracted = resume_parser.extract_text(filename, file_bytes)
        if extracted.strip():
            text = extracted

    if not text.strip() and not (file is not None and file.filename):
        return HTMLResponse(
            _general_apply_form(values=values, error="Please attach a résumé or paste your details so we can match you to roles.", src=src, roles=roles),
            status_code=400,
        )

    # Talent-pool entrants are not tied to a role: create the Candidate, skip apply_candidate.
    try:
        cand = recruitment.ingest_candidate(
            db, name=name.strip(), email=email.strip(), phone=full_phone,
            source="careers", resume_text=text,
            file_bytes=file_bytes, filename=filename, mime=mime,
        )
        cand.parsed = {
            **(cand.parsed or {}),
            "current_ctc": _norm_applicant_ctc(current_ctc),
            "salary_expectation": _norm_applicant_ctc(expected_ctc),
            "notice_period": notice_period.strip(),
            "gender": gender.strip(),
            "desired_role": desired_role.strip(),
            "city": city.strip(),
            "country": country.strip(),
            "pin": pin.strip(),
            # Only overwrite when they typed one: an empty box must not erase a
            # profile the resume parser already found.
            **({"linkedin": linkedin.strip()} if linkedin.strip() else {}),
            "location": _compose_location(city, country, pin) or (cand.parsed or {}).get("location") or "",
            "sub_source": _norm_source(src),
        }
        db.commit()
    except Exception:
        db.rollback()
        return HTMLResponse(
            _general_apply_form(values=values, error="Something went wrong submitting your details — please try again.", src=src, roles=roles),
            status_code=500,
        )

    thanks = (
        '<div class="card"><div class="success">&#10003;</div>'
        '<h1>You&rsquo;re in our talent pool</h1>'
        f'<p class="sub">Thanks, {_e(name.strip())} — your details have been added to {_e(settings.COMPANY_NAME)}&rsquo;s talent pool.</p>'
        f'<p class="muted">Our team will reach out at {_e(email.strip())} when a role matches your profile.</p>'
        '<a class="apply" href="/careers">View open roles</a></div>'
    )
    return HTMLResponse(_page(f"Talent pool — {settings.COMPANY_NAME}", thanks))


# Declared LAST: this int catch-all must come after the literal /careers/* routes
# (feed.xml, rss.xml, sitemap.xml, {job_id}.json, apply) so they aren't parsed as a job id.
@router.get("/careers/{job_id}", response_class=HTMLResponse)
def career_page(job_id: int, src: str = "", db: Session = Depends(get_db)):
    job = db.get(models.Job, job_id)
    if not job or job.status != "published":
        return HTMLResponse(_page("Not found", '<div class="card"><h1>Role not found</h1>'
                                   '<p class="muted">This role isn\'t published.</p>'
                                   '<a class="apply" href="/careers">View open roles</a></div>'), status_code=404)
    hr = job.hiring_request
    # Prefer the LIVE requisition facts (what "Edit job" controls) so edits reflect here
    # immediately; fall back to the generated JD title.
    title = (hr.position if hr and hr.position else job.title) or "Role"
    # Carry a referral tag (e.g. ?src=linkedin from a shared post) onto the Apply link
    # so the applicant is attributed to that channel when they submit.
    apply_href = f"/careers/{job.id}/apply"
    norm_src = _norm_source(src)
    if src and norm_src != "careers":
        apply_href += f"?src={norm_src}"
    ld = _job_posting_ld(job)
    chips = []
    if hr:
        if hr.location:
            chips.append(f'<span class="chip">{_e(hr.location)}</span>')
        if hr.work_mode:
            chips.append(f'<span class="chip alt">{_e(hr.work_mode)}</span>')
        if hr.department:
            chips.append(f'<span class="chip alt">{_e(hr.department)}</span>')
        # Salary chip = ONLY the recruiter's stated Budget/CTC (the live, editable value).
        # No AI-suggested fallback — that was a static estimate that didn't track edits.
        # Suppressed entirely on public pages when HIDE_PUBLIC_SALARY is on.
        if not HIDE_PUBLIC_SALARY and (hr.budget_ctc or "").strip():
            chips.append(f'<span class="chip alt">{_e(hr.budget_ctc.strip())}</span>')
    body = (
        f'<div class="card"><h1>{_e(title)}</h1>'
        f'<p class="sub">{_e(settings.COMPANY_NAME)}</p>'
        f'<div class="chips">{"".join(chips)}</div>'
        f'<div>{_description_html(job)}</div>'
        f'<a class="apply" href="{_e(apply_href)}">Apply now</a>'
        f'</div>'
    )
    head = f'<script type="application/ld+json">{_ld_script(ld)}</script>'
    return HTMLResponse(_page(f"{title} — {settings.COMPANY_NAME}", body, head_extra=head))

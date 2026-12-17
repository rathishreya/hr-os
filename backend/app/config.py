"""Application settings.

Loads from environment variables, with a tiny built-in .env loader so we don't
need an extra dependency. All values have sensible defaults — the app runs with
zero configuration.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (KEY=VALUE lines). Existing env vars win."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv(BASE_DIR / ".env")


def _as_cutoff(raw: str) -> datetime | None:
    """A *_HIDE_BEFORE value as a naive-UTC datetime (how created_at and friends are stored), or
    None when unset. A value that doesn't parse is treated as unset — the page then shows
    everything — and is called out at startup rather than taking the app down."""
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


class Settings:
    # AI
    AI_PROVIDER: str = os.getenv("AI_PROVIDER", "auto").lower()
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
    ANTHROPIC_MODEL: str = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
    ANTHROPIC_BASE_URL: str = os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com")

    # Hosted OpenAI-compatible LLM (Groq, Google Gemini, OpenRouter, Together, OpenAI, ...).
    # Defaults to Groq's free tier. Just set OPENAI_API_KEY to turn it on.
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    OPENAI_BASE_URL: str = os.getenv("OPENAI_BASE_URL", "https://api.groq.com/openai/v1")
    OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "llama-3.3-70b-versatile")
    OPENAI_JSON_MODE: bool = os.getenv("OPENAI_JSON_MODE", "true").lower() == "true"
    OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "llama3.1")

    # Embeddings: "auto" prefers a hosted Gemini embedder (when a Gemini key is set on the
    # OPENAI_* vars), else Ollama if reachable, else a dependency-free hashing fallback.
    # Force one with EMBEDDINGS_PROVIDER = gemini | ollama | hash.
    EMBEDDINGS_PROVIDER: str = os.getenv("EMBEDDINGS_PROVIDER", "auto").lower()
    OLLAMA_EMBED_MODEL: str = os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")
    # Gemini (generativelanguage) embeddings. A DEDICATED key/base can be set so embeddings use
    # Gemini even when the chat LLM is something else; otherwise it reuses OPENAI_* when those
    # already point at Gemini.
    EMBEDDINGS_API_KEY: str = os.getenv("EMBEDDINGS_API_KEY", "")
    EMBEDDINGS_BASE_URL: str = os.getenv("EMBEDDINGS_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")
    GEMINI_EMBED_MODEL: str = os.getenv("GEMINI_EMBED_MODEL", "text-embedding-004")
    # Per-skill semantic cosine threshold for the long-tail matcher tier (precision vs recall).
    EMBEDDINGS_SIM_THRESHOLD: float = float(os.getenv("EMBEDDINGS_SIM_THRESHOLD", "0.80"))

    # Database. Render/Heroku hand out `postgres://` or `postgresql://` URLs, which
    # SQLAlchemy routes to psycopg2 — but we install psycopg3, so normalise to the
    # explicit `postgresql+psycopg://` driver. (docker-compose already uses +psycopg.)
    DATABASE_URL: str = (
        os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'hr_os.db'}")
        .replace("postgresql://", "postgresql+psycopg://", 1)
        .replace("postgres://", "postgresql+psycopg://", 1)
    )

    # Email (SMTP). If SMTP_HOST is empty, emails are logged to console + DB instead of sent.
    SMTP_HOST: str = os.getenv("SMTP_HOST", "")
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER: str = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "")
    SMTP_STARTTLS: bool = os.getenv("SMTP_STARTTLS", "true").lower() == "true"
    # HTTP email API (SendGrid) — used INSTEAD of SMTP when set. PaaS hosts (Render) block
    # outbound SMTP ports, so this sends over HTTPS. From-address = EMAIL_FROM, which must be a
    # SendGrid-verified sender (single-sender verification or a verified domain).
    SENDGRID_API_KEY: str = os.getenv("SENDGRID_API_KEY", "")
    EMAIL_FROM: str = os.getenv("EMAIL_FROM", "talent@ez.works")
    EMAIL_FROM_NAME: str = os.getenv("EMAIL_FROM_NAME", "EZ People")
    COMPANY_NAME: str = os.getenv("COMPANY_NAME", "EZ")
    COMPANY_WEBSITE: str = os.getenv("COMPANY_WEBSITE", "https://www.ez.works")  # shown on careers/feeds
    COMPANY_COUNTRY: str = os.getenv("COMPANY_COUNTRY", "India")
    # Fixed company block injected into EVERY job description (and the careers page / public
    # meta). Set via env to override; the default below is the canonical EZ "About" + links.
    COMPANY_ABOUT: str = os.getenv(
        "COMPANY_ABOUT",
        "EZ is the services factory of the world. We combine the power of AI with human "
        "expertise so organizations can move faster, work smarter, and scale seamlessly. With "
        "15 capabilities across 5 service lines and 70+ specialized offerings, we are "
        "reimagining the traditional way of working — driving speed, precision, and scalability "
        "through technology-led innovation and applied AI. From global enterprises to Big 4 firms "
        "and ministries, EZ acts as a trusted extended team for professionals worldwide.\n\n"
        "Progress at EZ is intentional. While we push boundaries with AI, we remain deeply "
        "committed to a people-first culture — one that empowers individuals to grow, take "
        "ownership, and create meaningful impact. At EZ, growth is mutual: You Grow, We Grow. "
        "Your journey starts here.\n\n"
        "Explore more about EZ:\n"
        "Website: https://www.ez.works\n"
        "Instagram: https://www.instagram.com/ez_works_\n"
        "Twitter/X: https://twitter.com/EZ_Official\n"
        "LinkedIn: https://www.linkedin.com/company/ez-works\n"
        "Facebook: https://www.facebook.com/EZWorksglobal",
    )

    # ── Direct posting integrations (optional; graceful no-op until configured) ──
    # Google Indexing API (FREE): push each JobPosting URL to Google for near-instant
    # indexing on Google for Jobs. Provide a service-account key as a file path OR
    # inline JSON (handy for Render env vars). Needs Search Console ownership of the
    # careers domain. See GET /api/distribution/integrations.
    GOOGLE_INDEXING_SA_FILE: str = os.getenv("GOOGLE_INDEXING_SA_FILE", "")
    GOOGLE_INDEXING_SA_JSON: str = os.getenv("GOOGLE_INDEXING_SA_JSON", "")
    # LinkedIn company-page auto-share (FREE): post a job announcement to a Company
    # Page via the Posts API. Needs an org access token (w_organization_social) and the
    # organization URN, e.g. "urn:li:organization:1234567".
    LINKEDIN_ACCESS_TOKEN: str = os.getenv("LINKEDIN_ACCESS_TOKEN", "")
    LINKEDIN_ORG_URN: str = os.getenv("LINKEDIN_ORG_URN", "")
    LINKEDIN_API_VERSION: str = os.getenv("LINKEDIN_API_VERSION", "202405")

    # Public base URL of the deployed careers site (e.g. https://careers.acme.com).
    # Job-board aggregators require ABSOLUTE urls in feeds, so this is used to build
    # them. On Render, RENDER_EXTERNAL_URL is auto-injected, so it works zero-config.
    # Empty → we fall back to the incoming request's base url (fine in dev).
    PUBLIC_BASE_URL: str = (
        os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or ""
    ).rstrip("/")

    # Base URL for auto-created interview meeting rooms. Defaults to Jitsi Meet, which needs no
    # account or API — a unique room is created on first visit. Override with e.g. a self-hosted
    # Jitsi. A per-round unguessable room slug is appended (see security.meeting_room).
    MEET_BASE_URL: str = (os.getenv("MEET_BASE_URL") or "https://meet.jit.si").rstrip("/")

    # Google Calendar / Meet (OAuth). When a recruiter connects their Google account, a scheduled
    # interview round gets a REAL Google Meet link + a calendar event created on their calendar
    # (falls back to MEET_BASE_URL/Jitsi otherwise). One-time setup: create an OAuth client in
    # Google Cloud (an "Internal" consent screen on a Workspace domain needs no Google review).
    GOOGLE_OAUTH_CLIENT_ID: str = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "")
    GOOGLE_OAUTH_CLIENT_SECRET: str = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "")
    # Timezone applied to Google Calendar event start/end (scheduled_at is a naive local time).
    COMPANY_TIMEZONE: str = os.getenv("COMPANY_TIMEZONE", "Asia/Kolkata")

    # Google Workspace DOMAIN-WIDE DELEGATION (admin-authorized service account). When set, the
    # server sends candidate email + creates Meet events AS each user by impersonation — so mail
    # lands in every user's Sent folder from their real address with NO per-user "Connect Google".
    # A Workspace super-admin must authorize this SA's client id for the gmail.send + calendar.events
    # scopes (Admin console → Security → API controls → Domain-wide delegation). Provide the SA key
    # JSON inline or as a file path.
    GOOGLE_DELEGATION_SA_JSON: str = os.getenv("GOOGLE_DELEGATION_SA_JSON", "")
    GOOGLE_DELEGATION_SA_FILE: str = os.getenv("GOOGLE_DELEGATION_SA_FILE", "")
    # Domains the delegation SA is authorized for — impersonation is only attempted for these.
    GOOGLE_WORKSPACE_DOMAINS: str = os.getenv("GOOGLE_WORKSPACE_DOMAINS", "ez.works,ezworks.io")

    # ── Object storage (optional) ────────────────────────────────────────────────
    # When set, large interview recordings are STREAMED to S3 (or any S3-compatible store) instead
    # of being loaded into memory and stored as a Postgres BYTEA — which OOMs small instances. If
    # unset, recordings fall back to DB storage, so the app works with zero config.
    S3_BUCKET: str = os.getenv("S3_BUCKET", "")
    S3_REGION: str = os.getenv("AWS_REGION") or os.getenv("S3_REGION") or "us-east-1"
    S3_ACCESS_KEY: str = os.getenv("AWS_ACCESS_KEY_ID", "")   # shared AWS creds (also used by SES)
    S3_SECRET_KEY: str = os.getenv("AWS_SECRET_ACCESS_KEY", "")
    S3_ENDPOINT_URL: str = os.getenv("S3_ENDPOINT_URL", "")  # set for R2/MinIO; empty = AWS S3

    # ── Email provider ────────────────────────────────────────────────────────────
    # EMAIL_PROVIDER selects the send path: "ses" (Amazon SES over HTTPS), "sendgrid", or ""
    # (auto: SendGrid if its key is set, else SMTP, else log). Set EMAIL_PROVIDER=ses to cut over to
    # SES once the sending domain is verified and the account is out of the SES sandbox.
    EMAIL_PROVIDER: str = (os.getenv("EMAIL_PROVIDER") or "").strip().lower()
    # Hard kill-switch for outbound mail. When true, every send is recorded as "logged" and NO
    # provider is contacted — SES, SendGrid and SMTP are all skipped. Set it in tests and any
    # throwaway environment: leaving EMAIL_PROVIDER blank means "auto-detect", NOT "off", so a
    # populated SMTP_HOST in a local .env is enough to deliver real mail to real people.
    EMAIL_DRY_RUN: bool = (os.getenv("EMAIL_DRY_RUN") or "").strip().lower() in {"1", "true", "yes", "on"}
    # Mail trap: when set, EVERY recipient (To and Cc alike) is replaced by this one address and
    # the real recipients are recorded in the body. Use it whenever mail must actually be sent and
    # inspected but must not reach the people it names.
    EMAIL_REDIRECT_TO: str = (os.getenv("EMAIL_REDIRECT_TO") or "").strip()
    # Addresses that must never receive mail from this system, whatever a template or caller says.
    # Comma-separated; matched case-insensitively against To and Cc and silently dropped.
    EMAIL_BLOCKLIST: str = (os.getenv("EMAIL_BLOCKLIST") or "").strip()

    @property
    def email_blocklist(self) -> set[str]:
        return {a.strip().lower() for a in self.EMAIL_BLOCKLIST.split(",") if a.strip()}
    SES_REGION: str = os.getenv("SES_REGION") or os.getenv("AWS_REGION") or "us-east-1"
    # Domains we're allowed to send FROM (SES-verified / SendGrid-authenticated). When the
    # logged-in user's email is on one of these, mail is sent FROM their own address; otherwise it
    # falls back to EMAIL_FROM (with the user's name + reply-to). Comma-separated.
    EMAIL_SENDER_DOMAINS: str = os.getenv("EMAIL_SENDER_DOMAINS", "ezworks.io")
    # Domains SendGrid is actually authenticated for (SendGrid domain-auth). SendGrid rejects a
    # From on any other domain (403), so when a user's domain isn't here we send from EMAIL_FROM
    # (still stamping their name + reply-to). Usually a SUBSET of EMAIL_SENDER_DOMAINS — e.g. SES
    # may accept @ez.works individual identities that SendGrid can't send from. Comma-separated.
    SENDGRID_SENDER_DOMAINS: str = os.getenv("SENDGRID_SENDER_DOMAINS", "ezworks.io")

    # ── Authentication ──────────────────────────────────────────────────────────
    # HMAC secret for signing session tokens. MUST be set to a strong random value in
    # production (otherwise tokens are forgeable). A default is used in dev with a warning.
    SECRET_KEY: str = os.getenv("SECRET_KEY", "dev-insecure-change-me")
    TOKEN_TTL_HOURS: int = int(os.getenv("TOKEN_TTL_HOURS", "168"))  # session length (7 days)
    # First-run bootstrap admin, and the ONLY way a deployment gets its first account: set
    # ADMIN_EMAIL + ADMIN_PASSWORD before the first start. Everyone after that is added by an
    # admin in Settings → Users.
    ADMIN_EMAIL: str = os.getenv("ADMIN_EMAIL", "admin@hr-os.local")
    ADMIN_PASSWORD: str = os.getenv("ADMIN_PASSWORD", "")
    # There is no ALLOW_SIGNUP / SIGNUP_DEFAULT_ROLE / SIGNUP_ALLOWED_DOMAIN any more. Self-signup
    # was removed from the codebase rather than left behind a flag, so that setting a stale
    # ALLOW_SIGNUP=true in an environment cannot quietly reopen public account creation on a
    # system holding candidate PII, salaries and signed offer letters.

    # CORS
    FRONTEND_ORIGIN: str = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173")

    # Single-service deploy: when the built React UI is present at this directory, the
    # backend serves it so the UI, API and careers pages share one origin (no separate
    # static host, no VITE_API_BASE). Empty in dev (Vite serves the UI on :5173).
    FRONTEND_DIST_DIR: str = os.getenv("FRONTEND_DIST_DIR", "")

    # Offer & Docs "clean slate". When set (an ISO-8601 UTC instant, e.g. 2026-12-10T07:00:00Z),
    # the Offer & Docs PAGE behaves as if nothing before that instant exists: documents drafted
    # earlier are left off its list, and so are candidates who reached Offer/Hired earlier.
    # Nothing is deleted or altered — every row stays in the database and every document is still
    # reachable by id and from the candidate's own Offer tab. Unset it to bring them all back.
    OFFER_DOCS_HIDE_BEFORE: str = os.getenv("OFFER_DOCS_HIDE_BEFORE", "").strip()

    @property
    def offer_docs_cutoff(self) -> datetime | None:
        return _as_cutoff(self.OFFER_DOCS_HIDE_BEFORE)

    # Onboarding "clean slate", the same idea for the Onboarding PAGE. When set, its board, its
    # calendar, its mail counts and its form-responses popup behave as if nothing before that
    # instant exists (the rules are in services/onboarding/clean_slate.py). The letters, the link
    # register and the session catalogue are the People team's setup rather than records, and
    # stay. Nothing is deleted or altered: every plan is still reachable by id and from the
    # candidate's own Onboarding tab. Unset it to bring everything back.
    ONBOARDING_HIDE_BEFORE: str = os.getenv("ONBOARDING_HIDE_BEFORE", "").strip()

    @property
    def onboarding_cutoff(self) -> datetime | None:
        return _as_cutoff(self.ONBOARDING_HIDE_BEFORE)

    @property
    def embed_key(self) -> str:
        """Key for Gemini embeddings: a dedicated EMBEDDINGS_API_KEY wins; else reuse the chat
        key only when OPENAI_* already targets Gemini."""
        if self.EMBEDDINGS_API_KEY:
            return self.EMBEDDINGS_API_KEY
        if "generativelanguage" in (self.OPENAI_BASE_URL or ""):
            return self.OPENAI_API_KEY
        return ""

    @property
    def embed_base(self) -> str:
        if self.EMBEDDINGS_API_KEY:
            return self.EMBEDDINGS_BASE_URL
        return self.OPENAI_BASE_URL or self.EMBEDDINGS_BASE_URL

    @property
    def gemini_embeddings_configured(self) -> bool:
        """A usable Gemini embeddings key + a generativelanguage base are present."""
        return bool(self.embed_key) and "generativelanguage" in (self.embed_base or "")

    @property
    def email_configured(self) -> bool:
        return bool(self.SMTP_HOST or self.SENDGRID_API_KEY or self.ses_enabled)

    @property
    def secret_is_default(self) -> bool:
        return self.SECRET_KEY == "dev-insecure-change-me"

    @property
    def s3_enabled(self) -> bool:
        # Only the bucket is required — credentials come from env keys OR the compute's IAM role
        # (boto3's default credential chain), so this works both on Render (keys) and AWS (role).
        return bool(self.S3_BUCKET)

    @property
    def ses_enabled(self) -> bool:
        # Explicit opt-in; credentials come from env keys OR the compute's IAM role.
        return self.EMAIL_PROVIDER == "ses"

    @property
    def email_sender_domains(self) -> set[str]:
        return {d.strip().lower() for d in self.EMAIL_SENDER_DOMAINS.split(",") if d.strip()}

    @property
    def sendgrid_sender_domains(self) -> set[str]:
        return {d.strip().lower() for d in self.SENDGRID_SENDER_DOMAINS.split(",") if d.strip()}

    @property
    def google_indexing_configured(self) -> bool:
        return bool(self.GOOGLE_INDEXING_SA_FILE or self.GOOGLE_INDEXING_SA_JSON)

    @property
    def google_oauth_configured(self) -> bool:
        return bool(self.GOOGLE_OAUTH_CLIENT_ID and self.GOOGLE_OAUTH_CLIENT_SECRET)

    @property
    def google_delegation_configured(self) -> bool:
        return bool(self.GOOGLE_DELEGATION_SA_JSON or self.GOOGLE_DELEGATION_SA_FILE)

    @property
    def google_workspace_domains(self) -> set[str]:
        return {d.strip().lower() for d in self.GOOGLE_WORKSPACE_DOMAINS.split(",") if d.strip()}

    @property
    def linkedin_configured(self) -> bool:
        return bool(self.LINKEDIN_ACCESS_TOKEN and self.LINKEDIN_ORG_URN)


settings = Settings()

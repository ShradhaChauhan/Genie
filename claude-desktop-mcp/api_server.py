# api_server.py
# Genie Gmail Assistant - Enhanced
# - OpenAI v1.x client usage
# - Robust JSON extraction + retries
# - Draft memory + edit/send last draft
# - Conversation memory (short-term) + FAISS hooks for long-term memory
# - Intent routing and Gmail operations
# - Multiple attachments support
# - Reminder storage + UI surfacing
# - Smart labels, follow-up suggestions, unread summary

from fastapi import FastAPI, Query, Body, Header, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.security import APIKeyHeader
from pydantic import BaseModel
from fastapi import File, UploadFile, Form
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email import encoders
import threading, time
import os
import pickle
import base64
import logging
import json
import re
import requests
from email.mime.text import MIMEText
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
from dateutil import parser as date_parser
from dotenv import load_dotenv

load_dotenv()
# ---------- Utility helpers ----------


def parse_human_date(date_str: str | None) -> Optional[str]:
    if not date_str:
        return None
    try:
        dt = date_parser.parse(date_str)
        return dt.isoformat()
    except Exception:
        return None

# Google Gmail API
from googleapiclient.discovery import build
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request

# ---------- Global stores ----------
REMINDERS: Dict[str, Dict[str, Any]] = {}      # {id: {"task","datetime","delivered":bool}}
CONVERSATION_HISTORY: List[Dict[str, str]] = []  # short-term chat memory
DRAFT_MEMORY: Dict[str, Dict[str, Any]] = {}   # draft_id -> {to, subject, body, attachments, ...}
LAST_DRAFT_ID: Optional[str] = None
EMAIL_CACHE: Dict[str, Dict[str, Any]] = {}
EMAIL_CACHE_TTL = int(os.getenv("EMAIL_CACHE_TTL", "15"))  # seconds

# Optional memory modules (FAISS or other)
MEMORY = None
try:
    import memory_faiss as memory_module
    MEMORY = memory_module
except Exception:
    try:
        import memory_vector as memory_module
        MEMORY = memory_module
    except Exception:
        MEMORY = None

# OpenAI client (v1.x)
from openai import OpenAI
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
_client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

# Logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("genie-api")

# Gmail OAuth scopes
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.modify",
]

CREDENTIALS_FILE = "client-secret.json"
TOKEN_PATH = "token.pickle"

# FastAPI app
app = FastAPI(title="Genie Gmail Assistant (MCP)")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # tighten in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# API Key protection
api_key_header = APIKeyHeader(name="x-api-key", auto_error=False)


def verify_api_key(x_api_key: str | None = Header(default=None)):
    expected = os.getenv("MCP_API_KEY")
    if expected:
        if not x_api_key or x_api_key != expected:
            raise HTTPException(status_code=401, detail="Invalid API key")
    else:
        logger.warning("MCP_API_KEY not set — running without API key protection")
    return True


# Swagger authorize integration
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version="1.0.0",
        description="Genie Gmail Assistant (MCP) - enhanced",
        routes=app.routes,
    )
    schema.setdefault("components", {}).setdefault("securitySchemes", {})["APIKeyHeader"] = {
        "type": "apiKey",
        "in": "header",
        "name": "x-api-key",
        "description": "Provide MCP API key in header x-api-key",
    }
    for path in schema.get("paths", {}).values():
        for op in path.values():
            op.setdefault("security", [{"APIKeyHeader": []}])
    app.openapi_schema = schema
    return app.openapi_schema


app.openapi = custom_openapi

# ---------- Gmail helper ----------


def get_gmail_service():
    creds = None
    if os.path.exists(TOKEN_PATH):
        try:
            with open(TOKEN_PATH, "rb") as f:
                creds = pickle.load(f)
        except Exception:
            creds = None

    if not creds or not getattr(creds, "valid", False):
        if creds and getattr(creds, "expired", False) and getattr(creds, "refresh_token", None):
            try:
                creds.refresh(Request())
            except Exception:
                creds = None
        if not creds:
            if not os.path.exists(CREDENTIALS_FILE):
                raise FileNotFoundError(f"Missing {CREDENTIALS_FILE}. Create OAuth credentials in Google Cloud.")
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_PATH, "wb") as f:
            pickle.dump(creds, f)

    return build("gmail", "v1", credentials=creds)


# ---------- Reminders helper ----------


def get_due_reminders() -> List[Dict[str, Any]]:
    """Return reminders that are due and mark them as delivered (so we don't repeat)."""
    now = datetime.utcnow()
    due = []
    for rid, r in REMINDERS.items():
        try:
            dt = datetime.fromisoformat(r["datetime"])
            if now >= dt and not r.get("delivered"):
                due.append({"id": rid, "task": r["task"], "datetime": r["datetime"]})
                r["delivered"] = True
        except Exception:
            continue
    return due


# ---------- Fetch emails ----------


def fetch_emails(limit=10, q="in:inbox", fmt="metadata"):
    cache_key = f"{q}|{limit}|{fmt}"
    now = time.time()
    cached = EMAIL_CACHE.get(cache_key)
    if cached and now - cached["ts"] < EMAIL_CACHE_TTL:
        return [dict(item) for item in cached["data"]]

    try:
        service = get_gmail_service()
        results = service.users().messages().list(userId="me", q=q, maxResults=limit).execute()
        messages = results.get("messages", []) or []
    except Exception:
        logger.exception("fetch_emails: list failed")
        return []

    out = []

    if not messages:
        return out

    lock = threading.Lock()
    collected: Dict[int, Dict[str, Any]] = {}

    def _handle_message(request_id, response, exception):
        if exception:
            logger.exception("fetch_emails batch message failed")
            return
        try:
            headers = {h["name"]: h["value"] for h in response.get("payload", {}).get("headers", [])}
            item = {
                "id": response.get("id"),
                "subject": headers.get("Subject"),
                "from": headers.get("From"),
                "snippet": response.get("snippet"),
                "date": headers.get("Date"),
                "payload": response.get("payload"),
            }
            with lock:
                collected[int(request_id)] = item
        except Exception:
            logger.exception("fetch_emails: processing response failed")

    batch = service.new_batch_http_request()
    for idx, m in enumerate(messages):
        try:
            batch.add(
                service.users().messages().get(
                    userId="me",
                    id=m["id"],
                    format=fmt,
                    metadataHeaders=["Subject", "From", "Date"],
                ),
                callback=_handle_message,
                request_id=str(idx),
            )
        except Exception:
            logger.exception("fetch_emails: failed to queue message %s", m.get("id"))

    batch.execute()

    for idx in range(len(messages)):
        if idx in collected:
            out.append(collected[idx])

    EMAIL_CACHE[cache_key] = {
        "ts": now,
        "data": [dict(item) for item in out],
    }

    return out


# ---------- OpenAI helpers ----------


def call_openai_chat(system_prompt: str, user_prompt: str, max_tokens: int = 600):
    """
    Calls OpenAI chat completions (OpenAI v1.x client).
    Keeps short-term conversation memory and returns assistant text or None.
    """
    global CONVERSATION_HISTORY
    try:
        client = _client or OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    except Exception:
        logger.exception("OpenAI client initialization failed")
        return None

    messages = [{"role": "system", "content": system_prompt}]
    try:
        for m in CONVERSATION_HISTORY[-6:]:
            messages.append(m)
    except Exception:
        pass
    messages.append({"role": "user", "content": user_prompt})
    try:
        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=messages,
            max_tokens=max_tokens,
            temperature=0.25,
        )
        try:
            reply = resp.choices[0].message.content
        except Exception:
            reply = getattr(resp.choices[0], "text", None) or str(resp)
    except Exception:
        logger.exception("OpenAI chat request failed")
        return None

    try:
        CONVERSATION_HISTORY.append({"role": "user", "content": user_prompt})
        CONVERSATION_HISTORY.append({"role": "assistant", "content": reply})
        if len(CONVERSATION_HISTORY) > 200:
            CONVERSATION_HISTORY = CONVERSATION_HISTORY[-200:]
    except Exception:
        pass

    return reply


def call_openai_embedding(text: str):
    try:
        client = _client or OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        resp = client.embeddings.create(model="text-embedding-3-small", input=text)
        return resp.data[0].embedding
    except Exception:
        logger.exception("OpenAI embedding failed")
        return None


# ---------- Utility: safe JSON extraction ----------


def extract_json_safely(text: Optional[str]):
    """
    Extract JSON from messy model output by finding the first '{' and last '}'.
    Returns parsed object or None.
    """
    if not text or not isinstance(text, str):
        return None
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    snippet = text[start:end + 1]
    try:
        return json.loads(snippet)
    except Exception:
        return None


# ---------- Models ----------

class DraftAIRequest(BaseModel):
    message_id: str
    tone: str = "professional"
    conversation_id: Optional[str] = None


class DraftEditRequest(BaseModel):
    instruction: str
    __raw_text: Optional[str] = None


class DraftCreateRequest(BaseModel):
    to: str
    subject: str
    body: str


# ---------- Importance scoring ----------


def score_important(headers, snippet):
    score = 0
    subj = (headers.get("Subject") or "").lower()
    frm = (headers.get("From") or "").lower()
    body = (snippet or "").lower()

    importance_words = [
        "invoice", "payment", "approval", "deadline",
        "task", "schedule", "meeting", "follow up"
    ]

    if any(k in subj for k in importance_words):
        score += 3
    if "ceo" in frm or "manager" in frm:
        score += 4
    if "please" in body or "need" in body or "kindly" in body:
        score += 2

    # GPT analysis boost
    ctx = f"Subject: {subj}\nBody: {body}"
    ai_eval = call_openai_chat(
        "Rate importance from 0-3. Return ONLY a number.",
        ctx
    )
    try:
        score += int(ai_eval.strip()[0])
    except Exception:
        pass

    return score


def score_urgent(headers, snippet):
    score = 0
    subj = (headers.get("Subject") or "").lower()
    body = (snippet or "").lower()

    urgent_keywords = [
        "urgent", "asap", "immediately", "reply required",
        "action needed", "last date", "deadline",
        "overdue", "critical", "important"
    ]

    for key in urgent_keywords:
        if key in subj:
            score += 3
        if key in body:
            score += 2

    return score


def score_followup(headers, snippet):
    """Heuristic for 'pending reply / follow-up' emails."""
    subj = (headers.get("Subject") or "").lower()
    body = (snippet or "").lower()
    score = 0
    signals = [
        "any update",
        "please confirm",
        "awaiting your response",
        "waiting for your reply",
        "gentle reminder",
        "follow up",
        "kindly revert",
    ]
    for s in signals:
        if s in subj or s in body:
            score += 2
    if "re:" in subj:
        score += 1
    return score


def categorize_email(headers, snippet):
    """Simple smart label heuristic."""
    subj = (headers.get("Subject") or "").lower()
    frm = (headers.get("From") or "").lower()
    body = (snippet or "").lower()

    if any(k in frm for k in ["@bank", "paytm", "invoice", "billing", "payment"]):
        return "Finance"
    if any(k in frm for k in ["linkedin", "instagram", "facebook", "twitter", "x.com"]):
        return "Social"
    if any(k in frm for k in ["no-reply", "newsletter", "noreply", "promo", "marketing"]):
        return "Promotions"
    if any(k in subj for k in ["meeting", "schedule", "agenda", "project", "status"]):
        return "Work"
    if any(k in subj for k in ["security alert", "new sign-in", "password", "verification"]):
        return "Alerts"
    if any(k in body for k in ["offer", "discount", "sale", "deal"]):
        return "Promotions"
    if any(k in subj for k in ["diwali", "birthday", "party", "invitation"]):
        return "Personal"
    return "General"


# ---------- Email endpoints ----------

@app.get("/emails/important", dependencies=[Depends(verify_api_key)])
def list_important(limit: int = 20):
    items = fetch_emails(limit=limit)
    out = []
    for it in items:
        headers = {h["name"]: h["value"] for h in it.get("payload", {}).get("headers", [])}
        scr = score_important(headers, it.get("snippet") or "")
        if scr >= 2:
            out.append({
                "id": it["id"],
                "subject": headers.get("Subject"),
                "from": headers.get("From"),
                "snippet": it.get("snippet"),
                "date": it.get("date") or headers.get("Date"),
                "score": scr
            })
    return {"important": out}


@app.get("/emails/urgent/reply", dependencies=[Depends(verify_api_key)])
def urgent_reply(limit: int = 50):
    mails = fetch_emails(limit=limit)
    scored = []
    for m in mails:
        headers = {h["name"]: h["value"] for h in m.get("payload", {}).get("headers", [])}
        scr = score_urgent(headers, m.get("snippet", ""))
        if scr >= 3:
            scored.append({
                "id": m["id"],
                "subject": headers.get("Subject"),
                "from": headers.get("From"),
                "snippet": m.get("snippet"),
                "date": m.get("date") or headers.get("Date"),
                "score": scr
            })
    scored.sort(key=lambda x: x["score"], reverse=True)
    return {"urgent_reply": scored[:5] or "No reply-required emails found"}


@app.get("/emails/unread", dependencies=[Depends(verify_api_key)])
def unread(limit: int = 20):
    return fetch_emails(limit=limit, q="is:unread")


@app.get("/emails/recent", dependencies=[Depends(verify_api_key)])
def recent(limit: int = 20):
    return fetch_emails(limit=limit)


@app.get("/emails/smart", dependencies=[Depends(verify_api_key)])
def smart_labels(limit: int = 20):
    mails = fetch_emails(limit=limit)
    out = []
    for m in mails:
        headers = {h["name"]: h["value"] for h in m.get("payload", {}).get("headers", [])}
        label = categorize_email(headers, m.get("snippet") or "")
        out.append({
            "id": m["id"],
            "subject": headers.get("Subject"),
            "from": headers.get("From"),
            "snippet": m.get("snippet"),
            "date": m.get("date") or headers.get("Date"),
            "label": label,
        })
    return {"smart": out}


@app.get("/emails/unread/summary", dependencies=[Depends(verify_api_key)])
def unread_summary(limit: int = 10):
    mails = fetch_emails(limit=limit, q="is:unread")
    if not mails:
        return {"summary": "No unread emails."}
    # Build small context
    text_lines = []
    for m in mails:
        text_lines.append(
            f"Subject: {m.get('subject')} | From: {m.get('from')} | Snippet: {m.get('snippet')}"
        )
    context = "\n".join(text_lines)
    summary = call_openai_chat(
        "Summarize these unread emails into 3–6 bullet points. Keep it concise.",
        context,
    ) or "Unable to summarize unread emails."
    return {"summary": summary, "count": len(mails)}


@app.get("/emails/{message_id}", dependencies=[Depends(verify_api_key)])
def get_email(message_id: str):
    service = get_gmail_service()
    msg = service.users().messages().get(userId="me", id=message_id, format="full").execute()
    return msg


@app.get("/emails/{message_id}/reply-info", dependencies=[Depends(verify_api_key)])
def get_reply_info(message_id: str):
    """Get email headers needed for reply and reply all."""
    try:
        service = get_gmail_service()
        msg = service.users().messages().get(
            userId="me", id=message_id, format="full"
        ).execute()
        
        headers = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
        
        # Extract email addresses from headers
        from_header = headers.get("From", "")
        to_header = headers.get("To", "")
        cc_header = headers.get("Cc", "")
        subject = headers.get("Subject", "")
        
        # Extract email address from "Name <email@example.com>" format
        def extract_email(header_value):
            if not header_value:
                return ""
            # Match email in angle brackets or standalone email
            match = re.search(r'<([^>]+)>|([\w\.-]+@[\w\.-]+\.\w+)', header_value)
            return match.group(1) or match.group(2) if match else header_value.strip()
        
        def extract_all_emails(header_value):
            if not header_value:
                return []
            # Split by comma and extract emails
            emails = []
            for part in header_value.split(","):
                email = extract_email(part.strip())
                if email:
                    emails.append(email)
            return emails
        
        from_email = extract_email(from_header)
        to_emails = extract_all_emails(to_header)
        cc_emails = extract_all_emails(cc_header)
        
        # Get user's email address (from Gmail profile)
        try:
            profile = service.users().getProfile(userId="me").execute()
            user_email = profile.get("emailAddress", "")
        except Exception:
            user_email = ""
        
        # For reply: just the sender
        # For reply all: sender + all To and Cc recipients (excluding user's own email)
        reply_all_recipients = [from_email]
        if to_emails:
            reply_all_recipients.extend([e for e in to_emails if e != user_email])
        if cc_emails:
            reply_all_recipients.extend([e for e in cc_emails if e != user_email])
        
        # Remove duplicates while preserving order
        seen = set()
        reply_all_recipients_unique = []
        for email in reply_all_recipients:
            if email and email.lower() not in seen:
                seen.add(email.lower())
                reply_all_recipients_unique.append(email)
        
        return {
            "from": from_email,
            "from_header": from_header,
            "to": to_emails,
            "cc": cc_emails,
            "subject": subject,
            "reply_to": from_email,
            "reply_all_to": reply_all_recipients_unique,
            "reply_all_cc": [e for e in cc_emails if e != user_email] if cc_emails else [],
        }
    except Exception:
        logger.exception("get_reply_info failed")
        raise HTTPException(status_code=500, detail="Failed to get reply info")


@app.get("/emails/{message_id}/draft-reply", dependencies=[Depends(verify_api_key)])
def generate_draft_reply(message_id: str, action: str = "reply"):
    """
    Generate AI-drafted reply content for reply, reply_all, or forward.
    action: 'reply', 'reply_all', or 'forward'
    """
    try:
        service = get_gmail_service()
        msg = service.users().messages().get(userId="me", id=message_id, format="full").execute()
        headers = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
        
        subject = headers.get("Subject", "")
        sender = headers.get("From", "")
        to_header = headers.get("To", "")
        cc_header = headers.get("Cc", "")
        snippet = msg.get("snippet", "")
        
        # Get full body if available
        body = snippet
        try:
            payload = msg.get("payload", {})
            if "parts" in payload:
                for part in payload["parts"]:
                    if part.get("mimeType") == "text/plain" and "body" in part and "data" in part["body"]:
                        body = base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="ignore")
                        break
            elif "body" in payload and "data" in payload["body"]:
                body = base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="ignore")
        except Exception:
            pass
        
        email_context = f"From: {sender}\nTo: {to_header}\nCc: {cc_header}\nSubject: {subject}\n\n{body}"
        
        # Generate draft based on action type
        if action == "reply":
            system = "You are an expert email assistant. Write a professional, concise reply to this email. Keep it brief but complete."
            user_prompt = f"Email to reply to:\n{email_context}\n\nWrite a helpful, professional reply. Be concise but address all points in the original email."
            draft_body = call_openai_chat(system, user_prompt, max_tokens=400) or "Thank you for your email. I will review and get back to you soon."
            
        elif action == "reply_all":
            system = "You are an expert email assistant. Write a professional, concise reply-all to this email. Address all recipients appropriately."
            user_prompt = f"Email to reply-all to:\n{email_context}\n\nWrite a helpful, professional reply-all that addresses all recipients. Be concise but complete."
            draft_body = call_openai_chat(system, user_prompt, max_tokens=400) or "Thank you for your email. I will review and get back to you soon."
            
        else:  # forward
            system = "You are an expert email assistant. Write a brief, professional note to accompany a forwarded email."
            user_prompt = f"Email being forwarded:\n{email_context}\n\nWrite a brief professional note to include above the forwarded email. Keep it short (1-2 sentences)."
            forward_note = call_openai_chat(system, user_prompt, max_tokens=150) or "Please see the forwarded email below."
            draft_body = f"{forward_note}\n\n---------- Forwarded message ----------\nFrom: {sender}\nDate: {headers.get('Date', '')}\nSubject: {subject}\nTo: {to_header}\n\n{body}"
        
        return {
            "draft_body": draft_body,
            "subject": subject,
            "from": sender,
            "to": to_header,
            "cc": cc_header,
        }
    except Exception:
        logger.exception("generate_draft_reply failed")
        raise HTTPException(status_code=500, detail="Failed to generate draft reply")


@app.get("/emails/{message_id}/body", dependencies=[Depends(verify_api_key)])
def get_email_body(message_id: str):
    """Get the full body text of an email for forwarding."""
    try:
        service = get_gmail_service()
        msg = service.users().messages().get(userId="me", id=message_id, format="full").execute()
        headers = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
        
        # Get full body if available
        body = msg.get("snippet", "")
        try:
            payload = msg.get("payload", {})
            if "parts" in payload:
                for part in payload["parts"]:
                    if part.get("mimeType") == "text/plain" and "body" in part and "data" in part["body"]:
                        body = base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="ignore")
                        break
                    elif part.get("mimeType") == "text/html" and "body" in part and "data" in part["body"]:
                        # Fallback to HTML if plain text not available
                        html_body = base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="ignore")
                        # Simple HTML to text conversion (remove tags)
                        import re as re_module
                        body = re_module.sub(r'<[^>]+>', '', html_body)
                        break
            elif "body" in payload and "data" in payload["body"]:
                body = base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="ignore")
        except Exception:
            pass
        
        return {
            "body": body,
            "from": headers.get("From", ""),
            "to": headers.get("To", ""),
            "date": headers.get("Date", ""),
            "subject": headers.get("Subject", ""),
        }
    except Exception:
        logger.exception("get_email_body failed")
        raise HTTPException(status_code=500, detail="Failed to get email body")


@app.get("/emails/{message_id}/analyze", dependencies=[Depends(verify_api_key)])
def analyze_email(message_id: str):
    """Analyze an email and return summary, quick replies, and tasks."""
    try:
        service = get_gmail_service()
        msg = service.users().messages().get(userId="me", id=message_id, format="full").execute()
        headers = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
        subject = headers.get("Subject", "")
        sender = headers.get("From", "")
        snippet = msg.get("snippet", "")
        
        # Get full body if available
        body = snippet
        try:
            payload = msg.get("payload", {})
            if "parts" in payload:
                for part in payload["parts"]:
                    if part.get("mimeType") == "text/plain" and "body" in part and "data" in part["body"]:
                        body = base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8")
                        break
            elif "body" in payload and "data" in payload["body"]:
                body = base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8")
        except Exception:
            pass
        
        email_context = f"From: {sender}\nSubject: {subject}\n\n{body}"
        
        # Generate summary
        summary_prompt = "Provide a concise 2-3 sentence summary of this email. Focus on key information and action items."
        summary = call_openai_chat(summary_prompt, email_context, max_tokens=150) or "Unable to generate summary."
        
        # Generate quick replies
        quick_reply_prompt = (
            "Generate 3 short, professional quick reply options for this email. "
            "Return ONLY a JSON array of strings, no other text. Example: [\"Reply 1\", \"Reply 2\", \"Reply 3\"]"
        )
        quick_replies_raw = call_openai_chat(quick_reply_prompt, email_context, max_tokens=200) or "[]"
        quick_replies = []
        try:
            # Extract JSON array from response
            json_match = re.search(r'\[.*?\]', quick_replies_raw, re.DOTALL)
            if json_match:
                quick_replies = json.loads(json_match.group())
            else:
                # Fallback: split by lines if not JSON
                quick_replies = [line.strip() for line in quick_replies_raw.split("\n") if line.strip()][:3]
        except Exception:
            quick_replies = []
        
        # Extract tasks
        task_prompt = (
            "Extract actionable tasks with deadlines from this email. "
            "Return ONLY valid JSON array with format: "
            '[{"task": "task description", "due_date": "YYYY-MM-DD or relative like \"Tomorrow\" or \"Next Monday\""}] '
            "If no tasks found, return empty array []."
        )
        tasks_raw = call_openai_chat(task_prompt, email_context, max_tokens=300) or "[]"
        tasks = []
        try:
            json_match = re.search(r'\[.*?\]', tasks_raw, re.DOTALL)
            if json_match:
                tasks = json.loads(json_match.group())
        except Exception:
            tasks = []
        
        return {
            "summary": summary,
            "quick_replies": quick_replies[:3],  # Limit to 3
            "tasks": tasks,
            "subject": subject,
            "from": sender,
        }
    except Exception:
        logger.exception("analyze_email failed")
        raise HTTPException(status_code=500, detail="Failed to analyze email")


# ---------- Draft creation from a message (AI) ----------

@app.post("/drafts/ai_generate", dependencies=[Depends(verify_api_key)])
def create_draft_ai(payload: DraftAIRequest):
    try:
        service = get_gmail_service()
        msg = service.users().messages().get(userId="me", id=payload.message_id, format="full").execute()
        headers = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
        subject = headers.get("Subject", "")
        sender = headers.get("From", "")
        snippet = msg.get("snippet", "")

        mem_text = ""
        if MEMORY:
            try:
                sims = MEMORY.retrieve_similar(snippet, top_k=3)
                if sims:
                    mem_text = "\n".join([m.get("text") if isinstance(m, dict) else str(m) for m in sims])
            except Exception:
                logger.exception("memory retrieve failed")

        system = "You are an expert email assistant. Create a concise, professional reply based on the original email snippet."
        user_prompt = f"Original sender: {sender}\nSubject: {subject}\n\nSnippet:\n{snippet}\n\nMemory:\n{mem_text}\n\nTone: {payload.tone}\nWrite a helpful reply."

        ai_text = call_openai_chat(system, user_prompt) or "Thanks for your email. I will get back to you shortly."

        mime = MIMEText(ai_text)
        mime["To"] = sender
        mime["Subject"] = "Re: " + subject
        raw_msg = base64.urlsafe_b64encode(mime.as_bytes()).decode()

        draft = service.users().drafts().create(userId="me", body={"message": {"raw": raw_msg}}).execute()

        try:
            global LAST_DRAFT_ID
            DRAFT_MEMORY[draft["id"]] = {
                "to": sender,
                "subject": "Re: " + subject,
                "body": ai_text,
                "attachments": [],
                "created_at": datetime.utcnow().isoformat()
            }
            LAST_DRAFT_ID = draft["id"]
        except Exception:
            logger.exception("Failed to save draft to memory")

        return {"reply": f"Draft created for {sender} with subject Re: {subject}", "draft_id": draft["id"]}
    except Exception:
        logger.exception("create_draft_ai failed")
        raise HTTPException(status_code=500, detail="Failed to create AI draft")


# ---------- Create draft from quick reply ----------

@app.post("/drafts/create", dependencies=[Depends(verify_api_key)])
def create_draft(
    to: str = Form(...),
    subject: str = Form(...),
    body: str = Form(...),
    cc: str = Form(None),
    bcc: str = Form(None),
    files: List[UploadFile] | None = File(None),
):
    """Create a draft email with optional attachments, Cc, and Bcc."""
    try:
        service = get_gmail_service()
        
        mime = MIMEMultipart()
        mime["To"] = to
        mime["Subject"] = subject
        if cc:
            mime["Cc"] = cc
        if bcc:
            mime["Bcc"] = bcc
        mime.attach(MIMEText(body, "plain"))
        
        attachment_names: List[str] = []
        
        if files:
            for f in files:
                if not f:
                    continue
                attachment_names.append(f.filename)
                part = MIMEBase("application", "octet-stream")
                file_bytes = f.file.read()
                part.set_payload(file_bytes)
                encoders.encode_base64(part)
                part.add_header(
                    "Content-Disposition",
                    f'attachment; filename="{f.filename}"'
                )
                mime.attach(part)
        
        raw_msg = base64.urlsafe_b64encode(mime.as_bytes()).decode()
        
        draft = service.users().drafts().create(
            userId="me",
            body={"message": {"raw": raw_msg}}
        ).execute()
        
        draft_id = draft.get("id")
        
        global LAST_DRAFT_ID
        DRAFT_MEMORY[draft_id] = {
            "to": to,
            "subject": subject,
            "body": body,
            "cc": cc or "",
            "bcc": bcc or "",
            "attachments": attachment_names,
            "created_at": datetime.utcnow().isoformat()
        }
        LAST_DRAFT_ID = draft_id
        
        return {
            "draft_id": draft_id,
            "to": to,
            "subject": subject,
            "body": body,
            "cc": cc or "",
            "bcc": bcc or "",
            "attachments": attachment_names,
        }
    except Exception:
        logger.exception("create_draft failed")
        raise HTTPException(status_code=500, detail="Failed to create draft")


# ---------- Update draft (edit to, subject, body, attachments) ----------

@app.put("/drafts/{draft_id}/update", dependencies=[Depends(verify_api_key)])
def update_draft(
    draft_id: str,
    to: str = Form(...),
    subject: str = Form(...),
    body: str = Form(...),
    cc: str = Form(None),
    bcc: str = Form(None),
    files: List[UploadFile] | None = File(None),
):
    """Update an existing draft with new content and optional attachments, Cc, and Bcc."""
    try:
        service = get_gmail_service()
        
        mime = MIMEMultipart()
        mime["To"] = to
        mime["Subject"] = subject
        if cc:
            mime["Cc"] = cc
        if bcc:
            mime["Bcc"] = bcc
        mime.attach(MIMEText(body, "plain"))
        
        attachment_names: List[str] = []
        
        if files:
            for f in files:
                if not f:
                    continue
                attachment_names.append(f.filename)
                part = MIMEBase("application", "octet-stream")
                file_bytes = f.file.read()
                part.set_payload(file_bytes)
                encoders.encode_base64(part)
                part.add_header(
                    "Content-Disposition",
                    f'attachment; filename="{f.filename}"'
                )
                mime.attach(part)
        
        raw_msg = base64.urlsafe_b64encode(mime.as_bytes()).decode()
        
        updated = service.users().drafts().update(
            userId="me",
            id=draft_id,
            body={"message": {"raw": raw_msg}}
        ).execute()
        
        # Update memory
        if draft_id in DRAFT_MEMORY:
            DRAFT_MEMORY[draft_id]["to"] = to
            DRAFT_MEMORY[draft_id]["subject"] = subject
            DRAFT_MEMORY[draft_id]["body"] = body
            DRAFT_MEMORY[draft_id]["cc"] = cc or ""
            DRAFT_MEMORY[draft_id]["bcc"] = bcc or ""
            DRAFT_MEMORY[draft_id]["attachments"] = attachment_names
        
        return {
            "draft_id": draft_id,
            "to": to,
            "subject": subject,
            "body": body,
            "cc": cc or "",
            "bcc": bcc or "",
            "attachments": attachment_names,
        }
    except Exception:
        logger.exception("update_draft failed")
        raise HTTPException(status_code=500, detail="Failed to update draft")


# ---------- Edit an existing draft (ID-based endpoint) ----------

@app.post("/drafts/{draft_id}/edit", dependencies=[Depends(verify_api_key)])
def edit_draft(draft_id: str, payload: DraftEditRequest):
    """
    Note: This endpoint edits the textual body and rebuilds a simple MIME.
    Attachments on the Gmail side may not be preserved perfectly, but the chat
    flow primarily uses memory-driven editing below.
    """
    try:
        service = get_gmail_service()
        draft = service.users().drafts().get(userId="me", id=draft_id).execute()

        raw = draft["message"]["raw"]
        decoded = base64.urlsafe_b64decode(raw.encode()).decode(errors="ignore")

        system = "You are an expert email editor. Edit ONLY the email body according to the instruction."
        user_prompt = f"Instruction: {payload.instruction}\n\nEmail body:\n{decoded}"

        edited = call_openai_chat(system, user_prompt) or decoded

        headers = {
            h["name"]: h["value"]
            for h in draft.get("message", {}).get("payload", {}).get("headers", [])
        }

        mime = MIMEText(edited)
        mime["To"] = headers.get("To", "")
        mime["Subject"] = headers.get("Subject", "")

        new_raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()

        updated = service.users().drafts().update(
            userId="me",
            id=draft_id,
            body={"message": {"raw": new_raw}}
        ).execute()

        if draft_id in DRAFT_MEMORY:
            DRAFT_MEMORY[draft_id]["body"] = edited

        return {
            "reply": "Draft updated.",
            "draft_id": draft_id,
            "preview": {
                "to": mime["To"],
                "subject": mime["Subject"],
                "body": edited,
                "attachments": DRAFT_MEMORY.get(draft_id, {}).get("attachments", []),
            }
        }

    except Exception:
        logger.exception("edit_draft failed")
        raise HTTPException(status_code=500, detail="Failed to edit draft")


# ---------- Preview ----------

@app.get("/drafts/{draft_id}/preview", dependencies=[Depends(verify_api_key)])
def preview_draft(draft_id: str):
    try:
        service = get_gmail_service()
        draft = service.users().drafts().get(userId="me", id=draft_id).execute()
        raw = draft["message"]["raw"]
        decoded = base64.urlsafe_b64decode(raw.encode()).decode(errors="ignore")
        return {"draft_id": draft_id, "body": decoded}
    except Exception:
        logger.exception("preview_draft failed")
        raise HTTPException(status_code=500, detail="Failed to preview draft")


# ---------- Send a draft by ID (keeps attachments) ----------

@app.post("/drafts/{draft_id}/send", dependencies=[Depends(verify_api_key)])
def send_draft(draft_id: str, confirm: bool = False):
    if not confirm:
        raise HTTPException(status_code=400, detail="Call again with confirm=true to send")
    try:
        service = get_gmail_service()
        result = service.users().drafts().send(userId="me", body={"id": draft_id}).execute()
        try:
            if draft_id in DRAFT_MEMORY:
                DRAFT_MEMORY[draft_id]["sent_at"] = datetime.utcnow().isoformat()
        except Exception:
            logger.exception("Failed to mark draft as sent in memory")
        return {"sent": result}
    except Exception:
        logger.exception("send_draft failed")
        raise HTTPException(status_code=500, detail="Failed to send draft")


# ---------- Send last draft (memory-driven, but uses Gmail draft if exists) ----------

@app.post("/drafts/last/send", dependencies=[Depends(verify_api_key)])
def send_last_draft(confirm: bool = Body(False)):
    global LAST_DRAFT_ID
    if not LAST_DRAFT_ID or LAST_DRAFT_ID not in DRAFT_MEMORY:
        raise HTTPException(status_code=400, detail="No draft to send")
    if not confirm:
        return {"reply": "Call again with confirm=true to send the last draft", "draft_id": LAST_DRAFT_ID}
    draft = DRAFT_MEMORY[LAST_DRAFT_ID]
    try:
        service = get_gmail_service()
        # If this is a real Gmail draft, send that (preserves attachments)
        if not str(LAST_DRAFT_ID).startswith("memory-"):
            result = service.users().drafts().send(userId="me", body={"id": LAST_DRAFT_ID}).execute()
        else:
            # memory-only draft: send simple email (no attachments available)
            mime = MIMEText(draft["body"])
            mime["To"] = draft["to"]
            mime["Subject"] = draft["subject"]
            raw_msg = base64.urlsafe_b64encode(mime.as_bytes()).decode()
            result = service.users().messages().send(userId="me", body={"raw": raw_msg}).execute()
        DRAFT_MEMORY[LAST_DRAFT_ID]["sent_at"] = datetime.utcnow().isoformat()
        return {"reply": f"Sent draft to {draft['to']}", "sent": result}
    except Exception:
        logger.exception("send_last_draft failed")
        raise HTTPException(status_code=500, detail="Failed to send last draft")


# ---------- Edit last draft (memory-driven) ----------

@app.post("/drafts/last/edit", dependencies=[Depends(verify_api_key)])
def edit_last_draft(instruction: str = Body(...)):
    global LAST_DRAFT_ID
    if not LAST_DRAFT_ID or LAST_DRAFT_ID not in DRAFT_MEMORY:
        raise HTTPException(status_code=400, detail="No draft to edit")
    draft = DRAFT_MEMORY[LAST_DRAFT_ID]
    try:
        new_body = call_openai_chat(
            "Rewrite the following email according to instruction: " + instruction,
            draft["body"],
        ) or draft["body"]
        draft["body"] = new_body
        # Try to update Gmail draft text (attachments preserved on Gmail side)
        try:
            if not str(LAST_DRAFT_ID).startswith("memory-"):
                service = get_gmail_service()
                mime = MIMEText(new_body)
                mime["To"] = draft["to"]
                mime["Subject"] = draft["subject"]
                raw_msg = base64.urlsafe_b64encode(mime.as_bytes()).decode()
                service.users().drafts().update(
                    userId="me",
                    id=LAST_DRAFT_ID,
                    body={"message": {"raw": raw_msg}},
                ).execute()
        except Exception:
            logger.exception("Failed to update Gmail draft (memory updated only)")
        return {
            "reply": "Draft updated",
            "draft_id": LAST_DRAFT_ID,
            "new_body": new_body,
            "attachments": draft.get("attachments", []),
        }
    except Exception:
        logger.exception("edit_last_draft failed")
        raise HTTPException(status_code=500, detail="Failed to edit last draft")


# ---------- Chat endpoint ----------

@app.post("/chat", dependencies=[Depends(verify_api_key)])
def chat(
    prompt: str = Form(...),
    files: List[UploadFile] | None = File(None),
):
    """
    Intent-aware chat router:
    - detects intent
    - extracts structured data robustly
    - calls Gmail APIs or OpenAI as needed
    - supports multiple attachments in draft_email
    """
    global LAST_DRAFT_ID, CONVERSATION_HISTORY, DRAFT_MEMORY

    if not prompt or not isinstance(prompt, str):
        raise HTTPException(status_code=400, detail="prompt required")

    # check due reminders (for UI + browser notifications)
    due_reminders = get_due_reminders()

    # 1) Intent classification
    intent_prompt = (
        "You are an intent classifier for an email assistant. "
        "Reply with exactly ONE label from: "
        "get_unread, get_recent, get_important, get_urgent, get_last, "
        "get_by_date, draft_email, send_email, edit_draft, "
        "send_last_draft, improve_draft, show_draft, set_reminder, "
        "followup_suggestions, categorize_emails, unread_summary, chitchat. "
        "Return only the label."
    )

    intent = call_openai_chat(intent_prompt, prompt)
    if not intent:
        return {"reply": "AI could not determine intent.", "reminders_due": due_reminders}
    intent = intent.strip().lower()

    try:
        # ---------- Fetch operations ----------
        if intent == "get_unread":
            return {
                "reply": fetch_emails(limit=10, q="is:unread"),
                "reminders_due": due_reminders,
            }

        if intent == "get_recent":
            return {
                "reply": fetch_emails(limit=10),
                "reminders_due": due_reminders,
            }

        if intent == "get_important":
            return {
                "reply": list_important()["important"],
                "reminders_due": due_reminders,
            }

        if intent == "get_last":
            mails = fetch_emails(limit=1)
            return {
                "reply": mails[0] if mails else "No emails found",
                "reminders_due": due_reminders,
            }

        if intent == "get_urgent":
            mails = fetch_emails(limit=50)
            urgent = []
            for m in mails:
                headers = {h["name"]: h["value"] for h in m.get("payload", {}).get("headers", [])}
                scr = score_urgent(headers, m.get("snippet", ""))
                if scr >= 3:
                    urgent.append({
                        "id": m["id"],
                        "subject": headers.get("Subject"),
                        "from": headers.get("From"),
                        "snippet": m.get("snippet"),
                        "date": m.get("date") or headers.get("Date"),
                        "score": scr
                    })
            return {
                "reply": urgent or "No urgent emails found",
                "reminders_due": due_reminders,
            }

        if intent == "followup_suggestions":
            mails = fetch_emails(limit=50, q="in:inbox")
            followups = []
            for m in mails:
                headers = {h["name"]: h["value"] for h in m.get("payload", {}).get("headers", [])}
                scr = score_followup(headers, m.get("snippet", ""))
                if scr >= 2:
                    followups.append({
                        "id": m["id"],
                        "subject": headers.get("Subject"),
                        "from": headers.get("From"),
                        "snippet": m.get("snippet"),
                        "date": m.get("date") or headers.get("Date"),
                        "score": scr
                    })
            return {
                "reply": followups or "No clear follow-up mails detected.",
                "reminders_due": due_reminders,
            }

        if intent == "categorize_emails":
            mails = smart_labels(limit=30)["smart"]
            return {"reply": mails, "reminders_due": due_reminders}

        if intent == "unread_summary":
            summary = unread_summary(limit=10)
            return {"reply": summary.get("summary"), "reminders_due": due_reminders}

        if intent == "set_reminder":
            extraction = call_openai_chat(
                "Extract reminder details in JSON: "
                '{"task":"", "datetime":""} from this text. Return ONLY JSON.',
                prompt
            )
            data = extract_json_safely(extraction)

            if not data or not data.get("task") or not data.get("datetime"):
                return {
                    "reply": "Couldn't set reminder. Please include clear task and date/time.",
                    "reminders_due": due_reminders,
                }

            rid = f"rem-{len(REMINDERS) + 1}"
            data["delivered"] = False
            REMINDERS[rid] = data

            return {
                "reply": f"Reminder set: {data['task']} at {data['datetime']}",
                "reminder_id": rid,
                "reminders_due": due_reminders,
            }

        if intent == "get_by_date":
            text = prompt.lower().strip()

            if "yesterday" in text:
                now = datetime.utcnow()
                start = datetime(now.year, now.month, now.day) - timedelta(days=1)
                end = start + timedelta(days=1)
                start_epoch = int(start.timestamp())
                end_epoch = int(end.timestamp())
                q = f"after:{start_epoch} before:{end_epoch}"
                mails = fetch_emails(limit=50, q=q)
                return {"reply": mails, "reminders_due": due_reminders}

            extracted = call_openai_chat(
                "Extract ONLY a date in YYYY-MM-DD. No words, no symbols.",
                prompt,
            )

            if not extracted:
                return {"reply": "I couldn't extract a date.", "reminders_due": due_reminders}

            extracted = extracted.strip()
            try:
                dt = datetime.strptime(extracted, "%Y-%m-%d")
            except Exception:
                return {
                    "reply": f"Invalid date format extracted: {extracted}",
                    "reminders_due": due_reminders,
                }

            start = dt
            end = dt + timedelta(days=1)
            start_epoch = int(start.timestamp())
            end_epoch = int(end.timestamp())
            q = f"after:{start_epoch} before:{end_epoch}"
            mails = fetch_emails(limit=50, q=q)
            return {"reply": mails, "reminders_due": due_reminders}

        # ---------- Draft email creation ----------
        if intent == "draft_email":
            instruct = (
                "Return ONLY valid JSON with schema: "
                '{"to":"", "subject":"", "body":""} . No extra text.'
            )
            raw = call_openai_chat(instruct, prompt)
            extraction = extract_json_safely(raw)

            if not extraction:
                raw2 = call_openai_chat(
                    "STRICT: Return ONLY JSON with keys to, subject, body.", prompt
                )
                extraction = extract_json_safely(raw2)

            if not extraction:
                return {
                    "reply": "Couldn't extract email details. Please specify recipient and body.",
                    "reminders_due": due_reminders,
                }

            to = extraction.get("to") or ""
            subject = extraction.get("subject") or "No Subject"
            body = extraction.get("body") or ""
            if not to:
                return {
                    "reply": "Recipient not detected. Please include an email address.",
                    "reminders_due": due_reminders,
                }

            mime = MIMEMultipart()
            mime["To"] = to
            mime["Subject"] = subject

            mime.attach(MIMEText(body, "plain"))

            attachment_names: List[str] = []

            if files:
                for f in files:
                    if not f:
                        continue
                    attachment_names.append(f.filename)
                    part = MIMEBase("application", "octet-stream")
                    file_bytes = f.file.read()
                    part.set_payload(file_bytes)
                    encoders.encode_base64(part)
                    part.add_header(
                        "Content-Disposition",
                        f'attachment; filename="{f.filename}"'
                    )
                    mime.attach(part)

            raw_msg = base64.urlsafe_b64encode(mime.as_bytes()).decode()

            try:
                service = get_gmail_service()
                draft = service.users().drafts().create(
                    userId="me",
                    body={"message": {"raw": raw_msg}}
                ).execute()
                draft_id = draft.get("id")
            except Exception:
                logger.exception("Failed to create Gmail draft; storing memory-only draft")
                draft_id = f"memory-{len(DRAFT_MEMORY) + 1}"
                draft = {"id": draft_id}

            DRAFT_MEMORY[draft_id] = {
                "to": to,
                "subject": subject,
                "body": body,
                "attachments": attachment_names,
                "created_at": datetime.utcnow().isoformat()
            }
            LAST_DRAFT_ID = draft_id

            preview = {
                "to": to,
                "subject": subject,
                "body": body,
                "attachments": attachment_names,
            }

            return {
                "reply": f"Draft created for {to}",
                "draft_id": draft_id,
                "preview": preview,
                "reminders_due": due_reminders,
            }

        # ---------- Send email (one-off) ----------
        if intent == "send_email":
            instruct = 'Return ONLY JSON: {"to":"","subject":"","body":""}.'
            raw = call_openai_chat(instruct, prompt)
            extraction = extract_json_safely(raw)
            if not extraction:
                raw2 = call_openai_chat("STRICT: Return only JSON with keys to, subject, body.", prompt)
                extraction = extract_json_safely(raw2)
            if not extraction:
                return {
                    "reply": "Could not extract email details to send.",
                    "reminders_due": due_reminders,
                }

            to = extraction.get("to")
            body = extraction.get("body", "")
            subject = extraction.get("subject", "No Subject")
            if not to:
                return {
                    "reply": "Recipient was not detected.",
                    "reminders_due": due_reminders,
                }
            try:
                service = get_gmail_service()
                mime = MIMEText(body)
                mime["To"] = to
                mime["Subject"] = subject
                raw_msg = base64.urlsafe_b64encode(mime.as_bytes()).decode()
                sent = service.users().messages().send(userId="me", body={"raw": raw_msg}).execute()
                return {"reply": f"Email sent to {to}", "sent": sent, "reminders_due": due_reminders}
            except Exception:
                logger.exception("send_email (one-off) failed")
                return {"reply": "Failed to send email (Gmail error).", "reminders_due": due_reminders}

        # ---------- Edit/improve draft via chat ----------
        if intent in ("edit_draft", "improve_draft"):
            if not LAST_DRAFT_ID or LAST_DRAFT_ID not in DRAFT_MEMORY:
                return {
                    "reply": "No draft available to edit.",
                    "reminders_due": due_reminders,
                }
            draft = DRAFT_MEMORY[LAST_DRAFT_ID]
            base_body = draft.get("body", "")
            if intent == "edit_draft":
                instruction = prompt
                system = "Edit the email body according to this instruction, keep full structure sensible."
                new_body = call_openai_chat(system, f"Instruction: {instruction}\n\nEmail:\n{base_body}")
            else:
                system = "Improve tone, clarity, and professionalism of this email. Preserve meaning."
                new_body = call_openai_chat(system, base_body)

            if not new_body:
                return {"reply": "AI failed to produce an edited draft.", "reminders_due": due_reminders}

            draft["body"] = new_body

            try:
                if not str(LAST_DRAFT_ID).startswith("memory-"):
                    service = get_gmail_service()
                    mime = MIMEMultipart()
                    mime["To"] = draft["to"]
                    mime["Subject"] = draft["subject"]
                    mime.attach(MIMEText(new_body, "plain"))
                    # NOTE: Gmail-side attachments from original draft are preserved only if we rebuild full MIME.
                    # For simplicity we only update text here; attachments remain on Gmail's original draft.
                    raw_msg = base64.urlsafe_b64encode(mime.as_bytes()).decode()
                    service.users().drafts().update(
                        userId="me",
                        id=LAST_DRAFT_ID,
                        body={"message": {"raw": raw_msg}},
                    ).execute()
            except Exception:
                logger.exception("update Gmail draft failed (memory preserved)")

            return {
                "reply": "Draft updated.",
                "draft_id": LAST_DRAFT_ID,
                "new_body": new_body,
                "attachments": draft.get("attachments", []),
                "reminders_due": due_reminders,
            }

        # ---------- Send last draft via intent ----------
        if intent == "send_last_draft":
            if not LAST_DRAFT_ID or LAST_DRAFT_ID not in DRAFT_MEMORY:
                return {"reply": "No draft found to send.", "reminders_due": due_reminders}
            draft = DRAFT_MEMORY[LAST_DRAFT_ID]
            try:
                service = get_gmail_service()
                if not str(LAST_DRAFT_ID).startswith("memory-"):
                    sent = service.users().drafts().send(userId="me", body={"id": LAST_DRAFT_ID}).execute()
                else:
                    mime = MIMEText(draft["body"])
                    mime["To"] = draft["to"]
                    mime["Subject"] = draft["subject"]
                    raw_msg = base64.urlsafe_b64encode(mime.as_bytes()).decode()
                    sent = service.users().messages().send(userId="me", body={"raw": raw_msg}).execute()
                draft["sent_at"] = datetime.utcnow().isoformat()
                return {"reply": f"Sent draft to {draft['to']}", "sent": sent, "reminders_due": due_reminders}
            except Exception:
                logger.exception("send_last_draft failed")
                return {"reply": "Failed to send last draft (Gmail error).", "reminders_due": due_reminders}

        # ---------- Fallback: chitchat ----------
        out = call_openai_chat("You are Genie, a helpful assistant. Reply conversationally.", prompt)
        if out is None:
            return {"reply": "AI service unavailable.", "reminders_due": due_reminders}
        return {"reply": out, "reminders_due": due_reminders}

    except Exception:
        logger.exception("Unhandled error in /chat")
        raise HTTPException(status_code=500, detail="Internal server error")


# ---------- News endpoint ----------

@app.get("/news", dependencies=[Depends(verify_api_key)])
def get_news(limit: int = 10, category: str = "general"):
    """Fetch latest news articles by category."""
    try:
        NEWS_API_KEY = os.getenv("NEWS_API_KEY")
        
        # Map stock category to business for NewsAPI
        api_category = "business" if category == "stock" else category
        
        if NEWS_API_KEY and category != "stock":
            # Use NewsAPI for standard categories
            url = f"https://newsapi.org/v2/top-headlines?country=us&category={api_category}&pageSize={limit}&apiKey={NEWS_API_KEY}"
            response = requests.get(url, timeout=10)
            response.raise_for_status()
            data = response.json()
            
            articles = []
            for article in data.get("articles", [])[:limit]:
                if article.get("title") and article.get("title") != "[Removed]":
                    articles.append({
                        "title": article.get("title", ""),
                        "description": article.get("description", ""),
                        "url": article.get("url", ""),
                        "source": article.get("source", {}).get("name", "Unknown"),
                        "publishedAt": article.get("publishedAt", ""),
                    })
            if articles:
                return {"articles": articles}
        
        # Inshorts API (open) for fresh category-based news
        inshorts_map = {
            "general": "all",
            "business": "business",
            "technology": "technology",
            "sports": "sports",
            "entertainment": "entertainment",
            "stock": "business",
        }
        if category in inshorts_map:
            try:
                inshorts_url = f"https://inshorts.deta.dev/news?category={inshorts_map[category]}"
                inshorts_resp = requests.get(inshorts_url, timeout=10)
                inshorts_resp.raise_for_status()
                inshorts_data = inshorts_resp.json()
                articles = []
                for item in inshorts_data.get("data", [])[: limit * 2]:
                    title = (item.get("title") or "").strip()
                    if not title:
                        continue
                    content = (item.get("content") or "").strip()
                    url = item.get("readMoreUrl") or item.get("url") or ""
                    published = parse_human_date(item.get("date")) or item.get("date")
                    source = item.get("author") or "Inshorts"
                    
                    if category == "stock":
                        stock_keywords = [
                            "stock",
                            "market",
                            "finance",
                            "ipo",
                            "fintech",
                            "wall street",
                            "nasdaq",
                            "dow jones",
                            "s&p",
                            "earning",
                            "revenue",
                        ]
                        combined = f"{title.lower()} {content.lower()}"
                        if not any(keyword in combined for keyword in stock_keywords):
                            continue
                    
                    articles.append({
                        "title": title,
                        "description": content,
                        "url": url,
                        "source": source,
                        "publishedAt": published,
                    })
                    if len(articles) >= limit:
                        break
                if articles:
                    return {"articles": articles}
            except Exception:
                logger.exception("Inshorts fetch failed")
        
        # For stock market or when NewsAPI key not available, use alternative sources
        if category == "stock":
            # Use Alpha Vantage News & Sentiment API or Yahoo Finance RSS
            try:
                # Try Yahoo Finance RSS for stock news
                yahoo_url = "https://feeds.finance.yahoo.com/rss/2.0/headline"
                yahoo_response = requests.get(yahoo_url, timeout=10)
                yahoo_response.raise_for_status()
                import xml.etree.ElementTree as ET
                root = ET.fromstring(yahoo_response.content)
                articles = []
                for item in root.findall(".//item")[:limit]:
                    title = item.find("title")
                    link = item.find("link")
                    desc = item.find("description")
                    pub_date = item.find("pubDate")
                    articles.append({
                        "title": title.text if title is not None else "Stock News",
                        "description": desc.text if desc is not None else "",
                        "url": link.text if link is not None else "",
                        "source": "Yahoo Finance",
                        "publishedAt": pub_date.text if pub_date is not None else "",
                    })
                if articles:
                    return {"articles": articles}
            except Exception:
                logger.exception("Yahoo Finance RSS failed")
        
        # Fallback to category-specific sources when NewsAPI key not available
        articles = []
        
        # Map categories to appropriate search queries/sources
        category_queries = {
            "general": "https://hn.algolia.com/api/v1/search?tags=front_page",
            "technology": "https://hn.algolia.com/api/v1/search?tags=story&numericFilters=points>10",
            "business": "https://hn.algolia.com/api/v1/search?query=business%20finance&tags=story",
            "stock": "https://hn.algolia.com/api/v1/search?query=stock%20market%20finance&tags=story",
            "sports": "https://hn.algolia.com/api/v1/search?query=sports%20football%20basketball&tags=story",
            "entertainment": "https://hn.algolia.com/api/v1/search?query=entertainment%20movie%20music&tags=story",
        }
        
        # Try category-specific Hacker News search
        if category in category_queries:
            try:
                hn_url = category_queries[category]
                hn_response = requests.get(hn_url, timeout=10)
                hn_response.raise_for_status()
                hn_data = hn_response.json()
                
                for hit in hn_data.get("hits", [])[:limit]:
                    title = hit.get("title") or hit.get("story_title") or "Untitled"
                    url = hit.get("url") or hit.get("story_url") or "https://news.ycombinator.com"
                    desc = hit.get("story_text") or hit.get("comment_text") or ""
                    published = hit.get("created_at")
                    
                    # Additional filtering for sports/entertainment to ensure relevance
                    title_lower = title.lower()
                    if category == "sports":
                        sports_keywords = ["sport", "football", "basketball", "soccer", "baseball", "tennis", "golf", "olympic", "athlete", "game", "match", "championship", "league", "team"]
                        if not any(keyword in title_lower for keyword in sports_keywords):
                            continue
                    elif category == "entertainment":
                        ent_keywords = ["movie", "film", "music", "actor", "celebrity", "entertainment", "tv", "show", "series", "album", "song", "concert", "award"]
                        if not any(keyword in title_lower for keyword in ent_keywords):
                            continue
                    
                    articles.append({
                        "title": title,
                        "description": desc[:200] if desc else "",
                        "url": url,
                        "source": "Hacker News" if category != "stock" else "Financial News",
                        "publishedAt": published,
                    })
                
                if articles:
                    return {"articles": articles}
            except Exception:
                logger.exception(f"Hacker News search for {category} failed")
        
        # Final fallback: use RSS feeds for better category-specific content
        rss_feeds = {
            "sports": "https://feeds.feedburner.com/ndtvsports-latest",
            "entertainment": "https://feeds.feedburner.com/ndtvmovies-latest",
            "technology": "https://feeds.feedburner.com/ndtv-latest",
            "business": "https://feeds.feedburner.com/ndtvprofit-latest",
        }
        
        if category in rss_feeds:
            try:
                import xml.etree.ElementTree as ET
                rss_url = rss_feeds[category]
                rss_response = requests.get(rss_url, timeout=10)
                rss_response.raise_for_status()
                root = ET.fromstring(rss_response.content)
                
                for item in root.findall(".//item")[:limit]:
                    title_elem = item.find("title")
                    link_elem = item.find("link")
                    desc_elem = item.find("description")
                    pub_date_elem = item.find("pubDate")
                    
                    if title_elem is not None and title_elem.text:
                        articles.append({
                            "title": title_elem.text,
                            "description": desc_elem.text if desc_elem is not None and desc_elem.text else "",
                            "url": link_elem.text if link_elem is not None else "",
                            "source": "NDTV",
                            "publishedAt": pub_date_elem.text if pub_date_elem is not None else "",
                        })
                
                if articles:
                    return {"articles": articles}
            except Exception:
                logger.exception(f"RSS feed for {category} failed")
        
        # Ultimate fallback: general Hacker News
        try:
            hn_url = "https://hn.algolia.com/api/v1/search?tags=front_page"
            hn_response = requests.get(hn_url, timeout=10)
            hn_response.raise_for_status()
            hn_data = hn_response.json()
            
            for hit in hn_data.get("hits", [])[:limit]:
                title = hit.get("title") or hit.get("story_title") or "Untitled"
                url = hit.get("url") or hit.get("story_url") or "https://news.ycombinator.com"
                desc = hit.get("story_text") or hit.get("comment_text") or ""
                published = hit.get("created_at")
                articles.append({
                    "title": title,
                    "description": desc[:200] if desc else "",
                    "url": url,
                    "source": "Hacker News",
                    "publishedAt": published,
                })
        except Exception:
            logger.exception("Final Hacker News fallback failed")
        
        return {"articles": articles}
    except Exception:
        logger.exception("get_news failed")
        return {"articles": []}


# ---------- Health ----------

@app.get("/health")
def health():
    return {"status": "ok", "time": datetime.utcnow().isoformat()}


# ---------- Run ----------

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("api_server:app", host="0.0.0.0", port=int(os.getenv("PORT", 8000)), reload=True)

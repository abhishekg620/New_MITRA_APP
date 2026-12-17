import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from . import db


SESSION_COOKIE = "mitra_session"
SESSION_DAYS = 30
MAX_UPLOAD_BYTES = 12 * 1024 * 1024
MAX_CHAT_CHARS = 12000
MAX_DOCUMENT_CHARS = 250000
ALLOWED_PLANS = ["free", "starter", "pro", "creator", "business", "enterprise"]
RATE_LOCK = threading.Lock()
RATE_BUCKETS = {}


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def response(status, body, headers=None):
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    output_headers = [("Content-Type", "application/json; charset=utf-8"), ("Cache-Control", "no-store"), ("Content-Length", str(len(payload)))]
    output_headers.extend(headers or [])
    return status, output_headers, payload


def error(status, message, headers=None):
    return response(status, {"error": message}, headers)


def parse_json(raw_body):
    try:
        value = json.loads(raw_body.decode("utf-8"))
        return value if isinstance(value, dict) else None
    except (ValueError, UnicodeDecodeError):
        return None


def cookie_value(headers, name):
    for item in headers.get("Cookie", "").split(";"):
        key, separator, value = item.strip().partition("=")
        if separator and key == name:
            return value
    return ""


def user_from_headers(headers):
    token = cookie_value(headers, SESSION_COOKIE)
    if not token:
        return None
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with db.connect() as connection:
        row = connection.execute(
            "SELECT u.id,u.email,u.role,u.status FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires_at>?",
            (token_hash, now_iso()),
        ).fetchone()
        if not row or row["status"] != "active":
            return None
        return dict(row)


def session_cookie(headers, token=None, clear=False):
    secure = headers.get("X-Forwarded-Proto", "").split(",", 1)[0].strip().lower() == "https"
    cookie = SESSION_COOKIE + "=" + ("" if clear else token or "") + "; Path=/; HttpOnly; SameSite=Lax"
    cookie += "; Max-Age=0" if clear else "; Max-Age={}".format(SESSION_DAYS * 24 * 60 * 60)
    if secure:
        cookie += "; Secure"
    return ("Set-Cookie", cookie)


def new_session(user_id, headers):
    token = secrets.token_urlsafe(36)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expiry = datetime.now(timezone.utc).timestamp() + SESSION_DAYS * 86400
    expires = datetime.fromtimestamp(expiry, timezone.utc).replace(microsecond=0).isoformat()
    with db.connect() as connection:
        connection.execute("DELETE FROM sessions WHERE expires_at<=?", (now_iso(),))
        connection.execute("INSERT INTO sessions(token_hash,user_id,expires_at) VALUES(?,?,?)", (token_hash, user_id, expires))
    return session_cookie(headers, token)


def password_digest(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310000)
    return salt, digest


def user_payload(user):
    return {"id": user["id"], "email": user["email"], "role": user["role"]}


def current_plan(connection, user_id):
    row = connection.execute(
        "SELECT p.*,s.status AS subscription_status,s.razorpay_subscription_id,s.cancel_at_cycle_end "
        "FROM subscriptions s JOIN plans p ON p.id=s.plan_id "
        "WHERE s.user_id=? AND s.status IN ('active','pending_cancel') "
        "ORDER BY s.updated_at DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    if not row:
        row = connection.execute("SELECT * FROM plans WHERE id='free'").fetchone()
    if not row:
        return {"id": "free", "name": "Free", "monthly_message_limit": 100, "assistant_limit": 0, "allowed_models": ["gpt-4o-mini"], "feature_flags": {}}
    data = dict(row)
    for field in ("allowed_models", "feature_flags"):
        try:
            data[field] = json.loads(data.get(field) or ("[]" if field == "allowed_models" else "{}"))
        except ValueError:
            data[field] = [] if field == "allowed_models" else {}
    return data


def safe_plan(row):
    item = dict(row)
    for field in ("allowed_models", "feature_flags"):
        try:
            item[field] = json.loads(item.get(field) or ("[]" if field == "allowed_models" else "{}"))
        except ValueError:
            item[field] = [] if field == "allowed_models" else {}
    return item


def auth_routes(method, path, headers, raw_body):
    if method == "POST" and path in ("/api/auth/register", "/api/auth/login"):
        client = headers.get("Remote-Addr", "unknown")
        if not rate_allowed("auth:" + client, limit=15, period=900):
            return error(429, "Bahut sign-in requests aaye. 15 minute baad try karein.", [("Retry-After", "900")])
    data = parse_json(raw_body) or {}
    secure_headers = []
    if method == "GET" and path == "/api/auth/session":
        user = user_from_headers(headers)
        if not user:
            return response(200, {"authenticated": False})
        with db.connect() as connection:
            plan = current_plan(connection, user["id"])
            key_row = connection.execute("SELECT key_fingerprint,updated_at FROM api_credentials WHERE user_id=? AND provider='openai'", (user["id"],)).fetchone()
        return response(200, {"authenticated": True, "user": user_payload(user), "plan": plan, "byokConnected": bool(key_row)})
    if method == "POST" and path == "/api/auth/register":
        if not safe_same_origin(headers):
            return error(403, "Cross-site request block kar di gayi.")
        email = str(data.get("email", "")).strip().lower()
        password = str(data.get("password", ""))
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) or len(email) > 254:
            return error(400, "Sahi email address daalein.")
        if len(password) < 10 or len(password) > 256:
            return error(400, "Password kam se kam 10 characters ka ho.")
        user_id = str(uuid.uuid4())
        salt, digest = password_digest(password)
        admin_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
        role = "admin" if admin_email and hmac.compare_digest(email, admin_email) else "user"
        try:
            with db.connect() as connection:
                connection.execute("INSERT INTO users(id,email,password_salt,password_hash,role) VALUES(?,?,?,?,?)", (user_id, email, salt, digest, role))
                connection.execute("INSERT INTO subscriptions(id,user_id,plan_id,status) VALUES(?,?,?,'active')", (str(uuid.uuid4()), user_id, "free"))
        except sqlite3.IntegrityError:
            return error(409, "Is email se account pehle se hai. Login karein.")
        secure_headers.append(new_session(user_id, headers))
        return response(201, {"authenticated": True, "user": {"id": user_id, "email": email, "role": role}}, secure_headers)
    if method == "POST" and path == "/api/auth/login":
        if not safe_same_origin(headers):
            return error(403, "Cross-site request block kar di gayi.")
        email = str(data.get("email", "")).strip().lower()
        password = str(data.get("password", ""))
        with db.connect() as connection:
            user = connection.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if not user or user["status"] != "active":
            return error(401, "Email ya password sahi nahi hai.")
        _, digest = password_digest(password, user["password_salt"])
        if not hmac.compare_digest(digest, user["password_hash"]):
            return error(401, "Email ya password sahi nahi hai.")
        secure_headers.append(new_session(user["id"], headers))
        return response(200, {"authenticated": True, "user": user_payload(user)}, secure_headers)
    if method == "POST" and path == "/api/auth/logout":
        token = cookie_value(headers, SESSION_COOKIE)
        if token:
            with db.connect() as connection:
                connection.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
        return response(200, {"ok": True}, [session_cookie(headers, clear=True)])
    return None


def safe_same_origin(headers):
    origin = headers.get("Origin")
    host = headers.get("Host")
    fetch_site = headers.get("Sec-Fetch-Site", "").lower()
    if fetch_site == "cross-site":
        return False
    if not origin:
        return True
    try:
        return bool(host) and urlsplit(origin).netloc.lower() == host.lower()
    except ValueError:
        return False


def rate_allowed(key, limit=60, period=60):
    now = time.monotonic()
    with RATE_LOCK:
        items = RATE_BUCKETS.setdefault(key, [])
        items[:] = [item for item in items if item > now - period]
        if len(items) >= limit:
            return False
        items.append(now)
        return True


def require_user(headers):
    user = user_from_headers(headers)
    if not user:
        return None, error(401, "Session khatam ho gayi. Dobara login karein.")
    return user, None


def require_admin(user):
    return user and user.get("role") == "admin"


def list_plans(user_id=None):
    with db.connect() as connection:
        rows = connection.execute("SELECT * FROM plans WHERE is_active=1 ORDER BY sort_order").fetchall()
        result = [safe_plan(row) for row in rows]
        if user_id:
            active = current_plan(connection, user_id)
            for plan in result:
                plan["current"] = plan["id"] == active["id"]
        return result


def model_list(user_id=None):
    with db.connect() as connection:
        if user_id:
            plan = current_plan(connection, user_id)
            allowed = set(plan.get("allowed_models", []))
        else:
            allowed = set()
        rows = connection.execute("SELECT id,display_name,provider,minimum_plan FROM model_configs WHERE is_active=1 ORDER BY sort_order").fetchall()
        return [{**dict(row), "available": not user_id or row["id"] in allowed} for row in rows]


def monthly_usage(connection, user_id):
    row = connection.execute(
        "SELECT COALESCE(SUM(message_count),0) AS messages,COALESCE(SUM(input_tokens),0) AS input_tokens,"
        "COALESCE(SUM(output_tokens),0) AS output_tokens,COALESCE(SUM(total_tokens),0) AS tokens,"
        "COALESCE(SUM(estimated_cost_usd),0) AS cost FROM usage_records "
        "WHERE user_id=? AND created_at>=strftime('%Y-%m-01 00:00:00','now')",
        (user_id,),
    ).fetchone()
    return dict(row)


def user_api_key(user_id):
    with db.connect() as connection:
        row = connection.execute("SELECT encrypted_key FROM api_credentials WHERE user_id=? AND provider='openai'", (user_id,)).fetchone()
    if row:
        return decrypt_api_key(row["encrypted_key"]), "byok"
    return os.environ.get("OPENAI_API_KEY", ""), "platform"


def encryption_key():
    configured = os.environ.get("DATA_ENCRYPTION_KEY", "") or os.environ.get("APP_SECRET_KEY", "")
    if not configured:
        return None
    return hashlib.sha256(configured.encode("utf-8")).digest()


def encrypt_api_key(value):
    key = encryption_key()
    if not key:
        raise RuntimeError("DATA_ENCRYPTION_KEY configure karein, tabhi BYOK key encrypt hogi.")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, value.encode("utf-8"), b"mitra:openai:byok:v1")


def decrypt_api_key(value):
    key = encryption_key()
    if not key:
        raise RuntimeError("DATA_ENCRYPTION_KEY missing hai.")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    blob = bytes(value)
    return AESGCM(key).decrypt(blob[:12], blob[12:], b"mitra:openai:byok:v1").decode("utf-8")


def responses_text(result):
    if isinstance(result.get("output_text"), str):
        return result["output_text"].strip()
    pieces = []
    for item in result.get("output", []):
        for part in item.get("content", []):
            if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                pieces.append(part["text"])
    return "\n".join(pieces).strip()


def upstream_error_message(code, body):
    category = ""
    try:
        details = json.loads(body.decode("utf-8")).get("error", {})
        category = str(details.get("code", "")) + " " + str(details.get("type", "")) + " " + str(details.get("message", ""))
    except (ValueError, UnicodeDecodeError, AttributeError):
        pass
    lowered = category.lower()
    if "api key" in lowered or "invalid_api_key" in lowered or "authentication" in lowered:
        return "OpenAI ne API key accept nahi ki. Key/account settings check karein."
    if "quota" in lowered or "billing" in lowered or code == 429:
        return "OpenAI API ka quota ya billing limit poora ho gaya hai. Account usage check karein."
    if "model" in lowered:
        return "Selected AI model is account ke liye available nahi hai. Model settings check karein."
    return "AI service ne request reject ki. Model aur API account settings check karein."


def add_failure(user_id, model, category):
    try:
        with db.connect() as connection:
            connection.execute("INSERT INTO api_failures(id,user_id,model,category) VALUES(?,?,?,?)", (str(uuid.uuid4()), user_id, model, category))
    except sqlite3.Error:
        pass


def model_cost(connection, model, input_tokens, output_tokens):
    row = connection.execute("SELECT input_usd_per_million,output_usd_per_million FROM model_configs WHERE id=?", (model,)).fetchone()
    if not row:
        return 0.0
    return round((int(input_tokens or 0) * row["input_usd_per_million"] + int(output_tokens or 0) * row["output_usd_per_million"]) / 1_000_000, 8)


def safe_error_from_http(error_obj):
    code = getattr(error_obj, "code", 502)
    try:
        body = error_obj.read(100000)
    except OSError:
        body = b""
    return code, upstream_error_message(code, body)


def make_ai_request(api_key, model, instructions, input_items, temperature=0.7, stream=False):
    payload = {"model": model, "instructions": instructions, "input": input_items, "max_output_tokens": 1200, "stream": bool(stream)}
    if model not in ("o1", "o3-mini", "o3", "gpt-5.4-mini"):
        payload["temperature"] = max(0, min(2, float(temperature)))
    request = Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        method="POST",
    )
    return request


def owned_assistant(connection, assistant_id, user_id):
    if not assistant_id:
        return None
    return connection.execute("SELECT * FROM assistants WHERE id=? AND user_id=?", (assistant_id, user_id)).fetchone()


def ensure_conversation(connection, user_id, conversation_id, title, model, assistant_id=None):
    if conversation_id:
        row = connection.execute(
            "SELECT * FROM conversations WHERE id=? AND user_id=? AND ((assistant_id IS NULL AND ? IS NULL) OR assistant_id=?)",
            (conversation_id, user_id, assistant_id, assistant_id),
        ).fetchone()
        if not row:
            return None, False
        return row, False
    new_id = str(uuid.uuid4())
    safe_title = " ".join(title.split())[:72] or "Nayi chat"
    connection.execute("INSERT INTO conversations(id,user_id,title,model,assistant_id) VALUES(?,?,?,?,?)", (new_id, user_id, safe_title, model, assistant_id))
    return connection.execute("SELECT * FROM conversations WHERE id=?", (new_id,)).fetchone(), True


def chat_context(connection, user_id, conversation, assistant_row, message, document_ids, image_ids, model):
    previous = connection.execute("SELECT role,content FROM messages WHERE conversation_id=? AND user_id=? ORDER BY created_at DESC LIMIT 20", (conversation["id"], user_id)).fetchall()
    previous = list(reversed(previous))
    inputs = [{"role": row["role"], "content": row["content"]} for row in previous]
    instructions = (assistant_row["instructions"] if assistant_row else "") or "You are Mitra, a helpful Hindi/Hinglish AI assistant. Reply in the user's language, clearly and safely."
    if assistant_row:
        instructions = instructions[:12000]
    doc_texts = []
    document_rows = []
    if assistant_row:
        document_rows.extend(connection.execute(
            "SELECT id,filename,extracted_text FROM documents WHERE assistant_id=? AND user_id=? AND extracted_text!='' ORDER BY created_at DESC LIMIT 8",
            (assistant_row["id"], user_id),
        ).fetchall())
    seen_ids = {row["id"] for row in document_rows}
    if document_ids:
        placeholders = ",".join("?" for _ in document_ids[:8])
        rows = connection.execute(
            "SELECT id,filename,extracted_text FROM documents WHERE id IN ({}) AND user_id=?".format(placeholders),
            (*document_ids[:8], user_id),
        ).fetchall()
        document_rows.extend(row for row in rows if row["id"] not in seen_ids)
    remaining_chars = 75000
    for row in document_rows:
        if remaining_chars <= 0:
            break
        snippet = row["extracted_text"][:remaining_chars]
        if snippet:
            doc_texts.append("[Uploaded document: {}]\n{}".format(row["filename"], snippet))
            remaining_chars -= len(snippet)
    image_parts = []
    for image_id in image_ids[:4]:
        row = connection.execute("SELECT filename,mime_type,binary_content FROM documents WHERE id=? AND user_id=?", (image_id, user_id)).fetchone()
        if row and row["binary_content"] and row["mime_type"].startswith("image/"):
            encoded = base64.b64encode(row["binary_content"]).decode("ascii")
            image_parts.append({"type": "input_image", "image_url": "data:{};base64,{}".format(row["mime_type"], encoded)})
    user_content = message
    if doc_texts:
        user_content += "\n\n" + "\n\n".join(doc_texts)
    if image_parts:
        content = [{"type": "input_text", "text": user_content}] + image_parts
        inputs.append({"role": "user", "content": content})
    else:
        inputs.append({"role": "user", "content": user_content})
    return instructions, inputs


def check_chat_entitlements(connection, user_id, plan, model, assistant_row):
    usage = monthly_usage(connection, user_id)
    limit = int(plan.get("monthly_message_limit", 0))
    if limit and usage["messages"] >= limit:
        return "Is plan ka monthly message limit poora ho gaya. Billing se plan upgrade karein."
    if not limit and plan["id"] != "enterprise":
        return "Is plan mein AI messages enabled nahi hain."
    if model not in plan.get("allowed_models", []):
        return "Ye model aapke current plan mein available nahi hai."
    if assistant_row and not plan.get("feature_flags", {}).get("builder"):
        return "Custom assistant ke liye Creator plan ya usse upar chahiye."
    if assistant_row and not plan.get("feature_flags", {}).get("uploads"):
        count = connection.execute("SELECT COUNT(*) AS n FROM documents WHERE assistant_id=? AND user_id=?", (assistant_row["id"], user_id)).fetchone()["n"]
        if count:
            return "Knowledge documents ke liye Pro plan ya usse upar chahiye."
    setting = connection.execute("SELECT value FROM admin_settings WHERE key='platform_spending_limit_usd'").fetchone()
    try:
        spending_limit = float(setting["value"]) if setting else 0.0
    except (ValueError, TypeError):
        spending_limit = 0.0
    credential = connection.execute("SELECT 1 FROM api_credentials WHERE user_id=? AND provider='openai'", (user_id,)).fetchone()
    if spending_limit > 0:
        spent = connection.execute(
            "SELECT COALESCE(SUM(estimated_cost_usd),0) AS amount FROM usage_records WHERE billing_source='platform' AND created_at>=strftime('%Y-%m-01 00:00:00','now')"
        ).fetchone()["amount"]
        if float(spent) >= spending_limit and not credential:
            return "Platform ka monthly AI spending limit poora ho gaya. Apni API key jodein ya admin se contact karein."
    return ""


def record_user_message(connection, user_id, conversation_id, message, model):
    message_id = str(uuid.uuid4())
    connection.execute("INSERT INTO messages(id,conversation_id,user_id,role,content,model) VALUES(?,?,?,?,?,?)", (message_id, conversation_id, user_id, "user", message[:MAX_CHAT_CHARS], model))
    connection.execute("UPDATE conversations SET updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?", (conversation_id, user_id))
    return message_id


def save_ai_result(user_id, conversation_id, assistant_id, model, billing_source, answer, usage):
    input_tokens = int((usage or {}).get("input_tokens", 0) or 0)
    output_tokens = int((usage or {}).get("output_tokens", 0) or 0)
    with db.connect() as connection:
        cost = model_cost(connection, model, input_tokens, output_tokens)
        message_id = str(uuid.uuid4())
        connection.execute("INSERT INTO messages(id,conversation_id,user_id,role,content,model,input_tokens,output_tokens,estimated_cost_usd) VALUES(?,?,?,?,?,?,?,?,?)", (message_id, conversation_id, user_id, "assistant", answer[:50000], model, input_tokens, output_tokens, cost))
        connection.execute("UPDATE conversations SET updated_at=CURRENT_TIMESTAMP,model=? WHERE id=? AND user_id=?", (model, conversation_id, user_id))
        connection.execute("INSERT INTO usage_records(id,user_id,conversation_id,assistant_id,model,provider,billing_source,input_tokens,output_tokens,total_tokens,estimated_cost_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (str(uuid.uuid4()), user_id, conversation_id, assistant_id, model, "openai", billing_source, input_tokens, output_tokens, input_tokens + output_tokens, cost))
    return {"input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": input_tokens + output_tokens, "estimated_cost_usd": cost}


def prepare_chat(user, data, message):
    regenerate = bool(data.get("regenerate"))
    if regenerate:
        message = ""
    if not isinstance(message, str) or not message.strip():
        if not regenerate:
            return None, error(400, "Pehle message likhein.")
    message = message.strip()
    if len(message) > MAX_CHAT_CHARS:
        return None, error(413, "Message bahut lamba hai.")
    if not rate_allowed("chat:user:" + user["id"], limit=40):
        return None, error(429, "Bahut saare requests aa rahe hain. Thodi der baad koshish karein.", [("Retry-After", "60")])
    conversation_id = str(data.get("conversation_id", "")).strip() or None
    assistant_id = str(data.get("assistant_id", "")).strip() or None
    model = str(data.get("model", "")).strip()
    document_ids = [item for item in data.get("document_ids", []) if isinstance(item, str)][:8] if isinstance(data.get("document_ids"), list) else []
    image_ids = [item for item in data.get("image_ids", []) if isinstance(item, str)][:4] if isinstance(data.get("image_ids"), list) else []
    with db.connect() as connection:
        plan = current_plan(connection, user["id"])
        models = connection.execute("SELECT id FROM model_configs WHERE id=? AND is_active=1", (model,)).fetchone() if model else None
        if not model or not models:
            allowed = plan.get("allowed_models", [])
            model = allowed[0] if allowed else "gpt-4o-mini"
        assistant_row = owned_assistant(connection, assistant_id, user["id"])
        if assistant_id and not assistant_row:
            return None, error(404, "Assistant nahi mila.")
        reason = check_chat_entitlements(connection, user["id"], plan, model, assistant_row)
        if reason:
            return None, error(403, reason)
        try:
            api_key, billing_source = user_api_key(user["id"])
        except Exception:
            add_failure(user["id"], model, "credential_decrypt")
            return None, error(503, "Saved API key decrypt nahi hui. API key settings se dobara save karein.")
        if not api_key:
            add_failure(user["id"], model, "missing_platform_key")
            return None, error(503, "AI provider key configure nahi hai. Apni key jodein ya platform admin se contact karein.")
        conversation, created = ensure_conversation(connection, user["id"], conversation_id, message, model, assistant_id)
        if not conversation:
            return None, error(404, "Chat nahi mili.")
        if regenerate:
            last = connection.execute("SELECT rowid,role FROM messages WHERE conversation_id=? AND user_id=? ORDER BY rowid DESC LIMIT 1", (conversation["id"], user["id"])).fetchone()
            if not last or last["role"] not in ("assistant", "user"):
                return None, error(400, "Regenerate karne ke liye pichhla AI jawab chahiye.")
            if last["role"] == "assistant":
                connection.execute("DELETE FROM messages WHERE rowid=?", (last["rowid"],))
            last_user = connection.execute("SELECT rowid,content FROM messages WHERE conversation_id=? AND user_id=? AND role='user' ORDER BY rowid DESC LIMIT 1", (conversation["id"], user["id"])).fetchone()
            if not last_user:
                return None, error(400, "Pichhla user message nahi mila.")
            message = last_user["content"]
            connection.execute("DELETE FROM messages WHERE rowid=?", (last_user["rowid"],))
        instructions, input_items = chat_context(connection, user["id"], conversation, assistant_row, message, document_ids, image_ids, model)
        if data.get("deep_think"):
            instructions += " Think carefully before answering. Give a concise rationale, assumptions, and a useful result without exposing private internal reasoning."
        user_message_id = record_user_message(connection, user["id"], conversation["id"], message, model)
    return {
        "conversation_id": conversation["id"],
        "conversation_created": created,
        "user_message_id": user_message_id,
        "assistant_id": assistant_id,
        "model": model,
        "api_key": api_key,
        "billing_source": billing_source,
        "instructions": instructions,
        "inputs": input_items,
        "temperature": float(assistant_row["temperature"]) if assistant_row else 0.7,
        "user_id": user["id"],
    }, None


def chat_json(user, data):
    message = data.get("message")
    context, failure = prepare_chat(user, data, message)
    if failure:
        return failure
    request = make_ai_request(context["api_key"], context["model"], context["instructions"], context["inputs"], context["temperature"], False)
    try:
        with urlopen(request, timeout=90) as upstream:
            result = json.loads(upstream.read().decode("utf-8"))
    except HTTPError as exc:
        code, message = safe_error_from_http(exc)
        add_failure(user["id"], context["model"], "upstream_{}".format(code))
        return error(502 if code >= 500 else 400, message)
    except (URLError, TimeoutError, OSError, ValueError, UnicodeDecodeError):
        add_failure(user["id"], context["model"], "network")
        return error(502, "AI service tak pahunch nahi paaya. Internet check karke dobara try karein.")
    answer = responses_text(result)
    if not answer:
        add_failure(user["id"], context["model"], "empty_response")
        return error(502, "AI se khaali jawab aaya. Dobara koshish karein.")
    usage = save_ai_result(user["id"], context["conversation_id"], context["assistant_id"], context["model"], context["billing_source"], answer, result.get("usage", {}))
    return response(200, {"answer": answer, "conversation_id": context["conversation_id"], "user_message_id": context["user_message_id"], "model": context["model"], "usage": usage})


def chat_stream(user, data):
    context, failure = prepare_chat(user, data, data.get("message"))
    if failure:
        return failure
    request = make_ai_request(context["api_key"], context["model"], context["instructions"], context["inputs"], context["temperature"], True)
    try:
        upstream = urlopen(request, timeout=90)
    except HTTPError as exc:
        code, message = safe_error_from_http(exc)
        add_failure(user["id"], context["model"], "upstream_{}".format(code))
        return error(502 if code >= 500 else 400, message)
    except (URLError, TimeoutError, OSError):
        add_failure(user["id"], context["model"], "network")
        return error(502, "AI service tak pahunch nahi paaya. Internet check karke dobara try karein.")

    def stream():
        collected = []
        token_usage = {}
        try:
            for raw_line in upstream:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data_line = line[5:].strip()
                if data_line == "[DONE]":
                    break
                try:
                    event = json.loads(data_line)
                except ValueError:
                    continue
                event_type = event.get("type", "")
                if event_type == "response.output_text.delta":
                    delta = event.get("delta", "")
                    if isinstance(delta, str):
                        collected.append(delta)
                        yield ("data: " + json.dumps({"delta": delta}, ensure_ascii=False) + "\n\n").encode("utf-8")
                elif event_type == "response.completed":
                    response_data = event.get("response", {})
                    token_usage = response_data.get("usage", {}) if isinstance(response_data, dict) else {}
                elif event_type in ("response.failed", "error"):
                    add_failure(user["id"], context["model"], "stream_failed")
                    yield b'data: {"error":"AI response stream fail ho gayi."}\n\n'
                    return
            answer = "".join(collected).strip()
            if answer:
                usage = save_ai_result(user["id"], context["conversation_id"], context["assistant_id"], context["model"], context["billing_source"], answer, token_usage)
                completion = {"done": True, "conversation_id": context["conversation_id"], "user_message_id": context["user_message_id"], "model": context["model"], "usage": usage}
            else:
                add_failure(user["id"], context["model"], "empty_stream")
                completion = {"error": "AI se khaali jawab aaya."}
            yield ("data: " + json.dumps(completion, ensure_ascii=False) + "\n\n").encode("utf-8")
        except GeneratorExit:
            try:
                upstream.close()
            finally:
                raise
        except OSError:
            add_failure(user["id"], context["model"], "stream_disconnect")
            yield b'data: {"error":"Connection ruk gaya. Dobara koshish karein."}\n\n'
        finally:
            upstream.close()

    return 200, [("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-cache, no-transform"), ("X-Accel-Buffering", "no"), ("Connection", "keep-alive")], stream()


def conversation_routes(user, method, path, data):
    parts = [part for part in path.split("/") if part]
    with db.connect() as connection:
        if len(parts) == 2 and method == "GET":
            rows = connection.execute(
                "SELECT c.id,c.title,c.model,c.created_at,c.updated_at,COUNT(m.id) AS message_count "
                "FROM conversations c LEFT JOIN messages m ON m.conversation_id=c.id "
                "WHERE c.user_id=? GROUP BY c.id ORDER BY c.updated_at DESC LIMIT 200",
                (user["id"],),
            ).fetchall()
            return response(200, {"conversations": [dict(row) for row in rows]})
        if len(parts) == 2 and method == "POST":
            title = str(data.get("title", "Nayi chat")).strip()[:72] or "Nayi chat"
            conversation_id = str(uuid.uuid4())
            plan = current_plan(connection, user["id"])
            model = str(data.get("model") or (plan.get("allowed_models") or ["gpt-4o-mini"])[0])
            if model not in plan.get("allowed_models", []):
                return error(403, "Ye model aapke current plan mein available nahi hai.")
            connection.execute("INSERT INTO conversations(id,user_id,title,model) VALUES(?,?,?,?)", (conversation_id, user["id"], title, model))
            return response(201, {"conversation": {"id": conversation_id, "title": title, "model": model}})
        if len(parts) >= 3:
            conversation_id = parts[2]
            row = connection.execute("SELECT * FROM conversations WHERE id=? AND user_id=?", (conversation_id, user["id"])).fetchone()
            if not row:
                return error(404, "Chat nahi mili.")
            if len(parts) == 5 and parts[3] == "messages" and method == "PATCH":
                message_id = parts[4]
                content = str(data.get("content", "")).strip()
                if not content or len(content) > MAX_CHAT_CHARS:
                    return error(400, "Message khaali ya bahut lamba hai.")
                target = connection.execute("SELECT rowid,role FROM messages WHERE id=? AND conversation_id=? AND user_id=?", (message_id, conversation_id, user["id"])).fetchone()
                if not target or target["role"] != "user":
                    return error(404, "Edit karne wala message nahi mila.")
                connection.execute("DELETE FROM messages WHERE conversation_id=? AND rowid>?", (conversation_id, target["rowid"]))
                connection.execute("UPDATE messages SET content=? WHERE id=? AND conversation_id=? AND user_id=?", (content, message_id, conversation_id, user["id"]))
                connection.execute("UPDATE conversations SET updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?", (conversation_id, user["id"]))
                return response(200, {"ok": True})
            if len(parts) == 3 and method == "GET":
                messages = connection.execute("SELECT id,role,content,model,input_tokens,output_tokens,created_at FROM messages WHERE conversation_id=? AND user_id=? ORDER BY created_at", (conversation_id, user["id"])).fetchall()
                return response(200, {"conversation": dict(row), "messages": [dict(item) for item in messages]})
            if len(parts) == 3 and method == "PATCH":
                title = str(data.get("title", "")).strip()[:72]
                if not title:
                    return error(400, "Chat ka naam khaali nahi ho sakta.")
                connection.execute("UPDATE conversations SET title=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?", (title, conversation_id, user["id"]))
                return response(200, {"ok": True, "title": title})
            if len(parts) == 3 and method == "DELETE":
                connection.execute("DELETE FROM conversations WHERE id=? AND user_id=?", (conversation_id, user["id"]))
                return response(200, {"ok": True})
    return None


def assistant_public(row, base_url=""):
    item = dict(row)
    item["published"] = bool(item.get("published"))
    item["temperature"] = float(item.get("temperature", 0.7))
    try:
        item["allowed_origins"] = json.loads(item.get("allowed_origins") or "[]")
    except ValueError:
        item["allowed_origins"] = []
    if item.get("published") and item.get("public_id"):
        item["embed_code"] = '<script src="{}/embed.js" data-assistant="{}" defer></script>'.format(base_url.rstrip("/"), item["public_id"])
    else:
        item["embed_code"] = ""
    return item


def assistant_routes(user, method, path, data, headers):
    parts = [part for part in path.split("/") if part]
    base_url = ("https://" if headers.get("X-Forwarded-Proto", "").startswith("https") else "http://") + headers.get("Host", "localhost")
    with db.connect() as connection:
        if len(parts) == 2 and method == "GET":
            rows = connection.execute("SELECT a.*,(SELECT COUNT(*) FROM documents d WHERE d.assistant_id=a.id) AS document_count FROM assistants a WHERE a.user_id=? ORDER BY a.updated_at DESC", (user["id"],)).fetchall()
            return response(200, {"assistants": [assistant_public(row, base_url) for row in rows]})
        if len(parts) == 2 and method == "POST":
            plan = current_plan(connection, user["id"])
            if not plan.get("feature_flags", {}).get("builder"):
                return error(403, "AI assistants banane ke liye Creator plan chahiye.")
            count = connection.execute("SELECT COUNT(*) AS n FROM assistants WHERE user_id=?", (user["id"],)).fetchone()["n"]
            if count >= int(plan.get("assistant_limit", 0)):
                return error(403, "Assistant limit poora ho gaya. Plan upgrade karein.")
            name = str(data.get("name", "")).strip()[:80]
            if not name:
                return error(400, "Assistant ka naam daalein.")
            assistant_id = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO assistants(id,user_id,name,description,avatar,instructions,model,temperature,welcome_message) VALUES(?,?,?,?,?,?,?,?,?)",
                (assistant_id, user["id"], name, str(data.get("description", ""))[:500], str(data.get("avatar", "✦"))[:8], str(data.get("instructions", ""))[:12000], str(data.get("model", "gpt-4o-mini")), max(0, min(2, float(data.get("temperature", 0.7) or 0.7))), str(data.get("welcome_message", "Namaste! Main aapki madad ke liye taiyar hoon."))[:500]),
            )
            row = connection.execute("SELECT * FROM assistants WHERE id=?", (assistant_id,)).fetchone()
            return response(201, {"assistant": assistant_public(row, base_url)})
        if len(parts) >= 3:
            assistant_id = parts[2]
            row = connection.execute("SELECT * FROM assistants WHERE id=? AND user_id=?", (assistant_id, user["id"])).fetchone()
            if not row:
                return error(404, "Assistant nahi mila.")
            if len(parts) == 3 and method == "GET":
                docs = connection.execute("SELECT id,filename,mime_type,byte_size,created_at FROM documents WHERE assistant_id=? AND user_id=? ORDER BY created_at DESC", (assistant_id, user["id"])).fetchall()
                return response(200, {"assistant": assistant_public(row, base_url), "documents": [dict(item) for item in docs]})
            if len(parts) == 3 and method == "PATCH":
                fields = {"name": 80, "description": 500, "avatar": 8, "instructions": 12000, "welcome_message": 500, "model": 80, "theme": 20, "position": 20}
                assignments, values = [], []
                for field, limit in fields.items():
                    if field not in data:
                        continue
                    value = str(data[field])
                    if field == "model":
                        plan = current_plan(connection, user["id"])
                        if value not in plan.get("allowed_models", []):
                            return error(403, "Selected model current plan mein available nahi hai.")
                    assignments.append(field + "=?")
                    values.append(value[:limit])
                if "temperature" in data:
                    try:
                        temperature = float(data["temperature"])
                        if not 0 <= temperature <= 2:
                            raise ValueError()
                    except (ValueError, TypeError):
                        return error(400, "Temperature 0 se 2 ke beech honi chahiye.")
                    assignments.append("temperature=?")
                    values.append(temperature)
                if "allowed_origins" in data:
                    origins = data["allowed_origins"]
                    if isinstance(origins, str):
                        origins = [item.strip() for item in origins.split(",") if item.strip()]
                    if not isinstance(origins, list) or len(origins) > 50 or any(not valid_origin(origin) for origin in origins):
                        return error(400, "Allowed website origins sahi format mein daalein.")
                    assignments.append("allowed_origins=?")
                    values.append(json.dumps(sorted(set(origins))))
                if assignments:
                    assignments.append("updated_at=CURRENT_TIMESTAMP")
                    connection.execute("UPDATE assistants SET {} WHERE id=? AND user_id=?".format(",".join(assignments)), (*values, assistant_id, user["id"]))
                updated = connection.execute("SELECT * FROM assistants WHERE id=?", (assistant_id,)).fetchone()
                return response(200, {"assistant": assistant_public(updated, base_url)})
            if len(parts) == 4 and parts[3] == "publish" and method == "POST":
                plan = current_plan(connection, user["id"])
                if not plan.get("feature_flags", {}).get("embed"):
                    return error(403, "Website embed Business plan mein available hai.")
                origins = json.loads(row["allowed_origins"] or "[]")
                if not origins:
                    return error(400, "Publish karne se pehle allowed website origins add karein.")
                public_id = row["public_id"] or secrets.token_urlsafe(32)
                connection.execute("UPDATE assistants SET published=1,public_id=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?", (public_id, assistant_id, user["id"]))
                updated = connection.execute("SELECT * FROM assistants WHERE id=?", (assistant_id,)).fetchone()
                return response(200, {"assistant": assistant_public(updated, base_url)})
            if len(parts) == 4 and parts[3] == "unpublish" and method == "POST":
                connection.execute("UPDATE assistants SET published=0,updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?", (assistant_id, user["id"]))
                return response(200, {"ok": True})
            if len(parts) == 3 and method == "DELETE":
                connection.execute("DELETE FROM assistants WHERE id=? AND user_id=?", (assistant_id, user["id"]))
                return response(200, {"ok": True})
    return None


def valid_origin(origin):
    try:
        parsed = urlsplit(origin)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc) and parsed.path in ("", "/") and not parsed.query and not parsed.fragment
    except ValueError:
        return False


def file_text(filename, mime, content):
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix in ("txt", "md", "csv") or mime.startswith("text/"):
        return content.decode("utf-8-sig", errors="replace")[:MAX_DOCUMENT_CHARS]
    if suffix == "pdf" or mime == "application/pdf":
        try:
            from pypdf import PdfReader
            import io
            reader = PdfReader(io.BytesIO(content))
            pages = []
            for page in reader.pages[:100]:
                pages.append(page.extract_text() or "")
            return "\n".join(pages)[:MAX_DOCUMENT_CHARS]
        except ImportError:
            raise ValueError("PDF support ke liye server dependencies update karein.")
        except Exception:
            raise ValueError("PDF text extract nahi ho paaya.")
    if suffix == "docx" or mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        try:
            from docx import Document
            import io
            document = Document(io.BytesIO(content))
            return "\n".join(paragraph.text for paragraph in document.paragraphs)[:MAX_DOCUMENT_CHARS]
        except ImportError:
            raise ValueError("DOCX support ke liye server dependencies update karein.")
        except Exception:
            raise ValueError("DOCX text extract nahi ho paaya.")
    return ""


def file_routes(user, method, path, data):
    parts = [part for part in path.split("/") if part]
    if method == "POST" and path == "/api/files":
        try:
            filename = str(data.get("filename", "")).replace("\\", "/").split("/")[-1][:180]
            mime = str(data.get("mime_type", "application/octet-stream")).lower()
            encoded = str(data.get("data_base64", ""))
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            return error(400, "File data read nahi hua.")
        if not filename or len(content) > MAX_UPLOAD_BYTES:
            return error(413, "File size ya filename valid nahi hai.")
        suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        allowed = {"txt", "md", "csv", "pdf", "docx", "png", "jpg", "jpeg", "webp"}
        if suffix not in allowed:
            return error(415, "TXT, Markdown, CSV, PDF, DOCX, PNG, JPG ya WebP file upload karein.")
        if suffix == "pdf" and not content.startswith(b"%PDF"):
            return error(415, "PDF file verify nahi hui.")
        if suffix == "png" and not content.startswith(b"\x89PNG"):
            return error(415, "PNG file verify nahi hui.")
        if suffix in ("jpg", "jpeg") and not content.startswith(b"\xff\xd8\xff"):
            return error(415, "JPEG file verify nahi hui.")
        if suffix == "webp" and not (content.startswith(b"RIFF") and content[8:12] == b"WEBP"):
            return error(415, "WebP file verify nahi hui.")
        assistant_id = str(data.get("assistant_id", "")).strip() or None
        conversation_id = str(data.get("conversation_id", "")).strip() or None
        with db.connect() as connection:
            plan = current_plan(connection, user["id"])
            if not plan.get("feature_flags", {}).get("uploads"):
                return error(403, "File upload ke liye Pro plan chahiye.")
            if len(content) > int(plan.get("max_file_bytes", MAX_UPLOAD_BYTES)):
                return error(413, "File size aapke current plan limit se badi hai.")
            if assistant_id and not owned_assistant(connection, assistant_id, user["id"]):
                return error(404, "Assistant nahi mila.")
            if conversation_id and not connection.execute("SELECT 1 FROM conversations WHERE id=? AND user_id=?", (conversation_id, user["id"])).fetchone():
                return error(404, "Chat nahi mili.")
            try:
                extracted = file_text(filename, mime, content)
            except ValueError as exc:
                return error(415, str(exc))
            is_image = suffix in ("png", "jpg", "jpeg", "webp")
            actual_mime = mime if mime.startswith("image/") else {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}.get(suffix, mime)
            document_id = str(uuid.uuid4())
            connection.execute("INSERT INTO documents(id,user_id,assistant_id,conversation_id,filename,mime_type,byte_size,extracted_text,binary_content) VALUES(?,?,?,?,?,?,?,?,?)", (document_id, user["id"], assistant_id, conversation_id, filename, actual_mime, len(content), extracted, content if is_image else None))
        return response(201, {"document": {"id": document_id, "filename": filename, "mime_type": actual_mime, "byte_size": len(content), "has_text": bool(extracted)}})
    if method == "GET" and len(parts) == 3 and parts[:2] == ["api", "files"]:
        with db.connect() as connection:
            rows = connection.execute("SELECT id,filename,mime_type,byte_size,assistant_id,conversation_id,created_at FROM documents WHERE user_id=? ORDER BY created_at DESC LIMIT 100", (user["id"],)).fetchall()
        return response(200, {"documents": [dict(row) for row in rows]})
    if method == "DELETE" and len(parts) == 3 and parts[:2] == ["api", "files"]:
        with db.connect() as connection:
            connection.execute("DELETE FROM documents WHERE id=? AND user_id=?", (parts[2], user["id"]))
        return response(200, {"ok": True})
    return None


def razorpay_credentials():
    key_id = os.environ.get("RAZORPAY_KEY_ID", "").strip()
    key_secret = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
    if not key_id or not key_secret:
        return None, None
    return key_id, key_secret


def razorpay_call(method, endpoint, payload=None):
    key_id, key_secret = razorpay_credentials()
    if not key_id:
        raise RuntimeError("Razorpay test/live API keys configure nahi hain.")
    basic = base64.b64encode((key_id + ":" + key_secret).encode("utf-8")).decode("ascii")
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request("https://api.razorpay.com/v1" + endpoint, data=body, headers={"Authorization": "Basic " + basic, "Content-Type": "application/json"}, method=method)
    try:
        with urlopen(request, timeout=20) as result:
            return json.loads(result.read().decode("utf-8"))
    except HTTPError as exc:
        # Never include Razorpay credentials or raw gateway errors in client responses.
        raise RuntimeError("Razorpay ne request accept nahi ki. API keys, plan ya account setup check karein.") from exc
    except (URLError, TimeoutError, OSError, ValueError, UnicodeDecodeError) as exc:
        raise RuntimeError("Razorpay service tak pahunch nahi paaya.") from exc


def ensure_razorpay_plan(plan):
    if plan["razorpay_plan_id"]:
        return plan["razorpay_plan_id"]
    if int(plan["price_paise"]) < 100:
        raise RuntimeError("Paid Razorpay plan ka amount ₹1 ya usse zyada hona chahiye.")
    remote = razorpay_call("POST", "/plans", {"period": "monthly", "interval": 1, "item": {"name": "Mitra {}".format(plan["name"]), "amount": int(plan["price_paise"]), "currency": "INR", "description": "Mitra {} monthly plan".format(plan["name"])}})
    plan_id = str(remote.get("id", ""))
    if not plan_id:
        raise RuntimeError("Razorpay plan ID nahi mila.")
    with db.connect() as connection:
        connection.execute("UPDATE plans SET razorpay_plan_id=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (plan_id, plan["id"]))
    return plan_id


def billing_routes(user, method, path, data):
    if path == "/api/billing/overview" and method == "GET":
        with db.connect() as connection:
            plan = current_plan(connection, user["id"])
            subscription = connection.execute("SELECT id,plan_id,status,current_start,current_end,cancel_at_cycle_end,created_at FROM subscriptions WHERE user_id=? ORDER BY updated_at DESC LIMIT 1", (user["id"],)).fetchone()
            transactions = connection.execute("SELECT id,amount_paise,currency,status,invoice_number,created_at FROM payment_transactions WHERE user_id=? ORDER BY created_at DESC LIMIT 50", (user["id"],)).fetchall()
            paid_subscription = connection.execute("SELECT 1 FROM subscriptions WHERE user_id=? AND plan_id!='free' AND razorpay_subscription_id IS NOT NULL AND status IN ('active','pending_cancel') LIMIT 1", (user["id"],)).fetchone()
        key_id, _ = razorpay_credentials()
        return response(200, {"plan": plan, "subscription": dict(subscription) if subscription else None, "payments": [dict(row) for row in transactions], "razorpay_configured": bool(key_id), "can_cancel": bool(paid_subscription)})
    if path == "/api/billing/subscribe" and method == "POST":
        plan_id = str(data.get("plan_id", ""))
        if plan_id not in ALLOWED_PLANS or plan_id == "free":
            return error(400, "Paid plan chunein.")
        with db.connect() as connection:
            plan = connection.execute("SELECT * FROM plans WHERE id=? AND is_active=1", (plan_id,)).fetchone()
            if not plan:
                return error(404, "Plan nahi mila.")
            current_paid = connection.execute("SELECT 1 FROM subscriptions WHERE user_id=? AND plan_id!='free' AND status IN ('active','authenticated','pending_cancel') LIMIT 1", (user["id"],)).fetchone()
            if current_paid:
                return error(409, "Pehle current paid subscription cancel hone dein; phir naya plan choose karein.")
        try:
            razorpay_plan_id = ensure_razorpay_plan(dict(plan))
            remote = razorpay_call("POST", "/subscriptions", {"plan_id": razorpay_plan_id, "total_count": 12, "customer_notify": 1, "notes": {"mitra_user_id": user["id"], "mitra_plan_id": plan_id}})
        except RuntimeError as exc:
            return error(503, str(exc))
        sub_id = str(remote.get("id", ""))
        if not sub_id:
            return error(502, "Razorpay ne subscription ID nahi diya.")
        local_id = str(uuid.uuid4())
        with db.connect() as connection:
            connection.execute("UPDATE subscriptions SET status='abandoned',updated_at=CURRENT_TIMESTAMP WHERE user_id=? AND status='created'", (user["id"],))
            connection.execute("INSERT INTO subscriptions(id,user_id,plan_id,razorpay_subscription_id,status) VALUES(?,?,?,?,?)", (local_id, user["id"], plan_id, sub_id, str(remote.get("status", "created"))))
        key_id, _ = razorpay_credentials()
        return response(201, {"subscription_id": sub_id, "key_id": key_id, "plan_name": plan["name"], "amount_paise": plan["price_paise"]})
    if path == "/api/billing/verify" and method == "POST":
        sub_id = str(data.get("razorpay_subscription_id", ""))
        payment_id = str(data.get("razorpay_payment_id", ""))
        signature = str(data.get("razorpay_signature", ""))
        _, key_secret = razorpay_credentials()
        if not sub_id or not payment_id or not signature or not key_secret:
            return error(400, "Razorpay payment details incomplete hain.")
        expected = hmac.new(key_secret.encode("utf-8"), (sub_id + "|" + payment_id).encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            return error(400, "Payment signature verify nahi hui.")
        with db.connect() as connection:
            local = connection.execute("SELECT * FROM subscriptions WHERE razorpay_subscription_id=? AND user_id=?", (sub_id, user["id"])).fetchone()
        if not local:
            return error(404, "Aapki subscription nahi mili.")
        try:
            remote = razorpay_call("GET", "/subscriptions/" + sub_id)
        except RuntimeError as exc:
            return error(502, str(exc))
        with db.connect() as connection:
            plan_row = connection.execute("SELECT razorpay_plan_id FROM plans WHERE id=?", (local["plan_id"],)).fetchone()
        if not plan_row or remote.get("plan_id") != plan_row["razorpay_plan_id"]:
            return error(400, "Razorpay plan match nahi hui.")
        remote_status = str(remote.get("status", "created"))
        if remote_status != "active":
            return error(402, "Subscription payment abhi confirm nahi hui. Razorpay webhook ka intezar karein.")
        now = datetime.now(timezone.utc).strftime("%Y-%m")
        invoice = "MIT-{}-{}".format(now.replace("-", ""), payment_id[-8:].upper())
        with db.connect() as connection:
            connection.execute("UPDATE subscriptions SET status=?,current_start=?,current_end=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?", (remote_status, str(remote.get("current_start") or ""), str(remote.get("current_end") or ""), local["id"], user["id"]))
            connection.execute("INSERT OR IGNORE INTO payment_transactions(id,user_id,subscription_id,razorpay_payment_id,amount_paise,status,invoice_number) VALUES(?,?,?,?,?,?,?)", (str(uuid.uuid4()), user["id"], local["id"], payment_id, int(remote.get("plan_item", {}).get("amount", 0) or 0), "authorized", invoice))
        return response(200, {"ok": True, "plan_id": local["plan_id"], "status": remote_status})
    if path == "/api/billing/cancel" and method == "POST":
        with db.connect() as connection:
            sub = connection.execute("SELECT * FROM subscriptions WHERE user_id=? AND status IN ('active','pending_cancel') ORDER BY updated_at DESC LIMIT 1", (user["id"],)).fetchone()
        if not sub or not sub["razorpay_subscription_id"]:
            return error(404, "Active paid subscription nahi mili.")
        at_cycle_end = bool(data.get("at_cycle_end", True))
        try:
            razorpay_call("POST", "/subscriptions/{}/cancel".format(sub["razorpay_subscription_id"]), {"cancel_at_cycle_end": at_cycle_end})
        except RuntimeError as exc:
            return error(502, str(exc))
        status = "pending_cancel" if at_cycle_end else "cancelled"
        with db.connect() as connection:
            connection.execute("UPDATE subscriptions SET status=?,cancel_at_cycle_end=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (status, int(at_cycle_end), sub["id"]))
        return response(200, {"ok": True, "status": status})
    return None


def webhook_route(method, path, headers, raw_body):
    if path != "/api/webhooks/razorpay" or method != "POST":
        return None
    secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
    signature = headers.get("X-Razorpay-Signature", "")
    event_id = headers.get("X-Razorpay-Event-Id", "").strip()
    if not secret or not signature:
        return error(503, "Razorpay webhook configure nahi hai.")
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return error(400, "Webhook signature verify nahi hui.")
    try:
        payload = json.loads(raw_body.decode("utf-8"))
        event_type = str(payload.get("event", ""))
    except (ValueError, UnicodeDecodeError, AttributeError):
        return error(400, "Webhook body valid JSON nahi hai.")
    if not event_type:
        return error(400, "Webhook event type missing hai.")
    event_key = event_id or hashlib.sha256(raw_body).hexdigest()
    subscription = payload.get("payload", {}).get("subscription", {}).get("entity", {})
    payment = payload.get("payload", {}).get("payment", {}).get("entity", {})
    remote_id = str(subscription.get("id") or payment.get("subscription_id") or "")
    if not remote_id:
        return response(200, {"ok": True, "ignored": True})
    status_map = {
        "subscription.authenticated": "authenticated",
        "subscription.activated": "active",
        "subscription.charged": "active",
        "subscription.pending": "pending",
        "subscription.halted": "halted",
        "subscription.cancelled": "cancelled",
        "subscription.completed": "completed",
    }
    new_status = status_map.get(event_type)
    with db.connect() as connection:
        existing = connection.execute("SELECT 1 FROM webhook_events WHERE id=?", (event_key,)).fetchone()
        if existing:
            return response(200, {"ok": True, "duplicate": True})
        try:
            connection.execute("INSERT INTO webhook_events(id,event_type,payload_sha256) VALUES(?,?,?)", (event_key, event_type, hashlib.sha256(raw_body).hexdigest()))
        except sqlite3.IntegrityError:
            return response(200, {"ok": True, "duplicate": True})
        local = connection.execute("SELECT id,user_id,plan_id FROM subscriptions WHERE razorpay_subscription_id=?", (remote_id,)).fetchone()
        if not local:
            return response(200, {"ok": True, "ignored": True})
        if new_status:
            connection.execute("UPDATE subscriptions SET status=?,current_start=COALESCE(NULLIF(?,''),current_start),current_end=COALESCE(NULLIF(?,''),current_end),updated_at=CURRENT_TIMESTAMP WHERE id=?", (new_status, str(subscription.get("current_start") or ""), str(subscription.get("current_end") or ""), local["id"]))
        if payment.get("id") and event_type in ("subscription.charged", "payment.captured", "payment.authorized", "payment.failed"):
            amount = int(payment.get("amount", 0) or 0)
            paid = event_type in ("subscription.charged", "payment.captured")
            invoice = "MIT-{}-{}".format(datetime.now(timezone.utc).strftime("%Y%m"), str(payment["id"])[-8:].upper()) if paid else None
            status = "captured" if paid else ("authorized" if event_type == "payment.authorized" else "failed")
            connection.execute("INSERT OR IGNORE INTO payment_transactions(id,user_id,subscription_id,razorpay_payment_id,amount_paise,currency,status,invoice_number) VALUES(?,?,?,?,?,?,?,?)", (str(uuid.uuid4()), local["user_id"], local["id"], str(payment["id"]), amount, str(payment.get("currency", "INR")), status, invoice))
    return response(200, {"ok": True})


def usage_routes(user, method, path, data):
    if path == "/api/usage" and method == "GET":
        with db.connect() as connection:
            plan = current_plan(connection, user["id"])
            usage = monthly_usage(connection, user["id"])
            series = connection.execute("SELECT date(created_at) AS day,SUM(message_count) AS messages,SUM(total_tokens) AS tokens,SUM(estimated_cost_usd) AS cost FROM usage_records WHERE user_id=? AND created_at>=date('now','-29 days') GROUP BY date(created_at) ORDER BY day", (user["id"],)).fetchall()
            breakdown = connection.execute("SELECT model,SUM(message_count) AS messages,SUM(input_tokens) AS input_tokens,SUM(output_tokens) AS output_tokens,SUM(estimated_cost_usd) AS cost FROM usage_records WHERE user_id=? AND created_at>=strftime('%Y-%m-01 00:00:00','now') GROUP BY model ORDER BY messages DESC", (user["id"],)).fetchall()
        limit = int(plan.get("monthly_message_limit", 0))
        return response(200, {"plan": plan, "usage": usage, "remaining_messages": max(0, limit - usage["messages"]) if limit else None, "daily": [dict(row) for row in series], "models": [dict(row) for row in breakdown]})
    if path == "/api/billing/invoices" and method == "GET":
        with db.connect() as connection:
            rows = connection.execute("SELECT t.invoice_number,t.razorpay_payment_id,t.amount_paise,t.currency,t.status,t.created_at,p.name AS plan_name FROM payment_transactions t LEFT JOIN subscriptions s ON s.id=t.subscription_id LEFT JOIN plans p ON p.id=s.plan_id WHERE t.user_id=? ORDER BY t.created_at DESC", (user["id"],)).fetchall()
        return response(200, {"invoices": [dict(row) for row in rows]})
    return None


def key_routes(user, method, path, data):
    if path == "/api/keys" and method == "GET":
        with db.connect() as connection:
            row = connection.execute("SELECT key_fingerprint,updated_at FROM api_credentials WHERE user_id=? AND provider='openai'", (user["id"],)).fetchone()
        platform = bool(os.environ.get("OPENAI_API_KEY", ""))
        return response(200, {"byok": {"connected": bool(row), "fingerprint": row["key_fingerprint"] if row else "", "updated_at": row["updated_at"] if row else None}, "platform_key_available": platform})
    if path == "/api/keys/openai" and method == "POST":
        key = str(data.get("api_key", "")).strip()
        if len(key) < 20 or len(key) > 500:
            return error(400, "Valid OpenAI API key daalein.")
        try:
            encrypted = encrypt_api_key(key)
        except (RuntimeError, ImportError):
            return error(503, "BYOK save karne ke liye DATA_ENCRYPTION_KEY aur cryptography package configure karein.")
        probe = Request("https://api.openai.com/v1/models", headers={"Authorization": "Bearer " + key}, method="GET")
        try:
            with urlopen(probe, timeout=15) as upstream:
                upstream.read(1)
        except HTTPError as exc:
            # Do not echo upstream text: it may contain part of the supplied key.
            return error(400, "OpenAI key verify nahi hui. Key, project access aur quota check karein." if exc.code in (401, 403) else "OpenAI key validation request fail hui.")
        except (URLError, TimeoutError, OSError):
            return error(502, "OpenAI key validation service tak pahunch nahi paaya.")
        fingerprint = hashlib.sha256(key.encode()).hexdigest()[-8:]
        with db.connect() as connection:
            connection.execute("INSERT INTO api_credentials(user_id,provider,encrypted_key,key_fingerprint,updated_at) VALUES(?,?,?,?,CURRENT_TIMESTAMP) ON CONFLICT(user_id,provider) DO UPDATE SET encrypted_key=excluded.encrypted_key,key_fingerprint=excluded.key_fingerprint,updated_at=CURRENT_TIMESTAMP", (user["id"], "openai", encrypted, fingerprint))
        return response(200, {"ok": True, "configured": True, "fingerprint": fingerprint})
    if path == "/api/keys/openai" and method == "DELETE":
        with db.connect() as connection:
            connection.execute("DELETE FROM api_credentials WHERE user_id=? AND provider='openai'", (user["id"],))
        return response(200, {"ok": True})
    return None


def admin_routes(user, method, path, data):
    if not path.startswith("/api/admin/"):
        return None
    if not require_admin(user):
        return error(403, "Admin access required hai.")
    parts = [part for part in path.split("/") if part]
    if path == "/api/admin/overview" and method == "GET":
        with db.connect() as connection:
            users = connection.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
            active = connection.execute("SELECT COUNT(*) AS n FROM subscriptions WHERE status IN ('active','pending_cancel') AND plan_id!='free'").fetchone()["n"]
            revenue = connection.execute("SELECT COALESCE(SUM(amount_paise),0) AS n FROM payment_transactions WHERE status='captured'").fetchone()["n"]
            usage = connection.execute("SELECT COUNT(*) AS messages,COALESCE(SUM(input_tokens),0) AS input_tokens,COALESCE(SUM(output_tokens),0) AS output_tokens,COALESCE(SUM(estimated_cost_usd),0) AS api_cost FROM usage_records WHERE billing_source='platform'").fetchone()
            models = connection.execute("SELECT model,COUNT(*) AS requests,SUM(total_tokens) AS tokens FROM usage_records GROUP BY model ORDER BY requests DESC LIMIT 8").fetchall()
            active_users = connection.execute("SELECT u.email,COUNT(r.id) AS messages FROM users u LEFT JOIN usage_records r ON r.user_id=u.id GROUP BY u.id ORDER BY messages DESC LIMIT 10").fetchall()
            failures = connection.execute("SELECT COUNT(*) AS n FROM api_failures WHERE created_at>=datetime('now','-30 days')").fetchone()["n"]
            fx_row = connection.execute("SELECT value FROM admin_settings WHERE key='usd_to_inr'").fetchone()
            try:
                usd_to_inr = float(fx_row["value"]) if fx_row else 0.0
            except (ValueError, TypeError):
                usd_to_inr = 0.0
        profit = int(revenue - float(usage["api_cost"]) * usd_to_inr * 100) if usd_to_inr > 0 else None
        return response(200, {"users": users, "active_subscriptions": active, "revenue_paise": revenue, "usage": dict(usage), "top_models": [dict(row) for row in models], "active_users": [dict(row) for row in active_users], "failed_requests_30d": failures, "usd_to_inr": usd_to_inr, "estimated_profit_paise": profit})
    if path == "/api/admin/payments" and method == "GET":
        with db.connect() as connection:
            rows = connection.execute("SELECT t.razorpay_payment_id,t.amount_paise,t.currency,t.status,t.invoice_number,t.created_at,u.email,p.name AS plan_name FROM payment_transactions t JOIN users u ON u.id=t.user_id LEFT JOIN subscriptions s ON s.id=t.subscription_id LEFT JOIN plans p ON p.id=s.plan_id ORDER BY t.created_at DESC LIMIT 100").fetchall()
        return response(200, {"payments": [dict(row) for row in rows]})
    if path == "/api/admin/users" and method == "GET":
        query = str(data.get("q", "")).strip().lower()
        with db.connect() as connection:
            rows = connection.execute("SELECT u.id,u.email,u.role,u.status,u.created_at,COALESCE((SELECT p.name FROM subscriptions s JOIN plans p ON p.id=s.plan_id WHERE s.user_id=u.id AND s.status IN ('active','pending_cancel') ORDER BY s.updated_at DESC LIMIT 1),'Free') AS plan,COALESCE((SELECT s.plan_id FROM subscriptions s WHERE s.user_id=u.id AND s.status IN ('active','pending_cancel') ORDER BY s.updated_at DESC LIMIT 1),'free') AS plan_id,COALESCE((SELECT SUM(message_count) FROM usage_records x WHERE x.user_id=u.id),0) AS messages FROM users u WHERE lower(u.email) LIKE ? ORDER BY u.created_at DESC LIMIT 200", ("%" + query[:100] + "%",)).fetchall()
        return response(200, {"users": [dict(row) for row in rows]})
    if len(parts) == 4 and parts[2] == "users" and method == "PATCH":
        target_id = parts[3]
        status = str(data.get("status", ""))
        role = str(data.get("role", ""))
        plan_id = str(data.get("plan_id", ""))
        if target_id == user["id"] and (status == "blocked" or role == "user"):
            return error(400, "Apne active admin account ko downgrade ya block nahi kar sakte.")
        with db.connect() as connection:
            target_user = connection.execute("SELECT id FROM users WHERE id=?", (target_id,)).fetchone()
            if not target_user:
                return error(404, "User nahi mila.")
            if plan_id:
                target_plan = connection.execute("SELECT id FROM plans WHERE id=? AND is_active=1", (plan_id,)).fetchone()
                if not target_plan:
                    return error(400, "Active plan ID valid nahi hai.")
                current_remote = connection.execute("SELECT id,plan_id FROM subscriptions WHERE user_id=? AND status IN ('active','pending_cancel') AND razorpay_subscription_id IS NOT NULL ORDER BY updated_at DESC LIMIT 1", (target_id,)).fetchone()
                if current_remote and current_remote["plan_id"] != plan_id:
                    return error(409, "Gateway subscription ko pehle Razorpay se cancel ya update karein.")
            if status in ("active", "blocked"):
                connection.execute("UPDATE users SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (status, target_id))
                if status == "blocked":
                    connection.execute("DELETE FROM sessions WHERE user_id=?", (target_id,))
            if role in ("user", "admin"):
                connection.execute("UPDATE users SET role=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (role, target_id))
            if plan_id:
                current_local = connection.execute("SELECT id FROM subscriptions WHERE user_id=? AND status IN ('active','pending_cancel') AND razorpay_subscription_id IS NULL ORDER BY updated_at DESC LIMIT 1", (target_id,)).fetchone()
                if current_local:
                    connection.execute("UPDATE subscriptions SET plan_id=?,status='active',updated_at=CURRENT_TIMESTAMP WHERE id=?", (plan_id, current_local["id"]))
                else:
                    connection.execute("UPDATE subscriptions SET status='cancelled',updated_at=CURRENT_TIMESTAMP WHERE user_id=? AND razorpay_subscription_id IS NULL AND status IN ('active','pending_cancel')", (target_id,))
                    connection.execute("INSERT INTO subscriptions(id,user_id,plan_id,status) VALUES(?,?,?,'active')", (str(uuid.uuid4()), target_id, plan_id))
            row = connection.execute("SELECT id,email,role,status FROM users WHERE id=?", (target_id,)).fetchone()
        return response(200, {"user": dict(row)})
    if len(parts) == 3 and parts[2] == "plans" and method == "GET":
        with db.connect() as connection:
            rows = connection.execute("SELECT * FROM plans ORDER BY sort_order").fetchall()
        return response(200, {"plans": [safe_plan(row) for row in rows]})
    if len(parts) == 4 and parts[2] == "plans" and method == "PATCH":
        plan_id = parts[3]
        updates = {}
        numeric = {"price_paise": (0, 100000000), "monthly_message_limit": (0, 10000000), "assistant_limit": (0, 100000), "max_file_bytes": (0, 1000000000), "sort_order": (-100, 100)}
        for key, (minimum, maximum) in numeric.items():
            if key in data:
                try:
                    value = int(data[key])
                    if not minimum <= value <= maximum:
                        raise ValueError()
                    updates[key] = value
                except (ValueError, TypeError):
                    return error(400, key + " ki value valid nahi hai.")
        if "name" in data:
            updates["name"] = str(data["name"]).strip()[:80]
        if "is_active" in data:
            updates["is_active"] = int(bool(data["is_active"]))
        if "allowed_models" in data:
            value = data["allowed_models"]
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                return error(400, "allowed_models list honi chahiye.")
            updates["allowed_models"] = json.dumps(value[:30])
        if "feature_flags" in data:
            if not isinstance(data["feature_flags"], dict):
                return error(400, "feature_flags object honi chahiye.")
            updates["feature_flags"] = json.dumps({key: bool(value) for key, value in data["feature_flags"].items()})
        if updates:
            with db.connect() as connection:
                if "price_paise" in updates:
                    updates["razorpay_plan_id"] = None
                assignments = [key + "=?" for key in updates] + ["updated_at=CURRENT_TIMESTAMP"]
                connection.execute("UPDATE plans SET {} WHERE id=?".format(",".join(assignments)), (*updates.values(), plan_id))
                row = connection.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
            if not row:
                return error(404, "Plan nahi mila.")
            return response(200, {"plan": safe_plan(row)})
        return error(400, "Badalne ke liye koi setting nahi mili.")
    if len(parts) == 3 and parts[2] == "models" and method == "GET":
        with db.connect() as connection:
            rows = connection.execute("SELECT * FROM model_configs ORDER BY sort_order").fetchall()
        return response(200, {"models": [dict(row) for row in rows]})
    if len(parts) == 4 and parts[2] == "models" and method == "PATCH":
        model_id = parts[3]
        allowed = {"display_name", "minimum_plan", "is_active", "input_usd_per_million", "output_usd_per_million", "sort_order"}
        updates = {key: data[key] for key in allowed if key in data}
        if not updates:
            return error(400, "Badalne ke liye koi model setting nahi mili.")
        for key in ("input_usd_per_million", "output_usd_per_million"):
            if key in updates:
                try:
                    updates[key] = max(0.0, float(updates[key]))
                except (ValueError, TypeError):
                    return error(400, "Model token price valid nahi hai.")
        if "is_active" in updates:
            updates["is_active"] = int(bool(updates["is_active"]))
        with db.connect() as connection:
            connection.execute("UPDATE model_configs SET {} WHERE id=?".format(",".join(key + "=?" for key in updates) + ",updated_at=CURRENT_TIMESTAMP"), (*updates.values(), model_id))
            row = connection.execute("SELECT * FROM model_configs WHERE id=?", (model_id,)).fetchone()
        return response(200, {"model": dict(row)}) if row else error(404, "Model nahi mila.")
    if path == "/api/admin/settings" and method == "GET":
        with db.connect() as connection:
            rows = connection.execute("SELECT key,value FROM admin_settings").fetchall()
        values = {row["key"]: row["value"] for row in rows}
        try:
            spending_limit = max(0.0, float(values.get("platform_spending_limit_usd", "0")))
        except (ValueError, TypeError):
            spending_limit = 0.0
        try:
            usd_to_inr = max(0.0, float(values.get("usd_to_inr", "0")))
        except (ValueError, TypeError):
            usd_to_inr = 0.0
        return response(200, {"settings": {"platform_spending_limit_usd": spending_limit, "usd_to_inr": usd_to_inr, "platform_api_key_available": bool(os.environ.get("OPENAI_API_KEY")), "razorpay_configured": bool(razorpay_credentials()[0])}})
    if path == "/api/admin/settings" and method == "PATCH":
        try:
            limit = max(0.0, float(data.get("platform_spending_limit_usd", 0)))
            usd_to_inr = max(0.0, min(10000.0, float(data.get("usd_to_inr", 0))))
        except (ValueError, TypeError):
            return error(400, "Spending limit valid number hona chahiye.")
        with db.connect() as connection:
            connection.execute("INSERT INTO admin_settings(key,value,updated_at) VALUES('platform_spending_limit_usd',?,CURRENT_TIMESTAMP) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=CURRENT_TIMESTAMP", (str(limit),))
            connection.execute("INSERT INTO admin_settings(key,value,updated_at) VALUES('usd_to_inr',?,CURRENT_TIMESTAMP) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=CURRENT_TIMESTAMP", (str(usd_to_inr),))
        return response(200, {"ok": True, "platform_spending_limit_usd": limit, "usd_to_inr": usd_to_inr})
    return error(404, "Admin route nahi mili.")


def public_assistant(public_id):
    with db.connect() as connection:
        row = connection.execute("SELECT a.*,u.id AS owner_id FROM assistants a JOIN users u ON u.id=a.user_id WHERE a.public_id=? AND a.published=1 AND u.status='active'", (public_id,)).fetchone()
        if not row:
            return None
        return dict(row)


def embed_signing_key():
    value = os.environ.get("APP_SECRET_KEY", "").strip()
    return value.encode("utf-8") if value else None


def embed_signature(public_id, origin):
    key = embed_signing_key()
    if not key:
        return ""
    return hmac.new(key, (public_id + "\n" + origin).encode("utf-8"), hashlib.sha256).hexdigest()


def cors_headers(origin):
    return [("Access-Control-Allow-Origin", origin), ("Vary", "Origin"), ("Access-Control-Allow-Credentials", "false")]


def valid_embed_token(public_id, allowed_origins, supplied):
    if not supplied:
        return False
    for origin in allowed_origins:
        expected = embed_signature(public_id, origin)
        if expected and hmac.compare_digest(expected, supplied):
            return True
    return False


def embed_routes(method, path, headers, raw_body, data):
    parts = [part for part in path.split("/") if part]
    if len(parts) < 3 or parts[:2] != ["api", "embed"]:
        return None
    public_id = parts[2]
    assistant = public_assistant(public_id)
    if not assistant:
        return error(404, "Published assistant nahi mila.")
    try:
        allowed = json.loads(assistant.get("allowed_origins") or "[]")
    except ValueError:
        allowed = []
    if not valid_embed_token(public_id, allowed, headers.get("X-Mitra-Embed-Token", "")):
        return error(403, "Widget token valid nahi hai.")
    if method == "OPTIONS":
        origin = headers.get("Origin", "")
        return 204, cors_headers(origin) + [
            ("Access-Control-Allow-Methods", "POST, GET, OPTIONS"),
            ("Access-Control-Allow-Headers", "Content-Type, X-Mitra-Embed-Token"),
            ("Access-Control-Max-Age", "600"),
            ("Content-Length", "0"),
        ], b""
    if len(parts) == 3 and method == "GET":
        return response(200, {"assistant": {
            "name": assistant["name"],
            "description": assistant["description"],
            "avatar": assistant["avatar"],
            "welcome_message": assistant["welcome_message"],
            "theme": assistant["theme"],
            "position": assistant["position"],
        }})
    if len(parts) == 4 and parts[3] == "chat" and method == "POST":
        owner_id = assistant["owner_id"]
        if not rate_allowed("embed:" + public_id + ":" + headers.get("Remote-Addr", "unknown"), limit=30):
            return error(429, "Is widget par bahut requests aayi hain. Thodi der baad try karein.")
        message = str(data.get("message", ""))
        owner = {"id": owner_id, "email": "embed", "role": "user"}
        request_data = {
            "message": message,
            "assistant_id": assistant["id"],
            "conversation_id": data.get("conversation_id"),
            "model": assistant["model"],
        }
        return chat_json(owner, request_data)
    return error(404, "Embed route nahi mili.")


def render_embed_page(public_id, origin, headers):
    assistant = public_assistant(public_id)
    if not assistant:
        return 404, [("Content-Type", "text/html; charset=utf-8"), ("Content-Length", "0")], b""
    try:
        allowed = json.loads(assistant.get("allowed_origins") or "[]")
        parsed = urlsplit(origin)
        referrer = urlsplit(headers.get("Referer", ""))
    except (ValueError, TypeError):
        allowed, parsed, referrer = [], None, None
    referrer_origin = (referrer.scheme + "://" + referrer.netloc).rstrip("/") if referrer else ""
    requested_origin = (parsed.scheme + "://" + parsed.netloc).rstrip("/") if parsed else ""
    if (origin not in allowed or not requested_origin or referrer_origin != requested_origin
            or parsed.scheme not in ("https", "http")):
        return 403, [("Content-Type", "text/html; charset=utf-8"), ("Content-Length", "0"), ("Cache-Control", "no-store")], b""
    token = embed_signature(public_id, origin)
    if not token:
        return 503, [("Content-Type", "text/html; charset=utf-8"), ("Content-Length", "0"), ("Cache-Control", "no-store")], b""
    html = """<!doctype html><html lang="hi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Mitra Assistant</title><style>
*{box-sizing:border-box}body{height:100dvh;margin:0;background:#fbf9fd;color:#302d38;font:14px system-ui,sans-serif}.box{height:100dvh;display:flex;flex-direction:column}.head{display:flex;align-items:center;gap:9px;padding:13px 15px;border-bottom:1px solid #efebf2;background:linear-gradient(105deg,#fff4fa,#f3f5ff);font-weight:700}.avatar{width:29px;height:29px;display:grid;place-items:center;border-radius:10px;background:linear-gradient(140deg,#f7cae6,#cfdcff);color:#79588f}.messages{flex:1;overflow:auto;padding:13px}.bubble{width:fit-content;max-width:88%;margin:7px 0;padding:10px 12px;border-radius:14px;background:#f1eef8;white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px;line-height:1.5}.me{margin-left:auto;background:#f9e8f3}.form{display:flex;gap:8px;padding:11px;border-top:1px solid #efebf2;background:#fff}.form input{min-width:0;flex:1;padding:11px 12px;border:1px solid #e7e1eb;border-radius:13px;font:inherit}.form button{border:0;border-radius:12px;padding:0 15px;background:#dc59ac;color:white;font-weight:700}.status{padding:0 13px 8px;color:#9b95a2;font-size:10px}
</style></head><body><div class="box"><div class="head"><span class="avatar" id="avatar"></span><span id="title">Assistant</span></div><div class="messages" id="messages"></div><form class="form" id="form"><input id="input" placeholder="Message likhein..." maxlength="4000" required><button>Bhejein</button></form><div class="status" id="status">AI assistant ready hai.</div></div><script>
const ID=__ID__,TOKEN=__TOKEN__,API=location.origin+'/api/embed/'+ID,box=document.querySelector('#messages'),input=document.querySelector('#input'),statusNode=document.querySelector('#status');let conversation=null;
function bubble(text,me){const item=document.createElement('div');item.className='bubble'+(me?' me':'');item.textContent=text;box.append(item);box.scrollTop=box.scrollHeight;return item}
fetch(API,{headers:{'X-Mitra-Embed-Token':TOKEN}}).then(r=>r.json()).then(data=>{document.querySelector('#title').textContent=data.assistant.name;document.querySelector('#avatar').textContent=data.assistant.avatar||'✦';bubble(data.assistant.welcome_message,false)}).catch(()=>statusNode.textContent='Assistant load nahi hua.');
document.querySelector('#form').addEventListener('submit',async event=>{event.preventDefault();const message=input.value.trim();if(!message)return;input.value='';bubble(message,true);const pending=bubble('Jawab aa raha hai…',false);statusNode.textContent='';try{const response=await fetch(API+'/chat',{method:'POST',headers:{'Content-Type':'application/json','X-Mitra-Embed-Token':TOKEN},body:JSON.stringify({message,conversation_id:conversation})});const data=await response.json();if(!response.ok)throw new Error(data.error||'Jawab nahi aa paya.');conversation=data.conversation_id;pending.textContent=data.answer}catch(error){pending.textContent=error.message}});
</script></body></html>"""
    html = html.replace("__ID__", json.dumps(public_id)).replace("__TOKEN__", json.dumps(token))
    encoded = html.encode("utf-8")
    csp = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src data:; frame-ancestors " + " ".join(allowed)
    return 200, [
        ("Content-Type", "text/html; charset=utf-8"),
        ("Content-Length", str(len(encoded))),
        ("Content-Security-Policy", csp),
        ("Cache-Control", "no-store"),
        ("Referrer-Policy", "no-referrer"),
    ], encoded

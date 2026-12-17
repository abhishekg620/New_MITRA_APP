import json
import os
import threading
from http.client import HTTPConnection, HTTPException
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs
from wsgiref.simple_server import WSGIServer, WSGIRequestHandler as BaseWSGIRequestHandler
from socketserver import ThreadingMixIn


PROJECT_DIR = Path(__file__).resolve().parent
MAX_BODY_BYTES = 18 * 1024 * 1024
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/saas-ui.js": ("saas-ui.js", "text/javascript; charset=utf-8"),
    "/Style.css": ("Style.css", "text/css; charset=utf-8"),
    "/style.css": ("Style.css", "text/css; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json; charset=utf-8"),
    "/mitra.svg": ("mitra.svg", "image/svg+xml"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "/embed.js": ("embed.js", "text/javascript; charset=utf-8"),
    "/embed.css": ("embed.css", "text/css; charset=utf-8"),
}
BOOT_LOCK = threading.Lock()
BOOTED = False


def load_env_file():
    env_file = PROJECT_DIR / ".env"
    try:
        lines = env_file.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        key, separator, value = line.partition("=")
        if not separator or not key.strip() or key.lstrip().startswith("#"):
            continue
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


load_env_file()

from . import db, saas  # noqa: E402


def bootstrap():
    global BOOTED
    if BOOTED:
        return
    with BOOT_LOCK:
        if not BOOTED:
            db.migrate()
            BOOTED = True


def json_response(status, body, extra_headers=None):
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = [("Content-Type", "application/json; charset=utf-8"), ("Cache-Control", "no-store"), ("Content-Length", str(len(payload)))]
    headers.extend(extra_headers or [])
    return status, headers, payload


def plain_response(status, body, content_type="text/plain; charset=utf-8", extra_headers=None):
    payload = body if isinstance(body, bytes) else body.encode("utf-8")
    headers = [("Content-Type", content_type), ("Content-Length", str(len(payload)))]
    headers.extend(extra_headers or [])
    return status, headers, payload


def request_headers(environ):
    return {
        "Host": environ.get("HTTP_HOST", ""),
        "Origin": environ.get("HTTP_ORIGIN", ""),
        "Referer": environ.get("HTTP_REFERER", ""),
        "Cookie": environ.get("HTTP_COOKIE", ""),
        "Sec-Fetch-Site": environ.get("HTTP_SEC_FETCH_SITE", ""),
        "Content-Type": environ.get("CONTENT_TYPE", ""),
        "X-Forwarded-Proto": environ.get("HTTP_X_FORWARDED_PROTO", ""),
        "X-Razorpay-Signature": environ.get("HTTP_X_RAZORPAY_SIGNATURE", ""),
        "X-Razorpay-Event-Id": environ.get("HTTP_X_RAZORPAY_EVENT_ID", ""),
        "X-Mitra-Embed-Token": environ.get("HTTP_X_MITRA_EMBED_TOKEN", ""),
        "Remote-Addr": environ.get("REMOTE_ADDR", "unknown"),
    }


def read_body(environ, method):
    if method not in ("POST", "PUT", "PATCH", "DELETE"):
        return b"", 0
    try:
        length = int(environ.get("CONTENT_LENGTH") or "0")
    except (ValueError, TypeError):
        return b"", MAX_BODY_BYTES + 1
    if length < 0 or length > MAX_BODY_BYTES:
        return b"", MAX_BODY_BYTES + 1
    if length == 0:
        return b"", 0
    return environ["wsgi.input"].read(length), length


def dispatch(method, path, query_string, headers, raw_body):
    if method == "GET" and path == "/healthz":
        return json_response(200, {"status": "ok", "service": "mitra"})

    if method in ("GET", "HEAD") and (path.startswith("/embed/") or path in ASSETS):
        if path.startswith("/embed/"):
            public_id = path.rsplit("/", 1)[-1]
            query = parse_qs(query_string, keep_blank_values=True)
            origin = (query.get("origin") or [""])[0]
            return saas.render_embed_page(public_id, origin, headers)
        asset = ASSETS.get(path)
        if not asset:
            return plain_response(404, "Page nahi mili.")
        filename, content_type = asset
        try:
            payload = (PROJECT_DIR / filename).read_bytes()
        except OSError:
            return plain_response(500, "Project asset load nahi hui.")
        extra = [("Cache-Control", "no-cache")]
        if path == "/sw.js":
            extra.extend([("Service-Worker-Allowed", "/"), ("Cache-Control", "no-cache, no-store")])
        result = plain_response(200, payload, content_type, extra)
        if method == "HEAD":
            return result[0], result[1], b""
        return result

    if method == "OPTIONS" and path.startswith("/api/embed/"):
        result = saas.embed_routes(method, path, headers, raw_body, {})
        return result or json_response(404, {"error": "Route nahi mili."})

    if method == "POST" and path == "/api/webhooks/razorpay":
        return saas.webhook_route(method, path, headers, raw_body)

    if path.startswith("/api/auth/"):
        return saas.auth_routes(method, path, headers, raw_body) or json_response(404, {"error": "Route nahi mili."})

    if path == "/api/plans" and method == "GET":
        return json_response(200, {"plans": saas.list_plans()})

    if path.startswith("/api/embed/"):
        data = saas.parse_json(raw_body) or {}
        return saas.embed_routes(method, path, headers, raw_body, data) or json_response(404, {"error": "Route nahi mili."})

    if not path.startswith("/api/"):
        return json_response(404, {"error": "Route nahi mili."})

    if method in ("POST", "PUT", "PATCH", "DELETE") and not saas.safe_same_origin(headers):
        return json_response(403, {"error": "Cross-site request block kar di gayi."})

    user, auth_error = saas.require_user(headers)
    if auth_error:
        return auth_error
    data = saas.parse_json(raw_body) or {}

    if path in ("/api/chat", "/api/chat/stream") and method == "POST":
        if path.endswith("/stream"):
            return saas.chat_stream(user, data)
        return saas.chat_json(user, data)
    if path.startswith("/api/conversations"):
        return saas.conversation_routes(user, method, path, data) or json_response(404, {"error": "Chat route nahi mili."})
    if path.startswith("/api/assistants"):
        return saas.assistant_routes(user, method, path, data, headers) or json_response(404, {"error": "Assistant route nahi mili."})
    if path.startswith("/api/files"):
        return saas.file_routes(user, method, path, data) or json_response(404, {"error": "File route nahi mili."})
    if path.startswith("/api/billing"):
        result = saas.billing_routes(user, method, path, data)
        return result or saas.usage_routes(user, method, path, data) or json_response(404, {"error": "Billing route nahi mili."})
    if path == "/api/usage":
        return saas.usage_routes(user, method, path, data) or json_response(404, {"error": "Usage route nahi mili."})
    if path.startswith("/api/keys"):
        return saas.key_routes(user, method, path, data) or json_response(404, {"error": "API key route nahi mili."})
    if path.startswith("/api/admin/"):
        return saas.admin_routes(user, method, path, data) or json_response(404, {"error": "Admin route nahi mili."})
    if path == "/api/models" and method == "GET":
        return json_response(200, {"models": saas.model_list(user["id"])})
    return json_response(404, {"error": "Route nahi mili."})


SECURITY_HEADERS = [
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
    ("Permissions-Policy", "camera=(self), microphone=(self), geolocation=()"),
    ("Content-Security-Policy", "default-src 'self'; script-src 'self' 'wasm-unsafe-eval' https://cdn.jsdelivr.net https://checkout.razorpay.com; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self' https://api.openai.com https://cdn.jsdelivr.net https://storage.googleapis.com https://api.razorpay.com https://checkout.razorpay.com https://*.razorpay.com; frame-src https://api.razorpay.com https://checkout.razorpay.com https://*.razorpay.com; worker-src 'self' blob:; media-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self' https://api.razorpay.com"),
]


def application(environ, start_response):
    headers = request_headers(environ)
    try:
        bootstrap()
        method = environ.get("REQUEST_METHOD", "GET").upper()
        body, length = read_body(environ, method)
        if length > MAX_BODY_BYTES:
            result = json_response(413, {"error": "Request bahut bada hai."})
        else:
            result = dispatch(method, environ.get("PATH_INFO", "/"), environ.get("QUERY_STRING", ""), headers, body)
    except Exception:
        # Keep secrets and database internals out of client-facing errors.
        result = json_response(500, {"error": "Server mein temporary problem hui. Thodi der baad dobara try karein."})

    status, response_headers, payload = result
    if environ.get("PATH_INFO", "").startswith("/embed/"):
        response_headers.extend((name, value) for name, value in SECURITY_HEADERS if name not in ("X-Frame-Options", "Content-Security-Policy"))
    else:
        response_headers.extend(SECURITY_HEADERS)
    if headers.get("X-Forwarded-Proto", "").split(",", 1)[0].strip().lower() == "https":
        response_headers.append(("Strict-Transport-Security", "max-age=31536000; includeSubDomains"))
    start_response("{} {}".format(status, HTTPStatus(status).phrase), response_headers)
    return payload if not isinstance(payload, bytes) else [payload]


class ThreadedWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = False


class MitraRequestHandler(BaseWSGIRequestHandler):
    server_version = "Mitra"


def mitra_running_on(host, port):
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    probe = HTTPConnection(probe_host, port, timeout=0.12)
    try:
        probe.request("GET", "/healthz")
        health = probe.getresponse()
        payload = json.loads(health.read(2048)) if health.status == 200 else {}
        return isinstance(payload, dict) and payload.get("service") == "mitra"
    except (OSError, ValueError, HTTPException):
        return False
    finally:
        probe.close()


def main():
    bootstrap()
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "3002"))
    if not 1 <= port <= 65535:
        raise ValueError("PORT 1 aur 65535 ke beech hona chahiye.")
    candidates = range(port, min(65536, port + 21))
    for candidate in candidates:
        if mitra_running_on(host, candidate):
            print("Mitra pehle se http://localhost:{} par chal raha hai.".format(candidate), flush=True)
            return
    server = None
    selected_port = port
    for candidate in candidates:
        try:
            server = ThreadedWSGIServer((host, candidate), MitraRequestHandler)
            selected_port = candidate
            break
        except OSError as exc:
            if getattr(exc, "winerror", None) == 10048 or exc.errno in (48, 98, 10048):
                continue
            raise
    if server is None:
        raise SystemExit("Ports {}-{} occupied hain. Mitra band karke dobara start karein.".format(port, min(65535, port + 20)))
    if selected_port != port:
        print("Port {} busy tha; Mitra ab {} use karega.".format(port, selected_port), flush=True)
    server.set_app(application)
    print("Mitra browser mein kholne ke liye: http://localhost:{}".format(selected_port), flush=True)
    print("Server band karne ke liye Ctrl+C dabayein.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

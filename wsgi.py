"""Production entry point: gunicorn wsgi:app"""
import os

from teamos import create_app

app = create_app()

if os.environ.get("TRUST_PROXY") == "1":
    # Behind one trusted proxy (Render, Caddy): use the visitor's real address and https scheme, so login lockouts
    # and audit entries are per person instead of all showing the proxy's address.
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

if os.environ.get("REDIRECT_TO"):
    # The app has moved (e.g. to Cloudflare): old links in customers' messages open the new address. WhatsApp
    # webhooks, the health check and the job tick still work here, so nothing is lost while Meta is re-pointed.
    _target = os.environ["REDIRECT_TO"].rstrip("/")
    _inner = app.wsgi_app

    def _moved(environ, start_response):
        path = environ.get("PATH_INFO", "")
        if path.startswith(("/webhooks/", "/healthz", "/internal/")):
            return _inner(environ, start_response)
        qs = environ.get("QUERY_STRING")
        start_response("301 Moved Permanently", [("Location", _target + path + ("?" + qs if qs else "")),
                                                 ("Content-Type", "text/plain")])
        return [b"TeamOS has moved."]
    app.wsgi_app = _moved

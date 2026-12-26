"""Weekly heartbeat into Supabase keepalive table (free-tier idle prevention).

Called by Vercel Cron. Uses SUPABASE_URL / SUPABASE_ANON_KEY env vars set in
the Vercel dashboard; the anon key may only insert/select heartbeat rows (RLS).
"""
import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = os.environ.get("SUPABASE_URL", "").rstrip("/")
        key = os.environ.get("SUPABASE_ANON_KEY", "")
        if not url or not key:
            return self._json(503, {"ok": False, "error": "env not set"})
        req = urllib.request.Request(
            f"{url}/rest/v1/keepalive",
            data=json.dumps({"source": "vercel-cron"}).encode(),
            headers={
                "apikey": key,
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "Prefer": "return=minimal",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                self._json(200, {"ok": True, "status": resp.status})
        except Exception as exc:
            self._json(502, {"ok": False, "error": type(exc).__name__})

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

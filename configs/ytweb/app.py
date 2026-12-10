#!/usr/bin/env python3
# Link-drop page for ytd + list of finished files to save. Stdlib only. Runs as ytdl.
import base64, hmac, html, os, shutil, signal, subprocess, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

signal.signal(signal.SIGCHLD, signal.SIG_IGN)
BASE = os.path.realpath("/media/videos")
EXTS = (".mp4", ".mkv", ".webm", ".m4a", ".mp3")
TOKEN = "Basic " + base64.b64encode(f"{os.environ['YTWEB_USER']}:{os.environ['YTWEB_PASS']}".encode()).decode()
PAGE = """<!doctype html><meta name=viewport content="width=device-width"><title>Send to server</title>
<body style="font-family:sans-serif;max-width:36em;margin:2em auto;padding:0 1em">
<h2>Send a video to the server</h2><form method=post>
<input name=url type=url required placeholder="Paste link" style="width:100%;padding:.6em">
<p><button style="padding:.6em 1.2em">Download</button></p></form><p>{msg}</p>
<h3>Ready to save</h3><ul>{files}</ul><p><a href="/">Refresh</a></p>"""

def recent(n=20):
    found = []
    for root, _, names in os.walk(BASE):
        for name in names:
            if name.endswith(EXTS):
                p = os.path.join(root, name)
                found.append((os.path.getmtime(p), os.path.relpath(p, BASE)))
    return [rel for _, rel in sorted(found, reverse=True)[:n]]

def safe(rel):
    # realpath resolves ../ and symlinks; the result must stay inside BASE
    p = os.path.realpath(os.path.join(BASE, rel))
    return p if p.startswith(BASE + os.sep) and os.path.isfile(p) else None

class H(BaseHTTPRequestHandler):
    def ok(self):
        if hmac.compare_digest(self.headers.get("Authorization", ""), TOKEN): return True
        self.send_response(401); self.send_header("WWW-Authenticate", 'Basic realm="ytweb"'); self.end_headers()
        return False
    def page(self, msg=""):
        items = "".join(f'<li><a href="/f/{urllib.parse.quote(r)}">Save</a> {html.escape(r)}</li>' for r in recent())
        body = PAGE.format(msg=html.escape(msg), files=items or "<li>Nothing yet</li>").encode()
        self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if not self.ok(): return
        if not self.path.startswith("/f/"): return self.page()
        p = safe(urllib.parse.unquote(self.path[3:]))
        if not p: self.send_error(404); return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(os.path.getsize(p)))
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(os.path.basename(p)))
        self.end_headers()
        with open(p, "rb") as f: shutil.copyfileobj(f, self.wfile)
    def do_POST(self):
        if not self.ok(): return
        try:
            n = max(0, min(int(self.headers.get("Content-Length", 0)), 4096))
        except ValueError:
            self.send_error(400); return
        url = urllib.parse.parse_qs(self.rfile.read(n).decode()).get("url", [""])[0].strip()
        p = urllib.parse.urlparse(url)
        if p.scheme not in ("http", "https") or not p.netloc or len(url) > 2000:
            return self.page("That doesn't look like a valid link.")
        # argument list, no shell: the link can't inject commands
        subprocess.Popen(["/usr/local/bin/ytd", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.page("Started! Refresh in a minute or two; it will appear under Ready to save.")

ThreadingHTTPServer(("0.0.0.0", 8090), H).serve_forever()

#!/usr/bin/env python3
"""
Painel do Queima de Arquivo X: uma página local (só no seu computador) para editar o
config.json, rodar/parar o programa e acompanhar o log.

Uso:  python painel.py      (ou dê dois cliques em abrir-painel.bat)
"""
import collections
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import x_cleaner as xc

HERE = Path(__file__).resolve().parent
PORT = 8765


def tr(pt, en):
    """Pick the panel's language for text the server writes."""
    return en if read_config().get("lang") == "en" else pt


class Runner:
    """Runs x_cleaner.py as a child process and keeps its output."""

    def __init__(self):
        self.proc = None
        self.action = ""
        self.cmd = ""
        self.lines = collections.deque(maxlen=600)
        self.seq = 0
        self.started = 0.0
        self.lock = threading.Lock()

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def _add(self, line):
        with self.lock:
            self.seq += 1
            self.lines.append((self.seq, line))

    def start(self, args, label):
        if self.running():
            return False
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(HERE / "x_cleaner.py"), *args],
            cwd=str(HERE), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, creationflags=flags,
        )
        self.action = label
        self.cmd = args[0]
        self.started = time.time()
        self._add(f"── {label} ──")
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        return True

    def _read(self, proc):
        for raw in proc.stdout:
            self._add(raw.decode("utf-8", errors="replace").rstrip())
        code = proc.wait()
        self._add(tr(f"── terminou (código {code}) ──", f"── finished (code {code}) ──"))

    def send_enter(self):
        if self.running():
            try:
                self.proc.stdin.write(b"\n")
                self.proc.stdin.flush()
            except OSError:
                pass

    def stop(self):
        if not self.running():
            return
        # Progress is saved after every item, so stopping hard is safe.
        # /T also closes the Chrome window the program opened.
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)],
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            self.proc.terminate()
        self._add(tr("── parado por você (o progresso fica salvo) ──", "── stopped by you (progress is saved) ──"))

    def since(self, after):
        with self.lock:
            return [{"n": n, "t": t} for n, t in self.lines if n > after]


RUNNER = Runner()

UNFOLLOW = {
    "unfollow_ghosts": ("ghosts", "Deixar de seguir contas fantasmas", "Unfollow ghost accounts"),
    "unfollow": ("all", "Deixar de seguir todos", "Unfollow everyone"),
    "unfollow_unverified": ("unverified", "Deixar de seguir quem não é verificado", "Unfollow non-verified accounts"),
    "unfollow_nonfollowers": ("nonfollowers", "Deixar de seguir quem não te segue", "Unfollow who doesn't follow you back"),
}

# Errors from x_cleaner.import_archive are written in Portuguese.
ARCHIVE_ERRORS_EN = {
    "Não achei data/tweets.js nesse arquivo. É o .zip do arquivo de dados do X?":
        "Couldn't find data/tweets.js in that file. Is it the .zip of your X data archive?",
}


def read_config():
    cfg = dict(xc.DEFAULT_CONFIG)
    if xc.CONFIG_FILE.exists():
        cfg.update(json.loads(xc.CONFIG_FILE.read_text(encoding="utf-8-sig")))
    return cfg


def write_config(new):
    cfg = read_config()
    for k, v in new.items():
        if k in xc.DEFAULT_CONFIG:
            cfg[k] = v
    xc.CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return cfg


def archive_summary():
    data = xc.load_archive()
    if not data:
        return {"loaded": False}
    try:
        state = json.loads(xc.STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        state = {}
    _, counts = xc.archive_plan(read_config(), state, data["items"])
    return {"loaded": True, "file": data.get("file", ""), "imported": data.get("imported", ""),
            "handle": data.get("handle", ""), **counts}


def receive_archive(handler):
    """Stream the uploaded archive to disk (it can be gigabytes), then read only the tweets out of it."""
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return 400, {"error": "Arquivo vazio."}
    tmp = xc.UPLOAD_TMP
    try:
        with open(tmp, "wb") as f:
            left = length
            while left:
                chunk = handler.rfile.read(min(1 << 20, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        data, kinds = xc.import_archive(tmp)
        name = urllib.parse.unquote(handler.headers.get("X-Filename") or "arquivo")
        data["file"] = name
        xc.ARCHIVE_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        RUNNER._add(tr(f"── Arquivo do X carregado: {len(data['items'])} itens "
                       f"({kinds.get('post', 0)} posts, {kinds.get('reply', 0)} respostas, {kinds.get('repost', 0)} reposts) ──",
                       f"── X archive loaded: {len(data['items'])} items "
                       f"({kinds.get('post', 0)} posts, {kinds.get('reply', 0)} replies, {kinds.get('repost', 0)} reposts) ──"))
        return 200, archive_summary()
    except (ValueError, KeyError, json.JSONDecodeError) as e:
        msg = str(e) if isinstance(e, ValueError) else "Não consegui ler esse arquivo."
        return 400, {"error": tr(msg, ARCHIVE_ERRORS_EN.get(msg, "Couldn't read that file."))}
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def stats():
    """Today's numbers and all-time numbers, for the account in config.json only."""
    handle = (read_config().get("handle") or "").lower()
    kinds = ("post", "reply", "repost", "like", "bookmark", "follow")
    out = {"handle": handle, "today": dict.fromkeys(kinds, 0), "all": dict.fromkeys(kinds, 0)}
    try:
        data = json.loads(xc.STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    import datetime as dt
    today = dt.date.today().isoformat()
    for v in data.get("done", {}).values():
        k = v.get("kind")
        if (v.get("handle") or "") != handle or k not in out["all"]:
            continue
        out["all"][k] += 1
        if v.get("at", "").startswith(today):
            out["today"][k] += 1
    out["today"]["total"] = sum(out["today"].values())
    out["all"]["total"] = sum(out["all"].values())
    return out


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def account():
    """The account in config.json plus every account with a saved login (logged_in None = never checked)."""
    handle = read_config().get("handle") or ""
    accs = xc.load_accounts()
    cur = accs.get(handle.lower(), {})
    return {"handle": handle, "logged_in": cur.get("logged_in"), "avatar": cur.get("avatar", ""),
            "accounts": [{"handle": a["handle"], "avatar": a.get("avatar", ""), "logged_in": a.get("logged_in")}
                         for a in sorted(accs.values(), key=lambda a: a["handle"].lower())]}


def progress():
    """Where the current run stands (None when nothing runs or the run hasn't reported yet)."""
    data = read_json(xc.RUN_STATUS_FILE, None)
    if not RUNNER.running() or not data or data.get("started", 0) < RUNNER.started - 5:
        return {"active": False}
    cfg = read_config()
    return {"active": True, "now": time.time(), **data,
            "pace": [cfg["min_delay_seconds"], cfg["max_delay_seconds"]],
            "break_every": cfg["long_break_every"], "break_minutes": cfg["long_break_minutes"],
            "daily_cap": cfg["daily_cap"], "today": stats()["today"]["total"]}


def word_count(words):
    """How many tweets in the loaded X archive contain each word (any filter aside)."""
    data = xc.load_archive()
    if not data:
        return {"loaded": False}
    folded = [(w, xc.fold(w)) for w in words if w.strip()]
    per = {w: 0 for w, _ in folded}
    any_kind, total = {}, 0
    for it in data["items"]:
        low = xc.fold(it["text"])
        hit = False
        for w, f in folded:
            if f in low:
                per[w] += 1
                hit = True
        if hit:
            total += 1
            any_kind[it["kind"]] = any_kind.get(it["kind"], 0) + 1
    return {"loaded": True, "total": total, "kinds": any_kind, "per": per}


def followers():
    data = read_json(xc.FOLLOWERS_FILE, None)
    handle = (read_config().get("handle") or "").lower()
    if not data or (data.get("handle") or "").lower() != handle:
        return {"loaded": False}
    return {"loaded": True, "at": data.get("at"), "count": data.get("count", 0),
            "last": (data.get("history") or [None])[0]}


def nonfollowers():
    data = read_json(xc.NONFOLLOWERS_FILE, None)
    handle = (read_config().get("handle") or "").lower()
    if not data or (data.get("handle") or "").lower() != handle:
        return {"loaded": False}
    return {"loaded": True, **data}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "host"})
        if self.path == "/":
            lang = read_config().get("lang")
            if lang not in ("pt", "en"):  # first run: follow the browser
                lang = "pt" if (self.headers.get("Accept-Language") or "pt").lower().startswith("pt") else "en"
            page = PAGE.replace('<html lang="pt-BR">', f'<html lang="pt-BR" data-lang="{lang}">', 1)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if self.path == "/api/config":
            return self._send(200, read_config())
        if self.path == "/api/stats":
            return self._send(200, stats())
        if self.path == "/api/archive":
            return self._send(200, archive_summary())
        if self.path == "/api/account":
            return self._send(200, account())
        if self.path == "/api/nonfollowers":
            return self._send(200, nonfollowers())
        if self.path == "/api/followers":
            return self._send(200, followers())
        if self.path == "/api/progress":
            return self._send(200, progress())
        if self.path.startswith("/api/status"):
            after = 0
            if "after=" in self.path:
                try:
                    after = int(self.path.split("after=")[1])
                except ValueError:
                    pass
            return self._send(200, {"running": RUNNER.running(), "action": RUNNER.action, "cmd": RUNNER.cmd,
                                    "lines": RUNNER.since(after)})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        # The custom header blocks other websites from posting here (it forces a CORS preflight we never allow).
        if not self._host_ok() or self.headers.get("X-Painel") != "1":
            return self._send(403, {"error": "forbidden"})
        if self.path == "/api/archive":
            return self._send(*receive_archive(self))
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except json.JSONDecodeError:
            return self._send(400, {"error": "json"})
        if self.path == "/api/config":
            return self._send(200, write_config(body))
        if self.path == "/api/count":
            return self._send(200, word_count([str(w) for w in body.get("words", [])][:50]))
        if self.path == "/api/start":
            what = body.get("what")
            limit = int(body.get("limit") or 0)
            extra = ["--limit", str(limit)] if limit > 0 else []
            if what == "dry":
                ok = RUNNER.start(["run", "--dry-run", *extra], tr("Simulação (nada é apagado)", "Dry run (nothing is deleted)"))
            elif what == "run":
                ok = RUNNER.start(["run", *extra], tr("Limpeza para valer", "Cleanup for real"))
            elif what in UNFOLLOW:
                who, pt, en = UNFOLLOW[what]
                dry = ["--dry-run"] if body.get("dry") else []
                ok = RUNNER.start(["unfollow", "--who", who, *dry, *extra],
                                  tr(pt, en) + (tr(" (simulação)", " (dry run)") if dry else ""))
            elif what == "nonfollowers":
                ok = RUNNER.start(["nonfollowers"], tr("Vendo quem não te segue", "Checking who doesn't follow you back"))
            elif what == "followers":
                ok = RUNNER.start(["followers"], tr("Vendo quem deixou de te seguir", "Checking who unfollowed you"))
            elif what == "login_new":
                ok = RUNNER.start(["login", "--new"], tr("Login no X", "X login"))
            elif what == "login":
                ok = RUNNER.start(["login"], tr("Login no X", "X login"))
            elif what == "logout":
                ok = RUNNER.start(["logout"], tr("Saindo do X", "Logging out of X"))
            else:
                return self._send(400, {"error": "what"})
            return self._send(200 if ok else 409, {"ok": ok})
        if self.path == "/api/stop":
            RUNNER.stop()
            return self._send(200, {"ok": True})
        if self.path == "/api/enter":
            RUNNER.send_enter()
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})


def free_port(preferred):
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    # Old progress entries have no account on them yet; this tags them once (from the log).
    if xc.STATE_FILE.exists() and not RUNNER.running():
        try:
            xc.State(xc.STATE_FILE)
        except Exception as e:  # never keep the panel from opening
            print(f"Aviso: não consegui separar o progresso por conta ({e})")
    port = free_port(PORT)
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"Painel aberto em {url}")
    print("Deixe esta janela aberta enquanto usa o painel. Feche-a para encerrar.")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        RUNNER.stop()


PAGE = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Queima de Arquivo X</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg viewBox=%220 0 100 100%22 xmlns=%22http://www.w3.org/2000/svg%22 width=%22100%25%22 height=%22100%25%22%3E%3Cdefs%3E%3ClinearGradient id=%22fbg%22 x1=%220%22 y1=%220%22 x2=%220%22 y2=%221%22%3E%3Cstop offset=%220%22 stop-color=%22%2322252E%22/%3E%3Cstop offset=%221%22 stop-color=%22%230E1014%22/%3E%3C/linearGradient%3E%3CradialGradient id=%22fgl%22%3E%3Cstop offset=%220%22 stop-color=%22%23FF6A3D%22 stop-opacity=%22.75%22/%3E%3Cstop offset=%221%22 stop-color=%22%23FF6A3D%22 stop-opacity=%220%22/%3E%3C/radialGradient%3E%3ClinearGradient id=%22ffi%22 x1=%220%22 y1=%221%22 x2=%22.6%22 y2=%220%22%3E%3Cstop offset=%220%22 stop-color=%22%23FFC857%22/%3E%3Cstop offset=%22.5%22 stop-color=%22%23FF6A3D%22/%3E%3Cstop offset=%221%22 stop-color=%22%23C2185B%22/%3E%3C/linearGradient%3E%3ClinearGradient id=%22fcx%22 x1=%220%22 y1=%220%22 x2=%220%22 y2=%221%22%3E%3Cstop offset=%220%22 stop-color=%22%2314161C%22/%3E%3Cstop offset=%22.35%22 stop-color=%22%233A1712%22/%3E%3Cstop offset=%22.65%22 stop-color=%22%23FF6A3D%22/%3E%3Cstop offset=%221%22 stop-color=%22%23FFD36E%22/%3E%3C/linearGradient%3E%3ClinearGradient id=%22fgs%22 x1=%220%22 y1=%220%22 x2=%220%22 y2=%221%22%3E%3Cstop offset=%220%22 stop-color=%22%23fff%22 stop-opacity=%22.22%22/%3E%3Cstop offset=%22.5%22 stop-color=%22%23fff%22 stop-opacity=%220%22/%3E%3C/linearGradient%3E%3C/defs%3E%3Crect width=%22100%22 height=%22100%22 rx=%2223%22 fill=%22url%28%23fbg%29%22/%3E%3Ccircle cx=%2250%22 cy=%2252%22 r=%2236%22 fill=%22url%28%23fgl%29%22 opacity=%22.8%22/%3E%3Cg transform=%22translate%2850 50%29 scale%281.08%29 translate%28-50 -44%29%22%3E%3Cpath d=%22M50 10C56 22 71 30 71 49 71 62 61 72 50 72S29 62 29 50C29 40 35 33 40 27 41 35 44 39 48.5 39.5 47 30 45 20 50 10Z%22 fill=%22url%28%23ffi%29%22/%3E%3Cg transform=%22translate%2850 55%29 scale%28.95%29 translate%28-12 -12%29%22%3E%3Cpath d=%22M18.901 1.153h3.68l-8.04 9.19L24 22.846h-7.406l-5.8-7.584-6.638 7.584H.474l8.6-9.83L0 1.154h7.594l5.243 6.932ZM17.61 20.644h2.039L6.486 3.24H4.298Z%22 fill=%22url%28%23fcx%29%22/%3E%3C/g%3E%3C/g%3E%3Crect width=%22100%22 height=%22100%22 rx=%2223%22 fill=%22url%28%23fgs%29%22/%3E%3Crect x=%22.5%22 y=%22.5%22 width=%2299%22 height=%2299%22 rx=%2222.5%22 fill=%22none%22 stroke=%22%23fff%22 stroke-opacity=%22.14%22/%3E%3C/svg%3E">
<style>
  :root {
    --bg: #09090d;
    --surface: #131319;
    --surface-2: #1b1b23;
    --field: #0d0d12;
    --hairline: rgba(255,255,255,.07);
    --hairline-2: rgba(255,255,255,.12);
    --text: #f4f4f6;
    --muted: #9396a3;
    --faint: #5f6270;
    --amber: #ffb347;
    --ember: #ff5e3a;
    --rose: #e8175d;
    --fire: linear-gradient(135deg, #ff9a3d 0%, #ff5340 52%, #e8175d 100%);
    --fire-soft: linear-gradient(135deg, rgba(255,154,61,.18), rgba(232,23,93,.18));
    --ember-text: #ff9a6b;
    --green: #32d583;
    --red: #ff4d4f;
    --r-xl: 22px; --r-lg: 16px; --r-md: 12px;
    --ease: cubic-bezier(.32,.72,0,1);
    --t-fast: 110ms; --t: 260ms;
  }
  * { box-sizing: border-box; }
  html { -webkit-font-smoothing: antialiased; }
  body {
    margin: 0; background: var(--bg); color: var(--text); min-height: 100vh;
    font: 0.875rem/1.5 "Segoe UI Variable Text", "Segoe UI", system-ui, -apple-system, sans-serif;
    background-image:
      radial-gradient(900px 420px at 8% -8%, rgba(255,94,58,.13), transparent 60%),
      radial-gradient(800px 380px at 100% -5%, rgba(232,23,93,.09), transparent 60%);
    background-attachment: fixed;
  }
  svg.i { width: 16px; height: 16px; flex: none; fill: none; stroke: currentColor; stroke-width: 1.8;
          stroke-linecap: round; stroke-linejoin: round; }

  /* ---------- header */
  header { position: sticky; top: 0; z-index: 10; display: flex; align-items: center; gap: .8rem;
           padding: .75rem 1.75rem; background: rgba(9,9,13,.6);
           backdrop-filter: blur(24px) saturate(180%); -webkit-backdrop-filter: blur(24px) saturate(180%);
           box-shadow: 0 1px 0 var(--hairline); }
  .appicon { width: 46px; height: 46px; flex: none; filter: drop-shadow(0 0 1px rgba(255,255,255,.25)) drop-shadow(0 6px 16px rgba(255,94,58,.45)); }
  header h1 { font-size: 1.12rem; font-weight: 650; letter-spacing: -.015em; margin: 0; }
  .acct { display: inline-flex; align-items: center; gap: .5rem; padding: .2rem .75rem .2rem .2rem; margin-left: .4rem; border-radius: 99px;
          background: rgba(255,255,255,.05); box-shadow: inset 0 0 0 1px var(--hairline); color: var(--muted); font-weight: 550; font-size: .82rem; }
  .acct .av { width: 26px; height: 26px; border-radius: 50%; background: var(--fire); color: #fff; display: grid; place-items: center;
              font-size: .72rem; font-weight: 700; text-transform: uppercase; object-fit: cover; flex: none;
              box-shadow: 0 0 0 1.5px rgba(255,94,58,.7); }
  .acctwrap { position: relative; display: inline-flex; align-items: center; gap: .2rem; margin-left: .4rem; }
  .acctwrap .acct { margin-left: 0; }
  .acctbtn { width: 28px; height: 28px; border: 0; border-radius: 50%; background: rgba(255,255,255,.05); color: var(--muted);
             display: grid; place-items: center; cursor: pointer; box-shadow: inset 0 0 0 1px var(--hairline);
             transition: background var(--t-fast) ease-out, color var(--t-fast) ease-out, transform var(--t-fast) var(--ease); }
  .acctbtn:hover { background: rgba(255,255,255,.1); color: var(--text); }
  .acctbtn:active { transform: scale(.92); }
  .acctbtn[aria-expanded="true"] svg { transform: rotate(180deg); }
  .acctbtn svg { transition: transform var(--t) var(--ease); }
  .acctbtn:disabled { opacity: .35; cursor: default; }
  .menu { position: absolute; top: calc(100% + 8px); left: 0; min-width: 260px; z-index: 30; padding: .4rem;
          background: rgba(30,30,38,.92); backdrop-filter: blur(30px) saturate(160%); -webkit-backdrop-filter: blur(30px) saturate(160%);
          border-radius: 16px; box-shadow: inset 0 0 0 1px var(--hairline-2), 0 20px 50px rgba(0,0,0,.6);
          animation: menuIn 240ms var(--ease); transform-origin: top left; }
  @keyframes menuIn { from { opacity: 0; transform: scale(.96) translateY(-4px); } }
  .menu .mi { width: 100%; display: flex; align-items: center; gap: .65rem; padding: .5rem .6rem; border: 0; border-radius: 10px;
              background: none; color: var(--text); font: inherit; text-align: left; cursor: pointer; }
  .menu .mi:hover, .menu .mi:focus-visible { background: rgba(255,255,255,.07); outline: none; }
  .menu .mi .av { width: 30px; height: 30px; border-radius: 50%; flex: none; object-fit: cover; background: var(--fire); color: #fff;
                  display: grid; place-items: center; font-size: .74rem; font-weight: 700; text-transform: uppercase; }
  .menu .mi span { flex: 1; min-width: 0; }
  .menu .mi b { display: block; font-weight: 600; }
  .menu .mi small { color: var(--muted); font-size: .75rem; }
  .menu .mi small.on { color: #6be3a2; }
  .menu .mi .ok { color: var(--ember-text); }
  .menu .mi .plus { flex: none; width: 30px; height: 30px; border-radius: 50%; display: grid; place-items: center; background: rgba(255,255,255,.06); color: var(--muted); }
  .menu .sep { height: 1px; background: var(--hairline); margin: .35rem .3rem; }
  a.acct { text-decoration: none; transition: background var(--t-fast) ease-out, color var(--t-fast) ease-out, transform var(--t-fast) var(--ease); }
  a.acct:hover { background: rgba(255,255,255,.09); color: var(--text); }
  a.acct:active { transform: scale(.97); }
  .acct.out { opacity: .55; }
  .acct.out .av { box-shadow: none; filter: grayscale(1); }
  .acct:empty { display: none; }
  .status { margin-left: auto; display: flex; align-items: center; gap: .5rem; padding: .38rem .85rem; border-radius: 99px;
            background: rgba(255,255,255,.05); color: var(--muted); font-size: .8rem; font-weight: 550;
            box-shadow: inset 0 0 0 1px var(--hairline); }
  .status i { width: 7px; height: 7px; border-radius: 50%; background: var(--faint); }
  .status.on { color: var(--text); background: var(--fire-soft); box-shadow: inset 0 0 0 1px rgba(255,94,58,.35); }
  .status.on i { background: var(--ember); animation: pulse 1.6s ease-in-out infinite; }
  @keyframes pulse { 0%,100% { box-shadow: 0 0 0 0 rgba(255,94,58,.55); } 50% { box-shadow: 0 0 0 6px rgba(255,94,58,0); } }

  .langsw { display: inline-flex; padding: 3px; border-radius: 99px; background: rgba(255,255,255,.05);
            box-shadow: inset 0 0 0 1px var(--hairline); }
  .langsw button { border: 0; background: none; color: var(--muted); font: inherit; font-size: .72rem; font-weight: 650;
                   letter-spacing: .04em; padding: .22rem .6rem; border-radius: 99px; cursor: pointer;
                   transition: background var(--t-fast) ease-out, color var(--t-fast) ease-out; }
  .langsw button:hover { color: var(--text); }
  .langsw button[aria-pressed="true"] { background: rgba(255,255,255,.12); color: var(--text); }

  html:lang(en) .nflist:empty::before { content: "Everyone you follow follows you back."; }
  html:lang(en) #lostlist:empty::before { content: "Nobody unfollowed you since last time."; }
  html:lang(en) #log:empty::before { content: "Nothing has run yet. Start with “Dry run”."; }

  main { display: grid; grid-template-columns: minmax(360px, 440px) 1fr; gap: 1.25rem;
         padding: 1.5rem 1.75rem 2rem; max-width: 1420px; margin: 0 auto; }
  @media (max-width: 920px) { main { grid-template-columns: 1fr; } }

  .card { background: linear-gradient(180deg, rgba(255,255,255,.025), transparent 40%), var(--surface);
          border-radius: var(--r-xl); padding: 1.15rem 1.25rem 1.25rem;
          box-shadow: inset 0 0 0 1px var(--hairline), inset 0 1px 0 rgba(255,255,255,.04), 0 18px 40px -24px rgba(0,0,0,.8); }
  .card + .card { margin-top: 1rem; }
  .card h2 { margin: 0 0 .9rem; font-size: .95rem; font-weight: 650; letter-spacing: -.01em; display: flex; align-items: center; gap: .5rem; }
  .card h2 .n { width: 22px; height: 22px; border-radius: 7px; display: grid; place-items: center; font-size: .72rem;
                background: rgba(255,255,255,.06); color: var(--muted); font-weight: 650; }
  .muted { color: var(--muted); }

  /* ---------- segmented control */
  .seg { position: relative; display: grid; grid-template-columns: 1fr 1fr; padding: 4px; border-radius: 14px;
         background: var(--field); box-shadow: inset 0 0 0 1px var(--hairline), inset 0 2px 6px rgba(0,0,0,.35); }
  .seg button { position: relative; z-index: 1; border: 0; background: none; color: var(--muted); font: inherit; font-weight: 600;
                font-size: .85rem; padding: .55rem .5rem; border-radius: 10px; cursor: pointer;
                display: inline-flex; align-items: center; justify-content: center; gap: .45rem;
                transition: color var(--t) var(--ease); }
  .seg button:hover { color: #c9cbd3; }
  .seg button[aria-pressed="true"] { color: var(--text); }
  .seg button[aria-pressed="true"] svg { color: var(--ember-text); }
  .seg .thumb { position: absolute; top: 4px; bottom: 4px; left: 4px; width: calc(50% - 4px); border-radius: 10px;
                background: linear-gradient(180deg, #2a2a35, #21212a);
                box-shadow: 0 2px 8px rgba(0,0,0,.45), inset 0 0 0 1px rgba(255,255,255,.09), inset 0 1px 0 rgba(255,255,255,.08);
                transition: transform 380ms var(--ease); }
  .seg[data-on="1"] .thumb { transform: translateX(100%); }
  .seg button:active { transform: scale(.97); }

  .reveal { display: grid; grid-template-rows: 0fr; opacity: 0;
            transition: grid-template-rows 360ms var(--ease), opacity 240ms var(--ease), margin 360ms var(--ease); }
  .reveal > div { overflow: hidden; }
  .reveal.open { grid-template-rows: 1fr; opacity: 1; margin-top: .9rem; }
  .hint { color: var(--muted); font-size: .78rem; margin-top: .55rem; }

  /* ---------- archive box */
  .arch { display: flex; gap: .8rem; align-items: center; padding: .8rem .85rem; background: var(--field);
          border-radius: var(--r-lg); box-shadow: inset 0 0 0 1px var(--hairline); }
  .arch .ic { width: 38px; height: 38px; border-radius: 11px; display: grid; place-items: center; flex: none;
              background: rgba(255,179,71,.12); color: var(--amber); }
  .arch.ok .ic { background: rgba(50,213,131,.12); color: var(--green); }
  .arch .ic svg { width: 19px; height: 19px; }
  .arch .t { flex: 1; min-width: 0; }
  .arch .t b { display: block; font-weight: 600; }
  .arch .t small { color: var(--muted); font-size: .78rem; }
  .steps { margin: .75rem 0 0; padding: 0; list-style: none; counter-reset: s; }
  .steps li { counter-increment: s; display: flex; gap: .6rem; color: var(--muted); font-size: .8rem; margin: .35rem 0; }
  .steps li::before { content: counter(s); width: 18px; height: 18px; flex: none; border-radius: 50%; display: grid; place-items: center;
                      background: rgba(255,255,255,.06); color: var(--text); font-size: .7rem; font-weight: 650; margin-top: 1px; }
  .steps b { color: var(--text); font-weight: 600; }
  .busy { pointer-events: none; opacity: .65; }

  /* ---------- keyword chips */
  .chips { display: flex; flex-wrap: wrap; gap: .4rem; align-items: center; padding: .45rem; min-height: 48px;
           background: var(--field); border-radius: var(--r-lg); cursor: text;
           box-shadow: inset 0 0 0 1px var(--hairline); transition: box-shadow var(--t-fast) ease-out; }
  .chips:focus-within { box-shadow: inset 0 0 0 1px rgba(255,94,58,.7), 0 0 0 4px rgba(255,94,58,.16); }
  .chip { display: inline-flex; align-items: center; gap: .35rem; padding: .3rem .35rem .3rem .75rem; border-radius: 99px;
          background: var(--fire-soft); color: #ffc2a6; font-weight: 650; font-size: .82rem;
          box-shadow: inset 0 0 0 1px rgba(255,94,58,.3); animation: chipIn 300ms var(--ease); }
  .chip button { border: 0; background: rgba(255,255,255,.1); color: inherit; width: 18px; height: 18px; border-radius: 50%;
                 display: grid; place-items: center; cursor: pointer; padding: 0; }
  .chip button svg { width: 10px; height: 10px; stroke-width: 2.4; }
  .chip button:hover { background: rgba(255,255,255,.22); }
  @keyframes chipIn { from { transform: scale(.8); opacity: 0; } to { transform: none; opacity: 1; } }
  .chips input { flex: 1; min-width: 120px; border: 0; outline: 0; background: none; color: var(--text); font: inherit; padding: .3rem .4rem; }
  .chips input::placeholder { color: var(--faint); }

  .kwcount { margin-top: .6rem; padding: .6rem .8rem; border-radius: var(--r-md); background: var(--fire-soft);
             box-shadow: inset 0 0 0 1px rgba(255,94,58,.25); font-size: .84rem; }
  .kwcount:empty { display: none; }
  .kwcount b { font-size: 1.05rem; color: #ffc2a6; font-variant-numeric: tabular-nums; }
  .kwcount small { display: block; color: var(--muted); font-size: .76rem; margin-top: .1rem; }
  .kwcount.dim { background: var(--field); box-shadow: inset 0 0 0 1px var(--hairline); color: var(--muted); }

  /* ---------- toggle rows */
  .rows { margin-top: 1rem; border-radius: var(--r-lg); background: var(--field); box-shadow: inset 0 0 0 1px var(--hairline); overflow: hidden; }
  .row { display: flex; align-items: center; gap: .85rem; padding: .72rem .9rem; cursor: pointer; transition: background var(--t-fast) ease-out; }
  .row:hover { background: rgba(255,255,255,.025); }
  .row + .row { box-shadow: 0 -1px 0 var(--hairline); }
  .row .ic { width: 32px; height: 32px; border-radius: 10px; display: grid; place-items: center; flex: none; }
  .row .ic svg { width: 16px; height: 16px; }
  .row .lbl { flex: 1; min-width: 0; }
  .row .lbl b { display: block; font-weight: 600; }
  .row .lbl small { color: var(--muted); font-size: .78rem; }
  .sw { position: relative; width: 50px; height: 30px; flex: none; }
  .sw input { position: absolute; opacity: 0; inset: 0; margin: 0; cursor: pointer; z-index: 1; }
  .sw span { position: absolute; inset: 0; border-radius: 99px; background: #2c2c36; pointer-events: none;
             box-shadow: inset 0 1px 3px rgba(0,0,0,.45); transition: background var(--t) var(--ease); }
  .sw span::before { content: ""; position: absolute; inset: 0; border-radius: inherit; background: var(--fire); opacity: 0;
                     transition: opacity var(--t) var(--ease); }
  .sw span::after { content: ""; position: absolute; top: 3px; left: 3px; width: 24px; height: 24px; border-radius: 99px;
                    background: linear-gradient(180deg, #fff, #ececf1); box-shadow: 0 2px 6px rgba(0,0,0,.4), 0 0 0 .5px rgba(0,0,0,.1);
                    transition: transform 380ms var(--ease), width 180ms var(--ease); }
  .sw input:checked + span::before { opacity: 1; }
  .sw input:checked + span::after { transform: translateX(20px); }
  .sw input:active + span::after { width: 29px; }
  .sw input:checked:active + span::after { transform: translateX(15px); }
  .sw input:focus-visible + span { box-shadow: 0 0 0 3px rgba(255,94,58,.45); }

  button.row { width: 100%; border: 0; background: none; color: inherit; font: inherit; text-align: left; }
  button.row:disabled { opacity: .4; cursor: default; }
  button.row:active:not(:disabled) { background: rgba(255,255,255,.05); }
  button.row .chev { color: var(--faint); transition: transform var(--t) var(--ease), color var(--t-fast); }
  button.row:hover:not(:disabled) .chev { color: var(--text); transform: translateX(2px); }
  .nfhead { display: flex; align-items: center; justify-content: space-between; gap: .6rem; margin-bottom: .55rem; }
  .nfhead b { display: block; font-weight: 650; }
  .nfhead small { color: var(--muted); font-size: .76rem; }
  .nfhead { flex-wrap: wrap; }
  .nfhead > span:first-child { flex: 1 1 100%; }
  .nftools { display: flex; align-items: center; justify-content: space-between; gap: .3rem; flex: 1 1 100%; }
  .vfilter { display: inline-flex; align-items: center; gap: .35rem; height: 30px; padding: 0 .7rem; border: 0; border-radius: 99px; white-space: nowrap;
             background: rgba(255,255,255,.05); color: var(--muted); font: inherit; font-size: .78rem; font-weight: 600; cursor: pointer;
             box-shadow: inset 0 0 0 1px var(--hairline); transition: background var(--t-fast) ease-out, color var(--t-fast) ease-out, transform var(--t-fast) var(--ease); }
  .vfilter[hidden] { display: none; }
  .vfilter:hover { color: var(--text); background: rgba(255,255,255,.09); }
  .vfilter:active { transform: scale(.96); }
  .vfilter:focus-visible { outline: none; box-shadow: 0 0 0 3px rgba(255,94,58,.45); }
  .vfilter[aria-pressed="true"] { color: #6cb4ff; background: rgba(10,132,255,.16); box-shadow: inset 0 0 0 1px rgba(10,132,255,.4); }
  .vfilter svg.i { width: 14px; height: 14px; }
  .nflist { max-height: 300px; overflow: auto; border-radius: var(--r-lg); background: var(--field); box-shadow: inset 0 0 0 1px var(--hairline); }
  .nf { display: flex; align-items: center; gap: .7rem; padding: .5rem .8rem; color: inherit; text-decoration: none; }
  .nf + .nf { box-shadow: 0 -1px 0 var(--hairline); }
  .nf:hover { background: rgba(255,255,255,.03); }
  .nf img, .nf .ph { width: 32px; height: 32px; border-radius: 50%; flex: none; background: #262630; object-fit: cover; }
  .nf span { min-width: 0; }
  .nf b { font-weight: 600; display: flex; align-items: center; gap: .3rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .nf b svg { width: 14px; height: 14px; color: #6cb4ff; }
  .nf small { color: var(--muted); font-size: .76rem; }
  .nflist:empty::before { content: "Todo mundo que você segue te segue de volta."; display: block; padding: .9rem; color: var(--muted); }
  #lostlist:empty::before { content: "Ninguém deixou de te seguir desde a última vez."; }
  #lostlist.first:empty { display: none; }
  .nflist .none { margin: 0; padding: .9rem; color: var(--muted); }
  #lostbox .nfhead { margin-top: .9rem; }
  input[type=date] { color-scheme: dark; }
  input[type=date]::-webkit-calendar-picker-indicator { opacity: .6; cursor: pointer; }

  /* ---------- fields */
  .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: .8rem .9rem; }
  .full { grid-column: 1 / -1; }
  label.f { display: block; font-size: .78rem; color: var(--muted); font-weight: 550; }
  label.f > input, label.f > select, label.f > textarea, .stepper {
    display: block; width: 100%; margin-top: .35rem; background: var(--field); color: var(--text);
    border: 0; border-radius: var(--r-md); padding: .6rem .75rem; font: inherit; font-size: .875rem;
    box-shadow: inset 0 0 0 1px var(--hairline); transition: box-shadow var(--t-fast) ease-out; }
  label.f > textarea { resize: vertical; min-height: 60px; }
  label.f > select { appearance: none; cursor: pointer; padding-right: 2rem;
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16' fill='none' stroke='%239396a3' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m4.5 6.5 3.5 3.5 3.5-3.5'/%3E%3C/svg%3E");
    background-repeat: no-repeat; background-position: right .6rem center; background-size: 16px; }
  label.f > input:focus, label.f > select:focus, label.f > textarea:focus, .stepper:focus-within {
    outline: none; box-shadow: inset 0 0 0 1px rgba(255,94,58,.7), 0 0 0 4px rgba(255,94,58,.16); }
  input[type=number] { -moz-appearance: textfield; }
  input::-webkit-outer-spin-button, input::-webkit-inner-spin-button { -webkit-appearance: none; margin: 0; }
  .stepper { display: flex; align-items: center; padding: 4px; gap: 2px; }
  .stepper input { flex: 1; min-width: 0; width: 100%; border: 0; outline: 0; background: none; color: var(--text);
                   font: inherit; font-weight: 600; text-align: center; font-variant-numeric: tabular-nums; padding: .3rem 0; }
  .stepper button { width: 30px; height: 30px; flex: none; border: 0; border-radius: 9px; background: rgba(255,255,255,.05);
                    color: var(--muted); display: grid; place-items: center; cursor: pointer;
                    transition: background var(--t-fast) ease-out, color var(--t-fast) ease-out, transform 60ms ease-out; }
  .stepper button:hover { background: rgba(255,255,255,.1); color: var(--text); }
  .stepper button:active { transform: scale(.9); }
  .stepper button svg { width: 14px; height: 14px; stroke-width: 2.2; }
  details { margin-top: 1rem; }
  details summary { cursor: pointer; list-style: none; color: var(--ember-text); font-weight: 600; font-size: .84rem;
                    display: inline-flex; align-items: center; gap: .35rem; user-select: none; }
  details summary::-webkit-details-marker { display: none; }
  details summary svg { transition: transform var(--t) var(--ease); }
  details[open] summary svg { transform: rotate(90deg); }
  details .grid2, details .rows { margin-top: .85rem; }

  /* ---------- buttons */
  .btn { --h: 42px; position: relative; display: inline-flex; align-items: center; justify-content: center; gap: .5rem;
         height: var(--h); padding: 0 1.1rem; border: 0; border-radius: 99px; cursor: pointer; white-space: nowrap;
         font: inherit; font-weight: 650; font-size: .87rem; letter-spacing: -.005em; color: var(--text);
         background: rgba(255,255,255,.06);
         box-shadow: inset 0 0 0 1px rgba(255,255,255,.1), inset 0 1px 0 rgba(255,255,255,.06);
         transition: transform var(--t-fast) var(--ease), background var(--t-fast) ease-out, box-shadow var(--t) var(--ease),
                     filter var(--t-fast) ease-out, opacity var(--t) var(--ease); }
  .btn:hover:not(:disabled) { background: rgba(255,255,255,.1); }
  .btn:active:not(:disabled) { transform: scale(.96); transition-duration: 50ms; }
  .btn:focus-visible { outline: none; box-shadow: 0 0 0 3px rgba(255,94,58,.45); }
  .btn.primary { color: #fff; background: var(--fire); padding: 0 1.35rem;
                 box-shadow: inset 0 1px 0 rgba(255,255,255,.35), inset 0 -1px 0 rgba(0,0,0,.15), 0 10px 26px -10px rgba(232,23,93,.75); }
  .btn.primary:hover:not(:disabled) { background: var(--fire); filter: brightness(1.08) saturate(1.05);
                 box-shadow: inset 0 1px 0 rgba(255,255,255,.4), inset 0 -1px 0 rgba(0,0,0,.15), 0 14px 32px -10px rgba(232,23,93,.9); }
  .btn.danger { color: #ff8a8c; background: rgba(255,77,79,.1); box-shadow: inset 0 0 0 1px rgba(255,77,79,.28); }
  .btn.danger:hover:not(:disabled) { background: rgba(255,77,79,.18); }
  .btn.danger:not(:disabled) .live { width: 8px; height: 8px; border-radius: 2px; background: currentColor; }
  .btn.quiet { background: none; box-shadow: none; color: var(--muted); }
  .btn.quiet:hover:not(:disabled) { background: rgba(255,255,255,.06); color: var(--text); }
  .btn.sm { --h: 34px; padding: 0 .9rem; font-size: .82rem; }
  .btn.lg { --h: 52px; padding: 0 1.4rem; font-size: .95rem; }
  .btn.lg.primary { padding: 0 2rem; font-size: 1rem; }
  .btn.lg svg.i { width: 18px; height: 18px; }
  .btn[hidden] { display: none; }
  .btn:disabled { opacity: .35; cursor: default; filter: saturate(.4); }
  .btn.primary:disabled { box-shadow: none; }
  .actions { display: flex; flex-wrap: wrap; gap: .6rem; align-items: center; }

  /* ---------- right column */
  .right { display: flex; flex-direction: column; min-width: 0; gap: 1rem; }
  .right .card + .card { margin-top: 0; }
  .stats { display: grid; grid-template-columns: 1.15fr repeat(3, 1fr); gap: .7rem; }
  .stats .hero { grid-row: span 2; display: flex; flex-direction: column; justify-content: center; }
  .stats .stat.hero b { font-size: 2.6rem; }
  @media (max-width: 640px) { .stats { grid-template-columns: repeat(2, 1fr); } .stats .hero { grid-row: auto; grid-column: span 2; } }
  .stat { position: relative; background: var(--field); border-radius: var(--r-lg); padding: .8rem .95rem; overflow: hidden;
          box-shadow: inset 0 0 0 1px var(--hairline); }
  .stat small { display: block; color: var(--faint); font-size: .72rem; margin-top: .1rem; font-variant-numeric: tabular-nums; }
  .stat .k { display: flex; align-items: center; gap: .4rem; color: var(--muted); font-size: .76rem; font-weight: 550; }
  .stat .k i { width: 7px; height: 7px; border-radius: 50%; }
  .stat b { display: block; margin-top: .25rem; font-size: 1.6rem; font-weight: 650; letter-spacing: -.03em; line-height: 1.1;
            font-variant-numeric: tabular-nums; }
  .stat.hero { background: var(--fire-soft), var(--field); box-shadow: inset 0 0 0 1px rgba(255,94,58,.28); }
  .stat.hero b { background: var(--fire); -webkit-background-clip: text; background-clip: text; color: transparent; font-size: 1.9rem; }
  .stat.hero::after { content: ""; position: absolute; right: -30px; top: -30px; width: 110px; height: 110px; border-radius: 50%;
                      background: radial-gradient(circle, rgba(255,94,58,.28), transparent 70%); }

  .burnbar { position: fixed; left: 0; right: 0; bottom: 0; z-index: 9; padding: .9rem 1.75rem 1rem;
             background: rgba(14,14,19,.72); backdrop-filter: blur(26px) saturate(180%); -webkit-backdrop-filter: blur(26px) saturate(180%);
             box-shadow: 0 -1px 0 var(--hairline), 0 -20px 40px -20px rgba(0,0,0,.7); }
  .burnbar::before { content: ""; position: absolute; left: 0; right: 0; top: -1px; height: 1px;
                     background: linear-gradient(90deg, transparent, rgba(255,94,58,.6), rgba(232,23,93,.6), transparent); }
  .burnbar .in { max-width: 1420px; margin: 0 auto; display: flex; align-items: center; gap: .8rem; flex-wrap: wrap; }
  .summary { flex: 1 1 360px; min-width: 0; display: flex; gap: .85rem; align-items: center; }
  .summary .dot { width: 42px; height: 42px; border-radius: 13px; flex: none; display: grid; place-items: center;
                  background: var(--fire); color: #fff; box-shadow: 0 8px 20px -8px rgba(232,23,93,.8); }
  .summary .dot svg { width: 20px; height: 20px; }
  .summary p { margin: 0; line-height: 1.45; font-size: .98rem; font-weight: 500; letter-spacing: -.005em; }
  .summary p em { font-style: normal; color: #ffc2a6; font-weight: 650; }
  .summary[hidden], .prog[hidden] { display: none; }
  .prog { flex: 1 1 360px; min-width: 0; }
  .progtxt { display: flex; justify-content: space-between; gap: 1rem; align-items: baseline; font-size: .95rem; font-weight: 550; margin-bottom: .5rem; }
  .progtxt b { font-variant-numeric: tabular-nums; }
  .progtxt .eta { color: var(--muted); font-size: .84rem; font-weight: 500; text-align: right; }
  .bar { position: relative; height: 8px; border-radius: 99px; background: rgba(255,255,255,.07); overflow: hidden; }
  .bar i { position: absolute; left: 0; top: 0; bottom: 0; width: 0; border-radius: inherit; background: var(--fire);
           box-shadow: 0 0 12px rgba(255,94,58,.6); transition: width 600ms var(--ease); }
  .bar.indet i { width: 35% !important; animation: indet 1.6s var(--ease) infinite; }
  @keyframes indet { from { left: -35%; } to { left: 100%; } }
  .summary.empty .dot { background: rgba(255,179,71,.14); color: var(--amber); box-shadow: none; }
  .summary.empty p { color: #ffd59a; }
  .limit { display: inline-flex; align-items: center; gap: .5rem; color: var(--muted); font-size: .8rem; }
  .limit .stepper { width: 120px; margin: 0; }
  main { padding-bottom: 7.5rem; }
  #loginbar { grid-column: 1 / -1; }

  #loginbar { display: grid; grid-template-rows: 0fr; opacity: 0;
              transition: grid-template-rows 360ms var(--ease), opacity 240ms var(--ease), margin 360ms var(--ease); }
  #loginbar > div { overflow: hidden; }
  #loginbar.show { grid-template-rows: 1fr; opacity: 1; }
  #loginbar:not(.show) { margin-bottom: -1.25rem; }
  #loginbar .in { display: flex; align-items: center; justify-content: space-between; gap: .9rem; padding: .8rem .95rem;
                  border-radius: var(--r-lg); background: var(--fire-soft); box-shadow: inset 0 0 0 1px rgba(255,94,58,.3); }

  .logcard { display: flex; flex-direction: column; flex: 1; min-height: 380px; }
  .logcard h2 { justify-content: space-between; }
  #log { flex: 1; overflow: auto; background: #07070a; border-radius: var(--r-lg); padding: .75rem .9rem;
         font: .78rem/1.65 "Cascadia Mono", Consolas, ui-monospace, monospace; white-space: pre-wrap; word-break: break-word;
         max-height: calc(100vh - 380px); box-shadow: inset 0 0 0 1px var(--hairline);
         -webkit-mask-image: linear-gradient(to bottom, transparent 0, #000 14px); mask-image: linear-gradient(to bottom, transparent 0, #000 14px); }
  #log .rm { color: #7fe3a8; } #log .sk { color: var(--faint); } #log .pb { color: var(--amber); }
  #log .er { color: #ff7a7c; } #log .sep { color: var(--ember-text); font-weight: 650; margin-top: .35rem; }
  #log:empty::before { content: "Nada rodou ainda. Comece com “Simular”."; color: var(--faint); }

  /* ---------- confirm sheet */
  dialog { border: 0; padding: 0; background: transparent; color: var(--text); max-width: 440px; width: calc(100% - 2rem); }
  dialog::backdrop { background: rgba(0,0,0,.55); backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); }
  dialog[open] .sheet { animation: sheetIn 400ms var(--ease); }
  dialog[open]::backdrop { animation: fade 240ms ease-out; }
  .sheet { background: rgba(30,30,38,.9); backdrop-filter: blur(30px) saturate(160%); -webkit-backdrop-filter: blur(30px) saturate(160%);
           border-radius: 24px; padding: 1.5rem 1.5rem 1.2rem; box-shadow: inset 0 0 0 1px var(--hairline-2), 0 30px 80px rgba(0,0,0,.65); }
  .sheet .badge { width: 46px; height: 46px; border-radius: 14px; display: grid; place-items: center; margin-bottom: .9rem;
                  background: var(--fire); color: #fff; box-shadow: 0 10px 24px -8px rgba(232,23,93,.7); }
  .sheet .badge svg { width: 22px; height: 22px; }
  .sheet h3 { margin: 0 0 .5rem; font-size: 1.12rem; letter-spacing: -.015em; }
  .sheet p { margin: 0 0 .5rem; color: #cfd1d8; }
  .sheet p em { font-style: normal; color: #ffc2a6; font-weight: 650; }
  .sheet .warn { color: var(--muted); font-size: .8rem; }
  .sheet .actions { justify-content: flex-end; margin-top: 1.2rem; }
  @keyframes sheetIn { from { transform: translateY(12px) scale(.95); opacity: 0; } to { transform: none; opacity: 1; } }
  @keyframes fade { from { opacity: 0; } }

  .toast { position: fixed; left: 50%; bottom: 1.5rem; transform: translate(-50%, 18px); opacity: 0; z-index: 20;
           background: rgba(36,36,45,.9); backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px);
           padding: .65rem 1.1rem; border-radius: 99px; font-weight: 550; font-size: .85rem; pointer-events: none;
           box-shadow: inset 0 0 0 1px var(--hairline-2), 0 12px 30px rgba(0,0,0,.45);
           transition: transform 360ms var(--ease), opacity 240ms var(--ease); }
  .toast.show { transform: translate(-50%, 0); opacity: 1; }

  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { animation-duration: 1ms !important; transition-duration: 1ms !important; }
  }
  @media (prefers-reduced-transparency: reduce) {
    header, .sheet, .toast { backdrop-filter: none; -webkit-backdrop-filter: none; background: var(--surface-2); }
  }
</style>
</head>
<body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <symbol id="ic-flame" viewBox="0 0 16 16"><path d="M8 1.8c1 2.2 3.6 3.6 3.6 7A3.6 3.6 0 0 1 8 12.4 3.6 3.6 0 0 1 4.4 8.8c0-1.6.9-2.6 1.6-3.5.1 1.3.7 2 1.4 2.1C7.2 5.6 7.2 3.6 8 1.8Z"/><path d="M8 14.2v0"/></symbol>
  <symbol id="ic-eye" viewBox="0 0 16 16"><path d="M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8Z"/><circle cx="8" cy="8" r="2"/></symbol>
  <symbol id="ic-stop" viewBox="0 0 16 16"><rect x="4" y="4" width="8" height="8" rx="2"/></symbol>
  <symbol id="ic-login" viewBox="0 0 16 16"><path d="M9.5 2.5H12a1.5 1.5 0 0 1 1.5 1.5v8A1.5 1.5 0 0 1 12 13.5H9.5M6.5 11 9.5 8l-3-3M9.5 8H2.5"/></symbol>
  <symbol id="ic-unf" viewBox="0 0 16 16"><circle cx="6.5" cy="5.5" r="2.5"/><path d="M2 13c.6-2.3 2.4-3.5 4.5-3.5S10.4 10.7 11 13M11 6h4"/></symbol>
  <symbol id="ic-user" viewBox="0 0 16 16"><circle cx="8" cy="5.5" r="2.8"/><path d="M2.8 13.5c.8-2.6 2.8-4 5.2-4s4.4 1.4 5.2 4"/></symbol>
  <symbol id="ic-box" viewBox="0 0 16 16"><path d="M2.5 5.5h11v7.5h-11zM2 3h12v2.5H2zM6.5 8h3"/></symbol>
  <symbol id="ic-all" viewBox="0 0 16 16"><path d="M3 4h10M3 8h10M3 12h10"/></symbol>
  <symbol id="ic-tag" viewBox="0 0 16 16"><path d="M2.5 2.5h5l6 6-5 5-6-6Z"/><circle cx="5.3" cy="5.3" r=".9"/></symbol>
  <symbol id="ic-x" viewBox="0 0 16 16"><path d="m4 4 8 8M12 4l-8 8"/></symbol>
  <symbol id="ic-minus" viewBox="0 0 16 16"><path d="M3.5 8h9"/></symbol>
  <symbol id="ic-plus" viewBox="0 0 16 16"><path d="M8 3.5v9M3.5 8h9"/></symbol>
  <symbol id="ic-chev" viewBox="0 0 16 16"><path d="m6 4 4 4-4 4"/></symbol>
  <symbol id="ic-upload" viewBox="0 0 16 16"><path d="M8 10.5V2.5M5 5.5l3-3 3 3M2.5 10.5v2a1 1 0 0 0 1 1h9a1 1 0 0 0 1-1v-2"/></symbol>
  <symbol id="ic-logout" viewBox="0 0 16 16"><path d="M6.5 2.5H4A1.5 1.5 0 0 0 2.5 4v8A1.5 1.5 0 0 0 4 13.5h2.5M10 11l3-3-3-3M13 8H6"/></symbol>
  <symbol id="ic-cal" viewBox="0 0 16 16"><rect x="2.5" y="3.5" width="11" height="10" rx="2"/><path d="M2.5 6.5h11M5.5 2v3M10.5 2v3"/></symbol>
  <symbol id="ic-badge" viewBox="0 0 16 16"><path d="M8 1.8 9.6 3l2-.1.6 1.9 1.6 1.2-.6 1.9.6 2-1.6 1.1-.6 2-2-.1L8 14.2 6.4 13l-2 .1-.6-2-1.6-1.1.6-2-.6-1.9 1.6-1.2.6-1.9 2 .1Z"/><path d="m5.8 8 1.5 1.5 3-3"/></symbol>
  <symbol id="ic-oneway" viewBox="0 0 16 16"><path d="M2.5 5.5h10M10 3l2.5 2.5L10 8M13.5 10.5h-10M6 13l-2.5-2.5L6 8" /><path d="M2 14 14 2" stroke-opacity=".9"/></symbol>
  <symbol id="ic-copy" viewBox="0 0 16 16"><rect x="5.5" y="5.5" width="8" height="8" rx="1.8"/><path d="M10.5 5.5V4A1.5 1.5 0 0 0 9 2.5H4A1.5 1.5 0 0 0 2.5 4v5A1.5 1.5 0 0 0 4 10.5h1.5"/></symbol>
  <symbol id="ic-down" viewBox="0 0 16 16"><path d="m4.5 6.5 3.5 3.5 3.5-3.5"/></symbol>
  <symbol id="ic-check" viewBox="0 0 16 16"><path d="m3.5 8.5 3 3 6-7"/></symbol>
  <symbol id="ic-add" viewBox="0 0 16 16"><circle cx="8" cy="8" r="5.8"/><path d="M8 5.5v5M5.5 8h5"/></symbol>
  <symbol id="ic-bookmark" viewBox="0 0 16 16"><path d="M4.5 2.5h7v11L8 10.8l-3.5 2.7Z"/></symbol>
  <symbol id="ic-ghost" viewBox="0 0 16 16"><path d="M3.5 13.5V7a4.5 4.5 0 0 1 9 0v6.5l-1.5-1.2-1.5 1.2L8 12.3l-1.5 1.2L5 12.3Z"/><path d="M6.5 7.2v.6M9.5 7.2v.6"/></symbol>
  <symbol id="ic-userx" viewBox="0 0 16 16"><circle cx="6.5" cy="5.5" r="2.5"/><path d="M2 13c.6-2.3 2.4-3.5 4.5-3.5S10.4 10.7 11 13M11.5 4.5l3 3M14.5 4.5l-3 3"/></symbol>
  <symbol id="ic-trash" viewBox="0 0 16 16"><path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5"/></symbol>
</svg>

<header>
  <span class="appicon"><svg viewBox="0 0 100 100" xmlns="http://www.w3.org/2000/svg" width="100%" height="100%"><defs><linearGradient id="aibg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#22252E"/><stop offset="1" stop-color="#0E1014"/></linearGradient><radialGradient id="aigl"><stop offset="0" stop-color="#FF6A3D" stop-opacity=".75"/><stop offset="1" stop-color="#FF6A3D" stop-opacity="0"/></radialGradient><linearGradient id="aifi" x1="0" y1="1" x2=".6" y2="0"><stop offset="0" stop-color="#FFC857"/><stop offset=".5" stop-color="#FF6A3D"/><stop offset="1" stop-color="#C2185B"/></linearGradient><linearGradient id="aicx" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#14161C"/><stop offset=".55" stop-color="#2A1414"/><stop offset=".85" stop-color="#FF6A3D"/><stop offset="1" stop-color="#FFD36E"/></linearGradient><linearGradient id="aigs" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff" stop-opacity=".22"/><stop offset=".5" stop-color="#fff" stop-opacity="0"/></linearGradient></defs><rect width="100" height="100" rx="23" fill="url(#aibg)"/><circle cx="50" cy="52" r="36" fill="url(#aigl)" opacity=".8"/><g transform="translate(50 50) scale(1.08) translate(-50 -44)"><path d="M50 10C56 22 71 30 71 49 71 62 61 72 50 72S29 62 29 50C29 40 35 33 40 27 41 35 44 39 48.5 39.5 47 30 45 20 50 10Z" fill="url(#aifi)"/><g transform="translate(50 55) scale(.95) translate(-12 -12)"><path d="M18.901 1.153h3.68l-8.04 9.19L24 22.846h-7.406l-5.8-7.584-6.638 7.584H.474l8.6-9.83L0 1.154h7.594l5.243 6.932ZM17.61 20.644h2.039L6.486 3.24H4.298Z" fill="url(#aicx)"/></g></g><rect width="100" height="100" rx="23" fill="url(#aigs)"/><rect x=".5" y=".5" width="99" height="99" rx="22.5" fill="none" stroke="#fff" stroke-opacity=".14"/></svg></span>
  <h1>Queima de Arquivo X</h1>
  <span class="acctwrap"><a class="acct" id="hd" target="_blank" rel="noopener noreferrer" title="Abrir seu perfil no X"></a><button class="acctbtn" id="b-acct" type="button" aria-label="Trocar de conta" aria-haspopup="menu" aria-expanded="false" title="Trocar de conta"><svg class="i"><use href="#ic-down"/></svg></button>
    <div class="menu" id="acctmenu" role="menu" hidden></div></span>
  <div class="status" id="pill"><i></i><span id="pilltxt">Parado</span></div>
  <div class="langsw" role="group" aria-label="Idioma"><button type="button" data-lang="pt" aria-pressed="true">PT</button><button type="button" data-lang="en" aria-pressed="false">EN</button></div>
  <button class="btn sm primary" id="b-login" hidden><svg class="i"><use href="#ic-login"/></svg><span>Entrar no X</span></button>
  <button class="btn sm quiet" id="b-logout" hidden title="Encerra a sessão no X e apaga o login salvo neste computador"><svg class="i"><use href="#ic-logout"/></svg><span>Sair</span></button>
</header>

<main>
  <div id="loginbar"><div><div class="in">
    <span data-en="Log in to X in the Chrome window that opened (passkeys and 2FA codes work). Once your timeline shows up, <b>close that window</b>.">Entre no X na janela do Chrome que abriu (passkey e código 2FA funcionam). Quando aparecer sua timeline, <b>feche aquela janela</b>.</span>
    <button class="btn sm" id="b-cancel"><svg class="i"><use href="#ic-x"/></svg><span>Cancelar</span></button>
  </div></div></div>
  <section>
    <div class="card">
      <h2><span class="n">1</span>De onde apagar</h2>
      <div class="seg" id="src" data-v="profile" role="group" aria-label="Origem">
        <div class="thumb"></div>
        <button type="button" data-v="profile" aria-pressed="true"><svg class="i"><use href="#ic-user"/></svg>Perfil</button>
        <button type="button" data-v="archive" aria-pressed="false"><svg class="i"><use href="#ic-box"/></svg>Arquivo do X</button>
      </div>
      <div class="hint" id="srchint">Percorre o que aparece no seu perfil e na busca do X.</div>
      <div class="reveal" id="archbox"><div>
        <div class="arch" id="arch">
          <span class="ic"><svg class="i"><use href="#ic-box"/></svg></span>
          <span class="t"><b id="archtitle">Nenhum arquivo carregado</b><small id="archsub">Carregue o .zip que o X te mandou</small></span>
          <button class="btn sm" id="b-arch" type="button"><svg class="i"><use href="#ic-upload"/></svg><span>Carregar .zip</span></button>
          <input type="file" id="archfile" accept=".zip,.js" hidden>
        </div>
        <ol class="steps" id="archhow">
          <li><span data-en="On X: <b>Settings → Your account → Download an archive of your data</b>.">No X: <b>Configurações → Sua conta → Baixar um arquivo dos seus dados</b>.</span></li>
          <li><span data-en="Confirm your password and wait for X's notice (it can take hours to days).">Confirme a senha e espere o aviso do X (pode levar de horas a dias).</span></li>
          <li><span data-en="Download the .zip and load it here. Only the list of tweets is read.">Baixe o .zip e carregue aqui. Ele lê só a lista de tweets.</span></li>
        </ol>
      </div></div>
    </div>

    <div class="card">
      <h2><span class="n">2</span>O que apagar</h2>
      <div class="seg" id="seg" data-v="all" role="group" aria-label="Modo">
        <div class="thumb"></div>
        <button type="button" data-v="all" aria-pressed="true"><svg class="i"><use href="#ic-all"/></svg>Tudo</button>
        <button type="button" data-v="keyword" aria-pressed="false"><svg class="i"><use href="#ic-tag"/></svg>Só com palavras</button>
      </div>
      <div class="reveal" id="kwbox"><div>
        <div class="chips" id="chips"><input id="kwinput" placeholder="Digite uma palavra e tecle Enter" autocomplete="off"></div>
        <div class="kwcount" id="kwcount"></div>
        <div class="hint" data-en="Deletes only what has <b>any</b> of these words. Case and accents don't matter: <i>cafe</i> matches “CAFÉ”, “#Café”…">Apaga só o que tiver <b>qualquer</b> uma destas palavras. Maiúsculas e acentos não importam: <i>cafe</i> pega “CAFÉ”, “#Café”…</div>
      </div></div>
      <div class="rows">
        <label class="row">
          <span class="ic" style="background:rgba(255,154,61,.14);color:#ffb36b"><svg class="i" viewBox="0 0 16 16"><path d="M3 4h10M3 8h10M3 12h6"/></svg></span>
          <span class="lbl"><b>Posts</b><small>o que você publicou</small></span>
          <span class="sw"><input type="checkbox" data-k="delete_posts"><span></span></span></label>
        <label class="row">
          <span class="ic" style="background:rgba(191,90,242,.15);color:#d39bff"><svg class="i" viewBox="0 0 16 16"><path d="M6 4 2.5 7.5 6 11M2.5 7.5H10a3.5 3.5 0 0 1 3.5 3.5v1"/></svg></span>
          <span class="lbl"><b>Respostas</b><small>suas replies a outras pessoas</small></span>
          <span class="sw"><input type="checkbox" data-k="delete_replies"><span></span></span></label>
        <label class="row">
          <span class="ic" style="background:rgba(50,213,131,.13);color:#6be3a2"><svg class="i" viewBox="0 0 16 16"><path d="M4 11V5.5h7.5M9.5 3.5l2 2-2 2M12 5v5.5H4.5M6.5 12.5l-2-2 2-2"/></svg></span>
          <span class="lbl"><b>Reposts</b><small>desfaz seus retweets</small></span>
          <span class="sw"><input type="checkbox" data-k="undo_reposts"><span></span></span></label>
        <label class="row">
          <span class="ic" style="background:rgba(255,77,120,.14);color:#ff7d9c"><svg class="i" viewBox="0 0 16 16"><path d="M8 13.5S2.5 10.3 2.5 6.4A2.9 2.9 0 0 1 8 5a2.9 2.9 0 0 1 5.5 1.4C13.5 10.3 8 13.5 8 13.5Z"/></svg></span>
          <span class="lbl"><b>Curtidas</b><small>descurte o que está na aba Curtidas</small></span>
          <span class="sw"><input type="checkbox" data-k="remove_likes"><span></span></span></label>
        <label class="row">
          <span class="ic" style="background:rgba(10,132,255,.14);color:#6cb4ff"><svg class="i"><use href="#ic-bookmark"/></svg></span>
          <span class="lbl"><b>Itens salvos</b><small>tira tudo dos seus Itens salvos</small></span>
          <span class="sw"><input type="checkbox" data-k="remove_bookmarks"><span></span></span></label>
      </div>
      <div class="rows">
        <label class="row">
          <span class="ic" style="background:rgba(255,94,58,.13);color:var(--ember-text)"><svg class="i" viewBox="0 0 16 16"><path d="M2.5 4.5 6.5 9l2.5-2.5 4.5 5M10.5 11.5h3v-3"/></svg></span>
          <span class="lbl"><b>Só os que flopparam</b><small>apaga só posts e respostas com poucas curtidas</small></span>
          <span class="sw"><input type="checkbox" id="flopon"><span></span></span></label>
      </div>
      <div class="reveal" id="flopbox"><div>
        <label class="f">Com menos de quantas curtidas<input type="number" min="1" data-k="keep_if_likes_at_least" data-t="int"></label>
        <div class="hint">Quem tiver essa quantidade ou mais fica.</div>
      </div></div>
      <div class="rows">
        <label class="row">
          <span class="ic" style="background:rgba(10,132,255,.14);color:#6cb4ff"><svg class="i"><use href="#ic-cal"/></svg></span>
          <span class="lbl"><b>Só entre datas</b><small>apaga só o que foi postado nesse período</small></span>
          <span class="sw"><input type="checkbox" data-k="only_between_on"><span></span></span></label>
      </div>
      <div class="reveal" id="onlyrange"><div>
        <div class="grid2">
          <label class="f">De<input type="date" data-k="only_between" data-i="0"></label>
          <label class="f">Até<input type="date" data-k="only_between" data-i="1"></label>
        </div>
        <div class="hint">Deixe um lado vazio para não ter limite nele. Vale para posts, respostas e reposts.</div>
      </div></div>
    </div>

    <div class="card">
      <h2><span class="n">3</span>Seguidores</h2>
      <div class="rows" style="margin-top:0">
        <button class="row act" type="button" data-f="unfollow">
          <span class="ic" style="background:rgba(255,77,79,.13);color:#ff8a8c"><svg class="i"><use href="#ic-unf"/></svg></span>
          <span class="lbl"><b>Deixar de seguir todos</b><small>todo mundo, menos a lista “continuar seguindo”</small></span>
          <svg class="i chev"><use href="#ic-chev"/></svg></button>
        <button class="row act" type="button" data-f="unfollow_unverified">
          <span class="ic" style="background:rgba(10,132,255,.14);color:#6cb4ff"><svg class="i"><use href="#ic-badge"/></svg></span>
          <span class="lbl"><b>Deixar de seguir quem não é verificado</b><small>quem tem selo continua</small></span>
          <svg class="i chev"><use href="#ic-chev"/></svg></button>
        <button class="row act" type="button" data-f="unfollow_nonfollowers">
          <span class="ic" style="background:rgba(255,179,71,.13);color:#ffc46b"><svg class="i"><use href="#ic-oneway"/></svg></span>
          <span class="lbl"><b>Deixar de seguir quem não me segue</b><small>quem te segue de volta continua</small></span>
          <svg class="i chev"><use href="#ic-chev"/></svg></button>
        <button class="row act" type="button" data-f="unfollow_ghosts">
          <span class="ic" style="background:rgba(191,90,242,.15);color:#d39bff"><svg class="i"><use href="#ic-ghost"/></svg></span>
          <span class="lbl"><b>Deixar de seguir contas fantasmas</b><small>cara de robô ou abandonada · elas continuam te seguindo</small></span>
          <svg class="i chev"><use href="#ic-chev"/></svg></button>
        <button class="row act" type="button" data-f="nonfollowers">
          <span class="ic" style="background:rgba(50,213,131,.13);color:#6be3a2"><svg class="i"><use href="#ic-eye"/></svg></span>
          <span class="lbl"><b>Mostrar quem não me segue de volta</b><small>só mostra a lista, não muda nada</small></span>
          <svg class="i chev"><use href="#ic-chev"/></svg></button>
        <button class="row act" type="button" data-f="followers">
          <span class="ic" style="background:rgba(255,77,120,.14);color:#ff7d9c"><svg class="i"><use href="#ic-userx"/></svg></span>
          <span class="lbl"><b>Ver quem deixou de me seguir</b><small>compara com a última vez · não muda nada</small></span>
          <svg class="i chev"><use href="#ic-chev"/></svg></button>
      </div>
      <div class="reveal" id="lostbox"><div>
        <div class="nfhead"><span><b id="lostcount"></b><small id="lostwhen"></small></span>
          <button class="vfilter" id="b-lostver" type="button" aria-pressed="false" hidden><svg class="i"><use href="#ic-badge"/></svg><span></span></button></div>
        <div class="nflist" id="lostlist" data-dyn></div>
      </div></div>
      <div class="reveal" id="nfbox"><div>
        <div class="nfhead"><span><b id="nfcount"></b><small id="nfwhen"></small></span>
          <span class="nftools"><button class="vfilter" id="b-nfver" type="button" aria-pressed="false" hidden><svg class="i"><use href="#ic-badge"/></svg><span></span></button>
          <button class="btn sm quiet" id="b-nfcopy" type="button"><svg class="i"><use href="#ic-copy"/></svg><span>Copiar @s</span></button></span></div>
        <div class="nflist" id="nflist" data-dyn></div>
      </div></div>
      <label class="f" style="margin-top:1rem">Continuar seguindo sempre (um @ por linha)<textarea data-k="keep_following" data-t="list" placeholder="nasa"></textarea></label>
    </div>

    <div class="card">
      <h2><span class="n">4</span>Proteções</h2>
      <div class="rows" style="margin-top:0">
        <label class="row"><span class="lbl"><b>Manter o post fixado</b></span>
          <span class="sw"><input type="checkbox" data-k="keep_pinned"><span></span></span></label>
        <label class="row"><span class="lbl"><b>Nunca apagar entre datas</b><small>o que foi postado nesse período fica</small></span>
          <span class="sw"><input type="checkbox" data-k="keep_between_on"><span></span></span></label>
      </div>
      <div class="reveal" id="keeprange"><div>
        <div class="grid2">
          <label class="f">De<input type="date" data-k="keep_between" data-i="0"></label>
          <label class="f">Até<input type="date" data-k="keep_between" data-i="1"></label>
        </div>
      </div></div>
      <div class="grid2" style="margin-top:.9rem">
        <label class="f">Só mais antigos que (dias)<input type="number" min="0" data-k="older_than_days" data-t="int"></label>
        <label class="f full">Nunca apagar se tiver estas palavras (uma por linha)<textarea data-k="keep_keywords" data-t="list"></textarea></label>
      </div>
      <div class="hint">“0 dias” = qualquer data.</div>
      <details>
        <summary><svg class="i"><use href="#ic-chev"/></svg>Ritmo e opções avançadas</summary>
        <div class="grid2">
          <label class="f">Espera mínima (s)<input type="number" min="1" data-k="min_delay_seconds" data-t="num"></label>
          <label class="f">Espera máxima (s)<input type="number" min="1" data-k="max_delay_seconds" data-t="num"></label>
          <label class="f">Limite por dia (0 = sem)<input type="number" min="0" step="50" data-k="daily_cap" data-t="int"></label>
          <label class="f">Ao bater o limite
            <select data-k="on_daily_cap"><option value="wait">Esperar até amanhã</option><option value="stop">Parar</option></select></label>
          <label class="f">Pausa longa a cada (de)<input type="number" min="1" step="5" data-k="long_break_every" data-i="0" data-t="int"></label>
          <label class="f">… até (itens)<input type="number" min="1" step="5" data-k="long_break_every" data-i="1" data-t="int"></label>
          <label class="f">Pausa de (min)<input type="number" min="0" data-k="long_break_minutes" data-i="0" data-t="num"></label>
          <label class="f">… até (min)<input type="number" min="0" data-k="long_break_minutes" data-i="1" data-t="num"></label>
          <label class="f">Conta (@)<input type="text" data-k="handle"></label>
          <label class="f">IDs para nunca apagar<textarea data-k="keep_ids" data-t="list" style="min-height:42px"></textarea></label>
        </div>
        <div class="rows">
          <label class="row"><span class="lbl"><b>Usar a busca do X</b><small>pula direto para o que interessa</small></span>
            <span class="sw"><input type="checkbox" data-k="use_search"><span></span></span></label>
        </div>
      </details>
    </div>
  </section>

  <section class="right">
    <div class="card">
      <h2><svg class="i" style="color:var(--ember-text)"><use href="#ic-flame"/></svg>Queimados hoje</h2>
      <div class="stats" id="stats"></div>
    </div>

    <div class="card logcard">
      <h2>Atividade <span class="actions" style="gap:.25rem">
        <button class="btn sm quiet" id="b-copylog" type="button"><svg class="i"><use href="#ic-copy"/></svg><span>Copiar</span></button>
        <button class="btn sm quiet" id="b-clear" type="button"><svg class="i"><use href="#ic-trash"/></svg><span>Limpar</span></button></span></h2>
      <div id="log" data-dyn></div>
    </div>
  </section>
</main>

<div class="burnbar"><div class="in">
  <div class="summary" id="summary">
    <span class="dot"><svg class="i"><use href="#ic-flame"/></svg></span>
    <p id="summarytxt"></p>
  </div>
  <div class="prog" id="prog" hidden>
    <div class="progtxt"><span id="progtxt"></span><span class="eta" id="progeta"></span></div>
    <div class="bar" id="progbar"><i id="progfill"></i></div>
  </div>
  <span class="limit" title="0 = sem limite">parar após<input type="number" id="limit" min="0" value="0">itens</span>
  <button class="btn lg" id="b-dry"><svg class="i"><use href="#ic-eye"/></svg><span>Simular</span></button>
  <button class="btn lg primary" id="b-run"><svg class="i"><use href="#ic-flame"/></svg><span id="b-run-l">Queimar</span></button>
  <button class="btn lg danger" id="b-stop" hidden><svg class="i"><use href="#ic-stop"/></svg><span>Parar</span></button>
</div></div>

<dialog id="dlg"><form method="dialog" class="sheet">
  <div class="badge"><svg class="i"><use href="#ic-flame"/></svg></div>
  <h3 id="dlg-t"></h3>
  <p id="dlg-b"></p>
  <p class="warn" id="dlg-w"></p>
  <div class="actions">
    <button class="btn quiet" value="no">Cancelar</button>
    <button class="btn" value="alt" id="dlg-alt" hidden></button>
    <button class="btn primary" value="yes" id="dlg-ok"></button>
  </div>
</form></dialog>
<div class="toast" id="toast"></div>

<script>
const $ = s => document.querySelector(s);
const H = {"Content-Type": "application/json", "X-Painel": "1"};
const post = (p, b) => fetch(p, {method: "POST", headers: H, body: JSON.stringify(b || {})}).then(r => r.json());
const esc = s => String(s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const ico = n => `<svg class="i"><use href="#ic-${n}"/></svg>`;

/* ---------- language (pt / en). Static text is swapped through DICT; text built in JS uses L(pt, en). */
let lang = document.documentElement.dataset.lang === "en" ? "en" : "pt";
const L = (pt, en) => lang === "en" ? en : pt;
const LOC = () => lang === "en" ? "en-US" : "pt-BR";
const DICT = {
  "Abrir seu perfil no X": "Open your profile on X", "Trocar de conta": "Switch account", "Idioma": "Language",
  "Entrar no X": "Log in to X", "Sair": "Log out", "Cancelar": "Cancel",
  "Encerra a sessão no X e apaga o login salvo neste computador": "Ends your X session and deletes the login saved on this computer",
  "De onde apagar": "Where to delete from", "Origem": "Source", "Perfil": "Profile", "Arquivo do X": "X archive",
  "O que apagar": "What to delete", "Modo": "Mode", "Tudo": "Everything", "Só com palavras": "Only with words",
  "Digite uma palavra e tecle Enter": "Type a word and press Enter",
  "o que você publicou": "what you posted", "Respostas": "Replies", "suas replies a outras pessoas": "your replies to other people",
  "desfaz seus retweets": "undoes your retweets", "Curtidas": "Likes", "descurte o que está na aba Curtidas": "unlikes what's on your Likes tab",
  "Itens salvos": "Bookmarks", "tira tudo dos seus Itens salvos": "removes everything from your Bookmarks",
  "Só os que flopparam": "Only the flops", "apaga só posts e respostas com poucas curtidas": "deletes only posts and replies with few likes",
  "Com menos de quantas curtidas": "With fewer than how many likes", "Quem tiver essa quantidade ou mais fica.": "Anything with this many or more stays.",
  "Só entre datas": "Only between dates", "apaga só o que foi postado nesse período": "deletes only what was posted in this period",
  "De": "From", "Até": "To",
  "Deixe um lado vazio para não ter limite nele. Vale para posts, respostas e reposts.": "Leave one side empty for no limit on it. Applies to posts, replies and reposts.",
  "Seguidores": "Followers", "Deixar de seguir todos": "Unfollow everyone",
  "todo mundo, menos a lista “continuar seguindo”": "everyone except your “keep following” list",
  "Deixar de seguir quem não é verificado": "Unfollow non-verified accounts", "quem tem selo continua": "accounts with a checkmark stay",
  "Deixar de seguir quem não me segue": "Unfollow who doesn't follow me back", "quem te segue de volta continua": "people who follow you back stay",
  "Deixar de seguir contas fantasmas": "Unfollow ghost accounts",
  "cara de robô ou abandonada · elas continuam te seguindo": "bot-like or abandoned · they keep following you",
  "Mostrar quem não me segue de volta": "Show who doesn't follow me back", "só mostra a lista, não muda nada": "only shows the list, changes nothing",
  "Ver quem deixou de me seguir": "See who unfollowed me", "compara com a última vez · não muda nada": "compares with last time · changes nothing",
  "Copiar @s": "Copy @s", "Continuar seguindo sempre (um @ por linha)": "Always keep following (one @ per line)",
  "Proteções": "Protections", "Manter o post fixado": "Keep the pinned post", "Nunca apagar entre datas": "Never delete between dates",
  "o que foi postado nesse período fica": "what was posted in this period stays", "Só mais antigos que (dias)": "Only older than (days)",
  "Nunca apagar se tiver estas palavras (uma por linha)": "Never delete if it has these words (one per line)",
  "“0 dias” = qualquer data.": "“0 days” = any date.", "Ritmo e opções avançadas": "Pace and advanced options",
  "Espera mínima (s)": "Minimum wait (s)", "Espera máxima (s)": "Maximum wait (s)", "Limite por dia (0 = sem)": "Daily limit (0 = none)",
  "Ao bater o limite": "When the limit is hit", "Esperar até amanhã": "Wait until tomorrow", "Parar": "Stop",
  "Pausa longa a cada (de)": "Long break every (from)", "… até (itens)": "… to (items)", "Pausa de (min)": "Break of (min)",
  "… até (min)": "… to (min)", "Conta (@)": "Account (@)", "IDs para nunca apagar": "IDs to never delete",
  "Usar a busca do X": "Use X search", "pula direto para o que interessa": "jumps straight to what matters",
  "Queimados hoje": "Burned today", "Atividade": "Activity", "Copiar": "Copy", "Limpar": "Clear",
  "0 = sem limite": "0 = no limit", "parar após": "stop after", "itens": "items", "Simular": "Dry run",
  "Diminuir": "Decrease", "Aumentar": "Increase",
};
const ORIG = new WeakMap();
function applyStatic() {
  document.documentElement.lang = L("pt-BR", "en");
  document.querySelectorAll("[data-en]").forEach(el => {
    if (el.dataset.pt === undefined) el.dataset.pt = el.innerHTML;
    el.innerHTML = lang === "en" ? el.dataset.en : el.dataset.pt;
  });
  const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {acceptNode: t =>
    t.parentElement.closest("[data-en],[data-dyn],script,style") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT});
  for (let t; (t = tw.nextNode());) {
    if (!ORIG.has(t)) ORIG.set(t, t.nodeValue);
    const o = ORIG.get(t), k = o.trim();
    if (k && k in DICT) t.nodeValue = lang === "en" ? o.replace(k, DICT[k]) : o;
  }
  document.querySelectorAll("[title],[aria-label],[placeholder]").forEach(el => {
    if (el.closest("[data-dyn]")) return;
    for (const a of ["title", "aria-label", "placeholder"]) {
      if (!el.hasAttribute(a)) continue;
      const key = "pt" + a.replace("-", "");
      if (el.dataset[key] === undefined) el.dataset[key] = el.getAttribute(a);
      const o = el.dataset[key];
      el.setAttribute(a, lang === "en" ? (DICT[o] ?? o) : o);
    }
  });
  document.querySelectorAll(".langsw button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.lang === lang)));
}
let cfg = {}, after = 0, running = false, words = [], mode = "all", saveTimer;

/* ---------- steppers for every number field */
document.querySelectorAll('input[type=number]').forEach(inp => {
  const wrap = document.createElement("span"); wrap.className = "stepper";
  inp.replaceWith(wrap);
  const minus = document.createElement("button"), plus = document.createElement("button");
  minus.type = plus.type = "button"; minus.innerHTML = ico("minus"); plus.innerHTML = ico("plus");
  minus.setAttribute("aria-label", "Diminuir"); plus.setAttribute("aria-label", "Aumentar");
  wrap.append(minus, inp, plus);
  const bump = d => {
    const step = +inp.step || 1, min = inp.min === "" ? -Infinity : +inp.min;
    inp.value = Math.max(min, Math.round(((+inp.value || 0) + d * step) * 100) / 100);
    inp.dispatchEvent(new Event("change", {bubbles: true}));
  };
  minus.onclick = () => bump(-1); plus.onclick = () => bump(1);
});
applyStatic();

/* ---------- toast + confirm sheet */
function toast(msg) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(toast.h); toast.h = setTimeout(() => t.classList.remove("show"), 2200);
}
/* resolves to "yes", "alt" (the optional middle button) or "" */
function ask(title, bodyHtml, warn, ok, alt = "") {
  const d = $("#dlg");
  $("#dlg-t").textContent = title; $("#dlg-b").innerHTML = bodyHtml; $("#dlg-w").textContent = warn; $("#dlg-ok").textContent = ok;
  $("#dlg-alt").textContent = alt; $("#dlg-alt").hidden = !alt;
  d.returnValue = ""; d.showModal();
  return new Promise(res => d.addEventListener("close", () => res(d.returnValue), {once: true}));
}

/* ---------- segmented control + keyword chips */
function setMode(v, persist = true) {
  mode = v;
  $("#seg").dataset.v = v; $("#seg").dataset.on = v === "keyword" ? "1" : "0";
  document.querySelectorAll("#seg button").forEach(b => b.setAttribute("aria-pressed", b.dataset.v === v));
  $("#kwbox").classList.toggle("open", v === "keyword");
  if (v === "keyword" && persist) setTimeout(() => $("#kwinput").focus(), 200);
  renderSummary(); if (persist) autosave();
}
let countTimer;
function refreshCount() {
  clearTimeout(countTimer);
  countTimer = setTimeout(async () => {
    const box = $("#kwcount");
    if (!words.length) { box.innerHTML = ""; return; }
    const r = await post("/api/count", {words});
    const n = x => (x || 0).toLocaleString(LOC());
    box.classList.toggle("dim", !r.loaded);
    if (!r.loaded) { box.textContent = L("Carregue o arquivo do X (em “De onde apagar”) para ver quantos tweets têm essas palavras.", "Load your X archive (under “Where to delete from”) to see how many tweets have these words."); return; }
    const k = r.kinds || {};
    const pl = (c, one, many) => `${n(c)} ${c === 1 ? one : many}`;
    const parts = [k.post && pl(k.post, "post", "posts"), k.reply && pl(k.reply, L("resposta", "reply"), L("respostas", "replies")), k.repost && pl(k.repost, "repost", "reposts")].filter(Boolean);
    const per = words.length > 1 ? Object.entries(r.per).map(([w, c]) => `${esc(w)} ${n(c)}`).join(" · ") : "";
    box.innerHTML = L(`No seu arquivo do X: <b>${n(r.total)}</b> ${r.total === 1 ? "tweet tem" : "tweets têm"} ${words.length > 1 ? "alguma dessas palavras" : "essa palavra"}`,
                     `In your X archive: <b>${n(r.total)}</b> ${r.total === 1 ? "tweet has" : "tweets have"} ${words.length > 1 ? "one of these words" : "this word"}`)
      + (parts.length || per ? `<small>${[parts.join(", "), per].filter(Boolean).join("  ·  ")}</small>` : "");
  }, 250);
}
function renderChips() {
  document.querySelectorAll("#chips .chip").forEach(c => c.remove());
  const input = $("#kwinput");
  words.forEach((w, i) => {
    const c = document.createElement("span"); c.className = "chip";
    c.innerHTML = `${esc(w)}<button type="button" aria-label="${L("Remover", "Remove")} ${esc(w)}">${ico("x")}</button>`;
    c.querySelector("button").onclick = e => { e.stopPropagation(); words.splice(i, 1); renderChips(); renderSummary(); autosave(); };
    input.before(c);
  });
  input.placeholder = words.length ? L("Mais uma…", "One more…") : L("Digite uma palavra e tecle Enter", "Type a word and press Enter");
  refreshCount();
}
function addWord(raw) {
  raw.split(",").map(s => s.trim()).filter(Boolean).forEach(w => {
    if (!words.some(x => x.toLowerCase() === w.toLowerCase())) words.push(w);
  });
  renderChips(); renderSummary(); autosave();
}
$("#chips").onclick = () => $("#kwinput").focus();
$("#kwinput").addEventListener("keydown", e => {
  const el = e.target;
  if ((e.key === "Enter" || e.key === ",") && el.value.trim()) { e.preventDefault(); addWord(el.value); el.value = ""; }
  else if (e.key === "Backspace" && !el.value && words.length) { words.pop(); renderChips(); renderSummary(); autosave(); }
});
$("#kwinput").addEventListener("blur", e => { if (e.target.value.trim()) { addWord(e.target.value); e.target.value = ""; } });
document.querySelectorAll("#seg button").forEach(b => b.onclick = () => setMode(b.dataset.v));

/* ---------- source: profile or archive */
let source = "profile", arch = {loaded: false};
function setSource(v, persist = true) {
  source = v;
  $("#src").dataset.v = v; $("#src").dataset.on = v === "archive" ? "1" : "0";
  document.querySelectorAll("#src button").forEach(b => b.setAttribute("aria-pressed", b.dataset.v === v));
  $("#archbox").classList.toggle("open", v === "archive");
  $("#srchint").textContent = v === "archive"
    ? L("Abre cada tweet do arquivo pelo link direto, até os que o perfil não mostra mais.", "Opens each tweet in the archive by its direct link, even the ones your profile no longer shows.")
    : L("Percorre o que aparece no seu perfil e na busca do X.", "Goes through what shows up on your profile and in X search.");
  renderSummary(); if (persist) autosave();
}
document.querySelectorAll("#src button").forEach(b => b.onclick = () => setSource(b.dataset.v));
async function loadArchive() {
  arch = await (await fetch("/api/archive")).json();
  $("#arch").classList.toggle("ok", !!arch.loaded);
  $("#archhow").style.display = arch.loaded ? "none" : "";
  const n = x => (x || 0).toLocaleString(LOC());
  $("#archtitle").textContent = arch.loaded ? L(`${n(arch.total)} itens no arquivo`, `${n(arch.total)} items in the archive`) : L("Nenhum arquivo carregado", "No archive loaded");
  $("#archsub").textContent = arch.loaded ? `${n(arch.post)} posts · ${n(arch.reply)} ${L("respostas", "replies")} · ${n(arch.repost)} reposts` : L("Carregue o .zip que o X te mandou", "Load the .zip X sent you");
  $("#b-arch span").textContent = arch.loaded ? L("Trocar", "Replace") : L("Carregar .zip", "Load .zip");
  renderSummary(); refreshCount();
}
$("#b-arch").onclick = () => $("#archfile").click();
$("#archfile").onchange = async e => {
  const f = e.target.files[0]; e.target.value = "";
  if (!f) return;
  const box = $("#arch"); box.classList.add("busy");
  $("#archtitle").textContent = L("Lendo o arquivo…", "Reading the archive…"); $("#archsub").textContent = f.name;
  try {
    const r = await fetch("/api/archive", {method: "POST", headers: {"X-Painel": "1", "X-Filename": encodeURIComponent(f.name)}, body: f});
    const j = await r.json();
    toast(r.ok ? L("Arquivo carregado", "Archive loaded") : (j.error || L("Não consegui ler esse arquivo", "Couldn't read that file")));
  } catch (err) { toast(L("Falhou ao enviar o arquivo", "Failed to send the file")); }
  box.classList.remove("busy");
  loadArchive(); poll();
};

/* ---------- config <-> form */
let acct = {};
function showHandle() {
  const h = cfg.handle || "", out = acct.logged_in === false;
  const letter = esc((h.replace(/^_+/, "")[0] || "?"));
  const av = acct.avatar
    ? `<img class="av" src="${esc(acct.avatar)}" alt="" referrerpolicy="no-referrer" onerror="this.outerHTML='<span class=&quot;av&quot;>${letter}</span>'">`
    : `<span class="av">${letter}</span>`;
  $("#hd").innerHTML = h ? `${av}@${esc(h)}${out ? L(" · desconectado", " · logged out") : ""}` : "";
  $("#hd").classList.toggle("out", out);
  if (h) $("#hd").href = "https://x.com/" + encodeURIComponent(h); else $("#hd").removeAttribute("href");
  $("#b-login").hidden = !!h && !out;
  $("#b-logout").hidden = !h;
  $("#b-logout span").textContent = out ? L("Remover conta", "Remove account") : L("Sair", "Log out");
  renderAcctMenu();
}
function avatarHtml(a) {
  const letter = esc((a.handle.replace(/^_+/, "")[0] || "?"));
  return a.avatar ? `<img class="av" src="${esc(a.avatar)}" alt="" referrerpolicy="no-referrer">` : `<span class="av">${letter}</span>`;
}
function renderAcctMenu() {
  const cur = (cfg.handle || "").toLowerCase();
  const list = (acct.accounts || []).map(a => `<button class="mi" role="menuitem" type="button" data-h="${esc(a.handle)}">${avatarHtml(a)}`
    + `<span><b>@${esc(a.handle)}</b><small class="${a.logged_in === false ? "" : "on"}">${a.logged_in === false ? L("desconectada", "logged out") : L("conectada", "logged in")}</small></span>`
    + (a.handle.toLowerCase() === cur ? `<svg class="i ok"><use href="#ic-check"/></svg>` : "") + `</button>`).join("");
  $("#acctmenu").innerHTML = list + (list ? `<div class="sep"></div>` : "")
    + `<button class="mi" role="menuitem" type="button" data-add="1"><span class="plus">${ico("add")}</span><span><b>${L("Adicionar conta", "Add account")}</b><small>${L("entra em outra conta do X, com login próprio", "log in to another X account, with its own saved login")}</small></span></button>`;
  $("#acctmenu").querySelectorAll(".mi").forEach(b => b.onclick = () => {
    closeMenu();
    if (b.dataset.add) return start("login_new");
    switchAccount(b.dataset.h);
  });
}
function closeMenu() { $("#acctmenu").hidden = true; $("#b-acct").setAttribute("aria-expanded", "false"); }
$("#b-acct").onclick = e => {
  e.stopPropagation();
  const open = $("#acctmenu").hidden;
  $("#acctmenu").hidden = !open; $("#b-acct").setAttribute("aria-expanded", String(open));
  if (open) $("#acctmenu .mi")?.focus();
};
document.addEventListener("click", e => { if (!e.target.closest(".acctwrap")) closeMenu(); });
document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("#acctmenu").hidden) { closeMenu(); $("#b-acct").focus(); } });
async function switchAccount(h) {
  if (running) return toast(L("Espere terminar o que está rodando para trocar de conta.", "Wait for the current task to finish before switching accounts."));
  if ((cfg.handle || "").toLowerCase() === h.toLowerCase()) return;
  $('[data-k="handle"]').value = h;
  await save();
  await loadConfig();
  loadAccount(); loadStats(); loadNonfollowers(); loadFollowers(); loadArchive();
  toast(L(`Agora em @${h}`, `Now on @${h}`));
}
async function loadAccount() {
  acct = await (await fetch("/api/account")).json();
  showHandle();
}
function syncFlop() {
  const v = +$('[data-k="keep_if_likes_at_least"]').value || 0;
  $("#flopon").checked = v > 0; $("#flopbox").classList.toggle("open", v > 0);
}
$("#flopon").addEventListener("change", e => {
  const inp = $('[data-k="keep_if_likes_at_least"]');
  inp.value = e.target.checked ? (+inp.value || 10) : 0;
  $("#flopbox").classList.toggle("open", e.target.checked);
  renderSummary(); autosave();
});
function syncRanges() {
  syncFlop();
  $("#onlyrange").classList.toggle("open", $('[data-k="only_between_on"]').checked);
  $("#keeprange").classList.toggle("open", $('[data-k="keep_between_on"]').checked);
}
async function loadConfig() {
  cfg = await (await fetch("/api/config")).json();
  showHandle();
  document.querySelectorAll("[data-k]").forEach(el => {
    let v = cfg[el.dataset.k];
    if (el.dataset.i !== undefined) v = (v || [])[+el.dataset.i];
    if (el.type === "checkbox") el.checked = !!v;
    else if (el.dataset.t === "list") el.value = (v || []).join("\n");
    else el.value = v ?? "";
  });
  words = [...(cfg.only_keywords || [])];
  renderChips(); setMode(cfg.keyword_mode ? "keyword" : "all", false);
  setSource(cfg.source === "archive" ? "archive" : "profile", false);
  syncRanges();
}
function collect() {
  const out = {};
  document.querySelectorAll("[data-k]").forEach(el => {
    const k = el.dataset.k, t = el.dataset.t;
    let v;
    if (el.type === "checkbox") v = el.checked;
    else if (t === "list") v = el.value.split("\n").map(s => s.trim()).filter(Boolean);
    else if (t === "int") v = parseInt(el.value || "0", 10) || 0;
    else if (t === "num") v = parseFloat(el.value || "0") || 0;
    else v = el.value.trim().replace(/^@/, "");
    if (el.dataset.i !== undefined) { out[k] = out[k] || [...(cfg[k] || [0, 0])]; out[k][+el.dataset.i] = v; }
    else out[k] = v;
  });
  out.keyword_mode = mode === "keyword";
  out.source = source;
  out.only_keywords = [...words];
  return out;
}
async function save() {
  const c = collect();
  if (c.min_delay_seconds > c.max_delay_seconds) { toast(L("A espera mínima não pode ser maior que a máxima", "The minimum wait can't be longer than the maximum")); return false; }
  const prev = cfg.handle;
  cfg = await post("/api/config", c);
  showHandle();
  if (prev !== cfg.handle) { loadStats(); loadAccount(); loadNonfollowers(); loadFollowers(); }
  if (source === "archive") loadArchive();
  return true;
}
function autosave() { clearTimeout(saveTimer); saveTimer = setTimeout(save, 500); }
document.querySelectorAll("[data-k]").forEach(el => el.addEventListener("change", () => { syncRanges(); renderSummary(); autosave(); }));

/* ---------- plain-language summary of what will happen */
const br = d => d ? new Date(d + "T00:00").toLocaleDateString(LOC()) : "";
function rangeText(r) {
  const [a, b] = r || [];
  if (a && b) return L(`de <em>${br(a)}</em> a <em>${br(b)}</em>`, `from <em>${br(a)}</em> to <em>${br(b)}</em>`);
  if (a) return L(`a partir de <em>${br(a)}</em>`, `from <em>${br(a)}</em> on`);
  if (b) return L(`até <em>${br(b)}</em>`, `until <em>${br(b)}</em>`);
  return "";
}
function badRange(r) { return r && r[0] && r[1] && r[0] > r[1]; }
function plan() {
  const c = collect();
  const kinds = [c.delete_posts && "posts", c.delete_replies && L("respostas", "replies"), c.undo_reposts && "reposts",
                 c.remove_likes && L("curtidas", "likes"), c.remove_bookmarks && L("itens salvos", "bookmarks")].filter(Boolean);
  const list = kinds.length > 1 ? kinds.slice(0, -1).join(", ") + L(" e ", " and ") + kinds.at(-1) : (kinds[0] || "");
  const only = c.only_between_on ? rangeText(c.only_between) : "";
  const keep = c.keep_between_on ? rangeText(c.keep_between) : "";
  let age = only ? L(`postados ${only}`, `posted ${only}`) : "";
  if (c.older_than_days) age = (age ? age + L(" e ", " and ") : "") + L(`com mais de ${c.older_than_days} dias`, `older than ${c.older_than_days} days`);
  const flop = c.keep_if_likes_at_least && (c.delete_posts || c.delete_replies) ? L(` Posts e respostas só se tiverem menos de <em>${c.keep_if_likes_at_least}</em> curtidas.`, ` Posts and replies only if they have fewer than <em>${c.keep_if_likes_at_least}</em> likes.`) : "";
  if (!age) age = L("de qualquer data", "from any date");
  const kw = c.keyword_mode ? c.only_keywords : [];
  const wl = kw.map(w => `<em>${esc(w)}</em>`);
  const wtxt = wl.length > 1 ? wl.slice(0, -1).join(", ") + L(" ou ", " or ") + wl.at(-1) : wl[0];
  let problem = "";
  if (!kinds.length) problem = L("Nada marcado para apagar. Ligue Posts, Respostas, Reposts, Curtidas ou Itens salvos.", "Nothing is selected to delete. Turn on Posts, Replies, Reposts, Likes or Bookmarks.");
  else if (c.keyword_mode && !kw.length) problem = L("Modo “Só com palavras” sem nenhuma palavra. Digite pelo menos uma.", "“Only with words” is on, but has no words. Type at least one.");
  else if (c.source === "archive" && !arch.loaded) problem = L("Escolheu “Arquivo do X”, mas nenhum arquivo foi carregado ainda.", "You chose “X archive”, but no archive has been loaded yet.");
  else if (c.only_between_on && !only) problem = L("Ligou “Só entre datas”, mas não escolheu nenhuma data.", "“Only between dates” is on, but no date is set.");
  else if (c.keep_between_on && !keep) problem = L("Ligou “Nunca apagar entre datas”, mas não escolheu nenhuma data.", "“Never delete between dates” is on, but no date is set.");
  else if (badRange(c.only_between_on && c.only_between) || badRange(c.keep_between_on && c.keep_between))
    problem = L("Uma das datas “De” está depois da data “Até”.", "One of the “From” dates is after its “To” date.");
  let text = problem || (c.keyword_mode
    ? L(`Vai apagar ${list} que contenham ${wtxt}, ${age}.`, `Will delete ${list} containing ${wtxt}, ${age}.`)
    : L(`Vai apagar todos os ${list}, ${age}.`, `Will delete all ${list}, ${age}.`))
    + flop + (keep ? L(` O que foi postado ${keep} fica.`, ` What was posted ${keep} stays.`) : "")
    + (c.keep_pinned && c.delete_posts ? L(" O post fixado fica.", " The pinned post stays.") : "");
  if (!problem && c.source === "archive") {
    const n = x => (x || 0).toLocaleString(LOC());
    text += L(` Pelo arquivo: <em>${n(arch.todo)}</em> ${arch.todo === 1 ? "item" : "itens"} para fazer`,
              ` From the archive: <em>${n(arch.todo)}</em> ${arch.todo === 1 ? "item" : "items"} to do`)
         + (arch.handled ? L(`, ${n(arch.handled)} já resolvidos.`, `, ${n(arch.handled)} already handled.`) : ".");
  }
  return {c, problem, text, list, age, wtxt, kw};
}
function renderSummary() {
  const p = plan();
  $("#summarytxt").innerHTML = p.text;
  $("#summary").classList.toggle("empty", !!p.problem);
  $("#b-run-l").textContent = p.kw.length && p.c.keyword_mode ? `${L("Queimar", "Burn")} “${p.kw.length === 1 ? p.kw[0] : p.kw.length + L(" palavras", " words")}”` : L("Queimar", "Burn");
  if (!running) { $("#b-run").disabled = !!p.problem; $("#b-dry").disabled = !!p.problem; }
}

/* ---------- run */
const UNF = () => lang === "en" ? {
  unfollow: ["Unfollow everyone?", "every account"],
  unfollow_unverified: ["Unfollow non-verified accounts?", "every account <em>without a verified checkmark</em>"],
  unfollow_nonfollowers: ["Unfollow who doesn't follow you back?", "every account that <em>doesn't follow you back</em>"],
  unfollow_ghosts: ["Unfollow ghost accounts?", "accounts that look <em>bot-like or abandoned</em> (no photo, or no bio and an @ full of numbers)",
                    " They aren't removed from your followers: anyone who follows you keeps following you."],
} : {
  unfollow: ["Deixar de seguir todo mundo?", "todas as contas"],
  unfollow_unverified: ["Deixar de seguir quem não é verificado?", "todas as contas <em>sem selo de verificado</em>"],
  unfollow_nonfollowers: ["Deixar de seguir quem não te segue?", "todas as contas que <em>não te seguem de volta</em>"],
  unfollow_ghosts: ["Deixar de seguir contas fantasmas?", "as contas com <em>cara de robô ou abandonadas</em> (sem foto, ou sem bio e com o @ cheio de números)",
                    " Elas não são removidas dos seus seguidores: quem te segue continua te seguindo."],
};
async function start(what) {
  const extra = {};
  if ("Notification" in window && Notification.permission === "default" && what !== "login" && what !== "logout" && what !== "login_new")
    Notification.requestPermission();
  if (what !== "login" && what !== "logout" && !(await save())) return;
  if (what === "run") {
    const p = plan();
    if (p.problem) return toast(p.problem);
    const ok = await ask(L(`Queimar o arquivo de @${cfg.handle}?`, `Burn @${cfg.handle}'s archive?`), p.text,
                         L("Isso não pode ser desfeito. Se ainda não simulou, cancele e clique em “Simular” antes.",
                           "This can't be undone. If you haven't done a dry run yet, cancel and click “Dry run” first."), L("Apagar", "Delete"));
    if (ok !== "yes") return;
  }
  const unf = UNF()[what];
  if (unf) {
    const [t, who, note] = unf;
    const keepN = (cfg.keep_following || []).length;
    const body = L(`@${esc(cfg.handle)} vai deixar de seguir ${who}` + (keepN ? `, menos ${keepN} da lista “continuar seguindo”.` : "."),
                   `@${esc(cfg.handle)} will unfollow ${who}` + (keepN ? `, except ${keepN} on the “keep following” list.` : "."));
    const ok = await ask(t, body + (note || ""),
                         L("Dá para voltar a seguir depois, mas uma por uma. “Simular” só mostra no log quem sairia.",
                           "You can follow them again later, but one by one. “Dry run” only lists in the log who would be unfollowed."),
                         L("Deixar de seguir", "Unfollow"), L("Simular", "Dry run"));
    if (ok !== "yes" && ok !== "alt") return;
    extra.dry = ok === "alt";
  }
  if (what === "logout") {
    const ok = await ask(acct.logged_in === false ? L(`Remover @${cfg.handle}?`, `Remove @${cfg.handle}?`) : L(`Sair de @${cfg.handle}?`, `Log out of @${cfg.handle}?`),
                         L("Encerra a sessão no X, apaga os cookies e tudo que mantém esta conta conectada neste programa, e tira a conta da lista. Seu Chrome normal não muda. Para usar de novo, é só entrar outra vez.",
                           "Ends the session on X, deletes the cookies and everything that keeps this account logged in to this program, and takes the account off the list. Your normal Chrome isn't affected. To use it again, just log in."),
                         "", acct.logged_in === false ? L("Remover", "Remove") : L("Sair", "Log out"));
    if (ok !== "yes") return;
  }
  const r = await post("/api/start", {what, limit: +$("#limit").value || 0, ...extra});
  if (!r.ok) toast(L("Já tem algo rodando. Pare antes de começar outra coisa.", "Something is already running. Stop it before starting something else."));
  poll();
}
function cls(t) {
  if (t.startsWith("──")) return "sep";
  if (/Removed|Unfollowed|would (remove|unfollow)/.test(t)) return "rm";
  if (/Problem|Backing off|Daily cap|break/.test(t)) return "pb";
  if (/Traceback|Error|error|logged out/.test(t)) return "er";
  if (/Keeping|Skipped|Opening|Already gone/.test(t)) return "sk";
  return "";
}
async function poll() {
  const s = await (await fetch("/api/status?after=" + after)).json();
  const log = $("#log"), atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  for (const l of s.lines) {
    if (l.n <= after) continue;   /* two polls can overlap */
    const d = document.createElement("div"); d.className = cls(l.t); d.textContent = l.t; log.appendChild(d); after = l.n;
  }
  while (log.childNodes.length > 1500) log.removeChild(log.firstChild);
  if (s.lines.length && atBottom) log.scrollTop = log.scrollHeight;
  const was = running; running = s.running;
  $("#pill").classList.toggle("on", running);
  $("#pilltxt").textContent = running ? s.action : L("Parado", "Idle");
  ["#b-dry", "#b-run", "#b-login", "#b-logout"].forEach(b => $(b).disabled = running);
  document.querySelectorAll("button.act").forEach(b => b.disabled = running);
  $("#b-stop").hidden = !running; $("#b-run").hidden = running;
  $("#loginbar").classList.toggle("show", running && s.cmd === "login");
  $("#b-acct").disabled = running;
  if (running) { lastAction = s.action; lastCmd = s.cmd || ""; loadProgress(); } else { $("#prog").hidden = true; $("#summary").hidden = false; }
  if (!running) renderSummary();
  if (was && !running) notifyDone([...$("#log").children].slice(-40).map(d => d.textContent));
  if (was && !running) { loadStats(); loadConfig().then(() => { loadAccount(); loadNonfollowers(); loadFollowers(); }); loadArchive(); }
}
/* ---------- progress of the current run */
let lastAction = "", lastCmd = "";
const dur = sec => {
  if (sec < 60) return L("menos de 1 min", "under 1 min");
  const h = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60);
  return h ? `${h}h${String(m).padStart(2, "0")}` : `${m} min`;
};
async function loadProgress() {
  const p = await (await fetch("/api/progress")).json();
  const n = x => (x || 0).toLocaleString(LOC());
  $("#summary").hidden = true; $("#prog").hidden = false;
  if (!p.active) {
    $("#progtxt").innerHTML = `${esc(lastAction || L("Rodando", "Running"))}…`; $("#progeta").textContent = "";
    $("#progbar").classList.add("indet"); return;
  }
  const elapsed = p.now - p.started;
  const verb = lastCmd === "unfollow" ? (p.dry ? L("sairiam", "would be unfollowed") : L("deixados de seguir", "unfollowed"))
                                      : (p.dry ? L("seriam apagados", "would be deleted") : L("queimados", "burned"));
  const count = p.total ? p.processed : p.done;
  let per;
  if (count >= 3) per = elapsed / count;
  else {
    const avg = a => (a[0] + a[1]) / 2;
    per = p.dry ? 1.5 : avg(p.pace) + 4 + avg(p.break_minutes) * 60 / avg(p.break_every);
  }
  const target = p.limit && !p.total ? p.limit : p.total;
  if (target) {
    const left = Math.max(0, target - count);
    let eta = L(`faltam ~${dur(left * per)}`, `~${dur(left * per)} left`);
    if (!p.dry && p.daily_cap) {
      const capLeft = Math.max(0, p.daily_cap - p.today);
      if (left > capLeft) eta = L(`passa do limite diário · termina em ~${Math.ceil((left - capLeft) / p.daily_cap) + 1} dias`, `goes past the daily limit · done in ~${Math.ceil((left - capLeft) / p.daily_cap) + 1} days`);
    }
    $("#progtxt").innerHTML = L(`<b>${n(count)}</b> de <b>${n(target)}</b> ${p.dry ? "simulados" : "feitos"}`, `<b>${n(count)}</b> of <b>${n(target)}</b> ${p.dry ? "simulated" : "done"}`);
    $("#progeta").textContent = left ? eta : L("terminando…", "finishing…");
    $("#progbar").classList.remove("indet");
    $("#progfill").style.width = `${Math.min(100, 100 * count / target).toFixed(1)}%`;
  } else {
    $("#progtxt").innerHTML = `<b>${n(p.done)}</b> ${verb} ${L("nesta rodada", "this run")}`;
    $("#progeta").textContent = p.done >= 3 ? L(`~${n(Math.round(3600 / per))} por hora · rodando há ${dur(elapsed)}`, `~${n(Math.round(3600 / per))} per hour · running for ${dur(elapsed)}`)
                                    : L(`rodando há ${dur(elapsed)}`, `running for ${dur(elapsed)}`);
    $("#progbar").classList.add("indet");
  }
}
function notifyDone(lines) {
  const fin = [...lines].reverse().find(t => /^(Finished|Done|Limit reached|Logged|Daily cap)/.test(t.replace(/^\[[^\]]+\]\s*/, "")));
  const body = L(`${lastAction || "A rodada"} terminou.`, `${lastAction || "The run"} finished.`) + (fin ? " " + fin.replace(/^\[[^\]]+\]\s*/, "") : "");
  if (document.hidden && "Notification" in window && Notification.permission === "granted")
    new Notification("Queima de Arquivo X", {body, icon: document.querySelector('link[rel=icon]').href});
  else toast(L(`${lastAction || "A rodada"} terminou`, `${lastAction || "The run"} finished`));
}

async function loadStats() {
  const s = await (await fetch("/api/stats")).json();
  const t = s.today || {}, a = s.all || {};
  const n = x => (x || 0).toLocaleString(LOC());
  const box = (k, l, c, hero) => `<div class="stat${hero ? " hero" : ""}"><span class="k"><i style="background:${c}"></i>${l}</span>`
    + `<b>${n(t[k])}</b><small>${n(a[k])} ${L("no total", "in total")}</small></div>`;
  $("#stats").innerHTML = box("total", "Total", "#ff5e3a", 1) + box("post", "Posts", "#ffb36b") + box("reply", L("Respostas", "Replies"), "#d39bff")
    + box("repost", "Reposts", "#6be3a2") + box("like", L("Curtidas", "Likes"), "#ff7d9c") + box("bookmark", L("Salvos", "Bookmarks"), "#6cb4ff")
    + box("follow", L("Seguindo", "Following"), "#ffc46b");
}

/* ---------- who doesn't follow back */
let nf = {loaded: false};
async function loadNonfollowers() {
  nf = await (await fetch("/api/nonfollowers")).json();
  $("#nfbox").classList.toggle("open", !!nf.loaded);
  if (!nf.loaded) return;
  const u = nf.users || [];
  $("#nfcount").textContent = L(`${u.length.toLocaleString(LOC())} ${u.length === 1 ? "conta não te segue" : "contas não te seguem"} de volta`,
    `${u.length.toLocaleString(LOC())} ${u.length === 1 ? "account doesn't" : "accounts don't"} follow you back`);
  const when = new Date(nf.at);
  $("#nfwhen").textContent = `${L("de", "out of")} ${(nf.checked || 0).toLocaleString(LOC())} ${L("que você segue · visto em", "you follow · checked")} ${when.toLocaleDateString(LOC())} ${when.toLocaleTimeString(LOC(), {hour: "2-digit", minute: "2-digit"})}`;
  renderUsers("nf", u);
}
function userRows(list) {
  return list.map(x => `<a class="nf" href="https://x.com/${encodeURIComponent(x.handle)}" target="_blank" rel="noopener noreferrer">`
    + (x.avatar ? `<img src="${esc(x.avatar)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<span class="ph"></span>`)
    + `<span><b>${esc(x.name || x.handle)}${x.verified ? ico("badge") : ""}</b><small>@${esc(x.handle)}</small></span></a>`).join("");
}
/* "verified only" filter of each list; it only changes what is shown (and copied) */
const onlyVer = {nf: false, lost: false};
const shown = (key, users) => onlyVer[key] ? users.filter(x => x.verified) : users;
function renderUsers(key, users) {
  const btn = $(`#b-${key}ver`), count = users.filter(x => x.verified).length;
  btn.hidden = !users.length;
  btn.setAttribute("aria-pressed", String(onlyVer[key]));
  btn.querySelector("span").textContent = `${L("Só verificados", "Verified only")} · ${count.toLocaleString(LOC())}`;
  const list = shown(key, users);
  $(`#${key}list`).innerHTML = users.length && !list.length
    ? `<p class="none">${L("Nenhum verificado nesta lista.", "No verified accounts in this list.")}</p>` : userRows(list);
}
let lostUsers = [];
$("#b-nfver").onclick = () => { onlyVer.nf = !onlyVer.nf; renderUsers("nf", nf.users || []); $("#nflist").scrollTop = 0; };
$("#b-lostver").onclick = () => { onlyVer.lost = !onlyVer.lost; renderUsers("lost", lostUsers); $("#lostlist").scrollTop = 0; };
async function loadFollowers() {
  const f = await (await fetch("/api/followers")).json();
  $("#lostbox").classList.toggle("open", !!f.loaded);
  if (!f.loaded) return;
  const n = x => (x || 0).toLocaleString(LOC());
  const when = t => { const d = new Date(t); return `${d.toLocaleDateString(LOC())} ${d.toLocaleTimeString(LOC(), {hour: "2-digit", minute: "2-digit"})}`; };
  const last = f.last;
  $("#lostlist").classList.toggle("first", !last);
  if (!last) {
    $("#lostcount").textContent = L(`${n(f.count)} seguidores guardados`, `${n(f.count)} followers saved`);
    $("#lostwhen").textContent = L(`em ${when(f.at)} · na próxima vez mostro quem saiu`, `on ${when(f.at)} · next time it shows who left`);
    lostUsers = []; renderUsers("lost", lostUsers); return;
  }
  const lost = lostUsers = last.lost || [];
  $("#lostcount").textContent = L(`${n(lost.length)} ${lost.length === 1 ? "deixou" : "deixaram"} de te seguir`, `${n(lost.length)} unfollowed you`);
  $("#lostwhen").textContent = L(`de ${when(last.since)} até ${when(last.at)} · ${n(last.gained)} novos · ${n(f.count)} seguidores agora`,
    `from ${when(last.since)} to ${when(last.at)} · ${n(last.gained)} new · ${n(f.count)} followers now`);
  renderUsers("lost", lost);
}
$("#b-nfcopy").onclick = () => {
  const txt = shown("nf", nf.users || []).map(x => "@" + x.handle).join("\n");
  navigator.clipboard.writeText(txt).then(() => toast(L("Lista copiada", "List copied")), () => toast(L("Não consegui copiar", "Couldn't copy")));
};
document.querySelectorAll("button.act").forEach(b => b.onclick = () => start(b.dataset.f));

$("#b-dry").onclick = () => start("dry");
$("#b-run").onclick = () => start("run");
$("#b-login").onclick = () => start("login");
$("#b-logout").onclick = () => start("logout");
$("#b-stop").onclick = () => post("/api/stop").then(poll);
$("#b-cancel").onclick = () => post("/api/stop").then(poll);
$("#b-clear").onclick = () => { $("#log").innerHTML = ""; };
$("#b-copylog").onclick = () => {
  const txt = [...$("#log").children].map(d => d.textContent).join("\n");
  if (!txt) return toast(L("Nada para copiar ainda", "Nothing to copy yet"));
  navigator.clipboard.writeText(txt).then(() => toast(L("Atividade copiada", "Activity copied")), () => toast(L("Não consegui copiar", "Couldn't copy")));
};

async function setLang(v) {
  if (v === lang) return;
  lang = v; applyStatic();
  renderChips(); setSource(source, false); setMode(mode, false); showHandle();
  loadArchive(); loadStats(); loadNonfollowers(); loadFollowers(); poll();
  if (running) loadProgress();
  cfg = await post("/api/config", {lang: v});
}
document.querySelectorAll(".langsw button").forEach(b => b.onclick = () => setLang(b.dataset.lang));

loadConfig().then(() => {
  if (cfg.lang !== lang) post("/api/config", {lang});   /* first run: keep the language the page opened in */
  loadArchive(); loadAccount(); loadNonfollowers(); loadFollowers();
}); loadStats(); poll();
setInterval(poll, 1500);
setInterval(() => { if (running) { loadStats(); if (!acct.avatar) loadAccount(); } }, 10000);
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()

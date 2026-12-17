#!/usr/bin/env python3
"""
Queima de Arquivo X: slowly delete your own old posts and replies on X, using your own
logged-in browser session. One item every 15-30 seconds (random), with long
breaks, a daily cap, resume-from-progress and automatic backoff.

Usage:
    python x_cleaner.py login             # log in once, session is saved
    python x_cleaner.py run --dry-run     # list what WOULD be deleted
    python x_cleaner.py run               # delete for real
"""
import argparse
import datetime as dt
import html
import shutil
import json
import os
import random
import re
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import zipfile
from pathlib import Path

# Chromium downloaded by instalar.bat (only when Google Chrome isn't installed) lives inside the project.
_BUNDLED_BROWSERS = Path(__file__).resolve().parent / "runtime" / "browsers"
if _BUNDLED_BROWSERS.exists():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_BUNDLED_BROWSERS))

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout, Error as PWError

HERE = Path(__file__).resolve().parent
# Everything personal (logins, settings, progress, logs, lists) lives in dados/, which git ignores.
DATA_DIR = HERE / "dados"
PROFILE_DIR = DATA_DIR / "browser-profile"
STATE_FILE = DATA_DIR / "progress.json"
LOG_FILE = DATA_DIR / "x-cleaner.log"
CONFIG_FILE = DATA_DIR / "config.json"
ARCHIVE_FILE = DATA_DIR / "archive-tweets.json"   # tweets read from your X data archive
ACCOUNT_FILE = DATA_DIR / "account.json"          # (old, single account) migrated into accounts.json
ACCOUNTS_FILE = DATA_DIR / "accounts.json"        # every account: its Chrome profile folder, photo, logged in or not
PROFILES_DIR = DATA_DIR / "browser-profiles"      # one Chrome profile per extra account
RUN_STATUS_FILE = DATA_DIR / "run-status.json"    # progress of the current run, for the panel
FOLLOWERS_FILE = DATA_DIR / "seguidores.json"     # last snapshot of your followers + who left
NONFOLLOWERS_FILE = DATA_DIR / "nao-seguem.json"   # last "who doesn't follow me back" list
UPLOAD_TMP = DATA_DIR / "archive-upload.tmp"


def _move_old_data():
    """Older versions kept these files next to the code; move them into dados/ once."""
    DATA_DIR.mkdir(exist_ok=True)
    for name in ("browser-profile", "browser-profiles", "progress.json", "x-cleaner.log", "config.json",
                 "archive-tweets.json", "account.json", "accounts.json", "run-status.json", "seguidores.json",
                 "nao-seguem.json"):
        old, new = HERE / name, DATA_DIR / name
        if old.exists() and not new.exists():
            try:
                old.rename(new)
            except OSError:
                pass   # in use (e.g. Chrome open); try again next start


_move_old_data()
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

DEFAULT_CONFIG = {
    "handle": "",                     # filled in automatically after login
    "lang": "",                       # panel language: "pt" or "en" ("" = follow the browser)
    "older_than_days": 180,           # only delete items older than this; 0 = everything
    "delete_posts": True,             # your own posts
    "delete_replies": True,           # your own replies
    "undo_reposts": False,            # remove your reposts (retweets)
    "remove_likes": False,            # unlike posts on your Likes tab
    "keep_pinned": True,
    "keep_if_likes_at_least": 0,      # 0 = off; e.g. 50 keeps posts with 50+ likes
    "keep_ids": [],                   # post IDs to never touch
    "keep_keywords": [],              # skip posts whose text contains any of these (case-insensitive)
    "source": "profile",              # "profile" = what x.com shows; "archive" = every tweet in your X data archive
    "keyword_mode": False,            # True = only remove items whose text contains one of only_keywords
    "only_keywords": [],              # e.g. ["cafe"]; case and accents are ignored
    "keep_following": [],             # for "unfollow": handles you want to keep following, e.g. ["nasa"]
    "only_between_on": False,         # True = only remove items dated inside only_between
    "only_between": ["", ""],         # ["2024-01-01", "2024-01-10"]; an empty side is open-ended
    "keep_between_on": False,         # True = never remove items dated inside keep_between
    "keep_between": ["", ""],
    "remove_bookmarks": False,        # also clear your bookmarks (Itens salvos)
    "min_delay_seconds": 10,
    "max_delay_seconds": 15,
    "long_break_every": [40, 60],     # after this many deletions (random in range)...
    "long_break_minutes": [5, 15],    # ...pause for this many minutes (random in range)
    "daily_cap": 400,                 # max deletions per calendar day; 0 = no cap
    "on_daily_cap": "wait",           # "wait" until tomorrow, or "stop"
    "browser_channel": "chrome",      # use installed Google Chrome; falls back to bundled Chromium
    "use_search": True,               # use X search (from:you until:date) to jump straight to old posts
    "delete_words": ["Delete", "Excluir", "Eliminar", "Supprimer", "Löschen", "Elimina", "Verwijderen"],
    "pinned_words": ["Pinned", "Fixado", "Fijado", "Épinglé", "Angeheftet", "Fissato", "Vastgezet"],
}

BASE_URL = os.environ.get("X_CLEANER_BASE_URL", "https://x.com")


# --------------------------------------------------------------------------- utils

def log(msg):
    line = f"[{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    else:
        CONFIG_FILE.write_text(json.dumps(DEFAULT_CONFIG, indent=2, ensure_ascii=False), encoding="utf-8")
        log(f"Created {CONFIG_FILE.name} with default settings. Edit it to change filters and pacing.")
    return cfg


def fold(text):
    """Lowercase and strip accents, so 'CAFÉ', 'Cafe' and 'café' all match."""
    text = unicodedata.normalize("NFKD", (text or "").casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def only_words(cfg):
    """The words of keyword mode, or [] when keyword mode is off."""
    if not cfg.get("keyword_mode"):
        return []
    return [w.strip() for w in cfg.get("only_keywords", []) if w and w.strip()]


def _date_range(cfg, key):
    """(from, to) dates of a date filter, or None when it is off. An empty side is open-ended."""
    if not cfg.get(key + "_on"):
        return None
    lo, hi = (list(cfg.get(key) or []) + ["", ""])[:2]
    try:
        lo = dt.date.fromisoformat(lo) if lo else None
        hi = dt.date.fromisoformat(hi) if hi else None
    except ValueError:
        return None
    return (lo, hi) if (lo or hi) else None


def _inside(day, rng):
    lo, hi = rng
    return (not lo or day >= lo) and (not hi or day <= hi)


def date_reason(cfg, iso):
    """Why the date filters keep this item (None = they don't). Dates are your local calendar day."""
    only, keep = _date_range(cfg, "only_between"), _date_range(cfg, "keep_between")
    if not only and not keep:
        return None
    try:
        day = dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().date()
    except (ValueError, AttributeError):
        return "no date"
    if only and not _inside(day, only):
        return "outside dates"
    if keep and _inside(day, keep):
        return "protected dates"
    return None


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def load_accounts():
    """{handle_lower: {handle, profile, avatar, logged_in}}. The first time, the old single
    browser-profile becomes the entry of the account that was logged in there."""
    data = _read_json(ACCOUNTS_FILE, None)
    if data is None:
        data = {}
        old = _read_json(ACCOUNT_FILE, {})
        cfg_handle = _read_json(CONFIG_FILE, {}).get("handle", "")
        h = old.get("handle") or cfg_handle
        if h and PROFILE_DIR.exists():
            data[h.lower()] = {"handle": h, "profile": PROFILE_DIR.name, "avatar": old.get("avatar", ""),
                               "logged_in": old.get("logged_in")}
        ACCOUNTS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def save_account(handle, profile=None, **values):
    """Update one account's entry (photo, logged in...). With profile, that Chrome folder now belongs to it."""
    if not handle:
        return
    data = load_accounts()
    if profile is not None:
        rel = Path(profile).resolve().relative_to(DATA_DIR).as_posix() if Path(profile).is_absolute() else str(profile)
        for k in [k for k, v in data.items() if v.get("profile") == rel and k != handle.lower()]:
            del data[k]   # that folder is now logged into another account
        values["profile"] = rel
    entry = data.setdefault(handle.lower(), {"handle": handle, "profile": PROFILE_DIR.name})
    entry.update(values, handle=handle, checked=dt.datetime.now().isoformat(timespec="seconds"))
    ACCOUNTS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def profile_for(handle):
    """Chrome profile folder of an account (the original browser-profile when it has no entry)."""
    entry = load_accounts().get((handle or "").lower())
    return DATA_DIR / entry["profile"] if entry and entry.get("profile") else PROFILE_DIR


def save_config_value(key, value):
    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else dict(DEFAULT_CONFIG)
    cfg[key] = value
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def backfill_handles(data):
    """Old progress entries don't say which account they belong to. The log does:
    every run starts with 'Starting ... for @handle', followed by its 'Removed ...' lines."""
    owner, cur = {}, ""
    if LOG_FILE.exists():
        with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.search(r"Starting .* for @(\w+)", line)
                if m:
                    cur = m.group(1).lower()
                    continue
                m = re.search(r"\] Removed (\w+) (\d+) ", line)
                if m and cur:
                    owner[f"{m.group(1)}:{m.group(2)}"] = cur
                    continue
                m = re.search(r"\] Unfollowed @(\w+)", line)
                if m and cur:
                    owner[f"follow:{m.group(1).lower()}"] = cur
    for key, v in data["done"].items():
        v.setdefault("handle", owner.get(key, ""))


class State:
    """Progress saved to disk so a stopped run resumes where it left off."""

    def __init__(self, path, handle=""):
        self.path = path
        self.handle = handle.lower()     # counts and the daily cap are per account
        self.data = {"done": {}, "daily": {}, "total": 0}
        if path.exists():
            try:
                self.data.update(json.loads(path.read_text(encoding="utf-8")))
            except json.JSONDecodeError:
                log("progress.json was unreadable, starting a fresh one (old file kept as .bak)")
                path.replace(path.with_suffix(".bak"))
        if any("handle" not in v for v in self.data["done"].values()):
            backfill_handles(self.data)
            self.save()

    def is_done(self, key):
        return key in self.data["done"]

    def mine(self):
        return [v for v in self.data["done"].values() if v.get("handle") == self.handle]

    def today_count(self):
        today = dt.date.today().isoformat()
        return sum(1 for v in self.mine() if v.get("at", "").startswith(today))

    def account_total(self):
        return len(self.mine())

    def record(self, key, item):
        self.data["done"][key] = {
            "kind": item["kind"], "date": item["time"], "text": (item["text"] or "")[:100],
            "at": dt.datetime.now().isoformat(timespec="seconds"), "handle": self.handle,
        }
        day = dt.date.today().isoformat()
        self.data["daily"][day] = self.data["daily"].get(day, 0) + 1
        self.data["total"] += 1
        self.save()

    def save(self):
        """Write atomically. On Windows the swap fails while another process (the panel,
        antivirus, indexer) has progress.json open for a moment, so retry before giving up."""
        text = json.dumps(self.data, indent=1, ensure_ascii=False)
        tmp = self.path.with_suffix(".tmp")
        for attempt in range(20):
            try:
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(self.path)
                return
            except PermissionError:
                time.sleep(0.1 + 0.1 * attempt)
        try:
            self.path.write_text(text, encoding="utf-8")   # last resort: overwrite in place
        except OSError as e:
            log(f"Couldn't save progress.json ({e}); will try again on the next item.")


class RateLimited(Exception):
    pass


# --------------------------------------------------------------------------- X data archive

def _ytd_json(text):
    """Archive files look like 'window.YTD.tweets.part0 = [...]'."""
    return json.loads(text[text.index("["):])


def parse_archive(path):
    """Read every tweet from an X data archive (.zip) or a tweets.js file."""
    path = Path(path)
    tweet_files, account = [], None
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                base = name.replace("\\", "/").split("/")[-1]
                if re.fullmatch(r"tweets?(-part\d+)?\.js", base):
                    tweet_files.append(z.read(name).decode("utf-8-sig"))
                elif base == "account.js":
                    account = z.read(name).decode("utf-8-sig")
    else:
        tweet_files.append(path.read_text(encoding="utf-8-sig"))
    if not tweet_files:
        raise ValueError("Não achei data/tweets.js nesse arquivo. É o .zip do arquivo de dados do X?")
    handle = ""
    if account:
        try:
            handle = _ytd_json(account)[0]["account"]["username"]
        except (ValueError, KeyError, IndexError):
            pass
    items = []
    for text in tweet_files:
        for row in _ytd_json(text):
            tw = row.get("tweet", row)
            tid = tw.get("id_str") or str(tw.get("id", ""))
            if not tid:
                continue
            full = html.unescape(tw.get("full_text") or tw.get("text") or "")
            if full.startswith("RT @"):
                kind = "repost"
            elif tw.get("in_reply_to_status_id_str") and \
                    (tw.get("in_reply_to_screen_name") or "").lower() != handle.lower():
                kind = "reply"
            else:
                kind = "post"   # includes your own threads
            try:
                when = dt.datetime.strptime(tw.get("created_at", ""), "%a %b %d %H:%M:%S %z %Y")
                date = when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            except ValueError:
                date = ""
            try:
                likes = int(tw.get("favorite_count") or 0)
            except ValueError:
                likes = 0
            items.append({"id": tid, "kind": kind, "date": date, "text": full, "likes": likes})
    items.sort(key=lambda i: i["date"], reverse=True)
    return {"imported": dt.datetime.now().isoformat(timespec="seconds"), "file": path.name,
            "handle": handle, "items": items}


def import_archive(path):
    data = parse_archive(path)
    ARCHIVE_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    kinds = {}
    for i in data["items"]:
        kinds[i["kind"]] = kinds.get(i["kind"], 0) + 1
    return data, kinds


def load_archive():
    if not ARCHIVE_FILE.exists():
        return None
    return json.loads(ARCHIVE_FILE.read_text(encoding="utf-8"))


def archive_plan(cfg, state_data, items, pinned_id=""):
    """Split archive items into (todo, counts) following the same settings as the profile mode."""
    days = cfg["older_than_days"]
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)) if days else None
    enabled = {"post": cfg["delete_posts"], "reply": cfg["delete_replies"], "repost": cfg["undo_reposts"]}
    done, gone = state_data.get("done", {}), state_data.get("gone", {})
    keep_ids = {str(x) for x in cfg["keep_ids"]}
    keep_words = [fold(k) for k in cfg["keep_keywords"]]
    words = [fold(w) for w in only_words(cfg)]
    todo, counts = [], {"total": len(items), "match": 0, "handled": 0}
    for it in items:
        kind = it["kind"]
        counts[kind] = counts.get(kind, 0) + 1
        if not enabled.get(kind):
            continue
        low = fold(it["text"])
        if words and not any(w in low for w in words):
            continue
        if kind != "repost":
            if it["id"] == pinned_id or it["id"] in keep_ids:
                continue
            if cfg["keep_if_likes_at_least"] and it["likes"] >= cfg["keep_if_likes_at_least"]:
                continue
            if any(k in low for k in keep_words):
                continue
        if cutoff and it["date"]:
            if dt.datetime.fromisoformat(it["date"].replace("Z", "+00:00")) > cutoff:
                continue
        if date_reason(cfg, it["date"]):
            continue
        counts["match"] += 1
        if f"{kind}:{it['id']}" in done or it["id"] in gone:
            counts["handled"] += 1
            continue
        todo.append(it)
    counts["todo"] = len(todo)
    return todo, counts


# --------------------------------------------------------------------------- browser

def find_chrome():
    """Path to the installed Google Chrome, or '' if not found."""
    if os.name == "nt":
        bases = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        cands = [Path(b) / "Google/Chrome/Application/chrome.exe" for b in bases if b]
    elif sys.platform == "darwin":
        cands = [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")]
    else:
        cands = [Path(p) for p in ("/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium")]
    return next((str(c) for c in cands if c.exists()), "")


def profile_chrome_pids():
    """Chrome processes using this tool's browser-profile (never your normal Chrome)."""
    if os.name != "nt":
        return []
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | Where-Object { $_.CommandLine -like '*"
          + str(DATA_DIR / "browser-profile").replace("'", "''") + "*' } | Select-Object -ExpandProperty ProcessId")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             timeout=30, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [int(x) for x in out.split() if x.isdigit()]


def close_profile_chrome():
    """A Chrome left open by a crashed run keeps the profile locked; close it."""
    pids = profile_chrome_pids()
    if not pids:
        return
    log("Closing a Chrome window left over from an earlier run...")
    for pid in pids:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=NO_WINDOW)
    time.sleep(2)


def open_browser(pw, cfg, headless=False, profile=None):
    # Always a visible window by default: X refuses headless Chrome.
    close_profile_chrome()
    kwargs = dict(
        user_data_dir=str(profile or profile_for(cfg["handle"])),
        headless=headless,
        viewport={"width": 1280, "height": 900},
        args=["--disable-blink-features=AutomationControlled"],
        chromium_sandbox=True,        # avoids Chrome's "--no-sandbox" warning bar
    )
    if cfg.get("browser_channel"):
        try:
            return pw.chromium.launch_persistent_context(channel=cfg["browser_channel"], **kwargs)
        except PWError:
            log(f"Couldn't start '{cfg['browser_channel']}', using the bundled Chromium instead.")
    return pw.chromium.launch_persistent_context(**kwargs)


def safe_goto(page, url):
    """X often redirects on its own; don't crash when a navigation gets interrupted."""
    for attempt in range(3):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            return
        except PWError as e:
            if attempt == 2:
                raise
            log(f"Page load hiccup ({str(e).splitlines()[0][:80]}), retrying...")
            time.sleep(3)


PROFILE_LINK_JS = r"""
() => {
  const labels = /^(profile|perfil|profil|profilo|profiel)$/i;
  const a = document.querySelector('[data-testid="AppTabBar_Profile_Link"]')
         || [...document.querySelectorAll('a[aria-label][href]')].find(e => labels.test(e.getAttribute('aria-label').trim()));
  const m = a && (a.getAttribute('href') || '').match(/^\/(\w{1,15})\/?$/);
  return m ? m[1] : '';
}
"""


def detect_handle(page):
    """The logged-in @handle. X's page changes often, so: the side menu's Profile link,
    and if that isn't found, the account id in X's login cookie, which x.com/i/user/<id> turns into the handle."""
    for _ in range(15):
        try:
            h = page.evaluate(PROFILE_LINK_JS)
        except PWError:
            h = ""
        if h:
            return h
        page.wait_for_timeout(1000)
    try:
        twid = next((c["value"] for c in page.context.cookies(BASE_URL) if c["name"] == "twid"), "")
        uid = urllib.parse.unquote(twid).rpartition("=")[2]
        if uid.isdigit():
            safe_goto(page, f"{BASE_URL}/i/user/{uid}")
            page.wait_for_url(re.compile(r"x\.com/\w{1,15}/?$"), timeout=15000)
            h = page.url.rstrip("/").rsplit("/", 1)[-1]
            if h.lower() not in ("home", "i", "login"):
                return h
    except (PWError, PWTimeout):
        pass
    return ""


def has_session(page):
    """X's login cookie. Without it X just shows its public home page, with no /login in the address."""
    return any(c["name"] == "auth_token" for c in page.context.cookies(BASE_URL))


def is_logged_out(page):
    if "/login" in page.url or "/logout" in page.url:
        return True
    return BASE_URL == "https://x.com" and not has_session(page)


def read_avatar(page):
    """URL of the logged-in account's profile photo (from X's side menu), or ''."""
    js = r"""() => {
      const img = document.querySelector('[data-testid="SideNav_AccountSwitcher_Button"] img')
        || [...document.querySelectorAll('button[aria-label] img[src*="profile_images"]')]
             .find(i => /account|conta|cuenta|compte|konto/i.test(i.closest('button').getAttribute('aria-label')));
      return img ? img.getAttribute('src') : '';
    }"""
    src = ""
    for _ in range(8):
        try:
            src = page.evaluate(js) or ""
        except PWError:
            src = ""
        if src:
            break
        page.wait_for_timeout(1000)
    return re.sub(r"_(normal|mini)\.", "_bigger.", src)


# X's web page changed in Dec 2026: the old data-testid markers are gone. The code below reads both
# the new page (ids ending in -time/-text/-social, data-engagement-action, aria-pressed) and the old one.
EXTRACT_JS = r"""
() => {
  const out = [];
  const tops = [...document.querySelectorAll('article')].filter(a => !a.parentElement || !a.parentElement.closest('article'));
  for (const outer of tops) {
    // a repost is the reposted post inside an outer article that only says "You reposted"
    const hasTime = a => [...a.querySelectorAll('a[id$="-time"], a[href*="/status/"] time')].some(e => e.closest('article') === a);
    const art = hasTime(outer) ? outer : ([...outer.querySelectorAll('article')].find(hasTime) || outer);
    const own = sel => [...art.querySelectorAll(sel)].filter(e => e.closest('article') === art);
    const one = sel => own(sel)[0] || null;
    let a = one('a[id$="-time"][href*="/status/"]'), time = '';
    if (!a) {
      const t = one('a[href*="/status/"] time');
      if (t) { a = t.closest('a'); time = t.getAttribute('datetime') || ''; }
    }
    if (!a) continue;
    const m = (a.getAttribute('href') || '').match(/^\/([^\/]+)\/status\/(\d+)/);
    if (!m) continue;
    if (!time) {   // the new page shows "3h" or "Dec 19"; the post's id holds its exact time
      try { time = new Date(Number(BigInt(m[2]) >> 22n) + 1288834974657).toISOString(); } catch (e) {}
    }
    const sc = one('[id$="-social"]') || one('[data-testid="socialContext"]')
            || [...outer.querySelectorAll('[id$="-social"]')].find(e => !e.closest('article') || e.closest('article') === outer);
    const btn = act => one(`[data-engagement-action="${act}"] button`) || one(`button[data-engagement-action="${act}"]`);
    const pressed = b => !!b && b.getAttribute('aria-pressed') === 'true';
    const likeBtn = btn('like') || one('[data-testid="like"],[data-testid="unlike"]');
    let likes = 0;
    if (likeBtn) {
      const d = (likeBtn.getAttribute('aria-label') || '').match(/(\d[\d.,]*)\s*([KkMm]?)/);
      if (d) {
        const mult = {k: 1e3, m: 1e6}[d[2].toLowerCase()] || 1;
        likes = mult > 1 ? Math.round(parseFloat(d[1].replace(',', '.')) * mult) : parseInt(d[1].replace(/[^\d]/g, ''), 10) || 0;
      }
    }
    const txt = one('[id$="-text"]') || one('[data-testid="tweetText"]');
    out.push({
      href: m[0], author: m[1], id: m[2], time,
      social: sc ? sc.innerText : '',
      likes,
      text: txt ? txt.innerText : '',
      isReply: !!one('[id$="-reply"]') || !!own('div').find(d => /^(Replying to|Em resposta a|En respuesta a)/.test(d.innerText || '')),
      hasUnretweet: pressed(btn('retweet')) || !!one('[data-testid="unretweet"]'),
      hasUnlike: pressed(btn('like')) || !!one('[data-testid="unlike"]'),
      hasUnbookmark: pressed(btn('bookmark')) || !!one('[data-testid="removeBookmark"]'),
    });
  }
  return out;
}
"""
UNFOLLOW_LABEL = r"^(Unfollow|Deixar de seguir|Dejar de seguir|Ne plus suivre|Entfolgen|Smetti di seguire|Ontvolgen) @"
FOLLOW_LABEL = r"^(Follow|Seguir|Suivre|Folgen|Segui|Volgen)( back| de volta| también| en retour)? @"
USERS_JS = r"""
() => {
  const UNF = /""" + UNFOLLOW_LABEL + r"""/i, FOL = /""" + FOLLOW_LABEL + r"""/i;
  const fromCell = (c, handle, btn, following) => {
    const nameEl = c.querySelector('a[href^="/"] div[dir="auto"], a[href^="/"] span');
    const img = c.querySelector('img[src*="profile_images"]');
    const texts = [...c.querySelectorAll('div[dir="auto"]')].filter(d => !d.closest('a'));
    const bio = texts.length ? texts[texts.length - 1].innerText.trim() : '';
    return {handle, testid: btn ? 'cell:' + handle : '', following,
            verified: !!c.querySelector('[data-testid="icon-verified"], [aria-label="Verified account"], [aria-label="Conta verificada"], [aria-label="Cuenta verificada"]'),
            followsYou: !!c.querySelector('[data-testid="userFollowIndicator"]')
                        || [...c.querySelectorAll('div,span')].some(e => !e.children.length && /^(Follows you|Segue você|Te sigue|Vous suit|Folgt dir|Ti segue|Volgt jou)$/i.test(e.innerText.trim())),
            name: nameEl ? nameEl.innerText.trim() : '', avatar: img ? img.src : '',
            defaultAvatar: !img || /default_profile/.test(img.src), bio};
  };
  const out = [];
  for (const c of document.querySelectorAll('li [role="link"][data-href]')) {            // new page
    const m = (c.getAttribute('data-href') || '').match(/^\/(\w{1,15})$/);
    if (!m) continue;
    const btn = [...c.querySelectorAll('button[aria-label]')].find(b => UNF.test(b.getAttribute('aria-label')) || FOL.test(b.getAttribute('aria-label')));
    out.push(fromCell(c, m[1], btn, !!btn && UNF.test(btn.getAttribute('aria-label'))));
  }
  for (const c of document.querySelectorAll('[data-testid="UserCell"]')) {                // old page
    const btn = c.querySelector('button[data-testid$="-unfollow"], button[data-testid$="-follow"]');
    const link = [...c.querySelectorAll('a[href^="/"]')].map(a => a.getAttribute('href')).find(h => /^\/[A-Za-z0-9_]+$/.test(h));
    if (!link || !btn) continue;
    const u = fromCell(c, link.slice(1), btn, btn.getAttribute('data-testid').endsWith('-unfollow'));
    u.testid = btn.getAttribute('data-testid');
    u.bio = c.innerText.split('\n').map(l => l.trim()).filter(l => l && l !== u.name && l !== '@' + u.handle
      && !/^(Follows you|Segue você|Te sigue|Following|Seguindo|Follow|Seguir|Click to Follow.*)$/i.test(l)).join(' ');
    out.push(u);
  }
  return out.filter(u => u.handle && u.testid);
}
"""


def popup_button(page, pattern):
    """A confirm button inside X's dialog (new page) or its old confirmation sheet."""
    return page.locator('[data-testid="confirmationSheetConfirm"]').or_(
        page.locator('[role="dialog"], [role="alertdialog"]').get_by_role("button", name=pattern)).first


def do_unfollow(page, u):
    """Click "Following" on one account in the list, then "Unfollow" in X's confirmation."""
    words = re.compile(r"^\s*(Unfollow|Deixar de seguir|Dejar de seguir|Ne plus suivre|Entfolgen|Smetti di seguire|Ontvolgen)\s*$", re.I)
    if u["testid"].startswith("cell:"):
        h = u["handle"]
        btn = page.locator(f'li [role="link"][data-href="/{h}"] button[aria-label$="@{h}"]').first
        if not re.match(UNFOLLOW_LABEL, btn.get_attribute("aria-label", timeout=10000) or "", re.I):
            return "not-following"
    else:
        btn = page.locator(f'button[data-testid="{u["testid"]}"]').first
    btn.scroll_into_view_if_needed(timeout=10000)
    time.sleep(random.uniform(0.6, 1.5))
    btn.click(timeout=10000)
    popup_button(page, words).click(timeout=10000)
    end = time.time() + 15
    while time.time() < end:      # the button turns into "Follow" once X has done it
        time.sleep(0.5)
        if u["testid"].startswith("cell:"):
            label = btn.get_attribute("aria-label", timeout=3000) if btn.count() else ""
            if not re.match(UNFOLLOW_LABEL, label or "", re.I):
                return "ok"
        elif page.locator(f'button[data-testid="{u["testid"][: -len("-unfollow")]}-follow"]').count():
            return "ok"
    raise PWTimeout("X didn't confirm the unfollow")


def article_locator(page, href):
    return page.locator(f'article:not(article article):has(a[id$="-time"][href="{href}"]), '
                        f'article[data-testid="tweet"]:has(a[href="{href}"] time)').first


def status_article(page, tid):
    """The post itself on its own page (not the replies under it)."""
    return page.locator(f'article:not(article article):has(a[href$="/status/{tid}"]), '
                        f'article[data-testid="tweet"]:has(a[href$="/status/{tid}"] time)').first


def check_for_errors(page):
    """Raise RateLimited if X is showing an error / throttle message."""
    try:
        toast = page.locator('[data-testid="toast"], [role="alert"], [role="status"]')
        if toast.count():
            text = toast.first.inner_text(timeout=1000).lower()
            if any(w in text for w in ("wrong", "limit", "try again", "errado", "límite", "tente")):
                raise RateLimited(text.strip())
    except PWTimeout:
        pass
    body = page.locator("body").inner_text(timeout=5000).lower()
    if "rate limit" in body or "something went wrong. try reloading" in body:
        raise RateLimited("page error")


# --------------------------------------------------------------------------- actions

MORE_JS = r"""
outer => {   // mark the post's own "More" (…) button: the first menu button that isn't a repost/share button
  const hasTime = a => [...a.querySelectorAll('a[id$="-time"], a[href*="/status/"] time')].some(e => e.closest('article') === a);
  const art = hasTime(outer) ? outer : ([...outer.querySelectorAll('article')].find(hasTime) || outer);
  const b = [...art.querySelectorAll('[data-testid="caret"], button[aria-haspopup="menu"]')]
    .find(e => e.closest('article') === art && !e.closest('[data-engagement-action]') && !e.hasAttribute('data-engagement-action'));
  if (b) b.setAttribute('data-qax-more', '1');
  return !!b;
}
"""


def open_delete(page, art, cfg):
    """Open the post's menu, pick Delete and confirm. False if the menu has no Delete."""
    words = re.compile(rf"^\s*({'|'.join(re.escape(w) for w in cfg['delete_words'])})\s*$", re.I)
    art.scroll_into_view_if_needed(timeout=10000)
    time.sleep(random.uniform(0.6, 1.5))
    if not art.evaluate(MORE_JS):
        raise PWError("post menu button not found")
    art.locator('[data-qax-more]').first.click(timeout=10000)
    item = page.locator('[role="menuitem"]', has_text=words).first
    try:
        item.wait_for(timeout=8000)
    except PWTimeout:
        page.keyboard.press("Escape")
        return False
    time.sleep(random.uniform(0.4, 1.0))
    item.click()
    try:
        popup_button(page, words).click(timeout=10000)
    except PWTimeout:
        if art.count():          # no confirmation and still there: it didn't work
            raise
    return True


def do_delete(page, art, cfg):
    if not open_delete(page, art, cfg):
        return "no-delete-option"
    art.wait_for(state="detached", timeout=15000)
    return "ok"


def do_delete_on_status(page, art, cfg, tid):
    """Delete the focal post on its own page. X may navigate away afterwards, so accept either signal."""
    if not open_delete(page, art, cfg):
        return "no-delete-option"
    end = time.time() + 15
    while time.time() < end:
        time.sleep(1)
        if f"/status/{tid}" not in page.url or art.count() == 0:
            return "ok"
    safe_goto(page, page.url)          # still on screen? reload and look again
    time.sleep(4)
    return "ok" if art.count() == 0 else "still-there"


def toggle_off(page, art, action, old_on, old_off):
    """Un-press a like / repost / bookmark button and wait until X shows it un-pressed."""
    art.scroll_into_view_if_needed(timeout=10000)
    time.sleep(random.uniform(0.6, 1.5))
    new_on = f'[data-engagement-action="{action}"] button[aria-pressed="true"], button[data-engagement-action="{action}"][aria-pressed="true"]'
    new_off = new_on.replace('"true"', '"false"')
    art.locator(f'{new_on}, [data-testid="{old_on}"]').first.click(timeout=10000)
    return art.locator(f'{new_off}, [data-testid="{old_off}"]').first


def do_unretweet(page, art):
    off = toggle_off(page, art, "retweet", "unretweet", "retweet")
    undo = re.compile(r"^\s*(Undo repost|Desfazer repost|Deshacer repost|Undo retweet|Desfazer retweet|Annuler le repost)\s*$", re.I)
    page.locator('[data-testid="unretweetConfirm"]').or_(page.locator('[role="menuitem"]', has_text=undo)).first.click(timeout=10000)
    off.wait_for(timeout=15000)
    return "ok"


def do_unbookmark(page, art):
    toggle_off(page, art, "bookmark", "removeBookmark", "bookmark").wait_for(timeout=15000)
    return "ok"


def is_ghost(u):
    """Looks like a bot or an abandoned account: default photo, or no bio and a name ending in lots of digits."""
    if u.get("verified"):
        return False
    return u.get("defaultAvatar") or (not u.get("bio") and bool(re.search(r"\d{6,}$", u["handle"])))


def do_unlike(page, art):
    toggle_off(page, art, "like", "unlike", "like").wait_for(timeout=15000)
    return "ok"


# --------------------------------------------------------------------------- cleaner

class Cleaner:
    def __init__(self, page, cfg, state, dry_run, limit=0):
        self.page, self.cfg, self.state, self.dry = page, cfg, state, dry_run
        self.limit = limit
        self.handle = cfg["handle"].lower()
        days = cfg["older_than_days"]
        self.cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)) if days else None
        self.seen = set()           # keys looked at this session (incl. kept ones)
        self.acted = 0              # actions this session
        self.next_break = random.randint(*cfg["long_break_every"])
        self.fail_streak = 0
        self.kept_logged = set()
        self.account_noted = False
        self.total = None          # known only in archive mode
        self.processed = 0         # archive items looked at (removed, gone or skipped)
        self.started = time.time()
        self.progress()

    def progress(self):
        try:
            RUN_STATUS_FILE.write_text(json.dumps({
                "started": self.started, "updated": time.time(), "dry": self.dry, "done": self.acted,
                "processed": self.processed, "total": self.total, "limit": self.limit}), encoding="utf-8")
        except OSError:
            pass

    def goto(self, url, wait=(3, 5)):
        """Open a page; stop if the session is gone; note the profile photo once."""
        safe_goto(self.page, url)
        time.sleep(random.uniform(*wait))
        if is_logged_out(self.page):
            save_account(self.cfg["handle"], logged_in=False)
            log("You're logged out. Log in again from the panel (\"Entrar no X\").")
            sys.exit(1)
        if not self.account_noted:
            self.account_noted = True
            avatar = read_avatar(self.page)
            if avatar:
                save_account(self.cfg["handle"], avatar=avatar, logged_in=True)

    # ---------- filtering
    def classify(self, it, mode):
        """Return (kind, reason_to_keep_or_None)."""
        cfg = self.cfg
        if mode == "likes":
            kind = "like"
            if not it["hasUnlike"]:
                return kind, "not liked"
        elif mode == "bookmarks":
            kind = "bookmark"
            if not it["hasUnbookmark"]:
                return kind, "not bookmarked"
        elif it["hasUnretweet"] and it["social"] and (mode == "reposts" or it["author"].lower() != self.handle):
            kind = "repost"
            if not cfg["undo_reposts"]:
                return kind, "reposts disabled"
        elif it["author"].lower() != self.handle or mode == "reposts":
            return "other", "not yours"
        else:
            # Each profile tab holds one kind; the "Replying to" text is unreliable, so trust the tab.
            if mode == "posts":
                kind = "post"
            elif mode == "replies":
                kind = "reply"
            else:
                kind = "reply" if it["isReply"] else "post"
            if kind == "post" and not cfg["delete_posts"]:
                return kind, "posts disabled"
            if kind == "reply" and not cfg["delete_replies"]:
                return kind, "replies disabled"
            if cfg["keep_pinned"] and any(w.lower() in it["social"].lower() for w in cfg["pinned_words"]):
                return kind, "pinned"
            if cfg["keep_if_likes_at_least"] and it["likes"] >= cfg["keep_if_likes_at_least"]:
                return kind, f"{it['likes']} likes"
            if it["id"] in [str(x) for x in cfg["keep_ids"]]:
                return kind, "in keep_ids"
            low = fold(it["text"])
            if any(fold(k) in low for k in cfg["keep_keywords"]):
                return kind, "keyword"
        words = only_words(cfg)
        if words and not any(fold(w) in fold(it["text"]) for w in words):
            return kind, "no keyword"
        if self.cutoff and it["time"] and kind not in ("like", "bookmark"):
            when = dt.datetime.fromisoformat(it["time"].replace("Z", "+00:00"))
            if when > self.cutoff:
                return kind, "too recent"
        if kind not in ("like", "bookmark"):   # their date is the post's date, not when you liked/saved it
            reason = date_reason(cfg, it["time"])
            if reason:
                return kind, reason
        return kind, None

    # ---------- pacing
    def pause(self):
        lo, hi = self.cfg["min_delay_seconds"], self.cfg["max_delay_seconds"]
        if self.dry:
            lo, hi = 0.3, 0.8
        time.sleep(random.uniform(lo, hi))
        if self.dry:
            return
        if self.acted >= self.next_break:
            mins = random.uniform(*self.cfg["long_break_minutes"])
            log(f"Taking a {mins:.1f} minute break...")
            time.sleep(mins * 60)
            self.next_break = self.acted + random.randint(*self.cfg["long_break_every"])

    def wait_for_daily_cap(self):
        cap = self.cfg["daily_cap"]
        if self.dry or not cap or self.state.today_count() < cap:
            return
        if self.cfg["on_daily_cap"] == "stop":
            log(f"Daily cap of {cap} reached. Stopping.")
            sys.exit(0)
        tomorrow = dt.datetime.combine(dt.date.today() + dt.timedelta(days=1), dt.time(0, random.randint(5, 50)))
        secs = (tomorrow - dt.datetime.now()).total_seconds()
        log(f"Daily cap of {cap} reached. Sleeping until {tomorrow:%Y-%m-%d %H:%M}.")
        time.sleep(max(60, secs))

    def backoff(self, reason):
        self.fail_streak += 1
        mins = min(5 * 2 ** (self.fail_streak - 1), 120) * random.uniform(0.9, 1.2)
        log(f"Problem ({reason}). Backing off for {mins:.0f} minutes (attempt {self.fail_streak}).")
        time.sleep(mins * 60)
        try:
            self.page.reload(wait_until="domcontentloaded")
            time.sleep(4)
        except PWError:
            pass

    def check_limit(self):
        if self.limit and self.acted >= self.limit:
            verb = "would be removed" if self.dry else "removed"
            log(f"Limit reached: {self.acted} items {verb}. Stopping. Run again to continue.")
            sys.exit(0)

    # ---------- one action
    def act(self, it, kind):
        key = f"{kind}:{it['id']}"
        when = (it["time"] or "")[:10]
        preview = (it["text"] or "").replace("\n", " ")[:60]
        if self.dry:
            log(f"[dry-run] would remove {kind} {it['id']} ({when}) {preview!r}")
            self.seen.add(key)
            self.acted += 1
            self.progress()
            self.check_limit()
            return
        self.wait_for_daily_cap()
        art = article_locator(self.page, it["href"])
        try:
            if kind == "repost":
                res = do_unretweet(self.page, art)
            elif kind == "like":
                res = do_unlike(self.page, art)
            elif kind == "bookmark":
                res = do_unbookmark(self.page, art)
            else:
                res = do_delete(self.page, art, self.cfg)
        except (PWTimeout, PWError) as e:
            self.seen.add(key)  # don't hammer the same item; retried on next run
            check_for_errors(self.page)
            raise RateLimited(f"action did not complete: {str(e).splitlines()[0][:120]}")
        if res != "ok":
            log(f"Skipped {kind} {it['id']}: {res}")
            self.seen.add(key)
            return
        self.state.record(key, {**it, "kind": kind})
        self.seen.add(key)
        self.acted += 1
        self.fail_streak = 0
        log(f"Removed {kind} {it['id']} ({when}) {preview!r}  "
            f"[today {self.state.today_count()}, total {self.state.account_total()}]")
        self.progress()
        self.check_limit()

    # ---------- scanning a timeline
    def scan(self, url, mode, max_stalls=10):
        """Scroll a timeline, acting on eligible items. Returns oldest date seen (ISO) or ''."""
        log(f"Opening {url}")
        self.goto(url)
        stalls, oldest = 0, ""
        while stalls < max_stalls:
            try:
                items = self.page.evaluate(EXTRACT_JS)
            except PWError:
                items = []
            new_seen = False
            target = None
            for it in items:
                kind, keep = self.classify(it, mode)
                key = f"{kind}:{it['id']}"
                if it["time"] and it["author"].lower() == self.handle and (not oldest or it["time"] < oldest):
                    oldest = it["time"]
                if key in self.seen or self.state.is_done(key):
                    continue
                if keep:
                    self.seen.add(key)
                    new_seen = True
                    if keep not in ("not yours", "too recent", "no keyword", "outside dates", "no date") and key not in self.kept_logged:
                        log(f"Keeping {kind} {it['id']} ({keep})")
                        self.kept_logged.add(key)
                    continue
                target = (it, kind)
                break
            if target:
                stalls = 0
                try:
                    self.act(*target)
                except RateLimited as e:
                    self.backoff(str(e))
                    continue
                self.pause()
                continue
            # nothing to do on screen: scroll for more
            before = self.page.evaluate("document.scrollingElement.scrollTop")
            self.page.mouse.wheel(0, random.randint(1800, 3000))
            time.sleep(random.uniform(1.5, 3.0))
            after = self.page.evaluate("document.scrollingElement.scrollTop")
            if new_seen or after > before + 50:
                stalls = 0 if new_seen else stalls + 0.5
            else:
                stalls += 1
                if stalls in (4, 7):   # nudge X into loading more
                    self.page.mouse.wheel(0, -1200)
                    time.sleep(random.uniform(2, 4))
        return oldest

    # ---------- unfollow
    def unfollow_all(self, who="all", max_stalls=10):
        """who: "all", "unverified" (keep verified accounts), "nonfollowers" (keep who follows you)
        or "ghosts" (only accounts that look like bots; they can keep following you)."""
        h = self.cfg["handle"]
        keep = {k.lower().lstrip("@") for k in self.cfg.get("keep_following", [])}
        url = f"{BASE_URL}/{h}/following"
        log(f"Opening {url}")
        self.goto(url)
        stalls = 0
        while stalls < max_stalls:
            try:
                users = self.page.evaluate(USERS_JS)
            except PWError:
                users = []
            target, new_seen = None, False
            for u in users:
                key = f"follow:{u['handle'].lower()}"
                if key in self.seen:
                    continue
                if not u["following"] or (who == "unverified" and u["verified"]) \
                        or (who == "nonfollowers" and u["followsYou"]) or (who == "ghosts" and not is_ghost(u)):
                    self.seen.add(key)
                    new_seen = True
                    continue
                if u["handle"].lower() in keep:
                    log(f"Keeping @{u['handle']} (in keep_following)")
                    self.seen.add(key)
                    new_seen = True
                    continue
                target = u
                break
            if target:
                stalls = 0
                key = f"follow:{target['handle'].lower()}"
                self.seen.add(key)
                if self.dry:
                    log(f"[dry-run] would unfollow @{target['handle']}")
                    self.acted += 1
                    self.progress()
                    self.check_limit()
                    self.pause()
                    continue
                self.wait_for_daily_cap()
                try:
                    res = do_unfollow(self.page, target)
                except (PWTimeout, PWError) as e:
                    try:
                        check_for_errors(self.page)
                        self.backoff(f"unfollow did not complete: {str(e).splitlines()[0][:120]}")
                    except RateLimited as r:
                        self.backoff(str(r))
                    continue
                if res != "ok":
                    log(f"Skipped @{target['handle']}: {res}")
                    continue
                self.state.record(key, {"kind": "follow", "time": "", "text": "@" + target["handle"]})
                self.acted += 1
                self.fail_streak = 0
                log(f"Unfollowed @{target['handle']}  "
                    f"[today {self.state.today_count()}, this session {self.acted}]")
                self.progress()
                self.check_limit()
                self.pause()
                continue
            before = self.page.evaluate("document.scrollingElement.scrollTop")
            self.page.mouse.wheel(0, random.randint(1800, 3000))
            time.sleep(random.uniform(1.5, 3.0))
            after = self.page.evaluate("document.scrollingElement.scrollTop")
            if new_seen or after > before + 50:
                stalls = 0 if new_seen else stalls + 0.5
            else:
                stalls += 1
        verb = "would be unfollowed" if self.dry else "unfollowed"
        log(f"Finished. {self.acted} accounts {verb} this session.")
        if not self.dry and self.acted:
            log("X sometimes hides part of the list; run the command again later to catch any left.")

    # ---------- who doesn't follow you back (only reads, changes nothing)
    def list_nonfollowers(self, max_stalls=10):
        h = self.cfg["handle"]
        self.goto(f"{BASE_URL}/{h}/following")
        log("Reading the list of accounts you follow (nothing is changed)...")
        found, checked, stalls = {}, set(), 0

        def write():
            NONFOLLOWERS_FILE.write_text(json.dumps({
                "handle": h, "at": dt.datetime.now().isoformat(timespec="seconds"),
                "checked": len(checked), "users": list(found.values())}, ensure_ascii=False), encoding="utf-8")

        while stalls < max_stalls:
            try:
                users = self.page.evaluate(USERS_JS)
            except PWError:
                users = []
            new = False
            for u in users:
                k = u["handle"].lower()
                if k in checked or not u["following"]:
                    continue
                checked.add(k)
                new = True
                if not u["followsYou"]:
                    found[k] = {"handle": u["handle"], "name": u["name"], "verified": u["verified"],
                                "avatar": u["avatar"]}
            if new and len(checked) % 50 < 10:
                log(f"Checked {len(checked)} accounts, {len(found)} don't follow you back so far...")
                write()
            before = self.page.evaluate("document.scrollingElement.scrollTop")
            self.page.mouse.wheel(0, random.randint(1500, 2500))
            time.sleep(random.uniform(1.2, 2.5))
            after = self.page.evaluate("document.scrollingElement.scrollTop")
            stalls = 0 if (new or after > before + 50) else stalls + 1
        write()
        log(f"Done: {len(found)} of the {len(checked)} accounts you follow don't follow you back.")

    # ---------- who stopped following you (only reads, changes nothing)
    def followers_snapshot(self, max_stalls=10):
        h = self.cfg["handle"]
        self.goto(f"{BASE_URL}/{h}/followers")
        log("Reading your followers (nothing is changed)...")
        seen, stalls = {}, 0
        while stalls < max_stalls:
            try:
                users = self.page.evaluate(USERS_JS)
            except PWError:
                users = []
            new = False
            for u in users:
                k = u["handle"].lower()
                if k not in seen and k != h.lower():
                    seen[k] = {"handle": u["handle"], "name": u["name"], "avatar": u["avatar"], "verified": u["verified"]}
                    new = True
            if new and len(seen) % 100 < 10:
                log(f"Read {len(seen)} followers so far...")
            before = self.page.evaluate("document.scrollingElement.scrollTop")
            self.page.mouse.wheel(0, random.randint(1500, 2500))
            time.sleep(random.uniform(1.2, 2.5))
            after = self.page.evaluate("document.scrollingElement.scrollTop")
            stalls = 0 if (new or after > before + 50) else stalls + 1
        data = _read_json(FOLLOWERS_FILE, {})
        if (data.get("handle") or "").lower() != h.lower():
            data = {}
        prev = data.get("users", {})
        now = dt.datetime.now().isoformat(timespec="seconds")
        if not seen:
            log("Couldn't read any follower. Nothing saved.")
            return
        if prev and len(seen) < 0.9 * len(prev):
            log(f"Read only {len(seen)} followers, the last time there were {len(prev)}. X probably stopped "
                "loading the list halfway, so this time doesn't count. Try again later.")
            return
        lost = [prev[k] for k in prev if k not in seen]
        gained = [seen[k] for k in seen if k not in prev]
        history = data.get("history", [])
        if prev:
            history.insert(0, {"at": now, "since": data.get("at", ""), "lost": lost, "gained": len(gained)})
        FOLLOWERS_FILE.write_text(json.dumps({"handle": h, "at": now, "count": len(seen), "users": seen,
                                              "history": history[:20]}, ensure_ascii=False), encoding="utf-8")
        if prev:
            log(f"Done: {len(seen)} followers. Since {data.get('at', '')[:16].replace('T', ' ')}: "
                f"{len(lost)} stopped following you, {len(gained)} new.")
        else:
            log(f"Done: {len(seen)} followers saved. Next time I'll show who stopped following you.")

    # ---------- archive mode
    def find_pinned(self):
        self.goto(f"{BASE_URL}/{self.cfg['handle']}", wait=(4, 6))
        for it in self.page.evaluate(EXTRACT_JS):
            if any(w.lower() in it["social"].lower() for w in self.cfg["pinned_words"]):
                return it["id"]
        return ""

    def remove_by_id(self, it):
        """Open one post by its link and delete it (or undo the repost)."""
        kind, tid = it["kind"], it["id"]
        self.goto(f"{BASE_URL}/{self.cfg['handle']}/status/{tid}", wait=(2.5, 4))
        try:
            self.page.locator('article').first.wait_for(timeout=15000)
        except PWTimeout:
            body = self.page.locator("body").inner_text(timeout=5000).lower()
            if any(s in body for s in ("doesn't exist", "doesn’t exist", "was deleted", "unavailable",
                                       "não existe", "foi excluído", "indisponível")):
                return "gone"
            check_for_errors(self.page)
            raise RateLimited("post page did not load")
        if kind == "repost":
            m = re.search(r"/status/(\d+)", self.page.url)   # a retweet's link opens the original post
            art = status_article(self.page, m.group(1) if m else tid)
            if not art.count() or not art.locator('[data-testid="unretweet"], [data-engagement-action="retweet"] button[aria-pressed="true"]').count():
                return "gone"
            return do_unretweet(self.page, art)
        art = status_article(self.page, tid)
        if not art.count():
            return "gone"
        return do_delete_on_status(self.page, art, self.cfg, tid)

    def run_archive(self):
        data = load_archive()
        if not data:
            log("No archive loaded yet. Load your X data archive (.zip) in the panel first.")
            return
        pinned = self.find_pinned() if self.cfg["keep_pinned"] and self.cfg["delete_posts"] else ""
        if pinned:
            log(f"Keeping pinned post {pinned}")
        todo, c = archive_plan(self.cfg, self.state.data, data["items"], pinned)
        log(f"Archive: {c['total']} items ({c.get('post', 0)} posts, {c.get('reply', 0)} replies, "
            f"{c.get('repost', 0)} reposts). {c['match']} match your settings, {c['handled']} already handled, "
            f"{c['todo']} to go.")
        self.total = min(len(todo), self.limit) if self.limit else len(todo)
        self.progress()
        for it in todo:
            self.processed += 1
            kind = it["kind"]
            item = {**it, "time": it["date"]}
            when, preview = it["date"][:10], it["text"].replace("\n", " ")[:60]
            if self.dry:
                log(f"[dry-run] would remove {kind} {it['id']} ({when}) {preview!r}")
                self.acted += 1
                self.progress()
                self.check_limit()
                continue
            self.wait_for_daily_cap()
            for attempt in range(3):
                try:
                    res = self.remove_by_id(it)
                    break
                except (PWTimeout, PWError, RateLimited) as e:
                    if not isinstance(e, RateLimited):
                        try:
                            check_for_errors(self.page)
                        except RateLimited as r:
                            e = r
                    self.backoff(str(e).splitlines()[0][:120])
            else:
                log(f"Skipped {kind} {it['id']}: kept failing, will retry on the next run")
                continue
            if res == "gone":
                self.state.data.setdefault("gone", {})[it["id"]] = kind
                self.state.save()
                log(f"Already gone: {kind} {it['id']} ({when})")
                self.progress()
                time.sleep(random.uniform(2, 4))
                continue
            if res != "ok":
                log(f"Skipped {kind} {it['id']}: {res}")
                continue
            self.state.record(f"{kind}:{it['id']}", {**item, "kind": kind})
            self.acted += 1
            self.fail_streak = 0
            log(f"Removed {kind} {it['id']} ({when}) {preview!r}  "
                f"[today {self.state.today_count()}, total {self.state.account_total()}]")
            self.progress()
            self.check_limit()
            self.pause()

    # ---------- whole run
    def run(self):
        h = self.cfg["handle"]
        if self.cfg.get("source") == "archive":
            self.run_archive()
            if self.cfg["remove_likes"]:
                self.scan(f"{BASE_URL}/{h}/likes", "likes")
            if self.cfg.get("remove_bookmarks"):
                self.scan(f"{BASE_URL}/i/bookmarks", "bookmarks")
            verb = "would be removed" if self.dry else "removed"
            log(f"Finished. {self.acted} items {verb} this session; {self.state.account_total()} removed in total.")
            return
        if (self.cfg["delete_posts"] or self.cfg["delete_replies"]) and self.cfg["use_search"]:
            # Search jumps directly to old posts so we don't scroll past years of recent ones.
            until = (self.cutoff.date() if self.cutoff else dt.date.today()) + dt.timedelta(days=1)
            only = _date_range(self.cfg, "only_between")
            since = ""
            if only:
                if only[1]:
                    until = min(until, only[1] + dt.timedelta(days=2))   # +2: X dates are UTC
                if only[0]:
                    since = f" since:{(only[0] - dt.timedelta(days=1)).isoformat()}"
            while True:
                words = only_words(self.cfg)
                terms = " OR ".join(f'"{w}"' if " " in w else w for w in words)
                q = f"from:{h} " + (f"({terms}) " if words else "") + f"until:{until.isoformat()}" + since
                url = f"{BASE_URL}/search?q={urllib.parse.quote(q)}&src=typed_query&f=live"
                oldest = self.scan(url, "search")
                if not oldest:
                    break
                new_until = dt.date.fromisoformat(oldest[:10]) + dt.timedelta(days=1)
                if new_until >= until:
                    break
                until = new_until
        # X splits the profile into tabs: Posts (/handle), Replies (/with_replies), Reposts (/reposts).
        if self.cfg["delete_posts"]:
            self.scan(f"{BASE_URL}/{h}", "posts")
        if self.cfg["delete_replies"]:
            self.scan(f"{BASE_URL}/{h}/with_replies", "replies")
        if self.cfg["undo_reposts"]:
            self.scan(f"{BASE_URL}/{h}/reposts", "reposts")
        if self.cfg["remove_likes"]:
            self.scan(f"{BASE_URL}/{h}/likes", "likes")
        if self.cfg.get("remove_bookmarks"):
            self.scan(f"{BASE_URL}/i/bookmarks", "bookmarks")
        verb = "would be removed" if self.dry else "removed"
        log(f"Finished. {self.acted} items {verb} this session; {self.state.account_total()} removed in total.")


# --------------------------------------------------------------------------- commands

def check_login(cfg, profile=None):
    """Open the saved session for a moment and read the logged-in handle.
    (Always a visible window: X refuses headless Chrome.)"""
    profile = profile or profile_for(cfg["handle"])
    with sync_playwright() as pw:
        ctx = open_browser(pw, cfg, headless=False, profile=profile)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            safe_goto(page, f"{BASE_URL}/home")
            handle = "" if is_logged_out(page) else detect_handle(page)
            if handle:
                save_account(handle, profile=profile, avatar=read_avatar(page), logged_in=True)
            return handle
        except PWError:
            return ""
        finally:
            ctx.close()


def cmd_login(cfg, new=False):
    """Log in using a NORMAL Chrome window (no automation), so passkeys, 2FA codes and
    security keys work. new=True logs another account into its own, fresh Chrome profile."""
    chrome = find_chrome()
    if not chrome:
        return cmd_login_automated(cfg)
    close_profile_chrome()
    if new:
        PROFILES_DIR.mkdir(exist_ok=True)
        profile = PROFILES_DIR / f"conta-{dt.datetime.now():%Y%m%d-%H%M%S}"
    else:
        profile = profile_for(cfg["handle"])
    profile.mkdir(parents=True, exist_ok=True)
    log("Opening Chrome. Log in to X there (passkey, 2FA code and security key all work).")
    log("When you can see your home timeline, CLOSE that Chrome window to finish.")
    started = time.time()
    subprocess.run([chrome, f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
                    "--new-window", f"{BASE_URL}/login"])
    if time.time() - started < 5:
        # Chrome handed the window to an instance already using this profile; wait for it instead.
        while profile_chrome_pids():
            time.sleep(2)
    log("Chrome closed. Checking the login...")
    handle = check_login(cfg, profile)
    if not handle:
        if new:
            shutil.rmtree(profile, ignore_errors=True)
        log("Couldn't confirm the login. Click \"Entrar no X\" and try again.")
        sys.exit(1)
    save_config_value("handle", handle)
    log(f"Logged in as @{handle}. Session saved.")


def end_x_session(cfg):
    """Press "Log out" on X. True when X dropped the session (or there was none)."""
    with sync_playwright() as pw:
        ctx = open_browser(pw, cfg)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            if not has_session(page):
                return True
            safe_goto(page, f"{BASE_URL}/logout")
            confirm = page.locator('[data-testid="confirmationSheetConfirm"]').or_(
                page.get_by_role("button", name=re.compile(r"^\s*(log out|sair)\s*$", re.I))).first
            confirm.click(timeout=15000)
            for _ in range(20):
                if not has_session(page):
                    return True
                page.wait_for_timeout(500)
            return False
        finally:
            try:
                ctx.close()
            except PWError:
                pass


def erase_profile(profile):
    """Delete an account's Chrome folder: cookies, site data, everything that keeps it logged in."""
    profile, base = Path(profile).resolve(), DATA_DIR.resolve()
    if profile != PROFILE_DIR.resolve() and profile.parent != PROFILES_DIR.resolve():
        raise ValueError(f"not a profile folder of this tool: {profile.relative_to(base) if base in profile.parents else profile.name}")
    close_profile_chrome()
    for _ in range(10):      # Chrome may take a moment to let go of its files
        shutil.rmtree(profile, ignore_errors=True)
        if not profile.exists():
            return True
        time.sleep(1)
    return False


def forget_account(handle):
    """Take the account off the list and select another logged-in one, if any."""
    data = load_accounts()
    data.pop(handle.lower(), None)
    ACCOUNTS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    if (_read_json(ACCOUNT_FILE, {}).get("handle") or "").lower() == handle.lower():
        ACCOUNT_FILE.unlink(missing_ok=True)
    other = next((a["handle"] for a in data.values() if a.get("logged_in")), "")
    save_config_value("handle", other)
    return other


def cmd_logout(cfg):
    """End the session on X, then erase this account's login here and take it off the list.
    The local part always happens, even if X's page fails or its window gets closed."""
    handle = cfg["handle"]
    if not handle:
        sys.exit("No account selected.")
    profile = profile_for(handle)
    log(f"Logging out of @{handle}...")
    ended = True
    if profile.exists() and load_accounts().get(handle.lower(), {}).get("logged_in") is not False:
        try:
            ended = end_x_session(cfg)
        except Exception as e:      # whatever happens on X's page, the local login still has to go
            ended = False
            log(f"X's logout page didn't work ({(str(e).splitlines() or ['?'])[0][:80]}). Erasing the login here anyway.")
    if not erase_profile(profile):
        save_account(handle, logged_in=False, avatar="")
        log("Error: some login files are in use and couldn't be erased. Close the Chrome window this program opened and try again.")
        sys.exit(1)
    other = forget_account(handle)
    log(f"Logged out. @{handle}'s login was erased from this computer." + (f" Now on @{other}." if other else ""))
    if not ended:
        log("X didn't confirm it ended the session. To end it there too: X > Settings > Security > Apps and sessions > Sessions.")


def cmd_login_automated(cfg):
    with sync_playwright() as pw:
        ctx = open_browser(pw, cfg, headless=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        safe_goto(page, f"{BASE_URL}/login")
        print("\nA browser window opened. Log in to X there (including any 2FA).")
        input("When you can see your home timeline, come back here and press Enter... ")
        safe_goto(page, f"{BASE_URL}/home")
        handle = detect_handle(page)
        ctx.close()
    if not handle:
        log("Couldn't confirm the login. Try again, or set \"handle\" in config.json by hand.")
        return
    save_config_value("handle", handle)
    log(f"Logged in as @{handle}. Session saved. You can now run:  python x_cleaner.py run --dry-run")


def cmd_run(cfg, dry_run, limit=0, unfollow=False, who="all", listing=False, followers=False):
    if cfg["min_delay_seconds"] > cfg["max_delay_seconds"]:
        sys.exit("min_delay_seconds must be <= max_delay_seconds")
    state = State(STATE_FILE, cfg["handle"])
    with sync_playwright() as pw:
        ctx = open_browser(pw, cfg)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if not cfg["handle"]:
            safe_goto(page, f"{BASE_URL}/home")
            cfg["handle"] = detect_handle(page)
            if not cfg["handle"]:
                ctx.close()
                sys.exit("Not logged in. Run:  python x_cleaner.py login")
            save_config_value("handle", cfg["handle"])
        state.handle = cfg["handle"].lower()
        mode = "DRY RUN (nothing will be changed)" if dry_run else "LIVE"
        pace = f"{cfg['min_delay_seconds']}-{cfg['max_delay_seconds']}s apart, daily cap {cfg['daily_cap'] or 'none'}"
        if followers:
            log(f"Starting FOLLOWERS CHECK for @{cfg['handle']} (nothing will be changed).")
        elif listing:
            log(f"Starting NON-FOLLOWERS LIST for @{cfg['handle']} (nothing will be changed).")
        elif unfollow:
            target = {"all": "everyone", "unverified": "accounts that are NOT verified",
                      "nonfollowers": "accounts that DON'T follow you back",
                      "ghosts": "accounts that look like bots or abandoned (they can keep following you)"}[who]
            log(f"Starting {mode} UNFOLLOW for @{cfg['handle']}: {target}, {pace}.")
        else:
            cut = f"older than {cfg['older_than_days']} days" if cfg["older_than_days"] else "of any age"
            log(f"Starting {mode} for @{cfg['handle']}: items {cut}, {pace}.")
            if only_words(cfg):
                log("Only items containing: " + ", ".join(only_words(cfg)))
        try:
            cleaner = Cleaner(page, cfg, state, dry_run, limit)
            if followers:
                cleaner.followers_snapshot()
            elif listing:
                cleaner.list_nonfollowers()
            elif unfollow:
                cleaner.unfollow_all(who)
            else:
                cleaner.run()
        except KeyboardInterrupt:
            log("Stopped by you. Progress is saved; run again to continue.")
        finally:
            try:
                ctx.close()
            except PWError:
                pass


def main():
    ap = argparse.ArgumentParser(description="Queima de Arquivo X: slowly delete your own old X posts and replies.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    lg = sub.add_parser("login", help="open a browser to log in once; the session is saved")
    lg.add_argument("--new", action="store_true", help="add another account, with its own saved session")
    sub.add_parser("followers", help="save your followers and show who stopped following you (changes nothing)")
    sub.add_parser("logout", help="log out of X and erase the saved session")
    sub.add_parser("nonfollowers", help="list who you follow that doesn't follow you back (changes nothing)")
    ia = sub.add_parser("import-archive", help="load your X data archive (.zip or tweets.js)")
    ia.add_argument("path")
    r = sub.add_parser("run", help="start deleting (use --dry-run first)")
    r.add_argument("--dry-run", action="store_true", help="only list what would be removed")
    r.add_argument("--limit", type=int, default=0, help="stop after removing this many items")
    r.add_argument("--older-than-days", type=int, help="override older_than_days from config.json")
    u = sub.add_parser("unfollow", help="unfollow everyone you follow (use --dry-run first)")
    u.add_argument("--dry-run", action="store_true", help="only list who would be unfollowed")
    u.add_argument("--limit", type=int, default=0, help="stop after unfollowing this many accounts")
    u.add_argument("--who", choices=["all", "unverified", "nonfollowers", "ghosts"], default="all",
                   help="all; not verified; not following you back; or accounts that look like bots")
    args = ap.parse_args()
    cfg = load_config()
    if args.cmd == "login":
        cmd_login(cfg, new=args.new)
    elif args.cmd == "followers":
        cmd_run(cfg, True, followers=True)
    elif args.cmd == "logout":
        cmd_logout(cfg)
    elif args.cmd == "nonfollowers":
        cmd_run(cfg, True, listing=True)
    elif args.cmd == "import-archive":
        data, kinds = import_archive(args.path)
        log(f"Archive loaded: {len(data['items'])} items {kinds} from {data['file']}.")
    elif args.cmd == "unfollow":
        cmd_run(cfg, args.dry_run, args.limit, unfollow=True, who=args.who)
    else:
        if args.older_than_days is not None:
            cfg["older_than_days"] = args.older_than_days
        cmd_run(cfg, args.dry_run, args.limit)


if __name__ == "__main__":
    main()

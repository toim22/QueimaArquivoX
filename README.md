<div align="center">

<img src="icone.svg" alt="Queima de Arquivo X icon" width="180">

# Queima de Arquivo X

**Slowly deletes your X posts, replies, reposts, likes and bookmarks, from a panel that runs only on your computer.**

![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011%20%28x64%29-555?labelColor=3a3a3a)
![Mac](https://img.shields.io/badge/Mac-not%20tested-555?labelColor=3a3a3a)
![languages](https://img.shields.io/badge/languages-English%20%7C%20Portuguese-2ea043?labelColor=3a3a3a)
![built with](https://img.shields.io/badge/built%20with-Python%20%2B%20Playwright-FF6A3D?labelColor=3a3a3a)

**English** · [Português](README.pt-BR.md)

</div>

It uses your own browser, logged in to X. It also helps you clean up who you follow.
It removes **one item every 10 to 30 seconds** (random), takes long breaks,
respects a daily limit, saves its progress and waits on its own if X starts
returning errors.

It runs only on your computer and never sees your password: you log in to X
yourself, in a normal Chrome window.

## 1. Install (once)

**Windows:** double-click `instalar.bat`.

It downloads and installs everything **inside this folder**, in `runtime/`,
without installing anything on Windows:
- Python 3.15.1 "embeddable" (the official one from python.org)
- Playwright and its dependencies (`requirements-win.txt`)
- Chromium, only if Google Chrome isn't installed

Every download is checked against its SHA-256 checksum before it is used. To
uninstall, delete the `runtime/` folder. To reinstall, run `instalar.bat` again.

**Mac:** in Terminal, in this folder: `bash setup-mac.sh` (needs `python3`;
creates `runtime/venv`). Not tested.

## 2. Use

Double-click `abrir-painel.bat`. The panel opens in your browser and has
everything: log in to X, dry run, burn, followers, multiple accounts.

From the command line (Windows), use the folder's Python:
```
runtime\python\python.exe x_cleaner.py login
runtime\python\python.exe x_cleaner.py run --dry-run
runtime\python\python.exe x_cleaner.py run
```
`run-windows.bat` and `unfollow-windows.bat` do the same with a double-click.

**Log in to X:** opens a normal Chrome window (no automation, so passkeys,
2FA codes and security keys work). Log in, wait for your timeline to show up and
**close that window**.

**Dry run first:** `--dry-run` (or "Dry run" in the panel) lists what **would**
be deleted without touching anything.

You can stop at any time; when you run it again, it picks up where it left off.
Keep the computer awake while it runs.

## Your data stays in `dados/`

Everything that is yours lives in the `dados/` folder, which git ignores
entirely (see `.gitignore`): the saved Chrome login (`browser-profile/`,
`browser-profiles/`), the settings (`config.json`), the progress
(`progress.json`), the log (`x-cleaner.log`), the accounts (`accounts.json`), the
follower lists and the imported X archive. None of it goes to GitHub. Older
versions kept these files next to the code; the program moves them to `dados/`
on its own.

## The panel

Double-click `abrir-painel.bat`. It opens a page in your browser, on your
computer only, where you turn on what to delete, set filters and pace, run (dry
run or for real), stop, log in and follow the log. It saves to the same
`config.json`. Keep the black window open while you use it; closing it shuts the
panel down and stops whatever is running.

**Language:** the PT | EN switch at the top changes the panel between Portuguese
and English. The first time, it follows your browser's language; the choice is
saved in `config.json` (`lang`).

**Numbers per account:** the panel's counters (and the daily limit) count only
the account in the "Account (@)" field. `progress.json` keeps every account
together, but each item is tagged with the account it came from.

**Only with words:** at the top of "What to delete", switch "Everything" to "Only
with words" and type the words (Enter after each one). It deletes only the
selected items (posts, replies…) whose text contains any of them, ignoring case
and accents. In config.json that's `keyword_mode` + `only_keywords`.

**Followers:** the "Followers" card unfollows everyone, only non-verified
accounts, or only accounts that don't follow you back (each with "Dry run"
first). "Show who doesn't follow me back" only reads the list of accounts you
follow and shows in the panel who doesn't follow you; it changes nothing. The
list is saved in `nao-seguem.json`. From the command line:
`x_cleaner.py unfollow --who all|unverified|nonfollowers` and `x_cleaner.py nonfollowers`.

**More in the Followers card:** "Unfollow ghost accounts" unfollows accounts that
look like bots or are abandoned (no photo, or no bio and an @ full of numbers).
They are not removed from your followers. "See who unfollowed me" reads your
followers, saves them in `seguidores.json` and, from the second time on, shows
who left since the last read. If X loads only part of the list, that read is
thrown away so nobody gets blamed by mistake.
Command line: `unfollow --who ghosts` and `followers`.

**Verified only:** both lists (who doesn't follow you back and who unfollowed you) have
a "Verified only" button that shows just the accounts with a checkmark. "Copy @s"
copies what is being shown.

**Multiple accounts:** the small arrow next to your profile, at the top, switches
accounts and has "Add account". Each account has its own saved login (new ones
go in `browser-profiles/`; the first one stays in `browser-profile/`), so you can
switch without logging out and back in. The list is in `accounts.json`.

**Other options:** "Bookmarks" in "What to delete" clears your X bookmarks.
"Only the flops" deletes only posts and replies with fewer than N likes (it's the
same `keep_if_likes_at_least` setting). With the X archive loaded, "Only with
words" shows how many tweets contain each word. While it runs, the bottom bar
shows the progress and the time left, and Windows lets you know when it finishes
(if you allow the browser's notifications).

**Log in and Log out:** both are in the top bar. "Log out" ends the session on X
itself, deletes that account's Chrome folder in `dados/` (cookies and everything
that keeps it logged in) and takes the account off the list. If X's page fails or
the window gets closed, the login on this computer is erased anyway. Your normal
Chrome isn't affected, and your progress is kept. If the session is already gone,
the button becomes "Remove account". Command line: `x_cleaner.py logout`.

## Deleting from your X archive

Your X profile shows only part of your history. To reach every tweet:
1. On X: Settings → Your account → Download an archive of your data. Wait for the notice.
2. In the panel, under "Where to delete from", choose **X archive** and load the `.zip`
   (or `x_cleaner.py import-archive path.zip`). Only the list of tweets is read
   and saved in `archive-tweets.json`.
3. The same filters apply (types, words, age, protections). Each tweet is opened
   by its direct link and deleted; the ones that no longer exist are marked as handled.

## Settings (`dados/config.json`)

Created on first run. The panel edits it; you can also edit it with any text editor, then restart.

| Setting | Default | Meaning |
|---|---|---|
| `lang` | `""` | Panel language: `"pt"` or `"en"`. Empty = follow the browser. |
| `older_than_days` | 180 | Only delete items older than this. `0` = everything. Also `--older-than-days 365` on the command line. |
| `only_between_on` / `only_between` | false / `["", ""]` | Only delete items posted between two dates (`"2024-01-01"`). An empty side has no limit. Not used for likes. |
| `keep_between_on` / `keep_between` | false / `["", ""]` | Never delete items posted between two dates. |
| `remove_bookmarks` | false | Also clear your bookmarks. |
| `delete_posts` / `delete_replies` | true | What to delete. |
| `undo_reposts` | false | Also remove your reposts (retweets). |
| `remove_likes` | false | Also unlike posts on your Likes tab (any age; X doesn't show when you liked something). |
| `keep_pinned` | true | Never delete your pinned post. |
| `keep_if_likes_at_least` | 0 | e.g. `50` keeps any post with 50+ likes. |
| `keep_ids` | [] | Post IDs to never delete (the number at the end of a post's URL). |
| `keep_keywords` | [] | Skip posts containing any of these words, e.g. `["#work", "wedding"]`. |
| `min_delay_seconds` / `max_delay_seconds` | 15 / 30 | Random wait between deletions. |
| `long_break_every` / `long_break_minutes` | [40,60] / [5,15] | Longer random breaks. |
| `daily_cap` | 400 | Max deletions per day. `0` = no cap. |
| `on_daily_cap` | "wait" | `"wait"` sleeps until tomorrow and continues; `"stop"` exits. |
| `use_search` | true | Uses X search (`from:you until:date`) to jump straight to old posts. |

At 15 to 30 seconds per item plus breaks, expect roughly 120 to 150 deletions
an hour, and up to `daily_cap` a day.

## How it finds your posts

1. **Search pass:** searches `from:yourhandle until:<cutoff date>`, newest first,
   and works backwards in time. This skips your recent posts entirely.
2. **Profile pass:** scrolls each profile tab that matches your settings:
   *Posts* (`/handle`), *Replies* (`/handle/with_replies`) and *Reposts* (`/handle/reposts`).
3. **Likes pass** (only if `remove_likes` is on).

Scrolling has limits: X sometimes stops loading after a few thousand items.
If a run finishes but old posts remain, just run it again later; it picks up
anything new it can reach.

## If something goes wrong

- **"You're logged out"**: click "Log in to X" in the panel.
- **It keeps backing off**: X is throttling you. It waits 5, 10, 20... up to 120
  minutes automatically. If it happens often, raise the delays or lower `daily_cap`.
- **Nothing gets deleted and it says "no-delete-option"**: your X language may use a
  different word for "Delete". Add it to `delete_words` in `dados/config.json`.
- **Start over**: delete `dados/progress.json` (nothing on X is affected).
- **Log the tool out**: "Log out" in the panel, or delete `dados/browser-profile`.

## A word on risk

Deletions are permanent. Run `--dry-run` first. Automating the X website is
against X's terms in the strict sense; the slow pacing makes it look like a
person, but there's always a small chance of a temporary lock. If you want a
backup, request your archive first (Settings > Your account > Download an
archive of your data).

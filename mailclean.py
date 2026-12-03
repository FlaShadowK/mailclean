#!/usr/bin/env python3
"""Mail cleanup: a guided tool that finds repetitive mail (notifications, newsletters, alerts...) in any IMAP
mailbox (Gmail, Outlook, iCloud, Yahoo or your own domain) and moves it to Trash. Just run it and follow the screens:

    python3 mailclean.py

Only mail headers are read. Nothing changes on the server until you confirm, and removed mail goes to Trash.
"""
import collections
import email.header
import email.utils
import getpass
import imaplib
import json
import os
import re
import select
import shutil
import socket
import ssl
import sys
import termios
import tty
from datetime import date

MIN_GROUP = 5
CONF_DIR = os.path.expanduser("~/.cache/mailclean")
INTERACTIVE = sys.stdin.isatty() and sys.stdout.isatty()

# Known mail providers: (name, IMAP server, domains, how to get a password the server accepts).
PROVIDERS = [
    ("Gmail / Google Workspace", "imap.gmail.com", ("gmail.com", "googlemail.com"),
     "Google needs an app password, not your normal one: turn on 2-Step Verification,\n"
     "then create one at https://myaccount.google.com/apppasswords and paste it here."),
    ("Outlook / Hotmail / Microsoft 365", "outlook.office365.com",
     ("outlook.com", "hotmail.com", "live.com", "msn.com", "outlook.de", "hotmail.de"),
     "Microsoft often blocks password sign-in for IMAP. If it refuses, create an app password at\n"
     "https://account.microsoft.com/security (needs 2-step verification), or ask your admin."),
    ("iCloud Mail", "imap.mail.me.com", ("icloud.com", "me.com", "mac.com"),
     "Apple needs an app-specific password: https://account.apple.com → Sign-In and Security."),
    ("Yahoo Mail", "imap.mail.yahoo.com", ("yahoo.com", "ymail.com", "rocketmail.com"),
     "Yahoo needs an app password: Account Info → Account Security → Generate app password."),
    ("GMX", "imap.gmx.net", ("gmx.com", "gmx.net", "gmx.de"), None),
    ("Zoho Mail", "imap.zoho.eu", ("zoho.com", "zohomail.com", "zoho.eu"), None),
]
# Gmail shows one mail in several "folders" (labels); these would count it twice.
SKIP_FLAGS = ("\\All", "\\Important", "\\Flagged", "\\Junk", "\\Drafts")

# Senders whose mails have a different subject every time: group them by sender instead of by subject.
BY_SENDER = re.compile(r"atlassian|jira|confluence|bitbucket|github|gitlab|trello|asana|monday\.com|slack", re.I)
FRIENDLY = [(re.compile(r"confluence", re.I), "Confluence notifications"),
            (re.compile(r"jira|atlassian", re.I), "Jira notifications"),
            (re.compile(r"github", re.I), "GitHub notifications"),
            (re.compile(r"gitlab", re.I), "GitLab notifications"),
            (re.compile(r"bitbucket", re.I), "Bitbucket notifications"),
            (re.compile(r"slack", re.I), "Slack notifications")]


# ================================================================== look & feel

def st(text, *codes):
    if not INTERACTIVE or not codes:
        return str(text)
    return "".join(f"\033[{c}m" for c in codes) + str(text) + "\033[0m"


B, DIM, IT, RED, GREEN, YELLOW, BLUE, MAG, CYAN, REV = "1", "2", "3", "31", "32", "33", "34", "35", "36", "7"


def width():
    return max(60, min(shutil.get_terminal_size((100, 30)).columns, 130))


def height():
    return max(16, shutil.get_terminal_size((100, 30)).lines)


def cut(text, n):
    text = str(text)
    return text if len(text) <= n else text[: max(0, n - 1)] + "…"


def clear():
    if INTERACTIVE:
        sys.stdout.write("\033[H\033[2J\033[3J")
        sys.stdout.flush()


def screen(title, subtitle=None, step=None):
    clear()
    w = width()
    head = "  ✉  Mail cleanup"
    right = f"{step}  " if step else ""
    print(st(head + " " * max(1, w - len(head) - len(right)) + right, B, CYAN))
    print(st("─" * w, DIM))
    print()
    print("  " + st(title, B))
    if subtitle:
        for line in subtitle.split("\n"):
            print("  " + st(line, DIM))
    print()


def tip(text):
    print("  " + st("💡 " + text, DIM, IT))


def footer(keys):
    print()
    print(st("─" * width(), DIM))
    print("  " + "   ".join(f"{st(k, B, YELLOW)} {st(v, DIM)}" for k, v in keys))


def nice_n(n):
    return f"{n:,}".replace(",", ".")


def month(iso):
    if not iso:
        return "?"
    try:
        d = date.fromisoformat(iso)
        return d.strftime("%b %Y")
    except ValueError:
        return iso


def bar(done, total, label=""):
    w = max(20, min(40, width() - 50))
    frac = 0 if total == 0 else min(1, done / total)
    filled = int(frac * w)
    line = f"  {st('█' * filled, GREEN)}{st('░' * (w - filled), DIM)}  {int(frac * 100):>3}%  {st(cut(label, 40), DIM)}"
    sys.stdout.write("\r" + line + "\033[K")
    sys.stdout.flush()


def pause(text="Press any key to continue"):
    print()
    print("  " + st(text, DIM))
    read_key()


# ================================================================== keyboard

class raw_mode:
    def __enter__(self):
        if INTERACTIVE:
            self.fd = sys.stdin.fileno()
            self.old = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
            sys.stdout.write("\033[?25l")
            sys.stdout.flush()
        return self

    def __exit__(self, *exc):
        if INTERACTIVE:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.old)
            sys.stdout.write("\033[?25h")
            sys.stdout.flush()


def read_key():
    if not INTERACTIVE:
        return "enter" if not input() else "x"
    with raw_mode():
        fd = sys.stdin.fileno()
        ch = os.read(fd, 1)
        if ch == b"\x1b":
            if not select.select([fd], [], [], 0.05)[0]:
                return "esc"
            seq = os.read(fd, 2)
            return {b"[A": "up", b"[B": "down", b"[C": "right", b"[D": "left",
                    b"OA": "up", b"OB": "down", b"OC": "right", b"OD": "left"}.get(seq, "other")
        if ch in (b"\r", b"\n"):
            return "enter"
        if ch == b" ":
            return "space"
        if ch == b"\x03":
            raise KeyboardInterrupt
        if ch in (b"\x7f", b"\x08"):
            return "back"
        return ch.decode(errors="ignore").lower()


def ask(prompt, default=None, secret=False):
    hint = f" {st('(press Enter for ' + default + ')', DIM)}" if default else ""
    text = f"  {st('›', B, CYAN)} {prompt}{hint}: "
    value = getpass.getpass(text) if secret else input(text)
    return value.strip() or (default or "")


def choose(title, options, subtitle=None, step=None, tips=None):
    """Arrow-key menu. options: list of (label, description). Returns index or None (Esc)."""
    if not INTERACTIVE:
        print(title)
        for i, (label, _) in enumerate(options, 1):
            print(f"  {i}) {label}")
        v = input("Number: ").strip()
        return int(v) - 1 if v.isdigit() and 1 <= int(v) <= len(options) else None
    pos = 0
    while True:
        screen(title, subtitle, step)
        for i, (label, desc) in enumerate(options):
            sel = i == pos
            pointer = st("❯", B, CYAN) if sel else " "
            num = st(f"{i + 1}.", DIM)
            print(f"  {pointer} {num} {st(label, B) if sel else label}")
            if desc:
                print(f"       {st(desc, DIM) if sel else st(desc, DIM)}")
            print()
        for t in tips or []:
            tip(t)
        footer([("↑ ↓", "move"), ("Enter", "choose"), ("1-9", "jump"), ("Esc", "back")])
        k = read_key()
        if k == "up":
            pos = (pos - 1) % len(options)
        elif k == "down":
            pos = (pos + 1) % len(options)
        elif k == "enter":
            return pos
        elif k.isdigit() and 1 <= int(k) <= len(options):
            return int(k) - 1
        elif k in ("esc", "q", "back"):
            return None


def confirm(title, subtitle, yes, no, step=None):
    return choose(title, [(yes, None), (no, None)], subtitle, step) == 0


# ================================================================== mail parsing

def decode(value):
    if not value:
        return ""
    out = []
    try:
        parts = email.header.decode_header(value)
    except Exception:
        return str(value)
    for part, enc in parts:
        if isinstance(part, bytes):
            try:
                out.append(part.decode(enc or "utf-8", errors="replace"))
            except LookupError:
                out.append(part.decode("utf-8", errors="replace"))
        else:
            out.append(part)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def normalise(subject):
    s = re.sub(r"^\s*((re|fw|fwd|aw|odg|sv)\s*(\[\d+\])?\s*:\s*)+", "", subject, flags=re.I)
    s = re.sub(r"\b[A-Z][A-Z0-9]+-\d+\b", "<KEY>", s)
    s = re.sub(r"\b\d{1,4}[./-]\d{1,2}[./-]\d{1,4}\.?", "<DATE>", s)
    s = re.sub(r"\b\d{1,2}:\d{2}(:\d{2})?\b", "<TIME>", s)
    s = re.sub(r"\d+", "#", s)
    s = re.sub(r"\([^)]*\)", "(…)", s)
    return re.sub(r"\s+", " ", s).strip().lower()[:160]


# ================================================================== mailbox

class Mailbox:
    def __init__(self, host, user, password, port=993):
        self.host, self.user = host, user
        self.m = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=30)
        self.m.login(user, password)
        self.has_move = "MOVE" in self.m.capabilities
        os.makedirs(CONF_DIR, mode=0o700, exist_ok=True)
        self.cache_file = os.path.join(CONF_DIR, re.sub(r"[^\w.@-]", "_", f"{user}@{host}") + ".json")
        self.cache = {}
        try:
            with open(self.cache_file) as fh:
                self.cache = json.load(fh)
        except Exception:
            self.cache = {}
        self.folders, self.trash = [], None

    def save(self):
        tmp = self.cache_file + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.cache, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.cache_file)

    def list_folders(self):
        folders = []
        for line in self.m.list()[1]:
            s = line.decode(errors="replace") if isinstance(line, bytes) else str(line)
            if "\\Noselect" in s or "\\NonExistent" in s:
                continue
            mt = re.search(r'(?:"[^"]*"|NIL) (.+)$', s)
            if mt:
                folders.append((mt.group(1).strip(), s))
        self.trash = next((n for n, s in folders if "\\Trash" in s), None) or next(
            (n for n, _ in folders
             if n.strip('"').lower() in ("trash", "inbox.trash", "deleted items", "deleted messages")), None)
        self.folders = [n for n, s in folders
                        if n != self.trash and not any(f in s for f in SKIP_FLAGS)
                        and n.strip('"').lower() not in ("junk", "spam", "drafts", "inbox.junk", "inbox.spam",
                                                         "[gmail]/all mail", "[gmail]/important", "[gmail]/starred")]

    def scan(self):
        self.list_folders()
        for f in list(self.cache):
            if f not in self.folders:
                del self.cache[f]
        todo = []
        for f in self.folders:
            if self.m.select(f, readonly=True)[0] != "OK":
                continue
            validity = (self.m.untagged_responses.get("UIDVALIDITY") or [b"0"])[-1]
            validity = validity.decode() if isinstance(validity, bytes) else str(validity)
            entry = self.cache.get(f)
            if not entry or entry.get("validity") != validity:
                entry = self.cache[f] = {"validity": validity, "msgs": {}}
            data = self.m.uid("SEARCH", None, "ALL")[1]
            uids = [u.decode() for u in (data[0].split() if data and data[0] else [])]
            alive = set(uids)
            for u in [u for u in entry["msgs"] if u not in alive]:
                del entry["msgs"][u]
            new = [u for u in uids if u not in entry["msgs"]]
            if new:
                todo.append((f, new))
        total = sum(len(n) for _, n in todo)
        done = 0
        if total:
            print(f"  Reading {nice_n(total)} new mail headers…")
        for f, new in todo:
            self.m.select(f, readonly=True)
            entry = self.cache[f]
            for i in range(0, len(new), 1000):
                chunk = ",".join(new[i:i + 1000])
                _, resp = self.m.uid("FETCH", chunk, "(UID BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE)])")
                for item in resp:
                    if not isinstance(item, tuple):
                        continue
                    mu = re.search(rb"UID (\d+)", item[0])
                    if not mu:
                        continue
                    msg = email.message_from_bytes(item[1])
                    subject = decode(msg.get("Subject")) or "(no subject)"
                    name, addr = email.utils.parseaddr(decode(msg.get("From")))
                    try:
                        d = email.utils.parsedate_to_datetime(msg.get("Date")).date().isoformat()
                    except Exception:
                        d = ""
                    entry["msgs"][mu.group(1).decode()] = [subject, (addr or "(unknown)").lower(), d, name]
                done += len(new[i:i + 1000])
                bar(done, total, f.strip('"'))
            self.save()
        if total:
            print()
        self.save()

    def total(self):
        return sum(len(e["msgs"]) for e in self.cache.values())

    def move_to_trash(self, items):
        total = sum(len(u) for u in items.values())
        done = 0
        for folder, uids in items.items():
            if self.m.select(folder)[0] != "OK":
                continue
            uids = sorted(uids, key=int)
            for i in range(0, len(uids), 500):
                chunk = ",".join(uids[i:i + 500])
                if self.trash and self.has_move:
                    ok = self.m.uid("MOVE", chunk, self.trash)[0] == "OK"
                else:
                    ok = True
                    if self.trash:
                        ok = self.m.uid("COPY", chunk, self.trash)[0] == "OK"
                    if ok:
                        ok = self.m.uid("STORE", chunk, "+FLAGS.SILENT", r"(\Deleted)")[0] == "OK"
                if not ok:
                    break
                for u in uids[i:i + 500]:
                    self.cache[folder]["msgs"].pop(u, None)
                done += len(uids[i:i + 500])
                bar(done, total, folder.strip('"'))
            if not (self.trash and self.has_move):
                self.m.expunge()
        print()
        self.save()
        return done

    def close(self):
        try:
            self.m.logout()
        except Exception:
            pass


# ================================================================== grouping

def friendly_sender(addr, name):
    for rx, label in FRIENDLY:
        if rx.search(addr) or rx.search(name or ""):
            return label
    return f"Everything from {addr}"


def build_groups(box, min_size=MIN_GROUP):
    groups = {}
    for folder, entry in box.cache.items():
        for uid, msg in entry["msgs"].items():
            subject, sender, d = msg[0], msg[1], msg[2]
            name = msg[3] if len(msg) > 3 else ""
            if BY_SENDER.search(sender):
                key, title = "S:" + sender, friendly_sender(sender, name)
            else:
                key, title = "T:" + normalise(subject) + "|" + sender.split("@")[-1], None
            g = groups.get(key)
            if g is None:
                g = groups[key] = {"title": title, "items": [], "senders": collections.Counter(),
                                   "subjects": collections.Counter(), "folders": collections.Counter(),
                                   "first": "", "last": ""}
            g["items"].append((folder, uid))
            g["senders"][sender] += 1
            g["subjects"][subject] += 1
            g["folders"][folder.strip('"')] += 1
            if d:
                g["first"] = min(g["first"] or d, d)
                g["last"] = max(g["last"] or d, d)
    out = [g for g in groups.values() if len(g["items"]) >= min_size]
    for g in out:
        if not g["title"]:
            g["title"] = g["subjects"].most_common(1)[0][0]
    out.sort(key=lambda g: -len(g["items"]))
    return out


# ================================================================== screens

def peek(g):
    screen(g["title"], f"{nice_n(len(g['items']))} mails · {month(g['first'])} → {month(g['last'])}", "Peek")
    print("  " + st("Who sends them", B))
    for s, k in g["senders"].most_common(5):
        print(f"    {st(nice_n(k).rjust(7), CYAN)}  {s}")
    print()
    print("  " + st("Where they are", B))
    for f, k in g["folders"].most_common(5):
        print(f"    {st(nice_n(k).rjust(7), CYAN)}  {f}")
    print()
    print("  " + st("Example subjects", B))
    rows = max(3, height() - 22)
    for s, k in g["subjects"].most_common(rows):
        print(f"    {st(nice_n(k).rjust(7), CYAN)}  {cut(s, width() - 16)}")
    pause("Press any key to go back to the list")


def pick_groups(groups, title, subtitle, step):
    """Checklist with ticks. Returns set of indices, or None if the user backed out."""
    if not INTERACTIVE:
        for i, g in enumerate(groups, 1):
            print(f"{i:>4}  {nice_n(len(g['items'])):>7}  {cut(g['title'], 80)}")
        raw = input("Numbers to clean (e.g. 1 3 5), empty = cancel: ")
        nums = {int(x) - 1 for x in re.findall(r"\d+", raw)}
        return {n for n in nums if 0 <= n < len(groups)} or None
    pos, top, ticked = 0, 0, set()
    while True:
        screen(title, subtitle, step)
        w = width()
        visible = max(3, (height() - 15) // 2)
        if pos < top:
            top = pos
        if pos >= top + visible:
            top = pos - visible + 1
        if top > 0:
            print(st(f"      ↑ {top} more above", DIM))
        else:
            print()
        for i in range(top, min(len(groups), top + visible)):
            g = groups[i]
            sel = i == pos
            box = st("[✔]", B, GREEN) if i in ticked else st("[ ]", DIM)
            pointer = st("❯", B, CYAN) if sel else " "
            count = st(nice_n(len(g["items"])).rjust(7), B, YELLOW if sel else CYAN)
            title_txt = cut(g["title"], w - 22)
            print(f"  {pointer} {box} {count}  {st(title_txt, B) if sel else title_txt}")
            sender, _ = g["senders"].most_common(1)[0]
            more = f" and {len(g['senders']) - 1} others" if len(g["senders"]) > 1 else ""
            print(st(f"                  {cut(sender + more, w - 50)} · {month(g['first'])} → {month(g['last'])}", DIM))
        rest = len(groups) - (top + visible)
        print(st(f"      ↓ {rest} more below", DIM) if rest > 0 else "")
        n_mails = sum(len(groups[i]["items"]) for i in ticked)
        print()
        if ticked:
            print("  " + st(f"✔ {len(ticked)} ticked · {nice_n(n_mails)} mails", B, GREEN)
                  + st("   — press Enter when you're happy with your choice", DIM))
        else:
            tip("Tick what you don't need with Space. Not sure what's inside? Press → to peek.")
        footer([("↑ ↓", "move"), ("Space", "tick"), ("→", "peek"), ("A", "tick all"),
                ("Enter", "continue"), ("Esc", "back")])
        k = read_key()
        if k == "up":
            pos = max(0, pos - 1)
        elif k == "down":
            pos = min(len(groups) - 1, pos + 1)
        elif k == "space":
            ticked ^= {pos}
            pos = min(len(groups) - 1, pos + 1)
        elif k in ("right", "p"):
            peek(groups[pos])
        elif k == "a":
            ticked = set() if len(ticked) == len(groups) else set(range(len(groups)))
        elif k == "enter":
            if ticked:
                return ticked
            ticked = {pos}
            return ticked
        elif k in ("esc", "q", "back", "left"):
            return None


def remove(box, items, what, step):
    n = len(items)
    where = f"to {box.trash.strip(chr(34))}" if box.trash else "permanently"
    sub = (f"They go to {box.trash.strip(chr(34))} on the mail server, so you can still get them back from there."
           if box.trash else "⚠ No Trash folder was found, so they will be deleted for good.")
    if not confirm(f"Move {nice_n(n)} mails {where}?", f"{what}\n{sub}",
                   f"Yes, move {nice_n(n)} mails {where}", "No, take me back", step):
        return 0
    screen(f"Moving {nice_n(n)} mails…", "Hang on, this goes in batches of 500.", step)
    by_folder = collections.defaultdict(list)
    for folder, uid in items:
        by_folder[folder].append(uid)
    done = box.move_to_trash(by_folder)
    screen(st(f"✔ Done — {nice_n(done)} mails moved {where}", GREEN), None, step)
    if done < n:
        print("  " + st(f"{nice_n(n - done)} could not be moved (the server refused); try again later.", YELLOW))
    tip("Your mail app will catch up on its own. Empty the Trash there when you want the space back.")
    tip("To stop them coming back, turn the notifications off at the source (app settings or the unsubscribe link).")
    pause()
    return done


def flow_cleanup(box):
    groups = build_groups(box)
    if not groups:
        screen("Nothing repetitive found 🎉", f"No sender or subject repeats {MIN_GROUP}+ times.")
        pause()
        return
    picked = pick_groups(
        groups,
        "Which of these don't you need?",
        f"These are your most repetitive mails, biggest first ({len(groups)} kinds, "
        f"{nice_n(sum(len(g['items']) for g in groups))} mails in total).",
        "Step 1 of 2")
    if not picked:
        return
    items = [it for i in sorted(picked) for it in groups[i]["items"]]
    names = [cut(groups[i]["title"], 70) for i in sorted(picked)][:5]
    more = f"\n…and {len(picked) - 5} more" if len(picked) > 5 else ""
    remove(box, items, "\n".join("• " + n for n in names) + more, "Step 2 of 2")


def flow_search(box):
    screen("Find mail by a word", "Type part of a subject or a sender address. Capital letters don't matter.\n"
                                  "Examples:  invoice    jira@    confluence    newsletter", "Search")
    if INTERACTIVE:
        sys.stdout.write("\033[?25h")
    text = ask("Look for")
    if not text:
        return
    t = text.lower()
    items, senders, subjects = [], collections.Counter(), collections.Counter()
    for folder, entry in box.cache.items():
        for uid, msg in entry["msgs"].items():
            if t in msg[0].lower() or t in msg[1] or (len(msg) > 3 and t in (msg[3] or "").lower()):
                items.append((folder, uid))
                senders[msg[1]] += 1
                subjects[msg[0]] += 1
    if not items:
        screen(f"No mail matches “{text}”", "Try a shorter word, or part of the sender's address.", "Search")
        pause()
        return
    while True:
        screen(f"{nice_n(len(items))} mails match “{text}”", None, "Search")
        print("  " + st("Mostly from", B))
        for s, k in senders.most_common(3):
            print(f"    {st(nice_n(k).rjust(7), CYAN)}  {s}")
        print()
        print("  " + st("Example subjects", B))
        for s, k in subjects.most_common(max(3, height() - 22)):
            print(f"    {st(nice_n(k).rjust(7), CYAN)}  {cut(s, width() - 16)}")
        pause("Press any key to decide what to do with them")
        i = choose(f"What should happen to these {nice_n(len(items))} mails?",
                   [(f"Move all {nice_n(len(items))} to Trash", "You can still get them back from Trash."),
                    ("Show them again", None),
                    ("Leave them alone", "Nothing changes.")], None, "Search")
        if i == 0:
            remove(box, items, f"Everything matching “{text}”", "Search")
            return
        if i != 1:
            return


def can_reach(host, port=993):
    try:
        socket.create_connection((host, port), timeout=4).close()
        return True
    except OSError:
        return False


def find_server(address):
    """Pick the IMAP server for an address: known provider, or guess for your own domain."""
    domain = address.rpartition("@")[2].lower()
    for name, host, domains, help_text in PROVIDERS:
        if domain in domains:
            return host, help_text
    if not domain:
        return None, None
    options = [("Find the server automatically", f"Tries imap.{domain}, mail.{domain} and {domain}")]
    options += [(name, f"My {domain} mail is hosted by {name.split(' /')[0]}") for name, *_ in PROVIDERS[:2]]
    options += [("I'll type the server myself", "It's in your mail app's account settings (incoming / IMAP)")]
    i = choose(f"Where does {domain} mail live?",
               options, "Your own domain can be hosted anywhere. Usually the first option just works.", "Sign in")
    if i is None:
        return None, None
    if i in (1, 2):
        return PROVIDERS[i - 1][1], PROVIDERS[i - 1][3]
    if i == 0:
        screen("Looking for your mail server…", None, "Sign in")
        for host in (f"imap.{domain}", f"mail.{domain}", domain):
            print("  " + st(f"trying {host}…", DIM))
            if can_reach(host):
                return host, None
        print()
        print("  " + st("✘ Couldn't find it automatically.", YELLOW))
    screen("Type your mail server", "Look in your mail app: account settings → incoming server (IMAP).\n"
                                    "Example: imap.example.com   (add :port if it isn't 993)", "Sign in")
    if INTERACTIVE:
        sys.stdout.write("\033[?25h")
    host = ask("IMAP server")
    return host or None, None


def load_accounts(conf_file):
    try:
        with open(conf_file) as fh:
            data = json.load(fh)
    except Exception:
        return []
    if isinstance(data, dict):  # older format kept one account
        data = [data] if data.get("host") else []
    return [a for a in data if isinstance(a, dict) and a.get("host") and a.get("user")]


def login():
    conf_file = os.path.join(CONF_DIR, "last.json")
    accounts = load_accounts(conf_file)
    help_text = None
    host = None
    if accounts:
        i = choose("Which mailbox?",
                   [(a["user"], a["host"]) for a in accounts] + [("Another mailbox", "Gmail, Outlook, any address")],
                   "Accounts you've used before on this computer (passwords are never saved).", "Sign in")
        if i is None:
            sys.exit(0)
        if i < len(accounts):
            host, user = accounts[i]["host"], accounts[i]["user"]
            help_text = next((p[3] for p in PROVIDERS if p[1] == host), None)
    if not host:
        screen("Sign in to your mailbox", "Type your email address. Works with Gmail, Outlook, iCloud, Yahoo\n"
                                          "and addresses on your own domain.", "Sign in")
        if INTERACTIVE:
            sys.stdout.write("\033[?25h")
        user = ask("Email address")
        if not user:
            sys.exit(0)
        host, help_text = find_server(user)
        if not host:
            sys.exit(0)
    port = 993
    if re.fullmatch(r".+:\d+", host):
        host, port = host.rsplit(":", 1)[0], int(host.rsplit(":", 1)[1])

    for attempt in range(3):
        screen(f"Password for {user}", f"Server: {host}\nThe password only goes to your mail server; it is not shown or saved.",
               "Sign in")
        if help_text:
            for line in help_text.split("\n"):
                tip(line)
            print()
        if INTERACTIVE:
            sys.stdout.write("\033[?25h")
        password = ask("Password " + st("(typing stays hidden)", DIM), secret=True)
        if any(p[1] == host for p in PROVIDERS):
            password = password.replace(" ", "")  # app passwords are shown in groups with spaces
        print("  " + st("Signing in…", DIM))
        try:
            box = Mailbox(host, user, password, port)
        except imaplib.IMAP4.error as ex:
            print()
            print("  " + st("✘ The server said no: " + cut(str(ex).strip("b'\""), 90), RED))
            tip("Most big providers want an app password here, not your normal one (see the tip above).")
            tip("Some servers want only the part before @ as the login.")
            if attempt < 2:
                pause("Press any key to try again")
                if INTERACTIVE and attempt == 1:
                    user = ask("Login", user) or user
            continue
        except OSError as ex:
            print("  " + st(f"✘ Could not reach {host}: {ex}", RED))
            sys.exit(1)
        os.makedirs(CONF_DIR, mode=0o700, exist_ok=True)
        entry = {"host": f"{host}:{port}" if port != 993 else host, "user": user}
        accounts = [entry] + [a for a in accounts if (a["host"], a["user"]) != (entry["host"], user)]
        with open(conf_file, "w") as fh:
            json.dump(accounts[:8], fh)
        os.chmod(conf_file, 0o600)
        return box
    print("  " + st("Three tries — stopping here. Run the script again when you have the right password.", YELLOW))
    sys.exit(1)


def main():
    box = login()
    try:
        screen("Looking through your mailbox…",
               "Only subjects, senders and dates are read — not the mails themselves.\n"
               "The first time can take a minute; after that only new mail is read.", "Scanning")
        box.scan()
        while True:
            total = box.total()
            groups = build_groups(box)
            rep = sum(len(g["items"]) for g in groups)
            i = choose(
                "What would you like to do?",
                [("Clean up repetitive mail", f"Recommended · {nice_n(rep)} of your {nice_n(total)} mails repeat; "
                                              "tick what you don't need"),
                 ("Find mail by a word or sender", "e.g. “newsletter” or “jira@”"),
                 ("Check for new mail", "Reads the mailbox again"),
                 ("I'm done", None)],
                f"Signed in as {box.user} · {nice_n(total)} mails",
                tips=["Nothing is deleted until you say yes, and everything goes to Trash first."])
            if i == 0:
                flow_cleanup(box)
            elif i == 1:
                flow_search(box)
            elif i == 2:
                screen("Checking for new mail…", None, "Scanning")
                box.scan()
            else:
                break
    except KeyboardInterrupt:
        pass
    finally:
        box.close()
        if INTERACTIVE:
            sys.stdout.write("\033[?25h")
        clear()
        print(st("  ✉  Mail cleanup — bye!", CYAN))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        if INTERACTIVE:
            sys.stdout.write("\033[?25h")
        print()

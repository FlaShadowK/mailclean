# ✉️ mailclean

**Clean up a cluttered mailbox in a couple of minutes, right from your terminal.**

mailclean signs in to any IMAP mailbox (Gmail, Outlook, iCloud, Yahoo or your own domain), finds the mail that keeps repeating (notifications, newsletters, alerts, reports) and lets you tick what you don't need. Ticked mail goes to **Trash**, so you can still get it back.

- 🧭 **Guided screens:** arrow keys, Space to tick, Enter to continue. No flags to remember.
- 🔍 **Smart grouping:** mail with changing subjects (ticket numbers, dates, times) still lands in one group. Jira, Confluence, GitHub, GitLab, Slack and similar senders are grouped by sender.
- 🛟 **Safe:** only headers (subject, sender, date) are read, nothing changes until you confirm, and everything goes to Trash first.
- ⚡ **Fast on the second run:** headers are cached locally, so later runs read only new mail.
- 📦 **One file, no dependencies:** just Python 3.

## Quick start

```bash
git clone https://github.com/FlaShadowK/mailclean.git
cd mailclean
python3 mailclean.py
```

Then follow the screens:

1. Type your email address. mailclean picks the right server for you.
2. Enter your password, or the **app password** your provider requires (see below).
3. Choose **Clean up repetitive mail**, tick the groups you don't need, and confirm.

Requires Python 3.8+ on macOS or Linux. On Windows, use WSL.

## Signing in

mailclean recognises the big providers from your address:

| Provider | Server | Password to use |
|---|---|---|
| Gmail / Google Workspace | `imap.gmail.com` | [App password](https://myaccount.google.com/apppasswords) (turn on 2-Step Verification first) |
| Outlook / Hotmail / Microsoft 365 | `outlook.office365.com` | App password, if your account allows IMAP password sign-in (see the note below) |
| iCloud Mail | `imap.mail.me.com` | [App-specific password](https://account.apple.com) → Sign-In and Security |
| Yahoo Mail | `imap.mail.yahoo.com` | App password from Account Security |
| GMX, Zoho | `imap.gmx.net`, `imap.zoho.eu` | Your normal password (enable IMAP in settings) |

**Your own domain** (e.g. `you@yourcompany.com`): mailclean asks where the mail is hosted. Pick **Find the server automatically** and it tries `imap.yourdomain`, `mail.yourdomain` and `yourdomain`. You can also choose Google Workspace or Microsoft 365, or type the server yourself. Add `:port` if it isn't 993, e.g. `mail.example.com:9993`.

> **Microsoft accounts:** Microsoft is phasing out password sign-in for IMAP. If the server refuses even a correct app password, your account needs OAuth sign-in, which mailclean doesn't support yet.

Accounts you've used before are offered on the next run. **Passwords are never saved.**

## What it does

```
Sign in → read headers → group repeats → you tick → move to Trash
```

- **Clean up repetitive mail** lists every kind of mail that appears at least 5 times, biggest first. Press `→` to peek inside a group (senders, folders, example subjects) before ticking it.
- **Find mail by a word or sender** finds everything matching a word in the subject or sender (e.g. `newsletter`, `jira@`) and lets you move it all to Trash.
- **Check for new mail** reads the mailbox again.

Spam, Drafts and Trash are skipped. On Gmail, *All Mail*, *Important* and *Starred* are skipped too, so one message isn't counted several times.

## Keys

| Key | Action |
|---|---|
| `↑` `↓` | Move |
| `Space` | Tick or untick a group |
| `→` | Peek inside a group |
| `A` | Tick or untick everything |
| `Enter` | Continue |
| `Esc` | Back |

## Privacy

- Your password goes only to your mail server, over an encrypted connection (IMAPS).
- Message bodies are never downloaded.
- The header cache and the list of recent accounts live in `~/.cache/mailclean/`, readable only by you. Delete that folder to forget everything.

## Good to know

- Mail moved to Trash still uses space until you empty Trash in your mail app.
- To stop mail coming back, turn the notifications off at the source or unsubscribe.
- If your server has no Trash folder, mailclean warns you before anything is deleted permanently.

## License

[MIT](LICENSE)

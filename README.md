# FFXIV Friend List Enhanced

A standalone Windows app that keeps a richer friend list for Final Fantasy XIV, outside the game.
It **never reads game memory, injects code, or touches network traffic**. It uses three things only:

1. The public **Lodestone** website, for character info.
2. **Screenshots** you take yourself.
3. The **chat log files** the game already saves in your Documents folder.

## Features

- **Add friends by name and world.** The app finds their Lodestone page and downloads their picture, title,
  race/clan, nameday, Grand Company, Free Company, job levels and profile text. This data refreshes
  automatically (every 7 days by default).
- **Notes and tags** for each friend, plus favorites.
- **Screenshot logging.** Turn it on and every in-game screenshot (Scroll Lock / Print Screen) lands in
  an **Inbox**. In the import window you can:
  - draw a box around the chat window and read the text (OCR). You can fix any mistakes before saving,
    and lines are sorted into Tell / Party / FC / LS / Say and so on, then attached to the right friend.
  - draw a box around a character to **crop a portrait**, which becomes that friend's picture.
  - draw a box around your **in-game Friend List** to record who is online and their **location**.

  The app remembers where your chat and friend-list boxes go, so later screenshots only need one click.
- **Automatic chat log import** (see below). Conversations with friends are collected without screenshots.
- **Auto-add players you meet.** Anyone who talks with you in Tell, Party, Alliance, Free Company or
  Linkshells (you choose the channels) is added to the list with their home world, and looked up on the
  Lodestone.
- **"Met as".** Every friend shows which of *your* characters you were playing when you first met, the
  channel you met in, and the date. For example: "Met as Kae Yoshi via Party on 2026-03-14".
- **Filters:** search (name, notes, tags, FC, location), status, data center, world, tag, Free Company,
  **met as**, **met via**, added by me or auto-added, favorites, has notes, has conversations, and missing
  Lodestone data.
- **Sorting:** name, online status, last seen, recently added, first met, met as, world, data center,
  Free Company, level, and most messages. You can also click a column header to sort.
- **Exports:** conversations to `.txt`, and the friend list to `.csv`.

## Getting the .exe

- **Download:** every push builds the exe on GitHub Actions. Open the repository's **Actions** tab, pick
  the latest "Build Windows exe" run, and download the `FFXIVFriendListEnhanced` artifact (a zip
  containing the exe). Pushing a tag such as `v1.0.0` also attaches the exe to a GitHub Release.
- **Build it yourself:** install Python 3.11+ from python.org, then run `build.bat`. The result is
  `dist\FFXIVFriendListEnhanced.exe`.
- **Run from source:** `pip install -r requirements.txt`, then `python run.py`.

The exe is unsigned, so Windows SmartScreen may warn you the first time. Click *More info → Run anyway*.

## Text recognition (OCR)

The app uses **Windows' built-in OCR** (Windows 10/11), so there's nothing to install. You need an
English language pack (*Settings → Time & language → Language*), which English Windows already has.
If Windows OCR isn't available, you can install
[Tesseract](https://github.com/UB-Mannheim/tesseract/wiki) and select it in Settings.

OCR tips: turn on chat timestamps in game (*Character Configuration → Log Window Settings*). A slightly
bigger chat font and a more opaque chat background also help.

## Is this safe for my account? (ToS / ban risk)

| Method | What it does | Risk |
|---|---|---|
| Lodestone lookups | Reads the public website, throttled to about 1 request every 1.5 s | Same as using a browser |
| Screenshot import | Reads image files the game saved after *you* pressed the screenshot key | None: no game interaction |
| Chat log import | Reads the `.log` files FFXIV itself writes to `Documents\My Games\FINAL FANTASY XIV - A Realm Reborn\FFXIV_CHR…\log` | Very low: read-only access to files on your own disk, no interaction with the game process |

The app does **not** use memory reading, packet capture, overlays or plugins (ACT, Dalamud and so on),
which is what Square Enix's third-party tool policy targets.

### The easier way to save conversations: chat log files

FFXIV already saves your chat history to disk in a binary format. Turn on **💬 Chat log import** and the
app reads these files every minute (you can change the interval) and stores messages from and to people
on your list. Two caveats:

- The game writes these files **in batches**, not live. New messages can show up some time later; at the
  latest they appear after you log out.
- **Auto-add and "Met as".** FFXIV keeps one log folder per character, so the app knows which of your
  characters each conversation came from. It works out each folder's character name by itself: your
  own name appears as plain text, while other players' names are links. You can correct the name in
  *Settings → Your characters*. Player links also carry the player's home world. For people on your own
  world the link may have no world, so the Lodestone lookup searches by name instead. If several
  characters share that name, you pick the right one with right-click → *Link to a different Lodestone
  character*. Busy public channels (Say, Shout, Novice Network) are off by default so a trip to Limsa
  doesn't add 200 strangers. Removed players are never re-added, and you can undo that in Settings.
- **Conversations show the whole channel.** A friend's Conversations tab includes everyone's lines in
  the same channel (FC, party, linkshell, say…) within 10 minutes of anything they said: friend in gold,
  you in blue, others in grey. Tells stay private to that friend. Untick **Everyone** to see just the two
  of you.
- **FFXIV doesn't keep old chat logs.** Every session it starts writing at `00000000.log` again and
  overwrites the previous session's files. Only higher-numbered files left over from longer sessions
  survive, which is why the file dates go back years while most of the history is gone. The app keeps
  everything it reads, including conversations with people not on your list yet, so they come along if
  you add them later. **Keep the app running while you play:** turn on *Settings → Start with Windows*.
  Closing the window leaves it in the tray (right-click the tray icon → Quit to exit).
- **All your logs are read**, including every character folder and every file back to your first one. The
  first import of years of logs can take a few minutes; the status bar shows progress and friends appear
  as they're found. **Log report** in the toolbar lists each character folder with how many files were
  found and read and the oldest and newest dates, so you can check nothing was missed. A file the app
  can't read is listed there and skipped; it never stops the rest of the import.
- The file format isn't officially documented. The parser follows community documentation and checks the
  file structure for consistency, but if a patch changes the format, use screenshots until the app is updated.

## Online status and location: what's possible

Square Enix doesn't publish online status anywhere public. The Lodestone doesn't show it, and live tracking
would need memory reading or packet capture, which carries ban risk. So this app **infers** status, and
labels where each piece of information came from:

- A friend **said something** in a chat log or screenshot, so they're marked online ("last seen 5 min ago via chat (Tell)").
- **"X has logged in / logged out"** messages in chat (for example Free Company login notices) update the status.
- **A screenshot of your in-game Friend List** marks each friend online or offline, with their current zone.
  This is the most accurate source.
- You can also set status and location by hand on the *Notes* tab.

"Online" turns into "was online N min ago" after 30 minutes (configurable), because the app can't know
when someone logs off unless a message says so.

## Where data is stored

Everything is stored locally in `%APPDATA%\FFXIVFriendListEnhanced`: a SQLite database and an `images`
folder. Back up that folder to keep your notes.

## Development

```
pip install -r requirements.txt pytest
python -m pytest
```

Code layout: `ffxivfriends/lodestone.py` (scraper), `chatlog.py` (game log reader), `ocr.py` and
`chatparse.py` (screenshot text), `db.py` (storage), and `ui/` (PySide6 interface).

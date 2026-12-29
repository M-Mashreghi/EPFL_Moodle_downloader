# EPFL Moodle Downloader

Downloads everything from your EPFL Moodle courses (and, if you want, your
UNIL Moodle courses) to your PC: slides, PDFs,
folders, assignments with your submission and the teacher's feedback,
announcements and forum posts, pages, links, and videos (uploaded to Moodle,
MediaSpace behind Switch edu-ID, YouTube, Vimeo, Zoom recordings, and more).
Files are sorted by course, week and type, with a clickable `index.html` per
course. Each later run downloads only what's new or changed, and Windows can
run it for you every week.

```
D:\EPFL Courses\
├── index.html                      ← all your courses
├── Convex Optimization\
│   ├── index.html                  ← every file of the course, searchable
│   ├── 00 - General\
│   │   └── Documents\syllabus.pdf
│   ├── 07 - 26 October - 1 November\
│   │   ├── Slides\lecture7.pdf
│   │   ├── Exercises\ex7.pdf
│   │   ├── Solutions\ex7_sol.pdf
│   │   ├── Videos\Lecture 7 [0_szgywwst].mp4
│   │   ├── Assignments\Homework 3\
│   │   │   ├── hw3.pdf
│   │   │   ├── My submission\my_hw3.pdf
│   │   │   └── Feedback\Feedback.html, annotated.pdf
│   │   └── Links\Course website.url
│   │   ├── Websites\Course website\  ← saved copy of a linked site
│   ├── Course page.html / .md      ← all the text written on the Moodle page
│   ├── Announcements\2026-11-14 - Exam room.html
│   └── Forums\Q&A\2026-11-20 - Question on ex 3.html
├── Physique générale I\
├── UNIL\                           ← UNIL Moodle courses, same layout
│   └── Droit des contrats\
└── _Could not download.html        ← only if something failed
```

---

## Requirements

- Windows 10 or 11
- Microsoft Edge (already on every Windows PC, used only to sign in)
- An EPFL account with access to moodle.epfl.ch

Python is only needed if you build the `.exe` yourself (see
[Build from source](#build-from-source)).

---

## Quick start

### 1. Get the program

- **Easiest:** download `EPFL-Moodle-Downloader.exe` from this repository's
  **Releases** page, if one is published.
- **Or build it yourself:** see [Build from source](#build-from-source).

Put the `.exe` in a folder where it can stay, for example
`D:\Moodle downloader\`. The weekly task runs it from that location.

### 2. First run

Double-click `EPFL-Moodle-Downloader.exe`. A black window opens and asks:

1. **EPFL username:** your GASPAR username, for example `jdoe` (not your email).
2. **EPFL password:** nothing is shown while you type. That's normal.
3. **Download folder:** a folder picker opens. Choose where courses go.
4. **Download videos too?** Press Enter for yes, or type `n` for no.
5. **UNIL courses too?** Type `y` if you also have courses on
   [moodle.unil.ch](https://moodle.unil.ch) (see [UNIL Moodle](#unil-moodle)).
6. **Switch edu-ID email and password** (optional, see
   [Videos behind Switch edu-ID](#videos-behind-switch-edu-id)). Press Enter
   to skip.

It then signs in and opens the **course picker** (see below). Tick the
courses you want and click **Start download**. The first run can take a long
time if your courses have many videos. Leave the window open until it
says **Done**.

> **Two-factor authentication (2FA):** when Microsoft asks you to type a
> number into the Microsoft Authenticator app, the program shows that number
> in its window (in a framed line, "type this number: 47") and in a small
> pop-up, even while the browser is hidden. Type it on your phone and approve:
> the download continues by itself. A plain "approve the request" prompt is
> shown the same way. If Microsoft asks for a typed code instead, a browser
> window opens where you enter it. You only need to do this when the saved
> login expires.

### 3. Every week after that

Nothing to do. If **Run automatically every week** is ticked in the
course picker, Windows runs the program
every Monday at 12:00, for the courses you ticked last time, without
showing the picker. If the PC was off at that time, it runs at the next
start-up. You can also double-click the `.exe` anytime to fetch the latest
files right away.

---

## Choosing courses

Every time you double-click the program, a window lists all your Moodle
courses with a tick box each:

- **Search** filters the list by name or course code.
- **Select all**, **Select none**, **Only current courses** (unticks courses
  that ended).
- **Also download courses I'm added to later**: when a new semester starts,
  new courses are ticked automatically (on by default).
- **Download videos**, **announcements and forum posts**, **sort files by
  type**: turn each on or off.
- **Run automatically every [day] at [time]**: creates, changes or removes
  the weekly task in Windows Task Scheduler. Ticked by default.

Click **Start download** (or press Enter). Your choice is saved and the
weekly automatic run uses it. **Cancel** closes the program without
downloading.

To skip the window: `EPFL-Moodle-Downloader.exe --no-gui` (uses the saved
choice). `--course "Analyse"` also skips it and downloads only matching
courses.

### Folders by type

Inside each week, files go into **Slides**, **Exercises**, **Solutions**,
**Exams**, **Videos**, **Assignments**, **Pages**, **Links** or
**Documents**, guessed from the activity and file names (for example
"Tutorial 7 - Solutions" goes to Solutions). Files from earlier runs are
moved into the new folders, not downloaded again. To keep everything flat
in the week folder, untick **Sort files in each week by type** in the
course picker.

Each course folder has an **`index.html`**: open it in your browser to see
every file by week and type, with a search box. The `index.html` in the
download folder links all courses.

### Assignments, announcements and forums

- **Assignments:** the task files, **your own submission** (`My submission`)
  and the **teacher's feedback** (`Feedback.html` with grade and comments,
  plus any annotated files).
- **Announcements and forums:** each discussion is saved as one HTML page
  with all replies, and its attachments next to it. Only new or changed
  discussions are fetched on later runs. Untick **Download announcements and
  forum posts** in the picker to skip them.

### UNIL Moodle

If you also follow courses at UNIL, the program downloads them from
[moodle.unil.ch](https://moodle.unil.ch) too. UNIL Moodle signs you in with
the **AAI | SWITCH edu-ID** button. On the Switch page that follows
("You are signing in to the service Moodle UNIL") the program picks **EPFL**
as your organisation and signs in with your saved EPFL username and password,
so nothing extra needs to be saved.

- Turn it on: click **Add UNIL courses** at the bottom of the course
  picker, answer `y` to "Download UNIL courses too?" (asked once), or run
  `EPFL-Moodle-Downloader.exe --unil`. Turn it off with `--no-unil`.
- If UNIL sign-in failed, the picker says why and shows **Sign in to UNIL
  again**, which opens a browser window where you can finish the login.
- UNIL courses appear in the course picker under their own **UNIL Moodle**
  heading, below the EPFL ones, and are saved in a `UNIL` folder inside your
  download folder, with the same week and type folders as EPFL courses.
- The first sign-in runs in a hidden window. If EPFL asks for something
  the program can't answer (for example a two-step code), a browser window
  opens after about two minutes: finish signing in there. The login is then
  remembered for the weekly runs.
- If UNIL sign-in fails, EPFL courses are still downloaded and UNIL is tried
  again on the next run.
- **Update: EPFL courses / UNIL courses** at the top of the course picker
  lets you update only one of the two. Unticking one greys out its courses
  (your ticks are kept) and the weekly run skips it too, including the UNIL
  sign-in.

### Text on the course page

Teachers often write instructions straight on the Moodle page: week
summaries, text blocks (labels), descriptions under activities, Page
resources, quiz and forum introductions. All of it is saved in each course
folder as:

- **`Course page.html`**: the whole course page, week by week, in the same
  order as on Moodle, with pictures and links pointing to the downloaded
  files and saved websites. The course's `index.html` links to it at the top.
- **`Course page.md`**: the same text as plain Markdown, easy to search.

It is rewritten only when something on the page changed. Untick **Save the
text of each course page** in the picker to skip it.

### Linked websites

Websites that courses link to (link activities and links written in the
text) may go offline after the semester, so the program keeps a copy in the
week's `Websites` folder:

- `<Name>.mhtml`: the page as Edge shows it, with its pictures and layout,
  in a single file. Double-click to open it in Edge, even offline.
- `<Name>.md`: the page's text, with headings, lists and links.
- `pages\`: up to 6 sub-pages of the same site (only pages in the same
  folder of the same server, never the whole site, and never for big sites
  like Wikipedia or GitHub).
- `files\`: documents those pages link to on the same server (PDF, slides,
  notebooks...), up to 40 per site and 300 MB per file.

A link that is itself a document (for example a PDF) is just downloaded.
Each site is checked again at most once a week, and its copy is replaced
only when the text changed and the site loaded fine, so a site that has gone
offline never overwrites your copy. Meeting links (Zoom, Teams), forms and
mail links are skipped. Untick **Save a copy of linked websites** in the
picker to turn this off.

---

## Where things are saved

| What | Where |
|---|---|
| Your courses | The download folder you chose |
| Password, edu-ID password and login tokens (EPFL and UNIL) | Windows Credential Manager (encrypted by Windows) |
| Course choice | `%APPDATA%\EPFLMoodleDownloader\config.json` |
| Video-site logins (browser profile) | `%APPDATA%\EPFLMoodleDownloader\browser-profile\` |
| Username and folder choice | `%APPDATA%\EPFLMoodleDownloader\config.json` |
| Download history and log | `<download folder>\.moodle-downloader\` |
| Failure report | `<download folder>\_Could not download.html` |

Your password is never written to a plain file, and nothing personal is
stored inside the program's own folder.

---

## Videos

The program tries every video it can find:

- videos uploaded to Moodle
- YouTube links and embedded YouTube players
- MediaSpace (mediaspace.epfl.ch) and other sites behind the SWITCHaai
  "select your organisation" page and Switch edu-ID (see below)
- Zoom recording links (zoom.us/rec/...), read from Zoom's new player page
  (yt-dlp can't read it yet), including EPFL ones that need the EPFL sign-in
- links to about 1800 other video sites (Vimeo, SwitchTube, direct `.mp4`
  links, and more)
- any other link a teacher added (a book on Amazon, a news article...): it is
  checked quietly for a video; if there is none, a copy of the page is kept
  instead and nothing is reported as failed
- MediaSpace videos (mediaspace.epfl.ch/media/...): downloaded through
  Kaltura's own API in the best quality up to 1080p, without a browser
- MediaSpace channels (mediaspace.epfl.ch/channel/...): the browser signs in
  and reads the channel's list of videos, then every video is downloaded into
  a folder named after the channel; new videos are picked up on later runs
- shared Google Drive folders are kept as a shortcut (`.url`), and Dropbox
  links to documents (PDF...) are downloaded as files

Videos are saved up to 1080p. ffmpeg is built in. The first YouTube download
may take an extra minute while the program sets up a small JavaScript helper
that YouTube requires (Deno, downloaded once if Node or Deno isn't
installed).

To skip videos for one run: `EPFL-Moodle-Downloader.exe --no-videos`.
To turn them off permanently, untick **Download videos** in the course picker.

### Videos behind Switch edu-ID

Some videos are on sites that first show a **Switch edu-ID Login** page
("You are signing in to the service EPFL"). EPFL moved those sites from
SWITCHaai to Switch edu-ID. For these links the program:

1. opens the link in Edge (hidden),
2. on the SWITCHaai "select your organisation" page, picks **EPFL** (or
   Switch edu-ID if EPFL isn't listed),
3. signs in with your saved Switch edu-ID email and password, or with your
   EPFL login if the site sends you to the EPFL / Microsoft sign-in page,
4. catches the video stream the page plays, and downloads it with the
   browser's login cookies.

If the hidden sign-in can't finish (no edu-ID password saved, a 2FA code,
or a new consent page), a **visible browser window opens**. Sign in there
and the download continues. The window waits up to 5 minutes. The browser
keeps its own profile in `%APPDATA%\EPFLMoodleDownloader\browser-profile`,
so the login is remembered for later runs as long as Switch edu-ID keeps you
signed in.

Your Switch edu-ID login is usually your email address and a password you
chose on [eduid.ch](https://eduid.ch), which may differ from your EPFL
(GASPAR) password. To save or change it:

```
EPFL-Moodle-Downloader.exe --eduid
```

Links that were saved as a shortcut (`.url`) before this feature existed
are checked once more on the next run.

---

## When something can't be downloaded

At the end of every run, the window lists anything that failed, with the
course, section, link and reason. The same list is saved as
`_Could not download.html` in your download folder. Open it in your browser
to click the links.

Failed items are retried on every run. The report disappears once
everything succeeds.

Common reasons:

| Reason in the report | What it means / what to do |
|---|---|
| `Private video`, `Video unavailable` | The video was removed or made private. Nothing to fix on your side. |
| `Sign in to confirm your age` / `you're not a bot` | YouTube wants a signed-in browser. Open the link and watch or download it manually. |
| `needs a Switch edu-ID login that didn't finish` | Double-click the program and sign in in the browser window that opens, or save your edu-ID login with `--eduid`. |
| `HTTP Error 403` / `401` | The site needs a login the program doesn't have. Open the link in your browser. |
| `this Zoom recording no longer exists` | The teacher deleted the recording or it expired. Nothing to fix on your side. |
| `the file is no longer on Moodle` | The course page links to a file the teacher deleted or renamed. Nothing to fix on your side. |
| `Unable to connect`, timeouts | Network problem. It will retry next run. |
| `could not read course` | Moodle refused access to that course, often an old or hidden course. |

---

## Options

Run these from a terminal (PowerShell or Command Prompt) in the program's
folder:

| Command | What it does |
|---|---|
| `EPFL-Moodle-Downloader.exe` | Choose courses, then download new files |
| `EPFL-Moodle-Downloader.exe --no-gui` | Download without the course picker (uses the saved choice) |
| `EPFL-Moodle-Downloader.exe --eduid` | Save or change your Switch edu-ID email and password |
| `EPFL-Moodle-Downloader.exe --unil` / `--no-unil` | Also download UNIL Moodle courses, or stop |
| `EPFL-Moodle-Downloader.exe --no-texts` | Don't save the text of the course pages this time |
| `EPFL-Moodle-Downloader.exe --no-websites` | Don't save copies of linked websites this time |
| `EPFL-Moodle-Downloader.exe --setup` | Change username, password, folder or video choice |
| `EPFL-Moodle-Downloader.exe --schedule FRI --at 18:30` | Run weekly on another day or time (MON … SUN) |
| `EPFL-Moodle-Downloader.exe --unschedule` | Stop the weekly run |
| `EPFL-Moodle-Downloader.exe --course "Analyse"` | Only courses whose name contains this text |
| `EPFL-Moodle-Downloader.exe --no-videos` | Skip videos this time |
| `EPFL-Moodle-Downloader.exe --show-browser` | Show the sign-in and video browser windows (for troubleshooting) |

> **Moved the `.exe`?** The weekly task still points to the old location.
> Run `EPFL-Moodle-Downloader.exe --schedule` once from the new place.

---

## Troubleshooting

**Windows says "Windows protected your PC".**
The program isn't signed by a publisher. Click **More info**, then **Run anyway**.

**Sign-in fails or keeps asking.**
Run `EPFL-Moodle-Downloader.exe --setup` and re-enter your password (for
example, after you change it). If it still fails, run with `--show-browser`
to watch what happens.

**The weekly run didn't happen.**
Open **Task Scheduler** and look for **EPFL Moodle Downloader**. If it's
missing or points to an old location, run `--schedule` again.

**I deleted a downloaded file and want it back.**
Run the program again. Missing files are downloaded again.

**Something else.**
Look at `<download folder>\.moodle-downloader\log.txt`, which has the full
output of every run.

---

## Build from source

1. Install **Python 3.10 or newer** from [python.org](https://www.python.org/downloads/)
   and tick **Add Python to PATH** during installation.
2. Download or clone this repository.
3. Double-click **`build.bat`**. It creates a virtual environment, installs
   the dependencies (`requirements.txt`) and packages everything with
   PyInstaller.
4. The finished `EPFL-Moodle-Downloader.exe` appears in the same folder
   (about 90 MB).

To run without building: `python -m moodle_downloader` in this folder,
after `pip install -r requirements.txt`.

### Project layout

```
moodle_downloader/
  app.py         first-run setup, options, weekly task
  auth.py        EPFL sign-in (gets a Moodle app token through Edge)
  browser_video.py  videos behind Switch edu-ID / SAML login (Edge + yt-dlp),
                 UNIL Moodle sign-in (Switch page, organisation EPFL)
  texts.py       text of the course page (Course page.html / .md)
  archive.py     saved copies of linked websites (.mhtml + text)
  gui.py         course picker window (courses, options, weekly task)
  organize.py    type folders (Slides, Exercises...) and index.html pages
  api.py         Moodle web-service client
  downloader.py  walks courses, downloads files/videos, writes the report
  tools.py       ffmpeg and JavaScript runtime for video downloads
  zoom.py        Zoom cloud recordings (new player page)
  kaltura.py     MediaSpace / Kaltura videos and channels
  config.py      settings and Windows Credential Manager storage
build.bat        builds the .exe
run.py           entry point for PyInstaller
```

### How sign-in works

EPFL accounts use single sign-on, so Moodle's plain username/password
login doesn't work for them. The program does what the official Moodle
mobile app does: it opens Moodle's app-login page in a hidden Edge window,
fills in your saved credentials, and receives a Moodle access token. That
token is stored in Windows Credential Manager and reused until it expires.
All downloads then go through Moodle's official web-service API.

UNIL Moodle works the same way: the program opens moodle.unil.ch's
app-login page, clicks **AAI | SWITCH edu-ID**, picks EPFL on the Switch
organisation page, signs in with your saved EPFL login, and keeps the UNIL
token separately.

---

## Disclaimer

This is an unofficial tool, not made or supported by EPFL. Use it only for
courses you're enrolled in, and keep the downloaded material for your own
study. Course content belongs to its authors.

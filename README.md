# RemindAI — AI & Voice-Powered Personal Call Reminder Assistant

RemindAI is a Django web application integrated with **Web Speech API**, **n8n Cloud**, and **Twilio Programmable Voice**. Users can speak or type natural-language reminders (including relative timings and Hinglish variants), manage scheduled reminders live from the UI, and receive an interactive automated Twilio phone call that speaks the reminder, listens for a spoken reply (`"Thank you"` or `"Repeat"`), and hangs up automatically.

---

## 1. Tech Stack

- **Backend**: Python 3.12, Django 6.1.4
- **Database**: PostgreSQL (`psycopg` / `dj-database-url`)
- **Date/Time NLP**: `dateparser` (configured for `Asia/Kolkata`, `DMY`, future-preferring)
- **Frontend**: Vanilla JavaScript (`SpeechRecognition` / `webkitSpeechRecognition`, `fetch` AJAX) + custom CSS (`static/css/voice.css`)
- **Automation & Call Scheduling**: n8n Cloud (Webhook triggers, `Wait`, `If`, `Switch`, `HTTP Request`, `Respond to Webhook`)
- **Voice Telephony**: Twilio Programmable Voice REST API (`/Calls.json` + TwiML `<Gather input="speech">`, `<Say voice="Polly.Aditi">`, `<Hangup/>`)

---

## 2. Project Architecture & File Map

```text
RemindAI/
├── config/
│   ├── settings.py                  # Django config, PostgreSQL, Asia/Kolkata TZ, static dirs
│   ├── urls.py                      # Root URLs (/admin/ and reminders app)
│   ├── wsgi.py / asgi.py
├── reminders/
│   ├── models.py                    # Reminder & UserProfile models
│   ├── migrations/
│   │   ├── 0001_initial.py
│   │   ├── 0002_reminder_advance_notice_minutes_and_more.py
│   │   └── 0003_userprofile.py
│   ├── command_processor.py         # Advance-notice parser (e.g. "30 minutes before", "At event time")
│   ├── date_time_processor.py       # Natural-language & Hinglish date/time extractor
│   ├── reminder_service.py          # Saves validated future Reminder records
│   ├── twilio_service.py            # TwiML builders, HMAC token signing, Twilio REST helper
│   ├── n8n_service.py               # Sends reminder lifecycle payloads & callback URLs to n8n
│   ├── views.py                     # Conversational home view, CRUD, phone profile, TwiML endpoints
│   ├── urls.py                      # App routes
│   ├── admin.py                     # Django Admin registration for Reminder & UserProfile
│   ├── tests.py                     # 14 unit & integration tests
│   └── templates/reminders/
│       └── home.html                # Semantic HTML template (no inline/internal CSS)
├── static/
│   ├── css/voice.css                # Aurora Midnight UI theme, animations, responsive layout
│   └── js/voice.js                  # Speak vs Live Mic, Auto-Proceed, AJAX UI, inline edit/delete
├── n8n/
│   └── remindai_twilio_call_workflow.json   # Exportable 13-node n8n Cloud workflow
├── manage.py
└── requirements.txt
```

---

## 3. Data Models (`reminders/models.py`)

### `Reminder`
| Field | Type | Description |
|---|---|---|
| `user` | `ForeignKey(User)` | Owner of the reminder (`related_name="reminders"`) |
| `title` | `CharField(255)` | Extracted or edited reminder title (e.g., `"Imp Meeting"`) |
| `description` | `TextField` (nullable) | Optional description |
| `event_datetime` | `DateTimeField` | Scheduled event date/time |
| `advance_notice_minutes` | `PositiveIntegerField` | How many minutes before the event to call (`0` = at event time) |
| `reminder_datetime` | `DateTimeField` | Computed call trigger time (`event_datetime - advance_notice_minutes`) |
| `input_method` | `CharField(10)` | `'text'` or `'voice'` |
| `status` | `CharField(20)` | `'pending'`, `'scheduled'`, `'completed'`, or `'cancelled'` |
| `created_at` / `updated_at` | `DateTimeField` | Timestamps |

### `UserProfile`
| Field | Type | Description |
|---|---|---|
| `user` | `OneToOneField(User)` | Linked user (`related_name="profile"`) |
| `phone_number` | `CharField(15, unique=True)` | Destination E.164 number for Twilio calls (e.g., `+919876543210`) |

---

## 4. How Natural-Language Reminder Parsing Works

### Step A — Date & Time Extraction (`reminders/date_time_processor.py`)
1. `_normalize_datetime_text(command)` normalizes spoken and Hinglish variations before parsing:
   - `mint` / `mints` / `min` / `mins` → `minutes`, `hr` / `hrs` → `hours`
   - `5 mint baad` → `in 5 minutes`, `half an hour baad` → `in 30 minutes`
2. Advance-notice phrases (`30 minutes before`, `1 hour prior`, `pehle`, etc.) are stripped first so they are not mistaken for the event time.
3. `dateparser.search.search_dates` extracts the timezone-aware `Asia/Kolkata` event datetime (`PREFER_DATES_FROM: 'future'`, `DATE_ORDER: 'DMY'`).

### Step B — Advance Notice Extraction (`reminders/command_processor.py`)
- `extract_advance_notice(command, require_before_keyword=...)` works in two contexts:
  - **Initial command (`require_before_keyword=True`)**: Only extracts durations explicitly marked as advance notice (`before`, `prior`, `earlier`, `early`, `in advance`, `pehle`) or zero-notice phrases (`at event time`, `exact time`, `on time`). Relative event times such as `"in 5 minutes"` or `"after 5 minutes"` return `None` so they are not mistakenly subtracted from `now + 5m`.
  - **Follow-up reply (`require_before_keyword=False`)**: Accepts bare durations (`30 minutes`, `1.5 hours`, `half an hour`, `15`) and zero-notice replies (`0`, `0 minutes`, `at event time`).

### Step C — Conversational State Machine (`reminders/views.py`)
`reminder_home` manages a 3-step session flow (`pending_event` → `pending_reminder` → saved):
1. **New Command**:
   - `extract_title(command)` extracts titles from patterns like `"I have imp meeting at 11:30 AM"` → `"Imp Meeting"`, `"I have to call mom at 5 PM"` → `"Call Mom"`, or `"Remind me to drink water in 5 minutes"` → `"Drink Water"`.
   - Direct relative reminders without event nouns (`"Remind me in 5 minutes"`, `"5 mint baad reminder"`) detected via `_is_direct_relative_reminder` default `advance_minutes = 0` and jump straight to confirmation.
   - Event commands without advance notice store `pending_event` in session and ask `"When should I call you before this event?"`, returning dynamic future-valid quick options (`At event time`, `1 min before`, `2 min before`, `5 min before`, `10 min before`, `15 min before`, `30 min before`, `1 hour before`, `Cancel`) computed by `_build_quick_options`.
2. **Advance Notice Follow-up (`pending_event`)**:
   - Validates that `event_datetime - timedelta(minutes=advance_minutes) > timezone.now()`.
   - Stores `pending_reminder` and asks `"Would you like to confirm this reminder? Reply Yes or No."` with `[Yes, Confirm]` and `[No, Cancel]` quick buttons.
3. **Confirmation (`pending_reminder`)**:
   - Accepts `Yes`, `Confirm`, `Ok`, `Haan`, `Ji`, etc., saves via `save_reminder(...)`, sends the reminder payload to n8n via `send_reminder_to_n8n_with_detail(reminder, action="create")`, marks `status = "scheduled"` when n8n accepts it, and returns updated `recent_reminders`.

---

## 5. Frontend UI & Voice Controls (`home.html`, `voice.css`, `voice.js`)

All CSS lives exclusively in `static/css/voice.css` (zero `<style>` tags or inline `style="..."` attributes in `home.html`).

### Visual Design (`static/css/voice.css`)
- **Aurora Midnight Studio Theme**: Deep cosmic background (`#060916`) layered with `.bg-scene` (`.bg-grid`, animated `.bg-orb` glows, and `.bg-rings`), frosted glass containers (`backdrop-filter: blur(26px)`), gradient top accents, and responsive two-column layout (`.studio-layout`).

### Voice & UI Features (`static/js/voice.js`)
- **Two Separate Voice Modes**:
  - **Speak (`#mic-button`)**: Single-utterance voice capture (`continuous = false`, `interimResults = true`) that stops automatically after capturing one phrase.
  - **Live Mic (`#live-mic-button`)**: Continuous hands-free mode (`continuous = true`, `interimResults = true`) that auto-restarts in `recognition.onend` and stays active across server responses without reloading the page.
  - Clean handoff (`pendingMode`) prevents `InvalidStateError` when switching directly between Speak and Live Mic.
- **Auto-Proceed Toggle (`#auto-proceed-toggle`)**: Persisted in `localStorage` (`remindai_auto_proceed`). When **ON**, finalized speech automatically submits via AJAX `fetch` (`X-Requested-With: XMLHttpRequest`) and clears the input for the next spoken turn. When **OFF**, spoken phrases accumulate in `#command` until submitted.
- **Clickable Quick Options & Example Chips**: Dynamic buttons inside `.response` (`Yes, Confirm`, `No, Cancel`, `30 min before`, etc.) submit immediately via AJAX; footer `.example-chip` buttons populate `#command` in one click.
- **Recent Reminders Panel**:
  - Lists the logged-in user's 10 most recent reminders (newest first, ordered by `-created_at`, `-id`) with status badges, call time, event time, advance notice, and voice/text tags.
  - **Inline Edit**: Update reminder title, `datetime-local` event time, and advance notice minutes via `/reminders/<id>/edit/` (syncs `action: "update"` to n8n).
  - **Inline Delete**: Two-step inline delete confirmation via `/reminders/<id>/delete/` (notifies n8n with `action: "delete"`).
  - **Twilio Call To Bar**: Inline phone editor saving E.164 numbers (`+\d{8,15}`) to `UserProfile` via `/profile/phone/`.

---

## 6. URL Endpoints (`reminders/urls.py`)

| Path | View | Auth / Protection | Purpose |
|---|---|---|---|
| `/` | `reminder_home` | `@login_required` | Renders home page or returns JSON for AJAX commands |
| `/reminders/<id>/edit/` | `edit_reminder` | `@login_required`, `@require_POST` | Updates reminder time/title (user-scoped) & notifies n8n |
| `/reminders/<id>/delete/` | `delete_reminder` | `@login_required`, `@require_POST` | Deletes reminder (user-scoped) & notifies n8n |
| `/profile/phone/` | `update_phone_number` | `@login_required`, `@require_POST` | Validates and saves user's E.164 Twilio phone number |
| `/twilio/voice/<id>/` | `twilio_voice_twiml` | HMAC `Signer` `?token=` | Serves `<Gather input="speech">` greeting TwiML |
| `/twilio/voice/<id>/reply/` | `twilio_voice_reply` | HMAC `Signer` `?token=` | Handles spoken reply TwiML & marks completed |
| `/api/reminders/<id>/status/` | `reminder_status_api` | HMAC `Signer` `?token=` | Returns JSON status & spoken message |
| `/api/reminders/<id>/complete/` | `reminder_complete_api` | HMAC `Signer` `?token=`, `@require_POST` | Marks reminder `'completed'` |

---

## 7. Automated Twilio Call Flow in n8n (`n8n/remindai_twilio_call_workflow.json`)

Because Twilio Free Trial accounts block inline `Twiml=` parameters on `Calls.json` and require a hosted HTTPS `Url=` endpoint (which also allows two-way voice replies while Django runs on `127.0.0.1:8000`), the n8n workflow uses **three Webhook triggers** organized into two node groups:

### Flow 1 — Schedule Reminder Call
1. **`Receive Reminder (Webhook)`** (`POST /webhook/remindai-reminder`, `responseMode: onReceived`): Immediately returns `200` to Django and passes payload downstream.
2. **`Should Schedule Call?`** (`If`): Proceeds only when `action !== "delete"`.
3. **`Wait Until Reminder Time`** (`Wait`, `resume: specificTime`): Pauses execution until `reminder_datetime`.
4. **`Has Phone Number?`** (`If`): Verifies a non-empty `phone_number` exists.
5. **`Place Twilio Voice Call`** (`HTTP Request` `POST` to Twilio `/Calls.json` using HTTP Basic Auth, `retryOnFail: true`):
   - `To`: `{{ ($('Receive Reminder (Webhook)').item.json.body?.phone_number ?? '').trim() }}`
   - `From`: your Twilio phone number
   - `Url`: `https://<n8n-host>/webhook/remindai-voice-start?rid=...&title=...&msg=...`

### Flow 2 — Spoken Greeting (`Twilio Voice Start`)
1. **`Twilio Voice Start (Webhook)`** (`POST /webhook/remindai-voice-start`, `responseMode: responseNode`)
2. **`Respond Start TwiML`** (`Respond to Webhook`, `Content-Type: text/xml`):
   - Speaks `msg` using `<Say voice="Polly.Aditi" language="en-IN">` inside `<Gather input="speech" language="en-IN" speechTimeout="auto" timeout="7" action="https://<n8n-host>/webhook/remindai-call-reply?...">`.
   - Includes a `<Say>` + `<Hangup/>` fallback if no speech is detected.

### Flow 3 — Handle Call Reply (`Twilio Speech Reply`)
1. **`Twilio Speech Reply (Webhook)`** (`POST /webhook/remindai-call-reply`, `responseMode: responseNode`)
2. **`Route Speech Reply`** (`Switch`):
   - **Repeat Request** (matches `repeat|again|what|pardon|sorry|didn't hear|dubara|phir`): Routes to **`Respond Repeat TwiML`**, which repeats the reminder inside a new `<Gather>`.
   - **Thank You or Default** (fallback output, handles `"Thank you"`, `"Thanks"`, `"Okay"`, `"Got it"`): Routes to **`Respond Goodbye TwiML`**, which says `"You're welcome! Wishing you a great time ahead. Goodbye!"` and ends the call with `<Hangup/>`.
3. **`Has Django Callback?`** → **`Mark Completed in Django`** (`onError: continueRegularOutput`): If `PUBLIC_BASE_URL` is configured on Django, notifies `/api/reminders/<id>/complete/` to set `status = "completed"`.

---

## 8. Environment Variables (`.env`)

```env
SECRET_KEY=your-django-secret-key
DEBUG=True
DB_NAME=your_db_name
DB_USER=your_db_user
DB_PASSWORD=your_db_password
DB_HOST=localhost
DB_PORT=5432
N8N_WEBHOOK_URL=https://<your-n8n-host>/webhook/remindai-reminder

# Optional: set when Django is deployed on a public HTTPS domain (e.g., Vercel)
# PUBLIC_BASE_URL=https://your-domain.vercel.app
```

---

## 9. Setup & Running Locally (Windows PowerShell)

1. **Activate virtual environment & install dependencies**:
   ```powershell
   . .\venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
2. **Apply migrations & create an admin/user account**:
   ```powershell
   python manage.py migrate
   python manage.py createsuperuser
   ```
3. **Run the development server**:
   ```powershell
   python manage.py runserver
   ```
   Open `http://127.0.0.1:8000/`, log in, save your E.164 phone number (`+91...`) under **Twilio Call To**, and create a reminder.
   *(Note: On a Twilio Free Trial account, any destination `To` phone number must first be verified under **Twilio Console → Phone Numbers → Verified Caller IDs**. Upgrading to Pay-As-You-Go removes this restriction for arbitrary numbers.)*

---

## 10. Verification & Automated Tests

Run system checks, JavaScript syntax validation, and the 14 Django tests (`reminders/tests.py`):

```powershell
node --check static/js/voice.js
venv\Scripts\python.exe manage.py check
venv\Scripts\python.exe manage.py test reminders
```

The test suite verifies:
- Relative 5-minute & Hinglish (`"5 mint baad"`) parsing without false advance-notice subtraction
- Title extraction (`"I have imp meeting at 11:30 AM"`, `"I have to call mom at 5 PM"`)
- Dynamic future-only quick-reply option filtering
- Recent Reminders ordering, ownership checks, inline time editing, and deletion
- Missing `UserProfile` safety & E.164 phone validation
- Zero inline/internal CSS in `home.html`
- Signed Twilio TwiML `<Gather>`/`<Hangup/>` endpoints, n8n payload structure & 404 error diagnostics, and `n8n/remindai_twilio_call_workflow.json` integrity

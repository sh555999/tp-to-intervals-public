# TrainingPeaks → intervals.icu sync

Copies the planned workouts, notes and events (races) on your TrainingPeaks calendar into intervals.icu on a schedule. It runs on GitHub Actions, which is free, and has no other service in between.

- Works with a **free (Basic) TrainingPeaks account**. It only reads your calendar.
- Structured workouts (steps with %FTP, %LTHR, %max HR or %threshold pace targets) arrive as structured intervals.icu workouts. From intervals.icu you can send them on to Garmin, Wahoo or Zwift.
- Calendar notes become intervals.icu notes. Events with an A, B or C priority become A, B or C races; events without a priority become notes named "Event: …".
- Workouts that aren't structured come across with their title, description, coach comments, planned time, distance and TSS.
- Running it again is safe: edits in TrainingPeaks update intervals.icu. A workout you delete or move in TrainingPeaks is removed from intervals.icu, today and later only. Events you made yourself in intervals.icu are never touched.

## About the "free API"

TrainingPeaks' official API is only for approved partner companies. There is no public API for individual athletes, paid or free. This script uses the private web API that app.trainingpeaks.com itself uses, logged in with your own browser cookie. The open-source tp2intervals app works the same way. Because the API isn't public:

- TrainingPeaks can change it without notice, and the sync would then stop working until the script is fixed.
- It probably goes against TrainingPeaks' terms of use. Use it for your own account only and at your own risk.
- The login cookie expires every so often. When it does, the job fails and GitHub emails you. Get a new cookie (step 1) and update the secret.

## Setup (about 10 minutes)

### 1. Get your TrainingPeaks cookie
1. Log in at https://app.trainingpeaks.com in Chrome, Edge or Firefox.
2. Open DevTools (F12), then **Application** (Chrome/Edge) or **Storage** (Firefox), then **Cookies**, then `https://app.trainingpeaks.com`.
   - If the cookie isn't listed there, look under `.trainingpeaks.com`.
3. Copy the **Value** of the cookie named `Production_tpAuth`. Keep it secret: it works like your password.

### 2. Get your intervals.icu details
At https://intervals.icu/settings, under **Developer Settings**, copy your **API key** and your **Athlete ID** (it looks like `i123456`).

### 3. Make your own private copy
On this repository's GitHub page, click **Use this template → Create a new repository**, pick a name and choose **Private**. Use a private repository: your run logs list your workout titles and coach's notes. In a public repository, GitHub pauses scheduled workflows after 60 days without activity. The free plan includes 2,000 minutes a month for private repositories, and each run takes well under a minute.

### 4. Add three secrets
In **your copy**, open **Settings → Secrets and variables → Actions → New repository secret**:

| Name | Value |
|---|---|
| `TP_AUTH_COOKIE` | the `Production_tpAuth` value |
| `INTERVALS_API_KEY` | your intervals.icu API key |
| `INTERVALS_ATHLETE_ID` | e.g. `i123456` |

### 5. Test it
Open **Actions → Sync TrainingPeaks to intervals.icu → Run workflow**. Tick **Dry run** first to see the changes without making them, then run it again with the box unticked. After that it runs by itself every 3 hours.

## Settings
In `.github/workflows/sync.yml`:
- `cron`: how often it runs (UTC). `"17 */3 * * *"` means every 3 hours; `"17 5 * * *"` means once a day at 05:17 UTC.
- `DAYS_BACK` / `DAYS_AHEAD`: the date window to sync (defaults: 7 days back, 365 days ahead). Both can also be set for a single run in the Run workflow form.

## Run it on your own computer
```bash
TP_AUTH_COOKIE=... INTERVALS_API_KEY=... INTERVALS_ATHLETE_ID=i123456 DRY_RUN=1 python3 sync.py
```
Run the tests with `python3 -m unittest discover -s tests`.

## Limits
- Only planned workouts are copied. Completed activities with nothing planned are skipped, because intervals.icu already gets those from your watch or Garmin, Strava and so on.
- Targets in watts, bpm, RPE or absolute pace aren't converted to steps. Those workouts come across as text plus planned totals, and the run log says so.
- TrainingPeaks ramp blocks come across as the separate steps TrainingPeaks stores, not as one smooth ramp.

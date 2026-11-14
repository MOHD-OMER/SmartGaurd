# SmartGaurd 1.0 — pilot release

SmartGaurd recognizes enrolled residents and staff on your building's cameras, greets them, and keeps
an entry/exit log. Everything runs on one Windows PC inside the building. Nothing is sent to the internet.

**Read "Limits of this release" before relying on it.**

## Screenshots

Demo data only: the people and cameras are sample entries, not real residents.

| | |
|---|---|
| ![Sign-in](screenshots/01-sign-in.jpg) | ![Dashboard](screenshots/02-dashboard.jpg) |
| **Sign-in** | **Dashboard**: who is inside, today's counts, live cameras, logbook |
| ![Live view](screenshots/03-live-view.jpg) | ![People](screenshots/04-people.jpg) |
| **Live view**: blue = recognized, orange = unknown | **People**: search and open any person |
| ![Person profile](screenshots/05-person-profile.jpg) | ![Enroll](screenshots/06-enroll.jpg) |
| **Person profile**: activity, face samples, delete | **Enroll**: consent notice shown before any photo is taken |
| ![Cameras](screenshots/07-cameras.jpg) | ![Events](screenshots/08-events.jpg) |
| **Cameras**: live tile and status per camera | **Events**: filters and CSV export |
| ![Settings](screenshots/09-settings.jpg) | ![Phone layout](screenshots/10-phone-layout.jpg) |
| **Settings**: password, backup, privacy summary | **Phone layout**: the same app on a small screen |

## What you need

- A Windows 10/11 PC that stays on (Intel i5 / 8 GB RAM handles 2–4 cameras).
- Python 3.10–3.13 from https://www.python.org/downloads/ — tick **"Add python.exe to PATH"** when installing.
- Internet for the one-time install only.
- Cameras: a USB webcam, or IP/CCTV cameras that offer an RTSP stream, on the same network as the PC.

## Install (once)

1. Put the SmartGaurd folder somewhere permanent, for example `C:\SmartGaurd`.
2. Double-click **`install.bat`**. It takes a few minutes and ends with "SmartGaurd is installed".

## Start and stop

Double-click **`start.bat`**. Your browser opens http://127.0.0.1:8000.

- The first time, the app asks you to create the admin password (at least 10 characters).
- After that, sign in as **`admin`** with that password.
- Two minimized windows appear on the taskbar (cameras and app). Leave them running.
- To stop SmartGaurd, double-click **`stop.bat`**.

To start SmartGaurd automatically when the PC is switched on: press `Win+R`, type `shell:startup`,
and put a shortcut to `start.bat` in the folder that opens.

## The app

| Page | What it is for |
|---|---|
| Dashboard | Who is inside, today's counts, live cameras, the logbook of latest detections, activity by hour |
| Live view | All cameras live in the browser. Blue box = recognized, orange box = unknown |
| Events | The full log with filters (type, camera, person, dates) and CSV export |
| People | Everyone enrolled. Open a person to see their activity, add face photos or delete them |
| Cameras | Add and remove cameras, see which are online |
| Audit log | Every change made in the app |
| Settings | Change the password, back up the database, see how data is handled |

## Set up

**1. Add cameras** (Cameras page)

| Field | What to enter |
|---|---|
| Name | e.g. `Main gate in` |
| Source | `0` for a USB webcam, or the camera's RTSP address (see below) |
| Zone | gate, lobby or lift |
| Direction | `in` logs an **entry**, `out` logs an **exit**, `both` just logs that the person was seen |

The camera's picture appears within about 15 seconds. For "Inside now" to work, use one camera facing
people coming in (`in`) and one facing people going out (`out`).

RTSP addresses for common brands (replace user, password and IP; write `@` in a password as `%40`):

- Hikvision / Prama: `rtsp://user:pass@IP:554/Streaming/Channels/101`
- CP Plus / Dahua: `rtsp://user:pass@IP:554/cam/realmonitor?channel=1&subtype=0`

If the address plays in VLC (Media → Open Network Stream), it will work in SmartGaurd.

**2. Enroll people** (People → Enroll person)

- Read the consent notice to the person. Enroll them only if they agree.
- Upload 3–5 clear photos: one face per photo, looking at the camera, slightly different angles,
  taken in lighting similar to where the camera is.
- Photos are converted to a face template and then discarded. They are never saved.
- If someone is not recognized reliably, open them on the People page and add more photos.

**3. Camera placement** matters more than anything else:

- Mount the camera near face height, facing people as they walk towards it. Cameras high on a wall
  looking down at heads will not recognize people.
- Faces should be lit from the front. Avoid a bright door or window behind people.
- People are recognized up to about 2–3 metres from the camera.

## Data and privacy

- **Removing someone**: People → open the person → Delete. This removes their face template and all
  their log entries immediately. Do this when a resident moves out or withdraws consent.
- **Automatic deletion**: log entries older than 90 days are deleted automatically.
- **Unknown faces** are logged as "unknown" with a time and camera. No picture of them is kept.
- **Live view**: to show cameras in the browser, each camera keeps one current picture in
  `data\live`, overwritten several times a second and deleted when the camera stops. It is never archived.
- **Backup**: Settings → Back up now writes a copy to `data\backups`. Backups contain face data, so
  keep them somewhere safe. To restore, stop SmartGaurd and copy a backup over `data\smartgaurd.db`.

## Limits of this release

- **No anti-spoofing.** A printed photo or a phone screen showing an enrolled person's face can be
  recognized as that person. **Do not connect SmartGaurd to a door, gate or lift lock.** Use it to
  assist the guard and to keep a log, not to grant access on its own.
- **Accuracy is not yet measured for your site.** Expect some missed recognitions in poor light, with
  masks, or at steep angles. Report any wrong-name matches immediately — the match threshold can be tuned.
- **The app works only on the SmartGaurd PC itself** (it is not reachable from other computers).
- **Data on disk is not encrypted by SmartGaurd.** Turn on BitLocker for the PC's drive, lock the PC
  when unattended, and keep it in a secure room. Camera passwords are stored in the database.
- **Legal:** face data is sensitive personal data. Before going live you need the society's written
  approval, "Face recognition in use" signs at the cameras, and a lawyer's review of the consent
  wording (India: Digital Personal Data Protection Act, 2023).
- One admin account. No lift people-counting yet.

## Troubleshooting

| Problem | What to do |
|---|---|
| "Python 3.10 to 3.13 is required" | Install Python 3.12 from python.org with "Add python.exe to PATH" ticked, then run `install.bat` again. |
| Browser says the site can't be reached | Wait 10 seconds and refresh. If it persists, run `stop.bat`, then `start.bat`. |
| Camera stays "Offline" | Check the source address in VLC. Close other apps using the webcam. Look in `data\logs\camera-N.log`. |
| Camera shows "Reconnecting" | The stream dropped. SmartGaurd retries every 2 seconds by itself; check the camera's network or power. |
| Picture is delayed or slow | Use the camera's sub stream, or lower its resolution; keep the PC on a wired network. |
| Enrolled person shows as Unknown | Open them on the People page and add 3–5 photos taken where the camera is. |
| "Too many failed sign-ins" | Wait 5 minutes. |
| Forgot the admin password | Run `stop.bat`, then in the SmartGaurd folder run `.venv\Scripts\python admin.py set-password`, then `start.bat`. |
| Port 8000 already in use | Another program is using it. Close it, or restart the PC. |

Logs for support are in `data\logs`. All data is in the `data` folder; deleting that folder erases everything.

## Advanced (command line)

Run these in the SmartGaurd folder as `.venv\Scripts\python smartgaurd.py <command>`:

```
list                       people enrolled
events --limit 50          recent events
cameras                    saved cameras
delete 3                   delete person #3 and all their data
serve --windows            camera service that also opens a desktop window per camera
run --camera-id 1          run one saved camera in a window
enroll --name "Rahul" --phone 9876543210 --flat A-101 --consent     enroll from the webcam
backup                     copy the database to data\backups
selftest                   check the installation
```

Set the environment variable `SMARTGAURD_DATA` to keep the data folder somewhere else.
Developers: `pip install httpx`, then `python test_admin.py` runs the app's tests.

## Licenses

SmartGaurd uses the YuNet (MIT) and SFace (Apache 2.0) face models from OpenCV, and the IBM Plex and
Barlow fonts (SIL Open Font License). See `THIRD_PARTY_NOTICES.txt` and the `licenses` folder.

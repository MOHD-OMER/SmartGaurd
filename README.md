<h1 align="center">SmartGaurd</h1>

<p align="center"><b>On-premise face recognition for building entrances</b><br>
Greets enrolled residents and staff, logs every entry and exit, and keeps all face data on one PC inside the building.</p>

<p align="center"><i>Version 1.0 · Pilot release · Windows 10/11 · Nothing leaves the premises</i></p>

> **Read [Limits of this release](#limits-of-this-release) before relying on SmartGaurd.**

---

## Contents

- [Screenshots](#screenshots)
- [Requirements](#requirements)
- [Installation](#installation)
- [Starting and stopping](#starting-and-stopping)
- [The application](#the-application)
- [Setup](#setup)
- [Data and privacy](#data-and-privacy)
- [Limits of this release](#limits-of-this-release)
- [Troubleshooting](#troubleshooting)
- [Command line reference](#command-line-reference)
- [Licenses](#licenses)

---

## Screenshots

<p align="center"><sub>Demo data only. The people and cameras shown are sample entries, not real residents.</sub></p>

<table align="center">
  <tr>
    <td align="center" width="50%"><img src="screenshots/02-dashboard.jpg" alt="Dashboard" width="100%"><br><b>Dashboard</b><br><sub>Who is inside, today's counts, live cameras, logbook and activity by hour</sub></td>
    <td align="center" width="50%"><img src="screenshots/03-live-view.jpg" alt="Live view" width="100%"><br><b>Live view</b><br><sub>Every camera in the browser. Blue box: recognized. Orange box: unknown.</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="screenshots/04-people.jpg" alt="People" width="100%"><br><b>People</b><br><sub>Search and open anyone enrolled</sub></td>
    <td align="center"><img src="screenshots/05-person-profile.jpg" alt="Person profile" width="100%"><br><b>Person profile</b><br><sub>Recent activity, face samples and deletion</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="screenshots/06-enroll.jpg" alt="Enrollment" width="100%"><br><b>Enrollment</b><br><sub>The consent notice is shown before any photo is taken</sub></td>
    <td align="center"><img src="screenshots/07-cameras.jpg" alt="Cameras" width="100%"><br><b>Cameras</b><br><sub>Status and live picture for each camera</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="screenshots/08-events.jpg" alt="Events" width="100%"><br><b>Events</b><br><sub>Filter by type, camera, person and date. Export as CSV.</sub></td>
    <td align="center"><img src="screenshots/09-settings.jpg" alt="Settings" width="100%"><br><b>Settings</b><br><sub>Password, backups and a plain summary of how data is handled</sub></td>
  </tr>
  <tr>
    <td align="center" colspan="2"><img src="screenshots/01-sign-in.jpg" alt="Sign-in" width="60%"><br><b>Sign-in</b><br><sub>The admin account is protected by a password, with lockout after repeated failures</sub></td>
  </tr>
  <tr>
    <td align="center" colspan="2"><img src="screenshots/10-phone-layout.jpg" alt="Phone layout" width="30%"><br><b>Phone layout</b><br><sub>The same interface on a small screen</sub></td>
  </tr>
</table>

---

## Requirements

- A Windows 10/11 PC that stays on. An Intel i5 with 8 GB RAM handles 2–4 cameras.
- Python 3.10 to 3.13 from [python.org](https://www.python.org/downloads/). Tick **Add python.exe to PATH** during installation.
- Internet access for the one-time installation only.
- Cameras: a USB webcam, or IP/CCTV cameras that offer an RTSP stream on the same network as the PC.

## Installation

1. Place the SmartGaurd folder somewhere permanent, for example `C:\SmartGaurd`.
2. Double-click **`install.bat`**. It takes a few minutes and ends with *SmartGaurd is installed*.

## Starting and stopping

- Double-click **`start.bat`**. Your browser opens http://127.0.0.1:8000.
- On the first start, create the admin password (at least 10 characters).
- Afterwards, sign in as **`admin`**.
- Two minimized windows appear on the taskbar, one for the cameras and one for the app. Leave them running.
- Double-click **`stop.bat`** to shut SmartGaurd down.

To start SmartGaurd automatically when the PC switches on, press `Win+R`, type `shell:startup`, and place a shortcut to `start.bat` in the folder that opens.

## The application

| Page | Purpose |
|---|---|
| **Dashboard** | Who is inside, today's counts, live cameras, the latest detections and activity by hour |
| **Live view** | All cameras in the browser. Blue box: recognized. Orange box: unknown. |
| **Events** | The full log, filterable by type, camera, person and date, with CSV export |
| **People** | Everyone enrolled. Open a person to see their activity, add face photos or delete them |
| **Cameras** | Add or remove cameras and see which are online |
| **Audit log** | A record of every change made in the app |
| **Settings** | Change the password, back up the database and review how data is handled |

## Setup

### 1. Add cameras

Open **Cameras** and enter:

| Field | Value |
|---|---|
| Name | For example `Main gate in` |
| Source | `0` for a USB webcam, or the camera's RTSP address |
| Zone | `gate`, `lobby` or `lift` |
| Direction | `in` logs an **entry**, `out` logs an **exit**, `both` logs a sighting only |

The picture appears within about 15 seconds. For the **Inside now** list to work, use one camera facing people coming in (`in`) and another facing people going out (`out`).

RTSP addresses for common brands (replace `user`, `pass` and `IP`; write `@` in a password as `%40`):

- Hikvision / Prama: `rtsp://user:pass@IP:554/Streaming/Channels/101`
- CP Plus / Dahua: `rtsp://user:pass@IP:554/cam/realmonitor?channel=1&subtype=0`

If an address plays in VLC (*Media → Open Network Stream*), it will work in SmartGaurd.

### 2. Enroll people

Open **People → Enroll person**.

- Read the consent notice to the person, and enroll them only if they agree.
- Upload 3–5 clear photos: one face per photo, looking at the camera, from slightly different angles, in lighting similar to the camera's.
- Photos are converted into a face template and then discarded. They are never stored.
- If someone is not recognized reliably, open their profile and add more photos.

### 3. Position the cameras

Camera placement matters more than anything else.

- Mount each camera near face height, facing people as they walk towards it. A camera high on a wall looking down at heads will not recognize anyone.
- Light faces from the front, and avoid a bright door or window behind people.
- Recognition works up to about 2–3 metres from the camera.

## Data and privacy

- **Deleting a person** removes their face template and every log entry about them, immediately. Do this when a resident moves out or withdraws consent.
- **Automatic deletion:** log entries older than 90 days are removed automatically.
- **Unknown faces** are logged with a time and camera. No picture of an unknown person is kept.
- **Live view** keeps one current picture per camera in `data\live`. It is overwritten several times a second, deleted when the camera stops, and never archived.
- **Backups** are created from Settings and saved to `data\backups`. They contain face data, so store them securely. To restore, stop SmartGaurd and copy a backup over `data\smartgaurd.db`.

## Limits of this release

- **No anti-spoofing.** A printed photo or a phone screen showing an enrolled person's face can be recognized as that person. **Do not connect SmartGaurd to a door, gate or lift lock.** Use it to assist the guard and keep a log, not to grant access on its own.
- **Accuracy is not yet measured for your site.** Expect some missed recognitions in poor light, with masks, or at steep angles. Report wrong-name matches immediately, since the match threshold can be tuned.
- **Local access only.** The app runs on the SmartGaurd PC and is not reachable from other computers.
- **No encryption at rest.** Turn on BitLocker for the PC's drive, lock the PC when unattended, and keep it in a secure room. Camera passwords are stored in the database.
- **Legal requirements.** Face data is sensitive personal data. Before going live you need the society's written approval, *Face recognition in use* signs at each camera, and a lawyer's review of the consent wording (India: Digital Personal Data Protection Act, 2023).
- One admin account, and no lift people-counting yet.

## Troubleshooting

| Problem | Solution |
|---|---|
| *Python 3.10 to 3.13 is required* | Install Python 3.12 from python.org with **Add python.exe to PATH** ticked, then run `install.bat` again. |
| The browser cannot reach the site | Wait 10 seconds and refresh. If it persists, run `stop.bat`, then `start.bat`. |
| A camera stays *Offline* | Check the source address in VLC, and close other apps that use the webcam. See `data\logs\camera-N.log`. |
| A camera shows *Reconnecting* | The stream dropped. SmartGaurd retries every 2 seconds on its own. Check the camera's network connection and power. |
| The picture is slow or delayed | Use the camera's sub stream or a lower resolution, and connect the PC by cable. |
| An enrolled person shows as *Unknown* | Open their profile and add 3–5 photos taken where the camera is. |
| *Too many failed sign-ins* | Wait 5 minutes. |
| Forgotten admin password | Run `stop.bat`, then run `.venv\Scripts\python admin.py set-password` in the SmartGaurd folder, then `start.bat`. |
| Port 8000 is in use | Close the other program, or restart the PC. |

Support logs are in `data\logs`. All data lives in the `data` folder. Deleting that folder erases everything.

## Command line reference

Run these from the SmartGaurd folder as `.venv\Scripts\python smartgaurd.py <command>`:

```
list                  list enrolled people
events --limit 50     show recent events
cameras               list saved cameras
delete 3              delete person #3 and all their data
serve --windows       run the camera service, with a desktop window per camera
run --camera-id 1     run one saved camera in a window
enroll --name "Rahul" --phone 9876543210 --flat A-101 --consent
                      enroll a person from the webcam
backup                copy the database to data\backups
selftest              check the installation
```

Set `SMARTGAURD_DATA` to keep the data folder somewhere else.

For developers: `pip install httpx`, then run `python test_admin.py` to execute the application's tests.

## Licenses

SmartGaurd uses the YuNet (MIT) and SFace (Apache 2.0) face models from OpenCV, and the IBM Plex and Barlow fonts (SIL Open Font License). See [`THIRD_PARTY_NOTICES.txt`](THIRD_PARTY_NOTICES.txt) and the `licenses` folder.

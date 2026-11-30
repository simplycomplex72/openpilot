# comma4-f150: smoother curve speed control for the 2021–2023 Ford F-150 (comma four, stock ACC)

A small, focused fork of [BluePilot](https://github.com/BluePilotDev/bluepilot), the Ford-focused fork of
[sunnypilot](https://github.com/sunnypilot/sunnypilot) / [openpilot](https://github.com/commaai/openpilot).
Everything else is stock BluePilot. This branch mainly changes **how the cruise set speed is managed in curves** when
openpilot drives with Ford's **stock adaptive cruise** and sunnypilot's **ICBM** (Intelligent Cruise Button
Management). It also adds an optional **steering-wheel bookmark** button with **voice notes**, and an optional **nightly upload** of drives to your own R2 bucket, both off by default.

**Install** (on the comma device, *Custom Software*): `installer.comma.ai/simplycomplex72/comma4-f150`

**Base:** BluePilot `bp-7.1-dev` (7.1 beta, sunnypilot 2026.003.000). Upstream fixes are merged regularly.

---

## Who it's for
- Ford F-150 **2021–2023 (MK14, CAN FD)**: `FORD_F_150_MK14`. Other CAN FD Fords using stock ACC + ICBM will probably behave the same, but they're untested.
- comma four (also expected to work on comma 3X; untested).
- You use **Smart Cruise Control** (Map and/or Vision curve slowdown) with **ICBM**, and find the slowdowns jerky: braking in the curve, set speed bouncing, speeding back up mid-curve.

If you use BluePilot's own openpilot longitudinal (alpha), none of these changes apply. ICBM is stock-ACC only.

## Test vehicle
| | |
|---|---|
| Vehicle | 2021 Ford F-150 SuperCrew 4x4 (hybrid battery data present on the bus) |
| Platform | `FORD_F_150_MK14`, CAN FD, Co-Pilot360 Assist 2.0 |
| Device | comma four (`mici`, os04c10 road camera), AGNOS 18.5 |
| Longitudinal | Ford stock ACC + ICBM |
| Lateral | BluePilot curvature mode (`FordPrefLateralControl=0`) |
| Model | WMI V12 (via Model Manager) |
| Maps | mapd offline OSM (WA, OR, CA, ID, NV, UT) |
| Driving | mostly highway, 55–75 mph |

ECU firmware on the test truck, for fingerprint comparison:

| ECU | Address | Version |
|---|---|---|
| engine | 0x7e0 | ML3A-14C204-TRK |
| fwdRadar | 0x764 | ML3T-14D049-AK |
| fwdCamera | 0x706 | ML3T-14H102-ABR |
| abs | 0x760 | PL34-2D053-CC |
| eps | 0x730 | ML3V-14D003-BC |
| shiftByWire | 0x732 | ML3P-7P470-AJ |

## What's changed, and why (measured on the test truck)
Every change to an upstream file is wrapped in `# comma4: ...` / `# End comma4`, so `grep -rn "comma4:"` finds them all.

### 1. Gentler, earlier map curve slowdown
`sunnypilot/selfdrive/controls/lib/smart_cruise_control/map_controller.py`

| | stock | comma4 |
|---|---|---|
| `TARGET_ACCEL` | −1.2 m/s² | **−0.7** |
| `TARGET_JERK` | −0.6 m/s³ | **−0.4** |
| `TARGET_OFFSET` | 1.0 s | **1.5** |

Logged map episodes activated at curve entry and braked *inside* the curve, at up to −1.36 m/s² while already cornering at about 2 m/s².

### 2. Smoother ICBM set-speed changes
`sunnypilot/selfdrive/car/intelligent_cruise_button_management/controller.py`

- **Reversal filter.** Upstream `HYST_GAP` is 0, so ICBM chased every 1–2 mph wobble. With SCC Vision that meant 187 presses, 273 set-speed changes and **114 up/down reversals in 37 minutes**. While a curve or speed-limit source drives the target, a direction change under 2 mph (3 km/h) is now held. Moves in the same direction pass, so it still lands exactly on target, with no deadband offset. Plain cruise, including the driver's own +/−, is never filtered. A replay of the logged targets shows −81% reversals.
- **Walk limiter.** Ford's ACC brakes roughly in proportion to the set-speed gap: −2 mph → −0.5 to −0.8 m/s²; −6 to −7 mph → **−1.4 to −1.6 m/s²**. The set speed is now kept within 3 mph (5 km/h) of actual speed while ICBM moves it, so it steps down and back up gently.

### 3. No speeding up while still cornering
Same file. Logged map episodes released the curve target mid-curve, and ICBM pressed straight back up, giving +0.6–0.7 m/s² of acceleration at about 2 m/s² of lateral acceleration. Raising the set speed is now held while `|vEgo × yawRate| > 1.5 m/s²`, and released below 1.2.

### 4. Steering-wheel bookmarks and voice notes (optional, off by default)
`bluepilot/selfdrive/bookmarkd.py` and `selfdrive/ui/bp/mici/onroad/note_indicator.py` (new). Small edits to `sunnypilot/mads/mads.py`, both `selfdrive/ui/**/layouts/main.py`, `selfdrive/ui/bp/mici/onroad/hud_renderer_bp.py`, `system/manager/process_config.py`, `system/loggerd/deleter.py` and `common/params_keys.h`.

| Setting | What it does |
|---|---|
| `BPLaneButtonBookmark` | The wheel's **lane-keeping button** saves a bookmark, the same as tapping the on-screen bookmark. "Bookmark Saved" appears, the segment is kept on the device, and it's flagged on the comma connect timeline. MADS then ignores the button. With MADS, lateral control already engages and disengages with cruise, so the button isn't needed for that. |
| `BPBookmarkVoiceNote` | Each bookmark also records a **voice note**. The first press (wheel or screen) bookmarks and starts recording, and the next press stops it. A note stops by itself after 90 s. The note includes the **10 s before the press**, held only in memory until then, so a reaction like "it braked in the curve again" is captured even if it came before your hand reached the button. A pulsing **REC 0:12** badge shows at the top of the comma four screen while recording, then "Note saved". |

**Where notes go:** `/data/media/0/comma4_notes/`, as `<route>--<segment>--<time>.wav` (16 kHz mono) with a `.json` file that lines the note up with the drive log. They're kept outside the route folders so comma's uploader and deleter leave them alone. The folder is capped at 500 MB (about 2.5 hours of notes), and the oldest are removed first. Audio comes from the microphone stream openpilot already runs (`micd`); nothing is recorded unless you press.

**Bookmarks keep more:** the deleter now protects the **20** most recent bookmarks instead of 5. Each bookmark keeps its segment and the two before it, which comes to about 100 MB per minute with both road cameras.

**How it works:** msgq allows only one publisher per message type. So the UI now sends only `bookmarkButton`, and the new `bp_bookmarkd` process turns screen taps and wheel presses into `userBookmark`. This is the same split upstream openpilot used in its former feedbackd. Each bookmark and note is also logged (`comma4_bookmark`, `comma4_note_saved`).

To turn these on (there's no settings toggle yet), run this on the device over SSH:
```
cd /data/openpilot && python3 -c "from openpilot.common.params import Params; p = Params(); p.put_bool('BPLaneButtonBookmark', True); p.put_bool('BPBookmarkVoiceNote', True)"
```
The badge is drawn only on the comma four (mici) UI. A comma 3X shows only "Bookmark Saved".

### 5. Nightly upload to your own R2 bucket (optional, off by default)
`bluepilot/system/r2_uploader.py` (new); one entry in `system/manager/process_config.py`

While the truck is parked (offroad), `bp_r2_uploader` copies drives to a Cloudflare R2 bucket, or any S3-compatible one, that you own. It does nothing until `/data/comma4/r2.json` exists. That file holds the endpoint, bucket, folder prefix, an access key limited to that bucket, and a list of Wi-Fi names to skip; it's created with mode 600 and isn't included in settings backups.

- **When it runs:** offroad only. It uses Wi-Fi only: never cellular, never a network the comma marks as metered, never a network on the skip list, and not when it can't read the network name.
- **Order:** most important first, so a short night still saves what matters:
  1. voice notes
  2. bookmarked moments (the bookmarked minute, the two before it and the one after, with log and both road videos, plus a `bookmark` marker)
  3. the full log of every drive
  4. road and wide video of everything else, oldest first
  The small preview copies (`qlog`, `qcamera`) are skipped because they duplicate the full files.
- **Resuming:** each file is marked uploaded only after the bucket accepts it, so an interrupted night picks up where it stopped. Status is written to `/data/comma4/r2_status.json`.
- **Layout:** objects land at `<prefix>/realdata/<route>--<segment>/<file>` and `<prefix>/notes/<file>`, mirroring the device, so review tools can read a download directly.
- **Size:** about 92 MB per minute of driving with both cameras, or about 12 MB per minute for logs alone.
- **Power after parking** (`bluepilot/system/r2_power.py`, one condition in `system/hardware/power_monitoring.py`): set **Max Time Offroad** short (10 minutes). While an upload is actually running, the comma stays on past that timer, up to `BPUploadMaxOnMin` minutes after parking (default 180; 0 turns this off). It powers off as soon as the upload finishes, the Wi-Fi drops, uploads keep failing, the cap is reached, or the car battery reads below 12.2 V. The stock low-voltage cutoff still applies.
  - Why this matters on a comma four: it reports 0 W of power draw, so the stock "stop after using 30 Wh of the car battery" rule never counts down. Without a short Max Time Offroad, a parked comma four stays on for up to 30 hours (the default) or until the battery falls to 11.8 V.
- **Speed:** check what your Wi-Fi delivers where the truck parks. Through a truck body at the edge of a home network it can be well under 1 MB/s, which covers logs and bookmarks but not every minute of video.

**What these changes don't touch:**
- steering
- panda safety
- Ford's ACC following distance and automatic emergency braking

ICBM only presses the cruise +/− buttons. Ford's ACC still decides braking and spacing, and still slows for vehicles ahead.

## Recommended settings for this branch
| Setting | Value | Note |
|---|---|---|
| Intelligent Cruise Button Management | On | Required for curve slowdown with stock ACC |
| Smart Cruise Control – Map | On | Needs offline maps: Settings → OSM → download your state(s) |
| Smart Cruise Control – Vision | Off | Its target is noisy (14–44 mph/s jitter measured); Map is steadier |
| Speed Limit mode | Information | Assist mode has an open cruise-down bug (BluePilot #196) |
| Driving model | WMI V12 or SC | Both reported good on F-150 angle/curvature lateral |
| Max Time Offroad | 10 min | comma four only: the stock battery-budget shutdown doesn't work on it (see section 5) |

## Safety
This is a driver-assistance system. You are responsible for the vehicle at all times. Keep your hands ready and eyes on the road. Ford's lane-keeping interface can't steer tight turns (50 m radius floor). Test any change on familiar roads first.

## Keeping up with BluePilot
- `comma4-f150` follows BluePilot's development branch (`bp-7.1-dev`, then `bp-stable` once 7.1 ships). Upstream is merged in; history isn't rewritten.
- Devices on this branch update through the normal on-device updater.
- To go back to stock BluePilot, reinstall with `installer.comma.ai/BluePilotDev/bp-7.1-dev`.

## Feedback
Open an issue on this repo with your vehicle, model year, device, BluePilot version, and the time of the event in a shared route (comma connect). Changes that hold up are offered upstream to BluePilot and sunnypilot.

## Credits and license
All credit for the platform goes to [comma.ai](https://comma.ai), [sunnypilot](https://github.com/sunnypilot/sunnypilot), [BluePilot](https://github.com/BluePilotDev/bluepilot) and [pfeiferj/mapd](https://github.com/pfeiferj/mapd). Licensed under the same terms as upstream (see `LICENSE`, `LICENSE.md`).

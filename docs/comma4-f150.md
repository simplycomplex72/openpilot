# comma4-f150: smoother curve speed control for the 2021–2023 Ford F-150 (comma four, stock ACC)

A small, focused fork of [BluePilot](https://github.com/BluePilotDev/bluepilot), the Ford-focused fork of
[sunnypilot](https://github.com/sunnypilot/sunnypilot) / [openpilot](https://github.com/commaai/openpilot).
Everything else is stock BluePilot. This branch mainly changes **how the cruise set speed is managed in curves** when
openpilot drives with Ford's **stock adaptive cruise** and sunnypilot's **ICBM** (Intelligent Cruise Button
Management). It also adds an optional **steering-wheel bookmark** button, off by default.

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

### 4. Steering-wheel bookmark (optional, off by default)
`bluepilot/selfdrive/bookmarkd.py` (new); small edits to `sunnypilot/mads/mads.py`, both `selfdrive/ui/**/layouts/main.py`, `system/manager/process_config.py` and `common/params_keys.h`

With MADS, lateral control already engages and disengages with cruise, so the wheel's **lane-keeping button** isn't needed for it. Set `BPLaneButtonBookmark` to on and a press of that button **saves a bookmark**, the same as tapping the on-screen bookmark: "Bookmark Saved" appears, the segment is kept on the device, and it's flagged on the comma connect timeline. MADS then ignores the button. With the setting off (the default), nothing changes.

msgq allows only one publisher per message type. So the UI now sends only `bookmarkButton`, and the new `bp_bookmarkd` process turns both screen taps and wheel presses into `userBookmark`. This is the same split upstream openpilot used in its former feedbackd. Each bookmark also logs a `comma4_bookmark` event recording whether it came from the screen or the wheel.

To turn it on (no settings toggle yet), run this on the device over SSH:
```
cd /data/openpilot && python3 -c "from openpilot.common.params import Params; Params().put_bool('BPLaneButtonBookmark', True)"
```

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

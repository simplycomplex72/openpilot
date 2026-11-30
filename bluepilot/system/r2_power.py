"""comma4: let a running drive upload keep the comma on after parking, within limits.

The regular "Max Time Offroad" setting decides when a parked comma powers itself off. With the drive upload set up
(bluepilot/system/r2_uploader.py), a short timer would cut the upload off, and a long one keeps the comma on all
night even when there is nothing to send. So: set Max Time Offroad short (10 minutes), and while bp_r2_uploader is
actually sending, this holds the power-off back, up to BPUploadMaxOnMin minutes after parking (default 180).
The comma powers off as soon as the upload finishes, the Wi-Fi drops, uploads keep failing, the cap is reached, or
the car battery reads below MIN_CAR_VOLTAGE_MV. The stock low-voltage cutoff and every other shutdown rule still apply.

Kept free of heavy imports: hardwared calls this, and only once the regular timer has run out.
"""
import json
import os
import time

STATUS = "/data/comma4/r2_status.json"   # written by bp_r2_uploader
DEFAULT_MAX_ON_MIN = 180
UPLOADING_FRESH_S = 15 * 60   # one large file on a slow link can take minutes, and the status is written per file
ERROR_FRESH_S = 3 * 60        # rides out a retry or two (30 s, 60 s, 120 s), not a broken setup
MIN_CAR_VOLTAGE_MV = 12200    # a rested 12 V battery below this is already about half empty: don't add to it


def upload_holds_power(params, offroad_time_s: float, car_voltage_mV: float, status_path: str = STATUS,
                       now: float | None = None) -> bool:
  """True while the upload should keep a parked comma on past Max Time Offroad. Any surprise means False, so the
  regular power-off rules win and hardwared never crashes over this."""
  try:
    return _holds(params, offroad_time_s, car_voltage_mV, status_path, now)
  except Exception:
    return False


def _holds(params, offroad_time_s, car_voltage_mV, status_path, now) -> bool:
  try:
    max_on_min = params.get("BPUploadMaxOnMin")
  except Exception:   # e.g. a build that doesn't know the key yet
    max_on_min = None
  if max_on_min is None:
    max_on_min = DEFAULT_MAX_ON_MIN
  if max_on_min <= 0 or offroad_time_s >= max_on_min * 60:
    return False
  if car_voltage_mV < MIN_CAR_VOLTAGE_MV:
    return False
  # file mtimes are wall-clock, so compare with wall-clock; a clock jump makes the age look stale or negative,
  # and both of those let the comma power off
  age_s = (time.time() if now is None else now) - os.stat(status_path).st_mtime  # noqa: TID251
  with open(status_path) as f:
    state = json.load(f).get("state")
  if age_s < 0:
    return False
  if state == "uploading":
    return age_s < UPLOADING_FRESH_S
  if state == "error":
    return age_s < ERROR_FRESH_S
  return False

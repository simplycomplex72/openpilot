#!/usr/bin/env python3
"""comma4: upload drives to your own Cloudflare R2 (or any S3-compatible) bucket while parked.

Off unless /data/comma4/r2.json exists. Runs only offroad, only on Wi-Fi that isn't metered and isn't listed in
`skip_ssids`, and never if the network name can't be read. Config (mode 600, written by the setup script):
  {"endpoint": "https://<account>.r2.cloudflarestorage.com", "bucket": "...", "prefix": "f150",
   "access_key_id": "...", "secret_access_key": "...", "skip_ssids": ["..."]}

What goes up, most important first, so a short night still saves what matters:
  0. voice notes (<media>/comma4_notes)
  1. bookmarked moments: each preserved segment, the two before it (which the deleter also keeps) and the one after,
     with rlog, road and wide video, plus an empty `bookmark` marker object
  2. the full log (rlog) of every finished segment
  3. road and wide video of every other finished segment, oldest first (the deleter removes the oldest first)
The small preview copies (qlog, qcamera) are skipped: they duplicate rlog and fcamera. Segments still being written
(any .lock file) are skipped. Objects land at <prefix>/realdata/<route>--<seg>/<file> and <prefix>/notes/<file>,
mirroring the device so review tools can read a download directly. A file is marked uploaded with the
`user.comma4_r2` xattr only after the bucket accepted it, so an interrupted night resumes where it stopped.
Status for scripts: /data/comma4/r2_status.json.
"""
import datetime
import glob
import hashlib
import hmac
import json
import os
import subprocess
import time
import urllib.parse

import requests

import openpilot.cereal.messaging as messaging
from openpilot.common.hardware.hw import Paths
from openpilot.common.swaglog import cloudlog

CONFIG = "/data/comma4/r2.json"
STATUS = "/data/comma4/r2_status.json"
ATTR = "user.comma4_r2"
PRESERVE_ATTR = "user.preserve"
SEGMENT_FILES = ("rlog.zst", "fcamera.hevc", "ecamera.hevc")
VIDEO_FILES = ("fcamera.hevc", "ecamera.hevc")
RESCAN_S = 600.0
CHUNK = 1 << 20


# ---- xattrs (functions so tests can swap them) ----
def get_flag(path: str, name: str = ATTR) -> bool:
  try:
    return os.getxattr(path, name) == b"1"
  except OSError:
    return False


def set_flag(path: str, name: str = ATTR) -> None:
  os.setxattr(path, name, b"1")


# ---- what to upload ----
def notes_root() -> str:
  return os.path.join(os.path.dirname(Paths.log_root().rstrip("/")), "comma4_notes")


def split_dir(name: str):
  route, _, seg = name.rpartition("--")
  return (route, int(seg)) if route and seg.isdigit() else None


def finished_segments(root: str) -> dict:
  """{(route, seg): path} for segment folders with no .lock files."""
  out = {}
  try:
    names = os.listdir(root)
  except OSError:
    return out
  for name in names:
    rs = split_dir(name)
    path = os.path.join(root, name)
    if rs is None or not os.path.isdir(path):
      continue
    try:
      if any(f.endswith(".lock") for f in os.listdir(path)):
        continue
    except OSError:
      continue
    out[rs] = path
  return out


def build_queue(root: str, notes: str, prefix: str) -> list[tuple[int, str, str]]:
  """(priority, local path, object key) for everything not yet uploaded, most important first."""
  segs = finished_segments(root)
  # oldest first: routes are named by a counter, segments by number
  order = sorted(segs, key=lambda rs: (rs[0], rs[1]))
  items, seen = [], set()

  def add(prio, path, key):
    if path not in seen and os.path.exists(path) and not get_flag(path):
      seen.add(path)
      items.append((prio, path, key))

  for f in sorted(glob.glob(os.path.join(notes, "*.wav")) + glob.glob(os.path.join(notes, "*.json"))):
    add(0, f, f"{prefix}/notes/{os.path.basename(f)}")

  bookmarked = set()
  for route, seg in order:
    if get_flag(segs[(route, seg)], PRESERVE_ATTR):
      for s in range(seg - 2, seg + 2):
        if (route, s) in segs:
          bookmarked.add((route, s))
  for rs in order:
    if rs in bookmarked:
      path = segs[rs]
      name = os.path.basename(path)
      for f in SEGMENT_FILES:
        add(1, os.path.join(path, f), f"{prefix}/realdata/{name}/{f}")
      if get_flag(path, PRESERVE_ATTR) and not get_flag(path):
        items.append((1, path, f"{prefix}/realdata/{name}/bookmark"))   # marker object; the folder holds the flag

  for rs in order:
    path = segs[rs]
    add(2, os.path.join(path, "rlog.zst"), f"{prefix}/realdata/{os.path.basename(path)}/rlog.zst")
  for rs in order:
    if rs not in bookmarked:
      path = segs[rs]
      for f in VIDEO_FILES:
        add(3, os.path.join(path, f), f"{prefix}/realdata/{os.path.basename(path)}/{f}")

  items.sort(key=lambda x: x[0])   # stable: keeps oldest-first inside each priority
  return items


# ---- network rules ----
def current_ssid() -> str | None:
  for cmd, parse in ((["nmcli", "-t", "-f", "ACTIVE,SSID", "dev", "wifi"],
                      lambda out: next((ln[4:] for ln in out.splitlines() if ln.startswith("yes:")), None)),
                     (["iw", "dev", "wlan0", "link"],
                      lambda out: next((ln.split("SSID:", 1)[1].strip() for ln in out.splitlines() if "SSID:" in ln), None))):
    try:
      out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
      continue
    ssid = parse(out)
    if ssid:
      return ssid.replace("\\:", ":")
  return None


def network_ok(device_state, skip_ssids, ssid_fn=current_ssid) -> tuple[bool, str]:
  if str(device_state.networkType) != "wifi":
    return False, f"not on Wi-Fi ({device_state.networkType})"
  if device_state.networkMetered:
    return False, "Wi-Fi is metered"
  ssid = ssid_fn()
  if ssid is None:
    return False, "can't read Wi-Fi name"
  if ssid in skip_ssids:
    return False, f"skipped network {ssid}"
  return True, ssid


# ---- S3 SigV4 PUT ----
def _hmac(key: bytes, msg: str) -> bytes:
  return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def file_sha256(path: str) -> tuple[str, int]:
  h, n = hashlib.sha256(), 0
  with open(path, "rb") as f:
    while chunk := f.read(CHUNK):
      h.update(chunk)
      n += len(chunk)
  return h.hexdigest(), n


def signed_put(cfg: dict, key: str, payload_sha256: str, now: datetime.datetime) -> tuple[str, dict]:
  endpoint = urllib.parse.urlparse(cfg["endpoint"])
  host = endpoint.netloc
  uri = "/" + urllib.parse.quote(f"{cfg['bucket']}/{key}", safe="/-_.~")
  amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
  region = cfg.get("region", "auto")
  signed_headers = "host;x-amz-content-sha256;x-amz-date"
  canonical = "\n".join(["PUT", uri, "", f"host:{host}", f"x-amz-content-sha256:{payload_sha256}", f"x-amz-date:{amz_date}",
                         "", signed_headers, payload_sha256])
  scope = f"{day}/{region}/s3/aws4_request"
  to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
  k = _hmac(_hmac(_hmac(_hmac(("AWS4" + cfg["secret_access_key"]).encode(), day), region), "s3"), "aws4_request")
  signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
  headers = {"x-amz-date": amz_date, "x-amz-content-sha256": payload_sha256,
             "Authorization": (f"AWS4-HMAC-SHA256 Credential={cfg['access_key_id']}/{scope}, " +
                               f"SignedHeaders={signed_headers}, Signature={signature}")}
  return f"{endpoint.scheme}://{host}{uri}", headers


def upload(cfg: dict, path: str, key: str, session=requests) -> int:
  """PUT one file (or an empty marker for a folder). Returns bytes sent; raises on failure."""
  is_marker = os.path.isdir(path)
  digest, size = (hashlib.sha256(b"").hexdigest(), 0) if is_marker else file_sha256(path)
  url, headers = signed_put(cfg, key, digest, datetime.datetime.now(datetime.UTC))
  headers["Content-Length"] = str(size)
  if is_marker:
    r = session.put(url, data=b"", headers=headers, timeout=(10, 60))
  else:
    with open(path, "rb") as f:
      r = session.put(url, data=f, headers=headers, timeout=(10, 300))
  if r.status_code != 200:
    raise RuntimeError(f"PUT {key}: HTTP {r.status_code} {r.text[:200]}")
  return size


def write_status(**kw) -> None:
  kw["updated"] = time.time()  # noqa: TID251  wall-clock on purpose: read by people and other processes
  try:
    with open(STATUS + ".tmp", "w") as f:
      json.dump(kw, f)
    os.replace(STATUS + ".tmp", STATUS)
  except OSError:
    pass


def main():
  with open(CONFIG) as f:
    cfg = json.load(f)
  skip = set(cfg.get("skip_ssids", []))
  prefix = cfg.get("prefix", "drives").strip("/")
  sm = messaging.SubMaster(["deviceState"])
  session = requests.Session()
  queue, built_at, backoff = [], 0.0, 30.0
  sent_bytes = sent_files = 0

  while True:
    sm.update(1000)
    if datetime.datetime.now().year < 2025:   # SigV4 needs a real clock; wait for time sync after boot
      write_status(state="waiting for clock")
      time.sleep(30)
      continue
    ok, why = network_ok(sm["deviceState"], skip)
    if not ok:
      write_status(state="paused", reason=why, pending=len(queue), sent_files=sent_files, sent_bytes=sent_bytes)
      time.sleep(30)
      continue

    if not queue or time.monotonic() - built_at > RESCAN_S:
      queue, built_at = build_queue(Paths.log_root(), notes_root(), prefix), time.monotonic()
      if not queue:
        write_status(state="idle", reason="everything uploaded", network=why, sent_files=sent_files, sent_bytes=sent_bytes)
        time.sleep(300)
        continue

    prio, path, key = queue.pop(0)
    if not os.path.exists(path) or get_flag(path):
      continue
    write_status(state="uploading", network=why, current=key, priority=prio, pending=len(queue) + 1,
                 sent_files=sent_files, sent_bytes=sent_bytes)
    try:
      sent_bytes += upload(cfg, path, key, session)
      set_flag(path)
      sent_files += 1
      backoff = 30.0
    except FileNotFoundError:
      continue   # the deleter got there first
    except Exception as e:
      cloudlog.warning(f"comma4_r2 upload failed: {e}")
      write_status(state="error", error=str(e)[:300], pending=len(queue) + 1, sent_files=sent_files, sent_bytes=sent_bytes)
      queue.insert(0, (prio, path, key))
      time.sleep(backoff)
      backoff = min(backoff * 2, 900.0)


if __name__ == "__main__":
  main()

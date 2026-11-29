#!/usr/bin/env python3
"""comma4: bookmarks and voice notes from the screen and the steering wheel.

Bookmarks
  openpilot keeps a segment and flags it in comma connect when a `userBookmark` message is logged: loggerd marks the
  segment preserved, the deleter then also keeps the two segments before it, and selfdrived shows "Bookmark Saved".
  msgq allows only one publisher per service, so this process is the single owner of `userBookmark`:
  - the UI publishes `bookmarkButton` when the on-screen bookmark is tapped (selfdrive/ui/mici/layouts/main.py and
    selfdrive/ui/layouts/main.py);
  - with `BPLaneButtonBookmark` on, a press of the steering-wheel lane-keeping button (Ford TjaButtnOnOffPress,
    carState ButtonType.lkas) counts too, and MADS ignores that button (sunnypilot/mads/mads.py).
  Upstream openpilot used the same split (UI publishes bookmarkButton, another process publishes userBookmark) in
  its former feedbackd.

Voice notes (`BPBookmarkVoiceNote`)
  The first press saves a bookmark and starts recording from the microphone stream micd already publishes
  (`rawAudioData`, 16 kHz mono). The recording includes the PRE_ROLL_S seconds before the press, which are held in
  memory only. The next press stops it; otherwise it stops by itself after MAX_NOTE_S. Notes are written as WAV plus
  a JSON sidecar to <media>/comma4_notes/, outside the route folders, so comma's uploader and deleter leave them
  alone. The folder is capped at NOTES_MAX_BYTES, dropping the oldest notes first. `BPBookmarkNoteState` tells the
  onroad UI to show a recording badge.

Every bookmark and note is also logged (`comma4_bookmark`, `comma4_note_saved`) so review tools can line them up
with the drive.
"""
import json
import os
import signal
import time
import wave
from collections import deque

import openpilot.cereal.messaging as messaging
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

LANE_BUTTON_PARAM = "BPLaneButtonBookmark"
VOICE_NOTE_PARAM = "BPBookmarkVoiceNote"
NOTE_STATE_PARAM = "BPBookmarkNoteState"

DEBOUNCE_S = 1.0        # one action per press, even if the switch chatters
PARAM_REFRESH_S = 2.0   # pick up setting changes without a restart
LOOP_S = 0.05           # 20 Hz; every socket is drained in full, so no press or audio chunk is missed
SAMPLE_RATE = 16000     # system/micd.py
PRE_ROLL_S = 10.0
MAX_NOTE_S = 90.0       # counted from the press, not including pre-roll
NOTES_MAX_BYTES = 500 * 1024 * 1024


def notes_dir() -> str:
  return os.path.join(os.path.dirname(Paths.log_root().rstrip('/')), "comma4_notes")


def lane_button_pressed(car_state_msgs) -> bool:
  return any(be.pressed and be.type == 'lkas' for m in car_state_msgs for be in m.carState.buttonEvents)


def current_segment(params: Params) -> tuple[str, int]:
  """Route name and the newest segment number loggerd has opened for it (-1 if unknown)."""
  route = params.get("CurrentRoute") or ""
  seg = -1
  if route:
    try:
      for d in os.listdir(Paths.log_root()):
        r, _, s = d.rpartition("--")
        if r == route and s.isdigit():
          seg = max(seg, int(s))
    except OSError:
      pass
  return route, seg


def prune_notes(folder: str, max_bytes: int = NOTES_MAX_BYTES) -> None:
  try:
    wavs = sorted((os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".wav")), key=os.path.getmtime)
    total = sum(os.path.getsize(f) for f in wavs)
    while wavs and total > max_bytes:
      oldest = wavs.pop(0)
      total -= os.path.getsize(oldest)
      for f in (oldest, oldest[:-4] + ".json"):
        if os.path.exists(f):
          os.remove(f)
  except OSError:
    cloudlog.exception("comma4_notes_prune_failed")


class Note:
  def __init__(self, source: str, pre_roll: list[bytes], route: str, segment: int, bookmark_mono_ns: int):
    self.source = source
    self.route = route
    self.segment = segment
    self.bookmark_mono_ns = bookmark_mono_ns    # logMonoTime of the userBookmark message
    self.press_mono = time.monotonic()
    self.start_wall = time.time()
    self.chunks = list(pre_roll)
    self.pre_roll_s = self.samples() / SAMPLE_RATE

  def samples(self) -> int:
    return sum(len(c) for c in self.chunks) // 2

  def recorded_since_press_s(self) -> float:
    return self.samples() / SAMPLE_RATE - self.pre_roll_s

  def save(self, stop_reason: str) -> str | None:
    if not self.chunks:
      return None
    folder = notes_dir()
    os.makedirs(folder, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.start_wall))
    base = os.path.join(folder, f"{self.route or 'noroute'}--{self.segment}--{stamp}")
    with wave.open(base + ".wav.tmp", "wb") as w:
      w.setnchannels(1)
      w.setsampwidth(2)
      w.setframerate(SAMPLE_RATE)
      w.writeframes(b"".join(self.chunks))
    os.replace(base + ".wav.tmp", base + ".wav")
    meta = {
      "route": self.route, "segment": self.segment, "source": self.source, "stop_reason": stop_reason,
      "bookmark_log_mono_ns": self.bookmark_mono_ns, "audio_starts_before_bookmark_s": round(self.pre_roll_s, 3),
      "duration_s": round(self.samples() / SAMPLE_RATE, 3), "wall_time_at_press": self.start_wall,
      "sample_rate": SAMPLE_RATE,
    }
    with open(base + ".json.tmp", "w") as f:
      json.dump(meta, f, indent=1)
    os.replace(base + ".json.tmp", base + ".json")
    prune_notes(folder)
    return base + ".wav"


def _exit_on_signal(*_):
  raise SystemExit(0)


def main():
  params = Params()
  pm = messaging.PubMaster(['userBookmark'])
  tap_sock = messaging.sub_sock('bookmarkButton', conflate=False)
  car_sock = messaging.sub_sock('carState', conflate=False)
  audio_sock = messaging.sub_sock('rawAudioData', conflate=False)

  # manager stops processes with a signal; turn SIGTERM into an exception so an open note still gets saved
  signal.signal(signal.SIGTERM, _exit_on_signal)

  lane_button = params.get_bool(LANE_BUTTON_PARAM)
  voice_note = params.get_bool(VOICE_NOTE_PARAM)
  last_param_read = time.monotonic()
  last_press = 0.
  pre_roll: deque[bytes] = deque()
  pre_roll_bytes = 0
  note: Note | None = None
  params.remove(NOTE_STATE_PARAM)

  def finish(reason: str) -> None:
    nonlocal note
    if note is None:
      return
    path = note.save(reason)
    duration = note.samples() / SAMPLE_RATE
    cloudlog.event("comma4_note_saved", file=path, duration_s=round(duration, 1), stop_reason=reason,
                   bookmark_log_mono_ns=note.bookmark_mono_ns)
    # the badge counts from the press, like the REC timer; the file also holds the pre-roll before it
    params.put(NOTE_STATE_PARAM, f"saved:{note.recorded_since_press_s():.0f}:{time.monotonic():.3f}")
    note = None

  try:
    while True:
      now = time.monotonic()
      if now - last_param_read > PARAM_REFRESH_S:
        lane_button = params.get_bool(LANE_BUTTON_PARAM)
        voice_note = params.get_bool(VOICE_NOTE_PARAM)
        last_param_read = now
        if not voice_note:
          finish("setting_off")
          pre_roll.clear()
          pre_roll_bytes = 0

      source = 'screen' if messaging.drain_sock_raw(tap_sock) else None
      if lane_button:
        if lane_button_pressed(messaging.drain_sock(car_sock)) and source is None:
          source = 'lane_button'
      else:
        messaging.drain_sock_raw(car_sock)  # discard unparsed

      if voice_note:
        for m in messaging.drain_sock(audio_sock):
          chunk = bytes(m.rawAudioData.data)
          if note is not None:
            note.chunks.append(chunk)
          else:
            pre_roll.append(chunk)
            pre_roll_bytes += len(chunk)
            while pre_roll and pre_roll_bytes - len(pre_roll[0]) >= PRE_ROLL_S * SAMPLE_RATE * 2:
              pre_roll_bytes -= len(pre_roll.popleft())
      else:
        messaging.drain_sock_raw(audio_sock)

      if source is not None and now - last_press > DEBOUNCE_S:
        last_press = now
        if note is not None:
          finish("pressed")
        else:
          msg = messaging.new_message('userBookmark', valid=True)
          pm.send('userBookmark', msg)
          cloudlog.event("comma4_bookmark", source=source, voice_note=voice_note, bookmark_log_mono_ns=msg.logMonoTime)
          if voice_note:
            route, seg = current_segment(params)
            note = Note(source, list(pre_roll), route, seg, msg.logMonoTime)
            pre_roll.clear()
            pre_roll_bytes = 0
            params.put(NOTE_STATE_PARAM, f"rec:{note.press_mono:.3f}")

      if note is not None and note.recorded_since_press_s() >= MAX_NOTE_S:
        finish("max_length")

      time.sleep(LOOP_S)
  finally:
    finish("shutdown")
    params.remove(NOTE_STATE_PARAM)


if __name__ == "__main__":
  main()

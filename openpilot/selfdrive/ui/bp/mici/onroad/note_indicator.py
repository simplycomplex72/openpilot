"""comma4: recording badge for bookmark voice notes (bluepilot/selfdrive/bookmarkd.py).

bookmarkd writes BPBookmarkNoteState as "rec:<monotonic press time>" while recording and
"saved:<seconds since the press>:<monotonic save time>" when a note is saved. Both count from the press; the saved
file also holds the 10 s before it. This draws a small pill at the top center.
"""
import math
import time

import pyray as rl
from openpilot.common.params import Params
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

STATE_PARAM = "BPBookmarkNoteState"
SAVED_SHOW_S = 3.0
POLL_EVERY_FRAMES = 6
FONT_SIZE = 34
DOT_R = 11


class NoteIndicator:
  def __init__(self):
    self._params = Params()
    self._font = gui_app.font(FontWeight.BOLD)
    self._frame = 0
    self._state: str | None = None

  def _label(self) -> tuple[str | None, bool]:
    kind, _, rest = (self._state or "").partition(":")
    now = time.monotonic()
    try:
      if kind == "rec":
        elapsed = int(max(0., now - float(rest)))
        return f"REC {elapsed // 60}:{elapsed % 60:02d}", True
      if kind == "saved":
        duration, _, saved_at = rest.partition(":")
        if now - float(saved_at) < SAVED_SHOW_S:
          secs = int(float(duration))
          return f"Note saved {secs // 60}:{secs % 60:02d}", False
    except ValueError:
      pass
    return None, False

  def render(self, rect: rl.Rectangle) -> None:
    if self._frame % POLL_EVERY_FRAMES == 0:
      self._state = self._params.get(STATE_PARAM)
    self._frame += 1

    text, recording = self._label()
    if text is None:
      return

    size = measure_text_cached(self._font, text, FONT_SIZE)
    pad_x, pad_y = 16, 6
    dot_w = DOT_R * 2 + 10 if recording else 0
    w, h = size.x + 2 * pad_x + dot_w, size.y + 2 * pad_y
    x, y = rect.x + (rect.width - w) / 2, rect.y + 10
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, h), 0.5, 10, rl.Color(0, 0, 0, 180))
    tx = x + pad_x
    if recording:
      alpha = int(140 + 115 * (0.5 + 0.5 * math.cos(rl.get_time() * 5.0)))
      rl.draw_circle(int(tx + DOT_R), int(y + h / 2), DOT_R, rl.Color(235, 45, 45, alpha))
      tx += dot_w
    rl.draw_text_ex(self._font, text, rl.Vector2(tx, y + pad_y), FONT_SIZE, 0, rl.WHITE)

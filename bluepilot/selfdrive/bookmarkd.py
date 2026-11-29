#!/usr/bin/env python3
"""comma4: bookmarks from the screen and from the steering wheel.

openpilot keeps a segment and flags it in comma connect when a `userBookmark` message is logged: loggerd marks the
segment preserved, so the deleter skips it, and selfdrived shows "Bookmark Saved". msgq allows only one publisher
per service, so this process is the single owner of `userBookmark`:

- the UI publishes `bookmarkButton` when the on-screen bookmark is tapped (selfdrive/ui/mici/layouts/main.py and
  selfdrive/ui/layouts/main.py);
- with `BPLaneButtonBookmark` on, a press of the steering-wheel lane-keeping button (Ford TjaButtnOnOffPress,
  carState ButtonType.lkas) counts as a bookmark too, and MADS ignores that button (sunnypilot/mads/mads.py).

Upstream openpilot used the same split (UI publishes bookmarkButton, a separate process publishes userBookmark) in
its former feedbackd. Each bookmark is also written to the log as a `comma4_bookmark` event with its source, so
review tools can tell a wheel press from a screen tap.
"""
import time

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

PARAM = "BPLaneButtonBookmark"
DEBOUNCE_S = 1.5        # one bookmark per press, even if the switch chatters
PARAM_REFRESH_S = 2.0   # pick up the setting without a restart
LOOP_S = 0.05           # 20 Hz wake-up; carState is drained in full, so no press is missed


def lane_button_pressed(car_state_msgs) -> bool:
  return any(be.pressed and be.type == 'lkas' for m in car_state_msgs for be in m.carState.buttonEvents)


def main():
  params = Params()
  pm = messaging.PubMaster(['userBookmark'])
  tap_sock = messaging.sub_sock('bookmarkButton', conflate=False)
  car_sock = messaging.sub_sock('carState', conflate=False)

  lane_button = params.get_bool(PARAM)
  last_param_read = time.monotonic()
  last_bookmark = 0.

  while True:
    now = time.monotonic()
    if now - last_param_read > PARAM_REFRESH_S:
      lane_button = params.get_bool(PARAM)
      last_param_read = now

    source = 'screen' if messaging.drain_sock_raw(tap_sock) else None
    if lane_button:
      if lane_button_pressed(messaging.drain_sock(car_sock)) and source is None:
        source = 'lane_button'
    else:
      messaging.drain_sock_raw(car_sock)  # discard unparsed

    if source is not None and now - last_bookmark > DEBOUNCE_S:
      last_bookmark = now
      pm.send('userBookmark', messaging.new_message('userBookmark', valid=True))
      cloudlog.event("comma4_bookmark", source=source)

    time.sleep(LOOP_S)


if __name__ == "__main__":
  main()

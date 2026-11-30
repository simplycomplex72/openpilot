import json
import os

from bluepilot.system.r2_power import upload_holds_power, DEFAULT_MAX_ON_MIN, MIN_CAR_VOLTAGE_MV, UPLOADING_FRESH_S, \
  ERROR_FRESH_S

GOOD_MV = 12600


class FakeParams:
  def __init__(self, max_on_min=None):
    self.max_on_min = max_on_min

  def get(self, key):
    assert key == "BPUploadMaxOnMin"
    return self.max_on_min


def write_status(tmp_path, state, age_s=0.0, now=1_000_000.0):
  path = tmp_path / "r2_status.json"
  path.write_text(json.dumps({"state": state}))
  os.utime(path, (now - age_s, now - age_s))
  return str(path), now


def holds(tmp_path, state, age_s=0.0, offroad_s=20 * 60, mv=GOOD_MV, max_on_min=None):
  path, now = write_status(tmp_path, state, age_s)
  return upload_holds_power(FakeParams(max_on_min), offroad_s, mv, status_path=path, now=now)


def test_uploading_holds_power(tmp_path):
  assert holds(tmp_path, "uploading")


def test_other_states_let_it_power_off(tmp_path):
  for state in ("idle", "paused", "waiting for clock", None):
    assert not holds(tmp_path, state)


def test_no_status_file_lets_it_power_off(tmp_path):
  assert not upload_holds_power(FakeParams(), 20 * 60, GOOD_MV, status_path=str(tmp_path / "missing.json"))


def test_garbled_status_lets_it_power_off(tmp_path):
  path = tmp_path / "r2_status.json"
  path.write_text("{not json")
  assert not upload_holds_power(FakeParams(), 20 * 60, GOOD_MV, status_path=str(path))
  path.write_text("[1, 2]")
  assert not upload_holds_power(FakeParams(), 20 * 60, GOOD_MV, status_path=str(path))


def test_stale_status_lets_it_power_off(tmp_path):
  assert holds(tmp_path, "uploading", age_s=UPLOADING_FRESH_S - 1)
  assert not holds(tmp_path, "uploading", age_s=UPLOADING_FRESH_S + 1)


def test_errors_hold_only_briefly(tmp_path):
  assert holds(tmp_path, "error", age_s=60)
  assert not holds(tmp_path, "error", age_s=ERROR_FRESH_S + 1)


def test_cap_after_parking(tmp_path):
  assert holds(tmp_path, "uploading", offroad_s=DEFAULT_MAX_ON_MIN * 60 - 1)
  assert not holds(tmp_path, "uploading", offroad_s=DEFAULT_MAX_ON_MIN * 60)
  assert holds(tmp_path, "uploading", offroad_s=50 * 60, max_on_min=60)
  assert not holds(tmp_path, "uploading", offroad_s=61 * 60, max_on_min=60)


def test_zero_cap_never_holds(tmp_path):
  assert not holds(tmp_path, "uploading", offroad_s=60, max_on_min=0)


def test_low_battery_never_holds(tmp_path):
  assert not holds(tmp_path, "uploading", mv=MIN_CAR_VOLTAGE_MV - 1)
  assert holds(tmp_path, "uploading", mv=MIN_CAR_VOLTAGE_MV)


def test_params_failure_uses_default_cap(tmp_path):
  class BrokenParams:
    def get(self, key):
      raise RuntimeError("unknown key")
  path, now = write_status(tmp_path, "uploading")
  assert upload_holds_power(BrokenParams(), 20 * 60, GOOD_MV, status_path=path, now=now)
  assert not upload_holds_power(BrokenParams(), DEFAULT_MAX_ON_MIN * 60, GOOD_MV, status_path=path, now=now)


def test_bad_inputs_never_raise(tmp_path):
  path, now = write_status(tmp_path, "uploading")
  assert not upload_holds_power(FakeParams("ten"), 20 * 60, GOOD_MV, status_path=path, now=now)
  assert not upload_holds_power(FakeParams(), None, GOOD_MV, status_path=path, now=now)


def test_clock_jump_back_lets_it_power_off(tmp_path):
  assert not holds(tmp_path, "uploading", age_s=-120)

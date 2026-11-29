"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from openpilot.cereal import custom
from opendbc.car.structs import car
from opendbc.car import structs, apply_hysteresis
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL
from openpilot.sunnypilot.selfdrive.car.intelligent_cruise_button_management.helpers import get_minimum_set_speed
from openpilot.sunnypilot.selfdrive.car.cruise_ext import CRUISE_BUTTON_TIMER, update_manual_button_timers

LongitudinalPlanSource = custom.LongitudinalPlanSP.LongitudinalPlanSource
State = custom.IntelligentCruiseButtonManagement.IntelligentCruiseButtonManagementState
SendButtonState = custom.IntelligentCruiseButtonManagement.SendButtonState

ALLOWED_SPEED_THRESHOLD = 1.8  # m/s, ~4 MPH
HYST_GAP = 0.0  # currently disabled; TODO-SP: might need to be brand-specific
INACTIVE_TIMER = 0.4
# comma4: smoother set-speed changes for stock ACC (see update_calculations)
WALK_GAP_IMPERIAL, WALK_GAP_METRIC = 3, 5          # keep the set speed this close to actual speed while moving it
REVERSAL_GAP_IMPERIAL, REVERSAL_GAP_METRIC = 2, 3  # a curve/limit target must move this much to change direction
CORNER_HOLD_ON, CORNER_HOLD_OFF = 1.5, 1.2         # m/s^2 lateral accel: hold set-speed raises while cornering
# End comma4


SEND_BUTTONS = {
  State.increasing: SendButtonState.increase,
  State.decreasing: SendButtonState.decrease,
}


class IntelligentCruiseButtonManagement:
  def __init__(self, CP: structs.CarParams, CP_SP: structs.CarParamsSP):
    self.CP = CP
    self.CP_SP = CP_SP

    self.v_target = 0
    self.v_cruise_cluster = 0
    self.v_cruise_min = 0
    self.cruise_button = SendButtonState.none
    self.state = State.inactive
    self.pre_active_timer = 0

    self.is_ready = False
    self.is_ready_prev = False
    self.v_target_ms_last = 0.0
    self.is_metric = False

    self.cruise_button_timers = CRUISE_BUTTON_TIMER

  @property
  def v_cruise_equal(self) -> bool:
    return self.v_target == self.v_cruise_cluster

  def update_calculations(self, CS: car.CarState, LP_SP: custom.LongitudinalPlanSP) -> None:
    speed_conv = CV.MS_TO_KPH if self.is_metric else CV.MS_TO_MPH
    ms_conv = CV.KPH_TO_MS if self.is_metric else CV.MPH_TO_MS

    self.v_target_ms_last = apply_hysteresis(LP_SP.vTarget, self.v_target_ms_last, HYST_GAP * ms_conv)

    self.v_target = round(self.v_target_ms_last * speed_conv)
    self.v_cruise_min = get_minimum_set_speed(self.is_metric)
    self.v_cruise_cluster = round(CS.cruiseState.speedCluster * speed_conv)
    # BluePilot: an unset target (the 145 kph / 90 mph maximum) or a zero one holds the cluster set speed,
    # so ICBM never presses toward it
    if (self.v_target >= (145 if self.is_metric else 90) or self.v_target == 0) and self.v_cruise_cluster > 0:
      self.v_target = self.v_cruise_cluster
    # End BluePilot

    # comma4: smoother set-speed changes for stock ACC (2021 F-150, logged on route 000000ac)
    # 1) Reversal filter: while a curve/speed-limit source drives the target, small direction changes
    #    (< REVERSAL_GAP) are held. Same-direction moves pass, so it still lands exactly on the target.
    #    Stops the 1-2 mph hunting (114 reversals in 37 min with SCC Vision). Plain cruise, including
    #    the driver's own +/- presses, is never filtered.
    rev_gap = REVERSAL_GAP_METRIC if self.is_metric else REVERSAL_GAP_IMPERIAL
    last_t, last_dir = getattr(self, '_c4_last_t', None), getattr(self, '_c4_last_dir', 0)
    if LP_SP.longitudinalPlanSource == LongitudinalPlanSource.cruise:
      last_t, last_dir, self._c4_last_dir = None, 0, 0
    if last_t is not None and self.v_target != last_t:
      direction = 1 if self.v_target > last_t else -1
      if direction != last_dir and last_dir != 0 and abs(self.v_target - last_t) < rev_gap:
        self.v_target = last_t
      else:
        self._c4_last_dir = direction
    self._c4_last_t = self.v_target
    # 2) Walk limiter: Ford ACC brakes/accelerates roughly in proportion to the set-speed gap
    #    (-6 mph step -> -1.38 m/s^2, -2 mph -> about -0.5..-0.8), so move the set speed in small steps,
    #    never more than WALK_GAP from the actual speed.
    walk_gap = WALK_GAP_METRIC if self.is_metric else WALK_GAP_IMPERIAL
    v_ego_disp = round(CS.vEgo * speed_conv)
    if self.v_cruise_cluster > 0 and v_ego_disp > 0:
      if self.v_target < self.v_cruise_cluster:
        self.v_target = max(self.v_target, min(self.v_cruise_cluster, v_ego_disp - walk_gap))
      elif self.v_target > self.v_cruise_cluster:
        self.v_target = min(self.v_target, max(self.v_cruise_cluster, v_ego_disp + walk_gap))
    # 3) Corner hold: don't raise the set speed while still cornering. Logged map episodes released the
    #    curve target mid-curve and ICBM pressed back up, so the truck accelerated at +0.6-0.7 m/s^2
    #    while still pulling ~2 m/s^2 sideways. Hysteresis (on above 1.5, off below 1.2 m/s^2).
    lat_accel = abs(CS.vEgo * CS.yawRate)
    holding = getattr(self, '_c4_corner_hold', False)
    self._c4_corner_hold = lat_accel > (CORNER_HOLD_OFF if holding else CORNER_HOLD_ON)
    if self._c4_corner_hold and self.v_cruise_cluster > 0 and self.v_target > self.v_cruise_cluster:
      self.v_target = self.v_cruise_cluster
    # End comma4

  def update_state_machine(self) -> custom.IntelligentCruiseButtonManagement.SendButtonState:
    self.pre_active_timer = max(0, self.pre_active_timer - 1)

    # HOLDING, ACCELERATING, DECELERATING, PRE_ACTIVE
    if self.state != State.inactive:
      if not self.is_ready:
        self.state = State.inactive

      else:
        # PRE_ACTIVE
        if self.state == State.preActive:
          if self.pre_active_timer <= 0:
            if self.v_cruise_equal:
              self.state = State.holding

            elif self.v_target > self.v_cruise_cluster:
              self.state = State.increasing

            elif self.v_target < self.v_cruise_cluster and self.v_cruise_cluster > self.v_cruise_min:
              self.state = State.decreasing

        # HOLDING
        elif self.state == State.holding:
          if not self.v_cruise_equal:
            self.state = State.preActive

        # ACCELERATING
        elif self.state == State.increasing:
          if self.v_target <= self.v_cruise_cluster:
            self.state = State.holding

        # DECELERATING
        elif self.state == State.decreasing:
          if self.v_target >= self.v_cruise_cluster or self.v_cruise_cluster <= self.v_cruise_min:
            self.state = State.holding

    # INACTIVE
    elif self.state == State.inactive:
      if self.is_ready and not self.is_ready_prev:
        self.pre_active_timer = int(INACTIVE_TIMER / DT_CTRL)
        self.state = State.preActive

    send_button = SEND_BUTTONS.get(self.state, SendButtonState.none)

    return send_button

  def update_readiness(self, CS: car.CarState, CC: car.CarControl) -> None:
    update_manual_button_timers(CS, self.cruise_button_timers)

    ready = CC.enabled and not CC.cruiseControl.override and not CC.cruiseControl.cancel and not CC.cruiseControl.resume
    button_pressed = any(self.cruise_button_timers[k] > 0 for k in self.cruise_button_timers)

    self.is_ready = ready and not button_pressed

  def run(self, CS: car.CarState, CC: car.CarControl, LP_SP: custom.LongitudinalPlanSP, is_metric: bool) -> None:
    if self.CP_SP.pcmCruiseSpeed:
      return

    self.is_metric = is_metric

    self.update_calculations(CS, LP_SP)
    self.update_readiness(CS, CC)

    self.cruise_button = self.update_state_machine()

    self.is_ready_prev = self.is_ready

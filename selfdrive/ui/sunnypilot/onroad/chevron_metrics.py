"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import time

import numpy as np

import pyray as rl
from openpilot.common.constants import CV
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.lib.text_measure import measure_text_cached

try:
  from openpilot.common.swaglog import cloudlog
except Exception:  # pragma: no cover - swaglog is always present on device
  cloudlog = None


# Low speed roll warning: creeping forward towards the lead vehicle at standstill
ROLL_WARN_DIST_MIN, ROLL_WARN_DIST_MAX = 1.0, 10.0    # meters
ROLL_WARN_VMAX_MIN, ROLL_WARN_VMAX_MAX = 3.0, 30.0    # km/h
ROLL_WARN_TEXT = tr_noop("BRAKE! LEAD CLOSE")
ROLL_WARN_BLINK_HZ = 3.0
ROLL_WARN_VREL_MIN = -0.05    # m/s, any real closing rate counts (radar is coarse below 1 km/h)
ROLL_WARN_VEGO_MIN = 0.12     # m/s, the car has to actually be rolling forward
ROLL_WARN_HOLD_S = 0.8        # keep showing through radar dropouts / speed blips
ROLL_WARN_BANNER_TOP = 0.085   # banner top edge, fraction of the render area height
ROLL_WARN_BANNER_MARGIN = 24   # px, keep the banner clear of the screen edges
ROLL_WARN_FADE_IN_S = 0.12     # banner fade in time
ROLL_WARN_FADE_OUT_S = 0.22    # banner fade out time

# Values written by the legacy 3-button selector (the param held an index 0/1/2)
_ROLL_WARN_LEGACY_DIST = (2.0, 3.5, 5.0)
_ROLL_WARN_LEGACY_VMAX = (5.0, 10.0, 15.0)


def _param_num(key: str, default: float) -> float:
  """Read a numeric parameter, falling back to default."""
  try:
    return float(ui_state.params.get(key, return_default=True))
  except Exception:
    return default


def _read_roll_warn_dist() -> float:
  """Alert distance in meters. Param stores decimetres (10 -> 1.0 m)."""
  value = _param_num("LeadRollWarnDist", 35.0)
  if value < ROLL_WARN_DIST_MIN * 10:
    value = _ROLL_WARN_LEGACY_DIST[max(0, min(int(value), 2))] * 10.0
  return float(np.clip(value / 10.0, ROLL_WARN_DIST_MIN, ROLL_WARN_DIST_MAX))


def _read_roll_warn_vmax() -> float:
  """Alert speed limit in km/h."""
  value = _param_num("LeadRollWarnVmax", 10.0)
  if value < ROLL_WARN_VMAX_MIN:
    value = _ROLL_WARN_LEGACY_VMAX[max(0, min(int(value), 2))]
  return float(np.clip(value, ROLL_WARN_VMAX_MIN, ROLL_WARN_VMAX_MAX))



class ChevronOptions:
  OFF = 0
  DISTANCE_ONLY = 1
  SPEED_ONLY = 2
  TTC_ONLY = 3
  ALL = 4


class ChevronMetrics:
  def __init__(self):
    self._lead_status_alpha: float = 0.0
    self._font = gui_app.font(FontWeight.SEMI_BOLD)
    self._roll_warn_hold_until: float = 0.0
    self._roll_warn_log_ts: float = 0.0
    self._roll_warn_alpha: float = 0.0
    self._roll_warn_last_ts: float = 0.0

  def update_alpha(self, has_lead: bool):
    """Update the alpha value for fade in/out animation"""
    if not has_lead:
      self._lead_status_alpha = max(0.0, self._lead_status_alpha - 0.05)
    else:
      self._lead_status_alpha = min(1.0, self._lead_status_alpha + 0.1)

  def should_render(self) -> bool:
    """Check if dev UI should be rendered"""
    return ui_state.chevron_metrics != ChevronOptions.OFF and self._lead_status_alpha > 0.0

  def _draw_lead(self, lead_data, lead_vehicle, v_ego: float, rect: rl.Rectangle):
    """Draw lead vehicle status information (distance, speed, TTC)"""
    if not self.should_render():
      return

    d_rel = lead_data.dRel
    v_rel = lead_data.vRel

    if not lead_vehicle.chevron or len(lead_vehicle.chevron) < 2:
      return

    chevron_x = lead_vehicle.chevron[1][0]
    chevron_y = lead_vehicle.chevron[1][1]
    sz = np.clip((25 * 30) / (d_rel / 3 + 30), 15.0, 30.0) * 2.35

    text_lines = self._build_text_lines(d_rel, v_rel, v_ego)
    if not text_lines:
      return

    self._render_text_lines(text_lines, chevron_x, chevron_y, sz, rect)

  @staticmethod
  def _build_text_lines(d_rel: float, v_rel: float, v_ego: float) -> list[str]:
    """Build text lines based on chevron info setting"""
    text_lines = []

    # Distance
    if ui_state.chevron_metrics == ChevronOptions.DISTANCE_ONLY or ui_state.chevron_metrics == ChevronOptions.ALL:
      val = max(0.0, d_rel)
      unit = "m" if ui_state.is_metric else "ft"
      if not ui_state.is_metric:
        val *= 3.28084
      text_lines.append(f"{val:.0f} {unit}")

    # Speed
    if ui_state.chevron_metrics == ChevronOptions.SPEED_ONLY or ui_state.chevron_metrics == ChevronOptions.ALL:
      multiplier = CV.MS_TO_KPH if ui_state.is_metric else CV.MS_TO_MPH
      val = max(0.0, (v_rel + v_ego) * multiplier)
      unit = "km/h" if ui_state.is_metric else "mph"
      text_lines.append(f"{val:.0f} {unit}")

    # Time to collision
    if ui_state.chevron_metrics == ChevronOptions.TTC_ONLY or ui_state.chevron_metrics == ChevronOptions.ALL:
      val = (d_rel / v_ego) if (d_rel > 0 and v_ego > 0) else 0.0
      ttc_text = f"{val:.1f} s" if (0 < val < 200) else "---"
      text_lines.append(ttc_text)

    return text_lines

  def _render_text_lines(self, text_lines: list[str], chevron_x: float, chevron_y: float,
                         sz: float, rect: rl.Rectangle):
    """Render text lines with proper centering and positioning"""
    font_size = 40
    line_height = 50
    margin = 20

    text_y = chevron_y + sz + 15
    total_height = len(text_lines) * line_height

    # Adjust Y position if text would go off screen
    if text_y + total_height > rect.height - margin:
      y_max = min(chevron_y, rect.height - margin)
      text_y = y_max - 15 - total_height
      text_y = max(margin, text_y)

    alpha = int(255 * self._lead_status_alpha)
    text_color = rl.Color(255, 255, 255, alpha)
    shadow_color = rl.Color(0, 0, 0, int(200 * self._lead_status_alpha))

    for i, line in enumerate(text_lines):
      y = int(text_y + (i * line_height))
      if y + line_height > rect.height - margin:
        break

      # Measure actual text width for proper centering
      text_size = measure_text_cached(self._font, line, font_size, 0)
      text_width = text_size.x

      # Center the text horizontally on the chevron
      x = int(chevron_x - text_width / 2)
      x = int(np.clip(x, margin, rect.width - text_width - margin))

      # Draw shadow
      rl.draw_text_ex(self._font, line, rl.Vector2(x + 2, y + 2), font_size, 0, shadow_color)
      # Draw text
      rl.draw_text_ex(self._font, line, rl.Vector2(x, y), font_size, 0, text_color)

  def _roll_warn_enabled(self) -> bool:
    """Read the enable flag, tolerating a param build that does not know the key yet."""
    try:
      value = ui_state.params.get_bool("LeadRollWarnEnabled")
    except Exception:
      value = None

    if value is None:
      try:
        value = ui_state.params.get("LeadRollWarnEnabled", return_default=True)
      except Exception:
        value = None

    if isinstance(value, bool):
      return value
    if value is None:
      return False
    return str(value).strip().lower() in ("1", "true", "yes")

  def _roll_warn_thresholds(self) -> tuple[float, float] | None:
    """Return (distance_m, v_ego_max_ms) while the low speed roll warning is enabled."""
    if not self._roll_warn_enabled():
      return None

    dist = _read_roll_warn_dist()
    vmax = _read_roll_warn_vmax() * CV.KPH_TO_MS
    return dist, vmax

  def _roll_warn_log(self, message: str):
    """Throttled debug trace so field issues can be diagnosed from the UI journal."""
    if cloudlog is None:
      return
    now = time.monotonic()
    if now - self._roll_warn_log_ts < 2.0:
      return
    self._roll_warn_log_ts = now
    try:
      cloudlog.debug(f"roll_warn {message}")
    except Exception:
      pass

  def _roll_warn_update_alpha(self, active: bool, now: float) -> float:
    """Smooth on/off fade so the banner never pops or flickers."""
    dt = 0.0 if self._roll_warn_last_ts <= 0.0 else float(np.clip(now - self._roll_warn_last_ts, 0.0, 0.2))
    self._roll_warn_last_ts = now
    target = 1.0 if active else 0.0
    if target > self._roll_warn_alpha:
      self._roll_warn_alpha = min(target, self._roll_warn_alpha + dt / ROLL_WARN_FADE_IN_S)
    else:
      self._roll_warn_alpha = max(target, self._roll_warn_alpha - dt / ROLL_WARN_FADE_OUT_S)
    return self._roll_warn_alpha

  def _draw_roll_warn_banner(self, alpha: float, rect: rl.Rectangle):
    """Translucent red block pinned to the top of the screen, independent of the lead chevron."""
    if alpha <= 0.0:
      return

    text = tr(ROLL_WARN_TEXT)
    font_size = int(np.clip(rect.width * 0.028, 40.0, 64.0))
    text_size = measure_text_cached(self._font, text, font_size, 0)
    pad_x = int(font_size * 0.8)
    pad_y = int(font_size * 0.40)

    box_w = float(min(rect.width - 2 * ROLL_WARN_BANNER_MARGIN, text_size.x + 2 * pad_x))
    box_h = float(text_size.y + 2 * pad_y)
    box_x = (rect.width - box_w) * 0.5
    box_y = rect.height * ROLL_WARN_BANNER_TOP
    box = rl.Rectangle(int(box_x), int(box_y), box_w, box_h)

    def _a(scale: float) -> int:
      return int(np.clip(255 * alpha * scale, 0.0, 255.0))

    # translucent fill + brighter outline, both fading together
    rl.draw_rectangle_rounded(box, 0.35, 12, rl.Color(150, 15, 15, _a(0.55)))
    rl.draw_rectangle_rounded_lines_ex(box, 0.35, 12, 3, rl.Color(255, 70, 70, _a(0.75)))
    rl.draw_text_ex(self._font, text,
                    rl.Vector2(int(box_x + (box_w - text_size.x) * 0.5), int(box_y + pad_y)),
                    font_size, 0, rl.Color(255, 255, 255, _a(1.0)))

  def _draw_roll_warn(self, lead_data, lead_vehicle, v_ego: float, rect: rl.Rectangle):
    """Pin a translucent warning block to the top of the screen when creeping towards the lead."""
    now = time.monotonic()

    thresholds = self._roll_warn_thresholds()
    active = False

    if thresholds is not None and lead_data.status:
      dist, vmax = thresholds
      d_rel = lead_data.dRel
      v_rel = lead_data.vRel

      # Hysteresis: once fired, stay latched so a single noisy radar frame does not kill the alert.
      holding = now < self._roll_warn_hold_until
      dist_limit = dist * (1.25 if holding else 1.0)
      vmax_limit = vmax * (1.3 if holding else 1.0)

      if ROLL_WARN_VEGO_MIN <= v_ego < vmax_limit and d_rel < dist_limit and v_rel < ROLL_WARN_VREL_MIN:
        self._roll_warn_hold_until = now + ROLL_WARN_HOLD_S
        active = True
      elif holding:
        active = True
      else:
        self._roll_warn_log(f"idle v_ego={v_ego:.2f} d_rel={d_rel:.2f} v_rel={v_rel:.2f} dist={dist:.1f} vmax={vmax:.2f}")
    else:
      self._roll_warn_hold_until = 0.0

    self._draw_roll_warn_banner(self._roll_warn_update_alpha(active, now), rect)

  def draw_lead_status(self, sm, radar_state, rect, lead_vehicles):
    lead_one = radar_state.leadOne
    lead_two = radar_state.leadTwo

    has_lead_one = lead_one.status if lead_one else False
    has_lead_two = lead_two.status if lead_two else False

    v_ego = sm['carState'].vEgo

    # Low speed roll warning is independent of the chevron metrics option
    if has_lead_one:
      self._draw_roll_warn(lead_one, lead_vehicles[0], v_ego, rect)

    self.update_alpha(has_lead_one or has_lead_two)

    if not self.should_render():
      return

    if has_lead_one and lead_vehicles[0].chevron:
      self._draw_lead(lead_one, lead_vehicles[0], v_ego, rect)

    if has_lead_two and lead_vehicles[1].chevron:
      d_rel_diff = abs(lead_one.dRel - lead_two.dRel) if has_lead_one else float('inf')
      if d_rel_diff > 3.0:
        self._draw_lead(lead_two, lead_vehicles[1], v_ego, rect)

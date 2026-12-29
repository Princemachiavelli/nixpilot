//! Complete `mici` Onroad renderer mirroring `openpilot/selfdrive/ui/mici/onroad/`:
//! - Unified `DEVICE_CAMERAS` intrinsics + `wideFromDeviceEuler` + `calc_frame_transform`
//! - Hitless narrow/wide VisionIPC `CameraView` with RGB contrast/gamma LUTs
//! - `ModelRenderer` (path with stock/accel HSLA gradient + lead truncation + hill guard,
//!   prob-scaled lane lines, white/orange road edges, disengaged/engaged lead bars, `StopPoint`)
//! - Curved `TorqueBar` (hidden only on critical alerts), `HudRenderer` (MAX/personality,
//!   wheel, Chestnut/Jetlink, mapd LIMIT/NEXT/CRV/road, MADS, Early E2E `Desire` + nav/lane-prep,
//!   DSP Vision HUD V-ASM/CAM/STOP)
//! - `AlertRenderer` + synthetic watchdog safety alerts (`STARTUP_PENDING`, `CRITICAL_TIMEOUT`, `CRITICAL_REBOOT`)
//! - `DriverStateRenderer` (DMoji with `+0.075` `NATURAL_YAW` + separate DM/wheel warning routing)
//! - `LongIndicator`, `ConfidenceBall`, `NavigationPanel` (`mapsd` 1:1 ego crop + vector arrow + checklist)
//! - `BookmarkIcon` (180x180 unclipped), and full `CabinCameraDialog` (left rings + 1.5x zoom + face brackets).

use crate::canvas::{build_cabin_lut, build_road_y_lut, AlignH, AlignV, Assets, Canvas, FontWeight, RectF, Rgba};
use crate::display::{LOGICAL_H, LOGICAL_W};
use crate::input::TouchEvent;
use crate::state::{ActiveAlert, AlertStatus, ChestnutState, UiState, UiStatus, MS_TO_KPH, MS_TO_MPH};
use crate::visionipc::{
  VisionIpcClient, VISION_STREAM_CABIN, VISION_STREAM_MAP, VISION_STREAM_NARROW_ROAD, VISION_STREAM_WIDE_ROAD,
};
use crate::widgets::{BounceFilter, FirstOrderFilter, StatusFade};
use tiny_skia::{Pixmap, PremultipliedColorU8};

pub const SIDE_PANEL_WIDTH: f32 = 72.0;
pub const NAV_PANEL_WIDTH: f32 = 261.0;
const DIMMED_ICON_ALPHA: f32 = 0.32;
const TORQUE_ANGLE_SPAN: f32 = 12.7;
const SET_SPEED_PERSISTENCE: f64 = 2.5;
const WHEEL_PERSISTENCE: f64 = 3.0;

/// Target cornering lateral acceleration (m/s^2) for the upcoming-turn speed indicator.
/// Strictly road/curve physics (ISO 11270 = 3.0; Panda/opendbc VM safety cap = 3.59).
pub const TURN_TARGET_LAT_ACCEL: f32 = 3.0;
/// Orange threshold: +5% above target lateral acceleration (3.15 m/s^2).
pub const TURN_ORANGE_LAT_ACCEL: f32 = 3.15;
/// Red threshold: +10% above target lateral acceleration (3.30 m/s^2, ~+5% speed).
pub const TURN_RED_LAT_ACCEL: f32 = 3.30;
/// Hold Green confirmation for 4.0 s after slowing into the safe zone, then smoothly fade out.
const TURN_GREEN_HOLD_SECS: f32 = 4.0;
const TURN_GREEN_FADE_SECS: f32 = 0.6;
/// Minimum ego speed (m/s, ~15 mph) to arm the turn-speed warning (avoids parking-lot noise).
const TURN_MIN_SPEED_MPS: f32 = 6.7;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TurnSpeedZone {
  Hidden,
  Red,
  Orange,
  Green,
}

#[derive(Clone, Debug)]
struct TurnSpeedIndicator {
  zone: TurnSpeedZone,
  display_speed_mps: f32,
  green_elapsed: f32,
}

impl TurnSpeedIndicator {
  fn new() -> Self {
    Self { zone: TurnSpeedZone::Hidden, display_speed_mps: 0.0, green_elapsed: 0.0 }
  }

  fn reset(&mut self) {
    self.zone = TurnSpeedZone::Hidden;
    self.display_speed_mps = 0.0;
    self.green_elapsed = 0.0;
  }

  fn fused_curvature(st: &UiState) -> f32 {
    let vision_curv = if st.model.vision_max_curvature.is_finite() && st.model.vision_max_curvature > 0.0 {
      st.model.vision_max_curvature
    } else {
      0.0
    };
    let map_curv = if st.mapd.tile_loaded && st.mapd.curve_speed.is_finite() && st.mapd.curve_speed > 0.5 {
      // Recover road curvature from mapd's personality-specific M-TSC speed (v = sqrt(a_mapd / k)).
      let mapd_lat_a = match st.personality {
        0 => 2.4, // aggressive
        2 => 1.9, // relaxed
        _ => 2.2, // standard
      };
      mapd_lat_a / (st.mapd.curve_speed * st.mapd.curve_speed)
    } else {
      0.0
    };
    vision_curv.max(map_curv)
  }

  fn smooth_speed(&mut self, target_mps: f32, dt: f32) {
    if !target_mps.is_finite() || target_mps <= 0.5 {
      return;
    }
    if self.display_speed_mps <= 0.5 {
      self.display_speed_mps = target_mps;
      return;
    }
    // Fast-drop when upcoming curve tightens; gentle rise when loosening to prevent number flicker.
    let tc = if target_mps < self.display_speed_mps { 0.12 } else { 0.45 };
    let alpha = (dt.max(0.0) / (tc + dt.max(0.0))).clamp(0.0, 1.0);
    self.display_speed_mps += (target_mps - self.display_speed_mps) * alpha;
  }

  fn update(&mut self, st: &UiState, dt: f32) {
    let dt = dt.clamp(0.0, 0.25);
    let v_ego = if st.v_ego.is_finite() { st.v_ego.max(0.0) } else { 0.0 };
    let max_curv = Self::fused_curvature(st);
    let a_pred = v_ego * v_ego * max_curv;
    let v_turn = if max_curv > 1e-4 { (TURN_TARGET_LAT_ACCEL / max_curv).sqrt() } else { 0.0 };
    let fast_enough = v_ego >= TURN_MIN_SPEED_MPS && max_curv > 1e-4;

    match self.zone {
      TurnSpeedZone::Hidden => {
        if fast_enough && a_pred > TURN_ORANGE_LAT_ACCEL {
          self.zone = if a_pred > TURN_RED_LAT_ACCEL { TurnSpeedZone::Red } else { TurnSpeedZone::Orange };
          self.display_speed_mps = v_turn;
          self.green_elapsed = 0.0;
        }
      }
      TurnSpeedZone::Red | TurnSpeedZone::Orange => {
        if fast_enough && a_pred > TURN_RED_LAT_ACCEL {
          self.zone = TurnSpeedZone::Red;
          self.smooth_speed(v_turn, dt);
          self.green_elapsed = 0.0;
        } else if fast_enough && a_pred > TURN_TARGET_LAT_ACCEL {
          // Hysteresis: once armed (>3.15), stay Orange until slowed to <=3.00 m/s^2.
          self.zone = TurnSpeedZone::Orange;
          self.smooth_speed(v_turn, dt);
          self.green_elapsed = 0.0;
        } else {
          self.zone = TurnSpeedZone::Green;
          self.green_elapsed = 0.0;
          if v_turn > 1.0 && v_turn <= self.display_speed_mps * 1.15 {
            self.smooth_speed(v_turn, dt);
          }
        }
      }
      TurnSpeedZone::Green => {
        if fast_enough && a_pred > TURN_ORANGE_LAT_ACCEL {
          self.zone = if a_pred > TURN_RED_LAT_ACCEL { TurnSpeedZone::Red } else { TurnSpeedZone::Orange };
          self.smooth_speed(v_turn, dt);
          self.green_elapsed = 0.0;
        } else {
          self.green_elapsed += dt;
          if v_turn > 1.0 && v_turn <= self.display_speed_mps * 1.15 {
            self.smooth_speed(v_turn, dt);
          }
          if self.green_elapsed >= TURN_GREEN_HOLD_SECS + TURN_GREEN_FADE_SECS {
            self.reset();
          }
        }
      }
    }
  }

  fn alpha(&self) -> f32 {
    match self.zone {
      TurnSpeedZone::Hidden => 0.0,
      TurnSpeedZone::Red | TurnSpeedZone::Orange => 1.0,
      TurnSpeedZone::Green => {
        if self.green_elapsed <= TURN_GREEN_HOLD_SECS {
          1.0
        } else {
          (1.0 - (self.green_elapsed - TURN_GREEN_HOLD_SECS) / TURN_GREEN_FADE_SECS).clamp(0.0, 1.0)
        }
      }
    }
  }
}
const RADAR_TO_CAMERA: f32 = 1.52;
const MAX_DRAW_DISTANCE: f32 = 100.0;
const CAM_Y_OFFSET: f32 = 20.0;
const NATURAL_YAW: f32 = 0.075;

/// Raw NV12 frame buffer for headless route rendering and tests.
pub struct RawNv12Frame {
  pub width: usize,
  pub height: usize,
  pub stride: usize,
  pub uv_offset: usize,
  pub data: Vec<u8>,
}

impl RawNv12Frame {
  #[inline]
  pub fn y_plane(&self) -> &[u8] {
    &self.data[..self.uv_offset.min(self.data.len())]
  }

  #[inline]
  pub fn uv_plane(&self) -> &[u8] {
    if self.uv_offset >= self.data.len() {
      &[]
    } else {
      &self.data[self.uv_offset..]
    }
  }
}

#[derive(Clone, Copy)]
pub(crate) struct Mat3(pub(crate) [[f32; 3]; 3]);

impl Mat3 {
  fn mul_mat(&self, b: &Mat3) -> Mat3 {
    let mut r = [[0.0f32; 3]; 3];
    for (row, a) in r.iter_mut().zip(&self.0) {
      for (j, out) in row.iter_mut().enumerate() {
        *out = a[0] * b.0[0][j] + a[1] * b.0[1][j] + a[2] * b.0[2][j];
      }
    }
    Mat3(r)
  }

  fn mul_vec(&self, v: [f32; 3]) -> [f32; 3] {
    [
      self.0[0][0] * v[0] + self.0[0][1] * v[1] + self.0[0][2] * v[2],
      self.0[1][0] * v[0] + self.0[1][1] * v[1] + self.0[1][2] * v[2],
      self.0[2][0] * v[0] + self.0[2][1] * v[1] + self.0[2][2] * v[2],
    ]
  }
}

fn rot_from_euler(rpy: [f32; 3]) -> Mat3 {
  let (sr, cr) = rpy[0].sin_cos();
  let (sp, cp) = rpy[1].sin_cos();
  let (sy, cy) = rpy[2].sin_cos();
  let rx = Mat3([[1.0, 0.0, 0.0], [0.0, cr, -sr], [0.0, sr, cr]]);
  let ry = Mat3([[cp, 0.0, sp], [0.0, 1.0, 0.0], [-sp, 0.0, cp]]);
  let rz = Mat3([[cy, -sy, 0.0], [sy, cy, 0.0], [0.0, 0.0, 1.0]]);
  rz.mul_mat(&ry).mul_mat(&rx)
}

/// Camera intrinsics matching `common/transformations/camera.py:DEVICE_CAMERAS`.
fn camera_intrinsics(frame_w: usize, frame_h: usize, wide: bool) -> (f32, f32, f32) {
  let (fw, fh) = (frame_w.max(1) as f32, frame_h.max(1) as f32);
  let f = if frame_w == 1344 && frame_h == 760 {
    // comma four (mici) os04c10
    if wide {
      425.25
    } else {
      1141.5
    }
  } else {
    // ar0231 / ox03c10 (1928x1208) scaled proportionally if resized
    let base_f = if wide { 567.0 } else { 2648.0 };
    base_f * (fw / 1928.0)
  };
  (f, fw * 0.5, fh * 0.5)
}

/// Unified camera-to-screen crop + 3D car-space -> screen pixel transform
/// matching `mici/onroad/augmented_road_view.py:354-437` and `common/transformations/camera.py:72-77`.
/// Guarantees 3D model overlays align pixel-for-pixel with the blitted NV12 camera frame.
pub(crate) fn calc_camera_and_model_transform(
  rect: RectF,
  frame_w: usize,
  frame_h: usize,
  st: &UiState,
  wide: bool,
) -> (RectF, Mat3) {
  // Exact view_frame_from_device_frame: x_view = +y_dev (right), y_view = +z_dev (down), z_view = +x_dev (forward)
  let vfd = Mat3([[0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]]);
  let calib_rot = rot_from_euler(st.rpy_calib);
  let device_to_cam = if wide {
    let wfd = rot_from_euler(st.wide_from_device_euler);
    wfd.mul_mat(&calib_rot)
  } else {
    calib_rot
  };
  let (f, cx_cam, cy_cam) = camera_intrinsics(frame_w, frame_h, wide);
  let k_cam = Mat3([[f, 0.0, cx_cam], [0.0, f, cy_cam], [0.0, 0.0, 1.0]]);
  let cam_from_car = k_cam.mul_mat(&vfd.mul_mat(&device_to_cam));

  // Calibrated vanishing point in source camera pixels (car-space [1000, 0, 0])
  let vp_h = cam_from_car.mul_vec([1000.0, 0.0, 0.0]);
  let (vp_x, vp_y) = if vp_h[2] > 1.0 {
    (
      (vp_h[0] / vp_h[2]).clamp(frame_w as f32 * 0.25, frame_w as f32 * 0.75),
      (vp_h[1] / vp_h[2]).clamp(frame_h as f32 * 0.20, frame_h as f32 * 0.80),
    )
  } else {
    (cx_cam, cy_cam)
  };

  // Dynamic zoom matching `augmented_road_view.py:392-429`: zoom is in camera-pixel units
  // (1.05 center crop on wide fisheye so pinhole K_cam stays distortion-free; 0.8..1.0 on narrow).
  let base_zoom = if wide {
    1.05
  } else {
    let t = ((st.v_ego - 10.0) / 20.0).clamp(0.0, 1.0);
    0.8 + 0.2 * t
  };
  let min_scale = (rect.w / frame_w.max(1) as f32).max(rect.h / frame_h.max(1) as f32);
  let scale = base_zoom.max(min_scale);
  let src_w = rect.w / scale;
  let src_h = rect.h / scale;

  // Map vanishing point to (rect.w * 0.5, rect.h * 0.5 - CAM_Y_OFFSET) matching `augmented_road_view.py:424`
  let mut src_x0 = vp_x - src_w * 0.5;
  let mut src_y0 = vp_y - (rect.h * 0.5 - CAM_Y_OFFSET) / scale;
  src_x0 = src_x0.clamp(0.0, (frame_w as f32 - src_w).max(0.0));
  src_y0 = src_y0.clamp(0.0, (frame_h as f32 - src_h).max(0.0));

  let src_rect = RectF::new(src_x0, src_y0, src_w, src_h);
  // Screen pixel = (cam_px - src_0) * scale (relative to rect.x, rect.y)
  let video_m = Mat3([[scale, 0.0, -src_x0 * scale], [0.0, scale, -src_y0 * scale], [0.0, 0.0, 1.0]]);
  (src_rect, video_m.mul_mat(&cam_from_car))
}

pub(crate) fn project_pt(m: &Mat3, x: f32, y: f32, z: f32, ox: f32, oy: f32) -> Option<(f32, f32)> {
  let p = m.mul_vec([x, y, z]);
  if p[2] < 1.0 {
    return None;
  }
  Some((ox + p[0] / p[2], oy + p[1] / p[2]))
}

/// Build a 3D->2D strip polygon into reusable scratch buffers with hill Y-inversion guard
/// (`minimum.accumulate` on screen Y). Leaves the resulting polygon in `out`.
fn build_strip_polygon_into(
  m: &Mat3,
  pts: &[(f32, f32, f32)],
  half_width: f32,
  z_off: f32,
  ox: f32,
  oy: f32,
  max_x: f32,
  out: &mut Vec<(f32, f32)>,
  right: &mut Vec<(f32, f32)>,
) {
  out.clear();
  right.clear();
  let mut min_y = f32::MAX;
  for &(x, y, z) in pts {
    if x < 1.5 || x > max_x {
      continue;
    }
    if let (Some(lp), Some(rp)) =
      (project_pt(m, x, y - half_width, z + z_off, ox, oy), project_pt(m, x, y + half_width, z + z_off, ox, oy))
    {
      let mid_y = 0.5 * (lp.1 + rp.1);
      if mid_y > min_y + 2.0 {
        continue; // Hill crest inversion guard
      }
      min_y = min_y.min(mid_y);
      out.push(lp);
      right.push(rp);
    }
  }
  if out.len() < 2 {
    out.clear();
    return;
  }
  out.extend(right.iter().rev().copied());
}

/// Build a 3D->2D strip polygon with hill Y-inversion guard (`minimum.accumulate` on screen Y).
#[cfg(test)]
fn build_strip_polygon(
  m: &Mat3,
  pts: &[(f32, f32, f32)],
  half_width: f32,
  z_off: f32,
  ox: f32,
  oy: f32,
  max_x: f32,
) -> Vec<(f32, f32)> {
  let mut out = Vec::with_capacity(pts.len() * 2);
  let mut right = Vec::with_capacity(pts.len());
  build_strip_polygon_into(m, pts, half_width, z_off, ox, oy, max_x, &mut out, &mut right);
  out
}

fn hsla_to_rgba(h_deg: f32, s: f32, l: f32, a: f32) -> Rgba {
  let h = (h_deg.rem_euclid(360.0)) / 60.0;
  let c = (1.0 - (2.0 * l - 1.0).abs()) * s;
  let x = c * (1.0 - (h % 2.0 - 1.0).abs());
  let (r1, g1, b1) = if h < 1.0 {
    (c, x, 0.0)
  } else if h < 2.0 {
    (x, c, 0.0)
  } else if h < 3.0 {
    (0.0, c, x)
  } else if h < 4.0 {
    (0.0, x, c)
  } else if h < 5.0 {
    (x, 0.0, c)
  } else {
    (c, 0.0, x)
  };
  let m = l - c * 0.5;
  Rgba::new(
    ((r1 + m) * 255.0).round().clamp(0.0, 255.0) as u8,
    ((g1 + m) * 255.0).round().clamp(0.0, 255.0) as u8,
    ((b1 + m) * 255.0).round().clamp(0.0, 255.0) as u8,
    (a * 255.0).round().clamp(0.0, 255.0) as u8,
  )
}

fn arc_bar_pts_into(r_mid: f32, thickness: f32, a0_deg: f32, a1_deg: f32, cx: f32, cy: f32, pts: &mut Vec<(f32, f32)>) {
  pts.clear();
  let (a0, a1) = if a1_deg < a0_deg { (a1_deg, a0_deg) } else { (a0_deg, a1_deg) };
  let half = thickness * 0.5;
  let cap_r = half.min(7.0); // Fixed max cap radius matching `torque_bar.py:51`
  let span = (a1 - a0).max(0.05);
  let segs = ((r_mid * span.to_radians() / 3.0) as usize).clamp(6, 36);
  let cap_segs = 5usize;
  pts.reserve((segs + 1) * 2 + cap_segs * 2);

  for i in 0..=segs {
    let a = (a0 + span * (i as f32 / segs as f32)).to_radians();
    pts.push((cx + a.cos() * (r_mid + half), cy + a.sin() * (r_mid + half)));
  }
  let a1r = a1.to_radians();
  let (nx, ny) = (a1r.cos(), a1r.sin());
  let (tx, ty) = (-ny, nx);
  let (mx, my) = (cx + nx * r_mid, cy + ny * r_mid);
  for i in 1..cap_segs {
    let phi = std::f32::consts::FRAC_PI_2 - std::f32::consts::PI * (i as f32 / cap_segs as f32);
    pts
      .push((mx + phi.cos() * cap_r * tx + phi.sin() * half * nx, my + phi.cos() * cap_r * ty + phi.sin() * half * ny));
  }
  for i in 0..=segs {
    let a = (a1 - span * (i as f32 / segs as f32)).to_radians();
    pts.push((cx + a.cos() * (r_mid - half), cy + a.sin() * (r_mid - half)));
  }
  let a0r = a0.to_radians();
  let (nx0, ny0) = (a0r.cos(), a0r.sin());
  let (tx0, ty0) = (-ny0, nx0);
  let (mx0, my0) = (cx + nx0 * r_mid, cy + ny0 * r_mid);
  for i in 1..cap_segs {
    let phi = -std::f32::consts::FRAC_PI_2 - std::f32::consts::PI * (i as f32 / cap_segs as f32);
    pts.push((
      mx0 + phi.cos() * cap_r * tx0 + phi.sin() * half * nx0,
      my0 + phi.cos() * cap_r * ty0 + phi.sin() * half * ny0,
    ));
  }
}

/// Resolve active onroad alert including synthetic watchdog safety alerts
/// matching `onroad/alert_renderer.py:51-101`.
fn resolve_onroad_alert(st: &UiState) -> Option<ActiveAlert> {
  if !st.started {
    return None;
  }
  let ss_age = st.topic_age("selfdriveState");
  let started_dur = st.now - st.started_time;
  if !st.received_since_started("selfdriveState") {
    if started_dur > 10.0 {
      return Some(ActiveAlert {
        text1: "openpilot unavailable".into(),
        text2: "waiting for controls to start".into(),
        alert_type: "startupPending".into(),
        status: 0,
        size: 2,
        hud_visual: 0,
      });
    }
    return None;
  }
  if let Some(age) = ss_age {
    if age > 5.0 {
      if st.engaged {
        return Some(ActiveAlert {
          text1: "take control immediately".into(),
          text2: "system unresponsive".into(),
          alert_type: "criticalTimeout".into(),
          status: 2,
          size: 3,
          hud_visual: 2,
        });
      }
      return Some(ActiveAlert {
        text1: "system unresponsive".into(),
        text2: "reboot device".into(),
        alert_type: "criticalReboot".into(),
        status: 2,
        size: 3,
        hud_visual: 0,
      });
    }
  }
  st.alert.clone()
}

fn is_dm_warning_alert(alert: Option<&ActiveAlert>, st: &UiState) -> bool {
  let Some(a) = alert else {
    return false;
  };
  let ev = a.alert_type.split('/').next().unwrap_or("");
  matches!(ev, "driverDistracted2" | "driverDistracted3") && (st.status != UiStatus::Disengaged || st.always_on_dm)
}

fn is_wheel_warning_alert(alert: Option<&ActiveAlert>, st: &UiState) -> bool {
  if st.alert_hud_visual == 2 {
    // VisualAlert.steerRequired
    return true;
  }
  let Some(a) = alert else {
    return false;
  };
  if a.status_enum() == AlertStatus::Normal {
    return false;
  }
  let ev = a.alert_type.split('/').next().unwrap_or("");
  if matches!(
    ev,
    "brakeHold"
      | "resumeRequired"
      | "laneChangeBlocked"
      | "driverDistracted1"
      | "driverDistracted2"
      | "driverDistracted3"
      | "driverUnresponsive1"
      | "driverUnresponsive2"
      | "driverUnresponsive3"
  ) {
    return false;
  }
  true
}

fn format_nav_dist(dist_m: f32, metric: bool) -> String {
  let d = dist_m.max(0.0);
  if metric {
    if d >= 1000.0 {
      format!("{:.1} km", d / 1000.0)
    } else if d >= 100.0 {
      format!("{} m", ((d / 10.0).round() * 10.0) as i32)
    } else {
      format!("{} m", d.round() as i32)
    }
  } else if d >= 300.0 {
    format!("{:.1} mi", d / 1609.344)
  } else {
    let ft = d * 3.28084;
    format!("{} ft", ((ft / 50.0).round() * 50.0).max(50.0) as i32)
  }
}

/// Draw crisp bold vector turn arrow in NavigationPanel (`mici/onroad/navigation.py`).
fn draw_nav_turn_arrow(canvas: &mut Canvas, cx: f32, cy: f32, mtype: &str, mmod: &str) {
  let col = Rgba::new(155, 230, 185, 255);
  let mod_l = mmod.to_lowercase();
  let typ_l = mtype.to_lowercase();
  let is_left = mod_l.contains("left");
  let is_right = mod_l.contains("right");
  let is_uturn = mod_l.contains("uturn") || typ_l.contains("uturn");
  let is_slight = mod_l.contains("slight");

  // Stem (thick rounded pill)
  canvas.fill_rounded_rect(RectF::new(cx - 3.5, cy - 2.0, 7.0, 22.0), 3.5, col);
  if is_uturn {
    canvas.fill_rounded_rect(RectF::new(cx - 16.0, cy - 14.0, 20.0, 7.0), 3.5, col);
    canvas.fill_rounded_rect(RectF::new(cx - 16.0, cy - 14.0, 7.0, 22.0), 3.5, col);
    let head = [(cx - 21.0, cy + 4.0), (cx - 4.0, cy + 4.0), (cx - 12.5, cy + 16.0)];
    canvas.fill_polygon(&head, col);
  } else if is_left {
    let sy = if is_slight { cy - 10.0 } else { cy - 6.0 };
    canvas.fill_rounded_rect(RectF::new(cx - 14.0, sy, 17.5, 7.0), 3.5, col);
    let head = [(cx - 10.0, sy - 7.0), (cx - 10.0, sy + 14.0), (cx - 22.0, sy + 3.5)];
    canvas.fill_polygon(&head, col);
  } else if is_right {
    let sy = if is_slight { cy - 10.0 } else { cy - 6.0 };
    canvas.fill_rounded_rect(RectF::new(cx - 3.5, sy, 17.5, 7.0), 3.5, col);
    let head = [(cx + 10.0, sy - 7.0), (cx + 10.0, sy + 14.0), (cx + 22.0, sy + 3.5)];
    canvas.fill_polygon(&head, col);
  } else {
    canvas.fill_rounded_rect(RectF::new(cx - 3.5, cy - 12.0, 7.0, 32.0), 3.5, col);
    let head = [(cx - 11.0, cy - 6.0), (cx + 11.0, cy - 6.0), (cx, cy - 20.0)];
    canvas.fill_polygon(&head, col);
  }
}

/// Planned stop bar state (`mici/onroad/model_renderer.py:42-83`).
struct StopPoint {
  active: bool,
  dist: f32,
  alpha: FirstOrderFilter,
}

impl StopPoint {
  fn new() -> Self {
    Self { active: false, dist: 0.0, alpha: FirstOrderFilter::new(0.0, 0.15, true) }
  }

  fn update(&mut self, st: &UiState, lead_min_d: f32, dt: f32) {
    let mut stop_d = None;
    if st.has_longitudinal_control() && st.v_ego > 0.5 && st.model.vel_x.len() == st.model.path_x.len() {
      for (&x, &vx) in st.model.path_x.iter().zip(st.model.vel_x.iter()) {
        if x > 2.0 && vx < 1.0 {
          stop_d = Some(x);
          break;
        }
      }
    }
    let valid_stop = stop_d.filter(|&d| d < 60.0 && d < lead_min_d - 3.0);
    if let Some(d) = valid_stop {
      self.active = true;
      self.dist = d;
    } else if self.active {
      self.dist = (self.dist - st.v_ego * dt).max(0.0);
      if self.dist < 1.5 || st.v_ego < 0.2 {
        self.active = false;
      }
    }
    self.alpha.update(if self.active && st.engaged { 1.0 } else { 0.0 }, dt);
  }
}

/// Cache of the converted NV12->RGBA camera background so 60 Hz UI frames reuse
/// the 20 Hz camera conversion whenever frame, crop, viewport, and saturation are unchanged.
#[derive(PartialEq, Eq)]
struct CameraBgKey {
  is_wide: bool,
  frame_seq: u64,
  server_id: u64,
  width: usize,
  height: usize,
  stride: usize,
  src_rect: [u32; 4],
  content: [u32; 4],
  sat_256: i32,
}

#[derive(Default)]
struct CameraBgCache {
  key: Option<CameraBgKey>,
  dx0: usize,
  dy0: usize,
  w: usize,
  h: usize,
  buf: Vec<PremultipliedColorU8>,
}

impl CameraBgCache {
  fn invalidate(&mut self) {
    self.key = None;
  }
}

/// Pre-rendered 26x26 rounded-black corner masks for the fake viewport border.
/// Visually identical (<= 1 LSB AA rounding) to `stroke_rounded_rect(content +/- 10, r=32, w=20, BLACK)`
/// inside `content`, but blits only 2,704 pixels/frame instead of tessellating and rasterizing a full stroked path.
const VIEWPORT_CORNER_SZ: usize = 26;

struct ViewportCornerCache {
  x: i32,
  y: i32,
  w: u32,
  h: u32,
  tl: Pixmap,
  tr: Pixmap,
  bl: Pixmap,
  br: Pixmap,
}

impl ViewportCornerCache {
  fn build(x: i32, y: i32, w: u32, h: u32) -> Option<Self> {
    if x < 0
      || y < 0
      || (w as usize) < VIEWPORT_CORNER_SZ * 2
      || (h as usize) < VIEWPORT_CORNER_SZ * 2
      || (x as usize) + (w as usize) > LOGICAL_W
      || (y as usize) + (h as usize) > LOGICAL_H
    {
      return None;
    }
    let mut tmp = Canvas::new();
    tmp.clear(Rgba::new(0, 0, 0, 0));
    let r = RectF::new(x as f32, y as f32, w as f32, h as f32);
    tmp.push_clip(r);
    tmp.stroke_rounded_rect(RectF::new(r.x - 10.0, r.y - 10.0, r.w + 20.0, r.h + 20.0), 32.0, 20.0, Rgba::BLACK);
    tmp.pop_clip();

    let extract = |sx0: usize, sy0: usize| -> Option<Pixmap> {
      let mut pm = Pixmap::new(VIEWPORT_CORNER_SZ as u32, VIEWPORT_CORNER_SZ as u32)?;
      let src = tmp.pixmap.pixels();
      let dst = pm.pixels_mut();
      for row in 0..VIEWPORT_CORNER_SZ {
        let srow = (sy0 + row) * LOGICAL_W + sx0;
        let drow = row * VIEWPORT_CORNER_SZ;
        dst[drow..drow + VIEWPORT_CORNER_SZ].copy_from_slice(&src[srow..srow + VIEWPORT_CORNER_SZ]);
      }
      Some(pm)
    };
    let xi = x as usize;
    let yi = y as usize;
    let wi = w as usize;
    let hi = h as usize;
    Some(Self {
      x,
      y,
      w,
      h,
      tl: extract(xi, yi)?,
      tr: extract(xi + wi - VIEWPORT_CORNER_SZ, yi)?,
      bl: extract(xi, yi + hi - VIEWPORT_CORNER_SZ)?,
      br: extract(xi + wi - VIEWPORT_CORNER_SZ, yi + hi - VIEWPORT_CORNER_SZ)?,
    })
  }

  fn draw(&self, canvas: &mut Canvas) {
    let cs = VIEWPORT_CORNER_SZ as i32;
    canvas.draw_pixmap_aligned(&self.tl, self.x, self.y, 1.0);
    canvas.draw_pixmap_aligned(&self.tr, self.x + self.w as i32 - cs, self.y, 1.0);
    canvas.draw_pixmap_aligned(&self.bl, self.x, self.y + self.h as i32 - cs, 1.0);
    canvas.draw_pixmap_aligned(&self.br, self.x + self.w as i32 - cs, self.y + self.h as i32 - cs, 1.0);
  }
}

pub struct OnroadRenderer {
  narrow_cam: VisionIpcClient,
  wide_cam: VisionIpcClient,
  cabin_cam: VisionIpcClient,
  map_cam: VisionIpcClient,
  use_wide: bool,
  want_wide: bool,
  was_started: bool,
  y_lut: [u8; 256],
  cabin_lut: [u8; 256],
  cam_bg_cache: CameraBgCache,
  viewport_corners: Option<ViewportCornerCache>,
  scratch_leads: Vec<(f32, f32)>,
  scratch_path_pts: Vec<(f32, f32, f32)>,
  scratch_poly: Vec<(f32, f32)>,
  scratch_right: Vec<(f32, f32)>,
  scratch_arc: Vec<(f32, f32)>,

  // Filters
  status: StatusFade,
  torque_filter: FirstOrderFilter,
  torque_alpha: FirstOrderFilter,
  wheel_angle: FirstOrderFilter,
  wheel_alpha: FirstOrderFilter,
  wheel_crit: FirstOrderFilter,
  wheel_changed_at: f64,
  wheel_state_key: (UiStatus, bool, bool),

  set_speed_last: f32,
  set_speed_changed_at: f64,
  set_speed_alpha: FirstOrderFilter,
  prev_engaged: bool,
  personality_last: Option<usize>,
  show_personality: bool,
  personality_alpha: FirstOrderFilter,

  dm_fade: FirstOrderFilter,
  dm_color: FirstOrderFilter,
  dm_rot: FirstOrderFilter,
  dm_pitch_f: FirstOrderFilter,
  dm_yaw_f: FirstOrderFilter,
  dm_warn: FirstOrderFilter,
  conf_filter: FirstOrderFilter,
  conf_alpha: FirstOrderFilter,
  long_lit: [FirstOrderFilter; 4],
  long_fade: FirstOrderFilter,
  stop_point: StopPoint,
  chestnut_active_since: Option<f64>,
  turn_indicator: TurnSpeedIndicator,

  alert_y: BounceFilter,
  alert_alpha: FirstOrderFilter,
  prev_alert: Option<ActiveAlert>,
  last_icon_left: bool,
  blink_timer: f64,

  // Cabin preview label timer
  cabin_label_changed_at: f64,
  cabin_last_detected: bool,

  // Bookmark swipe-left
  pub swiping_left: bool,
  pub bm_dragging: bool,
  bm_start_x: f32,
  bm_cur_x: f32,
  bm_triggered_at: f64,
  bm_offset: BounceFilter,
  pub bookmark_fired: bool,
}

impl OnroadRenderer {
  pub fn new() -> Self {
    Self {
      narrow_cam: VisionIpcClient::new("camerad", VISION_STREAM_NARROW_ROAD),
      wide_cam: VisionIpcClient::new("camerad", VISION_STREAM_WIDE_ROAD),
      cabin_cam: VisionIpcClient::new("camerad", VISION_STREAM_CABIN),
      map_cam: VisionIpcClient::new("mapsd", VISION_STREAM_MAP),
      use_wide: false,
      want_wide: false,
      was_started: false,
      y_lut: build_road_y_lut(),
      cabin_lut: build_cabin_lut(),
      cam_bg_cache: CameraBgCache::default(),
      viewport_corners: None,
      scratch_leads: Vec::with_capacity(8),
      scratch_path_pts: Vec::with_capacity(40),
      scratch_poly: Vec::with_capacity(80),
      scratch_right: Vec::with_capacity(40),
      scratch_arc: Vec::with_capacity(96),
      status: StatusFade::new(0.1),
      torque_filter: FirstOrderFilter::new(0.0, 0.1, true),
      torque_alpha: FirstOrderFilter::new(0.0, 0.1, true),
      wheel_angle: FirstOrderFilter::new(0.0, 0.1, true),
      wheel_alpha: FirstOrderFilter::new(0.0, 0.1, true),
      wheel_crit: FirstOrderFilter::new(0.0, 0.1, true),
      wheel_changed_at: -10.0,
      wheel_state_key: (UiStatus::Disengaged, false, false),
      set_speed_last: 255.0,
      set_speed_changed_at: -10.0,
      set_speed_alpha: FirstOrderFilter::new(0.0, 0.1, true),
      prev_engaged: false,
      personality_last: None,
      show_personality: false,
      personality_alpha: FirstOrderFilter::new(0.0, 0.1, true),
      dm_fade: FirstOrderFilter::new(0.0, 0.1, true),
      dm_color: FirstOrderFilter::new(1.0, 0.1, true),
      dm_rot: FirstOrderFilter::new(0.0, 0.1, false),
      dm_pitch_f: FirstOrderFilter::new(0.0, 0.05, false),
      dm_yaw_f: FirstOrderFilter::new(0.0, 0.05, false),
      dm_warn: FirstOrderFilter::new(0.0, 0.1, true),
      conf_filter: FirstOrderFilter::new(1.0, 0.5, true),
      conf_alpha: FirstOrderFilter::new(0.0, 0.05, true),
      long_lit: [
        FirstOrderFilter::new(0.0, 0.1, true),
        FirstOrderFilter::new(0.0, 0.1, true),
        FirstOrderFilter::new(0.0, 0.1, true),
        FirstOrderFilter::new(0.0, 0.1, true),
      ],
      long_fade: FirstOrderFilter::new(1.0, 0.1, true),
      stop_point: StopPoint::new(),
      chestnut_active_since: None,
      turn_indicator: TurnSpeedIndicator::new(),
      alert_y: BounceFilter::new(-50.0, 0.1),
      alert_alpha: FirstOrderFilter::new(0.0, 0.05, true),
      prev_alert: None,
      last_icon_left: true,
      blink_timer: 0.0,
      cabin_label_changed_at: 0.0,
      cabin_last_detected: false,
      swiping_left: false,
      bm_dragging: false,
      bm_start_x: 0.0,
      bm_cur_x: 0.0,
      bm_triggered_at: -10.0,
      bm_offset: BounceFilter::new(-50.0, 0.1),
      bookmark_fired: false,
    }
  }

  pub fn handle_touch(&mut self, ev: &TouchEvent, started: bool) -> bool {
    if !started || ev.slot != 0 {
      self.swiping_left = false;
      self.bm_dragging = false;
      return false;
    }
    if ev.pressed {
      self.bm_start_x = ev.x;
      self.bm_cur_x = ev.x;
      self.bm_dragging = true;
      self.swiping_left = false;
    } else if ev.down && self.bm_dragging {
      self.bm_cur_x = ev.x;
      let dx = self.bm_start_x - self.bm_cur_x;
      if dx > 20.0 {
        self.swiping_left = true;
      }
    } else if ev.released && self.bm_dragging {
      let dx = self.bm_start_x - self.bm_cur_x;
      if self.swiping_left && dx > 150.0 {
        self.bm_triggered_at = ev.t;
        self.bookmark_fired = true;
      }
      self.bm_dragging = false;
      self.swiping_left = false;
      return dx > 20.0;
    }
    self.swiping_left
  }

  pub fn update(&mut self, st: &UiState, dt: f32) {
    // Clear stale frames & alerts on offroad transition
    if !st.started && self.was_started {
      self.narrow_cam.clear_latest();
      self.wide_cam.clear_latest();
      self.map_cam.clear_latest();
      self.prev_alert = None;
      self.alert_alpha.x = 0.0;
      self.set_speed_changed_at = -10.0;
      self.personality_last = None;
      self.chestnut_active_since = None;
      self.turn_indicator.reset();
    }
    self.was_started = st.started;

    self.status.update_at(st.status, st.now, dt);
    self.turn_indicator.update(st, dt);

    // Torque estimation (angle/curvature vs direct torque)
    let raw_torque = if st.lat_is_angle_or_curv {
      if st.lat_active {
        let actual_lat = st.curvature * st.v_ego * st.v_ego;
        let desired_lat = st.desired_curvature * st.v_ego * st.v_ego;
        let roll_weight = ((st.v_ego - 5.0) / 10.0).clamp(0.0, 1.0);
        let roll_comp = st.roll * 9.81 * roll_weight;
        ((actual_lat - roll_comp) + (desired_lat - actual_lat)) / st.cp.max_lateral_accel.max(0.5)
      } else {
        0.0
      }
    } else {
      -st.actuator_torque
    };
    let clamped_t = if raw_torque.is_finite() { raw_torque.clamp(-1.0, 1.0) } else { 0.0 };
    self.torque_filter.update(clamped_t, dt);

    // Track set-speed & personality change timers (handles fresh engage + disengage clear + no startup flash)
    if st.started && st.received_since_started("carState") {
      let just_engaged = st.engaged && !self.prev_engaged;
      let just_disengaged = !st.engaged && self.prev_engaged;
      if just_disengaged {
        self.set_speed_changed_at = -10.0;
      } else if st.engaged && (just_engaged || (st.v_cruise_cluster - self.set_speed_last).abs() > 0.2) {
        self.set_speed_changed_at = st.now;
        self.show_personality = false;
      }
      self.set_speed_last = st.v_cruise_cluster;
      self.prev_engaged = st.engaged;
    } else {
      self.prev_engaged = false;
    }
    if st.started && st.received_since_started("selfdriveState") {
      if let Some(prev_p) = self.personality_last {
        if st.personality != prev_p {
          self.set_speed_changed_at = st.now;
          self.show_personality = true;
        }
      }
      self.personality_last = Some(st.personality);
    }

    // Track Chestnut/Jetlink active fade timer
    if st.chestnut_state == ChestnutState::Active {
      if self.chestnut_active_since.is_none() {
        self.chestnut_active_since = Some(st.now);
      }
    } else {
      self.chestnut_active_since = None;
    }

    // Hitless narrow <-> wide stream switching (swap only once target stream delivers a frame)
    if st.started {
      if st.has_longitudinal_control() {
        if st.v_ego < 5.0 {
          self.want_wide = true;
        } else if st.v_ego > 10.0 {
          self.want_wide = false;
        }
      } else {
        self.want_wide = false;
      }
      if self.want_wide != self.use_wide {
        let target_ready = if self.want_wide {
          self.wide_cam.poll() || self.wide_cam.latest().is_some()
        } else {
          self.narrow_cam.poll() || self.narrow_cam.latest().is_some()
        };
        if target_ready {
          self.use_wide = self.want_wide;
        }
      }
      if self.use_wide {
        self.wide_cam.poll();
      } else {
        self.narrow_cam.poll();
      }
      if st.navigation_enabled && st.nav_destination_set {
        self.map_cam.poll();
      }
    } else {
      self.cam_bg_cache.invalidate();
    }

    // StopPoint update
    let lead_min_d = if st.lead_one.present { st.lead_one.d_rel + RADAR_TO_CAMERA } else { f32::MAX };
    self.stop_point.update(st, lead_min_d, dt);

    // Confidence ball filter (primed at 1.0 while disengaged so engaging never flashes red/orange)
    let conf_tgt = if st.status != UiStatus::Disengaged {
      (1.0 - st.model.disengage_brake_max).clamp(0.0, 1.0) * (1.0 - st.model.disengage_steer_max).clamp(0.0, 1.0)
    } else {
      1.0
    };
    self.conf_filter.update(conf_tgt, dt);

    // Bookmark offset filter
    let bm_tgt = if self.swiping_left {
      (self.bm_start_x - self.bm_cur_x).min(240.0)
    } else if st.now - self.bm_triggered_at < 1.5 {
      200.0
    } else {
      -50.0
    };
    self.bm_offset.update(bm_tgt, dt);
  }

  pub fn render(&mut self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, rect: RectF, dt: f32) {
    self.render_with_nv12(canvas, assets, st, rect, dt, None);
  }

  /// Render the complete onroad screen, optionally using an injected raw NV12 camera frame
  /// (used by `--render-frame` and automated tests so the exact production pipeline runs).
  pub fn render_with_nv12(
    &mut self,
    canvas: &mut Canvas,
    assets: &mut Assets,
    st: &UiState,
    rect: RectF,
    dt: f32,
    injected: Option<(&RawNv12Frame, bool)>,
  ) {
    canvas.fill_rect(rect, Rgba::BLACK);

    if !st.started {
      // Offroad view inside Onroad page (matches augmented_road_view.py:187-192)
      let cam_r = RectF::new(rect.x + SIDE_PANEL_WIDTH, rect.y, rect.w - SIDE_PANEL_WIDTH, rect.h);
      let (title, sub) = if !st.panda_known {
        ("openpilot starting", "system booting")
      } else if st.ignition {
        ("openpilot can't start", "check alerts")
      } else {
        ("start the car", "to use openpilot")
      };
      canvas.draw_text_box(
        assets,
        RectF::new(cam_r.x + 8.0, cam_r.y + 8.0, cam_r.w - 16.0, 62.0),
        title,
        FontWeight::Display,
        46.0,
        Rgba::WHITE,
        AlignH::Left,
        AlignV::Top,
        true,
        0.95,
        0.0,
        false,
      );
      canvas.draw_text_box(
        assets,
        RectF::new(cam_r.x + 8.0, cam_r.y + 78.0, cam_r.w - 16.0, 56.0),
        sub,
        FontWeight::Roman,
        40.0,
        Rgba::WHITE.with_alpha(0.65),
        AlignH::Left,
        AlignV::Top,
        true,
        1.0,
        0.0,
        false,
      );
      self.render_left_panel(
        canvas,
        assets,
        st,
        None,
        RectF::new(rect.x, rect.y, SIDE_PANEL_WIDTH, rect.h),
        false,
        false,
        dt,
      );
      return;
    }

    let resolved_alert = resolve_onroad_alert(st);
    let has_alert = resolved_alert.is_some() || (self.alert_alpha.x > 0.02 && self.prev_alert.is_some());
    let alert_is_critical = resolved_alert
      .as_ref()
      .or(self.prev_alert.as_ref())
      .map(|a| a.status_enum() == AlertStatus::Critical)
      .unwrap_or(false);
    let show_nav = st.navigation_enabled && st.nav_destination_set && !has_alert;
    let side_w = if show_nav { 0.0 } else { SIDE_PANEL_WIDTH };
    let content =
      RectF::new(rect.x + side_w, rect.y, rect.w - if show_nav { NAV_PANEL_WIDTH } else { SIDE_PANEL_WIDTH }, rect.h);

    canvas.push_clip(content);

    // 1. Live camera frame (NV12 -> RGBA) + unified 3D model transform
    let sat_256 = if st.status != UiStatus::Disengaged { 51 } else { 256 };
    let (frame_w, frame_h, is_wide) = if let Some((raw, wide)) = injected {
      (raw.width, raw.height, wide)
    } else {
      let cam = if self.use_wide { &self.wide_cam } else { &self.narrow_cam };
      let (w, h) = cam.latest().map(|f| (f.width, f.height)).unwrap_or((1344, 760));
      (w, h, self.use_wide)
    };
    let (src_rect, model_m) = calc_camera_and_model_transform(content, frame_w, frame_h, st, is_wide);
    if let Some((raw, _)) = injected {
      canvas.blit_nv12_src(
        raw.y_plane(),
        raw.uv_plane(),
        raw.width,
        raw.height,
        raw.stride,
        src_rect,
        content,
        false,
        sat_256,
        &self.y_lut,
      );
    } else {
      let cam = if self.use_wide { &self.wide_cam } else { &self.narrow_cam };
      if let Some(frame) = cam.latest() {
        let key = CameraBgKey {
          is_wide: self.use_wide,
          frame_seq: cam.frame_seq,
          server_id: frame.server_id,
          width: frame.width,
          height: frame.height,
          stride: frame.stride,
          src_rect: [src_rect.x.to_bits(), src_rect.y.to_bits(), src_rect.w.to_bits(), src_rect.h.to_bits()],
          content: [content.x.to_bits(), content.y.to_bits(), content.w.to_bits(), content.h.to_bits()],
          sat_256,
        };
        if self.cam_bg_cache.key.as_ref() == Some(&key) {
          canvas.blit_buf_to_rect(
            self.cam_bg_cache.dx0,
            self.cam_bg_cache.dy0,
            self.cam_bg_cache.w,
            self.cam_bg_cache.h,
            &self.cam_bg_cache.buf,
          );
        } else {
          canvas.blit_nv12_src(
            frame.y_plane(),
            frame.uv_plane(),
            frame.width,
            frame.height,
            frame.stride,
            src_rect,
            content,
            false,
            sat_256,
            &self.y_lut,
          );
          let dx0 = content.x.floor().max(0.0) as usize;
          let dy0 = content.y.floor().max(0.0) as usize;
          let dx1 = (content.x + content.w).ceil().min(LOGICAL_W as f32) as usize;
          let dy1 = (content.y + content.h).ceil().min(LOGICAL_H as f32) as usize;
          let bw = dx1.saturating_sub(dx0);
          let bh = dy1.saturating_sub(dy0);
          canvas.copy_rect_to_buf(dx0, dy0, bw, bh, &mut self.cam_bg_cache.buf);
          self.cam_bg_cache.dx0 = dx0;
          self.cam_bg_cache.dy0 = dy0;
          self.cam_bg_cache.w = bw;
          self.cam_bg_cache.h = bh;
          self.cam_bg_cache.key = Some(key);
        }
      } else {
        self.cam_bg_cache.invalidate();
        canvas.fill_rect(content, Rgba::new(14, 16, 20, 255));
      }
    }

    // 2. 3D->2D Model overlays (aligned with blitted frame via shared `model_m`)
    self.render_model(canvas, st, content, &model_m);

    // 3. Full-viewport bottom fade vignette (`onroad_fade.png` 1:1 over content_rect)
    canvas.draw_icon(
      assets,
      "icons_mici/onroad/onroad_fade.png",
      content.x,
      content.y,
      content.w as u32,
      content.h as u32,
      1.0,
    );

    // 4. Alert overlay BEFORE HudRenderer/ConfidenceBall (matches augmented_road_view.py:259-275)
    self.render_alert(canvas, assets, st, resolved_alert.as_ref(), content, dt);

    // 5. Torque bar (hidden only on critical alerts) + DSP Vision HUD + Chestnut/Jetlink + Set Speed + Right badges
    self.render_torque_bar(canvas, st, content, has_alert && alert_is_critical, dt);
    self.render_dsp_vision_hud(canvas, assets, st, content);
    self.render_model_source(canvas, assets, st, content);
    let top_text_active = self.render_set_speed(canvas, assets, st, content, !has_alert, dt);
    let right_badge_left = self.render_right_badges(canvas, assets, st, content, !show_nav && !has_alert);
    self.render_turn_speed_indicator(
      canvas,
      assets,
      st,
      content,
      top_text_active,
      right_badge_left,
      has_alert && alert_is_critical,
    );

    // 6. Confidence orb (shown only when engaged/overriding and confidence is low, i.e., not green)
    self.render_confidence_ball(canvas, st, content, show_nav || resolved_alert.is_some(), dt);

    // 7. Fake rounded black viewport border (cached 4x 26x26 corners for integer viewports)
    if content.x == content.x.trunc()
      && content.y == content.y.trunc()
      && content.w == content.w.trunc()
      && content.h == content.h.trunc()
      && content.w >= (VIEWPORT_CORNER_SZ * 2) as f32
      && content.h >= (VIEWPORT_CORNER_SZ * 2) as f32
    {
      let cx = content.x as i32;
      let cy = content.y as i32;
      let cw = content.w as u32;
      let ch = content.h as u32;
      let needs_rebuild =
        self.viewport_corners.as_ref().map(|c| c.x != cx || c.y != cy || c.w != cw || c.h != ch).unwrap_or(true);
      if needs_rebuild {
        self.viewport_corners = ViewportCornerCache::build(cx, cy, cw, ch);
      }
      if let Some(corners) = self.viewport_corners.as_ref() {
        corners.draw(canvas);
      } else {
        canvas.stroke_rounded_rect(
          RectF::new(content.x - 10.0, content.y - 10.0, content.w + 20.0, content.h + 20.0),
          32.0,
          20.0,
          Rgba::BLACK,
        );
      }
    } else {
      canvas.stroke_rounded_rect(
        RectF::new(content.x - 10.0, content.y - 10.0, content.w + 20.0, content.h + 20.0),
        32.0,
        20.0,
        Rgba::BLACK,
      );
    }

    canvas.pop_clip();

    // 8. Bookmark swipe icon rendered OUTSIDE scissor clip at 180x180 (matches augmented_road_view.py:282)
    if self.bm_offset.x > 1.0 {
      let bx = rect.x + rect.w - self.bm_offset.x;
      let by = rect.y + (rect.h - 180.0) * 0.5;
      let armed = st.now - self.bm_triggered_at < 1.5 || (self.swiping_left && self.bm_start_x - self.bm_cur_x > 150.0);
      let icon = if armed { "icons_mici/onroad/bookmark_fill.png" } else { "icons_mici/onroad/bookmark.png" };
      canvas.draw_icon(assets, icon, bx, by, 180, 180, 0.95);
    }

    // 9. Left side panel (hide DMoji + LongIndicator in nav mode while MAX/personality text shows)
    if !show_nav {
      self.render_left_panel(
        canvas,
        assets,
        st,
        resolved_alert.as_ref(),
        RectF::new(rect.x, rect.y, SIDE_PANEL_WIDTH, rect.h),
        true,
        false,
        dt,
      );
    } else {
      self.render_left_panel(
        canvas,
        assets,
        st,
        resolved_alert.as_ref(),
        RectF::new(rect.x, rect.y, 92.0, rect.h),
        true,
        top_text_active,
        dt,
      );
      let nav_r = RectF::new(rect.x + rect.w - NAV_PANEL_WIDTH, rect.y, NAV_PANEL_WIDTH, rect.h);
      self.render_nav_panel(canvas, assets, st, nav_r);
    }
  }

  fn render_model(&mut self, canvas: &mut Canvas, st: &UiState, rect: RectF, m: &Mat3) {
    let vis = 1.0 - self.status.weight(UiStatus::Disengaged);
    let z_off = st.calib_height;

    // Collect leads first so path can truncate at nearest lead AND lead bars draw even when disengaged
    self.scratch_leads.clear();
    if st.has_longitudinal_control() {
      if st.e2e_long_source && !st.model.leads_v3.is_empty() {
        for l in &st.model.leads_v3 {
          if l.0 > 0.5 && self.scratch_leads.iter().all(|&(d, _)| (d - l.1).abs() >= 3.0) {
            self.scratch_leads.push((l.1, l.2));
          }
        }
      } else if st.radar_valid {
        if st.lead_one.present {
          self.scratch_leads.push((st.lead_one.d_rel + RADAR_TO_CAMERA, -st.lead_one.y_rel));
        }
        if st.lead_two.present && (!st.lead_one.present || (st.lead_two.d_rel - st.lead_one.d_rel).abs() >= 3.0) {
          self.scratch_leads.push((st.lead_two.d_rel + RADAR_TO_CAMERA, -st.lead_two.y_rel));
        }
      }
    }
    let nearest_lead_d = self.scratch_leads.iter().map(|&(d, _)| d).fold(f32::MAX, f32::min);

    if vis >= 0.02 && st.model.path_x.len() >= 2 {
      let mut max_x = st.model.path_x.last().copied().unwrap_or(50.0).min(MAX_DRAW_DISTANCE);
      if nearest_lead_d < max_x {
        let trunc = (nearest_lead_d - (nearest_lead_d * 0.35).min(10.0)).max(2.0);
        max_x = max_x.min(trunc);
      }

      let base_ll = self.status.color(Rgba::new(200, 200, 200, 255), Rgba::GREEN, Rgba::WHITE);
      let t = self.torque_filter.x;

      // Lane lines (4): probability-scaled widths (0.12, 0.16, 0.16, 0.16)
      for i in 0..4 {
        let prob = st.model.lane_line_probs[i];
        if prob < 0.05 || st.model.lane_lines[i].len() < 2 {
          continue;
        }
        let adjacent = i == 1 || i == 2;
        let left_side = i == 0 || i == 1;
        let alpha = prob.clamp(0.0, 0.7) * vis;
        let mut col = if adjacent { base_ll } else { Rgba::WHITE }.with_alpha(alpha);
        if adjacent && t.abs() > 0.6 && (left_side == (t > 0.0)) {
          let blend = ((t.abs() - 0.6) / 0.2).clamp(0.0, 1.0);
          col = Rgba::lerp(col, Rgba::ORANGE.with_alpha(alpha), blend);
        }
        let hw = (if i == 0 { 0.12 } else { 0.16 }) * prob.clamp(0.3, 1.0);
        // modelV2.laneLines are already at road surface height (z ~= calib_height); z_off = 0.0 matches model_renderer.py:155
        build_strip_polygon_into(
          m,
          &st.model.lane_lines[i],
          hw,
          0.0,
          rect.x,
          rect.y,
          max_x,
          &mut self.scratch_poly,
          &mut self.scratch_right,
        );
        canvas.fill_polygon(&self.scratch_poly, col);
      }

      // Road edges (2): white for non-adjacent, base_ll (+ orange on high torque) when adjacent
      for i in 0..2 {
        let prob = (1.0 - st.model.road_edge_stds[i]).clamp(0.0, 0.7) * vis;
        if prob < 0.05 || st.model.road_edges[i].len() < 2 {
          continue;
        }
        let adjacent = st.model.lane_line_probs[i + 1] < 0.25;
        let left_side = i == 0;
        let mut col = if adjacent { base_ll } else { Rgba::WHITE }.with_alpha(prob);
        if adjacent && t.abs() > 0.6 && (left_side == (t > 0.0)) {
          let blend = ((t.abs() - 0.6) / 0.2).clamp(0.0, 1.0);
          col = Rgba::lerp(col, Rgba::ORANGE.with_alpha(prob), blend);
        }
        // modelV2.roadEdges are already at road surface height; z_off = 0.0 matches model_renderer.py:160
        build_strip_polygon_into(
          m,
          &st.model.road_edges[i],
          0.16,
          0.0,
          rect.x,
          rect.y,
          max_x,
          &mut self.scratch_poly,
          &mut self.scratch_right,
        );
        canvas.fill_polygon(&self.scratch_poly, col);
      }

      // Driving path polygon (0.9m half-width; acceleration HSLA gradient when openpilot long)
      self.scratch_path_pts.clear();
      self.scratch_path_pts.extend(
        st.model.path_x.iter().zip(st.model.path_y.iter()).zip(st.model.path_z.iter()).map(|((&x, &y), &z)| (x, y, z)),
      );
      build_strip_polygon_into(
        m,
        &self.scratch_path_pts,
        0.9,
        z_off,
        rect.x,
        rect.y,
        max_x,
        &mut self.scratch_poly,
        &mut self.scratch_right,
      );
      if self.scratch_poly.len() >= 4 {
        let (top_col, bot_col) = if st.has_longitudinal_control() && !st.model.accel_x.is_empty() {
          let a_near = st.model.accel_x.first().copied().unwrap_or(0.0);
          let a_far = st.model.accel_x.get(st.model.accel_x.len() / 2).copied().unwrap_or(a_near);
          let hue_of = |acc: f32| (148.0 + acc.clamp(-1.5, 1.5) * 40.0).clamp(0.0, 148.0);
          (hsla_to_rgba(hue_of(a_far), 0.94, 0.50, 0.16 * vis), hsla_to_rgba(hue_of(a_near), 0.94, 0.48, 0.68 * vis))
        } else {
          // Stock longitudinal gradient
          (Rgba::new(0, 255, 128, (35.0 * vis) as u8), Rgba::new(0, 210, 96, (165.0 * vis) as u8))
        };
        canvas.fill_polygon_gradient(
          &self.scratch_poly,
          (rect.x, rect.y + rect.h * 0.4),
          (rect.x, rect.y + rect.h),
          &[(0.0, top_col), (1.0, bot_col)],
        );
      }

      // StopPoint planned stop bar
      if self.stop_point.alpha.x > 0.02 && self.stop_point.dist > 1.5 {
        let sd = self.stop_point.dist;
        let path_z =
          st.model.path_x.iter().zip(st.model.path_z.iter()).find(|(&x, _)| x >= sd).map(|(_, &z)| z).unwrap_or(0.0);
        let path_y =
          st.model.path_x.iter().zip(st.model.path_y.iter()).find(|(&x, _)| x >= sd).map(|(_, &y)| y).unwrap_or(0.0);
        if let (Some(lp), Some(rp)) = (
          project_pt(m, sd, path_y - 1.1, path_z + z_off, rect.x, rect.y),
          project_pt(m, sd, path_y + 1.1, path_z + z_off, rect.x, rect.y),
        ) {
          let h = 6.0;
          let bar = [(lp.0, lp.1 - h), (rp.0, rp.1 - h), (rp.0, rp.1), (lp.0, lp.1)];
          canvas.fill_polygon(&bar, Rgba::new(255, 70, 70, (220.0 * self.stop_point.alpha.x) as u8));
        }
      }
    }

    // Lead vehicle bars (drawn even when disengaged at 0.4 opacity if engageable/braking)
    let lead_alpha = if st.engaged {
      0.85
    } else if st.engageable || st.brake_pressed {
      0.40
    } else {
      0.0
    };
    if lead_alpha > 0.01 {
      for &(d_rel, y_rel) in &self.scratch_leads {
        if d_rel < 2.0 || d_rel > MAX_DRAW_DISTANCE {
          continue;
        }
        let path_z =
          st.model.path_x.iter().zip(st.model.path_z.iter()).find(|(&x, _)| x >= d_rel).map(|(_, &z)| z).unwrap_or(0.0);
        if let (Some(lp), Some(rp)) = (
          project_pt(m, d_rel, y_rel - 0.9, path_z + z_off, rect.x, rect.y),
          project_pt(m, d_rel, y_rel + 0.9, path_z + z_off, rect.x, rect.y),
        ) {
          // Clamp screen thickness to [3, 10] px matching `LEAD_BAR_LENGTH`
          let bar_h = (220.0 / d_rel.max(4.0)).clamp(3.0, 10.0);
          let bar = [(lp.0, lp.1 - bar_h), (rp.0, rp.1 - bar_h), (rp.0, rp.1), (lp.0, lp.1)];
          canvas.fill_polygon(&bar, Rgba::WHITE.with_alpha(lead_alpha));
        }
      }
    }
  }

  fn render_torque_bar(&mut self, canvas: &mut Canvas, _st: &UiState, rect: RectF, hidden: bool, dt: f32) {
    let engaged = self.status.weight(UiStatus::Engaged);
    let line_alpha =
      self.torque_alpha.update(if hidden { 0.0 } else { 1.0 }, dt) * (1.0 - self.status.weight(UiStatus::Disengaged));
    if line_alpha < 0.02 {
      return;
    }
    let t = self.torque_filter.x;
    let abs_t = t.abs();
    let frac = ((abs_t - 0.5) / 0.5).clamp(0.0, 1.0);
    let y_off = 22.0 + 4.0 * frac;
    let thickness = 14.0 + 42.0 * frac;
    let radius = 1200.0;
    let mid_r = radius + thickness * 0.5;
    let span = line_alpha * TORQUE_ANGLE_SPAN * rect.w / (LOGICAL_W as f32 - SIDE_PANEL_WIDTH);
    let cx = rect.x + rect.w * 0.5;
    let cy = rect.y + rect.h + radius - y_off;

    let bg_alpha = (0.15 + (0.25 + 0.25 * frac - 0.15) * engaged) * line_alpha;
    arc_bar_pts_into(mid_r, thickness, -90.0 - span * 0.5, -90.0 + span * 0.5, cx, cy, &mut self.scratch_arc);
    canvas.fill_polygon(&self.scratch_arc, Rgba::WHITE.with_alpha(bg_alpha));

    let a1 = -90.0 + span * 0.5 * t;
    arc_bar_pts_into(mid_r, thickness, -90.0, a1, cx, cy, &mut self.scratch_arc);
    let orange_w = ((abs_t - 0.75) * 4.0).clamp(0.0, 1.0);
    let dim = Rgba::WHITE.with_alpha(0.35 * line_alpha);
    let c0 = Rgba::lerp(
      dim,
      Rgba::lerp(Rgba::WHITE.with_alpha(0.9 * line_alpha), Rgba::ORANGE.with_alpha(line_alpha), orange_w),
      engaged,
    );
    let c1 = Rgba::lerp(
      dim,
      Rgba::lerp(
        Rgba::WHITE.with_alpha(0.9 * line_alpha),
        Rgba::new(255, 200, 0, 255).with_alpha(line_alpha),
        orange_w,
      ),
      engaged,
    );
    // Gradient spans 65% of actual arc half-width (matches torque_bar.py:224-243)
    let half_w = (mid_r * (span * 0.5).to_radians()) * 0.65;
    let end_x = if t < 0.0 { cx - half_w } else { cx + half_w };
    canvas.fill_polygon_gradient(&self.scratch_arc, (cx, cy), (end_x, cy), &[(0.0, c0), (1.0, c1)]);

    if abs_t < 0.5 {
      let dot_y = rect.y + rect.h - y_off - thickness * 0.5;
      canvas.fill_circle(cx, dot_y, 5.0, Rgba::new(182, 182, 182, (230.0 * line_alpha) as u8));
    }
  }

  /// Chestnut / Jetlink onroad model source indicator (`mici/onroad/hud_renderer.py:216-237`).
  fn render_model_source(&self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, rect: RectF) {
    let (icon, alpha) = match st.chestnut_state {
      ChestnutState::Disconnected => return,
      ChestnutState::Loading => {
        let pulse = 0.45 + 0.55 * (0.5 + 0.5 * ((st.now * 3.5) as f32).sin());
        ("icons_mici/chestnut.png", pulse)
      }
      ChestnutState::Uncompiled | ChestnutState::Failed => ("icons_mici/chestnut_orange.png", 0.9),
      ChestnutState::Active => {
        let age = st.now - self.chestnut_active_since.unwrap_or(st.now);
        if age > 2.5 {
          return;
        }
        let a = if age > 1.8 { (1.0 - (age - 1.8) / 0.7) as f32 } else { 0.95 };
        ("icons_mici/chestnut_green.png", a.clamp(0.0, 1.0))
      }
    };
    canvas.draw_icon(assets, icon, rect.x + 14.0, rect.y + rect.h - 48.0, 54, 32, alpha);
  }

  fn render_dsp_vision_hud(&self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, rect: RectF) {
    let bar_col = Rgba::new(255, 140, 20, 220);
    let bar_h = rect.h * 0.44;
    let by = rect.y + (rect.h - bar_h) * 0.5;
    if st.vasm_left {
      canvas.fill_rounded_rect(RectF::new(rect.x + 4.0, by, 8.0, bar_h), 4.0, bar_col);
    }
    if st.vasm_right {
      canvas.fill_rounded_rect(RectF::new(rect.x + rect.w - 12.0, by, 8.0, bar_h), 4.0, bar_col);
    }

    let conv = if st.is_metric { MS_TO_KPH } else { MS_TO_MPH };
    let v_ego = if st.v_ego_cluster_seen { st.v_ego_cluster } else { st.v_ego };
    let speed = (v_ego * conv).max(0.0);
    let mut bx = rect.x + 14.0;
    let cam_lim = st.cam_speed_limit_mps * conv;
    if cam_lim > 0.5 {
      let w = 62.0;
      let h = 72.0;
      let sy = rect.y + rect.h - 86.0;
      let over = speed > cam_lim + 5.0;
      let bg = if over { Rgba::new(255, 238, 205, 235) } else { Rgba::new(245, 245, 245, 235) };
      let border = if over { Rgba::new(235, 90, 20, 255) } else { Rgba::new(30, 110, 220, 255) };
      canvas.fill_rounded_rect(RectF::new(bx, sy, w, h), 11.0, bg);
      canvas.stroke_rounded_rect(RectF::new(bx, sy, w, h), 11.0, 3.0, border);
      canvas.draw_text_box(
        assets,
        RectF::new(bx, sy + 5.0, w, 18.0),
        "CAM",
        FontWeight::SemiBold,
        14.0,
        border,
        AlignH::Center,
        AlignV::Top,
        false,
        1.0,
        0.0,
        false,
      );
      canvas.draw_text_box(
        assets,
        RectF::new(bx, sy + 24.0, w, 40.0),
        &format!("{}", cam_lim.round() as i32),
        FontWeight::Bold,
        34.0,
        Rgba::new(15, 15, 15, 255),
        AlignH::Center,
        AlignV::Top,
        false,
        1.0,
        0.0,
        false,
      );
      bx += w + 8.0;
    }
    if st.stop_sign_detected {
      let w = 68.0;
      let h = 40.0;
      let sy = rect.y + rect.h - h - 14.0;
      canvas.fill_rounded_rect(RectF::new(bx, sy, w, h), 10.0, Rgba::new(210, 25, 25, 240));
      canvas.stroke_rounded_rect(RectF::new(bx, sy, w, h), 10.0, 3.0, Rgba::new(255, 255, 255, 245));
      canvas.draw_text_box(
        assets,
        RectF::new(bx, sy, w, h),
        "STOP",
        FontWeight::Bold,
        20.0,
        Rgba::WHITE,
        AlignH::Center,
        AlignV::Middle,
        false,
        1.0,
        0.0,
        false,
      );
    }
  }

  /// Returns `true` when MAX speed or personality text is visible (used to fade left nav icons).
  fn render_set_speed(
    &mut self,
    canvas: &mut Canvas,
    assets: &mut Assets,
    st: &UiState,
    rect: RectF,
    can_draw: bool,
    dt: f32,
  ) -> bool {
    let visible = can_draw && (st.now - self.set_speed_changed_at) < SET_SPEED_PERSISTENCE;
    let engaged = 1.0 - self.status.weight(UiStatus::Disengaged);
    let alpha = self.set_speed_alpha.update(if visible && !self.show_personality { 1.0 } else { 0.0 }, dt) * engaged;
    let pers_alpha = self.personality_alpha.update(if visible && self.show_personality { 1.0 } else { 0.0 }, dt);

    if pers_alpha > 0.02 {
      let ptxt = match st.personality {
        0 => "aggressive",
        2 => "relaxed",
        _ => "standard",
      };
      canvas.draw_text_line(
        assets,
        FontWeight::Bold,
        72.0,
        rect.x + 17.0,
        rect.y + 8.0,
        ptxt,
        Rgba::WHITE.with_alpha(0.92 * pers_alpha),
        0.0,
        true,
      );
      canvas.draw_text_line(
        assets,
        FontWeight::SemiBold,
        36.0,
        rect.x + 17.0,
        rect.y + 86.0,
        "driving personality",
        Rgba::WHITE.with_alpha(0.85 * pers_alpha),
        0.0,
        true,
      );
    }
    if alpha > 0.02 && st.v_cruise_cluster > 0.0 && st.v_cruise_cluster < 255.0 {
      let sp = if st.is_metric { st.v_cruise_cluster } else { st.v_cruise_cluster * 0.621_371 };
      let txt = format!("{}", sp.round() as i32);
      canvas.draw_text_line(
        assets,
        FontWeight::Display,
        112.0,
        rect.x + 17.0,
        rect.y + 2.0,
        &txt,
        Rgba::WHITE.with_alpha(0.92 * alpha),
        0.0,
        true,
      );
      canvas.draw_text_line(
        assets,
        FontWeight::SemiBold,
        36.0,
        rect.x + 25.0,
        rect.y + 110.0,
        "MAX",
        Rgba::WHITE.with_alpha(0.88 * alpha),
        0.0,
        true,
      );
    }
    alpha > 0.05 || pers_alpha > 0.05
  }

  fn render_right_badges(
    &self,
    canvas: &mut Canvas,
    assets: &mut Assets,
    st: &UiState,
    rect: RectF,
    show_conf_rail: bool,
  ) -> f32 {
    let conv = if st.is_metric { MS_TO_KPH } else { MS_TO_MPH };
    let v_ego = if st.v_ego_cluster_seen { st.v_ego_cluster } else { st.v_ego };
    let speed = (v_ego * conv).max(0.0);
    // Reserve rightmost 48px vertical rail for the confidence ball so badges never overlap it
    let right_pad = if show_conf_rail { 48.0 } else { 14.0 };
    let mut top_right_left = rect.x + rect.w - right_pad;

    // mapd LIMIT / NEXT at top-right
    let sign_w = 68.0;
    let sign_h = 82.0;
    let sx = rect.x + rect.w - sign_w - right_pad;
    let sy = rect.y + 12.0;
    let mapd_lim = if st.mapd.tile_loaded && st.mapd.speed_limit > 0.0 { st.mapd.speed_limit * conv } else { 0.0 };
    if mapd_lim > 0.5 {
      top_right_left = sx;
      let over = speed > mapd_lim + 5.0;
      let bg = if over { Rgba::new(255, 240, 210, 235) } else { Rgba::new(245, 245, 245, 235) };
      let border = if over { Rgba::new(235, 90, 20, 255) } else { Rgba::new(25, 25, 25, 255) };
      canvas.fill_rounded_rect(RectF::new(sx, sy, sign_w, sign_h), 12.0, bg);
      canvas.stroke_rounded_rect(RectF::new(sx, sy, sign_w, sign_h), 12.0, 3.0, border);
      canvas.draw_text_box(
        assets,
        RectF::new(sx, sy + 6.0, sign_w, 18.0),
        "LIMIT",
        FontWeight::SemiBold,
        16.0,
        Rgba::new(30, 30, 30, 255),
        AlignH::Center,
        AlignV::Top,
        false,
        1.0,
        0.0,
        false,
      );
      canvas.draw_text_box(
        assets,
        RectF::new(sx, sy + 28.0, sign_w, 46.0),
        &format!("{}", mapd_lim.round() as i32),
        FontWeight::Bold,
        40.0,
        Rgba::new(15, 15, 15, 255),
        AlignH::Center,
        AlignV::Top,
        false,
        1.0,
        0.0,
        false,
      );

      let next_lim = st.mapd.next_speed_limit * conv;
      if next_lim > 0.5
        && (next_lim - mapd_lim).abs() >= 3.0
        && st.mapd.next_speed_limit_dist > 0.0
        && st.mapd.next_speed_limit_dist < 300.0
      {
        let (nw, nh) = (54.0, 58.0);
        let (nx, ny) = (sx - nw - 8.0, sy + 12.0);
        top_right_left = nx;
        let nb = if next_lim < mapd_lim { Rgba::new(245, 155, 25, 255) } else { Rgba::new(90, 180, 255, 255) };
        canvas.fill_rounded_rect(RectF::new(nx, ny, nw, nh), 10.0, Rgba::new(20, 20, 20, 195));
        canvas.stroke_rounded_rect(RectF::new(nx, ny, nw, nh), 10.0, 2.0, nb);
        canvas.draw_text_box(
          assets,
          RectF::new(nx, ny + 4.0, nw, 16.0),
          "NEXT",
          FontWeight::SemiBold,
          13.0,
          nb,
          AlignH::Center,
          AlignV::Top,
          false,
          1.0,
          0.0,
          false,
        );
        canvas.draw_text_box(
          assets,
          RectF::new(nx, ny + 22.0, nw, 32.0),
          &format!("{}", next_lim.round() as i32),
          FontWeight::Bold,
          28.0,
          Rgba::WHITE,
          AlignH::Center,
          AlignV::Top,
          false,
          1.0,
          0.0,
          false,
        );
      }
    }

    // Bottom-right stack positioned cleanly above the curved torque bar (top ~rect.h - 36).
    // Road name sits on the lower row (y = rect.h - 66..rect.h - 40); MADS & Early E2E share
    // a compact side-by-side row above it so even LIMIT + CRV + MADS + E2E + road name never overlap.
    let mut bottom_y = rect.y + rect.h - 40.0;
    if st.mapd.tile_loaded && !st.mapd.road_name.is_empty() {
      let lbl: String = st.mapd.road_name.chars().take(22).collect();
      let (tw, _) = assets.measure_text(FontWeight::SemiBold, 19.0, &lbl, 0.0);
      let (pw, ph) = (tw + 16.0, 26.0);
      let px = rect.x + rect.w - pw - right_pad;
      let py = bottom_y - ph;
      bottom_y = py - 6.0;
      canvas.fill_rounded_rect(RectF::new(px, py, pw, ph), 11.0, Rgba::new(0, 0, 0, 155));
      canvas.draw_text_box(
        assets,
        RectF::new(px, py, pw, ph),
        &lbl,
        FontWeight::SemiBold,
        19.0,
        Rgba::WHITE.with_alpha(0.92),
        AlignH::Center,
        AlignV::Middle,
        false,
        1.0,
        0.0,
        false,
      );
    }

    let mut pill_right = rect.x + rect.w - right_pad;
    let pill_h = 24.0;
    let pill_y = bottom_y - pill_h;

    if (st.cp.alternative_experience & 4) != 0 && st.cc_enabled {
      let lbl = if st.lat_active && st.cruise_enabled {
        "MADS+ACC"
      } else if st.lat_active {
        "MADS"
      } else {
        "MADS PAUSE"
      };
      let bg = if st.lat_active { Rgba::new(25, 165, 70, 215) } else { Rgba::new(45, 45, 45, 195) };
      let (tw, _) = assets.measure_text(FontWeight::SemiBold, 15.0, lbl, 0.0);
      let pw = tw + 14.0;
      let px = pill_right - pw;
      pill_right = px - 6.0;
      canvas.fill_rounded_rect(RectF::new(px, pill_y, pw, pill_h), 10.0, bg);
      canvas.draw_text_box(
        assets,
        RectF::new(px, pill_y, pw, pill_h),
        lbl,
        FontWeight::SemiBold,
        15.0,
        Rgba::WHITE,
        AlignH::Center,
        AlignV::Middle,
        false,
        1.0,
        0.0,
        false,
      );
    }

    if st.early_e2e_nav {
      // Exact Desire enum indices (cereal/log.capnp:386-394):
      // none=0, turnLeft=1, turnRight=2, laneChangeLeft=3, laneChangeRight=4, keepLeft=5, keepRight=6
      let ds = &st.model.desire_state;
      let nav_mod = st.nav.maneuver_modifier.to_lowercase();
      let nav_dir = if st.nav.alive && st.nav.valid && st.nav.maneuver_distance < 250.0 {
        if nav_mod.contains("left") {
          Some(("L", st.nav.maneuver_distance))
        } else if nav_mod.contains("right") {
          Some(("R", st.nav.maneuver_distance))
        } else {
          None
        }
      } else {
        None
      };
      let (lbl, bg): (String, Rgba) = if st.lat_active && ds.get(1).copied().unwrap_or(0.0) >= 0.1 {
        ("TURN L".into(), Rgba::new(25, 165, 70, 225))
      } else if st.lat_active && ds.get(2).copied().unwrap_or(0.0) >= 0.1 {
        ("TURN R".into(), Rgba::new(25, 165, 70, 225))
      } else if st.lat_active && ds.get(5).copied().unwrap_or(0.0) >= 0.1 {
        ("KEEP L".into(), Rgba::new(20, 150, 120, 225))
      } else if st.lat_active && ds.get(6).copied().unwrap_or(0.0) >= 0.1 {
        ("KEEP R".into(), Rgba::new(20, 150, 120, 225))
      } else if let Some((side, dist)) = nav_dir {
        let d_txt = format_nav_dist(dist, st.is_metric);
        let sig_match = (side == "L" && st.left_blinker) || (side == "R" && st.right_blinker);
        if sig_match {
          (format!("SIG {} {}", side, d_txt), Rgba::new(25, 165, 70, 225))
        } else if st.confirm_nav_turns {
          (format!("WAIT {} {}", side, d_txt), Rgba::new(210, 130, 20, 225))
        } else {
          (format!("NAV {} {}", side, d_txt), Rgba::new(20, 140, 165, 225))
        }
      } else if st.left_blinker {
        ("ARM L".into(), Rgba::new(20, 130, 155, 210))
      } else if st.right_blinker {
        ("ARM R".into(), Rgba::new(20, 130, 155, 210))
      } else {
        ("E2E".into(), Rgba::new(30, 85, 130, 200))
      };
      let (tw, _) = assets.measure_text(FontWeight::SemiBold, 15.0, &lbl, 0.0);
      let pw = tw + 14.0;
      let px = pill_right - pw;
      canvas.fill_rounded_rect(RectF::new(px, pill_y, pw, pill_h), 10.0, bg);
      canvas.draw_text_box(
        assets,
        RectF::new(px, pill_y, pw, pill_h),
        &lbl,
        FontWeight::SemiBold,
        15.0,
        Rgba::WHITE,
        AlignH::Center,
        AlignV::Middle,
        false,
        1.0,
        0.0,
        false,
      );
    }
    top_right_left
  }

  /// Medium-sized Red / Orange / Green upcoming-turn safe-speed indicator (road/curve physics only).
  /// Active regardless of openpilot longitudinal control so stock-ACC cars get turn-speed guidance too.
  fn render_turn_speed_indicator(
    &self,
    canvas: &mut Canvas,
    assets: &mut Assets,
    st: &UiState,
    rect: RectF,
    top_text_active: bool,
    right_badge_left: f32,
    hidden: bool,
  ) {
    if hidden {
      return;
    }
    let alpha = self.turn_indicator.alpha();
    if alpha < 0.02 || self.turn_indicator.display_speed_mps <= 0.5 {
      return;
    }
    let conv = if st.is_metric { MS_TO_KPH } else { MS_TO_MPH };
    let spd = (self.turn_indicator.display_speed_mps * conv).round().max(1.0) as i32;

    let (bg, border, fg) = match self.turn_indicator.zone {
      TurnSpeedZone::Red => (
        Rgba::new(210, 32, 32, (238.0 * alpha) as u8),
        Rgba::new(255, 220, 220, (245.0 * alpha) as u8),
        Rgba::WHITE.with_alpha(alpha),
      ),
      TurnSpeedZone::Orange => (
        Rgba::new(225, 118, 12, (238.0 * alpha) as u8),
        Rgba::new(255, 235, 190, (245.0 * alpha) as u8),
        Rgba::WHITE.with_alpha(alpha),
      ),
      TurnSpeedZone::Green => (
        Rgba::new(26, 165, 72, (238.0 * alpha) as u8),
        Rgba::new(215, 255, 225, (245.0 * alpha) as u8),
        Rgba::WHITE.with_alpha(alpha),
      ),
      TurnSpeedZone::Hidden => return,
    };

    let (w, h) = (88.0, 68.0);
    let min_x = rect.x + if top_text_active { 150.0 } else { 14.0 };
    let max_x = (right_badge_left - w - 10.0).max(min_x);
    let ideal_x = rect.x + (rect.w - w) * 0.5;
    let x = ideal_x.clamp(min_x, max_x);
    let y = rect.y + 12.0;

    canvas.fill_rounded_rect(RectF::new(x, y, w, h), 12.0, bg);
    canvas.stroke_rounded_rect(RectF::new(x, y, w, h), 12.0, 3.0, border);
    canvas.draw_text_box(
      assets,
      RectF::new(x, y + 5.0, w, 17.0),
      "TURN",
      FontWeight::SemiBold,
      15.0,
      fg,
      AlignH::Center,
      AlignV::Top,
      false,
      1.0,
      0.0,
      false,
    );
    canvas.draw_text_box(
      assets,
      RectF::new(x, y + 22.0, w, 42.0),
      &format!("{spd}"),
      FontWeight::Bold,
      38.0,
      fg,
      AlignH::Center,
      AlignV::Top,
      false,
      1.0,
      0.0,
      false,
    );
  }

  fn render_confidence_ball(&mut self, canvas: &mut Canvas, st: &UiState, rect: RectF, hidden: bool, dt: f32) {
    let low_conf = st.status != UiStatus::Disengaged && self.conf_filter.x <= 0.5;
    let alpha = self.conf_alpha.update(if !hidden && low_conf { 1.0 } else { 0.0 }, dt);
    if alpha < 0.02 {
      return;
    }
    let r = 16.0;
    let m = 10.0;
    let cx = rect.x + rect.w - m - r;
    let cy = rect.y + (1.0 - self.conf_filter.x) * (rect.h - 2.0 * (r + m)) + r + m;

    let (e_top, e_bot) = if self.conf_filter.x > 0.2 {
      (Rgba::new(255, 200, 0, 255), Rgba::ORANGE)
    } else {
      (Rgba::RED, Rgba::new(255, 0, 89, 255))
    };
    let top = self.status.color(Rgba::new(102, 102, 102, 255), e_top, Rgba::WHITE);
    let bot = self.status.color(Rgba::new(26, 26, 26, 255), e_bot, Rgba::new(82, 82, 82, 255));
    canvas.fill_circle_gradient_shadow(cx, cy, r, top, bot, alpha);
  }

  fn render_alert(
    &mut self,
    canvas: &mut Canvas,
    assets: &mut Assets,
    st: &UiState,
    cur: Option<&ActiveAlert>,
    rect: RectF,
    dt: f32,
  ) {
    self.alert_y.update(if cur.is_some() { rect.y } else { rect.y - 50.0 }, dt);
    self.alert_alpha.update(if cur.is_some() { 1.0 } else { 0.0 }, dt);

    let alert = if let Some(a) = cur {
      self.prev_alert = Some(a.clone());
      a.clone()
    } else if self.alert_alpha.x > 0.02 {
      match self.prev_alert.clone() {
        Some(a) => a,
        None => return,
      }
    } else {
      self.prev_alert = None;
      return;
    };

    let alpha = self.alert_alpha.x;
    let ev_name = alert.alert_type.split('/').next().unwrap_or("");
    let grad_h = match ev_name {
      "preLaneChangeLeft" | "preLaneChangeRight" | "laneChange" => rect.h * 0.583,
      "laneChangeBlocked" => rect.h * 0.833,
      _ => rect.h,
    };
    let base = match alert.status_enum() {
      AlertStatus::UserPrompt => Rgba::ORANGE,
      AlertStatus::Critical => Rgba::RED,
      AlertStatus::Normal => Rgba::BLACK,
    };
    let top_col = base.with_alpha(0.9 * alpha);
    let zero_col = base.with_alpha(0.0);
    let solid_h = (grad_h * 0.2).round();
    canvas.fill_rect(RectF::new(rect.x, rect.y, rect.w, solid_h), top_col);
    canvas.fill_gradient_v(RectF::new(rect.x, rect.y + solid_h, rect.w, grad_h - solid_h), top_col, zero_col);

    // Optional lane-change / blind-spot icon with side memory
    let (icon_rel, icon_left, flip) = match ev_name {
      "preLaneChangeLeft" => {
        self.last_icon_left = true;
        (Some(("icons_mici/onroad/turn_signal_left.png", 104u32, 96u32)), true, false)
      }
      "preLaneChangeRight" => {
        self.last_icon_left = false;
        (Some(("icons_mici/onroad/turn_signal_left.png", 104, 96)), false, true)
      }
      "laneChange" => {
        let left = if st.left_blinker {
          true
        } else if st.right_blinker {
          false
        } else {
          self.last_icon_left
        };
        self.last_icon_left = left;
        (Some(("icons_mici/onroad/turn_signal_left.png", 104, 96)), left, !left)
      }
      "laneChangeBlocked" => {
        let left = if st.left_blinker {
          true
        } else if st.right_blinker {
          false
        } else {
          self.last_icon_left
        };
        self.last_icon_left = left;
        (Some(("icons_mici/onroad/blind_spot_left.png", 134, 150)), left, !left)
      }
      _ => (None, false, false),
    };

    let mut tx = rect.x + 20.0;
    let mut tw = rect.w - 40.0;
    if let Some((rel, iw, ih)) = icon_rel {
      if st.now - self.blink_timer > 0.75 {
        self.blink_timer = st.now;
      }
      let blink = if ev_name.starts_with("preLaneChange") || ev_name == "laneChange" {
        let ph = ((st.now - self.blink_timer) / 0.75) as f32;
        0.3 + 0.7 * (-3.5 * ph).exp()
      } else {
        1.0
      };
      let ix = if icon_left { rect.x + 4.0 } else { rect.x + rect.w - iw as f32 - 4.0 };
      canvas.draw_icon_tinted_rot(
        assets,
        rel,
        ix + iw as f32 * 0.5,
        rect.y + ih as f32 * 0.5 + 4.0,
        iw,
        ih,
        flip,
        0.0,
        Rgba::WHITE.with_alpha(alpha * blink),
      );
      if icon_left {
        tx = rect.x + iw as f32 + 8.0;
        tw = (rect.w - iw as f32 - 28.0).max(80.0);
      } else {
        tw = (rect.w - iw as f32 - 28.0).max(80.0);
      }
    }

    let t1 = alert.text1.to_lowercase().replace("calibrating: ", "calibrating:\n");
    let base_fs1: f32 = if t1.len() <= 12 {
      80.0
    } else if t1.len() <= 18 {
      68.0
    } else {
      54.0
    };
    let fs1 = if icon_rel.is_some() { (base_fs1 - 10.0).max(46.0) } else { base_fs1 };
    let align = if icon_rel.is_some() && icon_left { AlignH::Right } else { AlignH::Left };
    let t1_lines = assets.wrap_lines(FontWeight::Display, fs1, &t1, tw, -0.02);
    let t1_h = (t1_lines.len() as f32 * fs1 * 0.92).min(145.0);
    canvas.draw_text_box(
      assets,
      RectF::new(tx, self.alert_y.x + 8.0, tw, t1_h + 12.0),
      &t1,
      FontWeight::Display,
      fs1,
      Rgba::WHITE.with_alpha(0.92 * alpha),
      align,
      AlignV::Top,
      true,
      0.9,
      -0.02,
      true,
    );
    if !alert.text2.is_empty() {
      let t2 = alert.text2.to_lowercase();
      let fs2 = if t2.len() > 24 { 30.0 } else { 36.0 };
      let t2_y = (self.alert_y.x + 14.0 + t1_h).min(rect.y + rect.h - 46.0);
      canvas.draw_text_box(
        assets,
        RectF::new(tx, t2_y, tw, (rect.y + rect.h - t2_y).max(36.0)),
        &t2,
        FontWeight::Roman,
        fs2,
        Rgba::WHITE.with_alpha(0.75 * alpha),
        align,
        AlignV::Top,
        true,
        0.95,
        0.01,
        false,
      );
    }
  }

  fn render_left_panel(
    &mut self,
    canvas: &mut Canvas,
    assets: &mut Assets,
    st: &UiState,
    alert: Option<&ActiveAlert>,
    rect: RectF,
    onroad: bool,
    hide_top_for_nav: bool,
    dt: f32,
  ) {
    let nav_vis = self.long_fade.update(if hide_top_for_nav { 0.0 } else { 1.0 }, dt);

    // 1. DMoji (top of side panel) — exact NATURAL_YAW = +0.075 & separate DM alert warning routing
    let dm_active = onroad && st.dm.valid && st.dm.active_vision;
    let dimmed = if !onroad {
      1.0
    } else if st.always_on_dm {
      0.0
    } else {
      self.status.weight(UiStatus::Disengaged)
    };
    let target_fade = if !dm_active { 0.35 } else { 1.0 - 0.65 * dimmed };
    let dm_alpha = self.dm_fade.update(target_fade, dt) * nav_vis;
    let dm_cx = rect.x + rect.w * 0.5;
    let dm_cy = rect.y + 36.0;
    let dm_warn = is_dm_warning_alert(alert, st);
    let w_val = self.dm_warn.update(if dm_warn { 1.0 } else { 0.0 }, dt);
    if dm_alpha > 0.02 {
      let person_col = Rgba::lerp(Rgba::WHITE, Rgba::ORANGE, w_val).with_alpha(0.9 * dm_alpha);
      canvas.draw_icon_tinted_rot(
        assets,
        "icons_mici/onroad/driver_monitoring/dm_person.png",
        dm_cx,
        dm_cy,
        52,
        52,
        false,
        0.0,
        person_col,
      );

      if dm_active && dimmed < 0.99 {
        let unfull = st.dm.awareness_pct < 95.0 || dm_warn;
        let green_amt = self.dm_color.update(if unfull { 0.0 } else { 1.0 }, dt);
        let cone_col = Rgba::lerp(Rgba::ORANGE, Rgba::GREEN, green_amt).with_alpha(dm_alpha * (1.0 - dimmed));
        let p_sm = self.dm_pitch_f.update(st.dm.pitch, dt);
        let y_sm = self.dm_yaw_f.update(st.dm.yaw, dt);
        let pitch = p_sm + 10.0f32.to_radians();
        let yaw = (y_sm - NATURAL_YAW) * if st.dm.is_rhd { 1.0 } else { -1.0 };
        let rot = (pitch * 2.0).atan2(yaw).to_degrees();
        let mut diff = (rot - self.dm_rot.x + 180.0).rem_euclid(360.0) - 180.0;
        if !diff.is_finite() {
          diff = 0.0;
        }
        let r_deg = self.dm_rot.update(self.dm_rot.x + diff, dt);
        canvas.draw_icon_tinted_rot(
          assets,
          "icons_mici/onroad/driver_monitoring/dm_cone.png",
          dm_cx,
          dm_cy,
          52,
          52,
          false,
          r_deg - 90.0,
          cone_col,
        );
      }
    }

    // 2. Longitudinal indicator (middle of side panel)
    if st.has_longitudinal_control() && nav_vis > 0.02 {
      let icons = [
        ("icons_mici/longitudinal/car.png", 40u32, 31u32, 96.0f32),
        ("icons_mici/longitudinal/distance_1.png", 33, 8, 123.0),
        ("icons_mici/longitudinal/distance_2.png", 40, 9, 138.0),
        ("icons_mici/longitudinal/distance_3.png", 48, 10, 155.0),
      ];
      let has_lead = if st.e2e_long_source {
        st.model.leads_v3.iter().any(|l| l.0 > 0.5)
      } else {
        st.radar_valid && (st.lead_one.present || st.lead_two.present)
      };
      let pers = if onroad { st.personality } else { st.personality_param };
      let dis = self.status.weight(UiStatus::Disengaged);
      let lit_max = 0.9 + (0.63 - 0.9) * dis;
      for (i, (rel, iw, ih, y)) in icons.iter().enumerate() {
        let on = if i == 0 { has_lead } else { i <= pers + 1 };
        let lit = self.long_lit[i].update(if on { 1.0 } else { 0.0 }, dt);
        let a = (0.35 + (lit_max - 0.35) * lit) * nav_vis;
        canvas.draw_icon(assets, rel, rect.x + (rect.w - *iw as f32) * 0.5, rect.y + y - *ih as f32 * 0.5, *iw, *ih, a);
      }
    }

    // 3. Steering wheel (bottom of side panel — uses dedicated wheel warning routing)
    let wheel_warn = is_wheel_warning_alert(alert, st);
    let key = (st.status, st.lat_active, wheel_warn);
    if key != self.wheel_state_key {
      self.wheel_state_key = key;
      self.wheel_changed_at = st.now;
    }
    let show_wheel = wheel_warn || (st.now - self.wheel_changed_at) < WHEEL_PERSISTENCE || (!onroad && st.now < 5.0);
    let fade = self.wheel_alpha.update(if show_wheel { 1.0 } else { 0.0 }, dt);
    if fade > 0.02 {
      let engaged = self.status.weight(UiStatus::Engaged);
      let crit = self.wheel_crit.update(if wheel_warn { 1.0 } else { 0.0 }, dt) * engaged;
      let scol = self.status.color(Rgba::WHITE, Rgba::GREEN, Rgba::WHITE);
      let wcol = Rgba::lerp(scol, Rgba::ORANGE, crit);
      let alpha = (1.0 - (1.0 - DIMMED_ICON_ALPHA) * self.status.weight(UiStatus::Disengaged)) * fade;
      let rot = -st.steering_angle_deg * self.wheel_angle.update(if onroad { 1.0 } else { 0.0 }, dt);
      canvas.draw_icon_tinted_rot(
        assets,
        "icons_mici/wheel.png",
        rect.x + rect.w * 0.5,
        rect.y + rect.h - 36.0,
        52,
        52,
        false,
        rot,
        wcol.with_alpha(alpha),
      );
    }
  }

  fn render_nav_panel(&self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, rect: RectF) {
    canvas.fill_rect(rect, Rgba::new(12, 14, 18, 255));
    let map_fresh =
      self.map_cam.last_frame_time.map(|t| t.elapsed() < std::time::Duration::from_secs(3)).unwrap_or(false)
        && self.map_cam.latest().is_some();

    if !st.nav.alive || !st.nav.valid {
      // Waiting for route + 3-line GPS/Route/Map readiness checklist (`mici/onroad/navigation.py`)
      canvas.draw_text_box(
        assets,
        RectF::new(rect.x + 14.0, rect.y + 18.0, rect.w - 28.0, 44.0),
        "Waiting for route",
        FontWeight::Bold,
        28.0,
        Rgba::WHITE,
        AlignH::Left,
        AlignV::Top,
        false,
        1.0,
        0.0,
        false,
      );
      let checks = [("GPS fix", st.gps_has_fix), ("Route", st.nav.alive && st.nav.valid), ("Map frames", map_fresh)];
      for (i, (label, ok)) in checks.iter().enumerate() {
        let y = rect.y + 74.0 + i as f32 * 36.0;
        let col = if *ok { Rgba::GREEN } else { Rgba::GREY };
        let txt = format!("{}  {}", if *ok { "✓" } else { "·" }, label);
        canvas.draw_text_line(assets, FontWeight::SemiBold, 24.0, rect.x + 16.0, y, &txt, col, 0.0, false);
      }
      return;
    }

    // Live mapsd grayscale map (1:1 ego-anchored crop, exact route highlight)
    if map_fresh {
      if let Some(frame) = self.map_cam.latest() {
        canvas.blit_map_gray(
          frame.y_plane(),
          frame.width,
          frame.height,
          frame.stride,
          RectF::new(rect.x + 8.0, rect.y + 82.0, rect.w - 16.0, rect.h - 122.0),
        );
      }
    }

    // Bold mint-green vector turn arrow + 34px distance
    draw_nav_turn_arrow(canvas, rect.x + 30.0, rect.y + 28.0, &st.nav.maneuver_type, &st.nav.maneuver_modifier);
    let dist_str = format_nav_dist(st.nav.maneuver_distance, st.is_metric);
    canvas.draw_text_line(
      assets,
      FontWeight::Bold,
      34.0,
      rect.x + 56.0,
      rect.y + 8.0,
      &dist_str,
      Rgba::WHITE,
      0.0,
      false,
    );
    let instr = if !st.nav.primary_text.is_empty() {
      st.nav.primary_text.as_str()
    } else if !st.nav.maneuver_modifier.is_empty() {
      st.nav.maneuver_modifier.as_str()
    } else {
      "navigating"
    };
    canvas.draw_text_box(
      assets,
      RectF::new(rect.x + 12.0, rect.y + 48.0, rect.w - 24.0, 30.0),
      instr,
      FontWeight::Medium,
      22.0,
      Rgba::GREY,
      AlignH::Left,
      AlignV::Top,
      false,
      1.0,
      0.0,
      false,
    );

    // Footer: "{max(1, min)} min / {format_distance(remaining)}"
    let mins = ((st.nav.time_remaining / 60.0).round() as i32).max(1);
    let rem_str = if st.nav.distance_remaining > 1.0 {
      format!("{} min / {}", mins, format_nav_dist(st.nav.distance_remaining, st.is_metric))
    } else {
      format!("{} min", mins)
    };
    canvas.draw_text_line(
      assets,
      FontWeight::Bold,
      28.0,
      rect.x + 12.0,
      rect.y + rect.h - 36.0,
      &rem_str,
      Rgba::WHITE.with_alpha(0.92),
      0.0,
      false,
    );
  }

  /// Full `CabinCameraDialog` (`mici/onroad/cabin_camera_dialog.py`):
  /// 72px left panel (DMoji + eye/phone visibility rings), 1.5x zoomed enhanced cabin feed,
  /// corner-bracket face tracking frame, and auto-hiding "driver detected" / "looking for driver" label.
  pub fn render_cabin_preview(&mut self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, y_off: f32, dt: f32) {
    self.cabin_cam.poll();
    canvas.fill_rect(RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK);

    let cam_r = RectF::new(SIDE_PANEL_WIDTH, y_off, LOGICAL_W as f32 - SIDE_PANEL_WIDTH, LOGICAL_H as f32);
    canvas.push_clip(cam_r);
    if let Some(frame) = self.cabin_cam.latest() {
      // 1.5x zoomed center crop with driver brightening LUT
      let cw = (frame.width as f32) / 1.5;
      let ch = (cw * (cam_r.h / cam_r.w)).min(frame.height as f32);
      let src_r = RectF::new((frame.width as f32 - cw) * 0.5, (frame.height as f32 - ch) * 0.5, cw, ch);
      canvas.blit_nv12_src(
        frame.y_plane(),
        frame.uv_plane(),
        frame.width,
        frame.height,
        frame.stride,
        src_r,
        cam_r,
        true,
        256,
        &self.cabin_lut,
      );

      // 120x120 corner-bracket face tracking box (`dm.face_pos` normalized [-1..1])
      if st.dm.face_detected {
        let std_max = st.dm.face_orientation_std.iter().copied().fold(0.0f32, f32::max);
        let box_alpha = (1.0 - (std_max - 0.15) * 3.0).clamp(0.25, 0.9);
        let fx = cam_r.x + cam_r.w * (0.5 - st.dm.face_pos[0] * 0.35);
        let fy = cam_r.y + cam_r.h * (0.5 + st.dm.face_pos[1] * 0.35);
        let half = 56.0;
        let bl = 22.0;
        let col = Rgba::GREEN.with_alpha(box_alpha);
        let (x0, y0, x1, y1) = (
          (fx - half).clamp(cam_r.x + 8.0, cam_r.x + cam_r.w - 120.0),
          (fy - half).clamp(cam_r.y + 8.0, cam_r.y + cam_r.h - 120.0),
          (fx + half).clamp(cam_r.x + 120.0, cam_r.x + cam_r.w - 8.0),
          (fy + half).clamp(cam_r.y + 120.0, cam_r.y + cam_r.h - 8.0),
        );
        // Four L-brackets
        canvas.fill_rounded_rect(RectF::new(x0, y0, bl, 4.0), 2.0, col);
        canvas.fill_rounded_rect(RectF::new(x0, y0, 4.0, bl), 2.0, col);
        canvas.fill_rounded_rect(RectF::new(x1 - bl, y0, bl, 4.0), 2.0, col);
        canvas.fill_rounded_rect(RectF::new(x1 - 4.0, y0, 4.0, bl), 2.0, col);
        canvas.fill_rounded_rect(RectF::new(x0, y1 - 4.0, bl, 4.0), 2.0, col);
        canvas.fill_rounded_rect(RectF::new(x0, y1 - bl, 4.0, bl), 2.0, col);
        canvas.fill_rounded_rect(RectF::new(x1 - bl, y1 - 4.0, bl, 4.0), 2.0, col);
        canvas.fill_rounded_rect(RectF::new(x1 - 4.0, y1 - bl, 4.0, bl), 2.0, col);
      }
    } else {
      canvas.fill_rect(cam_r, Rgba::new(16, 18, 22, 255));
      canvas.draw_text_box(
        assets,
        cam_r,
        "waiting for cabin camera...",
        FontWeight::Medium,
        28.0,
        Rgba::GREY,
        AlignH::Center,
        AlignV::Middle,
        false,
        1.0,
        0.0,
        false,
      );
    }

    // Auto-hiding status label ("driver detected" hides after 2.5s)
    if st.dm.face_detected != self.cabin_last_detected {
      self.cabin_last_detected = st.dm.face_detected;
      self.cabin_label_changed_at = st.now;
    }
    if !st.dm.face_detected || (st.now - self.cabin_label_changed_at) < 2.5 {
      let lbl = if st.dm.face_detected { "driver detected" } else { "looking for driver" };
      let col = if st.dm.face_detected { Rgba::GREEN } else { Rgba::WHITE.with_alpha(0.9) };
      canvas.draw_text_box(
        assets,
        RectF::new(cam_r.x + 12.0, cam_r.y + cam_r.h - 46.0, cam_r.w - 24.0, 36.0),
        lbl,
        FontWeight::SemiBold,
        26.0,
        col,
        AlignH::Center,
        AlignV::Middle,
        false,
        1.0,
        0.0,
        true,
      );
    }
    canvas.stroke_rounded_rect(
      RectF::new(cam_r.x - 10.0, cam_r.y - 10.0, cam_r.w + 20.0, cam_r.h + 20.0),
      32.0,
      20.0,
      Rgba::BLACK,
    );
    canvas.pop_clip();

    // Left 72px panel: DMoji + eye visibility/blink ring + phone probability ring
    let lp = RectF::new(0.0, y_off, SIDE_PANEL_WIDTH, LOGICAL_H as f32);
    self.render_left_panel(canvas, assets, st, None, lp, true, false, dt);
    let cx = SIDE_PANEL_WIDTH * 0.5;
    let eye_vis = ((st.dm.left_eye_prob + st.dm.right_eye_prob)
      * 0.5
      * (1.0 - (st.dm.left_blink_prob + st.dm.right_blink_prob) * 0.5))
      .clamp(0.0, 1.0);
    let eye_col = if st.dm.sunglasses_prob > 0.5 {
      Rgba::ORANGE
    } else if eye_vis > 0.4 {
      Rgba::GREEN
    } else {
      Rgba::GREY
    };
    canvas.fill_circle(cx, y_off + 124.0, 20.0, Rgba::new(255, 255, 255, 28));
    canvas.fill_circle(cx, y_off + 124.0, 6.0 + 12.0 * eye_vis, eye_col.with_alpha(0.85));
    let phone = st.dm.phone_prob.clamp(0.0, 1.0);
    canvas.fill_circle(cx, y_off + 186.0, 20.0, Rgba::new(255, 255, 255, 28));
    canvas.fill_circle(
      cx,
      y_off + 186.0,
      6.0 + 12.0 * phone,
      if phone > 0.4 { Rgba::ORANGE.with_alpha(0.9) } else { Rgba::GREY.with_alpha(0.5) },
    );
  }

  /// Live cabin camera Wi-Fi QR scanner overlay.
  /// When `want_sample` is true and a cabin frame is available, returns a downsampled grayscale
  /// `(width, height, luma)` buffer (alternating full-frame and center-crop) for background QR decoding.
  pub fn render_wifi_qr_scanner(
    &mut self,
    canvas: &mut Canvas,
    assets: &mut Assets,
    y_off: f32,
    status_text: &str,
    matched: bool,
    want_sample: bool,
    center_crop: bool,
  ) -> Option<(usize, usize, Vec<u8>)> {
    self.cabin_cam.poll();
    let full = RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32);
    canvas.fill_rect(full, Rgba::BLACK);

    let mut sample: Option<(usize, usize, Vec<u8>)> = None;

    if let Some(frame) = self.cabin_cam.latest() {
      // Slightly zoomed center crop (1.35x) so phone QR codes fill the viewfinder cleanly.
      let cw = (frame.width as f32) / 1.35;
      let ch = (cw * (full.h / full.w)).min(frame.height as f32);
      let src_r = RectF::new((frame.width as f32 - cw) * 0.5, (frame.height as f32 - ch) * 0.5, cw, ch);
      canvas.blit_nv12_src(
        frame.y_plane(),
        frame.uv_plane(),
        frame.width,
        frame.height,
        frame.stride,
        src_r,
        full,
        true,
        256,
        &self.cabin_lut,
      );

      if want_sample && frame.width >= 64 && frame.height >= 64 {
        let y_plane = frame.y_plane();
        let (x0, y0, rw, rh, step) = if center_crop {
          let rw = (frame.width * 2) / 3;
          let rh = (frame.height * 2) / 3;
          ((frame.width - rw) / 2, (frame.height - rh) / 2, rw, rh, 2usize)
        } else {
          (0usize, 0usize, frame.width, frame.height, 2usize)
        };
        let dw = rw / step;
        let dh = rh / step;
        if dw >= 32 && dh >= 32 && (y0 + (dh - 1) * step) * frame.stride + x0 + (dw - 1) * step < y_plane.len() {
          let mut luma = Vec::with_capacity(dw * dh);
          for dy in 0..dh {
            let row = (y0 + dy * step) * frame.stride + x0;
            for dx in 0..dw {
              luma.push(y_plane[row + dx * step]);
            }
          }
          sample = Some((dw, dh, luma));
        }
      }
    } else {
      canvas.fill_rect(full, Rgba::new(16, 18, 22, 255));
      canvas.draw_text_box(
        assets,
        full,
        "starting cabin camera...",
        FontWeight::Medium,
        28.0,
        Rgba::GREY,
        AlignH::Center,
        AlignV::Middle,
        false,
        1.0,
        0.0,
        false,
      );
    }

    // Centered square QR viewfinder (172x172) with dark scrim outside and crisp corner brackets
    let box_sz = 172.0;
    let bx = (LOGICAL_W as f32 - box_sz) * 0.5;
    let by = y_off + 16.0;
    let scrim = Rgba::new(0, 0, 0, 115);
    canvas.fill_rect(RectF::new(0.0, y_off, LOGICAL_W as f32, by - y_off), scrim);
    canvas.fill_rect(RectF::new(0.0, by + box_sz, LOGICAL_W as f32, (y_off + LOGICAL_H as f32) - (by + box_sz)), scrim);
    canvas.fill_rect(RectF::new(0.0, by, bx, box_sz), scrim);
    canvas.fill_rect(RectF::new(bx + box_sz, by, LOGICAL_W as f32 - (bx + box_sz), box_sz), scrim);

    let bracket_col = if matched { Rgba::GREEN } else { Rgba::WHITE.with_alpha(0.95) };
    let bl = 26.0;
    let bt = 4.0;
    let (x0, y0, x1, y1) = (bx, by, bx + box_sz, by + box_sz);
    canvas.fill_rounded_rect(RectF::new(x0, y0, bl, bt), 2.0, bracket_col);
    canvas.fill_rounded_rect(RectF::new(x0, y0, bt, bl), 2.0, bracket_col);
    canvas.fill_rounded_rect(RectF::new(x1 - bl, y0, bl, bt), 2.0, bracket_col);
    canvas.fill_rounded_rect(RectF::new(x1 - bt, y0, bt, bl), 2.0, bracket_col);
    canvas.fill_rounded_rect(RectF::new(x0, y1 - bt, bl, bt), 2.0, bracket_col);
    canvas.fill_rounded_rect(RectF::new(x0, y1 - bl, bt, bl), 2.0, bracket_col);
    canvas.fill_rounded_rect(RectF::new(x1 - bl, y1 - bt, bl, bt), 2.0, bracket_col);
    canvas.fill_rounded_rect(RectF::new(x1 - bt, y1 - bl, bt, bl), 2.0, bracket_col);

    // Bottom status pill
    let lbl = if status_text.is_empty() { "hold wi-fi qr in view" } else { status_text };
    let pill_bg = if matched { Rgba::new(26, 165, 72, 230) } else { Rgba::new(15, 15, 15, 200) };
    let (tw, _) = assets.measure_text(FontWeight::SemiBold, 22.0, lbl, 0.0);
    let pw = (tw + 28.0).clamp(180.0, LOGICAL_W as f32 - 32.0);
    let ph = 34.0;
    let px = (LOGICAL_W as f32 - pw) * 0.5;
    let py = y_off + LOGICAL_H as f32 - ph - 10.0;
    canvas.fill_rounded_rect(RectF::new(px, py, pw, ph), 12.0, pill_bg);
    canvas.draw_text_box(
      assets,
      RectF::new(px + 8.0, py, pw - 16.0, ph),
      lbl,
      FontWeight::SemiBold,
      22.0,
      Rgba::WHITE,
      AlignH::Center,
      AlignV::Middle,
      false,
      1.0,
      0.0,
      false,
    );

    sample
  }
}

#[cfg(test)]
mod tests {
  use super::*;

  fn route67_state() -> UiState {
    let mut st = UiState::new_headless(100.0);
    st.started = true;
    st.ignition = true;
    st.started_time = 10.0;
    st.started_frame = 1;
    st.frame = 50;
    st.mark_topic_rx("selfdriveState", 100.0, 50, true);
    st.mark_topic_rx("carState", 100.0, 50, true);
    st.status = UiStatus::Engaged;
    st.engaged = true;
    st.engageable = true;
    st.lat_active = true;
    st.cc_enabled = true;
    st.cruise_enabled = true;
    st.v_ego = 28.0; // ~62 mph
    st.v_cruise_cluster = 105.0; // kph
    st.rpy_calib = [0.0, 0.0866, -0.0053];
    st.wide_from_device_euler = [0.0, -0.0101, -0.0290];
    st.calib_height = 1.22;
    st.calibrated = true;
    st.calib_valid = true;
    st.cp.openpilot_long = true;
    st.cp.alternative_experience = 4; // MADS
    st.early_e2e_nav = true;
    st.dm.valid = true;
    st.dm.active_vision = true;
    st.dm.awareness_pct = 100.0;
    st.dm.face_detected = true;

    // Straight highway model: path at z=0, lane lines at z=calib_height (road surface)
    let xs = [0.0f32, 4.0, 8.0, 15.0, 25.0, 40.0, 65.0, 90.0];
    st.model.path_x = xs.to_vec();
    st.model.path_y = vec![0.0; xs.len()];
    st.model.path_z = vec![0.0; xs.len()];
    st.model.vel_x = vec![28.0; xs.len()];
    st.model.accel_x = vec![0.0; xs.len()];
    st.model.lane_lines[1] = xs.iter().map(|&x| (x, -1.8, st.calib_height)).collect();
    st.model.lane_lines[2] = xs.iter().map(|&x| (x, 1.8, st.calib_height)).collect();
    st.model.lane_line_probs = [0.0, 0.95, 0.95, 0.0];
    st.model.road_edges[0] = xs.iter().map(|&x| (x, -3.6, st.calib_height)).collect();
    st.model.road_edges[1] = xs.iter().map(|&x| (x, 3.6, st.calib_height)).collect();
    st.model.road_edge_stds = [0.2, 0.2];
    st.model.disengage_brake_max = 0.05;
    st.model.disengage_steer_max = 0.05;
    st
  }

  fn count_matching_pixels<F: Fn(u8, u8, u8) -> bool>(
    canvas: &Canvas,
    x0: usize,
    y0: usize,
    x1: usize,
    y1: usize,
    pred: F,
  ) -> usize {
    let data = canvas.data();
    let mut count = 0usize;
    for y in y0..y1.min(LOGICAL_H) {
      for x in x0..x1.min(LOGICAL_W) {
        let idx = (y * LOGICAL_W + x) * 4;
        if pred(data[idx], data[idx + 1], data[idx + 2]) {
          count += 1;
        }
      }
    }
    count
  }

  #[test]
  fn rot_from_euler_orthogonal_and_convention() {
    let r = rot_from_euler([0.12, -0.0866, 0.045]);
    // R^T * R == I
    for i in 0..3 {
      for j in 0..3 {
        let dot = r.0[0][i] * r.0[0][j] + r.0[1][i] * r.0[1][j] + r.0[2][i] * r.0[2][j];
        let expected = if i == j { 1.0 } else { 0.0 };
        assert!((dot - expected).abs() < 1e-5, "R^T*R[{i},{j}] = {dot}");
      }
    }
    // Positive pitch tilts +X forward vector downward (+Z in device frame) => rot_y(+p) * [1,0,0] = [cos p, 0, -sin p]
    let ry = rot_from_euler([0.0, 0.1, 0.0]);
    let v = ry.mul_vec([1.0, 0.0, 0.0]);
    assert!((v[0] - 0.1f32.cos()).abs() < 1e-6);
    assert!(v[1].abs() < 1e-6);
    assert!((v[2] + 0.1f32.sin()).abs() < 1e-6);
  }

  #[test]
  fn camera_intrinsics_matches_device_cameras() {
    assert_eq!(camera_intrinsics(1344, 760, true), (425.25, 672.0, 380.0));
    assert_eq!(camera_intrinsics(1344, 760, false), (1141.5, 672.0, 380.0));
    assert_eq!(camera_intrinsics(1928, 1208, true), (567.0, 964.0, 604.0));
    assert_eq!(camera_intrinsics(1928, 1208, false), (2648.0, 964.0, 604.0));
  }

  #[test]
  fn calc_camera_and_model_transform_vanishing_point_and_zoom() {
    let st = route67_state();
    let content = RectF::new(SIDE_PANEL_WIDTH, 0.0, LOGICAL_W as f32 - SIDE_PANEL_WIDTH, LOGICAL_H as f32);

    // 1. Both narrow and wide must center the vanishing point at (w/2, h/2 - CAM_Y_OFFSET)
    for wide in [false, true] {
      let (src_rect, model_m) = calc_camera_and_model_transform(content, 1344, 760, &st, wide);
      let (vx, vy) = project_pt(&model_m, 1000.0, 0.0, 0.0, 0.0, 0.0).expect("vp visible");
      assert!((vx - content.w * 0.5).abs() < 0.5, "wide={wide}: vp x={vx} expected {}", content.w * 0.5);
      assert!(
        (vy - (content.h * 0.5 - CAM_Y_OFFSET)).abs() < 0.5,
        "wide={wide}: vp y={vy} expected {} (CAM_Y_OFFSET sign check)",
        content.h * 0.5 - CAM_Y_OFFSET
      );
      if wide {
        // Wide camera MUST use 1.05x camera-pixel center crop (~442px wide), NOT full-frame 1344px fisheye!
        assert!(
          (src_rect.w - content.w / 1.05).abs() < 1.0,
          "wide src_rect.w={} expected ~{}",
          src_rect.w,
          content.w / 1.05
        );
      }
    }

    // 2. Narrow speed-dependent zoom: 0.8x at <= 10 m/s -> 1.0x at >= 30 m/s
    let mut slow = route67_state();
    slow.v_ego = 5.0;
    let (src_slow, _) = calc_camera_and_model_transform(content, 1344, 760, &slow, false);
    let mut fast = route67_state();
    fast.v_ego = 32.0;
    let (src_fast, _) = calc_camera_and_model_transform(content, 1344, 760, &fast, false);
    assert!((src_slow.w - content.w / 0.8).abs() < 1.0);
    assert!((src_fast.w - content.w / 1.0).abs() < 1.0);
    assert!(src_slow.w > src_fast.w, "narrow camera must zoom in as speed increases");
  }

  #[test]
  fn road_surface_z_alignment_path_vs_lane_lines() {
    // Regression test for double-z_off bug:
    // modelV2.position is at device height (z ~= 0, needs +calib_height),
    // while modelV2.laneLines / roadEdges are already at road surface (z ~= calib_height, z_off = 0.0).
    let st = route67_state();
    let content = RectF::new(SIDE_PANEL_WIDTH, 0.0, LOGICAL_W as f32 - SIDE_PANEL_WIDTH, LOGICAL_H as f32);

    for wide in [false, true] {
      let (_, m) = calc_camera_and_model_transform(content, 1344, 760, &st, wide);
      let mut prev_y = f32::MAX;
      for &x in &[6.0f32, 12.0, 25.0, 50.0, 80.0] {
        let p_path = project_pt(&m, x, 0.0, 0.0 + st.calib_height, content.x, content.y).unwrap();
        let p_left = project_pt(&m, x, -1.8, st.calib_height + 0.0, content.x, content.y).unwrap();
        let p_right = project_pt(&m, x, 1.8, st.calib_height + 0.0, content.x, content.y).unwrap();
        let p_left_as_path = project_pt(&m, x, -1.8, 0.0 + st.calib_height, content.x, content.y).unwrap();

        // Exact identity: lane line at road surface (z=calib_height, z_off=0) == path at (z=0, z_off=calib_height)
        assert!((p_left.0 - p_left_as_path.0).abs() < 1e-4 && (p_left.1 - p_left_as_path.1).abs() < 1e-4);
        // Symmetric midpoint matches centerline even under non-zero camera yaw
        let mid_y = 0.5 * (p_left.1 + p_right.1);
        assert!(
          (p_path.1 - mid_y).abs() < 0.5,
          "wide={wide} x={x}: path y={} must match lane midpoint y={} (left={}, right={})",
          p_path.1,
          mid_y,
          p_left.1,
          p_right.1
        );
        // Guard against double-z_off regression (would shift road surface downward by > 10px at x<=25m)
        if x <= 25.0 {
          let p_double_z = project_pt(&m, x, -1.8, st.calib_height + st.calib_height, content.x, content.y).unwrap();
          assert!((p_double_z.1 - p_left.1).abs() > 10.0);
        }
        assert!(
          p_left.0 < p_path.0 && p_path.0 < p_right.0,
          "wide={wide} x={x}: expected left({}) < path({}) < right({})",
          p_left.0,
          p_path.0,
          p_right.0
        );
        assert!(p_path.1 < prev_y, "wide={wide} x={x}: farther points must project higher on screen");
        prev_y = p_path.1;
      }
    }
  }

  #[test]
  fn build_strip_polygon_hill_crest_guard_and_winding() {
    let st = route67_state();
    let content = RectF::new(SIDE_PANEL_WIDTH, 0.0, LOGICAL_W as f32 - SIDE_PANEL_WIDTH, LOGICAL_H as f32);
    let (_, m) = calc_camera_and_model_transform(content, 1344, 760, &st, false);

    // Flat road: all 4 points kept -> 8 polygon vertices
    let flat = [(5.0, 0.0, 0.0), (15.0, 0.0, 0.0), (30.0, 0.0, 0.0), (60.0, 0.0, 0.0)];
    let poly_flat = build_strip_polygon(&m, &flat, 0.9, st.calib_height, content.x, content.y, 100.0);
    assert_eq!(poly_flat.len(), 8);

    // Steep drop past a hill crest (z increases sharply downward in device frame -> projects lower on screen)
    let hill = [(5.0, 0.0, 0.0), (15.0, 0.0, -1.0), (30.0, 0.0, -1.5), (60.0, 0.0, 8.0)];
    let poly_hill = build_strip_polygon(&m, &hill, 0.9, st.calib_height, content.x, content.y, 100.0);
    assert_eq!(poly_hill.len(), 6, "hill crest guard must drop inverted far point (got {})", poly_hill.len());
  }

  #[test]
  fn resolve_onroad_alert_watchdogs_and_priority() {
    let mut st = UiState::new_headless(15.0);
    assert!(resolve_onroad_alert(&st).is_none());

    // Started < 10s without selfdriveState -> silent grace period
    st.started = true;
    st.started_time = 10.0;
    st.started_frame = 1;
    assert!(resolve_onroad_alert(&st).is_none());

    // Started > 10s without selfdriveState -> startupPending
    st.now = 21.0;
    let a = resolve_onroad_alert(&st).expect("startupPending");
    assert_eq!(a.alert_type, "startupPending");

    // Fresh selfdriveState received -> normal (no watchdog alert)
    st.mark_topic_rx("selfdriveState", 21.0, 2, true);
    assert!(resolve_onroad_alert(&st).is_none());

    // Stale > 5s while disengaged -> criticalReboot
    st.now = 27.0;
    st.engaged = false;
    let a = resolve_onroad_alert(&st).expect("criticalReboot");
    assert_eq!(a.alert_type, "criticalReboot");
    assert_eq!(a.status_enum(), AlertStatus::Critical);

    // Stale > 5s while engaged -> criticalTimeout (take control immediately)
    st.engaged = true;
    let a = resolve_onroad_alert(&st).expect("criticalTimeout");
    assert_eq!(a.alert_type, "criticalTimeout");
    assert_eq!(a.hud_visual, 2);
  }

  #[test]
  fn dm_and_wheel_alert_routing() {
    let st = route67_state();
    let dm_alert = ActiveAlert {
      text1: "Pay Attention".into(),
      text2: "".into(),
      alert_type: "driverDistracted2/userPrompt".into(),
      status: 1,
      size: 2,
      hud_visual: 0,
    };
    assert!(is_dm_warning_alert(Some(&dm_alert), &st));
    assert!(!is_wheel_warning_alert(Some(&dm_alert), &st));

    let steer_alert = ActiveAlert {
      text1: "Take Control".into(),
      text2: "".into(),
      alert_type: "steerTempUnavailable/userPrompt".into(),
      status: 1,
      size: 2,
      hud_visual: 2,
    };
    assert!(!is_dm_warning_alert(Some(&steer_alert), &st));
    assert!(is_wheel_warning_alert(Some(&steer_alert), &st));
  }

  #[test]
  fn headless_onroad_render_hud_and_non_overlapping_elements() {
    let mut st = route67_state();
    st.mapd.alive = true;
    st.mapd.tile_loaded = true;
    st.mapd.speed_limit = 29.06; // 65 mph
    st.mapd.next_speed_limit = 20.12;
    st.mapd.next_speed_limit_dist = 100.0;
    st.mapd.curve_speed = 18.0;
    st.mapd.road_name = "I-280 N".into();
    st.vasm_left = true;
    st.vasm_right = true;
    st.cam_speed_limit_mps = 24.59; // 55 mph
    st.stop_sign_detected = true;

    let mut assets = Assets::new(Assets::resolve_assets_dir());
    let mut canvas = Canvas::new();
    let mut renderer = OnroadRenderer::new();
    let full = RectF::new(0.0, 0.0, LOGICAL_W as f32, LOGICAL_H as f32);

    // Settle filters across 60 ticks
    for _ in 0..60 {
      renderer.update(&st, 1.0 / 60.0);
    }
    renderer.render_with_nv12(&mut canvas, &mut assets, &st, full, 1.0 / 60.0, None);

    // 1. Road viewport has green driving path / lane line pixels
    let green_road = count_matching_pixels(&canvas, 150, 120, 420, 225, |r, g, b| g > 140 && g > r + 40 && g > b + 20);
    assert!(green_road > 300, "expected green path/lane pixels in road viewport, got {green_road}");

    // 2. V-ASM orange bars present on BOTH left (x 74..86) and right (x 522..536) edges
    let vasm_l = count_matching_pixels(&canvas, 74, 70, 86, 175, |r, g, b| r > 200 && g > 90 && g < 180 && b < 60);
    let vasm_r = count_matching_pixels(&canvas, 522, 70, 536, 175, |r, g, b| r > 200 && g > 90 && g < 180 && b < 60);
    assert!(vasm_l > 200, "expected left V-ASM orange bar, got {vasm_l}");
    assert!(vasm_r > 200, "expected right V-ASM orange bar, got {vasm_r}");

    // 3. Red STOP badge in bottom-left of road viewport (right of CAM badge: x 154..226, y 182..228)
    let stop_red = count_matching_pixels(&canvas, 152, 182, 230, 228, |r, g, b| r > 170 && g < 60 && b < 60);
    assert!(stop_red > 300, "expected red STOP badge pixels, got {stop_red}");

    // 4. White LIMIT sign in top-right (left of confidence ball rail: x 418..490, y 10..96)
    let limit_white = count_matching_pixels(&canvas, 418, 10, 490, 96, |r, g, b| r > 200 && g > 200 && b > 200);
    assert!(limit_white > 1000, "expected white LIMIT sign pixels, got {limit_white}");

    // 4b. MADS + E2E pills sit in compact row above road name (y 144..168), cleanly below CRV (y<=128)
    //     and cleanly above the curved torque bar (y>=204).
    let mads_green = count_matching_pixels(&canvas, 380, 144, 490, 169, |r, g, b| g > 130 && g > r + 60 && b < 110);
    assert!(mads_green > 150, "expected MADS green pill in y 144..168, got {mads_green}");
    let e2e_blue = count_matching_pixels(&canvas, 300, 144, 480, 169, |r, _g, b| b > 90 && b > r + 35);
    assert!(e2e_blue > 120, "expected E2E blue pill left of MADS in y 144..168, got {e2e_blue}");

    // 5. Critical alert draws red alert gradient across top of road viewport
    let mut alert_st = route67_state();
    alert_st.alert = Some(ActiveAlert {
      text1: "TAKE CONTROL IMMEDIATELY".into(),
      text2: "System Unresponsive".into(),
      alert_type: "criticalTimeout".into(),
      status: 2,
      size: 3,
      hud_visual: 2,
    });
    for _ in 0..30 {
      renderer.update(&alert_st, 1.0 / 60.0);
      renderer.render_with_nv12(&mut canvas, &mut assets, &alert_st, full, 1.0 / 60.0, None);
    }
    let alert_red = count_matching_pixels(&canvas, 100, 2, 480, 50, |r, g, b| r > 160 && g < 50 && b < 50);
    assert!(alert_red > 2000, "expected red critical alert banner at top, got {alert_red}");
  }

  #[test]
  fn turn_speed_indicator_state_machine_and_rendering() {
    // Stock-ACC car (openpilot_longitudinal_control = false) must still get turn speed warnings!
    let mut st = route67_state();
    st.cp.openpilot_long = false;
    st.mapd.tile_loaded = false;
    st.v_ego = 26.0; // ~58.2 mph

    let mut ind = TurnSpeedIndicator::new();

    // 1. Gentle curve (a_pred = 26^2 * 0.0040 = 2.704 m/s^2 <= 3.15) -> stays Hidden
    st.model.vision_max_curvature = 0.0040;
    ind.update(&st, 0.05);
    assert_eq!(ind.zone, TurnSpeedZone::Hidden);
    assert_eq!(ind.alpha(), 0.0);

    // 2. Orange band (a_pred = 26^2 * 0.00475 = 3.211 m/s^2 in (3.15, 3.30]) -> arms Orange
    st.model.vision_max_curvature = 0.00475;
    ind.update(&st, 0.05);
    assert_eq!(ind.zone, TurnSpeedZone::Orange);
    assert!((ind.alpha() - 1.0).abs() < 1e-6);

    // 3. Red band (a_pred = 26^2 * 0.0052 = 3.515 m/s^2 > 3.30) -> escalates to Red
    st.model.vision_max_curvature = 0.0052;
    ind.update(&st, 0.05);
    assert_eq!(ind.zone, TurnSpeedZone::Red);

    // 4. Hysteresis: slowing slightly to a_pred = 3.08 m/s^2 (between 3.00 and 3.15) stays Orange
    st.v_ego = (3.08f32 / 0.0052).sqrt();
    ind.update(&st, 0.05);
    assert_eq!(ind.zone, TurnSpeedZone::Orange);

    // 5. Slowing to safe target (a_pred = 2.90 m/s^2 <= 3.00) -> turns Green, holds 4.0s then fades
    st.v_ego = (2.90f32 / 0.0052).sqrt();
    ind.update(&st, 0.05);
    assert_eq!(ind.zone, TurnSpeedZone::Green);
    assert!((ind.alpha() - 1.0).abs() < 1e-6);

    // Hold for 3.9s -> still full opacity Green
    for _ in 0..39 {
      ind.update(&st, 0.1);
    }
    assert_eq!(ind.zone, TurnSpeedZone::Green);
    assert!((ind.alpha() - 1.0).abs() < 1e-6);

    // At 4.3s -> mid-fade (alpha ~ 0.5)
    for _ in 0..4 {
      ind.update(&st, 0.1);
    }
    assert_eq!(ind.zone, TurnSpeedZone::Green);
    assert!(ind.alpha() > 0.3 && ind.alpha() < 0.7, "expected mid-fade alpha, got {}", ind.alpha());

    // At 4.7s -> Hidden
    for _ in 0..4 {
      ind.update(&st, 0.1);
    }
    assert_eq!(ind.zone, TurnSpeedZone::Hidden);
    assert_eq!(ind.alpha(), 0.0);

    // 6. Mapd curvature fusion (standard personality: mapd_lat_a = 2.2) without vision curvature
    st.model.vision_max_curvature = 0.0;
    st.mapd.tile_loaded = true;
    st.mapd.curve_speed = 18.0; // k = 2.2 / 324 = 0.00679 -> at 26 m/s, a_pred = 4.59 > 3.30 -> Red
    st.v_ego = 26.0;
    st.personality = 1;
    ind.update(&st, 0.05);
    assert_eq!(ind.zone, TurnSpeedZone::Red);
    let expected_v = (3.0f32 / (2.2 / (18.0 * 18.0))).sqrt();
    assert!((ind.display_speed_mps - expected_v).abs() < 0.1);

    // 7. Headless render test: verify Red TURN card renders cleanly in top-center on stock-ACC car
    let mut assets = Assets::new(Assets::resolve_assets_dir());
    let mut canvas = Canvas::new();
    let mut renderer = OnroadRenderer::new();
    let full = RectF::new(0.0, 0.0, LOGICAL_W as f32, LOGICAL_H as f32);
    renderer.update(&st, 1.0 / 60.0);
    renderer.render_with_nv12(&mut canvas, &mut assets, &st, full, 1.0 / 60.0, None);
    let turn_red = count_matching_pixels(&canvas, 240, 12, 360, 82, |r, g, b| r > 175 && g < 60 && b < 60);
    assert!(turn_red > 1500, "expected red TURN card in top-center, got {turn_red}");
  }

  #[test]
  fn cached_viewport_corners_pixel_identical_to_stroke_rounded_rect() {
    for content in [
      RectF::new(SIDE_PANEL_WIDTH, 0.0, LOGICAL_W as f32 - SIDE_PANEL_WIDTH, LOGICAL_H as f32),
      RectF::new(0.0, 0.0, LOGICAL_W as f32 - NAV_PANEL_WIDTH, LOGICAL_H as f32),
    ] {
      let mut ref_c = Canvas::new();
      let mut opt_c = Canvas::new();
      ref_c.clear(Rgba::new(80, 140, 210, 255));
      opt_c.clear(Rgba::new(80, 140, 210, 255));

      ref_c.push_clip(content);
      ref_c.stroke_rounded_rect(
        RectF::new(content.x - 10.0, content.y - 10.0, content.w + 20.0, content.h + 20.0),
        32.0,
        20.0,
        Rgba::BLACK,
      );
      ref_c.pop_clip();

      let corners = ViewportCornerCache::build(content.x as i32, content.y as i32, content.w as u32, content.h as u32)
        .expect("build corners");
      opt_c.push_clip(content);
      corners.draw(&mut opt_c);
      opt_c.pop_clip();

      let mut mismatches = 0usize;
      let mut max_diff = 0u8;
      let mut first_bad = None;
      for y in 0..LOGICAL_H {
        for x in 0..LOGICAL_W {
          let i = (y * LOGICAL_W + x) * 4;
          let a = &opt_c.data()[i..i + 4];
          let b = &ref_c.data()[i..i + 4];
          if a != b {
            mismatches += 1;
            let d = (0..4).map(|k| a[k].abs_diff(b[k])).max().unwrap_or(0);
            if d > max_diff {
              max_diff = d;
            }
            if first_bad.is_none() {
              first_bad = Some((x, y, [a[0], a[1], a[2], a[3]], [b[0], b[1], b[2], b[3]]));
            }
          }
        }
      }
      assert!(
        max_diff <= 1,
        "cached viewport corners diverged for {}x{}: {mismatches} pixels, max_diff={max_diff}, first={first_bad:?}",
        content.w,
        content.h
      );
    }
  }

  #[test]
  fn camera_bg_cache_copy_and_blit_roundtrip_bit_exact() {
    let mut src_c = Canvas::new();
    let mut dst_c = Canvas::new();
    let content = RectF::new(SIDE_PANEL_WIDTH, 0.0, LOGICAL_W as f32 - SIDE_PANEL_WIDTH, LOGICAL_H as f32);
    src_c.clear(Rgba::BLACK);
    dst_c.clear(Rgba::BLACK);

    let y = vec![160u8; 640 * 360];
    let uv = vec![110u8; 640 * 180];
    let lut = build_road_y_lut();
    let src_rect = RectF::new(10.0, 20.0, 464.0, 240.0);
    src_c.push_clip(content);
    src_c.blit_nv12_src(&y, &uv, 640, 360, 640, src_rect, content, false, 51, &lut);
    src_c.pop_clip();

    let mut buf = Vec::new();
    let dx0 = content.x as usize;
    let dy0 = content.y as usize;
    let bw = content.w as usize;
    let bh = content.h as usize;
    src_c.copy_rect_to_buf(dx0, dy0, bw, bh, &mut buf);
    dst_c.blit_buf_to_rect(dx0, dy0, bw, bh, &buf);
    assert_eq!(dst_c.data(), src_c.data());
  }

  #[test]
  #[ignore]
  fn bench_onroad_hot_paths() {
    use crate::canvas::test_helpers::{blit_nv12_reference, draw_icon_old_bilinear_masked, rebuild_clip_mask_uncached};
    use crate::display::{blit_portrait_transpose, blit_portrait_transpose_scalar};
    use std::hint::black_box;
    use std::time::Instant;

    let mut st = route67_state();
    st.mapd.alive = true;
    st.mapd.tile_loaded = true;
    st.mapd.speed_limit = 29.06;
    st.mapd.next_speed_limit = 20.12;
    st.mapd.next_speed_limit_dist = 100.0;
    st.mapd.curve_speed = 18.0;
    st.mapd.road_name = "I-280 N".into();
    st.vasm_left = true;
    st.vasm_right = true;
    st.cam_speed_limit_mps = 24.59;
    st.stop_sign_detected = true;

    let fw = 1344usize;
    let fh = 760usize;
    let stride = 1344usize;
    let mut raw_data = vec![0u8; stride * fh * 3 / 2];
    for (i, b) in raw_data.iter_mut().enumerate() {
      *b = if i < stride * fh { ((i * 17) & 0xFF) as u8 } else { ((i * 29 + 64) & 0xFF) as u8 };
    }
    let raw = RawNv12Frame { width: fw, height: fh, stride, uv_offset: stride * fh, data: raw_data };

    let content = RectF::new(SIDE_PANEL_WIDTH, 0.0, LOGICAL_W as f32 - SIDE_PANEL_WIDTH, LOGICAL_H as f32);
    let (src_rect, _) = calc_camera_and_model_transform(content, fw, fh, &st, false);
    let lut = build_road_y_lut();
    let mut canvas = Canvas::new();
    let mut assets = Assets::new(Assets::resolve_assets_dir());
    let mut renderer = OnroadRenderer::new();
    let full = RectF::new(0.0, 0.0, LOGICAL_W as f32, LOGICAL_H as f32);

    // Warm caches & filters
    for _ in 0..60 {
      renderer.update(&st, 1.0 / 60.0);
    }
    renderer.render_with_nv12(&mut canvas, &mut assets, &st, full, 1.0 / 60.0, Some((&raw, false)));

    let bench = |name: &str, iters: usize, f: &mut dyn FnMut()| -> f64 {
      for _ in 0..10 {
        f();
      }
      let t0 = Instant::now();
      for _ in 0..iters {
        f();
      }
      let ms = t0.elapsed().as_secs_f64() * 1000.0 / iters as f64;
      println!("{name:<44} {ms:7.3} ms/iter");
      ms
    };

    println!("\n=== nixpilot-ui micro-benchmark ({}) ===", std::env::consts::ARCH);
    canvas.push_clip(content);
    let nv12_old = bench("1a. blit_nv12_src OLD (scalar float)", 200, &mut || {
      blit_nv12_reference(
        &mut canvas,
        raw.y_plane(),
        raw.uv_plane(),
        fw,
        fh,
        stride,
        src_rect,
        content,
        false,
        51,
        &lut,
      );
      black_box(canvas.data()[0]);
    });
    let nv12_new = bench("1b. blit_nv12_src NEW (x_map+LUT+NEON)", 200, &mut || {
      canvas.blit_nv12_src(raw.y_plane(), raw.uv_plane(), fw, fh, stride, src_rect, content, false, 51, &lut);
      black_box(canvas.data()[0]);
    });
    let mut bg_buf = Vec::new();
    let (dx0, dy0, bw, bh) = (content.x as usize, content.y as usize, content.w as usize, content.h as usize);
    canvas.copy_rect_to_buf(dx0, dy0, bw, bh, &mut bg_buf);
    let nv12_copy_save = bench("1c. copy_rect_to_buf (on 20Hz miss)", 500, &mut || {
      canvas.copy_rect_to_buf(dx0, dy0, bw, bh, &mut bg_buf);
      black_box(bg_buf[0]);
    });
    let nv12_hit = bench("1d. blit_buf_to_rect (on 60Hz cache hit)", 500, &mut || {
      canvas.blit_buf_to_rect(dx0, dy0, bw, bh, &bg_buf);
      black_box(canvas.data()[0]);
    });
    let nv12_amort = (nv12_new + nv12_copy_save + 2.0 * nv12_hit) / 3.0;
    println!(
      "    -> NV12 speedup: {:.2}x (miss), {:.2}x (60Hz 20fps-cam amortized: {:.3} -> {:.3} ms)",
      nv12_old / nv12_new,
      nv12_old / nv12_amort,
      nv12_old,
      nv12_amort
    );

    let mut fb = vec![0u8; 240 * 536 * 4];
    let tr_old = bench("2a. portrait_transpose OLD (16x16 scalar)", 400, &mut || {
      // SAFETY: the buffers have the size of the panel, and the source has the logical size.
      unsafe {
        blit_portrait_transpose_scalar(
          canvas.data().as_ptr() as *const u32,
          fb.as_mut_ptr(),
          240 * 4,
          0,
          0,
          LOGICAL_W,
          LOGICAL_H,
          true,
          false,
        );
      }
      black_box(fb[0]);
    });
    let tr_new = bench("2b. portrait_transpose NEW (4x4 NEON)", 400, &mut || {
      // SAFETY: the buffers have the size of the panel, and the source has the logical size.
      unsafe {
        blit_portrait_transpose(canvas.data(), fb.as_mut_ptr(), 240 * 4, 240, 536, true, false);
      }
      black_box(fb[0]);
    });
    println!("    -> Transpose speedup: {:.2}x", tr_old / tr_new);

    let border_old = bench("3a. viewport border OLD (stroke_rounded)", 200, &mut || {
      canvas.stroke_rounded_rect(
        RectF::new(content.x - 10.0, content.y - 10.0, content.w + 20.0, content.h + 20.0),
        32.0,
        20.0,
        Rgba::BLACK,
      );
      black_box(canvas.data()[0]);
    });
    let corners =
      ViewportCornerCache::build(content.x as i32, content.y as i32, content.w as u32, content.h as u32).unwrap();
    let border_new = bench("3b. viewport border NEW (4x26x26 cache)", 2000, &mut || {
      corners.draw(&mut canvas);
      black_box(canvas.data()[0]);
    });
    println!("    -> Viewport border speedup: {:.1}x", border_old / border_new);

    let fade_old = bench("4a. onroad_fade OLD (Bilinear+Mask+alloc)", 300, &mut || {
      draw_icon_old_bilinear_masked(
        &mut canvas,
        &mut assets,
        "icons_mici/onroad/onroad_fade.png",
        content.x,
        content.y,
        content.w as u32,
        content.h as u32,
        1.0,
      );
      black_box(canvas.data()[0]);
    });
    let fade_new = bench("4b. onroad_fade NEW (Nearest+NoMask)", 300, &mut || {
      canvas.draw_icon(
        &mut assets,
        "icons_mici/onroad/onroad_fade.png",
        content.x,
        content.y,
        content.w as u32,
        content.h as u32,
        1.0,
      );
      black_box(canvas.data()[0]);
    });
    println!("    -> onroad_fade speedup: {:.2}x", fade_old / fade_new);

    canvas.pop_clip();
    let clip_old = bench("5a. push_clip OLD (clear+PathBuilder)", 500, &mut || {
      rebuild_clip_mask_uncached(&mut canvas, content);
      black_box(canvas.data()[0]);
    });
    let clip_new = bench("5b. push_clip NEW (cached O(1))", 10000, &mut || {
      canvas.push_clip(content);
      canvas.pop_clip();
    });
    println!("    -> push_clip speedup: {:.0}x", clip_old / clip_new);

    let full_miss = bench("6a. Full onroad frame NEW (20Hz cam miss)", 200, &mut || {
      renderer.render_with_nv12(&mut canvas, &mut assets, &st, full, 1.0 / 60.0, Some((&raw, false)));
      // SAFETY: the buffers have the size of the panel, and the source has the logical size.
      unsafe {
        blit_portrait_transpose(canvas.data(), fb.as_mut_ptr(), 240 * 4, 240, 536, true, false);
      }
      black_box(fb[0]);
    });
    let est_hit = full_miss - nv12_new + nv12_hit;
    let est_60hz_new = (full_miss + nv12_copy_save + 2.0 * est_hit) / 3.0;
    let saved_non_cam = (tr_old - tr_new) + (border_old - border_new) + (fade_old - fade_new) + (clip_old - clip_new);
    let est_60hz_old = (full_miss - nv12_new + nv12_old) + saved_non_cam;
    println!(
      "    -> Full onroad+transpose: OLD ~{:.3} ms -> NEW {:.3} ms (miss) / {:.3} ms (hit) / {:.3} ms (60Hz avg, {:.2}x faster)",
      est_60hz_old,
      full_miss,
      est_hit,
      est_60hz_new,
      est_60hz_old / est_60hz_new
    );
  }
}

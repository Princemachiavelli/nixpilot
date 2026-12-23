//! Complete `mici` Onroad renderer: VisionIPC NV12 road camera, 3D->2D model projection
//! (lane lines, road edges, driving path, lead bars, stop bar), curved TorqueBar, HudRenderer
//! (MAX/personality, wheel, Chestnut/Jetlink, mapd LIMIT/NEXT/CRV/road, MADS, Early E2E, DSP
//! Vision HUD V-ASM/CAM/STOP), DriverStateRenderer (DMoji), LongIndicator, ConfidenceBall,
//! AlertRenderer, NavigationPanel (`mapsd`), BookmarkIcon, and CabinCameraDialog.

use crate::canvas::{build_road_y_lut, AlignH, AlignV, Assets, Canvas, FontWeight, RectF, Rgba};
use crate::display::{LOGICAL_H, LOGICAL_W};
use crate::input::TouchEvent;
use crate::state::{AlertStatus, UiState, UiStatus, MS_TO_KPH, MS_TO_MPH};
use crate::visionipc::{
  VisionIpcClient, VISION_STREAM_CABIN, VISION_STREAM_MAP, VISION_STREAM_NARROW_ROAD,
  VISION_STREAM_WIDE_ROAD,
};
use crate::widgets::{BounceFilter, FirstOrderFilter, StatusFade};

pub const SIDE_PANEL_WIDTH: f32 = 72.0;
pub const NAV_PANEL_WIDTH: f32 = 261.0;
const DIMMED_ICON_ALPHA: f32 = 0.32;
const TORQUE_ANGLE_SPAN: f32 = 12.7;
const SET_SPEED_PERSISTENCE: f64 = 2.5;
const WHEEL_PERSISTENCE: f64 = 3.0;
const RADAR_TO_CAMERA: f32 = 1.52;
const MAX_DRAW_DISTANCE: f32 = 100.0;

#[derive(Clone, Copy)]
struct Mat3([[f32; 3]; 3]);

impl Mat3 {
  fn mul_mat(&self, b: &Mat3) -> Mat3 {
    let mut r = [[0.0f32; 3]; 3];
    for i in 0..3 {
      for j in 0..3 {
        r[i][j] = self.0[i][0] * b.0[0][j] + self.0[i][1] * b.0[1][j] + self.0[i][2] * b.0[2][j];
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

/// Build car-space (x forward, y right, z down) -> content-rect pixel projection matrix.
fn build_car_space_transform(rect: RectF, rpy: [f32; 3], wide: bool) -> Mat3 {
  // view_frame_from_device_frame: x_view = -y_dev, y_view = -z_dev, z_view = x_dev
  let vfd = Mat3([[0.0, -1.0, 0.0], [0.0, 0.0, -1.0], [1.0, 0.0, 0.0]]);
  let calib = rot_from_euler(rpy);
  let vfc = vfd.mul_mat(&calib);
  // Focal length tuned for mici 464x240 crop of AR0231/OX03C10 narrow vs wide road cam
  let focal = if wide { rect.w * 0.48 } else { rect.w * 1.15 };
  let cx = rect.w * 0.5;
  let cy = rect.h * 0.5 + 10.0;
  let k = Mat3([[focal, 0.0, cx], [0.0, focal, cy], [0.0, 0.0, 1.0]]);
  k.mul_mat(&vfc)
}

fn project_pt(m: &Mat3, x: f32, y: f32, z: f32, ox: f32, oy: f32) -> Option<(f32, f32)> {
  let p = m.mul_vec([x, y, z]);
  if p[2] < 1.0 {
    return None;
  }
  Some((ox + p[0] / p[2], oy + p[1] / p[2]))
}

fn build_strip_polygon(
  m: &Mat3,
  pts: &[(f32, f32, f32)],
  half_width: f32,
  z_off: f32,
  ox: f32,
  oy: f32,
  max_x: f32,
) -> Vec<(f32, f32)> {
  let mut left = Vec::with_capacity(pts.len());
  let mut right = Vec::with_capacity(pts.len());
  for &(x, y, z) in pts {
    if x < 1.5 || x > max_x {
      continue;
    }
    if let (Some(lp), Some(rp)) = (
      project_pt(m, x, y - half_width, z + z_off, ox, oy),
      project_pt(m, x, y + half_width, z + z_off, ox, oy),
    ) {
      left.push(lp);
      right.push(rp);
    }
  }
  if left.len() < 2 {
    return Vec::new();
  }
  right.reverse();
  left.extend(right);
  left
}

fn arc_bar_pts(r_mid: f32, thickness: f32, a0_deg: f32, a1_deg: f32, cx: f32, cy: f32) -> Vec<(f32, f32)> {
  let (a0, a1) = if a1_deg < a0_deg { (a1_deg, a0_deg) } else { (a0_deg, a1_deg) };
  let half = thickness * 0.5;
  let span = (a1 - a0).max(0.05);
  let segs = ((r_mid * span.to_radians() / 3.0) as usize).clamp(6, 36);
  let cap_segs = 6usize;
  let mut pts = Vec::with_capacity((segs + 1) * 2 + cap_segs * 2);

  // Outer arc a0 -> a1
  for i in 0..=segs {
    let a = (a0 + span * (i as f32 / segs as f32)).to_radians();
    pts.push((cx + a.cos() * (r_mid + half), cy + a.sin() * (r_mid + half)));
  }
  // Right semicircular cap at a1
  let a1r = a1.to_radians();
  let (nx, ny) = (a1r.cos(), a1r.sin());
  let (tx, ty) = (-ny, nx);
  let (mx, my) = (cx + nx * r_mid, cy + ny * r_mid);
  for i in 1..cap_segs {
    let phi = std::f32::consts::FRAC_PI_2 - std::f32::consts::PI * (i as f32 / cap_segs as f32);
    pts.push((
      mx + phi.cos() * half * tx + phi.sin() * half * nx,
      my + phi.cos() * half * ty + phi.sin() * half * ny,
    ));
  }
  // Inner arc a1 -> a0
  for i in 0..=segs {
    let a = (a1 - span * (i as f32 / segs as f32)).to_radians();
    pts.push((cx + a.cos() * (r_mid - half), cy + a.sin() * (r_mid - half)));
  }
  // Left semicircular cap at a0
  let a0r = a0.to_radians();
  let (nx0, ny0) = (a0r.cos(), a0r.sin());
  let (tx0, ty0) = (-ny0, nx0);
  let (mx0, my0) = (cx + nx0 * r_mid, cy + ny0 * r_mid);
  for i in 1..cap_segs {
    let phi = -std::f32::consts::FRAC_PI_2 - std::f32::consts::PI * (i as f32 / cap_segs as f32);
    pts.push((
      mx0 + phi.cos() * half * tx0 + phi.sin() * half * nx0,
      my0 + phi.cos() * half * ty0 + phi.sin() * half * ny0,
    ));
  }
  pts
}

pub struct OnroadRenderer {
  narrow_cam: VisionIpcClient,
  wide_cam: VisionIpcClient,
  cabin_cam: VisionIpcClient,
  map_cam: VisionIpcClient,
  use_wide: bool,
  y_lut: [u8; 256],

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
  personality_last: usize,
  show_personality: bool,
  personality_alpha: FirstOrderFilter,

  dm_fade: FirstOrderFilter,
  dm_color: FirstOrderFilter,
  dm_rot: FirstOrderFilter,
  dm_warn: FirstOrderFilter,
  conf_filter: FirstOrderFilter,
  conf_alpha: FirstOrderFilter,
  long_lit: [FirstOrderFilter; 4],

  alert_y: BounceFilter,
  alert_alpha: FirstOrderFilter,
  prev_alert: Option<crate::state::ActiveAlert>,
  blink_timer: f64,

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
      y_lut: build_road_y_lut(),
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
      personality_last: 1,
      show_personality: false,
      personality_alpha: FirstOrderFilter::new(0.0, 0.1, true),
      dm_fade: FirstOrderFilter::new(0.0, 0.1, true),
      dm_color: FirstOrderFilter::new(1.0, 0.1, true),
      dm_rot: FirstOrderFilter::new(0.0, 0.1, false),
      dm_warn: FirstOrderFilter::new(0.0, 0.1, true),
      conf_filter: FirstOrderFilter::new(0.0, 0.5, true),
      conf_alpha: FirstOrderFilter::new(1.0, 0.05, true),
      long_lit: [
        FirstOrderFilter::new(0.0, 0.1, true),
        FirstOrderFilter::new(0.0, 0.1, true),
        FirstOrderFilter::new(0.0, 0.1, true),
        FirstOrderFilter::new(0.0, 0.1, true),
      ],
      alert_y: BounceFilter::new(-50.0, 0.1),
      alert_alpha: FirstOrderFilter::new(0.0, 0.05, true),
      prev_alert: None,
      blink_timer: 0.0,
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
    self.status.update(st.status, dt);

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
    let clamped_t = if raw_torque.is_finite() {
      raw_torque.clamp(-1.0, 1.0)
    } else {
      0.0
    };
    self.torque_filter.update(clamped_t, dt);

    // Track set-speed & personality change timers
    if st.started && st.received_since_started("carState") {
      if (st.v_cruise_cluster - self.set_speed_last).abs() > 0.2 && st.engaged {
        self.set_speed_changed_at = st.now;
        self.show_personality = false;
      }
      self.set_speed_last = st.v_cruise_cluster;
    }
    if st.started && st.personality != self.personality_last {
      self.personality_last = st.personality;
      self.set_speed_changed_at = st.now;
      self.show_personality = true;
    }

    // Dynamic narrow vs wide stream switching
    if st.started {
      if st.has_longitudinal_control() {
        if st.v_ego < 5.0 {
          self.use_wide = true;
        } else if st.v_ego > 10.0 {
          self.use_wide = false;
        }
      } else {
        self.use_wide = false;
      }
      if self.use_wide {
        self.wide_cam.poll();
      } else {
        self.narrow_cam.poll();
      }
      if st.navigation_enabled && st.nav_destination_set {
        self.map_cam.poll();
      }
    }

    // Confidence ball filter
    let conf_tgt = if st.status != UiStatus::Disengaged {
      (1.0 - st.model.disengage_brake_max).clamp(0.0, 1.0)
        * (1.0 - st.model.disengage_steer_max).clamp(0.0, 1.0)
    } else {
      0.0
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
    canvas.fill_rect(rect, Rgba::BLACK);

    if !st.started {
      // Offroad view inside Onroad page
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
        RectF::new(cam_r.x + 28.0, cam_r.y + 52.0, cam_r.w - 40.0, 62.0),
        title,
        FontWeight::Display,
        44.0,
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
        RectF::new(cam_r.x + 28.0, cam_r.y + 116.0, cam_r.w - 40.0, 56.0),
        sub,
        FontWeight::Roman,
        36.0,
        Rgba::WHITE.with_alpha(0.65),
        AlignH::Left,
        AlignV::Top,
        true,
        1.0,
        0.0,
        false,
      );
      self.render_left_panel(canvas, assets, st, RectF::new(rect.x, rect.y, SIDE_PANEL_WIDTH, rect.h), false, dt);
      return;
    }

    let has_alert = st.alert.is_some() || (self.alert_alpha.x > 0.02 && self.prev_alert.is_some());
    let show_nav = st.navigation_enabled && st.nav_destination_set && !has_alert;
    let side_w = if show_nav { 0.0 } else { SIDE_PANEL_WIDTH };
    let content = RectF::new(
      rect.x + side_w,
      rect.y,
      rect.w - if show_nav { NAV_PANEL_WIDTH } else { SIDE_PANEL_WIDTH },
      rect.h,
    );

    canvas.push_clip(content);

    // 1. Live camera frame (NV12 -> RGBA)
    let sat_256 = if st.engaged { 51 } else { 256 }; // 0.2 engaged, 1.0 disengaged
    let cam = if self.use_wide { &self.wide_cam } else { &self.narrow_cam };
    if let Some(frame) = cam.latest() {
      canvas.blit_nv12(
        frame.y_plane(),
        frame.uv_plane(),
        frame.width,
        frame.height,
        frame.stride,
        content,
        false,
        sat_256,
        &self.y_lut,
      );
    } else {
      canvas.fill_rect(content, Rgba::new(14, 16, 20, 255));
    }

    // 2. 3D->2D Model overlays (lane lines, road edges, path, lead bars)
    self.render_model(canvas, st, content);

    // 3. Bottom fade vignette
    canvas.draw_icon(
      assets,
      "icons_mici/onroad/onroad_fade.png",
      content.x,
      content.y + content.h - 110.0,
      content.w as u32,
      110,
      0.85,
    );

    // 4. Torque bar + DSP Vision HUD + Set Speed + mapd/MADS/E2E badges
    self.render_torque_bar(canvas, st, content, has_alert, dt);
    self.render_dsp_vision_hud(canvas, assets, st, content);
    self.render_set_speed(canvas, assets, st, content, !has_alert, dt);
    self.render_right_badges(canvas, assets, st, content, !show_nav && !has_alert);

    // 5. Confidence ball
    self.render_confidence_ball(canvas, content, show_nav || has_alert, dt);

    // 6. Alert overlay
    self.render_alert(canvas, assets, st, content, dt);

    // 7. Fake rounded black viewport border
    canvas.stroke_rounded_rect(
      RectF::new(content.x - 10.0, content.y - 10.0, content.w + 20.0, content.h + 20.0),
      32.0,
      20.0,
      Rgba::BLACK,
    );

    // 8. Bookmark swipe icon
    if self.bm_offset.x > 1.0 {
      let bx = content.x + content.w - self.bm_offset.x;
      let by = content.y + (content.h - 120.0) * 0.5;
      let icon = if st.now - self.bm_triggered_at < 1.5 || (self.swiping_left && self.bm_start_x - self.bm_cur_x > 150.0) {
        "icons_mici/onroad/bookmark_fill.png"
      } else {
        "icons_mici/onroad/bookmark.png"
      };
      canvas.draw_icon(assets, icon, bx, by, 120, 120, 0.95);
    }

    canvas.pop_clip();

    // 9. Left side panel (or overlaid on left when nav is shown)
    if !show_nav {
      self.render_left_panel(canvas, assets, st, RectF::new(rect.x, rect.y, SIDE_PANEL_WIDTH, rect.h), true, dt);
    } else {
      self.render_left_panel(canvas, assets, st, RectF::new(rect.x + 6.0, rect.y, 76.0, rect.h), true, dt);
      let nav_r = RectF::new(rect.x + rect.w - NAV_PANEL_WIDTH, rect.y, NAV_PANEL_WIDTH, rect.h);
      self.render_nav_panel(canvas, assets, st, nav_r);
    }
  }

  fn render_model(&self, canvas: &mut Canvas, st: &UiState, rect: RectF) {
    let vis = 1.0 - self.status.weight(UiStatus::Disengaged);
    if vis < 0.02 || st.model.path_x.len() < 2 {
      return;
    }
    let m = build_car_space_transform(rect, st.rpy_calib, self.use_wide);
    let z_off = st.calib_height;
    let max_x = st.model.path_x.last().copied().unwrap_or(50.0).min(MAX_DRAW_DISTANCE);

    let base_ll = self.status.color(
      Rgba::new(200, 200, 200, 255),
      Rgba::GREEN,
      Rgba::WHITE,
    );

    // Lane lines (4)
    for i in 0..4 {
      let prob = st.model.lane_line_probs[i];
      if prob < 0.05 || st.model.lane_lines[i].len() < 2 {
        continue;
      }
      let adjacent = i == 1 || i == 2;
      let left_side = i == 0 || i == 1;
      let alpha = prob.clamp(0.0, 0.7) * vis;
      let mut col = if adjacent { base_ll } else { Rgba::WHITE }.with_alpha(alpha);
      let t = self.torque_filter.x;
      if adjacent && t.abs() > 0.6 && (left_side == (t > 0.0)) {
        let blend = ((t.abs() - 0.6) / 0.2).clamp(0.0, 1.0);
        col = Rgba::lerp(col, Rgba::ORANGE.with_alpha(alpha), blend);
      }
      let hw = if i == 0 { 0.08 } else { 0.12 };
      let poly = build_strip_polygon(&m, &st.model.lane_lines[i], hw, z_off, rect.x, rect.y, max_x);
      canvas.fill_polygon(&poly, col);
    }

    // Road edges (2)
    for i in 0..2 {
      let prob = (1.0 - st.model.road_edge_stds[i]).clamp(0.0, 0.7) * vis;
      if prob < 0.05 || st.model.road_edges[i].len() < 2 {
        continue;
      }
      let col = if st.model.lane_line_probs[i + 1] < 0.25 {
        base_ll.with_alpha(prob)
      } else {
        Rgba::new(255, 110, 90, 255).with_alpha(prob)
      };
      let poly = build_strip_polygon(&m, &st.model.road_edges[i], 0.12, z_off, rect.x, rect.y, max_x);
      canvas.fill_polygon(&poly, col);
    }

    // Driving path polygon with vertical gradient
    let path_pts: Vec<(f32, f32, f32)> = st
      .model
      .path_x
      .iter()
      .zip(st.model.path_y.iter())
      .zip(st.model.path_z.iter())
      .map(|((&x, &y), &z)| (x, y, z))
      .collect();
    let poly = build_strip_polygon(&m, &path_pts, 0.85, z_off, rect.x, rect.y, max_x);
    if poly.len() >= 4 {
      let top_col = Rgba::new(0, 255, 128, (35.0 * vis) as u8);
      let bot_col = Rgba::new(0, 210, 96, (165.0 * vis) as u8);
      canvas.fill_polygon_gradient(
        &poly,
        (rect.x, rect.y + rect.h * 0.4),
        (rect.x, rect.y + rect.h),
        &[(0.0, top_col), (1.0, bot_col)],
      );
    }

    // Lead vehicle bars (when longitudinal control active)
    if st.has_longitudinal_control() && (st.engaged || st.engageable || st.brake_pressed) {
      let leads: Vec<(f32, f32)> = if st.e2e_long_source && !st.model.leads_v3.is_empty() {
        st.model
          .leads_v3
          .iter()
          .filter(|l| l.0 > 0.5)
          .map(|l| (l.1, -l.2))
          .collect()
      } else {
        let mut v = Vec::new();
        if st.lead_one.present {
          v.push((st.lead_one.d_rel + RADAR_TO_CAMERA, st.lead_one.y_rel));
        }
        if st.lead_two.present && (!st.lead_one.present || (st.lead_two.d_rel - st.lead_one.d_rel).abs() >= 3.0) {
          v.push((st.lead_two.d_rel + RADAR_TO_CAMERA, st.lead_two.y_rel));
        }
        v
      };
      for (d_rel, y_rel) in leads {
        if d_rel < 2.0 || d_rel > MAX_DRAW_DISTANCE {
          continue;
        }
        let d_near = (d_rel - (0.25 * d_rel).min(6.0)).max(1.5);
        if let (Some(p0), Some(p1), Some(p2), Some(p3)) = (
          project_pt(&m, d_rel, -y_rel - 0.9, z_off, rect.x, rect.y),
          project_pt(&m, d_near, -y_rel - 0.9, z_off, rect.x, rect.y),
          project_pt(&m, d_near, -y_rel + 0.9, z_off, rect.x, rect.y),
          project_pt(&m, d_rel, -y_rel + 0.9, z_off, rect.x, rect.y),
        ) {
          canvas.fill_polygon(&[p0, p1, p2, p3], Rgba::WHITE.with_alpha(0.8));
        }
      }
    }
  }

  fn render_torque_bar(&mut self, canvas: &mut Canvas, _st: &UiState, rect: RectF, hidden: bool, dt: f32) {
    let engaged = self.status.weight(UiStatus::Engaged);
    let line_alpha = self.torque_alpha.update(if hidden { 0.0 } else { 1.0 }, dt)
      * (1.0 - self.status.weight(UiStatus::Disengaged));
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
    let bg_pts = arc_bar_pts(mid_r, thickness, -90.0 - span * 0.5, -90.0 + span * 0.5, cx, cy);
    canvas.fill_polygon(&bg_pts, Rgba::WHITE.with_alpha(bg_alpha));

    let a1 = -90.0 + span * 0.5 * t;
    let fg_pts = arc_bar_pts(mid_r, thickness, -90.0, a1, cx, cy);
    let orange_w = ((abs_t - 0.75) * 4.0).clamp(0.0, 1.0);
    let dim = Rgba::WHITE.with_alpha(0.35 * line_alpha);
    let c0 = Rgba::lerp(
      dim,
      Rgba::lerp(Rgba::WHITE.with_alpha(0.9 * line_alpha), Rgba::ORANGE.with_alpha(line_alpha), orange_w),
      engaged,
    );
    let c1 = Rgba::lerp(
      dim,
      Rgba::lerp(Rgba::WHITE.with_alpha(0.9 * line_alpha), Rgba::new(255, 200, 0, 255).with_alpha(line_alpha), orange_w),
      engaged,
    );
    let end_x = if t < 0.0 { cx - rect.w * 0.3 } else { cx + rect.w * 0.3 };
    canvas.fill_polygon_gradient(&fg_pts, (cx, cy), (end_x, cy), &[(0.0, c0), (1.0, c1)]);

    if abs_t < 0.5 {
      let dot_y = rect.y + rect.h - y_off - thickness * 0.5;
      canvas.fill_circle(cx, dot_y, 5.0, Rgba::new(182, 182, 182, (230.0 * line_alpha) as u8));
    }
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
      canvas.draw_text_box(assets, RectF::new(bx, sy + 5.0, w, 18.0), "CAM", FontWeight::SemiBold, 14.0, border, AlignH::Center, AlignV::Top, false, 1.0, 0.0, false);
      canvas.draw_text_box(assets, RectF::new(bx, sy + 24.0, w, 40.0), &format!("{}", cam_lim.round() as i32), FontWeight::Bold, 34.0, Rgba::new(15, 15, 15, 255), AlignH::Center, AlignV::Top, false, 1.0, 0.0, false);
      bx += w + 8.0;
    }
    if st.stop_sign_detected {
      let w = 68.0;
      let h = 40.0;
      let sy = rect.y + rect.h - h - 14.0;
      canvas.fill_rounded_rect(RectF::new(bx, sy, w, h), 10.0, Rgba::new(210, 25, 25, 240));
      canvas.stroke_rounded_rect(RectF::new(bx, sy, w, h), 10.0, 3.0, Rgba::new(255, 255, 255, 245));
      canvas.draw_text_box(assets, RectF::new(bx, sy, w, h), "STOP", FontWeight::Bold, 20.0, Rgba::WHITE, AlignH::Center, AlignV::Middle, false, 1.0, 0.0, false);
    }
  }

  fn render_set_speed(&mut self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, rect: RectF, can_draw: bool, dt: f32) {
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
      canvas.draw_text_line(assets, FontWeight::Bold, 68.0, rect.x + 17.0, rect.y + 8.0, ptxt, Rgba::WHITE.with_alpha(0.92 * pers_alpha), 0.0, true);
      canvas.draw_text_line(assets, FontWeight::SemiBold, 34.0, rect.x + 17.0, rect.y + 84.0, "driving personality", Rgba::WHITE.with_alpha(0.85 * pers_alpha), 0.0, true);
    }
    if alpha > 0.02 && st.v_cruise_cluster > 0.0 && st.v_cruise_cluster < 255.0 {
      let sp = if st.is_metric { st.v_cruise_cluster } else { st.v_cruise_cluster * 0.621_371 };
      let txt = format!("{}", sp.round() as i32);
      canvas.draw_text_line(assets, FontWeight::Display, 108.0, rect.x + 17.0, rect.y + 2.0, &txt, Rgba::WHITE.with_alpha(0.92 * alpha), 0.0, true);
      canvas.draw_text_line(assets, FontWeight::SemiBold, 34.0, rect.x + 25.0, rect.y + 106.0, "MAX", Rgba::WHITE.with_alpha(0.88 * alpha), 0.0, true);
    }
  }

  fn render_right_badges(&self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, rect: RectF, show_conf_rail: bool) {
    let conv = if st.is_metric { MS_TO_KPH } else { MS_TO_MPH };
    let v_ego = if st.v_ego_cluster_seen { st.v_ego_cluster } else { st.v_ego };
    let speed = (v_ego * conv).max(0.0);
    // Reserve rightmost 48px vertical rail for the confidence ball so badges never overlap it
    let right_pad = if show_conf_rail { 48.0 } else { 14.0 };

    // mapd LIMIT / NEXT / CRV at top-right
    let sign_w = 68.0;
    let sign_h = 82.0;
    let sx = rect.x + rect.w - sign_w - right_pad;
    let sy = rect.y + 12.0;
    let mapd_lim = if st.mapd.tile_loaded && st.mapd.speed_limit > 0.0 {
      st.mapd.speed_limit * conv
    } else {
      0.0
    };
    if mapd_lim > 0.5 {
      let over = speed > mapd_lim + 5.0;
      let bg = if over { Rgba::new(255, 240, 210, 235) } else { Rgba::new(245, 245, 245, 235) };
      let border = if over { Rgba::new(235, 90, 20, 255) } else { Rgba::new(25, 25, 25, 255) };
      canvas.fill_rounded_rect(RectF::new(sx, sy, sign_w, sign_h), 12.0, bg);
      canvas.stroke_rounded_rect(RectF::new(sx, sy, sign_w, sign_h), 12.0, 3.0, border);
      canvas.draw_text_box(assets, RectF::new(sx, sy + 6.0, sign_w, 18.0), "LIMIT", FontWeight::SemiBold, 16.0, Rgba::new(30, 30, 30, 255), AlignH::Center, AlignV::Top, false, 1.0, 0.0, false);
      canvas.draw_text_box(assets, RectF::new(sx, sy + 28.0, sign_w, 46.0), &format!("{}", mapd_lim.round() as i32), FontWeight::Bold, 40.0, Rgba::new(15, 15, 15, 255), AlignH::Center, AlignV::Top, false, 1.0, 0.0, false);

      let next_lim = st.mapd.next_speed_limit * conv;
      if next_lim > 0.5 && (next_lim - mapd_lim).abs() >= 3.0 && st.mapd.next_speed_limit_dist > 0.0 && st.mapd.next_speed_limit_dist < 300.0 {
        let (nw, nh) = (54.0, 58.0);
        let (nx, ny) = (sx - nw - 8.0, sy + 12.0);
        let nb = if next_lim < mapd_lim { Rgba::new(245, 155, 25, 255) } else { Rgba::new(90, 180, 255, 255) };
        canvas.fill_rounded_rect(RectF::new(nx, ny, nw, nh), 10.0, Rgba::new(20, 20, 20, 195));
        canvas.stroke_rounded_rect(RectF::new(nx, ny, nw, nh), 10.0, 2.0, nb);
        canvas.draw_text_box(assets, RectF::new(nx, ny + 4.0, nw, 16.0), "NEXT", FontWeight::SemiBold, 13.0, nb, AlignH::Center, AlignV::Top, false, 1.0, 0.0, false);
        canvas.draw_text_box(assets, RectF::new(nx, ny + 22.0, nw, 32.0), &format!("{}", next_lim.round() as i32), FontWeight::Bold, 28.0, Rgba::WHITE, AlignH::Center, AlignV::Top, false, 1.0, 0.0, false);
      }
    }

    let crv = if st.mapd.tile_loaded && st.mapd.curve_speed > 0.0 { st.mapd.curve_speed * conv } else { 0.0 };
    let ref_sp = if mapd_lim > 0.5 { mapd_lim } else { speed };
    if st.has_longitudinal_control() && crv > 0.5 && crv < ref_sp - 4.0 {
      let lbl = format!("CRV {}", crv.round() as i32);
      let (tw, _) = assets.measure_text(FontWeight::Bold, 16.0, &lbl, 0.0);
      let cw = sign_w.max(tw + 14.0);
      let cx = rect.x + rect.w - cw - right_pad;
      let cy = sy + if mapd_lim > 0.5 { sign_h + 6.0 } else { 0.0 };
      canvas.fill_rounded_rect(RectF::new(cx, cy, cw, 28.0), 9.0, Rgba::new(245, 185, 25, 235));
      canvas.draw_text_box(assets, RectF::new(cx, cy, cw, 28.0), &lbl, FontWeight::Bold, 16.0, Rgba::new(20, 20, 20, 255), AlignH::Center, AlignV::Middle, false, 1.0, 0.0, false);
    }

    // Stacked bottom-right pills: road name, MADS, Early E2E (clear of right-edge confidence ball)
    let mut bottom_y = rect.y + rect.h - 12.0;
    if st.mapd.tile_loaded && !st.mapd.road_name.is_empty() {
      let lbl: String = st.mapd.road_name.chars().take(22).collect();
      let (tw, _) = assets.measure_text(FontWeight::SemiBold, 20.0, &lbl, 0.0);
      let (pw, ph) = (tw + 18.0, 28.0);
      let px = rect.x + rect.w - pw - right_pad;
      let py = bottom_y - ph;
      bottom_y = py - 6.0;
      canvas.fill_rounded_rect(RectF::new(px, py, pw, ph), 12.0, Rgba::new(0, 0, 0, 150));
      canvas.draw_text_box(assets, RectF::new(px, py, pw, ph), &lbl, FontWeight::SemiBold, 20.0, Rgba::WHITE.with_alpha(0.9), AlignH::Center, AlignV::Middle, false, 1.0, 0.0, false);
    }

    if (st.cp.alternative_experience & 4) != 0 && st.cc_enabled {
      let lbl = if st.lat_active && st.cruise_enabled {
        "MADS+ACC"
      } else if st.lat_active {
        "MADS"
      } else {
        "MADS PAUSE"
      };
      let bg = if st.lat_active { Rgba::new(25, 165, 70, 210) } else { Rgba::new(45, 45, 45, 195) };
      let (tw, _) = assets.measure_text(FontWeight::SemiBold, 16.0, lbl, 0.0);
      let (pw, ph) = (tw + 16.0, 26.0);
      let px = rect.x + rect.w - pw - right_pad;
      let py = bottom_y - ph;
      bottom_y = py - 6.0;
      canvas.fill_rounded_rect(RectF::new(px, py, pw, ph), 11.0, bg);
      canvas.draw_text_box(assets, RectF::new(px, py, pw, ph), lbl, FontWeight::SemiBold, 16.0, Rgba::WHITE, AlignH::Center, AlignV::Middle, false, 1.0, 0.0, false);
    }

    if st.early_e2e_nav {
      let ds = &st.model.desire_state;
      let (lbl, bg) = if st.lat_active && ds.get(3).copied().unwrap_or(0.0) >= 0.1 {
        ("TURN L", Rgba::new(25, 165, 70, 225))
      } else if st.lat_active && ds.get(4).copied().unwrap_or(0.0) >= 0.1 {
        ("TURN R", Rgba::new(25, 165, 70, 225))
      } else if st.lat_active && ds.get(7).copied().unwrap_or(0.0) >= 0.1 {
        ("KEEP L", Rgba::new(20, 150, 120, 225))
      } else if st.lat_active && ds.get(8).copied().unwrap_or(0.0) >= 0.1 {
        ("KEEP R", Rgba::new(20, 150, 120, 225))
      } else {
        ("E2E", Rgba::new(30, 85, 130, 200))
      };
      let (tw, _) = assets.measure_text(FontWeight::SemiBold, 16.0, lbl, 0.0);
      let (pw, ph) = (tw + 16.0, 26.0);
      let px = rect.x + rect.w - pw - right_pad;
      let py = bottom_y - ph;
      canvas.fill_rounded_rect(RectF::new(px, py, pw, ph), 11.0, bg);
      canvas.draw_text_box(assets, RectF::new(px, py, pw, ph), lbl, FontWeight::SemiBold, 16.0, Rgba::WHITE, AlignH::Center, AlignV::Middle, false, 1.0, 0.0, false);
    }
  }

  fn render_confidence_ball(&mut self, canvas: &mut Canvas, rect: RectF, hidden: bool, dt: f32) {
    let alpha = self.conf_alpha.update(if hidden { 0.0 } else { 1.0 }, dt);
    if alpha < 0.02 {
      return;
    }
    let r = 16.0;
    let m = 10.0;
    let cx = rect.x + rect.w - m - r;
    let cy = rect.y + (1.0 - self.conf_filter.x) * (rect.h - 2.0 * (r + m)) + r + m;

    let (e_top, e_bot) = if self.conf_filter.x > 0.5 {
      (Rgba::new(0, 255, 204, 255), Rgba::new(0, 255, 38, 255))
    } else if self.conf_filter.x > 0.2 {
      (Rgba::new(255, 200, 0, 255), Rgba::ORANGE)
    } else {
      (Rgba::RED, Rgba::new(255, 0, 89, 255))
    };
    let top = self.status.color(Rgba::new(102, 102, 102, 255), e_top, Rgba::WHITE);
    let bot = self.status.color(Rgba::new(26, 26, 26, 255), e_bot, Rgba::new(82, 82, 82, 255));
    canvas.fill_circle_gradient_shadow(cx, cy, r, top, bot, alpha);
  }

  fn render_alert(&mut self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, rect: RectF, dt: f32) {
    let cur = st.alert.clone();
    self.alert_y.update(if cur.is_some() { rect.y } else { rect.y - 50.0 }, dt);
    self.alert_alpha.update(if cur.is_some() { 1.0 } else { 0.0 }, dt);

    let alert = if let Some(a) = cur {
      self.prev_alert = Some(a.clone());
      a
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
    let base = match alert.status_enum() {
      AlertStatus::UserPrompt => Rgba::ORANGE,
      AlertStatus::Critical => Rgba::RED,
      AlertStatus::Normal => Rgba::BLACK,
    };
    let top_col = base.with_alpha(0.9 * alpha);
    let zero_col = base.with_alpha(0.0);
    let solid_h = (rect.h * 0.2).round();
    canvas.fill_rect(RectF::new(rect.x, rect.y, rect.w, solid_h), top_col);
    canvas.fill_gradient_v(RectF::new(rect.x, rect.y + solid_h, rect.w, rect.h - solid_h), top_col, zero_col);

    // Optional lane-change / blind-spot icon
    let ev_name = alert.alert_type.split('/').next().unwrap_or("");
    let (icon_rel, icon_left, flip) = match ev_name {
      "preLaneChangeLeft" => (Some(("icons_mici/onroad/turn_signal_left.png", 104u32, 96u32)), true, false),
      "preLaneChangeRight" => (Some(("icons_mici/onroad/turn_signal_left.png", 104, 96)), false, true),
      "laneChangeBlocked" => {
        let left = st.left_blinker || !st.right_blinker;
        (Some(("icons_mici/onroad/blind_spot_left.png", 120, 134)), left, !left)
      }
      _ => (None, false, false),
    };

    let mut tx = rect.x + 20.0;
    let mut tw = rect.w - 40.0;
    if let Some((rel, iw, ih)) = icon_rel {
      if st.now - self.blink_timer > 0.75 {
        self.blink_timer = st.now;
      }
      let blink = if ev_name.starts_with("preLaneChange") {
        let ph = ((st.now - self.blink_timer) / 0.75) as f32;
        0.3 + 0.7 * (1.0 - ph).clamp(0.0, 1.0)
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

    let t1 = alert.text1.to_lowercase();
    let fs1 = if t1.len() <= 12 { 74.0 } else if t1.len() <= 18 { 62.0 } else { 50.0 };
    let align = if icon_rel.is_some() && icon_left { AlignH::Right } else { AlignH::Left };
    canvas.draw_text_box(
      assets,
      RectF::new(tx, self.alert_y.x + 8.0, tw, 120.0),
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
      canvas.draw_text_box(
        assets,
        RectF::new(tx, self.alert_y.x + 128.0, tw, 95.0),
        &t2,
        FontWeight::Roman,
        fs2,
        Rgba::WHITE.with_alpha(0.72 * alpha),
        align,
        AlignV::Top,
        true,
        0.95,
        0.01,
        false,
      );
    }
  }

  fn render_left_panel(&mut self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, rect: RectF, onroad: bool, dt: f32) {
    // 1. DMoji (top of side panel) — matches `mici/onroad/driver_state.py` + `augmented_road_view.py:322`.
    // Active on ignitionOn (onroad) whenever driverMonitoringState is vision policy; stays bright
    // even while disengaged when AlwaysOnDM=1.
    let dm_active = onroad && (st.dm.active_vision || st.dm.face_detected);
    let dimmed = if !onroad {
      1.0
    } else if st.always_on_dm {
      0.0
    } else {
      self.status.weight(UiStatus::Disengaged)
    };
    let target_fade = if !dm_active {
      0.35
    } else {
      1.0 - 0.65 * dimmed
    };
    let dm_alpha = self.dm_fade.update(target_fade, dt);
    let dm_cx = rect.x + rect.w * 0.5;
    let dm_cy = rect.y + 36.0;
    let warn = st.alert.as_ref().map(|a| a.alert_type.contains("driverDistracted") || a.alert_type.contains("driverUnresponsive")).unwrap_or(false);
    let w_val = self.dm_warn.update(if warn { 1.0 } else { 0.0 }, dt);
    let person_col = Rgba::lerp(Rgba::WHITE, Rgba::ORANGE, w_val).with_alpha(0.9 * dm_alpha);
    canvas.draw_icon_tinted_rot(assets, "icons_mici/onroad/driver_monitoring/dm_person.png", dm_cx, dm_cy, 52, 52, false, 0.0, person_col);

    if dm_active && dimmed < 0.99 {
      let unfull = st.dm.awareness_pct < 95.0 || warn;
      let green_amt = self.dm_color.update(if unfull { 0.0 } else { 1.0 }, dt);
      let cone_col = Rgba::lerp(Rgba::ORANGE, Rgba::GREEN, green_amt).with_alpha(dm_alpha * (1.0 - dimmed));
      let pitch = st.dm.pitch + 10.0f32.to_radians();
      let yaw = (st.dm.yaw - (-0.08)) * if st.dm.is_rhd { 1.0 } else { -1.0 };
      let rot = (pitch * 2.0).atan2(yaw).to_degrees();
      // Wrap angle difference across ±180° cleanly
      let mut diff = (rot - self.dm_rot.x + 180.0).rem_euclid(360.0) - 180.0;
      if !diff.is_finite() {
        diff = 0.0;
      }
      let r_deg = self.dm_rot.update(self.dm_rot.x + diff, dt);
      canvas.draw_icon_tinted_rot(assets, "icons_mici/onroad/driver_monitoring/dm_cone.png", dm_cx, dm_cy, 52, 52, false, r_deg - 90.0, cone_col);
    }

    // 2. Longitudinal indicator (middle of side panel)
    if st.has_longitudinal_control() {
      let icons = [
        ("icons_mici/longitudinal/car.png", 40u32, 31u32, 96.0f32),
        ("icons_mici/longitudinal/distance_1.png", 33, 8, 123.0),
        ("icons_mici/longitudinal/distance_2.png", 40, 9, 138.0),
        ("icons_mici/longitudinal/distance_3.png", 48, 10, 155.0),
      ];
      let has_lead = st.lead_one.present || st.model.leads_v3.first().map(|l| l.0 > 0.5).unwrap_or(false);
      let pers = if onroad { st.personality } else { st.personality_param };
      let dis = self.status.weight(UiStatus::Disengaged);
      let lit_max = 0.9 + (0.63 - 0.9) * dis;
      for (i, (rel, iw, ih, y)) in icons.iter().enumerate() {
        let on = if i == 0 { has_lead } else { i <= pers + 1 };
        let lit = self.long_lit[i].update(if on { 1.0 } else { 0.0 }, dt);
        let a = 0.35 + (lit_max - 0.35) * lit;
        canvas.draw_icon(assets, rel, rect.x + (rect.w - *iw as f32) * 0.5, rect.y + y - *ih as f32 * 0.5, *iw, *ih, a);
      }
    }

    // 3. Steering wheel (bottom of side panel)
    let key = (st.status, st.lat_active, warn);
    if key != self.wheel_state_key {
      self.wheel_state_key = key;
      self.wheel_changed_at = st.now;
    }
    let show_wheel = !onroad || warn || (st.now - self.wheel_changed_at) < WHEEL_PERSISTENCE;
    let fade = self.wheel_alpha.update(if show_wheel { 1.0 } else { 0.0 }, dt);
    if fade > 0.02 {
      let engaged = self.status.weight(UiStatus::Engaged);
      let crit = self.wheel_crit.update(if warn { 1.0 } else { 0.0 }, dt) * engaged;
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
    // Live mapsd grayscale map in lower area
    if let Some(frame) = self.map_cam.latest() {
      if self.map_cam.last_extra.timestamp_sof != 0 {
        canvas.blit_map_gray(
          frame.y_plane(),
          frame.width,
          frame.height,
          frame.stride,
          RectF::new(rect.x + 8.0, rect.y + 84.0, rect.w - 16.0, rect.h - 116.0),
        );
      }
    }
    // Maneuver distance + instruction header
    let dist_m = st.nav.maneuver_distance.max(0.0);
    let dist_str = if st.is_metric {
      if dist_m >= 1000.0 { format!("{:.1} km", dist_m / 1000.0) } else { format!("{} m", dist_m.round() as i32) }
    } else {
      let ft = dist_m * 3.28084;
      if ft >= 1000.0 { format!("{:.1} mi", dist_m / 1609.344) } else { format!("{} ft", ((ft / 10.0).round() * 10.0) as i32) }
    };
    canvas.draw_text_line(assets, FontWeight::Bold, 34.0, rect.x + 12.0, rect.y + 10.0, &dist_str, Rgba::WHITE, 0.0, false);
    let instr = if !st.nav.primary_text.is_empty() {
      st.nav.primary_text.as_str()
    } else if !st.nav.maneuver_modifier.is_empty() {
      st.nav.maneuver_modifier.as_str()
    } else {
      "navigating"
    };
    canvas.draw_text_box(assets, RectF::new(rect.x + 12.0, rect.y + 48.0, rect.w - 24.0, 34.0), instr, FontWeight::Medium, 22.0, Rgba::GREY, AlignH::Left, AlignV::Top, false, 1.0, 0.0, false);

    let mins = (st.nav.time_remaining / 60.0).round() as i32;
    let rem_str = format!("{} min", mins.max(0));
    canvas.draw_text_line(assets, FontWeight::SemiBold, 22.0, rect.x + 12.0, rect.y + rect.h - 30.0, &rem_str, Rgba::WHITE.with_alpha(0.85), 0.0, false);
  }

  /// Live flipped cabin camera preview for Device -> Driver Camera Preview.
  pub fn render_cabin_preview(&mut self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, y_off: f32) {
    self.cabin_cam.poll();
    let r = RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32);
    if let Some(frame) = self.cabin_cam.latest() {
      canvas.blit_nv12(frame.y_plane(), frame.uv_plane(), frame.width, frame.height, frame.stride, r, true, 256, &self.y_lut);
    } else {
      canvas.fill_rect(r, Rgba::new(16, 18, 22, 255));
      canvas.draw_text_box(assets, r, "waiting for cabin camera...", FontWeight::Medium, 28.0, Rgba::GREY, AlignH::Center, AlignV::Middle, false, 1.0, 0.0, false);
    }
    // Face status badge
    let badge = if st.dm.face_detected {
      format!("face detected · eyes {:.0}%/{:.0}%", st.dm.left_eye_prob * 100.0, st.dm.right_eye_prob * 100.0)
    } else {
      "no face detected".to_string()
    };
    canvas.fill_rounded_rect(RectF::new(16.0, y_off + LOGICAL_H as f32 - 44.0, 340.0, 32.0), 14.0, Rgba::new(0, 0, 0, 175));
    canvas.draw_text_box(assets, RectF::new(24.0, y_off + LOGICAL_H as f32 - 44.0, 324.0, 32.0), &badge, FontWeight::SemiBold, 20.0, if st.dm.face_detected { Rgba::GREEN } else { Rgba::ORANGE }, AlignH::Left, AlignV::Middle, false, 1.0, 0.0, false);
  }
}

//! Headless CLI helpers for automated testing and real-route visual verification:
//! - `--render-frame <spec.json> <out.png>`: render an exact 536x240 Onroad frame from a JSON
//!   state snapshot + optional raw NV12 camera frame through the production `OnroadRenderer`.
//! - `--project-json <spec.json>`: dump exact camera crop + 3D->2D projections as JSON so host
//!   Python tests can cross-check math against upstream `openpilot.common.transformations`.

use crate::canvas::{Assets, Canvas, RectF};
use crate::display::{LOGICAL_H, LOGICAL_W};
use crate::onroad::{
  calc_camera_and_model_transform, project_pt, OnroadRenderer, RawNv12Frame, SIDE_PANEL_WIDTH,
};
use crate::state::{ActiveAlert, LeadSnap, UiState, UiStatus};
use serde::Deserialize;
use std::path::Path;

fn default_true() -> bool {
  true
}
fn default_calib_height() -> f32 {
  1.22
}
fn default_nv12_w() -> usize {
  1344
}
fn default_nv12_h() -> usize {
  760
}
fn default_settle() -> usize {
  60
}
fn default_v_cruise() -> f32 {
  255.0
}
fn default_personality() -> usize {
  1
}

#[derive(Deserialize, Default)]
#[serde(default)]
struct LeadSpec {
  present: bool,
  d_rel: f32,
  y_rel: f32,
  v_rel: f32,
}

#[derive(Deserialize, Default)]
#[serde(default)]
struct MapdSpec {
  alive: bool,
  tile_loaded: bool,
  speed_limit: f32,
  next_speed_limit: f32,
  next_speed_limit_dist: f32,
  curve_speed: f32,
  road_name: String,
}

#[derive(Deserialize, Default)]
#[serde(default)]
struct DmSpec {
  valid: bool,
  active_vision: bool,
  is_rhd: bool,
  face_detected: bool,
  awareness_pct: f32,
  pitch: f32,
  yaw: f32,
}

#[derive(Deserialize, Default)]
#[serde(default)]
struct AlertSpec {
  text1: String,
  text2: String,
  alert_type: String,
  status: u16,
  size: u16,
  hud_visual: u16,
}

#[derive(Deserialize)]
#[serde(default)]
struct RenderFrameSpec {
  #[serde(default = "default_true")]
  started: bool,
  #[serde(default = "default_true")]
  ignition: bool,
  engaged: bool,
  engageable: bool,
  lat_active: bool,
  cc_enabled: bool,
  cruise_enabled: bool,
  status: String,
  is_metric: bool,
  openpilot_long: bool,
  alternative_experience: i64,
  early_e2e_nav: bool,
  confirm_nav_turns: bool,
  #[serde(default = "default_personality")]
  personality: usize,

  v_ego: f32,
  v_ego_cluster: f32,
  #[serde(default = "default_v_cruise")]
  v_cruise_cluster: f32,
  steering_angle_deg: f32,
  actuator_torque: f32,
  curvature: f32,
  desired_curvature: f32,
  roll: f32,
  lat_is_angle_or_curv: bool,
  brake_pressed: bool,
  left_blinker: bool,
  right_blinker: bool,
  e2e_long_source: bool,

  rpy_calib: [f32; 3],
  wide_from_device_euler: [f32; 3],
  #[serde(default = "default_calib_height")]
  calib_height: f32,
  #[serde(default = "default_true")]
  calibrated: bool,

  path_x: Vec<f32>,
  path_y: Vec<f32>,
  path_z: Vec<f32>,
  vel_x: Vec<f32>,
  accel_x: Vec<f32>,
  lane_lines: Vec<Vec<[f32; 3]>>,
  lane_line_probs: [f32; 4],
  road_edges: Vec<Vec<[f32; 3]>>,
  road_edge_stds: [f32; 2],
  leads_v3: Vec<[f32; 3]>,
  lead_one: Option<LeadSpec>,
  lead_two: Option<LeadSpec>,
  disengage_brake_max: f32,
  disengage_steer_max: f32,
  desire_state: Vec<f32>,

  mapd: Option<MapdSpec>,
  vasm_left: bool,
  vasm_right: bool,
  cam_speed_limit_mps: f32,
  stop_sign_detected: bool,
  dm: Option<DmSpec>,
  alert: Option<AlertSpec>,

  nv12_path: Option<String>,
  #[serde(default = "default_nv12_w")]
  nv12_width: usize,
  #[serde(default = "default_nv12_h")]
  nv12_height: usize,
  nv12_stride: Option<usize>,
  use_wide: bool,
  #[serde(default = "default_settle")]
  settle_frames: usize,
}

impl Default for RenderFrameSpec {
  fn default() -> Self {
    Self {
      started: true,
      ignition: true,
      engaged: false,
      engageable: true,
      lat_active: false,
      cc_enabled: false,
      cruise_enabled: false,
      status: String::new(),
      is_metric: false,
      openpilot_long: false,
      alternative_experience: 0,
      early_e2e_nav: false,
      confirm_nav_turns: false,
      personality: 1,
      v_ego: 0.0,
      v_ego_cluster: 0.0,
      v_cruise_cluster: 255.0,
      steering_angle_deg: 0.0,
      actuator_torque: 0.0,
      curvature: 0.0,
      desired_curvature: 0.0,
      roll: 0.0,
      lat_is_angle_or_curv: false,
      brake_pressed: false,
      left_blinker: false,
      right_blinker: false,
      e2e_long_source: false,
      rpy_calib: [0.0; 3],
      wide_from_device_euler: [0.0; 3],
      calib_height: 1.22,
      calibrated: true,
      path_x: Vec::new(),
      path_y: Vec::new(),
      path_z: Vec::new(),
      vel_x: Vec::new(),
      accel_x: Vec::new(),
      lane_lines: Vec::new(),
      lane_line_probs: [0.0; 4],
      road_edges: Vec::new(),
      road_edge_stds: [1.0; 2],
      leads_v3: Vec::new(),
      lead_one: None,
      lead_two: None,
      disengage_brake_max: 0.0,
      disengage_steer_max: 0.0,
      desire_state: Vec::new(),
      mapd: None,
      vasm_left: false,
      vasm_right: false,
      cam_speed_limit_mps: 0.0,
      stop_sign_detected: false,
      dm: None,
      alert: None,
      nv12_path: None,
      nv12_width: 1344,
      nv12_height: 760,
      nv12_stride: None,
      use_wide: false,
      settle_frames: 60,
    }
  }
}

pub fn run_render_frame(spec_path: &str, out_png: &str) -> Result<(), String> {
  let raw_json = std::fs::read_to_string(spec_path)
    .map_err(|e| format!("failed reading {}: {}", spec_path, e))?;
  let spec: RenderFrameSpec = serde_json::from_str(&raw_json)
    .map_err(|e| format!("failed parsing {}: {}", spec_path, e))?;

  let mut st = UiState::new_headless(100.0);
  st.started = spec.started;
  st.ignition = spec.ignition;
  st.panda_known = true;
  st.started_time = 10.0;
  st.started_frame = 1;
  st.frame = 50;
  if st.started {
    st.mark_topic_rx("selfdriveState", 100.0, 50, true);
    st.mark_topic_rx("carState", 100.0, 50, true);
  }
  st.engaged = spec.engaged;
  st.engageable = spec.engageable;
  st.lat_active = spec.lat_active;
  st.cc_enabled = spec.cc_enabled;
  st.cruise_enabled = spec.cruise_enabled;
  st.status = match spec.status.as_str() {
    "engaged" => UiStatus::Engaged,
    "override" => UiStatus::Override,
    "disengaged" => UiStatus::Disengaged,
    _ => {
      if spec.engaged {
        UiStatus::Engaged
      } else {
        UiStatus::Disengaged
      }
    }
  };
  st.is_metric = spec.is_metric;
  st.cp.openpilot_long = spec.openpilot_long;
  st.cp.alternative_experience = spec.alternative_experience;
  st.early_e2e_nav = spec.early_e2e_nav;
  st.confirm_nav_turns = spec.confirm_nav_turns;
  st.personality = spec.personality.min(2);
  st.personality_param = st.personality;

  st.v_ego = spec.v_ego;
  st.v_ego_cluster = spec.v_ego_cluster;
  st.v_ego_cluster_seen = spec.v_ego_cluster > 0.0;
  st.v_cruise_cluster = spec.v_cruise_cluster;
  st.steering_angle_deg = spec.steering_angle_deg;
  st.actuator_torque = spec.actuator_torque;
  st.curvature = spec.curvature;
  st.desired_curvature = spec.desired_curvature;
  st.roll = spec.roll;
  st.lat_is_angle_or_curv = spec.lat_is_angle_or_curv;
  st.brake_pressed = spec.brake_pressed;
  st.left_blinker = spec.left_blinker;
  st.right_blinker = spec.right_blinker;
  st.e2e_long_source = spec.e2e_long_source;

  st.rpy_calib = spec.rpy_calib;
  st.wide_from_device_euler = spec.wide_from_device_euler;
  st.calib_height = spec.calib_height;
  st.calibrated = spec.calibrated;
  st.calib_valid = spec.calibrated;

  st.model.path_x = spec.path_x;
  st.model.path_y = spec.path_y;
  st.model.path_z = spec.path_z;
  st.model.vel_x = spec.vel_x;
  st.model.accel_x = spec.accel_x;
  for (i, pts) in spec.lane_lines.into_iter().take(4).enumerate() {
    st.model.lane_lines[i] = pts.into_iter().map(|p| (p[0], p[1], p[2])).collect();
  }
  st.model.lane_line_probs = spec.lane_line_probs;
  for (i, pts) in spec.road_edges.into_iter().take(2).enumerate() {
    st.model.road_edges[i] = pts.into_iter().map(|p| (p[0], p[1], p[2])).collect();
  }
  st.model.road_edge_stds = spec.road_edge_stds;
  st.model.leads_v3 = spec.leads_v3.into_iter().map(|l| (l[0], l[1], l[2])).collect();
  if let Some(l1) = spec.lead_one {
    st.radar_valid = true;
    st.lead_one = LeadSnap {
      present: l1.present,
      d_rel: l1.d_rel,
      y_rel: l1.y_rel,
      v_rel: l1.v_rel,
    };
  }
  if let Some(l2) = spec.lead_two {
    st.radar_valid = true;
    st.lead_two = LeadSnap {
      present: l2.present,
      d_rel: l2.d_rel,
      y_rel: l2.y_rel,
      v_rel: l2.v_rel,
    };
  }
  st.model.disengage_brake_max = spec.disengage_brake_max;
  st.model.disengage_steer_max = spec.disengage_steer_max;
  st.model.desire_state = spec.desire_state;

  if let Some(m) = spec.mapd {
    st.mapd.alive = m.alive;
    st.mapd.tile_loaded = m.tile_loaded;
    st.mapd.speed_limit = m.speed_limit;
    st.mapd.next_speed_limit = m.next_speed_limit;
    st.mapd.next_speed_limit_dist = m.next_speed_limit_dist;
    st.mapd.curve_speed = m.curve_speed;
    st.mapd.road_name = m.road_name;
  }
  st.vasm_left = spec.vasm_left;
  st.vasm_right = spec.vasm_right;
  st.cam_speed_limit_mps = spec.cam_speed_limit_mps;
  st.stop_sign_detected = spec.stop_sign_detected;

  if let Some(dm) = spec.dm {
    st.dm.valid = dm.valid;
    st.dm.active_vision = dm.active_vision;
    st.dm.is_rhd = dm.is_rhd;
    st.dm.face_detected = dm.face_detected;
    st.dm.awareness_pct = dm.awareness_pct;
    st.dm.pitch = dm.pitch;
    st.dm.yaw = dm.yaw;
  }
  if let Some(a) = spec.alert {
    st.alert_hud_visual = a.hud_visual;
    st.alert = Some(ActiveAlert {
      text1: a.text1,
      text2: a.text2,
      alert_type: a.alert_type,
      status: a.status,
      size: a.size.max(1),
      hud_visual: a.hud_visual,
    });
  }

  let raw_nv12 = if let Some(ref nv12_path) = spec.nv12_path {
    let data = std::fs::read(nv12_path)
      .map_err(|e| format!("failed reading nv12 {}: {}", nv12_path, e))?;
    let stride = spec.nv12_stride.unwrap_or(spec.nv12_width);
    let uv_offset = stride * spec.nv12_height;
    if data.len() < uv_offset + stride * (spec.nv12_height / 2) {
      return Err(format!(
        "nv12 buffer too small: got {} bytes, need >= {} ({}x{} stride {})",
        data.len(),
        uv_offset + stride * (spec.nv12_height / 2),
        spec.nv12_width,
        spec.nv12_height,
        stride
      ));
    }
    Some(RawNv12Frame {
      width: spec.nv12_width,
      height: spec.nv12_height,
      stride,
      uv_offset,
      data,
    })
  } else {
    None
  };

  let mut assets = Assets::new(Assets::resolve_assets_dir());
  let mut canvas = Canvas::new();
  let mut renderer = OnroadRenderer::new();
  let full = RectF::new(0.0, 0.0, LOGICAL_W as f32, LOGICAL_H as f32);
  let dt = 1.0 / 60.0;
  let injected = raw_nv12.as_ref().map(|f| (f, spec.use_wide));

  let settle = spec.settle_frames.max(1);
  for i in 0..settle {
    renderer.update(&st, dt);
    // Run full render ticks at the tail so render-side filters (alert_alpha, dm_fade, torque_alpha) settle
    if i + 30 >= settle {
      renderer.render_with_nv12(&mut canvas, &mut assets, &st, full, dt, injected);
    }
  }

  let out_path = Path::new(out_png);
  if let Some(parent) = out_path.parent() {
    if !parent.as_os_str().is_empty() {
      let _ = std::fs::create_dir_all(parent);
    }
  }
  canvas
    .save_png(out_path)
    .map_err(|e| format!("failed saving {}: {}", out_png, e))?;
  Ok(())
}

#[derive(Deserialize)]
#[serde(default)]
struct ProjectSpec {
  #[serde(default = "default_nv12_w")]
  width: usize,
  #[serde(default = "default_nv12_h")]
  height: usize,
  wide: bool,
  v_ego: f32,
  rpy_calib: [f32; 3],
  wide_from_device_euler: [f32; 3],
  #[serde(default = "default_calib_height")]
  calib_height: f32,
  points: Vec<[f32; 3]>,
}

impl Default for ProjectSpec {
  fn default() -> Self {
    Self {
      width: 1344,
      height: 760,
      wide: false,
      v_ego: 20.0,
      rpy_calib: [0.0; 3],
      wide_from_device_euler: [0.0; 3],
      calib_height: 1.22,
      points: Vec::new(),
    }
  }
}

pub fn run_project_json(spec_path: &str) -> Result<(), String> {
  let raw_json = std::fs::read_to_string(spec_path)
    .map_err(|e| format!("failed reading {}: {}", spec_path, e))?;
  let spec: ProjectSpec = serde_json::from_str(&raw_json)
    .map_err(|e| format!("failed parsing {}: {}", spec_path, e))?;

  let mut st = UiState::new_headless(100.0);
  st.v_ego = spec.v_ego;
  st.rpy_calib = spec.rpy_calib;
  st.wide_from_device_euler = spec.wide_from_device_euler;
  st.calib_height = spec.calib_height;

  let content = RectF::new(
    SIDE_PANEL_WIDTH,
    0.0,
    LOGICAL_W as f32 - SIDE_PANEL_WIDTH,
    LOGICAL_H as f32,
  );
  let (src_rect, m) = calc_camera_and_model_transform(content, spec.width, spec.height, &st, spec.wide);

  let projected: Vec<serde_json::Value> = spec
    .points
    .iter()
    .map(|p| match project_pt(&m, p[0], p[1], p[2], content.x, content.y) {
      Some((x, y)) => serde_json::json!([x, y]),
      None => serde_json::Value::Null,
    })
    .collect();

  let out = serde_json::json!({
    "content_rect": [content.x, content.y, content.w, content.h],
    "src_rect": [src_rect.x, src_rect.y, src_rect.w, src_rect.h],
    "model_m": m.0,
    "projected": projected,
  });
  println!("{}", out);
  Ok(())
}

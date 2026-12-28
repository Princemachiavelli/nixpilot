//! Live openpilot Cereal (`msgq` + Cap'n Proto) UI state, `CarParamsPersistent`,
//! CIE 1931 backlight control, interactive wake timeout, and `uiDebug`/bookmark publishing.

use crate::bg_params::{BgParamsWorker, ParamsSnapshot};
use crate::car_capnp;
use crate::display::Backlight;
use crate::log_capnp::{self, event};
use crate::msgq::{PubSocket, SubSocket};
use crate::params::{OffroadAlertItem, Params};
use capnp::message::{Builder, ReaderOptions};
use capnp::serialize;
use std::collections::HashMap;
use std::io::Cursor;

pub const MS_TO_KPH: f32 = 3.6;
pub const MS_TO_MPH: f32 = 2.236_936_3;

/// Read Linux `CLOCK_BOOTTIME` in nanoseconds (matching `messaging.new_message`).
pub fn clock_boottime_ns() -> u64 {
  let mut ts = libc::timespec { tv_sec: 0, tv_nsec: 0 };
  unsafe {
    libc::clock_gettime(libc::CLOCK_BOOTTIME, &mut ts);
  }
  (ts.tv_sec as u64).saturating_mul(1_000_000_000).saturating_add(ts.tv_nsec as u64)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum UiStatus {
  Disengaged,
  Engaged,
  Override,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NetType {
  None,
  Wifi,
  Cell2G,
  Cell3G,
  Cell4G,
  Cell5G,
  Ethernet,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AlertStatus {
  Normal,
  UserPrompt,
  Critical,
}

/// Mirrors `openpilot/selfdrive/ui/prime_state.py:PrimeType`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PrimeType {
  Unknown = -2,
  Unpaired = -1,
  None = 0,
  Magenta = 1,
  Lite = 2,
  Blue = 3,
  MagentaNew = 4,
  Purple = 5,
}

impl PrimeType {
  pub fn from_i32(v: i32) -> Self {
    match v {
      -1 => Self::Unpaired,
      0 => Self::None,
      1 => Self::Magenta,
      2 => Self::Lite,
      3 => Self::Blue,
      4 => Self::MagentaNew,
      5 => Self::Purple,
      _ => Self::Unknown,
    }
  }
  pub fn is_paired(self) -> bool {
    (self as i32) >= 0
  }
  pub fn is_full_prime(self) -> bool {
    matches!(self, Self::Magenta | Self::Blue | Self::MagentaNew | Self::Purple)
  }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LiveSwitchPhase {
  Armed,
  Switching,
  Done,
  Failed,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LiveSwitchBanner {
  pub phase: LiveSwitchPhase,
  pub profile: String,
  pub detail: String,
  pub remaining_secs: u64,
  pub total_secs: u64,
  pub nav_saved: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ChestnutState {
  Disconnected,
  Loading,
  Uncompiled,
  Failed,
  Active,
}

#[derive(Clone, Debug, Default)]
pub struct ActiveAlert {
  pub text1: String,
  pub text2: String,
  pub alert_type: String,
  pub status: u16, // 0=normal, 1=userPrompt, 2=critical
  #[allow(dead_code)]
  pub size: u16,   // 0=none, 1=small, 2=mid, 3=full
  #[allow(dead_code)]
  pub hud_visual: u16, // VisualAlert enum (0=none, 1=fcw, 2=steerRequired, ...)
}

impl ActiveAlert {
  pub fn status_enum(&self) -> AlertStatus {
    match self.status {
      1 => AlertStatus::UserPrompt,
      2 => AlertStatus::Critical,
      _ => AlertStatus::Normal,
    }
  }
}

#[derive(Clone, Debug, Default)]
pub struct ModelSnapshot {
  pub path_x: Vec<f32>,
  pub path_y: Vec<f32>,
  pub path_z: Vec<f32>,
  pub vel_x: Vec<f32>,
  pub accel_x: Vec<f32>,
  pub lane_lines: [Vec<(f32, f32, f32)>; 4],
  pub lane_line_probs: [f32; 4],
  pub road_edges: [Vec<(f32, f32, f32)>; 2],
  pub road_edge_stds: [f32; 2],
  pub leads_v3: Vec<(f32, f32, f32)>, // (prob, x, y)
  pub disengage_brake_max: f32,
  pub disengage_steer_max: f32,
  pub desire_state: Vec<f32>,
  /// Peak predicted road curvature (1/m) over the next 0.2..5.0 s from `orientationRate.z / velocity.x`.
  pub vision_max_curvature: f32,
  pub big: bool,
  pub updated: bool,
}

#[derive(Clone, Debug, Default)]
pub struct LeadSnap {
  pub present: bool,
  pub d_rel: f32,
  pub y_rel: f32,
  #[allow(dead_code)]
  pub v_rel: f32,
}

#[derive(Clone, Debug, Default)]
pub struct MapdSnapshot {
  pub alive: bool,
  pub tile_loaded: bool,
  pub speed_limit: f32,
  pub next_speed_limit: f32,
  pub next_speed_limit_dist: f32,
  pub curve_speed: f32,
  pub road_name: String,
}

#[derive(Clone, Debug, Default)]
#[allow(dead_code)]
pub struct NavLaneSnap {
  pub directions: Vec<u16>, // 0=none, 1=left, 2=right, 3=straight, 4=slightLeft, 5=slightRight
  pub active: bool,
  pub active_direction: u16,
}

#[derive(Clone, Debug, Default)]
pub struct NavSnapshot {
  pub alive: bool,
  pub valid: bool,
  pub maneuver_type: String,
  pub maneuver_modifier: String,
  pub maneuver_distance: f32,
  pub time_remaining: f32,
  pub distance_remaining: f32,
  pub primary_text: String,
  pub lanes: Vec<NavLaneSnap>,
}

#[derive(Clone, Debug, Default)]
pub struct DmSnapshot {
  pub valid: bool,
  pub active_vision: bool,
  pub is_rhd: bool,
  pub face_detected: bool,
  pub awareness_pct: f32,
  pub alert_level: u16, // 0=none, 1=one, 2=two, 3=three
  pub pitch: f32,
  pub yaw: f32,
  pub face_pos: [f32; 2],
  pub face_orientation_std: [f32; 3],
  pub left_eye_prob: f32,
  pub right_eye_prob: f32,
  pub left_blink_prob: f32,
  pub right_blink_prob: f32,
  pub sunglasses_prob: f32,
  pub phone_prob: f32,
}

#[derive(Clone, Debug, Default)]
pub struct CarParamsSnap {
  pub loaded: bool,
  pub not_car: bool,
  pub brand: String,
  pub openpilot_long: bool,
  pub alpha_long_available: bool,
  pub pcm_cruise: bool,
  pub max_lateral_accel: f32,
  pub alternative_experience: i64,
  pub safety_param_0: u32,
}

pub struct UiState {
  pub params: Params,
  bg_params: Option<BgParamsWorker>,
  bg_params_gen: u64,
  subs: HashMap<&'static str, SubSocket>,
  pub_ui_debug: Option<PubSocket>,
  pub_bookmark: Option<PubSocket>,
  pub_user_bookmark: Option<PubSocket>,
  raw_buf: Vec<u8>,

  pub frame: u64,
  pub now: f64,
  pub started: bool,
  pub started_time: f64,
  pub started_frame: u64,
  pub ignition: bool,
  pub device_type: u16, // 4=tici, 7=mici (default 7)
  pub narrow_sensor: u16, // ImageSensor enum (0=unknown, 1=ar0231, 2=ox03c10, 3=os04c10)
  pub status: UiStatus,
  pub engaged: bool,
  pub engageable: bool,
  pub panda_known: bool,
  pub is_body: bool,
  pub is_metric: bool,
  pub is_release: bool,
  pub always_on_dm: bool,
  pub alpha_long_enabled: bool,
  pub recording_audio: bool,
  pub navigation_enabled: bool,
  pub nav_destination_set: bool,
  pub show_debug_info: bool,
  pub personality_param: usize,
  pub personality: usize,
  pub early_e2e_nav: bool,
  pub confirm_nav_turns: bool,
  pub prime_type: PrimeType,
  pub cached_offroad_alerts: Vec<OffroadAlertItem>,
  pub live_switch: Option<LiveSwitchBanner>,
  last_live_switch_poll: f64,

  // Cached slow params (refreshed at ~1 Hz to avoid per-frame disk I/O on RT thread)
  pub version: String,
  pub git_branch: String,
  pub git_commit_date: String,
  pub git_commit: String,
  pub dongle_id: String,
  pub hardware_serial: String,
  pub initial_cruise_speed_kph: i32,
  pub always_on_lateral: bool,
  pub always_on_dm_lock: bool,
  pub is_ldw_enabled: bool,
  pub openpilot_enabled_toggle: bool,
  pub gsm_roaming: bool,
  pub gsm_metered: bool,
  pub record_front: bool,
  pub record_front_lock: bool,
  pub record_audio_param: bool,
  pub updater_current_desc: String,
  pub updater_state: String,
  pub updater_fetch_available: bool,
  pub update_failed_count: i32,
  pub update_available: bool,
  pub updater_new_desc: String,
  pub updater_target_branch: String,
  pub updater_available_branches: String,
  pub firehose_count: i64,
  pub github_username: String,
  pub jetlink_link: i32,
  pub adb_enabled: bool,
  pub ssh_enabled: bool,
  pub joystick_debug_mode: bool,
  pub longitudinal_maneuver_mode: bool,
  pub lateral_maneuver_mode: bool,

  // Network / hardware icons
  pub net_type: NetType,
  pub net_strength: u8, // 0..5
  pub net_metered: bool,
  pub chestnut_present: bool,
  pub chestnut_active: bool,
  pub chestnut_loading: bool,
  pub chestnut_state: ChestnutState,
  pub gps_has_fix: bool,

  // Car & controls
  pub v_ego: f32,
  pub v_ego_cluster: f32,
  pub v_ego_cluster_seen: bool,
  pub v_cruise_cluster: f32,
  pub steering_angle_deg: f32,
  pub standstill: bool,
  pub brake_pressed: bool,
  pub left_blinker: bool,
  pub right_blinker: bool,
  pub cruise_enabled: bool,
  pub cc_enabled: bool,
  pub lat_active: bool,
  pub actuator_torque: f32,
  pub lat_is_angle_or_curv: bool,
  pub curvature: f32,
  pub desired_curvature: f32,
  pub roll: f32,
  pub e2e_long_source: bool,

  // Calibration
  pub rpy_calib: [f32; 3],
  pub wide_from_device_euler: [f32; 3],
  pub calib_height: f32,
  pub calibrated: bool,
  pub calib_valid: bool,
  pub wide_exposure_pct: f32,
  pub wide_cam_valid: bool,
  pub radar_valid: bool,

  // Sub-snapshots
  pub alert: Option<ActiveAlert>,
  pub alert_hud_visual: u16,
  pub model: ModelSnapshot,
  pub lead_one: LeadSnap,
  pub lead_two: LeadSnap,
  pub dm: DmSnapshot,
  pub mapd: MapdSnapshot,
  pub nav: NavSnapshot,
  pub cp: CarParamsSnap,

  // DSP Vision HUD
  pub vasm_left: bool,
  pub vasm_right: bool,
  pub cam_speed_limit_mps: f32,
  pub stop_sign_detected: bool,

  // Topic freshness & validity
  last_rx: HashMap<&'static str, f64>,
  last_rx_frame: HashMap<&'static str, u64>,
  last_valid: HashMap<&'static str, bool>,
  last_params_refresh: f64,

  // Display wake & CIE 1931 brightness
  pub awake: bool,
  pub interactive_timed_out: bool,
  pub last_interaction: f64,
  pub interactive_timeout_override: Option<f64>,
  pub brightness_filtered: f32,
  pub screen_dim_alpha: f32,
  pub backlight: Backlight,
}

const TOPICS: &[&str] = &[
  "deviceState",
  "pandaStates",
  "selfdriveState",
  "carState",
  "carParams",
  "carControl",
  "carOutput",
  "controlsState",
  "vehicleParameters",
  "modelV2",
  "extrinsicsCalibration",
  "radarState",
  "longitudinalPlan",
  "driverMonitoringState",
  "driverStateV2",
  "wideRoadCameraState",
  "narrowRoadCameraState",
  "navInstruction",
  "gpsLocation",
  "gpsLocationExternal",
  "mapdOut",
  "nixpilotVasmState",
  "nixpilotVisionSigns",
];

impl UiState {
  pub fn new(now: f64) -> Self {
    let mut subs = HashMap::new();
    for &t in TOPICS {
      if let Ok(s) = SubSocket::new(t, true) {
        subs.insert(t, s);
      }
    }
    let mut st = Self::new_headless(now);
    st.subs = subs;
    st.pub_ui_debug = PubSocket::new("uiDebug").ok();
    st.pub_bookmark = PubSocket::new("bookmarkButton").ok();
    st.pub_user_bookmark = PubSocket::new("userBookmark").ok();
    st.raw_buf = Vec::with_capacity(65536);
    st.frame = 0;
    st.last_params_refresh = -10.0;
    st.refresh_params();
    st.load_persistent_car_params();
    // Spawn Silver-core CFS params worker after initial boot read so Core 5 RT loop never blocks on ext4.
    st.bg_params = Some(BgParamsWorker::spawn());
    st
  }

  /// Hermetic constructor for unit tests and `--render-frame` headless rendering
  /// (never touches `/dev/shm/msgq_*` or `/data/params`).
  pub fn new_headless(now: f64) -> Self {
    Self {
      params: Params::new(),
      bg_params: None,
      bg_params_gen: 0,
      subs: HashMap::new(),
      pub_ui_debug: None,
      pub_bookmark: None,
      pub_user_bookmark: None,
      raw_buf: Vec::new(),
      frame: 1,
      now,
      started: false,
      started_time: 0.0,
      started_frame: 0,
      ignition: false,
      device_type: 7, // mici default
      narrow_sensor: 3, // os04c10 default on mici
      status: UiStatus::Disengaged,
      engaged: false,
      engageable: false,
      panda_known: false,
      is_body: false,
      is_metric: false,
      is_release: false,
      always_on_dm: false,
      alpha_long_enabled: false,
      recording_audio: false,
      navigation_enabled: false,
      nav_destination_set: false,
      show_debug_info: false,
      personality_param: 1,
      personality: 1,
      early_e2e_nav: false,
      confirm_nav_turns: false,
      prime_type: PrimeType::Unknown,
      cached_offroad_alerts: Vec::new(),
      live_switch: None,
      last_live_switch_poll: -10.0,
      version: String::new(),
      git_branch: String::new(),
      git_commit_date: String::new(),
      git_commit: String::new(),
      dongle_id: String::new(),
      hardware_serial: String::new(),
      initial_cruise_speed_kph: 40,
      always_on_lateral: true,
      always_on_dm_lock: false,
      is_ldw_enabled: false,
      openpilot_enabled_toggle: true,
      gsm_roaming: false,
      gsm_metered: true,
      record_front: false,
      record_front_lock: false,
      record_audio_param: false,
      updater_current_desc: String::new(),
      updater_state: "idle".to_string(),
      updater_fetch_available: false,
      update_failed_count: 0,
      update_available: false,
      updater_new_desc: String::new(),
      updater_target_branch: String::new(),
      updater_available_branches: String::new(),
      firehose_count: 0,
      github_username: String::new(),
      jetlink_link: 0,
      adb_enabled: false,
      ssh_enabled: false,
      joystick_debug_mode: false,
      longitudinal_maneuver_mode: false,
      lateral_maneuver_mode: false,
      net_type: NetType::None,
      net_strength: 0,
      net_metered: false,
      chestnut_present: false,
      chestnut_active: false,
      chestnut_loading: false,
      chestnut_state: ChestnutState::Disconnected,
      gps_has_fix: false,
      v_ego: 0.0,
      v_ego_cluster: 0.0,
      v_ego_cluster_seen: false,
      v_cruise_cluster: 255.0,
      steering_angle_deg: 0.0,
      standstill: true,
      brake_pressed: false,
      left_blinker: false,
      right_blinker: false,
      cruise_enabled: false,
      cc_enabled: false,
      lat_active: false,
      actuator_torque: 0.0,
      lat_is_angle_or_curv: false,
      curvature: 0.0,
      desired_curvature: 0.0,
      roll: 0.0,
      e2e_long_source: false,
      rpy_calib: [0.0; 3],
      wide_from_device_euler: [0.0; 3],
      calib_height: 1.22,
      calibrated: false,
      calib_valid: false,
      wide_exposure_pct: 50.0,
      wide_cam_valid: false,
      radar_valid: false,
      alert: None,
      alert_hud_visual: 0,
      model: ModelSnapshot::default(),
      lead_one: LeadSnap::default(),
      lead_two: LeadSnap::default(),
      dm: DmSnapshot::default(),
      mapd: MapdSnapshot::default(),
      nav: NavSnapshot::default(),
      cp: CarParamsSnap {
        max_lateral_accel: 3.0,
        ..Default::default()
      },
      vasm_left: false,
      vasm_right: false,
      cam_speed_limit_mps: 0.0,
      stop_sign_detected: false,
      last_rx: HashMap::new(),
      last_rx_frame: HashMap::new(),
      last_valid: HashMap::new(),
      last_params_refresh: now,
      awake: true,
      interactive_timed_out: false,
      last_interaction: now,
      interactive_timeout_override: None,
      brightness_filtered: 65.0,
      screen_dim_alpha: 0.0,
      backlight: Backlight::new(),
    }
  }

  /// Mark a topic as freshly received (used by headless renderer and unit tests).
  pub(crate) fn mark_topic_rx(&mut self, topic: &'static str, now: f64, frame: u64, valid: bool) {
    self.last_rx.insert(topic, now);
    self.last_rx_frame.insert(topic, frame);
    self.last_valid.insert(topic, valid);
  }

  /// Decode an injected serialized Cap'n Proto `Event` message directly (no msgq).
  #[cfg(test)]
  pub(crate) fn inject_event(&mut self, topic: &'static str, bytes: &[u8]) {
    self.frame += 1;
    self.last_rx.insert(topic, self.now);
    self.last_rx_frame.insert(topic, self.frame);
    self.decode_event(topic, bytes);
  }

  /// Mirrors `ui_state.py`: honors `AlphaLongitudinalEnabled` when `alphaLongitudinalAvailable` is set.
  pub fn has_longitudinal_control(&self) -> bool {
    if self.cp.alpha_long_available {
      self.alpha_long_enabled
    } else {
      self.cp.openpilot_long
    }
  }

  pub fn topic_alive(&self, topic: &str, max_age_s: f64) -> bool {
    self
      .last_rx
      .get(topic)
      .map(|&t| self.now - t <= max_age_s)
      .unwrap_or(false)
  }

  pub fn received_since_started(&self, topic: &str) -> bool {
    self
      .last_rx_frame
      .get(topic)
      .map(|&f| f > self.started_frame)
      .unwrap_or(false)
  }

  pub fn topic_age(&self, topic: &str) -> Option<f64> {
    self.last_rx.get(topic).map(|&t| self.now - t)
  }

  fn apply_bg_snapshot(&mut self, snap: ParamsSnapshot) {
    let o = snap.onroad;
    self.is_metric = o.is_metric;
    self.always_on_dm = o.always_on_dm;
    self.alpha_long_enabled = o.alpha_long_enabled;
    self.record_audio_param = o.record_audio_param;
    self.recording_audio = self.record_audio_param && self.started;
    self.navigation_enabled = o.navigation_enabled;
    self.nav_destination_set = o.nav_destination_set;
    self.show_debug_info = o.show_debug_info;
    self.early_e2e_nav = o.early_e2e_nav;
    self.confirm_nav_turns = o.confirm_nav_turns;
    self.chestnut_active = o.chestnut_active;
    self.chestnut_loading = o.chestnut_loading;
    self.personality_param = o.personality_param;
    self.always_on_lateral = o.always_on_lateral;

    if let Some(off) = snap.offroad {
      self.is_release = off.is_release;
      self.prime_type = off.prime_type;
      self.cached_offroad_alerts = off.cached_offroad_alerts;
      if self.version.is_empty() && !off.version.is_empty() {
        self.version = off.version;
      }
      if self.git_branch.is_empty() && !off.git_branch.is_empty() {
        self.git_branch = off.git_branch;
      }
      if self.git_commit_date.is_empty() && !off.git_commit_date.is_empty() {
        self.git_commit_date = off.git_commit_date;
      }
      if self.git_commit.is_empty() && !off.git_commit.is_empty() {
        self.git_commit = off.git_commit;
      }
      if self.dongle_id.is_empty() && !off.dongle_id.is_empty() {
        self.dongle_id = off.dongle_id;
      }
      if self.hardware_serial.is_empty() && !off.hardware_serial.is_empty() {
        self.hardware_serial = off.hardware_serial;
      }
      self.initial_cruise_speed_kph = off.initial_cruise_speed_kph;
      self.always_on_dm_lock = off.always_on_dm_lock;
      self.is_ldw_enabled = off.is_ldw_enabled;
      self.openpilot_enabled_toggle = off.openpilot_enabled_toggle;
      self.gsm_roaming = off.gsm_roaming;
      self.gsm_metered = off.gsm_metered;
      self.record_front = off.record_front;
      self.record_front_lock = off.record_front_lock;
      self.updater_current_desc = off.updater_current_desc;
      self.updater_state = off.updater_state;
      self.updater_fetch_available = off.updater_fetch_available;
      self.update_failed_count = off.update_failed_count;
      self.update_available = off.update_available;
      self.updater_new_desc = off.updater_new_desc;
      self.updater_target_branch = off.updater_target_branch;
      self.updater_available_branches = off.updater_available_branches;
      self.firehose_count = off.firehose_count;
      self.github_username = off.github_username;
      self.jetlink_link = off.jetlink_link;
      self.adb_enabled = off.adb_enabled;
      self.ssh_enabled = off.ssh_enabled;
      self.joystick_debug_mode = off.joystick_debug_mode;
      self.longitudinal_maneuver_mode = off.longitudinal_maneuver_mode;
      self.lateral_maneuver_mode = off.lateral_maneuver_mode;
    }

    self.update_chestnut_state();
    self.last_params_refresh = self.now;
  }

  /// Non-blocking check for a fresh snapshot from the Silver-core `BgParamsWorker`.
  fn poll_bg_params(&mut self) {
    let cur_gen = match self.bg_params.as_ref() {
      Some(bg) => bg.generation(),
      None => return,
    };
    if cur_gen == self.bg_params_gen {
      return;
    }
    let snap = self.bg_params.as_ref().and_then(|bg| bg.try_take());
    if let Some(s) = snap {
      self.bg_params_gen = cur_gen;
      self.apply_bg_snapshot(s);
    }
  }

  pub fn refresh_onroad_params(&mut self) {
    if self.started {
      if let Some(bg) = self.bg_params.as_ref() {
        bg.kick(false);
        return;
      }
    }
    self.is_metric = self.params.get_bool("IsMetric");
    self.always_on_dm = self.params.get_bool("AlwaysOnDM");
    self.alpha_long_enabled = self.params.get_bool("AlphaLongitudinalEnabled");
    self.record_audio_param = self.params.get_bool("RecordAudio");
    // Mirrors ui_state.py:272 — only show mic icon while actually onroad
    self.recording_audio = self.record_audio_param && self.started;
    self.navigation_enabled = self.params.get_bool("NavigationEnabled");
    self.nav_destination_set = self
      .params
      .get_str("NavDestination")
      .map(|s| !s.trim().is_empty())
      .unwrap_or(false);
    self.show_debug_info = self.params.get_bool("ShowDebugInfo");
    self.early_e2e_nav = self.params.get_bool("EarlyE2ENavEnabled");
    self.confirm_nav_turns = self.params.get_bool("EarlyE2EConfirmTurns");
    self.chestnut_active = self.params.get_bool("ChestnutActive");
    self.chestnut_loading = self.params.get_bool("ChestnutLoading");
    self.personality_param = self
      .params
      .get_int("LongitudinalPersonality")
      .unwrap_or(1)
      .clamp(0, 2) as usize;
    self.always_on_lateral = self.params.get_bool("AlwaysOnLateral");

    self.update_chestnut_state();
    self.last_params_refresh = self.now;
  }

  fn update_chestnut_state(&mut self) {
    let has_chestnut_fail = self
      .cached_offroad_alerts
      .iter()
      .any(|a| a.key.starts_with("Offroad_Chestnut") || a.key == "Offroad_JetlinkUnavailable");
    self.chestnut_state = if self.model.big || self.chestnut_active {
      ChestnutState::Active
    } else if self.chestnut_loading {
      ChestnutState::Loading
    } else if has_chestnut_fail && self.chestnut_present {
      ChestnutState::Failed
    } else if self.chestnut_present {
      ChestnutState::Uncompiled
    } else {
      ChestnutState::Disconnected
    };
  }

  pub fn refresh_params(&mut self) {
    if self.started {
      if let Some(bg) = self.bg_params.as_ref() {
        bg.kick(true);
        return;
      }
    }
    self.refresh_onroad_params();
    self.is_release = self.params.get_bool("IsReleaseBranch");
    self.prime_type = PrimeType::from_i32(self.params.get_int("PrimeType").unwrap_or(-2));
    self.cached_offroad_alerts = self.params.active_offroad_alerts();

    // Boot-static metadata (read once once populated; avoids redundant disk reads at 1 Hz)
    if self.version.is_empty() {
      self.version = self.params.get_str("Version").unwrap_or_default();
    }
    if self.git_branch.is_empty() {
      self.git_branch = self.params.get_str("GitBranch").unwrap_or_default();
    }
    if self.git_commit_date.is_empty() {
      self.git_commit_date = self.params.get_str("GitCommitDate").unwrap_or_default();
    }
    if self.git_commit.is_empty() {
      self.git_commit = self.params.get_str("GitCommit").unwrap_or_default();
    }
    if self.dongle_id.is_empty() {
      self.dongle_id = self.params.get_str("DongleId").unwrap_or_default();
    }
    if self.hardware_serial.is_empty() {
      self.hardware_serial = self.params.get_str("HardwareSerial").unwrap_or_default();
    }

    // Offroad settings, updater, and developer params
    self.initial_cruise_speed_kph = self
      .params
      .get_int("InitialCruiseSpeedKph")
      .unwrap_or(40)
      .clamp(40, 145);
    self.always_on_dm_lock = self.params.get_bool("AlwaysOnDMLock");
    self.is_ldw_enabled = self.params.get_bool("IsLdwEnabled");
    self.openpilot_enabled_toggle = self.params.get_bool("OpenpilotEnabledToggle");
    self.gsm_roaming = self.params.get_bool("GsmRoaming");
    self.gsm_metered = self.params.get_bool("GsmMetered");
    self.record_front = self.params.get_bool("RecordFront");
    self.record_front_lock = self.params.get_bool("RecordFrontLock");
    self.updater_current_desc = self.params.get_str("UpdaterCurrentDescription").unwrap_or_default();
    self.updater_state = self
      .params
      .get_str("UpdaterState")
      .unwrap_or_else(|| "idle".into());
    self.updater_fetch_available = self.params.get_bool("UpdaterFetchAvailable");
    self.update_failed_count = self.params.get_int("UpdateFailedCount").unwrap_or(0);
    self.update_available = self.params.get_bool("UpdateAvailable");
    self.updater_new_desc = self.params.get_str("UpdaterNewDescription").unwrap_or_default();
    self.updater_target_branch = self.params.get_str("UpdaterTargetBranch").unwrap_or_default();
    self.updater_available_branches = self.params.get_str("UpdaterAvailableBranches").unwrap_or_default();
    self.firehose_count = self
      .params
      .get_str("ApiCache_FirehoseStats")
      .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
      .and_then(|v| v.get("firehose").and_then(|x| x.as_i64()))
      .unwrap_or(0);
    self.github_username = self.params.get_str("GithubUsername").unwrap_or_default();
    self.jetlink_link = self.params.get_int("JetlinkLink").unwrap_or(0).clamp(0, 3);
    self.adb_enabled = self.params.get_bool("AdbEnabled");
    self.ssh_enabled = self.params.get_bool("SshEnabled");
    self.joystick_debug_mode = self.params.get_bool("JoystickDebugMode");
    self.longitudinal_maneuver_mode = self.params.get_bool("LongitudinalManeuverMode");
    self.lateral_maneuver_mode = self.params.get_bool("LateralManeuverMode");

    self.update_chestnut_state();
    self.last_params_refresh = self.now;
  }

  fn load_persistent_car_params(&mut self) {
    if let Some(bytes) = self.params.get_bytes("CarParamsPersistent") {
      let mut cursor = Cursor::new(bytes.as_slice());
      if let Ok(reader) = serialize::read_message(&mut cursor, ReaderOptions::new()) {
        if let Ok(cp) = reader.get_root::<car_capnp::car_params::Reader<'_>>() {
          self.apply_car_params(cp);
        }
      }
    }
  }

  fn apply_car_params(&mut self, cp: car_capnp::car_params::Reader<'_>) {
    self.cp.loaded = true;
    self.cp.not_car = cp.get_not_car();
    self.is_body = cp.get_not_car();
    self.cp.brand = cp.get_brand().ok().and_then(|t| t.to_str().ok()).unwrap_or("").to_string();
    self.cp.openpilot_long = cp.get_openpilot_longitudinal_control();
    self.cp.alpha_long_available = cp.get_alpha_longitudinal_available();
    self.cp.pcm_cruise = cp.get_pcm_cruise();
    self.cp.alternative_experience = cp.get_alternative_experience() as i64;
    let max_lat = cp.get_max_lateral_accel();
    self.cp.max_lateral_accel = if max_lat > 0.1 { max_lat } else { 3.0 };
    if let Ok(scs) = cp.get_safety_configs() {
      if scs.len() > 0 {
        self.cp.safety_param_0 = scs.get(0).get_safety_param() as u32;
      }
    }
    // Clear stale AlphaLongitudinalEnabled when unavailable or on release branch (matches developer.py)
    if (!self.cp.alpha_long_available || self.is_release) && self.alpha_long_enabled {
      if let Some(bg) = self.bg_params.as_ref() {
        bg.enqueue_remove("AlphaLongitudinalEnabled");
      } else {
        self.params.remove("AlphaLongitudinalEnabled");
      }
      self.alpha_long_enabled = false;
    }
  }

  pub fn reset_interaction(&mut self, now: f64) {
    self.last_interaction = now;
    if !self.awake {
      self.awake = true;
      self.backlight.set_power(true);
      self.refresh_params();
    }
  }

  pub fn update(&mut self, now: f64, dt: f32) {
    self.frame += 1;
    self.now = now;
    self.model.updated = false;
    self.interactive_timed_out = false;

    let ls_poll_interval = if self.awake || self.live_switch.is_some() { 0.25 } else { 1.0 };
    if now - self.last_live_switch_poll >= ls_poll_interval {
      self.live_switch = read_live_switch_banner();
      self.last_live_switch_poll = now;
    }

    // Sync Silver-core params worker & apply any fresh snapshot non-blockingly (`try_lock` only).
    if let Some(bg) = self.bg_params.as_ref() {
      bg.sync_mode(self.awake, self.started);
    }
    self.poll_bg_params();

    let refresh_interval = if self.awake { 1.0 } else { 5.0 };
    if now - self.last_params_refresh >= refresh_interval {
      if self.bg_params.is_none() {
        if self.awake {
          if self.started {
            // While driving onroad, skip scanning offroad alerts and parsing settings/firehose JSON at 1 Hz.
            self.refresh_onroad_params();
          } else {
            self.refresh_params();
          }
        } else {
          self.last_params_refresh = now;
        }
      } else {
        self.last_params_refresh = now;
      }
      // Detect `/dev/shm/msgq_*` unlink+recreate if `comma.service` restarted underneath us.
      for (&topic, sub) in self.subs.iter_mut() {
        let stale = now - self.last_rx.get(topic).copied().unwrap_or(-10.0) > 0.9;
        if stale {
          sub.check_reopen();
        }
      }
      if let Some(p) = self.pub_ui_debug.as_mut() {
        p.check_reopen();
      }
      if let Some(p) = self.pub_bookmark.as_mut() {
        p.check_reopen();
      }
      if let Some(p) = self.pub_user_bookmark.as_mut() {
        p.check_reopen();
      }
    }

    // Drain every subscribed msgq topic non-blockingly
    for &topic in TOPICS {
      let got = if let Some(sub) = self.subs.get_mut(topic) {
        sub.recv_into(&mut self.raw_buf)
      } else {
        false
      };
      if !got {
        continue;
      }
      self.last_rx.insert(topic, now);
      self.last_rx_frame.insert(topic, self.frame);
      let bytes = std::mem::take(&mut self.raw_buf);
      self.decode_event(topic, &bytes);
      self.raw_buf = bytes;
    }

    self.expire_topics_and_brightness(now, dt);
  }

  pub(crate) fn expire_topics_and_brightness(&mut self, now: f64, dt: f32) {
    self.now = now;
    // Expire stale sensors/topics
    if now - self.last_rx.get("pandaStates").copied().unwrap_or(-10.0) > 2.5 {
      self.panda_known = false;
    }
    if now - self.last_rx.get("mapdOut").copied().unwrap_or(0.0) > 2.5 {
      self.mapd.alive = false;
      self.mapd.tile_loaded = false;
    }
    if now - self.last_rx.get("nixpilotVasmState").copied().unwrap_or(0.0) > 1.5 {
      self.vasm_left = false;
      self.vasm_right = false;
    }
    if now - self.last_rx.get("nixpilotVisionSigns").copied().unwrap_or(0.0) > 2.0 {
      self.cam_speed_limit_mps = 0.0;
      self.stop_sign_detected = false;
    }
    if now - self.last_rx.get("navInstruction").copied().unwrap_or(0.0) > 3.0 {
      self.nav.alive = false;
    }
    if now - self.last_rx.get("gpsLocation").copied().unwrap_or(-10.0) > 5.0
      && now - self.last_rx.get("gpsLocationExternal").copied().unwrap_or(-10.0) > 5.0
    {
      self.gps_has_fix = false;
    }

    self.update_brightness_and_wake(dt);
  }

  pub(crate) fn decode_event(&mut self, topic: &'static str, bytes: &[u8]) {
    let mut cursor = Cursor::new(bytes);
    let mut opts = ReaderOptions::new();
    opts.traversal_limit_in_words(Some(32 * 1024 * 1024));
    let Ok(msg) = serialize::read_message(&mut cursor, opts) else {
      return;
    };
    let Ok(ev) = msg.get_root::<event::Reader<'_>>() else {
      return;
    };
    let valid = ev.get_valid();
    self.last_valid.insert(topic, valid);
    let Ok(which) = ev.which() else {
      return;
    };
    match which {
      event::DeviceState(Ok(ds)) => {
        let was_started = self.started;
        // Mirrors ui_state.py:181 — started requires both deviceState.started AND ignition
        self.started = ds.get_started() && self.ignition;
        if self.started && !was_started {
          self.started_time = self.now;
          self.started_frame = self.frame;
          self.v_ego_cluster_seen = false;
          self.alert = None;
          self.alert_hud_visual = 0;
          self.load_persistent_car_params();
          self.refresh_params();
        } else if !self.started && was_started {
          self.alert = None;
          self.alert_hud_visual = 0;
          self.engaged = false;
          self.status = UiStatus::Disengaged;
          self.recording_audio = false;
        }
        if let Ok(dt) = ds.get_device_type() {
          self.device_type = dt as u16;
        }
        self.net_metered = ds.get_network_metered();
        self.chestnut_present = ds.get_chestnut_present();
        self.net_type = match ds.get_network_type() {
          Ok(log_capnp::device_state::NetworkType::Wifi) => NetType::Wifi,
          Ok(log_capnp::device_state::NetworkType::Cell2G) => NetType::Cell2G,
          Ok(log_capnp::device_state::NetworkType::Cell3G) => NetType::Cell3G,
          Ok(log_capnp::device_state::NetworkType::Cell4G) => NetType::Cell4G,
          Ok(log_capnp::device_state::NetworkType::Cell5G) => NetType::Cell5G,
          Ok(log_capnp::device_state::NetworkType::Ethernet) => NetType::Ethernet,
          _ => NetType::None,
        };
        let raw_str = ds.get_network_strength().map(|s| s as u16).unwrap_or(0);
        self.net_strength = if raw_str > 0 {
          ((raw_str + 1) as u8).min(5)
        } else {
          0
        };
      }
      event::PandaStates(Ok(ps)) => {
        let mut ign = false;
        let mut known = false;
        for p in ps.iter() {
          if let Ok(pt) = p.get_panda_type() {
            if pt != log_capnp::panda_state::PandaType::Unknown {
              known = true;
            }
          }
          if p.get_ignition_line() || p.get_ignition_can() {
            ign = true;
          }
        }
        if ign != self.ignition {
          self.reset_interaction(self.now);
        }
        self.ignition = ign;
        self.panda_known = known;
        if !ign && self.started {
          self.started = false;
          self.alert = None;
          self.alert_hud_visual = 0;
          self.engaged = false;
          self.status = UiStatus::Disengaged;
          self.recording_audio = false;
        }
      }
      event::SelfdriveState(Ok(ss)) => {
        self.engaged = ss.get_enabled();
        self.engageable = ss.get_engageable();
        self.personality = ss.get_personality().map(|p| p as usize).unwrap_or(1).min(2);
        let st = ss.get_state().ok();
        self.status = if !self.engaged {
          UiStatus::Disengaged
        } else if matches!(
          st,
          Some(log_capnp::selfdrive_state::OpenpilotState::Overriding)
            | Some(log_capnp::selfdrive_state::OpenpilotState::PreEnabled)
        ) {
          UiStatus::Override
        } else {
          UiStatus::Engaged
        };
        let hud_vis = ss.get_alert_hud_visual().map(|v| v as u16).unwrap_or(0);
        self.alert_hud_visual = hud_vis;
        let size = ss.get_alert_size().map(|s| s as u16).unwrap_or(0);
        if size > 0 {
          let t1 = ss.get_alert_text1().ok().and_then(|t| t.to_str().ok()).unwrap_or("").to_string();
          let t2 = ss.get_alert_text2().ok().and_then(|t| t.to_str().ok()).unwrap_or("").to_string();
          let at = ss.get_alert_type().ok().and_then(|t| t.to_str().ok()).unwrap_or("").to_string();
          let status = ss.get_alert_status().map(|s| s as u16).unwrap_or(0);
          self.alert = Some(ActiveAlert {
            text1: t1,
            text2: t2,
            alert_type: at,
            status,
            size,
            hud_visual: hud_vis,
          });
        } else {
          self.alert = None;
        }
      }
      event::CarState(Ok(cs)) => {
        self.v_ego = cs.get_v_ego();
        self.v_ego_cluster = cs.get_v_ego_cluster();
        if self.v_ego_cluster != 0.0 {
          self.v_ego_cluster_seen = true;
        }
        self.v_cruise_cluster = cs.get_v_cruise_cluster();
        self.steering_angle_deg = cs.get_steering_angle_deg();
        self.standstill = cs.get_standstill();
        self.brake_pressed = cs.get_brake_pressed();
        self.left_blinker = cs.get_left_blinker();
        self.right_blinker = cs.get_right_blinker();
        if let Ok(cr) = cs.get_cruise_state() {
          self.cruise_enabled = cr.get_enabled();
        }
      }
      event::CarParams(Ok(cp)) => {
        self.apply_car_params(cp);
      }
      event::CarControl(Ok(cc)) => {
        self.cc_enabled = cc.get_enabled();
        self.lat_active = cc.get_lat_active();
      }
      event::CarOutput(Ok(co)) => {
        if let Ok(ao) = co.get_actuators_output() {
          self.actuator_torque = ao.get_torque();
        }
      }
      event::ControlsState(Ok(cs)) => {
        self.curvature = cs.get_curvature();
        self.desired_curvature = cs.get_desired_curvature();
        self.lat_is_angle_or_curv = matches!(
          cs.get_lateral_control_state().which(),
          Ok(log_capnp::controls_state::lateral_control_state::AngleState(_))
            | Ok(log_capnp::controls_state::lateral_control_state::CurvatureState(_))
        );
      }
      event::VehicleParameters(Ok(vp)) => {
        self.roll = vp.get_roll();
      }
      event::ExtrinsicsCalibration(Ok(cal)) => {
        self.calib_valid = valid;
        if let Ok(rpy) = cal.get_rpy_calib() {
          for i in 0..3.min(rpy.len() as usize) {
            self.rpy_calib[i] = rpy.get(i as u32);
          }
        }
        if let Ok(we) = cal.get_wide_from_device_euler() {
          for i in 0..3.min(we.len() as usize) {
            self.wide_from_device_euler[i] = we.get(i as u32);
          }
        }
        if let Ok(h) = cal.get_height() {
          if h.len() > 0 {
            self.calib_height = h.get(0);
          }
        }
        self.calibrated = valid
          && matches!(
            cal.get_cal_status(),
            Ok(log_capnp::extrinsics_calibration::Status::Calibrated)
          );
      }
      event::RadarState(Ok(rs)) => {
        self.radar_valid = valid;
        if valid {
          if let Ok(l1) = rs.get_lead_one() {
            self.lead_one = LeadSnap {
              present: l1.get_present(),
              d_rel: l1.get_d_rel(),
              y_rel: l1.get_y_rel(),
              v_rel: l1.get_v_rel(),
            };
          }
          if let Ok(l2) = rs.get_lead_two() {
            self.lead_two = LeadSnap {
              present: l2.get_present(),
              d_rel: l2.get_d_rel(),
              y_rel: l2.get_y_rel(),
              v_rel: l2.get_v_rel(),
            };
          }
        }
      }
      event::LongitudinalPlan(Ok(lp)) => {
        self.e2e_long_source = matches!(
          lp.get_longitudinal_plan_source(),
          Ok(log_capnp::longitudinal_plan::LongitudinalPlanSource::E2e)
        );
      }
      event::ModelV2(Ok(m)) => {
        self.model.updated = true;
        self.model.big = m.get_big();
        if let Ok(pos) = m.get_position() {
          if let (Ok(xs), Ok(ys), Ok(zs)) = (pos.get_x(), pos.get_y(), pos.get_z()) {
            self.model.path_x = (0..xs.len()).map(|i| xs.get(i)).collect();
            self.model.path_y = (0..ys.len()).map(|i| ys.get(i)).collect();
            self.model.path_z = (0..zs.len()).map(|i| zs.get(i)).collect();
          }
        }
        if let Ok(vel) = m.get_velocity() {
          if let Ok(xs) = vel.get_x() {
            self.model.vel_x = (0..xs.len()).map(|i| xs.get(i)).collect();
          }
        }
        // Peak predicted upcoming curvature (1/m) over 0.2..=5.0 s for turn-speed HUD (physics only, no speed limits)
        let mut max_curv = 0.0f32;
        if let (Ok(pos), Ok(ori)) = (m.get_position(), m.get_orientation_rate()) {
          if let (Ok(ts), Ok(oz)) = (pos.get_t(), ori.get_z()) {
            let n = ts.len().min(oz.len()).min(self.model.vel_x.len() as u32);
            for i in 0..n {
              let t = ts.get(i);
              let vx = self.model.vel_x[i as usize];
              let yaw_rate = oz.get(i);
              if (0.2..=5.0).contains(&t) && vx.is_finite() && yaw_rate.is_finite() && vx > 3.0 {
                let k = (yaw_rate / vx).abs();
                if k.is_finite() && k > max_curv {
                  max_curv = k;
                }
              }
            }
          }
        }
        self.model.vision_max_curvature = max_curv;
        if let Ok(acc) = m.get_acceleration() {
          if let Ok(xs) = acc.get_x() {
            self.model.accel_x = (0..xs.len()).map(|i| xs.get(i)).collect();
          }
        }
        if let Ok(lls) = m.get_lane_lines() {
          for i in 0..4.min(lls.len() as usize) {
            let ll = lls.get(i as u32);
            if let (Ok(xs), Ok(ys), Ok(zs)) = (ll.get_x(), ll.get_y(), ll.get_z()) {
              let n = xs.len().min(ys.len()).min(zs.len());
              self.model.lane_lines[i] = (0..n).map(|j| (xs.get(j), ys.get(j), zs.get(j))).collect();
            }
          }
        }
        if let Ok(probs) = m.get_lane_line_probs() {
          for i in 0..4.min(probs.len() as usize) {
            self.model.lane_line_probs[i] = probs.get(i as u32);
          }
        }
        if let Ok(res) = m.get_road_edges() {
          for i in 0..2.min(res.len() as usize) {
            let re = res.get(i as u32);
            if let (Ok(xs), Ok(ys), Ok(zs)) = (re.get_x(), re.get_y(), re.get_z()) {
              let n = xs.len().min(ys.len()).min(zs.len());
              self.model.road_edges[i] = (0..n).map(|j| (xs.get(j), ys.get(j), zs.get(j))).collect();
            }
          }
        }
        if let Ok(stds) = m.get_road_edge_stds() {
          for i in 0..2.min(stds.len() as usize) {
            self.model.road_edge_stds[i] = stds.get(i as u32);
          }
        }
        self.model.leads_v3.clear();
        if let Ok(leads) = m.get_leads_v3() {
          for l in leads.iter().take(2) {
            let x = l.get_x().ok().and_then(|v| if v.len() > 0 { Some(v.get(0)) } else { None }).unwrap_or(0.0);
            let y = l.get_y().ok().and_then(|v| if v.len() > 0 { Some(v.get(0)) } else { None }).unwrap_or(0.0);
            self.model.leads_v3.push((l.get_prob(), x, y));
          }
        }
        if let Ok(meta) = m.get_meta() {
          if let Ok(dp) = meta.get_disengage_predictions() {
            // Empty list fallback MUST be 1.0 (0% confidence), matching confidence_ball.py:45
            self.model.disengage_brake_max = dp
              .get_brake_disengage_probs()
              .ok()
              .filter(|l| l.len() > 0)
              .map(|l| (0..l.len()).map(|i| l.get(i)).fold(0.0f32, f32::max))
              .unwrap_or(1.0);
            self.model.disengage_steer_max = dp
              .get_steer_override_probs()
              .ok()
              .filter(|l| l.len() > 0)
              .map(|l| (0..l.len()).map(|i| l.get(i)).fold(0.0f32, f32::max))
              .unwrap_or(1.0);
          }
          if let Ok(ds) = meta.get_desire_state() {
            self.model.desire_state = (0..ds.len()).map(|i| ds.get(i)).collect();
          }
        }
      }
      event::DriverMonitoringState(Ok(dm)) => {
        self.dm.valid = valid;
        self.dm.active_vision = matches!(
          dm.get_active_policy(),
          Ok(log_capnp::driver_monitoring_state::MonitoringPolicy::Vision)
        );
        self.dm.is_rhd = dm.get_is_r_h_d();
        self.dm.alert_level = dm.get_alert_level().map(|l| l as u16).unwrap_or(0);
        if let Ok(vp) = dm.get_vision_policy_state() {
          self.dm.face_detected = vp.get_face_detected();
          self.dm.awareness_pct = vp.get_awareness_percent() as f32;
          if let Ok(pose) = vp.get_pose() {
            self.dm.pitch = pose.get_pitch();
            self.dm.yaw = pose.get_yaw();
          }
        }
      }
      event::DriverStateV2(Ok(ds2)) => {
        let dd = if self.dm.is_rhd {
          ds2.get_right_driver_data()
        } else {
          ds2.get_left_driver_data()
        };
        if let Ok(d) = dd {
          if let Ok(fp) = d.get_face_position() {
            if fp.len() >= 2 {
              self.dm.face_pos = [fp.get(0), fp.get(1)];
            }
          }
          if let Ok(fstd) = d.get_face_orientation_std() {
            for i in 0..3.min(fstd.len() as usize) {
              self.dm.face_orientation_std[i] = fstd.get(i as u32);
            }
          }
          self.dm.left_eye_prob = d.get_left_eye_prob();
          self.dm.right_eye_prob = d.get_right_eye_prob();
          self.dm.left_blink_prob = d.get_left_blink_prob();
          self.dm.right_blink_prob = d.get_right_blink_prob();
          self.dm.sunglasses_prob = d.get_sunglasses_prob();
          self.dm.phone_prob = d.get_phone_prob();
        }
      }
      event::WideRoadCameraState(Ok(wc)) => {
        self.wide_cam_valid = valid;
        self.wide_exposure_pct = wc.get_exposure_val_percent();
      }
      event::NarrowRoadCameraState(Ok(nc)) => {
        if let Ok(s) = nc.get_sensor() {
          self.narrow_sensor = s as u16;
        }
      }
      event::NavInstruction(Ok(ni)) => {
        self.nav.alive = true;
        self.nav.valid = valid;
        self.nav.maneuver_type = ni.get_maneuver_type().ok().and_then(|t| t.to_str().ok()).unwrap_or("").to_string();
        self.nav.maneuver_modifier = ni.get_maneuver_modifier().ok().and_then(|t| t.to_str().ok()).unwrap_or("").to_string();
        self.nav.maneuver_distance = ni.get_maneuver_distance();
        self.nav.time_remaining = ni.get_time_remaining();
        self.nav.distance_remaining = ni.get_distance_remaining();
        self.nav.primary_text = ni.get_maneuver_primary_text().ok().and_then(|t| t.to_str().ok()).unwrap_or("").to_string();
        self.nav.lanes.clear();
        if let Ok(lanes) = ni.get_lanes() {
          for lane in lanes.iter() {
            let dirs = lane
              .get_directions()
              .ok()
              .map(|dl| (0..dl.len()).filter_map(|i| dl.get(i).ok().map(|d| d as u16)).collect())
              .unwrap_or_default();
            let active_dir = lane.get_active_direction().map(|d| d as u16).unwrap_or(0);
            self.nav.lanes.push(NavLaneSnap {
              directions: dirs,
              active: lane.get_active(),
              active_direction: active_dir,
            });
          }
        }
      }
      event::GpsLocation(Ok(g)) | event::GpsLocationExternal(Ok(g)) => {
        if valid && g.get_has_fix() {
          self.gps_has_fix = true;
        }
      }
      event::MapdOut(Ok(mp)) => {
        self.mapd.alive = true;
        self.mapd.tile_loaded = mp.get_tile_loaded();
        self.mapd.speed_limit = mp.get_speed_limit();
        self.mapd.next_speed_limit = mp.get_next_speed_limit();
        self.mapd.next_speed_limit_dist = mp.get_next_speed_limit_distance();
        self.mapd.curve_speed = mp.get_map_curve_speed();
        let rn = mp.get_road_name().ok().and_then(|t| t.to_str().ok()).unwrap_or("");
        let wn = mp.get_way_name().ok().and_then(|t| t.to_str().ok()).unwrap_or("");
        self.mapd.road_name = if !rn.is_empty() { rn.to_string() } else { wn.to_string() };
      }
      event::NixpilotVasmState(Ok(vs)) => {
        let act = vs.get_active();
        self.vasm_left = act && vs.get_left_warning();
        self.vasm_right = act && vs.get_right_warning();
      }
      event::NixpilotVisionSigns(Ok(vs)) => {
        let act = vs.get_active();
        self.cam_speed_limit_mps = if act && vs.get_speed_limit_valid() {
          vs.get_speed_limit_mps()
        } else {
          0.0
        };
        self.stop_sign_detected = act && vs.get_stop_sign_detected();
      }
      _ => {}
    }
  }

  fn update_brightness_and_wake(&mut self, dt: f32) {
    let timeout = self
      .interactive_timeout_override
      .unwrap_or(if self.ignition { 5.0 } else { 30.0 });
    let timed_out = (self.now - self.last_interaction) >= timeout;
    let should_wake = self.ignition || !timed_out;
    if timed_out && self.awake && !self.ignition {
      self.interactive_timed_out = true;
    } else if timed_out && self.ignition && (self.now - self.last_interaction) < timeout + dt as f64 * 2.0 {
      self.interactive_timed_out = true;
    }
    if should_wake != self.awake {
      self.awake = should_wake;
      self.backlight.set_power(self.awake);
      if !self.awake {
        self.backlight.set_brightness_percent(0.0);
        return;
      }
      self.refresh_params();
    }
    if !self.awake {
      return;
    }

    // Exact CIE 1931 lightness curve matching `ui_state.py:372-385`:
    // 65% offroad or when wideRoadCameraState is stale/invalid; cubic curve mapped to [18, 100] onroad.
    let wide_ok = self.wide_cam_valid && self.topic_alive("wideRoadCameraState", 2.0);
    let target = if !self.started || !wide_ok {
      65.0
    } else {
      let light = (100.0 - self.wide_exposure_pct).clamp(0.0, 100.0);
      let cie = if light <= 8.0 {
        light / 903.3
      } else {
        ((light + 16.0) / 116.0).powi(3)
      };
      (cie * 82.0 + 18.0).clamp(18.0, 100.0)
    };
    let alpha = (dt / (10.0 + dt)).clamp(0.0, 1.0);
    self.brightness_filtered += alpha * (target - self.brightness_filtered);

    // Clamp hardware backlight at 30% and dim screen below 30% (matches ui_state.py)
    let hw = self.brightness_filtered.max(30.0);
    self.screen_dim_alpha = if self.brightness_filtered < 30.0 {
      (1.0 - self.brightness_filtered / 30.0).clamp(0.0, 0.4)
    } else {
      0.0
    };
    self.backlight.set_power(true);
    self.backlight.set_brightness_percent(hw);
  }

  pub fn publish_ui_debug(&mut self, cpu_ms: f64, frame_ms: f64) {
    let Some(sock) = self.pub_ui_debug.as_mut() else {
      return;
    };
    let mut msg = Builder::new_default();
    {
      let mut ev = msg.init_root::<event::Builder<'_>>();
      ev.set_log_mono_time(clock_boottime_ns());
      ev.set_valid(true);
      let mut dbg = ev.init_ui_debug();
      dbg.set_cpu_time_millis(cpu_ms as f32);
      dbg.set_frame_time_millis(frame_ms as f32);
    }
    let mut out = Vec::with_capacity(128);
    if serialize::write_message(&mut out, &msg).is_ok() {
      let _ = sock.send(&out);
    }
  }

  pub fn publish_bookmark(&mut self) {
    let ts = clock_boottime_ns();
    if let Some(sock) = self.pub_bookmark.as_mut() {
      let mut msg = Builder::new_default();
      {
        let mut ev = msg.init_root::<event::Builder<'_>>();
        ev.set_log_mono_time(ts);
        ev.set_valid(true);
        let _ = ev.init_bookmark_button();
      }
      let mut out = Vec::with_capacity(64);
      if serialize::write_message(&mut out, &msg).is_ok() {
        let _ = sock.send(&out);
      }
    }
    if let Some(sock) = self.pub_user_bookmark.as_mut() {
      let mut msg = Builder::new_default();
      {
        let mut ev = msg.init_root::<event::Builder<'_>>();
        ev.set_log_mono_time(ts);
        ev.set_valid(true);
        let _ = ev.init_user_bookmark();
      }
      let mut out = Vec::with_capacity(64);
      if serialize::write_message(&mut out, &msg).is_ok() {
        let _ = sock.send(&out);
      }
    }
  }
}

/// Parse `/dev/shm/nixpilot-live-switch-armed` written by `scripts/deploy-device --wait-disengaged`.
/// Format (key=value lines):
///   `state=armed|switching|done|failed`
///   `profile=<name>`
///   `detail=<human hint>`
///   `nav_saved=0|1`
///   `total=<total_wait_secs>`
///   `expires=<unix_epoch_s>`
pub(crate) fn parse_live_switch_banner(raw: &str, now_unix: u64) -> Option<LiveSwitchBanner> {
  let mut state = "";
  let mut profile = "";
  let mut detail = "";
  let mut nav_saved = false;
  let mut total: u64 = 0;
  let mut expires: u64 = 0;
  for line in raw.lines() {
    if let Some((k, v)) = line.split_once('=') {
      match k.trim() {
        "state" => state = v.trim(),
        "profile" => profile = v.trim(),
        "detail" => detail = v.trim(),
        "nav_saved" => nav_saved = matches!(v.trim(), "1" | "true" | "yes"),
        "total" => total = v.trim().parse().unwrap_or(0),
        "expires" => expires = v.trim().parse().unwrap_or(0),
        _ => {}
      }
    }
  }
  if expires <= now_unix {
    return None;
  }
  let rem = expires.saturating_sub(now_unix);
  let phase = match state {
    "armed" => LiveSwitchPhase::Armed,
    "switching" => LiveSwitchPhase::Switching,
    "done" => LiveSwitchPhase::Done,
    "failed" => LiveSwitchPhase::Failed,
    _ => return None,
  };
  let default_detail = match phase {
    LiveSwitchPhase::Armed => "Turn Main CC OFF",
    LiveSwitchPhase::Switching => "Keep Main CC OFF",
    LiveSwitchPhase::Done => {
      if nav_saved {
        "Nav route restored"
      } else if !profile.is_empty() {
        profile
      } else {
        "Update active"
      }
    }
    LiveSwitchPhase::Failed => "Switch aborted",
  };
  Some(LiveSwitchBanner {
    phase,
    profile: profile.to_string(),
    detail: if detail.is_empty() {
      default_detail.to_string()
    } else {
      detail.to_string()
    },
    remaining_secs: rem,
    total_secs: total.max(rem).max(1),
    nav_saved,
  })
}

fn read_live_switch_banner() -> Option<LiveSwitchBanner> {
  let raw = std::fs::read_to_string("/dev/shm/nixpilot-live-switch-armed").ok()?;
  let now_unix = std::time::SystemTime::now()
    .duration_since(std::time::UNIX_EPOCH)
    .ok()?
    .as_secs();
  parse_live_switch_banner(&raw, now_unix)
}

#[cfg(test)]
mod tests {
  use super::*;

  fn build_event<F: FnOnce(event::Builder<'_>)>(valid: bool, f: F) -> Vec<u8> {
    let mut msg = Builder::new_default();
    {
      let mut ev = msg.init_root::<event::Builder<'_>>();
      ev.set_valid(valid);
      f(ev);
    }
    let mut out = Vec::new();
    serialize::write_message(&mut out, &msg).expect("serialize event");
    out
  }

  #[test]
  fn decode_device_state_and_panda_ignition_gating() {
    let mut st = UiState::new_headless(10.0);

    // deviceState.started=true without ignition must NOT start onroad
    let ds_started = build_event(true, |ev| {
      let mut ds = ev.init_device_state();
      ds.set_started(true);
      ds.set_network_type(log_capnp::device_state::NetworkType::Wifi);
      ds.set_network_strength(log_capnp::device_state::NetworkStrength::Good);
    });
    st.inject_event("deviceState", &ds_started);
    assert!(!st.started, "started must stay false when ignition is false");
    assert_eq!(st.net_type, NetType::Wifi);
    assert!(st.net_strength >= 3);

    // Turning on ignition + receiving deviceState.started=true enters onroad
    let ps_ign = build_event(true, |ev| {
      let mut ps = ev.init_panda_states(1);
      let mut p = ps.reborrow().get(0);
      p.set_panda_type(log_capnp::panda_state::PandaType::Tres);
      p.set_ignition_line(true);
    });
    st.inject_event("pandaStates", &ps_ign);
    assert!(st.ignition);
    assert!(st.panda_known);

    st.inject_event("deviceState", &ds_started);
    assert!(st.started, "started must be true when both deviceState.started and ignition are true");
    assert_eq!(st.started_time, 10.0);

    // Engage openpilot + set an alert
    let ss_eng = build_event(true, |ev| {
      let mut ss = ev.init_selfdrive_state();
      ss.set_enabled(true);
      ss.set_engageable(true);
      ss.set_state(log_capnp::selfdrive_state::OpenpilotState::Enabled);
      ss.set_alert_size(log_capnp::selfdrive_state::AlertSize::Small);
      ss.set_alert_text1("Steering Temporarily Unavailable");
      ss.set_alert_type("steerTempUnavailable/normal");
    });
    st.inject_event("selfdriveState", &ss_eng);
    assert!(st.engaged);
    assert_eq!(st.status, UiStatus::Engaged);
    assert!(st.alert.is_some());

    // Dropping ignition immediately transitions offroad and clears engagement + alerts
    let ps_off = build_event(true, |ev| {
      let mut ps = ev.init_panda_states(1);
      let mut p = ps.reborrow().get(0);
      p.set_panda_type(log_capnp::panda_state::PandaType::Tres);
      p.set_ignition_line(false);
      p.set_ignition_can(false);
    });
    st.inject_event("pandaStates", &ps_off);
    assert!(!st.ignition);
    assert!(!st.started);
    assert!(!st.engaged);
    assert_eq!(st.status, UiStatus::Disengaged);
    assert!(st.alert.is_none());
  }

  #[test]
  fn decode_extrinsics_calibration_and_model_v2() {
    let mut st = UiState::new_headless(20.0);

    let cal_bytes = build_event(true, |ev| {
      let mut cal = ev.init_extrinsics_calibration();
      cal.set_cal_status(log_capnp::extrinsics_calibration::Status::Calibrated);
      let mut rpy = cal.reborrow().init_rpy_calib(3);
      rpy.set(0, 0.001);
      rpy.set(1, 0.0866);
      rpy.set(2, -0.0053);
      let mut we = cal.reborrow().init_wide_from_device_euler(3);
      we.set(0, 0.0);
      we.set(1, -0.0101);
      we.set(2, -0.0290);
      let mut h = cal.init_height(1);
      h.set(0, 1.38);
    });
    st.inject_event("extrinsicsCalibration", &cal_bytes);
    assert!(st.calibrated);
    assert!((st.rpy_calib[1] - 0.0866).abs() < 1e-6);
    assert!((st.wide_from_device_euler[2] - (-0.0290)).abs() < 1e-6);
    assert!((st.calib_height - 1.38).abs() < 1e-6);

    let model_bytes = build_event(true, |ev| {
      let mut m = ev.init_model_v2();
      m.set_big(true);
      {
        let mut pos = m.reborrow().init_position();
        let mut xs = pos.reborrow().init_x(3);
        xs.set(0, 0.0);
        xs.set(1, 10.0);
        xs.set(2, 40.0);
        let mut ys = pos.reborrow().init_y(3);
        ys.set(0, 0.0);
        ys.set(1, 0.1);
        ys.set(2, 0.4);
        let mut zs = pos.reborrow().init_z(3);
        zs.set(0, 0.0);
        zs.set(1, 0.0);
        zs.set(2, 0.0);
        let mut ts = pos.init_t(3);
        ts.set(0, 0.0);
        ts.set(1, 1.0);
        ts.set(2, 4.0);
      }
      {
        let vel = m.reborrow().init_velocity();
        let mut vx = vel.init_x(3);
        vx.set(0, 25.0);
        vx.set(1, 25.0);
        vx.set(2, 25.0);
      }
      {
        let ori = m.reborrow().init_orientation_rate();
        let mut oz = ori.init_z(3);
        oz.set(0, 0.50); // t=0.0 ignored (<0.2s)
        oz.set(1, 0.05); // k=0.002
        oz.set(2, -0.15); // k=0.006 -> peak
      }
      {
        let mut lls = m.reborrow().init_lane_lines(4);
        let mut ll1 = lls.reborrow().get(1);
        let mut xs = ll1.reborrow().init_x(2);
        xs.set(0, 5.0);
        xs.set(1, 30.0);
        let mut ys = ll1.reborrow().init_y(2);
        ys.set(0, -1.7);
        ys.set(1, -1.7);
        let mut zs = ll1.init_z(2);
        zs.set(0, 1.38);
        zs.set(1, 1.38);
      }
      {
        let mut probs = m.reborrow().init_lane_line_probs(4);
        probs.set(1, 0.92);
        probs.set(2, 0.88);
      }
      {
        let mut meta = m.init_meta();
        let mut ds = meta.reborrow().init_desire_state(7);
        ds.set(1, 0.85); // turnLeft
        // Leave disengagePredictions lists empty to test 1.0 fallback (0% confidence)
        let _dp = meta.init_disengage_predictions();
      }
    });
    st.inject_event("modelV2", &model_bytes);
    assert!(st.model.updated);
    assert!(st.model.big);
    assert_eq!(st.model.path_x, vec![0.0, 10.0, 40.0]);
    assert_eq!(st.model.lane_lines[1].len(), 2);
    assert!((st.model.lane_lines[1][0].2 - 1.38).abs() < 1e-6);
    assert!((st.model.lane_line_probs[1] - 0.92).abs() < 1e-6);
    assert!((st.model.desire_state[1] - 0.85).abs() < 1e-6);
    assert_eq!(st.model.disengage_brake_max, 1.0, "empty brake probs must fall back to 1.0");
    assert_eq!(st.model.disengage_steer_max, 1.0, "empty steer probs must fall back to 1.0");
    assert!(
      (st.model.vision_max_curvature - 0.006).abs() < 1e-5,
      "expected peak curvature 0.006 in 0.2..5.0s, got {}",
      st.model.vision_max_curvature
    );
  }

  #[test]
  fn decode_mapd_and_dsp_vision_and_expiry() {
    let mut st = UiState::new_headless(50.0);

    let mapd_bytes = build_event(true, |ev| {
      let mut mp = ev.init_mapd_out();
      mp.set_tile_loaded(true);
      mp.set_speed_limit(29.06); // 65 mph
      mp.set_next_speed_limit(20.12); // 45 mph
      mp.set_next_speed_limit_distance(120.0);
      mp.set_map_curve_speed(18.0);
      mp.set_road_name("I-280 N");
    });
    st.inject_event("mapdOut", &mapd_bytes);
    assert!(st.mapd.alive && st.mapd.tile_loaded);
    assert!((st.mapd.speed_limit - 29.06).abs() < 1e-3);
    assert_eq!(st.mapd.road_name, "I-280 N");

    let signs_bytes = build_event(true, |ev| {
      let mut vs = ev.init_nixpilot_vision_signs();
      vs.set_active(true);
      vs.set_speed_limit_valid(true);
      vs.set_speed_limit_mps(24.59); // 55 mph
      vs.set_stop_sign_detected(true);
    });
    st.inject_event("nixpilotVisionSigns", &signs_bytes);
    assert!((st.cam_speed_limit_mps - 24.59).abs() < 1e-3);
    assert!(st.stop_sign_detected);

    let vasm_bytes = build_event(true, |ev| {
      let mut va = ev.init_nixpilot_vasm_state();
      va.set_active(true);
      va.set_left_warning(true);
      va.set_right_warning(false);
    });
    st.inject_event("nixpilotVasmState", &vasm_bytes);
    assert!(st.vasm_left && !st.vasm_right);

    // At t = 51.8s (> 1.5s): V-ASM expires while vision signs & mapd stay alive
    st.expire_topics_and_brightness(51.8, 0.05);
    assert!(!st.vasm_left, "V-ASM must expire after 1.5s");
    assert!(st.stop_sign_detected, "vision signs must still be live at 1.8s");
    assert!(st.mapd.alive, "mapd must still be live at 1.8s");

    // At t = 52.2s (> 2.0s): vision signs expire while mapd stays alive
    st.expire_topics_and_brightness(52.2, 0.05);
    assert!(!st.stop_sign_detected && st.cam_speed_limit_mps == 0.0);
    assert!(st.mapd.alive);

    // At t = 53.0s (> 2.5s): mapd expires
    st.expire_topics_and_brightness(53.0, 0.05);
    assert!(!st.mapd.alive && !st.mapd.tile_loaded);
  }

  #[test]
  fn brightness_cie1931_curve_and_sleep() {
    let mut st = UiState::new_headless(0.0);
    st.started = true;
    st.ignition = true;

    // Bright outdoor scene (low exposure_val_percent = 5%) -> high brightness (~90-100%)
    let wc_bright = build_event(true, |ev| {
      let mut wc = ev.init_wide_road_camera_state();
      wc.set_exposure_val_percent(5.0);
    });
    for i in 1..=200 {
      st.now = i as f64 * 0.5;
      st.inject_event("wideRoadCameraState", &wc_bright);
      st.expire_topics_and_brightness(st.now, 0.5);
    }
    let bright_level = st.brightness_filtered;
    assert!(bright_level > 80.0 && bright_level <= 100.0, "bright={}", bright_level);
    assert_eq!(st.screen_dim_alpha, 0.0);

    // Dark night scene (high exposure_val_percent = 98%) -> low brightness (~18-22%) + screen dim
    let wc_dark = build_event(true, |ev| {
      let mut wc = ev.init_wide_road_camera_state();
      wc.set_exposure_val_percent(98.0);
    });
    for i in 201..=450 {
      st.now = i as f64 * 0.5;
      st.inject_event("wideRoadCameraState", &wc_dark);
      st.expire_topics_and_brightness(st.now, 0.5);
    }
    let dark_level = st.brightness_filtered;
    assert!(dark_level >= 18.0 && dark_level < 25.0, "dark={}", dark_level);
    assert!(st.screen_dim_alpha > 0.1, "below 30% must engage dim overlay: {}", st.screen_dim_alpha);

    // Ignition stays awake past 30s timeout; turning ignition off lets display sleep after 30s
    assert!(st.awake);
    st.ignition = false;
    st.started = false;
    st.last_interaction = st.now;
    st.expire_topics_and_brightness(st.now + 31.0, 0.5);
    assert!(!st.awake, "offroad display must sleep after 30s inactivity");
  }

  #[test]
  fn live_switch_armed_banner_parsing_and_expiry() {
    let raw_armed = "state=armed\nprofile=mainline-pix-sng-e2e\ndetail=Turn ACC & Main CC OFF\nnav_saved=1\ntotal=600\nexpires=2000\n";
    let a = parse_live_switch_banner(raw_armed, 1955).expect("armed banner must parse");
    assert_eq!(a.phase, LiveSwitchPhase::Armed);
    assert_eq!(a.detail, "Turn ACC & Main CC OFF");
    assert_eq!(a.remaining_secs, 45);
    assert_eq!(a.total_secs, 600);
    assert!(a.nav_saved);

    // Expired timestamp must auto-clear banner
    assert!(parse_live_switch_banner(raw_armed, 2000).is_none());
    assert!(parse_live_switch_banner(raw_armed, 2050).is_none());

    let raw_sw = "state=switching\nprofile=mainline-pix-sng-e2e\nnav_saved=1\nexpires=2025\n";
    let s = parse_live_switch_banner(raw_sw, 2005).expect("switching banner must parse");
    assert_eq!(s.phase, LiveSwitchPhase::Switching);
    assert_eq!(s.detail, "Keep Main CC OFF");
    assert_eq!(s.profile, "mainline-pix-sng-e2e");
    assert!(s.nav_saved);

    let raw_done = "state=done\nprofile=mainline-pix-sng-e2e\nnav_saved=1\nexpires=2010\n";
    let d = parse_live_switch_banner(raw_done, 2005).expect("done banner must parse");
    assert_eq!(d.phase, LiveSwitchPhase::Done);
    assert_eq!(d.detail, "Nav route restored");

    let raw_fail = "state=failed\ndetail=Restarting previous stack\nexpires=2010\n";
    let f = parse_live_switch_banner(raw_fail, 2005).expect("failed banner must parse");
    assert_eq!(f.phase, LiveSwitchPhase::Failed);
    assert_eq!(f.detail, "Restarting previous stack");
  }
}

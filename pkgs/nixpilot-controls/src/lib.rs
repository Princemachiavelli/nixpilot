//! Native compiled Rust 100 Hz control engine (`libnixpilot_controls.so`) for openpilot
//! `controlsd` / `fused_controlsd`, plus Camera-CAN VBLANK phase-lock loop (PLL) math.
//!
//! Zero external crate dependencies so it compiles cleanly in <2s for both x86_64 host
//! verification and aarch64 device builds. Implements bit-faithful parity with:
//! - `opendbc/car/vehicle_model.py` (`VehicleModel`)
//! - `openpilot/selfdrive/controls/lib/drive_helpers.py` (`clip_curvature`)
//! - `openpilot/selfdrive/controls/lib/latcontrol_angle.py` (`LatControlAngle` + saturation)
//! - `openpilot/selfdrive/controls/lib/longcontrol.py` (`LongControl` + PID)
//! - `openpilot/selfdrive/controls/controlsd.py` (Subaru Gen2 MADS + Early E2E + NaN guards)

use std::ffi::c_int;

const DT_CTRL: f64 = 0.01;
const ACCELERATION_DUE_TO_GRAVITY: f64 = 9.81;
const MPH_TO_MS: f64 = 0.44704;

// `drive_helpers.py` constants (matches Subaru low-speed taper patch)
const MIN_SPEED: f64 = 1.0;
const MAX_CURVATURE: f64 = 0.2;
const MAX_LATERAL_JERK: f64 = 5.0;
const MAX_LATERAL_ACCEL_NO_ROLL: f64 = 3.0;
const MAX_LATERAL_ACCEL_LOW_SPEED: f64 = 3.45;
const MAX_LATERAL_ACCEL_PANDA_SAFE: f64 = 3.55;
const LAT_ACCEL_TAPER_V_LOW: f64 = 15.65;
const LAT_ACCEL_TAPER_V_HIGH: f64 = 20.12;

// `latcontrol_angle.py` constants
const STEER_ANGLE_SATURATION_THRESHOLD: f64 = 2.5;

// `controlsd.py` MADS + Early E2E constants (overridable via ControlsConfig)
const DEFAULT_MADS_LOW_SPEED_BLINKER_MPH: f64 = 20.0;
const DEFAULT_MADS_OVERRIDE_TORQUE: f64 = 150.0;
const DEFAULT_MADS_OVERRIDE_ANGLE_DEG: f64 = 10.0;
const DEFAULT_MADS_OVERRIDE_BLINKER_ANGLE_DEG: f64 = 16.0;
const DEFAULT_MADS_OVERRIDE_FRAMES: u32 = 15;
const DEFAULT_MADS_ASSIST_OVERRIDE_ANGLE_DEG: f64 = 15.0;
const DEFAULT_MADS_ASSIST_OVERRIDE_FRAMES: u32 = 20;
const DEFAULT_MADS_EPS_STALL_ANGLE_DEG: f64 = 25.0;
const DEFAULT_MADS_EPS_STALL_FRAMES: u32 = 40;
const DEFAULT_MADS_MAX_ANGLE_PAUSE_DEG: f64 = 180.0;
const DEFAULT_MADS_E2E_MAX_ANGLE_PAUSE_DEG: f64 = 360.0;
const DEFAULT_MADS_E2E_STOP_SPEED_MS: f64 = 0.35;
const DEFAULT_MADS_E2E_RESUME_SPEED_MS: f64 = 0.4;
const DEFAULT_MADS_E2E_FAST_RESUME_FRAMES: u32 = 10;
const DEFAULT_MADS_E2E_RESUME_MAX_ERR_DEG: f64 = 15.0;
const DEFAULT_MADS_E2E_STALE_TURN_PROB: f64 = 0.25;
const DEFAULT_MADS_RESUME_MAX_ANGLE_DEG: f64 = 60.0;
const DEFAULT_MADS_RESUME_MAX_RATE_DEG: f64 = 40.0;
const DEFAULT_MADS_RESUME_FRAMES: u32 = 50;

pub const STEER_CONTROL_TORQUE: i32 = 0;
pub const STEER_CONTROL_ANGLE: i32 = 1;
pub const STEER_CONTROL_CURVATURE: i32 = 2;

pub const LONG_CTRL_OFF: i32 = 0;
pub const LONG_CTRL_PID: i32 = 1;
pub const LONG_CTRL_STOPPING: i32 = 2;

#[repr(C)]
#[derive(Clone, Copy, Debug)]
pub struct ControlsConfig {
  pub wheelbase: f64,
  pub center_to_front: f64,
  pub rotational_inertia_per_mass: f64,
  pub tire_stiffness_front_per_mass: f64,
  pub tire_stiffness_rear_per_mass: f64,
  pub steer_ratio: f64,
  pub min_steer_speed: f64,
  pub steer_limit_timer: f64,
  pub stop_accel: f64,
  pub steer_control_type: i32,
  pub alternative_experience: i32,
  pub steer_at_standstill: u8,
  pub use_steer_limited_by_safety: u8,
  pub openpilot_longitudinal: u8,
  pub early_e2e_nav: u8,
  pub long_ki_len: u32,
  pub long_ki_bp: [f64; 8],
  pub long_ki_v: [f64; 8],
  pub mads_override_torque: f64,
}

impl Default for ControlsConfig {
  fn default() -> Self {
    Self {
      wheelbase: 2.89,
      center_to_front: 1.445,
      rotational_inertia_per_mass: 2.0,
      tire_stiffness_front_per_mass: 50.0,
      tire_stiffness_rear_per_mass: 60.0,
      steer_ratio: 13.5,
      min_steer_speed: 0.0,
      steer_limit_timer: 0.4,
      stop_accel: -2.0,
      steer_control_type: STEER_CONTROL_ANGLE,
      alternative_experience: 4,
      steer_at_standstill: 1,
      use_steer_limited_by_safety: 1,
      openpilot_longitudinal: 0,
      early_e2e_nav: 1,
      long_ki_len: 1,
      long_ki_bp: [0.0; 8],
      long_ki_v: [0.0; 8],
      mads_override_torque: DEFAULT_MADS_OVERRIDE_TORQUE,
    }
  }
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct ControlsInput {
  // carState
  pub v_ego: f64,
  pub a_ego: f64,
  pub steering_angle_deg: f64,
  pub steering_rate_deg: f64,
  pub steering_torque: f64,
  pub steering_pressed: u8,
  pub standstill: u8,
  pub brake_pressed: u8,
  pub cruise_enabled: u8,
  pub cruise_standstill: u8,
  pub left_blinker: u8,
  pub right_blinker: u8,
  pub steer_fault_temporary: u8,
  pub steer_fault_permanent: u8,
  // vehicleParameters
  pub stiffness_factor: f64,
  pub steer_ratio: f64,
  pub angle_offset_deg: f64,
  pub roll: f64,
  // selfdriveState / onroadEvents / pandaStates
  pub sd_enabled: u8,
  pub sd_active: u8,
  pub override_longitudinal: u8,
  pub panda_controls_allowed: u8,
  // modelV2 / lateralManeuverPlan
  pub model_seen: u8,
  pub lat_maneuver_valid: u8,
  pub model_desired_curvature: f64,
  pub lat_maneuver_desired_curvature: f64,
  pub turn_prob: f64,
  // longitudinalPlan + pid accel limits
  pub long_a_target: f64,
  pub long_should_stop: u8,
  pub pid_accel_min: f64,
  pub pid_accel_max: f64,
  // carOutput
  pub car_output_seen: u8,
  pub car_output_steering_angle_deg: f64,
  pub car_output_torque: f64,
  pub steer_limited_by_safety: u8,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct ControlsOutput {
  pub enabled: u8,
  pub lat_active: u8,
  pub long_active: u8,
  pub curvature_limited: u8,
  pub saturated: u8,
  pub long_control_state: i32,
  pub curvature: f64,
  pub desired_curvature: f64,
  pub steering_angle_deg: f64,
  pub torque: f64,
  pub accel: f64,
  pub mads_lat_paused: u8,
  pub mads_override_latched: u8,
  pub mads_resume_frames: u32,
  pub mads_override_frames: u32,
  pub mads_assist_override_frames: u32,
  pub mads_stall_frames: u32,
  pub sat_time: f64,
  pub nonfinite_tripped: u8,
}

#[inline]
fn lerp_table(x: f64, bp: &[f64], vals: &[f64]) -> f64 {
  if bp.is_empty() || vals.is_empty() {
    return 0.0;
  }
  let n = bp.len().min(vals.len());
  if x <= bp[0] {
    return vals[0];
  }
  if x >= bp[n - 1] {
    return vals[n - 1];
  }
  for i in 0..n - 1 {
    if x <= bp[i + 1] {
      let span = bp[i + 1] - bp[i];
      if span <= 0.0 {
        return vals[i + 1];
      }
      let t = (x - bp[i]) / span;
      return vals[i] + t * (vals[i + 1] - vals[i]);
    }
  }
  vals[n - 1]
}

struct VehicleModel {
  l: f64,
  a_f: f64,
  a_r: f64,
  c_f_orig: f64,
  c_r_orig: f64,
  c_f: f64,
  c_r: f64,
  s_r: f64,
}

impl VehicleModel {
  fn new(cfg: &ControlsConfig) -> Self {
    let mut vm = Self {
      l: cfg.wheelbase,
      a_f: cfg.center_to_front,
      a_r: cfg.wheelbase - cfg.center_to_front,
      c_f_orig: cfg.tire_stiffness_front_per_mass,
      c_r_orig: cfg.tire_stiffness_rear_per_mass,
      c_f: cfg.tire_stiffness_front_per_mass,
      c_r: cfg.tire_stiffness_rear_per_mass,
      s_r: cfg.steer_ratio,
    };
    vm.update_params(1.0, cfg.steer_ratio);
    vm
  }

  #[inline]
  fn update_params(&mut self, stiffness_factor: f64, steer_ratio: f64) {
    self.c_f = stiffness_factor * self.c_f_orig;
    self.c_r = stiffness_factor * self.c_r_orig;
    self.s_r = steer_ratio;
  }

  #[inline]
  fn slip_factor(&self) -> f64 {
    (self.c_f * self.a_f - self.c_r * self.a_r) / (self.l * self.l * self.c_f * self.c_r)
  }

  #[inline]
  fn curvature_factor(&self, u: f64) -> f64 {
    let sf = self.slip_factor();
    1.0 / (1.0 - sf * u * u) / self.l
  }

  #[inline]
  fn roll_compensation(&self, roll: f64, u: f64) -> f64 {
    let sf = self.slip_factor();
    if sf.abs() < 1e-6 {
      0.0
    } else {
      (ACCELERATION_DUE_TO_GRAVITY * roll) / ((1.0 / sf) - u * u)
    }
  }

  #[inline]
  fn calc_curvature(&self, sa: f64, u: f64, roll: f64) -> f64 {
    (self.curvature_factor(u) * sa / self.s_r) + self.roll_compensation(roll, u)
  }

  #[inline]
  fn get_steer_from_curvature(&self, curv: f64, u: f64, roll: f64) -> f64 {
    (curv - self.roll_compensation(roll, u)) * self.s_r / self.curvature_factor(u)
  }
}

#[inline]
fn clip_curvature(v_ego_raw: f64, prev_curvature: f64, new_curvature: f64, roll: f64) -> (f64, bool) {
  let v_ego = v_ego_raw.max(MIN_SPEED);
  let max_curvature_rate = MAX_LATERAL_JERK / (v_ego * v_ego);
  let mut curv = new_curvature.clamp(
    prev_curvature - max_curvature_rate * DT_CTRL,
    prev_curvature + max_curvature_rate * DT_CTRL,
  );

  let base_lat_accel = if v_ego <= LAT_ACCEL_TAPER_V_LOW {
    MAX_LATERAL_ACCEL_LOW_SPEED
  } else if v_ego >= LAT_ACCEL_TAPER_V_HIGH {
    MAX_LATERAL_ACCEL_NO_ROLL
  } else {
    let t = (v_ego - LAT_ACCEL_TAPER_V_LOW) / (LAT_ACCEL_TAPER_V_HIGH - LAT_ACCEL_TAPER_V_LOW);
    MAX_LATERAL_ACCEL_LOW_SPEED + t * (MAX_LATERAL_ACCEL_NO_ROLL - MAX_LATERAL_ACCEL_LOW_SPEED)
  };
  let roll_comp = roll * ACCELERATION_DUE_TO_GRAVITY;
  let max_lat_accel = (MAX_LATERAL_ACCEL_NO_ROLL + roll_comp)
    .max((base_lat_accel + roll_comp).min(MAX_LATERAL_ACCEL_PANDA_SAFE));
  let min_lat_accel = (-MAX_LATERAL_ACCEL_NO_ROLL + roll_comp)
    .min((-base_lat_accel + roll_comp).max(-MAX_LATERAL_ACCEL_PANDA_SAFE));

  let inv_v2 = 1.0 / (v_ego * v_ego);
  let lo_a = min_lat_accel * inv_v2;
  let hi_a = max_lat_accel * inv_v2;
  let curv_a = curv.clamp(lo_a, hi_a);
  let limited_accel = curv_a != curv;
  curv = curv_a;

  let curv_m = curv.clamp(-MAX_CURVATURE, MAX_CURVATURE);
  let limited_max = curv_m != curv;
  (curv_m, limited_accel || limited_max)
}

pub struct ControlsEngine {
  cfg: ControlsConfig,
  vm: VehicleModel,
  curvature: f64,
  desired_curvature: f64,
  sat_time: f64,
  mads_lat_paused: bool,
  mads_resume_frames: u32,
  mads_override_frames: u32,
  mads_assist_override_frames: u32,
  mads_stall_frames: u32,
  mads_override_latched: bool,
  long_state: i32,
  long_i: f64,
  last_output_accel: f64,
}

impl ControlsEngine {
  pub fn new(cfg: ControlsConfig) -> Self {
    let vm = VehicleModel::new(&cfg);
    Self {
      cfg,
      vm,
      curvature: 0.0,
      desired_curvature: 0.0,
      sat_time: 0.0,
      mads_lat_paused: false,
      mads_resume_frames: 0,
      mads_override_frames: 0,
      mads_assist_override_frames: 0,
      mads_stall_frames: 0,
      mads_override_latched: false,
      long_state: LONG_CTRL_OFF,
      long_i: 0.0,
      last_output_accel: 0.0,
    }
  }

  fn check_saturation(&mut self, saturated: bool, v_ego: f64, steering_pressed: bool, curvature_limited: bool) -> bool {
    let sat_check_min_speed = if self.cfg.steer_control_type == STEER_CONTROL_ANGLE {
      5.0
    } else {
      10.0
    };
    if (saturated || curvature_limited) && v_ego > sat_check_min_speed && !steering_pressed {
      self.sat_time += DT_CTRL;
    } else {
      self.sat_time -= DT_CTRL;
    }
    self.sat_time = self.sat_time.clamp(0.0, self.cfg.steer_limit_timer);
    self.sat_time > (self.cfg.steer_limit_timer - 1e-3)
  }

  fn step_long(&mut self, active: bool, inp: &ControlsInput) -> f64 {
    let starting_cond = inp.long_should_stop == 0 && inp.cruise_standstill == 0 && inp.brake_pressed == 0;
    if !active {
      self.long_state = LONG_CTRL_OFF;
    } else {
      match self.long_state {
        LONG_CTRL_OFF => {
          self.long_state = if !starting_cond { LONG_CTRL_STOPPING } else { LONG_CTRL_PID };
        }
        LONG_CTRL_STOPPING => {
          if starting_cond {
            self.long_state = LONG_CTRL_PID;
          }
        }
        _ => {
          if inp.long_should_stop != 0 {
            self.long_state = LONG_CTRL_STOPPING;
          }
        }
      }
    }

    let output_accel = match self.long_state {
      LONG_CTRL_OFF => {
        self.long_i = 0.0;
        0.0
      }
      LONG_CTRL_STOPPING => {
        let mut out = self.last_output_accel;
        if out > self.cfg.stop_accel {
          out = out.min(0.0) - 1.0 * DT_CTRL;
        }
        self.long_i = 0.0;
        out
      }
      _ => {
        let err = inp.long_a_target - inp.a_ego;
        let ki_len = (self.cfg.long_ki_len as usize).min(8);
        let k_i = lerp_table(inp.v_ego, &self.cfg.long_ki_bp[..ki_len], &self.cfg.long_ki_v[..ki_len]);
        let i_new = self.long_i + err * k_i * DT_CTRL;
        let control = inp.long_a_target + i_new;
        let in_limits = (control >= inp.pid_accel_min || err > 0.0) && (control <= inp.pid_accel_max || err < 0.0);
        if in_limits {
          self.long_i = i_new;
        }
        inp.long_a_target + self.long_i
      }
    };
    self.last_output_accel = output_accel.clamp(inp.pid_accel_min, inp.pid_accel_max);
    self.last_output_accel
  }

  pub fn step(&mut self, inp: &ControlsInput) -> ControlsOutput {
    let mut out = ControlsOutput::default();

    // Update VehicleModel (guard NaN/tiny params)
    let x = if inp.stiffness_factor.is_finite() {
      inp.stiffness_factor.max(0.1)
    } else {
      1.0
    };
    let sr = if inp.steer_ratio.is_finite() {
      inp.steer_ratio.max(0.1)
    } else {
      self.cfg.steer_ratio.max(0.1)
    };
    self.vm.update_params(x, sr);

    let angle_offset = if inp.angle_offset_deg.is_finite() { inp.angle_offset_deg } else { 0.0 };
    let roll = if inp.roll.is_finite() { inp.roll } else { 0.0 };
    let v_ego = if inp.v_ego.is_finite() { inp.v_ego } else { 0.0 };
    let steer_deg = if inp.steering_angle_deg.is_finite() {
      inp.steering_angle_deg
    } else {
      0.0
    };

    let steer_rad = (steer_deg - angle_offset).to_radians();
    let cur_curv = -self.vm.calc_curvature(steer_rad, v_ego, roll);
    self.curvature = if cur_curv.is_finite() { cur_curv } else { 0.0 };

    let enabled = inp.sd_enabled != 0;
    let standstill = v_ego.abs() <= self.cfg.min_steer_speed.max(0.3) || inp.standstill != 0;
    let mut lat_active = inp.sd_active != 0
      && inp.steer_fault_temporary == 0
      && inp.steer_fault_permanent == 0
      && (!standstill || self.cfg.steer_at_standstill != 0);

    // Subaru Gen2 MADS + Early E2E state machine (exact match to controlsd.py:129-218)
    let mads_override_torque = if self.cfg.mads_override_torque > 0.0 {
      self.cfg.mads_override_torque
    } else {
      DEFAULT_MADS_OVERRIDE_TORQUE
    };
    if (self.cfg.alternative_experience & 4) != 0 {
      let early_e2e = self.cfg.early_e2e_nav != 0;
      let blinker_on = (inp.left_blinker != 0) != (inp.right_blinker != 0);
      let low_speed_blinker = !early_e2e && blinker_on && v_ego < DEFAULT_MADS_LOW_SPEED_BLINKER_MPH * MPH_TO_MS;
      let panda_allowed = inp.panda_controls_allowed != 0;
      let turn_prob = if inp.model_seen != 0 && inp.turn_prob.is_finite() {
        inp.turn_prob
      } else {
        0.0
      };
      let e2e_turn_active = early_e2e
        && (turn_prob >= DEFAULT_MADS_E2E_STALE_TURN_PROB
          || (blinker_on && v_ego < DEFAULT_MADS_LOW_SPEED_BLINKER_MPH * MPH_TO_MS));

      let mut opposing_override = false;
      let mut assist_override = false;
      let mut eps_stall = false;
      if lat_active
        && !self.mads_lat_paused
        && panda_allowed
        && self.cfg.steer_control_type == STEER_CONTROL_ANGLE
        && inp.car_output_seen != 0
      {
        let angle_err = inp.car_output_steering_angle_deg - steer_deg;
        let err_thresh = if blinker_on {
          DEFAULT_MADS_OVERRIDE_BLINKER_ANGLE_DEG
        } else {
          DEFAULT_MADS_OVERRIDE_ANGLE_DEG
        };
        if (inp.steering_torque * angle_err < 0.0)
          && inp.steering_torque.abs() > mads_override_torque
          && angle_err.abs() > err_thresh
        {
          self.mads_override_frames += 1;
        } else {
          self.mads_override_frames = 0;
        }
        opposing_override = self.mads_override_frames >= DEFAULT_MADS_OVERRIDE_FRAMES;

        if inp.steering_pressed != 0
          && inp.steering_torque.abs() > mads_override_torque
          && angle_err.abs() > DEFAULT_MADS_ASSIST_OVERRIDE_ANGLE_DEG
        {
          self.mads_assist_override_frames += 1;
        } else {
          self.mads_assist_override_frames = 0;
        }
        assist_override = self.mads_assist_override_frames >= DEFAULT_MADS_ASSIST_OVERRIDE_FRAMES;

        if !e2e_turn_active && angle_err.abs() > DEFAULT_MADS_EPS_STALL_ANGLE_DEG {
          self.mads_stall_frames += 1;
        } else {
          self.mads_stall_frames = 0;
        }
        eps_stall = self.mads_stall_frames >= DEFAULT_MADS_EPS_STALL_FRAMES;
      } else {
        self.mads_override_frames = 0;
        self.mads_assist_override_frames = 0;
        self.mads_stall_frames = 0;
      }

      let max_angle_pause = if e2e_turn_active {
        DEFAULT_MADS_E2E_MAX_ANGLE_PAUSE_DEG
      } else {
        DEFAULT_MADS_MAX_ANGLE_PAUSE_DEG
      };
      let excess_angle = steer_deg.abs() > max_angle_pause;
      let cruise_on = inp.cruise_enabled != 0;
      let low_speed_pause = if early_e2e {
        !cruise_on && (inp.standstill != 0 || v_ego < DEFAULT_MADS_E2E_STOP_SPEED_MS)
      } else {
        !cruise_on && v_ego < 1.5
      };

      let enter_pause =
        low_speed_blinker || opposing_override || assist_override || eps_stall || excess_angle || low_speed_pause;
      if !lat_active || !panda_allowed || enter_pause {
        self.mads_lat_paused = true;
        self.mads_resume_frames = 0;
        self.mads_override_frames = 0;
        self.mads_assist_override_frames = 0;
        self.mads_stall_frames = 0;
        if opposing_override || assist_override || eps_stall || excess_angle {
          self.mads_override_latched = true;
        }
      } else if self.mads_lat_paused {
        let (safe_to_resume, resume_req) = if early_e2e && !self.mads_override_latched {
          (
            inp.steering_pressed == 0 && (cruise_on || (inp.standstill == 0 && v_ego >= DEFAULT_MADS_E2E_RESUME_SPEED_MS)),
            DEFAULT_MADS_E2E_FAST_RESUME_FRAMES,
          )
        } else {
          let mut stale_turn_desire = false;
          if early_e2e && self.mads_override_latched && inp.model_seen != 0 && turn_prob >= DEFAULT_MADS_E2E_STALE_TURN_PROB
          {
            let mc = if inp.model_desired_curvature.is_finite() {
              inp.model_desired_curvature
            } else {
              0.0
            };
            let model_angle = self.vm.get_steer_from_curvature(-mc, v_ego, roll).to_degrees() + angle_offset;
            stale_turn_desire = (model_angle - steer_deg).abs() > DEFAULT_MADS_E2E_RESUME_MAX_ERR_DEG;
          }
          (
            inp.steering_pressed == 0
              && !stale_turn_desire
              && steer_deg.abs() < DEFAULT_MADS_RESUME_MAX_ANGLE_DEG
              && inp.steering_rate_deg.abs() < DEFAULT_MADS_RESUME_MAX_RATE_DEG
              && (cruise_on || v_ego >= 2.0),
            DEFAULT_MADS_RESUME_FRAMES,
          )
        };
        if safe_to_resume {
          self.mads_resume_frames += 1;
          if self.mads_resume_frames >= resume_req {
            self.mads_lat_paused = false;
            self.mads_override_latched = false;
          }
        } else {
          self.mads_resume_frames = 0;
        }
      }
      lat_active = lat_active && panda_allowed && !self.mads_lat_paused;
    }

    let long_active = enabled && inp.override_longitudinal == 0 && self.cfg.openpilot_longitudinal != 0;

    if !lat_active {
      self.sat_time = 0.0;
    }
    let accel = self.step_long(long_active, inp);

    // Desired curvature + non-finite guard
    let raw_desired = if lat_active {
      if inp.lat_maneuver_valid != 0 {
        inp.lat_maneuver_desired_curvature
      } else {
        inp.model_desired_curvature
      }
    } else {
      self.curvature
    };

    let mut nonfinite = false;
    let safe_desired = if raw_desired.is_finite() {
      raw_desired
    } else {
      nonfinite = true;
      lat_active = false;
      self.curvature
    };

    let prev_des = if self.desired_curvature.is_finite() {
      self.desired_curvature
    } else {
      self.curvature
    };
    let (clipped_curv, curvature_limited) = clip_curvature(v_ego, prev_des, safe_desired, roll);
    self.desired_curvature = if clipped_curv.is_finite() { clipped_curv } else { self.curvature };

    // LatControlAngle (primary path for Subaru Global Gen2)
    let mut angle_des = if !lat_active {
      steer_deg
    } else {
      self.vm.get_steer_from_curvature(-self.desired_curvature, v_ego, roll).to_degrees() + angle_offset
    };

    if !angle_des.is_finite() {
      nonfinite = true;
      lat_active = false;
      angle_des = steer_deg;
    }

    let angle_sat = if self.cfg.use_steer_limited_by_safety != 0 {
      inp.steer_limited_by_safety != 0
    } else {
      (angle_des - steer_deg).abs() > STEER_ANGLE_SATURATION_THRESHOLD
    };
    let saturated = self.check_saturation(angle_sat, v_ego, inp.steering_pressed != 0, curvature_limited);

    out.enabled = enabled as u8;
    out.lat_active = lat_active as u8;
    out.long_active = long_active as u8;
    out.curvature_limited = curvature_limited as u8;
    out.saturated = saturated as u8;
    out.long_control_state = self.long_state;
    out.curvature = self.curvature;
    out.desired_curvature = self.desired_curvature;
    out.steering_angle_deg = angle_des;
    out.torque = 0.0;
    out.accel = if accel.is_finite() { accel } else { 0.0 };
    out.mads_lat_paused = self.mads_lat_paused as u8;
    out.mads_override_latched = self.mads_override_latched as u8;
    out.mads_resume_frames = self.mads_resume_frames;
    out.mads_override_frames = self.mads_override_frames;
    out.mads_assist_override_frames = self.mads_assist_override_frames;
    out.mads_stall_frames = self.mads_stall_frames;
    out.sat_time = self.sat_time;
    out.nonfinite_tripped = nonfinite as u8;
    out
  }
}

#[no_mangle]
pub extern "C" fn nixpilot_controls_new(cfg: *const ControlsConfig) -> *mut ControlsEngine {
  if cfg.is_null() {
    return std::ptr::null_mut();
  }
  let c = unsafe { *cfg };
  Box::into_raw(Box::new(ControlsEngine::new(c)))
}

#[no_mangle]
pub extern "C" fn nixpilot_controls_free(ptr: *mut ControlsEngine) {
  if !ptr.is_null() {
    unsafe {
      drop(Box::from_raw(ptr));
    }
  }
}

#[no_mangle]
pub extern "C" fn nixpilot_controls_step(
  ptr: *mut ControlsEngine,
  inp: *const ControlsInput,
  out: *mut ControlsOutput,
) -> c_int {
  if ptr.is_null() || inp.is_null() || out.is_null() {
    return -1;
  }
  let eng = unsafe { &mut *ptr };
  let res = eng.step(unsafe { &*inp });
  unsafe {
    *out = res;
  }
  0
}

/// Camera-CAN VBLANK phase-lock loop (Fix 3 reference math, shared between C++ camerad and offline A/B tests).
/// Computes the signed VTS offset in sensor lines (`[-max_pull_neg, +max_pull_pos]`) so that
/// `(eof_ns + model_lat_ns)` lands `target_lead_ns` before a `can_period_ns` tick (e.g. 20 ms 50 Hz LKAS slot).
#[repr(C)]
#[derive(Clone, Copy, Debug)]
pub struct CamCanPllState {
  pub integral_ns: f64,
  pub last_phase_err_ns: f64,
  pub locked_frames: u32,
}

impl Default for CamCanPllState {
  fn default() -> Self {
    Self {
      integral_ns: 0.0,
      last_phase_err_ns: 0.0,
      locked_frames: 0,
    }
  }
}

#[no_mangle]
pub extern "C" fn nixpilot_cam_pll_step(
  st: *mut CamCanPllState,
  eof_ns: i64,
  can_tick_ns: i64,
  model_lat_ns: i64,
  can_period_ns: i64,
  target_lead_ns: i64,
  line_ns: f64,
  cur_exp_lines: i32,
  vts_default: i32,
  vts_min: i32,
  vts_max: i32,
  exp_margin: i32,
) -> i32 {
  if st.is_null() || can_period_ns <= 0 || line_ns <= 0.0 {
    return 0;
  }
  let s = unsafe { &mut *st };
  // Predicted modelV2 arrival time relative to the nearest CAN grid tick.
  // Desired: pred_model_ns == can_grid - target_lead_ns -> delta = (pred_model_ns + target_lead_ns - can_tick_ns) mod P
  // If delta > 0 (arriving late by delta), wait_next = P - delta; pulling forward (shorten) needs -delta,
  // pulling backward (lengthen) needs +(P - delta).
  let pred_model_ns = eof_ns + model_lat_ns;
  let raw = (pred_model_ns + target_lead_ns - can_tick_ns).rem_euclid(can_period_ns);
  // Signed phase error in [-P/2, +P/2): positive means we should LENGTHEN VTS (delay next frame) to align.
  let err_pos = can_period_ns - raw; // >= 0: lengthening needed to reach next slot
  let err_neg = -raw;                // <= 0: shortening needed to reach previous slot

  // Minimum safe VTS respects current exposure + sensor margin (never clip night exposure!)
  let safe_vts_min = vts_min.max(cur_exp_lines + exp_margin);
  let can_shorten = safe_vts_min < vts_default;

  let err_ns = if !can_shorten {
    // At max night exposure: only lengthen VTS (wraps cleanly across periodic CAN grid!)
    if raw <= 500_000 { 0.0 } else { err_pos as f64 }
  } else if err_pos <= raw {
    err_pos as f64
  } else {
    err_neg as f64
  };

  s.last_phase_err_ns = err_ns;
  if err_ns.abs() <= 750_000.0 {
    s.locked_frames = s.locked_frames.saturating_add(1);
  } else {
    s.locked_frames = 0;
  }

  // Deadband +-0.35 ms avoids hunting once locked
  let ctrl_ns = if err_ns.abs() < 350_000.0 {
    s.integral_ns *= 0.9;
    0.0
  } else {
    // Gentle PI: Kp = 0.25, Ki = 0.015, clamped integral to +/-200 us (handles oscillator clock drift)
    s.integral_ns = (s.integral_ns + err_ns * 0.015).clamp(-200_000.0, 200_000.0);
    0.25 * err_ns + s.integral_ns
  };

  let delta_lines = (ctrl_ns / line_ns).round() as i32;
  let target_vts = (vts_default + delta_lines).clamp(safe_vts_min, vts_max);
  target_vts - vts_default
}

#[cfg(test)]
mod tests {
  use super::*;

  #[test]
  fn vehicle_model_roundtrip_and_clip_curvature() {
    let cfg = ControlsConfig::default();
    let vm = VehicleModel::new(&cfg);
    let curv = vm.calc_curvature(0.15, 25.0, 0.02);
    let sa = vm.get_steer_from_curvature(curv, 25.0, 0.02);
    assert!((sa - 0.15).abs() < 1e-12);

    // Rate limit at 25 m/s: max_rate = 5 / 625 = 0.008 rad/m/s -> 0.00008 per 10ms tick
    let (c1, lim1) = clip_curvature(25.0, 0.0, 0.01, 0.0);
    assert!((c1 - 0.00008).abs() < 1e-12);
    assert!(!lim1);

    // Accel limit at 25 m/s (> 20.12 m/s): 3.0 / 625 = 0.0048
    let (c2, lim2) = clip_curvature(25.0, 0.0048, 0.01, 0.0);
    assert!((c2 - 0.0048).abs() < 1e-12);
    assert!(lim2);
  }

  #[test]
  fn mads_override_and_nan_safety() {
    let cfg = ControlsConfig::default();
    let mut eng = ControlsEngine::new(cfg);

    let mut inp = ControlsInput {
      v_ego: 20.0,
      steering_angle_deg: 2.0,
      stiffness_factor: 1.0,
      steer_ratio: 13.5,
      sd_enabled: 1,
      sd_active: 1,
      panda_controls_allowed: 1,
      model_seen: 1,
      model_desired_curvature: 0.001,
      car_output_seen: 1,
      car_output_steering_angle_deg: 2.0,
      ..Default::default()
    };

    let out = eng.step(&inp);
    assert_eq!(out.lat_active, 1);
    assert_eq!(out.mads_lat_paused, 0);
    assert!(out.steering_angle_deg.is_finite());

    // Opposing override for 15 frames pauses and latches MADS
    inp.car_output_steering_angle_deg = 20.0; // angle_err = +18 deg
    inp.steering_torque = -200.0;             // opposing torque
    let mut last = out;
    for _ in 0..15 {
      last = eng.step(&inp);
    }
    assert_eq!(last.mads_lat_paused, 1);
    assert_eq!(last.mads_override_latched, 1);
    assert_eq!(last.lat_active, 0);

    // NaN desired curvature must never produce NaN output and drops lat_active safely
    let mut eng2 = ControlsEngine::new(cfg);
    inp.car_output_steering_angle_deg = 2.0;
    inp.steering_torque = 0.0;
    inp.model_desired_curvature = f64::NAN;
    let nan_out = eng2.step(&inp);
    assert_eq!(nan_out.nonfinite_tripped, 1);
    assert_eq!(nan_out.lat_active, 0);
    assert!(nan_out.steering_angle_deg.is_finite());
    assert!((nan_out.steering_angle_deg - inp.steering_angle_deg).abs() < 1e-12);
  }

  #[test]
  fn cam_can_pll_converges_day_and_night() {
    // 20 Hz camera (50 ms) is an exact 5x multiple of the 100 Hz CAN/carState grid (10 ms).
    let period_ns = 10_000_000i64;
    let target_lead = 1_500_000i64; // land 1.5 ms before 100 Hz carState tick
    let line_ns = 50_000_000.0 / 2360.0;
    let model_lat = 34_400_000i64;

    for &(exp_lines, init_offset_ns) in &[(300i32, 4_800_000i64), (2352i32, 4_800_000i64), (300i32, 8_900_000i64)] {
      let mut st = CamCanPllState::default();
      let mut eof_ns = init_offset_ns;
      let mut final_wait_ms = 0.0;
      for _ in 0..40 {
        let delta_lines = nixpilot_cam_pll_step(
          &mut st,
          eof_ns,
          0,
          model_lat,
          period_ns,
          target_lead,
          line_ns,
          exp_lines,
          2360,
          2312,
          2408,
          8,
        );
        // Never violate night exposure!
        assert!(2360 + delta_lines >= exp_lines + 8);
        let frame_ns = ((2360 + delta_lines) as f64 * line_ns).round() as i64;
        eof_ns += frame_ns;
        let arrival = (eof_ns + model_lat).rem_euclid(period_ns);
        final_wait_ms = ((period_ns - arrival) % period_ns) as f64 / 1e6;
      }
      assert!(
        (final_wait_ms - 1.5).abs() < 0.6,
        "PLL failed to converge for exp={exp_lines} init={init_offset_ns}: wait={final_wait_ms:.2} ms"
      );
    }
  }
}

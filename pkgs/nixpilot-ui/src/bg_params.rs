//! Silver-core background `Params` worker so the Core 5 `SCHED_FIFO 40` render loop
//! never blocks on `/data/params` ext4/UFS I/O while driving.

use crate::params::{OffroadAlertItem, Params};
use crate::state::PrimeType;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

#[derive(Clone, Debug, Default)]
pub struct OnroadParamsSnap {
  pub is_metric: bool,
  pub always_on_dm: bool,
  pub alpha_long_enabled: bool,
  pub record_audio_param: bool,
  pub navigation_enabled: bool,
  pub nav_destination_set: bool,
  pub show_debug_info: bool,
  pub early_e2e_nav: bool,
  pub confirm_nav_turns: bool,
  pub chestnut_active: bool,
  pub chestnut_loading: bool,
  pub personality_param: usize,
  pub always_on_lateral: bool,
}

#[derive(Clone, Debug)]
pub struct OffroadParamsSnap {
  pub is_release: bool,
  pub prime_type: PrimeType,
  pub cached_offroad_alerts: Vec<OffroadAlertItem>,
  pub version: String,
  pub git_branch: String,
  pub git_commit_date: String,
  pub git_commit: String,
  pub dongle_id: String,
  pub hardware_serial: String,
  pub initial_cruise_speed_kph: i32,
  pub always_on_dm_lock: bool,
  pub is_ldw_enabled: bool,
  pub openpilot_enabled_toggle: bool,
  pub gsm_roaming: bool,
  pub gsm_metered: bool,
  pub record_front: bool,
  pub record_front_lock: bool,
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
}

#[derive(Clone, Debug)]
pub struct ParamsSnapshot {
  pub onroad: OnroadParamsSnap,
  pub offroad: Option<OffroadParamsSnap>,
}

struct SharedControl {
  awake: bool,
  started: bool,
  kick_full: bool,
  kick_onroad: bool,
  remove_keys: Vec<&'static str>,
}

pub struct BgParamsWorker {
  stop: Arc<AtomicBool>,
  gen: Arc<AtomicU64>,
  ctrl: Arc<(Mutex<SharedControl>, Condvar)>,
  latest: Arc<Mutex<Option<ParamsSnapshot>>>,
  handle: Option<JoinHandle<()>>,
}

/// Drop this worker thread off Gold Core 5 `SCHED_FIFO` onto Silver CPUs 2-3 `SCHED_OTHER`.
fn demote_to_silver_cfs() {
  unsafe {
    let param = libc::sched_param { sched_priority: 0 };
    let _ = libc::sched_setscheduler(0, libc::SCHED_OTHER, &param);

    let ncpus = libc::sysconf(libc::_SC_NPROCESSORS_CONF);
    if ncpus >= 4 {
      let mut set: libc::cpu_set_t = std::mem::zeroed();
      libc::CPU_ZERO(&mut set);
      libc::CPU_SET(2, &mut set);
      libc::CPU_SET(3, &mut set);
      let _ = libc::sched_setaffinity(0, std::mem::size_of::<libc::cpu_set_t>(), &set);
    }
  }
}

fn read_onroad(params: &Params) -> OnroadParamsSnap {
  OnroadParamsSnap {
    is_metric: params.get_bool("IsMetric"),
    always_on_dm: params.get_bool("AlwaysOnDM"),
    alpha_long_enabled: params.get_bool("AlphaLongitudinalEnabled"),
    record_audio_param: params.get_bool("RecordAudio"),
    navigation_enabled: params.get_bool("NavigationEnabled"),
    nav_destination_set: params
      .get_str("NavDestination")
      .map(|s| !s.trim().is_empty())
      .unwrap_or(false),
    show_debug_info: params.get_bool("ShowDebugInfo"),
    early_e2e_nav: params.get_bool("EarlyE2ENavEnabled"),
    confirm_nav_turns: params.get_bool("EarlyE2EConfirmTurns"),
    chestnut_active: params.get_bool("ChestnutActive"),
    chestnut_loading: params.get_bool("ChestnutLoading"),
    personality_param: params
      .get_int("LongitudinalPersonality")
      .unwrap_or(1)
      .clamp(0, 2) as usize,
    always_on_lateral: params.get_bool("AlwaysOnLateral"),
  }
}

fn read_offroad(params: &Params, prev: Option<&OffroadParamsSnap>) -> OffroadParamsSnap {
  let cached_or = |prev_s: Option<&str>, key: &str| -> String {
    if let Some(s) = prev_s {
      if !s.is_empty() {
        return s.to_string();
      }
    }
    params.get_str(key).unwrap_or_default()
  };
  OffroadParamsSnap {
    is_release: params.get_bool("IsReleaseBranch"),
    prime_type: PrimeType::from_i32(params.get_int("PrimeType").unwrap_or(-2)),
    cached_offroad_alerts: params.active_offroad_alerts(),
    version: cached_or(prev.map(|p| p.version.as_str()), "Version"),
    git_branch: cached_or(prev.map(|p| p.git_branch.as_str()), "GitBranch"),
    git_commit_date: cached_or(prev.map(|p| p.git_commit_date.as_str()), "GitCommitDate"),
    git_commit: cached_or(prev.map(|p| p.git_commit.as_str()), "GitCommit"),
    dongle_id: cached_or(prev.map(|p| p.dongle_id.as_str()), "DongleId"),
    hardware_serial: cached_or(prev.map(|p| p.hardware_serial.as_str()), "HardwareSerial"),
    initial_cruise_speed_kph: params
      .get_int("InitialCruiseSpeedKph")
      .unwrap_or(40)
      .clamp(40, 145),
    always_on_dm_lock: params.get_bool("AlwaysOnDMLock"),
    is_ldw_enabled: params.get_bool("IsLdwEnabled"),
    openpilot_enabled_toggle: params.get_bool("OpenpilotEnabledToggle"),
    gsm_roaming: params.get_bool("GsmRoaming"),
    gsm_metered: params.get_bool("GsmMetered"),
    record_front: params.get_bool("RecordFront"),
    record_front_lock: params.get_bool("RecordFrontLock"),
    updater_current_desc: params.get_str("UpdaterCurrentDescription").unwrap_or_default(),
    updater_state: params
      .get_str("UpdaterState")
      .unwrap_or_else(|| "idle".into()),
    updater_fetch_available: params.get_bool("UpdaterFetchAvailable"),
    update_failed_count: params.get_int("UpdateFailedCount").unwrap_or(0),
    update_available: params.get_bool("UpdateAvailable"),
    updater_new_desc: params.get_str("UpdaterNewDescription").unwrap_or_default(),
    updater_target_branch: params.get_str("UpdaterTargetBranch").unwrap_or_default(),
    updater_available_branches: params.get_str("UpdaterAvailableBranches").unwrap_or_default(),
    firehose_count: params
      .get_str("ApiCache_FirehoseStats")
      .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
      .and_then(|v| v.get("firehose").and_then(|x| x.as_i64()))
      .unwrap_or(0),
    github_username: params.get_str("GithubUsername").unwrap_or_default(),
    jetlink_link: params.get_int("JetlinkLink").unwrap_or(0).clamp(0, 2),
    adb_enabled: params.get_bool("AdbEnabled"),
    ssh_enabled: params.get_bool("SshEnabled"),
    joystick_debug_mode: params.get_bool("JoystickDebugMode"),
    longitudinal_maneuver_mode: params.get_bool("LongitudinalManeuverMode"),
    lateral_maneuver_mode: params.get_bool("LateralManeuverMode"),
  }
}

impl BgParamsWorker {
  pub fn spawn() -> Self {
    let stop = Arc::new(AtomicBool::new(false));
    let gen = Arc::new(AtomicU64::new(0));
    let ctrl = Arc::new((
      Mutex::new(SharedControl {
        awake: true,
        started: false,
        kick_full: true,
        kick_onroad: true,
        remove_keys: Vec::new(),
      }),
      Condvar::new(),
    ));
    let latest: Arc<Mutex<Option<ParamsSnapshot>>> = Arc::new(Mutex::new(None));

    let stop_c = Arc::clone(&stop);
    let gen_c = Arc::clone(&gen);
    let ctrl_c = Arc::clone(&ctrl);
    let latest_c = Arc::clone(&latest);

    let handle = thread::Builder::new()
      .name("nixpilot-bg-params".into())
      .spawn(move || {
        demote_to_silver_cfs();
        let params = Params::new();
        let mut last_offroad: Option<OffroadParamsSnap> = None;

        while !stop_c.load(Ordering::Acquire) {
          let (awake, started, want_full, want_onroad, removes) = {
            let (lock, _) = &*ctrl_c;
            let mut g = match lock.lock() {
              Ok(g) => g,
              Err(p) => p.into_inner(),
            };
            let kf = g.kick_full;
            let ko = g.kick_onroad;
            g.kick_full = false;
            g.kick_onroad = false;
            let rem = std::mem::take(&mut g.remove_keys);
            (g.awake, g.started, kf, ko, rem)
          };

          for key in removes {
            params.remove(key);
          }

          if awake || want_full || want_onroad {
            let onroad = read_onroad(&params);
            let offroad = if want_full || !started {
              let snap = read_offroad(&params, last_offroad.as_ref());
              last_offroad = Some(snap.clone());
              Some(snap)
            } else {
              None
            };
            if let Ok(mut slot) = latest_c.lock() {
              *slot = Some(ParamsSnapshot { onroad, offroad });
            }
            gen_c.fetch_add(1, Ordering::Release);
          }

          let wait_dur = if awake {
            Duration::from_secs(1)
          } else {
            Duration::from_secs(5)
          };
          let (lock, cvar) = &*ctrl_c;
          let g = match lock.lock() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
          };
          if !stop_c.load(Ordering::Acquire) && !g.kick_full && !g.kick_onroad && g.remove_keys.is_empty() {
            let _ = cvar.wait_timeout(g, wait_dur);
          }
        }
      })
      .ok();

    Self {
      stop,
      gen,
      ctrl,
      latest,
      handle,
    }
  }

  /// Non-blocking mode sync from Core 5 RT render loop (`try_lock` so UI never stalls).
  pub fn sync_mode(&self, awake: bool, started: bool) {
    let (lock, cvar) = &*self.ctrl;
    if let Ok(mut g) = lock.try_lock() {
      let changed = g.awake != awake || g.started != started;
      g.awake = awake;
      g.started = started;
      if changed {
        cvar.notify_one();
      }
    }
  }

  /// Non-blocking kick for an immediate background refresh.
  pub fn kick(&self, full: bool) {
    let (lock, cvar) = &*self.ctrl;
    if let Ok(mut g) = lock.try_lock() {
      if full {
        g.kick_full = true;
      } else {
        g.kick_onroad = true;
      }
      cvar.notify_one();
    }
  }

  /// Queue a param deletion onto the Silver-core worker (never touches ext4 on Core 5).
  pub fn enqueue_remove(&self, key: &'static str) {
    let (lock, cvar) = &*self.ctrl;
    if let Ok(mut g) = lock.try_lock() {
      g.remove_keys.push(key);
      cvar.notify_one();
    }
  }

  pub fn generation(&self) -> u64 {
    self.gen.load(Ordering::Acquire)
  }

  /// Non-blocking snapshot fetch for Core 5 RT render loop (`try_lock` only).
  pub fn try_take(&self) -> Option<ParamsSnapshot> {
    self.latest.try_lock().ok().and_then(|mut g| g.take())
  }
}

impl Drop for BgParamsWorker {
  fn drop(&mut self) {
    self.stop.store(true, Ordering::Release);
    let (_, cvar) = &*self.ctrl;
    cvar.notify_one();
    if let Some(h) = self.handle.take() {
      let _ = h.join();
    }
  }
}

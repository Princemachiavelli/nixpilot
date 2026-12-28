//! Complete `mici` screen hierarchy & navigation stack:
//! - Root horizontal snapping scroller: Home (`MiciHomeLayout`) <-> Onroad (`AugmentedRoadView`)
//! - Vertical `OffroadAlerts` (`MiciOffroadAlerts`) with interactive taps & severity icons
//! - Settings Carousel: Profiles (Nixpilot), Driving (+ Initial Max Speed), Network
//!   (+ Wi-Fi cards with inline ForgetButton + eSIM/modem), Device (+ Pair/Prime inverted JWT QR,
//!   Cabin Preview, vertical FCC/IC Regulatory, Reset Calibration, Reboot, Power Off),
//!   Software (+ Target Branch picker), Firehose, Developer (+ GitHub SSH key fetch, Jetlink)
//! - Reusable Modals: Info Dialog, multi-card `SettingDescriptionDialog`, `ConfirmSlider`
//!   (with `EngagedConfirm` guard & `exit_on_confirm`), Text Input + `MiciKeyboard` (20% back zone).

use crate::canvas::{AlignH, AlignV, Assets, Canvas, FontWeight, RectF, Rgba};
use crate::display::{LOGICAL_H, LOGICAL_W};
use crate::input::TouchEvent;
use crate::network::{
  decode_qr_from_luma, fetch_github_ssh_keys_async, fetch_pair_qr_url_async, iface_ipv4,
  normalize_ssid, parse_wifi_qr, read_modem_snapshot, request_profile_switch, signal_updater,
  NetworkController, WifiQrCreds,
};
use crate::onroad::{OnroadRenderer, NAV_PANEL_WIDTH, SIDE_PANEL_WIDTH};
use crate::params::{
  list_nixpilot_profiles, read_last_working, read_nixpilot_build, read_profile_meta,
  read_trial_state, read_uname_release, system_time_valid, LastWorking,
};
use crate::state::{AlertStatus, ChestnutState, LiveSwitchBanner, LiveSwitchPhase, NetType, PrimeType, UiState};
use crate::widgets::{
  draw_big_button_ex, draw_big_circle_button, draw_info_panel, draw_scanning_button,
  draw_wifi_button, split_description_cards, wifi_forget_rect, ConfirmSlider, HScroller,
  InputDialog, NavChrome, VScroller,
};
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

const HOME_PAD: f32 = 8.0;
const ALERTS_ZONE_W: f32 = 180.0;
const ONROAD_DELAY: f64 = 2.5;
const QR_REFRESH_INTERVAL: f64 = 300.0;

#[derive(Clone, Debug)]
enum ConfirmAction {
  SwitchProfile(String),
  RevertLastWorking,
  ForgetWifi(i32),
  ResetCalibration,
  Reboot,
  PowerOff,
  Uninstall,
  EnableAlphaLong,
}

#[derive(Clone, Debug)]
enum InputAction {
  WifiPassword(String),
  TetheringPassword,
  GsmApn,
  GithubUsername,
}

#[derive(Clone, Debug)]
struct ProfilesCache {
  profiles: Vec<String>,
  metas: HashMap<String, HashMap<String, String>>,
  last_working: Option<LastWorking>,
  trial_state: String,
  kernel_rel: String,
  wlan_ip: String,
  ts_ip: String,
}

impl ProfilesCache {
  fn load() -> Self {
    let profiles = list_nixpilot_profiles();
    let mut metas = HashMap::new();
    for p in &profiles {
      metas.insert(p.clone(), read_profile_meta(p));
    }
    Self {
      profiles,
      metas,
      last_working: read_last_working(),
      trial_state: read_trial_state(),
      kernel_rel: read_uname_release(),
      wlan_ip: iface_ipv4("wlan0"),
      ts_ip: iface_ipv4("tailscale0"),
    }
  }
}

enum Screen {
  OffroadAlerts {
    chrome: NavChrome,
    scroller: VScroller,
  },
  Settings {
    chrome: NavChrome,
    scroller: HScroller,
  },
  Profiles {
    chrome: NavChrome,
    scroller: HScroller,
    cache: ProfilesCache,
    switching: Option<String>,
  },
  Driving {
    chrome: NavChrome,
    scroller: HScroller,
  },
  InitialCruiseSpeed {
    chrome: NavChrome,
    scroller: HScroller,
    options: Vec<i32>, // in current display units (40..=145 kph or 25..=90 mph)
  },
  Network {
    chrome: NavChrome,
    scroller: HScroller,
  },
  WifiList {
    chrome: NavChrome,
    scroller: HScroller,
    last_scan: f64,
  },
  WifiQrScan {
    chrome: NavChrome,
    last_scan_at: f64,
    scan_busy: Arc<AtomicBool>,
    scan_result: Arc<Mutex<Option<Result<WifiQrCreds, String>>>>,
    status_text: String,
    status_until: f64,
    matched_at: Option<f64>,
    center_crop: bool,
  },
  EsimStatus {
    chrome: NavChrome,
    scroller: HScroller,
  },
  Device {
    chrome: NavChrome,
    scroller: HScroller,
  },
  PrimeQr {
    chrome: NavChrome,
    scroller: HScroller,
    url: Arc<Mutex<Option<String>>>,
    fetched_at: f64,
  },
  CabinPreview {
    chrome: NavChrome,
  },
  Regulatory {
    chrome: NavChrome,
    scroller: VScroller,
  },
  Software {
    chrome: NavChrome,
    scroller: HScroller,
  },
  BranchSelect {
    chrome: NavChrome,
    scroller: HScroller,
    branches: Vec<String>,
  },
  Firehose {
    chrome: NavChrome,
    scroller: HScroller,
  },
  Developer {
    chrome: NavChrome,
    scroller: HScroller,
  },
  AlphaLongConfirm {
    chrome: NavChrome,
    scroller: HScroller,
  },
  Description {
    chrome: NavChrome,
    scroller: HScroller,
    title: String,
    icon: Option<(&'static str, u32, u32)>,
    cards: Vec<String>,
  },
  Dialog {
    chrome: NavChrome,
    title: String,
    body: String,
  },
  Confirm {
    chrome: NavChrome,
    slider: ConfirmSlider,
    action: ConfirmAction,
    require_disengaged: bool,
  },
  Input {
    chrome: NavChrome,
    dialog: InputDialog,
    action: InputAction,
  },
}

impl Screen {
  fn chrome_mut(&mut self) -> &mut NavChrome {
    match self {
      Screen::OffroadAlerts { chrome, .. }
      | Screen::Settings { chrome, .. }
      | Screen::Profiles { chrome, .. }
      | Screen::Driving { chrome, .. }
      | Screen::InitialCruiseSpeed { chrome, .. }
      | Screen::Network { chrome, .. }
      | Screen::WifiList { chrome, .. }
      | Screen::WifiQrScan { chrome, .. }
      | Screen::EsimStatus { chrome, .. }
      | Screen::Device { chrome, .. }
      | Screen::PrimeQr { chrome, .. }
      | Screen::CabinPreview { chrome }
      | Screen::Regulatory { chrome, .. }
      | Screen::Software { chrome, .. }
      | Screen::BranchSelect { chrome, .. }
      | Screen::Firehose { chrome, .. }
      | Screen::Developer { chrome, .. }
      | Screen::AlphaLongConfirm { chrome, .. }
      | Screen::Description { chrome, .. }
      | Screen::Dialog { chrome, .. }
      | Screen::Confirm { chrome, .. }
      | Screen::Input { chrome, .. } => chrome,
    }
  }

  fn chrome(&self) -> &NavChrome {
    match self {
      Screen::OffroadAlerts { chrome, .. }
      | Screen::Settings { chrome, .. }
      | Screen::Profiles { chrome, .. }
      | Screen::Driving { chrome, .. }
      | Screen::InitialCruiseSpeed { chrome, .. }
      | Screen::Network { chrome, .. }
      | Screen::WifiList { chrome, .. }
      | Screen::WifiQrScan { chrome, .. }
      | Screen::EsimStatus { chrome, .. }
      | Screen::Device { chrome, .. }
      | Screen::PrimeQr { chrome, .. }
      | Screen::CabinPreview { chrome }
      | Screen::Regulatory { chrome, .. }
      | Screen::Software { chrome, .. }
      | Screen::BranchSelect { chrome, .. }
      | Screen::Firehose { chrome, .. }
      | Screen::Developer { chrome, .. }
      | Screen::AlphaLongConfirm { chrome, .. }
      | Screen::Description { chrome, .. }
      | Screen::Dialog { chrome, .. }
      | Screen::Confirm { chrome, .. }
      | Screen::Input { chrome, .. } => chrome,
    }
  }
}

enum ItemKind {
  Button,
  Circle,
  GreyCard,
  InfoPanel {
    title2: String,
    sub2: String,
  },
  WifiCard {
    ssid: String,
    strength: u8,
    secured: bool,
    connected: bool,
    forget_id: Option<i32>,
  },
  ScanningCard,
}

struct CarouselItem {
  id: String,
  title: String,
  subtitle: String,
  icon: Option<(&'static str, u32, u32)>,
  enabled: bool,
  kind: ItemKind,
  red: bool,
  toggle: Option<bool>,
  multi_toggle: Option<(usize, usize)>,
  title_fs: Option<f32>,
  check_prefix: bool,
  width: f32,
  description: &'static str,
}

impl CarouselItem {
  fn rect_btn(id: impl Into<String>, title: impl Into<String>, subtitle: impl Into<String>) -> Self {
    Self {
      id: id.into(),
      title: title.into(),
      subtitle: subtitle.into(),
      icon: None,
      enabled: true,
      kind: ItemKind::Button,
      red: false,
      toggle: None,
      multi_toggle: None,
      title_fs: None,
      check_prefix: false,
      width: 402.0,
      description: "",
    }
  }

  fn with_icon(mut self, rel: &'static str, w: u32, h: u32) -> Self {
    self.icon = Some((rel, w, h));
    self
  }

  fn with_toggle(mut self, checked: bool) -> Self {
    self.toggle = Some(checked);
    self
  }

  fn with_multi_toggle(mut self, active: usize, count: usize) -> Self {
    self.multi_toggle = Some((active, count));
    self
  }

  fn with_title_fs(mut self, fs: f32) -> Self {
    self.title_fs = Some(fs);
    self
  }

  fn with_check_prefix(mut self, v: bool) -> Self {
    self.check_prefix = v;
    self
  }

  fn with_enabled(mut self, en: bool) -> Self {
    self.enabled = en;
    self
  }

  fn with_desc(mut self, d: &'static str) -> Self {
    self.description = d;
    self
  }

  fn grey_card(id: impl Into<String>, title: impl Into<String>, subtitle: impl Into<String>, width: f32) -> Self {
    Self {
      id: id.into(),
      title: title.into(),
      subtitle: subtitle.into(),
      icon: None,
      enabled: true,
      kind: ItemKind::GreyCard,
      red: false,
      toggle: None,
      multi_toggle: None,
      title_fs: None,
      check_prefix: false,
      width,
      description: "",
    }
  }

  fn info_panel(
    id: impl Into<String>,
    t1: impl Into<String>,
    s1: impl Into<String>,
    t2: impl Into<String>,
    s2: impl Into<String>,
    width: f32,
  ) -> Self {
    Self {
      id: id.into(),
      title: t1.into(),
      subtitle: s1.into(),
      icon: None,
      enabled: false,
      kind: ItemKind::InfoPanel {
        title2: t2.into(),
        sub2: s2.into(),
      },
      red: false,
      toggle: None,
      multi_toggle: None,
      title_fs: None,
      check_prefix: false,
      width,
      description: "",
    }
  }

  fn circle_btn(id: impl Into<String>, icon: &'static str, iw: u32, ih: u32, red: bool, toggle: Option<bool>) -> Self {
    Self {
      id: id.into(),
      title: String::new(),
      subtitle: String::new(),
      icon: Some((icon, iw, ih)),
      enabled: true,
      kind: ItemKind::Circle,
      red,
      toggle,
      multi_toggle: None,
      title_fs: None,
      check_prefix: false,
      width: 180.0,
      description: "",
    }
  }

  fn is_clickable(&self) -> bool {
    self.enabled && !matches!(self.kind, ItemKind::GreyCard | ItemKind::InfoPanel { .. } | ItemKind::ScanningCard)
  }
}

pub struct App {
  root_scroller: HScroller,
  stack: Vec<Screen>,
  pub onroad: OnroadRenderer,
  pub net: NetworkController,
  build_info: HashMap<String, String>,
  wake_start: f64,
  prev_started: bool,
  prev_standstill: bool,
  onroad_delay_at: Option<f64>,
  pressed_id: Option<String>,
  press_start: f64,
  press_x: f32,
  press_y: f32,
  long_press_fired: bool,
  ssh_fetch_loading: bool,
  ssh_fetch_res: Arc<Mutex<Option<Result<String, String>>>>,
  pub fps_ema: f32,
  active_touches: Vec<(f32, f32)>,
}

impl App {
  pub fn new(now: f64) -> Self {
    let mut root = HScroller::new(Some(LOGICAL_W as f32), false);
    root.content_w = LOGICAL_W as f32 * 2.0;
    Self {
      root_scroller: root,
      stack: Vec::new(),
      onroad: OnroadRenderer::new(),
      net: NetworkController::new(),
      build_info: read_nixpilot_build(),
      // Start slightly into the fade-in so Frame 1 on DRM handoff is immediately visible (never pure black).
      wake_start: now - 0.35,
      prev_started: false,
      prev_standstill: true,
      onroad_delay_at: None,
      pressed_id: None,
      press_start: 0.0,
      press_x: 0.0,
      press_y: 0.0,
      long_press_fired: false,
      ssh_fetch_loading: false,
      ssh_fetch_res: Arc::new(Mutex::new(None)),
      fps_ema: 60.0,
      active_touches: Vec::new(),
    }
  }

  fn clear_stack_clean(&mut self, st: &mut UiState) {
    let had_cabin = self
      .stack
      .iter()
      .any(|s| matches!(s, Screen::CabinPreview { .. } | Screen::WifiQrScan { .. }));
    self.stack.clear();
    if had_cabin {
      st.params.put_bool("IsDriverViewEnabled", false);
    }
  }

  fn push_info_dialog(&mut self, now: f64, title: impl Into<String>, body: impl Into<String>) {
    self.stack.push(Screen::Dialog {
      chrome: NavChrome::new(now),
      title: title.into(),
      body: body.into(),
    });
  }

  fn push_engaged_confirm(
    &mut self,
    st: &UiState,
    now: f64,
    disengage_verb: &str,
    title: String,
    icon: &'static str,
    red: bool,
    exit_on_confirm: bool,
    action: ConfirmAction,
  ) {
    if st.engaged {
      self.push_info_dialog(now, "", format!("Disengage to {}", disengage_verb));
    } else {
      self.stack.push(Screen::Confirm {
        chrome: NavChrome::new(now),
        slider: ConfirmSlider::new(title, icon.into(), red).with_exit_on_confirm(exit_on_confirm),
        action,
        require_disengaged: true,
      });
    }
  }

  fn push_prime_qr(&mut self, st: &UiState, now: f64) {
    let dongle = st.params.get_str("DongleId").unwrap_or_default();
    if dongle.is_empty() || dongle == "UnregisteredDevice" {
      self.push_info_dialog(now, "not registered", "Connect to Wi-Fi or LTE to register this device before pairing.");
      return;
    }
    if !system_time_valid() {
      self.push_info_dialog(now, "time not synced", "Connect to Wi-Fi or LTE to sync system time before pairing.");
      return;
    }
    let url = Arc::new(Mutex::new(None));
    fetch_pair_qr_url_async(dongle, url.clone());
    self.stack.push(Screen::PrimeQr {
      chrome: NavChrome::new(now),
      scroller: HScroller::new(None, true),
      url,
      fetched_at: now,
    });
  }

  pub fn open_screen_for_demo(&mut self, name: &str, now: f64) {
    self.stack.clear();
    match name {
      "home" => self.root_scroller.scroll_to(0.0, false),
      "onroad" => self.root_scroller.scroll_to(LOGICAL_W as f32, false),
      "settings" => {
        let mut chrome = NavChrome::new(now);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Settings { chrome, scroller: HScroller::new(None, true) });
      }
      "profiles" => {
        let mut chrome = NavChrome::new(now);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Profiles {
          chrome,
          scroller: HScroller::new(None, true),
          cache: ProfilesCache::load(),
          switching: None,
        });
      }
      "driving" => {
        let mut chrome = NavChrome::new(now);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Driving { chrome, scroller: HScroller::new(None, true) });
      }
      "network" => {
        let mut chrome = NavChrome::new(now);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Network { chrome, scroller: HScroller::new(None, true) });
      }
      "developer" => {
        let mut chrome = NavChrome::new(now);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Developer { chrome, scroller: HScroller::new(None, true) });
      }
      "keyboard" => {
        let mut chrome = NavChrome::new(now).with_back_area(0.20);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Input {
          chrome,
          dialog: InputDialog::new("enter password...".into(), "my-wifi".into(), 8, 63),
          action: InputAction::TetheringPassword,
        });
      }
      "confirm" => {
        let mut chrome = NavChrome::new(now);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Confirm {
          chrome,
          slider: ConfirmSlider::new("slide to\nreboot".into(), "icons_mici/settings/device/reboot.png".into(), false),
          action: ConfirmAction::Reboot,
          require_disengaged: false,
        });
      }
      _ => {}
    }
  }

  pub fn update(&mut self, st: &mut UiState, events: &[TouchEvent], active_pts: Vec<(f32, f32)>, dt: f32) {
    if dt > 0.0001 {
      self.fps_ema = self.fps_ema * 0.9 + (1.0 / dt) * 0.1;
    }
    self.active_touches = active_pts;

    // Poll async GitHub SSH key fetch completion
    if self.ssh_fetch_loading {
      let done = self.ssh_fetch_res.lock().ok().and_then(|mut g| g.take());
      if let Some(res) = done {
        self.ssh_fetch_loading = false;
        match res {
          Ok(_) => st.refresh_params(),
          Err(msg) => self.push_info_dialog(st.now, "ssh keys error", msg),
        }
      }
    }

    // Interactive timeout auto-navigation (matches main.py:124-135)
    if st.interactive_timed_out {
      self.clear_stack_clean(st);
      if st.started && !st.standstill {
        self.root_scroller.scroll_to(LOGICAL_W as f32, true);
      } else if !st.started {
        self.root_scroller.scroll_to(0.0, false);
      }
    }

    // Onroad transitions
    if st.started != self.prev_started {
      self.prev_started = st.started;
      if st.started {
        self.onroad_delay_at = Some(st.now);
      } else {
        self.onroad_delay_at = None;
        self.root_scroller.scroll_to(0.0, true);
      }
    }
    if let Some(t0) = self.onroad_delay_at {
      if st.now - t0 >= ONROAD_DELAY {
        self.clear_stack_clean(st);
        self.root_scroller.scroll_to(LOGICAL_W as f32, true);
        self.onroad_delay_at = None;
      }
    }
    if st.started && !st.standstill && self.prev_standstill {
      self.clear_stack_clean(st);
      self.root_scroller.scroll_to(LOGICAL_W as f32, true);
    }
    self.prev_standstill = st.standstill;

    // Cabin preview / QR scanner interactive timeout override (IsDriverViewEnabled written ONCE on enter/exit!)
    let in_cabin = matches!(self.stack.last(), Some(Screen::CabinPreview { .. } | Screen::WifiQrScan { .. }));
    st.interactive_timeout_override = if in_cabin { Some(300.0) } else { None };

    // Handle touch events
    for ev in events {
      st.reset_interaction(ev.t);
      self.handle_touch(ev, st);
    }

    // Check long-press (0.45s) on pressed carousel item -> SettingDescriptionDialog (real title & cards!)
    if let Some(pid) = self.pressed_id.clone() {
      if !self.long_press_fired && st.now - self.press_start >= 0.45 {
        self.long_press_fired = true;
        self.pressed_id = None;
        if let Some((title, desc, icon)) = self.find_item_description(&pid, st) {
          if !desc.is_empty() {
            self.stack.push(Screen::Description {
              chrome: NavChrome::new(st.now),
              scroller: HScroller::new(None, true),
              title,
              icon,
              cards: split_description_cards(desc),
            });
          }
        }
      }
    }

    // Update scrollers & nav chrome
    self.root_scroller.update(dt);
    self.onroad.update(st, dt);
    if self.onroad.bookmark_fired {
      self.onroad.bookmark_fired = false;
      st.publish_bookmark();
    }

    let mut pop_top = false;
    let mut pending_confirm: Option<(ConfirmAction, bool)> = None;
    let mut pending_input: Option<(InputAction, String)> = None;

    if let Some(top) = self.stack.last_mut() {
      if top.chrome_mut().update(dt) {
        pop_top = true;
      }
      match top {
        Screen::OffroadAlerts { scroller, chrome } | Screen::Regulatory { scroller, chrome } => {
          scroller.update(dt);
          chrome.back_enabled = scroller.offset <= 2.0;
        }
        Screen::Settings { scroller, .. }
        | Screen::Profiles { scroller, .. }
        | Screen::Driving { scroller, .. }
        | Screen::InitialCruiseSpeed { scroller, .. }
        | Screen::Network { scroller, .. }
        | Screen::EsimStatus { scroller, .. }
        | Screen::Device { scroller, .. }
        | Screen::Software { scroller, .. }
        | Screen::BranchSelect { scroller, .. }
        | Screen::Firehose { scroller, .. }
        | Screen::Developer { scroller, .. }
        | Screen::AlphaLongConfirm { scroller, .. }
        | Screen::Description { scroller, .. } => scroller.update(dt),
        Screen::PrimeQr { scroller, url, fetched_at, .. } => {
          scroller.update(dt);
          if st.now - *fetched_at >= QR_REFRESH_INTERVAL {
            *fetched_at = st.now;
            if let Some(dongle) = st.params.get_str("DongleId") {
              fetch_pair_qr_url_async(dongle, url.clone());
            }
          }
        }
        Screen::WifiList { scroller, last_scan, .. } => {
          scroller.update(dt);
          let is_connecting = self
            .net
            .wifi
            .lock()
            .map(|w| w.connecting_ssid.is_some())
            .unwrap_or(false);
          if !is_connecting && st.now - *last_scan > 5.0 {
            *last_scan = st.now;
            self.net.refresh_async(true);
          }
        }
        Screen::WifiQrScan {
          scan_result,
          status_text,
          status_until,
          matched_at,
          ..
        } => {
          if let Some(m_at) = *matched_at {
            if st.now - m_at >= 0.7 {
              pop_top = true;
            }
          } else {
            if *status_until > 0.0 && st.now >= *status_until {
              status_text.clear();
              *status_until = 0.0;
            }
            let decoded = scan_result.lock().ok().and_then(|mut g| g.take());
            if let Some(res) = decoded {
              match res {
                Ok(creds) => {
                  *status_text = format!("joining {}...", normalize_ssid(&creds.ssid));
                  *matched_at = Some(st.now);
                  self.net.connect_with_options_async(creds.ssid, creds.password, None, creds.hidden);
                }
                Err(msg) => {
                  *status_text = msg;
                  *status_until = st.now + 2.0;
                }
              }
            }
          }
        }
        Screen::Confirm { slider, action, require_disengaged, .. } => {
          slider.update(st.now, dt);
          if slider.confirmed && !slider.fired {
            slider.fired = true;
            pending_confirm = Some((action.clone(), *require_disengaged));
            if slider.exit_on_confirm {
              pop_top = true;
            }
          }
        }
        Screen::Input { dialog, action, .. } => {
          if dialog.submitted {
            pending_input = Some((action.clone(), dialog.text.clone()));
            pop_top = true;
          }
        }
        _ => {}
      }
    }

    if pop_top {
      let popped = self.stack.pop();
      if matches!(popped, Some(Screen::CabinPreview { .. } | Screen::WifiQrScan { .. })) {
        st.params.put_bool("IsDriverViewEnabled", false);
      }
    }
    if let Some((act, req_dis)) = pending_confirm {
      if req_dis && st.engaged {
        self.push_info_dialog(st.now, "", "Disengage before confirming.");
      } else {
        self.execute_confirm(act, st);
      }
    }
    if let Some((act, val)) = pending_input {
      self.execute_input(act, val, st);
    }
  }

  fn handle_touch(&mut self, ev: &TouchEvent, st: &mut UiState) {
    if self.stack.is_empty() {
      let settled_on_onroad = !self.root_scroller.dragging
        && self.root_scroller.offset >= LOGICAL_W as f32 - 8.0
        && self.root_scroller.target_offset.is_none();
      if (settled_on_onroad || self.onroad.bm_dragging) && self.onroad.handle_touch(ev, st.started) {
        self.root_scroller.dragging = false;
        return;
      }
      let on_onroad = self.root_scroller.offset > LOGICAL_W as f32 * 0.5;
      let dragged = self.root_scroller.handle_touch(ev, !self.onroad.swiping_left);
      if ev.released && !dragged {
        if !on_onroad {
          if ev.x > LOGICAL_W as f32 - ALERTS_ZONE_W && !st.cached_offroad_alerts.is_empty() {
            self.stack.push(Screen::OffroadAlerts {
              chrome: NavChrome::new(ev.t).with_back_area(1.0),
              scroller: VScroller::new(),
            });
          } else {
            self.net.refresh_async(false);
            self.stack.push(Screen::Settings {
              chrome: NavChrome::new(ev.t),
              scroller: HScroller::new(None, true),
            });
          }
        } else {
          self.root_scroller.scroll_to(0.0, true);
        }
      }
      return;
    }

    // Top of nav stack
    let chrome_handled = {
      let Some(top) = self.stack.last_mut() else {
        return;
      };
      top.chrome_mut().handle_touch(ev)
    };
    if chrome_handled {
      self.pressed_id = None;
      return;
    }

    // Handle vertical scroller screens (OffroadAlerts, Regulatory)
    if matches!(self.stack.last(), Some(Screen::OffroadAlerts { .. } | Screen::Regulatory { .. })) {
      let (is_alerts, v_offset, dragged) = {
        let Some(top) = self.stack.last_mut() else {
          return;
        };
        match top {
          Screen::OffroadAlerts { scroller, .. } => {
            let d = scroller.handle_touch(ev, true);
            (true, scroller.offset, d)
          }
          Screen::Regulatory { scroller, .. } => {
            let d = scroller.handle_touch(ev, true);
            (false, scroller.offset, d)
          }
          _ => (false, 0.0, false),
        }
      };
      if is_alerts && ev.released && !dragged {
        self.handle_offroad_alert_tap(v_offset, ev.y, st, ev.t);
      }
      return;
    }

    {
      let Some(top) = self.stack.last_mut() else {
        return;
      };
      match top {
        Screen::Confirm { slider, .. } => {
          slider.handle_touch(ev);
          return;
        }
        Screen::Input { dialog, .. } => {
          dialog.handle_touch(ev);
          return;
        }
        Screen::Dialog { .. } | Screen::CabinPreview { .. } | Screen::WifiQrScan { .. } => {
          return;
        }
        _ => {}
      }
    }

    // Horizontal carousel screen interaction
    let items = self.build_top_items(st);
    let (offset, dragged) = {
      let Some(top) = self.stack.last_mut() else {
        return;
      };
      match top {
        Screen::Settings { scroller, .. }
        | Screen::Profiles { scroller, .. }
        | Screen::Driving { scroller, .. }
        | Screen::InitialCruiseSpeed { scroller, .. }
        | Screen::Network { scroller, .. }
        | Screen::WifiList { scroller, .. }
        | Screen::EsimStatus { scroller, .. }
        | Screen::Device { scroller, .. }
        | Screen::PrimeQr { scroller, .. }
        | Screen::Software { scroller, .. }
        | Screen::BranchSelect { scroller, .. }
        | Screen::Firehose { scroller, .. }
        | Screen::Developer { scroller, .. }
        | Screen::AlphaLongConfirm { scroller, .. }
        | Screen::Description { scroller, .. } => {
          let d = scroller.handle_touch(ev, true);
          if d {
            self.pressed_id = None;
          }
          (scroller.offset, d)
        }
        _ => (0.0, false),
      }
    };

    if ev.pressed {
      self.press_start = ev.t;
      self.press_x = ev.x;
      self.press_y = ev.y;
      self.long_press_fired = false;
      self.pressed_id = hit_test_carousel(&items, offset, ev.x, ev.y);
    } else if ev.down {
      if (ev.x - self.press_x).hypot(ev.y - self.press_y) > 16.0 {
        self.pressed_id = None;
      }
    } else if ev.released {
      let clicked = if !dragged && !self.long_press_fired {
        self.pressed_id.take()
      } else {
        self.pressed_id = None;
        None
      };
      if let Some(id) = clicked {
        self.handle_carousel_click(&id, st, ev.t);
      }
    }
  }

  fn handle_offroad_alert_tap(&mut self, v_offset: f32, ty: f32, st: &mut UiState, now: f64) {
    let alerts = st.cached_offroad_alerts.clone();
    let mut y = 26.0 - v_offset;
    for a in &alerts {
      let h = estimate_alert_card_h(&a.title, &a.body);
      if ty >= y && ty <= y + h {
        match a.key.as_str() {
          "UpdateAvailable" => {
            st.params.put_bool("DoReboot", true);
          }
          "Offroad_Pairing" => {
            self.push_prime_qr(st, now);
          }
          "Offroad_ExcessiveActuation" => {
            self.push_engaged_confirm(
              st,
              now,
              "uninstall",
              "slide to\nuninstall".into(),
              "icons_mici/settings/device/uninstall.png",
              false,
              false,
              ConfirmAction::Uninstall,
            );
          }
          _ => {}
        }
        return;
      }
      y += h + 12.0;
    }
  }

  fn build_top_items(&self, st: &UiState) -> Vec<CarouselItem> {
    let Some(top) = self.stack.last() else {
      return Vec::new();
    };
    self.build_items_for(top, st)
  }

  fn find_item_description(&self, id: &str, st: &UiState) -> Option<(String, &'static str, Option<(&'static str, u32, u32)>)> {
    self
      .build_top_items(st)
      .into_iter()
      .find(|i| i.id == id && !i.description.is_empty())
      .map(|i| (i.title, i.description, i.icon))
  }

  fn build_items_for(&self, screen: &Screen, st: &UiState) -> Vec<CarouselItem> {
    match screen {
      Screen::Settings { .. } => {
        let mut items = Vec::new();
        if !self.build_info.is_empty() {
          let prof = self.build_info.get("profile").cloned().unwrap_or_else(|| "base".into());
          items.push(
            CarouselItem::rect_btn("profiles", "profiles", prof)
              .with_title_fs(60.0)
              .with_icon("icons_mici/settings/software.png", 64, 75),
          );
        }
        items.push(
          CarouselItem::rect_btn("driving", "driving", "")
            .with_title_fs(64.0)
            .with_icon("icons_mici/wheel.png", 64, 64),
        );
        items.push(
          CarouselItem::rect_btn("network", "network", "")
            .with_title_fs(64.0)
            .with_icon("icons_mici/settings/network/wifi_strength_full.png", 76, 56),
        );
        items.push(
          CarouselItem::rect_btn("device", "device", "")
            .with_title_fs(64.0)
            .with_icon("icons_mici/settings/device_icon.png", 72, 58),
        );
        items.push(
          CarouselItem::rect_btn("software", "software", "")
            .with_title_fs(64.0)
            .with_icon("icons_mici/settings/software.png", 64, 75),
        );
        items.push(
          CarouselItem::rect_btn("firehose", "firehose", "")
            .with_title_fs(64.0)
            .with_icon("icons_mici/settings/firehose.png", 52, 62),
        );
        items.push(
          CarouselItem::rect_btn("developer", "developer", "")
            .with_title_fs(64.0)
            .with_icon("icons_mici/settings/developer_icon.png", 64, 60),
        );
        items
      }
      Screen::Profiles { cache, switching, .. } => {
        let active = self.build_info.get("profile").map(|s| s.as_str()).unwrap_or("base");
        let active_k = self.build_info.get("kernel").map(|s| s.as_str()).unwrap_or("");
        let mut items = Vec::new();
        let lw_sub = if switching.as_deref() == Some("last-working") {
          let needs_rb = cache
            .last_working
            .as_ref()
            .map(|l| !active_k.is_empty() && !l.kernel.is_empty() && l.kernel != active_k)
            .unwrap_or(false);
          if needs_rb { "rebooting...".to_string() } else { "reverting...".to_string() }
        } else {
          match &cache.last_working {
            None => "none recorded yet".to_string(),
            Some(l) if l.active => format!("active · {} ({})", l.profile, l.rev),
            Some(l) => {
              if l.distance_mi > 0.0 {
                format!("{} · {} · {:.1}mi", l.profile, l.rev, l.distance_mi)
              } else {
                format!("{} · {}", l.profile, l.rev)
              }
            }
          }
        };
        let lw_enabled = cache.last_working.as_ref().map(|l| !l.active).unwrap_or(false) && switching.is_none();
        items.push(
          CarouselItem::rect_btn("revert_lw", "revert: last working", lw_sub)
            .with_icon("icons_mici/setup/warning.png", 64, 64)
            .with_enabled(lw_enabled)
            .with_desc("Revert to the pinned NixOS specialisation from the last clean drive."),
        );
        for name in &cache.profiles {
          let is_act = name == active;
          let meta = cache.metas.get(name);
          let needs_rb = !active_k.is_empty()
            && meta
              .and_then(|m| m.get("kernel"))
              .map(|k| k.as_str() != active_k)
              .unwrap_or(false);
          let sub = if switching.as_deref() == Some(name.as_str()) {
            if needs_rb { "rebooting...".to_string() } else { "switching...".to_string() }
          } else if is_act {
            "active".to_string()
          } else {
            profile_desc(name, needs_rb, meta.and_then(|m| m.get("kernel")).map(|s| s.as_str()))
          };
          let icon = if is_act {
            ("icons_mici/setup/driver_monitoring/dm_check.png", 64, 64)
          } else {
            ("icons_mici/settings/software.png", 64, 75)
          };
          items.push(
            CarouselItem::rect_btn(format!("prof:{}", name), name, sub)
              .with_icon(icon.0, icon.1, icon.2)
              .with_enabled(is_act || switching.is_none())
              .with_desc("Switch NixOS specialisation. Cross-kernel switches use 2-try automatic rollback."),
          );
        }
        let rev = self.build_info.get("nixpilot_rev").map(|s| s.as_str()).unwrap_or("unknown");
        let mut status = format!("{} · {} · {}", active, rev, cache.kernel_rel);
        if !cache.trial_state.is_empty() && cache.trial_state != "confirmed" {
          status.push_str(&format!(" ({})", cache.trial_state));
        }
        if let Some(lw) = &cache.last_working {
          status.push_str(&format!("\nlast ok: {} ({})", lw.profile, lw.rev));
        }
        status.push_str(&format!("\nwifi: {}  ts: {}", cache.wlan_ip, cache.ts_ip));
        items.push(CarouselItem::grey_card("nix_status", "nixpilot status", status, 476.0));
        items
      }
      Screen::Driving { .. } => {
        let cur_pers = if st.started { st.personality } else { st.personality_param };
        let pers_lbl = match cur_pers {
          0 => "aggressive",
          2 => "relaxed",
          _ => "standard",
        };
        let mut items = Vec::new();
        if !st.cp.loaded || st.has_longitudinal_control() {
          items.push(
            CarouselItem::rect_btn("personality", "driving personality", pers_lbl)
              .with_multi_toggle(cur_pers, 3)
              .with_desc("Standard is recommended. Aggressive follows closer and accelerates faster; Relaxed leaves more space."),
          );
        }
        if st.cp.loaded && st.has_longitudinal_control() && !st.cp.pcm_cruise {
          let kph = st.initial_cruise_speed_kph;
          let val = if st.is_metric {
            format!("{} kph", kph)
          } else {
            format!("{} mph", (kph as f32 * 0.621371).round() as i32)
          };
          items.push(
            CarouselItem::rect_btn("init_cruise", "initial max speed", val)
              .with_icon("icons_mici/longitudinal/speed_dial.png", 75, 64)
              .with_desc("The initial max speed set when engaging openpilot from a stop or below this speed."),
          );
        }
        let show_subaru = !st.cp.loaded
          || (st.cp.brand == "subaru" && !st.has_longitudinal_control() && (st.cp.safety_param_0 & 32) != 0);
        if show_subaru {
          items.push(
            CarouselItem::rect_btn("p:AlwaysOnLateral", "always-on lateral", "")
              .with_toggle(st.always_on_lateral)
              .with_enabled(!st.engaged)
              .with_desc("Keep openpilot steering active while Cruise Main is on, including through stops."),
          );
          items.push(
            CarouselItem::rect_btn("p:EarlyE2ENavEnabled", "early e2e turns", "")
              .with_toggle(st.early_e2e_nav)
              .with_enabled(!st.engaged)
              .with_desc("Keep MADS steering live through low-speed turns and feed nav/blinker turn desires."),
          );
          items.push(
            CarouselItem::rect_btn("p:EarlyE2EConfirmTurns", "confirm nav turns", "")
              .with_toggle(st.confirm_nav_turns)
              .with_enabled(!st.engaged)
              .with_desc("Require matching turn signal before firing 90-degree nav turns."),
          );
        }
        let jl_on = st.jetlink_link != 0;
        let jl_sub = match st.jetlink_link {
          1 => "usb",
          2 => "ios",
          3 => "5ghz wifi",
          _ => "local only",
        };
        items.push(
          CarouselItem::rect_btn("jetlink_toggle", "jetlink", jl_sub)
            .with_toggle(jl_on)
            .with_enabled(!st.started)
            .with_desc("Offload large driving model to Orin NX over 5 GHz Wi-Fi; falls back to local model automatically if unreachable."),
        );
        items.push(
          CarouselItem::rect_btn("p:AlwaysOnDM", "always-on driver monitor", "")
            .with_toggle(st.always_on_dm)
            .with_enabled(!st.always_on_dm_lock)
            .with_desc("Monitor the driver even when openpilot is not engaged."),
        );
        items.push(
          CarouselItem::rect_btn("p:IsLdwEnabled", "lane departure warnings", "")
            .with_toggle(st.is_ldw_enabled)
            .with_desc("Warn when drifting across a lane line above 31 mph without a turn signal."),
        );
        items.push(
          CarouselItem::rect_btn("p:OpenpilotEnabledToggle", "enable openpilot", "")
            .with_toggle(st.openpilot_enabled_toggle)
            .with_enabled(!st.engaged)
            .with_desc("Enable to use openpilot driver assistance."),
        );
        items
      }
      Screen::InitialCruiseSpeed { options, .. } => {
        let cur_kph = st.initial_cruise_speed_kph;
        let cur_disp = if st.is_metric {
          cur_kph
        } else {
          ((cur_kph as f32 * 0.621371) / 5.0).round() as i32 * 5
        };
        let unit = if st.is_metric { "kph" } else { "mph" };
        options
          .iter()
          .map(|&v| {
            CarouselItem::rect_btn(
              format!("set_ics:{}", v),
              format!("{} {}", v, unit),
              if v == cur_disp { "selected" } else { "" },
            )
            .with_check_prefix(v == cur_disp)
          })
          .collect()
      }
      Screen::Network { .. } => {
        let w = self.net.wifi.lock().map(|g| g.clone()).unwrap_or_default();
        let modem = read_modem_snapshot();
        let (wifi_title, wifi_sub, wifi_icon) = if w.tethering_active {
          (
            w.tethering_ssid.clone(),
            if !w.ipv4_address.is_empty() { w.ipv4_address.clone() } else { "tethering".to_string() },
            ("icons_mici/settings/network/wifi_strength_full.png", 64, 47),
          )
        } else if let Some(ref c) = w.connecting_ssid {
          (
            normalize_ssid(c),
            "connecting...".to_string(),
            ("icons_mici/settings/network/wifi_strength_medium.png", 64, 47),
          )
        } else if !w.active_ssid.is_empty() {
          let strength = w.networks.iter().find(|n| n.ssid == w.active_ssid).map(|n| n.strength).unwrap_or(80);
          let ic = if strength >= 75 {
            "icons_mici/settings/network/wifi_strength_full.png"
          } else if strength >= 25 {
            "icons_mici/settings/network/wifi_strength_medium.png"
          } else {
            "icons_mici/settings/network/wifi_strength_low.png"
          };
          (
            normalize_ssid(&w.active_ssid),
            if !w.ipv4_address.is_empty() { w.ipv4_address.clone() } else { "obtaining IP...".to_string() },
            (ic, 64, 47),
          )
        } else {
          (
            "wi-fi".to_string(),
            "not connected".to_string(),
            ("icons_mici/settings/network/wifi_strength_slash.png", 64, 56),
          )
        };

        let esim_sub = if !modem.operator.is_empty() {
          if !modem.ip.is_empty() {
            format!("{} · {}", modem.operator, modem.ip)
          } else {
            modem.operator.clone()
          }
        } else if !modem.ip.is_empty() {
          modem.ip.clone()
        } else {
          "not connected".to_string()
        };
        let cell_icon = if modem.ip.is_empty() {
          "icons_mici/settings/network/cell_strength_none.png"
        } else if modem.signal_dbm >= -85 {
          "icons_mici/settings/network/cell_strength_full.png"
        } else if modem.signal_dbm >= -95 {
          "icons_mici/settings/network/cell_strength_high.png"
        } else if modem.signal_dbm >= -105 {
          "icons_mici/settings/network/cell_strength_medium.png"
        } else {
          "icons_mici/settings/network/cell_strength_low.png"
        };

        let metered_idx = match w.metered.as_str() {
          "metered" => 1,
          "unmetered" => 2,
          _ => 0,
        };
        let mut items = vec![
          CarouselItem::rect_btn("wifi_list", wifi_title, wifi_sub).with_icon(wifi_icon.0, wifi_icon.1, wifi_icon.2),
          CarouselItem::rect_btn("esim_ui", "cellular / eSIM", esim_sub).with_icon(cell_icon, 64, 47),
          CarouselItem::rect_btn("net_metered", "network usage", &w.metered)
            .with_multi_toggle(metered_idx, 3)
            .with_enabled(!w.tethering_active && !w.ipv4_address.is_empty())
            .with_desc("Metered prevents large uploads on this Wi-Fi connection."),
          CarouselItem::rect_btn("tethering_toggle", "enable tethering", "")
            .with_toggle(w.tethering_active)
            .with_desc("Share internet connection through a Wi-Fi hotspot."),
          CarouselItem::rect_btn("tethering_pw", "tethering password", "")
            .with_icon("icons_mici/settings/network/tethering.png", 64, 54)
            .with_desc("Change the password used by your device's Wi-Fi hotspot."),
        ];
        // Hide advanced cellular settings on full comma Prime (matches network_layout.py:113-117)
        if !st.prime_type.is_full_prime() {
          items.push(
            CarouselItem::rect_btn("p:GsmRoaming", "enable roaming", "")
              .with_toggle(st.gsm_roaming)
              .with_desc("Allow cellular data while roaming on partner networks."),
          );
          items.push(
            CarouselItem::rect_btn("gsm_apn", "apn settings", "edit")
              .with_desc("Configure a custom cellular Access Point Name (leave blank for automatic)."),
          );
          items.push(
            CarouselItem::rect_btn("p:GsmMetered", "cellular metered", "")
              .with_toggle(st.gsm_metered)
              .with_desc("Treat cellular connection as metered to prevent large driving data uploads."),
          );
        }
        items
      }
      Screen::WifiList { .. } => {
        let w = self.net.wifi.lock().map(|g| g.clone()).unwrap_or_default();
        let mut items = vec![
          CarouselItem::rect_btn("wifi_qr_scan", "scan qr", "join via camera")
            .with_icon("icons_mici/settings/device/cameras.png", 64, 64)
            .with_desc("Point a standard Wi-Fi QR code at the cabin camera to connect automatically."),
        ];
        for n in &w.networks {
          let err_msg = w
            .connect_error
            .as_ref()
            .filter(|(s, _)| s == &n.ssid)
            .map(|(_, e)| e.as_str());
          let is_conn_attempt = w.connecting_ssid.as_deref() == Some(n.ssid.as_str());
          let (sub, card_enabled) = if n.is_tethering {
            ("tethering".to_string(), false)
          } else if is_conn_attempt {
            ("connecting...".to_string(), false)
          } else if n.connected {
            let s = if !w.ipv4_address.is_empty() {
              format!("connected · {}", w.ipv4_address)
            } else {
              "connected".to_string()
            };
            (s, false)
          } else if n.unsupported {
            ("unsupported".to_string(), false)
          } else if let Some(err) = err_msg {
            (err.to_string(), true)
          } else if n.saved {
            ("connect".to_string(), true)
          } else {
            (format!("{}%", n.strength), true)
          };
          items.push(CarouselItem {
            id: format!("wifi_conn:{}", n.ssid),
            title: n.ssid.clone(),
            subtitle: sub,
            icon: None,
            enabled: card_enabled,
            kind: ItemKind::WifiCard {
              ssid: n.ssid.clone(),
              strength: n.strength,
              secured: n.secured,
              connected: n.connected,
              forget_id: if n.is_tethering { None } else { n.network_id },
            },
            red: false,
            toggle: None,
            multi_toggle: None,
            title_fs: None,
            check_prefix: false,
            width: 402.0,
            description: "",
          });
        }
        items.push(CarouselItem {
          id: "wifi_scanning".into(),
          title: String::new(),
          subtitle: if w.status_msg.is_empty() || w.scanning {
            "searching for networks".into()
          } else {
            w.status_msg.clone()
          },
          icon: None,
          enabled: false,
          kind: ItemKind::ScanningCard,
          red: false,
          toggle: None,
          multi_toggle: None,
          title_fs: None,
          check_prefix: false,
          width: 402.0,
          description: "",
        });
        items
      }
      Screen::EsimStatus { .. } => {
        let m = read_modem_snapshot();
        vec![
          CarouselItem::grey_card(
            "modem_info",
            if m.operator.is_empty() { "cellular modem" } else { &m.operator },
            format!(
              "state: {}  tech: {}\nip: {}\nsignal: {} dBm",
              if m.state.is_empty() { "ready" } else { &m.state },
              if m.technology.is_empty() { "LTE" } else { &m.technology },
              if m.ip.is_empty() { "offline" } else { &m.ip },
              m.signal_dbm
            ),
            476.0,
          ),
          CarouselItem::grey_card(
            "sim_ids",
            "SIM / IMEI",
            format!(
              "IMEI: {}\nICCID: {}",
              if m.imei.is_empty() { "n/a" } else { &m.imei },
              if m.iccid.is_empty() { "n/a" } else { &m.iccid }
            ),
            476.0,
          ),
        ]
      }
      Screen::Device { .. } => {
        let dongle = if st.dongle_id.is_empty() { "N/A".to_string() } else { st.dongle_id.clone() };
        let serial = if st.hardware_serial.is_empty() { "N/A".to_string() } else { st.hardware_serial.clone() };
        let (pair_title, pair_sub, pair_icon) = if st.prime_type.is_paired() {
          let sub = match st.prime_type {
            PrimeType::Lite => "prime lite",
            PrimeType::Magenta | PrimeType::Blue | PrimeType::MagentaNew | PrimeType::Purple => "prime",
            _ => "upgrade to prime",
          };
          ("paired", sub, ("icons_mici/settings/comma_icon.png", 33, 60))
        } else {
          ("pair to connect", "connect.comma.ai", ("icons_mici/settings/comma_icon.png", 33, 60))
        };
        let mut items = vec![
          CarouselItem::info_panel("dev_info", "device ID", dongle, "serial", serial, 380.0),
          CarouselItem::rect_btn("pair", pair_title, pair_sub)
            .with_icon(pair_icon.0, pair_icon.1, pair_icon.2)
            .with_desc("Pair your device with comma connect to view drives and manage prime."),
          CarouselItem::rect_btn("p:IsMetric", "use metric units", "")
            .with_toggle(st.is_metric)
            .with_desc("Display speed in km/h instead of mph."),
          CarouselItem::rect_btn("p:RecordFront", "record & upload cabin camera", "")
            .with_toggle(st.record_front)
            .with_enabled(!st.engaged && !st.record_front_lock)
            .with_desc("Upload data from the driver facing camera to help improve the driver monitoring algorithm."),
          CarouselItem::rect_btn("p:RecordAudio", "record & upload mic audio", "")
            .with_toggle(st.record_audio_param)
            .with_enabled(!st.engaged)
            .with_desc("Record and upload microphone audio while driving."),
          CarouselItem::rect_btn("cabin_preview", "driver\ncamera preview", "")
            .with_icon("icons_mici/settings/device/cameras.png", 64, 64)
            .with_enabled(!st.started)
            .with_desc("Preview the driver facing camera to ensure the driver is clearly visible."),
          CarouselItem::rect_btn("regulatory", "regulatory info", "")
            .with_icon("icons_mici/settings/device/info.png", 64, 64)
            .with_desc("View FCC and ISED Canada regulatory compliance information."),
          CarouselItem::rect_btn("reset_calib", "reset calibration", "")
            .with_icon("icons_mici/settings/device/lkas.png", 122, 64)
            .with_desc("Reset camera extrinsics calibration. Requires driving above 15 mph to recalibrate."),
          CarouselItem::circle_btn("reboot", "icons_mici/settings/device/reboot.png", 64, 70, false, None),
        ];
        if !st.ignition {
          items.push(CarouselItem::circle_btn("poweroff", "icons_mici/settings/device/power.png", 64, 66, true, None));
        }
        items
      }
      Screen::PrimeQr { .. } => vec![
        CarouselItem::grey_card("qr_slot", "", "", 220.0),
        CarouselItem::grey_card(
          "qr_finish",
          "finish setup",
          "scan QR code or visit connect.comma.ai",
          440.0,
        ),
        CarouselItem::grey_card(
          "qr_info",
          "",
          "connect lets you review recent driving footage and bookmark events.",
          460.0,
        ),
      ],
      Screen::Software { .. } => {
        let cur_desc = st.updater_current_desc.as_str();
        let (ver_line, branch_line) = if let Some((l1, l2)) = cur_desc.split_once(" / ") {
          (l1.trim().to_string(), l2.trim().to_string())
        } else {
          let ver = if st.version.is_empty() { "unknown".to_string() } else { st.version.clone() };
          let branch = if st.git_branch.is_empty() { "nixpilot".to_string() } else { st.git_branch.clone() };
          let commit: String = st.git_commit.chars().take(7).collect();
          (ver, format!("{} ({})", branch, commit))
        };
        let state = st.updater_state.as_str();
        let fetch_avail = st.updater_fetch_available;
        let failed_cnt = st.update_failed_count;
        let check_title = if fetch_avail {
          "download update"
        } else if failed_cnt > 0 {
          "failed to update"
        } else {
          "check for update"
        };
        let mut items = vec![
          CarouselItem::info_panel("sw_info", "version", ver_line, "branch", branch_line, 380.0),
          CarouselItem::rect_btn("check_update", check_title, state)
            .with_icon("icons_mici/settings/device/update.png", 64, 75)
            .with_enabled(!st.started),
        ];
        if !st.started && st.update_available {
          let new_desc = if st.updater_new_desc.is_empty() {
            "reboot to apply".to_string()
          } else {
            st.updater_new_desc.clone()
          };
          items.push(
            CarouselItem::rect_btn("install_update", "install now", new_desc)
              .with_icon("icons_mici/settings/device/reboot.png", 64, 70),
          );
        }
        let target_branch = if !st.updater_target_branch.is_empty() {
          st.updater_target_branch.clone()
        } else if !st.git_branch.is_empty() {
          st.git_branch.clone()
        } else {
          "default".to_string()
        };
        if !st.updater_available_branches.trim().is_empty() {
          items.push(
            CarouselItem::rect_btn("target_branch", "target branch", target_branch)
              .with_enabled(!st.started)
              .with_desc("Select the git branch to download openpilot updates from."),
          );
        }
        items.push(
          CarouselItem::rect_btn("uninstall", "uninstall openpilot", "")
            .with_icon("icons_mici/settings/device/uninstall.png", 64, 64)
            .with_desc("Remove openpilot and reset device software."),
        );
        items
      }
      Screen::BranchSelect { branches, .. } => {
        let cur = st.updater_target_branch.as_str();
        branches
          .iter()
          .map(|b| {
            CarouselItem::rect_btn(format!("set_branch:{}", b), b, if b == cur { "selected" } else { "" })
              .with_check_prefix(b == cur)
          })
          .collect()
      }
      Screen::Firehose { .. } => {
        // Exact JSON key is `"firehose"` (firehose.py:55), NOT `"segments"`!
        let count = st.firehose_count;
        let active = !st.net_metered && st.net_type != NetType::None;
        let mut items = vec![
          CarouselItem::grey_card(
            "fh_status",
            "firehose mode",
            if active { "active" } else { "connect to an\nunmetered network" },
            440.0,
          )
          .with_icon("icons_mici/settings/firehose.png", 52, 62)
          .with_check_prefix(active),
        ];
        if count > 0 {
          items.push(CarouselItem::grey_card(
            "fh_count",
            "uploaded segments:",
            format_with_commas(count),
            400.0,
          ));
        }
        items.push(CarouselItem::grey_card(
          "fh_c1",
          "",
          "Firehose training maximizes your training data uploads to improve openpilot's driving models.",
          476.0,
        ));
        items.push(CarouselItem::grey_card(
          "fh_c2",
          "",
          "More data means better models. Connect to Wi-Fi while parked to upload driving segments.",
          476.0,
        ));
        items
      }
      Screen::Developer { .. } => {
        let gh = if self.ssh_fetch_loading {
          "loading...".to_string()
        } else if st.github_username.is_empty() {
          "not set".to_string()
        } else {
          st.github_username.clone()
        };
        let jl_idx = st.jetlink_link.clamp(0, 3) as usize;
        let jl = match jl_idx {
          1 => "usb",
          2 => "ios",
          3 => "wifi",
          _ => "off",
        };
        let mut items = vec![
          CarouselItem::circle_btn("p:AdbEnabled", "icons_mici/adb_short.png", 82, 82, false, Some(st.adb_enabled))
            .with_enabled(!st.started && jl_idx == 0)
            .with_desc("Enable Android Debug Bridge (ADB) over USB or network."),
          CarouselItem::circle_btn("p:SshEnabled", "icons_mici/ssh_short.png", 82, 82, false, Some(st.ssh_enabled))
            .with_desc("Enable SSH access using your configured GitHub SSH keys."),
          CarouselItem::rect_btn("ssh_keys", "ssh keys", gh)
            .with_icon("icons_mici/settings/developer/ssh.png", 56, 64)
            .with_enabled(!self.ssh_fetch_loading)
            .with_desc("Enter your GitHub username to download your public SSH keys from github.com/<user>.keys."),
        ];
        if !st.is_release {
          items.push(
            CarouselItem::rect_btn("p:JoystickDebugMode", "joystick debug\nmode", "")
              .with_toggle(st.joystick_debug_mode)
              .with_enabled(!st.started)
              .with_desc("Use a joystick to manually send gas, brake, and steering commands for testing."),
          );
          items.push(
            CarouselItem::rect_btn("p:LongitudinalManeuverMode", "longitudinal maneuver mode", "")
              .with_toggle(st.longitudinal_maneuver_mode)
              .with_enabled(!st.started && st.cp.loaded && st.has_longitudinal_control())
              .with_desc("Run repeatable longitudinal acceleration and braking test maneuvers."),
          );
          items.push(
            CarouselItem::rect_btn("p:LateralManeuverMode", "lateral maneuver mode", "")
              .with_toggle(st.lateral_maneuver_mode)
              .with_enabled(!st.started && st.cp.loaded)
              .with_desc("Run repeatable lateral steering test maneuvers."),
          );
          if st.cp.alpha_long_available {
            items.push(
              CarouselItem::rect_btn("alpha_long", "alpha longitudinal", "")
                .with_toggle(st.alpha_long_enabled)
                .with_enabled(!st.engaged)
                .with_desc("Enable experimental openpilot longitudinal control (disables stock AEB on some cars)."),
            );
          }
        }
        items.push(
          CarouselItem::rect_btn("p:ShowDebugInfo", "ui debug mode", "")
            .with_toggle(st.show_debug_info)
            .with_desc("Show touch locations and UI frame rate."),
        );
        if !st.is_release {
          items.push(
            CarouselItem::rect_btn("p:NavigationEnabled", "navigation (alpha)", "")
              .with_toggle(st.navigation_enabled)
              .with_desc("Enable split-screen turn-by-turn navigation panel onroad."),
          );
        }
        items.push(
          CarouselItem::rect_btn("jetlink_cycle", "jetlink", jl)
            .with_multi_toggle(jl_idx, 4)
            .with_enabled(!st.started)
            .with_desc("Run large driving models on an external host (off / usb / ios / wifi)."),
        );
        items
      }
      Screen::AlphaLongConfirm { .. } => vec![
        CarouselItem::grey_card(
          "al_1",
          "alpha longitudinal",
          "On this car, openpilot longitudinal control is in alpha and may disable stock AEB.",
          476.0,
        ),
        CarouselItem::grey_card(
          "al_2",
          "stay alert",
          "You remain responsible for safe vehicle operation at all times.",
          476.0,
        ),
        CarouselItem::circle_btn(
          "alpha_long_confirm_btn",
          "icons_mici/setup/driver_monitoring/dm_check.png",
          64,
          64,
          false,
          None,
        ),
      ],
      Screen::Description { title, icon, cards, .. } => {
        let mut items = vec![CarouselItem::grey_card("desc_head", title, "scroll for details", 420.0)];
        if let Some((rel, iw, ih)) = icon {
          items[0].icon = Some((rel, *iw, *ih));
        }
        for (i, c) in cards.iter().enumerate() {
          items.push(CarouselItem::grey_card(format!("desc_{}", i), "", c, 476.0));
        }
        items
      }
      _ => Vec::new(),
    }
  }

  fn handle_carousel_click(&mut self, id: &str, st: &mut UiState, now: f64) {
    // Generic boolean param toggles (`p:<Key>`) with mutual exclusion for test modes
    if let Some(key) = id.strip_prefix("p:") {
      let next = !st.params.get_bool(key);
      st.params.put_bool(key, next);
      if next {
        match key {
          "JoystickDebugMode" => {
            st.params.put_bool("LongitudinalManeuverMode", false);
            st.params.put_bool("LateralManeuverMode", false);
          }
          "LongitudinalManeuverMode" => {
            st.params.put_bool("JoystickDebugMode", false);
            st.params.put_bool("LateralManeuverMode", false);
          }
          "LateralManeuverMode" => {
            st.params.put_bool("JoystickDebugMode", false);
            st.params.put_bool("LongitudinalManeuverMode", false);
          }
          _ => {}
        }
      }
      if matches!(
        key,
        "AlwaysOnLateral"
          | "EarlyE2ENavEnabled"
          | "EarlyE2EConfirmTurns"
          | "OpenpilotEnabledToggle"
          | "RecordFront"
          | "RecordAudio"
          | "JoystickDebugMode"
          | "LongitudinalManeuverMode"
          | "LateralManeuverMode"
      ) {
        st.params.put_bool("OnroadCycleRequested", true);
      }
      st.refresh_params();
      return;
    }

    match id {
      "profiles" => {
        self.build_info = read_nixpilot_build();
        self.stack.push(Screen::Profiles {
          chrome: NavChrome::new(now),
          scroller: HScroller::new(None, true),
          cache: ProfilesCache::load(),
          switching: None,
        });
      }
      "driving" => self.stack.push(Screen::Driving {
        chrome: NavChrome::new(now),
        scroller: HScroller::new(None, true),
      }),
      "network" => {
        self.net.refresh_async(false);
        self.stack.push(Screen::Network {
          chrome: NavChrome::new(now),
          scroller: HScroller::new(None, true),
        });
      }
      "device" => self.stack.push(Screen::Device {
        chrome: NavChrome::new(now),
        scroller: HScroller::new(None, true),
      }),
      "software" => self.stack.push(Screen::Software {
        chrome: NavChrome::new(now),
        scroller: HScroller::new(None, true),
      }),
      "firehose" => self.stack.push(Screen::Firehose {
        chrome: NavChrome::new(now),
        scroller: HScroller::new(None, true),
      }),
      "developer" => self.stack.push(Screen::Developer {
        chrome: NavChrome::new(now),
        scroller: HScroller::new(None, true),
      }),
      "revert_lw" => {
        if st.started {
          self.push_info_dialog(now, "park first", "Park the vehicle before reverting NixOS profiles.");
          return;
        }
        let active_k = self.build_info.get("kernel").map(|s| s.as_str()).unwrap_or("");
        if let Some(lw) = read_last_working() {
          let needs_rb = !active_k.is_empty() && !lw.kernel.is_empty() && lw.kernel != active_k;
          let title = if needs_rb {
            format!("reboot: revert\n{}", lw.profile)
          } else {
            format!("slide: revert\n{} ({})", lw.profile, lw.rev)
          };
          self.stack.push(Screen::Confirm {
            chrome: NavChrome::new(now),
            slider: ConfirmSlider::new(title, "icons_mici/setup/warning.png".into(), false),
            action: ConfirmAction::RevertLastWorking,
            require_disengaged: true,
          });
        }
      }
      s if s.starts_with("prof:") => {
        let name = s.trim_start_matches("prof:").to_string();
        let active = self.build_info.get("profile").map(|x| x.as_str()).unwrap_or("base");
        if name != active {
          if st.started {
            self.push_info_dialog(now, "park first", "Park the vehicle before switching NixOS profiles.");
            return;
          }
          let active_k = self.build_info.get("kernel").map(|x| x.as_str()).unwrap_or("");
          let meta = read_profile_meta(&name);
          let needs_rb = !active_k.is_empty()
            && meta.get("kernel").map(|k| k.as_str() != active_k).unwrap_or(false);
          let is_long = name == "long" || name.ends_with("-long");
          let title = if needs_rb && is_long {
            format!("reboot: {}\n(no AEB)", name)
          } else if needs_rb {
            format!("reboot: {}\n(2-try)", name)
          } else if is_long {
            format!("slide: {}\n(no AEB)", name)
          } else {
            format!("slide to switch:\n{}", name)
          };
          let icon = if is_long || needs_rb {
            "icons_mici/setup/warning.png"
          } else {
            "icons_mici/setup/driver_monitoring/dm_check.png"
          };
          self.stack.push(Screen::Confirm {
            chrome: NavChrome::new(now),
            slider: ConfirmSlider::new(title, icon.into(), is_long),
            action: ConfirmAction::SwitchProfile(name),
            require_disengaged: true,
          });
        }
      }
      "personality" => {
        let cur = if st.started { st.personality } else { st.personality_param };
        let next = (cur + 1) % 3;
        st.params.put_str("LongitudinalPersonality", &next.to_string());
        st.refresh_params();
      }
      "init_cruise" => {
        // Exact display-unit ranges matching `initial_cruise_speed.py` (NO 0/"off"!)
        let opts: Vec<i32> = if st.is_metric {
          (40..=145).step_by(5).collect()
        } else {
          (25..=90).step_by(5).collect()
        };
        self.stack.push(Screen::InitialCruiseSpeed {
          chrome: NavChrome::new(now),
          scroller: HScroller::new(None, true),
          options: opts,
        });
      }
      s if s.starts_with("set_ics:") => {
        if let Ok(v) = s.trim_start_matches("set_ics:").parse::<i32>() {
          let kph = if st.is_metric { v } else { (v as f32 * 1.60934).round() as i32 }.clamp(40, 145);
          st.params.put_str("InitialCruiseSpeedKph", &kph.to_string());
          st.refresh_params();
          self.stack.pop();
        }
      }
      "wifi_list" => {
        self.net.refresh_async(true);
        self.stack.push(Screen::WifiList {
          chrome: NavChrome::new(now),
          scroller: HScroller::new(None, true),
          last_scan: now,
        });
      }
      "wifi_qr_scan" => {
        st.params.put_bool("IsDriverViewEnabled", true);
        self.stack.push(Screen::WifiQrScan {
          chrome: NavChrome::new(now),
          last_scan_at: now - 1.0,
          scan_busy: Arc::new(AtomicBool::new(false)),
          scan_result: Arc::new(Mutex::new(None)),
          status_text: String::new(),
          status_until: 0.0,
          matched_at: None,
          center_crop: false,
        });
      }
      s if s.starts_with("wifi_conn:") => {
        let ssid = s.trim_start_matches("wifi_conn:").to_string();
        let (found, needs_reauth) = self
          .net
          .wifi
          .lock()
          .ok()
          .map(|w| {
            let net = w.networks.iter().find(|n| n.ssid == ssid).cloned();
            let bad_pw = w
              .connect_error
              .as_ref()
              .map(|(es, msg)| es == &ssid && msg.contains("password"))
              .unwrap_or(false);
            (net, bad_pw)
          })
          .unwrap_or((None, false));
        if let Some(n) = found {
          if n.connected || n.is_tethering || n.unsupported {
            return;
          }
          if (n.saved && !needs_reauth) || !n.secured {
            self.net.connect_async(n.ssid, None, n.network_id);
          } else {
            self.stack.push(Screen::Input {
              chrome: NavChrome::new(now).with_back_area(0.20),
              dialog: InputDialog::new(format!("password for {}...", normalize_ssid(&n.ssid)), String::new(), 8, 63),
              action: InputAction::WifiPassword(n.ssid),
            });
          }
        }
      }
      s if s.starts_with("wifi_forget:") => {
        if let Ok(nid) = s.trim_start_matches("wifi_forget:").parse::<i32>() {
          let ssid = self
            .net
            .wifi
            .lock()
            .ok()
            .and_then(|w| w.networks.iter().find(|n| n.network_id == Some(nid)).map(|n| normalize_ssid(&n.ssid)))
            .unwrap_or_else(|| "wi-fi".into());
          self.stack.push(Screen::Confirm {
            chrome: NavChrome::new(now),
            slider: ConfirmSlider::new(
              format!("slide to forget\n{}", ssid),
              "icons_mici/settings/network/new/trash.png".into(),
              true,
            ),
            action: ConfirmAction::ForgetWifi(nid),
            require_disengaged: false,
          });
        }
      }
      "esim_ui" => self.stack.push(Screen::EsimStatus {
        chrome: NavChrome::new(now),
        scroller: HScroller::new(None, true),
      }),
      "net_metered" => {
        let (ssid, next) = {
          let w = self.net.wifi.lock().map(|g| g.clone()).unwrap_or_default();
          let next = match w.metered.as_str() {
            "default" => "metered",
            "metered" => "unmetered",
            _ => "default",
          };
          (w.active_ssid, next.to_string())
        };
        if !ssid.is_empty() {
          self.net.set_metered_async(ssid, next);
        }
      }
      "tethering_toggle" => {
        let (cur, pw) = {
          let w = self.net.wifi.lock().map(|g| g.clone()).unwrap_or_default();
          (w.tethering_active, w.tethering_password)
        };
        self.net.set_tethering_async(!cur, pw, !st.prime_type.is_full_prime());
      }
      "tethering_pw" => {
        let cur = self.net.wifi.lock().map(|g| g.tethering_password.clone()).unwrap_or_default();
        self.stack.push(Screen::Input {
          chrome: NavChrome::new(now).with_back_area(0.20),
          dialog: InputDialog::new("enter password...".into(), cur, 8, 63),
          action: InputAction::TetheringPassword,
        });
      }
      "gsm_apn" => {
        let cur = st.params.get_str("GsmApn").unwrap_or_default();
        self.stack.push(Screen::Input {
          chrome: NavChrome::new(now).with_back_area(0.20),
          dialog: InputDialog::new("enter APN...".into(), cur, 0, 64),
          action: InputAction::GsmApn,
        });
      }
      "pair" => self.push_prime_qr(st, now),
      "cabin_preview" => {
        st.params.put_bool("IsDriverViewEnabled", true);
        self.stack.push(Screen::CabinPreview {
          chrome: NavChrome::new(now),
        });
      }
      "regulatory" => self.stack.push(Screen::Regulatory {
        chrome: NavChrome::new(now).with_back_area(1.0),
        scroller: VScroller::new(),
      }),
      "reset_calib" => self.push_engaged_confirm(
        st,
        now,
        "reset calibration",
        "slide to\nreset".into(),
        "icons_mici/settings/device/lkas.png",
        false,
        true,
        ConfirmAction::ResetCalibration,
      ),
      "reboot" => self.push_engaged_confirm(
        st,
        now,
        "reboot",
        "slide to\nreboot".into(),
        "icons_mici/settings/device/reboot.png",
        false,
        false,
        ConfirmAction::Reboot,
      ),
      "poweroff" => self.push_engaged_confirm(
        st,
        now,
        "power off",
        "slide to\npower off".into(),
        "icons_mici/settings/device/power.png",
        true,
        false,
        ConfirmAction::PowerOff,
      ),
      "check_update" => {
        if !system_time_valid() {
          self.push_info_dialog(now, "time not synced", "Please connect to Wi-Fi to update.");
        } else if st.params.get_bool("UpdaterFetchAvailable") {
          signal_updater(libc::SIGHUP);
        } else {
          signal_updater(libc::SIGUSR1);
        }
      }
      "install_update" => {
        st.params.put_bool("DoReboot", true);
      }
      "target_branch" => {
        let branches: Vec<String> = st
          .params
          .get_str("UpdaterAvailableBranches")
          .unwrap_or_default()
          .split(',')
          .map(|s| s.trim().to_string())
          .filter(|s| !s.is_empty())
          .collect();
        if !branches.is_empty() {
          self.stack.push(Screen::BranchSelect {
            chrome: NavChrome::new(now),
            scroller: HScroller::new(None, true),
            branches,
          });
        }
      }
      s if s.starts_with("set_branch:") => {
        let b = s.trim_start_matches("set_branch:");
        st.params.put_str("UpdaterTargetBranch", b);
        st.refresh_params();
        signal_updater(libc::SIGUSR1);
        self.stack.pop();
      }
      "uninstall" => self.push_engaged_confirm(
        st,
        now,
        "uninstall",
        "slide to\nuninstall".into(),
        "icons_mici/settings/device/uninstall.png",
        false,
        false,
        ConfirmAction::Uninstall,
      ),
      "ssh_keys" => {
        if !system_time_valid() {
          self.push_info_dialog(now, "time not synced", "Please connect to Wi-Fi to fetch your key.");
          return;
        }
        let cur = st.params.get_str("GithubUsername").unwrap_or_default();
        self.stack.push(Screen::Input {
          chrome: NavChrome::new(now).with_back_area(0.20),
          dialog: InputDialog::new("GitHub username...".into(), cur, 0, 40),
          action: InputAction::GithubUsername,
        });
      }
      "alpha_long" => {
        if st.alpha_long_enabled {
          st.params.put_bool("AlphaLongitudinalEnabled", false);
          st.params.put_bool("OnroadCycleRequested", true);
          st.refresh_params();
        } else {
          self.stack.push(Screen::AlphaLongConfirm {
            chrome: NavChrome::new(now),
            scroller: HScroller::new(None, true),
          });
        }
      }
      "alpha_long_confirm_btn" => {
        self.stack.push(Screen::Confirm {
          chrome: NavChrome::new(now),
          slider: ConfirmSlider::new(
            "enable alpha\nlongitudinal".into(),
            "icons_mici/setup/driver_monitoring/dm_check.png".into(),
            false,
          ),
          action: ConfirmAction::EnableAlphaLong,
          require_disengaged: true,
        });
      }
      "jetlink_toggle" => {
        let cur = st.params.get_int("JetlinkLink").unwrap_or(0);
        let next = if cur == 0 { 3 } else { 0 };
        st.params.put_str("JetlinkLink", &next.to_string());
        st.refresh_params();
      }
      "jetlink_cycle" => {
        let cur = st.params.get_int("JetlinkLink").unwrap_or(0);
        let next = (cur + 1) % 4;
        st.params.put_str("JetlinkLink", &next.to_string());
        st.refresh_params();
      }
      _ => {}
    }
  }

  fn execute_confirm(&mut self, action: ConfirmAction, st: &mut UiState) {
    match action {
      ConfirmAction::SwitchProfile(name) => {
        if let Some(Screen::Profiles { switching, .. }) = self.stack.last_mut() {
          *switching = Some(name.clone());
        }
        request_profile_switch(&name, true);
      }
      ConfirmAction::RevertLastWorking => {
        if let Some(Screen::Profiles { switching, .. }) = self.stack.last_mut() {
          *switching = Some("last-working".to_string());
        }
        request_profile_switch("last-working", true);
      }
      ConfirmAction::ForgetWifi(nid) => {
        self.net.forget_async(nid);
      }
      ConfirmAction::ResetCalibration => {
        for k in ["CalibrationParams", "LiveTorqueParameters", "LiveParametersV2", "LiveDelay"] {
          st.params.remove(k);
        }
        st.params.put_bool("OnroadCycleRequested", true);
      }
      ConfirmAction::Reboot => st.params.put_bool("DoReboot", true),
      ConfirmAction::PowerOff => st.params.put_bool("DoShutdown", true),
      ConfirmAction::Uninstall => st.params.put_bool("DoUninstall", true),
      ConfirmAction::EnableAlphaLong => {
        st.params.put_bool("AlphaLongitudinalEnabled", true);
        st.params.put_bool("OnroadCycleRequested", true);
        st.refresh_params();
        if matches!(self.stack.last(), Some(Screen::AlphaLongConfirm { .. })) {
          self.stack.pop();
        }
      }
    }
  }

  fn execute_input(&mut self, action: InputAction, val: String, st: &mut UiState) {
    match action {
      InputAction::WifiPassword(ssid) => {
        self.net.connect_async(ssid, Some(val), None);
      }
      InputAction::TetheringPassword => {
        self
          .net
          .save_tethering_password_async(val, !st.prime_type.is_full_prime());
      }
      InputAction::GsmApn => {
        let t = val.trim();
        if t.is_empty() {
          st.params.remove("GsmApn");
        } else {
          st.params.put_str("GsmApn", t);
        }
      }
      InputAction::GithubUsername => {
        let user = val.trim().to_string();
        if user.is_empty() {
          st.params.remove("GithubUsername");
          st.params.remove("GithubSshKeys");
          st.refresh_params();
        } else {
          self.ssh_fetch_loading = true;
          fetch_github_ssh_keys_async(user, self.ssh_fetch_res.clone());
        }
      }
    }
  }

  pub fn render(&mut self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, dt: f32) {
    canvas.clear(Rgba::BLACK);

    // 1. Render root (Home <-> Onroad) if stack empty or top screen is transitioning/translucent
    let top_y = self.stack.last().map(|s| s.chrome().y_filter.x).unwrap_or(LOGICAL_H as f32);
    if self.stack.is_empty() || top_y > 1.0 {
      let off = self.root_scroller.offset;
      let home_x = -off;
      let onroad_x = LOGICAL_W as f32 - off;
      if home_x + LOGICAL_W as f32 > 0.0 && home_x < LOGICAL_W as f32 {
        self.render_home(canvas, assets, st, RectF::new(home_x, 0.0, LOGICAL_W as f32, LOGICAL_H as f32));
      }
      if onroad_x + LOGICAL_W as f32 > 0.0 && onroad_x < LOGICAL_W as f32 {
        self.onroad.render(canvas, assets, st, RectF::new(onroad_x, 0.0, LOGICAL_W as f32, LOGICAL_H as f32), dt);
      }
    }

    // 2. Render top screen(s) on NavStack
    let len = self.stack.len();
    if len >= 2 && top_y > 1.0 {
      self.render_screen_idx(len - 2, canvas, assets, st, dt);
      let dim = ((1.0 - top_y / LOGICAL_H as f32) * 0.65).clamp(0.0, 0.65);
      canvas.fill_rect(RectF::new(0.0, 0.0, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK.with_alpha(dim));
    }
    if len >= 1 {
      self.render_screen_idx(len - 1, canvas, assets, st, dt);
    }

    // 2.5 Global Live Switch HUD overlay (persists across Onroad <-> Home during comma.service restart,
    // keeps navigation panel visible while armed, and yields to critical driving takeover alerts).
    if let Some(ls) = st.live_switch.as_ref() {
      self.render_live_switch_overlay(canvas, assets, st, ls);
    }

    // 3. Software night-dim overlay below 30% backlight
    if st.screen_dim_alpha > 0.01 {
      canvas.fill_rect(
        RectF::new(0.0, 0.0, LOGICAL_W as f32, LOGICAL_H as f32),
        Rgba::BLACK.with_alpha(st.screen_dim_alpha),
      );
    }

    // 4. Optional UI Debug overlay (FPS + touch points)
    if st.show_debug_info {
      let fps_s = format!("{:.0} fps", self.fps_ema);
      canvas.fill_rounded_rect(RectF::new(4.0, 4.0, 74.0, 22.0), 6.0, Rgba::new(0, 0, 0, 170));
      canvas.draw_text_line(assets, FontWeight::SemiBold, 16.0, 10.0, 6.0, &fps_s, Rgba::GREEN, 0.0, false);
      for &(tx, ty) in &self.active_touches {
        canvas.fill_circle(tx, ty, 12.0, Rgba::new(0, 220, 255, 160));
      }
    }
  }

  fn format_live_switch_countdown(secs: u64) -> String {
    if secs >= 60 {
      format!("{}:{:02}", secs / 60, secs % 60)
    } else {
      format!("{}s", secs)
    }
  }

  fn render_live_switch_overlay(
    &self,
    canvas: &mut Canvas,
    assets: &mut Assets,
    st: &UiState,
    ls: &LiveSwitchBanner,
  ) {
    let critical_driving_alert = st.started
      && st
        .alert
        .as_ref()
        .map(|a| a.status_enum() == AlertStatus::Critical)
        .unwrap_or(false);
    if critical_driving_alert && ls.phase != LiveSwitchPhase::Switching {
      return;
    }

    let on_onroad = self.stack.is_empty() && self.root_scroller.offset > LOGICAL_W as f32 * 0.5;
    let show_nav = on_onroad && st.started && st.navigation_enabled && st.nav_destination_set;

    match ls.phase {
      LiveSwitchPhase::Switching => {
        // High-visibility large centered card that stays rock-solid while comma.service stops/restarts
        canvas.fill_rect(
          RectF::new(0.0, 0.0, LOGICAL_W as f32, LOGICAL_H as f32),
          Rgba::BLACK.with_alpha(0.50),
        );
        let card_w = 488.0f32;
        let card_h = 168.0f32;
        let card = RectF::new(
          (LOGICAL_W as f32 - card_w) * 0.5,
          (LOGICAL_H as f32 - card_h) * 0.5,
          card_w,
          card_h,
        );
        let accent = Rgba::new(0, 212, 255, 250);
        canvas.fill_rounded_rect(card, 20.0, Rgba::new(10, 18, 30, 248));
        canvas.stroke_rounded_rect(card, 20.0, 3.5, accent);

        canvas.draw_text_box(
          assets,
          RectF::new(card.x + 16.0, card.y + 14.0, card.w - 32.0, 38.0),
          "LIVE SWITCHING…",
          FontWeight::Bold,
          30.0,
          accent,
          AlignH::Center,
          AlignV::Middle,
          false,
          1.0,
          0.0,
          false,
        );
        canvas.draw_text_box(
          assets,
          RectF::new(card.x + 16.0, card.y + 56.0, card.w - 32.0, 38.0),
          &ls.detail.to_uppercase(),
          FontWeight::Bold,
          26.0,
          Rgba::new(255, 208, 64, 255),
          AlignH::Center,
          AlignV::Middle,
          false,
          1.0,
          0.0,
          false,
        );

        let sub = match (ls.profile.is_empty(), ls.nav_saved) {
          (false, true) => format!("{}  •  Nav preserved", ls.profile),
          (false, false) => ls.profile.clone(),
          (true, true) => "Nav route preserved".to_string(),
          (true, false) => "Applying NixOS generation".to_string(),
        };
        canvas.draw_text_box(
          assets,
          RectF::new(card.x + 16.0, card.y + 100.0, card.w - 32.0, 28.0),
          &sub,
          FontWeight::SemiBold,
          19.0,
          Rgba::WHITE.with_alpha(0.88),
          AlignH::Center,
          AlignV::Middle,
          false,
          1.0,
          0.0,
          false,
        );

        // Smooth indeterminate sweep bar along bottom edge
        let track = RectF::new(card.x + 20.0, card.y + card.h - 18.0, card.w - 40.0, 7.0);
        canvas.fill_rounded_rect(track, 3.5, Rgba::WHITE.with_alpha(0.16));
        let sweep_w = track.w * 0.36;
        let phase = ((st.now * 1.4).sin() * 0.5 + 0.5) as f32;
        let bar = RectF::new(track.x + (track.w - sweep_w) * phase, track.y, sweep_w, track.h);
        canvas.fill_rounded_rect(bar, 3.5, accent);
      }
      LiveSwitchPhase::Armed | LiveSwitchPhase::Done | LiveSwitchPhase::Failed => {
        // Large, easily readable banner: spans available width while keeping right nav panel clear when active
        let (pill_x, pill_w) = if show_nav {
          let avail = (LOGICAL_W as f32 - NAV_PANEL_WIDTH - 12.0).max(260.0);
          (6.0, avail)
        } else {
          let w = 492.0f32;
          ((LOGICAL_W as f32 - w) * 0.5, w)
        };
        let pill_h = if ls.phase == LiveSwitchPhase::Armed { 100.0 } else { 88.0 };
        let pill = RectF::new(pill_x, 8.0, pill_w, pill_h);

        let (accent, title, dot_alpha) = match ls.phase {
          LiveSwitchPhase::Armed => {
            let pulse = (0.58 + 0.42 * (st.now * 3.8).sin().abs()) as f32;
            (Rgba::new(255, 184, 0, 248), if show_nav { "SWITCH ARMED" } else { "LIVE SWITCH ARMED" }, pulse)
          }
          LiveSwitchPhase::Done => (Rgba::new(48, 224, 118, 248), "SWITCH COMPLETE", 1.0),
          LiveSwitchPhase::Failed => (Rgba::new(255, 82, 82, 248), "SWITCH FAILED", 1.0),
          LiveSwitchPhase::Switching => unreachable!(),
        };

        canvas.fill_rounded_rect(pill, 16.0, Rgba::new(10, 16, 26, 244));
        canvas.stroke_rounded_rect(pill, 16.0, 3.0, accent);

        // Status indicator dot
        canvas.fill_circle(pill.x + 20.0, pill.y + 26.0, 7.0, accent.with_alpha(dot_alpha));

        // Row 1: Large title + optional countdown
        let right_reserve = if ls.phase == LiveSwitchPhase::Armed { 82.0 } else { 14.0 };
        canvas.draw_text_box(
          assets,
          RectF::new(pill.x + 36.0, pill.y + 8.0, pill.w - 36.0 - right_reserve, 34.0),
          title,
          FontWeight::Bold,
          if show_nav { 20.0 } else { 24.0 },
          accent,
          AlignH::Left,
          AlignV::Middle,
          false,
          1.0,
          0.0,
          false,
        );

        if ls.phase == LiveSwitchPhase::Armed {
          let timer = Self::format_live_switch_countdown(ls.remaining_secs);
          canvas.draw_text_box(
            assets,
            RectF::new(pill.x + pill.w - 84.0, pill.y + 8.0, 72.0, 34.0),
            &timer,
            FontWeight::Bold,
            if show_nav { 20.0 } else { 24.0 },
            Rgba::WHITE,
            AlignH::Right,
            AlignV::Middle,
            false,
            1.0,
            0.0,
            false,
          );
        }

        // Row 2: Large action hint + optional NAV badge
        let nav_reserve = if ls.nav_saved { 58.0 } else { 14.0 };
        canvas.draw_text_box(
          assets,
          RectF::new(pill.x + 16.0, pill.y + 44.0, pill.w - 16.0 - nav_reserve, 34.0),
          &ls.detail,
          FontWeight::Bold,
          if show_nav { 18.0 } else { 22.0 },
          Rgba::WHITE,
          AlignH::Left,
          AlignV::Middle,
          false,
          1.0,
          0.0,
          false,
        );

        if ls.nav_saved {
          let badge = RectF::new(pill.x + pill.w - 56.0, pill.y + 49.0, 44.0, 22.0);
          canvas.fill_rounded_rect(badge, 6.0, Rgba::new(0, 200, 255, 65));
          canvas.stroke_rounded_rect(badge, 6.0, 1.5, Rgba::new(0, 212, 255, 210));
          canvas.draw_text_box(
            assets,
            badge,
            "NAV",
            FontWeight::Bold,
            13.0,
            Rgba::new(150, 240, 255, 255),
            AlignH::Center,
            AlignV::Middle,
            false,
            1.0,
            0.0,
            false,
          );
        }

        // Bottom countdown progress bar when Armed
        if ls.phase == LiveSwitchPhase::Armed {
          let track = RectF::new(pill.x + 14.0, pill.y + pill.h - 13.0, pill.w - 28.0, 6.0);
          canvas.fill_rounded_rect(track, 3.0, Rgba::WHITE.with_alpha(0.18));
          let frac = (ls.remaining_secs as f32 / ls.total_secs.max(1) as f32).clamp(0.0, 1.0);
          if frac > 0.01 {
            canvas.fill_rounded_rect(
              RectF::new(track.x, track.y, (track.w * frac).max(6.0), track.h),
              3.0,
              accent,
            );
          }
        }
      }
    }
  }

  fn render_home(&self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, rect: RectF) {
    let t = (st.now - self.wake_start) as f32;
    let p_title = (t / 0.8).clamp(0.0, 1.0);
    let p_ver = ((t - 0.2) / 0.8).clamp(0.0, 1.0);
    let title_y = rect.y + 4.0 + 44.0 * (1.0 - p_title).powi(3);

    canvas.draw_text_line(
      assets,
      FontWeight::Display,
      96.0,
      rect.x + HOME_PAD - 2.0,
      title_y,
      "openpilot",
      Rgba::WHITE.with_alpha(p_title),
      -0.02,
      false,
    );

    // Version + commit date + branch + Nixpilot profile/rev line (cached in UiState at ~1 Hz)
    let ver = st.version.as_str();
    let branch = st.git_branch.as_str();
    let date_short = format_git_date_short(&st.git_commit_date);
    let ver_line = if date_short.is_empty() {
      ver.to_string()
    } else if ver.is_empty() {
      date_short
    } else {
      format!("{} {}", ver, date_short)
    };
    let branch_disp = if st.is_release { "release".to_string() } else { branch.to_string() };

    let ver_y = rect.y + 84.0 + 22.0 * (1.0 - p_ver).powi(3);
    if !ver_line.is_empty() || !branch_disp.is_empty() {
      let (vw, _) = assets.measure_text(FontWeight::Roman, 34.0, &ver_line, 0.0);
      canvas.draw_text_line(assets, FontWeight::Roman, 34.0, rect.x + HOME_PAD, ver_y, &ver_line, Rgba::WHITE.with_alpha(p_ver), 0.0, false);
      let branch_x = rect.x + HOME_PAD + vw + 14.0;
      let branch_max_w = (rect.x + rect.w - HOME_PAD - branch_x).max(40.0);
      let mut branch_fit = branch_disp.clone();
      while assets.measure_text(FontWeight::Roman, 34.0, &branch_fit, 0.0).0 > branch_max_w && branch_fit.len() > 4 {
        branch_fit.pop();
      }
      if branch_fit.len() < branch_disp.len() {
        branch_fit.pop();
        branch_fit.push('…');
      }
      canvas.draw_text_line(assets, FontWeight::Roman, 34.0, branch_x, ver_y, &branch_fit, Rgba::GREY.with_alpha(p_ver), 0.0, false);
    }

    if !st.is_release {
      let line2 = if let Some(prof) = self.build_info.get("profile") {
        let rev = self.build_info.get("nixpilot_rev").map(|s| s.as_str()).unwrap_or("");
        if rev.is_empty() { format!("nix:{}", prof) } else { format!("nix:{} ({})", prof, rev) }
      } else {
        st.git_commit.chars().take(7).collect()
      };
      if !line2.is_empty() {
        canvas.draw_text_line(assets, FontWeight::Roman, 32.0, rect.x + HOME_PAD, ver_y + 38.0, &line2, Rgba::GREY.with_alpha(p_ver), 0.0, false);
      }
    }

    // Bottom status bar icons (staggered fade-in)
    let mut x = rect.x + HOME_PAD;
    let footer_y = rect.y + rect.h - 52.0;
    let icon_alpha = |idx: usize| -> f32 {
      (((t - (0.7 + idx as f32 * 0.1)) / 0.5).clamp(0.0, 1.0)) * 0.9
    };

    canvas.draw_icon(assets, "icons_mici/settings.png", x, footer_y, 48, 48, icon_alpha(0));
    x += 66.0;

    let (net_rel, nw, nh, y_nudge) = match st.net_type {
      NetType::Wifi => (
        match st.net_strength {
          0 => "icons_mici/settings/network/wifi_strength_none.png",
          1..=2 => "icons_mici/settings/network/wifi_strength_low.png",
          3 => "icons_mici/settings/network/wifi_strength_medium.png",
          _ => "icons_mici/settings/network/wifi_strength_full.png",
        },
        54u32,
        40u32,
        0.0f32,
      ),
      NetType::Cell2G | NetType::Cell3G | NetType::Cell4G | NetType::Cell5G => (
        match st.net_strength {
          0 => "icons_mici/settings/network/cell_strength_none.png",
          1..=2 => "icons_mici/settings/network/cell_strength_low.png",
          3 => "icons_mici/settings/network/cell_strength_medium.png",
          4 => "icons_mici/settings/network/cell_strength_high.png",
          _ => "icons_mici/settings/network/cell_strength_full.png",
        },
        60u32,
        40u32,
        0.0f32,
      ),
      _ => ("icons_mici/settings/network/wifi_strength_slash.png", 54, 47, -3.5),
    };
    canvas.draw_icon(assets, net_rel, x, footer_y + (48.0 - nh as f32) * 0.5 + y_nudge, nw, nh, icon_alpha(1));
    x += nw as f32 + 18.0;

    let mut idx = 2usize;
    match st.chestnut_state {
      ChestnutState::Loading => {
        let pulse = 0.35 + 0.65 * (0.5 - 0.5 * ((st.now * 6.0) as f32).cos());
        canvas.draw_icon(assets, "icons_mici/chestnut.png", x, footer_y + 4.0, 68, 40, icon_alpha(idx) * pulse);
        x += 84.0;
        idx += 1;
      }
      ChestnutState::Uncompiled | ChestnutState::Failed => {
        canvas.draw_icon(assets, "icons_mici/chestnut_orange.png", x, footer_y + 4.0, 68, 40, icon_alpha(idx));
        x += 84.0;
        idx += 1;
      }
      ChestnutState::Active => {
        canvas.draw_icon(assets, "icons_mici/chestnut_green.png", x, footer_y + 4.0, 54, 40, icon_alpha(idx));
        x += 72.0;
        idx += 1;
      }
      ChestnutState::Disconnected => {}
    }
    if st.is_body {
      canvas.draw_icon(assets, "icons_mici/body.png", x, footer_y + 5.0, 54, 37, icon_alpha(idx));
      x += 70.0;
      idx += 1;
    }
    if st.recording_audio {
      canvas.draw_icon(assets, "icons_mici/microphone.png", x, footer_y + 1.0, 32, 46, icon_alpha(idx));
      idx += 1;
    }

    // Alerts pill (cached 1Hz — zero 60Hz read_dir — with highest_severity_icon)
    let alerts = &st.cached_offroad_alerts;
    if !alerts.is_empty() {
      let px = rect.x + rect.w - 104.0 - HOME_PAD;
      let py = rect.y + rect.h - 52.0;
      let pa = ((t - (0.7 + idx as f32 * 0.1)) / 0.5).clamp(0.0, 1.0);
      let top_sev = alerts.iter().map(|a| a.severity).max().unwrap_or(0);
      let pill_icon = if top_sev > 0 {
        "icons_mici/setup/red_warning.png"
      } else if top_sev == 0 {
        "icons_mici/setup/orange_warning.png"
      } else {
        "icons_mici/settings/device/green_wheel.png"
      };
      canvas.draw_icon(assets, "icons_mici/alerts_pill.png", px, py, 104, 52, pa);
      canvas.draw_icon(assets, pill_icon, px + 12.0, py + 8.0, 36, 36, pa);
      canvas.draw_text_box(
        assets,
        RectF::new(px + 40.0, py, 64.0, 52.0),
        &alerts.len().to_string(),
        FontWeight::Bold,
        34.0,
        Rgba::WHITE.with_alpha(pa),
        AlignH::Center,
        AlignV::Middle,
        false,
        1.0,
        0.0,
        false,
      );
    }
  }

  fn render_screen_idx(&mut self, idx: usize, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, dt: f32) {
    let y_off = self.stack[idx].chrome().y_filter.x;

    match &mut self.stack[idx] {
      Screen::CabinPreview { .. } => {
        self.onroad.render_cabin_preview(canvas, assets, st, y_off, dt);
        self.stack[idx].chrome().draw_handle(canvas, st.now);
        return;
      }
      Screen::WifiQrScan {
        last_scan_at,
        scan_busy,
        scan_result,
        status_text,
        matched_at,
        center_crop,
        ..
      } => {
        let is_matched = matched_at.is_some();
        let want_sample = !is_matched && (st.now - *last_scan_at) >= 0.22 && !scan_busy.load(Ordering::Relaxed);
        let use_crop = *center_crop;
        let sample = self.onroad.render_wifi_qr_scanner(
          canvas,
          assets,
          y_off,
          status_text,
          is_matched,
          want_sample,
          use_crop,
        );
        if let Some((dw, dh, luma)) = sample {
          *last_scan_at = st.now;
          *center_crop = !*center_crop;
          if !scan_busy.swap(true, Ordering::SeqCst) {
            let busy = scan_busy.clone();
            let out = scan_result.clone();
            std::thread::spawn(move || {
              if let Some(raw) = decode_qr_from_luma(dw, dh, &luma) {
                let parsed = parse_wifi_qr(&raw).map_err(|e| e.to_string());
                if let Ok(mut g) = out.lock() {
                  *g = Some(parsed);
                }
              }
              busy.store(false, Ordering::SeqCst);
            });
          }
        }
        self.stack[idx].chrome().draw_handle(canvas, st.now);
        return;
      }
      Screen::OffroadAlerts { scroller, .. } => {
        canvas.fill_rect(RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK);
        let alerts = &st.cached_offroad_alerts;
        if alerts.is_empty() {
          canvas.draw_text_box(
            assets,
            RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32),
            "no alerts",
            FontWeight::Display,
            65.0,
            Rgba::WHITE.with_alpha(0.65),
            AlignH::Center,
            AlignV::Middle,
            false,
            1.0,
            0.0,
            false,
          );
          scroller.content_h = LOGICAL_H as f32;
        } else {
          let mut y = 26.0 - scroller.offset;
          let mut total_h = 26.0f32;
          for a in alerts {
            let h = estimate_alert_card_h(&a.title, &a.body);
            if y + h > -10.0 && y < LOGICAL_H as f32 + 10.0 {
              let r = RectF::new(8.0, y + y_off, 520.0, h);
              let bg = if a.severity > 0 {
                Rgba::new(160, 24, 30, 230)
              } else {
                Rgba::new(255, 255, 255, 38)
              };
              canvas.fill_rounded_rect(r, 28.0, bg);
              let ic = a.icon.as_deref().unwrap_or(if a.severity > 0 {
                "icons_mici/setup/red_warning.png"
              } else {
                "icons_mici/setup/orange_warning.png"
              });
              canvas.draw_icon(assets, ic, r.x + r.w - 76.0, r.y + 16.0, 56, 56, 0.95);
              canvas.draw_text_box(
                assets,
                RectF::new(r.x + 22.0, r.y + 16.0, r.w - 110.0, 68.0),
                &a.title,
                FontWeight::SemiBold,
                32.0,
                Rgba::WHITE,
                AlignH::Left,
                AlignV::Top,
                true,
                1.0,
                0.0,
                false,
              );
              if !a.body.is_empty() {
                canvas.draw_text_box(
                  assets,
                  RectF::new(r.x + 22.0, r.y + 62.0, r.w - 44.0, h - 72.0),
                  &a.body,
                  FontWeight::Roman,
                  26.0,
                  Rgba::WHITE.with_alpha(0.85),
                  AlignH::Left,
                  AlignV::Top,
                  true,
                  1.06,
                  0.0,
                  false,
                );
              }
            }
            y += h + 12.0;
            total_h += h + 12.0;
          }
          scroller.content_h = (total_h + 24.0).max(LOGICAL_H as f32);
        }
        self.stack[idx].chrome().draw_handle(canvas, st.now);
        return;
      }
      Screen::Regulatory { scroller, .. } => {
        canvas.fill_rect(RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK);
        let y0 = 24.0 - scroller.offset + y_off;
        canvas.draw_icon(assets, "icons_mici/settings/device/fcc_logo.png", 20.0, y0, 76, 64, 0.95);
        canvas.draw_text_box(
          assets,
          RectF::new(110.0, y0, LOGICAL_W as f32 - 130.0, 120.0),
          "HVIN: comma four\nFCC ID: 2BFC6-MICI\nIC: 32232-MICI",
          FontWeight::SemiBold,
          28.0,
          Rgba::WHITE,
          AlignH::Left,
          AlignV::Top,
          true,
          1.08,
          0.0,
          false,
        );
        let legal = "Contains FCC ID: XMR2023EG916QGL\nContains IC: 10224A-023EG916QGL\n\n\
          This device complies with Part 15 of the FCC Rules and ISED Canada licence-exempt RSS standards. \
          Operation is subject to the following two conditions: (1) this device may not cause harmful interference, \
          and (2) this device must accept any interference received, including interference that may cause undesired operation.\n\n\
          Le présent apparel est conforme aux CNR d'ISDE Canada applicables aux appareils radio exempts de licence. \
          L'exploitation est autorisée aux deux conditions suivantes: (1) l'apparel ne doit pas produire de brouillage, \
          et (2) l'apparel doit accepter tout brouillage radioélectrique subi.";
        let lines = assets.wrap_lines(FontWeight::Roman, 24.0, legal, LOGICAL_W as f32 - 40.0, 0.0);
        let legal_h: f32 = lines.len() as f32 * 28.0 + 20.0;
        canvas.draw_text_box(
          assets,
          RectF::new(20.0, y0 + 104.0, LOGICAL_W as f32 - 40.0, legal_h),
          legal,
          FontWeight::Roman,
          24.0,
          Rgba::WHITE.with_alpha(0.82),
          AlignH::Left,
          AlignV::Top,
          true,
          1.12,
          0.0,
          false,
        );
        scroller.content_h = (130.0f32 + legal_h + 36.0).max(LOGICAL_H as f32);
        self.stack[idx].chrome().draw_handle(canvas, st.now);
        return;
      }
      Screen::Dialog { title, body, .. } => {
        let title = title.clone();
        let body = body.clone();
        canvas.fill_rect(RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK);
        draw_big_button_ex(
          canvas,
          assets,
          RectF::new(30.0, 30.0 + y_off, 476.0, 180.0),
          &title,
          &body,
          None,
          false,
          true,
          None,
          None,
          true,
          None,
          false,
        );
        self.stack[idx].chrome().draw_handle(canvas, st.now);
        return;
      }
      Screen::Confirm { slider, .. } => {
        let slider = slider.clone();
        canvas.fill_rect(RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK);
        slider.render(canvas, assets, y_off, st.now);
        self.stack[idx].chrome().draw_handle(canvas, st.now);
        return;
      }
      Screen::Input { dialog, .. } => {
        let dialog = dialog.clone();
        dialog.render(canvas, assets, y_off, st.now);
        self.stack[idx].chrome().draw_handle(canvas, st.now);
        return;
      }
      _ => {}
    }

    // Horizontal carousel screen (including PrimeQr inverted QR + cards)
    let items = self.build_items_for(&self.stack[idx], st);
    let mut total_w = 20.0f32;
    for it in &items {
      total_w += it.width + 20.0;
    }

    let (offset, prime_url_opt) = match &mut self.stack[idx] {
      Screen::PrimeQr { scroller, url, .. } => {
        scroller.content_w = total_w.max(LOGICAL_W as f32);
        let u = url.lock().ok().and_then(|g| g.clone());
        (scroller.offset, Some(u))
      }
      Screen::Settings { scroller, .. }
      | Screen::Profiles { scroller, .. }
      | Screen::Driving { scroller, .. }
      | Screen::InitialCruiseSpeed { scroller, .. }
      | Screen::Network { scroller, .. }
      | Screen::WifiList { scroller, .. }
      | Screen::EsimStatus { scroller, .. }
      | Screen::Device { scroller, .. }
      | Screen::Software { scroller, .. }
      | Screen::BranchSelect { scroller, .. }
      | Screen::Firehose { scroller, .. }
      | Screen::Developer { scroller, .. }
      | Screen::AlphaLongConfirm { scroller, .. }
      | Screen::Description { scroller, .. } => {
        scroller.content_w = total_w.max(LOGICAL_W as f32);
        (scroller.offset, None)
      }
      _ => (0.0, None),
    };

    canvas.fill_rect(RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK);

    let mut x = 20.0 - offset;
    for it in &items {
      if x + it.width > -20.0 && x < LOGICAL_W as f32 + 20.0 {
        let r = RectF::new(x, 30.0 + y_off, it.width, 180.0);
        if it.id == "qr_slot" {
          if let Some(Some(url)) = &prime_url_opt {
            if let Some(qr) = assets.qr_pixmap_inverted(url, 210).cloned() {
              let qx = x + (it.width - qr.width() as f32) * 0.5;
              let qy = (LOGICAL_H as f32 - qr.height() as f32) * 0.5 + y_off;
              canvas.draw_pixmap_at(&qr, qx, qy, 1.0, 1.0);
            }
          } else {
            canvas.draw_text_box(assets, r, "generating\nQR...", FontWeight::Medium, 28.0, Rgba::GREY, AlignH::Center, AlignV::Middle, true, 1.0, 0.0, false);
          }
          x += it.width + 20.0;
          continue;
        }
        let pressed = self.pressed_id.as_deref() == Some(it.id.as_str());
        match &it.kind {
          ItemKind::Circle => {
            if let Some((rel, iw, ih)) = it.icon {
              draw_big_circle_button(canvas, assets, r, rel, iw, ih, pressed, it.enabled, it.red, it.toggle);
            }
          }
          ItemKind::InfoPanel { title2, sub2 } => {
            draw_info_panel(canvas, assets, r, &it.title, &it.subtitle, title2, sub2);
          }
          ItemKind::WifiCard { ssid, strength, secured, connected, forget_id } => {
            let f_pressed = forget_id
              .map(|fid| self.pressed_id.as_deref() == Some(format!("wifi_forget:{}", fid).as_str()))
              .unwrap_or(false);
            draw_wifi_button(
              canvas,
              assets,
              r,
              ssid,
              &it.subtitle,
              *strength,
              *secured,
              *connected,
              forget_id.is_some(),
              it.enabled,
              pressed,
              f_pressed,
            );
          }
          ItemKind::ScanningCard => {
            draw_scanning_button(canvas, assets, r, &it.subtitle, st.now);
          }
          ItemKind::GreyCard | ItemKind::Button => {
            draw_big_button_ex(
              canvas,
              assets,
              r,
              &it.title,
              &it.subtitle,
              it.icon,
              pressed,
              it.enabled,
              it.toggle,
              it.multi_toggle,
              matches!(it.kind, ItemKind::GreyCard),
              it.title_fs,
              it.check_prefix,
            );
          }
        }
      }
      x += it.width + 20.0;
    }

    match &self.stack[idx] {
      Screen::Settings { scroller, .. }
      | Screen::Profiles { scroller, .. }
      | Screen::Driving { scroller, .. }
      | Screen::InitialCruiseSpeed { scroller, .. }
      | Screen::Network { scroller, .. }
      | Screen::WifiList { scroller, .. }
      | Screen::EsimStatus { scroller, .. }
      | Screen::Device { scroller, .. }
      | Screen::PrimeQr { scroller, .. }
      | Screen::Software { scroller, .. }
      | Screen::BranchSelect { scroller, .. }
      | Screen::Firehose { scroller, .. }
      | Screen::Developer { scroller, .. }
      | Screen::AlphaLongConfirm { scroller, .. }
      | Screen::Description { scroller, .. } => scroller.draw_indicator(canvas, y_off),
      _ => {}
    }

    self.stack[idx].chrome().draw_handle(canvas, st.now);
  }
}

fn hit_test_carousel(items: &[CarouselItem], offset: f32, tx: f32, ty: f32) -> Option<String> {
  if ty < 22.0 || ty > 224.0 {
    return None;
  }
  let mut x = 20.0 - offset;
  for it in items {
    let r = RectF::new(x, 30.0, it.width, 180.0);
    if tx >= r.x && tx <= r.x + r.w {
      // Check inline ForgetButton inside WifiCard first (always tappable even on connected card!)
      if let ItemKind::WifiCard { forget_id: Some(nid), .. } = it.kind {
        let fr = wifi_forget_rect(r);
        if tx >= fr.x && tx <= fr.x + fr.w && ty >= fr.y && ty <= fr.y + fr.h {
          return Some(format!("wifi_forget:{}", nid));
        }
      }
      if it.is_clickable() {
        return Some(it.id.clone());
      }
      return None;
    }
    x += it.width + 20.0;
  }
  None
}

fn estimate_alert_card_h(title: &str, body: &str) -> f32 {
  let title_lines = ((title.len() as f32 / 22.0).ceil() as f32).clamp(1.0, 2.0);
  if body.is_empty() {
    (56.0 + title_lines * 34.0).max(96.0)
  } else {
    let body_lines = ((body.len() as f32 / 34.0).ceil() as f32).clamp(1.0, 8.0);
    (68.0 + body_lines * 30.0).max(120.0)
  }
}

fn format_with_commas(n: i64) -> String {
  let s = n.to_string();
  let mut out = String::new();
  for (i, ch) in s.chars().rev().enumerate() {
    if i > 0 && i % 3 == 0 && ch != '-' {
      out.push(',');
    }
    out.push(ch);
  }
  out.chars().rev().collect()
}

fn format_git_date_short(raw: &str) -> String {
  // Format "'1700000000 2026-12-23 08:00:00 -0800'" -> "Dec 23"
  let cleaned = raw.trim().trim_matches('\'');
  let date_part = cleaned.split_whitespace().nth(1).unwrap_or("");
  let mut parts = date_part.split('-');
  let _y = parts.next();
  let m = parts.next().and_then(|s| s.parse::<usize>().ok());
  let d = parts.next().and_then(|s| s.parse::<u32>().ok());
  const MONTHS: [&str; 12] = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  if let (Some(m), Some(d)) = (m, d) {
    if (1..=12).contains(&m) {
      return format!("{} {:02}", MONTHS[m - 1], d);
    }
  }
  String::new()
}

fn profile_desc(name: &str, needs_reboot: bool, kernel: Option<&str>) -> String {
  match name {
    "base" => "stock ACC + angle LKAS + mapd".into(),
    "sng" => "Gen2 SNG auto-resume + AEB".into(),
    "long" => "openpilot long + AHB (no AEB)".into(),
    "mainline-pix" => "7.3 · CAMSS PIX + LKAS".into(),
    "mainline-pix-sng" => "7.3 · Gen2 SNG + AEB".into(),
    "mainline-pix-sng-e2e" => "7.3 · SNG + Early E2E + Jetlink".into(),
    "mainline-pix-long" => "7.3 · openpilot long (no AEB)".into(),
    _ => {
      if needs_reboot {
        format!("reboot: {}", kernel.unwrap_or("NixOS"))
      } else {
        "NixOS specialisation".into()
      }
    }
  }
}

#[cfg(test)]
mod live_switch_tests {
  use super::*;
  use crate::state::ActiveAlert;

  fn count_color_pixels<F: Fn(u8, u8, u8) -> bool>(
    canvas: &Canvas,
    x0: usize,
    y0: usize,
    x1: usize,
    y1: usize,
    pred: F,
  ) -> usize {
    let data = canvas.data();
    let mut n = 0usize;
    for y in y0..y1.min(LOGICAL_H) {
      for x in x0..x1.min(LOGICAL_W) {
        let i = (y * LOGICAL_W + x) * 4;
        if pred(data[i], data[i + 1], data[i + 2]) {
          n += 1;
        }
      }
    }
    n
  }

  #[test]
  fn countdown_formatting() {
    assert_eq!(App::format_live_switch_countdown(9), "9s");
    assert_eq!(App::format_live_switch_countdown(59), "59s");
    assert_eq!(App::format_live_switch_countdown(60), "1:00");
    assert_eq!(App::format_live_switch_countdown(582), "9:42");
  }

  #[test]
  fn live_switch_overlay_renders_armed_switching_done_and_respects_nav_and_critical_alert() {
    let mut assets = Assets::new(Assets::resolve_assets_dir());
    let mut canvas = Canvas::new();
    let mut app = App::new(0.0);
    app.open_screen_for_demo("onroad", 10.0);

    let mut st = UiState::new_headless(10.0);
    st.awake = true;
    st.started = true;
    st.navigation_enabled = true;
    st.nav_destination_set = true;

    // 1. Armed while nav is active: amber pill stays inside left viewport (x < 275), leaving nav panel clear
    st.live_switch = Some(LiveSwitchBanner {
      phase: LiveSwitchPhase::Armed,
      profile: "mainline-pix-sng-e2e".into(),
      detail: "Turn Main CC OFF".into(),
      remaining_secs: 45,
      total_secs: 600,
      nav_saved: true,
    });
    app.render(&mut canvas, &mut assets, &st, 1.0 / 60.0);
    let amber_left = count_color_pixels(&canvas, 0, 0, 275, 70, |r, g, b| r > 200 && g > 140 && b < 40);
    let amber_nav = count_color_pixels(&canvas, 280, 0, LOGICAL_W, 70, |r, g, b| r > 200 && g > 140 && b < 40);
    assert!(amber_left > 100, "armed amber pill must render in left viewport, got {amber_left}");
    assert_eq!(amber_nav, 0, "armed pill must not overlap right nav panel, got {amber_nav}");

    // 2. Critical driving alert must suppress non-critical Armed pill
    st.alert = Some(ActiveAlert {
      text1: "TAKE CONTROL IMMEDIATELY".into(),
      text2: "Steering unavailable".into(),
      alert_type: "steerUnavailable".into(),
      status: 2, // Critical
      size: 3,
      hud_visual: 2,
    });
    canvas.clear(Rgba::BLACK);
    app.render_live_switch_overlay(&mut canvas, &mut assets, &st, st.live_switch.as_ref().unwrap());
    let suppressed = count_color_pixels(&canvas, 0, 0, LOGICAL_W, LOGICAL_H, |r, g, b| r > 50 || g > 50 || b > 50);
    assert_eq!(suppressed, 0, "critical driving alert must suppress Armed pill");
    st.alert = None;

    // 3. Switching card persists even on Home (offroad during comma.service restart)
    app.open_screen_for_demo("home", 10.0);
    st.started = false;
    st.live_switch = Some(LiveSwitchBanner {
      phase: LiveSwitchPhase::Switching,
      profile: "mainline-pix-sng-e2e".into(),
      detail: "Keep Main CC OFF".into(),
      remaining_secs: 30,
      total_secs: 45,
      nav_saved: true,
    });
    app.render(&mut canvas, &mut assets, &st, 1.0 / 60.0);
    let cyan_card = count_color_pixels(&canvas, 60, 60, 480, 190, |r, g, b| r < 40 && g > 180 && b > 210);
    assert!(cyan_card > 200, "switching cyan modal card must render on Home/offroad too, got {cyan_card}");

    // 4. Done pill renders emerald green accent
    st.live_switch = Some(LiveSwitchBanner {
      phase: LiveSwitchPhase::Done,
      profile: "mainline-pix-sng-e2e".into(),
      detail: "Nav route restored".into(),
      remaining_secs: 5,
      total_secs: 6,
      nav_saved: true,
    });
    canvas.clear(Rgba::BLACK);
    app.render_live_switch_overlay(&mut canvas, &mut assets, &st, st.live_switch.as_ref().unwrap());
    let green_pill = count_color_pixels(&canvas, 80, 0, 460, 65, |r, g, b| r < 80 && g > 190 && b > 90);
    assert!(green_pill > 100, "done pill must render emerald green accent, got {green_pill}");
  }
}

//! Complete `mici` screen hierarchy & navigation stack:
//! - Root horizontal snapping scroller: Home (`MiciHomeLayout`) <-> Onroad (`AugmentedRoadView`)
//! - Offroad Alerts (`MiciOffroadAlerts`)
//! - Settings Carousel: Profiles (Nixpilot), Driving (+ Initial Cruise Speed), Network
//!   (+ Wi-Fi scan/connect/forget + eSIM/modem status), Device (+ Pair/Prime QR, Cabin Preview,
//!   FCC Regulatory, Reset Calibration, Reboot, Power Off), Software, Firehose, Developer (+ Jetlink)
//! - Reusable Modals: Info/Description Dialog, Slide-to-Confirm Dialog, Text Input + MiciKeyboard.

use crate::canvas::{AlignH, AlignV, Assets, Canvas, FontWeight, RectF, Rgba};
use crate::display::{LOGICAL_H, LOGICAL_W};
use crate::input::TouchEvent;
use crate::network::{iface_ipv4, read_modem_snapshot, request_profile_switch, signal_updater, NetworkController};
use crate::onroad::OnroadRenderer;
use crate::params::{
  list_nixpilot_profiles, read_last_working, read_nixpilot_build, read_profile_meta,
  read_trial_state, system_time_valid,
};
use crate::state::{NetType, UiState};
use crate::widgets::{
  draw_big_button, draw_big_circle_button, ConfirmSlider, HScroller, InputDialog, NavChrome,
};
use serde_json::Value;
use std::collections::HashMap;

const HOME_PAD: f32 = 8.0;
const ALERTS_ZONE_W: f32 = 180.0;
const ONROAD_DELAY: f64 = 2.5;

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

enum Screen {
  OffroadAlerts {
    chrome: NavChrome,
    scroller: HScroller,
  },
  Settings {
    chrome: NavChrome,
    scroller: HScroller,
  },
  Profiles {
    chrome: NavChrome,
    scroller: HScroller,
    profiles: Vec<String>,
    switching: Option<String>,
  },
  Driving {
    chrome: NavChrome,
    scroller: HScroller,
  },
  InitialCruiseSpeed {
    chrome: NavChrome,
    scroller: HScroller,
    options: Vec<i32>,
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
  },
  CabinPreview {
    chrome: NavChrome,
  },
  Regulatory {
    chrome: NavChrome,
    scroller: HScroller,
  },
  Software {
    chrome: NavChrome,
    scroller: HScroller,
  },
  Firehose {
    chrome: NavChrome,
    scroller: HScroller,
  },
  Developer {
    chrome: NavChrome,
    scroller: HScroller,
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
      | Screen::EsimStatus { chrome, .. }
      | Screen::Device { chrome, .. }
      | Screen::PrimeQr { chrome, .. }
      | Screen::CabinPreview { chrome }
      | Screen::Regulatory { chrome, .. }
      | Screen::Software { chrome, .. }
      | Screen::Firehose { chrome, .. }
      | Screen::Developer { chrome, .. }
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
      | Screen::EsimStatus { chrome, .. }
      | Screen::Device { chrome, .. }
      | Screen::PrimeQr { chrome, .. }
      | Screen::CabinPreview { chrome }
      | Screen::Regulatory { chrome, .. }
      | Screen::Software { chrome, .. }
      | Screen::Firehose { chrome, .. }
      | Screen::Developer { chrome, .. }
      | Screen::Dialog { chrome, .. }
      | Screen::Confirm { chrome, .. }
      | Screen::Input { chrome, .. } => chrome,
    }
  }
}

struct CarouselItem {
  id: String,
  title: String,
  subtitle: String,
  icon: Option<(&'static str, u32, u32)>,
  enabled: bool,
  circle: bool,
  red: bool,
  grey: bool,
  toggle: Option<bool>,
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
      circle: false,
      red: false,
      grey: false,
      toggle: None,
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
      circle: false,
      red: false,
      grey: true,
      toggle: None,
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
      circle: true,
      red,
      grey: false,
      toggle,
      width: 180.0,
      description: "",
    }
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
      wake_start: now,
      prev_started: false,
      prev_standstill: true,
      onroad_delay_at: None,
      pressed_id: None,
      press_start: 0.0,
      press_x: 0.0,
      press_y: 0.0,
      long_press_fired: false,
      fps_ema: 60.0,
      active_touches: Vec::new(),
    }
  }

  pub fn open_screen_for_demo(&mut self, name: &str, now: f64) {
    self.stack.clear();
    match name {
      "home" => {
        self.root_scroller.scroll_to(0.0, false);
      }
      "onroad" => {
        self.root_scroller.scroll_to(LOGICAL_W as f32, false);
      }
      "settings" => {
        let mut chrome = NavChrome::new(now);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Settings {
          chrome,
          scroller: HScroller::new(None, true),
        });
      }
      "profiles" => {
        let mut chrome = NavChrome::new(now);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Profiles {
          chrome,
          scroller: HScroller::new(None, true),
          profiles: list_nixpilot_profiles(),
          switching: None,
        });
      }
      "driving" => {
        let mut chrome = NavChrome::new(now);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Driving {
          chrome,
          scroller: HScroller::new(None, true),
        });
      }
      "network" => {
        let mut chrome = NavChrome::new(now);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Network {
          chrome,
          scroller: HScroller::new(None, true),
        });
      }
      "developer" => {
        let mut chrome = NavChrome::new(now);
        chrome.y_filter.set(0.0);
        self.stack.push(Screen::Developer {
          chrome,
          scroller: HScroller::new(None, true),
        });
      }
      "keyboard" => {
        let mut chrome = NavChrome::new(now);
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
        self.stack.clear();
        self.root_scroller.scroll_to(LOGICAL_W as f32, true);
        self.onroad_delay_at = None;
      }
    }
    if st.started && !st.standstill && self.prev_standstill {
      self.stack.clear();
      self.root_scroller.scroll_to(LOGICAL_W as f32, true);
    }
    self.prev_standstill = st.standstill;

    // Update cabin preview override timeout
    let in_cabin = matches!(self.stack.last(), Some(Screen::CabinPreview { .. }));
    st.interactive_timeout_override = if in_cabin { Some(300.0) } else { None };
    if in_cabin {
      st.params.put_bool("IsDriverViewEnabled", true);
    }

    // Handle touch events
    for ev in events {
      st.reset_interaction(ev.t);
      self.handle_touch(ev, st);
    }

    // Check long-press (0.45s) on pressed carousel item
    if let Some(pid) = self.pressed_id.clone() {
      if !self.long_press_fired && st.now - self.press_start >= 0.45 {
        self.long_press_fired = true;
        self.pressed_id = None;
        if let Some(ssid) = pid.strip_prefix("wifi_conn:") {
          let nid = self
            .net
            .wifi
            .lock()
            .ok()
            .and_then(|w| w.networks.iter().find(|n| n.ssid == ssid).and_then(|n| n.network_id));
          if let Some(nid) = nid {
            self.stack.push(Screen::Confirm {
              chrome: NavChrome::new(st.now),
              slider: ConfirmSlider::new(
                format!("slide to forget\n{}", ssid),
                "icons_mici/settings/network/forget.png".into(),
                true,
              ),
              action: ConfirmAction::ForgetWifi(nid),
            });
          }
        } else if let Some(desc) = self.find_description(&pid, st) {
          if !desc.is_empty() {
            self.stack.push(Screen::Dialog {
              chrome: NavChrome::new(st.now),
              title: pid.replace('_', " "),
              body: desc.to_string(),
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
    let mut pending_confirm: Option<ConfirmAction> = None;
    let mut pending_input: Option<(InputAction, String)> = None;

    if let Some(top) = self.stack.last_mut() {
      if top.chrome_mut().update(dt) {
        pop_top = true;
      }
      match top {
        Screen::OffroadAlerts { scroller, .. }
        | Screen::Settings { scroller, .. }
        | Screen::Profiles { scroller, .. }
        | Screen::Driving { scroller, .. }
        | Screen::InitialCruiseSpeed { scroller, .. }
        | Screen::Network { scroller, .. }
        | Screen::EsimStatus { scroller, .. }
        | Screen::Device { scroller, .. }
        | Screen::PrimeQr { scroller, .. }
        | Screen::Regulatory { scroller, .. }
        | Screen::Software { scroller, .. }
        | Screen::Firehose { scroller, .. }
        | Screen::Developer { scroller, .. } => scroller.update(dt),
        Screen::WifiList { scroller, last_scan, .. } => {
          scroller.update(dt);
          if st.now - *last_scan > 6.0 {
            *last_scan = st.now;
            self.net.refresh_async(true);
          }
        }
        Screen::Confirm { slider, action, .. } => {
          if slider.confirmed {
            pending_confirm = Some(action.clone());
            pop_top = true;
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
      if matches!(popped, Some(Screen::CabinPreview { .. })) {
        st.params.put_bool("IsDriverViewEnabled", false);
      }
    }
    if let Some(act) = pending_confirm {
      self.execute_confirm(act, st);
    }
    if let Some((act, val)) = pending_input {
      self.execute_input(act, val, st);
    }
  }

  fn handle_touch(&mut self, ev: &TouchEvent, st: &mut UiState) {
    if self.stack.is_empty() {
      // Root horizontal scroller (Home <-> Onroad).
      // Only allow onroad's swipe-left-to-bookmark gesture when settled on the Onroad page
      // and NOT mid-drag on root_scroller (otherwise crossing 50% mid-drag steals ev.released
      // and freezes root_scroller halfway between Home and Onroad!).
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
          // Home tap
          let alerts_cnt = st.params.active_offroad_alerts().len();
          if ev.x > LOGICAL_W as f32 - ALERTS_ZONE_W && alerts_cnt > 0 {
            self.stack.push(Screen::OffroadAlerts {
              chrome: NavChrome::new(ev.t),
              scroller: HScroller::new(None, true),
            });
          } else {
            self.net.refresh_async(false);
            self.stack.push(Screen::Settings {
              chrome: NavChrome::new(ev.t),
              scroller: HScroller::new(None, true),
            });
          }
        } else {
          // Tap onroad -> snap back to Home
          self.root_scroller.scroll_to(0.0, true);
        }
      }
      return;
    }

    // Top of nav stack
    let chrome_handled = self.stack.last_mut().unwrap().chrome_mut().handle_touch(ev);
    if chrome_handled {
      self.pressed_id = None;
      return;
    }

    match self.stack.last_mut().unwrap() {
      Screen::Confirm { slider, .. } => {
        slider.handle_touch(ev);
        return;
      }
      Screen::Input { dialog, .. } => {
        dialog.handle_touch(ev);
        return;
      }
      Screen::Dialog { .. } | Screen::CabinPreview { .. } => {
        return;
      }
      _ => {}
    }

    // Carousel screen interaction
    let items = self.build_top_items(st);
    let offset = match self.stack.last_mut().unwrap() {
      Screen::OffroadAlerts { scroller, .. }
      | Screen::Settings { scroller, .. }
      | Screen::Profiles { scroller, .. }
      | Screen::Driving { scroller, .. }
      | Screen::InitialCruiseSpeed { scroller, .. }
      | Screen::Network { scroller, .. }
      | Screen::WifiList { scroller, .. }
      | Screen::EsimStatus { scroller, .. }
      | Screen::Device { scroller, .. }
      | Screen::PrimeQr { scroller, .. }
      | Screen::Regulatory { scroller, .. }
      | Screen::Software { scroller, .. }
      | Screen::Firehose { scroller, .. }
      | Screen::Developer { scroller, .. } => {
        let dragged = scroller.handle_touch(ev, true);
        if dragged {
          self.pressed_id = None;
        }
        (scroller.offset, dragged)
      }
      _ => (0.0, false),
    };

    if ev.pressed {
      self.press_start = ev.t;
      self.press_x = ev.x;
      self.press_y = ev.y;
      self.long_press_fired = false;
      self.pressed_id = hit_test_carousel(&items, offset.0, ev.x, ev.y);
    } else if ev.down {
      if (ev.x - self.press_x).hypot(ev.y - self.press_y) > 16.0 {
        self.pressed_id = None;
      }
    } else if ev.released {
      let clicked = if !offset.1 && !self.long_press_fired {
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

  fn build_top_items(&self, st: &UiState) -> Vec<CarouselItem> {
    let Some(top) = self.stack.last() else {
      return Vec::new();
    };
    self.build_items_for(top, st)
  }

  fn find_description(&self, id: &str, st: &UiState) -> Option<&'static str> {
    self
      .build_top_items(st)
      .into_iter()
      .find(|i| i.id == id)
      .map(|i| i.description)
  }

  fn build_items_for(&self, screen: &Screen, st: &UiState) -> Vec<CarouselItem> {
    match screen {
      Screen::Settings { .. } => {
        let mut items = Vec::new();
        if !self.build_info.is_empty() {
          let prof = self.build_info.get("profile").cloned().unwrap_or_else(|| "base".into());
          items.push(
            CarouselItem::rect_btn("profiles", "profiles", prof)
              .with_icon("icons_mici/settings/software.png", 64, 75),
          );
        }
        items.push(
          CarouselItem::rect_btn("driving", "driving", "")
            .with_icon("icons_mici/wheel.png", 64, 64),
        );
        items.push(
          CarouselItem::rect_btn("network", "network", "")
            .with_icon("icons_mici/settings/network/wifi_strength_full.png", 76, 56),
        );
        items.push(
          CarouselItem::rect_btn("device", "device", "")
            .with_icon("icons_mici/settings/device_icon.png", 72, 58),
        );
        items.push(
          CarouselItem::rect_btn("software", "software", "")
            .with_icon("icons_mici/settings/software.png", 64, 75),
        );
        items.push(
          CarouselItem::rect_btn("firehose", "firehose", "")
            .with_icon("icons_mici/settings/firehose.png", 52, 62),
        );
        items.push(
          CarouselItem::rect_btn("developer", "developer", "")
            .with_icon("icons_mici/settings/developer_icon.png", 64, 60),
        );
        items
      }
      Screen::Profiles { profiles, switching, .. } => {
        let active = self.build_info.get("profile").map(|s| s.as_str()).unwrap_or("base");
        let active_k = self.build_info.get("kernel").map(|s| s.as_str()).unwrap_or("");
        let lw = read_last_working();
        let mut items = Vec::new();
        let lw_sub = match &lw {
          None => "none recorded yet".to_string(),
          Some(l) if l.active => format!("active · {} ({})", l.profile, l.rev),
          Some(l) => {
            if l.distance_mi > 0.0 {
              format!("{} · {} · {:.1}mi", l.profile, l.rev, l.distance_mi)
            } else {
              format!("{} · {}", l.profile, l.rev)
            }
          }
        };
        let lw_enabled = lw.as_ref().map(|l| !l.active).unwrap_or(false) && !st.started && switching.is_none();
        items.push(
          CarouselItem::rect_btn("revert_lw", "revert: last working", lw_sub)
            .with_icon("icons_mici/setup/warning.png", 64, 64)
            .with_enabled(lw_enabled)
            .with_desc("Revert to the pinned NixOS specialisation from the last clean drive."),
        );
        for name in profiles {
          let is_act = name == active;
          let meta = read_profile_meta(name);
          let needs_rb = !active_k.is_empty() && meta.get("kernel").map(|k| k.as_str() != active_k).unwrap_or(false);
          let sub = if switching.as_deref() == Some(name.as_str()) {
            if needs_rb { "rebooting...".to_string() } else { "switching...".to_string() }
          } else if is_act {
            "active".to_string()
          } else {
            profile_desc(name, needs_rb)
          };
          let icon = if is_act {
            ("icons_mici/setup/driver_monitoring/dm_check.png", 64, 64)
          } else {
            ("icons_mici/settings/software.png", 64, 75)
          };
          items.push(
            CarouselItem::rect_btn(format!("prof:{}", name), name, sub)
              .with_icon(icon.0, icon.1, icon.2)
              .with_enabled(is_act || (!st.started && switching.is_none())),
          );
        }
        let rev = self.build_info.get("nixpilot_rev").map(|s| s.as_str()).unwrap_or("unknown");
        let trial = read_trial_state();
        let wlan = iface_ipv4("wlan0");
        let ts = iface_ipv4("tailscale0");
        let mut status = format!("{} · {}", active, rev);
        if !trial.is_empty() && trial != "confirmed" {
          status.push_str(&format!(" ({})", trial));
        }
        status.push_str(&format!("\nwifi {}  ts {}", wlan, ts));
        items.push(CarouselItem::grey_card("nix_status", "nixpilot status", status, 476.0));
        items
      }
      Screen::Driving { .. } => {
        let pers_lbl = match st.personality_param {
          0 => "aggressive",
          2 => "relaxed",
          _ => "standard",
        };
        let mut items = Vec::new();
        if !st.cp.loaded || st.has_longitudinal_control() {
          items.push(
            CarouselItem::rect_btn("personality", "driving personality", pers_lbl)
              .with_desc("Standard is recommended. Aggressive follows closer; Relaxed accelerates gentler."),
          );
        }
        if st.cp.loaded && st.has_longitudinal_control() && !st.cp.pcm_cruise {
          let kph = st.params.get_str("InitialCruiseSpeedKph").and_then(|s| s.parse::<i32>().ok()).unwrap_or(0);
          let val = if kph <= 0 {
            "off".to_string()
          } else if st.is_metric {
            format!("{} km/h", kph)
          } else {
            format!("{} mph", (kph as f32 * 0.621371).round() as i32)
          };
          items.push(CarouselItem::rect_btn("init_cruise", "initial cruise speed", val));
        }
        let show_subaru = !st.cp.loaded
          || (st.cp.brand == "subaru" && !st.has_longitudinal_control() && (st.cp.safety_param_0 & 32) != 0);
        if show_subaru {
          items.push(
            CarouselItem::rect_btn("p:AlwaysOnLateral", "always-on lateral", "")
              .with_toggle(st.params.get_bool("AlwaysOnLateral"))
              .with_enabled(!st.engaged)
              .with_desc("Keep openpilot steering active while Cruise Main is on, including through stops."),
          );
          items.push(
            CarouselItem::rect_btn("p:EarlyE2ENavEnabled", "early e2e turns", "")
              .with_toggle(st.params.get_bool("EarlyE2ENavEnabled"))
              .with_enabled(!st.engaged)
              .with_desc("Keep MADS steering live through low-speed turns and feed nav/blinker turn desires."),
          );
          items.push(
            CarouselItem::rect_btn("p:EarlyE2EConfirmTurns", "confirm nav turns", "")
              .with_toggle(st.params.get_bool("EarlyE2EConfirmTurns"))
              .with_enabled(!st.engaged)
              .with_desc("Require matching turn signal before firing 90-degree nav turns."),
          );
        }
        items.push(
          CarouselItem::rect_btn("p:AlwaysOnDM", "always-on driver monitor", "")
            .with_toggle(st.params.get_bool("AlwaysOnDM"))
            .with_enabled(!st.params.get_bool("AlwaysOnDMLock"))
            .with_desc("Monitor the driver even when openpilot is not engaged."),
        );
        items.push(
          CarouselItem::rect_btn("p:IsLdwEnabled", "lane departure warnings", "")
            .with_toggle(st.params.get_bool("IsLdwEnabled"))
            .with_desc("Warn when drifting across a lane line above 31 mph without a turn signal."),
        );
        items.push(
          CarouselItem::rect_btn("p:OpenpilotEnabledToggle", "enable openpilot", "")
            .with_toggle(st.params.get_bool("OpenpilotEnabledToggle"))
            .with_enabled(!st.engaged)
            .with_desc("Enable to use openpilot driver assistance."),
        );
        items
      }
      Screen::InitialCruiseSpeed { options, .. } => {
        let cur = st.params.get_str("InitialCruiseSpeedKph").and_then(|s| s.parse::<i32>().ok()).unwrap_or(0);
        options
          .iter()
          .map(|&v| {
            let lbl = if v == 0 {
              "off".to_string()
            } else if st.is_metric {
              format!("{} km/h", v)
            } else {
              format!("{} mph", v)
            };
            CarouselItem::rect_btn(format!("set_ics:{}", v), lbl, if v == cur { "selected" } else { "" })
          })
          .collect()
      }
      Screen::Network { .. } => {
        let w = self.net.wifi.lock().map(|g| g.clone()).unwrap_or_default();
        let modem = read_modem_snapshot();
        let wifi_sub = if !w.active_ssid.is_empty() {
          if !w.ipv4_address.is_empty() {
            format!("{} · {}", w.active_ssid, w.ipv4_address)
          } else {
            w.active_ssid.clone()
          }
        } else {
          "not connected".to_string()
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
          "cellular / eSIM".to_string()
        };
        vec![
          CarouselItem::rect_btn("wifi_list", "wi-fi", wifi_sub)
            .with_icon("icons_mici/settings/network/wifi_strength_full.png", 76, 56),
          CarouselItem::rect_btn("esim_ui", "cellular / eSIM", esim_sub)
            .with_icon("icons_mici/settings/network/cell_strength_full.png", 60, 40),
          CarouselItem::rect_btn("net_metered", "network usage", &w.metered)
            .with_enabled(!w.tethering_active && !w.active_ssid.is_empty())
            .with_desc("Metered prevents large uploads on this Wi-Fi connection."),
          CarouselItem::rect_btn("tethering_toggle", "enable tethering", "")
            .with_toggle(w.tethering_active)
            .with_desc("Share internet connection through a Wi-Fi hotspot."),
          CarouselItem::rect_btn("tethering_pw", "tethering password", "edit")
            .with_icon("icons_mici/settings/network/tethering.png", 64, 54),
          CarouselItem::rect_btn("p:GsmRoaming", "enable roaming", "")
            .with_toggle(st.params.get_bool("GsmRoaming")),
          CarouselItem::rect_btn("gsm_apn", "apn settings", st.params.get_str("GsmApn").unwrap_or_else(|| "auto".into())),
          CarouselItem::rect_btn("p:GsmMetered", "cellular metered", "")
            .with_toggle(st.params.get_bool("GsmMetered")),
        ]
      }
      Screen::WifiList { .. } => {
        let w = self.net.wifi.lock().map(|g| g.clone()).unwrap_or_default();
        let mut items = Vec::new();
        for n in &w.networks {
          let sub = if n.connected {
            if !w.ipv4_address.is_empty() {
              format!("connected · {} · {}%", w.ipv4_address, n.strength)
            } else {
              format!("connected · {}%", n.strength)
            }
          } else if n.saved {
            format!("saved · {}%", n.strength)
          } else {
            format!("{}%{}", n.strength, if n.secured { " · secured" } else { "" })
          };
          let icon = if n.strength >= 75 {
            "icons_mici/settings/network/wifi_strength_full.png"
          } else if n.strength >= 45 {
            "icons_mici/settings/network/wifi_strength_medium.png"
          } else {
            "icons_mici/settings/network/wifi_strength_low.png"
          };
          items.push(
            CarouselItem::rect_btn(format!("wifi_conn:{}", n.ssid), &n.ssid, sub)
              .with_icon(icon, 54, 40),
          );
        }
        items.push(CarouselItem::rect_btn(
          "wifi_rescan",
          if w.scanning { "scanning..." } else { "rescan wi-fi" },
          &w.status_msg,
        ));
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
        let dongle = st.params.get_str("DongleId").unwrap_or_else(|| "N/A".into());
        let serial = st.params.get_str("HardwareSerial").unwrap_or_else(|| "N/A".into());
        let prime_type = st.params.get_str("PrimeType").unwrap_or_else(|| "0".into());
        let pair_sub = match prime_type.as_str() {
          "2" | "3" => "prime",
          "4" => "prime lite",
          _ => "connect.comma.ai",
        };
        let mut items = vec![
          CarouselItem::grey_card("dev_info", "device ID", format!("{}\nserial: {}", dongle, serial), 420.0),
          CarouselItem::rect_btn("pair", "pair to connect", pair_sub)
            .with_icon("icons_mici/settings/comma_icon.png", 33, 60),
          CarouselItem::rect_btn("p:IsMetric", "use metric units", "")
            .with_toggle(st.is_metric),
          CarouselItem::rect_btn("p:RecordFront", "record & upload cabin camera", "")
            .with_toggle(st.params.get_bool("RecordFront"))
            .with_enabled(!st.engaged && !st.params.get_bool("RecordFrontLock")),
          CarouselItem::rect_btn("p:RecordAudio", "record & upload mic audio", "")
            .with_toggle(st.params.get_bool("RecordAudio"))
            .with_enabled(!st.engaged),
          CarouselItem::rect_btn("cabin_preview", "driver\ncamera preview", "")
            .with_icon("icons_mici/settings/device/cameras.png", 64, 64)
            .with_enabled(!st.started),
          CarouselItem::rect_btn("regulatory", "regulatory info", "")
            .with_icon("icons_mici/settings/device/info.png", 64, 64),
          CarouselItem::rect_btn("reset_calib", "reset calibration", "")
            .with_icon("icons_mici/settings/device/lkas.png", 122, 64)
            .with_enabled(!st.engaged),
          CarouselItem::circle_btn("reboot", "icons_mici/settings/device/reboot.png", 64, 70, false, None)
            .with_enabled(!st.engaged),
        ];
        if !st.ignition {
          items.push(
            CarouselItem::circle_btn("poweroff", "icons_mici/settings/device/power.png", 64, 66, true, None)
              .with_enabled(!st.engaged),
          );
        }
        items
      }
      Screen::PrimeQr { .. } => {
        let dongle = st.params.get_str("DongleId").unwrap_or_else(|| "unregistered".into());
        vec![
          CarouselItem::grey_card("qr_card", "pair device", format!("https://connect.comma.ai/?pair={}", dongle), 476.0),
        ]
      }
      Screen::Regulatory { .. } => {
        vec![
          CarouselItem::grey_card(
            "fcc",
            "FCC / Regulatory",
            "comma four (mici)\nFCC ID: 2A27G-MICI\nIC: 27775-MICI\nComplies with Part 15 FCC Rules.",
            476.0,
          ),
        ]
      }
      Screen::Software { .. } => {
        let ver = st.params.get_str("Version").unwrap_or_else(|| "unknown".into());
        let branch = st.params.get_str("GitBranch").unwrap_or_else(|| "nixpilot".into());
        let commit: String = st.params.get_str("GitCommit").unwrap_or_default().chars().take(7).collect();
        let state = st.params.get_str("UpdaterState").unwrap_or_else(|| "idle".into());
        let mut items = vec![
          CarouselItem::grey_card("sw_info", "openpilot", format!("{} · {}\ncommit {} · {}", ver, branch, commit, state), 450.0),
          CarouselItem::rect_btn("check_update", "check for update", &state)
            .with_icon("icons_mici/settings/software.png", 64, 75),
        ];
        if st.params.get_bool("UpdateAvailable") {
          items.push(CarouselItem::rect_btn("install_update", "install update", "reboot to apply"));
        }
        items.push(
          CarouselItem::rect_btn("uninstall", "uninstall openpilot", "")
            .with_icon("icons_mici/setup/warning.png", 64, 64)
            .with_enabled(!st.started),
        );
        items
      }
      Screen::Firehose { .. } => {
        let count = st
          .params
          .get_str("ApiCache_FirehoseStats")
          .and_then(|s| serde_json::from_str::<Value>(&s).ok())
          .and_then(|v| v.get("segments").and_then(|x| x.as_i64()))
          .unwrap_or(0);
        vec![
          CarouselItem::grey_card("fh_status", "firehose training", "active", 380.0),
          CarouselItem::grey_card("fh_count", "uploaded segments", format!("{} segments", count), 380.0),
          CarouselItem::grey_card("fh_desc", "about firehose", "Connect to Wi-Fi while parked to upload driving data and improve openpilot.", 476.0),
        ]
      }
      Screen::Developer { .. } => {
        let gh = st.params.get_str("GithubUsername").filter(|s| !s.is_empty()).unwrap_or_else(|| "not set".into());
        let jl = match st.params.get_str("JetlinkLink").as_deref() {
          Some("1") => "usb",
          Some("2") => "ios",
          _ => "off",
        };
        let mut items = vec![
          CarouselItem::circle_btn("p:AdbEnabled", "icons_mici/adb_short.png", 82, 82, false, Some(st.params.get_bool("AdbEnabled")))
            .with_enabled(!st.started)
            .with_desc("Enable Android Debug Bridge (ADB) over USB or network."),
          CarouselItem::circle_btn("p:SshEnabled", "icons_mici/ssh_short.png", 82, 82, false, Some(st.params.get_bool("SshEnabled")))
            .with_desc("Enable SSH access using your configured GitHub SSH keys."),
          CarouselItem::rect_btn("ssh_keys", "ssh keys", gh)
            .with_icon("icons_mici/settings/developer/ssh.png", 56, 64),
        ];
        if !st.is_release {
          items.push(
            CarouselItem::rect_btn("p:JoystickDebugMode", "joystick debug\nmode", "")
              .with_toggle(st.params.get_bool("JoystickDebugMode"))
              .with_enabled(!st.started),
          );
          items.push(
            CarouselItem::rect_btn("p:LongitudinalManeuverMode", "longitudinal maneuver mode", "")
              .with_toggle(st.params.get_bool("LongitudinalManeuverMode"))
              .with_enabled(!st.started && st.has_longitudinal_control()),
          );
          items.push(
            CarouselItem::rect_btn("p:LateralManeuverMode", "lateral maneuver mode", "")
              .with_toggle(st.params.get_bool("LateralManeuverMode"))
              .with_enabled(!st.started),
          );
          if st.cp.alpha_long_available {
            items.push(
              CarouselItem::rect_btn("alpha_long", "alpha longitudinal", "")
                .with_toggle(st.params.get_bool("AlphaLongitudinalEnabled"))
                .with_enabled(!st.engaged),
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
              .with_toggle(st.navigation_enabled),
          );
        }
        items.push(
          CarouselItem::rect_btn("jetlink_cycle", "jetlink", jl)
            .with_icon("icons_mici/chestnut_green.png", 54, 40)
            .with_enabled(!st.started)
            .with_desc("Run large driving models over USB-C on an external host (off / usb / ios)."),
        );
        items
      }
      Screen::OffroadAlerts { .. } => {
        let alerts = st.params.active_offroad_alerts();
        if alerts.is_empty() {
          vec![CarouselItem::grey_card("no_alerts", "all clear", "No active offroad alerts.", 440.0)]
        } else {
          alerts
            .into_iter()
            .map(|(k, text, sev)| {
              let mut c = CarouselItem::grey_card(format!("alert:{}", k), k.trim_start_matches("Offroad_"), text, 460.0);
              if sev > 0 {
                c.red = true;
              }
              c
            })
            .collect()
        }
      }
      _ => Vec::new(),
    }
  }

  fn handle_carousel_click(&mut self, id: &str, st: &mut UiState, now: f64) {
    // Generic boolean param toggles (`p:<Key>`)
    if let Some(key) = id.strip_prefix("p:") {
      let cur = st.params.get_bool(key);
      st.params.put_bool(key, !cur);
      if matches!(
        key,
        "AlwaysOnLateral"
          | "EarlyE2ENavEnabled"
          | "EarlyE2EConfirmTurns"
          | "OpenpilotEnabledToggle"
          | "RecordFront"
          | "RecordAudio"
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
          profiles: list_nixpilot_profiles(),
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
        if let Some(lw) = read_last_working() {
          self.stack.push(Screen::Confirm {
            chrome: NavChrome::new(now),
            slider: ConfirmSlider::new(
              format!("slide: revert\n{}", lw.profile),
              "icons_mici/setup/warning.png".into(),
              false,
            ),
            action: ConfirmAction::RevertLastWorking,
          });
        }
      }
      s if s.starts_with("prof:") => {
        let name = s.trim_start_matches("prof:").to_string();
        let active = self.build_info.get("profile").map(|x| x.as_str()).unwrap_or("base");
        if name != active {
          let is_long = name == "long" || name.ends_with("-long");
          let title = if is_long {
            format!("slide: {}\n(no AEB)", name)
          } else {
            format!("slide to switch:\n{}", name)
          };
          let icon = if is_long {
            "icons_mici/setup/warning.png"
          } else {
            "icons_mici/setup/driver_monitoring/dm_check.png"
          };
          self.stack.push(Screen::Confirm {
            chrome: NavChrome::new(now),
            slider: ConfirmSlider::new(title, icon.into(), is_long),
            action: ConfirmAction::SwitchProfile(name),
          });
        }
      }
      "personality" => {
        let next = (st.personality_param + 1) % 3;
        st.params.put_str("LongitudinalPersonality", &next.to_string());
        st.refresh_params();
      }
      "init_cruise" => {
        let opts: Vec<i32> = std::iter::once(0).chain((20..=140).step_by(5)).collect();
        self.stack.push(Screen::InitialCruiseSpeed {
          chrome: NavChrome::new(now),
          scroller: HScroller::new(None, true),
          options: opts,
        });
      }
      s if s.starts_with("set_ics:") => {
        if let Ok(v) = s.trim_start_matches("set_ics:").parse::<i32>() {
          let kph = if st.is_metric || v == 0 { v } else { (v as f32 * 1.60934).round() as i32 };
          st.params.put_str("InitialCruiseSpeedKph", &kph.to_string());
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
      "wifi_rescan" => self.net.refresh_async(true),
      s if s.starts_with("wifi_conn:") => {
        let ssid = s.trim_start_matches("wifi_conn:").to_string();
        let found = self
          .net
          .wifi
          .lock()
          .ok()
          .and_then(|w| w.networks.iter().find(|n| n.ssid == ssid).cloned());
        if let Some(n) = found {
          if n.connected {
            if let Some(nid) = n.network_id {
              self.stack.push(Screen::Confirm {
                chrome: NavChrome::new(now),
                slider: ConfirmSlider::new(
                  format!("slide to forget\n{}", n.ssid),
                  "icons_mici/settings/network/forget.png".into(),
                  true,
                ),
                action: ConfirmAction::ForgetWifi(nid),
              });
            }
          } else if n.saved || !n.secured {
            self.net.connect_async(n.ssid, None, n.network_id);
          } else {
            self.stack.push(Screen::Input {
              chrome: NavChrome::new(now),
              dialog: InputDialog::new(format!("password for {}...", n.ssid), String::new(), 8, 63),
              action: InputAction::WifiPassword(n.ssid),
            });
          }
        }
      }
      s if s.starts_with("wifi_forget:") => {
        if let Ok(nid) = s.trim_start_matches("wifi_forget:").parse::<i32>() {
          self.stack.push(Screen::Confirm {
            chrome: NavChrome::new(now),
            slider: ConfirmSlider::new("slide to\nforget wi-fi".into(), "icons_mici/settings/network/forget.png".into(), true),
            action: ConfirmAction::ForgetWifi(nid),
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
        self.net.set_tethering_async(!cur, pw);
      }
      "tethering_pw" => {
        let cur = self.net.wifi.lock().map(|g| g.tethering_password.clone()).unwrap_or_default();
        self.stack.push(Screen::Input {
          chrome: NavChrome::new(now),
          dialog: InputDialog::new("enter password...".into(), cur, 8, 63),
          action: InputAction::TetheringPassword,
        });
      }
      "gsm_apn" => {
        let cur = st.params.get_str("GsmApn").unwrap_or_default();
        self.stack.push(Screen::Input {
          chrome: NavChrome::new(now),
          dialog: InputDialog::new("enter APN...".into(), cur, 0, 64),
          action: InputAction::GsmApn,
        });
      }
      "pair" => {
        if !system_time_valid() {
          self.stack.push(Screen::Dialog {
            chrome: NavChrome::new(now),
            title: "time not synced".into(),
            body: "Connect to Wi-Fi or LTE to sync system time before pairing.".into(),
          });
        } else {
          self.stack.push(Screen::PrimeQr {
            chrome: NavChrome::new(now),
            scroller: HScroller::new(None, false),
          });
        }
      }
      "cabin_preview" => {
        st.params.put_bool("IsDriverViewEnabled", true);
        self.stack.push(Screen::CabinPreview {
          chrome: NavChrome::new(now),
        });
      }
      "regulatory" => self.stack.push(Screen::Regulatory {
        chrome: NavChrome::new(now),
        scroller: HScroller::new(None, false),
      }),
      "reset_calib" => self.stack.push(Screen::Confirm {
        chrome: NavChrome::new(now),
        slider: ConfirmSlider::new("slide to\nreset".into(), "icons_mici/settings/device/lkas.png".into(), false),
        action: ConfirmAction::ResetCalibration,
      }),
      "reboot" => self.stack.push(Screen::Confirm {
        chrome: NavChrome::new(now),
        slider: ConfirmSlider::new("slide to\nreboot".into(), "icons_mici/settings/device/reboot.png".into(), false),
        action: ConfirmAction::Reboot,
      }),
      "poweroff" => self.stack.push(Screen::Confirm {
        chrome: NavChrome::new(now),
        slider: ConfirmSlider::new("slide to\npower off".into(), "icons_mici/settings/device/power.png".into(), true),
        action: ConfirmAction::PowerOff,
      }),
      "check_update" => signal_updater(libc::SIGUSR1),
      "install_update" => {
        st.params.put_bool("DoReboot", true);
      }
      "uninstall" => self.stack.push(Screen::Confirm {
        chrome: NavChrome::new(now),
        slider: ConfirmSlider::new("slide to\nuninstall".into(), "icons_mici/setup/warning.png".into(), true),
        action: ConfirmAction::Uninstall,
      }),
      "ssh_keys" => {
        let cur = st.params.get_str("GithubUsername").unwrap_or_default();
        self.stack.push(Screen::Input {
          chrome: NavChrome::new(now),
          dialog: InputDialog::new("GitHub username...".into(), cur, 0, 40),
          action: InputAction::GithubUsername,
        });
      }
      "alpha_long" => {
        if st.params.get_bool("AlphaLongitudinalEnabled") {
          st.params.put_bool("AlphaLongitudinalEnabled", false);
          st.params.put_bool("OnroadCycleRequested", true);
        } else {
          self.stack.push(Screen::Confirm {
            chrome: NavChrome::new(now),
            slider: ConfirmSlider::new("enable alpha\nlong (no AEB)".into(), "icons_mici/setup/warning.png".into(), true),
            action: ConfirmAction::EnableAlphaLong,
          });
        }
      }
      "jetlink_cycle" => {
        let cur = st.params.get_str("JetlinkLink").and_then(|s| s.parse::<i32>().ok()).unwrap_or(0);
        let next = (cur + 1) % 3;
        st.params.put_str("JetlinkLink", &next.to_string());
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
        request_profile_switch("last-working", true);
      }
      ConfirmAction::ForgetWifi(nid) => {
        self.net.forget_async(nid);
        self.net.refresh_async(true);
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
      }
    }
  }

  fn execute_input(&mut self, action: InputAction, val: String, st: &mut UiState) {
    match action {
      InputAction::WifiPassword(ssid) => {
        self.net.connect_async(ssid, Some(val), None);
      }
      InputAction::TetheringPassword => {
        if let Ok(mut w) = self.net.wifi.lock() {
          w.tethering_password = val.clone();
        }
        let _ = crate::network::tetherd_call(serde_json::json!({
          "op": "save_json",
          "target": "tethering",
          "data": { "password": val }
        }));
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
        } else {
          st.params.put_str("GithubUsername", &user);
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
      self.render_screen_idx(len - 2, canvas, assets, st);
      let dim = ((1.0 - top_y / LOGICAL_H as f32) * 0.65).clamp(0.0, 0.65);
      canvas.fill_rect(RectF::new(0.0, 0.0, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK.with_alpha(dim));
    }
    if len >= 1 {
      self.render_screen_idx(len - 1, canvas, assets, st);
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

  fn render_home(&self, canvas: &mut Canvas, assets: &mut Assets, st: &UiState, rect: RectF) {
    let t = (st.now - self.wake_start) as f32;
    let p_title = (t / 0.8).clamp(0.0, 1.0);
    let p_ver = ((t - 0.2) / 0.8).clamp(0.0, 1.0);
    let title_y = rect.y + 4.0 + 44.0 * (1.0 - p_title).powi(3);

    canvas.draw_text_line(
      assets,
      FontWeight::Display,
      92.0,
      rect.x + HOME_PAD - 2.0,
      title_y,
      "openpilot",
      Rgba::WHITE.with_alpha(p_title),
      -0.02,
      false,
    );

    // Version + branch + Nixpilot profile/rev line
    let ver = st.params.get_str("Version").unwrap_or_else(|| "0.10".into());
    let branch = st.params.get_str("GitBranch").unwrap_or_else(|| "mainline".into());
    let prof = self.build_info.get("profile").map(|s| s.as_str()).unwrap_or("mainline");
    let rev = self.build_info.get("nixpilot_rev").map(|s| s.as_str()).unwrap_or("");
    let nix_line = if rev.is_empty() {
      format!("nix:{}", prof)
    } else {
      format!("nix:{} ({})", prof, rev)
    };

    let ver_y = rect.y + 84.0 + 22.0 * (1.0 - p_ver).powi(3);
    let (vw, _) = assets.measure_text(FontWeight::Roman, 34.0, &ver, 0.0);
    canvas.draw_text_line(assets, FontWeight::Roman, 34.0, rect.x + HOME_PAD, ver_y, &ver, Rgba::WHITE.with_alpha(p_ver), 0.0, false);
    let branch_x = rect.x + HOME_PAD + vw + 14.0;
    let branch_max_w = (rect.x + rect.w - HOME_PAD - branch_x).max(40.0);
    let mut branch_fit = branch.clone();
    while assets.measure_text(FontWeight::Roman, 34.0, &branch_fit, 0.0).0 > branch_max_w && branch_fit.len() > 4 {
      branch_fit.pop();
    }
    if branch_fit.len() < branch.len() {
      branch_fit.pop();
      branch_fit.push('…');
    }
    canvas.draw_text_line(assets, FontWeight::Roman, 34.0, branch_x, ver_y, &branch_fit, Rgba::GREY.with_alpha(p_ver), 0.0, false);
    canvas.draw_text_line(assets, FontWeight::Roman, 32.0, rect.x + HOME_PAD, ver_y + 38.0, &nix_line, Rgba::GREY.with_alpha(p_ver), 0.0, false);

    // Bottom status bar icons (staggered fade-in)
    let mut x = rect.x + HOME_PAD;
    let footer_y = rect.y + rect.h - 52.0;
    let icon_alpha = |idx: usize| -> f32 {
      (((t - (0.7 + idx as f32 * 0.1)) / 0.5).clamp(0.0, 1.0)) * 0.9
    };

    // Settings gear
    canvas.draw_icon(assets, "icons_mici/settings.png", x, footer_y, 48, 48, icon_alpha(0));
    x += 66.0;

    // Network signal icon
    let (net_rel, nw, nh) = match st.net_type {
      NetType::Wifi => (
        match st.net_strength {
          0 => "icons_mici/settings/network/wifi_strength_none.png",
          1..=2 => "icons_mici/settings/network/wifi_strength_low.png",
          3 => "icons_mici/settings/network/wifi_strength_medium.png",
          _ => "icons_mici/settings/network/wifi_strength_full.png",
        },
        54u32,
        40u32,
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
      ),
      _ => ("icons_mici/settings/network/wifi_strength_slash.png", 54, 47),
    };
    canvas.draw_icon(assets, net_rel, x, footer_y + (48.0 - nh as f32) * 0.5, nw, nh, icon_alpha(1));
    x += nw as f32 + 18.0;

    let mut idx = 2usize;
    if st.chestnut_loading {
      let pulse = 0.35 + 0.65 * (0.5 - 0.5 * ((st.now * 6.0) as f32).cos());
      canvas.draw_icon(assets, "icons_mici/chestnut.png", x, footer_y + 4.0, 68, 40, icon_alpha(idx) * pulse);
      x += 84.0;
      idx += 1;
    } else if st.chestnut_active || st.chestnut_present {
      canvas.draw_icon(assets, "icons_mici/chestnut_green.png", x, footer_y + 4.0, 54, 40, icon_alpha(idx));
      x += 72.0;
      idx += 1;
    }
    if st.recording_audio {
      canvas.draw_icon(assets, "icons_mici/microphone.png", x, footer_y + 1.0, 32, 46, icon_alpha(idx));
      idx += 1;
    }

    // Alerts pill (bottom right)
    let alerts = st.params.active_offroad_alerts();
    if !alerts.is_empty() {
      let px = rect.x + rect.w - 104.0 - HOME_PAD;
      let py = rect.y + rect.h - 52.0;
      let pa = ((t - (0.7 + idx as f32 * 0.1)) / 0.5).clamp(0.0, 1.0);
      canvas.draw_icon(assets, "icons_mici/alerts_pill.png", px, py, 104, 52, pa);
      canvas.draw_icon(assets, "icons_mici/setup/warning.png", px + 12.0, py + 8.0, 36, 36, pa);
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

  fn render_screen_idx(&mut self, idx: usize, canvas: &mut Canvas, assets: &mut Assets, st: &UiState) {
    let y_off = self.stack[idx].chrome().y_filter.x;

    match &self.stack[idx] {
      Screen::CabinPreview { .. } => {
        self.onroad.render_cabin_preview(canvas, assets, st, y_off);
        self.stack[idx].chrome().draw_handle(canvas, st.now);
        return;
      }
      Screen::Dialog { title, body, .. } => {
        let title = title.clone();
        let body = body.clone();
        canvas.fill_rect(RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK);
        canvas.fill_rounded_rect(RectF::new(16.0, 32.0 + y_off, LOGICAL_W as f32 - 32.0, 192.0), 28.0, Rgba::new(34, 36, 42, 255));
        if !title.is_empty() {
          canvas.draw_text_box(assets, RectF::new(36.0, 44.0 + y_off, LOGICAL_W as f32 - 72.0, 44.0), &title, FontWeight::Bold, 34.0, Rgba::WHITE, AlignH::Left, AlignV::Top, false, 1.0, 0.0, false);
        }
        let by = if title.is_empty() { 48.0 } else { 92.0 };
        canvas.draw_text_box(assets, RectF::new(36.0, by + y_off, LOGICAL_W as f32 - 72.0, 122.0), &body, FontWeight::Roman, 26.0, Rgba::GREY, AlignH::Left, AlignV::Top, true, 1.08, 0.0, false);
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
      Screen::PrimeQr { .. } => {
        let dongle = st.params.get_str("DongleId").unwrap_or_else(|| "unregistered".into());
        let url = format!("https://connect.comma.ai/?pair={}", dongle);
        canvas.fill_rect(RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK);
        if let Some(qr) = assets.qr_pixmap(&url, 184).cloned() {
          canvas.fill_rounded_rect(RectF::new(22.0, 30.0 + y_off, qr.width() as f32 + 12.0, qr.height() as f32 + 12.0), 14.0, Rgba::WHITE);
          canvas.draw_pixmap_at(&qr, 28.0, 36.0 + y_off, 1.0, 1.0);
        }
        canvas.draw_text_box(assets, RectF::new(230.0, 44.0 + y_off, 290.0, 56.0), "pair device", FontWeight::Bold, 40.0, Rgba::WHITE, AlignH::Left, AlignV::Top, false, 1.0, 0.0, false);
        canvas.draw_text_box(assets, RectF::new(230.0, 102.0 + y_off, 290.0, 110.0), "Scan with comma connect to pair your comma four.", FontWeight::Roman, 26.0, Rgba::GREY, AlignH::Left, AlignV::Top, true, 1.05, 0.0, false);
        self.stack[idx].chrome().draw_handle(canvas, st.now);
        return;
      }
      _ => {}
    }

    // Horizontal carousel screen
    let items = self.build_items_for(&self.stack[idx], st);
    let mut total_w = 18.0f32;
    for it in &items {
      total_w += it.width + 16.0;
    }
    total_w += 8.0;

    let offset = match &mut self.stack[idx] {
      Screen::OffroadAlerts { scroller, .. }
      | Screen::Settings { scroller, .. }
      | Screen::Profiles { scroller, .. }
      | Screen::Driving { scroller, .. }
      | Screen::InitialCruiseSpeed { scroller, .. }
      | Screen::Network { scroller, .. }
      | Screen::WifiList { scroller, .. }
      | Screen::EsimStatus { scroller, .. }
      | Screen::Device { scroller, .. }
      | Screen::Regulatory { scroller, .. }
      | Screen::Software { scroller, .. }
      | Screen::Firehose { scroller, .. }
      | Screen::Developer { scroller, .. } => {
        scroller.content_w = total_w.max(LOGICAL_W as f32);
        scroller.offset
      }
      _ => 0.0,
    };

    canvas.fill_rect(RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK);

    let mut x = 18.0 - offset;
    for it in &items {
      if x + it.width > -20.0 && x < LOGICAL_W as f32 + 20.0 {
        let r = RectF::new(x, 34.0 + y_off, it.width, 180.0);
        let pressed = self.pressed_id.as_deref() == Some(it.id.as_str());
        if it.circle {
          if let Some((rel, iw, ih)) = it.icon {
            draw_big_circle_button(canvas, assets, r, rel, iw, ih, pressed, it.enabled, it.red, it.toggle);
          }
        } else {
          draw_big_button(
            canvas,
            assets,
            r,
            &it.title,
            &it.subtitle,
            it.icon,
            pressed,
            it.enabled,
            it.toggle,
            it.grey,
          );
        }
      }
      x += it.width + 16.0;
    }

    match &self.stack[idx] {
      Screen::OffroadAlerts { scroller, .. }
      | Screen::Settings { scroller, .. }
      | Screen::Profiles { scroller, .. }
      | Screen::Driving { scroller, .. }
      | Screen::InitialCruiseSpeed { scroller, .. }
      | Screen::Network { scroller, .. }
      | Screen::WifiList { scroller, .. }
      | Screen::EsimStatus { scroller, .. }
      | Screen::Device { scroller, .. }
      | Screen::Regulatory { scroller, .. }
      | Screen::Software { scroller, .. }
      | Screen::Firehose { scroller, .. }
      | Screen::Developer { scroller, .. } => scroller.draw_indicator(canvas, y_off),
      _ => {}
    }

    self.stack[idx].chrome().draw_handle(canvas, st.now);
  }
}

fn hit_test_carousel(items: &[CarouselItem], offset: f32, tx: f32, ty: f32) -> Option<String> {
  if ty < 26.0 || ty > 224.0 {
    return None;
  }
  let mut x = 18.0 - offset;
  for it in items {
    if tx >= x && tx <= x + it.width && it.enabled && !it.grey {
      return Some(it.id.clone());
    }
    x += it.width + 16.0;
  }
  None
}

fn profile_desc(name: &str, needs_reboot: bool) -> String {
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
        "reboot required".into()
      } else {
        "NixOS specialisation".into()
      }
    }
  }
}

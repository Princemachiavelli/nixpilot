//! Atomic `/data/params/d/` persistence, `params_keys.h` defaults, Nixpilot `/BUILD`
//! & specialisation metadata, and offroad alert parsing.

use serde_json::Value;
use std::collections::HashMap;
use std::fs::{self, File};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

static TMP_COUNTER: AtomicU64 = AtomicU64::new(0);

/// Mirrors non-empty defaults from `openpilot/common/params_keys.h`.
pub fn default_str(key: &str) -> Option<&'static str> {
  match key {
    "OpenpilotEnabledToggle" | "AlwaysOnLateral" | "GsmMetered" => Some("1"),
    "InitialCruiseSpeedKph" => Some("40"),
    "LongitudinalPersonality" => Some("1"),
    "CompletedTrainingVersion" | "HasAcceptedTerms" => Some("0"),
    _ => None,
  }
}

#[derive(Clone, Debug)]
pub struct OffroadAlertItem {
  pub key: String,
  pub title: String,
  pub body: String,
  pub severity: i32, // -1=update, 0=normal/orange, 1+=critical/red
  pub icon: Option<String>,
}

/// Split an alert string at the first sentence boundary (matching `offroad_alerts.py`).
pub fn split_alert_text(text: &str) -> (String, String) {
  let trimmed = text.trim();
  let bytes = trimmed.as_bytes();
  for i in 0..bytes.len() {
    if matches!(bytes[i], b'.' | b'!' | b'?') {
      let next = i + 1;
      if next >= bytes.len() || bytes[next].is_ascii_whitespace() {
        let title = trimmed[..next].trim().to_string();
        let body = trimmed[next..].trim().to_string();
        return (title, body);
      }
    }
  }
  (trimmed.to_string(), String::new())
}

pub struct Params {
  dir: PathBuf,
}

impl Params {
  pub fn new() -> Self {
    let dir = std::env::var("PARAMS_ROOT")
      .map(PathBuf::from)
      .unwrap_or_else(|_| PathBuf::from("/data/params/d"));
    Self { dir }
  }

  pub fn get_bytes(&self, key: &str) -> Option<Vec<u8>> {
    fs::read(self.dir.join(key)).ok()
  }

  pub fn get_str(&self, key: &str) -> Option<String> {
    if let Some(bytes) = self.get_bytes(key) {
      let s = String::from_utf8_lossy(&bytes).trim_end_matches('\0').to_string();
      return Some(s);
    }
    default_str(key).map(|s| s.to_string())
  }

  pub fn get_int(&self, key: &str) -> Option<i32> {
    self.get_str(key)?.trim().parse::<i32>().ok()
  }

  pub fn get_bool(&self, key: &str) -> bool {
    if let Some(bytes) = self.get_bytes(key) {
      return bytes.first() == Some(&b'1');
    }
    default_str(key).map(|s| s == "1").unwrap_or(false)
  }

  pub fn put_bytes(&self, key: &str, data: &[u8]) {
    let _ = fs::create_dir_all(&self.dir);
    let seq = TMP_COUNTER.fetch_add(1, Ordering::Relaxed);
    let tmp = self
      .dir
      .join(format!(".tmp.{}.{}.{:x}", key, std::process::id(), seq));
    let dst = self.dir.join(key);
    let write_ok = File::create(&tmp).and_then(|mut f| {
      f.write_all(data)?;
      f.sync_all()
    });
    if write_ok.is_ok() {
      if fs::rename(&tmp, &dst).is_err() {
        let _ = fs::remove_file(&tmp);
      }
    } else {
      let _ = fs::remove_file(&tmp);
    }
  }

  pub fn put_str(&self, key: &str, val: &str) {
    self.put_bytes(key, val.as_bytes());
  }

  pub fn put_bool(&self, key: &str, val: bool) {
    self.put_bytes(key, if val { b"1" } else { b"0" });
  }

  pub fn remove(&self, key: &str) {
    let _ = fs::remove_file(self.dir.join(key));
  }

  /// List active Offroad_* alerts plus `UpdateAvailable` (matching `offroad_alerts.py`).
  pub fn active_offroad_alerts(&self) -> Vec<OffroadAlertItem> {
    let mut out = Vec::new();
    if self.get_bool("UpdateAvailable") {
      let desc = self
        .get_str("UpdaterNewDescription")
        .unwrap_or_else(|| "Update ready to install. Tap to reboot.".to_string());
      let full = format!("Update available. {}", desc.trim());
      let (title, body) = split_alert_text(&full);
      out.push(OffroadAlertItem {
        key: "UpdateAvailable".to_string(),
        title,
        body,
        severity: -1,
        icon: Some("icons_mici/settings/device/green_wheel.png".to_string()),
      });
    }
    let Ok(rd) = fs::read_dir(&self.dir) else {
      return out;
    };
    for ent in rd.flatten() {
      let name = ent.file_name().to_string_lossy().to_string();
      if !name.starts_with("Offroad_") {
        continue;
      }
      let Ok(raw) = fs::read_to_string(ent.path()) else {
        continue;
      };
      let trimmed = raw.trim();
      if trimmed.is_empty() {
        continue;
      }
      let (text, severity, icon) = if let Ok(v) = serde_json::from_str::<Value>(trimmed) {
        let extra = v.get("extra").and_then(|x| x.as_str()).unwrap_or("");
        let t = v
          .get("text")
          .and_then(|x| x.as_str())
          .unwrap_or(trimmed)
          .replace("%1", extra);
        let sev = v.get("severity").and_then(|x| x.as_i64()).unwrap_or(0) as i32;
        let ic = v.get("icon").and_then(|x| x.as_str()).map(|s| s.to_string());
        (t, sev, ic)
      } else {
        (trimmed.to_string(), 0, None)
      };
      let (title, body) = split_alert_text(&text);
      out.push(OffroadAlertItem {
        key: name,
        title,
        body,
        severity,
        icon,
      });
    }
    out.sort_by(|a, b| b.severity.cmp(&a.severity).then_with(|| a.key.cmp(&b.key)));
    out
  }
}

pub fn read_uname_release() -> String {
  let mut uts: libc::utsname = unsafe { std::mem::zeroed() };
  if unsafe { libc::uname(&mut uts) } == 0 {
    unsafe { std::ffi::CStr::from_ptr(uts.release.as_ptr()).to_string_lossy().into_owned() }
  } else {
    String::new()
  }
}

pub fn read_kv_file(path: &Path) -> HashMap<String, String> {
  let mut map = HashMap::new();
  if let Ok(content) = fs::read_to_string(path) {
    for line in content.lines() {
      if let Some((k, v)) = line.split_once('=') {
        map.insert(k.trim().to_string(), v.trim().to_string());
      }
    }
  }
  map
}

pub fn read_nixpilot_build() -> HashMap<String, String> {
  read_kv_file(Path::new("/BUILD"))
}

pub fn base_system_dir() -> String {
  fs::read_to_string("/etc/nixpilot-base-system")
    .map(|s| s.trim().to_string())
    .unwrap_or_default()
}

pub fn list_nixpilot_profiles() -> Vec<String> {
  let mut profiles = vec!["base".to_string()];
  let base = base_system_dir();
  if !base.is_empty() {
    let spec_dir = Path::new(&base).join("specialisation");
    if let Ok(rd) = fs::read_dir(spec_dir) {
      let mut names: Vec<String> = rd
        .flatten()
        .map(|e| e.file_name().to_string_lossy().to_string())
        .collect();
      names.sort();
      for n in names {
        if !profiles.contains(&n) {
          profiles.push(n);
        }
      }
    }
  }
  profiles
}

pub fn read_profile_meta(name: &str) -> HashMap<String, String> {
  let base = base_system_dir();
  if base.is_empty() {
    return HashMap::new();
  }
  let target = if name == "base" {
    PathBuf::from(&base)
  } else {
    Path::new(&base).join("specialisation").join(name)
  };
  read_kv_file(&target.join("nixpilot-meta"))
}

#[derive(Clone, Debug, Default)]
pub struct LastWorking {
  pub profile: String,
  pub rev: String,
  pub kernel: String,
  pub distance_mi: f64,
  pub active: bool,
}

pub fn read_last_working() -> Option<LastWorking> {
  let gcroot = Path::new("/nix/var/nix/gcroots/nixpilot-last-working");
  let target = fs::canonicalize(gcroot).ok()?;
  if !target.join("bin/switch-to-configuration").exists() {
    return None;
  }
  let target_s = target.to_string_lossy().to_string();
  let meta = read_kv_file(&target.join("nixpilot-meta"));
  let rec: Value = fs::read_to_string("/data/nixpilot/last-working.json")
    .ok()
    .and_then(|s| serde_json::from_str(&s).ok())
    .filter(|v: &Value| v.get("target").and_then(|t| t.as_str()) == Some(target_s.as_str()))
    .unwrap_or(Value::Null);
  let cur = fs::canonicalize("/run/current-system")
    .map(|p| p.to_string_lossy().to_string())
    .unwrap_or_default();

  Some(LastWorking {
    profile: rec
      .get("profile")
      .and_then(|v| v.as_str())
      .or_else(|| meta.get("profile").map(|s| s.as_str()))
      .unwrap_or("unknown")
      .to_string(),
    rev: rec
      .get("rev")
      .and_then(|v| v.as_str())
      .or_else(|| meta.get("rev").map(|s| s.as_str()))
      .unwrap_or("unknown")
      .to_string(),
    kernel: rec
      .get("kernel")
      .and_then(|v| v.as_str())
      .or_else(|| meta.get("kernel").map(|s| s.as_str()))
      .unwrap_or("")
      .to_string(),
    distance_mi: rec.get("distance_mi").and_then(|v| v.as_f64()).unwrap_or(0.0),
    active: !cur.is_empty() && cur == target_s,
  })
}

pub fn read_trial_state() -> String {
  fs::read_to_string("/run/nixpilot-trial-state")
    .map(|s| s.trim().to_string())
    .unwrap_or_default()
}

pub fn system_time_valid() -> bool {
  let now = std::time::SystemTime::now()
    .duration_since(std::time::UNIX_EPOCH)
    .map(|d| d.as_secs())
    .unwrap_or(0);
  now > 1_700_000_000
}

//! Native Rust network & system backends for mainline NixOS `mici`:
//! - `wpa_supplicant` Unix datagram control socket (`/run/wpa_supplicant/wlan0`)
//! - `nixpilot-tetherd` Unix stream JSON (`/run/nixpilot-tetherd/sock`)
//! - `nixpilot-profiled` Unix stream JSON (`/run/nixpilot-profiled/sock`)
//! - Zero-subprocess `getifaddrs` IPv4 lookup (`wlan0`, `usb0`, `tailscale0`)
//! - `/dev/shm/modem` JSON reader & `/proc` signal helper for `updated`

use serde_json::{json, Value};
use std::ffi::CStr;
use std::fs;
use std::io::{Read, Write};
use std::os::unix::net::{UnixDatagram, UnixStream};
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::Duration;

#[derive(Clone, Debug)]
pub struct WifiNetwork {
  pub ssid: String,
  pub strength: u8, // 0..100
  pub secured: bool,
  pub connected: bool,
  pub saved: bool,
  pub network_id: Option<i32>,
}

#[derive(Clone, Debug, Default)]
pub struct WifiSnapshot {
  pub networks: Vec<WifiNetwork>,
  pub active_ssid: String,
  pub ipv4_address: String,
  pub tethering_active: bool,
  pub tethering_password: String,
  pub metered: String, // "default" | "metered" | "unmetered"
  pub scanning: bool,
  pub status_msg: String,
}

#[derive(Clone, Debug, Default)]
pub struct ModemSnapshot {
  pub state: String,
  pub operator: String,
  pub ip: String,
  pub signal_dbm: i32,
  pub technology: String,
  pub imei: String,
  pub iccid: String,
}

pub fn iface_ipv4(iface: &str) -> String {
  unsafe {
    let mut ifap: *mut libc::ifaddrs = std::ptr::null_mut();
    if libc::getifaddrs(&mut ifap) != 0 {
      return "offline".to_string();
    }
    let mut cur = ifap;
    let mut result = None;
    while !cur.is_null() {
      let ifa = &*cur;
      if !ifa.ifa_name.is_null() && !ifa.ifa_addr.is_null() {
        let name = CStr::from_ptr(ifa.ifa_name).to_string_lossy();
        if name == iface && (*ifa.ifa_addr).sa_family as i32 == libc::AF_INET {
          let sin = &*(ifa.ifa_addr as *const libc::sockaddr_in);
          let b = sin.sin_addr.s_addr.to_ne_bytes();
          result = Some(format!("{}.{}.{}.{}", b[0], b[1], b[2], b[3]));
          break;
        }
      }
      cur = ifa.ifa_next;
    }
    libc::freeifaddrs(ifap);
    result.unwrap_or_else(|| "offline".to_string())
  }
}

pub fn read_modem_snapshot() -> ModemSnapshot {
  let mut snap = ModemSnapshot::default();
  if let Ok(raw) = fs::read_to_string("/dev/shm/modem") {
    if let Ok(v) = serde_json::from_str::<Value>(&raw) {
      snap.state = v.get("state").and_then(|x| x.as_str()).unwrap_or("").to_string();
      snap.operator = v
        .get("operator")
        .or_else(|| v.get("carrier"))
        .and_then(|x| x.as_str())
        .unwrap_or("")
        .to_string();
      snap.ip = v
        .get("public_ip")
        .or_else(|| v.get("ip"))
        .and_then(|x| x.as_str())
        .unwrap_or("")
        .to_string();
      snap.signal_dbm = v.get("signal_strength").and_then(|x| x.as_i64()).unwrap_or(0) as i32;
      snap.technology = v.get("network_type").and_then(|x| x.as_str()).unwrap_or("").to_string();
      snap.imei = v.get("imei").and_then(|x| x.as_str()).unwrap_or("").to_string();
      snap.iccid = v.get("iccid").and_then(|x| x.as_str()).unwrap_or("").to_string();
    }
  }
  if snap.ip.is_empty() {
    let ip = iface_ipv4("usb0");
    if ip != "offline" {
      snap.ip = ip;
    }
  }
  snap
}

fn wpa_cmd(cmd: &str) -> Option<String> {
  let sock_path = Path::new("/run/wpa_supplicant/wlan0");
  if !sock_path.exists() {
    return None;
  }
  let local = format!(
    "/tmp/nixpilot_wpa_{}_{}",
    std::process::id(),
    std::time::SystemTime::now()
      .duration_since(std::time::UNIX_EPOCH)
      .map(|d| d.as_nanos())
      .unwrap_or(0)
  );
  let _ = fs::remove_file(&local);
  let sock = UnixDatagram::bind(&local).ok()?;
  let _ = sock.set_read_timeout(Some(Duration::from_millis(800)));
  let _ = sock.set_write_timeout(Some(Duration::from_millis(800)));
  let res = (|| -> Option<String> {
    sock.connect(sock_path).ok()?;
    sock.send(cmd.as_bytes()).ok()?;
    let mut buf = vec![0u8; 32768];
    let n = sock.recv(&mut buf).ok()?;
    Some(String::from_utf8_lossy(&buf[..n]).to_string())
  })();
  let _ = fs::remove_file(&local);
  res
}

pub fn tetherd_call(req: Value) -> Option<Value> {
  let mut stream = UnixStream::connect("/run/nixpilot-tetherd/sock").ok()?;
  let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
  let _ = stream.set_write_timeout(Some(Duration::from_secs(2)));
  let line = format!("{}\n", req);
  stream.write_all(line.as_bytes()).ok()?;
  let mut resp = String::new();
  let _ = stream.read_to_string(&mut resp);
  serde_json::from_str(resp.trim()).ok()
}

pub fn request_profile_switch(profile: &str, boot: bool) {
  let p = profile.to_string();
  std::thread::spawn(move || {
    if let Ok(mut stream) = UnixStream::connect("/run/nixpilot-profiled/sock") {
      let _ = stream.set_read_timeout(Some(Duration::from_secs(30)));
      let payload = format!("{}\n", json!({"profile": p, "boot": boot}));
      if stream.write_all(payload.as_bytes()).is_ok() {
        let mut buf = [0u8; 512];
        let _ = stream.read(&mut buf);
        return;
      }
    }
    let mut cmd = std::process::Command::new("sudo");
    cmd.arg("/run/current-system/sw/bin/nixpilot-profile").arg(&p);
    if boot {
      cmd.arg("--boot");
    }
    let _ = cmd.status();
  });
}

/// Signal `openpilot.system.updated.updated` via `/proc` scan (zero `pkill` subprocess).
pub fn signal_updater(sig: i32) {
  let Ok(rd) = fs::read_dir("/proc") else {
    return;
  };
  for ent in rd.flatten() {
    let name = ent.file_name();
    let Ok(pid) = name.to_string_lossy().parse::<i32>() else {
      continue;
    };
    if let Ok(cmd) = fs::read(ent.path().join("cmdline")) {
      let s = String::from_utf8_lossy(&cmd);
      if s.contains("openpilot.system.updated.updated") {
        unsafe {
          libc::kill(pid, sig);
        }
      }
    }
  }
}

pub struct NetworkController {
  pub wifi: Arc<Mutex<WifiSnapshot>>,
}

impl NetworkController {
  pub fn new() -> Self {
    let mut init = WifiSnapshot::default();
    if let Ok(raw) = fs::read_to_string("/data/etc/wifi_tethering.json") {
      if let Ok(v) = serde_json::from_str::<Value>(&raw) {
        if let Some(pw) = v.get("password").and_then(|x| x.as_str()) {
          init.tethering_password = pw.to_string();
        }
      }
    }
    if init.tethering_password.is_empty() {
      init.tethering_password = "12345678".to_string();
    }
    Self {
      wifi: Arc::new(Mutex::new(init)),
    }
  }

  pub fn refresh_async(&self, trigger_scan: bool) {
    let shared = self.wifi.clone();
    std::thread::spawn(move || {
      if let Ok(mut s) = shared.lock() {
        s.scanning = true;
      }

      // Query STATUS and LIST_NETWORKS *before* triggering SCAN so `wpa_state=SCANNING`
      // never masks an already-associated network!
      let status = wpa_cmd("STATUS").unwrap_or_default();
      let mut active_ssid = String::new();
      let mut wpa_state = String::new();
      let mut has_bssid = false;
      for line in status.lines() {
        if let Some(v) = line.strip_prefix("ssid=") {
          active_ssid = v.to_string();
        } else if let Some(v) = line.strip_prefix("wpa_state=") {
          wpa_state = v.to_string();
        } else if let Some(v) = line.strip_prefix("bssid=") {
          has_bssid = !v.trim().is_empty();
        }
      }

      let mut saved: std::collections::HashMap<String, i32> = std::collections::HashMap::new();
      let mut current_from_list = String::new();
      if let Some(list) = wpa_cmd("LIST_NETWORKS") {
        for line in list.lines().skip(1) {
          let cols: Vec<&str> = line.split('\t').collect();
          if cols.len() >= 2 {
            if let Ok(id) = cols[0].parse::<i32>() {
              let name = cols[1].to_string();
              if cols.get(3).map(|f| f.contains("[CURRENT]")).unwrap_or(false) {
                current_from_list = name.clone();
              }
              saved.insert(name, id);
            }
          }
        }
      }

      let ipv4 = iface_ipv4("wlan0");
      let has_ip = ipv4 != "offline";
      let associated = wpa_state == "COMPLETED"
        || (has_bssid && !active_ssid.is_empty())
        || (has_ip && !active_ssid.is_empty());
      if !associated {
        active_ssid = if has_ip && !current_from_list.is_empty() {
          current_from_list
        } else {
          String::new()
        };
      }

      let mut seen: std::collections::HashMap<String, WifiNetwork> = std::collections::HashMap::new();
      if let Some(res) = wpa_cmd("SCAN_RESULTS") {
        for line in res.lines().skip(1) {
          let cols: Vec<&str> = line.split('\t').collect();
          if cols.len() < 5 {
            continue;
          }
          let ssid = cols[4].trim().to_string();
          if ssid.is_empty() || ssid.starts_with("\\x00") {
            continue;
          }
          let dbm = cols[2].parse::<i32>().unwrap_or(-90);
          let strength = (((dbm.clamp(-100, -40) + 100) as f32 / 60.0) * 100.0).round() as u8;
          let flags = cols[3];
          let secured = flags.contains("WPA") || flags.contains("WEP") || flags.contains("SAE");
          let connected = !active_ssid.is_empty() && ssid == active_ssid;
          let net_id = saved.get(&ssid).copied();
          let entry = seen.entry(ssid.clone()).or_insert(WifiNetwork {
            ssid,
            strength,
            secured,
            connected,
            saved: net_id.is_some(),
            network_id: net_id,
          });
          if strength > entry.strength {
            entry.strength = strength;
          }
        }
      }

      // Ensure the currently-connected SSID always appears even if absent from cached scan results
      if !active_ssid.is_empty() && !seen.contains_key(&active_ssid) {
        let net_id = saved.get(&active_ssid).copied();
        seen.insert(
          active_ssid.clone(),
          WifiNetwork {
            ssid: active_ssid.clone(),
            strength: 80,
            secured: true,
            connected: true,
            saved: net_id.is_some(),
            network_id: net_id,
          },
        );
      }

      let mut nets: Vec<WifiNetwork> = seen.into_values().collect();
      nets.sort_by(|a, b| {
        b.connected
          .cmp(&a.connected)
          .then_with(|| b.saved.cmp(&a.saved))
          .then_with(|| b.strength.cmp(&a.strength))
      });

      let mut metered = "default".to_string();
      if !active_ssid.is_empty() {
        if let Ok(raw) = fs::read_to_string("/data/etc/wifi_metered.json") {
          if let Ok(v) = serde_json::from_str::<Value>(&raw) {
            if let Some(m) = v.get(&active_ssid).and_then(|x| x.as_str()) {
              metered = m.to_string();
            }
          }
        }
      }

      // Publish fast wpa_supplicant results immediately (before socket-activated tetherd call)
      if let Ok(mut s) = shared.lock() {
        s.networks = nets;
        s.active_ssid = active_ssid;
        s.ipv4_address = if has_ip { ipv4 } else { String::new() };
        s.metered = metered;
        s.scanning = false;
      }

      if trigger_scan {
        let _ = wpa_cmd("SCAN");
      }

      let tethering_active = tetherd_call(json!({"op": "status"}))
        .and_then(|v| v.get("active").and_then(|b| b.as_bool()))
        .unwrap_or(false);
      if let Ok(mut s) = shared.lock() {
        s.tethering_active = tethering_active;
      }
    });
  }

  pub fn connect_async(&self, ssid: String, password: Option<String>, saved_id: Option<i32>) {
    let shared = self.wifi.clone();
    std::thread::spawn(move || {
      let id = if let Some(existing) = saved_id {
        if let Some(ref pw) = password {
          let _ = wpa_cmd(&format!("SET_NETWORK {} psk \"{}\"", existing, pw));
        }
        existing
      } else {
        let Some(id_str) = wpa_cmd("ADD_NETWORK") else {
          return;
        };
        let Ok(nid) = id_str.trim().parse::<i32>() else {
          return;
        };
        let _ = wpa_cmd(&format!("SET_NETWORK {} ssid \"{}\"", nid, ssid));
        if let Some(ref pw) = password {
          let _ = wpa_cmd(&format!("SET_NETWORK {} psk \"{}\"", nid, pw));
          let _ = wpa_cmd(&format!("SET_NETWORK {} key_mgmt WPA-PSK SAE", nid));
          let _ = wpa_cmd(&format!("SET_NETWORK {} ieee80211w 1", nid));
        } else {
          let _ = wpa_cmd(&format!("SET_NETWORK {} key_mgmt NONE", nid));
        }
        nid
      };
      let _ = wpa_cmd(&format!("ENABLE_NETWORK {}", id));
      let _ = wpa_cmd(&format!("SELECT_NETWORK {}", id));
      let _ = wpa_cmd("SAVE_CONFIG");
      if let Ok(mut s) = shared.lock() {
        s.status_msg = format!("connecting to {}...", ssid);
      }
    });
  }

  pub fn forget_async(&self, network_id: i32) {
    std::thread::spawn(move || {
      let _ = wpa_cmd(&format!("REMOVE_NETWORK {}", network_id));
      let _ = wpa_cmd("SAVE_CONFIG");
    });
  }

  pub fn set_tethering_async(&self, enable: bool, password: String) {
    let shared = self.wifi.clone();
    std::thread::spawn(move || {
      if enable {
        let _ = tetherd_call(json!({
          "op": "start",
          "iface": "wlan0",
          "ssid": "weedle",
          "password": password,
          "ipv4_forward": true
        }));
      } else {
        let _ = tetherd_call(json!({"op": "stop", "iface": "wlan0"}));
      }
      if let Ok(mut s) = shared.lock() {
        s.tethering_active = enable;
      }
    });
  }

  pub fn set_metered_async(&self, ssid: String, mode: String) {
    let shared = self.wifi.clone();
    std::thread::spawn(move || {
      let mut map = fs::read_to_string("/data/etc/wifi_metered.json")
        .ok()
        .and_then(|raw| serde_json::from_str::<serde_json::Map<String, Value>>(&raw).ok())
        .unwrap_or_default();
      map.insert(ssid, Value::String(mode.clone()));
      let _ = tetherd_call(json!({
        "op": "save_json",
        "target": "metered",
        "data": Value::Object(map)
      }));
      if let Ok(mut s) = shared.lock() {
        s.metered = mode;
      }
    });
  }
}

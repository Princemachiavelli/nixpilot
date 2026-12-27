//! Native Rust network & system backends for mainline NixOS `mici`:
//! - `wpa_supplicant` Unix datagram control socket (`/run/wpa_supplicant/wlan0`)
//! - `nixpilot-tetherd` Unix stream JSON (`/run/nixpilot-tetherd/sock`)
//! - `nixpilot-profiled` Unix stream JSON (`/run/nixpilot-profiled/sock`)
//! - Zero-subprocess `getifaddrs` IPv4 lookup (`wlan0`, `usb0`, `tailscale0`)
//! - `/dev/shm/modem` JSON reader & `/proc` signal helper for `updated`

use serde_json::{json, Value};
use std::ffi::{CStr, CString};
use std::fs;
use std::io::{Read, Write};
use std::os::unix::net::{UnixDatagram, UnixStream};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

#[derive(Clone, Debug)]
pub struct WifiNetwork {
  pub ssid: String,
  pub strength: u8, // 0..100
  pub secured: bool,
  pub unsupported: bool,
  pub is_tethering: bool,
  pub connected: bool,
  pub saved: bool,
  pub network_id: Option<i32>,
}

#[derive(Clone, Debug, Default)]
pub struct WifiSnapshot {
  pub networks: Vec<WifiNetwork>,
  pub active_ssid: String,
  pub ipv4_address: String,
  pub tethering_ssid: String,
  pub tethering_active: bool,
  pub tethering_password: String,
  pub metered: String, // "default" | "metered" | "unmetered"
  pub scanning: bool,
  pub connecting_ssid: Option<String>,
  pub connect_error: Option<(String, String)>, // (ssid, reason)
  pub status_msg: String,
}

/// Normalize iPhone curly apostrophes / smart quotes for display (matches `wifi_manager.py`).
pub fn normalize_ssid(ssid: &str) -> String {
  ssid.replace('\u{2019}', "'").replace('\u{2018}', "'")
}

fn decode_wpa_ssid(raw: &str) -> String {
  let bytes = raw.as_bytes();
  let mut out = Vec::with_capacity(bytes.len());
  let mut i = 0;
  while i < bytes.len() {
    if bytes[i] == b'\\' && i + 1 < bytes.len() {
      match bytes[i + 1] {
        b'x' if i + 3 < bytes.len() => {
          if let Ok(hex) = std::str::from_utf8(&bytes[i + 2..i + 4]) {
            if let Ok(v) = u8::from_str_radix(hex, 16) {
              out.push(v);
              i += 4;
              continue;
            }
          }
        }
        b'\\' => {
          out.push(b'\\');
          i += 2;
          continue;
        }
        b'"' => {
          out.push(b'"');
          i += 2;
          continue;
        }
        b't' => {
          out.push(b'\t');
          i += 2;
          continue;
        }
        b'n' => {
          out.push(b'\n');
          i += 2;
          continue;
        }
        b'r' => {
          out.push(b'\r');
          i += 2;
          continue;
        }
        _ => {}
      }
    }
    out.push(bytes[i]);
    i += 1;
  }
  String::from_utf8_lossy(&out).into_owned()
}

fn encode_wpa_ssid_hex(ssid: &str) -> String {
  let mut out = String::with_capacity(ssid.len() * 2);
  for b in ssid.as_bytes() {
    out.push_str(&format!("{:02x}", b));
  }
  out
}

fn escape_wpa_quoted(s: &str) -> String {
  s.chars()
    .filter(|&c| c != '\r' && c != '\n' && c != '\0')
    .flat_map(|c| match c {
      '\\' => ['\\', '\\'].into_iter().take(2),
      '"' => ['\\', '"'].into_iter().take(2),
      other => [other, '\0'].into_iter().take(1),
    })
    .collect()
}

struct WpaSocket {
  sock: UnixDatagram,
  local_path: String,
}

impl WpaSocket {
  fn connect(prefix: &str, timeout: Duration) -> Option<Self> {
    let sock_path = Path::new("/run/wpa_supplicant/wlan0");
    if !sock_path.exists() {
      return None;
    }
    let local_path = format!(
      "/tmp/{}_{}_{}",
      prefix,
      std::process::id(),
      std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0)
    );
    let _ = fs::remove_file(&local_path);
    let sock = UnixDatagram::bind(&local_path).ok()?;
    if let Ok(cpath) = CString::new(local_path.as_str()) {
      unsafe {
        libc::chmod(cpath.as_ptr(), 0o660);
      }
    }
    let _ = sock.set_read_timeout(Some(timeout));
    let _ = sock.set_write_timeout(Some(Duration::from_millis(800)));
    if sock.connect(sock_path).is_err() {
      let _ = fs::remove_file(&local_path);
      return None;
    }
    Some(Self { sock, local_path })
  }

  fn request(&self, cmd: &str) -> Option<String> {
    self.sock.send(cmd.as_bytes()).ok()?;
    let mut buf = vec![0u8; 32768];
    for _ in 0..8 {
      let n = self.sock.recv(&mut buf).ok()?;
      let s = String::from_utf8_lossy(&buf[..n]).to_string();
      if s.starts_with('<') && s[..s.len().min(5)].contains('>') {
        continue;
      }
      return Some(s);
    }
    None
  }

  fn recv_event(&self) -> Option<String> {
    let mut buf = [0u8; 4096];
    let n = self.sock.recv(&mut buf).ok()?;
    Some(String::from_utf8_lossy(&buf[..n]).trim().to_string())
  }
}

impl Drop for WpaSocket {
  fn drop(&mut self) {
    let _ = fs::remove_file(&self.local_path);
  }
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
        .get("ip_address")
        .or_else(|| v.get("public_ip"))
        .or_else(|| v.get("ip"))
        .and_then(|x| x.as_str())
        .unwrap_or("")
        .to_string();
      snap.signal_dbm = v
        .get("signal_strength")
        .and_then(|x| x.as_i64())
        .map(|csq| if csq >= 0 && csq <= 31 { -113 + csq as i32 * 2 } else { csq as i32 })
        .unwrap_or(0);
      snap.technology = v.get("network_type").and_then(|x| x.as_str()).unwrap_or("").to_string();
      snap.imei = v.get("imei").and_then(|x| x.as_str()).unwrap_or("").to_string();
      snap.iccid = v.get("iccid").and_then(|x| x.as_str()).unwrap_or("").to_string();
    }
  }
  if snap.ip.is_empty() {
    for cand in ["usb1", "usb0", "ppp0"] {
      let ip = iface_ipv4(cand);
      if ip != "offline" && !ip.starts_with("192.168.60.") && !ip.starts_with("10.42.1.") {
        snap.ip = ip;
        break;
      }
    }
  }
  snap
}

fn wpa_cmd(cmd: &str) -> Option<String> {
  WpaSocket::connect("nixpilot_wpa", Duration::from_millis(800))?.request(cmd)
}

fn list_wpa_networks() -> Vec<(i32, String, String)> {
  let mut out = Vec::new();
  if let Some(list) = wpa_cmd("LIST_NETWORKS") {
    for line in list.lines().skip(1) {
      let cols: Vec<&str> = line.split('\t').collect();
      if cols.len() >= 2 {
        if let Ok(id) = cols[0].trim().parse::<i32>() {
          let ssid = decode_wpa_ssid(cols[1]);
          let flags = cols.get(3).copied().unwrap_or("").trim().to_string();
          out.push((id, ssid, flags));
        }
      }
    }
  }
  out
}

fn reenable_networks(ids: &[i32]) {
  for &id in ids {
    let _ = wpa_cmd(&format!("ENABLE_NETWORK {}", id));
  }
}

fn refresh_wifi_sync(shared: &Arc<Mutex<WifiSnapshot>>, trigger_scan: bool, check_tethering: bool) {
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
      active_ssid = decode_wpa_ssid(v);
    } else if let Some(v) = line.strip_prefix("wpa_state=") {
      wpa_state = v.to_string();
    } else if let Some(v) = line.strip_prefix("bssid=") {
      has_bssid = !v.trim().is_empty();
    }
  }

  let mut saved: std::collections::HashMap<String, i32> = std::collections::HashMap::new();
  let mut current_from_list = String::new();
  for (id, name, flags) in list_wpa_networks() {
    if flags.contains("[CURRENT]") {
      current_from_list = name.clone();
    }
    saved.insert(name, id);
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
      let raw_ssid = cols[4].trim();
      if raw_ssid.is_empty() || raw_ssid.starts_with("\\x00") {
        continue;
      }
      let ssid = decode_wpa_ssid(raw_ssid);
      if ssid.is_empty() || ssid.starts_with('\0') {
        continue;
      }
      let dbm = cols[2].parse::<i32>().unwrap_or(-90);
      let strength = (((dbm.clamp(-100, -40) + 100) as f32 / 60.0) * 100.0).round() as u8;
      let flags_upper = cols[3].to_uppercase();
      let unsupported = flags_upper.contains("EAP") || flags_upper.contains("802.1X");
      let secured = unsupported
        || flags_upper.contains("WPA")
        || flags_upper.contains("WEP")
        || flags_upper.contains("SAE");
      let connected = !active_ssid.is_empty() && ssid == active_ssid;
      let net_id = saved.get(&ssid).copied();
      let entry = seen.entry(ssid.clone()).or_insert(WifiNetwork {
        ssid,
        strength,
        secured,
        unsupported,
        is_tethering: false,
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
        unsupported: false,
        is_tethering: false,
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

  // Read integer MeteredType (1=YES/"metered", 2=NO/"unmetered", 0/missing="default")
  // matching `wifi_manager.py`, with fallback for legacy string values.
  let mut metered = "default".to_string();
  if !active_ssid.is_empty() {
    if let Ok(raw) = fs::read_to_string("/data/etc/wifi_metered.json") {
      if let Ok(v) = serde_json::from_str::<Value>(&raw) {
        if let Some(m) = v.get(&active_ssid) {
          metered = match m.as_i64() {
            Some(1) => "metered".to_string(),
            Some(2) => "unmetered".to_string(),
            _ => match m.as_str() {
              Some("metered") => "metered".to_string(),
              Some("unmetered") => "unmetered".to_string(),
              _ => "default".to_string(),
            },
          };
        }
      }
    }
  }

  // Publish fast wpa_supplicant results immediately (before socket-activated tetherd call)
  if let Ok(mut s) = shared.lock() {
    if s.tethering_active {
      let t_ssid = s.tethering_ssid.clone();
      nets.insert(
        0,
        WifiNetwork {
          ssid: t_ssid,
          strength: 100,
          secured: true,
          unsupported: false,
          is_tethering: true,
          connected: true,
          saved: false,
          network_id: None,
        },
      );
    }
    s.networks = nets;
    if !active_ssid.is_empty() {
      if s.connecting_ssid.as_deref() == Some(active_ssid.as_str()) {
        s.connecting_ssid = None;
      }
      if s.connect_error.as_ref().map(|(es, _)| es == &active_ssid).unwrap_or(false) {
        s.connect_error = None;
      }
    }
    s.active_ssid = active_ssid;
    s.ipv4_address = if has_ip { ipv4 } else { String::new() };
    s.metered = metered;
    s.scanning = false;
  }

  if trigger_scan {
    let _ = wpa_cmd("SCAN");
  }

  if check_tethering {
    let tethering_active = tetherd_call(json!({"op": "status"}))
      .and_then(|v| v.get("active").and_then(|b| b.as_bool()))
      .unwrap_or(false);
    if let Ok(mut s) = shared.lock() {
      s.tethering_active = tethering_active;
      if tethering_active {
        let t_ssid = s.tethering_ssid.clone();
        if !s.networks.iter().any(|n| n.is_tethering) {
          s.networks.insert(
            0,
            WifiNetwork {
              ssid: t_ssid,
              strength: 100,
              secured: true,
              unsupported: false,
              is_tethering: true,
              connected: true,
              saved: false,
              network_id: None,
            },
          );
        }
        if s.ipv4_address.is_empty() {
          s.ipv4_address = "192.168.43.1".to_string();
        }
      } else {
        s.networks.retain(|n| !n.is_tethering);
      }
    }
  }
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
      let is_updater = cmd
        .split(|&b| b == 0)
        .any(|arg| arg == b"openpilot.system.updated.updated");
      if is_updater {
        unsafe {
          libc::kill(pid, sig);
        }
      }
    }
  }
}

pub struct NetworkController {
  pub wifi: Arc<Mutex<WifiSnapshot>>,
  connect_gen: Arc<AtomicU64>,
}

impl NetworkController {
  pub fn new() -> Self {
    let mut init = WifiSnapshot::default();
    if let Ok(raw) = fs::read_to_string("/data/etc/wifi_tethering.json") {
      if let Ok(v) = serde_json::from_str::<Value>(&raw) {
        if let Some(pw) = v.get("password").and_then(|x| x.as_str()) {
          if pw.len() >= 8 {
            init.tethering_password = pw.to_string();
          }
        }
      }
    }
    if init.tethering_password.is_empty() {
      init.tethering_password = "swagswagcomma".to_string();
    }
    let dongle = crate::params::Params::new()
      .get_str("DongleId")
      .unwrap_or_default();
    init.tethering_ssid = if dongle.len() >= 4 && dongle != "UnregisteredDevice" {
      format!("weedle-{}", &dongle[..4])
    } else {
      "weedle".to_string()
    };
    Self {
      wifi: Arc::new(Mutex::new(init)),
      connect_gen: Arc::new(AtomicU64::new(0)),
    }
  }

  pub fn refresh_async(&self, trigger_scan: bool) {
    let shared = self.wifi.clone();
    std::thread::spawn(move || {
      refresh_wifi_sync(&shared, trigger_scan, true);
    });
  }

  pub fn connect_async(&self, ssid: String, password: Option<String>, saved_id: Option<i32>) {
    self.connect_with_options_async(ssid, password, saved_id, false);
  }

  pub fn connect_with_options_async(&self, ssid: String, password: Option<String>, saved_id: Option<i32>, hidden: bool) {
    let shared = self.wifi.clone();
    let gen_counter = self.connect_gen.clone();
    let my_gen = gen_counter.fetch_add(1, Ordering::SeqCst) + 1;

    if let Ok(mut s) = shared.lock() {
      s.connecting_ssid = Some(ssid.clone());
      s.connect_error = None;
      s.status_msg = format!("connecting to {}...", ssid);
    }

    std::thread::spawn(move || {
      let set_err = |msg: &str| {
        if gen_counter.load(Ordering::SeqCst) == my_gen {
          if let Ok(mut s) = shared.lock() {
            s.connecting_ssid = None;
            s.connect_error = Some((ssid.clone(), msg.to_string()));
            s.status_msg = msg.to_string();
          }
        }
      };

      // If tethering is active, stop hostapd and wait for wpa_supplicant to come back
      let was_tethering = shared.lock().map(|s| s.tethering_active).unwrap_or(false);
      if was_tethering || !Path::new("/run/wpa_supplicant/wlan0").exists() {
        if was_tethering {
          let _ = tetherd_call(json!({"op": "stop", "iface": "wlan0"}));
          if let Ok(mut s) = shared.lock() {
            s.tethering_active = false;
          }
        }
        let wait_start = Instant::now();
        while !Path::new("/run/wpa_supplicant/wlan0").exists()
          && wait_start.elapsed() < Duration::from_secs(6)
        {
          std::thread::sleep(Duration::from_millis(200));
        }
      }

      // Snapshot currently-enabled networks BEFORE SELECT_NETWORK disables all others
      let prior_nets = list_wpa_networks();
      let mut enabled_before: Vec<i32> = prior_nets
        .iter()
        .filter(|(_, _, flags)| !flags.contains("[DISABLED]"))
        .map(|(id, _, _)| *id)
        .collect();

      let mut volatile_id: Option<i32> = None;
      let id = if password.is_none() && saved_id.is_some() {
        let existing = saved_id.unwrap();
        if !enabled_before.contains(&existing) {
          enabled_before.push(existing);
        }
        existing
      } else {
        // Replace any existing saved profile for the same SSID (prevents duplicates)
        for (old_id, old_ssid, _) in &prior_nets {
          if old_ssid == &ssid {
            let _ = wpa_cmd(&format!("REMOVE_NETWORK {}", old_id));
            enabled_before.retain(|x| x != old_id);
          }
        }
        let Some(id_str) = wpa_cmd("ADD_NETWORK") else {
          set_err("wi-fi unavailable");
          return;
        };
        let Ok(nid) = id_str.trim().parse::<i32>() else {
          set_err("wi-fi error");
          return;
        };
        let ok_ssid = wpa_cmd(&format!("SET_NETWORK {} ssid {}", nid, encode_wpa_ssid_hex(&ssid)))
          .map(|r| r.trim() == "OK")
          .unwrap_or(false);
        if !ok_ssid {
          let _ = wpa_cmd(&format!("REMOVE_NETWORK {}", nid));
          set_err("invalid ssid");
          return;
        }
        if let Some(ref pw) = password {
          if pw.contains(['\r', '\n', '\0']) {
            let _ = wpa_cmd(&format!("REMOVE_NETWORK {}", nid));
            set_err("invalid password");
            return;
          }
          let escaped = escape_wpa_quoted(pw);
          let ok_psk = wpa_cmd(&format!("SET_NETWORK {} psk \"{}\"", nid, escaped))
            .map(|r| r.trim() == "OK")
            .unwrap_or(false);
          if !ok_psk {
            let _ = wpa_cmd(&format!("REMOVE_NETWORK {}", nid));
            set_err("invalid password");
            return;
          }
          if wpa_cmd(&format!("SET_NETWORK {} key_mgmt WPA-PSK SAE", nid))
            .map(|r| r.trim() == "OK")
            .unwrap_or(false)
          {
            let _ = wpa_cmd(&format!("SET_NETWORK {} ieee80211w 1", nid));
          }
        } else {
          let _ = wpa_cmd(&format!("SET_NETWORK {} key_mgmt NONE", nid));
        }
        if hidden {
          let _ = wpa_cmd(&format!("SET_NETWORK {} scan_ssid 1", nid));
        }
        volatile_id = Some(nid);
        nid
      };

      // Attach an event monitor BEFORE SELECT_NETWORK so we catch CONNECTED / WRONG_KEY / CONN_FAILED
      let mon = WpaSocket::connect("nixpilot_wpa_mon", Duration::from_millis(500));
      let attached = mon
        .as_ref()
        .and_then(|m| m.request("ATTACH"))
        .map(|r| r.trim() == "OK")
        .unwrap_or(false);

      let sel_ok = wpa_cmd(&format!("SELECT_NETWORK {}", id))
        .map(|r| r.trim() == "OK")
        .unwrap_or(false);
      if !sel_ok {
        if let Some(vid) = volatile_id {
          let _ = wpa_cmd(&format!("REMOVE_NETWORK {}", vid));
        }
        reenable_networks(&enabled_before);
        set_err("select failed");
        refresh_wifi_sync(&shared, false, false);
        return;
      }

      let deadline = Instant::now() + Duration::from_secs(15);
      let mut connected = false;
      let mut failure: Option<&'static str> = None;

      if attached {
        if let Some(ref m) = mon {
          while Instant::now() < deadline {
            if gen_counter.load(Ordering::SeqCst) != my_gen {
              return;
            }
            if let Some(raw_ev) = m.recv_event() {
              let ev = if raw_ev.starts_with('<') {
                raw_ev.split_once('>').map(|(_, rest)| rest.trim()).unwrap_or(raw_ev.as_str())
              } else {
                raw_ev.as_str()
              };
              if ev.starts_with("CTRL-EVENT-CONNECTED") {
                connected = true;
                break;
              }
              if (ev.contains("CTRL-EVENT-SSID-TEMP-DISABLED")
                && (ev.contains("reason=WRONG_KEY") || ev.contains("reason=AUTH_FAILED")))
                || ev.contains("4-Way Handshake failed")
                || ev.contains("CTRL-EVENT-AUTH-REJECT")
              {
                failure = Some("wrong password");
                break;
              }
              if ev.contains("CTRL-EVENT-SSID-TEMP-DISABLED") && ev.contains("reason=CONN_FAILED") {
                failure = Some("connection failed");
                break;
              }
            }
          }
        }
      } else {
        while Instant::now() < deadline {
          if gen_counter.load(Ordering::SeqCst) != my_gen {
            return;
          }
          std::thread::sleep(Duration::from_millis(500));
          if let Some(st) = wpa_cmd("STATUS") {
            let mut st_ssid = String::new();
            let mut completed = false;
            for line in st.lines() {
              if line == "wpa_state=COMPLETED" {
                completed = true;
              } else if let Some(v) = line.strip_prefix("ssid=") {
                st_ssid = decode_wpa_ssid(v);
              }
            }
            if completed && st_ssid == ssid {
              connected = true;
              break;
            }
          }
        }
      }

      if gen_counter.load(Ordering::SeqCst) != my_gen {
        return;
      }

      // Final status check in case CONNECTED arrived right as monitor attached
      if !connected && failure.is_none() {
        if let Some(st) = wpa_cmd("STATUS") {
          let mut st_ssid = String::new();
          let mut completed = false;
          for line in st.lines() {
            if line == "wpa_state=COMPLETED" {
              completed = true;
            } else if let Some(v) = line.strip_prefix("ssid=") {
              st_ssid = decode_wpa_ssid(v);
            }
          }
          if completed && st_ssid == ssid {
            connected = true;
          }
        }
      }

      if connected {
        if !enabled_before.contains(&id) {
          enabled_before.push(id);
        }
        reenable_networks(&enabled_before);
        let _ = wpa_cmd("SAVE_CONFIG");
        let _ = tetherd_call(json!({"op": "renew", "iface": "wlan0"}));
        if let Ok(mut s) = shared.lock() {
          s.connecting_ssid = None;
          s.connect_error = None;
          s.status_msg = format!("connected to {}", ssid);
        }
        refresh_wifi_sync(&shared, false, false);
        // Follow-up refresh once DHCP lease arrives
        std::thread::sleep(Duration::from_secs(2));
        if gen_counter.load(Ordering::SeqCst) == my_gen {
          refresh_wifi_sync(&shared, false, false);
        }
      } else {
        if failure == Some("wrong password") {
          if let Some(vid) = volatile_id {
            let _ = wpa_cmd(&format!("REMOVE_NETWORK {}", vid));
          }
        } else if let Some(vid) = volatile_id {
          // Persist newly added profile even on transient CONN_FAILED so user can retry
          if !enabled_before.contains(&vid) {
            enabled_before.push(vid);
          }
          reenable_networks(&enabled_before);
          let _ = wpa_cmd("SAVE_CONFIG");
        }
        reenable_networks(&enabled_before);
        set_err(failure.unwrap_or("connection timed out"));
        refresh_wifi_sync(&shared, false, false);
      }
    });
  }

  pub fn forget_async(&self, network_id: i32) {
    let shared = self.wifi.clone();
    std::thread::spawn(move || {
      let enabled_before: Vec<i32> = list_wpa_networks()
        .into_iter()
        .filter(|(id, _, flags)| *id != network_id && !flags.contains("[DISABLED]"))
        .map(|(id, _, _)| id)
        .collect();
      let _ = wpa_cmd(&format!("REMOVE_NETWORK {}", network_id));
      reenable_networks(&enabled_before);
      let _ = wpa_cmd("SAVE_CONFIG");
      refresh_wifi_sync(&shared, false, false);
    });
  }

  pub fn set_tethering_async(&self, enable: bool, password: String, ipv4_forward: bool) {
    let shared = self.wifi.clone();
    let t_ssid = shared
      .lock()
      .map(|s| s.tethering_ssid.clone())
      .unwrap_or_else(|_| "weedle".to_string());
    std::thread::spawn(move || {
      if enable {
        let _ = tetherd_call(json!({
          "op": "start",
          "iface": "wlan0",
          "ssid": t_ssid,
          "password": password,
          "ipv4_forward": ipv4_forward
        }));
      } else {
        let _ = tetherd_call(json!({"op": "stop", "iface": "wlan0"}));
      }
      if let Ok(mut s) = shared.lock() {
        s.tethering_active = enable;
      }
      refresh_wifi_sync(&shared, false, true);
    });
  }

  pub fn save_tethering_password_async(&self, password: String, ipv4_forward: bool) {
    let shared = self.wifi.clone();
    let (active, t_ssid) = shared
      .lock()
      .map(|mut s| {
        s.tethering_password = password.clone();
        (s.tethering_active, s.tethering_ssid.clone())
      })
      .unwrap_or((false, "weedle".to_string()));
    std::thread::spawn(move || {
      let _ = tetherd_call(json!({
        "op": "save_json",
        "target": "tethering",
        "data": { "password": password }
      }));
      if active {
        let _ = tetherd_call(json!({"op": "stop", "iface": "wlan0"}));
        let _ = tetherd_call(json!({
          "op": "start",
          "iface": "wlan0",
          "ssid": t_ssid,
          "password": password,
          "ipv4_forward": ipv4_forward
        }));
        refresh_wifi_sync(&shared, false, true);
      }
    });
  }

  /// Persist metered setting using integer `MeteredType` (1=metered, 2=unmetered, remove=default)
  /// and sync `wpa_supplicant` `id_str` + `SAVE_CONFIG` (matches `wifi_manager.py`).
  pub fn set_metered_async(&self, ssid: String, mode: String) {
    let shared = self.wifi.clone();
    std::thread::spawn(move || {
      let mut map = fs::read_to_string("/data/etc/wifi_metered.json")
        .ok()
        .and_then(|raw| serde_json::from_str::<serde_json::Map<String, Value>>(&raw).ok())
        .unwrap_or_default();
      let int_val: i64 = match mode.as_str() {
        "metered" => 1,
        "unmetered" => 2,
        _ => 0,
      };
      if int_val == 0 {
        map.remove(&ssid);
      } else {
        map.insert(ssid.clone(), Value::Number(int_val.into()));
      }
      let _ = tetherd_call(json!({
        "op": "save_json",
        "target": "metered",
        "data": Value::Object(map)
      }));
      for (nid, name, _) in list_wpa_networks() {
        if name == ssid {
          let _ = wpa_cmd(&format!("SET_NETWORK {} id_str \"{}\"", nid, int_val));
          let _ = wpa_cmd("SAVE_CONFIG");
          break;
        }
      }
      if let Ok(mut s) = shared.lock() {
        s.metered = mode;
      }
    });
  }
}

fn is_valid_github_username(username: &str) -> bool {
  !username.is_empty()
    && username.len() <= 39
    && !username.starts_with('-')
    && !username.ends_with('-')
    && username.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
}

/// Fetch SSH public keys from GitHub (`https://github.com/{user}.keys`) asynchronously
/// and persist `GithubUsername` + `GithubSshKeys` on success (matches `ssh_key.py`).
pub fn fetch_github_ssh_keys_async(
  username: String,
  status_out: Arc<Mutex<Option<Result<String, String>>>>,
) {
  std::thread::spawn(move || {
    if !is_valid_github_username(&username) {
      if let Ok(mut g) = status_out.lock() {
        *g = Some(Err(format!("Invalid GitHub username '{}'.", username)));
      }
      return;
    }
    let url = format!("https://github.com/{}.keys", username);
    let out = std::process::Command::new("curl")
      .args(["-fsSL", "--max-time", "15", &url])
      .output();
    let res = match out {
      Ok(o) if o.status.success() => {
        let body = String::from_utf8_lossy(&o.stdout).trim().to_string();
        if body.is_empty() || !body.contains("ssh-") {
          Err(format!("No SSH keys found for '{}'.", username))
        } else {
          let params = crate::params::Params::new();
          params.put_str("GithubUsername", &username);
          params.put_str("GithubSshKeys", &body);
          Ok(username)
        }
      }
      Ok(o) => {
        let err = String::from_utf8_lossy(&o.stderr).trim().to_string();
        Err(if err.is_empty() {
          format!("GitHub user '{}' not found.", username)
        } else {
          err
        })
      }
      Err(e) => Err(format!("Failed to fetch SSH keys: {}", e)),
    };
    if let Ok(mut g) = status_out.lock() {
      *g = Some(res);
    }
  });
}

/// Generate a signed `connect.comma.ai/?pair=<JWT>` URL using openpilot's exact `Api(dongle_id).get_token(pair=True)`
/// off the UI thread (0ms boot cost, zero extra Rust crypto crates).
pub fn fetch_pair_qr_url_async(dongle_id: String, out: Arc<Mutex<Option<String>>>) {
  std::thread::spawn(move || {
    let py = "import sys; from openpilot.common.api import Api; print(Api(sys.argv[1]).get_token(pair=True))";
    let token = std::process::Command::new("/run/current-system/sw/bin/nixpilot-python")
      .args(["-c", py, &dongle_id])
      .output()
      .ok()
      .filter(|o| o.status.success())
      .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
      .filter(|s| !s.is_empty());
    let url = match token {
      Some(jwt) => format!("https://connect.comma.ai/?pair={}", jwt),
      None => format!("https://connect.comma.ai/?pair={}", dongle_id),
    };
    if let Ok(mut g) = out.lock() {
      *g = Some(url);
    }
  });
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct WifiQrCreds {
  pub ssid: String,
  pub password: Option<String>,
  pub hidden: bool,
}

/// Unescape ZXing / iOS / Android Wi-Fi QR field values (`\\`, `\;`, `\:`, `\,`, `\"`).
fn unescape_wifi_qr_field(raw: &str) -> String {
  let mut out = String::with_capacity(raw.len());
  let mut chars = raw.chars();
  while let Some(c) = chars.next() {
    if c == '\\' {
      if let Some(next) = chars.next() {
        out.push(next);
      } else {
        out.push('\\');
      }
    } else {
      out.push(c);
    }
  }
  out
}

/// Parse a standard `WIFI:T:WPA;S:<ssid>;P:<pass>;H:<hidden>;;` QR code payload.
pub fn parse_wifi_qr(payload: &str) -> Result<WifiQrCreds, &'static str> {
  let trimmed = payload.trim();
  let body = if trimmed.len() >= 5 && trimmed[..5].eq_ignore_ascii_case("WIFI:") {
    &trimmed[5..]
  } else {
    return Err("not a wi-fi qr");
  };

  let mut ssid: Option<String> = None;
  let mut password: Option<String> = None;
  let mut auth: Option<String> = None;
  let mut hidden = false;

  // Split on unescaped `;`
  let bytes = body.as_bytes();
  let mut start = 0usize;
  let mut i = 0usize;
  while i <= bytes.len() {
    let at_end = i == bytes.len();
    let is_sep = !at_end && bytes[i] == b';';
    if !at_end && bytes[i] == b'\\' {
      i += 2;
      continue;
    }
    if at_end || is_sep {
      let token = &body[start..i];
      if let Some(colon) = token.find(':') {
        let key = token[..colon].trim();
        let val = unescape_wifi_qr_field(&token[colon + 1..]);
        if key.eq_ignore_ascii_case("S") {
          ssid = Some(val);
        } else if key.eq_ignore_ascii_case("P") {
          password = Some(val);
        } else if key.eq_ignore_ascii_case("T") {
          auth = Some(val);
        } else if key.eq_ignore_ascii_case("H") {
          hidden = val.eq_ignore_ascii_case("true") || val == "1";
        }
      }
      start = i + 1;
    }
    i += 1;
  }

  let ssid = ssid.filter(|s| !s.is_empty()).ok_or("missing ssid")?;
  if ssid.len() > 32 || ssid.contains(['\r', '\n', '\0']) {
    return Err("invalid ssid");
  }

  let auth_upper = auth.as_deref().unwrap_or("").trim().to_ascii_uppercase();
  let pw = password.filter(|p| !p.is_empty());

  let final_pw = match auth_upper.as_str() {
    "NOPASS" => None,
    "" => pw,
    "WPA" | "WPA2" | "WPA3" | "SAE" | "WPA/WPA2" | "WPA2/WPA3" => {
      let p = pw.ok_or("missing password")?;
      if p.len() < 8 || p.len() > 63 || p.contains(['\r', '\n', '\0']) {
        return Err("invalid password");
      }
      Some(p)
    }
    _ => return Err("unsupported wi-fi security"),
  };

  Ok(WifiQrCreds {
    ssid,
    password: final_pw,
    hidden,
  })
}

/// Decode the first QR code payload from an 8-bit grayscale luma image using pure-Rust `rqrr`.
/// Checks normal orientation first, then horizontally flipped (for mirrored camera/screen setups).
pub fn decode_qr_from_luma(width: usize, height: usize, luma: &[u8]) -> Option<String> {
  if width < 21 || height < 21 || luma.len() < width * height {
    return None;
  }
  for flipped in [false, true] {
    let mut img = rqrr::PreparedImage::prepare_from_greyscale(width, height, |x, y| {
      let sx = if flipped { width - 1 - x } else { x };
      luma[y * width + sx]
    });
    for grid in img.detect_grids() {
      if let Ok((_, content)) = grid.decode() {
        if !content.is_empty() {
          return Some(content);
        }
      }
    }
  }
  None
}

#[cfg(test)]
mod tests {
  use super::*;

  #[test]
  fn parse_wifi_qr_variants_and_escapes() {
    assert_eq!(
      parse_wifi_qr("WIFI:T:WPA;S:MyHome;P:secret123;;"),
      Ok(WifiQrCreds {
        ssid: "MyHome".into(),
        password: Some("secret123".into()),
        hidden: false,
      })
    );
    assert_eq!(
      parse_wifi_qr(r#"wifi:S:Cafe\;Net\:1;T:WPA2;P:p\;a\:s\\s\"\,1;H:true;;"#),
      Ok(WifiQrCreds {
        ssid: "Cafe;Net:1".into(),
        password: Some(r#"p;a:s\s",1"#.into()),
        hidden: true,
      })
    );
    assert_eq!(
      parse_wifi_qr("WIFI:T:nopass;S:GuestWifi;;"),
      Ok(WifiQrCreds {
        ssid: "GuestWifi".into(),
        password: None,
        hidden: false,
      })
    );
    assert_eq!(parse_wifi_qr("https://example.com"), Err("not a wi-fi qr"));
    assert_eq!(parse_wifi_qr("WIFI:T:WEP;S:OldNet;P:12345;;"), Err("unsupported wi-fi security"));
    assert_eq!(parse_wifi_qr("WIFI:T:WPA;S:NoPass;;"), Err("missing password"));
  }

  #[test]
  fn decode_wifi_qr_roundtrip_luma_and_mirrored() {
    let payload = "WIFI:T:WPA;S:CommaWifi;P:supersecret99;H:true;;";
    let code = qrcode::QrCode::new(payload.as_bytes()).expect("encode qr");
    let mods = code.width();
    let scale = 6usize;
    let quiet = 4usize;
    let dim = (mods + 2 * quiet) * scale;
    let mut luma = vec![240u8; dim * dim];
    for my in 0..mods {
      for mx in 0..mods {
        if code[(mx, my)] == qrcode::Color::Dark {
          for dy in 0..scale {
            for dx in 0..scale {
              let x = (mx + quiet) * scale + dx;
              let y = (my + quiet) * scale + dy;
              luma[y * dim + x] = 15;
            }
          }
        }
      }
    }
    let decoded = decode_qr_from_luma(dim, dim, &luma).expect("decode normal qr");
    assert_eq!(decoded, payload);
    assert_eq!(
      parse_wifi_qr(&decoded),
      Ok(WifiQrCreds {
        ssid: "CommaWifi".into(),
        password: Some("supersecret99".into()),
        hidden: true,
      })
    );

    // Also verify horizontally mirrored QR decodes cleanly
    let mut mirrored = vec![240u8; dim * dim];
    for y in 0..dim {
      for x in 0..dim {
        mirrored[y * dim + (dim - 1 - x)] = luma[y * dim + x];
      }
    }
    assert_eq!(decode_qr_from_luma(dim, dim, &mirrored).as_deref(), Some(payload));
  }
}

//! Non-blocking Linux evdev multitouch driver for comma four (`mici` FocalTech FT6336U).

use crate::display::{LOGICAL_H, LOGICAL_W};
use std::ffi::CString;
use std::os::unix::io::RawFd;

const EV_SYN: u16 = 0x00;
const EV_KEY: u16 = 0x01;
const EV_ABS: u16 = 0x03;

const SYN_REPORT: u16 = 0x00;
const BTN_LEFT: u16 = 0x110;
const BTN_TOUCH: u16 = 0x14a;

const ABS_X: u16 = 0x00;
const ABS_Y: u16 = 0x01;
const ABS_MT_SLOT: u16 = 0x2f;
const ABS_MT_POSITION_X: u16 = 0x35;
const ABS_MT_POSITION_Y: u16 = 0x36;
const ABS_MT_TRACKING_ID: u16 = 0x39;

const MAX_SLOTS: usize = 2;

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct InputAbsInfo {
  value: i32,
  minimum: i32,
  maximum: i32,
  fuzz: i32,
  flat: i32,
  resolution: i32,
}

const fn eviocgabs(axis: u16) -> libc::c_ulong {
  ((2u32 << 30) | ((std::mem::size_of::<InputAbsInfo>() as u32) << 16) | ((b'E' as u32) << 8) | (0x40 + axis as u32)) as libc::c_ulong
}

#[repr(C)]
#[derive(Clone, Copy)]
struct InputEvent {
  tv_sec: libc::time_t,
  tv_usec: libc::suseconds_t,
  ev_type: u16,
  code: u16,
  value: i32,
}

#[derive(Clone, Copy, Debug, Default)]
pub struct TouchEvent {
  pub x: f32,
  pub y: f32,
  pub slot: usize,
  pub pressed: bool,
  pub released: bool,
  pub down: bool,
  /// Monotonic app clock (seconds since UI start, matches `UiState::now`).
  pub t: f64,
  /// Microsecond-accurate kernel evdev event timestamp for velocity regression.
  pub hw_t: f64,
}

#[derive(Clone, Copy, Default)]
struct SlotState {
  tracking_id: i32,
  raw_x: i32,
  raw_y: i32,
  was_down: bool,
  dirty: bool,
}

pub struct TouchInput {
  fd: RawFd,
  canonical_zero: bool,
  is_landscape_tablet: bool,
  abs_min_x: i32,
  abs_max_x: i32,
  abs_min_y: i32,
  abs_max_y: i32,
  cur_slot: usize,
  slots: [SlotState; MAX_SLOTS],
  single_down: bool,
  last_probe_t: f64,
}

impl TouchInput {
  fn try_open_touch_fd() -> (RawFd, bool, i32, i32, i32, i32) {
    // 1. Canonical comma four (`mici`) FocalTech I2C touchscreen symlink
    if let Ok(cp) = CString::new("/dev/input/by-path/platform-894000.i2c-event") {
      let cand = unsafe { libc::open(cp.as_ptr(), libc::O_RDONLY | libc::O_NONBLOCK | libc::O_CLOEXEC) };
      if cand >= 0 {
        return (cand, false, 0, LOGICAL_H as i32 - 1, 0, LOGICAL_W as i32 - 1);
      }
    }
    // 2. Fallback: scan /sys/class/input/eventN/device/name for touch or QEMU virtio-tablet (never pwrkey!)
    for idx in 0..8 {
      let name_path = format!("/sys/class/input/event{}/device/name", idx);
      let Ok(name) = std::fs::read_to_string(&name_path) else {
        continue;
      };
      let lower = name.to_ascii_lowercase();
      let is_tablet = lower.contains("virtio") || lower.contains("tablet") || lower.contains("qemu");
      let is_touch = lower.contains("ft6")
        || lower.contains("focal")
        || lower.contains("touch")
        || lower.contains("edt-ft5")
        || lower.contains("goodix")
        || lower.contains("synaptics");
      if is_touch || is_tablet {
        let dev = format!("/dev/input/event{}", idx);
        if let Ok(cp) = CString::new(dev) {
          let cand = unsafe { libc::open(cp.as_ptr(), libc::O_RDONLY | libc::O_NONBLOCK | libc::O_CLOEXEC) };
          if cand >= 0 {
            let mut ax = InputAbsInfo::default();
            let mut ay = InputAbsInfo::default();
            let (min_x, max_x) = if unsafe { libc::ioctl(cand, eviocgabs(ABS_X) as _, &mut ax) } == 0
              && ax.maximum > ax.minimum
            {
              (ax.minimum, ax.maximum)
            } else {
              (0, 32767)
            };
            let (min_y, max_y) = if unsafe { libc::ioctl(cand, eviocgabs(ABS_Y) as _, &mut ay) } == 0
              && ay.maximum > ay.minimum
            {
              (ay.minimum, ay.maximum)
            } else {
              (0, 32767)
            };
            return (cand, is_tablet, min_x, max_x, min_y, max_y);
          }
        }
      }
    }
    (-1, false, 0, 1, 0, 1)
  }

  pub fn open(canonical_zero: bool) -> Self {
    let (fd, is_landscape_tablet, abs_min_x, abs_max_x, abs_min_y, abs_max_y) = Self::try_open_touch_fd();
    let mut slots = [SlotState::default(); MAX_SLOTS];
    for s in &mut slots {
      s.tracking_id = -1;
    }
    Self {
      fd,
      canonical_zero,
      is_landscape_tablet,
      abs_min_x,
      abs_max_x,
      abs_min_y,
      abs_max_y,
      cur_slot: 0,
      slots,
      single_down: false,
      last_probe_t: -10.0,
    }
  }

  #[inline]
  fn transform(&self, raw_x: i32, raw_y: i32) -> (f32, f32) {
    if self.is_landscape_tablet {
      let rx = ((raw_x - self.abs_min_x) as f32 / (self.abs_max_x - self.abs_min_x).max(1) as f32)
        .clamp(0.0, 1.0);
      let ry = ((raw_y - self.abs_min_y) as f32 / (self.abs_max_y - self.abs_min_y).max(1) as f32)
        .clamp(0.0, 1.0);
      return (rx * (LOGICAL_W as f32 - 1.0), ry * (LOGICAL_H as f32 - 1.0));
    }
    if self.canonical_zero {
      // Exact match to rcore_comma.c (`canonical_zero = 1` on mici / comma four):
      // logical_x = (W - 1) - raw_y, logical_y = raw_x
      let lx = ((LOGICAL_W as i32 - 1) - raw_y).clamp(0, LOGICAL_W as i32 - 1) as f32;
      let ly = raw_x.clamp(0, LOGICAL_H as i32 - 1) as f32;
      (lx, ly)
    } else {
      // Exact match to rcore_comma.c (`canonical_zero = 0` on tizi):
      // logical_x = raw_y, logical_y = (H - 1) - raw_x
      let lx = raw_y.clamp(0, LOGICAL_W as i32 - 1) as f32;
      let ly = ((LOGICAL_H as i32 - 1) - raw_x).clamp(0, LOGICAL_H as i32 - 1) as f32;
      (lx, ly)
    }
  }

  /// Drain all pending evdev events and emit structured TouchEvents.
  pub fn poll(&mut self, now: f64, out: &mut Vec<TouchEvent>) {
    out.clear();
    if self.fd < 0 {
      if now - self.last_probe_t >= 0.25 {
        self.last_probe_t = now;
        let (fd, is_tab, min_x, max_x, min_y, max_y) = Self::try_open_touch_fd();
        self.fd = fd;
        self.is_landscape_tablet = is_tab;
        self.abs_min_x = min_x;
        self.abs_max_x = max_x;
        self.abs_min_y = min_y;
        self.abs_max_y = max_y;
      }
      if self.fd < 0 {
        return;
      }
    }
    let mut evs = [InputEvent {
      tv_sec: 0,
      tv_usec: 0,
      ev_type: 0,
      code: 0,
      value: 0,
    }; 64];
    loop {
      let n = unsafe {
        libc::read(
          self.fd,
          evs.as_mut_ptr() as *mut libc::c_void,
          std::mem::size_of_val(&evs),
        )
      };
      if n <= 0 {
        break;
      }
      let count = (n as usize) / std::mem::size_of::<InputEvent>();
      for ev in &evs[..count] {
        match ev.ev_type {
          EV_ABS => match ev.code {
            ABS_MT_SLOT => {
              self.cur_slot = (ev.value as usize).min(MAX_SLOTS - 1);
            }
            ABS_MT_TRACKING_ID => {
              let s = &mut self.slots[self.cur_slot];
              s.tracking_id = ev.value;
              s.dirty = true;
            }
            ABS_MT_POSITION_X => {
              let s = &mut self.slots[self.cur_slot];
              s.raw_x = ev.value;
              s.dirty = true;
            }
            ABS_MT_POSITION_Y => {
              let s = &mut self.slots[self.cur_slot];
              s.raw_y = ev.value;
              s.dirty = true;
            }
            ABS_X => {
              let s = &mut self.slots[0];
              s.raw_x = ev.value;
              s.dirty = true;
            }
            ABS_Y => {
              let s = &mut self.slots[0];
              s.raw_y = ev.value;
              s.dirty = true;
            }
            _ => {}
          },
          EV_KEY if ev.code == BTN_TOUCH || ev.code == BTN_LEFT => {
            self.single_down = ev.value != 0;
            if self.slots[0].tracking_id < 0 && self.single_down {
              self.slots[0].tracking_id = 0;
              self.slots[0].dirty = true;
            } else if !self.single_down && self.slots[0].tracking_id >= 0 {
              self.slots[0].tracking_id = -1;
              self.slots[0].dirty = true;
            }
          }
          EV_SYN if ev.code == SYN_REPORT => {
            // Use the kernel's microsecond-accurate evdev timestamp so multiple FocalTech
            // touch packets read in one frame keep true inter-sample dt for fling velocity.
            let ev_t = if ev.tv_sec != 0 || ev.tv_usec != 0 {
              ev.tv_sec as f64 + (ev.tv_usec as f64) * 1e-6
            } else {
              now
            };
            for slot_idx in 0..MAX_SLOTS {
              let s = &mut self.slots[slot_idx];
              if !s.dirty {
                continue;
              }
              s.dirty = false;
              let down = s.tracking_id >= 0;
              let pressed = down && !s.was_down;
              let released = !down && s.was_down;
              s.was_down = down;
              let (rx, ry) = (s.raw_x, s.raw_y);
              let (x, y) = self.transform(rx, ry);
              if pressed || released || down {
                out.push(TouchEvent {
                  x,
                  y,
                  slot: slot_idx,
                  pressed,
                  released,
                  down,
                  t: now,
                  hw_t: ev_t,
                });
              }
            }
          }
          _ => {}
        }
      }
    }
  }

  pub fn any_down(&self) -> bool {
    self.slots.iter().any(|s| s.was_down)
  }

  pub fn active_positions(&self) -> Vec<(f32, f32)> {
    self
      .slots
      .iter()
      .filter(|s| s.was_down)
      .map(|s| self.transform(s.raw_x, s.raw_y))
      .collect()
  }
}

impl Drop for TouchInput {
  fn drop(&mut self) {
    if self.fd >= 0 {
      unsafe { libc::close(self.fd) };
    }
  }
}

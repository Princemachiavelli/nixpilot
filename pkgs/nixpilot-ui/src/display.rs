//! Pure-Rust DRM/KMS dumb-buffer display driver for comma four (`mici`, 240x536 panel rotated 90°
//! from 536x240 logical RGBA8888), with `/tmp/drmfd.sock` SCM_RIGHTS handoff from `magic.service`
//! and sysfs backlight control.

use std::ffi::CString;
use std::fs;
use std::io;
use std::os::unix::io::RawFd;
use std::ptr;

pub const LOGICAL_W: usize = 536;
pub const LOGICAL_H: usize = 240;

// DRM fourcc 'AB24' = DRM_FORMAT_ABGR8888 (R,G,B,A bytes in little-endian memory — matches tiny-skia Pixmap!)
const DRM_FORMAT_ABGR8888: u32 = (b'A' as u32) | ((b'B' as u32) << 8) | ((b'2' as u32) << 16) | ((b'4' as u32) << 24);
// Fallback for QEMU virtio-gpu / generic KMS planes that only accept XRGB8888 ('XR24')
const DRM_FORMAT_XRGB8888: u32 = (b'X' as u32) | ((b'R' as u32) << 8) | ((b'2' as u32) << 16) | ((b'4' as u32) << 24);

// DRM ioctl numbers (arch-independent Linux DRM ABI)
const DRM_IOCTL_BASE: u32 = b'd' as u32;
const fn iowr(nr: u32, size: usize) -> libc::c_ulong {
  ((3u32 << 30) | ((size as u32) << 16) | (DRM_IOCTL_BASE << 8) | nr) as libc::c_ulong
}

const DRM_MODE_CONNECTED: u32 = 1;
const DRM_MODE_PAGE_FLIP_EVENT: u32 = 0x01;
const DRM_EVENT_FLIP_COMPLETE: u32 = 0x02;
const DRM_VBLANK_RELATIVE: u32 = 0x0000_0001;

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct DrmModeCardRes {
  fb_id_ptr: u64,
  crtc_id_ptr: u64,
  connector_id_ptr: u64,
  encoder_id_ptr: u64,
  count_fbs: u32,
  count_crtcs: u32,
  count_connectors: u32,
  count_encoders: u32,
  min_width: u32,
  max_width: u32,
  min_height: u32,
  max_height: u32,
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct DrmModeInfo {
  clock: u32,
  hdisplay: u16,
  hsync_start: u16,
  hsync_end: u16,
  htotal: u16,
  hskew: u16,
  vdisplay: u16,
  vsync_start: u16,
  vsync_end: u16,
  vtotal: u16,
  vscan: u16,
  vrefresh: u32,
  flags: u32,
  mode_type: u32,
  name: [u8; 32],
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct DrmModeGetConnector {
  encoders_ptr: u64,
  modes_ptr: u64,
  props_ptr: u64,
  prop_values_ptr: u64,
  count_modes: u32,
  count_props: u32,
  count_encoders: u32,
  encoder_id: u32,
  connector_id: u32,
  connector_type: u32,
  connector_type_id: u32,
  connection: u32,
  mm_width: u32,
  mm_height: u32,
  subpixel: u32,
  pad: u32,
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct DrmModeGetEncoder {
  encoder_id: u32,
  encoder_type: u32,
  crtc_id: u32,
  possible_crtcs: u32,
  possible_clones: u32,
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct DrmModeCreateDumb {
  height: u32,
  width: u32,
  bpp: u32,
  flags: u32,
  handle: u32,
  pitch: u32,
  size: u64,
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct DrmModeMapDumb {
  handle: u32,
  pad: u32,
  offset: u64,
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct DrmModeDestroyDumb {
  handle: u32,
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct DrmModeFbCmd2 {
  fb_id: u32,
  width: u32,
  height: u32,
  pixel_format: u32,
  flags: u32,
  handles: [u32; 4],
  pitches: [u32; 4],
  offsets: [u32; 4],
  modifier: [u64; 4],
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct DrmModeCrtc {
  set_connectors_ptr: u64,
  count_connectors: u32,
  crtc_id: u32,
  fb_id: u32,
  x: u32,
  y: u32,
  gamma_size: u32,
  mode_valid: u32,
  mode: DrmModeInfo,
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct DrmModeCrtcPageFlip {
  crtc_id: u32,
  fb_id: u32,
  flags: u32,
  reserved: u32,
  user_data: u64,
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct DrmWaitVblank {
  // Exact 24-byte `union drm_wait_vblank` (request: 16B, reply: 24B on 64-bit Linux)
  req_type: u32,
  sequence: u32,
  signal: u64,
  _reply_pad: u64,
}

#[repr(C)]
#[derive(Clone, Copy)]
struct DrmEventHeader {
  ev_type: u32,
  length: u32,
}

struct DumbBuffer {
  handle: u32,
  pitch: u32,
  size: u64,
  fb_id: u32,
  map: *mut u8,
  swap_rb: bool,
}

fn receive_drm_fd_from_magic() -> Option<(RawFd, RawFd)> {
  // SAFETY: no pointers.
  let sock = unsafe { libc::socket(libc::AF_UNIX, libc::SOCK_STREAM | libc::SOCK_CLOEXEC, 0) };
  if sock < 0 {
    return None;
  }
  // SAFETY: an all-zero value is valid for this C struct.
  let mut addr: libc::sockaddr_un = unsafe { std::mem::zeroed() };
  addr.sun_family = libc::AF_UNIX as libc::sa_family_t;
  let path = b"/tmp/drmfd.sock\0";
  // SAFETY: the path with its NUL fits in `sun_path`.
  unsafe {
    ptr::copy_nonoverlapping(path.as_ptr() as *const libc::c_char, addr.sun_path.as_mut_ptr(), path.len());
  }
  // SAFETY: `addr` is a `sockaddr_un` with the size given.
  let rc = unsafe {
    libc::connect(
      sock,
      &addr as *const libc::sockaddr_un as *const libc::sockaddr,
      std::mem::size_of::<libc::sockaddr_un>() as libc::socklen_t,
    )
  };
  if rc != 0 {
    // SAFETY: this code owns the descriptor and does not use it again.
    unsafe { libc::close(sock) };
    return None;
  }

  let mut byte = [0u8; 1];
  let mut iov = libc::iovec { iov_base: byte.as_mut_ptr() as *mut libc::c_void, iov_len: 1 };
  let mut cmsg_buf = [0u64; 8]; // u64: aligned for `cmsghdr`
                                // SAFETY: an all-zero value is valid for this C struct.
  let mut msg: libc::msghdr = unsafe { std::mem::zeroed() };
  msg.msg_iov = &mut iov;
  msg.msg_iovlen = 1;
  msg.msg_control = cmsg_buf.as_mut_ptr() as *mut libc::c_void;
  msg.msg_controllen = std::mem::size_of_val(&cmsg_buf) as _;

  // SAFETY: the message points to local buffers with the lengths given.
  let n = unsafe { libc::recvmsg(sock, &mut msg, 0) };
  if n <= 0 {
    // SAFETY: this code owns the descriptor and does not use it again.
    unsafe { libc::close(sock) };
    return None;
  }

  let mut drm_fd: RawFd = -1;
  // SAFETY: `recvmsg` filled `msg`. The CMSG functions stay in its control buffer.
  unsafe {
    let mut cmsg = libc::CMSG_FIRSTHDR(&msg);
    while !cmsg.is_null() {
      if (*cmsg).cmsg_level == libc::SOL_SOCKET && (*cmsg).cmsg_type == libc::SCM_RIGHTS {
        drm_fd = ptr::read_unaligned(libc::CMSG_DATA(cmsg) as *const RawFd);
        break;
      }
      cmsg = libc::CMSG_NXTHDR(&msg, cmsg);
    }
  }
  if drm_fd < 0 {
    // SAFETY: this code owns the descriptor and does not use it again.
    unsafe { libc::close(sock) };
    return None;
  }
  // Keep `sock` open for lifetime of Display so magic.py knows client holds DRM!
  Some((drm_fd, sock))
}

fn open_drm_direct() -> io::Result<RawFd> {
  let cpath = CString::new("/dev/dri/card0").unwrap();
  // SAFETY: the path is a valid C string.
  let fd = unsafe { libc::open(cpath.as_ptr(), libc::O_RDWR | libc::O_CLOEXEC) };
  if fd < 0 {
    return Err(io::Error::last_os_error());
  }
  Ok(fd)
}

fn drm_ioctl<T>(fd: RawFd, req: libc::c_ulong, arg: &mut T) -> io::Result<()> {
  loop {
    // SAFETY: each caller gives the struct that belongs to `req`.
    let rc = unsafe { libc::ioctl(fd, req as _, arg as *mut T) };
    if rc == 0 {
      return Ok(());
    }
    let err = io::Error::last_os_error();
    if err.raw_os_error() == Some(libc::EINTR) {
      continue;
    }
    return Err(err);
  }
}

pub struct DrmDisplay {
  drm_fd: RawFd,
  magic_sock: RawFd,
  crtc_id: u32,
  connector_id: u32,
  mode: DrmModeInfo,
  bufs: [DumbBuffer; 2],
  back: usize,
  needs_modeset: bool,
  pub canonical_zero: bool,
}

impl DrmDisplay {
  fn destroy_dumb(drm_fd: RawFd, b: &DumbBuffer) {
    if !b.map.is_null() {
      // SAFETY: this is the mapping from `mmap` with its length, and nothing uses it after this.
      unsafe { libc::munmap(b.map as *mut libc::c_void, b.size as usize) };
    }
    if b.fb_id != 0 {
      let mut id = b.fb_id;
      let _ = drm_ioctl(drm_fd, iowr(0xAF, 4), &mut id);
    }
    if b.handle != 0 {
      let mut dreq = DrmModeDestroyDumb { handle: b.handle };
      let _ = drm_ioctl(drm_fd, iowr(0xB4, std::mem::size_of::<DrmModeDestroyDumb>()), &mut dreq);
    }
  }

  fn close_fds(drm_fd: RawFd, magic_sock: RawFd) {
    if drm_fd >= 0 {
      // SAFETY: this code owns the descriptor and does not use it again.
      unsafe { libc::close(drm_fd) };
    }
    if magic_sock >= 0 {
      // SAFETY: this code owns the descriptor and does not use it again.
      unsafe { libc::close(magic_sock) };
    }
  }

  pub fn open() -> io::Result<Self> {
    let (drm_fd, magic_sock) = match receive_drm_fd_from_magic() {
      Some((fd, sock)) => (fd, sock),
      None => (open_drm_direct()?, -1),
    };

    let init_res: io::Result<Self> = (|| {
      let model = fs::read_to_string("/sys/firmware/devicetree/base/model").unwrap_or_default();
      let canonical_zero = model.contains("mici") || fs::read_to_string("/sys/class/drm/card0-DSI-1/status").is_ok();

      // Query DRM resources
      let mut res = DrmModeCardRes::default();
      drm_ioctl(drm_fd, iowr(0xA0, std::mem::size_of::<DrmModeCardRes>()), &mut res)?;

      let mut crtcs = vec![0u32; res.count_crtcs as usize];
      let mut conns = vec![0u32; res.count_connectors as usize];
      let mut encs = vec![0u32; res.count_encoders as usize];
      let mut fbs = vec![0u32; res.count_fbs as usize];
      res.crtc_id_ptr = crtcs.as_mut_ptr() as u64;
      res.connector_id_ptr = conns.as_mut_ptr() as u64;
      res.encoder_id_ptr = encs.as_mut_ptr() as u64;
      res.fb_id_ptr = fbs.as_mut_ptr() as u64;
      drm_ioctl(drm_fd, iowr(0xA0, std::mem::size_of::<DrmModeCardRes>()), &mut res)?;

      let mut found_conn = 0u32;
      let mut found_crtc = 0u32;
      let mut found_mode = DrmModeInfo::default();

      for &cid in &conns {
        let mut conn = DrmModeGetConnector { connector_id: cid, ..Default::default() };
        if drm_ioctl(drm_fd, iowr(0xA7, std::mem::size_of::<DrmModeGetConnector>()), &mut conn).is_err() {
          continue;
        }
        if conn.connection != DRM_MODE_CONNECTED || conn.count_modes == 0 {
          continue;
        }
        let mut modes = vec![DrmModeInfo::default(); conn.count_modes as usize];
        let mut c_encs = vec![0u32; conn.count_encoders as usize];
        let mut props = vec![0u32; conn.count_props as usize];
        let mut prop_vals = vec![0u64; conn.count_props as usize];
        conn.modes_ptr = modes.as_mut_ptr() as u64;
        conn.encoders_ptr = c_encs.as_mut_ptr() as u64;
        conn.props_ptr = props.as_mut_ptr() as u64;
        conn.prop_values_ptr = prop_vals.as_mut_ptr() as u64;
        if drm_ioctl(drm_fd, iowr(0xA7, std::mem::size_of::<DrmModeGetConnector>()), &mut conn).is_err() {
          continue;
        }
        found_conn = cid;
        found_mode = modes[0];
        if conn.encoder_id != 0 {
          let mut enc = DrmModeGetEncoder { encoder_id: conn.encoder_id, ..Default::default() };
          if drm_ioctl(drm_fd, iowr(0xA6, std::mem::size_of::<DrmModeGetEncoder>()), &mut enc).is_ok()
            && enc.crtc_id != 0
          {
            found_crtc = enc.crtc_id;
          }
        }
        if found_crtc == 0 && !crtcs.is_empty() {
          found_crtc = crtcs[0];
        }
        break;
      }

      if found_conn == 0 || found_crtc == 0 {
        return Err(io::Error::new(io::ErrorKind::NotFound, "no connected DRM display"));
      }

      let pw = found_mode.hdisplay as u32;
      let ph = found_mode.vdisplay as u32;
      let b0 = Self::alloc_dumb(drm_fd, pw, ph)?;
      let b1 = match Self::alloc_dumb(drm_fd, pw, ph) {
        Ok(b) => b,
        Err(e) => {
          Self::destroy_dumb(drm_fd, &b0);
          return Err(e);
        }
      };

      Ok(Self {
        drm_fd,
        magic_sock,
        crtc_id: found_crtc,
        connector_id: found_conn,
        mode: found_mode,
        bufs: [b0, b1],
        back: 0,
        needs_modeset: magic_sock < 0,
        canonical_zero,
      })
    })();

    if init_res.is_err() {
      Self::close_fds(drm_fd, magic_sock);
    }
    init_res
  }

  fn alloc_dumb(drm_fd: RawFd, width: u32, height: u32) -> io::Result<DumbBuffer> {
    let mut creq = DrmModeCreateDumb { width, height, bpp: 32, ..Default::default() };
    drm_ioctl(drm_fd, iowr(0xB2, std::mem::size_of::<DrmModeCreateDumb>()), &mut creq)?;

    let cleanup_handle = |handle: u32| {
      let mut dreq = DrmModeDestroyDumb { handle };
      let _ = drm_ioctl(drm_fd, iowr(0xB4, std::mem::size_of::<DrmModeDestroyDumb>()), &mut dreq);
    };

    let mut mreq = DrmModeMapDumb { handle: creq.handle, ..Default::default() };
    if let Err(e) = drm_ioctl(drm_fd, iowr(0xB3, std::mem::size_of::<DrmModeMapDumb>()), &mut mreq) {
      cleanup_handle(creq.handle);
      return Err(e);
    }

    // SAFETY: a new mapping at an address that the kernel selects. The result is checked.
    let map = unsafe {
      libc::mmap(
        ptr::null_mut(),
        creq.size as usize,
        libc::PROT_READ | libc::PROT_WRITE,
        libc::MAP_SHARED,
        drm_fd,
        mreq.offset as libc::off_t,
      )
    };
    if map == libc::MAP_FAILED {
      let err = io::Error::last_os_error();
      cleanup_handle(creq.handle);
      return Err(err);
    }
    // SAFETY: the mapping is `creq.size` bytes long.
    unsafe { ptr::write_bytes(map as *mut u8, 0, creq.size as usize) };

    let mut fb = DrmModeFbCmd2 {
      width,
      height,
      pixel_format: DRM_FORMAT_ABGR8888,
      handles: [creq.handle, 0, 0, 0],
      pitches: [creq.pitch, 0, 0, 0],
      offsets: [0, 0, 0, 0],
      ..Default::default()
    };
    let mut swap_rb = false;
    if drm_ioctl(drm_fd, iowr(0xB8, std::mem::size_of::<DrmModeFbCmd2>()), &mut fb).is_err() {
      fb.pixel_format = DRM_FORMAT_XRGB8888;
      fb.fb_id = 0;
      if let Err(e) = drm_ioctl(drm_fd, iowr(0xB8, std::mem::size_of::<DrmModeFbCmd2>()), &mut fb) {
        // SAFETY: this is the mapping from `mmap` with its length, and nothing uses it after this.
        unsafe { libc::munmap(map, creq.size as usize) };
        cleanup_handle(creq.handle);
        return Err(e);
      }
      swap_rb = true;
    }

    Ok(DumbBuffer {
      handle: creq.handle,
      pitch: creq.pitch,
      size: creq.size,
      fb_id: fb.fb_id,
      map: map as *mut u8,
      swap_rb,
    })
  }

  #[inline]
  fn read_px(rgba: &[u8], idx: usize) -> u32 {
    let off = idx * 4;
    u32::from_ne_bytes([rgba[off], rgba[off + 1], rgba[off + 2], rgba[off + 3]])
  }

  #[inline]
  fn maybe_swap_rb(px: u32, swap_rb: bool) -> u32 {
    if swap_rb {
      // RGBA (ABGR8888 u32: 0xAABBGGRR) -> XRGB8888 (0xFFRRGGBB)
      let r = px & 0xFF;
      let g = (px >> 8) & 0xFF;
      let b = (px >> 16) & 0xFF;
      0xFF00_0000 | (r << 16) | (g << 8) | b
    } else {
      px
    }
  }

  /// Blit 536x240 RGBA8888 logical buffer into either:
  /// - portrait panel (`mici` 240x536 DSI or any portrait panel, centered) via 90° transpose (NEON 4x4 on aarch64), OR
  /// - landscape panel (e.g. QEMU `virtio-gpu` 536x240) via direct centered copy.
  ///
  /// Then page-flip.
  pub fn present(&mut self, logical_rgba: &[u8]) {
    if logical_rgba.len() < LOGICAL_W * LOGICAL_H * 4 {
      return;
    }

    let buf = &self.bufs[self.back];
    let dst_bytes = buf.map;
    let dst_pitch = buf.pitch as usize;
    let swap_rb = buf.swap_rb;
    let mode_w = self.mode.hdisplay as usize;
    let mode_h = self.mode.vdisplay as usize;
    if dst_pitch < mode_w * 4 || (buf.size as usize) < dst_pitch.saturating_mul(mode_h) {
      return;
    }

    if mode_w >= mode_h {
      // Landscape display (e.g. QEMU virtio-gpu 536x240): direct centered copy
      let cw = LOGICAL_W.min(mode_w);
      let ch = LOGICAL_H.min(mode_h);
      let ox = (mode_w - cw) / 2;
      let oy = (mode_h - ch) / 2;
      for y in 0..ch {
        // SAFETY: `oy + y < mode_h` and `ox < mode_w`, and the buffer has `dst_pitch * mode_h` bytes (checked above).
        let drow = unsafe { dst_bytes.add((oy + y) * dst_pitch + ox * 4) };
        if !swap_rb {
          let srow = &logical_rgba[y * LOGICAL_W * 4..];
          // SAFETY: `srow` and `drow` each have `cw * 4` bytes left in their row.
          unsafe { ptr::copy_nonoverlapping(srow.as_ptr(), drow, cw * 4) };
        } else {
          let row_base = y * LOGICAL_W;
          for x in 0..cw {
            let v = Self::maybe_swap_rb(Self::read_px(logical_rgba, row_base + x), true);
            // SAFETY: `x < cw`, so the pixel is in the row.
            unsafe { ptr::write_unaligned(drow.add(x * 4) as *mut u32, v) };
          }
        }
      }
    } else {
      // SAFETY: caller verified `logical_rgba.len() >= LOGICAL_W * LOGICAL_H * 4`,
      // `dst_pitch >= mode_w * 4`, and `buf.size >= dst_pitch * mode_h`.
      unsafe {
        blit_portrait_transpose(logical_rgba, dst_bytes, dst_pitch, mode_w, mode_h, self.canonical_zero, swap_rb);
      }
    }

    std::sync::atomic::fence(std::sync::atomic::Ordering::SeqCst);
    let fb_id = buf.fb_id;
    self.back ^= 1;

    let mut flip =
      DrmModeCrtcPageFlip { crtc_id: self.crtc_id, fb_id, flags: DRM_MODE_PAGE_FLIP_EVENT, reserved: 0, user_data: 0 };
    let flipped = if !self.needs_modeset {
      drm_ioctl(self.drm_fd, iowr(0xB0, std::mem::size_of::<DrmModeCrtcPageFlip>()), &mut flip).is_ok()
    } else {
      false
    };

    if flipped {
      let mut pfd = libc::pollfd { fd: self.drm_fd, events: libc::POLLIN, revents: 0 };
      let deadline = std::time::Instant::now() + std::time::Duration::from_millis(100);
      loop {
        let rem_ms = deadline.saturating_duration_since(std::time::Instant::now()).as_millis() as libc::c_int;
        if rem_ms <= 0 {
          break;
        }
        // SAFETY: `pfd` is one local `pollfd`.
        let pr = unsafe { libc::poll(&mut pfd, 1, rem_ms) };
        if pr < 0 {
          if io::Error::last_os_error().raw_os_error() == Some(libc::EINTR) {
            continue;
          }
          break;
        }
        if pr == 0 {
          break;
        }
        let mut ev_buf = [0u8; 256];
        // SAFETY: the buffer has the length given.
        let n = unsafe { libc::read(self.drm_fd, ev_buf.as_mut_ptr() as *mut libc::c_void, ev_buf.len()) };
        if n <= 0 {
          break;
        }
        let mut off = 0usize;
        let mut got_flip = false;
        while off + std::mem::size_of::<DrmEventHeader>() <= n as usize {
          // SAFETY: `off + size_of::<DrmEventHeader>() <= n` (loop condition).
          let hdr = unsafe { ptr::read_unaligned(ev_buf.as_ptr().add(off) as *const DrmEventHeader) };
          if hdr.ev_type == DRM_EVENT_FLIP_COMPLETE {
            got_flip = true;
          }
          let step = (hdr.length as usize).max(std::mem::size_of::<DrmEventHeader>());
          off += step;
        }
        if got_flip {
          break;
        }
      }
    } else {
      let mut conn_id = self.connector_id;
      let mut crtc = DrmModeCrtc {
        set_connectors_ptr: (&mut conn_id as *mut u32) as u64,
        count_connectors: 1,
        crtc_id: self.crtc_id,
        fb_id,
        x: 0,
        y: 0,
        gamma_size: 0,
        mode_valid: 1,
        mode: self.mode,
      };
      if drm_ioctl(self.drm_fd, iowr(0xA2, std::mem::size_of::<DrmModeCrtc>()), &mut crtc).is_ok() {
        self.needs_modeset = false;
      }
      let mut vb = DrmWaitVblank { req_type: DRM_VBLANK_RELATIVE, sequence: 1, signal: 0, _reply_pad: 0 };
      let _ = drm_ioctl(self.drm_fd, iowr(0x3A, std::mem::size_of::<DrmWaitVblank>()), &mut vb);
    }
  }
}

impl Drop for DrmDisplay {
  fn drop(&mut self) {
    for b in &self.bufs {
      Self::destroy_dumb(self.drm_fd, b);
    }
    Self::close_fds(self.drm_fd, self.magic_sock);
  }
}

/// Hardware backlight control (`/sys/class/backlight/panel0-backlight`).
pub struct Backlight {
  max_brightness: f32,
  last_pct: i32,
  last_power: Option<bool>,
}

impl Backlight {
  pub fn new() -> Self {
    let max_b = fs::read_to_string("/sys/class/backlight/panel0-backlight/max_brightness")
      .ok()
      .and_then(|s| s.trim().parse::<f32>().ok())
      .unwrap_or(1023.0)
      .max(1.0);
    // Seed initial power & brightness from sysfs so Frame 1 doesn't issue redundant writes
    // that block on the panel driver's mutex while async boot gamma calibration runs.
    let last_power = fs::read_to_string("/sys/class/backlight/panel0-backlight/bl_power")
      .ok()
      .and_then(|s| s.trim().parse::<i32>().ok())
      .map(|v| v == 0);
    let last_pct = fs::read_to_string("/sys/class/backlight/panel0-backlight/brightness")
      .ok()
      .and_then(|s| s.trim().parse::<f32>().ok())
      .map(|raw| ((raw / max_b) * 100.0).round() as i32)
      .unwrap_or(-1);
    Self { max_brightness: max_b, last_pct, last_power }
  }

  pub fn set_power(&mut self, on: bool) {
    if self.last_power == Some(on) {
      return;
    }
    let val = if on { "0" } else { "4" };
    if fs::write("/sys/class/backlight/panel0-backlight/bl_power", val).is_ok() {
      self.last_power = Some(on);
    }
  }

  pub fn set_brightness_percent(&mut self, pct: f32) {
    let clamped = pct.clamp(0.0, 100.0).round() as i32;
    if clamped == self.last_pct {
      return;
    }
    let raw = ((clamped as f32 / 100.0) * self.max_brightness).round() as i32;
    if fs::write("/sys/class/backlight/panel0-backlight/brightness", raw.to_string()).is_ok() {
      self.last_pct = clamped;
    }
  }
}

#[inline]
fn swap_rb_u32(px: u32) -> u32 {
  let r = px & 0xFF;
  let g = (px >> 8) & 0xFF;
  let b = (px >> 16) & 0xFF;
  0xFF00_0000 | (r << 16) | (g << 8) | b
}

/// Rotate and blit `LOGICAL_W x LOGICAL_H` RGBA8888 into a portrait DRM framebuffer (`mode_w < mode_h`).
///
/// On `aarch64`, uses baseline NEON 4x4 register transposes streaming sequentially along 4 destination
/// scanlines at a time so ARM write-combining (WC) buffers coalesce full 64-byte bursts to DRAM.
///
/// # Safety
/// Caller must ensure `logical_rgba.len() >= LOGICAL_W * LOGICAL_H * 4`, `dst_pitch >= mode_w * 4`,
/// and `dst_bytes` is writable for `dst_pitch * mode_h` bytes.
pub(crate) unsafe fn blit_portrait_transpose(
  logical_rgba: &[u8],
  dst_bytes: *mut u8,
  dst_pitch: usize,
  mode_w: usize,
  mode_h: usize,
  canonical_zero: bool,
  swap_rb: bool,
) {
  let cw = LOGICAL_W.min(mode_h);
  let ch = LOGICAL_H.min(mode_w);
  let ox = (mode_w - ch) / 2;
  let oy = (mode_h - cw) / 2;
  let src_ptr = logical_rgba.as_ptr() as *const u32;

  #[cfg(target_arch = "aarch64")]
  blit_portrait_transpose_neon(src_ptr, dst_bytes, dst_pitch, ox, oy, cw, ch, canonical_zero, swap_rb);

  #[cfg(not(target_arch = "aarch64"))]
  blit_portrait_transpose_scalar(src_ptr, dst_bytes, dst_pitch, ox, oy, cw, ch, canonical_zero, swap_rb);
}

#[cfg(any(not(target_arch = "aarch64"), test))]
pub(crate) unsafe fn blit_portrait_transpose_scalar(
  src_ptr: *const u32,
  dst_bytes: *mut u8,
  dst_pitch: usize,
  ox: usize,
  oy: usize,
  cw: usize,
  ch: usize,
  canonical_zero: bool,
  swap_rb: bool,
) {
  const TILE: usize = 16;
  if canonical_zero {
    // 90° CCW for mici: lx = (cw - 1) - py, ly = px
    let mut py0 = 0;
    while py0 < cw {
      let py1 = (py0 + TILE).min(cw);
      let mut px0 = 0;
      while px0 < ch {
        let px1 = (px0 + TILE).min(ch);
        if !swap_rb {
          for py in py0..py1 {
            let drow = dst_bytes.add((oy + py) * dst_pitch + ox * 4) as *mut u32;
            let sx = (cw - 1) - py;
            for px in px0..px1 {
              let v = ptr::read_unaligned(src_ptr.add(px * LOGICAL_W + sx));
              ptr::write_unaligned(drow.add(px), v);
            }
          }
        } else {
          for py in py0..py1 {
            let drow = dst_bytes.add((oy + py) * dst_pitch + ox * 4) as *mut u32;
            let sx = (cw - 1) - py;
            for px in px0..px1 {
              let v = swap_rb_u32(ptr::read_unaligned(src_ptr.add(px * LOGICAL_W + sx)));
              ptr::write_unaligned(drow.add(px), v);
            }
          }
        }
        px0 += TILE;
      }
      py0 += TILE;
    }
  } else {
    // 90° CW for tizi: lx = py, ly = (ch - 1) - px
    let mut py0 = 0;
    while py0 < cw {
      let py1 = (py0 + TILE).min(cw);
      let mut px0 = 0;
      while px0 < ch {
        let px1 = (px0 + TILE).min(ch);
        if !swap_rb {
          for py in py0..py1 {
            let drow = dst_bytes.add((oy + py) * dst_pitch + ox * 4) as *mut u32;
            for px in px0..px1 {
              let v = ptr::read_unaligned(src_ptr.add(((ch - 1) - px) * LOGICAL_W + py));
              ptr::write_unaligned(drow.add(px), v);
            }
          }
        } else {
          for py in py0..py1 {
            let drow = dst_bytes.add((oy + py) * dst_pitch + ox * 4) as *mut u32;
            for px in px0..px1 {
              let v = swap_rb_u32(ptr::read_unaligned(src_ptr.add(((ch - 1) - px) * LOGICAL_W + py)));
              ptr::write_unaligned(drow.add(px), v);
            }
          }
        }
        px0 += TILE;
      }
      py0 += TILE;
    }
  }
}

#[cfg(target_arch = "aarch64")]
unsafe fn blit_portrait_transpose_neon(
  src_ptr: *const u32,
  dst_bytes: *mut u8,
  dst_pitch: usize,
  ox: usize,
  oy: usize,
  cw: usize,
  ch: usize,
  canonical_zero: bool,
  swap_rb: bool,
) {
  use std::arch::aarch64::*;

  let cw4 = cw & !3;
  let ch4 = ch & !3;
  let rb_idx_bytes: [u8; 16] = [2, 1, 0, 3, 6, 5, 4, 7, 10, 9, 8, 11, 14, 13, 12, 15];
  let rb_idx = vld1q_u8(rb_idx_bytes.as_ptr());
  let alpha_ff = vdupq_n_u32(0xFF00_0000);

  #[inline(always)]
  unsafe fn neon_swap_rb(v: uint32x4_t, rb_idx: uint8x16_t, alpha_ff: uint32x4_t) -> uint32x4_t {
    vorrq_u32(vreinterpretq_u32_u8(vqtbl1q_u8(vreinterpretq_u8_u32(v), rb_idx)), alpha_ff)
  }

  if canonical_zero {
    // 90° CCW: dst[oy + py, ox + px] = src[px, (cw - 1) - py]
    // 16x16 L1D-friendly tiling around the 4x4 NEON transpose micro-kernel:
    // keeps all 16 source rows hot in L1D (1 KB) while writing full 64-byte (16-px) cache lines per dst row.
    const TILE: usize = 16;
    let mut py_tile = 0;
    while py_tile < cw4 {
      let py_tile_end = (py_tile + TILE).min(cw4);
      let mut px_tile = 0;
      while px_tile < ch4 {
        let px_tile_end = (px_tile + TILE).min(ch4);
        let mut py0 = py_tile;
        while py0 < py_tile_end {
          let sx_base = (cw - 4) - py0;
          let d0 = dst_bytes.add((oy + py0) * dst_pitch + ox * 4) as *mut u32;
          let d1 = dst_bytes.add((oy + py0 + 1) * dst_pitch + ox * 4) as *mut u32;
          let d2 = dst_bytes.add((oy + py0 + 2) * dst_pitch + ox * 4) as *mut u32;
          let d3 = dst_bytes.add((oy + py0 + 3) * dst_pitch + ox * 4) as *mut u32;

          let mut px0 = px_tile;
          while px0 < px_tile_end {
            let s0 = vld1q_u32(src_ptr.add(px0 * LOGICAL_W + sx_base));
            let s1 = vld1q_u32(src_ptr.add((px0 + 1) * LOGICAL_W + sx_base));
            let s2 = vld1q_u32(src_ptr.add((px0 + 2) * LOGICAL_W + sx_base));
            let s3 = vld1q_u32(src_ptr.add((px0 + 3) * LOGICAL_W + sx_base));

            let p0 = vtrn1q_u32(s0, s1);
            let p1 = vtrn2q_u32(s0, s1);
            let p2 = vtrn1q_u32(s2, s3);
            let p3 = vtrn2q_u32(s2, s3);

            let mut t0 = vreinterpretq_u32_u64(vtrn1q_u64(vreinterpretq_u64_u32(p0), vreinterpretq_u64_u32(p2)));
            let mut t1 = vreinterpretq_u32_u64(vtrn1q_u64(vreinterpretq_u64_u32(p1), vreinterpretq_u64_u32(p3)));
            let mut t2 = vreinterpretq_u32_u64(vtrn2q_u64(vreinterpretq_u64_u32(p0), vreinterpretq_u64_u32(p2)));
            let mut t3 = vreinterpretq_u32_u64(vtrn2q_u64(vreinterpretq_u64_u32(p1), vreinterpretq_u64_u32(p3)));

            if swap_rb {
              t0 = neon_swap_rb(t0, rb_idx, alpha_ff);
              t1 = neon_swap_rb(t1, rb_idx, alpha_ff);
              t2 = neon_swap_rb(t2, rb_idx, alpha_ff);
              t3 = neon_swap_rb(t3, rb_idx, alpha_ff);
            }

            // sx_base + 3 == (cw - 1) - (py0 + 0), so t3 -> d0, t2 -> d1, t1 -> d2, t0 -> d3.
            vst1q_u32(d0.add(px0), t3);
            vst1q_u32(d1.add(px0), t2);
            vst1q_u32(d2.add(px0), t1);
            vst1q_u32(d3.add(px0), t0);
            px0 += 4;
          }
          py0 += 4;
        }
        px_tile += TILE;
      }

      // Tail columns if ch % 4 != 0
      for py in py_tile..py_tile_end {
        let drow = dst_bytes.add((oy + py) * dst_pitch + ox * 4) as *mut u32;
        let sx = (cw - 1) - py;
        for px in ch4..ch {
          let mut v = ptr::read_unaligned(src_ptr.add(px * LOGICAL_W + sx));
          if swap_rb {
            v = swap_rb_u32(v);
          }
          ptr::write_unaligned(drow.add(px), v);
        }
      }
      py_tile += TILE;
    }

    // Tail rows if cw % 4 != 0
    for py in cw4..cw {
      let drow = dst_bytes.add((oy + py) * dst_pitch + ox * 4) as *mut u32;
      let sx = (cw - 1) - py;
      for px in 0..ch {
        let mut v = ptr::read_unaligned(src_ptr.add(px * LOGICAL_W + sx));
        if swap_rb {
          v = swap_rb_u32(v);
        }
        ptr::write_unaligned(drow.add(px), v);
      }
    }
  } else {
    // 90° CW: dst[oy + py, ox + px] = src[(ch - 1) - px, py]
    const TILE: usize = 16;
    let mut py_tile = 0;
    while py_tile < cw4 {
      let py_tile_end = (py_tile + TILE).min(cw4);
      let mut px_tile = 0;
      while px_tile < ch4 {
        let px_tile_end = (px_tile + TILE).min(ch4);
        let mut py0 = py_tile;
        while py0 < py_tile_end {
          let d0 = dst_bytes.add((oy + py0) * dst_pitch + ox * 4) as *mut u32;
          let d1 = dst_bytes.add((oy + py0 + 1) * dst_pitch + ox * 4) as *mut u32;
          let d2 = dst_bytes.add((oy + py0 + 2) * dst_pitch + ox * 4) as *mut u32;
          let d3 = dst_bytes.add((oy + py0 + 3) * dst_pitch + ox * 4) as *mut u32;

          let mut px0 = px_tile;
          while px0 < px_tile_end {
            let s0 = vld1q_u32(src_ptr.add(((ch - 1) - px0) * LOGICAL_W + py0));
            let s1 = vld1q_u32(src_ptr.add(((ch - 1) - (px0 + 1)) * LOGICAL_W + py0));
            let s2 = vld1q_u32(src_ptr.add(((ch - 1) - (px0 + 2)) * LOGICAL_W + py0));
            let s3 = vld1q_u32(src_ptr.add(((ch - 1) - (px0 + 3)) * LOGICAL_W + py0));

            let p0 = vtrn1q_u32(s0, s1);
            let p1 = vtrn2q_u32(s0, s1);
            let p2 = vtrn1q_u32(s2, s3);
            let p3 = vtrn2q_u32(s2, s3);

            let mut t0 = vreinterpretq_u32_u64(vtrn1q_u64(vreinterpretq_u64_u32(p0), vreinterpretq_u64_u32(p2)));
            let mut t1 = vreinterpretq_u32_u64(vtrn1q_u64(vreinterpretq_u64_u32(p1), vreinterpretq_u64_u32(p3)));
            let mut t2 = vreinterpretq_u32_u64(vtrn2q_u64(vreinterpretq_u64_u32(p0), vreinterpretq_u64_u32(p2)));
            let mut t3 = vreinterpretq_u32_u64(vtrn2q_u64(vreinterpretq_u64_u32(p1), vreinterpretq_u64_u32(p3)));

            if swap_rb {
              t0 = neon_swap_rb(t0, rb_idx, alpha_ff);
              t1 = neon_swap_rb(t1, rb_idx, alpha_ff);
              t2 = neon_swap_rb(t2, rb_idx, alpha_ff);
              t3 = neon_swap_rb(t3, rb_idx, alpha_ff);
            }

            vst1q_u32(d0.add(px0), t0);
            vst1q_u32(d1.add(px0), t1);
            vst1q_u32(d2.add(px0), t2);
            vst1q_u32(d3.add(px0), t3);
            px0 += 4;
          }
          py0 += 4;
        }
        px_tile += TILE;
      }

      for py in py_tile..py_tile_end {
        let drow = dst_bytes.add((oy + py) * dst_pitch + ox * 4) as *mut u32;
        for px in ch4..ch {
          let mut v = ptr::read_unaligned(src_ptr.add(((ch - 1) - px) * LOGICAL_W + py));
          if swap_rb {
            v = swap_rb_u32(v);
          }
          ptr::write_unaligned(drow.add(px), v);
        }
      }
      py_tile += TILE;
    }

    for py in cw4..cw {
      let drow = dst_bytes.add((oy + py) * dst_pitch + ox * 4) as *mut u32;
      for px in 0..ch {
        let mut v = ptr::read_unaligned(src_ptr.add(((ch - 1) - px) * LOGICAL_W + py));
        if swap_rb {
          v = swap_rb_u32(v);
        }
        ptr::write_unaligned(drow.add(px), v);
      }
    }
  }
}

#[cfg(test)]
mod tests {
  use super::*;

  #[test]
  fn blit_portrait_transpose_exact_all_modes() {
    let mut src = vec![0u8; LOGICAL_W * LOGICAL_H * 4];
    for y in 0..LOGICAL_H {
      for x in 0..LOGICAL_W {
        let off = (y * LOGICAL_W + x) * 4;
        src[off] = (x & 0xFF) as u8;
        src[off + 1] = (y & 0xFF) as u8;
        src[off + 2] = ((x + y) & 0xFF) as u8;
        src[off + 3] = 0xAA;
      }
    }

    // Test both exact mici 240x536 and odd-sized portrait panels (exercises remainder tail loops)
    for &(mode_w, mode_h, pitch_pad) in &[(240usize, 536usize, 0usize), (240, 536, 64), (235, 531, 16)] {
      let pitch = mode_w * 4 + pitch_pad;
      for canonical_zero in [true, false] {
        for swap_rb in [false, true] {
          let mut actual = vec![0x55u8; pitch * mode_h];
          let mut expected = vec![0x55u8; pitch * mode_h];
          // SAFETY: the buffers have the size of the panel, and the source has the logical size.
          unsafe {
            blit_portrait_transpose(&src, actual.as_mut_ptr(), pitch, mode_w, mode_h, canonical_zero, swap_rb);
            let cw = LOGICAL_W.min(mode_h);
            let ch = LOGICAL_H.min(mode_w);
            let ox = (mode_w - ch) / 2;
            let oy = (mode_h - cw) / 2;
            blit_portrait_transpose_scalar(
              src.as_ptr() as *const u32,
              expected.as_mut_ptr(),
              pitch,
              ox,
              oy,
              cw,
              ch,
              canonical_zero,
              swap_rb,
            );
          }
          assert_eq!(
            actual, expected,
            "portrait transpose mismatch mode={mode_w}x{mode_h} canonical_zero={canonical_zero} swap_rb={swap_rb}"
          );
        }
      }
    }
  }
}

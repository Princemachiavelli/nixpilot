//! Pure-Rust VisionIPC client compatible with `msgq_repo/msgq/visionipc/visionipc_client.cc`
//! and mainline DMA-BUF (`visionbuf_dmabuf.cc`).

use crate::msgq::SubSocket;
use std::ffi::CString;
use std::os::unix::io::RawFd;
use std::ptr;

pub const VISION_STREAM_NARROW_ROAD: u32 = 0;
pub const VISION_STREAM_CABIN: u32 = 1;
pub const VISION_STREAM_WIDE_ROAD: u32 = 2;
pub const VISION_STREAM_MAP: u32 = 3;

const VISIONIPC_MAX_FDS: usize = 128;

// Linux DMA-BUF sync ioctl: _IOW('b', 0, struct dma_buf_sync)
const DMA_BUF_IOCTL_SYNC: libc::c_ulong = 0x4008_6200;
const DMA_BUF_SYNC_READ: u64 = 1 << 0;
const DMA_BUF_SYNC_START: u64 = 0 << 2;
const DMA_BUF_SYNC_END: u64 = 1 << 2;

#[repr(C)]
struct DmaBufSync {
  flags: u64,
}

/// Exact `#[repr(C)]` layout matching `class VisionBuf` on 64-bit Linux (aarch64/x86_64).
#[repr(C)]
#[derive(Clone, Copy)]
struct WireVisionBuf {
  len: usize,
  mmap_len: usize,
  addr: usize,
  frame_id: usize,
  fd: i32,
  _pad0: i32,
  width: usize,
  height: usize,
  stride: usize,
  uv_offset: usize,
  y: usize,
  uv: usize,
  server_id: u64,
  idx: usize,
  stream_type: u32,
  handle: i32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct VisionIpcBufExtra {
  pub frame_id: u32,
  pub timestamp_sof: u64,
  pub timestamp_eof: u64,
  pub valid: bool,
}

#[repr(C)]
#[derive(Clone, Copy)]
struct VisionIpcPacket {
  server_id: u64,
  idx: usize,
  extra: VisionIpcBufExtra,
}

pub struct MappedVisionBuf {
  pub fd: RawFd,
  pub addr: *mut u8,
  pub len: usize,
  pub mmap_len: usize,
  pub width: usize,
  pub height: usize,
  pub stride: usize,
  pub uv_offset: usize,
  pub server_id: u64,
}

// SAFETY: the mapping and the descriptor belong to this value and do not depend on the thread.
unsafe impl Send for MappedVisionBuf {}

impl MappedVisionBuf {
  pub fn sync_from_device(&self) {
    let sync = DmaBufSync { flags: DMA_BUF_SYNC_START | DMA_BUF_SYNC_READ };
    // SAFETY: `sync` is the struct of this ioctl. An error is not a problem: the buffer can be plain shared memory.
    unsafe {
      let _ = libc::ioctl(self.fd, DMA_BUF_IOCTL_SYNC as _, &sync);
    }
  }

  pub fn sync_end_from_device(&self) {
    let sync = DmaBufSync { flags: DMA_BUF_SYNC_END | DMA_BUF_SYNC_READ };
    // SAFETY: `sync` is the struct of this ioctl. An error is not a problem: the buffer can be plain shared memory.
    unsafe {
      let _ = libc::ioctl(self.fd, DMA_BUF_IOCTL_SYNC as _, &sync);
    }
  }

  #[inline]
  pub fn y_plane(&self) -> &[u8] {
    if self.addr.is_null() || self.mmap_len == 0 || self.len > self.mmap_len {
      return &[];
    }
    // SAFETY: `addr` is a mapping of `mmap_len >= len` bytes that lives as long as `self`.
    unsafe { std::slice::from_raw_parts(self.addr, self.len) }
  }

  #[inline]
  pub fn uv_plane(&self) -> &[u8] {
    if self.addr.is_null() || self.mmap_len == 0 || self.len > self.mmap_len || self.uv_offset >= self.len {
      return &[];
    }
    // SAFETY: `addr` is a mapping of `mmap_len >= len > uv_offset` bytes that lives as long as `self`.
    unsafe { std::slice::from_raw_parts(self.addr.add(self.uv_offset), self.len - self.uv_offset) }
  }
}

impl Drop for MappedVisionBuf {
  fn drop(&mut self) {
    if !self.addr.is_null() && self.mmap_len > 0 {
      // SAFETY: this is the mapping from `mmap` with its length, and nothing uses it after this.
      unsafe {
        libc::munmap(self.addr as *mut libc::c_void, self.mmap_len);
      }
    }
    if self.fd >= 0 {
      // SAFETY: this code owns the descriptor and does not use it again.
      unsafe {
        libc::close(self.fd);
      }
    }
  }
}

fn ipc_path(name: &str) -> String {
  if let Ok(prefix) = std::env::var("OPENPILOT_PREFIX") {
    if !prefix.is_empty() {
      return format!("/tmp/visionipc_{}_{}", prefix, name);
    }
  }
  format!("/tmp/visionipc_{}", name)
}

fn endpoint_name(name: &str, stream_type: u32) -> String {
  format!("visionipc_{}_{}", name, stream_type)
}

fn connect_seqpacket(path: &str) -> Option<RawFd> {
  let cpath = CString::new(path).ok()?;
  let bytes = cpath.as_bytes_with_nul();
  // SAFETY: an all-zero value is valid for this C struct.
  let mut addr: libc::sockaddr_un = unsafe { std::mem::zeroed() };
  addr.sun_family = libc::AF_UNIX as libc::sa_family_t;
  if bytes.len() > addr.sun_path.len() {
    return None;
  }
  // SAFETY: the path with its NUL fits in `sun_path`.
  unsafe {
    ptr::copy_nonoverlapping(bytes.as_ptr() as *const libc::c_char, addr.sun_path.as_mut_ptr(), bytes.len());
  }
  // SAFETY: no pointers.
  let fd = unsafe { libc::socket(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0) };
  if fd < 0 {
    return None;
  }
  // SAFETY: `addr` is a `sockaddr_un` with the size given.
  let rc = unsafe {
    libc::connect(
      fd,
      &addr as *const libc::sockaddr_un as *const libc::sockaddr,
      std::mem::size_of::<libc::sockaddr_un>() as libc::socklen_t,
    )
  };
  if rc != 0 {
    // SAFETY: this code owns the descriptor and does not use it again.
    unsafe { libc::close(fd) };
    return None;
  }
  Some(fd)
}

pub struct VisionIpcClient {
  name: String,
  stream_type: u32,
  sock: Option<SubSocket>,
  buffers: Vec<MappedVisionBuf>,
  pub connected: bool,
  pkt_buf: Vec<u8>,
  last_idx: Option<usize>,
  pub frame_seq: u64,
  pub last_extra: VisionIpcBufExtra,
  pub last_frame_time: Option<std::time::Instant>,
  last_connect_try: Option<std::time::Instant>,
  last_reopen_check: Option<std::time::Instant>,
}

impl VisionIpcClient {
  pub fn new(name: &str, stream_type: u32) -> Self {
    let sock = SubSocket::new(&endpoint_name(name, stream_type), true).ok();
    Self {
      name: name.to_string(),
      stream_type,
      sock,
      buffers: Vec::new(),
      connected: false,
      pkt_buf: Vec::with_capacity(64),
      last_idx: None,
      frame_seq: 0,
      last_extra: VisionIpcBufExtra::default(),
      last_frame_time: None,
      last_connect_try: None,
      last_reopen_check: None,
    }
  }

  pub fn clear_latest(&mut self) {
    if let Some(i) = self.last_idx.take() {
      if let Some(b) = self.buffers.get(i) {
        b.sync_end_from_device();
      }
    }
    self.last_frame_time = None;
    self.frame_seq = self.frame_seq.wrapping_add(1);
  }

  pub fn try_connect(&mut self) -> bool {
    let now = std::time::Instant::now();
    if let Some(prev) = self.last_connect_try {
      if now.duration_since(prev) < std::time::Duration::from_millis(500) {
        return false;
      }
    }
    self.last_connect_try = Some(now);
    self.connected = false;
    self.buffers.clear();
    self.last_idx = None;
    if self.sock.is_none() {
      self.sock = SubSocket::new(&endpoint_name(&self.name, self.stream_type), true).ok();
    } else if let Some(s) = self.sock.as_mut() {
      s.check_reopen();
    }
    let Some(fd) = connect_seqpacket(&ipc_path(&self.name)) else {
      return false;
    };
    let tv = libc::timeval { tv_sec: 0, tv_usec: 100_000 };
    // SAFETY: `tv` is a local variable with the size given.
    unsafe {
      libc::setsockopt(
        fd,
        libc::SOL_SOCKET,
        libc::SO_RCVTIMEO,
        (&tv as *const libc::timeval) as *const libc::c_void,
        std::mem::size_of::<libc::timeval>() as libc::socklen_t,
      );
      libc::setsockopt(
        fd,
        libc::SOL_SOCKET,
        libc::SO_SNDTIMEO,
        (&tv as *const libc::timeval) as *const libc::c_void,
        std::mem::size_of::<libc::timeval>() as libc::socklen_t,
      );
    }

    // Send requested stream type
    let mut req = self.stream_type;
    let mut iov =
      libc::iovec { iov_base: (&mut req as *mut u32) as *mut libc::c_void, iov_len: std::mem::size_of::<u32>() };
    // SAFETY: an all-zero value is valid for this C struct.
    let mut msg: libc::msghdr = unsafe { std::mem::zeroed() };
    msg.msg_iov = &mut iov;
    msg.msg_iovlen = 1;
    // SAFETY: `msg` points to `iov`, and `iov` to `req`. They live until the call returns.
    let sent = unsafe { libc::sendmsg(fd, &msg, 0) };
    if sent != std::mem::size_of::<u32>() as isize {
      // SAFETY: this code owns the descriptor and does not use it again.
      unsafe { libc::close(fd) };
      return false;
    }

    // Receive WireVisionBuf array + SCM_RIGHTS fds
    // SAFETY: an all-zero value is valid for this C struct.
    let mut wire_bufs: Vec<WireVisionBuf> = vec![unsafe { std::mem::zeroed() }; VISIONIPC_MAX_FDS];
    // SAFETY: only calculates a size.
    let cmsg_len = unsafe { libc::CMSG_SPACE((VISIONIPC_MAX_FDS * 4) as u32) } as usize;
    let mut cmsg_space = vec![0u64; cmsg_len.div_ceil(8)]; // u64: aligned for `cmsghdr`
    let mut riov = libc::iovec {
      iov_base: wire_bufs.as_mut_ptr() as *mut libc::c_void,
      iov_len: wire_bufs.len() * std::mem::size_of::<WireVisionBuf>(),
    };
    // SAFETY: an all-zero value is valid for this C struct.
    let mut rmsg: libc::msghdr = unsafe { std::mem::zeroed() };
    rmsg.msg_iov = &mut riov;
    rmsg.msg_iovlen = 1;
    rmsg.msg_control = cmsg_space.as_mut_ptr() as *mut libc::c_void;
    rmsg.msg_controllen = cmsg_len as _;

    // SAFETY: the message points to local buffers with the lengths given.
    let recvd = unsafe { libc::recvmsg(fd, &mut rmsg, 0) };
    // SAFETY: this code owns the descriptor and does not use it again.
    unsafe { libc::close(fd) };
    if recvd <= 0 {
      return false;
    }

    let mut fds: Vec<RawFd> = Vec::new();
    // SAFETY: `recvmsg` filled `rmsg`. The CMSG functions stay in its control buffer.
    unsafe {
      let hdr_len = libc::CMSG_LEN(0) as usize;
      let mut cmsg = libc::CMSG_FIRSTHDR(&rmsg);
      while !cmsg.is_null() {
        if (*cmsg).cmsg_level == libc::SOL_SOCKET && (*cmsg).cmsg_type == libc::SCM_RIGHTS {
          let cmsg_len = (*cmsg).cmsg_len as usize;
          if cmsg_len > hdr_len {
            let data_len = cmsg_len - hdr_len;
            let count = data_len / std::mem::size_of::<RawFd>();
            let data_ptr = libc::CMSG_DATA(cmsg) as *const RawFd;
            for i in 0..count {
              fds.push(ptr::read_unaligned(data_ptr.add(i)));
            }
          }
        }
        cmsg = libc::CMSG_NXTHDR(&rmsg, cmsg);
      }
    }

    let expected = fds.len() * std::mem::size_of::<WireVisionBuf>();
    if fds.is_empty() || fds.len() > VISIONIPC_MAX_FDS || recvd as usize != expected {
      for bfd in fds {
        // SAFETY: this code owns the descriptor and does not use it again.
        unsafe { libc::close(bfd) };
      }
      return false;
    }

    let mut fd_iter = fds.into_iter().enumerate();
    while let Some((i, bfd)) = fd_iter.next() {
      let wb = wire_bufs[i];
      if wb.mmap_len == 0 || wb.len > wb.mmap_len {
        // SAFETY: this code owns the descriptor and does not use it again.
        unsafe { libc::close(bfd) };
        for (_, rem_fd) in fd_iter {
          // SAFETY: this code owns the descriptor and does not use it again.
          unsafe { libc::close(rem_fd) };
        }
        self.buffers.clear();
        return false;
      }
      // SAFETY: a new mapping at an address that the kernel selects. The result is checked.
      let addr = unsafe {
        libc::mmap(ptr::null_mut(), wb.mmap_len, libc::PROT_READ | libc::PROT_WRITE, libc::MAP_SHARED, bfd, 0)
      };
      if addr == libc::MAP_FAILED {
        // SAFETY: this code owns the descriptor and does not use it again.
        unsafe { libc::close(bfd) };
        for (_, rem_fd) in fd_iter {
          // SAFETY: this code owns the descriptor and does not use it again.
          unsafe { libc::close(rem_fd) };
        }
        self.buffers.clear();
        return false;
      }
      self.buffers.push(MappedVisionBuf {
        fd: bfd,
        addr: addr as *mut u8,
        len: wb.len,
        mmap_len: wb.mmap_len,
        width: wb.width,
        height: wb.height,
        stride: wb.stride,
        uv_offset: wb.uv_offset,
        server_id: wb.server_id,
      });
    }

    self.connected = true;
    true
  }

  /// Non-blocking poll for latest frame. Updates `last_idx` if a new frame arrived.
  pub fn poll(&mut self) -> bool {
    if !self.connected && !self.try_connect() {
      return false;
    }
    let now = std::time::Instant::now();
    if let Some(sock) = self.sock.as_mut() {
      let stale =
        self.last_frame_time.map(|t| now.duration_since(t) > std::time::Duration::from_secs(2)).unwrap_or(true);
      let can_check =
        self.last_reopen_check.map(|t| now.duration_since(t) > std::time::Duration::from_secs(1)).unwrap_or(true);
      if stale && can_check {
        self.last_reopen_check = Some(now);
        sock.check_reopen();
      }
    }
    let Some(sock) = self.sock.as_mut() else {
      return false;
    };
    if !sock.recv_into(&mut self.pkt_buf) {
      return false;
    }
    if self.pkt_buf.len() != std::mem::size_of::<VisionIpcPacket>() {
      return false;
    }
    // SAFETY: the length is checked above, and `camerad` writes this struct (`valid` is a C++ `bool`).
    let pkt: VisionIpcPacket = unsafe { ptr::read_unaligned(self.pkt_buf.as_ptr() as *const VisionIpcPacket) };
    if pkt.idx >= self.buffers.len() || self.buffers[pkt.idx].server_id != pkt.server_id {
      self.connected = false;
      self.clear_latest();
      return false;
    }
    if let Some(prev) = self.last_idx {
      if prev != pkt.idx {
        if let Some(b) = self.buffers.get(prev) {
          b.sync_end_from_device();
        }
      }
    }
    self.buffers[pkt.idx].sync_from_device();
    self.last_idx = Some(pkt.idx);
    self.frame_seq = self.frame_seq.wrapping_add(1);
    self.last_extra = pkt.extra;
    self.last_frame_time = Some(now);
    true
  }

  pub fn latest(&self) -> Option<&MappedVisionBuf> {
    self.last_idx.and_then(|i| self.buffers.get(i))
  }
}

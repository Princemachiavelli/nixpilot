//! Pure-Rust implementation of openpilot's lock-free `/dev/shm/msgq_<topic>` ring buffer.
//! Byte-for-byte compatible with `msgq_repo/msgq/msgq.cc` (`NUM_READERS = 25`).

use std::ffi::CString;
use std::io;
use std::ptr;
use std::sync::atomic::{fence, AtomicI64, AtomicU64, Ordering};

pub const NUM_READERS: usize = 25;
pub const SMALL_QUEUE_SIZE: usize = 250 * 1024;
pub const MEDIUM_QUEUE_SIZE: usize = 2 * 1024 * 1024;
pub const BIG_QUEUE_SIZE: usize = 10 * 1024 * 1024;
pub const DEFAULT_QUEUE_SIZE: usize = 1024 * 1024;

#[repr(C)]
struct MsgqHeader {
  num_readers: AtomicU64,
  write_pointer: AtomicU64,
  write_uid: AtomicU64,
  read_pointers: [AtomicU64; NUM_READERS],
  read_valids: [AtomicU64; NUM_READERS],
  read_uids: [AtomicU64; NUM_READERS],
}

#[inline]
fn align8(n: usize) -> usize {
  (n + 7) & !7
}

#[inline]
fn unpack64(v: u64) -> (u32, u32) {
  ((v >> 32) as u32, (v & 0xFFFF_FFFF) as u32)
}

#[inline]
fn pack64(hi: u32, lo: u32) -> u64 {
  ((hi as u64) << 32) | (lo as u64)
}

fn msgq_get_uid() -> u64 {
  let mut rand_hi: u32 = 0;
  if let Ok(mut f) = std::fs::File::open("/dev/urandom") {
    use std::io::Read;
    let mut b = [0u8; 4];
    if f.read_exact(&mut b).is_ok() {
      rand_hi = u32::from_ne_bytes(b);
    }
  }
  // SAFETY: no arguments.
  let tid = unsafe { libc::syscall(libc::SYS_gettid) as u32 };
  ((rand_hi as u64) << 32) | (tid as u64)
}

fn thread_signal(tid: u32) {
  if tid != 0 {
    // SAFETY: no pointers. SIGUSR2 only wakes a reader, as in msgq.
    unsafe {
      libc::syscall(libc::SYS_tkill, tid as libc::c_int, libc::SIGUSR2);
    }
  }
}

extern "C" fn sigusr2_handler(_sig: libc::c_int) {}

fn install_sigusr2() {
  static ONCE: std::sync::Once = std::sync::Once::new();
  // SAFETY: an all-zero `sigaction` is valid, and the handler does nothing.
  ONCE.call_once(|| unsafe {
    let mut sa: libc::sigaction = std::mem::zeroed();
    sa.sa_sigaction = sigusr2_handler as *const () as usize;
    sa.sa_flags = libc::SA_RESTART;
    libc::sigaction(libc::SIGUSR2, &sa, ptr::null_mut());
  });
}

fn shm_path(endpoint: &str) -> String {
  let mut base = String::from("/dev/shm/msgq_");
  if let Ok(prefix) = std::env::var("OPENPILOT_PREFIX") {
    if !prefix.is_empty() {
      base.push_str(&prefix);
      base.push('/');
      let _ = std::fs::create_dir_all(&base);
    }
  }
  base.push_str(endpoint);
  base
}

pub fn queue_size_for(endpoint: &str) -> usize {
  match endpoint {
    "can"
    | "logMessage"
    | "errorLogMessage"
    | "procLog"
    | "modelV2"
    | "narrowRoadEncodeData"
    | "cabinEncodeData"
    | "wideRoadEncodeData"
    | "qNarrowRoadEncodeData" => BIG_QUEUE_SIZE,
    "controlsState" | "sendcan" => MEDIUM_QUEUE_SIZE,
    e if e.starts_with("visionipc_") => DEFAULT_QUEUE_SIZE,
    _ => SMALL_QUEUE_SIZE,
  }
}

struct MappedQueue {
  mmap_ptr: *mut u8,
  mmap_len: usize,
  data_ptr: *mut u8,
  size: usize,
  endpoint: String,
  path: String,
  inode: u64,
}

// SAFETY: the mapping belongs to this value and does not depend on the thread.
unsafe impl Send for MappedQueue {}

impl MappedQueue {
  fn open(endpoint: &str, requested_size: usize) -> io::Result<Self> {
    install_sigusr2();
    let path = shm_path(endpoint);
    let cpath = CString::new(path.as_str()).map_err(|e| io::Error::new(io::ErrorKind::InvalidInput, e))?;
    // SAFETY: the path is a valid C string.
    let fd = unsafe { libc::open(cpath.as_ptr(), libc::O_RDWR | libc::O_CREAT | libc::O_CLOEXEC, 0o664) };
    if fd < 0 {
      return Err(io::Error::last_os_error());
    }
    let hdr_size = std::mem::size_of::<MsgqHeader>();
    // SAFETY: an all-zero value is valid for this C struct.
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    let (existing_len, inode) =
      // SAFETY: `st` is a local variable, and the path or descriptor is valid.
      if unsafe { libc::fstat(fd, &mut st) } == 0 { (st.st_size as usize, st.st_ino as u64) } else { (0, 0) };
    let size = if existing_len > hdr_size {
      existing_len - hdr_size
    } else {
      let target = requested_size + hdr_size;
      // SAFETY: no pointers.
      if unsafe { libc::ftruncate(fd, target as libc::off_t) } < 0 {
        let err = io::Error::last_os_error();
        // SAFETY: this code owns the descriptor and does not use it again.
        unsafe { libc::close(fd) };
        return Err(err);
      }
      requested_size
    };
    let mmap_len = size + hdr_size;
    let ptr =
      // SAFETY: a new mapping at an address that the kernel selects. The result is checked.
      unsafe { libc::mmap(ptr::null_mut(), mmap_len, libc::PROT_READ | libc::PROT_WRITE, libc::MAP_SHARED, fd, 0) };
    // SAFETY: this code owns the descriptor and does not use it again.
    unsafe { libc::close(fd) };
    if ptr == libc::MAP_FAILED {
      return Err(io::Error::last_os_error());
    }
    let mmap_ptr = ptr as *mut u8;
    // SAFETY: the mapping is `size + hdr_size` bytes long.
    let data_ptr = unsafe { mmap_ptr.add(hdr_size) };
    Ok(Self { mmap_ptr, mmap_len, data_ptr, size, endpoint: endpoint.to_string(), path, inode })
  }

  fn inode_changed(&self) -> bool {
    let Ok(cpath) = CString::new(self.path.as_str()) else {
      return false;
    };
    // SAFETY: an all-zero value is valid for this C struct.
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    // SAFETY: `st` is a local variable, and the path or descriptor is valid.
    if unsafe { libc::stat(cpath.as_ptr(), &mut st) } != 0 {
      return true;
    }
    (st.st_ino as u64) != self.inode
  }

  #[inline]
  fn header(&self) -> &MsgqHeader {
    // SAFETY: the mapping starts with the header, is page-aligned, and lives as long as `self`. All fields are atomics.
    unsafe { &*(self.mmap_ptr as *const MsgqHeader) }
  }
}

impl Drop for MappedQueue {
  fn drop(&mut self) {
    if !self.mmap_ptr.is_null() {
      // SAFETY: this is the mapping from `mmap` with its length, and nothing uses it after this.
      unsafe {
        libc::munmap(self.mmap_ptr as *mut libc::c_void, self.mmap_len);
      }
    }
  }
}

pub struct SubSocket {
  q: MappedQueue,
  reader_id: usize,
  read_uid_local: u64,
  conflate: bool,
}

impl SubSocket {
  pub fn new(endpoint: &str, conflate: bool) -> io::Result<Self> {
    let q = MappedQueue::open(endpoint, queue_size_for(endpoint))?;
    let mut s = Self { q, reader_id: 0, read_uid_local: 0, conflate };
    s.init_subscriber();
    Ok(s)
  }

  /// Re-open the backing `/dev/shm/msgq_<topic>` mapping if `comma.service` unlinked and recreated it.
  pub fn check_reopen(&mut self) -> bool {
    if !self.q.inode_changed() {
      return false;
    }
    let ep = self.q.endpoint.clone();
    if let Ok(q) = MappedQueue::open(&ep, queue_size_for(&ep)) {
      self.q = q;
      self.init_subscriber();
      return true;
    }
    false
  }

  fn reset_reader(&self) {
    let hdr = self.q.header();
    let wp = hdr.write_pointer.load(Ordering::SeqCst);
    hdr.read_valids[self.reader_id].store(1, Ordering::SeqCst);
    hdr.read_pointers[self.reader_id].store(wp, Ordering::SeqCst);
  }

  fn init_subscriber(&mut self) {
    let hdr = self.q.header();
    let uid = msgq_get_uid();
    loop {
      let cur = hdr.num_readers.load(Ordering::SeqCst);
      let next = cur + 1;
      if next as usize > NUM_READERS {
        hdr.num_readers.store(0, Ordering::SeqCst);
        for i in 0..NUM_READERS {
          hdr.read_valids[i].store(0, Ordering::SeqCst);
          let old_uid = hdr.read_uids[i].swap(0, Ordering::SeqCst);
          thread_signal((old_uid & 0xFFFF_FFFF) as u32);
        }
        continue;
      }
      if hdr.num_readers.compare_exchange(cur, next, Ordering::SeqCst, Ordering::SeqCst).is_ok() {
        self.reader_id = cur as usize;
        self.read_uid_local = uid;
        hdr.read_valids[self.reader_id].store(0, Ordering::SeqCst);
        hdr.read_pointers[self.reader_id].store(0, Ordering::SeqCst);
        hdr.read_uids[self.reader_id].store(uid, Ordering::SeqCst);
        break;
      }
    }
    self.reset_reader();
  }

  /// Non-blocking receive. Copies latest (if conflate) or next message into `buf`.
  /// Returns `true` if a message was copied.
  pub fn recv_into(&mut self, buf: &mut Vec<u8>) -> bool {
    let mut retries = 0u32;
    loop {
      retries += 1;
      if retries > 16 {
        return false;
      }
      let hdr = self.q.header();
      let id = self.reader_id;
      if hdr.read_uids[id].load(Ordering::SeqCst) != self.read_uid_local {
        self.init_subscriber();
        continue;
      }
      if hdr.read_valids[id].load(Ordering::SeqCst) == 0 {
        self.reset_reader();
        continue;
      }
      let (mut read_cycles, read_ptr) = unpack64(hdr.read_pointers[id].load(Ordering::SeqCst));
      let (_write_cycles, write_ptr) = unpack64(hdr.write_pointer.load(Ordering::SeqCst));
      if read_ptr == write_ptr {
        return false;
      }
      let rp = read_ptr as usize;
      if !rp.is_multiple_of(8) || rp + 8 > self.q.size {
        self.reset_reader();
        continue;
      }
      // SAFETY: `rp + 8 <= size` (checked above).
      let p = unsafe { self.q.data_ptr.add(rp) };
      // SAFETY: `p` is in the mapping and 8-byte aligned (checked above).
      let size = unsafe { (*(p as *const AtomicI64)).load(Ordering::SeqCst) };
      if hdr.read_valids[id].load(Ordering::SeqCst) == 0 {
        self.reset_reader();
        continue;
      }
      if size == -1 {
        read_cycles = read_cycles.wrapping_add(1);
        hdr.read_pointers[id].store(pack64(read_cycles, 0), Ordering::SeqCst);
        continue;
      }
      if size <= 0 || (size as usize) + 8 + (read_ptr as usize) > self.q.size {
        self.reset_reader();
        continue;
      }
      let sz = size as usize;
      let new_read_ptr = align8(read_ptr as usize + 8 + sz) as u32;
      if self.conflate && new_read_ptr != write_ptr {
        hdr.read_pointers[id].store(pack64(read_cycles, new_read_ptr), Ordering::SeqCst);
        continue;
      }
      buf.resize(sz, 0);
      fence(Ordering::SeqCst);
      // SAFETY: `rp + 8 + sz <= size` (checked above), and `buf` has `sz` bytes. A write at the same time clears `read_valids`.
      unsafe {
        ptr::copy_nonoverlapping(p.add(8), buf.as_mut_ptr(), sz);
      }
      fence(Ordering::SeqCst);
      if hdr.read_valids[id].load(Ordering::SeqCst) == 0 {
        self.reset_reader();
        continue;
      }
      hdr.read_pointers[id].store(pack64(read_cycles, new_read_ptr), Ordering::SeqCst);
      return true;
    }
  }
}

pub struct PubSocket {
  q: MappedQueue,
  write_uid_local: u64,
}

impl PubSocket {
  pub fn new(endpoint: &str) -> io::Result<Self> {
    let q = MappedQueue::open(endpoint, queue_size_for(endpoint))?;
    let mut p = Self { q, write_uid_local: 0 };
    p.init_publisher();
    Ok(p)
  }

  pub fn check_reopen(&mut self) -> bool {
    if !self.q.inode_changed() {
      return false;
    }
    let ep = self.q.endpoint.clone();
    if let Ok(q) = MappedQueue::open(&ep, queue_size_for(&ep)) {
      self.q = q;
      self.init_publisher();
      return true;
    }
    false
  }

  fn init_publisher(&mut self) {
    let hdr = self.q.header();
    let uid = msgq_get_uid();
    hdr.write_uid.store(uid, Ordering::SeqCst);
    hdr.num_readers.store(0, Ordering::SeqCst);
    for i in 0..NUM_READERS {
      hdr.read_valids[i].store(0, Ordering::SeqCst);
      hdr.read_uids[i].store(0, Ordering::SeqCst);
    }
    self.write_uid_local = uid;
  }

  pub fn send(&mut self, data: &[u8]) -> io::Result<usize> {
    let hdr = self.q.header();
    if hdr.write_uid.load(Ordering::SeqCst) != self.write_uid_local {
      // Another publisher took over; re-claim cleanly if needed or bail
      return Err(io::Error::from_raw_os_error(libc::EADDRINUSE));
    }
    let total_msg_size = align8(data.len() + 8);
    if 3 * total_msg_size > self.q.size {
      return Err(io::Error::new(io::ErrorKind::InvalidInput, "message too large"));
    }
    let num_readers = (hdr.num_readers.load(Ordering::SeqCst) as usize).min(NUM_READERS);
    let (mut write_cycles, mut write_ptr) = unpack64(hdr.write_pointer.load(Ordering::SeqCst));
    if !(write_ptr as usize).is_multiple_of(8) || (write_ptr as usize) + 8 > self.q.size {
      write_ptr = 0;
      write_cycles = write_cycles.wrapping_add(1);
      hdr.write_pointer.store(pack64(write_cycles, write_ptr), Ordering::SeqCst);
    }
    // SAFETY: `write_ptr + 8 <= size` (checked above).
    let mut p = unsafe { self.q.data_ptr.add(write_ptr as usize) };

    let remaining = self.q.size as isize - write_ptr as isize - total_msg_size as isize - 8;
    if remaining <= 0 {
      // SAFETY: `write_ptr + 8 <= size`, and `write_ptr` is a multiple of 8 (checked above).
      unsafe {
        (*(p as *const AtomicI64)).store(-1, Ordering::SeqCst);
      }
      for i in 0..num_readers {
        let (rc, rp) = unpack64(hdr.read_pointers[i].load(Ordering::SeqCst));
        if rp > write_ptr && rc != write_cycles {
          hdr.read_valids[i].store(0, Ordering::SeqCst);
        }
      }
      write_ptr = 0;
      write_cycles = write_cycles.wrapping_add(1);
      hdr.write_pointer.store(pack64(write_cycles, write_ptr), Ordering::SeqCst);
      p = self.q.data_ptr;
    }

    let start = write_ptr as usize;
    let end = align8(start + 8 + data.len());
    for i in 0..num_readers {
      let (rc, rp) = unpack64(hdr.read_pointers[i].load(Ordering::SeqCst));
      if (rp as usize) >= start && (rp as usize) < end && rc != write_cycles {
        hdr.read_valids[i].store(0, Ordering::SeqCst);
      }
    }

    // SAFETY: the message fits after `p`: `remaining > 0`, or `p` is the start and the message is less than a third of the queue.
    unsafe {
      (*(p as *const AtomicI64)).store(data.len() as i64, Ordering::SeqCst);
      ptr::copy_nonoverlapping(data.as_ptr(), p.add(8), data.len());
    }
    fence(Ordering::SeqCst);
    let new_ptr = align8(write_ptr as usize + 8 + data.len()) as u32;
    hdr.write_pointer.store(pack64(write_cycles, new_ptr), Ordering::SeqCst);

    for i in 0..num_readers {
      let ruid = hdr.read_uids[i].load(Ordering::SeqCst);
      thread_signal((ruid & 0xFFFF_FFFF) as u32);
    }
    Ok(data.len())
  }
}

#[cfg(test)]
mod tests {
  use super::*;
  #[test]
  fn roundtrip_pub_sub() {
    let ep = format!("nixpilot_ui_test_{}", std::process::id());
    let mut pub_s = PubSocket::new(&ep).unwrap();
    let mut sub_s = SubSocket::new(&ep, true).unwrap();
    pub_s.send(b"hello1").unwrap();
    pub_s.send(b"hello2").unwrap();
    let mut buf = Vec::new();
    assert!(sub_s.recv_into(&mut buf));
    assert_eq!(&buf, b"hello2");
    assert!(!sub_s.recv_into(&mut buf));
    let _ = std::fs::remove_file(shm_path(&ep));
  }

  #[test]
  fn reopen_after_unlink() {
    let ep = format!("nixpilot_ui_reopen_{}", std::process::id());
    let mut pub1 = PubSocket::new(&ep).unwrap();
    let mut sub = SubSocket::new(&ep, true).unwrap();
    pub1.send(b"before").unwrap();
    let mut buf = Vec::new();
    assert!(sub.recv_into(&mut buf));
    assert_eq!(&buf, b"before");

    // Simulate `comma.service` restart unlinking and recreating `/dev/shm/msgq_*`
    let _ = std::fs::remove_file(shm_path(&ep));
    let mut pub2 = PubSocket::new(&ep).unwrap();
    assert!(sub.check_reopen());
    pub2.send(b"after").unwrap();
    assert!(sub.recv_into(&mut buf));
    assert_eq!(&buf, b"after");
    let _ = std::fs::remove_file(shm_path(&ep));
  }
}

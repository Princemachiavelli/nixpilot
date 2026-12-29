pub use nixpilot_cereal::{car_capnp, custom_capnp, deprecated_capnp, log_capnp};

mod bg_params;
mod canvas;
mod display;
mod headless;
mod input;
mod msgq;
mod network;
mod onroad;
mod params;
mod screens;
mod state;
mod visionipc;
mod widgets;

use crate::canvas::{Assets, Canvas};
use crate::display::DrmDisplay;
use crate::input::{TouchEvent, TouchInput};
use crate::screens::App;
use crate::state::UiState;
use std::os::unix::net::UnixDatagram;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

static STOP_FLAG: AtomicBool = AtomicBool::new(false);
static SNAPSHOT_FLAG: AtomicBool = AtomicBool::new(false);

extern "C" fn handle_term(_sig: libc::c_int) {
  STOP_FLAG.store(true, Ordering::Relaxed);
}

extern "C" fn handle_usr1(_sig: libc::c_int) {
  SNAPSHOT_FLAG.store(true, Ordering::Relaxed);
}

fn pin_core5_rt() {
  // SAFETY: plain libc calls with pointers to local variables. The stack writes stay in `stack_touch`.
  unsafe {
    let mut set: libc::cpu_set_t = std::mem::zeroed();
    libc::CPU_ZERO(&mut set);
    libc::CPU_SET(5, &mut set);
    let _ = libc::sched_setaffinity(0, std::mem::size_of::<libc::cpu_set_t>(), &set);

    // RT 40: isolated on Gold Core 5, strictly below all driving/vision RT priorities (51-55).
    let param = libc::sched_param { sched_priority: 40 };
    let _ = libc::sched_setscheduler(0, libc::SCHED_FIFO | libc::SCHED_RESET_ON_FORK, &param);

    if std::env::var("NIXPILOT_RT_MEMLOCK").as_deref() == Ok("1") {
      // Suppress glibc mmap/trim churn (prevents mmap_lock + cross-core TLB shootdowns) and prefault stack.
      // Do NOT call mlockall here: pinning Mesa/EGL/DRM buffers unevictable on a 3.6 GB no-swap board
      // starves page cache and trips openpilot's 90% Low Memory Alert.
      #[cfg(target_env = "gnu")]
      {
        extern "C" {
          fn mallopt(param: libc::c_int, value: libc::c_int) -> libc::c_int;
        }
        const M_TRIM_THRESHOLD: libc::c_int = -1;
        const M_TOP_PAD: libc::c_int = -2;
        const M_MMAP_THRESHOLD: libc::c_int = -3;
        let _ = mallopt(M_TRIM_THRESHOLD, -1);
        let _ = mallopt(M_TOP_PAD, 1024 * 1024);
        let _ = mallopt(M_MMAP_THRESHOLD, 256 * 1024);
      }
      let mut stack_touch = [0u8; 128 * 1024];
      for i in (0..stack_touch.len()).step_by(4096) {
        std::ptr::write_volatile(&mut stack_touch[i], 0);
      }
    }
  }
}

fn sd_notify(msg: &str) {
  let Ok(path) = std::env::var("NOTIFY_SOCKET") else {
    return;
  };
  if path.is_empty() {
    return;
  }
  let Ok(sock) = UnixDatagram::unbound() else {
    return;
  };
  if let Some(rest) = path.strip_prefix('@') {
    // SAFETY: an all-zero value is valid for this C struct.
    let mut addr: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    addr.sun_family = libc::AF_UNIX as libc::sa_family_t;
    let bytes = rest.as_bytes();
    if bytes.len() + 1 < addr.sun_path.len() {
      addr.sun_path[0] = 0;
      for (i, &b) in bytes.iter().enumerate() {
        addr.sun_path[i + 1] = b as libc::c_char;
      }
      let len = (std::mem::size_of::<libc::sa_family_t>() + 1 + bytes.len()) as libc::socklen_t;
      // SAFETY: `addr` and `msg` are valid for the lengths given, and `sock` is open.
      unsafe {
        use std::os::unix::io::AsRawFd;
        libc::sendto(
          sock.as_raw_fd(),
          msg.as_ptr() as *const libc::c_void,
          msg.len(),
          0,
          &addr as *const libc::sockaddr_un as *const libc::sockaddr,
          len,
        );
      }
    }
  } else {
    let _ = sock.send_to(msg.as_bytes(), &path);
  }
}

fn run_headless_dump(out_dir: &str) {
  let dir = PathBuf::from(out_dir);
  let _ = std::fs::create_dir_all(&dir);
  let mut assets = Assets::new(Assets::resolve_assets_dir());
  let mut canvas = Canvas::new();
  let mut st = UiState::new(10.0);
  st.awake = true;
  st.show_debug_info = false;
  let mut app = App::new(0.0);

  let views = ["home", "onroad", "settings", "profiles", "driving", "network", "developer", "keyboard", "confirm"];
  for v in views {
    app.open_screen_for_demo(v, 10.0);
    app.render(&mut canvas, &mut assets, &st, 1.0 / 60.0);
    let path = dir.join(format!("{}.png", v));
    if let Err(e) = canvas.save_png(&path) {
      eprintln!("nixpilot-ui: failed saving {}: {}", path.display(), e);
    } else {
      println!("rendered {}", path.display());
    }
  }
}

fn main() {
  let args: Vec<String> = std::env::args().collect();
  if args.len() >= 3 && args[1] == "--dump-png" {
    run_headless_dump(&args[2]);
    return;
  }
  if args.len() >= 4 && args[1] == "--render-frame" {
    if let Err(e) = headless::run_render_frame(&args[2], &args[3]) {
      eprintln!("nixpilot-ui: {}", e);
      std::process::exit(1);
    }
    return;
  }
  if args.len() >= 3 && args[1] == "--project-json" {
    if let Err(e) = headless::run_project_json(&args[2]) {
      eprintln!("nixpilot-ui: {}", e);
      std::process::exit(1);
    }
    return;
  }

  let t_boot = Instant::now();
  pin_core5_rt();

  // SAFETY: the handlers only store to atomics, which is safe in a signal handler.
  unsafe {
    libc::signal(libc::SIGINT, handle_term as *const () as libc::sighandler_t);
    libc::signal(libc::SIGTERM, handle_term as *const () as libc::sighandler_t);
    libc::signal(libc::SIGUSR1, handle_usr1 as *const () as libc::sighandler_t);
  }

  let mut display = match DrmDisplay::open() {
    Ok(d) => d,
    Err(e) => {
      eprintln!("nixpilot-ui: DRM init failed: {}", e);
      std::process::exit(1);
    }
  };
  let mut touch = TouchInput::open(display.canonical_zero);
  let mut assets = Assets::new(Assets::resolve_assets_dir());
  let mut canvas = Canvas::new();

  let start = Instant::now();
  let mut st = UiState::new(0.0);
  let mut app = App::new(0.0);

  // Render first frame immediately before notifying READY=1 so display is live on handoff!
  app.render(&mut canvas, &mut assets, &st, 1.0 / 60.0);
  display.present(canvas.data());
  eprintln!("nixpilot-ui: first frame presented in {:.1} ms", t_boot.elapsed().as_secs_f64() * 1000.0);
  sd_notify("READY=1");

  let mut last_frame = Instant::now();
  let mut last_wd = Instant::now();
  let mut events: Vec<TouchEvent> = Vec::with_capacity(16);

  while !STOP_FLAG.load(Ordering::Relaxed) {
    let frame_start = Instant::now();
    let now = start.elapsed().as_secs_f64();
    let dt = frame_start.duration_since(last_frame).as_secs_f32().clamp(0.001, 0.1);
    last_frame = frame_start;

    if frame_start.duration_since(last_wd) >= Duration::from_secs(5) {
      sd_notify("WATCHDOG=1");
      last_wd = frame_start;
      // Re-pin Core 5 after waking from parked powersave (kernel clears affinity when CPU 5 offlines).
      // SAFETY: no arguments.
      if st.awake && unsafe { libc::sched_getcpu() } != 5 {
        pin_core5_rt();
      }
    }

    touch.poll(now, &mut events);
    let active_pts = touch.active_positions();
    st.update(now, dt);
    app.update(&mut st, &events, active_pts, dt);

    if st.awake {
      app.render(&mut canvas, &mut assets, &st, dt);
      let cpu_ms = frame_start.elapsed().as_secs_f64() * 1000.0;
      if SNAPSHOT_FLAG.swap(false, Ordering::Relaxed) {
        let _ = canvas.save_png_atomic_nofollow(std::path::Path::new("/tmp/nixpilot-ui-snapshot.png"));
      }
      display.present(canvas.data());
      let frame_ms = frame_start.elapsed().as_secs_f64() * 1000.0;
      st.publish_ui_debug(cpu_ms, frame_ms);
    } else {
      if SNAPSHOT_FLAG.swap(false, Ordering::Relaxed) {
        app.render(&mut canvas, &mut assets, &st, dt);
        let _ = canvas.save_png_atomic_nofollow(std::path::Path::new("/tmp/nixpilot-ui-snapshot.png"));
      }
      std::thread::sleep(Duration::from_millis(100));
    }
  }
}

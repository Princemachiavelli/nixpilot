//! Exact `mici` motion filters (`FirstOrderFilter`, `BounceFilter`, `StatusFade`),
//! inertial/snap `Scroller`, swipe-down `NavWidget` chrome, `BigButton` / `BigToggle` /
//! `BigCircleButton` / `GreyBigButton`, shimmer `BigSlider`, and 4-layer fisheye `MiciKeyboard`.

use crate::canvas::{AlignH, AlignV, Assets, Canvas, FontWeight, RectF, Rgba};
use crate::display::{LOGICAL_H, LOGICAL_W};
use crate::input::TouchEvent;
use crate::state::UiStatus;

pub const PRESSED_SCALE: f32 = 1.07;

#[derive(Clone, Debug)]
pub struct FirstOrderFilter {
  pub x: f32,
  rc: f32,
  pub initialized: bool,
}

impl FirstOrderFilter {
  pub fn new(x0: f32, rc: f32, initialized: bool) -> Self {
    Self { x: x0, rc, initialized }
  }

  pub fn update(&mut self, target: f32, dt: f32) -> f32 {
    if !self.initialized {
      self.x = target;
      self.initialized = true;
    } else {
      let alpha = (dt / (self.rc + dt)).clamp(0.0, 1.0);
      self.x += alpha * (target - self.x);
    }
    self.x
  }
}

/// Critically/slightly underdamped spring filter matching `common/filter_simple.py::BounceFilter`.
#[derive(Clone, Debug)]
pub struct BounceFilter {
  pub x: f32,
  pub v: f32,
  rc: f32,
}

impl BounceFilter {
  pub fn new(x0: f32, rc: f32) -> Self {
    Self { x: x0, v: 0.0, rc }
  }

  pub fn set(&mut self, val: f32) {
    self.x = val;
    self.v = 0.0;
  }

  pub fn update(&mut self, target: f32, dt: f32) -> f32 {
    let dt = dt.clamp(0.001, 0.05);
    let omega = 1.0 / self.rc.max(0.01);
    let zeta = 0.72;
    let a = omega * omega * (target - self.x) - 2.0 * zeta * omega * self.v;
    self.v += a * dt;
    self.x += self.v * dt;
    self.x
  }
}

#[derive(Clone, Debug)]
pub struct StatusFade {
  w_dis: FirstOrderFilter,
  w_eng: FirstOrderFilter,
  w_ovr: FirstOrderFilter,
}

impl StatusFade {
  pub fn new(rc: f32) -> Self {
    Self {
      w_dis: FirstOrderFilter::new(1.0, rc, true),
      w_eng: FirstOrderFilter::new(0.0, rc, true),
      w_ovr: FirstOrderFilter::new(0.0, rc, true),
    }
  }

  pub fn update(&mut self, status: UiStatus, dt: f32) {
    self.w_dis.update(if status == UiStatus::Disengaged { 1.0 } else { 0.0 }, dt);
    self.w_eng.update(if status == UiStatus::Engaged { 1.0 } else { 0.0 }, dt);
    self.w_ovr.update(if status == UiStatus::Override { 1.0 } else { 0.0 }, dt);
  }

  pub fn weight(&self, s: UiStatus) -> f32 {
    match s {
      UiStatus::Disengaged => self.w_dis.x,
      UiStatus::Engaged => self.w_eng.x,
      UiStatus::Override => self.w_ovr.x,
    }
  }

  pub fn color(&self, dis: Rgba, eng: Rgba, ovr: Rgba) -> Rgba {
    let wd = self.w_dis.x;
    let we = self.w_eng.x;
    let wo = self.w_ovr.x;
    let sum = (wd + we + wo).max(1e-4);
    let mix = |a: u8, b: u8, c: u8| -> u8 {
      ((a as f32 * wd + b as f32 * we + c as f32 * wo) / sum).round().clamp(0.0, 255.0) as u8
    };
    Rgba::new(
      mix(dis.r, eng.r, ovr.r),
      mix(dis.g, eng.g, ovr.g),
      mix(dis.b, eng.b, ovr.b),
      mix(dis.a, eng.a, ovr.a),
    )
  }
}

const FLING_VELOCITY_SAMPLES: usize = 6;
const VELOCITY_BUF_CAP: usize = 12;
const REJECT_DECELERATION_FACTOR: f32 = 3.0;
const MIN_VELOCITY: f32 = 10.0;
const LOW_SPEED_CUTOFF: f32 = 180.0; // MIN_VELOCITY_FOR_CLICKING * 1.5 (scroll_panel2.py)
const MAX_FLING_SPEED: f32 = 2400.0;
const AUTO_SCROLL_TC: f32 = 0.18;
const BOUNCE_RETURN_RATE: f32 = 10.0;
const SNAP_RATE: f32 = 6.3;

/// Least-squares linear regression slope through recent `(t, pos)` samples (matches `scroll_panel2.py::fit_velocity`).
fn fit_velocity(samples: &[(f64, f32)]) -> f32 {
  if samples.len() < 2 {
    return 0.0;
  }
  let n = samples.len() as f64;
  let mean_t = samples.iter().map(|(t, _)| *t).sum::<f64>() / n;
  let mean_p = samples.iter().map(|(_, p)| *p as f64).sum::<f64>() / n;
  let mut var_t = 0.0;
  let mut cov = 0.0;
  for &(t, p) in samples {
    let dt = t - mean_t;
    var_t += dt * dt;
    cov += dt * (p as f64 - mean_p);
  }
  if var_t < 1e-9 {
    return 0.0;
  }
  (cov / var_t) as f32
}

/// Horizontal inertial scroller with `scroll_panel2.py` regression fling, dirty-lift rejection,
/// optional page-snapping, and edge bounce.
#[derive(Clone, Debug)]
pub struct HScroller {
  pub offset: f32,
  pub target_offset: Option<f32>,
  pub velocity: f32,
  pub content_w: f32,
  pub dragging: bool,
  pub dragged_dist: f32,
  drag_start_offset: f32,
  last_x: f32,
  last_t: f64,
  pos_samples: Vec<(f64, f32)>,
  dx_samples: Vec<f32>,
  pub snap_page_w: Option<f32>,
  pub show_indicator: bool,
}

impl HScroller {
  pub fn new(snap_page_w: Option<f32>, show_indicator: bool) -> Self {
    Self {
      offset: 0.0,
      target_offset: None,
      velocity: 0.0,
      content_w: LOGICAL_W as f32,
      dragging: false,
      dragged_dist: 0.0,
      drag_start_offset: 0.0,
      last_x: 0.0,
      last_t: 0.0,
      pos_samples: Vec::with_capacity(FLING_VELOCITY_SAMPLES),
      dx_samples: Vec::with_capacity(VELOCITY_BUF_CAP),
      snap_page_w,
      show_indicator,
    }
  }

  pub fn max_offset(&self) -> f32 {
    (self.content_w - LOGICAL_W as f32).max(0.0)
  }

  pub fn scroll_to(&mut self, pos: f32, smooth: bool) {
    let clamped = pos.clamp(0.0, self.max_offset());
    if smooth {
      self.target_offset = Some(clamped);
      self.velocity = 0.0;
    } else {
      self.offset = clamped;
      self.target_offset = None;
      self.velocity = 0.0;
    }
  }

  pub fn handle_touch(&mut self, ev: &TouchEvent, enabled: bool) -> bool {
    if !enabled || ev.slot != 0 {
      return false;
    }
    if ev.pressed {
      self.dragging = true;
      self.dragged_dist = 0.0;
      self.drag_start_offset = self.offset;
      self.last_x = ev.x;
      self.last_t = ev.hw_t;
      self.velocity = 0.0;
      self.target_offset = None;
      self.pos_samples.clear();
      self.dx_samples.clear();
      self.pos_samples.push((ev.hw_t, ev.x));
    } else if ev.down && self.dragging {
      let dx = ev.x - self.last_x;
      self.dragged_dist += dx.abs();
      let max_o = self.max_offset();
      let over = self.offset < 0.0 || self.offset > max_o;
      self.offset -= if over { dx * 0.25 } else { dx };
      if self.dx_samples.len() >= VELOCITY_BUF_CAP {
        self.dx_samples.remove(0);
      }
      self.dx_samples.push(dx);
      if self.pos_samples.len() >= FLING_VELOCITY_SAMPLES {
        self.pos_samples.remove(0);
      }
      self.pos_samples.push((ev.hw_t, ev.x));
      self.last_x = ev.x;
      self.last_t = ev.hw_t;
    } else if ev.released && self.dragging {
      self.dragging = false;
      // Reject high deceleration (swipe -> stop finger -> lift, or dirty lift spike)
      let mut high_decel = false;
      if self.dx_samples.len() > 2 {
        let half = (self.dx_samples.len() / 2).max(1);
        let (max_idx, max_abs) = self.dx_samples[..half]
          .iter()
          .enumerate()
          .fold((0usize, 0.0f32), |(bi, bv), (i, &v)| {
            let a = v.abs();
            if a > bv { (i, a) } else { (bi, bv) }
          });
        let (min_idx, min_abs) = self
          .dx_samples
          .iter()
          .enumerate()
          .fold((0usize, f32::MAX), |(bi, bv), (i, &v)| {
            let a = v.abs();
            if a < bv { (i, a) } else { (bi, bv) }
          });
        if min_abs * REJECT_DECELERATION_FACTOR < max_abs && max_idx < min_idx {
          high_decel = true;
        }
      }

      // Negate finger velocity because scrolling right moves offset positive while finger moves left (-x)
      let v = (-fit_velocity(&self.pos_samples)).clamp(-MAX_FLING_SPEED, MAX_FLING_SPEED);
      let low_speed = v.abs() <= LOW_SPEED_CUTOFF;
      self.velocity = if high_decel || low_speed { 0.0 } else { v };
      self.pos_samples.clear();
      self.dx_samples.clear();

      if let Some(pw) = self.snap_page_w {
        let max_page = (self.max_offset() / pw).round().max(0.0);
        let start_page = (self.drag_start_offset / pw).round().clamp(0.0, max_page);
        let delta = self.offset - start_page * pw;
        let target_page = if delta > pw * 0.2 || self.velocity > 260.0 {
          (start_page + 1.0).min(max_page)
        } else if delta < -pw * 0.2 || self.velocity < -260.0 {
          (start_page - 1.0).max(0.0)
        } else {
          start_page
        };
        self.target_offset = Some((target_page * pw).clamp(0.0, self.max_offset()));
        self.velocity = 0.0;
      }
    }
    self.dragged_dist > 12.0
  }

  pub fn update(&mut self, dt: f32) {
    let max_o = self.max_offset();
    if let Some(tgt) = self.target_offset {
      let diff = tgt - self.offset;
      if diff.abs() < 1.0 {
        self.offset = tgt;
        self.target_offset = None;
      } else {
        let factor = 1.0 - (-SNAP_RATE * dt).exp();
        self.offset += diff * factor;
      }
      return;
    }
    if !self.dragging {
      // Self-healing invariant for paged scrollers (e.g. Home <-> Onroad): never stay stranded
      // between pages if a gesture was interrupted.
      if let Some(pw) = self.snap_page_w {
        let nearest = ((self.offset / pw).round() * pw).clamp(0.0, max_o);
        if (self.offset - nearest).abs() > 1.0 {
          self.target_offset = Some(nearest);
          self.velocity = 0.0;
          return;
        }
      }
      let out_of_bounds = self.offset < 0.0 || self.offset > max_o;
      if out_of_bounds {
        let target = self.offset.clamp(0.0, max_o);
        let factor = 1.0 - (-BOUNCE_RETURN_RATE * dt).exp();
        let dist = target - self.offset;
        self.offset += dist * factor;
        self.velocity *= 1.0 - factor;
        if dist.abs() < 1.0 && self.velocity.abs() < MIN_VELOCITY {
          self.offset = target;
          self.velocity = 0.0;
        }
      } else if self.velocity.abs() > MIN_VELOCITY {
        self.offset += self.velocity * dt;
        let alpha = 1.0 - (dt / (AUTO_SCROLL_TC + dt));
        self.velocity *= alpha;
      } else {
        self.velocity = 0.0;
      }
    }
  }

  pub fn draw_indicator(&self, canvas: &mut Canvas, y_offset: f32) {
    if !self.show_indicator || self.content_w <= LOGICAL_W as f32 + 2.0 {
      return;
    }
    let track_w = 140.0;
    let track_x = (LOGICAL_W as f32 - track_w) * 0.5;
    let track_y = LOGICAL_H as f32 - 8.0 + y_offset;
    canvas.fill_rounded_rect(RectF::new(track_x, track_y, track_w, 4.0), 2.0, Rgba::new(255, 255, 255, 45));
    let ratio = (LOGICAL_W as f32 / self.content_w).clamp(0.15, 1.0);
    let thumb_w = track_w * ratio;
    let frac = (self.offset / self.max_offset().max(1.0)).clamp(0.0, 1.0);
    let thumb_x = track_x + frac * (track_w - thumb_w);
    canvas.fill_rounded_rect(RectF::new(thumb_x, track_y, thumb_w, 4.0), 2.0, Rgba::new(255, 255, 255, 180));
  }
}

/// Top pill & swipe-down-to-dismiss gesture matching `system/ui/widgets/nav_widget.py`.
#[derive(Clone, Debug)]
pub struct NavChrome {
  pub y_filter: BounceFilter,
  pub shown_at: f64,
  pub dragging_down: bool,
  pub drag_start_x: f32,
  pub drag_start_y: f32,
  pub drag_dy: f32,
  pub dismissing: bool,
}

impl NavChrome {
  pub fn new(now: f64) -> Self {
    Self {
      y_filter: BounceFilter::new(LOGICAL_H as f32, 0.085),
      shown_at: now,
      dragging_down: false,
      drag_start_x: 0.0,
      drag_start_y: 0.0,
      drag_dy: 0.0,
      dismissing: false,
    }
  }

  pub fn handle_touch(&mut self, ev: &TouchEvent) -> bool {
    if ev.slot != 0 || self.dismissing {
      return false;
    }
    if ev.pressed {
      self.drag_start_x = ev.x;
      self.drag_start_y = ev.y;
      self.drag_dy = 0.0;
      self.dragging_down = false;
    } else if ev.down {
      let dx = ev.x - self.drag_start_x;
      let dy = ev.y - self.drag_start_y;
      if !self.dragging_down && self.drag_start_y < LOGICAL_H as f32 * 0.65 && dy > 22.0 && dx.abs() < 45.0 {
        self.dragging_down = true;
      }
      if self.dragging_down {
        self.drag_dy = dy.max(0.0);
        return true;
      }
    } else if ev.released {
      if self.dragging_down {
        let should_dismiss = self.drag_dy > 75.0;
        self.dragging_down = false;
        if should_dismiss {
          self.dismissing = true;
        }
        self.drag_dy = 0.0;
        return true;
      }
    }
    false
  }

  /// Returns `true` once dismiss animation has finished and screen should be popped.
  pub fn update(&mut self, dt: f32) -> bool {
    if self.dismissing {
      self.y_filter.update(LOGICAL_H as f32 + 20.0, dt);
      return self.y_filter.x >= LOGICAL_H as f32 - 2.0;
    }
    if self.dragging_down {
      self.y_filter.set(self.drag_dy);
    } else {
      self.y_filter.update(0.0, dt);
    }
    false
  }

  pub fn draw_handle(&self, canvas: &mut Canvas, now: f64) {
    let age = (now - self.shown_at) as f32;
    let alpha = if self.dragging_down {
      0.85
    } else if age < 2.0 {
      0.75
    } else {
      (0.75 * (1.0 - ((age - 2.0) / 0.5).clamp(0.0, 1.0))).max(0.2)
    };
    let y = self.y_filter.x + 8.0;
    canvas.fill_rounded_rect(
      RectF::new((LOGICAL_W as f32 - 205.0) * 0.5, y, 205.0, 8.0),
      4.0,
      Rgba::WHITE.with_alpha(alpha),
    );
  }
}

/// Visual rendering helpers for standard `mici` buttons.
pub fn draw_big_button(
  canvas: &mut Canvas,
  assets: &mut Assets,
  rect: RectF,
  title: &str,
  subtitle: &str,
  icon_rel: Option<(&str, u32, u32)>,
  pressed: bool,
  enabled: bool,
  toggle_state: Option<bool>,
  grey_card: bool,
) {
  let scale = if pressed && enabled { PRESSED_SCALE } else { 1.0 };
  let bx = rect.x + rect.w * (1.0 - scale) * 0.5;
  let by = rect.y + rect.h * (1.0 - scale) * 0.5;

  if grey_card {
    canvas.fill_rounded_rect(
      RectF::new(bx, by, rect.w * scale, rect.h * scale),
      32.0,
      Rgba::new(40, 40, 44, 240),
    );
    canvas.stroke_rounded_rect(
      RectF::new(bx, by, rect.w * scale, rect.h * scale),
      32.0,
      2.0,
      Rgba::new(90, 90, 98, 120),
    );
  } else {
    let bg = if !enabled {
      "icons_mici/buttons/button_rectangle_disabled.png"
    } else if pressed {
      "icons_mici/buttons/button_rectangle_pressed.png"
    } else {
      "icons_mici/buttons/button_rectangle.png"
    };
    canvas.draw_icon_scaled(assets, bg, bx, by, rect.w as u32, rect.h as u32, scale, 1.0);
  }

  let pad_x = 34.0;
  let pad_y = 22.0;
  let fg = if enabled { Rgba::LABEL } else { Rgba::WHITE.with_alpha(0.35) };

  // Right-side icon or toggle dot
  let mut right_reserve = 0.0f32;
  if let Some(checked) = toggle_state {
    let dot = if checked {
      "icons_mici/buttons/toggle_dot_enabled.png"
    } else {
      "icons_mici/buttons/toggle_dot_disabled.png"
    };
    canvas.draw_icon(assets, dot, rect.x + rect.w - 84.0, by + 18.0, 66, 66, 1.0);
    right_reserve = 72.0;
  } else if let Some((rel, iw, ih)) = icon_rel {
    let ix = rect.x + rect.w - pad_x - iw as f32;
    let iy = by + 22.0;
    canvas.draw_icon(assets, rel, ix, iy, iw, ih, if enabled { 0.92 } else { 0.35 });
    right_reserve = iw as f32 + 12.0;
  }

  let title_fs = if grey_card {
    34.0
  } else if title.len() <= 16 {
    46.0
  } else {
    38.0
  };

  if !subtitle.is_empty() {
    let title_w = (rect.w - pad_x * 2.0 - right_reserve).max(80.0);
    canvas.draw_text_box(
      assets,
      RectF::new(rect.x + pad_x, by + pad_y, title_w, 72.0),
      title,
      FontWeight::Bold,
      title_fs,
      fg,
      AlignH::Left,
      AlignV::Top,
      true,
      0.92,
      0.0,
      false,
    );
    let sub_fs = if grey_card { 28.0 } else { 32.0 };
    let sub_y = if grey_card { by + 64.0 } else { by + rect.h - pad_y - 56.0 };
    let sub_h = if grey_card { rect.h - 76.0 } else { 56.0 };
    canvas.draw_text_box(
      assets,
      RectF::new(rect.x + pad_x, sub_y, rect.w - pad_x * 2.0, sub_h),
      subtitle,
      FontWeight::Roman,
      sub_fs,
      Rgba::GREY.with_alpha(if enabled { 1.0 } else { 0.4 }),
      AlignH::Left,
      if grey_card { AlignV::Top } else { AlignV::Bottom },
      true,
      1.05,
      0.0,
      false,
    );
  } else {
    let title_w = (rect.w - pad_x * 2.0 - right_reserve * 0.5).max(80.0);
    canvas.draw_text_box(
      assets,
      RectF::new(rect.x + pad_x, by + pad_y, title_w, rect.h - pad_y * 2.0),
      title,
      FontWeight::Bold,
      title_fs,
      fg,
      AlignH::Left,
      AlignV::Bottom,
      true,
      0.92,
      0.0,
      false,
    );
  }
}

pub fn draw_big_circle_button(
  canvas: &mut Canvas,
  assets: &mut Assets,
  rect: RectF,
  icon_rel: &str,
  iw: u32,
  ih: u32,
  pressed: bool,
  enabled: bool,
  red: bool,
  toggle_state: Option<bool>,
) {
  let scale = if pressed && enabled { PRESSED_SCALE } else { 1.0 };
  let bx = rect.x + rect.w * (1.0 - scale) * 0.5;
  let by = rect.y + rect.h * (1.0 - scale) * 0.5;
  let bg = if !enabled {
    "icons_mici/buttons/button_circle_disabled.png"
  } else if red {
    if pressed {
      "icons_mici/buttons/button_circle_red_pressed.png"
    } else {
      "icons_mici/buttons/button_circle_red.png"
    }
  } else if pressed {
    "icons_mici/buttons/button_circle_pressed.png"
  } else {
    "icons_mici/buttons/button_circle.png"
  };
  canvas.draw_icon_scaled(assets, bg, bx, by, 180, 180, scale, 1.0);
  let y_off = if toggle_state.is_some() { 14.0 } else { 0.0 };
  canvas.draw_icon(
    assets,
    icon_rel,
    rect.x + (rect.w - iw as f32) * 0.5,
    by + (rect.h - ih as f32) * 0.5 + y_off,
    iw,
    ih,
    if enabled { 0.92 } else { 0.35 },
  );
  if let Some(checked) = toggle_state {
    let dot = if checked {
      "icons_mici/buttons/toggle_dot_enabled.png"
    } else {
      "icons_mici/buttons/toggle_dot_disabled.png"
    };
    canvas.draw_icon(assets, dot, rect.x + (rect.w - 66.0) * 0.5, by + 6.0, 66, 66, 1.0);
  }
}

/// Slide-left-to-confirm bar (`BigConfirmationDialog` / `RedBigSlider`).
#[derive(Clone, Debug)]
pub struct ConfirmSlider {
  pub title: String,
  pub icon_rel: String,
  pub red: bool,
  pub progress: f32, // 0.0 (right rest) -> 1.0 (slid left = confirmed)
  pub dragging: bool,
  drag_start_x: f32,
  pub confirmed: bool,
}

impl ConfirmSlider {
  pub fn new(title: String, icon_rel: String, red: bool) -> Self {
    Self {
      title,
      icon_rel,
      red,
      progress: 0.0,
      dragging: false,
      drag_start_x: 0.0,
      confirmed: false,
    }
  }

  pub fn handle_touch(&mut self, ev: &TouchEvent) -> bool {
    if ev.slot != 0 || self.confirmed {
      return false;
    }
    let track_span = 330.0f32;
    if ev.pressed && ev.y > 40.0 {
      self.dragging = true;
      self.drag_start_x = ev.x;
      return true;
    } else if ev.down && self.dragging {
      let dx = self.drag_start_x - ev.x; // slide left
      self.progress = (dx / track_span).clamp(0.0, 1.0);
      return true;
    } else if ev.released && self.dragging {
      self.dragging = false;
      if self.progress >= 0.78 {
        self.progress = 1.0;
        self.confirmed = true;
      } else {
        self.progress = 0.0;
      }
      return true;
    }
    false
  }

  pub fn render(&self, canvas: &mut Canvas, assets: &mut Assets, y_off: f32, now: f64) {
    let rect = RectF::new(16.0, 46.0 + y_off, LOGICAL_W as f32 - 32.0, 168.0);
    let bg = if self.red {
      Rgba::new(175, 22, 28, 240)
    } else {
      Rgba::new(42, 44, 52, 245)
    };
    canvas.fill_rounded_rect(rect, 84.0, bg);
    canvas.stroke_rounded_rect(
      rect,
      84.0,
      2.0,
      if self.red {
        Rgba::new(255, 80, 80, 160)
      } else {
        Rgba::new(255, 255, 255, 70)
      },
    );

    // Animated shimmer alpha on prompt label
    let pulse = 0.55 + 0.45 * (0.5 + 0.5 * ((now * 3.0) as f32).sin());
    let text_alpha = (1.0 - self.progress * 1.4).clamp(0.0, 1.0) * pulse;
    canvas.draw_text_box(
      assets,
      RectF::new(rect.x + 28.0, rect.y + 18.0, rect.w - 190.0, rect.h - 36.0),
      &self.title,
      FontWeight::Bold,
      38.0,
      Rgba::WHITE.with_alpha(text_alpha),
      AlignH::Left,
      AlignV::Middle,
      true,
      0.95,
      0.0,
      false,
    );

    // Draggable circular knob (starts on right, slides left)
    let knob_r = 72.0;
    let right_cx = rect.x + rect.w - knob_r - 12.0;
    let left_cx = rect.x + knob_r + 12.0;
    let cx = right_cx + (left_cx - right_cx) * self.progress;
    let cy = rect.y + rect.h * 0.5;
    let knob_col = if self.red {
      Rgba::new(235, 35, 45, 255)
    } else {
      Rgba::new(72, 76, 86, 255)
    };
    canvas.fill_circle(cx, cy, knob_r, knob_col);
    canvas.stroke_rounded_rect(
      RectF::new(cx - knob_r, cy - knob_r, knob_r * 2.0, knob_r * 2.0),
      knob_r,
      2.0,
      Rgba::new(255, 255, 255, 65),
    );
    canvas.draw_icon(assets, &self.icon_rel, cx - 30.0, cy - 30.0, 60, 60, 0.96);
  }
}

/// Compact 4-layer `MiciKeyboard` + single-line text input dialog.
#[derive(Clone, Debug)]
pub struct InputDialog {
  pub prompt: String,
  pub text: String,
  pub min_len: usize,
  pub max_len: usize,
  pub layer: usize, // 0=lower, 1=upper, 2=num/sym, 3=extra
  pub hover_key: Option<String>,
  pub submitted: bool,
}

const KBD_LAYERS: [&[&str]; 4] = [
  &["qwertyuiop", "asdfghjkl", "^zxcvbnm<", "# ,."],
  &["QWERTYUIOP", "ASDFGHJKL", "^ZXCVBNM<", "# ,."],
  &["1234567890", "-/:;()$&@\"", "~.,?!'_*<", "a _."],
  &["[]{}#%^*+=", "_\\|~<>€£¥•", "~.,?!'`-<", "a _."],
];

impl InputDialog {
  pub fn new(prompt: String, initial: String, min_len: usize, max_len: usize) -> Self {
    Self {
      prompt,
      text: initial,
      min_len,
      max_len,
      layer: 0,
      hover_key: None,
      submitted: false,
    }
  }

  fn key_at(&self, x: f32, y: f32) -> Option<String> {
    if y < 66.0 {
      return None;
    }
    let rows = KBD_LAYERS[self.layer];
    let row_h = (LOGICAL_H as f32 - 68.0) / 4.0;
    let r = (((y - 68.0) / row_h).floor() as isize).clamp(0, 3) as usize;
    let keys: Vec<char> = rows[r].chars().collect();
    if r == 3 {
      // Bottom row: [mode] [space] [.] [enter]
      if x < 100.0 {
        return Some("MODE".into());
      } else if x < 360.0 {
        return Some(" ".into());
      } else if x < 430.0 {
        return Some(".".into());
      } else {
        return Some("ENTER".into());
      }
    }
    let kw = (LOGICAL_W as f32 - 12.0) / keys.len() as f32;
    let idx = (((x - 6.0) / kw).floor() as isize).clamp(0, keys.len() as isize - 1) as usize;
    let ch = keys[idx];
    Some(match ch {
      '^' => "SHIFT".into(),
      '<' => "BKSP".into(),
      '~' => "SYM2".into(),
      _ => ch.to_string(),
    })
  }

  pub fn handle_touch(&mut self, ev: &TouchEvent) -> bool {
    if ev.slot != 0 {
      return false;
    }
    if ev.pressed || ev.down {
      self.hover_key = self.key_at(ev.x, ev.y);
      return ev.y >= 66.0;
    } else if ev.released {
      if let Some(k) = self.hover_key.take() {
        match k.as_str() {
          "SHIFT" => self.layer = if self.layer == 0 { 1 } else { 0 },
          "MODE" => self.layer = if self.layer < 2 { 2 } else { 0 },
          "SYM2" => self.layer = if self.layer == 2 { 3 } else { 2 },
          "BKSP" => {
            self.text.pop();
          }
          "ENTER" => {
            if self.text.len() >= self.min_len {
              self.submitted = true;
            }
          }
          s => {
            if self.text.len() < self.max_len {
              self.text.push_str(s);
              if self.layer == 1 {
                self.layer = 0;
              }
            }
          }
        }
        return true;
      }
    }
    false
  }

  pub fn render(&self, canvas: &mut Canvas, assets: &mut Assets, y_off: f32, now: f64) {
    canvas.fill_rect(RectF::new(0.0, y_off, LOGICAL_W as f32, LOGICAL_H as f32), Rgba::BLACK);

    // Input box at top
    let box_r = RectF::new(16.0, 20.0 + y_off, LOGICAL_W as f32 - 32.0, 42.0);
    canvas.fill_rounded_rect(box_r, 12.0, Rgba::new(32, 34, 40, 255));
    let show_cursor = ((now * 2.0) as i64) % 2 == 0;
    let display = if self.text.is_empty() {
      self.prompt.clone()
    } else if show_cursor {
      format!("{}|", self.text)
    } else {
      self.text.clone()
    };
    let col = if self.text.is_empty() { Rgba::GREY } else { Rgba::WHITE };
    canvas.draw_text_box(
      assets,
      RectF::new(box_r.x + 12.0, box_r.y + 4.0, box_r.w - 24.0, box_r.h - 8.0),
      &display,
      FontWeight::Medium,
      28.0,
      col,
      AlignH::Left,
      AlignV::Middle,
      false,
      1.0,
      0.0,
      false,
    );

    // 4-row keyboard
    let rows = KBD_LAYERS[self.layer];
    let row_h = (LOGICAL_H as f32 - 68.0) / 4.0;
    for r in 0..3 {
      let keys: Vec<char> = rows[r].chars().collect();
      let kw = (LOGICAL_W as f32 - 12.0) / keys.len() as f32;
      let y = 68.0 + r as f32 * row_h + y_off;
      for (i, &ch) in keys.iter().enumerate() {
        let lbl = match ch {
          '^' => "⇧".to_string(),
          '<' => "⌫".to_string(),
          '~' => "#+=".to_string(),
          _ => ch.to_string(),
        };
        let key_id = match ch {
          '^' => "SHIFT",
          '<' => "BKSP",
          '~' => "SYM2",
          _ => lbl.as_str(),
        };
        let active = self.hover_key.as_deref() == Some(key_id);
        let kr = RectF::new(6.0 + i as f32 * kw + 2.0, y + 2.0, kw - 4.0, row_h - 4.0);
        canvas.fill_rounded_rect(
          kr,
          8.0,
          if active {
            Rgba::new(110, 120, 145, 255)
          } else {
            Rgba::new(48, 50, 58, 255)
          },
        );
        canvas.draw_text_box(
          assets,
          kr,
          &lbl,
          FontWeight::SemiBold,
          if active { 30.0 } else { 24.0 },
          Rgba::WHITE,
          AlignH::Center,
          AlignV::Middle,
          false,
          1.0,
          0.0,
          false,
        );
      }
    }

    // Bottom row
    let y3 = 68.0 + 3.0 * row_h + y_off;
    let bottom_btns = [
      (6.0, 92.0, if self.layer < 2 { "123" } else { "abc" }, "MODE", Rgba::new(56, 58, 68, 255)),
      (102.0, 254.0, "space", " ", Rgba::new(48, 50, 58, 255)),
      (360.0, 68.0, ".", ".", Rgba::new(48, 50, 58, 255)),
      (
        432.0,
        98.0,
        "ok",
        "ENTER",
        if self.text.len() >= self.min_len {
          Rgba::new(25, 165, 70, 255)
        } else {
          Rgba::new(45, 65, 50, 255)
        },
      ),
    ];
    for (x, w, lbl, id, base_col) in bottom_btns {
      let active = self.hover_key.as_deref() == Some(id);
      let kr = RectF::new(x, y3 + 2.0, w, row_h - 4.0);
      canvas.fill_rounded_rect(kr, 8.0, if active { Rgba::new(120, 130, 155, 255) } else { base_col });
      canvas.draw_text_box(
        assets,
        kr,
        lbl,
        FontWeight::Bold,
        24.0,
        Rgba::WHITE,
        AlignH::Center,
        AlignV::Middle,
        false,
        1.0,
        0.0,
        false,
      );
    }
  }
}

//! High-performance `tiny-skia` + `fontdue` + `png` + `qrcode` 536x240 RGBA8888 renderer.
//! Matches `mici` typography (`Inter`, `FONT_SCALE = 1.16`), icons (`icons_mici/*.png`),
//! anti-aliased vector HUD primitives, and NV12 camera blitting.

use crate::display::{LOGICAL_H, LOGICAL_W};
use fontdue::{Font, FontSettings};
use qrcode::QrCode;
use std::collections::HashMap;
use std::fs::{self, File};
use std::io::BufWriter;
use std::path::{Path, PathBuf};
use tiny_skia::{
  Color, FillRule, GradientStop, LineCap, LineJoin, LinearGradient, Mask, Paint, PathBuilder,
  Pixmap, PixmapPaint, Point, PremultipliedColorU8, Rect, SpreadMode, Stroke, Transform,
};

pub const FONT_SCALE: f32 = 1.16;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum FontWeight {
  Roman,
  Medium,
  SemiBold,
  Bold,
  Display,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AlignH {
  Left,
  Center,
  Right,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AlignV {
  Top,
  Middle,
  Bottom,
}

#[derive(Clone, Copy, Debug)]
pub struct Rgba {
  pub r: u8,
  pub g: u8,
  pub b: u8,
  pub a: u8,
}

impl Rgba {
  pub const WHITE: Self = Self::new(255, 255, 255, 255);
  pub const BLACK: Self = Self::new(0, 0, 0, 255);
  pub const LABEL: Self = Self::new(255, 255, 255, 230);
  pub const GREY: Self = Self::new(0xAA, 0xAA, 0xAA, 255);
  pub const GREEN: Self = Self::new(0, 255, 64, 255);
  pub const ORANGE: Self = Self::new(255, 115, 0, 255);
  pub const RED: Self = Self::new(255, 0, 21, 255);

  pub const fn new(r: u8, g: u8, b: u8, a: u8) -> Self {
    Self { r, g, b, a }
  }

  pub fn with_alpha(self, alpha: f32) -> Self {
    Self {
      a: (self.a as f32 * alpha.clamp(0.0, 1.0)).round() as u8,
      ..self
    }
  }

  pub fn to_skia(self) -> Color {
    Color::from_rgba8(self.r, self.g, self.b, self.a)
  }

  pub fn lerp(a: Self, b: Self, t: f32) -> Self {
    let t = t.clamp(0.0, 1.0);
    let mix = |x: u8, y: u8| -> u8 { (x as f32 + (y as f32 - x as f32) * t).round().clamp(0.0, 255.0) as u8 };
    Self::new(mix(a.r, b.r), mix(a.g, b.g), mix(a.b, b.b), mix(a.a, b.a))
  }
}

#[derive(Clone, Copy, Debug, Default)]
pub struct RectF {
  pub x: f32,
  pub y: f32,
  pub w: f32,
  pub h: f32,
}

impl RectF {
  pub const fn new(x: f32, y: f32, w: f32, h: f32) -> Self {
    Self { x, y, w, h }
  }
  pub fn contains(&self, px: f32, py: f32) -> bool {
    px >= self.x && px <= self.x + self.w && py >= self.y && py <= self.y + self.h
  }
}

struct CachedGlyph {
  width: usize,
  height: usize,
  xmin: i32,
  ymin: i32,
  advance: f32,
  bitmap: Vec<u8>,
}

#[derive(Clone, PartialEq, Eq, Hash)]
struct GlyphKey {
  weight: FontWeight,
  px_tenths: u32,
  ch: char,
}

#[derive(Clone, PartialEq, Eq, Hash)]
struct IconKey {
  rel: String,
  w: u32,
  h: u32,
  flip_x: bool,
}

pub struct Assets {
  assets_dir: PathBuf,
  fonts: HashMap<FontWeight, Font>,
  glyphs: HashMap<GlyphKey, CachedGlyph>,
  icons: HashMap<IconKey, Pixmap>,
  qrs: HashMap<(String, u32), Pixmap>,
}

impl Assets {
  pub fn new(assets_dir: PathBuf) -> Self {
    Self {
      assets_dir,
      fonts: HashMap::new(),
      glyphs: HashMap::new(),
      icons: HashMap::new(),
      qrs: HashMap::new(),
    }
  }

  pub fn resolve_assets_dir() -> PathBuf {
    if let Ok(p) = std::env::var("NIXPILOT_UI_ASSETS") {
      let pb = PathBuf::from(p);
      if pb.is_dir() {
        return pb;
      }
    }
    for cand in [
      "/data/openpilot/openpilot/selfdrive/assets",
      "/run/current-system/sw/share/nixpilot-ui/assets",
    ] {
      let pb = PathBuf::from(cand);
      if pb.is_dir() {
        return pb;
      }
    }
    PathBuf::from(env!("NIXPILOT_OPENPILOT_SRC")).join("openpilot/selfdrive/assets")
  }

  fn font(&mut self, weight: FontWeight) -> Option<&Font> {
    if !self.fonts.contains_key(&weight) {
      let fname = match weight {
        FontWeight::Roman => "Inter-Regular.ttf",
        FontWeight::Medium => "Inter-Medium.ttf",
        FontWeight::SemiBold => "Inter-SemiBold.ttf",
        FontWeight::Bold | FontWeight::Display => "Inter-Bold.ttf",
      };
      let path = self.assets_dir.join("fonts").join(fname);
      if let Ok(bytes) = fs::read(&path) {
        if let Ok(font) = Font::from_bytes(bytes, FontSettings::default()) {
          self.fonts.insert(weight, font);
        }
      }
    }
    self.fonts.get(&weight)
  }

  fn glyph(&mut self, weight: FontWeight, size: f32, ch: char) -> Option<&CachedGlyph> {
    let eff = (size * FONT_SCALE * 0.72).max(6.0);
    let key = GlyphKey {
      weight,
      px_tenths: (eff * 10.0).round() as u32,
      ch,
    };
    if !self.glyphs.contains_key(&key) {
      let font = self.font(weight)?;
      let (metrics, bitmap) = font.rasterize(ch, eff);
      let g = CachedGlyph {
        width: metrics.width,
        height: metrics.height,
        xmin: metrics.xmin,
        ymin: metrics.ymin,
        advance: metrics.advance_width,
        bitmap,
      };
      if self.glyphs.len() > 8192 {
        self.glyphs.clear();
      }
      self.glyphs.insert(key.clone(), g);
    }
    self.glyphs.get(&key)
  }

  pub fn measure_text(&mut self, weight: FontWeight, size: f32, text: &str, letter_spacing: f32) -> (f32, f32) {
    let mut w = 0.0f32;
    let ls = size * letter_spacing;
    for ch in text.chars() {
      if let Some(g) = self.glyph(weight, size, ch) {
        w += g.advance + ls;
      }
    }
    let h = size * FONT_SCALE * 0.76;
    (w.max(0.0), h)
  }

  pub fn wrap_lines(&mut self, weight: FontWeight, size: f32, text: &str, max_w: f32, letter_spacing: f32) -> Vec<String> {
    let mut lines = Vec::new();
    for para in text.split('\n') {
      if para.is_empty() {
        lines.push(String::new());
        continue;
      }
      let mut cur = String::new();
      for word in para.split_whitespace() {
        let cand = if cur.is_empty() {
          word.to_string()
        } else {
          format!("{} {}", cur, word)
        };
        let (cw, _) = self.measure_text(weight, size, &cand, letter_spacing);
        if cw <= max_w || cur.is_empty() {
          cur = cand;
        } else {
          lines.push(cur);
          cur = word.to_string();
        }
      }
      if !cur.is_empty() {
        lines.push(cur);
      }
    }
    if lines.is_empty() {
      lines.push(String::new());
    }
    lines
  }

  pub fn icon(&mut self, rel: &str, w: u32, h: u32, flip_x: bool) -> Option<&Pixmap> {
    let key = IconKey {
      rel: rel.to_string(),
      w,
      h,
      flip_x,
    };
    if !self.icons.contains_key(&key) {
      let path = self.assets_dir.join(rel);
      if let Some(pm) = load_png_resized(&path, w, h, flip_x) {
        self.icons.insert(key.clone(), pm);
      }
    }
    self.icons.get(&key)
  }

  /// Render inverted QR code (white modules on transparent black OLED background, 0 quiet zone),
  /// matching `openpilot/selfdrive/ui/mici/widgets/qr.py`.
  pub fn qr_pixmap_inverted(&mut self, data: &str, target_px: u32) -> Option<&Pixmap> {
    let key = (format!("inv:{}", data), target_px);
    if !self.qrs.contains_key(&key) {
      if let Ok(code) = QrCode::new(data.as_bytes()) {
        let dim = code.width();
        let scale = (target_px as usize / dim.max(1)).max(1);
        let side = (dim * scale) as u32;
        if let Some(mut pm) = Pixmap::new(side, side) {
          pm.fill(Color::TRANSPARENT);
          let px = pm.pixels_mut();
          let white = PremultipliedColorU8::from_rgba(255, 255, 255, 255).unwrap();
          for y in 0..dim {
            for x in 0..dim {
              if code[(x, y)] == qrcode::Color::Dark {
                let x0 = x * scale;
                let y0 = y * scale;
                for dy in 0..scale {
                  let row = (y0 + dy) * (side as usize);
                  for dx in 0..scale {
                    px[row + x0 + dx] = white;
                  }
                }
              }
            }
          }
          self.qrs.insert(key.clone(), pm);
        }
      }
    }
    self.qrs.get(&key)
  }

  pub fn qr_pixmap(&mut self, data: &str, target_px: u32) -> Option<&Pixmap> {
    let key = (data.to_string(), target_px);
    if !self.qrs.contains_key(&key) {
      if let Ok(code) = QrCode::new(data.as_bytes()) {
        let dim = code.width();
        let quiet = 2usize;
        let total = dim + quiet * 2;
        let scale = (target_px as usize / total).max(1);
        let side = (total * scale) as u32;
        if let Some(mut pm) = Pixmap::new(side, side) {
          pm.fill(Color::WHITE);
          let px = pm.pixels_mut();
          let black = PremultipliedColorU8::from_rgba(0, 0, 0, 255).unwrap();
          for y in 0..dim {
            for x in 0..dim {
              if code[(x, y)] == qrcode::Color::Dark {
                let x0 = (x + quiet) * scale;
                let y0 = (y + quiet) * scale;
                for dy in 0..scale {
                  let row = (y0 + dy) * (side as usize);
                  for dx in 0..scale {
                    px[row + x0 + dx] = black;
                  }
                }
              }
            }
          }
          self.qrs.insert(key.clone(), pm);
        }
      }
    }
    self.qrs.get(&key)
  }
}

fn load_png_resized(path: &Path, target_w: u32, target_h: u32, flip_x: bool) -> Option<Pixmap> {
  let file = File::open(path).ok()?;
  let mut decoder = png::Decoder::new(file);
  decoder.set_transformations(png::Transformations::EXPAND | png::Transformations::STRIP_16);
  let mut reader = decoder.read_info().ok()?;
  let mut buf = vec![0u8; reader.output_buffer_size()];
  let info = reader.next_frame(&mut buf).ok()?;
  let sw = info.width as usize;
  let sh = info.height as usize;

  // Convert to premultiplied RGBA8888 Pixmap
  let mut src = Pixmap::new(info.width, info.height)?;
  let spx = src.pixels_mut();
  match info.color_type {
    png::ColorType::Rgba => {
      for i in 0..sw * sh {
        let r = buf[i * 4];
        let g = buf[i * 4 + 1];
        let b = buf[i * 4 + 2];
        let a = buf[i * 4 + 3];
        spx[i] = PremultipliedColorU8::from_rgba(
          ((r as u16 * a as u16 + 127) / 255) as u8,
          ((g as u16 * a as u16 + 127) / 255) as u8,
          ((b as u16 * a as u16 + 127) / 255) as u8,
          a,
        )?;
      }
    }
    png::ColorType::Rgb => {
      for i in 0..sw * sh {
        spx[i] = PremultipliedColorU8::from_rgba(buf[i * 3], buf[i * 3 + 1], buf[i * 3 + 2], 255)?;
      }
    }
    png::ColorType::GrayscaleAlpha => {
      for i in 0..sw * sh {
        let v = buf[i * 2];
        let a = buf[i * 2 + 1];
        let pv = ((v as u16 * a as u16 + 127) / 255) as u8;
        spx[i] = PremultipliedColorU8::from_rgba(pv, pv, pv, a)?;
      }
    }
    png::ColorType::Grayscale => {
      for i in 0..sw * sh {
        let v = buf[i];
        spx[i] = PremultipliedColorU8::from_rgba(v, v, v, 255)?;
      }
    }
    _ => return None,
  }

  let dw = if target_w == 0 { info.width } else { target_w };
  let dh = if target_h == 0 { info.height } else { target_h };
  if dw == info.width && dh == info.height && !flip_x {
    return Some(src);
  }
  let mut dst = Pixmap::new(dw, dh)?;
  let sx = dw as f32 / info.width as f32;
  let sy = dh as f32 / info.height as f32;
  let xform = if flip_x {
    Transform::from_scale(-sx, sy).post_translate(dw as f32, 0.0)
  } else {
    Transform::from_scale(sx, sy)
  };
  let mut paint = PixmapPaint::default();
  paint.quality = tiny_skia::FilterQuality::Bilinear;
  dst.draw_pixmap(0, 0, src.as_ref(), &paint, xform, None);
  Some(dst)
}

pub struct Canvas {
  pub pixmap: Pixmap,
  clip_stack: Vec<RectF>,
  clip_mask: Option<Mask>,
}

impl Canvas {
  pub fn new() -> Self {
    Self {
      pixmap: Pixmap::new(LOGICAL_W as u32, LOGICAL_H as u32).expect("pixmap alloc"),
      clip_stack: Vec::new(),
      clip_mask: None,
    }
  }

  pub fn clear(&mut self, c: Rgba) {
    self.pixmap.fill(c.to_skia());
  }

  pub fn data(&self) -> &[u8] {
    self.pixmap.data()
  }

  pub fn push_clip(&mut self, r: RectF) {
    let intersected = if let Some(prev) = self.clip_stack.last() {
      let x0 = prev.x.max(r.x);
      let y0 = prev.y.max(r.y);
      let x1 = (prev.x + prev.w).min(r.x + r.w);
      let y1 = (prev.y + prev.h).min(r.y + r.h);
      RectF::new(x0, y0, (x1 - x0).max(0.0), (y1 - y0).max(0.0))
    } else {
      r
    };
    self.clip_stack.push(intersected);
    self.rebuild_clip_mask();
  }

  pub fn pop_clip(&mut self) {
    self.clip_stack.pop();
    self.rebuild_clip_mask();
  }

  fn active_clip(&self) -> RectF {
    self
      .clip_stack
      .last()
      .copied()
      .unwrap_or(RectF::new(0.0, 0.0, LOGICAL_W as f32, LOGICAL_H as f32))
  }

  fn rebuild_clip_mask(&mut self) {
    if let Some(r) = self.clip_stack.last().copied() {
      if let Some(mut mask) = Mask::new(LOGICAL_W as u32, LOGICAL_H as u32) {
        if let Some(sr) = Rect::from_xywh(r.x, r.y, r.w.max(0.001), r.h.max(0.001)) {
          let path = PathBuilder::from_rect(sr);
          mask.fill_path(&path, FillRule::Winding, false, Transform::identity());
        }
        self.clip_mask = Some(mask);
      }
    } else {
      self.clip_mask = None;
    }
  }

  pub fn fill_rect(&mut self, r: RectF, c: Rgba) {
    if c.a == 0 || r.w <= 0.0 || r.h <= 0.0 {
      return;
    }
    let Some(sr) = Rect::from_xywh(r.x, r.y, r.w, r.h) else {
      return;
    };
    let mut paint = Paint::default();
    paint.set_color(c.to_skia());
    paint.anti_alias = false;
    self
      .pixmap
      .fill_rect(sr, &paint, Transform::identity(), self.clip_mask.as_ref());
  }

  pub fn fill_gradient_v(&mut self, r: RectF, top: Rgba, bottom: Rgba) {
    if r.w <= 0.0 || r.h <= 0.0 {
      return;
    }
    let Some(sr) = Rect::from_xywh(r.x, r.y, r.w, r.h) else {
      return;
    };
    let Some(shader) = LinearGradient::new(
      Point::from_xy(r.x, r.y),
      Point::from_xy(r.x, r.y + r.h),
      vec![
        GradientStop::new(0.0, top.to_skia()),
        GradientStop::new(1.0, bottom.to_skia()),
      ],
      SpreadMode::Pad,
      Transform::identity(),
    ) else {
      return;
    };
    let mut paint = Paint::default();
    paint.shader = shader;
    self
      .pixmap
      .fill_rect(sr, &paint, Transform::identity(), self.clip_mask.as_ref());
  }

  fn rounded_rect_path(r: RectF, radius: f32) -> Option<tiny_skia::Path> {
    if r.w <= 0.0 || r.h <= 0.0 {
      return None;
    }
    let rad = radius.min(r.w * 0.5).min(r.h * 0.5).max(0.0);
    if rad < 0.5 {
      return Some(PathBuilder::from_rect(Rect::from_xywh(r.x, r.y, r.w, r.h)?));
    }
    let k = 0.55228475 * rad;
    let (x0, y0, x1, y1) = (r.x, r.y, r.x + r.w, r.y + r.h);
    let mut pb = PathBuilder::new();
    pb.move_to(x0 + rad, y0);
    pb.line_to(x1 - rad, y0);
    pb.cubic_to(x1 - rad + k, y0, x1, y0 + rad - k, x1, y0 + rad);
    pb.line_to(x1, y1 - rad);
    pb.cubic_to(x1, y1 - rad + k, x1 - rad + k, y1, x1 - rad, y1);
    pb.line_to(x0 + rad, y1);
    pb.cubic_to(x0 + rad - k, y1, x0, y1 - rad + k, x0, y1 - rad);
    pb.line_to(x0, y0 + rad);
    pb.cubic_to(x0, y0 + rad - k, x0 + rad - k, y0, x0 + rad, y0);
    pb.close();
    pb.finish()
  }

  pub fn fill_rounded_rect(&mut self, r: RectF, radius: f32, c: Rgba) {
    if c.a == 0 {
      return;
    }
    let Some(path) = Self::rounded_rect_path(r, radius) else {
      return;
    };
    let mut paint = Paint::default();
    paint.set_color(c.to_skia());
    paint.anti_alias = true;
    self.pixmap.fill_path(
      &path,
      &paint,
      FillRule::Winding,
      Transform::identity(),
      self.clip_mask.as_ref(),
    );
  }

  pub fn stroke_rounded_rect(&mut self, r: RectF, radius: f32, width: f32, c: Rgba) {
    if c.a == 0 || width <= 0.0 {
      return;
    }
    let Some(path) = Self::rounded_rect_path(r, radius) else {
      return;
    };
    let mut paint = Paint::default();
    paint.set_color(c.to_skia());
    paint.anti_alias = true;
    let stroke = Stroke {
      width,
      line_cap: LineCap::Round,
      line_join: LineJoin::Round,
      ..Stroke::default()
    };
    self.pixmap.stroke_path(
      &path,
      &paint,
      &stroke,
      Transform::identity(),
      self.clip_mask.as_ref(),
    );
  }

  pub fn fill_circle(&mut self, cx: f32, cy: f32, radius: f32, c: Rgba) {
    if c.a == 0 || radius <= 0.0 {
      return;
    }
    let Some(path) = PathBuilder::from_circle(cx, cy, radius) else {
      return;
    };
    let mut paint = Paint::default();
    paint.set_color(c.to_skia());
    paint.anti_alias = true;
    self.pixmap.fill_path(
      &path,
      &paint,
      FillRule::Winding,
      Transform::identity(),
      self.clip_mask.as_ref(),
    );
  }

  pub fn fill_circle_gradient_shadow(&mut self, cx: f32, cy: f32, radius: f32, top: Rgba, bottom: Rgba, alpha: f32) {
    if alpha < 0.01 || radius <= 0.0 {
      return;
    }
    const QUANTS: [f32; 8] = [-1.53, -0.89, -0.49, -0.16, 0.16, 0.49, 0.89, 1.53];
    let shadow_a = (41.0 * alpha).round().clamp(0.0, 255.0) as u8;
    let shadow = Rgba::new(0, 0, 0, shadow_a);
    for z in QUANTS {
      self.fill_circle(cx, cy + 2.0, (radius + z * 4.0).max(1.0), shadow);
    }
    let Some(path) = PathBuilder::from_circle(cx, cy, radius) else {
      return;
    };
    let Some(shader) = LinearGradient::new(
      Point::from_xy(cx, cy - radius),
      Point::from_xy(cx, cy + radius),
      vec![
        GradientStop::new(0.0, top.with_alpha(alpha).to_skia()),
        GradientStop::new(1.0, bottom.with_alpha(alpha).to_skia()),
      ],
      SpreadMode::Pad,
      Transform::identity(),
    ) else {
      return;
    };
    let mut paint = Paint::default();
    paint.shader = shader;
    paint.anti_alias = true;
    self.pixmap.fill_path(
      &path,
      &paint,
      FillRule::Winding,
      Transform::identity(),
      self.clip_mask.as_ref(),
    );
  }

  pub fn fill_polygon(&mut self, pts: &[(f32, f32)], c: Rgba) {
    if pts.len() < 3 || c.a == 0 {
      return;
    }
    let mut pb = PathBuilder::new();
    pb.move_to(pts[0].0, pts[0].1);
    for &(x, y) in &pts[1..] {
      pb.line_to(x, y);
    }
    pb.close();
    let Some(path) = pb.finish() else {
      return;
    };
    let mut paint = Paint::default();
    paint.set_color(c.to_skia());
    paint.anti_alias = true;
    self.pixmap.fill_path(
      &path,
      &paint,
      FillRule::Winding,
      Transform::identity(),
      self.clip_mask.as_ref(),
    );
  }

  pub fn fill_polygon_gradient(&mut self, pts: &[(f32, f32)], p0: (f32, f32), p1: (f32, f32), stops: &[(f32, Rgba)]) {
    if pts.len() < 3 || stops.len() < 2 {
      return;
    }
    let mut pb = PathBuilder::new();
    pb.move_to(pts[0].0, pts[0].1);
    for &(x, y) in &pts[1..] {
      pb.line_to(x, y);
    }
    pb.close();
    let Some(path) = pb.finish() else {
      return;
    };
    let gstops: Vec<GradientStop> = stops
      .iter()
      .map(|&(pos, col)| GradientStop::new(pos, col.to_skia()))
      .collect();
    let Some(shader) = LinearGradient::new(
      Point::from_xy(p0.0, p0.1),
      Point::from_xy(p1.0, p1.1),
      gstops,
      SpreadMode::Pad,
      Transform::identity(),
    ) else {
      return;
    };
    let mut paint = Paint::default();
    paint.shader = shader;
    paint.anti_alias = true;
    self.pixmap.fill_path(
      &path,
      &paint,
      FillRule::Winding,
      Transform::identity(),
      self.clip_mask.as_ref(),
    );
  }

  pub fn draw_line(&mut self, x0: f32, y0: f32, x1: f32, y1: f32, width: f32, c: Rgba) {
    if c.a == 0 || width <= 0.0 {
      return;
    }
    let mut pb = PathBuilder::new();
    pb.move_to(x0, y0);
    pb.line_to(x1, y1);
    let Some(path) = pb.finish() else {
      return;
    };
    let mut paint = Paint::default();
    paint.set_color(c.to_skia());
    paint.anti_alias = true;
    let stroke = Stroke {
      width,
      line_cap: LineCap::Round,
      ..Stroke::default()
    };
    self.pixmap.stroke_path(
      &path,
      &paint,
      &stroke,
      Transform::identity(),
      self.clip_mask.as_ref(),
    );
  }

  pub fn draw_pixmap_at(&mut self, pm: &Pixmap, x: f32, y: f32, scale: f32, opacity: f32) {
    if opacity <= 0.005 {
      return;
    }
    let mut paint = PixmapPaint::default();
    paint.opacity = opacity.clamp(0.0, 1.0);
    paint.quality = tiny_skia::FilterQuality::Bilinear;
    let xform = Transform::from_scale(scale, scale).post_translate(x, y);
    self
      .pixmap
      .draw_pixmap(0, 0, pm.as_ref(), &paint, xform, self.clip_mask.as_ref());
  }

  pub fn draw_pixmap_tinted(&mut self, pm: &Pixmap, cx: f32, cy: f32, rotation_deg: f32, tint: Rgba) {
    if tint.a == 0 {
      return;
    }
    let w = pm.width();
    let h = pm.height();
    let Some(mut tinted) = Pixmap::new(w, h) else {
      return;
    };
    let src = pm.pixels();
    let dst = tinted.pixels_mut();
    let tr = tint.r as u32;
    let tg = tint.g as u32;
    let tb = tint.b as u32;
    let ta = tint.a as u32;
    for i in 0..src.len() {
      let p = src[i];
      let a = (p.alpha() as u32 * ta + 127) / 255;
      if a == 0 {
        continue;
      }
      let r = ((p.red() as u32 * tr + 127) / 255 * ta + 127) / 255;
      let g = ((p.green() as u32 * tg + 127) / 255 * ta + 127) / 255;
      let b = ((p.blue() as u32 * tb + 127) / 255 * ta + 127) / 255;
      dst[i] = PremultipliedColorU8::from_rgba(r.min(a) as u8, g.min(a) as u8, b.min(a) as u8, a as u8)
        .unwrap_or(PremultipliedColorU8::TRANSPARENT);
    }
    let mut paint = PixmapPaint::default();
    paint.quality = tiny_skia::FilterQuality::Bilinear;
    let hw = w as f32 * 0.5;
    let hh = h as f32 * 0.5;
    let xform = Transform::from_translate(-hw, -hh)
      .post_rotate(rotation_deg)
      .post_translate(cx, cy);
    self
      .pixmap
      .draw_pixmap(0, 0, tinted.as_ref(), &paint, xform, self.clip_mask.as_ref());
  }

  pub fn draw_icon(&mut self, assets: &mut Assets, rel: &str, x: f32, y: f32, w: u32, h: u32, opacity: f32) {
    if let Some(pm) = assets.icon(rel, w, h, false) {
      let mut paint = PixmapPaint::default();
      paint.opacity = opacity.clamp(0.0, 1.0);
      paint.quality = tiny_skia::FilterQuality::Bilinear;
      self.pixmap.draw_pixmap(
        0,
        0,
        pm.as_ref(),
        &paint,
        Transform::from_translate(x, y),
        self.clip_mask.as_ref(),
      );
    }
  }

  pub fn draw_icon_scaled(&mut self, assets: &mut Assets, rel: &str, x: f32, y: f32, w: u32, h: u32, scale: f32, opacity: f32) {
    if let Some(pm) = assets.icon(rel, w, h, false) {
      let mut paint = PixmapPaint::default();
      paint.opacity = opacity.clamp(0.0, 1.0);
      paint.quality = tiny_skia::FilterQuality::Bilinear;
      let xform = Transform::from_scale(scale, scale).post_translate(x, y);
      self
        .pixmap
        .draw_pixmap(0, 0, pm.as_ref(), &paint, xform, self.clip_mask.as_ref());
    }
  }

  pub fn draw_icon_tinted_rot(
    &mut self,
    assets: &mut Assets,
    rel: &str,
    cx: f32,
    cy: f32,
    w: u32,
    h: u32,
    flip_x: bool,
    rotation_deg: f32,
    tint: Rgba,
  ) {
    if let Some(pm) = assets.icon(rel, w, h, flip_x).cloned() {
      self.draw_pixmap_tinted(&pm, cx, cy, rotation_deg, tint);
    }
  }

  /// Alpha-blend a single line of text at `(x, baseline_top_y)`.
  pub fn draw_text_line(
    &mut self,
    assets: &mut Assets,
    weight: FontWeight,
    size: f32,
    x: f32,
    y: f32,
    text: &str,
    color: Rgba,
    letter_spacing: f32,
    shadow: bool,
  ) {
    if color.a == 0 || text.is_empty() {
      return;
    }
    if shadow {
      let sh = Rgba::new(0, 0, 0, ((color.a as f32) * 0.65).round() as u8);
      self.draw_text_line_raw(assets, weight, size, x, y + 2.0, text, sh, letter_spacing);
    }
    self.draw_text_line_raw(assets, weight, size, x, y, text, color, letter_spacing);
  }

  fn draw_text_line_raw(
    &mut self,
    assets: &mut Assets,
    weight: FontWeight,
    size: f32,
    x: f32,
    y: f32,
    text: &str,
    color: Rgba,
    letter_spacing: f32,
  ) {
    let clip = self.active_clip();
    let cx0 = (clip.x.floor() as i32).max(0);
    let cy0 = (clip.y.floor() as i32).max(0);
    let cx1 = ((clip.x + clip.w).ceil() as i32).min(LOGICAL_W as i32);
    let cy1 = ((clip.y + clip.h).ceil() as i32).min(LOGICAL_H as i32);
    if cx0 >= cx1 || cy0 >= cy1 {
      return;
    }

    let ascent = size * FONT_SCALE * 0.58;
    let baseline = y + ascent;
    let mut pen_x = x;
    let ls = size * letter_spacing;
    let pixels = self.pixmap.pixels_mut();
    let cr = color.r as u32;
    let cg = color.g as u32;
    let cb = color.b as u32;
    let ca = color.a as u32;

    for ch in text.chars() {
      let Some(g) = assets.glyph(weight, size, ch) else {
        continue;
      };
      let gx0 = pen_x.round() as i32 + g.xmin;
      let gy0 = baseline.round() as i32 - g.ymin - g.height as i32;
      let gw = g.width as i32;
      let gh = g.height as i32;
      if gw > 0 && gh > 0 && gx0 < cx1 && gx0 + gw > cx0 && gy0 < cy1 && gy0 + gh > cy0 {
        let sx0 = (cx0 - gx0).max(0) as usize;
        let sx1 = (cx1 - gx0).min(gw) as usize;
        let sy0 = (cy0 - gy0).max(0) as usize;
        let sy1 = (cy1 - gy0).min(gh) as usize;
        for sy in sy0..sy1 {
          let dst_y = (gy0 + sy as i32) as usize;
          let row_off = dst_y * LOGICAL_W;
          let src_row = sy * g.width;
          for sx in sx0..sx1 {
            let cov = g.bitmap[src_row + sx] as u32;
            if cov == 0 {
              continue;
            }
            let sa = (cov * ca + 127) / 255;
            if sa == 0 {
              continue;
            }
            let idx = row_off + (gx0 + sx as i32) as usize;
            let dst = pixels[idx];
            let inv = 255 - sa;
            let out_r = ((cr * sa + dst.red() as u32 * inv + 127) / 255).min(255) as u8;
            let out_g = ((cg * sa + dst.green() as u32 * inv + 127) / 255).min(255) as u8;
            let out_b = ((cb * sa + dst.blue() as u32 * inv + 127) / 255).min(255) as u8;
            let out_a = ((sa * 255 + dst.alpha() as u32 * inv + 127) / 255).min(255) as u8;
            pixels[idx] = PremultipliedColorU8::from_rgba(
              out_r.min(out_a),
              out_g.min(out_a),
              out_b.min(out_a),
              out_a,
            )
            .unwrap_or(dst);
          }
        }
      }
      pen_x += g.advance + ls;
    }
  }

  /// Multi-line / aligned / optionally wrapped or marquee-scrolled text inside `rect`.
  pub fn draw_text_box(
    &mut self,
    assets: &mut Assets,
    rect: RectF,
    text: &str,
    weight: FontWeight,
    size: f32,
    color: Rgba,
    align_h: AlignH,
    align_v: AlignV,
    wrap: bool,
    line_height: f32,
    letter_spacing: f32,
    shadow: bool,
  ) {
    if text.is_empty() || color.a == 0 || rect.w <= 0.0 || rect.h <= 0.0 {
      return;
    }
    let lines = if wrap {
      assets.wrap_lines(weight, size, text, rect.w, letter_spacing)
    } else {
      text.split('\n').map(|s| s.to_string()).collect()
    };
    let line_h = size * FONT_SCALE * 0.76 * line_height;
    let total_h = line_h * lines.len() as f32;
    let start_y = match align_v {
      AlignV::Top => rect.y,
      AlignV::Middle => rect.y + (rect.h - total_h) * 0.5,
      AlignV::Bottom => rect.y + rect.h - total_h,
    };
    for (i, line) in lines.iter().enumerate() {
      let (tw, _) = assets.measure_text(weight, size, line, letter_spacing);
      let x = match align_h {
        AlignH::Left => rect.x,
        AlignH::Center => rect.x + (rect.w - tw) * 0.5,
        AlignH::Right => rect.x + rect.w - tw,
      };
      self.draw_text_line(
        assets,
        weight,
        size,
        x,
        start_y + i as f32 * line_h,
        line,
        color,
        letter_spacing,
        shadow,
      );
    }
  }

  /// Direct fast CPU NV12 -> RGBA8888 blit from explicit `src_rect` (in source pixels) into `dst`,
  /// applying per-channel RGB contrast/gamma LUT and chroma saturation (matches `mici/onroad/cameraview.py`).
  pub fn blit_nv12_src(
    &mut self,
    y_plane: &[u8],
    uv_plane: &[u8],
    src_w: usize,
    src_h: usize,
    stride: usize,
    src_rect: RectF,
    dst: RectF,
    flip_x: bool,
    sat_256: i32,
    rgb_lut: &[u8; 256],
  ) {
    if src_w == 0 || src_h == 0 || stride == 0 || dst.w <= 0.0 || dst.h <= 0.0 {
      return;
    }
    let clip = self.active_clip();
    let dx0 = dst.x.max(clip.x).floor().max(0.0) as usize;
    let dy0 = dst.y.max(clip.y).floor().max(0.0) as usize;
    let dx1 = (dst.x + dst.w).min(clip.x + clip.w).ceil().min(LOGICAL_W as f32) as usize;
    let dy1 = (dst.y + dst.h).min(clip.y + clip.h).ceil().min(LOGICAL_H as f32) as usize;
    if dx0 >= dx1 || dy0 >= dy1 {
      return;
    }

    let pixels = self.pixmap.pixels_mut();
    let black = PremultipliedColorU8::from_rgba(0, 0, 0, 255).unwrap();
    for dy in dy0..dy1 {
      let v_frac = (dy as f32 + 0.5 - dst.y) / dst.h;
      let sy_f = src_rect.y + v_frac * src_rect.h;
      let dst_row = dy * LOGICAL_W;
      if sy_f < 0.0 || sy_f >= src_h as f32 {
        for dx in dx0..dx1 {
          pixels[dst_row + dx] = black;
        }
        continue;
      }
      let sy = sy_f as usize;
      let y_row = sy * stride;
      let uv_row = (sy >> 1) * stride;
      for dx in dx0..dx1 {
        let mut u_frac = (dx as f32 + 0.5 - dst.x) / dst.w;
        if flip_x {
          u_frac = 1.0 - u_frac;
        }
        let sx_f = src_rect.x + u_frac * src_rect.w;
        if sx_f < 0.0 || sx_f >= src_w as f32 {
          pixels[dst_row + dx] = black;
          continue;
        }
        let sx = sx_f as usize;
        let y_idx = y_row + sx;
        let uv_idx = uv_row + (sx & !1);
        if y_idx >= y_plane.len() || uv_idx + 1 >= uv_plane.len() {
          continue;
        }
        let yv = y_plane[y_idx] as i32;
        let cb = ((uv_plane[uv_idx] as i32 - 128) * sat_256) >> 8;
        let cr = ((uv_plane[uv_idx + 1] as i32 - 128) * sat_256) >> 8;
        let r = rgb_lut[(yv + ((359 * cr) >> 8)).clamp(0, 255) as usize];
        let g = rgb_lut[(yv - ((88 * cb + 183 * cr) >> 8)).clamp(0, 255) as usize];
        let b = rgb_lut[(yv + ((454 * cb) >> 8)).clamp(0, 255) as usize];
        pixels[dst_row + dx] = PremultipliedColorU8::from_rgba(r, g, b, 255).unwrap();
      }
    }
  }

  /// Direct fast CPU NV12 -> RGBA8888 blit with automatic aspect-preserving center-crop.
  pub fn blit_nv12(
    &mut self,
    y_plane: &[u8],
    uv_plane: &[u8],
    src_w: usize,
    src_h: usize,
    stride: usize,
    dst: RectF,
    flip_x: bool,
    sat_256: i32,
    rgb_lut: &[u8; 256],
  ) {
    if src_w == 0 || src_h == 0 || dst.w <= 0.0 || dst.h <= 0.0 {
      return;
    }
    let src_ar = src_w as f32 / src_h as f32;
    let dst_ar = dst.w / dst.h;
    let src_rect = if src_ar > dst_ar {
      let cw = src_h as f32 * dst_ar;
      RectF::new((src_w as f32 - cw) * 0.5, 0.0, cw, src_h as f32)
    } else {
      let ch = src_w as f32 / dst_ar;
      RectF::new(0.0, (src_h as f32 - ch) * 0.5, src_w as f32, ch)
    };
    self.blit_nv12_src(y_plane, uv_plane, src_w, src_h, stride, src_rect, dst, flip_x, sat_256, rgb_lut);
  }

  /// Blit `mapsd` 1-channel grayscale map (256x256) 1:1 ego-anchored (`EGO=(128,192)`, 18px below ego)
  /// with exact `mici/onroad/navigation.py` dimming (`0.45x`) and route highlight (`127..=129` -> `(72,235,132)`).
  pub fn blit_map_gray(&mut self, gray: &[u8], src_w: usize, src_h: usize, stride: usize, dst: RectF) {
    if src_w == 0 || src_h == 0 || stride == 0 || dst.w <= 0.0 || dst.h <= 0.0 {
      return;
    }
    let clip = self.active_clip();
    let dx0 = dst.x.max(clip.x).floor().max(0.0) as usize;
    let dy0 = dst.y.max(clip.y).floor().max(0.0) as usize;
    let dx1 = (dst.x + dst.w).min(clip.x + clip.w).ceil().min(LOGICAL_W as f32) as usize;
    let dy1 = (dst.y + dst.h).min(clip.y + clip.h).ceil().min(LOGICAL_H as f32) as usize;
    if dx0 >= dx1 || dy0 >= dy1 {
      return;
    }
    // 1:1 pixel crop centered on ego X (src_w/2) with bottom edge 18px below ego Y (src_h*3/4 = 192)
    let ego_x = src_w as f32 * 0.5;
    let ego_y = src_h as f32 * 0.75;
    let crop_x0 = (ego_x - dst.w * 0.5).clamp(0.0, (src_w as f32 - dst.w).max(0.0));
    let crop_y0 = (ego_y + 18.0 - dst.h).clamp(0.0, (src_h as f32 - dst.h).max(0.0));
    let pixels = self.pixmap.pixels_mut();
    for dy in dy0..dy1 {
      let sy = (crop_y0 + (dy as f32 - dst.y)).clamp(0.0, (src_h - 1) as f32) as usize;
      let dst_row = dy * LOGICAL_W;
      let src_row = sy * stride;
      for dx in dx0..dx1 {
        let sx = (crop_x0 + (dx as f32 - dst.x)).clamp(0.0, (src_w - 1) as f32) as usize;
        let v = *gray.get(src_row + sx).unwrap_or(&0);
        let (r, g, b) = if (127..=129).contains(&v) {
          (72, 235, 132)
        } else {
          let dim = ((v as f32) * 0.45).round().clamp(0.0, 255.0) as u8;
          (dim, dim, dim)
        };
        pixels[dst_row + dx] = PremultipliedColorU8::from_rgba(r, g, b, 255).unwrap();
      }
    }
  }

  pub fn save_png(&self, path: &Path) -> std::io::Result<()> {
    let file = File::create(path)?;
    let w = BufWriter::new(file);
    let mut enc = png::Encoder::new(w, LOGICAL_W as u32, LOGICAL_H as u32);
    enc.set_color(png::ColorType::Rgba);
    enc.set_depth(png::BitDepth::Eight);
    let mut writer = enc.write_header()?;
    // Un-premultiply for PNG clarity
    let mut raw = vec![0u8; LOGICAL_W * LOGICAL_H * 4];
    for (i, p) in self.pixmap.pixels().iter().enumerate() {
      let a = p.alpha();
      if a == 255 {
        raw[i * 4] = p.red();
        raw[i * 4 + 1] = p.green();
        raw[i * 4 + 2] = p.blue();
        raw[i * 4 + 3] = 255;
      } else if a > 0 {
        raw[i * 4] = ((p.red() as u16 * 255) / a as u16).min(255) as u8;
        raw[i * 4 + 1] = ((p.green() as u16 * 255) / a as u16).min(255) as u8;
        raw[i * 4 + 2] = ((p.blue() as u16 * 255) / a as u16).min(255) as u8;
        raw[i * 4 + 3] = a;
      }
    }
    writer.write_image_data(&raw)?;
    Ok(())
  }
}

pub fn build_road_y_lut() -> [u8; 256] {
  let mut lut = [0u8; 256];
  for i in 0..256 {
    // Matches mici/onroad/cameraview.py: 1.2x contrast + c^(1/1.28) gamma
    let x = i as f32 / 255.0;
    let c = ((x - 0.5) * 1.2 + 0.5).clamp(0.0, 1.0);
    let y = c.powf(1.0 / 1.28).clamp(0.0, 1.0);
    lut[i] = (y * 255.0).round() as u8;
  }
  lut
}

pub fn build_cabin_lut() -> [u8; 256] {
  let mut lut = [0u8; 256];
  for i in 0..256 {
    // Driver camera brightening curve (lifts dark cabin shadows cleanly)
    let x = i as f32 / 255.0;
    let y = x.powf(0.65).clamp(0.0, 1.0);
    lut[i] = (y * 255.0).round() as u8;
  }
  lut
}

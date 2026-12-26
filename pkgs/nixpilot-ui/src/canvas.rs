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

pub struct Assets {
  assets_dir: PathBuf,
  fonts: HashMap<FontWeight, Font>,
  glyphs: HashMap<GlyphKey, CachedGlyph>,
  icons: HashMap<String, Vec<((u32, u32, bool), Pixmap)>>,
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
    if let Ok(exe) = std::env::current_exe() {
      if let Some(dir) = exe.parent() {
        let cand = dir.join("../share/nixpilot-ui/assets");
        if cand.is_dir() {
          return cand;
        }
      }
    }
    for cand in [
      "/run/current-system/sw/share/nixpilot-ui/assets",
      "/data/openpilot/openpilot/selfdrive/assets",
      "/data/openpilot/selfdrive/assets",
    ] {
      let pb = PathBuf::from(cand);
      if pb.is_dir() {
        return pb;
      }
    }
    PathBuf::from("/data/openpilot/selfdrive/assets")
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
    let spec = (w, h, flip_x);
    let has_entry = self
      .icons
      .get(rel)
      .map(|list| list.iter().any(|(k, _)| *k == spec))
      .unwrap_or(false);
    if !has_entry {
      let path = self.assets_dir.join(rel);
      if let Some(pm) = load_png_resized(&path, w, h, flip_x) {
        if let Some(list) = self.icons.get_mut(rel) {
          list.push((spec, pm));
        } else {
          self.icons.insert(rel.to_string(), vec![(spec, pm)]);
        }
      } else {
        return None;
      }
    }
    self
      .icons
      .get(rel)
      .and_then(|list| list.iter().find(|(k, _)| *k == spec).map(|(_, pm)| pm))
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
  clip_mask_buf: Mask,
  clip_mask_rect: Option<[u32; 4]>,
  has_clip: bool,
  tint_scratch: Option<Pixmap>,
}

impl Canvas {
  pub fn new() -> Self {
    Self {
      pixmap: Pixmap::new(LOGICAL_W as u32, LOGICAL_H as u32).expect("pixmap alloc"),
      clip_stack: Vec::new(),
      clip_mask_buf: Mask::new(LOGICAL_W as u32, LOGICAL_H as u32).expect("clip mask alloc"),
      clip_mask_rect: None,
      has_clip: false,
      tint_scratch: None,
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
      self.has_clip = true;
      let key = [r.x.to_bits(), r.y.to_bits(), r.w.to_bits(), r.h.to_bits()];
      if self.clip_mask_rect == Some(key) {
        return;
      }
      self.clip_mask_rect = Some(key);
      let data = self.clip_mask_buf.data_mut();
      data.fill(0);
      if r.w > 0.0
        && r.h > 0.0
        && r.x == r.x.trunc()
        && r.y == r.y.trunc()
        && r.w == r.w.trunc()
        && r.h == r.h.trunc()
      {
        let x0 = (r.x as i32).clamp(0, LOGICAL_W as i32) as usize;
        let y0 = (r.y as i32).clamp(0, LOGICAL_H as i32) as usize;
        let x1 = ((r.x + r.w) as i32).clamp(0, LOGICAL_W as i32) as usize;
        let y1 = ((r.y + r.h) as i32).clamp(0, LOGICAL_H as i32) as usize;
        if x0 < x1 && y0 < y1 {
          for y in y0..y1 {
            let row = y * LOGICAL_W;
            data[row + x0..row + x1].fill(255);
          }
        }
      } else if let Some(sr) = Rect::from_xywh(r.x, r.y, r.w.max(0.001), r.h.max(0.001)) {
        let path = PathBuilder::from_rect(sr);
        self
          .clip_mask_buf
          .fill_path(&path, FillRule::Winding, false, Transform::identity());
      }
    } else {
      self.has_clip = false;
    }
  }

  pub fn fill_rect(&mut self, r: RectF, c: Rgba) {
    if c.a == 0 || r.w <= 0.0 || r.h <= 0.0 {
      return;
    }
    // Fast path for opaque integer-aligned rectangles (skips tiny-skia pipeline setup).
    if c.a == 255 && r.x == r.x.trunc() && r.y == r.y.trunc() && r.w == r.w.trunc() && r.h == r.h.trunc() {
      let clip = self.active_clip();
      if !self.has_clip
        || (clip.x == clip.x.trunc()
          && clip.y == clip.y.trunc()
          && clip.w == clip.w.trunc()
          && clip.h == clip.h.trunc())
      {
        let x0 = (r.x.max(clip.x) as i32).clamp(0, LOGICAL_W as i32) as usize;
        let y0 = (r.y.max(clip.y) as i32).clamp(0, LOGICAL_H as i32) as usize;
        let x1 = ((r.x + r.w).min(clip.x + clip.w) as i32).clamp(0, LOGICAL_W as i32) as usize;
        let y1 = ((r.y + r.h).min(clip.y + clip.h) as i32).clamp(0, LOGICAL_H as i32) as usize;
        if x0 < x1 && y0 < y1 {
          let px = PremultipliedColorU8::from_rgba(c.r, c.g, c.b, 255).unwrap();
          let pixels = self.pixmap.pixels_mut();
          for y in y0..y1 {
            let row = y * LOGICAL_W;
            pixels[row + x0..row + x1].fill(px);
          }
        }
        return;
      }
    }
    let Some(sr) = Rect::from_xywh(r.x, r.y, r.w, r.h) else {
      return;
    };
    let mut paint = Paint::default();
    paint.set_color(c.to_skia());
    paint.anti_alias = false;
    let mask = self.has_clip.then_some(&self.clip_mask_buf);
    self.pixmap.fill_rect(sr, &paint, Transform::identity(), mask);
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
    let mask = self.has_clip.then_some(&self.clip_mask_buf);
    self.pixmap.fill_rect(sr, &paint, Transform::identity(), mask);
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
      self.has_clip.then_some(&self.clip_mask_buf),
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
      self.has_clip.then_some(&self.clip_mask_buf),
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
      self.has_clip.then_some(&self.clip_mask_buf),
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
      self.has_clip.then_some(&self.clip_mask_buf),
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
      self.has_clip.then_some(&self.clip_mask_buf),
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
      self.has_clip.then_some(&self.clip_mask_buf),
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
      .draw_pixmap(0, 0, pm.as_ref(), &paint, xform, self.has_clip.then_some(&self.clip_mask_buf));
  }

  #[inline]
  fn rect_inside_clip(&self, x: f32, y: f32, w: f32, h: f32) -> bool {
    if !self.has_clip {
      return true;
    }
    let clip = self.active_clip();
    x >= clip.x && y >= clip.y && x + w <= clip.x + clip.w && y + h <= clip.y + clip.h
  }

  /// Fast integer-aligned SourceOver pixmap blit using direct integer/NEON blending
  /// (skips tiny-skia's f32 raster pipeline and transparent pixels/rows).
  pub fn draw_pixmap_aligned(&mut self, pm: &Pixmap, x: i32, y: i32, opacity: f32) {
    let op = (opacity.clamp(0.0, 1.0) * 255.0).round() as u32;
    if op == 0 {
      return;
    }
    let pw = pm.width() as i32;
    let ph = pm.height() as i32;
    if pw <= 0 || ph <= 0 {
      return;
    }

    // Clip bounds: integer-aligned clips can be handled directly; fractional clips fall back to tiny-skia.
    let clip = self.active_clip();
    if self.has_clip
      && (clip.x != clip.x.trunc()
        || clip.y != clip.y.trunc()
        || clip.w != clip.w.trunc()
        || clip.h != clip.h.trunc())
    {
      let mut paint = PixmapPaint::default();
      paint.opacity = opacity.clamp(0.0, 1.0);
      paint.quality = tiny_skia::FilterQuality::Nearest;
      self
        .pixmap
        .draw_pixmap(x, y, pm.as_ref(), &paint, Transform::identity(), Some(&self.clip_mask_buf));
      return;
    }

    let cx0 = (clip.x as i32).max(0);
    let cy0 = (clip.y as i32).max(0);
    let cx1 = ((clip.x + clip.w) as i32).min(LOGICAL_W as i32);
    let cy1 = ((clip.y + clip.h) as i32).min(LOGICAL_H as i32);

    let dx0 = x.max(cx0);
    let dy0 = y.max(cy0);
    let dx1 = (x + pw).min(cx1);
    let dy1 = (y + ph).min(cy1);
    if dx0 >= dx1 || dy0 >= dy1 {
      return;
    }

    let src_x0 = (dx0 - x) as usize;
    let src_y0 = (dy0 - y) as usize;
    let copy_w = (dx1 - dx0) as usize;
    let copy_h = (dy1 - dy0) as usize;
    let src_stride = pm.width() as usize;
    let src_px = pm.pixels();
    let dst_px = self.pixmap.pixels_mut();

    if op == 255 {
      for row in 0..copy_h {
        let s_off = (src_y0 + row) * src_stride + src_x0;
        let d_off = (dy0 as usize + row) * LOGICAL_W + dx0 as usize;
        blend_src_over_row(&src_px[s_off..s_off + copy_w], &mut dst_px[d_off..d_off + copy_w]);
      }
    } else {
      for row in 0..copy_h {
        let s_off = (src_y0 + row) * src_stride + src_x0;
        let d_off = (dy0 as usize + row) * LOGICAL_W + dx0 as usize;
        blend_src_over_row_opacity(&src_px[s_off..s_off + copy_w], &mut dst_px[d_off..d_off + copy_w], op);
      }
    }
  }

  pub fn draw_pixmap_tinted(&mut self, pm: &Pixmap, cx: f32, cy: f32, rotation_deg: f32, tint: Rgba) {
    if tint.a == 0 {
      return;
    }
    let w = pm.width();
    let h = pm.height();
    let hw = w as f32 * 0.5;
    let hh = h as f32 * 0.5;

    // Fast path: white tint needs no scratch copy/per-pixel multiply — use PixmapPaint opacity directly.
    if tint.r == 255 && tint.g == 255 && tint.b == 255 {
      let opacity = tint.a as f32 / 255.0;
      if rotation_deg == 0.0 {
        let tx = cx - hw;
        let ty = cy - hh;
        if tx == tx.trunc() && ty == ty.trunc() {
          self.draw_pixmap_aligned(pm, tx as i32, ty as i32, opacity);
          return;
        }
      }
      let mut paint = PixmapPaint::default();
      paint.opacity = opacity;
      paint.quality = tiny_skia::FilterQuality::Bilinear;
      let xform = Transform::from_translate(-hw, -hh)
        .post_rotate(rotation_deg)
        .post_translate(cx, cy);
      let mask = self.has_clip.then_some(&self.clip_mask_buf);
      self.pixmap.draw_pixmap(0, 0, pm.as_ref(), &paint, xform, mask);
      return;
    }

    let needs_alloc = self
      .tint_scratch
      .as_ref()
      .map(|s| s.width() != w || s.height() != h)
      .unwrap_or(true);
    if needs_alloc {
      let Some(scratch) = Pixmap::new(w, h) else {
        return;
      };
      self.tint_scratch = Some(scratch);
    }
    let tinted = self.tint_scratch.as_mut().unwrap();
    let src = pm.pixels();
    let dst = tinted.pixels_mut();
    let tr = tint.r as u32;
    let tg = tint.g as u32;
    let tb = tint.b as u32;
    let ta = tint.a as u32;
    for i in 0..src.len() {
      let p = src[i];
      let a = div255(p.alpha() as u32 * ta);
      if a == 0 {
        dst[i] = PremultipliedColorU8::TRANSPARENT;
        continue;
      }
      let r = div255(div255(p.red() as u32 * tr) * ta);
      let g = div255(div255(p.green() as u32 * tg) * ta);
      let b = div255(div255(p.blue() as u32 * tb) * ta);
      dst[i] = PremultipliedColorU8::from_rgba(r.min(a) as u8, g.min(a) as u8, b.min(a) as u8, a as u8)
        .unwrap_or(PremultipliedColorU8::TRANSPARENT);
    }
    let mut paint = PixmapPaint::default();
    paint.quality = tiny_skia::FilterQuality::Bilinear;
    let xform = Transform::from_translate(-hw, -hh)
      .post_rotate(rotation_deg)
      .post_translate(cx, cy);
    let mask = self.has_clip.then_some(&self.clip_mask_buf);
    self
      .pixmap
      .draw_pixmap(0, 0, tinted.as_ref(), &paint, xform, mask);
  }

  pub fn draw_icon(&mut self, assets: &mut Assets, rel: &str, x: f32, y: f32, w: u32, h: u32, opacity: f32) {
    if let Some(pm) = assets.icon(rel, w, h, false) {
      if x == x.trunc() && y == y.trunc() {
        self.draw_pixmap_aligned(pm, x as i32, y as i32, opacity);
        return;
      }
      let mut paint = PixmapPaint::default();
      paint.opacity = opacity.clamp(0.0, 1.0);
      paint.quality = tiny_skia::FilterQuality::Bilinear;
      let mask = if self.rect_inside_clip(x, y, pm.width() as f32, pm.height() as f32) {
        None
      } else {
        Some(&self.clip_mask_buf)
      };
      self
        .pixmap
        .draw_pixmap(0, 0, pm.as_ref(), &paint, Transform::from_translate(x, y), mask);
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
        .draw_pixmap(0, 0, pm.as_ref(), &paint, xform, self.has_clip.then_some(&self.clip_mask_buf));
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
    if let Some(pm) = assets.icon(rel, w, h, flip_x) {
      self.draw_pixmap_tinted(pm, cx, cy, rotation_deg, tint);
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
            let sa = div255(cov * ca);
            if sa == 0 {
              continue;
            }
            let idx = row_off + (gx0 + sx as i32) as usize;
            let dst = pixels[idx];
            let inv = 255 - sa;
            let out_r = div255(cr * sa + dst.red() as u32 * inv).min(255) as u8;
            let out_g = div255(cg * sa + dst.green() as u32 * inv).min(255) as u8;
            let out_b = div255(cb * sa + dst.blue() as u32 * inv).min(255) as u8;
            let out_a = div255(sa * 255 + dst.alpha() as u32 * inv).min(255) as u8;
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
    let line_h = size * FONT_SCALE * 0.76 * line_height;
    // Zero-allocation fast path for single-line unwrapped text (majority of HUD badges/labels).
    if !wrap && !text.contains('\n') {
      let start_y = match align_v {
        AlignV::Top => rect.y,
        AlignV::Middle => rect.y + (rect.h - line_h) * 0.5,
        AlignV::Bottom => rect.y + rect.h - line_h,
      };
      let x = match align_h {
        AlignH::Left => rect.x,
        AlignH::Center => {
          let (tw, _) = assets.measure_text(weight, size, text, letter_spacing);
          rect.x + (rect.w - tw) * 0.5
        }
        AlignH::Right => {
          let (tw, _) = assets.measure_text(weight, size, text, letter_spacing);
          rect.x + rect.w - tw
        }
      };
      self.draw_text_line(assets, weight, size, x, start_y, text, color, letter_spacing, shadow);
      return;
    }
    let lines = if wrap {
      assets.wrap_lines(weight, size, text, rect.w, letter_spacing)
    } else {
      text.split('\n').map(|s| s.to_string()).collect()
    };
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

  /// Copy a rectangular region of pixels from this canvas into a reusable buffer.
  pub fn copy_rect_to_buf(&self, dx0: usize, dy0: usize, w: usize, h: usize, out: &mut Vec<PremultipliedColorU8>) {
    out.clear();
    if w == 0 || h == 0 || dx0 + w > LOGICAL_W || dy0 + h > LOGICAL_H {
      return;
    }
    out.reserve(w * h);
    let pixels = self.pixmap.pixels();
    for dy in dy0..dy0 + h {
      let row = dy * LOGICAL_W + dx0;
      out.extend_from_slice(&pixels[row..row + w]);
    }
  }

  /// Blit a previously cached rectangular pixel buffer directly back into this canvas.
  pub fn blit_buf_to_rect(&mut self, dx0: usize, dy0: usize, w: usize, h: usize, buf: &[PremultipliedColorU8]) {
    if w == 0 || h == 0 || dx0 + w > LOGICAL_W || dy0 + h > LOGICAL_H || buf.len() < w * h {
      return;
    }
    let pixels = self.pixmap.pixels_mut();
    for y in 0..h {
      let dst_off = (dy0 + y) * LOGICAL_W + dx0;
      let src_off = y * w;
      pixels[dst_off..dst_off + w].copy_from_slice(&buf[src_off..src_off + w]);
    }
  }

  /// Direct fast CPU NV12 -> RGBA8888 blit from explicit `src_rect` (in source pixels) into `dst`,
  /// applying per-channel RGB contrast/gamma LUT and chroma saturation (matches `mici/onroad/cameraview.py`).
  /// Uses precomputed horizontal `x_map`, chroma LUTs, and baseline AArch64 NEON 16-px SIMD when available.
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

    let span_w = dx1 - dx0;
    let mut x_map = [-1i32; LOGICAL_W];
    let mut in_start = span_w;
    let mut in_end = 0usize;
    let mut max_sx = 0usize;
    for i in 0..span_w {
      let dx = dx0 + i;
      let mut u_frac = (dx as f32 + 0.5 - dst.x) / dst.w;
      if flip_x {
        u_frac = 1.0 - u_frac;
      }
      let sx_f = src_rect.x + u_frac * src_rect.w;
      if sx_f >= 0.0 && sx_f < src_w as f32 {
        let sx = sx_f as usize;
        x_map[i] = sx as i32;
        if in_start == span_w {
          in_start = i;
        }
        in_end = i + 1;
        if sx > max_sx {
          max_sx = sx;
        }
      }
    }

    // Precompute chroma contribution tables (exact parity with scalar formula).
    let use_i16_tables = sat_256.abs() <= 256;
    let mut r_cr_i32 = [0i32; 256];
    let mut b_cb_i32 = [0i32; 256];
    let mut g_cb_i32 = [0i32; 256];
    let mut g_cr_i32 = [0i32; 256];
    let mut r_cr_i16 = [0i16; 256];
    let mut b_cb_i16 = [0i16; 256];
    let mut g_cb_i16 = [0i16; 256];
    let mut g_cr_i16 = [0i16; 256];
    for c in 0..256usize {
      let sc = ((c as i32 - 128) * sat_256) >> 8;
      let rc = (359 * sc) >> 8;
      let bc = (454 * sc) >> 8;
      let gcb = 88 * sc;
      let gcr = 183 * sc;
      r_cr_i32[c] = rc;
      b_cb_i32[c] = bc;
      g_cb_i32[c] = gcb;
      g_cr_i32[c] = gcr;
      if use_i16_tables {
        r_cr_i16[c] = rc as i16;
        b_cb_i16[c] = bc as i16;
        g_cb_i16[c] = gcb as i16;
        g_cr_i16[c] = gcr as i16;
      }
    }
    let _ = (&r_cr_i16, &b_cb_i16, &g_cb_i16, &g_cr_i16);

    let pixels = self.pixmap.pixels_mut();
    let black = PremultipliedColorU8::from_rgba(0, 0, 0, 255).unwrap();
    for dy in dy0..dy1 {
      let v_frac = (dy as f32 + 0.5 - dst.y) / dst.h;
      let sy_f = src_rect.y + v_frac * src_rect.h;
      let dst_row = dy * LOGICAL_W;
      if sy_f < 0.0 || sy_f >= src_h as f32 || in_start >= in_end {
        pixels[dst_row + dx0..dst_row + dx1].fill(black);
        continue;
      }
      if in_start > 0 {
        pixels[dst_row + dx0..dst_row + dx0 + in_start].fill(black);
      }
      if in_end < span_w {
        pixels[dst_row + dx0 + in_end..dst_row + dx1].fill(black);
      }
      let sy = sy_f as usize;
      let y_row = sy * stride;
      let uv_row = (sy >> 1) * stride;
      let row_in_bounds = y_row + max_sx < y_plane.len() && uv_row + (max_sx & !1) + 1 < uv_plane.len();
      if row_in_bounds {
        let y_slice = &y_plane[y_row..];
        let uv_slice = &uv_plane[uv_row..];
        let dst_slice = &mut pixels[dst_row + dx0 + in_start..dst_row + dx0 + in_end];
        let x_slice = &x_map[in_start..in_end];

        #[cfg(target_arch = "aarch64")]
        if use_i16_tables {
          unsafe {
            blit_nv12_row_neon(
              y_slice,
              uv_slice,
              x_slice,
              dst_slice,
              &r_cr_i16,
              &b_cb_i16,
              &g_cb_i16,
              &g_cr_i16,
              rgb_lut,
            );
          }
          continue;
        }

        for i in 0..x_slice.len() {
          let sx = x_slice[i] as usize;
          // SAFETY: `row_in_bounds` verified `max_sx < y_slice.len()` and `(max_sx & !1) + 1 < uv_slice.len()`.
          let (yv, u, v) = unsafe {
            let uv_idx = sx & !1;
            (
              *y_slice.get_unchecked(sx) as i32,
              *uv_slice.get_unchecked(uv_idx) as usize,
              *uv_slice.get_unchecked(uv_idx + 1) as usize,
            )
          };
          let r = rgb_lut[(yv + r_cr_i32[v]).clamp(0, 255) as usize];
          let g = rgb_lut[(yv - ((g_cb_i32[u] + g_cr_i32[v]) >> 8)).clamp(0, 255) as usize];
          let b = rgb_lut[(yv + b_cb_i32[u]).clamp(0, 255) as usize];
          dst_slice[i] = PremultipliedColorU8::from_rgba(r, g, b, 255).unwrap();
        }
      } else {
        for i in in_start..in_end {
          let sx = x_map[i] as usize;
          let y_idx = y_row + sx;
          let uv_idx = uv_row + (sx & !1);
          if y_idx >= y_plane.len() || uv_idx + 1 >= uv_plane.len() {
            continue;
          }
          let yv = y_plane[y_idx] as i32;
          let u = uv_plane[uv_idx] as usize;
          let v = uv_plane[uv_idx + 1] as usize;
          let r = rgb_lut[(yv + r_cr_i32[v]).clamp(0, 255) as usize];
          let g = rgb_lut[(yv - ((g_cb_i32[u] + g_cr_i32[v]) >> 8)).clamp(0, 255) as usize];
          let b = rgb_lut[(yv + b_cb_i32[u]).clamp(0, 255) as usize];
          pixels[dst_row + dx0 + i] = PremultipliedColorU8::from_rgba(r, g, b, 255).unwrap();
        }
      }
    }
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
    // Precompute exact 256-entry color LUT (route highlight 127..=129, else round(v * 0.45)).
    let mut lut = [PremultipliedColorU8::TRANSPARENT; 256];
    for v in 0..256usize {
      let (r, g, b) = if (127..=129).contains(&v) {
        (72, 235, 132)
      } else {
        let dim = ((v as f32) * 0.45).round().clamp(0.0, 255.0) as u8;
        (dim, dim, dim)
      };
      lut[v] = PremultipliedColorU8::from_rgba(r, g, b, 255).unwrap();
    }
    // 1:1 pixel crop centered on ego X (src_w/2) with bottom edge 18px below ego Y (src_h*3/4 = 192)
    let ego_x = src_w as f32 * 0.5;
    let ego_y = src_h as f32 * 0.75;
    let crop_x0 = (ego_x - dst.w * 0.5).clamp(0.0, (src_w as f32 - dst.w).max(0.0));
    let crop_y0 = (ego_y + 18.0 - dst.h).clamp(0.0, (src_h as f32 - dst.h).max(0.0));
    let span_w = dx1 - dx0;
    let mut x_map = [0usize; LOGICAL_W];
    let mut max_sx = 0usize;
    for i in 0..span_w {
      let sx = (crop_x0 + ((dx0 + i) as f32 - dst.x)).clamp(0.0, (src_w - 1) as f32) as usize;
      x_map[i] = sx;
      if sx > max_sx {
        max_sx = sx;
      }
    }
    let pixels = self.pixmap.pixels_mut();
    for dy in dy0..dy1 {
      let sy = (crop_y0 + (dy as f32 - dst.y)).clamp(0.0, (src_h - 1) as f32) as usize;
      let dst_row = dy * LOGICAL_W + dx0;
      let src_row = sy * stride;
      if src_row + max_sx < gray.len() {
        let g_row = &gray[src_row..];
        for i in 0..span_w {
          let v = unsafe { *g_row.get_unchecked(x_map[i]) } as usize;
          pixels[dst_row + i] = lut[v];
        }
      } else {
        for i in 0..span_w {
          let v = *gray.get(src_row + x_map[i]).unwrap_or(&0) as usize;
          pixels[dst_row + i] = lut[v];
        }
      }
    }
  }

  pub fn save_png(&self, path: &Path) -> std::io::Result<()> {
    let file = File::create(path)?;
    self.write_png_to_file(file)
  }

  /// Atomically save a PNG to `path` via an `O_CREAT | O_EXCL | O_NOFOLLOW` temp file + `rename`,
  /// preventing symlink attacks in shared directories like `/tmp`.
  pub fn save_png_atomic_nofollow(&self, path: &Path) -> std::io::Result<()> {
    use std::os::unix::fs::OpenOptionsExt;
    use std::sync::atomic::{AtomicU64, Ordering};
    static SNAP_SEQ: AtomicU64 = AtomicU64::new(0);
    let parent = path.parent().unwrap_or_else(|| Path::new("/tmp"));
    let name = path
      .file_name()
      .and_then(|n| n.to_str())
      .unwrap_or("snapshot.png");
    let seq = SNAP_SEQ.fetch_add(1, Ordering::Relaxed);
    let tmp = parent.join(format!(".{}.{}.{:x}.tmp", name, std::process::id(), seq));
    let file = fs::OpenOptions::new()
      .write(true)
      .create_new(true)
      .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC)
      .mode(0o644)
      .open(&tmp)?;
    let res = self.write_png_to_file(file).and_then(|()| fs::rename(&tmp, path));
    if res.is_err() {
      let _ = fs::remove_file(&tmp);
    }
    res
  }

  fn write_png_to_file(&self, file: File) -> std::io::Result<()> {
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

#[inline(always)]
fn div255(x: u32) -> u32 {
  // Exact for all x in 0..=65025 (255*255): identical to (x + 127) / 255 without hardware division.
  let t = x + 128;
  (t + (t >> 8)) >> 8
}

/// Premultiplied SourceOver row blend (`opacity == 1.0`), skipping transparent spans and using NEON on aarch64.
fn blend_src_over_row(src: &[PremultipliedColorU8], dst: &mut [PremultipliedColorU8]) {
  debug_assert_eq!(src.len(), dst.len());
  let n = src.len();
  let mut i = 0usize;

  #[cfg(target_arch = "aarch64")]
  unsafe {
    use std::arch::aarch64::*;
    let alpha_splat_bytes: [u8; 16] = [3, 3, 3, 3, 7, 7, 7, 7, 11, 11, 11, 11, 15, 15, 15, 15];
    let alpha_splat = vld1q_u8(alpha_splat_bytes.as_ptr());
    let c255 = vdupq_n_u8(255);
    let c128_16 = vdupq_n_u16(128);
    let sp = src.as_ptr() as *const u8;
    let dp = dst.as_mut_ptr() as *mut u8;

    while i + 4 <= n {
      let s = vld1q_u8(sp.add(i * 4));
      let s_u32 = vreinterpretq_u32_u8(s);
      if vmaxvq_u32(s_u32) == 0 {
        i += 4;
        continue;
      }
      let sa = vqtbl1q_u8(s, alpha_splat);
      if vminvq_u8(sa) == 255 {
        vst1q_u8(dp.add(i * 4), s);
        i += 4;
        continue;
      }
      let d = vld1q_u8(dp.add(i * 4));
      let inv = vsubq_u8(c255, sa);

      let p_lo = vmull_u8(vget_low_u8(d), vget_low_u8(inv));
      let t_lo = vaddq_u16(p_lo, c128_16);
      let r_lo = vshrn_n_u16::<8>(vaddq_u16(t_lo, vshrq_n_u16::<8>(t_lo)));

      let p_hi = vmull_u8(vget_high_u8(d), vget_high_u8(inv));
      let t_hi = vaddq_u16(p_hi, c128_16);
      let r_hi = vshrn_n_u16::<8>(vaddq_u16(t_hi, vshrq_n_u16::<8>(t_hi)));

      let out = vqaddq_u8(s, vcombine_u8(r_lo, r_hi));
      vst1q_u8(dp.add(i * 4), out);
      i += 4;
    }
  }

  while i < n {
    let s = src[i];
    let sa = s.alpha() as u32;
    if sa == 0 {
      i += 1;
      continue;
    }
    if sa == 255 {
      dst[i] = s;
      i += 1;
      continue;
    }
    let d = dst[i];
    let inv = 255 - sa;
    let out_a = (sa + div255(d.alpha() as u32 * inv)).min(255) as u8;
    let out_r = (s.red() as u32 + div255(d.red() as u32 * inv)).min(out_a as u32) as u8;
    let out_g = (s.green() as u32 + div255(d.green() as u32 * inv)).min(out_a as u32) as u8;
    let out_b = (s.blue() as u32 + div255(d.blue() as u32 * inv)).min(out_a as u32) as u8;
    dst[i] = PremultipliedColorU8::from_rgba(out_r, out_g, out_b, out_a).unwrap_or(d);
    i += 1;
  }
}

/// Premultiplied SourceOver row blend with scalar opacity (`op in 1..255`).
fn blend_src_over_row_opacity(src: &[PremultipliedColorU8], dst: &mut [PremultipliedColorU8], op: u32) {
  debug_assert_eq!(src.len(), dst.len());
  for i in 0..src.len() {
    let s = src[i];
    let sa_raw = s.alpha() as u32;
    if sa_raw == 0 {
      continue;
    }
    let sa = div255(sa_raw * op);
    if sa == 0 {
      continue;
    }
    let sr = div255(s.red() as u32 * op);
    let sg = div255(s.green() as u32 * op);
    let sb = div255(s.blue() as u32 * op);
    let d = dst[i];
    let inv = 255 - sa;
    let out_a = (sa + div255(d.alpha() as u32 * inv)).min(255) as u8;
    let out_r = (sr + div255(d.red() as u32 * inv)).min(out_a as u32) as u8;
    let out_g = (sg + div255(d.green() as u32 * inv)).min(out_a as u32) as u8;
    let out_b = (sb + div255(d.blue() as u32 * inv)).min(out_a as u32) as u8;
    dst[i] = PremultipliedColorU8::from_rgba(out_r, out_g, out_b, out_a).unwrap_or(d);
  }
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

#[cfg(target_arch = "aarch64")]
#[inline]
unsafe fn lut256_neon(
  idx: std::arch::aarch64::uint8x16_t,
  t0: std::arch::aarch64::uint8x16x4_t,
  t1: std::arch::aarch64::uint8x16x4_t,
  t2: std::arch::aarch64::uint8x16x4_t,
  t3: std::arch::aarch64::uint8x16x4_t,
  c64: std::arch::aarch64::uint8x16_t,
  c128: std::arch::aarch64::uint8x16_t,
  c192: std::arch::aarch64::uint8x16_t,
) -> std::arch::aarch64::uint8x16_t {
  use std::arch::aarch64::*;
  // `vqtbl4q_u8` returns 0 for any index >= 64; wrapping unsigned subtract shifts each 64-entry quadrant to 0..63.
  let r0 = vqtbl4q_u8(t0, idx);
  let r1 = vqtbl4q_u8(t1, vsubq_u8(idx, c64));
  let r2 = vqtbl4q_u8(t2, vsubq_u8(idx, c128));
  let r3 = vqtbl4q_u8(t3, vsubq_u8(idx, c192));
  vorrq_u8(vorrq_u8(r0, r1), vorrq_u8(r2, r3))
}

#[cfg(target_arch = "aarch64")]
unsafe fn blit_nv12_row_neon(
  y_slice: &[u8],
  uv_slice: &[u8],
  x_slice: &[i32],
  dst_slice: &mut [PremultipliedColorU8],
  r_cr: &[i16; 256],
  b_cb: &[i16; 256],
  g_cb: &[i16; 256],
  g_cr: &[i16; 256],
  rgb_lut: &[u8; 256],
) {
  use std::arch::aarch64::*;

  let lp = rgb_lut.as_ptr();
  let t0 = uint8x16x4_t(vld1q_u8(lp), vld1q_u8(lp.add(16)), vld1q_u8(lp.add(32)), vld1q_u8(lp.add(48)));
  let t1 = uint8x16x4_t(vld1q_u8(lp.add(64)), vld1q_u8(lp.add(80)), vld1q_u8(lp.add(96)), vld1q_u8(lp.add(112)));
  let t2 = uint8x16x4_t(vld1q_u8(lp.add(128)), vld1q_u8(lp.add(144)), vld1q_u8(lp.add(160)), vld1q_u8(lp.add(176)));
  let t3 = uint8x16x4_t(vld1q_u8(lp.add(192)), vld1q_u8(lp.add(208)), vld1q_u8(lp.add(224)), vld1q_u8(lp.add(240)));
  let c64 = vdupq_n_u8(64);
  let c128 = vdupq_n_u8(128);
  let c192 = vdupq_n_u8(192);
  let alpha = vdupq_n_u8(255);

  let n = x_slice.len();
  let mut i = 0usize;
  let dst_bytes = dst_slice.as_mut_ptr() as *mut u8;

  while i + 16 <= n {
    let mut y_arr = [0i16; 16];
    let mut r_arr = [0i16; 16];
    let mut b_arr = [0i16; 16];
    let mut gcb_arr = [0i16; 16];
    let mut gcr_arr = [0i16; 16];
    for k in 0..16 {
      let sx = *x_slice.get_unchecked(i + k) as usize;
      let uv_idx = sx & !1;
      y_arr[k] = *y_slice.get_unchecked(sx) as i16;
      let u = *uv_slice.get_unchecked(uv_idx) as usize;
      let v = *uv_slice.get_unchecked(uv_idx + 1) as usize;
      r_arr[k] = *r_cr.get_unchecked(v);
      b_arr[k] = *b_cb.get_unchecked(u);
      gcb_arr[k] = *g_cb.get_unchecked(u);
      gcr_arr[k] = *g_cr.get_unchecked(v);
    }

    // First 8 pixels
    let y0 = vld1q_s16(y_arr.as_ptr());
    let r0 = vqmovun_s16(vaddq_s16(y0, vld1q_s16(r_arr.as_ptr())));
    let b0 = vqmovun_s16(vaddq_s16(y0, vld1q_s16(b_arr.as_ptr())));
    let gcb0 = vld1q_s16(gcb_arr.as_ptr());
    let gcr0 = vld1q_s16(gcr_arr.as_ptr());
    let gshift0 = vcombine_s16(
      vshrn_n_s32::<8>(vaddl_s16(vget_low_s16(gcb0), vget_low_s16(gcr0))),
      vshrn_n_s32::<8>(vaddl_s16(vget_high_s16(gcb0), vget_high_s16(gcr0))),
    );
    let g0 = vqmovun_s16(vsubq_s16(y0, gshift0));

    // Next 8 pixels
    let y1 = vld1q_s16(y_arr.as_ptr().add(8));
    let r1 = vqmovun_s16(vaddq_s16(y1, vld1q_s16(r_arr.as_ptr().add(8))));
    let b1 = vqmovun_s16(vaddq_s16(y1, vld1q_s16(b_arr.as_ptr().add(8))));
    let gcb1 = vld1q_s16(gcb_arr.as_ptr().add(8));
    let gcr1 = vld1q_s16(gcr_arr.as_ptr().add(8));
    let gshift1 = vcombine_s16(
      vshrn_n_s32::<8>(vaddl_s16(vget_low_s16(gcb1), vget_low_s16(gcr1))),
      vshrn_n_s32::<8>(vaddl_s16(vget_high_s16(gcb1), vget_high_s16(gcr1))),
    );
    let g1 = vqmovun_s16(vsubq_s16(y1, gshift1));

    // Apply 256-entry RGB gamma/contrast LUT in NEON and store 16 RGBA pixels (64 bytes) via ST4.
    let r_out = lut256_neon(vcombine_u8(r0, r1), t0, t1, t2, t3, c64, c128, c192);
    let g_out = lut256_neon(vcombine_u8(g0, g1), t0, t1, t2, t3, c64, c128, c192);
    let b_out = lut256_neon(vcombine_u8(b0, b1), t0, t1, t2, t3, c64, c128, c192);
    vst4q_u8(dst_bytes.add(i * 4), uint8x16x4_t(r_out, g_out, b_out, alpha));
    i += 16;
  }

  while i < n {
    let sx = *x_slice.get_unchecked(i) as usize;
    let uv_idx = sx & !1;
    let yv = *y_slice.get_unchecked(sx) as i32;
    let u = *uv_slice.get_unchecked(uv_idx) as usize;
    let v = *uv_slice.get_unchecked(uv_idx + 1) as usize;
    let r = rgb_lut[(yv + *r_cr.get_unchecked(v) as i32).clamp(0, 255) as usize];
    let g = rgb_lut[(yv - ((*g_cb.get_unchecked(u) as i32 + *g_cr.get_unchecked(v) as i32) >> 8)).clamp(0, 255) as usize];
    let b = rgb_lut[(yv + *b_cb.get_unchecked(u) as i32).clamp(0, 255) as usize];
    *dst_slice.get_unchecked_mut(i) = PremultipliedColorU8::from_rgba(r, g, b, 255).unwrap();
    i += 1;
  }
}

#[cfg(test)]
pub(crate) mod test_helpers {
  use super::*;

  pub(crate) fn blit_nv12_reference(
    canvas: &mut Canvas,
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
    let clip = canvas.active_clip();
    let dx0 = dst.x.max(clip.x).floor().max(0.0) as usize;
    let dy0 = dst.y.max(clip.y).floor().max(0.0) as usize;
    let dx1 = (dst.x + dst.w).min(clip.x + clip.w).ceil().min(LOGICAL_W as f32) as usize;
    let dy1 = (dst.y + dst.h).min(clip.y + clip.h).ceil().min(LOGICAL_H as f32) as usize;
    let pixels = canvas.pixmap.pixels_mut();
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

  pub(crate) fn rebuild_clip_mask_uncached(canvas: &mut Canvas, r: RectF) {
    canvas.clip_mask_buf.data_mut().fill(0);
    if let Some(sr) = Rect::from_xywh(r.x, r.y, r.w.max(0.001), r.h.max(0.001)) {
      let path = PathBuilder::from_rect(sr);
      canvas
        .clip_mask_buf
        .fill_path(&path, FillRule::Winding, false, Transform::identity());
    }
    canvas.has_clip = true;
  }

  pub(crate) fn draw_icon_old_bilinear_masked(
    canvas: &mut Canvas,
    assets: &mut Assets,
    rel: &str,
    x: f32,
    y: f32,
    w: u32,
    h: u32,
    opacity: f32,
  ) {
    let _alloc = rel.to_string();
    if let Some(pm) = assets.icon(&_alloc, w, h, false) {
      let mut paint = PixmapPaint::default();
      paint.opacity = opacity.clamp(0.0, 1.0);
      paint.quality = tiny_skia::FilterQuality::Bilinear;
      canvas.pixmap.draw_pixmap(
        0,
        0,
        pm.as_ref(),
        &paint,
        Transform::from_translate(x, y),
        canvas.has_clip.then_some(&canvas.clip_mask_buf),
      );
    }
  }
}

#[cfg(test)]
mod tests {
  use super::test_helpers::blit_nv12_reference;
  use super::*;

  #[test]
  fn blit_nv12_src_bit_exact_vs_reference() {
    let w = 640usize;
    let h = 360usize;
    let stride = 640usize;
    let mut y = vec![0u8; stride * h];
    let mut uv = vec![0u8; stride * (h / 2)];
    for r in 0..h {
      for c in 0..w {
        // Cover full 0..255 dynamic range including extremes (0, 128, 255)
        y[r * stride + c] = ((r * 7 + c * 13) & 0xFF) as u8;
      }
    }
    for r in 0..h / 2 {
      for c in (0..w).step_by(2) {
        uv[r * stride + c] = if c == 0 { 0 } else if c == 2 { 255 } else { ((r * 19 + c * 5) & 0xFF) as u8 };
        uv[r * stride + c + 1] = if c == 0 { 255 } else if c == 2 { 0 } else { ((r * 11 + c * 23) & 0xFF) as u8 };
      }
    }
    let lut = build_road_y_lut();
    let dst = RectF::new(92.0, 0.0, 444.0, 240.0);

    for &(sat_256, flip_x, src_rect) in &[
      (51, false, RectF::new(50.5, 30.25, 444.0, 240.0)),
      (256, false, RectF::new(50.5, 30.25, 444.0, 240.0)),
      (256, true, RectF::new(-12.0, -4.0, 664.0, 368.0)),
      (51, true, RectF::new(100.0, 50.0, 422.8, 228.5)),
    ] {
      let mut fast = Canvas::new();
      let mut refc = Canvas::new();
      fast.clear(Rgba::BLACK);
      refc.clear(Rgba::BLACK);
      fast.push_clip(dst);
      refc.push_clip(dst);
      fast.blit_nv12_src(&y, &uv, w, h, stride, src_rect, dst, flip_x, sat_256, &lut);
      blit_nv12_reference(&mut refc, &y, &uv, w, h, stride, src_rect, dst, flip_x, sat_256, &lut);
      assert_eq!(
        fast.data(),
        refc.data(),
        "blit_nv12_src mismatch for sat_256={sat_256} flip_x={flip_x}"
      );
    }
  }

  #[test]
  fn clip_mask_cache_and_fast_integer_fill_exact() {
    let mut c = Canvas::new();
    let r1 = RectF::new(92.0, 0.0, 444.0, 240.0);
    c.push_clip(r1);
    let m_first = c.clip_mask_buf.data().to_vec();
    c.pop_clip();
    // Pushing identical rect again must hit cache and stay identical
    c.push_clip(r1);
    assert_eq!(c.clip_mask_buf.data(), m_first.as_slice());
    // Spot check inside/outside clip mask
    assert_eq!(m_first[0 * LOGICAL_W + 91], 0);
    assert_eq!(m_first[0 * LOGICAL_W + 92], 255);
    assert_eq!(m_first[239 * LOGICAL_W + 535], 255);
  }
}

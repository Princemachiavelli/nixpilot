// Exact bit-for-bit CPU replacement for dm_warp_1344x760_tinygrad.pkl + ONNX nodes 3..8
// (luma nearest-neighbor warp with border_fill=16, fused with 4x4 space-to-depth into NHWC (240,360,16)).
// Zero external dependencies; compiles cleanly with gcc/clang -O3 on ARM64 & x86_64.
#include <math.h>
#include <stdint.h>
#include <stddef.h>

typedef struct {
  int cam_w, cam_h, stride;
  int dst_w, dst_h;       // 1440, 960
  uint8_t border_fill;    // 16
  // Separable LUT when M_inv is diagonal+translation (standard openpilot dm_warp):
  int is_separable;
  int16_t x_lut[1440];    // -1 if out of bounds
  int16_t y_lut[960];     // -1 if out of bounds
  // Fallback general 3x3 homography LUT (offset into src, or -1 if OOB)
  int32_t full_lut[960 * 1440];
} DmWarpPlan;

// Match tinygrad Tensor.round() which uses IEEE round-to-nearest-even (rint/nearbyintf).
static inline int round_even(float v) {
  return (int)nearbyintf(v);
}

void dm_warp_init(DmWarpPlan *p, int cam_w, int cam_h, int stride,
                  const float M_inv[9], uint8_t border_fill) {
  p->cam_w = cam_w;
  p->cam_h = cam_h;
  p->stride = stride;
  p->dst_w = 1440;
  p->dst_h = 960;
  p->border_fill = border_fill;

  int sep = (M_inv[1] == 0.0f && M_inv[3] == 0.0f &&
             M_inv[6] == 0.0f && M_inv[7] == 0.0f && M_inv[8] != 0.0f);
  p->is_separable = sep;
  if (sep) {
    float inv_w = 1.0f / M_inv[8];
    for (int x = 0; x < 1440; ++x) {
      int xr = round_even((M_inv[0] * (float)x + M_inv[2]) * inv_w);
      p->x_lut[x] = (xr >= 0 && xr < cam_w) ? (int16_t)xr : (int16_t)-1;
    }
    for (int y = 0; y < 960; ++y) {
      int yr = round_even((M_inv[4] * (float)y + M_inv[5]) * inv_w);
      p->y_lut[y] = (yr >= 0 && yr < cam_h) ? (int16_t)yr : (int16_t)-1;
    }
  } else {
    for (int y = 0; y < 960; ++y) {
      for (int x = 0; x < 1440; ++x) {
        float w = M_inv[6] * x + M_inv[7] * y + M_inv[8];
        int xr = round_even((M_inv[0] * x + M_inv[1] * y + M_inv[2]) / w);
        int yr = round_even((M_inv[3] * x + M_inv[4] * y + M_inv[5]) / w);
        p->full_lut[y * 1440 + x] =
            (xr >= 0 && xr < cam_w && yr >= 0 && yr < cam_h)
                ? (yr * stride + xr) : -1;
      }
    }
  }
}

// Plain 960x1440 uint8 output (for 1-to-1 bit-exact check against dm_warp_1344x760_tinygrad.pkl)
void dm_warp_luma_u8(const DmWarpPlan *p, const uint8_t *src, uint8_t *dst) {
  const uint8_t fill = p->border_fill;
  if (p->is_separable) {
    for (int y = 0; y < 960; ++y) {
      uint8_t *row_out = dst + (size_t)y * 1440;
      int yr = p->y_lut[y];
      if (yr < 0) {
        for (int x = 0; x < 1440; ++x) row_out[x] = fill;
      } else {
        const uint8_t *row_in = src + (size_t)yr * p->stride;
        for (int x = 0; x < 1440; ++x) {
          int xr = p->x_lut[x];
          row_out[x] = (xr >= 0) ? row_in[xr] : fill;
        }
      }
    }
  } else {
    for (int i = 0; i < 960 * 1440; ++i) {
      int idx = p->full_lut[i];
      dst[i] = (idx >= 0) ? src[idx] : fill;
    }
  }
}

// Fused dm_warp + 4x4 space-to-depth directly to NHWC (240, 360, 16) float32 in [0, 1]
// Exact channel order matching ONNX nodes 5..8:
//   view(960, 360, 4) -> transpose(0,2,1,3) -> (360, 960, 4)
//   -> reshape(360, 240, 16) where ch = dy*4 + dx (dy in 0..3 row, dx in 0..3 col)
//   -> transpose(0,3,2,1) gives NCHW (1, 16, 240, 360); SNPE NHWC is (240, 360, 16)!
void dm_warp_s2d_nhwc_f32(const DmWarpPlan *p, const uint8_t *src, float *dst_nhwc) {
  static float lut_f32[256];
  static int lut_ready = 0;
  if (!lut_ready) {
    for (int i = 0; i < 256; ++i) lut_f32[i] = (float)i * (1.0f / 255.0f);
    lut_ready = 1;
  }
  const float fill_f = lut_f32[p->border_fill];

  if (p->is_separable) {
    for (int by = 0; by < 240; ++by) {
      const uint8_t *rows[4];
      for (int dy = 0; dy < 4; ++dy) {
        int yr = p->y_lut[by * 4 + dy];
        rows[dy] = (yr >= 0) ? (src + (size_t)yr * p->stride) : NULL;
      }
      float *out_row = dst_nhwc + (size_t)by * 360 * 16;
      for (int bx = 0; bx < 360; ++bx) {
        int x0 = p->x_lut[bx * 4 + 0];
        int x1 = p->x_lut[bx * 4 + 1];
        int x2 = p->x_lut[bx * 4 + 2];
        int x3 = p->x_lut[bx * 4 + 3];
        float *o = out_row + (size_t)bx * 16;
        for (int dy = 0; dy < 4; ++dy) {
          const uint8_t *r = rows[dy];
          if (r) {
            o[dy * 4 + 0] = (x0 >= 0) ? lut_f32[r[x0]] : fill_f;
            o[dy * 4 + 1] = (x1 >= 0) ? lut_f32[r[x1]] : fill_f;
            o[dy * 4 + 2] = (x2 >= 0) ? lut_f32[r[x2]] : fill_f;
            o[dy * 4 + 3] = (x3 >= 0) ? lut_f32[r[x3]] : fill_f;
          } else {
            o[dy * 4 + 0] = fill_f;
            o[dy * 4 + 1] = fill_f;
            o[dy * 4 + 2] = fill_f;
            o[dy * 4 + 3] = fill_f;
          }
        }
      }
    }
  } else {
    for (int by = 0; by < 240; ++by) {
      for (int bx = 0; bx < 360; ++bx) {
        float *o = dst_nhwc + ((size_t)by * 360 + bx) * 16;
        for (int dy = 0; dy < 4; ++dy) {
          int y = by * 4 + dy;
          for (int dx = 0; dx < 4; ++dx) {
            int idx = p->full_lut[y * 1440 + bx * 4 + dx];
            o[dy * 4 + dx] = (idx >= 0) ? lut_f32[src[idx]] : fill_f;
          }
        }
      }
    }
  }
}

// Same fused warp + 4x4 s2d into uint8 NHWC (240, 360, 16) for zero-float Tf8 input
void dm_warp_s2d_nhwc_u8(const DmWarpPlan *p, const uint8_t *src, uint8_t *dst_nhwc) {
  const uint8_t fill = p->border_fill;
  if (p->is_separable) {
    for (int by = 0; by < 240; ++by) {
      const uint8_t *rows[4];
      for (int dy = 0; dy < 4; ++dy) {
        int yr = p->y_lut[by * 4 + dy];
        rows[dy] = (yr >= 0) ? (src + (size_t)yr * p->stride) : NULL;
      }
      uint8_t *out_row = dst_nhwc + (size_t)by * 360 * 16;
      for (int bx = 0; bx < 360; ++bx) {
        int x0 = p->x_lut[bx * 4 + 0];
        int x1 = p->x_lut[bx * 4 + 1];
        int x2 = p->x_lut[bx * 4 + 2];
        int x3 = p->x_lut[bx * 4 + 3];
        uint8_t *o = out_row + (size_t)bx * 16;
        for (int dy = 0; dy < 4; ++dy) {
          const uint8_t *r = rows[dy];
          if (r) {
            o[dy * 4 + 0] = (x0 >= 0) ? r[x0] : fill;
            o[dy * 4 + 1] = (x1 >= 0) ? r[x1] : fill;
            o[dy * 4 + 2] = (x2 >= 0) ? r[x2] : fill;
            o[dy * 4 + 3] = (x3 >= 0) ? r[x3] : fill;
          } else {
            o[dy * 4 + 0] = fill;
            o[dy * 4 + 1] = fill;
            o[dy * 4 + 2] = fill;
            o[dy * 4 + 3] = fill;
          }
        }
      }
    }
  }
}

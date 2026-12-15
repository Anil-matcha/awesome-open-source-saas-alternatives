//! Pixels: X11 ZPixmap (or PipeWire BGRx/RGBx) rows to RGB, a black canvas
//! that only the target's windows are pasted on (Private mode), downscaling
//! and JPEG. Pure, so it is tested on any OS.

/// How one pixel is laid out in the source image.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PixelFormat {
    /// 24 or 32 (X11 depth 24 and 32 visuals use 32; some servers pack 24).
    pub bits_per_pixel: u8,
    pub red_mask: u32,
    pub green_mask: u32,
    pub blue_mask: u32,
    /// Image byte order: true for LSBFirst (little endian).
    pub lsb_first: bool,
}

impl PixelFormat {
    /// The common X11 TrueColor layout on little-endian machines (BGRX bytes).
    pub const BGRX: PixelFormat = PixelFormat {
        bits_per_pixel: 32,
        red_mask: 0x00ff_0000,
        green_mask: 0x0000_ff00,
        blue_mask: 0x0000_00ff,
        lsb_first: true,
    };
    /// PipeWire `RGBx` / `RGBA` (bytes R, G, B, X).
    pub const RGBX: PixelFormat = PixelFormat {
        bits_per_pixel: 32,
        red_mask: 0x0000_00ff,
        green_mask: 0x0000_ff00,
        blue_mask: 0x00ff_0000,
        lsb_first: true,
    };
}

fn channel(pixel: u32, mask: u32) -> u8 {
    if mask == 0 {
        return 0;
    }
    let shift = mask.trailing_zeros();
    let bits = (mask >> shift).count_ones();
    let v = (pixel & mask) >> shift;
    if bits >= 8 {
        (v >> (bits - 8)) as u8
    } else {
        ((v * 255) / ((1 << bits) - 1)) as u8
    }
}

/// Rows of `stride` bytes to tightly packed RGB.
pub fn to_rgb(data: &[u8], width: u32, height: u32, stride: usize, f: PixelFormat) -> Result<Vec<u8>, String> {
    let bytes = match f.bits_per_pixel {
        32 => 4,
        24 => 3,
        other => return Err(format!("unsupported pixel size: {other} bits")),
    };
    let (w, h) = (width as usize, height as usize);
    if stride < w * bytes || data.len() < stride * h.saturating_sub(1) + w * bytes {
        return Err("short image".into());
    }
    let mut out = Vec::with_capacity(w * h * 3);
    for y in 0..h {
        let row = &data[y * stride..y * stride + w * bytes];
        for px in row.chunks_exact(bytes) {
            let mut v = 0u32;
            for (i, b) in px.iter().enumerate() {
                let shift = if f.lsb_first { 8 * i } else { 8 * (bytes - 1 - i) };
                v |= (*b as u32) << shift;
            }
            out.extend_from_slice(&[
                channel(v, f.red_mask),
                channel(v, f.green_mask),
                channel(v, f.blue_mask),
            ]);
        }
    }
    Ok(out)
}

/// X11 scanline length in bytes for a ZPixmap row.
pub fn x11_stride(width: u32, bits_per_pixel: u8, scanline_pad: u8) -> usize {
    let bits = width as usize * bits_per_pixel as usize;
    let pad = scanline_pad.max(8) as usize;
    bits.div_ceil(pad) * pad / 8
}

/// An RGB image. Private-mode frames start black: only the target's pixels
/// are pasted in, so nothing else can show.
#[derive(Debug, Clone, PartialEq)]
pub struct Canvas {
    pub width: u32,
    pub height: u32,
    pub rgb: Vec<u8>,
}

impl Canvas {
    pub fn black(width: u32, height: u32) -> Canvas {
        Canvas {
            width,
            height,
            rgb: vec![0; width as usize * height as usize * 3],
        }
    }

    /// Paste `src` (RGB, `sw` x `sh`) with its top-left at (`dx`, `dy`) in
    /// canvas pixels, writing only inside `clip` (`[x, y, w, h]`, canvas
    /// pixels). Returns the number of pixels written.
    pub fn paste(&mut self, src: &[u8], sw: u32, sh: u32, dx: i64, dy: i64, clip: [i64; 4]) -> usize {
        let x1 = dx.max(clip[0]).max(0);
        let y1 = dy.max(clip[1]).max(0);
        let x2 = (dx + sw as i64).min(clip[0] + clip[2]).min(self.width as i64);
        let y2 = (dy + sh as i64).min(clip[1] + clip[3]).min(self.height as i64);
        if x2 <= x1 || y2 <= y1 || src.len() < sw as usize * sh as usize * 3 {
            return 0;
        }
        let n = (x2 - x1) as usize;
        for y in y1..y2 {
            let s = (((y - dy) as usize) * sw as usize + (x1 - dx) as usize) * 3;
            let d = ((y as usize) * self.width as usize + x1 as usize) * 3;
            self.rgb[d..d + n * 3].copy_from_slice(&src[s..s + n * 3]);
        }
        n * (y2 - y1) as usize
    }

    /// Box-average down by an integer factor so the width is at most `max_w`.
    pub fn fit_width(self, max_w: u32) -> Canvas {
        if self.width <= max_w || max_w == 0 {
            return self;
        }
        let k = self.width.div_ceil(max_w) as usize;
        let (w, h) = (self.width as usize / k, self.height as usize / k);
        let mut rgb = vec![0u8; w * h * 3];
        for y in 0..h {
            for x in 0..w {
                let mut sum = [0u32; 3];
                for yy in 0..k {
                    let row = (y * k + yy) * self.width as usize;
                    for xx in 0..k {
                        let p = (row + x * k + xx) * 3;
                        for (s, v) in sum.iter_mut().zip(&self.rgb[p..p + 3]) {
                            *s += *v as u32;
                        }
                    }
                }
                let d = (y * w + x) * 3;
                for (out, s) in rgb[d..d + 3].iter_mut().zip(sum) {
                    *out = (s / (k * k) as u32) as u8;
                }
            }
        }
        Canvas {
            width: w as u32,
            height: h as u32,
            rgb,
        }
    }

    pub fn jpeg(&self, quality: u8) -> Result<Vec<u8>, String> {
        let (w, h) = (u16::try_from(self.width), u16::try_from(self.height));
        let (Ok(w), Ok(h)) = (w, h) else {
            return Err("frame too large for JPEG".into());
        };
        let mut out = Vec::new();
        jpeg_encoder::Encoder::new(&mut out, quality)
            .encode(&self.rgb, w, h, jpeg_encoder::ColorType::Rgb)
            .map_err(|e| format!("jpeg: {e}"))?;
        Ok(out)
    }
}

/// Global points `[x, y, w, h]` to canvas pixels for a canvas showing `region`.
pub fn to_canvas(rect: [f64; 4], region: [f64; 4], size: [u32; 2]) -> [i64; 4] {
    let sx = size[0] as f64 / region[2];
    let sy = size[1] as f64 / region[3];
    let x = ((rect[0] - region[0]) * sx).round() as i64;
    let y = ((rect[1] - region[1]) * sy).round() as i64;
    [x, y, (rect[2] * sx).round() as i64, (rect[3] * sy).round() as i64]
}

/// Frames wider than this are scaled down before encoding.
pub const MAX_FRAME_WIDTH: u32 = 1920;
pub const JPEG_QUALITY: u8 = 70;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts_x11_and_pipewire_layouts() {
        // Two BGRX pixels: red, then blue; 4 bytes of row padding.
        let data = [0, 0, 255, 0, 255, 0, 0, 0, 9, 9, 9, 9];
        assert_eq!(
            to_rgb(&data, 2, 1, 12, PixelFormat::BGRX).unwrap(),
            vec![255, 0, 0, 0, 0, 255]
        );
        let rgbx = [10, 20, 30, 0];
        assert_eq!(to_rgb(&rgbx, 1, 1, 4, PixelFormat::RGBX).unwrap(), vec![10, 20, 30]);
        let msb = PixelFormat {
            lsb_first: false,
            ..PixelFormat::BGRX
        };
        assert_eq!(to_rgb(&[0, 1, 2, 3], 1, 1, 4, msb).unwrap(), vec![1, 2, 3]);
        let rgb565 = PixelFormat {
            bits_per_pixel: 32,
            red_mask: 0xf800,
            green_mask: 0x07e0,
            blue_mask: 0x1f,
            lsb_first: true,
        };
        assert_eq!(
            to_rgb(&[0xff, 0xff, 0, 0], 1, 1, 4, rgb565).unwrap(),
            vec![255, 255, 255]
        );
        assert!(
            to_rgb(&data, 4, 1, 12, PixelFormat::BGRX).is_err(),
            "row longer than the stride"
        );
        assert!(to_rgb(&data, 3, 2, 12, PixelFormat::BGRX).is_err(), "short image");
        assert!(
            to_rgb(
                &data,
                1,
                1,
                4,
                PixelFormat {
                    bits_per_pixel: 16,
                    ..PixelFormat::BGRX
                }
            )
            .is_err()
        );
        assert_eq!(x11_stride(3, 32, 32), 12);
        assert_eq!(x11_stride(3, 24, 32), 12);
    }

    #[test]
    fn paste_writes_only_inside_the_clip() {
        let mut c = Canvas::black(4, 4);
        let white = vec![255u8; 3 * 3 * 3];
        // A 3x3 window at (1,1), but only its top-left 2x2 is the target's.
        assert_eq!(c.paste(&white, 3, 3, 1, 1, [1, 1, 2, 2]), 4);
        let lit: Vec<usize> = (0..16).filter(|i| c.rgb[i * 3] == 255).collect();
        assert_eq!(lit, vec![5, 6, 9, 10]);
        assert_eq!(c.paste(&white, 3, 3, 10, 10, [0, 0, 4, 4]), 0, "outside the canvas");
        assert_eq!(c.paste(&white[..5], 3, 3, 0, 0, [0, 0, 4, 4]), 0, "short source");
    }

    #[test]
    fn downscales_and_encodes_jpeg() {
        let mut c = Canvas::black(8, 4);
        c.rgb.iter_mut().step_by(3).for_each(|r| *r = 200);
        let small = c.fit_width(4);
        assert_eq!((small.width, small.height, small.rgb[0]), (4, 2, 200));
        let jpeg = small.jpeg(JPEG_QUALITY).unwrap();
        assert_eq!(&jpeg[..2], &[0xff, 0xd8]);
        assert_eq!(
            to_canvas([110.0, 120.0, 50.0, 40.0], [100.0, 100.0, 200.0, 100.0], [400, 200]),
            [20, 40, 100, 80]
        );
    }
}

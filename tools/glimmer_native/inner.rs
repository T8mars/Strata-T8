// T8 experimental AVX-VNNI inner kernels. No CPU dispatch in this object.
// The C++ dispatcher verifies dimensions and CPUID before calling us.
#![no_std]
use core::arch::x86_64::*;
#[inline(always)]
unsafe fn tile(c: *const u8, s: *const u8, lut: *const i8) -> __m256i {
    let mask = _mm_set1_epi8(15);
    let v = _mm_loadu_si128(c.cast());
    let lo = _mm_and_si128(mask, v);
    let hi = _mm_and_si128(mask, _mm_srli_epi16::<4>(v));
    let idx = _mm256_set_m128i(_mm_unpackhi_epi8(lo, hi), _mm_unpacklo_epi8(lo, hi));
    let a = _mm_loadu_si128(lut.add(*s as usize * 16).cast());
    let b = _mm_loadu_si128(lut.add(*s.add(1) as usize * 16).cast());
    _mm256_shuffle_epi8(_mm256_set_m128i(b, a), idx)
}
#[inline(always)]
unsafe fn sum(a: __m256i) -> i32 {
    let s = _mm_add_epi32(_mm256_extracti128_si256::<1>(a), _mm256_castsi256_si128(a));
    let s = _mm_add_epi32(s, _mm_srli_si128::<8>(s));
    _mm_cvtsi128_si32(_mm_add_epi32(s, _mm_srli_si128::<4>(s)))
}
#[inline(always)]
unsafe fn short<const R: usize>(
    x: *const i8,
    c: *const u8,
    s: *const u8,
    lut: *const i8,
    y: *mut i32,
    k: usize,
    n: usize,
) {
    let mut acc = [_mm256_setzero_si256(); R];
    let mut fix = _mm256_setzero_si256();
    let sign = _mm256_set1_epi8(-128);
    for i in 0..k / 32 {
        let w = tile(c.add(i * 16), s.add(i * 2), lut);
        if R >= 3 {
            fix = _mm256_dpbusd_avx_epi32(fix, sign, w);
        }
        for j in 0..R {
            let a = _mm256_loadu_si256(x.add(i * 32 + k * j).cast());
            acc[j] = if R >= 3 {
                _mm256_dpbusd_avx_epi32(acc[j], _mm256_xor_si256(a, sign), w)
            } else {
                _mm256_dpbusd_avx_epi32(acc[j], _mm256_abs_epi8(a), _mm256_sign_epi8(w, a))
            };
        }
    }
    for r in 0..R {
        *y.add(r * n) = sum(_mm256_sub_epi32(acc[r], fix));
    }
}
#[no_mangle]
pub unsafe extern "C" fn small_range(
    x: *const i8,
    c: *const u8,
    s: *const u8,
    lut: *const i8,
    y: *mut i32,
    m: usize,
    k: usize,
    n: usize,
    left: usize,
    right: usize,
) {
    for i in left..right {
        let cc = c.add(k / 2 * i);
        let ss = s.add(k / 16 * i);
        let mut j = 0;
        macro_rules! block {
            ($r:expr) => {
                if j + $r <= m {
                    short::<$r>(x.add(j * k), cc, ss, lut, y.add(i + j * n), k, n);
                    j += $r;
                }
            };
        }
        while j + 8 <= m {
            block!(8)
        }
        block!(7);
        block!(6);
        block!(5);
        block!(4);
        block!(3);
        block!(2);
        block!(1);
        let _ = j;
    }
}
// Pack 16 input tokens at a time, converting signed bytes to unsigned.
#[no_mangle]
pub unsafe extern "C" fn arrange(x: *const u32, packed: *mut u32, m: usize, k4: usize) {
    for block in 0..(m + 15) / 16 {
        for i in 0..k4 {
            for j in 0..16 {
                let r = block * 16 + j;
                let v = if r < m { *x.add(r * k4 + i) } else { 0 };
                *packed.add((block * k4 + i) * 16 + j) = v ^ 0x80808080;
            }
        }
    }
}
#[inline(always)]
unsafe fn prefill16(
    pack: *const u32,
    ww: *const i32,
    k: usize,
    adj: *const i32,
    y: *mut i32,
    n: usize,
    left: usize,
) {
    let mut acc = [_mm256_setzero_si256(); 8];
    for j in 0..4 {
        acc[j * 2] = _mm256_set1_epi32(*adj.add(j));
        acc[j * 2 + 1] = acc[j * 2];
    }
    for i in 0..k / 4 {
        let a = _mm256_loadu_si256(pack.add(i * 16).cast());
        let b = _mm256_loadu_si256(pack.add(i * 16 + 8).cast());
        for j in 0..4 {
            let w = _mm256_set1_epi32(*ww.add(k / 4 * j + i));
            acc[j * 2] = _mm256_dpbusd_avx_epi32(acc[j * 2], a, w);
            acc[j * 2 + 1] = _mm256_dpbusd_avx_epi32(acc[j * 2 + 1], b, w);
        }
    }
    let mut vals = [0i32; 64];
    for i in 0..8 {
        _mm256_storeu_si256(vals.as_mut_ptr().add(i * 8).cast(), acc[i]);
    }
    for r in 0..left.min(16) {
        for j in 0..4 {
            *y.add(r * n + j) = *vals.as_ptr().add(j * 16 + r);
        }
    }
}
#[no_mangle]
pub unsafe extern "C" fn big_range(
    packed: *const u32,
    c: *const u8,
    s: *const u8,
    lut: *const i8,
    y: *mut i32,
    m: usize,
    k: usize,
    n: usize,
    left: usize,
    right: usize,
    buf: *mut i8,
) {
    let mut adj = [0i32; 4];
    let mut i = left;
    while i < right {
        for j in 0..4 {
            let mut offset = _mm256_setzero_si256();
            for g in 0..k / 32 {
                let w = tile(
                    c.add((i + j) * (k / 2) + 16 * g),
                    s.add((i + j) * (k / 16) + 2 * g),
                    lut,
                );
                offset = _mm256_dpbusd_avx_epi32(offset, _mm256_set1_epi8(-128), w);
                _mm256_storeu_si256(buf.add(j * k + g * 32).cast(), w);
            }
            adj[j] = -sum(offset);
        }
        for b in 0..(m + 15) / 16 {
            prefill16(
                packed.add(b * k * 4),
                buf.cast(),
                k,
                adj.as_ptr(),
                y.add(i + b * 16 * n),
                n,
                m - b * 16,
            );
        }
        i += 4;
    }
}

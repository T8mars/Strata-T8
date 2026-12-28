// One synchronous call; buffers are owned by the caller. Packed input for big_range must be 4-aligned.
#include <cstdint>
#include <intrin.h>
#include <omp.h>
#include <cstddef>
extern "C" void small_range(const int8_t*,const uint8_t*,const uint8_t*,const int8_t*,int32_t*,size_t,size_t,size_t,size_t,size_t);
extern "C" void arrange(const uint32_t*,uint32_t*,size_t,size_t);
extern "C" void big_range(const uint32_t*,const uint8_t*,const uint8_t*,const int8_t*,int32_t*,size_t,size_t,size_t,size_t,size_t,int8_t*);
extern "C" __declspec(dllexport) int use_vnni() {
    int a[4]={};
    __cpuid(a,0); if (a[0]<7) return 0;
    __cpuidex(a,1,0); if ((a[2] & 0x18000000)!=0x18000000 || (_xgetbv(0)&6)!=6) return 0;
    __cpuidex(a,7,0); if (a[0]<1 || (a[1]&32)==0) return 0;
    __cpuidex(a,7,1); return (a[0]&16)!=0;
}
extern "C" __declspec(dllexport) int run_vnni(const int8_t* x,const uint8_t* codes,const uint8_t* rel,
    const int8_t* lut,int32_t* y,int8_t* tmp,int m,int k,int n,int threads,int tmp_bytes,int threshold) {
    static int ready=use_vnni();
    if(!ready||!x||!codes||!rel||!lut||!y||m<1||m>512||k<32||k%32||k>32768||n<4||n%4||n>262144||threads<1||threads>20)return -1;
    bool wide=m>=threshold;
    int padded=(m+15)&~15;
    if(wide) {
        if(!tmp||tmp_bytes<(padded+threads*4)*k||(uintptr_t(x)&3)||(uintptr_t(tmp)&3))return -2;
        arrange(reinterpret_cast<const uint32_t*>(x),reinterpret_cast<uint32_t*>(tmp),m,k/4);
    }
    // Keep a small number of dynamically assigned tiles to handle heterogeneous cores.
    int step= ((n/(threads*5)+15)/16)*16;
    if(step<16)step=16;
    #pragma omp parallel for schedule(dynamic,1) num_threads(threads)
    for(int t=0;t<n;t+=step) {
        int right=t+step<n ? t+step : n;
        if (wide) big_range(reinterpret_cast<const uint32_t*>(tmp),codes,rel,lut,y,m,k,n,t,right,tmp+(padded+4*omp_get_thread_num())*k);
        else small_range(x,codes,rel,lut,y,m,k,n,t,right);
    }
    return 0;
}
// Matrices in the streaming decoder have at most eight rows. Move the
// FP32 activation scale, INT8 quantization and output rescaling into this
// same call. Keep PyTorch's original Hadamard rotation and reduction order.
#include <immintrin.h>
#include <cstring>
#include <cmath>
#include <algorithm>
static float row_scale(const float* a, int k) {
    const __m256 mask = _mm256_castsi256_ps(_mm256_set1_epi32(0x7fffffff));
    __m256 mx = _mm256_setzero_ps();
    for (int i=0; i<k; i+=8) {
        __m256 v = _mm256_and_ps(mask, _mm256_loadu_ps(a+i));
        if (_mm256_movemask_ps(_mm256_cmp_ps(v,v,_CMP_UNORD_Q))) return -1.f;
        mx = _mm256_max_ps(mx,v);
    }
    float b[8];
    _mm256_storeu_ps(b, mx);
    float m = *std::max_element(b,b+8);
    if (!std::isfinite(m)) return -1.f;
    return std::max(m / 127.f, 1.e-30f);
}
static void quant(const float* a, float scale, int8_t* out, int size) {
    __m256 s = _mm256_set1_ps(scale);
    for (int i=0; i<size; i+=8) {
        __m256 q = _mm256_div_ps(_mm256_loadu_ps(a+i),s);
        q = _mm256_round_ps(q,_MM_FROUND_TO_NEAREST_INT|_MM_FROUND_NO_EXC);
        __m256i t = _mm256_cvttps_epi32(q);
        __m128i w = _mm_packs_epi32(_mm256_castsi256_si128(t),_mm256_extracti128_si256(t,1));
        _mm_storel_epi64(reinterpret_cast<__m128i*>(out+i),_mm_packs_epi16(w,w));
    }
}
extern "C" __declspec(dllexport) int run_fp32(
        const float* a, const uint8_t* codes, const uint8_t* rel, const int8_t* lut,
        const float* channel, float* y, int8_t* tmp, int m, int k, int n, int threads, int tmp_bytes) {
    static int ready=use_vnni();
    if (!ready || !a || !codes || !rel || !lut || !channel || !y || !tmp ||
        m<1 || m>8 || k<32 || k%32 || k>32768 || n<4 || n%4 || n>262144 ||
        threads<1 || threads>20 || (uintptr_t(tmp)&3) || tmp_bytes < m*(k+n*4))
        return -1;
    float scales[8];
    for (int j=0; j<m; j++) {
        float s = row_scale(a+j*k,k);
        if (s<=0.f) return -3;
        scales[j] = s;
        quant(a+j*k,s,tmp+j*k,k);
    }
    int32_t* acc = reinterpret_cast<int32_t*>(tmp+m*k);
    int rc = run_vnni(tmp,codes,rel,lut,acc,nullptr,m,k,n,threads,0,9);
    if (rc) return rc;
    for (int r=0;r<m;r++) {
        int i=0;
        __m256 s = _mm256_set1_ps(scales[r]);
        for (;i+8<=n;i+=8) {
            __m256 channels = _mm256_loadu_ps(channel+i);
            __m256i dot = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(acc+r*n+i));
            _mm256_storeu_ps(y+r*n+i,_mm256_mul_ps(_mm256_cvtepi32_ps(dot),_mm256_mul_ps(s,channels)));
        }
        for (;i<n;i++) y[r*n+i]=float(acc[r*n+i]) * (scales[r] * channel[i]);
    }
    return 0;
}

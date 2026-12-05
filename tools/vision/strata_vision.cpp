// tools/vision/strata_vision.cpp - the image half of Strata's multimodal path.
//
// Turns an image into the embeddings the text model reads in place of its <|image_pad|> tokens, with llama.cpp's
// mtmd library and the model's mmproj file (vision encoder + projector).  The engine does the rest: it places the
// rows at the image's pad tokens and gives them their 2-D M-RoPE positions (see --serve GENI in generate.cpp).
//
//   strata-vision --mmproj <mmproj.gguf> --model <text model .gguf, first split> [--gpu] [--threads N]
//                 [--max-tokens N] [--min-tokens N] [--flash-attn on|off|auto]
// Flash attention defaults to auto, and to off on the CPU when ggml is built with AVX-512 (see main).
//
// Resident: prints "READY <n_embd>", then per stdin line
//   ENC <image path> <output path>   ->  "OK <n_tokens> <nx> <ny> <ms>"  or  "ERR <message>"
//   QUIT
// The output file is  int32 {0x31455653 'SVE1', n_tokens, nx, ny, n_embd}  then float32 [n_tokens][n_embd],
// row i at grid position (x = i % nx, y = i / nx).  The text model is opened vocab-only (no weights).
#include "ggml-backend.h"
#include "ggml-cpu.h"
#include "gguf.h"
#include "gguf_meta.h"
#include "gpu_arch.h"
#include "llama.h"
#include "mtmd.h"
#include "mtmd-helper.h"

#include <algorithm>
#if !defined(_WIN32)
#include <fcntl.h>
#include <unistd.h>
#elif defined(STRATA_VISION_HIP)
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#endif
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

namespace {

// the GPU architectures ggml-hip printed while it started ("  Device 0: ..., gfx1201:sramecc-:xnack- (0x1201), ...")
std::vector<std::string> g_gfx;

void quiet_log(ggml_log_level level, const char* text, void*) {
    if (level == GGML_LOG_LEVEL_INFO && std::strstr(text, "Device ") != nullptr) {
        const std::string gfx = strata_gfx_in(text);
        if (!gfx.empty()) g_gfx.push_back(gfx);
    }
    if (level >= GGML_LOG_LEVEL_WARN) std::fputs(text, stderr);
}

// "ENC <image> <out>": paths may contain spaces, so the image path ends at the last " " before the output path;
// the server always writes paths without spaces, but a user calling the tool by hand might not
bool parse_enc(const std::string& line, std::string& img, std::string& out) {
    if (line.rfind("ENC ", 0) != 0) return false;
    const std::string rest = line.substr(4);
    const size_t sp = rest.rfind(' ');
    if (sp == std::string::npos || sp == 0) return false;
    img = rest.substr(0, sp);
    out = rest.substr(sp + 1);
    return !img.empty() && !out.empty();
}

bool parse_encv(const std::string& line, std::string& first, std::string& second, std::string& out) {
    if (line.rfind("ENCV ", 0) != 0) return false;
    std::istringstream in(line.substr(5));
    if (!(in >> std::quoted(first) >> std::quoted(second) >> std::quoted(out))) return false;
    in >> std::ws;
    return in.eof() && !first.empty() && !second.empty() && !out.empty();
}

// ENCV accepts bounded PNG frames. Validate IHDR before stb allocates decoded RGB.
bool bounded_png(const std::string& path, std::string& err) {
    std::ifstream f(std::filesystem::u8path(path), std::ios::binary | std::ios::ate);
    if (!f || f.tellg() < 24 || f.tellg() > (32LL << 20)) { err = "video PNG size must be 24 bytes..32 MiB"; return false; }
    f.seekg(0);
    unsigned char h[24]{};
    f.read(reinterpret_cast<char*>(h), sizeof h);
    const unsigned char sig[8] = {137, 80, 78, 71, 13, 10, 26, 10};
    if (!f || std::memcmp(h, sig, 8) || std::memcmp(h + 12, "IHDR", 4)) { err = "video frame must be PNG"; return false; }
    auto u32 = [&](int at) { return (uint32_t(h[at]) << 24) | (uint32_t(h[at+1]) << 16) |
                                  (uint32_t(h[at+2]) << 8) | h[at+3]; };
    const uint64_t nx = u32(16), ny = u32(20);
    if (!nx || !ny || nx * ny > (16ULL << 20)) { err = "video PNG exceeds 16M pixels"; return false; }
    return true;
}

bool encode_pair(mtmd_context* ctx, mtmd_bitmap* first, mtmd_bitmap* second, int width, int cap,
                 const std::string& out, int& n, int& nx, int& ny, std::string& err, bool qwen4 = false) {
    if (!first || !second || mtmd_bitmap_get_nx(first) != mtmd_bitmap_get_nx(second) ||
        mtmd_bitmap_get_ny(first) != mtmd_bitmap_get_ny(second)) {
        err = "video pair frames must have matching dimensions"; return false;
    }
    mtmd_bitmap_set_mergeable(first, true);
    mtmd_bitmap_set_mergeable(second, true);
    mtmd_input_chunks* chunks = mtmd_input_chunks_init();
    // No timestamp text between the two markers: mtmd merges adjacent bitmaps only.
    const std::string prompt = std::string(mtmd_default_marker()) + mtmd_default_marker();
    mtmd_input_text txt{prompt.c_str(), prompt.size(), false, true};
    const mtmd_bitmap* bms[2] = {first, second};
    const mtmd_input_chunk* image = nullptr;
    if (mtmd_tokenize(ctx, chunks, &txt, bms, 2)) err = "video pair preprocessing failed";
    int images = 0;
    for (size_t i = 0; err.empty() && i < mtmd_input_chunks_size(chunks); ++i) {
        const auto* ch = mtmd_input_chunks_get(chunks, i);
        if (mtmd_input_chunk_get_type(ch) == MTMD_INPUT_CHUNK_TYPE_IMAGE) { image = ch; ++images; }
    }
    if (err.empty() && images != 1) err = "video pair was not temporally merged into one block";
    if (err.empty()) {
        const size_t count = mtmd_input_chunk_get_n_tokens(image);
        if (!count || count > (size_t) cap) err = "video pair token budget exceeded";
        else {
            n = (int) count;
            const auto last = mtmd_image_tokens_get_decoder_pos(mtmd_input_chunk_get_tokens_image(image), 0, count - 1);
            nx = (int) last.x + 1; ny = (int) last.y + 1;
            if (nx < 1 || ny < 1 || (int64_t) nx * ny != n) err = "video pair grid is not rectangular";
        }
    }
    if (err.empty() && mtmd_encode_chunk(ctx, image)) err = "video pair encoder failed";
    if (err.empty()) {
        const float* embd = mtmd_get_output_embd(ctx);
        const size_t count = (size_t) n * (size_t) width;
        for (size_t i = 0; err.empty() && i < count; ++i)
            if (!embd || !std::isfinite(embd[i])) err = "non-finite video pair embedding";
        if (err.empty() && !out.empty()) {
            std::ofstream f(std::filesystem::u8path(out), std::ios::binary | std::ios::trunc);
            const int32_t h[5] = {qwen4 ? 0x31565153 : 0x31455653, n, nx, ny, width}; // SQV1 != still-image SVE1
            f.write(reinterpret_cast<const char*>(h), sizeof h);
            f.write(reinterpret_cast<const char*>(embd), (std::streamsize) (count * sizeof(float)));
            f.close();
            if (!f) err = "cannot write video embeddings";
        }
    }
    mtmd_input_chunks_free(chunks);
    return err.empty();
}

}  // namespace

int main(int argc, char** argv) {
#if defined(_WIN32) && defined(STRATA_VISION_HIP)
    // hipblas.dll is delay-loaded (tools/vision/CMakeLists.txt): it and the ROCm DLLs behind it (rocblas.dll finds its kernel
    // library and ../.kpack beside itself) stay in rocm\bin of the engine package, which is not on the DLL search path of a
    // program started with nothing but System32 in PATH.  Put that folder on it before the first call.
    {
        wchar_t exe[MAX_PATH];
        const DWORD n = GetModuleFileNameW(nullptr, exe, MAX_PATH);
        std::wstring dir(exe, n);
        const size_t cut = dir.find_last_of(L"\\/");
        if (cut != std::wstring::npos) {
            dir.resize(cut);
            const std::wstring rocm = dir + L"\\rocm\\bin";
            if (GetFileAttributesW(rocm.c_str()) != INVALID_FILE_ATTRIBUTES) SetDllDirectoryW(rocm.c_str());
        }
    }
#endif
    std::string mmproj, model;
    bool gpu = false, video = false, qwen4_video = false;
    int threads = 0, max_tokens = 0, min_tokens = 0;
    llama_flash_attn_type fa = LLAMA_FLASH_ATTN_TYPE_AUTO;
    bool fa_given = false;
    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        auto next = [&]() -> std::string {
            if (i + 1 >= argc) { std::fprintf(stderr, "%s needs a value\n", a.c_str()); std::exit(2); }
            return argv[++i];
        };
        if (a == "--mmproj") mmproj = next();
        else if (a == "--model") model = next();
        else if (a == "--gpu") gpu = true;
        else if (a == "--video") video = true;
        else if (a == "--qwen4-video") { video = true; qwen4_video = true; }
        else if (a == "--version") {
#ifdef STRATA_VISION_HIP
            std::printf("strata-vision hip (GPU architectures: %s)\n", STRATA_VISION_HIP_ARCHS);
#elif defined(STRATA_VISION_METAL)
            std::printf("strata-vision metal\n");
#elif defined(STRATA_VISION_SYCL)
            std::printf("strata-vision sycl (Intel GPU)\n");
#else
            std::printf("strata-vision\n");
#endif
            return 0;
        }
        else if (a == "--threads") threads = std::atoi(next().c_str());
        else if (a == "--max-tokens") max_tokens = std::atoi(next().c_str());
        else if (a == "--min-tokens") min_tokens = std::atoi(next().c_str());   // mtmd image_min_tokens (#767)
        else if (a == "--flash-attn") {   // FA keeps K and V in FP16; off = the attention in FP32
            const std::string v = next();
            fa = v == "on" ? LLAMA_FLASH_ATTN_TYPE_ENABLED : v == "off" ? LLAMA_FLASH_ATTN_TYPE_DISABLED
                                                                        : LLAMA_FLASH_ATTN_TYPE_AUTO;
            fa_given = true;
        }
        else { std::fprintf(stderr, "unknown argument %s\n", a.c_str()); return 2; }
    }
    if (mmproj.empty() || model.empty()) {
        std::fprintf(stderr, "usage: strata-vision --mmproj <mmproj.gguf> --model <model.gguf> [--gpu] [--threads N] "
                             "[--max-tokens N] [--min-tokens N] [--flash-attn on|off|auto] [--video]\n");
        return 2;
    }
    if (video && max_tokens == 0) max_tokens = 768;
    if (video && (max_tokens < 1 || max_tokens > 4096 || min_tokens > max_tokens)) {
        std::fprintf(stderr, "--video requires max-tokens in 1..4096 and min-tokens <= max-tokens\n"); return 2;
    }
    // On the CPU the GPU stays unseen: a CUDA build otherwise opens a context there (measured: 0.4-0.7 GB of VRAM,
    // 150-260 expert slots less for the engine beside it).  Before anything reaches the CUDA runtime.
    if (!gpu) {
#ifdef _WIN32
        _putenv_s("CUDA_VISIBLE_DEVICES", "-1");
        _putenv_s("HIP_VISIBLE_DEVICES", "-1");
#else
        setenv("CUDA_VISIBLE_DEVICES", "-1", 1);
        setenv("HIP_VISIBLE_DEVICES", "-1", 1);
#endif
    }
    llama_log_set(quiet_log, nullptr);
    mtmd_helper_log_set(quiet_log, nullptr);
    llama_backend_init();
#if defined(STRATA_VISION_HIP) || defined(STRATA_VISION_SYCL)
#ifdef STRATA_VISION_SYCL
#define STRATA_VISION_BUILT_FOR "Intel GPUs"
#else
#define STRATA_VISION_BUILT_FOR STRATA_VISION_HIP_ARCHS
#endif
    if (gpu) {
        // The AMD / Intel GPU reader: starting the backends prints the GPU line.  With --gpu and no GPU, mtmd would quietly use the CPU
        // (a second, slower CPU reader inside the HIP program), and a card the build has no code for would abort at its first
        // kernel.  Both end here with a line the server reads: it then starts the CPU reader (serve/server.py, Vision._start).
        bool have_gpu = false;
        for (size_t i = 0; i < ggml_backend_dev_count(); ++i) {
            const auto type = ggml_backend_dev_type(ggml_backend_dev_get(i));
            have_gpu = have_gpu || type == GGML_BACKEND_DEVICE_TYPE_GPU || type == GGML_BACKEND_DEVICE_TYPE_IGPU;
        }
        if (!have_gpu) {
            std::printf("ERR this picture reader found no GPU (it was built for: %s)\n", STRATA_VISION_BUILT_FOR);
            std::fflush(stdout);
            return 3;
        }
#ifdef STRATA_VISION_HIP
        const char* check = std::getenv("STRATA_VISION_ARCH_CHECK");
        if (!g_gfx.empty() && (check == nullptr || std::atoi(check) != 0) &&
            !strata_arch_listed(STRATA_VISION_HIP_ARCHS, g_gfx.front())) {
            std::printf("ERR this GPU (%s) is not in the picture reader's build (%s)\n", g_gfx.front().c_str(),
                        STRATA_VISION_HIP_ARCHS);
            std::fflush(stdout);
            return 3;
        }
#endif
    }
#endif
#ifdef STRATA_VISION_METAL
    if (gpu) {
        // The Mac: the same program reads on the GPU (--gpu, ggml's Metal backend) or on the CPU.  With --gpu and no Metal device (a
        // virtual machine without a GPU, say), mtmd would quietly use the CPU, which reads a picture in ~50 s: say so instead, and
        // the server starts the program again without --gpu (serve/server.py, Vision._start) with one log line.
        bool have_gpu = false;
        for (size_t i = 0; i < ggml_backend_dev_count(); ++i) {
            const auto type = ggml_backend_dev_type(ggml_backend_dev_get(i));
            have_gpu = have_gpu || type == GGML_BACKEND_DEVICE_TYPE_GPU || type == GGML_BACKEND_DEVICE_TYPE_IGPU;
        }
        if (!have_gpu) {
            std::printf("ERR this Mac has no Metal GPU for the picture reader\n");
            std::fflush(stdout);
            return 3;
        }
    }
#endif

    const auto load_t0 = std::chrono::steady_clock::now();
#if !defined(_WIN32) && !defined(__APPLE__)   // macOS has no posix_fadvise
    // ask the OS for the projector file up front (128 KiB steps) so the loader's sequential reads find it cached;
    // STRATA_READ_AHEAD=0 turns it off, as in the engine
    if (const char* ra = std::getenv("STRATA_READ_AHEAD"); ra == nullptr || std::atoi(ra) != 0) {
        const int fd = open(mmproj.c_str(), O_RDONLY);
        if (fd >= 0) {
            const off_t n = lseek(fd, 0, SEEK_END);
            for (off_t at = 0; at < n; at += (off_t) (128 << 10))
                (void) posix_fadvise(fd, at, std::min<off_t>((off_t) (128 << 10), n - at), POSIX_FADV_WILLNEED);
            close(fd);
        }
    }
#endif
    // the vocabulary and header only: the weights (and their tensor types, which can be Strata-private ones such as
    // Gyro's TQK6 / TQK7) are never touched - see gguf_meta.h
    std::string how;
    llama_model* text = strata_open_text_model(model, &how);
    if (!text) { std::printf("ERR cannot open the text model %s (%s)\n", model.c_str(), how.c_str()); std::fflush(stdout); return 1; }

    mtmd_context_params cp = mtmd_context_params_default();
    cp.use_gpu = gpu;
    cp.print_timings = false;
    cp.warmup = false;
    // On the CPU "auto" turns flash attention on.  ggml's fast (tiled) CPU kernel for it needs the head size, 72 in this
    // encoder, to be a multiple of the vector width: 8 floats with AVX2 (the release builds), 16 with AVX-512 (a build
    // from source on a CPU that has it), where ggml falls back to a kernel that is several times slower and accumulates
    // in FP16.  A 1024x1024 picture on a Ryzen 7 7700X, 8 threads: AVX2 8-10 s with it, 14-15 s without; AVX-512 44 s
    // with it (26% off the FP32 attention's output), 13 s without.
    if (!gpu && !fa_given && ggml_cpu_has_avx512()) fa = LLAMA_FLASH_ATTN_TYPE_DISABLED;
    cp.flash_attn_type = fa;
    // on the CPU without --threads: one per core (mtmd's own default is 4 threads)
    // (at most 16: a 256-thread server does not need 128 encoder threads; --threads overrides)
    if (threads <= 0 && !gpu) threads = std::max(1u, std::min(16u, std::thread::hardware_concurrency() / 2));
    if (threads > 0) cp.n_threads = threads;
    if (max_tokens > 0) cp.image_max_tokens = max_tokens;
    if (min_tokens > 0) cp.image_min_tokens = min_tokens;
    mtmd_context* ctx = mtmd_init_from_file(mmproj.c_str(), text, cp);
    if (!ctx || !mtmd_support_vision(ctx)) {
        std::printf("ERR cannot load the vision encoder %s\n", mmproj.c_str());
        std::fflush(stdout);
        return 1;
    }
    std::fprintf(stderr, "strata-vision: model files loaded in %.1f s\n",
                 std::chrono::duration<double>(std::chrono::steady_clock::now() - load_t0).count());
    // a vocab-only model reports no hparams, so the width comes from the projector: its output is the model's input
    int n_embd = 0;
    bool video_layout = false;
    {
        gguf_init_params gp{true, nullptr};
        gguf_context* gg = gguf_init_from_file(mmproj.c_str(), gp);
        const int64_t k = gg ? gguf_find_key(gg, "clip.vision.projection_dim") : -1;
        if (k >= 0) n_embd = (int) gguf_get_val_u32(gg, k);
        if (video && gg) {
            const int64_t proj = gguf_find_key(gg, "clip.projector_type");
            const int64_t patch = gguf_find_key(gg, "clip.vision.patch_size");
            const int64_t merge = gguf_find_key(gg, "clip.vision.spatial_merge_size");
            const int64_t deep = gguf_find_key(gg, "clip.vision.is_deepstack_layers");
            video_layout = proj >= 0 && gguf_get_kv_type(gg, proj) == GGUF_TYPE_STRING &&
                std::string(gguf_get_val_str(gg, proj)) == "qwen3vl_merger" && n_embd == (qwen4_video ? 2048 : 2560) &&
                patch >= 0 && gguf_get_val_u32(gg, patch) == 16 && merge >= 0 && gguf_get_val_u32(gg, merge) == 2;
            if (qwen4_video) video_layout = video_layout && gguf_find_tensor(gg, "v.patch_embd.weight") >= 0 &&
                gguf_find_tensor(gg, "v.patch_embd.weight.1") >= 0;
            if (deep >= 0 && gguf_get_kv_type(gg, deep) == GGUF_TYPE_ARRAY &&
                gguf_get_arr_type(gg, deep) == GGUF_TYPE_BOOL) {
                const auto* flags = static_cast<const bool*>(gguf_get_arr_data(gg, deep));
                for (size_t i = 0; i < gguf_get_arr_n(gg, deep); ++i) if (flags[i]) video_layout = false;
            } else video_layout = false;
        }
        if (gg) gguf_free(gg);
    }
    if (n_embd <= 0) { std::printf("ERR the vision encoder has no projection_dim\n"); std::fflush(stdout); return 1; }
    if (video && !video_layout) { std::printf("ERR unsupported native-video projector layout\n"); std::fflush(stdout); return 1; }
    // Warm up at the LARGEST picture before READY: the encoder's GPU work buffers are allocated now, not at the first
    // real picture.  The server starts this process before the engine, so the engine sizes its expert cache from
    // what is really left; allocating ~1 GB later, on a GPU the engine has filled, made Windows page GPU memory and
    // the engine crawl to a standstill.  (A square image well above any cap; mtmd scales it to the token limit.)
    // On the CPU there is no VRAM to reserve, and the warm-up would only delay the engine's start by one encode
    // (~6 s at 1,024 tokens).
    if (!gpu) std::fprintf(stderr, "strata-vision: on the CPU, %d threads, no warm-up\n", threads);
    else {
        const auto warm_t0 = std::chrono::steady_clock::now();
        const uint32_t side = 2048;
        std::vector<unsigned char> rgb((size_t) side * side * 3, 128);
        mtmd_bitmap* bm = mtmd_bitmap_init(side, side, rgb.data());
        mtmd_input_chunks* chunks = mtmd_input_chunks_init();
        const std::string marker = mtmd_default_marker();
        mtmd_input_text txt{marker.c_str(), marker.size(), false, true};
        const mtmd_bitmap* bms[1] = {bm};
        int warm_tokens = 0;
        if (bm && mtmd_tokenize(ctx, chunks, &txt, bms, 1) == 0) {
            for (size_t c = 0; c < mtmd_input_chunks_size(chunks); ++c) {
                const mtmd_input_chunk* ch = mtmd_input_chunks_get(chunks, c);
                if (mtmd_input_chunk_get_type(ch) == MTMD_INPUT_CHUNK_TYPE_IMAGE && mtmd_encode_chunk(ctx, ch) == 0)
                    warm_tokens = (int) mtmd_input_chunk_get_n_tokens(ch);
            }
        }
        std::fprintf(stderr, "strata-vision: warmed up at %d image tokens in %.1f s\n", warm_tokens,
                     std::chrono::duration<double>(std::chrono::steady_clock::now() - warm_t0).count());
        // I7 (#3690): a picture that became 93,700 image tokens under --max-tokens 1024. The limit is not applied by this build of mtmd for
        // this model, and the log line above is the evidence to ask for.
        if (max_tokens > 0 && warm_tokens > max_tokens + max_tokens / 8)
            std::fprintf(stderr, "strata-vision: WARNING the warm-up picture became %d image tokens, over the limit of %d (--max-tokens): "
                                 "the limit is not applied for this model; pictures over it are refused\n", warm_tokens, max_tokens);
        mtmd_input_chunks_free(chunks);
        if (bm) mtmd_bitmap_free(bm);
    }
    if (video && gpu) {
        const auto t = std::chrono::steady_clock::now();
        std::vector<unsigned char> rgb(2048 * 2048 * 3, 128);
        auto* a = mtmd_bitmap_init(2048, 2048, rgb.data());
        auto* b = mtmd_bitmap_init(2048, 2048, rgb.data());
        int n = 0, nx = 0, ny = 0; std::string err;
        const bool ok = encode_pair(ctx, a, b, n_embd, max_tokens, "", n, nx, ny, err);
        if (a) mtmd_bitmap_free(a); if (b) mtmd_bitmap_free(b);
        if (!ok) { std::printf("ERR video warm-up: %s\n", err.c_str()); std::fflush(stdout); return 1; }
        std::fprintf(stderr, "strata-vision: warmed up native pair at %d tokens in %.1f s\n", n,
            std::chrono::duration<double>(std::chrono::steady_clock::now() - t).count());
    }
    if (qwen4_video) std::printf("READY %d qwen4_temporal=1 sqv=1\n", n_embd);
    else if (video) std::printf("READY %d video=1 encv=1\n", n_embd);
    else std::printf("READY %d\n", n_embd);
    std::fflush(stdout);

    std::string line;
    while (std::getline(std::cin, line)) {
        while (!line.empty() && (line.back() == '\r' || line.back() == '\n')) line.pop_back();
        if (line == "QUIT") break;
        if (line.rfind("ENCV ", 0) == 0) {
            std::string first, second, output, err;
            if (!video) err = "ENCV requires --video";
            else if (!parse_encv(line, first, second, output)) err = "expected ENCV \"frame0.png\" \"frame1.png\" \"output.sve\"";
            const auto t = std::chrono::steady_clock::now();
            mtmd_helper_bitmap_wrapper a{}, b{};
            int n = 0, nx = 0, ny = 0;
            try {
                if (err.empty() && bounded_png(first, err) && bounded_png(second, err)) {
                    a = mtmd_helper_bitmap_init_from_file(ctx, first.c_str(), false, mtmd_helper_init_opt_default());
                    b = mtmd_helper_bitmap_init_from_file(ctx, second.c_str(), false, mtmd_helper_init_opt_default());
                    encode_pair(ctx, a.bitmap, b.bitmap, n_embd, max_tokens, output, n, nx, ny, err, qwen4_video);
                }
            } catch (const std::exception& e) { err = e.what(); }
            if (a.bitmap) mtmd_bitmap_free(a.bitmap); if (b.bitmap) mtmd_bitmap_free(b.bitmap);
            if (a.video_ctx) mtmd_helper_video_free(a.video_ctx); if (b.video_ctx) mtmd_helper_video_free(b.video_ctx);
            if (err.empty()) std::printf("OK %d %d %d %.0f\n", n, nx, ny,
                std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t).count());
            else std::printf("ERR %s\n", err.c_str());
            std::fflush(stdout); continue;
        }
        std::string img, out;
        if (!parse_enc(line, img, out)) { std::printf("ERR expected: ENC <image> <output>\n"); std::fflush(stdout); continue; }
        const auto t0 = std::chrono::steady_clock::now();
        mtmd_helper_bitmap_wrapper bw = mtmd_helper_bitmap_init_from_file(ctx, img.c_str(), false,
                                                                            mtmd_helper_init_opt_default());
        if (!bw.bitmap) { std::printf("ERR cannot read the image %s\n", img.c_str()); std::fflush(stdout); continue; }
        mtmd_input_chunks* chunks = mtmd_input_chunks_init();
        const std::string prompt = mtmd_default_marker();
        mtmd_input_text txt{prompt.c_str(), prompt.size(), false, true};
        const mtmd_bitmap* bm[1] = {bw.bitmap};
        std::string err;
        const mtmd_input_chunk* ichunk = nullptr;
        if (mtmd_tokenize(ctx, chunks, &txt, bm, 1) != 0) err = "the image could not be preprocessed";
        for (size_t c = 0; err.empty() && c < mtmd_input_chunks_size(chunks); ++c) {
            const mtmd_input_chunk* ch = mtmd_input_chunks_get(chunks, c);
            if (mtmd_input_chunk_get_type(ch) == MTMD_INPUT_CHUNK_TYPE_IMAGE) ichunk = ch;
        }
        if (err.empty() && !ichunk) err = "no image chunk";
        if (err.empty() && mtmd_encode_chunk(ctx, ichunk) != 0) err = "the vision encoder failed";
        if (err.empty()) {
            const mtmd_image_tokens* it = mtmd_input_chunk_get_tokens_image(ichunk);
            const int n = (int) mtmd_input_chunk_get_n_tokens(ichunk);
            // the grid from the decoder positions (nx/ny getters are deprecated): x and y of the last token
            const mtmd_decoder_pos last = mtmd_image_tokens_get_decoder_pos(it, 0, (size_t) n - 1);
            const int nx = (int) last.x + 1, ny = (int) last.y + 1;
            if (nx * ny != n) err = "the image grid is not rectangular (" + std::to_string(n) + " tokens)";
            // never silently produce many times the budget (I7, #3690): over the limit (a rounding margin of an eighth) the picture is refused
            if (err.empty() && max_tokens > 0 && n > max_tokens + max_tokens / 8)
                err = "the picture became " + std::to_string(n) + " image tokens, over the limit of " + std::to_string(max_tokens) +
                      " (vision.max_tokens); send a smaller picture or raise the limit";
            const float* embd = mtmd_get_output_embd(ctx);
            FILE* f = err.empty() ? std::fopen(out.c_str(), "wb") : nullptr;
            if (err.empty() && !f) err = "cannot write " + out;
            if (f) {
                const int32_t hdr[5] = {0x31455653, n, nx, ny, n_embd};
                const bool ok = std::fwrite(hdr, sizeof hdr, 1, f) == 1 &&
                                std::fwrite(embd, sizeof(float) * (size_t) n_embd, (size_t) n, f) == (size_t) n;
                std::fclose(f);
                if (!ok) err = "short write to " + out;
                const double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
                if (ok) std::printf("OK %d %d %d %.0f\n", n, nx, ny, ms);
            }
        }
        if (!err.empty()) std::printf("ERR %s\n", err.c_str());
        std::fflush(stdout);
        mtmd_input_chunks_free(chunks);
        mtmd_bitmap_free(bw.bitmap);
        if (bw.video_ctx) mtmd_helper_video_free(bw.video_ctx);
    }
    mtmd_free(ctx);
    llama_model_free(text);
    llama_backend_free();
    return 0;
}

from pathlib import Path
import runpy

base = Path(__file__).with_name("prepare_player_v26.py")
patch = runpy.run_path(str(base))["patch"]

gemm = Path("engine/compute/gemm.cpp")

patch(gemm, '#include <atomic>', '''#include <atomic>
#include <chrono>
#include <map>
#include <mutex>
#include <tuple>''')

patch(gemm,
    'std::atomic<double> g_gpuMinMacs{24.0e6};',
    '''std::atomic<double> g_gpuMinMacs{24.0e6};

// Learn the faster backend for each matrix layout without repeating inference.
using Shape = std::tuple<int, int, int, int, int, int, bool, bool, bool, int>;
struct Timing
{
    double cpu = 0.0, gpu = 0.0;
    unsigned calls = 0;
};
std::mutex timingMutex;
std::map<Shape, Timing> timing;
using Clock = std::chrono::steady_clock;

bool preferGpu(const Shape &key)
{
    std::lock_guard<std::mutex> lock(timingMutex);
    auto &t = timing[key];
    ++t.calls;
    if (t.gpu == 0.0) return true;
    if (t.cpu == 0.0) return false;
    const bool faster = t.gpu <= t.cpu * 1.10;
    // Occasionally recheck the alternative as thermal conditions change.
    return t.calls % 32 == 0 ? !faster : faster;
}

void recordTiming(const Shape &key, bool gpu, Clock::time_point begin)
{
    const double ms = std::max(0.001,
        std::chrono::duration<double, std::milli>(Clock::now() - begin).count());
    std::lock_guard<std::mutex> lock(timingMutex);
    auto &t = timing[key];
    double &avg = gpu ? t.gpu : t.cpu;
    avg = avg == 0.0 ? ms : avg * 0.75 + ms * 0.25;
}''')

patch(gemm,
    '''    if (K > 0 && double(M) * N * K >= g_gpuMinMacs.load() &&
        gpu_gemm(ta, tb, M, N, K, alpha, A, lda, B, ldb, beta, C, ldc, flags))
        return;
    gemm_cpu(ta, tb, M, N, K, alpha, A, lda, B, ldb, beta, C, ldc);''',
    '''    const bool eligible = K > 0 &&
        double(M) * N * K >= g_gpuMinMacs.load() && sdgpu::available();
    if (!eligible)
    {
        gemm_cpu(ta, tb, M, N, K, alpha, A, lda, B, ldb, beta, C, ldc);
        return;
    }
    const Shape key{M, N, K, lda, ldb, ldc, ta, tb, beta != 0.0f, flags};
    if (preferGpu(key))
    {
        const auto begin = Clock::now();
        if (gpu_gemm(ta, tb, M, N, K, alpha, A, lda, B, ldb, beta, C, ldc, flags))
        {
            recordTiming(key, true, begin);
            return;
        }
    }
    const auto begin = Clock::now();
    gemm_cpu(ta, tb, M, N, K, alpha, A, lda, B, ldb, beta, C, ldc);
    recordTiming(key, false, begin);''')

print("PASS: V2.7 adaptive matrix backend routing")
print("INFO: Same six-source model, full precision and segment overlap retained")
print("INFO: Phone speed improvement requires runtime measurement")

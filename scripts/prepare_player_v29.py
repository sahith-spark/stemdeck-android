from pathlib import Path
import hashlib
import runpy
import shutil
import subprocess

# V2.9: reuse the verified V2.8 build and add model-independent optimizations.
base = Path(__file__).with_name('prepare_player_v28_repaired.py')
archive = Path('engines/v41/demucs')
target = Path('engine/demucs')

# Only copy the reviewed compute/layout files, NOT the model loader or engine.
files = {
    'conv.hpp': 'febc742bf562db4e81331e72ee4510fb225b8b54',
    'crosstransformer.cpp': '2c9d8b2f98eeb520fec83395aef2e8289fb34001',
    'encdec.cpp': 'f3f7a531669fa3c412828b296671fc4aa5386828',
    'layers.cpp': '81008247f9fd18c6a9675093e7d170305b103aff',
    'layers.hpp': '58d97f11c5c6695cf76f8827414f3e49b66438d4',
    'model_inference.cpp': '9df7c4375078484712cdaebf9696a66906c51e6a',
    'permute.hpp': '93af9793a497464de1bda72a821408d88edf4a98',
}

def blob_sha(path):
    data = path.read_bytes()
    return hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()

for name, sha in files.items():
    if blob_sha(archive / name) != sha:
        raise RuntimeError(f'Unexpected archived source: {name}')
if blob_sha(base) != '7868fa69bd96e5f240e242d4b5ca7c47673a8c59':
    raise RuntimeError('Expected the verified V2.8 repaired script')

patch = runpy.run_path(str(base))['patch']
for name in files:
    shutil.copyfile(archive / name, target / name)

layers = target / 'layers.cpp'
patch(layers, '#include "permute.hpp"', '''#include "permute.hpp"
#include <chrono>
#include <map>
#include <mutex>
#include <tuple>''')

# Attention bypasses the V2.8 GEMM router; tune this path separately.
patch(layers,
    '''    if (double(T) * S * C >= 16.0e6)
    {''',
    '''    using AttClock = std::chrono::steady_clock;
    using AttKey = std::tuple<int, int, int, int>;
    struct AttTime {
        double cpu = 0.0, gpu = 0.0;
        unsigned calls = 0, failures = 0;
    };
    static std::mutex attMutex;
    static std::map<AttKey, AttTime> attTimes;
    const AttKey attKey{T, S, C, num_heads};
    const bool eligible = double(T) * S * C >= 16.0e6 && sdgpu::available();
    bool tryGpu = false;
    if (eligible) {
        std::lock_guard<std::mutex> lock(attMutex);
        auto &t = attTimes[attKey];
        ++t.calls;
        if (t.gpu == 0.0)
            tryGpu = t.failures == 0 || t.calls % 16 == 0;
        else if (t.cpu == 0.0)
            tryGpu = false;
        else {
            const bool faster = t.gpu <= t.cpu;
            tryGpu = t.calls % 32 == 0 ? !faster : faster;
        }
    }
    auto record = [&](bool gpu, AttClock::time_point start) {
        if (!eligible) return;
        const double elapsed = std::max(0.001,
            std::chrono::duration<double, std::milli>(AttClock::now() - start).count());
        std::lock_guard<std::mutex> lock(attMutex);
        auto &t = attTimes[attKey];
        double &avg = gpu ? t.gpu : t.cpu;
        avg = avg == 0.0 ? elapsed : 0.75 * avg + 0.25 * elapsed;
        if (gpu) t.failures = 0;
    };
    const auto gpuStart = AttClock::now();
    if (tryGpu)
    {''')

patch(layers,
    '''            if (g->run())
                return;
        }
    }

    constexpr int kBlock = 128;''',
    '''            if (g->run()) {
                record(true, gpuStart);
                return;
            }
            std::lock_guard<std::mutex> lock(attMutex);
            ++attTimes[attKey].failures;
        }
    }

    const auto cpuStart = AttClock::now();
    constexpr int kBlock = 128;''')

patch(layers,
    '''        out.block(q0, off, nb, hd).noalias() = scores.transpose() * Vh;
    });
}''',
    '''        out.block(q0, off, nb, hd).noalias() = scores.transpose() * Vh;
    });
    record(false, cpuStart);
}''')

# Include the added header in the workflow's existing source patch.
subprocess.run(['git', 'add', '-N', str(target / 'permute.hpp')], check=True)
subprocess.run(['git', 'diff', '--check', '--', 'engine'], check=True)
print('PASS: V2.9 vectorized GELU and blocked tensor layouts integrated')
print('PASS: Adaptive attention backend routing integrated')
print('INFO: Same six-source weights, segment size, overlap and export retained')
print('INFO: Android build, numeric parity and device speed require verification')

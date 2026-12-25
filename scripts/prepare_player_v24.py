from pathlib import Path
import runpy

# Load previous working V2.3
base = Path(__file__).with_name("prepare_player (7).py")

if not base.is_file():
    raise FileNotFoundError(base)

ns = runpy.run_path(str(base))

patch = ns["patch"]

gpu = Path("engine/compute/gpu.cpp")
native = Path("engine/engine.cpp")
gpu_header = Path("engine/compute/gpu.hpp")

# GPU recovery
patch(gpu_header,
    'bool enabled();',
    '''bool enabled();
void disable_invalid_output();''')

patch(gpu,
    'std::atomic<bool> g_enabled{true};',
    '''std::atomic<bool> g_enabled{true};
std::atomic<bool> g_invalid_segment{false};''')

patch(gpu,
    'void set_enabled(bool on) { g_enabled.store(on); }',
    '''void disable_invalid_output()
{
    g_invalid_segment.store(true);
    g_broken.store(true);
}

void set_enabled(bool on) { g_enabled.store(on); }''')

patch(gpu,
    '''    if (!g_enabled.load())
        return "GPU switched off";
    ensure_started();''',
    '''    if (!g_enabled.load())
        return "GPU switched off";
    if (g_invalid_segment.load())
        return "GPU disabled after invalid segment; CPU fallback";
    ensure_started();''')

# Validate decoded audio
patch(native,
    '''        const double m = 0.5 * (static_cast<double>(pcm[2 * i]) + pcm[2 * i + 1]);''',
    '''        if (!std::isfinite(pcm[2 * i]) || !std::isfinite(pcm[2 * i + 1]))
        {
            res.error = "Decoded input contains invalid audio samples.";
            return res;
        }
        const double m = 0.5 * (static_cast<double>(pcm[2 * i]) + pcm[2 * i + 1]);''')

# Recoverable inference buffers
patch(native,
    '''            demucscpp::demucs_segment_buffers buffers(2, SEG, kNumSources);
            demucscpp::stft_buffers stft_buf(buffers.padded_segment_samples);''',
    '''            auto buffers = std::make_unique<demucscpp::demucs_segment_buffers>(2, SEG, kNumSources);
            auto stft_buf = std::make_unique<demucscpp::stft_buffers>(buffers->padded_segment_samples);''')

# Automatic segment recovery
patch(native,
    '''                buffers.mix.setZero();
                for (int i = 0; i < len; ++i)
                {
                    buffers.mix(0, padL + i) = sampleAt(start + i, 0);
                    buffers.mix(1, padL + i) = sampleAt(start + i, 1);
                }
                demucscpp::ProgressCallback cb = [](float, const std::string &) {
                    if (cancelled())
                        throw Cancelled();
                };
                demucscpp::model_inference(*model, buffers, stft_buf, cb, 0.0f, 1.0f);

                // Validate each segment before mixing or writing.
                for (int s = 0; s < kNumSources; ++s)
                {
                    if (!opts.write[s])
                        continue;

                    for (int ch = 0; ch < 2; ++ch)
                        for (int i = 0; i < len; ++i)
                            if (!std::isfinite(
                                buffers.targets_out(s, ch, padL + i)))
                                throw std::runtime_error(
                                    "Invalid samples in segment " +
                                    std::to_string(k + 1));
                }''',
    '''                demucscpp::ProgressCallback cb = [](float, const std::string &) {
                    if (cancelled())
                        throw Cancelled();
                };

                auto infer = [&]() {
                    buffers->mix.setZero();

                    for (int i = 0; i < len; ++i)
                    {
                        buffers->mix(0, padL + i) =
                            sampleAt(start + i, 0);

                        buffers->mix(1, padL + i) =
                            sampleAt(start + i, 1);
                    }

                    demucscpp::model_inference(
                        *model,
                        *buffers,
                        *stft_buf,
                        cb,
                        0.0f,
                        1.0f
                    );
                };

                auto valid = [&]() {
                    for (int s = 0; s < kNumSources; ++s)
                    {
                        if (!opts.write[s])
                            continue;

                        for (int ch = 0; ch < 2; ++ch)
                            for (int i = 0; i < len; ++i)
                                if (!std::isfinite(
                                    buffers->targets_out(s, ch, padL + i)))
                                    return false;
                    }

                    return true;
                };

                infer();

                if (!valid())
                {
                    if (cancelled())
                        throw Cancelled();

                    sdgpu::disable_invalid_output();

                    stft_buf.reset();
                    buffers.reset();

                    buffers = std::make_unique<
                        demucscpp::demucs_segment_buffers>(
                            2, SEG, kNumSources);

                    stft_buf = std::make_unique<
                        demucscpp::stft_buffers>(
                            buffers->padded_segment_samples);

                    infer();

                    if (!valid())
                        throw std::runtime_error(
                            "CPU retry produced invalid samples in segment " +
                            std::to_string(k + 1));
                }''')

patch(native,
    'aL[i] += weight[i] * buffers.targets_out(s, 0, padL + i);',
    'aL[i] += weight[i] * buffers->targets_out(s, 0, padL + i);')

patch(native,
    'aR[i] += weight[i] * buffers.targets_out(s, 1, padL + i);',
    'aR[i] += weight[i] * buffers->targets_out(s, 1, padL + i);')

print("PASS: V2.4 Automatic Recovery Engine")


from pathlib import Path
import runpy
import subprocess

base = Path(__file__).with_name("prepare_player_v25.py")
patch = runpy.run_path(str(base))["patch"]

cpp = Path("app/src/main/cpp")

decoder = Path(
    "app/src/main/java/org/stemdeckport/android/engine/AudioDecoder.kt"
)

header = cpp / "dr_flac.h"

subprocess.run([
    "curl", "-fL", "--retry", "3",
    "https://raw.githubusercontent.com/mackron/dr_libs/"
    "dfbebc36e7a17a0f9511798c1bd77d96f0e74413/dr_flac.h",
    "-o", str(header)
], check=True)

# Dedicated FLAC decoding interface

patch(
    decoder,
    "    private const val MAX_SECONDS = 2 * 60 * 60",
    """    private const val MAX_SECONDS = 2 * 60 * 60

    @JvmStatic
    private external fun nativeDecodeFlac(
        input: String,
        output: String,
        listener: ProgressListener
    ): LongArray

    private fun decodeFlac(
        input: File,
        rawOut: File,
        onProgress: (Float) -> Boolean
    ): Decoded {
        System.loadLibrary("sdengine")

        try {
            val result = nativeDecodeFlac(
                input.absolutePath,
                rawOut.absolutePath,
                ProgressListener { fraction, _ ->
                    onProgress(fraction)
                }
            )

            val decoded = Decoded(
                result[0].toInt(),
                result[1].toInt(),
                result[2]
            )

            if (decoded.frames < 1024 ||
                rawOut.length() !=
                decoded.frames * decoded.channels * 4L
            ) {
                throw IOException("FLAC PCM length mismatch.")
            }

            return decoded

        } catch (e: Exception) {
            rawOut.delete()
            throw e
        }
    }"""
)

# Detect native FLAC before using Android MediaCodec

patch(
    decoder,
    "        val extractor = MediaExtractor()",
    """        val magic = ByteArray(4)

        val nativeFlac = input.inputStream().use {
            it.read(magic) == 4 &&
                magic.contentEquals(
                    byteArrayOf(102, 76, 97, 67)
                )
        }

        if (nativeFlac ||
            input.extension.equals("flac", ignoreCase = true)
        ) {
            return decodeFlac(input, rawOut, onProgress)
        }

        val extractor = MediaExtractor()"""
)

# Detect FLAC files without an appropriate extension

patch(
    decoder,
    "        val mime = format.getString(MediaFormat.KEY_MIME)!!",
    """        val mime = format.getString(MediaFormat.KEY_MIME)!!

        if (mime.equals("audio/flac", ignoreCase = true)) {
            extractor.release()
            return decodeFlac(input, rawOut, onProgress)
        }"""
)

# Native lossless FLAC decoder

jni = cpp / "jni.cpp"

with jni.open("a", encoding="utf-8") as f:
    f.write(r'''

#define DR_FLAC_IMPLEMENTATION
#include "dr_flac.h"

#include <cstdio>
#include <cmath>
#include <cstdint>
#include <vector>
#include <algorithm>
#include <exception>

extern "C" JNIEXPORT jlongArray JNICALL
Java_org_stemdeckport_android_engine_AudioDecoder_nativeDecodeFlac(
    JNIEnv* env,
    jclass,
    jstring input,
    jstring output,
    jobject listener
)
{
    try {
        const auto in = toString(env, input);
        const auto out = toString(env, output);

        std::unique_ptr<drflac, decltype(&drflac_close)> flac(
            drflac_open_file(in.c_str(), nullptr),
            &drflac_close
        );

        if (!flac ||
            !flac->sampleRate ||
            !flac->channels ||
            flac->channels > 8)
        {
            throwNew(
                env,
                "java/io/IOException",
                "Cannot open FLAC stream."
            );
            return nullptr;
        }

        const auto rate = flac->sampleRate;
        const auto channels = flac->channels;
        const auto expected = flac->totalPCMFrameCount;

        const uint64_t maxFrames =
            uint64_t(rate) * 7200;

        if (expected > maxFrames)
        {
            throwNew(
                env,
                "java/io/IOException",
                "FLAC exceeds two hours."
            );
            return nullptr;
        }

        std::unique_ptr<FILE, decltype(&fclose)> file(
            fopen(out.c_str(), "wb"),
            &fclose
        );

        if (!file)
        {
            throwNew(
                env,
                "java/io/IOException",
                "Cannot create FLAC PCM file."
            );
            return nullptr;
        }

        auto progress = makeProgress(env, listener);

        std::vector<float> pcm(8192 * channels);

        uint64_t frames = 0;

        for (;;)
        {
            const auto n =
                drflac_read_pcm_frames_f32(
                    flac.get(),
                    8192,
                    pcm.data()
                );

            if (!n)
                break;

            frames += n;

            if (frames > maxFrames)
            {
                throwNew(
                    env,
                    "java/io/IOException",
                    "FLAC exceeds two hours."
                );
                return nullptr;
            }

            const size_t samples =
                size_t(n) * channels;

            for (size_t i = 0; i < samples; ++i)
            {
                if (!std::isfinite(pcm[i]) ||
                    std::abs(pcm[i]) > 1.001f)
                {
                    throwNew(
                        env,
                        "java/io/IOException",
                        "Invalid native FLAC PCM."
                    );
                    return nullptr;
                }
            }

            if (fwrite(
                    pcm.data(),
                    sizeof(float),
                    samples,
                    file.get()
                ) != samples)
            {
                throwNew(
                    env,
                    "java/io/IOException",
                    "Cannot write FLAC PCM."
                );
                return nullptr;
            }

            const float fraction = expected
                ? std::min(
                    0.999f,
                    float(double(frames) / double(expected))
                  )
                : 0.0f;

            if (!progress(fraction, "Decoding FLAC"))
            {
                throwNew(
                    env,
                    "java/util/concurrent/CancellationException",
                    "cancelled"
                );
                return nullptr;
            }
        }

        if (frames < 1024 ||
            (expected && frames != expected))
        {
            throwNew(
                env,
                "java/io/IOException",
                "Incomplete FLAC stream."
            );
            return nullptr;
        }

        if (fclose(file.release()) != 0)
        {
            throwNew(
                env,
                "java/io/IOException",
                "Cannot finish FLAC PCM."
            );
            return nullptr;
        }

        if (!progress(1.0f, "Decoding FLAC"))
        {
            throwNew(
                env,
                "java/util/concurrent/CancellationException",
                "cancelled"
            );
            return nullptr;
        }

        jlong result[3] = {
            jlong(rate),
            jlong(channels),
            jlong(frames)
        };

        auto arr = env->NewLongArray(3);

        if (arr)
            env->SetLongArrayRegion(arr, 0, 3, result);

        return arr;
    }
    catch (const std::exception& e)
    {
        throwNew(
            env,
            "java/io/IOException",
            e.what()
        );
        return nullptr;
    }
    catch (...)
    {
        throwNew(
            env,
            "java/io/IOException",
            "Native FLAC decoding failed."
        );
        return nullptr;
    }
}

''')

print("PASS: V2.6 Native FLAC decoder integrated")
print("PASS: Full-length FLAC decoding enabled")
print("PASS: Float32 PCM validation enabled")
print("PASS: Existing MP3 decoder retained")
print("INFO: Runtime verification pending")

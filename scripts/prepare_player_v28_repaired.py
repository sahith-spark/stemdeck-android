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

# V2.8: keep lossless mixer masters; encode actual source-format downloads.
import hashlib
import os
import shlex
import shutil
import subprocess
import tempfile

kt = Path('app/src/main/java/org/stemdeckport/android')
job = kt/'data/Job.kt'
store = kt/'data/JobStore.kt'
mix = kt/'data/MixExport.kt'
server = kt/'server/LocalServer.kt'
activity = kt/'ui/MainActivity.kt'
ui = Path('app/src/main/assets/web/mobile/app.js')

patch(job, '    var format: String = "wav"', '''    var format: String = "wav"
    var originalExportFormat: String? = null''')
patch(job, '        put("source_format", JSONObject.NULL)', '''        put("source_format", JSONObject.NULL)
        put("original_export_format", originalExportFormat ?: JSONObject.NULL)''')
patch(job, '            job.format = o.optString("stem_format", "wav").takeIf { it == "mp3" } ?: "wav"', '''            job.format = o.optString("stem_format", "wav").takeIf { it == "mp3" } ?: "wav"
            job.originalExportFormat = o.optString("original_export_format", "").takeIf { it.isNotBlank() && it != "null" }''')
patch(store, '        job.format = if (format == "mp3") "mp3" else "wav"', '''        job.format = "wav"
        job.originalExportFormat = OriginalExport.detect(dest)''')
# A previously separated local FLAC/MP3/WAV can be exported without repeating AI.
patch(server, '        val format = body.optString("format", "wav").takeIf { it in Settings.FORMATS } ?: "wav"', '        val format = "wav"')
patch(server, '        if (cached != null) return json(200, JSONObject().put("job_id", cached.id).put("status", "done"))', '''        if (cached != null) {
            if (cached.originalExportFormat == null) {
                val known = org.stemdeckport.android.data.OriginalExport.detectName(song.name)
                if (known != null) store.update(cached.id) { it.originalExportFormat = known }
            }
            return json(200, JSONObject().put("job_id", cached.id).put("status", "done"))
        }''')

# Both the WebView download handler and the HTTP download route use the same exporter.
patch(activity, '        val format = app.settings.stemFormat\n        val fileName = "${LocalServer.safeFileName(job.title)} (mix).$format"', '''        val profile = try {
            org.stemdeckport.android.data.OriginalExport.profile(job)
        } catch (e: Exception) {
            Toast.makeText(this, e.message, Toast.LENGTH_LONG).show()
            return
        }
        val format = profile.substringBefore(':')
        val fileName = "${LocalServer.safeFileName(job.title)} (mix).$format"''')
patch(activity, 'saveToDownloads(fileName, MixExport.mimeType(format), "Exporting the mix…") { out ->\n            MixExport.write(app.store, job, names, g, format, cacheDir, out, click)', '''saveToDownloads(fileName, org.stemdeckport.android.data.OriginalExport.mime(format), "Exporting the original-format mix…") { out ->
            org.stemdeckport.android.data.OriginalExport.writeMix(this, app.store, job, names, g, profile, cacheDir, out, click)''')
patch(activity, '            StemsZip.write(files, StemsZip.titleSlug(job.title), out)', '''            org.stemdeckport.android.data.OriginalExport.writeZip(this, job, files, out)''')
patch(server, '''        val fmt = s.parameters["format"]?.firstOrNull()
        if (fmt != null && fmt != job.format) {
            return json(422, detail("this song's stems are stored as ${job.format.uppercase()}"))
        }''', '''        try { org.stemdeckport.android.data.OriginalExport.profile(job) }
        catch (e: Exception) { return json(422, detail(e.message ?: "Unsupported export format")) }''')
patch(server, 'pipeOut.use { StemsZip.write(files, StemsZip.titleSlug(job.title), it) { !pipeIn.closed } }', '''pipeOut.use { org.stemdeckport.android.data.OriginalExport.writeZip(context, job, files, it) { !pipeIn.closed } }''')
patch(server, '        val format = settings.stemFormat\n        val click = MixExport.clickFrom', '''        val profile = try { org.stemdeckport.android.data.OriginalExport.profile(job) }
        catch (e: Exception) { return json(422, detail(e.message ?: "Unsupported export format")) }
        val format = profile.substringBefore(':')
        val click = MixExport.clickFrom''')
patch(server, 'pipeOut.use { MixExport.write(store, job, names, g, format, context.cacheDir, it, click) { !pipeIn.closed } }', '''pipeOut.use { org.stemdeckport.android.data.OriginalExport.writeMix(context, store, job, names, g, profile, context.cacheDir, it, click) { !pipeIn.closed } }''')
patch(server, 'newChunkedResponse(status(200, "OK"), MixExport.mimeType(format), pipeIn)', 'newChunkedResponse(status(200, "OK"), org.stemdeckport.android.data.OriginalExport.mime(format), pipeIn)')

# Remove misleading format selector: all new mixer masters use WAV, downloads match input.
s = ui.read_text()
# V2.3 already renamed FILE FORMAT to STEM OUTPUT FORMAT.
# Accept either known heading, but fail with a useful message on ambiguous layouts.
starts = [
    '      <div class="eyebrow">STEM OUTPUT FORMAT</div>',
    '      <div class="eyebrow">FILE FORMAT</div>',
]
end = '      <div class="eyebrow">PROCESSING</div>'
matches = [heading for heading in starts if heading in s]
if len(matches) != 1 or s.count(matches[0]) != 1 or s.count(end) != 1:
    raise RuntimeError(f'{ui}: expected one known format heading and one processing heading')
left = s.index(matches[0])
right = s.index(end)
if right <= left or 'STEM_FORMATS.map' not in s[left:right]:
    raise RuntimeError(f'{ui}: unexpected format selector layout; refusing to remove unrelated UI')
s = s[:left] + '''      <div class="eyebrow">EXPORT FORMAT</div>
      <div class="chips"><button class="chip-btn on" disabled><span class="nm">Original format<br><span style="font-size:11.5px;color:var(--muted)">Automatic · offline encoding</span></span>${ICON.check}</button></div>
''' + s[right:]
s = s.replace('  if (s && (s.stem_format === "mp3" || s.stem_format === "wav")) state.stemFormat = s.stem_format;', '  state.stemFormat = "wav";')
s = s.replace('Export stems (ZIP)', 'Export stems (original format ZIP)')
ui.write_text(s)
print("PASS: Original format UI selector applied")

# Append to existing tracked source file, retaining all existing MixExport methods.
with mix.open('a') as out:
    out.write(r'''

/** Actual source-format encodes, separate from the sample-aligned mixer masters. */
object OriginalExport {
    private val simple = setOf("flac", "wav", "mp3", "aac", "opus", "aif", "aiff")
    fun detectName(name: String): String? = name.substringAfterLast('.', "").lowercase().takeIf { it in simple }

    fun detect(file: File): String {
        detectName(file.name)?.let { return it }
        val ext = file.extension.lowercase()
        val ex = android.media.MediaExtractor()
        val codec = try {
            ex.setDataSource(file.absolutePath)
            (0 until ex.trackCount).mapNotNull { ex.getTrackFormat(it).getString(android.media.MediaFormat.KEY_MIME) }
                .firstOrNull { it.startsWith("audio/") }
        } catch (_: Exception) { null } finally { ex.release() }
        return when {
            ext in setOf("m4a", "mp4", "m4b") && codec == "audio/mp4a-latm" -> "$ext:aac"
            ext in setOf("m4a", "mp4", "m4b") && codec == "audio/alac" -> "$ext:alac"
            ext in setOf("ogg", "oga") && codec == "audio/vorbis" -> "$ext:vorbis"
            ext in setOf("ogg", "oga") && codec == "audio/opus" -> "$ext:opus"
            else -> "unsupported:${ext.ifEmpty { "unknown" }}"
        }
    }

    fun profile(job: Job): String {
        // Older jobs have no source metadata. Keep their real stored format.
        val p = job.originalExportFormat ?: job.format
        if (p.startsWith("unsupported:"))
            throw java.io.IOException("Original format ${p.substringAfter(':')} is not supported for export; mixer stems are retained.")
        return p
    }

    fun mime(ext: String) = when (ext) {
        "mp3" -> "audio/mpeg"
        "flac" -> "audio/flac"
        "wav" -> "audio/wav"
        "m4a", "m4b", "mp4" -> "audio/mp4"
        "aac" -> "audio/aac"
        "ogg", "oga", "opus" -> "audio/ogg"
        "aif", "aiff" -> "audio/aiff"
        else -> "application/octet-stream"
    }

    private fun encode(context: android.content.Context, src: File, dst: File, profile: String, keepGoing: () -> Boolean) {
        if (!keepGoing()) throw java.util.concurrent.CancellationException("stopped")
        if (!src.isFile || src.length() == 0L) throw java.io.IOException("Missing mixer master")
        // Direct copy only for a genuinely identical stored format.
        if (profile == src.extension) {
            src.copyTo(dst, overwrite = true)
            return
        }
        val wav = if (src.extension == "mp3") {
            File(dst.parentFile, dst.nameWithoutExtension + "-master.wav").also {
                Mp3Codec.decode(src, it) { keepGoing() }
            }
        } else src
        try {
            if (profile == "wav") { wav.copyTo(dst, overwrite = true); return }
            if (profile == "mp3") { Mp3Codec.encode(wav, dst) { keepGoing() }; return }
            val args = when (profile.substringAfter(':', profile)) {
                "flac" -> listOf("-c:a", "flac", "-compression_level", "3", "-f", "flac")
                "aac" -> listOf("-c:a", "aac", "-b:a", "256k", "-f", if (profile == "aac") "adts" else "mp4")
                "alac" -> listOf("-c:a", "alac", "-f", "mp4")
                "opus" -> listOf("-c:a", "opus", "-strict", "-2", "-ar", "48000", "-b:a", "192k", "-f", "ogg")
                "vorbis" -> listOf("-c:a", "vorbis", "-strict", "-2", "-q:a", "6", "-f", "ogg")
                "aif", "aiff" -> listOf("-c:a", "pcm_s16be", "-f", "aiff")
                else -> throw java.io.IOException("Unsupported original format: $profile")
            }
            val exe = File(context.applicationInfo.nativeLibraryDir, "libstemffmpeg.so")
            if (!exe.isFile || !exe.canExecute()) throw java.io.IOException("Offline export encoder is missing from this APK")
            val log = File(dst.parentFile, dst.name + ".log")
            val cmd = listOf(exe.absolutePath, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", wav.absolutePath,
                "-map", "0:a:0", "-vn", "-sn", "-dn", "-ac", "2", "-map_metadata", "-1") + args + dst.absolutePath
            val proc = ProcessBuilder(cmd).redirectErrorStream(true).redirectOutput(log).start()
            try {
                while (!proc.waitFor(200, java.util.concurrent.TimeUnit.MILLISECONDS)) {
                    if (!keepGoing()) throw java.util.concurrent.CancellationException("stopped")
                }
                if (proc.exitValue() != 0 || !dst.isFile || dst.length() == 0L)
                    throw java.io.IOException("Export $profile failed: " + log.readText().takeLast(600))
            } finally {
                if (proc.isAlive) { proc.destroyForcibly(); proc.waitFor() }
                log.delete()
            }
        } finally {
            if (wav != src) wav.delete()
        }
    }

    fun writeZip(context: android.content.Context, job: Job, files: List<Pair<String, File>>, out: OutputStream, keepGoing: () -> Boolean = { true }) {
        val p = profile(job)
        val ext = p.substringBefore(':')
        val tmp = File(context.cacheDir, "original-zip-${java.util.UUID.randomUUID()}").apply { mkdirs() }
        try {
            val encoded = files.map { (name, file) ->
                if (p == file.extension) name to file
                else {
                    val dest = File(tmp, "$name.$ext")
                    encode(context, file, dest, p, keepGoing)
                    name to dest
                }
            }
            StemsZip.write(encoded, StemsZip.titleSlug(job.title), out, keepGoing)
        } finally { tmp.deleteRecursively() }
    }

    fun writeMix(context: android.content.Context, store: JobStore, job: Job, names: List<String>, gains: List<Float>, p: String,
                 tmpRoot: File, out: OutputStream, click: MixExport.Click?, keepGoing: () -> Boolean = { true }) {
        if (p == "wav" || p == "mp3") {
            MixExport.write(store, job, names, gains, p, tmpRoot, out, click, keepGoing)
            return
        }
        val tmp = File(tmpRoot, "original-mix-${java.util.UUID.randomUUID()}").apply { mkdirs() }
        try {
            val wav = File(tmp, "master.wav")
            wav.outputStream().buffered().use { MixExport.write(store, job, names, gains, "wav", tmpRoot, it, click, keepGoing) }
            val dest = File(tmp, "mix.${p.substringBefore(':')}")
            encode(context, wav, dest, p, keepGoing)
            dest.inputStream().use { it.copyTo(out, 1 shl 16) }
            out.flush()
        } finally { tmp.deleteRecursively() }
    }
}
''')

# Build a separate offline FFmpeg executable from checksum-pinned LGPL source.
# Executable is installed by Android from jniLibs (legacy packaging already enabled).
version = '7.1.4'
archive = Path('FFmpeg-source.tar.xz').resolve()
url = f'https://ffmpeg.org/releases/ffmpeg-{version}.tar.xz'
expected = 'f78122efff098fc75d0213021bfc5ddbf94dd993970cab846bd9e0dfa72564beeae5a65616e4394f1591e28472409ea404f1390fee2780ebddc39ba69a97f9a9'
subprocess.run(['curl', '-fL', '--retry', '3', url, '-o', str(archive)], check=True)
assert hashlib.sha512(archive.read_bytes()).hexdigest() == expected, 'FFmpeg archive SHA512 mismatch'
ndk = Path(os.environ['ANDROID_HOME'])/'ndk/27.2.12479018/toolchains/llvm/prebuilt/linux-x86_64'
assert ndk.is_dir(), 'Android NDK missing'
output = Path('app/src/main/jniLibs').resolve()
assets = Path('app/src/main/assets/licenses').resolve()
assets.mkdir(parents=True, exist_ok=True)
buildinfo = [f'FFmpeg {version}', 'Source: ' + url, 'SHA512: ' + expected,
             'Standalone executable, LGPL-2.1-or-later; no GPL or nonfree components enabled.',
             'Android NDK 27.2.12479018; no network protocols enabled.']
with tempfile.TemporaryDirectory(prefix='stemffmpeg-') as td:
    root = Path(td)
    subprocess.run(['tar', '-xJf', str(archive), '-C', str(root)], check=True)
    source = root/f'ffmpeg-{version}'
    for lic in ['COPYING.LGPLv2.1', 'LICENSE.md']:
        if (source/lic).is_file(): shutil.copy2(source/lic, assets/('FFmpeg-'+lic))
    for abi, arch, target in [('arm64-v8a','aarch64','aarch64-linux-android29'), ('x86_64','x86_64','x86_64-linux-android29')]:
        build = root/abi
        build.mkdir()
        clang = ndk/'bin'/f'{target}-clang'
        config = [str(source/'configure'), '--target-os=android', f'--arch={arch}', '--enable-cross-compile',
            f'--cc={clang}', f'--ld={clang}', f'--ar={ndk}/bin/llvm-ar', f'--nm={ndk}/bin/llvm-nm',
            f'--ranlib={ndk}/bin/llvm-ranlib', f'--strip={ndk}/bin/llvm-strip', f'--sysroot={ndk}/sysroot',
            '--enable-static','--disable-shared','--enable-pic','--disable-autodetect','--disable-network',
            '--disable-doc','--disable-ffplay','--disable-ffprobe','--disable-avdevice','--disable-postproc',
            '--disable-everything','--enable-ffmpeg','--enable-protocol=file','--enable-demuxer=wav',
            '--enable-decoder=pcm_s16le','--enable-encoder=flac,alac,aac,opus,vorbis,pcm_s16be',
            '--enable-muxer=flac,mp4,adts,ogg,aiff','--enable-filter=aresample,aformat,anull,atrim,asetpts,format,null,trim,setpts,scale',
            '--extra-ldflags=-Wl,-z,max-page-size=16384', '--enable-small']
        if abi == 'x86_64': config.append('--disable-x86asm')
        buildinfo.append(abi + ': ' + shlex.join(config))
        subprocess.run(config, cwd=build, check=True)
        subprocess.run(['make', '-j', str(min(4, os.cpu_count() or 2)), 'ffmpeg'], cwd=build, check=True)
        dest = output/abi/'libstemffmpeg.so'
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(build/'ffmpeg', dest)
        dest.chmod(0o755)
        subprocess.run([str(ndk/'bin/llvm-readelf'), '-h', str(dest)], check=True)
    info = '\n'.join(buildinfo) + '\n'
    (assets/'FFmpeg-build.txt').write_text(info)
    Path('FFmpeg-build.txt').write_text(info)
print('PASS: V2.8 original-format export source integrated; offline encoders built')
print('INFO: Android export runtime and speed still require device verification')

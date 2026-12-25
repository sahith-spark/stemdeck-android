from pathlib import Path

root = Path('app/src/main')
kt = root / 'java/org/stemdeckport/android'

def patch(path, old, new):
    s = path.read_text()
    if s.count(old) != 1:
        raise RuntimeError(f'{path}: expected one match for {old[:80]!r}')
    path.write_text(s.replace(old, new, 1))

patch(root/'AndroidManifest.xml', '    <application', '''    <uses-permission android:name="android.permission.READ_MEDIA_AUDIO" />
    <uses-permission android:name="android.permission.READ_EXTERNAL_STORAGE" android:maxSdkVersion="32" />
    <application''')
patch(Path('app/build.gradle.kts'), 'applicationId = "org.stemdeckport.android"', 'applicationId = "com.sahith.stemplayer"')
activity = kt/'ui/MainActivity.kt'
patch(activity, '    @SuppressLint("SetJavaScriptEnabled")', '''    private val audioPermission get() = if (Build.VERSION.SDK_INT >= 33)
        Manifest.permission.READ_MEDIA_AUDIO else Manifest.permission.READ_EXTERNAL_STORAGE

    private val askAudio = registerForActivityResult(ActivityResultContracts.RequestPermission()) {
        if (::web.isInitialized) web.evaluateJavascript("window.reloadLocalMusic?.()", null)
        askNotificationIfNeeded()
    }

    private fun askNotificationIfNeeded() {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
    }

    @SuppressLint("SetJavaScriptEnabled")''')
patch(activity, '''        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }''', '''        if (ContextCompat.checkSelfPermission(this, audioPermission) != PackageManager.PERMISSION_GRANTED) {
            askAudio.launch(audioPermission)
        } else askNotificationIfNeeded()''')
patch(activity, '    override fun onDestroy() {', '''    override fun onStop() {
        app.server.stopDeviceMusic()
        super.onStop()
    }

    override fun onDestroy() {''')
patch(kt/'App.kt', 'ModelStore(File(filesDir, "models"))', 'ModelStore(File(filesDir, "models"), assets)')
models = kt/'engine/ModelStore.kt'
patch(models, 'class ModelStore(private val dir: File) {', 'class ModelStore(private val dir: File, private val assets: android.content.res.AssetManager? = null) {')
patch(models, '        if (isReady(spec)) return target', '''        if (isReady(spec)) return target
        if (spec == Models.DEMUCS) {
            val part = File(dir, "${spec.fileName}.part")
            val digest = MessageDigest.getInstance("SHA-256")
            try {
                val source = assets ?: throw IOException("Bundled Demucs model missing")
                source.open("offline/${spec.fileName}").use { input ->
                    part.outputStream().use { out ->
                        val buf = ByteArray(1 shl 16)
                        var have = 0L
                        while (true) {
                            val n = input.read(buf)
                            if (n < 0) break
                            out.write(buf, 0, n)
                            digest.update(buf, 0, n)
                            have += n
                            if (!onProgress(have.toFloat() / spec.bytes)) throw CancellationException("cancelled")
                        }
                    }
                }
                val hash = digest.digest().joinToString("") { "%02x".format(it) }
                if (part.length() != spec.bytes || hash != spec.sha256) throw IOException("Bundled model checksum mismatch")
                if (!part.renameTo(target)) throw IOException("Could not store offline model")
                return target
            } finally { part.delete() }
        }''')
service = kt/'work/SeparationService.kt'
old = 'set("downloading", "Downloading the separation model (first time only, 55 MB)"'
source = service.read_text()
assert source.count(old) == 2
service.write_text(source.replace(old, 'set("analyzing", "Preparing bundled offline model (first time only)"'))
patch(service, 'val sepEnd = 0.80', 'val sepEnd = if (mp3) 0.92 else 0.99')
patch(service, 'prepared.path, stemsDir.path, NativeEngine.SOURCES.toSet(),', 'prepared.path, stemsDir.path, selected.toSet(),')
patch(service, '''            analyzeBeats(id, stemsDir, notes, ::set, stopped, 0.80, 0.90)
            lap("beatgrid")
            analyzeKey(id, stemsDir, notes, ::set, 0.90)
            lap("key")''', '''            notes["beats"] = "Skipped in fast offline mode."
            notes["key"] = "Skipped in fast offline mode."''')
patch(kt/'data/Settings.kt', '?: "mp3"', '?: "wav"')

(kt/'server/DeviceMusic.kt').write_text(r'''package org.stemdeckport.android.server

import android.content.ContentUris
import android.content.Context
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import org.json.JSONArray
import org.json.JSONObject

class DeviceMusic(private val context: Context) {
    data class Song(val id: Long, val title: String, val artist: String,
                    val name: String, val size: Long, val modified: Long) {
        val key get() = "local:device:$id:$size:$modified"
        fun json() = JSONObject().put("id", id.toString()).put("title", title)
            .put("artist", artist).put("name", name)
    }
    private val base = MediaStore.Audio.Media.EXTERNAL_CONTENT_URI
    fun uri(id: Long) = ContentUris.withAppendedId(base, id)
    private fun query(id: Long? = null): List<Song> {
        val result = mutableListOf<Song>()
        context.contentResolver.query(
            if (id == null) base else uri(id),
            arrayOf(MediaStore.Audio.Media._ID, MediaStore.Audio.Media.TITLE,
                MediaStore.Audio.Media.ARTIST, MediaStore.Audio.Media.DISPLAY_NAME,
                MediaStore.Audio.Media.SIZE, MediaStore.Audio.Media.DATE_MODIFIED),
            null, null, if (id == null) "title COLLATE NOCASE ASC" else null
        )?.use { c ->
            while (c.moveToNext()) result.add(Song(c.getLong(0), c.getString(1) ?: "Untitled",
                c.getString(2) ?: "Unknown artist", c.getString(3) ?: "audio",
                c.getLong(4), c.getLong(5)))
        }
        return result
    }
    fun list() = JSONArray().apply { query().forEach { put(it.json()) } }
    fun find(id: Long) = query(id).firstOrNull()
    private val handler = Handler(Looper.getMainLooper())
    private var player: MediaPlayer? = null
    @Volatile private var snapshot = JSONObject().put("status", "idle")
    fun state() = snapshot
    private fun status(id: Long, value: String) {
        snapshot = JSONObject().put("id", id.toString()).put("status", value)
    }
    private fun release() { player?.release(); player = null }
    fun stop() { handler.post { release(); snapshot = JSONObject().put("status", "idle") } }
    fun play(id: Long) {
        handler.post {
            try {
                val p0 = player
                if (p0 != null && snapshot.optString("id") == id.toString()) {
                    when (snapshot.optString("status")) {
                        "playing" -> { p0.pause(); status(id, "paused"); return@post }
                        "paused" -> { p0.start(); status(id, "playing"); return@post }
                        "loading" -> return@post
                    }
                }
                release()
                val p = MediaPlayer()
                player = p
                status(id, "loading")
                p.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build())
                p.setDataSource(context, uri(id))
                p.setOnPreparedListener { if (player === it) { it.start(); status(id, "playing") } }
                p.setOnCompletionListener { if (player === it) { release(); status(id, "ended") } }
                p.setOnErrorListener { mp, _, _ ->
                    if (player === mp) { release(); status(id, "error") }; true
                }
                p.prepareAsync()
            } catch (_: Exception) { release(); status(id, "error") }
        }
    }
}
''')
server = kt/'server/LocalServer.kt'
patch(server, '    private val assets: AssetManager = context.assets', '''    private val assets: AssetManager = context.assets
    private val deviceMusic = DeviceMusic(context)
    fun stopDeviceMusic() = deviceMusic.stop()''')
patch(server, '        if (parts[0] != "jobs") return json(404, detail("not found"))', '''        if (parts[0] == "local") return localApi(s, parts)
        if (parts[0] != "jobs") return json(404, detail("not found"))''')
patch(server, '    private fun createJob(s: IHTTPSession): Response {', '''    private fun localApi(s: IHTTPSession, parts: List<String>): Response {
        try {
            if (s.method == Method.GET && parts.size == 1) return json(200, deviceMusic.list())
            if (s.method == Method.GET && parts == listOf("local", "state")) return json(200, deviceMusic.state())
            if (s.method == Method.POST && parts == listOf("local", "stop")) {
                deviceMusic.stop(); return json(200, JSONObject().put("ok", true))
            }
            if (s.method != Method.POST || parts.size != 3) return json(404, detail("not found"))
            val id = parts[1].toLongOrNull() ?: return json(400, detail("Invalid song"))
            val song = deviceMusic.find(id) ?: return json(404, detail("Song not found"))
            return when (parts[2]) {
                "play" -> { deviceMusic.play(id); json(200, JSONObject().put("ok", true)) }
                "extract" -> extractDevice(s, song)
                else -> json(404, detail("not found"))
            }
        } catch (_: SecurityException) { return json(403, detail("Allow audio permission in Android settings")) }
    }

    @Synchronized
    private fun extractDevice(s: IHTTPSession, song: DeviceMusic.Song): Response {
        val body = JSONObject(readBody(s).ifBlank { "{}" })
        val requested = body.optJSONArray("stems")
        val selected = NativeEngine.SOURCES.filter { name ->
            requested == null || (0 until requested.length()).any { requested.optString(it) == name }
        }.ifEmpty { NativeEngine.SOURCES }
        val format = body.optString("format", "wav").takeIf { it in Settings.FORMATS } ?: "wav"
        val cached = store.list().firstOrNull { job ->
            job.sourceUrl == song.key && job.trashedAt == null && job.format == format &&
                job.status == "done" && selected.all { it in job.stems && store.stemFile(job.id, it).isFile }
        }
        if (cached != null) return json(200, JSONObject().put("job_id", cached.id).put("status", "done"))
        val queued = store.list().firstOrNull { job ->
            job.sourceUrl == song.key && job.trashedAt == null && job.format == format &&
                !job.finished && selected.all { it in job.selectedStems }
        }
        if (queued != null) return json(200, JSONObject().put("job_id", queued.id).put("status", queued.status))
        val ext = song.name.substringAfterLast('.', "bin").lowercase().takeIf { it.matches(Regex("[a-z0-9]{1,8}")) } ?: "bin"
        val staged = File(context.cacheDir, "local-${System.nanoTime()}.$ext")
        try {
            context.contentResolver.openInputStream(deviceMusic.uri(song.id))?.use { input ->
                staged.outputStream().use { input.copyTo(it, 1 shl 16) }
            } ?: throw java.io.IOException("Cannot read audio")
            val job = store.create(song.title, song.key, selected, staged, format)
            onJobQueued()
            return json(200, JSONObject().put("job_id", job.id).put("status", job.status))
        } finally { staged.delete() }
    }

    private fun createJob(s: IHTTPSession): Response {''')
js = root/'assets/web/mobile/app.js'
patch(js, 'const FILTERS = ["All", "Favorites"];', 'const FILTERS = ["Local Music", "All", "Favorites"];')
patch(js, ' : "mixer";', ' : "library";')
patch(js, '  filter: "All",', '''  filter: "Local Music",
  localSongs: [], localMessage: "Scanning device music…", localPlayer: {}, extractLocal: null,''')
patch(js, '  stemFormat: "mp3",', '  stemFormat: "wav",')
patch(js, '${libraryBody()}', '${state.filter === "Local Music" ? localBody() : libraryBody()}')
patch(js, 'function libraryScreen() {', '''function localBody() {
  return `<button class="cta sm ghost" data-action="local-refresh">Refresh local music</button>
    <div class="lib-note">${esc(state.localMessage)}</div>` + state.localSongs.map(s => `
    <div class="track">
      <div class="track-info"><div class="t">${esc(s.title)}</div><div class="s">${esc(s.artist)} · ${esc(s.name.split('.').pop().toUpperCase())}</div></div>
      <button class="track-load" data-action="local-play" data-id="${esc(s.id)}">${state.localPlayer.id === s.id && state.localPlayer.status === "playing" ? "Pause" : "Play"}</button>
      <button class="track-load" data-action="local-extract" data-id="${esc(s.id)}">Extract</button>
    </div>`).join("");
}
async function loadLocalMusic() {
  try {
    const r = await fetch("/api/local");
    if (!r.ok) throw new Error((await r.json()).detail || "Cannot scan audio");
    state.localSongs = await r.json();
    state.localMessage = `${state.localSongs.length} local audio files`;
  } catch (e) { state.localMessage = e.message; }
  if (state.tab === "library") render();
}
window.reloadLocalMusic = loadLocalMusic;
function stopLocalMusic() {
  state.localPlayer = {};
  fetch("/api/local/stop", {method:"POST"}).catch(() => {});
}
setInterval(async () => {
  if (document.hidden) return;
  try {
    const r = await fetch("/api/local/state");
    if (!r.ok) return;
    const p = await r.json();
    if (JSON.stringify(p) !== JSON.stringify(state.localPlayer)) {
      state.localPlayer = p;
      if (p.status === "error") toast("Audio playback failed");
      render();
    }
  } catch {}
}, 1000);
function libraryScreen() {''')
patch(js, '  switch (a) {', '''  switch (a) {
    case "local-refresh": loadLocalMusic(); return;
    case "local-play": {
      pendingPlay = false; countInGeneration++; metronome?.cancelCountIn?.();
      engine?.pause(); state.playing = false;
      fetch(`/api/local/${t.dataset.id}/play`, {method:"POST"}).then(r => {
        if (!r.ok) toast("Could not play song");
      }).catch(() => toast("Could not play song"));
      return;
    }
    case "local-extract": {
      const song = state.localSongs.find(s => s.id === t.dataset.id);
      if (!song) return;
      state.extractFile = null; state.extractLocal = song; state.tab = "extract";
      startExtraction(); render(); return;
    }''')
patch(js, 'async function openTrack(card, { autoplay = false } = {}) {', 'async function openTrack(card, { autoplay = false } = {}) {\n  stopLocalMusic();')
patch(js, 'function togglePlay() {', 'function togglePlay() {\n  stopLocalMusic();')
patch(js, 'function miniPlayer() {', '''function miniPlayer() {
  const p = state.localPlayer;
  const song = state.localSongs.find(s => s.id === p.id);
  if (song && ["playing", "paused", "loading"].includes(p.status)) {
    return `<div class="mini"><div class="mini-info"><div class="t">${esc(song.title)}</div><div class="s">Original audio</div></div>
      <button class="mini-play" data-action="local-play" data-id="${esc(song.id)}">${p.status === "playing" ? ICON.pause(17, "#1a1206") : ICON.play(18, "#1a1206")}</button></div>`;
  }''')
patch(js, 'const fileName = state.extractFile?.name;', 'const fileName = state.extractLocal?.name || state.extractFile?.name;')
patch(js, 'Upload audio to split it into stems on this phone.', 'Choose a local song in Library. Separation runs offline.')
patch(js, '>FILE FORMAT</div>', '>STEM OUTPUT FORMAT</div>')
patch(js, '  if (!file && !url)', '  if (!file && !url && !state.extractLocal)')
patch(js, '  let init, title;\n  if (file) {', '''  let init, title, endpoint = "/api/jobs";
  if (state.extractJob && !["done", "error", "cancelled", "stopped"].includes(state.extractJob.status)) {
    toast("An extraction is already running"); return;
  }
  if (state.extractLocal) {
    endpoint = `/api/local/${state.extractLocal.id}/extract`;
    title = state.extractLocal.title;
    init = {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({stems, format:state.stemFormat})};
  } else if (file) {''')
patch(js, 'const res = await fetch("/api/jobs", init);', 'const res = await fetch(endpoint, init);')
patch(js, 'state.extractFile = null;\n  state.extractUrl = "";', 'state.extractFile = null;\n  state.extractLocal = null;\n  state.extractUrl = "";')
patch(js, 'state.extractFile = e.target.files?.[0] || null;', 'state.extractFile = e.target.files?.[0] || null;\n    state.extractLocal = null;')
patch(js, '  if (!m.beat) need.push("the beat model for the click track (82 MB)");', '  // Beat analysis is disabled in this offline build.')
patch(js, '  return `<div class="model-note">The first song downloads ${need.join(" and ")}, once.</div>`;', '  return `<div class="model-note">Preparing the bundled offline model on first use.</div>`;')
patch(js, 'render();\nloadLibrary();', 'render();\nloadLibrary();\nloadLocalMusic();')
print('StemPlayer offline patches applied')

# V2.1 diagnostics and storage checks

jobs_js = root/'assets/web/js/shared/jobs.js'

patch(jobs_js,
    '    status: statusKind(state.status),',
    '''    status: statusKind(state.status),
    error: state.error || "",''')

patch(js,
    'canReimport ? "Track unavailable · tap to reimport" : "Track unavailable · re-upload to restore"',
    'esc(t.error || (canReimport ? "Track unavailable · tap to reimport" : "Track unavailable · re-upload to restore"))')

patch(js,
    'const line = failed ? "Failed" :',
    'const line = failed ? (j.error || "Failed") :')

patch(js,
    '  state.extractJob.stage = s.stage || s.status;',
    '''  state.extractJob.stage = s.stage || s.status;
  state.extractJob.error = s.error || "";
  state.extractJob.computeDevice = s.compute_device || "";''')

patch(js,
    'else if (s.status === "error") toast("Extraction failed.");',
    'else if (s.status === "error") { toast(s.error || "Extraction failed."); loadLibrary(); }')

patch(js,
    '      _finishExtractJob(jobId);\n    }\n    refreshModels();',
    '      if (s.status !== "error") _finishExtractJob(jobId);\n    }\n    refreshModels();')

patch(js,
    '${esc(line)}</div>',
    '${esc(line + (j.computeDevice && j.computeDevice !== "phone" ? " · " + j.computeDevice : ""))}</div>')

patch(service,
    '            val sepEnd = if (mp3) 0.92 else 0.99',
    '''            val requiredBytes = (stats.durationSec * 176400.0 * selected.size * (if (mp3) 1.3 else 1.0)).toLong() + 128L * 1024 * 1024
            val freeBytes = stemsDir.usableSpace
            if (freeBytes < requiredBytes) throw java.io.IOException(
                "Not enough storage: need ${requiredBytes / (1024 * 1024)} MB, available ${freeBytes / (1024 * 1024)} MB.")
            val sepEnd = if (mp3) 0.92 else 0.99''')

patch(service,
    '            lap("separate")',
    '''            lap("separate")
            prepared.delete()
            if (selected.any { !rms[NativeEngine.SOURCES.indexOf(it)].isFinite() }) {
                throw IllegalStateException("Invalid inference samples. Try CPU-only processing.")
            }''')

print('StemPlayer diagnostics patches applied')

# V2.2 GPU numerical stability

gpu = Path('engine/compute/gpu.cpp')

patch(gpu,
    '''        std::memcpy(o.dst, b.map + o.off, o.n * sizeof(float));
    }
    return true;''',
    '''        for (size_t i = 0; i < o.n; ++i)
        {
            if (!std::isfinite(b.map[o.off + i]))
            {
                g_broken.store(true);
                d.why = "GPU disabled: invalid numerical output; CPU fallback";
                return false;
            }
        }
    }

    // Commit outputs only after every buffer passes validation.
    for (const auto &o : im.outs)
    {
        const Buffer &b = im.bufs[o.id];
        std::memcpy(o.dst, b.map + o.off, o.n * sizeof(float));
    }
    return true;''')

patch(gpu,
    'if (std::fabs(want - out[7 + m + size_t(n) * ldc]) > 1e-3 * (1 + std::fabs(want)))',
    '''if (!std::isfinite(out[7 + m + size_t(n) * ldc]) ||
                std::fabs(want - out[7 + m + size_t(n) * ldc]) > 1e-3 * (1 + std::fabs(want)))''')

patch(gpu,
    'if (std::fabs(std::exp(S[j * 7 + i] - mx) / sum - Sout[j * 7 + i]) > 1e-4)',
    '''if (!std::isfinite(Sout[j * 7 + i]) ||
                std::fabs(std::exp(S[j * 7 + i] - mx) / sum - Sout[j * 7 + i]) > 1e-4)''')

native = Path('engine/engine.cpp')

patch(native,
    '''                demucscpp::model_inference(*model, buffers, stft_buf, cb, 0.0f, 1.0f);

                std::lock_guard<std::mutex> lk(m);''',
    '''                demucscpp::model_inference(*model, buffers, stft_buf, cb, 0.0f, 1.0f);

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
                }

                std::lock_guard<std::mutex> lk(m);''')

patch(service,
    '''            lap("separate")
            prepared.delete()''',
    '''            lap("separate")
            store.update(id) {
                it.computeDevice = NativeEngine.computeInfo(useGpu)
            }
            prepared.delete()''')

print("PASS: GPU numerical stability patches applied")

# V2.3 Stereo Fidelity

audio = root/'assets/web/js/chunkedAudioEngine.js'

patch(audio,
    '  const master = ctx.createGain();',
    '''  function stereoNode(node) {
    node.channelCount = 2;
    node.channelCountMode = "explicit";
    node.channelInterpretation = "speakers";
    return node;
  }

  const master = stereoNode(ctx.createGain());
  const headroom = Math.pow(10, -3 / 20);
  master.gain.value = headroom;''')

patch(audio,
    '  const buses = Array.from({ length: INPUT_COUNT }, () => ctx.createGain());',
    '  const buses = Array.from({ length: INPUT_COUNT }, () => stereoNode(ctx.createGain()));')

patch(audio,
    '''          numberOfOutputs: 1,
          outputChannelCount: [2],''',
    '''          numberOfOutputs: 1,
          channelCount: 2,
          channelCountMode: "explicit",
          channelInterpretation: "speakers",
          outputChannelCount: [2],''')

patch(audio,
    '''    const gain = ctx.createGain();
    const analyser = ctx.createAnalyser();''',
    '''    const gain = stereoNode(ctx.createGain());
    const analyser = stereoNode(ctx.createAnalyser());''')

patch(audio,
    'master.gain.setTargetAtTime(Math.max(0, v), ctx.currentTime, 0.01);',
    'master.gain.setTargetAtTime(Math.max(0, v) * headroom, ctx.currentTime, 0.01);')

print("PASS: Stereo fidelity patches applied")

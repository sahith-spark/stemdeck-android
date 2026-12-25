from pathlib import Path
import runpy

base = Path(__file__).with_name('prepare_player_v24.py')
patch = runpy.run_path(str(base))['patch']
decoder = Path('app/src/main/java/org/stemdeckport/android/engine/AudioDecoder.kt')

patch(decoder,
    'import android.media.MediaCodec\n',
    'import android.media.MediaCodec\nimport android.media.MediaCodecList\n')

patch(decoder,
    '        format.setInteger(MediaFormat.KEY_PCM_ENCODING, AudioFormat.ENCODING_PCM_FLOAT)',
    '''        val isFlac = mime.equals("audio/flac", ignoreCase = true)
        format.setInteger(MediaFormat.KEY_PCM_ENCODING,
            if (isFlac) AudioFormat.ENCODING_PCM_16BIT
            else AudioFormat.ENCODING_PCM_FLOAT)''')

patch(decoder,
    '            MediaCodec.createDecoderByType(mime).apply { configure(format, null, null, 0) }',
    '''            val software = if (isFlac) {
                MediaCodecList(MediaCodecList.REGULAR_CODECS).codecInfos
                    .firstOrNull { !it.isEncoder && it.isSoftwareOnly &&
                        it.supportedTypes.any { type -> type.equals(mime, ignoreCase = true) } }
            } else null
            val selected = if (software != null)
                MediaCodec.createByCodecName(software.name)
            else MediaCodec.createDecoderByType(mime)
            try {
                selected.configure(format, null, null, 0)
                selected
            } catch (e: Exception) {
                selected.release()
                throw e
            }''')

patch(decoder,
    '''                            if (info.size > 0) {
                                out.position(info.offset)''',
    '''                            if (info.size > 0 &&
                                info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG == 0) {
                                val bytes = when (encoding) {
                                    AudioFormat.ENCODING_PCM_8BIT -> 1
                                    AudioFormat.ENCODING_PCM_16BIT -> 2
                                    AudioFormat.ENCODING_PCM_24BIT_PACKED -> 3
                                    AudioFormat.ENCODING_PCM_32BIT,
                                    AudioFormat.ENCODING_PCM_FLOAT -> 4
                                    else -> throw IOException("Unsupported PCM encoding: $encoding")
                                }
                                if (channels <= 0 || info.size % (channels * bytes) != 0)
                                    throw IOException("Decoder returned an incomplete PCM frame.")
                                out.position(info.offset)''')

patch(decoder,
    '''                samples = (src.remaining() / 4).toLong()
                while (src.hasRemaining()) ch.write(src)''',
    '''                val check = src.duplicate().order(ByteOrder.LITTLE_ENDIAN)
                while (check.remaining() >= 4) {
                    val v = check.getFloat()
                    if (!v.isFinite() || kotlin.math.abs(v) > 8f)
                        throw IOException("Invalid float PCM from audio decoder.")
                }
                samples = (src.remaining() / 4).toLong()
                while (src.hasRemaining()) ch.write(src)''')

patch(decoder,
    '        if (frames < 1024) throw IOException("The file decoded to no audio.")',
    '''        if (frames < 1024) throw IOException("The file decoded to no audio.")
        if (rawOut.length() != frames * channels * 4L)
            throw IOException("Decoded PCM size does not match its frame count.")''')

print('PASS: V2.5 FLAC software PCM decoder and frame validation')

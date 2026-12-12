package dev.omniconvert.app

import android.content.Context
import android.graphics.Bitmap
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Base64
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.util.UnstableApi
import androidx.media3.transformer.Composition
import androidx.media3.transformer.DefaultEncoderFactory
import androidx.media3.transformer.EditedMediaItem
import androidx.media3.transformer.ExportException
import androidx.media3.transformer.ExportResult
import androidx.media3.transformer.Transformer
import androidx.media3.transformer.VideoEncoderSettings
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.UUID
import java.util.concurrent.CompletableFuture

@UnstableApi
internal class AndroidMedia(private val context: Context) {
    private val handler = Handler(Looper.getMainLooper())
    private val video = listOf("mp4", "mov", "m4v", "webm", "mkv", "3gp")
    private val audio = listOf("mp3", "wav", "flac", "m4a", "aac", "ogg", "opus")
    private val limit = 24 * 1024 * 1024

    fun catalog(): String {
        val timing = JSONArray().put(number("start", "Start (seconds)", 0))
            .put(number("end", "End (seconds, 0 = end of file)", 0))
        return JSONArray()
            .put(tool("vid_convert", "VID", "Convert to MP4", "Export H.264 video with AAC audio."))
            .put(tool("vid_compress", "VID", "Compress Video", "Export at a requested video bitrate.",
                JSONArray().put(number("bitrate", "Video bitrate (kbps)", 1200, 100, 20000))))
            .put(tool("vid_trim", "VID", "Trim Video", "Export a time range to MP4.", timing))
            .put(tool("vid_mute", "VID", "Mute Video", "Remove the audio track and export to MP4."))
            .put(tool("vid_extract_audio", "VID", "Extract Audio", "Save the audio track as AAC in M4A."))
            .put(tool("vid_to_gif", "VID", "Video to GIF", "Make an animated GIF from a clip of up to 10 seconds.",
                JSONArray().put(number("start", "Start (seconds)", 0))
                    .put(number("duration", "Duration (seconds)", 3, 1, 10))
                    .put(number("fps", "Frames per second", 8, 1, 12))
                    .put(number("size", "Longest side (pixels)", 480, 160, 640))))
            .put(tool("aud_convert", "AUD", "Convert to M4A", "Encode audio as AAC in M4A."))
            .put(tool("aud_trim", "AUD", "Trim Audio", "Export a time range to M4A.", timing))
            .toString()
    }

    private fun number(name: String, label: String, default: Int, min: Int = 0, max: Int = 86400) =
        JSONObject().put("name", name).put("label", label).put("kind", "int")
            .put("default", default).put("min_val", min).put("max_val", max)

    private fun tool(id: String, category: String, name: String, description: String,
                     params: JSONArray = JSONArray()): JSONObject {
        val extensions = if (category == "AUD") audio else video
        return JSONObject().put("id", id).put("category", category).put("name", name)
            .put("accepts", JSONArray(extensions.map { ".$it" })).put("description", description)
            .put("engine", "Media3 Transformer").put("multi_input", false).put("params", params)
    }

    fun run(toolId: String, dataUrl: String, name: String, paramsJson: String,
            encodeGif: (File, Int) -> Unit): String {
        val gif = toolId == "vid_to_gif"
        val audioOnly = when (toolId) {
            "aud_trim", "aud_convert", "vid_extract_audio" -> true
            "vid_convert", "vid_compress", "vid_trim", "vid_mute", "vid_to_gif" -> false
            else -> throw IllegalArgumentException("Unknown media tool.")
        }
        val extension = if (gif) "gif" else if (audioOnly) "m4a" else "mp4"
        val mime = if (gif) "image/gif" else if (audioOnly) "audio/mp4" else "video/mp4"
        val suffix = name.substringAfterLast('.', "").lowercase()
        val accepted = if (toolId.startsWith("aud_")) audio else video
        require(suffix in accepted) { "Unsupported input format." }
        val encoded = dataUrl.substringAfter("base64,", "")
        require(encoded.isNotEmpty() && encoded.length <= (limit / 3 + 1) * 4) { "Select a file up to 24 MB." }
        val params = JSONObject(paramsJson)
        val start = params.optLong("start", 0)
        val end = params.optLong("end", 0)
        require(start in 0L..86400L && end in 0L..86400L && (end == 0L || end > start)) {
            "End time must be later than start time."
        }
        val bitrate = if (toolId == "vid_compress") params.optInt("bitrate", 1200) else 0
        if (toolId == "vid_compress") require(bitrate in 100..20000) { "Video bitrate must be 100–20000 kbps." }

        val job = File(context.cacheDir, "media-" + UUID.randomUUID())
        check(job.mkdir()) { "Could not create temporary storage." }
        try {
            val bytes = Base64.decode(encoded, Base64.DEFAULT)
            require(bytes.size in 1..limit) { "Select a file up to 24 MB." }
            val source = File(job, "input.$suffix").apply { writeBytes(bytes) }
            val output = File(job, "output.$extension")
            if (gif) {
                val fps = params.optInt("fps", 8)
                val duration = params.optInt("duration", 3)
                val size = params.optInt("size", 480)
                require(fps in 1..12 && duration in 1..10 && size in 160..640) { "Invalid GIF frame settings." }
                writeGifFrames(source, job, start * 1000, duration * 1000L, fps, size)
                encodeGif(job, fps)
            } else {
                val item = MediaItem.Builder().setUri(Uri.fromFile(source))
                if (toolId == "vid_trim" || toolId == "aud_trim") {
                    val clip = MediaItem.ClippingConfiguration.Builder().setStartPositionMs(start * 1000)
                    if (end > 0) clip.setEndPositionMs(end * 1000)
                    item.setClippingConfiguration(clip.build())
                }
                val edited = EditedMediaItem.Builder(item.build())
                    .setRemoveAudio(toolId == "vid_mute").setRemoveVideo(audioOnly).build()
                export(edited, output, audioOnly, bitrate)
            }
            require(output.length() in 1L..limit.toLong()) {
                "Output is empty or exceeds 24 MB. Try a lower bitrate or a shorter clip."
            }
            val convertedName = name.substringBeforeLast('.') + "_converted.$extension"
            val data = Base64.encodeToString(output.readBytes(), Base64.NO_WRAP)
            return JSONObject().put("ok", true).put("outputs", JSONArray().put(
                JSONObject().put("name", convertedName).put("data_url", "data:$mime;base64,$data")
            )).toString()
        } finally {
            job.deleteRecursively()
        }
    }

    private fun writeGifFrames(source: File, folder: File, startMs: Long, durationMs: Long, fps: Int, size: Int) {
        val retriever = MediaMetadataRetriever()
        try {
            retriever.setDataSource(source.absolutePath)
            fun metadata(key: Int) = retriever.extractMetadata(key)?.toLongOrNull() ?: 0
            val endMs = minOf(startMs + durationMs, metadata(MediaMetadataRetriever.METADATA_KEY_DURATION))
            val width = metadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH)
            val height = metadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)
            require(endMs > startMs && width in 1..8192 && height in 1..8192) { "Invalid video size or GIF start time." }
            val rotated = metadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION) in listOf(90L, 270L)
            val longest = maxOf(width, height)
            val outWidth = ((if (rotated) height else width) * minOf(size.toLong(), longest) / longest).toInt().coerceAtLeast(1)
            val outHeight = ((if (rotated) width else height) * minOf(size.toLong(), longest) / longest).toInt().coerceAtLeast(1)
            val count = (((endMs - startMs) * fps + 999) / 1000).toInt()
            for (index in 0 until count) {
                val timeUs = startMs * 1000 + index * 1_000_000L / fps
                val bitmap = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
                    retriever.getScaledFrameAtTime(timeUs, MediaMetadataRetriever.OPTION_CLOSEST, outWidth, outHeight)
                } else {
                    retriever.getFrameAtTime(timeUs, MediaMetadataRetriever.OPTION_CLOSEST)
                } ?: throw IllegalArgumentException("Could not decode a frame for the GIF.")
                val frame = Bitmap.createScaledBitmap(bitmap, outWidth, outHeight, true)
                try {
                    File(folder, "frame-" + index.toString().padStart(3, '0') + ".jpg").outputStream().use {
                        check(frame.compress(Bitmap.CompressFormat.JPEG, 90, it)) { "Could not save a GIF frame." }
                    }
                } finally {
                    if (frame !== bitmap) frame.recycle()
                    bitmap.recycle()
                }
            }
        } finally {
            retriever.release()
        }
    }

    private fun export(item: EditedMediaItem, output: File, audioOnly: Boolean, bitrate: Int) {
        val finished = CompletableFuture<Unit>()
        check(handler.post {
            var active: Transformer? = null
            val timeout = Runnable {
                try {
                    active?.cancel()
                } finally {
                    finished.completeExceptionally(IllegalStateException("Media conversion timed out."))
                }
            }
            val listener = object : Transformer.Listener {
                override fun onCompleted(composition: Composition, exportResult: ExportResult) {
                    handler.removeCallbacks(timeout)
                    finished.complete(Unit)
                }

                override fun onError(composition: Composition, exportResult: ExportResult, exportException: ExportException) {
                    handler.removeCallbacks(timeout)
                    finished.completeExceptionally(exportException)
                }
            }
            try {
                val builder = Transformer.Builder(context).setAudioMimeType(MimeTypes.AUDIO_AAC).addListener(listener)
                if (!audioOnly) builder.setVideoMimeType(MimeTypes.VIDEO_H264)
                if (bitrate > 0) {
                    val settings = VideoEncoderSettings.Builder().setBitrate(bitrate * 1000).build()
                    builder.setEncoderFactory(DefaultEncoderFactory.Builder(context)
                        .setRequestedVideoEncoderSettings(settings).build())
                }
                val transformer = builder.build()
                active = transformer
                handler.postDelayed(timeout, 180000)
                transformer.start(item, output.absolutePath)
            } catch (error: Exception) {
                handler.removeCallbacks(timeout)
                finished.completeExceptionally(error)
            }
        }) { "Could not start media conversion." }
        finished.join()
    }
}

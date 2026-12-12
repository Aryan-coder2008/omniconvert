package dev.omniconvert.app

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.Matrix
import android.graphics.pdf.PdfRenderer
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.util.Base64
import com.google.android.gms.tasks.Tasks
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.latin.TextRecognizerOptions
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.concurrent.TimeUnit
import kotlin.math.max
import kotlin.math.roundToInt

internal class AndroidDocuments(private val context: Context) {
    private val limit = 24 * 1024 * 1024

    fun catalog(): String = """
        [
          {"id":"android_ocr","category":"PDF","name":"Image or PDF to Text (OCR)",
           "description":"Recognize Latin-script text on device. Select up to 20 PDF pages per job.",
           "engine":"Android PDF / ML Kit","accepts":[".pdf",".jpg",".jpeg",".png",".webp"],"multi_input":false,
           "params":[{"name":"first_page","label":"First PDF page","kind":"int","default":1,"min_val":1},
                     {"name":"last_page","label":"Last PDF page (0 = through end)","kind":"int","default":0,"min_val":0}]},
          {"id":"android_pdf_render","category":"PDF","name":"PDF Pages to PNG",
           "description":"Render selected pages to PNG images. Select up to 20 pages per job.",
           "engine":"Android PDF / ML Kit","accepts":[".pdf"],"multi_input":false,
           "params":[{"name":"first_page","label":"First PDF page","kind":"int","default":1,"min_val":1},
                     {"name":"last_page","label":"Last PDF page (0 = through end)","kind":"int","default":0,"min_val":0}]}
        ]
    """.trimIndent()

    fun run(toolId: String, dataUrl: String, name: String, paramsJson: String): String {
        require(toolId == "android_ocr" || toolId == "android_pdf_render") { "Unknown document tool." }
        val suffix = name.substringAfterLast('.', "").lowercase()
        val isPdf = suffix == "pdf"
        require(isPdf || (toolId == "android_ocr" && suffix in listOf("jpg", "jpeg", "png", "webp"))) {
            "Unsupported input format."
        }
        val data = dataUrl.substringAfter("base64,", "")
        require(data.isNotEmpty() && data.length <= (limit / 3 + 1) * 4) { "Select a file up to 24 MB." }
        val bytes = Base64.decode(data, Base64.DEFAULT)
        require(bytes.size in 1..limit) { "Select a file up to 24 MB." }
        val source = File.createTempFile("document-", ".$suffix", context.cacheDir)
        try {
            source.writeBytes(bytes)
            val stem = name.substringBeforeLast('.')
            val params = JSONObject(paramsJson)
            val outputs = if (toolId == "android_ocr") recognize(source, stem, isPdf, params)
                else renderPdf(source, stem, params)
            return JSONObject().put("ok", true).put("outputs", outputs).toString()
        } finally {
            source.delete()
        }
    }

    private fun recognize(source: File, stem: String, isPdf: Boolean, params: JSONObject): JSONArray {
        TextRecognition.getClient(TextRecognizerOptions.DEFAULT_OPTIONS).use { recognizer ->
            fun read(image: InputImage): String =
                Tasks.await(recognizer.process(image), 30, TimeUnit.SECONDS).text

            val text = if (isPdf) {
                val pages = mutableListOf<Pair<Int, String>>()
                forEachPage(source, params) { index, bitmap ->
                    pages.add(index to read(InputImage.fromBitmap(bitmap, 0)))
                }
                require(pages.any { it.second.isNotBlank() }) { "No readable text found." }
                pages.joinToString("\n\n") { (index, content) -> "Page $index\n$content" }
            } else {
                val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeFile(source.absolutePath, bounds)
                require(bounds.outWidth > 0 && bounds.outHeight > 0 &&
                    bounds.outWidth.toLong() * bounds.outHeight <= 24_000_000L) {
                    "Select a supported image under 24 megapixels."
                }
                read(InputImage.fromFilePath(context, Uri.fromFile(source)))
            }
            require(text.isNotBlank()) { "No readable text found." }
            return JSONArray().put(output(stem + "_ocr.txt", "text/plain", text.toByteArray(Charsets.UTF_8)))
        }
    }

    private fun renderPdf(source: File, stem: String, params: JSONObject): JSONArray {
        val outputs = JSONArray()
        var total = 0L
        forEachPage(source, params) { index, bitmap ->
            val buffer = ByteArrayOutputStream()
            check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, buffer)) { "Could not encode PNG." }
            total += buffer.size()
            require(total <= limit) { "The output exceeds 24 MB. Select fewer pages." }
            outputs.put(output(stem + "_page_" + index + ".png", "image/png", buffer.toByteArray()))
        }
        return outputs
    }

    private fun forEachPage(source: File, params: JSONObject, handle: (Int, Bitmap) -> Unit) {
        val descriptor = ParcelFileDescriptor.open(source, ParcelFileDescriptor.MODE_READ_ONLY)
        val renderer = try {
            PdfRenderer(descriptor)
        } catch (error: Exception) {
            descriptor.close()
            throw error
        }
        renderer.use {
            val first = params.optInt("first_page", 1)
            val last = params.optInt("last_page", 0).let { if (it == 0) renderer.pageCount else it }
            require(first in 1..last && last <= renderer.pageCount && last - first < 20) {
                "Select a valid range of up to 20 PDF pages."
            }
            for (index in first..last) renderer.openPage(index - 1).use { page ->
                val scale = minOf(2.5f, 2200f / max(page.width, page.height))
                val bitmap = Bitmap.createBitmap(
                    (page.width * scale).roundToInt().coerceAtLeast(1),
                    (page.height * scale).roundToInt().coerceAtLeast(1), Bitmap.Config.ARGB_8888
                )
                try {
                    bitmap.eraseColor(Color.WHITE)
                    val matrix = Matrix().apply { setScale(scale, scale) }
                    page.render(bitmap, null, matrix, PdfRenderer.Page.RENDER_MODE_FOR_PRINT)
                    handle(index, bitmap)
                } finally {
                    bitmap.recycle()
                }
            }
        }
    }

    private fun output(name: String, mime: String, bytes: ByteArray): JSONObject {
        val data = Base64.encodeToString(bytes, Base64.NO_WRAP)
        return JSONObject().put("name", name).put("data_url", "data:$mime;base64,$data")
    }
}

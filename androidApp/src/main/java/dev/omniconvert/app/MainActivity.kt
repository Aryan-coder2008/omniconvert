package dev.omniconvert.app

import android.annotation.SuppressLint
import android.app.DownloadManager
import android.content.ContentValues
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.ImageDecoder
import android.graphics.Matrix
import android.media.ExifInterface
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.OpenableColumns
import android.provider.MediaStore
import android.util.Base64
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.IntentCompat
import androidx.webkit.WebViewAssetLoader
import androidx.webkit.WebViewClientCompat
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.ByteBuffer
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.Executors
import org.json.JSONObject

class MainActivity : ComponentActivity() {
    private val mainHandler = Handler(Looper.getMainLooper())
    private var fileSelection: ValueCallback<Array<Uri>>? = null
    private val sharedInputs = ConcurrentLinkedQueue<Uri>()
    private val conversionJobs = ConcurrentHashMap<String, ConversionJob>()
    private val conversionExecutor = Executors.newSingleThreadExecutor()
    private lateinit var webView: WebView

    private class ConversionJob(val startedAt: Long = System.currentTimeMillis()) {
        @Volatile var status: String = "running"
        @Volatile var result: String? = null
        fun elapsedMs(): Long = (System.currentTimeMillis() - startedAt).coerceAtLeast(0)
    }
    private val openFiles = registerForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        fileSelection?.onReceiveValue(uris?.toTypedArray())
        fileSelection = null
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val assetLoader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()
        webView = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.allowFileAccess = false
            settings.allowContentAccess = true
            webViewClient = object : WebViewClientCompat() {
                override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest) = assetLoader.shouldInterceptRequest(request.url)
                override fun shouldInterceptRequest(view: WebView, url: String) = assetLoader.shouldInterceptRequest(Uri.parse(url))
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
                    request.url.scheme != "https" || request.url.host != "appassets.androidplatform.net"

                override fun onPageFinished(view: WebView, url: String) {
                    if (url == "https://appassets.androidplatform.net/assets/index.html") notifySharedInputs()
                }
            }
            webChromeClient = object : WebChromeClient() {
                override fun onShowFileChooser(view: WebView, callback: ValueCallback<Array<Uri>>, params: FileChooserParams): Boolean {
                    fileSelection?.onReceiveValue(null)
                    fileSelection = callback
                    openFiles.launch(arrayOf("*/*"))
                    return true
                }

                override fun onConsoleMessage(consoleMessage: android.webkit.ConsoleMessage): Boolean {
                    android.util.Log.d("OmniConvertWeb", consoleMessage.message())
                    return true
                }
            }
            addJavascriptInterface(AndroidBridge(), "OmniConvertAndroid")
        }
        setContentView(webView)
        collectSharedInputs(intent)
        webView.loadUrl("https://appassets.androidplatform.net/assets/index.html")
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() { if (webView.canGoBack()) webView.goBack() else finish() }
        })
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        collectSharedInputs(intent)
        notifySharedInputs()
    }

    private fun collectSharedInputs(intent: Intent) {
        if (intent.action != Intent.ACTION_SEND && intent.action != Intent.ACTION_SEND_MULTIPLE) return
        val uris = when (intent.action) {
            Intent.ACTION_SEND -> listOfNotNull(IntentCompat.getParcelableExtra(intent, Intent.EXTRA_STREAM, Uri::class.java))
            Intent.ACTION_SEND_MULTIPLE ->
                IntentCompat.getParcelableArrayListExtra(intent, Intent.EXTRA_STREAM, Uri::class.java).orEmpty()
            else -> emptyList()
        }
        val items = if (uris.isEmpty()) intent.clipData?.let { clip ->
            (0 until clip.itemCount).mapNotNull { clip.getItemAt(it).uri }
        }.orEmpty() else uris
        val remaining = (20 - sharedInputs.size).coerceAtLeast(0)
        sharedInputs.addAll(items.filter { it.scheme == "content" }.take(remaining))
    }

    private fun notifySharedInputs() {
        if (sharedInputs.isNotEmpty()) webView.evaluateJavascript("window.omniImportSharedFiles?.()", null)
    }

    inner class AndroidBridge {
        private val engine by lazy {
            synchronized(com.chaquo.python.Python::class.java) {
                if (!com.chaquo.python.Python.isStarted()) {
                    com.chaquo.python.Python.start(com.chaquo.python.android.AndroidPlatform(this@MainActivity))
                }
            }
            com.chaquo.python.Python.getInstance().getModule("android_engine")
        }

        @JavascriptInterface fun extraTools(): String = engine.callAttr("catalog").toString()

        @JavascriptInterface fun readSharedInput(maxBytes: Int): String {
            val uri = sharedInputs.poll() ?: return "null"
            return try {
                val limit = maxBytes.coerceIn(0, 24 * 1024 * 1024)
                require(limit > 0) { "Shared files are limited to 24 MB in total." }
                val name = contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
                    ?.use { if (it.moveToFirst()) it.getString(0) else null } ?: "shared-file"
                val mime = contentResolver.getType(uri) ?: "application/octet-stream"
                val bytes = requireNotNull(contentResolver.openInputStream(uri)) { "Could not open the shared file." }
                    .use { source ->
                        val output = ByteArrayOutputStream()
                        val buffer = ByteArray(8192)
                        while (true) {
                            val count = source.read(buffer)
                            if (count < 0) break
                            require(output.size() + count <= limit) { "Shared files are limited to 24 MB in total." }
                            output.write(buffer, 0, count)
                        }
                        output.toByteArray()
                    }
                val data = Base64.encodeToString(bytes, Base64.NO_WRAP)
                JSONObject().put("name", name).put("mime", mime).put("base64", data).toString()
            } catch (error: Exception) {
                JSONObject().put("error", error.message ?: "Could not import a shared file.").toString()
            }
        }

        @androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
        @JavascriptInterface fun mediaTools(): String = AndroidMedia(applicationContext).catalog()

        @androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
        @JavascriptInterface fun runMedia(toolId: String, dataUrl: String, name: String, params: String): String = try {
            AndroidMedia(applicationContext).run(toolId, dataUrl, name, params) { folder, fps ->
                engine.callAttr("encode_gif", folder.absolutePath, fps)
            }
        } catch (error: Exception) {
            failure(error.cause as? Exception ?: error)
        }

        @JavascriptInterface fun documentTools(): String = AndroidDocuments(applicationContext).catalog()

        @JavascriptInterface fun runDocument(toolId: String, dataUrl: String, name: String, params: String): String = try {
            AndroidDocuments(applicationContext).run(toolId, dataUrl, name, params)
        } catch (error: Exception) {
            failure(error.cause as? Exception ?: error)
        }

        @JavascriptInterface fun runExtra(toolId: String, inputs: String, params: String): String =
            engine.callAttr("run", toolId, inputs, params, cacheDir.absolutePath).toString()

        @JavascriptInterface fun startRun(toolId: String, dataUrl: String, name: String, params: String): String =
            startConversionJob { run(toolId, dataUrl, name, params) }

        @JavascriptInterface fun startRunExtra(toolId: String, inputs: String, params: String): String =
            startConversionJob { runExtra(toolId, inputs, params) }

        @androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
        @JavascriptInterface fun startRunMedia(toolId: String, dataUrl: String, name: String, params: String): String =
            startConversionJob { runMedia(toolId, dataUrl, name, params) }

        @JavascriptInterface fun startRunDocument(toolId: String, dataUrl: String, name: String, params: String): String =
            startConversionJob { runDocument(toolId, dataUrl, name, params) }

        @JavascriptInterface fun conversionStatus(jobId: String): String {
            val job = conversionJobs[jobId]
                ?: return JSONObject().put("ok", false).put("error", JSONObject().put("message", "This conversion job is no longer available.")).toString()
            val payload = JSONObject()
                .put("ok", true)
                .put("job_id", jobId)
                .put("status", job.status)
                .put("elapsed_ms", job.elapsedMs())
            val result = job.result
            if (job.status != "running" && result != null) {
                val parsed = try {
                    JSONObject(result)
                } catch (_: Exception) {
                    JSONObject().put("ok", false).put("error", JSONObject().put("message", "Conversion failed."))
                }
                if (!parsed.has("duration_ms") || parsed.optLong("duration_ms") <= 0L) {
                    parsed.put("duration_ms", job.elapsedMs())
                }
                payload.put("result", parsed)
                if (!parsed.optBoolean("ok", false)) {
                    payload.put("ok", false)
                    payload.put("error", parsed.optJSONObject("error") ?: JSONObject().put("message", "Conversion failed."))
                }
            }
            return payload.toString()
        }

        @JavascriptInterface fun isAndroid(): Boolean = true

        @JavascriptInterface fun save(dataUrl: String, name: String, mime: String): Boolean = try {
            val bytes = Base64.decode(dataUrl.substringAfter("base64,"), Base64.DEFAULT)
            val uri = writeOutput(bytes, mime, safeFileName(name))
            mainHandler.post {
                val intent = android.content.Intent(android.content.Intent.ACTION_SEND).apply {
                    type = mime
                    putExtra(android.content.Intent.EXTRA_STREAM, uri)
                    putExtra(android.content.Intent.EXTRA_SUBJECT, name)
                    addFlags(android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                startActivity(android.content.Intent.createChooser(intent, "Save or share converted file"))
            }
            true
        } catch (_: Exception) { false }

        @JavascriptInterface fun canSaveToDownloads(): Boolean = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q

        @JavascriptInterface fun saveToDownloads(dataUrl: String, name: String, mime: String): String = try {
            check(Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) { "Saving directly to Downloads requires Android 10 or later." }
            val encoded = dataUrl.substringAfter("base64,", "")
            require(encoded.isNotEmpty() && encoded.length <= 34 * 1024 * 1024) { "The output exceeds 24 MB or is empty." }
            val bytes = Base64.decode(encoded, Base64.DEFAULT)
            require(bytes.size in 1..(24 * 1024 * 1024)) { "The output exceeds 24 MB or is empty." }
            val filename = safeFileName(name)
            val values = ContentValues().apply {
                put(MediaStore.MediaColumns.DISPLAY_NAME, filename)
                put(MediaStore.MediaColumns.MIME_TYPE, mime)
                put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
                put(MediaStore.MediaColumns.IS_PENDING, 1)
            }
            val uri = checkNotNull(contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)) {
                "Could not create a file in Downloads."
            }
            try {
                checkNotNull(contentResolver.openOutputStream(uri)) { "Could not open the output file." }
                    .use { it.write(bytes) }
                values.clear()
                values.put(MediaStore.MediaColumns.IS_PENDING, 0)
                check(contentResolver.update(uri, values, null, null) == 1) { "Could not finish saving the file." }
            } catch (error: Exception) {
                contentResolver.delete(uri, null, null)
                throw error
            }
            val savedName = contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
                ?.use { if (it.moveToFirst()) it.getString(0) else null } ?: filename
            JSONObject().put("ok", true).put("name", savedName).toString()
        } catch (error: Exception) {
            failure(error)
        }

        @JavascriptInterface fun showDownloads() {
            mainHandler.post {
                try {
                    startActivity(Intent(DownloadManager.ACTION_VIEW_DOWNLOADS))
                } catch (_: android.content.ActivityNotFoundException) {
                    try {
                        startActivity(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                            addCategory(Intent.CATEGORY_OPENABLE)
                            type = "*/*"
                            putExtra(android.provider.DocumentsContract.EXTRA_INITIAL_URI,
                                Uri.parse("content://com.android.externalstorage.documents/document/primary%3ADownload"))
                        })
                    } catch (_: android.content.ActivityNotFoundException) {
                        android.widget.Toast.makeText(this@MainActivity, "Open Downloads in your file manager.",
                            android.widget.Toast.LENGTH_LONG).show()
                    }
                }
            }
        }

        @JavascriptInterface fun listTools(): String = """{"ok":true,"count":3,"tools":[{"id":"img_convert","name":"Image Format Convert","category":"IMG","description":"Convert common raster image formats","accepts":[".png",".jpg",".jpeg",".webp",".bmp",".gif"],"multi_input":false,"params":[{"name":"format","kind":"choice","default":"WEBP","choices":["PNG","JPG","WEBP"]},{"name":"quality","kind":"int","default":90,"min":1,"max":100}]},{"id":"img_resize","name":"Image Resize","category":"IMG","description":"Resize images by width and height","accepts":[".png",".jpg",".jpeg",".webp",".bmp",".gif"],"multi_input":false,"params":[{"name":"width","kind":"int","default":512,"min":1,"max":12000},{"name":"height","kind":"int","default":512,"min":1,"max":12000}]},{"id":"img_inspect","name":"Image Inspect","category":"IMG","description":"Inspect image dimensions and format","accepts":[".png",".jpg",".jpeg",".webp",".bmp",".gif"],"multi_input":false,"params":[]}]}"""

        @JavascriptInterface fun health(): String = """{"ok":true,"engines":{"python":true,"ffmpeg":false,"7z":false},"capabilities":{"android_images":true},"android":true}"""

        @JavascriptInterface fun additionalImageExtensions(): String {
            val formats = org.json.JSONArray()
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && ImageDecoder.isMimeTypeSupported("image/heif")) {
                formats.put(".heic").put(".heif")
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) formats.put(".avif")
            return formats.toString()
        }

        @JavascriptInterface fun inspect(dataUrl: String, name: String): String = try {
            val bitmap = decode(dataUrl, name)
            inspectBitmap(bitmap, name)
        } catch (e: Exception) { failure(e) }

        private fun inspectBitmap(bitmap: android.graphics.Bitmap, name: String): String =
            """{"ok":true,"count":1,"files":[{"name":${quote(name)},"width":${bitmap.width},"height":${bitmap.height},"format":"image"}]}"""

        @JavascriptInterface fun run(toolId: String, dataUrl: String, name: String, paramsJson: String): String {
            return try {
            val params = org.json.JSONObject(paramsJson)
            val source = decode(dataUrl, name)
            val bitmap = when (toolId) {
                "img_resize" -> {
                    val width = params.optInt("width", 512).coerceIn(1, 12000)
                    val height = params.optInt("height", 512).coerceIn(1, 12000)
                    android.graphics.Bitmap.createScaledBitmap(source, width, height, true)
                }
                "img_convert" -> source
                "img_inspect" -> source
                else -> throw IllegalArgumentException("This tool is not available in the Android edition yet")
            }
            if (toolId == "img_inspect") return inspectBitmap(source, name)
            val format = params.optString("format", "WEBP").uppercase()
            val mime = when (format) { "JPG", "JPEG" -> "image/jpeg"; "PNG" -> "image/png"; "BMP" -> "image/bmp"; "GIF" -> "image/gif"; "TIFF" -> "image/tiff"; else -> "image/webp" }
            val compressFormat = when (format) {
                "JPG", "JPEG" -> android.graphics.Bitmap.CompressFormat.JPEG
                "PNG" -> android.graphics.Bitmap.CompressFormat.PNG
                "WEBP" -> if (android.os.Build.VERSION.SDK_INT >= 30) android.graphics.Bitmap.CompressFormat.WEBP_LOSSY else android.graphics.Bitmap.CompressFormat.WEBP
                else -> throw IllegalArgumentException("Android currently exports PNG, JPG, and WebP")
            }
            val bytes = ByteArrayOutputStream().use { out -> bitmap.compress(compressFormat, params.optInt("quality", 90), out); out.toByteArray() }
            val base = name.substringBeforeLast('.', name)
            val ext = when (format) { "JPG", "JPEG" -> "jpg"; "PNG" -> "png"; else -> "webp" }
            val encoded = Base64.encodeToString(bytes, Base64.NO_WRAP)
            """{"ok":true,"tool_id":${quote(toolId)},"outputs":[{"name":${quote("$base.$ext")},"data_url":${quote("data:$mime;base64,$encoded")}}],"duration_ms":0}"""
            } catch (e: Exception) { failure(e) }
        }

        private fun decode(dataUrl: String, name: String): android.graphics.Bitmap {
            val encoded = dataUrl.substringAfter("base64,", "")
            require(encoded.isNotEmpty()) { "The selected file is empty or could not be read" }
            val bytes = Base64.decode(encoded, Base64.DEFAULT)
            require(bytes.size <= 24 * 1024 * 1024) { "Android image tools currently support inputs up to 24 MB" }
            val format = name.substringAfterLast('.', "").lowercase()
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P && format in listOf("heic", "heif", "avif")) {
                val source = ImageDecoder.createSource(ByteBuffer.wrap(bytes))
                return ImageDecoder.decodeBitmap(source) { decoder, info, _ ->
                    require(info.size.width.toLong() * info.size.height <= 24_000_000L) {
                        "Select an image under 24 megapixels."
                    }
                    decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
                }
            }
            val bitmap = android.graphics.BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
                ?: throw IllegalArgumentException("Unsupported or corrupt image")
            return applyExifOrientation(bytes, bitmap)
        }

        private fun applyExifOrientation(bytes: ByteArray, bitmap: Bitmap): Bitmap {
            val orientation = try {
                ExifInterface(bytes.inputStream()).getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL)
            } catch (_: Exception) {
                ExifInterface.ORIENTATION_NORMAL
            }
            val degrees = when (orientation) {
                ExifInterface.ORIENTATION_ROTATE_90 -> 90f
                ExifInterface.ORIENTATION_ROTATE_180 -> 180f
                ExifInterface.ORIENTATION_ROTATE_270 -> 270f
                else -> return bitmap
            }
            val matrix = Matrix().apply { postRotate(degrees) }
            return Bitmap.createBitmap(bitmap, 0, 0, bitmap.width, bitmap.height, matrix, true)
        }

        private fun startConversionJob(work: () -> String): String {
            if (conversionJobs.values.any { it.status == "running" }) {
                return JSONObject().put("ok", false).put("error", JSONObject().put("message", "A conversion is already running.")).toString()
            }
            val jobId = UUID.randomUUID().toString()
            val job = ConversionJob()
            conversionJobs[jobId] = job
            conversionExecutor.execute {
                val started = System.currentTimeMillis()
                val raw = try {
                    work()
                } catch (error: Exception) {
                    failure(error.cause as? Exception ?: error)
                }
                val parsed = try {
                    JSONObject(raw)
                } catch (_: Exception) {
                    JSONObject().put("ok", false).put("error", JSONObject().put("message", "Conversion failed."))
                }
                if (!parsed.has("duration_ms") || parsed.optLong("duration_ms") <= 0L) {
                    parsed.put("duration_ms", (System.currentTimeMillis() - started).coerceAtLeast(0))
                }
                job.result = parsed.toString()
                job.status = if (parsed.optBoolean("ok", false)) "done" else "error"
            }
            return JSONObject().put("ok", true).put("job_id", jobId).put("status", "running").put("elapsed_ms", 0).toString()
        }

        private fun failure(error: Exception): String = """{"ok":false,"error":{"code":"INVALID_INPUT","message":${quote(error.message ?: "Conversion failed")}}}"""
        private fun quote(text: String): String = org.json.JSONObject.quote(text)
    }

    private fun writeOutput(bytes: ByteArray, mime: String, name: String): Uri {
        val dir = java.io.File(cacheDir, "converted/" + UUID.randomUUID()).apply { mkdirs() }
        val target = java.io.File(dir, name)
        target.writeBytes(bytes)
        val authority = "$packageName.files"
        return androidx.core.content.FileProvider.getUriForFile(this, authority, target)
    }

    private fun safeFileName(name: String): String {
        val sanitized = name.replace(Regex("[^A-Za-z0-9._-]"), "_").take(120)
        return sanitized.takeIf { it.isNotBlank() && it != "." && it != ".." } ?: "converted-image"
    }

    override fun onDestroy() {
        fileSelection?.onReceiveValue(null)
        fileSelection = null
        webView.destroy()
        conversionExecutor.shutdownNow()
        super.onDestroy()
    }
}

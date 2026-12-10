package dev.omniconvert.app

import android.annotation.SuppressLint
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.webkit.WebViewAssetLoader
import androidx.webkit.WebViewClientCompat
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.Base64

class MainActivity : ComponentActivity() {
    private val mainHandler = Handler(Looper.getMainLooper())
    private var fileSelection: ValueCallback<Array<Uri>>? = null
    private lateinit var webView: WebView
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
        webView.loadUrl("https://appassets.androidplatform.net/assets/index.html")
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() { if (webView.canGoBack()) webView.goBack() else finish() }
        })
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

        @JavascriptInterface fun runExtra(toolId: String, inputs: String, params: String): String =
            engine.callAttr("run", toolId, inputs, params, cacheDir.absolutePath).toString()
        @JavascriptInterface fun isAndroid(): Boolean = true

        @JavascriptInterface fun save(dataUrl: String, name: String, mime: String): Boolean = try {
            val bytes = Base64.getDecoder().decode(dataUrl.substringAfter("base64,"))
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

        @JavascriptInterface fun listTools(): String = """{"ok":true,"count":3,"tools":[{"id":"img_convert","name":"Image Format Convert","category":"IMG","description":"Convert common raster image formats","accepts":[".png",".jpg",".jpeg",".webp",".bmp",".gif"],"multi_input":false,"params":[{"name":"format","kind":"choice","default":"WEBP","choices":["PNG","JPG","WEBP"]},{"name":"quality","kind":"int","default":90,"min":1,"max":100}]},{"id":"img_resize","name":"Image Resize","category":"IMG","description":"Resize images by width and height","accepts":[".png",".jpg",".jpeg",".webp",".bmp",".gif"],"multi_input":false,"params":[{"name":"width","kind":"int","default":512,"min":1,"max":12000},{"name":"height","kind":"int","default":512,"min":1,"max":12000}]},{"id":"img_inspect","name":"Image Inspect","category":"IMG","description":"Inspect image dimensions and format","accepts":[".png",".jpg",".jpeg",".webp",".bmp",".gif"],"multi_input":false,"params":[]}]}"""

        @JavascriptInterface fun health(): String = """{"ok":true,"engines":{"python":true,"ffmpeg":false,"7z":false},"capabilities":{"android_images":true},"android":true}"""

        @JavascriptInterface fun inspect(dataUrl: String, name: String): String = try {
            val bitmap = decode(dataUrl)
            inspectBitmap(bitmap, name)
        } catch (e: Exception) { failure(e) }

        private fun inspectBitmap(bitmap: android.graphics.Bitmap, name: String): String =
            """{"ok":true,"count":1,"files":[{"name":${quote(name)},"width":${bitmap.width},"height":${bitmap.height},"format":"image"}]}"""

        @JavascriptInterface fun run(toolId: String, dataUrl: String, name: String, paramsJson: String): String {
            return try {
            val params = org.json.JSONObject(paramsJson)
            val source = decode(dataUrl)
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
            val encoded = Base64.getEncoder().encodeToString(bytes)
            """{"ok":true,"tool_id":${quote(toolId)},"outputs":[{"name":${quote("$base.$ext")},"data_url":${quote("data:$mime;base64,$encoded")}}],"duration_ms":0}"""
            } catch (e: Exception) { failure(e) }
        }

        private fun decode(dataUrl: String): android.graphics.Bitmap {
            val encoded = dataUrl.substringAfter("base64,", "")
            require(encoded.isNotEmpty()) { "The selected file is empty or could not be read" }
            val bytes = Base64.getDecoder().decode(encoded)
            require(bytes.size <= 24 * 1024 * 1024) { "Android image tools currently support inputs up to 24 MB" }
            return android.graphics.BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
                ?: throw IllegalArgumentException("Unsupported or corrupt image")
        }

        private fun failure(error: Exception): String = """{"ok":false,"error":{"code":"INVALID_INPUT","message":${quote(error.message ?: "Conversion failed")}}}"""
        private fun quote(text: String): String = org.json.JSONObject.quote(text)
    }

    private fun writeOutput(bytes: ByteArray, mime: String, name: String): Uri {
        val dir = java.io.File(cacheDir, "converted").apply { mkdirs() }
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
        super.onDestroy()
    }
}

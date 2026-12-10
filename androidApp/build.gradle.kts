plugins {
    id("com.chaquo.python")
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "dev.omniconvert.app"
    compileSdk = 36
    defaultConfig {
        applicationId = "dev.omniconvert.app"
        minSdk = 24
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
        targetSdk = 35
        versionCode = 3
        versionName = "0.1.2"
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    sourceSets["main"].assets.srcDir(layout.buildDirectory.dir("generated/omniconvertAssets/assets"))
}

chaquopy {
    defaultConfig {
        version = "3.12"
        pip {
            install("lxml")
            install("openpyxl")
            install("sqlparse")
            install("tomlkit")
            install("pyyaml")
            install("beautifulsoup4")
            install("fonttools")
            install("python-docx")
            install("docutils")
            install("markdown-it-py")
            install("html2text")
            install("markdownify")
            install("Pillow")
            install("pypdf")
            install("reportlab")
            install("cryptography")
        }
    }
}

dependencies {
    implementation("androidx.activity:activity-ktx:1.12.0")
    implementation("androidx.webkit:webkit:1.15.0")
    implementation("androidx.core:core-ktx:1.17.0")
}

val stageOmniConvertAssets by tasks.registering(Copy::class) {
    from(rootProject.file("frontend"))
    into(layout.buildDirectory.dir("generated/omniconvertAssets/assets"))
}

val stagePython by tasks.registering(Sync::class) {
    from(rootProject.file("omniconvert")) {
        into("omniconvert")
        exclude("**/__pycache__/**")
        exclude("cli.py", "server.py", "__main__.py", "engines/media.py", "engines/images.py")
    }
    into(layout.buildDirectory.dir("stagedPython"))
}
chaquopy.sourceSets.getByName("main").srcDir(layout.buildDirectory.dir("stagedPython"))
tasks.matching { it.name.endsWith("PythonSources") }.configureEach { dependsOn(stagePython) }
tasks.named("preBuild").configure { dependsOn(stageOmniConvertAssets, stagePython) }

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "dev.omniconvert.app"
    compileSdk = 36
    defaultConfig {
        applicationId = "dev.omniconvert.app"
        minSdk = 23
        targetSdk = 35
        versionCode = 2
        versionName = "0.1.1"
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

dependencies {
    implementation("androidx.activity:activity-ktx:1.12.0")
    implementation("androidx.webkit:webkit:1.15.0")
    implementation("androidx.core:core-ktx:1.17.0")
}

val stageOmniConvertAssets by tasks.registering(Copy::class) {
    from(rootProject.file("frontend"))
    into(layout.buildDirectory.dir("generated/omniconvertAssets/assets"))
}

tasks.named("preBuild").configure { dependsOn(stageOmniConvertAssets) }

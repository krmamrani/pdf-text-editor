import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// Upload key: keystore.properties (never committed) names the keystore file and alias.
// Passwords come from the environment (PTE_STORE_PASSWORD, PTE_KEY_PASSWORD), not from files.
val keyProps = Properties().apply {
    val f = rootProject.file("keystore.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}
val hasUploadKey = keyProps.getProperty("storeFile") != null

val sourceUrl = (findProperty("pte.sourceUrl") as String?).orEmpty().trim()
val allowNoSource = (findProperty("pte.allowNoSource") as String?) == "true"

android {
    namespace = "com.pdftexteditor.app"
    compileSdk = 36

    defaultConfig {
        // The applicationId can never change once the app is on Google Play.
        applicationId = "com.pdftexteditor.app"
        minSdk = 24
        targetSdk = 36
        versionCode = 1
        versionName = "1.0.0"
        resValue("string", "source_url", sourceUrl.ifEmpty { "-" })
    }

    signingConfigs {
        if (hasUploadKey) {
            create("upload") {
                storeFile = rootProject.file(keyProps.getProperty("storeFile"))
                keyAlias = keyProps.getProperty("keyAlias")
                storePassword = System.getenv("PTE_STORE_PASSWORD")
                keyPassword = System.getenv("PTE_KEY_PASSWORD") ?: System.getenv("PTE_STORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            if (hasUploadKey) signingConfig = signingConfigs.getByName("upload")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        resValues = true
        buildConfig = true
    }

    packaging {
        jniLibs {
            // Store native code uncompressed and page-aligned (needed for 16 KB page devices).
            useLegacyPackaging = false
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}

tasks.configureEach {
    // Runs before any release output is written, so no AAB/APK without the link can exist.
    if (name == "preReleaseBuild") {
        doFirst {
            if (sourceUrl.isEmpty() && !allowNoSource) {
                throw GradleException(
                    "Set pte.sourceUrl in android/gradle.properties to the public link of this app's " +
                        "source code. MuPDF is AGPL-3.0: users of the app must be able to get the source."
                )
            }
        }
    }
}

dependencies {
    implementation("com.artifex.mupdf:fitz:1.28.5")
    implementation("androidx.core:core-ktx:1.17.0")
    implementation("androidx.appcompat:appcompat:1.7.1")
    implementation("androidx.activity:activity-ktx:1.11.0")
    implementation("androidx.recyclerview:recyclerview:1.4.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.9.4")
    implementation("com.google.android.material:material:1.13.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
}

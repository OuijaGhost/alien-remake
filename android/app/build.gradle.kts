import java.util.Properties

// The release signing key is the owner's and is never in the repository:
// `android/keystore.properties` (git-ignored) names it. Without that file a
// release build is signed with this machine's debug key, which installs for
// testing but is not a release signature.
val keystoreFile = rootProject.file("keystore.properties")
val keystore = Properties().apply {
    if (keystoreFile.exists()) keystoreFile.inputStream().use { load(it) }
}

// One ABI by default (every current phone is arm64): each extra ABI adds its
// own copy of Python and numpy. The emulator needs
// `-Pabis=arm64-v8a,x86_64`.
val abis = ((findProperty("abis") as String?) ?: "arm64-v8a").split(",")

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "com.alienremake.poc"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.alienremake.poc"
        minSdk = 24
        targetSdk = 36
        versionCode = 1
        versionName = "0.1-proof"
        ndk {
            abiFilters += abis
        }
    }
    signingConfigs {
        if (keystoreFile.exists()) {
            create("release") {
                storeFile = rootProject.file(keystore.getProperty("storeFile"))
                storePassword = keystore.getProperty("storePassword")
                keyAlias = keystore.getProperty("keyAlias")
                keyPassword = keystore.getProperty("keyPassword")
            }
        }
    }
    buildTypes {
        debug {
            // Its own package, so a debug build (the read-out, the test
            // hooks) installs beside the signed release and leaves that
            // one's disk, settings and saved game alone.
            applicationIdSuffix = ".debug"
        }
        release {
            // R8 shrinks the Kotlin half; Chaquopy ships its own keep rules.
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
            signingConfig = signingConfigs.findByName("release")
                ?: signingConfigs.getByName("debug")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    jvmToolchain(17)
}

chaquopy {
    defaultConfig {
        version = "3.12"
        pip {
            install("numpy")
        }
    }
    sourceSets {
        getByName("main") {
            // The bridge, plus the project's own packages, unchanged.
            srcDir("src/main/python")
            srcDir("../../src")
        }
    }
}

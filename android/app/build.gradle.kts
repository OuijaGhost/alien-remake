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
            // The phone (arm64) and the desktop emulator (x86_64).
            abiFilters += listOf("arm64-v8a", "x86_64")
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

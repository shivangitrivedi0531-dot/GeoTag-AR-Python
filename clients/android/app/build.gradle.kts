plugins {
    id("com.android.application")
}

android {
    namespace = "com.geotag.ar"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.geotag.ar"
        minSdk = 24
        targetSdk = 37
        versionCode = 1
        versionName = "0.6.0"

        ndk {
            abiFilters += listOf("arm64-v8a", "armeabi-v7a")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    implementation("com.google.ar:core:1.58.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.activity:activity-ktx:1.10.0")
}

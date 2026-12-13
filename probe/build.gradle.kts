plugins {
    id("com.android.application")
}

android {
    namespace = "dev.ambilight.probe"
    compileSdk = 36

    defaultConfig {
        applicationId = "dev.ambilight.probe"
        minSdk = 29
        targetSdk = 36
        versionCode = 2
        versionName = "0.2.0"
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

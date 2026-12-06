import java.net.URI

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

fun String.asBuildConfigString(): String =
    "\"${replace("\\", "\\\\").replace("\"", "\\\"")}\""

val debugServerBaseUrl = providers.gradleProperty("comicGraderDebugServerBaseUrl")
    .orElse("http://10.0.2.2:5030/")
    .map { rawValue ->
        val uri = URI(rawValue)
        require(uri.scheme == "http" || uri.scheme == "https") {
            "comicGraderDebugServerBaseUrl must use http or https"
        }
        require(!uri.host.isNullOrBlank()) {
            "comicGraderDebugServerBaseUrl must include a host"
        }
        require(rawValue.endsWith('/')) {
            "comicGraderDebugServerBaseUrl must end with /"
        }
        rawValue
    }

val releaseServerBaseUrl = providers.gradleProperty("comicGraderReleaseServerBaseUrl")
    .orElse("https://api.comicgrader.invalid/")
    .map { rawValue ->
        val uri = URI(rawValue)
        require(uri.scheme == "https") {
            "comicGraderReleaseServerBaseUrl must use https"
        }
        require(!uri.host.isNullOrBlank()) {
            "comicGraderReleaseServerBaseUrl must include a host"
        }
        require(rawValue.endsWith('/')) {
            "comicGraderReleaseServerBaseUrl must end with /"
        }
        rawValue
    }

// The web app's address, for what the phones link to (alpha plan decision 10): the audit, model-key set-up and
// problem reports. Debug points at the emulator's view of a local web app; a beta build passes the real host,
// for example -PcomicGraderReleaseWebBaseUrl=https://web.example.invalid/
fun webBaseUrl(property: String, fallback: String, httpsOnly: Boolean) = providers.gradleProperty(property)
    .orElse(fallback)
    .map { rawValue ->
        val uri = URI(rawValue)
        require(uri.scheme == "https" || (!httpsOnly && uri.scheme == "http")) { "$property must use https" }
        require(!uri.host.isNullOrBlank()) { "$property must include a host" }
        require(rawValue.endsWith('/')) { "$property must end with /" }
        rawValue
    }

val debugWebBaseUrl = webBaseUrl("comicGraderDebugWebBaseUrl", "http://10.0.2.2:5173/", httpsOnly = false)
val releaseWebBaseUrl = webBaseUrl("comicGraderReleaseWebBaseUrl", "https://app.comicgrader.invalid/", httpsOnly = true)

val captureUprightGuide = providers.gradleProperty("comicGraderCaptureUprightGuide")
    .orElse("false")
    .map { rawValue ->
        require(rawValue == "true" || rawValue == "false") {
            "comicGraderCaptureUprightGuide must be true or false"
        }
        rawValue.toBoolean()
    }

// The release signing key (alpha plan M4.6). The key file and its passwords never live in this repository:
// they come from the builder's own ~/.gradle/gradle.properties (or -P on the command line). Without them a
// release build is left unsigned, as before, and the beta build keeps the debug key.
val releaseStoreFile = providers.gradleProperty("comicGraderReleaseStoreFile")
val releaseSigningReady = releaseStoreFile.isPresent &&
    providers.gradleProperty("comicGraderReleaseStorePassword").isPresent &&
    providers.gradleProperty("comicGraderReleaseKeyAlias").isPresent &&
    providers.gradleProperty("comicGraderReleaseKeyPassword").isPresent

android {
    namespace = "com.comicgrader.app"
    compileSdk = 35

    signingConfigs {
        if (releaseSigningReady) {
            create("release") {
                storeFile = file(releaseStoreFile.get())
                storePassword = providers.gradleProperty("comicGraderReleaseStorePassword").get()
                keyAlias = providers.gradleProperty("comicGraderReleaseKeyAlias").get()
                keyPassword = providers.gradleProperty("comicGraderReleaseKeyPassword").get()
            }
        }
    }

    defaultConfig {
        applicationId = "com.comicgrader.app"
        minSdk = 29
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        buildConfigField("boolean", "ALLOW_DEV_AUTH", "false")
        // Upright capture guidance; off by default. A build turns it on with
        // -PcomicGraderCaptureUprightGuide=true (the 2026-11-07 beta does).
        buildConfigField("boolean", "CAPTURE_UPRIGHT_GUIDE", captureUprightGuide.get().toString())
        // WO-H P1-7: the base URL is now per build type. The defaultConfig no
        // longer pins an emulator HTTP host into release builds.
    }

    buildTypes {
        debug {
            buildConfigField("boolean", "ALLOW_DEV_AUTH", "true")
            // Emulator loopback to the local backend, plain HTTP. Cleartext to
            // this host is permitted by the debug-only network security config
            // (app/src/debug/res/xml/network_security_config.xml). Physical
            // devices can opt into USB reverse forwarding with:
            // -PcomicGraderDebugServerBaseUrl=http://127.0.0.1:5030/
            buildConfigField(
                "String",
                "SERVER_BASE_URL",
                debugServerBaseUrl.get().asBuildConfigString(),
            )
            buildConfigField("String", "WEB_BASE_URL", debugWebBaseUrl.get().asBuildConfigString())
        }
        release {
            isMinifyEnabled = false
            if (releaseSigningReady) signingConfig = signingConfigs.getByName("release")
            // The default remains deliberately non-resolvable. A beta build
            // must opt into the dedicated HTTPS capture hostname explicitly.
            buildConfigField(
                "String",
                "SERVER_BASE_URL",
                releaseServerBaseUrl.get().asBuildConfigString(),
            )
            buildConfigField("String", "WEB_BASE_URL", releaseWebBaseUrl.get().asBuildConfigString())
        }
        create("beta") {
            initWith(getByName("release"))
            // Install alongside the development app; debugging does not grant
            // development identity. This exercises the release JWT path.
            applicationIdSuffix = ".beta"
            isDebuggable = true
            signingConfig = signingConfigs.getByName("debug")
            matchingFallbacks += "release"
        }
    }
    testBuildType = providers.gradleProperty("comicGraderTestBuildType").orElse("debug").get()
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    testOptions {
        unitTests {
            isIncludeAndroidResources = true
            all { it.jvmArgs("-Xmx2g") }
        }
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.ui)
    implementation(libs.androidx.ui.graphics)
    implementation(libs.androidx.ui.tooling.preview)
    implementation(libs.androidx.material3)
    implementation(libs.kotlinx.serialization.json)
    implementation(libs.kotlinx.coroutines.android)
    implementation(libs.androidx.datastore.preferences)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.androidx.camera.core)
    implementation(libs.androidx.camera.camera2)
    implementation(libs.androidx.camera.lifecycle)
    implementation(libs.androidx.camera.view)
    implementation(libs.retrofit.core)
    implementation(libs.retrofit.kotlinx.serialization)
    implementation(libs.okhttp.core)
    implementation(libs.androidx.work.runtime.ktx)
    // Sign in with Google (Credential Manager) and the Apple hand-off's Custom Tab (M5b).
    implementation(libs.androidx.credentials)
    implementation(libs.androidx.credentials.play.services.auth)
    implementation(libs.googleid)
    implementation(libs.androidx.browser)

    debugImplementation(libs.androidx.ui.tooling)
    debugImplementation(libs.androidx.ui.test.manifest)

    testImplementation(libs.junit)
    testImplementation(libs.robolectric)
    testImplementation(libs.androidx.test.core)
    testImplementation(libs.androidx.test.ext.junit)
    testImplementation(platform(libs.androidx.compose.bom))
    testImplementation(libs.androidx.ui.test.junit4)
    testImplementation(libs.okhttp.mockwebserver)
    testImplementation(libs.kotlin.test.junit)
    testImplementation(libs.kotlinx.coroutines.test)
    testImplementation(libs.androidx.work.testing)

    // WO-H instrumented gate: real emulator WorkManager enqueue proof.
    androidTestImplementation(libs.junit)
    androidTestImplementation(libs.kotlin.test.junit)
    androidTestImplementation(libs.kotlinx.coroutines.test)
    androidTestImplementation(libs.androidx.work.testing)
    androidTestImplementation(libs.androidx.test.core)
    androidTestImplementation(libs.androidx.test.ext.junit)
    androidTestImplementation(libs.androidx.test.runner)
    androidTestImplementation(libs.androidx.test.rules)
    androidTestImplementation(platform(libs.androidx.compose.bom))
    androidTestImplementation(libs.androidx.ui.test.junit4)
    androidTestImplementation(libs.okhttp.mockwebserver)
}

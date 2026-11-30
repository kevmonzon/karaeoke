import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

// ---------------------------------------------------------------------------------------------
// The app ships Ka-Rae-oke itself: every build copies this checkout's tools/*.py (the server) and
// src/ (the web UI) into the APK's assets, and the app runs tools/serve.py unchanged under
// Chaquopy. One commit = one web app + one APK.
//
// The APK says what it was built from: versionName "0.4 (<commit>)", or "0.4 (<commit>-dirty)" when
// tools/, src/ or android/ had uncommitted or untracked changes (`npm run android -- --install`
// refuses those without --allow-dirty). versionCode = versionCodeOffset + commits on HEAD.
// ---------------------------------------------------------------------------------------------
val repoRoot: File = rootProject.projectDir.parentFile // android/ sits at the repo root

fun git(vararg args: String): String =
    providers.exec {
        commandLine("git", "-C", repoRoot.path, *args)
        isIgnoreExitValue = true
    }.standardOutput.asText.get().trim()

val appProps: Properties = Properties().apply { rootProject.file("app.properties").inputStream().use { load(it) } }
val commitFull: String = git("rev-parse", "HEAD").ifEmpty { "unknown" }
val commitShort: String = git("rev-parse", "--short=7", "HEAD").ifEmpty { "unknown" }
val commitCount: Int = git("rev-list", "--count", "HEAD").toIntOrNull() ?: 0
// Untracked files count: a new src/js/x.js is copied into the APK, so it must mark the build dirty.
val isDirty: Boolean = git("status", "--porcelain", "--untracked-files=all", "--", "tools", "src", "android").isNotEmpty()
val buildLabel: String = commitShort + if (isDirty) "-dirty" else ""
val karaeokeAssetsDir: File = layout.buildDirectory.dir("generated/karaeokeAssets").get().asFile

val checkAndroidContract by tasks.registering(Exec::class) {
    description = "Fails the build when tools/ no longer gives the app what it relies on (test/test_android_contract.py)."
    outputs.upToDateWhen { false } // under a second; its input is the working tree itself
    commandLine("python3", "-I", repoRoot.resolve("test/test_android_contract.py").path)
}

val syncKaraeoke by tasks.registering(Sync::class) {
    description = "Puts this checkout's tools/*.py and src/ into the app's assets."
    dependsOn(checkAndroidContract)
    inputs.property("build", "$commitFull $isDirty")
    from(repoRoot.resolve("tools")) { include("*.py"); into("karaeoke/tools") }
    from(repoRoot.resolve("src")) { exclude("**/.DS_Store"); into("karaeoke/src") }
    into(karaeokeAssetsDir)
    val info = "commit=$commitFull\ndirty=$isDirty\nversion=${appProps.getProperty("versionName")} ($buildLabel)\n"
    doLast { karaeokeAssetsDir.resolve("karaeoke/BUILD_INFO.txt").writeText(info) }
}
tasks.named("preBuild") { dependsOn(syncKaraeoke) }

android {
    namespace = "com.rae.karaeoke"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.rae.karaeoke"
        minSdk = 24     // Chaquopy 17 needs 24+
        targetSdk = 34
        versionCode = appProps.getProperty("versionCodeOffset").trim().toInt() + commitCount
        versionName = "${appProps.getProperty("versionName").trim()} ($buildLabel)"
        // Python 3.11 keeps the 32-bit build (armeabi-v7a) available for the TV boxes; 3.12+ is 64-bit only.
        ndk { abiFilters += listOf("arm64-v8a", "armeabi-v7a") }
    }

    sourceSets {
        getByName("main") { assets.srcDir(karaeokeAssetsDir) }
    }

    buildTypes {
        getByName("debug") { isMinifyEnabled = false }
        getByName("release") {
            isMinifyEnabled = false
            // Sideload-only: release is signed with this Mac's debug key (~/.android/debug.keystore),
            // so a newer APK installs over an older one in place. A different key means an uninstall.
            signingConfig = signingConfigs.getByName("debug")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

chaquopy {
    defaultConfig {
        version = "3.11"
        // No build-machine Python 3.11 is needed: our own boot module is compiled on the device.
        pyc { src = false }
    }
}

// Root build file for the Android app. The committed Gradle wrapper (8.14.6) is authoritative.
// Chaquopy 17.2.0 (2026-10-26) supports AGP 7.3 - 9.5 and Python 3.10 - 3.15.
plugins {
    id("com.android.application") version "8.5.2" apply false
    id("org.jetbrains.kotlin.android") version "1.9.24" apply false
    id("com.chaquo.python") version "17.2.0" apply false
}

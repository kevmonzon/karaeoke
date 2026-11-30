pluginManagement {
    repositories {
        google()
        mavenCentral() // Chaquopy's Gradle plugin and its Python runtime live on Maven Central
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositories {
        google()
        mavenCentral()
    }
}
rootProject.name = "karaeoke-app"
include(":app")

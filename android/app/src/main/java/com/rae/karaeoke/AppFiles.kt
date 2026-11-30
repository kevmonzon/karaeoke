package com.rae.karaeoke

import android.content.Context
import android.content.res.AssetManager
import java.io.File
import java.io.FileNotFoundException

/**
 * Extracts the bundled Ka-Rae-oke code (assets/karaeoke: the tools folder's .py files + src/) to real files, because
 * serve.py locates src/ relative to its own path and serves it from the filesystem.
 * Re-extracted only when the app is installed or updated.
 */
object AppFiles {
    private const val ASSET_ROOT = "karaeoke"

    fun prepare(ctx: Context): File {
        val dest = File(ctx.filesDir, "karaeoke-app")
        @Suppress("DEPRECATION")
        val stamp = ctx.packageManager.getPackageInfo(ctx.packageName, 0).lastUpdateTime.toString()
        val stampFile = File(dest, ".stamp")
        if (stampFile.isFile && stampFile.readText() == stamp) return dest
        dest.deleteRecursively()
        copyTree(ctx.assets, ASSET_ROOT, dest)
        stampFile.writeText(stamp)
        return dest
    }

    /** Which repo commit this build carries (written by the build's syncKaraeoke task). */
    fun buildInfo(ctx: Context): String =
        try {
            ctx.assets.open("$ASSET_ROOT/BUILD_INFO.txt").bufferedReader().use { it.readText().trim() }
        } catch (_: Exception) {
            "unknown"
        }

    private fun copyTree(am: AssetManager, path: String, dest: File) {
        val children = am.list(path).orEmpty()
        if (children.isNotEmpty()) {
            dest.mkdirs()
            children.forEach { copyTree(am, "$path/$it", File(dest, it)) }
            return
        }
        try {
            am.open(path).use { input -> dest.outputStream().use { input.copyTo(it) } }
        } catch (_: FileNotFoundException) {
            dest.mkdirs() // an empty folder: list() is empty and open() fails
        }
    }
}

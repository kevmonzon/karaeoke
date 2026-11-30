package com.rae.karaeoke

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.Environment
import android.os.storage.StorageManager
import java.io.File

/**
 * Finds the user's "karaeoke" folder — a copy of Ka-Rae-oke's data/ folder (soundfont.sf2,
 * song-catalog.json, song_packs/, songbooks.json …) — and hands it to serve.py as KARAEOKE_DATA_DIR.
 *
 * Search order: internal shared storage first (/storage/emulated/0, what Android's file manager
 * calls "Internal storage"), then every removable volume (SD cards, USB drives) in the order Android
 * lists them. The name match ignores case, so "Karaeoke" or "KARAEOKE" is found too.
 */
object DataFolder {
    const val NAME = "karaeoke"

    /** Files and folders whose presence marks a folder as a Ka-Rae-oke library. */
    private val MARKERS = listOf("song-catalog.json", "song_packs", "songs", "soundfont.sf2")

    /** The storage roots searched, in order (each may or may not hold a karaeoke folder). */
    fun roots(ctx: Context): List<File> {
        val out = LinkedHashSet<File>()
        @Suppress("DEPRECATION")
        out += Environment.getExternalStorageDirectory()
        if (Build.VERSION.SDK_INT >= 30) {
            val sm = ctx.getSystemService(StorageManager::class.java)
            sm?.storageVolumes?.forEach { v -> v.directory?.let { out += it } }
        } else {
            // Before Android 11 there is no StorageVolume.directory: each volume's app folder is
            // <volume root>/Android/data/<package>/files, so strip that to get the volume root.
            ctx.getExternalFilesDirs(null).filterNotNull().forEach { f ->
                val p = f.absolutePath
                val i = p.indexOf("/Android/data/")
                if (i > 0) out += File(p.substring(0, i))
            }
        }
        return out.toList()
    }

    /** The karaeoke folder inside [root], matched case-insensitively, or null. */
    private fun folderIn(root: File): File? {
        val exact = File(root, NAME)
        if (exact.isDirectory) return exact
        return root.listFiles()?.firstOrNull { it.isDirectory && it.name.equals(NAME, ignoreCase = true) }
    }

    fun looksLikeLibrary(dir: File): Boolean = MARKERS.any { File(dir, it).exists() }

    /** The first karaeoke folder that looks like a library, or null. */
    fun find(ctx: Context): File? =
        roots(ctx).asSequence().mapNotNull { folderIn(it) }.firstOrNull { looksLikeLibrary(it) }

    /** Where we looked, for the "not found" screen. */
    fun searchedPaths(ctx: Context): List<String> = roots(ctx).map { File(it, NAME).path }

    /** Which of the expected parts are missing from [dir] (shown as a hint, never fatal). */
    fun missingParts(dir: File): List<String> = buildList {
        if (!File(dir, "soundfont.sf2").isFile) add("soundfont.sf2 (MIDI songs will be silent)")
        if (!File(dir, "song-catalog.json").isFile) add("song-catalog.json (it will be rebuilt from the packs)")
        if (!File(dir, "song_packs").isDirectory && !File(dir, "songs").isDirectory) add("song_packs/ or songs/")
    }
}

/** Storage access the karaeoke folder needs (read the library, write play counts and the blocklist). */
object Storage {
    fun hasAccess(ctx: Context): Boolean =
        if (Build.VERSION.SDK_INT >= 30) {
            Environment.isExternalStorageManager()
        } else {
            ctx.checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED
        }
}

package com.rae.karaeoke

import java.net.Inet4Address
import java.net.NetworkInterface

/**
 * The address other phones should use to reach this one. Called from Python (karaeoke_boot.py)
 * each time serve.py needs it, so a Wi-Fi change or a hotspot switched on later is picked up.
 */
object Net {
    /** Interfaces guests can reach, best first: hotspot, Wi-Fi, Ethernet (a TV box). */
    private val PREFERRED = listOf("ap", "swlan", "softap", "wlan", "wifi", "eth")

    /** Never offered: mobile data, VPNs and virtual links. */
    private val EXCLUDED = listOf("rmnet", "ccmni", "pdp", "seth", "tun", "ppp", "dummy", "lo", "p2p")

    @JvmStatic
    fun lanAddress(): String? {
        val candidates = mutableListOf<Pair<Int, String>>()
        val interfaces = try {
            NetworkInterface.getNetworkInterfaces()?.toList().orEmpty()
        } catch (_: Exception) {
            return null
        }
        for (nif in interfaces) {
            val name = nif.name.lowercase()
            val up = try { nif.isUp && !nif.isLoopback } catch (_: Exception) { false }
            if (!up || EXCLUDED.any { name.startsWith(it) }) continue
            val rank = PREFERRED.indexOfFirst { name.startsWith(it) }.let { if (it < 0) PREFERRED.size else it }
            for (addr in nif.inetAddresses.toList()) {
                if (addr is Inet4Address && addr.isSiteLocalAddress) candidates += rank to addr.hostAddress.orEmpty()
            }
        }
        return candidates.filter { it.second.isNotEmpty() }.minByOrNull { it.first }?.second
    }
}

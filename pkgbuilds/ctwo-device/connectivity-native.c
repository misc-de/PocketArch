// Stand-in for libcom.android.tethering.connectivity_native.so of Android's Tethering APEX, which
// the Halium image does not have. Qualcomm's nicmd (through libnicm_modemproxy.so) and qms link
// against it, and without it neither starts: no rmnet_data interfaces, no mobile data, no IMS.
// They call it to reserve the local ports the modem uses for its own traffic on a data
// connection; Android then keeps its apps from binding them (with BPF). The Linux side has no
// such block, so every call succeeds without blocking anything.
//
// Built for Android's linker: no libc, only these symbols at the version the vendor's files ask
// for (connectivity-native.map). The Halium overlay merges it into /vendor/lib64.
// SPDX-License-Identifier: MIT
#include <stddef.h>
#include <stdint.h>

typedef uint16_t in_port_t;

int AConnectivityNative_blockPortForBind(in_port_t port)
{
	(void)port;
	return 0;
}

int AConnectivityNative_unblockPortForBind(in_port_t port)
{
	(void)port;
	return 0;
}

int AConnectivityNative_unblockAllPortsForBind(void)
{
	return 0;
}

// No port is blocked
int AConnectivityNative_getPortsBlockedForBind(in_port_t *ports, size_t *count)
{
	(void)ports;
	if (count)
		*count = 0;
	return 0;
}

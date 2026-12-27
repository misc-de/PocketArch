// The capacitive sensors at the antennas for Motorola's transmit power control (SAR): preloaded into
// qcrild (halium-services-off.rc), whose libmdmcutback.so asks Android's sensor manager for them
// (through libsensorndkbridge.so) and tells the modem to transmit with less power near the body.
// Android's name for it, ISensorManager/default, belongs to the Halium compatibility layer
// (minimediaservice) here, whose sensor list is empty and which the camera and GNSS need. So this
// one process asks for ISensorManager/modem, which sensor-proxy-bridge serves with the phone's
// sensors. The call waits until that is there, in a thread of its own.
//
// Built for Android's linker: no libc. dlopen and dlsym come from the libdl.so of the image, for
// which the build links an empty one of that name (modem-sensors-libdl.c).
// SPDX-License-Identifier: MIT
#include <stddef.h>

typedef struct AIBinder AIBinder;

void *dlopen(const char *name, int flags);
void *dlsym(void *library, const char *symbol);

#define RTLD_NOW 2
#define PLACEHOLDER "android.frameworks.sensorservice.ISensorManager/default"
#define SENSORS "android.frameworks.sensorservice.ISensorManager/modem"

static int same(const char *a, const char *b)
{
	while (*a && *a == *b)
		a++, b++;
	return *a == *b;
}

/* In place of libbinder_ndk's, which every other name goes to unchanged */
AIBinder *AServiceManager_waitForService(const char *instance)
{
	void *library = dlopen("libbinder_ndk.so", RTLD_NOW);
	AIBinder *(*wait)(const char *) = library ? dlsym(library, "AServiceManager_waitForService") : NULL;
	if (!wait)
		return NULL;
	return wait(instance && same(instance, PLACEHOLDER) ? SENSORS : instance);
}

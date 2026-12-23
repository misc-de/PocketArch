/* Host stand-in for sd_notify, for the tests of ctwo-display-config: printed, and with
 * fake_sd_stop_when_ready the process then gets SIGTERM, which ends its main loop */
#ifndef FAKE_SD_DAEMON_H
#define FAKE_SD_DAEMON_H

#include <signal.h>
#include <stdio.h>
#include <string.h>

static int fake_sd_stop_when_ready;

static int sd_notify(int unset_environment, const char *state)
{
	printf("notify=%s\n", state);
	if (fake_sd_stop_when_ready && strcmp(state, "READY=1") == 0)
		raise(SIGTERM);
	return 0;
}

#endif

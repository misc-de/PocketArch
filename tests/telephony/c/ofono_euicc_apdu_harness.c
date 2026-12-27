/* The APDU filter of oFono's eUICC channels (ofono-sailfish 0001, src/sim-euicc.c): its
 * constants and apdu_allowed come from the patch (euicc_apdu_code.c, written by the test). Every argument pair is a channel and an APDU in hex; the answer is printed per pair:
 *
 *   harness 1 81E291000A... 1 81A4040010A0000000871002...
 *   -> allowed / refused
 */

#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "euicc_apdu_code.c"

int main(int argc, char **argv)
{
	for (int i = 1; i + 1 < argc; i += 2) {
		int channel = atoi(argv[i]);
		const char *hex = argv[i + 1];
		size_t n = strlen(hex) / 2;
		unsigned char *apdu = g_malloc(n ? n : 1);

		for (size_t k = 0; k < n; k++)
			sscanf(hex + 2 * k, "%2hhx", &apdu[k]);
		printf("%s\n", apdu_allowed(channel, apdu, (int) n) ? "allowed" : "refused");
		g_free(apdu);
	}
	return 0;
}

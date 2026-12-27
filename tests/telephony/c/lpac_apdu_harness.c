/* What lpac sends to the card: euicc.c and interface.c of its libeuicc as they are, with an APDU
 * backend that prints every command in hex and answers with 61 10 (more data) as often as asked,
 * then with 90 00.
 *
 *   harness CHANNEL REQUEST_LENGTH MORE
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "euicc.private.h"

static int channel, more, left;

/* logger.c: no log here */
void euicc_apdu_request_print(FILE *fp, const struct apdu_request *req, uint32_t len) {}
void euicc_apdu_response_print(FILE *fp, const struct apdu_response *resp) {}
/* es10b.c: only what euicc_http_cleanup frees, which nobody calls */
void es10b_authenticate_server_param_free(struct es10b_authenticate_server_param *p) {}
void es10b_prepare_download_param_free(struct es10b_prepare_download_param *p) {}

static int card_connect(struct euicc_ctx *ctx) { return 0; }
static void card_disconnect(struct euicc_ctx *ctx) {}
static int card_open(struct euicc_ctx *ctx, const uint8_t *aid, uint8_t len) { return channel; }
static void card_close(struct euicc_ctx *ctx, uint8_t c) {}

static int card_transmit(struct euicc_ctx *ctx, uint8_t **rx, uint32_t *rx_len, const uint8_t *tx,
			 uint32_t tx_len)
{
	static const uint8_t last[] = {0xBF, 0x20, 0x90, 0x00}, rest[] = {0xBF, 0x20, 0x61, 0x10};

	for (uint32_t i = 0; i < tx_len; i++)
		printf("%02X", tx[i]);
	printf("\n");
	if (tx[1] == 0xE2)	/* a new block of the request */
		left = more;
	*rx = malloc(4);
	*rx_len = 4;
	memcpy(*rx, left-- > 0 ? rest : last, 4);
	return 0;
}

int main(int argc, char **argv)
{
	static const struct euicc_apdu_interface card = {
		.connect = card_connect, .disconnect = card_disconnect, .logic_channel_open = card_open,
		.logic_channel_close = card_close, .transmit = card_transmit,
	};
	static struct euicc_ctx ctx;
	static uint8_t request[4096];
	uint8_t *resp = NULL;
	unsigned resp_len = 0;
	int ret;

	channel = atoi(argv[1]);
	more = atoi(argv[3]);
	ctx.apdu.interface = &card;
	if (euicc_init(&ctx) < 0)
		return 2;
	ret = es10x_command(&ctx, &resp, &resp_len, request, (unsigned) atoi(argv[2]));
	free(resp);
	euicc_fini(&ctx);
	return ret < 0 ? 1 : 0;
}

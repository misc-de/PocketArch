/*
 * A driver for the tests of wpa_supplicant (test_dhw_wpa_p2p_scan.py), built in place of its
 * "none" driver: a Wi-Fi interface without a P2P Device role, so P2P runs on the interface itself,
 * as on the Motorola Edge 50 Ultra. A scan ends when the test says so, by creating the file
 * "finish" in the directory FAKE_DRIVER_DIR; with a file "no-results" there, its results cannot be
 * fetched, with a file "aborted" the scan ends as one that was cut short. Every scan finds one P2P
 * device on channel 11, with a file "group" the group DIRECT-tv of that device instead. The files "address" and "address-down"
 * change the address of the interface to ...:03, the latter with the interface down, as
 * NetworkManager does it. As cfg80211 for a connected interface, the driver refuses a frame from
 * any other address than the current one. Nothing is sent anywhere.
 */

#include "includes.h"

#include "common.h"
#include "eloop.h"
#include "driver.h"

struct fake {
	void *ctx;
	u8 addr[ETH_ALEN];
	int scanning;
	int scans;
	int freq; /* remain on channel */
};

static const u8 first_addr[ETH_ALEN] = { 0x02, 0, 0, 0, 0, 0x01 };
static const u8 peer_addr[ETH_ALEN] = { 0x02, 0, 0, 0, 0, 0x02 };

/* Wildcard P2P SSID; P2P: capability, device info (address, display methods, TV, name "TV") */
static const u8 peer_ies[] = {
	0x00, 7, 'D', 'I', 'R', 'E', 'C', 'T', '-',
	0xdd, 4 + 5 + 3 + 23, 0x50, 0x6f, 0x9a, 0x09,
	2, 2, 0, 0x25, 0x00,
	13, 23, 0,
	0x02, 0, 0, 0, 0, 0x02,
	0x01, 0x88,
	0x00, 0x07, 0x00, 0x50, 0xf2, 0x04, 0x00, 0x01,
	0,
	0x10, 0x11, 0x00, 0x02, 'T', 'V',
};

/* SSID, rates, RSN (CCMP, PSK), P2P: group owner */
static const u8 group_ies[] = {
	0x00, 9, 'D', 'I', 'R', 'E', 'C', 'T', '-', 't', 'v',
	0x01, 4, 0x8c, 0x98, 0xb0, 0xec,
	0x30, 20, 1, 0, 0x00, 0x0f, 0xac, 4, 1, 0, 0x00, 0x0f, 0xac, 4, 1, 0, 0x00, 0x0f, 0xac, 2, 0, 0,
	0xdd, 4 + 5, 0x50, 0x6f, 0x9a, 0x09,
	2, 2, 0, 0x25, 0x01,
};

static int in_dir(const char *name, int take)
{
	char path[256];

	os_snprintf(path, sizeof(path), "%s/%s", getenv("FAKE_DRIVER_DIR"), name);
	return (take ? unlink(path) : access(path, F_OK)) == 0;
}

/* What the test has ordered since the last time */
static void look(void *eloop_ctx, void *timeout_ctx)
{
	struct fake *drv = eloop_ctx;
	union wpa_event_data event;

	eloop_register_timeout(0, 5000, look, drv, NULL);
	if (in_dir("address", 1)) {
		drv->addr[5] = 0x03;
		wpa_supplicant_event(drv->ctx, EVENT_INTERFACE_MAC_CHANGED, NULL);
		wpa_printf(MSG_INFO, "FAKE: new address");
	}
	if (in_dir("address-down", 1)) {
		wpa_supplicant_event(drv->ctx, EVENT_INTERFACE_DISABLED, NULL);
		drv->addr[5] = 0x03;
		wpa_supplicant_event(drv->ctx, EVENT_INTERFACE_ENABLED, NULL);
		wpa_printf(MSG_INFO, "FAKE: new address");
	}
	if (drv->scanning && in_dir("finish", 1)) {
		drv->scanning = 0;
		wpa_printf(MSG_INFO, "FAKE: scan %d finished", drv->scans);
		os_memset(&event, 0, sizeof(event));
		event.scan_info.nl_scan_event = 1;
		event.scan_info.aborted = in_dir("aborted", 0);
		wpa_supplicant_event(drv->ctx, EVENT_SCAN_RESULTS, &event);
	}
}

static int fake_scan(void *priv, struct wpa_driver_scan_params *params)
{
	struct fake *drv = priv;

	wpa_printf(MSG_INFO, "FAKE: scan %d started", ++drv->scans);
	drv->scanning = 1;
	return 0;
}

static struct wpa_scan_results * fake_scan_results(void *priv)
{
	struct wpa_scan_results *results;
	struct wpa_scan_res *res;
	int group = in_dir("group", 0);
	const u8 *ies = group ? group_ies : peer_ies;
	size_t len = group ? sizeof(group_ies) : sizeof(peer_ies);

	if (in_dir("no-results", 0))
		return NULL;
	results = os_zalloc(sizeof(*results));
	res = os_zalloc(sizeof(*res) + len);
	results->res = os_zalloc(sizeof(*results->res));
	os_memcpy(res->bssid, peer_addr, ETH_ALEN);
	res->freq = 2462;
	res->level = -40;
	res->caps = group ? 0x0011 : 0; /* ESS, privacy */
	res->ie_len = len;
	os_memcpy(res + 1, ies, len);
	results->res[0] = res;
	results->num = 1;
	os_get_reltime(&results->fetch_time);
	return results;
}

static struct hostapd_hw_modes * fake_hw_modes(void *priv, u16 *num_modes, u16 *flags, u8 *dfs,
					       char *alpha2, size_t alpha2_len)
{
	struct hostapd_hw_modes *mode = os_zalloc(sizeof(*mode));
	static const int rates[] = { 60, 120, 240, 540 };
	int i;

	mode->mode = HOSTAPD_MODE_IEEE80211G;
	mode->num_channels = 11;
	mode->channels = os_calloc(11, sizeof(*mode->channels));
	for (i = 0; i < 11; i++) {
		mode->channels[i].chan = i + 1;
		mode->channels[i].freq = 2412 + 5 * i;
		mode->channels[i].max_tx_power = 20;
	}
	mode->num_rates = ARRAY_SIZE(rates);
	mode->rates = os_memdup(rates, sizeof(rates));
	*num_modes = 1;
	*flags = 0;
	*dfs = 0;
	if (alpha2)
		alpha2[0] = '\0';
	return mode;
}

static int fake_capa(void *priv, struct wpa_driver_capa *capa)
{
	os_memset(capa, 0, sizeof(*capa));
	capa->flags = WPA_DRIVER_FLAGS_P2P_CAPABLE | WPA_DRIVER_FLAGS_P2P_CONCURRENT |
		WPA_DRIVER_FLAGS_OFFCHANNEL_TX |
		/* the address is the driver's, not one of a packet socket */
		WPA_DRIVER_FLAGS_P2P_DEDICATED_INTERFACE;
	capa->max_scan_ssids = 4;
	capa->max_remain_on_chan = 1000;
	return 0;
}

static void listen_done(void *eloop_ctx, void *timeout_ctx)
{
	struct fake *drv = eloop_ctx;
	union wpa_event_data event;

	os_memset(&event, 0, sizeof(event));
	event.remain_on_channel.freq = drv->freq;
	wpa_supplicant_event(drv->ctx, EVENT_CANCEL_REMAIN_ON_CHANNEL, &event);
}

static void listen_started(void *eloop_ctx, void *timeout_ctx)
{
	struct fake *drv = eloop_ctx;
	union wpa_event_data event;

	os_memset(&event, 0, sizeof(event));
	event.remain_on_channel.freq = drv->freq;
	event.remain_on_channel.duration = 20;
	eloop_register_timeout(0, 20000, listen_done, drv, NULL);
	wpa_supplicant_event(drv->ctx, EVENT_REMAIN_ON_CHANNEL, &event);
}

static int fake_remain_on_channel(void *priv, unsigned int freq, unsigned int duration,
				  const u8 *filter_addr)
{
	struct fake *drv = priv;

	drv->freq = freq;
	eloop_register_timeout(0, 0, listen_started, drv, NULL);
	return 0;
}

static int fake_cancel_remain_on_channel(void *priv)
{
	eloop_cancel_timeout(listen_started, priv, NULL);
	eloop_cancel_timeout(listen_done, priv, NULL);
	return 0;
}

static int fake_probe_req_report(void *priv, int report)
{
	return 0;
}

static int fake_send_action(void *priv, unsigned int freq, unsigned int wait, const u8 *dst,
			    const u8 *src, const u8 *bssid, const u8 *data, size_t data_len,
			    int no_cck, int link_id)
{
	struct fake *drv = priv;

	if (!ether_addr_equal(src, drv->addr)) {
		wpa_printf(MSG_INFO, "FAKE: frame from a wrong address refused");
		return -1;
	}
	/* Public Action frame, vendor specific, WFA P2P, subtype */
	wpa_printf(MSG_INFO, "FAKE: P2P frame %d to " MACSTR " on %u MHz",
		   data_len > 6 ? data[6] : -1, MAC2STR(dst), freq);
	return 0;
}

static void fake_send_action_cancel_wait(void *priv)
{
}

/* The interface a P2P group would get */
static int fake_if_add(void *priv, enum wpa_driver_if_type type, const char *ifname,
		       const u8 *addr, void *bss_ctx, void **drv_priv, char *force_ifname,
		       u8 *if_addr, const char *bridge, int use_existing, int setup_ap)
{
	os_memcpy(if_addr, first_addr, ETH_ALEN);
	if_addr[5] = 0x10;
	return 0;
}

static int fake_if_remove(void *priv, enum wpa_driver_if_type type, const char *ifname)
{
	return 0;
}

static const u8 * fake_mac_addr(void *priv)
{
	struct fake *drv = priv;

	return drv->addr;
}

static void * fake_init(void *ctx, const char *ifname)
{
	struct fake *drv = os_zalloc(sizeof(*drv));

	drv->ctx = ctx;
	os_memcpy(drv->addr, first_addr, ETH_ALEN);
	eloop_register_timeout(0, 5000, look, drv, NULL);
	return drv;
}

static void fake_deinit(void *priv)
{
	eloop_cancel_timeout(look, priv, NULL);
	fake_cancel_remain_on_channel(priv);
	os_free(priv);
}

const struct wpa_driver_ops wpa_driver_none_ops = {
	.name = "none",
	.desc = "driver of the test",
	.init = fake_init,
	.deinit = fake_deinit,
	.get_mac_addr = fake_mac_addr,
	.get_capa = fake_capa,
	.get_hw_feature_data = fake_hw_modes,
	.scan2 = fake_scan,
	.get_scan_results2 = fake_scan_results,
	.remain_on_channel = fake_remain_on_channel,
	.cancel_remain_on_channel = fake_cancel_remain_on_channel,
	.probe_req_report = fake_probe_req_report,
	.if_add = fake_if_add,
	.if_remove = fake_if_remove,
	.send_action = fake_send_action,
	.send_action_cancel_wait = fake_send_action_cancel_wait,
};

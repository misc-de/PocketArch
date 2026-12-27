/*
 * wifi-calling-bridge - reports the Wi-Fi to the modem so that calls can run over it
 *
 * MediaTek's Wi-Fi calling is "AP-assisted": the modem builds the IPsec tunnel to the
 * operator's ePDG itself, but it only knows there is a Wi-Fi at all because someone tells
 * it. Android's ImsService does that; Halium does not run it. This daemon does, from
 * NetworkManager's view of the Wi-Fi, over the same radio extension oFono uses
 * (IMtkRadioExIms, the Mwi channel next to oFono's own).
 *
 * What the modem needs, in this order: the Wi-Fi is on, the phone is associated (with the
 * network's name, the router's MAC, the phone's own MAC and - the field everything hung on -
 * a connection state of exactly 1), the address, and the signal level. With any other
 * connection state the modem leaves its Wi-Fi proxy device down, never reports the path as
 * ready and refuses the hand-over with cause 2015: doc/wifi-calling.md.
 *
 * The modem asks for a location right after the association. It is answered with the country of
 * the mobile network the slot is on and no coordinates: geoclue has nothing but the GPS receiver
 * here, and a fix for every Wi-Fi the phone joins would start it each time; Volla OS, where
 * Wi-Fi calling works, sent no location at all.
 *
 * Qualcomm's modem builds its tunnel itself as well, but it is cnd, the Connectivity Engine,
 * that hands it the Wi-Fi, and cnd hears of the Wi-Fi from Android's CneApp, which Halium does
 * not run either. This daemon says the same over cnd's own interface (ICneService), answers its
 * network requests the way Android's framework would - without the answer IMS waits for it two
 * minutes at a time - and registers with the IWLAN data service of each slot (IIWlan), without
 * which the modem moves nothing to the Wi-Fi. Which of the two vendors it talks to decides
 * itself: whichever one's interface the service manager has.
 *
 * It also names, on the system bus, which network carries a call (org.plinius.WifiCalling1,
 * property Access), because it is the one component that sees the Wi-Fi tunnel come and go.
 * The call screen shows that as VoWiFi, VoNR, VoLTE or GSM.
 *
 * Copyright (C) 2026 misc-de
 * SPDX-License-Identifier: MIT
 */

#include <gio/gio.h>
#include <glib-unix.h>
#include <gbinder.h>
#include <stdlib.h>
#include <string.h>

#define BINDER_DEVICE "/dev/binder"
#define IMS_IFACE "vendor.mediatek.hardware.mtkradioex.ims.IMtkRadioExIms"
/* The callback objects live under .mwi., not .ims.: a channel of its own, so oFono's
 * setResponseFunctionsMtk (58) and ours (59) do not displace each other */
#define MWI_RESPONSE_IFACE "vendor.mediatek.hardware.mtkradioex.mwi.IMwiRadioResponse"
#define MWI_INDICATION_IFACE "vendor.mediatek.hardware.mtkradioex.mwi.IMwiRadioIndication"

/* IMtkRadioExIms transaction codes (doc/mtkradioex-aidl-codes.txt) */
#define REQ_SET_LOCATION_INFO 49
#define REQ_SET_WIFI_ASSOCIATED 52
#define REQ_SET_WIFI_ENABLED 53
#define REQ_SET_WIFI_IP_ADDRESS 54
#define REQ_SET_WIFI_SIGNAL_LEVEL 56
#define REQ_SET_RESPONSE_FUNCTIONS_MWI 59

/* IMwiRadioResponse: the answers have codes of their own */
#define RESP_SET_LOCATION_INFO 4
#define RESP_SET_WIFI_ASSOCIATED 7
#define RESP_SET_WIFI_ENABLED 8
#define RESP_SET_WIFI_IP_ADDRESS 9
#define RESP_SET_WIFI_SIGNAL_LEVEL 11
#define CLIENT_ID 1 /* AIDL clientId for IMS, as Volla OS sends it */

/* IMwiRadioIndication transaction codes */
#define IND_LOCATION_REQUEST 1
#define IND_PDN_HANDOVER 3
#define IND_WFC_PDN_ERROR 4
#define IND_WFC_PDN_STATE_CHANGED 5
#define IND_WIFI_PDN_ACTIVATE 8
#define IND_WIFI_PDN_OOS 9

/* The connection state the modem's TCPIP task demands before it brings its Wi-Fi proxy
 * device up. Not 2, whatever "validated and default" would suggest */
#define CONN_STATE_CONNECTED "1"
#define WIFI_IFNAME_FALLBACK "wlan0"
/* setLocationInfo takes a vector of this many strings: the account id the modem asked with,
 * a broadcast flag, latitude, longitude, accuracy, method, city, region, postcode and the
 * country code, then six more nobody here has */
#define LOCATION_FIELDS 16
#define LOCATION_FIELD_COUNTRY 9
#define DEFAULT_MTU 1500

/* Qualcomm: codes and parcels from CneApp and the IWLAN data service of the Edge 50 Ultra's
 * firmware (doc/wifi-calling.md) */
#define QTI_FACTORY_NAME "vendor.qti.data.factoryservice.IFactory/default"
#define QTI_FACTORY_IFACE "vendor.qti.data.factoryservice.IFactory"
#define CNE_IFACE "vendor.qti.hardware.data.cneaidlservice.internal.server.ICneService"
#define CNE_CALLBACK_IFACE "vendor.qti.hardware.data.cneaidlservice.internal.server.IServiceCallback"
#define IWLAN_IFACE "vendor.qti.hardware.data.iwlandata.IIWlan"
#define IWLAN_RESPONSE_IFACE "vendor.qti.hardware.data.iwlandata.IIWlanResponse"
#define IWLAN_INDICATION_IFACE "vendor.qti.hardware.data.iwlandata.IIWlanIndication"

/* IFactory.createCneIService, the one call that takes a reply */
#define FACTORY_CREATE_CNE 2
/* ICneService, all oneway */
#define CNE_NOTIFY_WLAN_UP 3
#define CNE_REG_CALLBACK 5
#define CNE_DEFAULT_NETWORK 7
#define CNE_NET_REQUEST_RESULT 9
#define CNE_WIFI_STATUS 13
/* IServiceCallback: what cnd asks for */
#define CNE_CB_COUNTRY_REFRESH 3
#define CNE_CB_NAT_KEEPALIVE 4
#define CNE_CB_REQUEST_NETWORK 5
/* The values of CneApp's parcels */
#define CNE_NET_WWAN 0
#define CNE_NET_WLAN 1
#define CNE_SUBTYPE_WLAN 101
#define CNE_STATE_CONNECTED 1
#define CNE_STATE_DISCONNECTED 4
#define CNE_SWITCH_ON 2
#define CNE_FAMILY_V4 1
#define CNE_FAMILY_V6 2
#define CNE_DNS_SERVERS 4    /* CneApp always sends four, "0.0.0.0" where it has none */
#define CNE_NET_REQUEST_SUCCESS 0
#define CNE_RSSI_NONE (-127)
/* Android gives every network a handle, and there is no Android network here. Any handle that
 * is not 0 will do; calls first ran over the Wi-Fi with this one. */
#define CNE_WIFI_HANDLE G_GINT64_CONSTANT(0x6ed2d8ee0)

/* IIWlan, per slot: requests, the codes of their answers, indications */
#define IWLAN_GET_QUALIFIED_NETWORKS 2
#define IWLAN_GET_REG_STATE 4
#define IWLAN_SET_RESPONSE_FUNCTIONS 7
#define IWLAN_RESP_QUALIFIED_NETWORKS 3
#define IWLAN_RESP_REG_STATE 5
#define IWLAN_IND_REG_STATE_CHANGED 2
#define IWLAN_IND_QUALIFIED_NETWORKS 4
#define APN_TYPE_IMS 64
#define ACCESS_NETWORK_EUTRAN 3
#define ACCESS_NETWORK_IWLAN 5
#define ACCESS_NETWORK_NGRAN 6
#define REG_STATE_HOME 1
#define REG_STATE_ROAMING 5

#define NM_SERVICE "org.freedesktop.NetworkManager"
#define NM_PATH "/org/freedesktop/NetworkManager"
#define NM_IFACE "org.freedesktop.NetworkManager"
#define NM_DEVICE_IFACE "org.freedesktop.NetworkManager.Device"
#define NM_WIRELESS_IFACE "org.freedesktop.NetworkManager.Device.Wireless"
#define NM_AP_IFACE "org.freedesktop.NetworkManager.AccessPoint"
#define NM_IP4_IFACE "org.freedesktop.NetworkManager.IP4Config"
#define NM_IP6_IFACE "org.freedesktop.NetworkManager.IP6Config"
#define PROPERTIES_IFACE "org.freedesktop.DBus.Properties"

#define WPA_SERVICE "fi.w1.wpa_supplicant1"
#define WPA_PATH "/fi/w1/wpa_supplicant1"
#define WPA_IFACE "fi.w1.wpa_supplicant1"
#define WPA_INTERFACE_IFACE "fi.w1.wpa_supplicant1.Interface"

#define OFONO_SERVICE "org.ofono"
#define OFONO_NETREG_IFACE "org.ofono.NetworkRegistration"
#define OFONO_IMS_IFACE "org.ofono.IpMultimediaSystem"

#define VOICE_SERVICE "org.plinius.WifiCalling"
#define VOICE_PATH "/org/plinius/WifiCalling"
#define VOICE_IFACE "org.plinius.WifiCalling1"

#define NM_DEVICE_STATE_ACTIVATED 100
#define NM_802_11_MODE_INFRA 2

#define CALL_TIMEOUT_MS 5000
#define SIGNAL_POLL_S 20
#define RETRY_S 5

static const char *const slot_names[] = { "slot1", "slot2", NULL };
/* oFono names its modems after the slots, counting from zero */
static const char *const ofono_paths[] = { "/ril_0", "/ril_1", NULL };
G_STATIC_ASSERT(G_N_ELEMENTS(ofono_paths) == G_N_ELEMENTS(slot_names));

/* What the modem was told, so that nothing is sent twice */
struct report {
	gboolean enabled;
	char *ssid;
	char *bssid;
	char *mac;
	char *ipv4;
	char *gateway;
	char *dns;
	guint prefix;
	guint mtu;
	guint dns_count;
	int rssi;
	int snr;
	gboolean associated;
	gboolean address_sent;
	gboolean signal_sent;
};

struct slot {
	char *name;
	guint index;        /* counted from zero, as oFono names its modems */
	GBinderRemoteObject *remote;
	GBinderClient *client;
	GBinderLocalObject *response;
	GBinderLocalObject *indication;
	gulong death_id;
	guint32 serial;
	struct report sent;
	/* MediaTek: the modem's tunnel carries IMS. Qualcomm: IWLAN is registered and IMS prefers it */
	gboolean wifi_pdn_up;
	/* Qualcomm: the IWLAN data service of this slot, and what it said last */
	GBinderRemoteObject *iwlan_remote;
	GBinderClient *iwlan_client;
	GBinderLocalObject *iwlan_response;
	GBinderLocalObject *iwlan_indication;
	gulong iwlan_death_id;
	gint32 iwlan_reg_state;
	gint32 ims_access;  /* the access network IMS prefers, 0 while none is known */
};

/* Whose radio interface answered: until one did, both are looked for */
enum backend {
	BACKEND_NONE,
	BACKEND_MTK,
	BACKEND_QTI,
};

static struct {
	GMainLoop *loop;
	GBinderServiceManager *sm;
	enum backend backend;
	GPtrArray *slots;
	guint retry_timer;
	guint signal_timer;
	GDBusConnection *bus;
	guint nm_watch_id;
	guint voice_owner_id;
	guint voice_reg_id;
	guint nm_signal_id;
	guint device_signal_id;
	guint ip4_signal_id;
	guint ip6_signal_id;
	guint ofono_watch_id;
	guint ofono_netreg_id;
	guint ofono_ims_id;
	char *device_path;  /* NetworkManager's path of the Wi-Fi device */
	char *ip4_path;     /* its IP4Config, which NM replaces rather than changes */
	char *ip6_path;     /* and its IP6Config, the same */
	char *wpa_path;     /* wpa_supplicant's path of the same interface */
	/* The Wi-Fi as it is now; ifname empty means there is none */
	char *ifname;
	char *ssid;
	char *bssid;
	char *mac;
	char *ipv4;
	char *ipv6;         /* for Qualcomm: the first address that reaches beyond the network */
	char *gateway;
	char *dns;          /* for MediaTek: the servers as one string of quoted addresses */
	char **nameservers; /* for Qualcomm: the same, one by one */
	guint prefix;
	guint mtu;
	guint dns_count;
	guint freq;         /* of the access point, in MHz */
	int rssi;
	int snr;
	gboolean have_wifi;
	gboolean have_signal; /* a level was really measured, so 0 dBm is not invented */
	gboolean wifi_known;  /* NetworkManager was heard from, or of its absence */
	char *country;      /* for Qualcomm: of the mobile network, kept while there is none */
	char *access;       /* what Access says now */
	gboolean monitor;   /* --monitor: watch and print, tell the modem nothing */
	/* Qualcomm's Connectivity Engine, one for the phone, and what it was told */
	struct {
		GBinderRemoteObject *remote;
		GBinderClient *client;
		GBinderLocalObject *callback;
		gulong death_id;
		gboolean sent;
		gboolean up;
		gint32 family;
		int rssi;
		char *status;   /* everything the last report said, so that nothing is sent twice */
	} cne;
} self;

static void slots_report(void);
static void voice_update(void);
static const char *request_name(guint code);
static void cne_report(void);
static void country_update(void);

/* The country of a mobile country code (ISO 3166, as Android's Address.getCountryCode gives
 * it), from mobile-broadband-provider-info (public domain). A code that belongs to several,
 * 234 for GB with GG, IM and JE, names the one most of its networks are in. Sorted. */
static const struct mcc_country {
	guint16 mcc;
	char country[3];
} mcc_countries[] = {
	{ 202, "GR" }, { 204, "NL" }, { 206, "BE" }, { 208, "FR" }, { 213, "AD" }, { 214, "ES" },
	{ 216, "HU" }, { 218, "BA" }, { 219, "HR" }, { 220, "RS" }, { 221, "XK" }, { 222, "IT" },
	{ 226, "RO" }, { 228, "CH" }, { 230, "CZ" }, { 231, "SK" }, { 232, "AT" }, { 234, "GB" },
	{ 238, "DK" }, { 240, "SE" }, { 242, "NO" }, { 244, "FI" }, { 246, "LT" }, { 247, "LV" },
	{ 248, "EE" }, { 250, "RU" }, { 255, "UA" }, { 257, "BY" }, { 259, "MD" }, { 260, "PL" },
	{ 262, "DE" }, { 266, "GI" }, { 268, "PT" }, { 270, "LU" }, { 272, "IE" }, { 274, "IS" },
	{ 276, "AL" }, { 278, "MT" }, { 280, "CY" }, { 282, "GE" }, { 283, "AM" }, { 284, "BG" },
	{ 286, "TR" }, { 288, "FO" }, { 293, "SI" }, { 294, "MK" }, { 295, "LI" }, { 297, "ME" },
	{ 302, "CA" }, { 310, "US" }, { 311, "US" }, { 312, "US" }, { 313, "US" }, { 334, "MX" },
	{ 338, "JM" }, { 342, "BB" }, { 350, "BM" }, { 358, "LC" }, { 360, "VC" }, { 364, "BS" },
	{ 370, "DO" }, { 374, "TT" }, { 400, "AZ" }, { 401, "KZ" }, { 404, "IN" }, { 405, "IN" },
	{ 410, "PK" }, { 412, "AF" }, { 413, "LK" }, { 414, "MM" }, { 415, "LB" }, { 416, "JO" },
	{ 418, "IQ" }, { 419, "KW" }, { 420, "SA" }, { 422, "OM" }, { 424, "AE" }, { 425, "IL" },
	{ 426, "BH" }, { 427, "QA" }, { 428, "MN" }, { 429, "NP" }, { 432, "IR" }, { 434, "UZ" },
	{ 436, "TJ" }, { 437, "KG" }, { 440, "JP" }, { 450, "KR" }, { 452, "VN" }, { 454, "HK" },
	{ 455, "MO" }, { 456, "KH" }, { 457, "LA" }, { 460, "CN" }, { 466, "TW" }, { 470, "BD" },
	{ 472, "MV" }, { 502, "MY" }, { 505, "AU" }, { 510, "ID" }, { 515, "PH" }, { 520, "TH" },
	{ 525, "SG" }, { 528, "BN" }, { 530, "NZ" }, { 537, "PG" }, { 542, "FJ" }, { 547, "PF" },
	{ 602, "EG" }, { 603, "DZ" }, { 604, "MA" }, { 605, "TN" }, { 608, "SN" }, { 610, "ML" },
	{ 611, "GN" }, { 612, "CI" }, { 613, "BF" }, { 617, "MU" }, { 620, "GH" }, { 621, "NG" },
	{ 624, "CM" }, { 630, "CD" }, { 631, "AO" }, { 634, "SD" }, { 635, "RW" }, { 636, "ET" },
	{ 639, "KE" }, { 640, "TZ" }, { 641, "UG" }, { 642, "BI" }, { 643, "MZ" }, { 646, "MG" },
	{ 647, "RE" }, { 649, "NA" }, { 650, "MW" }, { 651, "LS" }, { 652, "BW" }, { 653, "SZ" },
	{ 655, "ZA" }, { 704, "GT" }, { 706, "SV" }, { 708, "HN" }, { 710, "NI" }, { 712, "CR" },
	{ 714, "PA" }, { 716, "PE" }, { 722, "AR" }, { 724, "BR" }, { 730, "CL" }, { 732, "CO" },
	{ 734, "VE" }, { 736, "BO" }, { 738, "GY" }, { 740, "EC" }, { 744, "PY" }, { 748, "UY" }
};

/*==========================================================================*
 * Small D-Bus helpers. The house style is plain GDBus, not libnm: the tests
 * compile this file against a scripted bus, which NMClient would not survive.
 *==========================================================================*/

static GVariant *prop_get(const char *service, const char *path, const char *iface, const char *name)
{
	g_autoptr(GError) error = NULL;
	GVariant *reply, *boxed = NULL;

	if (!self.bus)
		return NULL;
	reply = g_dbus_connection_call_sync(self.bus, service, path, PROPERTIES_IFACE, "Get",
					    g_variant_new("(ss)", iface, name), G_VARIANT_TYPE("(v)"),
					    G_DBUS_CALL_FLAGS_NONE, CALL_TIMEOUT_MS, NULL, &error);
	if (!reply) {
		g_debug("%s%s %s: %s", service, path, name, error->message);
		return NULL;
	}
	g_variant_get(reply, "(v)", &boxed);
	g_variant_unref(reply);
	return boxed;
}

static char *prop_get_string(const char *service, const char *path, const char *iface, const char *name)
{
	g_autoptr(GVariant) v = prop_get(service, path, iface, name);

	if (!v || !g_variant_is_of_type(v, G_VARIANT_TYPE_STRING))
		return NULL;
	return g_variant_dup_string(v, NULL);
}

static char *prop_get_object_path(const char *service, const char *path, const char *iface, const char *name)
{
	g_autoptr(GVariant) v = prop_get(service, path, iface, name);

	if (!v || !g_variant_is_of_type(v, G_VARIANT_TYPE_OBJECT_PATH))
		return NULL;
	return g_variant_dup_string(v, NULL);
}

static guint prop_get_uint(const char *service, const char *path, const char *iface, const char *name, guint fallback)
{
	g_autoptr(GVariant) v = prop_get(service, path, iface, name);

	if (!v || !g_variant_is_of_type(v, G_VARIANT_TYPE_UINT32))
		return fallback;
	return g_variant_get_uint32(v);
}

/* ofonod answers no Properties.Get at all: it registers its interfaces without a property
 * table, so GDBus adds none, and every property of a modem comes as one dictionary */
static GVariant *ofono_properties(const char *path, const char *iface)
{
	g_autoptr(GError) error = NULL;
	GVariant *reply, *props;

	if (!self.bus)
		return NULL;
	reply = g_dbus_connection_call_sync(self.bus, OFONO_SERVICE, path, iface, "GetProperties", NULL,
					    G_VARIANT_TYPE("(a{sv})"), G_DBUS_CALL_FLAGS_NONE,
					    CALL_TIMEOUT_MS, NULL, &error);
	if (!reply) {
		g_debug("%s %s: %s", path, iface, error->message);
		return NULL;
	}
	props = g_variant_get_child_value(reply, 0);
	g_variant_unref(reply);
	return props;
}

/* NetworkManager hands an SSID out as the bytes it is on the air, which need not be text */
static char *ssid_to_string(GVariant *v)
{
	gsize len = 0;
	const guchar *data;

	if (!v || !g_variant_is_of_type(v, G_VARIANT_TYPE_BYTESTRING))
		return NULL;
	data = g_variant_get_fixed_array(v, &len, 1);
	if (!len)
		return NULL;
	if (!g_utf8_validate((const char *) data, len, NULL)) {
		/* Everything is read afresh on every change, so this is said once, not every time */
		static gboolean warned;

		if (!warned)
			g_warning("The network's name is not text; the modem is told nothing about it");
		warned = TRUE;
		return NULL;
	}
	return g_strndup((const char *) data, len);
}

/* The longest name a Wi-Fi network can have (IEEE 802.11), in bytes */
#define SSID_MAX_LEN 32

/*
 * The network's name as the vendor's side is told it (MediaTek's radio extension, Qualcomm's
 * cnd). Whoever runs a Wi-Fi chooses its name, and the radio extension may well put it into an
 * AT command as it is: a double quote, comma, semicolon, backslash or control character could
 * end the string there and add a command of the network's choosing. Each of these goes as "_",
 * and a name ends where a Wi-Fi name has to. Every other character, also beyond ASCII, stays;
 * a network with such a name still counts, the modem goes by the connection state and the MACs.
 */
static char *ssid_for_modem(const char *ssid)
{
	GString *s = g_string_new(NULL);

	/* ssid_to_string let only valid UTF-8 through */
	for (const char *p = ssid ?: ""; *p; p = g_utf8_next_char(p)) {
		gunichar c = g_utf8_get_char(p);
		gsize size = g_utf8_next_char(p) - p;

		if (s->len + size > SSID_MAX_LEN)
			break;
		if (g_unichar_iscntrl(c) || (c < 0x80 && strchr("\",;\\", (int) c)))
			g_string_append_c(s, '_');
		else
			g_string_append_len(s, p, size);
	}
	return g_string_free(s, FALSE);
}

/* A MAC address as NetworkManager writes it (02:00:00:00:00:01), else nothing for the modem */
static const char *mac_for_modem(const char *mac)
{
	int i;

	if (!mac || strlen(mac) != 17)
		return "";
	for (i = 0; i < 17; i++) {
		if (i % 3 == 2 ? mac[i] != ':' : !g_ascii_isxdigit(mac[i]))
			return "";
	}
	return mac;
}

/*==========================================================================*
 * The Wi-Fi, as NetworkManager sees it
 *==========================================================================*/

static void wifi_clear(void)
{
	g_clear_pointer(&self.ssid, g_free);
	g_clear_pointer(&self.bssid, g_free);
	g_clear_pointer(&self.mac, g_free);
	g_clear_pointer(&self.ipv4, g_free);
	g_clear_pointer(&self.ipv6, g_free);
	g_clear_pointer(&self.gateway, g_free);
	g_clear_pointer(&self.dns, g_free);
	g_clear_pointer(&self.nameservers, g_strfreev);
	/* NM destroys these objects when the device goes down, so a kept path is a dead one */
	g_clear_pointer(&self.ip4_path, g_free);
	g_clear_pointer(&self.ip6_path, g_free);
	self.prefix = 0;
	self.mtu = DEFAULT_MTU;
	self.dns_count = 0;
	self.freq = 0;
	self.rssi = 0;
	self.snr = 0;
	self.have_wifi = FALSE;
	self.have_signal = FALSE;
}

/* The first address of the IP4Config, and its prefix length. The modem refuses a prefix of 0 */
static void ip4_read_address(const char *path)
{
	g_autoptr(GVariant) data = prop_get(NM_SERVICE, path, NM_IP4_IFACE, "AddressData");
	g_autoptr(GVariant) entry = NULL;
	g_autoptr(GVariant) address = NULL;
	g_autoptr(GVariant) prefix = NULL;

	if (!data || !g_variant_is_of_type(data, G_VARIANT_TYPE("aa{sv}")) || !g_variant_n_children(data))
		return;
	entry = g_variant_get_child_value(data, 0);
	address = g_variant_lookup_value(entry, "address", G_VARIANT_TYPE_STRING);
	prefix = g_variant_lookup_value(entry, "prefix", G_VARIANT_TYPE_UINT32);
	if (address)
		self.ipv4 = g_variant_dup_string(address, NULL);
	if (prefix)
		self.prefix = g_variant_get_uint32(prefix);
}

/* The modem wants the servers as one string of quoted addresses, as Volla OS sends them */
static void ip4_read_dns(const char *path)
{
	g_autoptr(GVariant) data = prop_get(NM_SERVICE, path, NM_IP4_IFACE, "NameserverData");
	g_autoptr(GString) list = g_string_new(NULL);
	g_autoptr(GStrvBuilder) plain = g_strv_builder_new();
	gsize n;

	if (!data || !g_variant_is_of_type(data, G_VARIANT_TYPE("aa{sv}")))
		return;
	n = g_variant_n_children(data);
	for (gsize i = 0; i < n; i++) {
		g_autoptr(GVariant) entry = g_variant_get_child_value(data, i);
		g_autoptr(GVariant) address = g_variant_lookup_value(entry, "address", G_VARIANT_TYPE_STRING);

		if (!address)
			continue;
		if (list->len)
			g_string_append_c(list, ',');
		g_string_append_printf(list, "\"%s\"", g_variant_get_string(address, NULL));
		g_strv_builder_add(plain, g_variant_get_string(address, NULL));
		self.dns_count++;
	}
	self.dns = g_strdup(list->len ? list->str : "\"\"");
	self.nameservers = g_strv_builder_end(plain);
}

/* The first address of the IP6Config that reaches beyond the network. cnd hands it to the
 * modem, which may build its tunnel over IPv6, so neither a link-local one (fe80::/10) nor a
 * unique local one (fc00::/7) will do. */
static void ip6_read_address(const char *path)
{
	g_autoptr(GVariant) data = prop_get(NM_SERVICE, path, NM_IP6_IFACE, "AddressData");
	gsize n;

	if (!data || !g_variant_is_of_type(data, G_VARIANT_TYPE("aa{sv}")))
		return;
	n = g_variant_n_children(data);
	for (gsize i = 0; i < n && !self.ipv6; i++) {
		g_autoptr(GVariant) entry = g_variant_get_child_value(data, i);
		g_autoptr(GVariant) address = g_variant_lookup_value(entry, "address", G_VARIANT_TYPE_STRING);
		g_autoptr(GInetAddress) inet = NULL;
		const guint8 *b;

		if (address)
			inet = g_inet_address_new_from_string(g_variant_get_string(address, NULL));
		if (!inet || g_inet_address_get_family(inet) != G_SOCKET_FAMILY_IPV6)
			continue;
		b = g_inet_address_to_bytes(inet);
		if ((b[0] == 0xfe && (b[1] & 0xc0) == 0x80) || (b[0] & 0xfe) == 0xfc)
			continue;
		self.ipv6 = g_inet_address_to_string(inet);
	}
}

static void wpa_path_lookup(void);

/* wpa_supplicant is the only one with a level in dBm: NetworkManager turns it into a percent
 * on the way in, and there is no way back. The driver only pushes a change when bgscan sets
 * thresholds, which it does not here, so this is polled. */
static void wifi_read_signal(void)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = NULL;
	g_autoptr(GVariant) props = NULL;
	g_autoptr(GVariant) rssi = NULL;
	g_autoptr(GVariant) noise = NULL;

	if (!self.bus || !self.wpa_path)
		return;
	reply = g_dbus_connection_call_sync(self.bus, WPA_SERVICE, self.wpa_path, WPA_INTERFACE_IFACE,
					    "SignalPoll", NULL, NULL,
					    G_DBUS_CALL_FLAGS_NONE, CALL_TIMEOUT_MS, NULL, &error);
	if (!reply) {
		g_debug("No signal level: %s", error->message);
		/* wpa_supplicant may have restarted, which gives the interface a new path */
		g_clear_pointer(&self.wpa_path, g_free);
		return;
	}
	if (!g_variant_n_children(reply))
		return;
	props = g_variant_get_child_value(reply, 0);
	/* wpa_supplicant on this phone answers with the dictionary packed into a variant, where
	 * its own interface promises the dictionary itself. Both are taken, and no reply type is
	 * demanded, or the call itself would fail before anything can be read. */
	if (g_variant_is_of_type(props, G_VARIANT_TYPE_VARIANT)) {
		GVariant *inner = g_variant_get_variant(props);

		g_variant_unref(props);
		props = inner;
	}
	if (!g_variant_is_of_type(props, G_VARIANT_TYPE_VARDICT))
		return;
	rssi = g_variant_lookup_value(props, "rssi", G_VARIANT_TYPE_INT32);
	noise = g_variant_lookup_value(props, "noise", G_VARIANT_TYPE_INT32);
	if (!rssi)
		return;
	self.rssi = g_variant_get_int32(rssi);
	self.have_signal = TRUE;
	/* The modem takes a signal-to-noise ratio in dB; without a noise floor it takes 0 */
	if (noise && g_variant_get_int32(noise) < 0)
		self.snr = self.rssi - g_variant_get_int32(noise);
	else
		self.snr = 0;
}

static gboolean on_signal_poll(gpointer data)
{
	int was_rssi = self.rssi;
	gboolean had_signal = self.have_signal;

	if (!self.have_wifi)
		return G_SOURCE_CONTINUE;
	if (!self.wpa_path)
		wpa_path_lookup();
	wifi_read_signal();
	/* The modem's own thresholds are about 3 dB apart, so a step of 1 dB is not worth a word */
	if (self.have_signal && (!had_signal || ABS(self.rssi - was_rssi) >= 3))
		slots_report();
	return G_SOURCE_CONTINUE;
}

static void wpa_path_lookup(void)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = NULL;

	g_clear_pointer(&self.wpa_path, g_free);
	if (!self.bus || !self.ifname)
		return;
	reply = g_dbus_connection_call_sync(self.bus, WPA_SERVICE, WPA_PATH, WPA_IFACE, "GetInterface",
					    g_variant_new("(s)", self.ifname), G_VARIANT_TYPE("(o)"),
					    G_DBUS_CALL_FLAGS_NONE, CALL_TIMEOUT_MS, NULL, &error);
	if (!reply) {
		g_debug("No wpa_supplicant interface for %s: %s", self.ifname, error->message);
		return;
	}
	g_variant_get(reply, "(o)", &self.wpa_path);
}

/* Reads everything the modem is told, from the device NetworkManager says is active.
 * Every value is read afresh: NM randomises the MAC while scanning, and it replaces the
 * IP4Config object instead of changing it, so a cached value is the wrong one. */
static void wifi_read(void)
{
	g_autofree char *ap_path = NULL;
	g_autoptr(GVariant) ssid = NULL;
	guint state;

	wifi_clear();
	if (!self.device_path)
		return;

	state = prop_get_uint(NM_SERVICE, self.device_path, NM_DEVICE_IFACE, "State", 0);
	if (state != NM_DEVICE_STATE_ACTIVATED)
		return;

	self.mac = prop_get_string(NM_SERVICE, self.device_path, NM_DEVICE_IFACE, "HwAddress");
	self.mtu = prop_get_uint(NM_SERVICE, self.device_path, NM_DEVICE_IFACE, "Mtu", DEFAULT_MTU);
	if (!self.mtu)
		self.mtu = DEFAULT_MTU;

	ap_path = prop_get_object_path(NM_SERVICE, self.device_path, NM_WIRELESS_IFACE, "ActiveAccessPoint");
	if (ap_path && g_strcmp0(ap_path, "/") != 0) {
		ssid = prop_get(NM_SERVICE, ap_path, NM_AP_IFACE, "Ssid");
		self.ssid = ssid_to_string(ssid);
		self.bssid = prop_get_string(NM_SERVICE, ap_path, NM_AP_IFACE, "HwAddress");
		self.freq = prop_get_uint(NM_SERVICE, ap_path, NM_AP_IFACE, "Frequency", 0);
	}

	self.ip4_path = prop_get_object_path(NM_SERVICE, self.device_path, NM_DEVICE_IFACE, "Ip4Config");
	if (self.ip4_path && g_strcmp0(self.ip4_path, "/") != 0) {
		ip4_read_address(self.ip4_path);
		ip4_read_dns(self.ip4_path);
		self.gateway = prop_get_string(NM_SERVICE, self.ip4_path, NM_IP4_IFACE, "Gateway");
	}
	self.ip6_path = prop_get_object_path(NM_SERVICE, self.device_path, NM_DEVICE_IFACE, "Ip6Config");
	if (self.ip6_path && g_strcmp0(self.ip6_path, "/") != 0)
		ip6_read_address(self.ip6_path);

	wifi_read_signal();

	/* Without a MAC, an address or a prefix the modem leaves its device down anyway */
	self.have_wifi = self.mac && self.ipv4 && self.prefix && self.ssid;
	if (!self.have_wifi)
		g_debug("Wi-Fi up but not complete yet (ssid %s, address %s/%u, mac %s)",
			self.ssid ?: "-", self.ipv4 ?: "-", self.prefix, self.mac ?: "-");
}

/*==========================================================================*
 * Talking to the modem
 *==========================================================================*/

static void report_clear(struct report *r)
{
	g_clear_pointer(&r->ssid, g_free);
	g_clear_pointer(&r->bssid, g_free);
	g_clear_pointer(&r->mac, g_free);
	g_clear_pointer(&r->ipv4, g_free);
	g_clear_pointer(&r->gateway, g_free);
	g_clear_pointer(&r->dns, g_free);
	r->prefix = 0;
	r->mtu = 0;
	r->dns_count = 0;
	r->rssi = 0;
	r->snr = 0;
	r->enabled = FALSE;
	r->associated = FALSE;
	r->address_sent = FALSE;
	r->signal_sent = FALSE;
}

static GBinderLocalRequest *slot_request(struct slot *s, guint code, GBinderWriter *w)
{
	GBinderLocalRequest *req = gbinder_client_new_request2(s->client, code);

	gbinder_local_request_init_writer(req, w);
	gbinder_writer_append_int32(w, ++s->serial);
	return req;
}

/* Oneway, but sent synchronously: the asynchronous form only queues the transaction on
 * libgbinder's own thread, and the last report before the process ends would never leave */
static void slot_send(struct slot *s, guint code, GBinderLocalRequest *req, GBinderWriter *w)
{
	int status;

	gbinder_writer_append_int32(w, CLIENT_ID);
	status = gbinder_client_transact_sync_oneway(s->client, code, req);
	if (status != GBINDER_STATUS_OK)
		g_warning("%s: could not send %s (%d)", s->name, request_name(code), status);
	gbinder_local_request_unref(req);
}

static void slot_set_enabled(struct slot *s, gboolean on)
{
	GBinderWriter w;
	GBinderLocalRequest *req = slot_request(s, REQ_SET_WIFI_ENABLED, &w);

	gbinder_writer_append_string16(&w, self.ifname ?: WIFI_IFNAME_FALLBACK);
	gbinder_writer_append_int32(&w, on ? 1 : 0);
	gbinder_writer_append_int32(&w, 0); /* not in flight mode */
	slot_send(s, REQ_SET_WIFI_ENABLED, req, &w);
	s->sent.enabled = on;
}

static void slot_set_associated(struct slot *s, gboolean on)
{
	GBinderWriter w;
	GBinderLocalRequest *req = slot_request(s, REQ_SET_WIFI_ASSOCIATED, &w);
	g_autofree char *mtu = g_strdup_printf("%u", on ? self.mtu : DEFAULT_MTU);
	g_autofree char *ssid = ssid_for_modem(self.ssid);

	gbinder_writer_append_int32(&w, 7);
	gbinder_writer_append_string16(&w, self.ifname ?: WIFI_IFNAME_FALLBACK);
	gbinder_writer_append_string16(&w, on ? "1" : "0");
	gbinder_writer_append_string16(&w, on ? ssid : "");
	gbinder_writer_append_string16(&w, on ? mac_for_modem(self.bssid) : "");
	gbinder_writer_append_string16(&w, mtu);
	gbinder_writer_append_string16(&w, mac_for_modem(self.mac));
	/* The whole of Wi-Fi calling hangs on this field being 1 when associated */
	gbinder_writer_append_string16(&w, on ? CONN_STATE_CONNECTED : "0");
	slot_send(s, REQ_SET_WIFI_ASSOCIATED, req, &w);

	s->sent.associated = on;
	g_free(s->sent.ssid);
	s->sent.ssid = g_strdup(on ? self.ssid : NULL);
	g_free(s->sent.bssid);
	s->sent.bssid = g_strdup(on ? self.bssid : NULL);
	g_free(s->sent.mac);
	s->sent.mac = g_strdup(self.mac);
	s->sent.mtu = on ? self.mtu : DEFAULT_MTU;
	if (!on) {
		s->sent.address_sent = FALSE;
		s->sent.signal_sent = FALSE;
	}
}

static void slot_set_address(struct slot *s)
{
	GBinderWriter w;
	GBinderLocalRequest *req = slot_request(s, REQ_SET_WIFI_IP_ADDRESS, &w);
	g_autofree char *prefix = g_strdup_printf("%u", self.prefix);
	g_autofree char *count = g_strdup_printf("%u", self.dns_count);

	gbinder_writer_append_int32(&w, 9);
	gbinder_writer_append_string16(&w, self.ifname ?: WIFI_IFNAME_FALLBACK);
	gbinder_writer_append_string16(&w, self.ipv4 ?: "");
	gbinder_writer_append_string16(&w, "");         /* IPv6: the tunnel runs over IPv4 here */
	gbinder_writer_append_string16(&w, prefix);
	gbinder_writer_append_string16(&w, "");         /* IPv6 prefix */
	gbinder_writer_append_string16(&w, self.gateway ?: "");
	gbinder_writer_append_string16(&w, "");         /* IPv6 gateway */
	gbinder_writer_append_string16(&w, count);
	gbinder_writer_append_string16(&w, self.dns ?: "\"\"");
	slot_send(s, REQ_SET_WIFI_IP_ADDRESS, req, &w);

	g_free(s->sent.ipv4);
	s->sent.ipv4 = g_strdup(self.ipv4);
	g_free(s->sent.gateway);
	s->sent.gateway = g_strdup(self.gateway);
	g_free(s->sent.dns);
	s->sent.dns = g_strdup(self.dns);
	s->sent.prefix = self.prefix;
	s->sent.dns_count = self.dns_count;
	s->sent.address_sent = TRUE;
}

static void slot_set_signal(struct slot *s)
{
	GBinderWriter w;
	GBinderLocalRequest *req = slot_request(s, REQ_SET_WIFI_SIGNAL_LEVEL, &w);

	gbinder_writer_append_int32(&w, self.rssi);
	gbinder_writer_append_int32(&w, self.snr);
	slot_send(s, REQ_SET_WIFI_SIGNAL_LEVEL, req, &w);
	s->sent.rssi = self.rssi;
	s->sent.snr = self.snr;
	s->sent.signal_sent = TRUE;
}

static int mcc_compare(const void *key, const void *entry)
{
	return (int) GPOINTER_TO_UINT(key) - (int) ((const struct mcc_country *) entry)->mcc;
}

static const char *mcc_country(const char *mcc)
{
	const struct mcc_country *found;
	guint64 code;

	if (!mcc || !g_ascii_string_to_unsigned(mcc, 10, 100, 999, &code, NULL))
		return NULL;
	found = bsearch(GUINT_TO_POINTER((guint) code), mcc_countries, G_N_ELEMENTS(mcc_countries),
			sizeof(mcc_countries[0]), mcc_compare);
	return found ? found->country : NULL;
}

/* The country of the network the slot is registered on, empty without one */
static const char *slot_country(struct slot *s)
{
	g_autoptr(GVariant) netreg = NULL;
	g_autoptr(GVariant) mcc = NULL;

	netreg = ofono_properties(ofono_paths[s->index], OFONO_NETREG_IFACE);
	if (netreg)
		mcc = g_variant_lookup_value(netreg, "MobileCountryCode", G_VARIANT_TYPE_STRING);
	return mcc ? mcc_country(g_variant_get_string(mcc, NULL)) : NULL;
}

/* Answers onLocationRequest, which the modem sends after every association and otherwise
 * waits on: with the account id it asked with, the country and no coordinates */
static void slot_answer_location(struct slot *s, const char *account)
{
	GBinderWriter w;
	GBinderLocalRequest *req;
	const char *country = slot_country(s);

	if (!s->client)
		return;
	req = slot_request(s, REQ_SET_LOCATION_INFO, &w);
	gbinder_writer_append_int32(&w, LOCATION_FIELDS);
	for (int i = 0; i < LOCATION_FIELDS; i++) {
		const char *field = "";

		if (i == 0)
			field = account;
		else if (i == 1)
			field = "0"; /* not a broadcast */
		else if (i == LOCATION_FIELD_COUNTRY && country)
			field = country;
		gbinder_writer_append_string16(&w, field);
	}
	slot_send(s, REQ_SET_LOCATION_INFO, req, &w);
	g_message("%s: told the modem the country, %s", s->name, country ?: "not known");
}

/* Tells one slot whatever changed since it was last told. The order is the modem's: it
 * drops an address that arrives before the association. */
static void slot_report(struct slot *s)
{
	if (!s->client)
		return;

	if (!self.have_wifi) {
		if (s->sent.associated)
			slot_set_associated(s, FALSE);
		return;
	}

	if (!s->sent.enabled)
		slot_set_enabled(s, TRUE);

	if (!s->sent.associated || g_strcmp0(s->sent.ssid, self.ssid) ||
	    g_strcmp0(s->sent.bssid, self.bssid) || g_strcmp0(s->sent.mac, self.mac) ||
	    s->sent.mtu != self.mtu)
		slot_set_associated(s, TRUE);

	if (!s->sent.address_sent || g_strcmp0(s->sent.ipv4, self.ipv4) ||
	    g_strcmp0(s->sent.gateway, self.gateway) || g_strcmp0(s->sent.dns, self.dns) ||
	    s->sent.prefix != self.prefix)
		slot_set_address(s);

	/* A level of 0 dBm sits far above every threshold the modem has, so an unread one is
	 * better left unsaid: the modem then keeps the level of the association */
	if (self.have_signal && (!s->sent.signal_sent || s->sent.rssi != self.rssi ||
				 s->sent.snr != self.snr))
		slot_set_signal(s);
}

static void slots_report(void)
{
	if (self.monitor) {
		g_message("Wi-Fi %s: ssid %s, ap %s, own %s, %s/%u via %s, %u dns, mtu %u, %d dBm, snr %d,"
			  " %s, %u MHz", self.have_wifi ? "up" : "down", self.ssid ?: "-", self.bssid ?: "-",
			  self.mac ?: "-", self.ipv4 ?: "-", self.prefix, self.gateway ?: "-",
			  self.dns_count, self.mtu, self.rssi, self.snr, self.ipv6 ?: "no IPv6", self.freq);
		return;
	}
	/* A slot has a client of the radio extension on MediaTek only, cnd one on Qualcomm only */
	for (guint i = 0; self.slots && i < self.slots->len; i++)
		slot_report(g_ptr_array_index(self.slots, i));
	cne_report();
}

/*==========================================================================*
 * What the modem says back
 *==========================================================================*/

static const char *ril_error_name(gint32 error)
{
	switch (error) {
	case 1: return "RADIO_NOT_AVAILABLE";
	case 2: return "GENERIC_FAILURE";
	case 6: return "REQUEST_NOT_SUPPORTED";
	case 44: return "INVALID_ARGUMENTS";
	default: return "error";
	}
}

static const char *request_name(guint code)
{
	switch (code) {
	case REQ_SET_WIFI_ASSOCIATED: return "the association";
	case REQ_SET_WIFI_ENABLED: return "the Wi-Fi switch";
	case REQ_SET_WIFI_IP_ADDRESS: return "the address";
	case REQ_SET_WIFI_SIGNAL_LEVEL: return "the signal level";
	case REQ_SET_LOCATION_INFO: return "the location";
	default: return "a report";
	}
}

/* An answer arrives on the response channel, whose codes are its own: the modem answers
 * request 52 with code 7, and naming it after the request would name the wrong report */
static const char *response_name(guint code)
{
	switch (code) {
	case RESP_SET_WIFI_ASSOCIATED: return "the association";
	case RESP_SET_WIFI_ENABLED: return "the Wi-Fi switch";
	case RESP_SET_WIFI_IP_ADDRESS: return "the address";
	case RESP_SET_WIFI_SIGNAL_LEVEL: return "the signal level";
	case RESP_SET_LOCATION_INFO: return "the location";
	default: return "a report";
	}
}

/* Every answer is a RadioResponseInfo: non-null marker, parcelable size, type, serial, error */
static GBinderLocalReply *on_response(GBinderLocalObject *obj, GBinderRemoteRequest *req, guint code,
				      guint flags, int *status, void *user_data)
{
	struct slot *s = user_data;
	GBinderReader r;
	gint32 non_null = 0, size = 0, type = 0, serial = 0, error = -1;

	*status = GBINDER_STATUS_OK;
	gbinder_remote_request_init_reader(req, &r);
	if (!gbinder_reader_read_int32(&r, &non_null) || !gbinder_reader_read_int32(&r, &size) ||
	    !gbinder_reader_read_int32(&r, &type) || !gbinder_reader_read_int32(&r, &serial) ||
	    !gbinder_reader_read_int32(&r, &error)) {
		g_warning("%s: unreadable answer %u", s->name, code);
		return NULL;
	}
	if (error)
		g_warning("%s: the modem refused %s: %s (%d)", s->name, response_name(code),
			  ril_error_name(error), error);
	else
		g_debug("%s: answer %u serial %d ok", s->name, code, serial);
	return NULL;
}

static void slot_set_wifi_pdn(struct slot *s, gboolean up, const char *why)
{
	if (s->wifi_pdn_up == up)
		return;
	s->wifi_pdn_up = up;
	g_message("%s: calls %s Wi-Fi (%s)", s->name, up ? "now run over" : "no longer run over", why);
	voice_update();
}

/* Most indications are a RadioIndicationType and then a vector of ints, counted as AIDL
 * counts one. The first element of that vector carries the state, as the modem log of the
 * first call over Wi-Fi shows: onWifiPdnActivate came as type 1, count 2, then 1 and 0,
 * and on the way back as the same with 0 and 0. */
static GBinderLocalReply *on_indication(GBinderLocalObject *obj, GBinderRemoteRequest *req, guint code,
					guint flags, int *status, void *user_data)
{
	struct slot *s = user_data;
	GBinderReader r;
	gint32 type = 0, count = 0;
	gint32 v[4] = { 0, 0, 0, 0 };
	gint32 read = 0;

	*status = GBINDER_STATUS_OK;
	gbinder_remote_request_init_reader(req, &r);
	if (!gbinder_reader_read_int32(&r, &type))
		return NULL;

	/* The two indications of these that carry strings. Of the location request only the
	 * first is needed: the account id the answer has to name. */
	if (code == IND_WIFI_PDN_OOS) {
		slot_set_wifi_pdn(s, FALSE, "the Wi-Fi connection went out of service");
		return NULL;
	}
	if (code == IND_LOCATION_REQUEST) {
		g_autofree char *account = NULL;

		if (gbinder_reader_read_int32(&r, &count) && count > 0)
			account = gbinder_reader_read_string16(&r);
		if (account)
			slot_answer_location(s, account);
		else
			g_warning("%s: a location request without an account", s->name);
		return NULL;
	}

	if (!gbinder_reader_read_int32(&r, &count))
		return NULL;
	while (read < count && read < (gint32) G_N_ELEMENTS(v)) {
		if (!gbinder_reader_read_int32(&r, &v[read]))
			break;
		read++;
	}
	if (!read) {
		g_warning("%s: indication %u came without a value", s->name, code);
		return NULL;
	}

	switch (code) {
	case IND_WFC_PDN_STATE_CHANGED:
		/* 1 the tunnel carries the IMS, 2 it is being set up, 0 it is gone */
		slot_set_wifi_pdn(s, v[0] == 1, "the modem reported the state");
		break;
	case IND_WIFI_PDN_ACTIVATE:
		slot_set_wifi_pdn(s, v[0] == 1, v[0] == 1 ? "the modem activated the connection" :
				  "the modem deactivated the connection");
		break;
	case IND_WFC_PDN_ERROR:
		/* 2015 was the one that blocked this for weeks; it means the modem thinks the
		 * Wi-Fi is not ready, which is this daemon's job to prevent. Which element of
		 * this one carries the cause was never recorded, so all of them are printed. */
		g_warning("%s: the modem refused the hand-over to Wi-Fi (%d %d %d %d)", s->name,
			  v[0], v[1], v[2], v[3]);
		slot_set_wifi_pdn(s, FALSE, "the hand-over was refused");
		break;
	case IND_PDN_HANDOVER:
		g_debug("%s: hand-over %d %d %d %d", s->name, v[0], v[1], v[2], v[3]);
		break;
	default:
		g_debug("%s: indication %u", s->name, code);
		break;
	}
	return NULL;
}

/*==========================================================================*
 * Which network carries a call
 *==========================================================================*/

static const char *cellular_access(void)
{
	gboolean plain = FALSE;

	for (const char *const *path = ofono_paths; *path; path++) {
		g_autoptr(GVariant) netreg = ofono_properties(*path, OFONO_NETREG_IFACE);
		g_autoptr(GVariant) ims = NULL;
		g_autoptr(GVariant) tech = NULL;
		g_autoptr(GVariant) registered = NULL;
		const char *name;

		if (!netreg)
			continue;
		tech = g_variant_lookup_value(netreg, "Technology", G_VARIANT_TYPE_STRING);
		if (!tech)
			continue;
		name = g_variant_get_string(tech, NULL);
		ims = ofono_properties(*path, OFONO_IMS_IFACE);
		if (ims)
			registered = g_variant_lookup_value(ims, "Registered", G_VARIANT_TYPE_BOOLEAN);
		/* Without an IMS registration a call is a plain circuit-switched one. The other slot
		 * may still carry one, so this is only remembered, never returned from here: a phone
		 * with two SIMs has the data one registered on neither. */
		if (!registered || !g_variant_get_boolean(registered)) {
			if (g_strcmp0(name, "gsm") == 0 || g_strcmp0(name, "edge") == 0)
				plain = TRUE;
			continue;
		}
		if (g_strcmp0(name, "nr") == 0)
			return "nr";
		if (g_strcmp0(name, "lte") == 0)
			return "lte";
	}
	return plain ? "gsm" : "";
}

static gboolean ofono_ims_registered(guint index)
{
	g_autoptr(GVariant) ims = ofono_properties(ofono_paths[index], OFONO_IMS_IFACE);
	g_autoptr(GVariant) registered = NULL;

	if (ims)
		registered = g_variant_lookup_value(ims, "Registered", G_VARIANT_TYPE_BOOLEAN);
	return registered && g_variant_get_boolean(registered);
}

static void voice_update(void)
{
	const char *access = "";
	g_autoptr(GError) error = NULL;

	for (guint i = 0; self.slots && i < self.slots->len && !*access; i++) {
		struct slot *s = g_ptr_array_index(self.slots, i);

		/* On Qualcomm the IWLAN data service says the Wi-Fi can carry IMS and that IMS
		 * prefers it; that IMS is registered at all, and calls can be made, says oFono */
		if (s->wifi_pdn_up && (self.backend != BACKEND_QTI || ofono_ims_registered(s->index)))
			access = "wifi";
	}
	if (!*access)
		access = cellular_access();
	if (g_strcmp0(self.access, access) == 0)
		return;

	g_free(self.access);
	self.access = g_strdup(access);
	if (!self.bus || !self.voice_reg_id)
		return;

	GVariantBuilder props;
	g_variant_builder_init(&props, G_VARIANT_TYPE("a{sv}"));
	g_variant_builder_add(&props, "{sv}", "Access", g_variant_new_string(self.access));
	if (!g_dbus_connection_emit_signal(self.bus, NULL, VOICE_PATH, PROPERTIES_IFACE,
					   "PropertiesChanged",
					   g_variant_new("(sa{sv}as)", VOICE_IFACE, &props, NULL),
					   &error))
		g_debug("Could not announce the network of a call: %s", error->message);
}

/* The phone changes networks and oFono may start after this daemon, so the cellular half of
 * Access is read again whenever oFono says one of the two values behind it changed. It says
 * so as PropertyChanged(name, value), and the signal strength comes the same way, often. */
static void on_ofono_changed(GDBusConnection *bus, const char *sender, const char *path,
			     const char *iface, const char *signal, GVariant *params, gpointer data)
{
	const char *name = NULL;

	g_variant_get_child(params, 0, "&s", &name);
	/* cnd is told the country with the Wi-Fi */
	if (g_strcmp0(name, "MobileCountryCode") == 0) {
		country_update();
		cne_report();
		return;
	}
	if (g_strcmp0(name, "Technology") && g_strcmp0(name, "Registered"))
		return;
	voice_update();
}

static void on_ofono_appeared(GDBusConnection *bus, const char *name, const char *owner, gpointer data)
{
	country_update();
	cne_report();
	voice_update();
}

/* Without oFono nothing carries a call, and the call screen should not claim otherwise */
static void on_ofono_vanished(GDBusConnection *bus, const char *name, gpointer data)
{
	voice_update();
}

static GVariant *voice_get_property(GDBusConnection *bus, const char *sender, const char *path,
				    const char *iface, const char *name, GError **error, gpointer data)
{
	if (g_strcmp0(name, "Access") == 0)
		return g_variant_new_string(self.access ?: "");
	g_set_error(error, G_DBUS_ERROR, G_DBUS_ERROR_UNKNOWN_PROPERTY, "No property %s", name);
	return NULL;
}

static const GDBusInterfaceVTable voice_vtable = {
	.method_call = NULL,
	.get_property = voice_get_property,
	.set_property = NULL,
};

static const char voice_introspection[] =
	"<node>"
	"  <interface name='" VOICE_IFACE "'>"
	/* "wifi", "nr", "lte", "gsm", or empty while no network carries calls */
	"    <property name='Access' type='s' access='read'/>"
	"  </interface>"
	"</node>";

/* Nobody else may own the name (the bus policy gives it to root alone), so this is the case
 * that should never happen: better a restart than a service nobody can read */
static void on_voice_name_lost(GDBusConnection *bus, const char *name, gpointer data)
{
	g_warning("Lost the bus name %s", name);
	g_main_loop_quit(self.loop);
}

static void voice_publish(void)
{
	g_autoptr(GError) error = NULL;
	/* The description is ours and does not change, so it parses */
	g_autoptr(GDBusNodeInfo) node = g_dbus_node_info_new_for_xml(voice_introspection, NULL);

	self.voice_reg_id = g_dbus_connection_register_object(self.bus, VOICE_PATH, node->interfaces[0],
							      &voice_vtable, NULL, NULL, &error);
	if (!self.voice_reg_id) {
		g_warning("Could not offer %s: %s", VOICE_PATH, error->message);
		return;
	}
	self.voice_owner_id = g_bus_own_name_on_connection(self.bus, VOICE_SERVICE,
							   G_BUS_NAME_OWNER_FLAGS_NONE, NULL,
							   on_voice_name_lost, NULL, NULL);
}

/*==========================================================================*
 * Following NetworkManager
 *==========================================================================*/

static void device_follow(const char *path);

static void on_ip_changed(GDBusConnection *bus, const char *sender, const char *path,
			  const char *iface, const char *signal, GVariant *params, gpointer data)
{
	wifi_read();
	slots_report();
	voice_update();
}

static guint ip_subscribe(guint id, const char *path)
{
	if (id)
		g_dbus_connection_signal_unsubscribe(self.bus, id);
	if (!path || g_strcmp0(path, "/") == 0)
		return 0;
	return g_dbus_connection_signal_subscribe(self.bus, NM_SERVICE, PROPERTIES_IFACE, "PropertiesChanged",
						  path, NULL, G_DBUS_SIGNAL_FLAGS_NONE, on_ip_changed,
						  NULL, NULL);
}

/* NM swaps these objects out on a renewal, so the paths are re-read every time */
static void ip_follow(void)
{
	self.ip4_signal_id = ip_subscribe(self.ip4_signal_id, self.ip4_path);
	self.ip6_signal_id = ip_subscribe(self.ip6_signal_id, self.ip6_path);
}

static void on_device_changed(GDBusConnection *bus, const char *sender, const char *path,
			      const char *iface, const char *signal, GVariant *params, gpointer data)
{
	g_autofree char *was_ip4 = g_strdup(self.ip4_path);
	g_autofree char *was_ip6 = g_strdup(self.ip6_path);

	wifi_read();
	if (g_strcmp0(was_ip4, self.ip4_path) || g_strcmp0(was_ip6, self.ip6_path))
		ip_follow();
	slots_report();
	voice_update();
}

static void device_follow(const char *path)
{
	if (self.device_signal_id) {
		g_dbus_connection_signal_unsubscribe(self.bus, self.device_signal_id);
		self.device_signal_id = 0;
	}
	g_free(self.device_path);
	self.device_path = g_strdup(path);
	if (!path)
		return;
	self.device_signal_id = g_dbus_connection_signal_subscribe(self.bus, NM_SERVICE, PROPERTIES_IFACE,
								   "PropertiesChanged", path, NULL,
								   G_DBUS_SIGNAL_FLAGS_NONE,
								   on_device_changed, NULL, NULL);
}

/* The hotspot runs on ap0 next to wlan0, and NM may list it first. ap0 is in station mode
 * while the hotspot is down, so the mode alone does not tell them apart: of the devices in
 * station mode the activated one wins, and without one the first is kept and watched. */
static void device_lookup(void)
{
	g_autoptr(GVariant) devices = prop_get(NM_SERVICE, NM_PATH, NM_IFACE, "Devices");
	g_autofree char *was_device = g_strdup(self.device_path);
	g_autofree char *was_ifname = g_strdup(self.ifname);
	g_autofree char *found = NULL;
	gsize n = 0;
	/* Whether the journal already names the device, so the first look is written down too */
	static gboolean said;

	g_clear_pointer(&self.ifname, g_free);
	if (devices && g_variant_is_of_type(devices, G_VARIANT_TYPE_OBJECT_PATH_ARRAY))
		n = g_variant_n_children(devices);
	for (gsize i = 0; i < n; i++) {
		const char *path = NULL;
		g_autoptr(GVariant) child = g_variant_get_child_value(devices, i);
		g_autofree char *ifname = NULL;
		gboolean activated;

		path = g_variant_get_string(child, NULL);
		if (prop_get_uint(NM_SERVICE, path, NM_WIRELESS_IFACE, "Mode", 0) != NM_802_11_MODE_INFRA)
			continue;
		ifname = prop_get_string(NM_SERVICE, path, NM_DEVICE_IFACE, "Interface");
		if (!ifname)
			continue;
		activated = prop_get_uint(NM_SERVICE, path, NM_DEVICE_IFACE, "State", 0) ==
			    NM_DEVICE_STATE_ACTIVATED;
		if (!activated && found)
			continue;
		g_free(self.ifname);
		self.ifname = g_steal_pointer(&ifname);
		g_free(found);
		found = g_strdup(path);
		if (activated)
			break;
	}

	/* NetworkManager announces every property of its own, several times a minute, and this
	 * runs on each of them: following the same device again would drop the subscription and
	 * take it anew, and say so in the journal every time. */
	if (g_strcmp0(was_device, found))
		device_follow(found);
	if (g_strcmp0(was_ifname, self.ifname) || !said) {
		said = TRUE;
		if (self.ifname)
			g_message("Reporting %s to the modem", self.ifname);
		else
			g_message("No Wi-Fi device to report yet");
	}
	if (g_strcmp0(was_ifname, self.ifname) || !self.wpa_path)
		wpa_path_lookup();
}

static void on_nm_devices_changed(GDBusConnection *bus, const char *sender, const char *path,
				  const char *iface, const char *signal, GVariant *params, gpointer data)
{
	g_autofree char *was = g_strdup(self.device_path);

	device_lookup();
	if (g_strcmp0(was, self.device_path)) {
		wifi_read();
		ip_follow();
		slots_report();
		voice_update();
	}
}

static void on_nm_appeared(GDBusConnection *bus, const char *name, const char *owner, gpointer data)
{
	g_message("NetworkManager is there");
	self.wifi_known = TRUE;
	device_lookup();
	wifi_read();
	ip_follow();
	slots_report();
	voice_update();
}

static void on_nm_vanished(GDBusConnection *bus, const char *name, gpointer data)
{
	g_warning("NetworkManager gone; the modem is told the Wi-Fi is away");
	self.wifi_known = TRUE;
	device_follow(NULL);
	wifi_clear();
	ip_follow();
	slots_report();
	voice_update();
}

/*==========================================================================*
 * The radio extension
 *==========================================================================*/

static gboolean slots_connect(gpointer data);

static void slot_disconnect(struct slot *s)
{
	if (s->remote && s->death_id)
		gbinder_remote_object_remove_handler(s->remote, s->death_id);
	s->death_id = 0;
	g_clear_pointer(&s->client, gbinder_client_unref);
	g_clear_pointer(&s->remote, gbinder_remote_object_unref);
	g_clear_pointer(&s->response, gbinder_local_object_unref);
	g_clear_pointer(&s->indication, gbinder_local_object_unref);
	report_clear(&s->sent);
	s->wifi_pdn_up = FALSE;
}

static void on_slot_died(GBinderRemoteObject *obj, void *user_data)
{
	struct slot *s = user_data;

	g_warning("%s: radio extension gone, waiting for it", s->name);
	slot_disconnect(s);
	voice_update();
	if (!self.retry_timer)
		self.retry_timer = g_timeout_add_seconds(2, slots_connect, NULL);
}

/* Registering takes a reply, so this one transaction is not oneway. Both vendors register a
 * response and an indication object this way. */
static int callbacks_register(GBinderClient *client, guint code, GBinderLocalObject *response,
			      GBinderLocalObject *indication)
{
	GBinderWriter w;
	GBinderLocalRequest *req = gbinder_client_new_request2(client, code);
	GBinderRemoteReply *reply;
	int status = 0;

	gbinder_local_request_init_writer(req, &w);
	gbinder_writer_append_local_object(&w, response);
	gbinder_writer_append_local_object(&w, indication);
	reply = gbinder_client_transact_sync_reply(client, code, req, &status);
	gbinder_local_request_unref(req);
	if (reply)
		gbinder_remote_reply_unref(reply);
	return status;
}

static gboolean slot_connect(struct slot *s)
{
	int status = 0;
	g_autofree char *fqname = g_strconcat(IMS_IFACE, "/", s->name, NULL);
	GBinderRemoteObject *remote = gbinder_servicemanager_get_service_sync(self.sm, fqname, &status);

	if (!remote)
		return FALSE;
	s->remote = gbinder_remote_object_ref(remote);
	s->death_id = gbinder_remote_object_add_death_handler(s->remote, on_slot_died, s);
	s->client = gbinder_client_new(s->remote, IMS_IFACE);
	s->response = gbinder_servicemanager_new_local_object(self.sm, MWI_RESPONSE_IFACE, on_response, s);
	s->indication = gbinder_servicemanager_new_local_object(self.sm, MWI_INDICATION_IFACE, on_indication, s);
	/* Vendor HALs only accept callbacks with vendor stability */
	gbinder_local_object_set_stability(s->response, GBINDER_STABILITY_VENDOR);
	gbinder_local_object_set_stability(s->indication, GBINDER_STABILITY_VENDOR);

	status = callbacks_register(s->client, REQ_SET_RESPONSE_FUNCTIONS_MWI, s->response, s->indication);
	if (status != GBINDER_STATUS_OK) {
		g_warning("%s: the Wi-Fi calling channel refused us (%d)", s->name, status);
		slot_disconnect(s);
		return FALSE;
	}
	self.backend = BACKEND_MTK;
	g_message("%s: connected to the radio extension", s->name);
	slot_report(s);
	return TRUE;
}

static gboolean mtk_connect(void)
{
	gboolean complete = TRUE;

	for (guint i = 0; i < self.slots->len; i++) {
		struct slot *s = g_ptr_array_index(self.slots, i);

		if (!s->client && !slot_connect(s))
			complete = FALSE;
	}
	return complete;
}

/*==========================================================================*
 * Qualcomm: the Connectivity Engine
 *==========================================================================*/

static const char *cne_request_name(guint code)
{
	switch (code) {
	case CNE_NOTIFY_WLAN_UP: return "the Wi-Fi's connectivity";
	case CNE_REG_CALLBACK: return "its callback";
	case CNE_DEFAULT_NETWORK: return "the default network";
	case CNE_NET_REQUEST_RESULT: return "the answer to a network request";
	default: return "the Wi-Fi status";
	}
}

/* Oneway, but sent synchronously, for the same reason as the modem's reports */
static void cne_send(guint code, GBinderLocalRequest *req)
{
	int status = gbinder_client_transact_sync_oneway(self.cne.client, code, req);

	if (status != GBINDER_STATUS_OK)
		g_warning("cnd: could not send %s (%d)", cne_request_name(code), status);
	gbinder_local_request_unref(req);
}

/* CneApp's RatInfo: the type, subtype and state of a network, its addresses and the interface
 * of each, whether Android validated it, its handle and the slot */
static void cne_append_rat_info(GBinderWriter *w, gint32 type, gint32 subtype, gint32 state,
				const char *ipv4, const char *ipv6, gboolean validated, gint64 handle,
				gint32 slot)
{
	GBinderWriter p;
	const char *ifname = self.ifname ?: WIFI_IFNAME_FALLBACK;

	gbinder_writer_start_parcelable(w, &p);
	gbinder_writer_append_int32(&p, type);
	gbinder_writer_append_int32(&p, subtype);
	gbinder_writer_append_int32(&p, state);
	gbinder_writer_append_string16(&p, ipv4 ?: "");
	gbinder_writer_append_string16(&p, ipv6 ?: "");
	gbinder_writer_append_string16(&p, ipv4 ? ifname : "");
	gbinder_writer_append_string16(&p, ipv6 ? ifname : "");
	gbinder_writer_append_bool(&p, validated);
	gbinder_writer_append_int64(&p, handle);
	gbinder_writer_append_int32(&p, slot);
	gbinder_writer_finish_parcelable(&p);
}

/* CneApp's bands: 2.4, 5 and 6 GHz */
static gint32 wifi_band(guint freq)
{
	if (freq >= 5925)
		return 2;
	return freq >= 4900 ? 1 : 0;
}

/* sendDefaultNwMsg(DefaultNetwork): which network the phone's own traffic takes */
static void cne_send_default_network(gint32 network)
{
	GBinderWriter w, p;
	GBinderLocalRequest *req = gbinder_client_new_request2(self.cne.client, CNE_DEFAULT_NETWORK);

	gbinder_local_request_init_writer(req, &w);
	gbinder_writer_start_parcelable(&w, &p);
	gbinder_writer_append_int32(&p, network);
	gbinder_writer_finish_parcelable(&p);
	cne_send(CNE_DEFAULT_NETWORK, req);
}

/* notifyWlanConnectivityUp(WlanConnectionInfo): the address families of the Wi-Fi, and that it
 * reaches the internet. Android says so once it validated the network; NetworkManager has no
 * such word for a device, and a Wi-Fi that does not reach the operator's ePDG costs the modem a
 * failed attempt, after which it stays on the mobile network. */
static void cne_send_wlan_up(gint32 family)
{
	GBinderWriter w, p;
	GBinderLocalRequest *req = gbinder_client_new_request2(self.cne.client, CNE_NOTIFY_WLAN_UP);

	gbinder_local_request_init_writer(req, &w);
	gbinder_writer_start_parcelable(&w, &p);
	gbinder_writer_append_int32(&p, family);
	gbinder_writer_append_bool(&p, TRUE);
	gbinder_writer_finish_parcelable(&p);
	cne_send(CNE_NOTIFY_WLAN_UP, req);
}

/* sendWifiStatus(WlanInfo, timestamp): the network, its band, the switch, the level, its name,
 * the router, four name servers and the country */
static void cne_send_wifi_status(gboolean up, int rssi)
{
	GBinderWriter w, p;
	GBinderLocalRequest *req = gbinder_client_new_request2(self.cne.client, CNE_WIFI_STATUS);
	guint servers = up && self.nameservers ? g_strv_length(self.nameservers) : 0;
	/* When it was measured, in milliseconds, as CneApp writes it */
	g_autofree char *stamp = g_strdup_printf("%" G_GINT64_FORMAT, g_get_real_time() / 1000);
	g_autofree char *ssid = ssid_for_modem(self.ssid);

	gbinder_local_request_init_writer(req, &w);
	gbinder_writer_start_parcelable(&w, &p);
	cne_append_rat_info(&p, CNE_NET_WLAN, CNE_SUBTYPE_WLAN, up ? CNE_STATE_CONNECTED : CNE_STATE_DISCONNECTED,
			    up ? self.ipv4 : NULL, up ? self.ipv6 : NULL, up, CNE_WIFI_HANDLE, 0);
	gbinder_writer_append_int32(&p, up ? wifi_band(self.freq) : 0);
	/* A Wi-Fi that is switched off is simply not connected */
	gbinder_writer_append_int32(&p, CNE_SWITCH_ON);
	gbinder_writer_append_int32(&p, rssi);
	gbinder_writer_append_string16(&p, up ? ssid : "");
	gbinder_writer_append_string16(&p, up ? mac_for_modem(self.bssid) : "");
	gbinder_writer_append_int32(&p, CNE_DNS_SERVERS);
	for (guint i = 0; i < CNE_DNS_SERVERS; i++)
		gbinder_writer_append_string16(&p, i < servers ? self.nameservers[i] : "0.0.0.0");
	gbinder_writer_append_string16(&p, self.country ?: "");
	gbinder_writer_finish_parcelable(&p);
	gbinder_writer_append_string16(&w, stamp);
	cne_send(CNE_WIFI_STATUS, req);
}

/* Tells cnd whatever changed since it was last told: the default network and the connectivity
 * when the Wi-Fi comes, its status on every change, the mobile network when it goes. The order
 * is CneApp's. */
static void cne_report(void)
{
	gboolean up;
	int rssi;
	gint32 family = 0;
	g_autofree char *servers = NULL;
	g_autofree char *status = NULL;

	/* A Wi-Fi not read yet is no Wi-Fi gone: cnd told so at a start takes IMS off the Wi-Fi for
	 * two minutes, even when the Wi-Fi is up and reported a moment later */
	if (!self.cne.client || !self.wifi_known)
		return;
	/* cnd weighs the Wi-Fi by its level, so it hears of none before a level was measured; a
	 * poll that failed leaves it the level it was told last */
	up = self.have_wifi && (self.have_signal || self.cne.up);
	rssi = self.have_signal ? self.rssi : self.cne.rssi;
	if (up) {
		family = (self.ipv4 ? CNE_FAMILY_V4 : 0) | (self.ipv6 ? CNE_FAMILY_V6 : 0);
		servers = self.nameservers ? g_strjoinv(",", self.nameservers) : g_strdup("");
		status = g_strdup_printf("up %s %s %s %s %s %d %u %s %s", self.ifname ?: "", self.ipv4,
					 self.ipv6 ?: "", self.ssid, self.bssid ?: "", rssi, self.freq, servers,
					 self.country ?: "");
	} else {
		status = g_strdup_printf("down %s", self.country ?: "");
	}
	if (self.cne.sent && g_strcmp0(status, self.cne.status) == 0)
		return;

	if (up) {
		if (!self.cne.sent || !self.cne.up)
			cne_send_default_network(CNE_NET_WLAN);
		if (!self.cne.sent || !self.cne.up || family != self.cne.family)
			cne_send_wlan_up(family);
		cne_send_wifi_status(TRUE, rssi);
	} else {
		cne_send_default_network(CNE_NET_WWAN);
		cne_send_wifi_status(FALSE, CNE_RSSI_NONE);
	}
	if (!self.cne.sent || up != self.cne.up)
		g_message("cnd: told %s", up ? "the Wi-Fi is there" : "there is no Wi-Fi");
	self.cne.sent = TRUE;
	self.cne.up = up;
	self.cne.family = family;
	self.cne.rssi = rssi;
	g_free(self.cne.status);
	self.cne.status = g_steal_pointer(&status);
}

/* The country cnd is told with the Wi-Fi: that of the first slot on a mobile network. A phone
 * that loses its network is still in the same country, so the last one known is kept. */
static void country_update(void)
{
	const char *country = NULL;

	if (self.backend != BACKEND_QTI)
		return;
	for (guint i = 0; !country && i < self.slots->len; i++)
		country = slot_country(g_ptr_array_index(self.slots, i));
	if (!country)
		return;
	g_free(self.country);
	self.country = g_strdup(country);
}

/* requestNetwork(enable, NetRequestInfo{type, slot}): Android's framework would bring up a
 * network of that type on that SIM and say so. Here the modem brings up its own and the
 * framework has nothing to add, so the answer is that it is there: without one IMS waits for
 * it, two minutes at a time, and then starts over. */
static void cne_network_request(GBinderReader *r)
{
	GBinderReader p;
	GBinderWriter w;
	GBinderLocalRequest *req;
	gboolean non_null = FALSE, readable;
	gint32 enable = 0, type = 0, slot = 0;

	if (!gbinder_reader_read_int32(r, &enable) || !gbinder_reader_start_parcelable(r, &p, &non_null)) {
		g_warning("cnd: a network request that cannot be read");
		return;
	}
	readable = non_null && gbinder_reader_read_int32(&p, &type) && gbinder_reader_read_int32(&p, &slot);
	gbinder_reader_finish_parcelable(&p);
	if (!readable) {
		g_warning("cnd: a network request that names no network");
		return;
	}
	if (!enable) {
		g_message("cnd: network %d of slot %d no longer needed", type, slot);
		return;
	}
	req = gbinder_client_new_request2(self.cne.client, CNE_NET_REQUEST_RESULT);
	gbinder_local_request_init_writer(req, &w);
	cne_append_rat_info(&w, type, 0, CNE_STATE_CONNECTED, NULL, NULL, FALSE, 0, slot);
	gbinder_writer_append_int32(&w, CNE_NET_REQUEST_SUCCESS);
	cne_send(CNE_NET_REQUEST_RESULT, req);
	g_message("cnd: network %d of slot %d is up as far as Android goes", type, slot);
}

static GBinderLocalReply *on_cne_callback(GBinderLocalObject *obj, GBinderRemoteRequest *req, guint code,
					  guint flags, int *status, void *user_data)
{
	GBinderReader r;
	GBinderLocalReply *reply;

	*status = GBINDER_STATUS_OK;
	gbinder_remote_request_init_reader(req, &r);
	switch (code) {
	case CNE_CB_REQUEST_NETWORK:
		cne_network_request(&r);
		break;
	case CNE_CB_COUNTRY_REFRESH:
		/* It asks after every start of the radio: the status goes out again, whether
		 * anything changed or not */
		country_update();
		g_clear_pointer(&self.cne.status, g_free);
		cne_report();
		break;
	case CNE_CB_NAT_KEEPALIVE:
		/* Android would have the Wi-Fi chip keep the tunnel's NAT mapping alive while the
		 * phone sleeps; here the modem sends the keepalives itself */
		g_debug("cnd: asked for keepalives of the tunnel");
		break;
	default:
		g_debug("cnd: callback %u", code);
		break;
	}
	if (flags & GBINDER_TX_FLAG_ONEWAY)
		return NULL;
	/* An AIDL reply starts with the exception: none */
	reply = gbinder_local_object_new_reply(obj);
	gbinder_local_reply_append_int32(reply, 0);
	return reply;
}

static void cne_disconnect(void)
{
	if (self.cne.remote && self.cne.death_id)
		gbinder_remote_object_remove_handler(self.cne.remote, self.cne.death_id);
	self.cne.death_id = 0;
	g_clear_pointer(&self.cne.client, gbinder_client_unref);
	g_clear_pointer(&self.cne.remote, gbinder_remote_object_unref);
	g_clear_pointer(&self.cne.callback, gbinder_local_object_unref);
	g_clear_pointer(&self.cne.status, g_free);
	self.cne.sent = FALSE;
	self.cne.up = FALSE;
	self.cne.family = 0;
}

static void on_cne_died(GBinderRemoteObject *obj, void *user_data)
{
	g_warning("cnd gone, waiting for it");
	cne_disconnect();
	if (!self.retry_timer)
		self.retry_timer = g_timeout_add_seconds(2, slots_connect, NULL);
}

/* createCneIService(callback, inout Result) hands out cnd's interface for that callback, which
 * is then registered on the interface itself as well, as CneApp does */
static gboolean cne_connect(void)
{
	int status = 0;
	GBinderRemoteObject *factory = gbinder_servicemanager_get_service_sync(self.sm, QTI_FACTORY_NAME, &status);
	GBinderClient *client;
	GBinderLocalRequest *req;
	GBinderRemoteReply *reply;
	GBinderWriter w, p;
	GBinderReader r;
	gint32 exception = -1;

	if (!factory)
		return FALSE;
	self.cne.callback = gbinder_servicemanager_new_local_object(self.sm, CNE_CALLBACK_IFACE, on_cne_callback, NULL);
	gbinder_local_object_set_stability(self.cne.callback, GBINDER_STABILITY_VENDOR);
	client = gbinder_client_new(factory, QTI_FACTORY_IFACE);
	req = gbinder_client_new_request2(client, FACTORY_CREATE_CNE);
	gbinder_local_request_init_writer(req, &w);
	gbinder_writer_append_local_object(&w, self.cne.callback);
	gbinder_writer_start_parcelable(&w, &p);
	gbinder_writer_append_int32(&p, 0);
	gbinder_writer_finish_parcelable(&p);
	reply = gbinder_client_transact_sync_reply(client, FACTORY_CREATE_CNE, req, &status);
	gbinder_local_request_unref(req);
	if (reply && status == GBINDER_STATUS_OK) {
		gbinder_remote_reply_init_reader(reply, &r);
		if (gbinder_reader_read_int32(&r, &exception) && !exception)
			self.cne.remote = gbinder_reader_read_object(&r);
	}
	if (reply)
		gbinder_remote_reply_unref(reply);
	gbinder_client_unref(client);
	if (!self.cne.remote) {
		g_warning("cnd handed out no interface (%d, exception %d)", status, exception);
		cne_disconnect();
		return FALSE;
	}
	self.cne.death_id = gbinder_remote_object_add_death_handler(self.cne.remote, on_cne_died, NULL);
	self.cne.client = gbinder_client_new(self.cne.remote, CNE_IFACE);
	req = gbinder_client_new_request2(self.cne.client, CNE_REG_CALLBACK);
	gbinder_local_request_init_writer(req, &w);
	gbinder_writer_append_local_object(&w, self.cne.callback);
	cne_send(CNE_REG_CALLBACK, req);

	self.backend = BACKEND_QTI;
	g_message("Connected to cnd");
	country_update();
	cne_report();
	return TRUE;
}

/*==========================================================================*
 * Qualcomm: the IWLAN data service of each slot
 *==========================================================================*/

static gboolean reg_state_registered(gint32 state)
{
	return state == REG_STATE_HOME || state == REG_STATE_ROAMING;
}

static const char *access_network_name(gint32 network)
{
	switch (network) {
	case ACCESS_NETWORK_IWLAN: return "Wi-Fi";
	case ACCESS_NETWORK_EUTRAN: return "LTE";
	case ACCESS_NETWORK_NGRAN: return "5G";
	case 0: return "no network";
	default: return "another network";
	}
}

static void iwlan_ask(struct slot *s, guint code)
{
	GBinderWriter w;
	GBinderLocalRequest *req = gbinder_client_new_request2(s->iwlan_client, code);
	int status;

	gbinder_local_request_init_writer(req, &w);
	gbinder_writer_append_int32(&w, ++s->serial);
	status = gbinder_client_transact_sync_oneway(s->iwlan_client, code, req);
	if (status != GBINDER_STATUS_OK)
		g_warning("%s: could not ask the IWLAN data service for %s (%d)", s->name,
			  code == IWLAN_GET_REG_STATE ? "its registration" : "the networks IMS may use", status);
	gbinder_local_request_unref(req);
}

/* The Wi-Fi carries calls once IWLAN is registered and IMS prefers it */
static void iwlan_update(struct slot *s)
{
	gboolean registered = reg_state_registered(s->iwlan_reg_state);
	const char *why = "IWLAN is registered and IMS prefers it";

	if (!registered)
		why = "IWLAN is not registered";
	else if (s->ims_access != ACCESS_NETWORK_IWLAN)
		why = "IMS prefers another network";
	slot_set_wifi_pdn(s, registered && s->ims_access == ACCESS_NETWORK_IWLAN, why);
}

/* Two ints in a parcelable of their own: IWlanResponseInfo (serial and error) and
 * IWlanDataRegStateResult (state and the reason it was denied) */
static gboolean iwlan_read_pair(GBinderReader *r, gint32 *a, gint32 *b)
{
	GBinderReader p;
	gboolean non_null = FALSE, readable;

	if (!gbinder_reader_start_parcelable(r, &p, &non_null))
		return FALSE;
	readable = non_null && gbinder_reader_read_int32(&p, a) && gbinder_reader_read_int32(&p, b);
	gbinder_reader_finish_parcelable(&p);
	return readable;
}

/* QualifiedNetworks[]: for each APN type the access networks it may use, the preferred first.
 * Only IMS matters here, and an indication carries only the types whose list changed. */
static void iwlan_read_qualified(struct slot *s, GBinderReader *r)
{
	gint32 n = 0;

	if (!gbinder_reader_read_int32(r, &n))
		return;
	for (gint32 i = 0; i < n; i++) {
		GBinderReader p;
		gboolean non_null = FALSE;
		gint32 type = 0, count = 0, first = 0;

		if (!gbinder_reader_start_parcelable(r, &p, &non_null))
			break;
		if (non_null && gbinder_reader_read_int32(&p, &type) && type == APN_TYPE_IMS &&
		    gbinder_reader_read_int32(&p, &count)) {
			if (count < 1 || !gbinder_reader_read_int32(&p, &first))
				first = 0;
			if (first != s->ims_access)
				g_message("%s: IMS prefers %s", s->name, access_network_name(first));
			s->ims_access = first;
		}
		gbinder_reader_finish_parcelable(&p);
	}
	iwlan_update(s);
}

static void iwlan_set_reg_state(struct slot *s, gint32 state)
{
	if (state != s->iwlan_reg_state)
		g_message("%s: IWLAN %s (%d)", s->name, reg_state_registered(state) ? "registered" : "not registered",
			  state);
	s->iwlan_reg_state = state;
	iwlan_update(s);
}

static GBinderLocalReply *on_iwlan_response(GBinderLocalObject *obj, GBinderRemoteRequest *req, guint code,
					    guint flags, int *status, void *user_data)
{
	struct slot *s = user_data;
	GBinderReader r;
	gint32 serial = 0, error = 0, state = 0, reason = 0;

	*status = GBINDER_STATUS_OK;
	/* Nothing else is asked */
	if (code != IWLAN_RESP_REG_STATE && code != IWLAN_RESP_QUALIFIED_NETWORKS)
		return NULL;
	gbinder_remote_request_init_reader(req, &r);
	if (!iwlan_read_pair(&r, &serial, &error)) {
		g_warning("%s: unreadable answer %u of the IWLAN data service", s->name, code);
		return NULL;
	}
	if (error) {
		g_warning("%s: the IWLAN data service refused %s (%d)", s->name,
			  code == IWLAN_RESP_REG_STATE ? "its registration" : "the networks IMS may use", error);
		return NULL;
	}
	if (code == IWLAN_RESP_QUALIFIED_NETWORKS)
		iwlan_read_qualified(s, &r);
	else if (iwlan_read_pair(&r, &state, &reason))
		iwlan_set_reg_state(s, state);
	else
		g_warning("%s: a registration of the IWLAN data service that cannot be read", s->name);
	return NULL;
}

static GBinderLocalReply *on_iwlan_indication(GBinderLocalObject *obj, GBinderRemoteRequest *req, guint code,
					      guint flags, int *status, void *user_data)
{
	struct slot *s = user_data;
	GBinderReader r;

	*status = GBINDER_STATUS_OK;
	gbinder_remote_request_init_reader(req, &r);
	switch (code) {
	case IWLAN_IND_REG_STATE_CHANGED:
		/* It says only that the registration changed, not how */
		iwlan_ask(s, IWLAN_GET_REG_STATE);
		break;
	case IWLAN_IND_QUALIFIED_NETWORKS:
		iwlan_read_qualified(s, &r);
		break;
	default:
		g_debug("%s: IWLAN indication %u", s->name, code);
		break;
	}
	return NULL;
}

static void iwlan_disconnect(struct slot *s)
{
	if (s->iwlan_remote && s->iwlan_death_id)
		gbinder_remote_object_remove_handler(s->iwlan_remote, s->iwlan_death_id);
	s->iwlan_death_id = 0;
	g_clear_pointer(&s->iwlan_client, gbinder_client_unref);
	g_clear_pointer(&s->iwlan_remote, gbinder_remote_object_unref);
	g_clear_pointer(&s->iwlan_response, gbinder_local_object_unref);
	g_clear_pointer(&s->iwlan_indication, gbinder_local_object_unref);
	s->iwlan_reg_state = 0;
	s->ims_access = 0;
	s->wifi_pdn_up = FALSE;
}

static void on_iwlan_died(GBinderRemoteObject *obj, void *user_data)
{
	struct slot *s = user_data;

	g_warning("%s: IWLAN data service gone, waiting for it", s->name);
	iwlan_disconnect(s);
	voice_update();
	if (!self.retry_timer)
		self.retry_timer = g_timeout_add_seconds(2, slots_connect, NULL);
}

/* Nobody else registers with it here, as Android's IWLAN data service would; without that the
 * modem hands nothing over to the Wi-Fi, however well cnd knows it */
static gboolean iwlan_connect(struct slot *s)
{
	int status = 0;
	g_autofree char *fqname = g_strconcat(IWLAN_IFACE, "/", s->name, NULL);
	GBinderRemoteObject *remote = gbinder_servicemanager_get_service_sync(self.sm, fqname, &status);

	if (!remote)
		return FALSE;
	s->iwlan_remote = gbinder_remote_object_ref(remote);
	s->iwlan_death_id = gbinder_remote_object_add_death_handler(s->iwlan_remote, on_iwlan_died, s);
	s->iwlan_client = gbinder_client_new(s->iwlan_remote, IWLAN_IFACE);
	s->iwlan_response = gbinder_servicemanager_new_local_object(self.sm, IWLAN_RESPONSE_IFACE,
								    on_iwlan_response, s);
	s->iwlan_indication = gbinder_servicemanager_new_local_object(self.sm, IWLAN_INDICATION_IFACE,
								      on_iwlan_indication, s);
	gbinder_local_object_set_stability(s->iwlan_response, GBINDER_STABILITY_VENDOR);
	gbinder_local_object_set_stability(s->iwlan_indication, GBINDER_STABILITY_VENDOR);

	status = callbacks_register(s->iwlan_client, IWLAN_SET_RESPONSE_FUNCTIONS, s->iwlan_response,
				    s->iwlan_indication);
	if (status != GBINDER_STATUS_OK) {
		g_warning("%s: the IWLAN data service refused us (%d)", s->name, status);
		iwlan_disconnect(s);
		return FALSE;
	}
	self.backend = BACKEND_QTI;
	g_message("%s: connected to the IWLAN data service", s->name);
	iwlan_ask(s, IWLAN_GET_REG_STATE);
	iwlan_ask(s, IWLAN_GET_QUALIFIED_NETWORKS);
	return TRUE;
}

/* cnd first, as on the phone where calls first went over the Wi-Fi: the hand-over followed the
 * registration with the IWLAN data service at once */
static gboolean qti_connect(void)
{
	gboolean complete = TRUE;

	if (!self.cne.client && !cne_connect())
		complete = FALSE;
	for (guint i = 0; i < self.slots->len; i++) {
		struct slot *s = g_ptr_array_index(self.slots, i);

		if (!s->iwlan_client && !iwlan_connect(s))
			complete = FALSE;
	}
	return complete;
}

/*==========================================================================*
 * Finding the radio
 *==========================================================================*/

/* Keeps trying while something is missing: the Android container may still be starting, or the
 * RIL restarted. A phone with one SIM has one slot, so a missing slot2 is normal. Until one
 * vendor's interface answered both are looked for, MediaTek's first. */
static gboolean slots_connect(gpointer data)
{
	gboolean mtk_done = FALSE, qti_done = FALSE, missing = TRUE;

	if (self.backend != BACKEND_QTI)
		mtk_done = mtk_connect();
	if (self.backend != BACKEND_MTK)
		qti_done = qti_connect();
	/* Only the vendor that answered counts: Qualcomm's phone has no MediaTek slot to wait for */
	if (self.backend == BACKEND_MTK)
		missing = !mtk_done;
	else if (self.backend == BACKEND_QTI)
		missing = !qti_done;
	self.retry_timer = missing ? g_timeout_add_seconds(RETRY_S, slots_connect, NULL) : 0;
	return G_SOURCE_REMOVE;
}

static gboolean modem_init(void)
{
	self.sm = gbinder_servicemanager_new(BINDER_DEVICE);
	if (!self.sm || !gbinder_servicemanager_wait(self.sm, 30000)) {
		g_warning("No binder service manager on %s", BINDER_DEVICE);
		return FALSE;
	}
	self.slots = g_ptr_array_new();
	for (const char *const *name = slot_names; *name; name++) {
		struct slot *s = g_new0(struct slot, 1);

		s->name = g_strdup(*name);
		s->index = self.slots->len;
		g_ptr_array_add(self.slots, s);
	}
	slots_connect(NULL);
	return TRUE;
}

/*==========================================================================*
 * Start and stop
 *==========================================================================*/

static gboolean on_signal(gpointer data)
{
	g_main_loop_quit(self.loop);
	return G_SOURCE_REMOVE;
}

/* Everything the daemon needs comes over the system bus; without it there is nothing to do but
 * end and let systemd try again, as it does for a missing radio extension */
static gboolean bus_init(void)
{
	g_autoptr(GError) error = NULL;

	self.bus = g_bus_get_sync(G_BUS_TYPE_SYSTEM, NULL, &error);
	if (!self.bus) {
		g_warning("No system bus: %s", error->message);
		return FALSE;
	}
	if (!self.monitor)
		voice_publish();
	self.nm_signal_id = g_dbus_connection_signal_subscribe(self.bus, NM_SERVICE, PROPERTIES_IFACE,
							       "PropertiesChanged", NM_PATH, NULL,
							       G_DBUS_SIGNAL_FLAGS_NONE,
							       on_nm_devices_changed, NULL, NULL);
	self.nm_watch_id = g_bus_watch_name_on_connection(self.bus, NM_SERVICE, G_BUS_NAME_WATCHER_FLAGS_NONE,
							  on_nm_appeared, on_nm_vanished, NULL, NULL);
	self.ofono_netreg_id = g_dbus_connection_signal_subscribe(self.bus, OFONO_SERVICE, OFONO_NETREG_IFACE,
								  "PropertyChanged", NULL, NULL,
								  G_DBUS_SIGNAL_FLAGS_NONE, on_ofono_changed,
								  NULL, NULL);
	self.ofono_ims_id = g_dbus_connection_signal_subscribe(self.bus, OFONO_SERVICE, OFONO_IMS_IFACE,
							       "PropertyChanged", NULL, NULL,
							       G_DBUS_SIGNAL_FLAGS_NONE, on_ofono_changed,
							       NULL, NULL);
	self.ofono_watch_id = g_bus_watch_name_on_connection(self.bus, OFONO_SERVICE,
							     G_BUS_NAME_WATCHER_FLAGS_NONE, on_ofono_appeared,
							     on_ofono_vanished, NULL, NULL);
	return TRUE;
}

int main(int argc, char **argv)
{
	g_autoptr(GOptionContext) ctx = NULL;
	g_autoptr(GError) error = NULL;
	GOptionEntry entries[] = {
		{ "monitor", 'm', 0, G_OPTION_ARG_NONE, &self.monitor,
		  "Print what the Wi-Fi looks like, tell the modem nothing", NULL },
		{ NULL },
	};

	ctx = g_option_context_new("- reports the Wi-Fi to the modem for calls over it");
	g_option_context_add_main_entries(ctx, entries, NULL);
	if (!g_option_context_parse(ctx, &argc, &argv, &error)) {
		g_printerr("%s\n", error->message);
		return 2;
	}

	self.mtu = DEFAULT_MTU;
	self.loop = g_main_loop_new(NULL, FALSE);
	/* Before any set-up: a signal while connecting must end the loop, not the process */
	g_unix_signal_add(SIGINT, on_signal, NULL);
	g_unix_signal_add(SIGTERM, on_signal, NULL);

	if (!bus_init())
		return 1;
	if (!self.monitor && !modem_init())
		return 1;
	self.signal_timer = g_timeout_add_seconds(SIGNAL_POLL_S, on_signal_poll, NULL);

	g_main_loop_run(self.loop);

	/* Leaving with a Wi-Fi still reported would have the modem offer an access that is gone.
	 * cnd is not told: it keeps what a client that is gone told it, while a Wi-Fi reported away
	 * takes IMS off it for two minutes, which every restart for an update would cost */
	if (!self.monitor && self.slots) {
		cne_disconnect();
		wifi_clear();
		slots_report();
	}
	return 0;
}

// SPDX-License-Identifier: MIT
// audio-hal-bridge: the vendor's legacy audio HAL (audio.primary.*.so, loaded through
// libhybris) as PipeWire sinks and a source.
//
// The user sees only the phone's built-in devices, whatever the HAL routes behind them: two
// sinks, "Speaker" and "Earpiece", and one source, "Microphone", plus one sink "Headphones"
// while something is in the jack - one node per device, never one per codec, profile or rate.
// All sinks feed the HAL's one output stream, mixed; it is routed to the earpiece while only
// the earpiece sink plays, else to the speaker, so a sound never hides in the earpiece next to
// one on the speaker.
//
// The HAL paces both directions: a helper thread per direction blocks in the HAL's
// write()/read() and then drives the PipeWire graphs with pw_stream_trigger_process(), so the
// graphs run on the audio clock of the device. Data passes through a ring buffer per node,
// which also absorbs differences between the graph quantum and the HAL's transfer size. While
// no node of a direction is streaming (no client, or suspended by the session manager), its HAL
// stream goes to standby, which switches the amplifier or the microphone path off.
//
// While sound plays the phone must not suspend: no driver holds a wakeup source for the HAL's
// output (Bluetooth's does for a headset), so with the display off plinius-suspend tried every two
// seconds, and each attempt stopped every process for a moment, heard as gaps (measured on the
// Plinius, 2026-12-30: 35 attempts in 87 s of music, none with an inhibitor). So the bridge holds
// logind's "sleep" block inhibitor from the first transfer until standby, as Android's audio
// server holds a wakelock. An app may keep its stream open while it is paused: after
// AWAKE_SILENCE_MS of nothing but zeros the inhibitor goes, and comes back with the next sound.
//
// Wired headphones or a headset (analog over USB-C) are a device of their own: a thread follows
// the switches of the jack's input device, reports the plug to the HAL as Android's audio policy
// does (connect=, without it the HAL opens no PCM for them) and the "Headphones" sink appears,
// which WirePlumber makes the default (plinius/new-device-default.lua), with the speaker's volume.
// While something is in the jack all output goes to it, the speaker sink's too: the HAL takes
// headphones plus speaker (routing=WIRED_HEADPHONE|SPEAKER) but switches on only the headphones
// (measured 2026-11-17), so a ringtone sounds in the headphones only. A headset's microphone
// still comes in behind "Microphone".
//
// Calls: the bridge serves the D-Bus API of callaudiod (org.mobian_project.CallAudio), which
// GNOME Calls uses. The modem's voice runs inside the device between modem and codec; the HAL
// only has to be in call mode and routed to earpiece, speaker or headset (and on Qualcomm know the
// call's state, see below). When a call ends (SelectMode(0) after call mode; GNOME Calls asks for
// call mode only once a mobile call is active or dialling) a short sound plays where the call
// was: the bridge stays in call mode on the call's route (earpiece, speaker, or a Bluetooth
// headset over SCO, whose hands-free link stays meanwhile), mixes the sound
// (/usr/share/audio-hal-bridge/call-end.wav) into its output as loud as the call, and only then
// goes to normal mode. Not with feedbackd's profile "silent" (the busy tone plays with it, too); a
// call that starts meanwhile cuts it short. The reply to SelectMode does not wait for it.
// What SelectMode does not tell comes from the calls' own signals (org.freedesktop.ModemManager1
// .Call, ofono2mm): an outgoing call the other side refused or was busy for ends with the busy
// tone instead (call-busy.wav, twice), and when the other side answers, a short sound says so
// (call-connected.wav), on top of the call.
// The ringback tone while the other side's phone rings comes from the network with some calls and
// not with others (VoLTE and Wi-Fi calls above all: 3GPP TS 24.628 leaves it to the phone unless
// the network sends early media). The modem tells which, oFono passes it on
// (org.ofono.VoiceCallManager.RingbackTone), and the bridge plays the tone then: 425 Hz, 1 s on and
// 4 s off, until the other side answers, the call ends or the network's own tone comes.
// Qualcomm's HAL (AudioReach) opens the voice path of a call only when it gets the call's state
// as parameters, vsid= and call_state=, which come from qcril over binder: the bridge registers
// with qcril as Android's QtiTelephony does and hands them to its HAL (qcril-audio.c). It
// registers anew whenever a call starts to ring or call mode begins: qcril takes one interface per
// slot, and another process (a second bridge while sessions change) may have taken it meanwhile.
// That HAL also takes no routing= parameter on its streams (it answers 0 and does nothing): it
// routes only through audio patches, as Android's audio policy makes them for every HAL from
// device API 3.0, and the patch on the primary output in call mode is where it starts the voice
// path (AudioDevice::CreateAudioPatch, AudioVoice::RouteStream). Without one a call stays silent
// although the HAL knows its state (measured on the Edge 50 Ultra, 2026-12-26). So on that HAL the
// bridge routes its streams with patches; MediaTek's routes by the parameter, as it always did.
// It opens a Bluetooth SCO device only once it was told the device is connected, as Android's
// audio policy tells it when a headset comes (connect=, PAL_PARAM_ID_DEVICE_CONNECTION); without
// that every write on SCO ends in "BT device 7 not connected" and a headset hears nothing
// (measured on the Edge 50 Ultra, 2026-12-26). So on that HAL hands-free connects both SCO devices
// and disconnects them again; MediaTek's needs BT_SCO alone.
//
// Conversations in apps (VoIP, SIP, a voice chat in the browser): while the microphone feeds a
// stream with the role "Communication" or "Phone", or a stream of a process that plays at the
// same time, the bridge cancels the echo of what it plays (WebRTC's AEC3, see aec.cpp), as a
// phone does; the reference is the exact mix it hands to the HAL. A browser's own canceller
// does not hold up against a speaker a few centimetres from the microphone (furios_audio), and
// the vendor's VoIP path through the legacy HAL cancels nothing (measured, docs/HARDWARE.md).
// Over the speaker the bridge also changes the acoustics: the speaker is two (the earpiece
// plays along on top), and the upper microphone hears little of the lower speaker. So during
// such a conversation the earpiece's amplifier is off and the upper microphone is used: the
// echo there is 16 dB below the voice instead of level with it (measured), which leaves the
// canceller room for both sides talking at once.
//
// Bluetooth headsets: music goes to the headset's own A2DP sink (PipeWire), without the HAL.
// A headset's microphone and its voice channel (SCO) are different: on this MediaTek phone SCO
// audio never crosses HCI (sco_rx stays 0 with a standing eSCO link, measured), the Bluetooth
// chip hands it to the application processor as ALSA device BTCVSD, and only the vendor HAL
// codes it. PipeWire's headset microphone (bluez_input.*) records digital silence. So the bridge
// offers the headset's microphone as a source of its own, named like the headset (the user sees
// one output and one input per device, never its profiles). While an app records from it (a level
// meter, as on the Sound page of Settings, is no recording: it reads silence until then), or a
// call runs (not on the speaker) while the headset is the default output, or a call rings
// (feedbackd's ringtone plays) while headphones or a headset - no car kit - are the default
// output, the bridge puts the headset into hands-free and carries the voice itself. Ringing so
// is in-band, as on Android: the ringtone and the caller's announcement reach the headset over
// SCO, and it plays no ring tone of its own besides them:
//   1. headset profile to hands-free (headset-head-unit), so an SCO link can exist;
//   2. a silent stream to the headset's hands-free sink holds the link (no stream, no link);
//   3. the HAL learns the codec (bt_wbs=on for mSBC) and BT_SCO=on, then both HAL streams are
//      reopened on the Bluetooth SCO devices: the HAL picks its PCM device while opening.
// Until the headset's voice arrives (a second to three) its source delivers silence, never the
// phone's microphone. Playback that wants the headset while it is in hands-free comes here
// instead (WirePlumber hook sco-to-hal.lua), and the headset sets the volume: its hands-free
// volume, which is the call channel's slider meanwhile (hf_volume_update). Afterwards all of
// it is undone and the headset is back in A2DP. Measured and proven first on another phone with
// the same chip family (furios_audio).
//
// A monitor at the USB-C port (DisplayPort, Qualcomm's display controller): its sound goes
// through the HAL too, to AUDIO_DEVICE_OUT_AUX_DIGITAL. The kernel tells a plug on the display
// controller's extcon device (msm-ext-disp, "DP=1"); a thread follows its uevents, reports the
// monitor to the HAL as Android's audio policy does (connect= with the controller and stream,
// without them the HAL refuses it) and a sink "Monitor" appears. It never becomes the default by
// itself: the desktop on the monitor picks it (its sound setting "Desktop"). While it plays, the
// one output stream goes to the monitor, the speaker sink's sounds with it, as with headphones.
// Phones without such a controller (the Plinius) have no thread and no sink.
//
// FM radio: the tuner (MediaTek connsys, /dev/fm) is switched on and tuned by the app that plays
// it (Emilia), the bridge only carries its sound. The chip hands it to the audio front end over
// I2S, and only the HAL routes it from there: an input stream on AUDIO_DEVICE_IN_FM_TUNER. The
// bridge offers it as a source of its own, "FM Radio", whose HAL stream is open only while
// something records from it. The app plays it like any other sound, so it reaches the speaker,
// wired or Bluetooth headphones alike. The cable of wired headphones is the antenna (without one
// the chip hears noise only, measured 2026-11-17). Below the microphone's priority: never the
// default source.
//
// The speaker's sound enhancement (enhance.c): phones whose vendor brings a sound processing with a
// tuning for their speakers (Motorola: Dolby's) get it here, the Plinius a filter of our own
// (speaker-filter.c), for music and videos on the speaker only. Anything else that plays (a ringtone, an alarm, a notification, a call, a conversation in
// an app) gets the speaker as it is; the change between the two is faded over one transfer. The
// processing evens out levels, so it must not see the volume, or it would undo the slider: the
// bridge takes the speaker's and the media's volume off before it and puts them on again after
// it. At a low volume little would be left of 16 bit samples then, so the speaker's node takes
// float on such a phone. The switch is org.pocketarch.sound enhance-speaker (Settings, Sound).
#ifndef _GNU_SOURCE
#define _GNU_SOURCE /* versionsort() for the extcon devices */
#endif
#include <android-config.h>
#include <hardware/audio.h>
#include <hardware/hardware.h>

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/input.h>
#include <math.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>
#include <unistd.h>
#include <sys/socket.h>
#include <linux/netlink.h>

#include <alsa/asoundlib.h>
#include <gio/gio.h>
#include <gio/gunixfdlist.h>
#include <glib-unix.h>
#include <pipewire/extensions/metadata.h>
#include <pipewire/pipewire.h>
#include <spa/param/audio/format-utils.h>
#include <spa/param/latency-utils.h>
#include <spa/param/profile.h>
#include <spa/param/props.h>
#include <spa/pod/builder.h>
#include <spa/pod/parser.h>
#include <spa/utils/json.h>
#include <spa/utils/ringbuffer.h>

#include "aec.h"
#include "enhance.h"
#include "qcril-audio.h"

#define RATE 48000
#define RING_SIZE (1u << 16) /* bytes, a power of two */
#define CHUNK_MAX 16384      /* largest HAL transfer we use, bytes */
#define AEC_BLOCK (RATE / 100) /* frames: the echo canceller works on 10 ms */
#define VOICE_MAX 64           /* voice streams and microphone links followed */
#define REF_BLOCKS 64          /* echo reference queue: 640 ms, far above the HAL's buffer */
#define BT_MAX 8               /* Bluetooth audio devices followed (nodes: twice as many) */
#define SCO_SWITCH_MS 8000     /* the headset has this long to take hands-free */
#define SCO_RELEASE_MS 1500    /* hands-free stays this long after the last use (apps reopen) */
/* While a headset changes its profile the speaker plays silence, at most this long. PipeWire
 * replaces the headset's sink then, and WirePlumber puts its streams on the speaker until the new
 * one is there (some 300 ms measured); after hands-free they are on the speaker node anyway
 * (sco-to-hal.lua). Without this the music was heard on the phone for a moment. On the way into
 * hands-free it lasts until the HAL is on SCO (some 450 ms measured, at most SCO_SWITCH_MS).
 * A ringtone, the HAL on SCO or the headset going away ends it. */
#define PROFILE_QUIET_MS 1500
/* feedbackd plays the ringtone anew for every ring, one stream after the other: ringing lasts
 * this long past the last one */
#define RINGTONE_GAP_MS 2000
#define RINGTONE_EVENT "phone-incoming-call" /* feedbackd's event of a ringing call */
#define THEME_DEPTH 8 /* objects and arrays in one another, a feedbackd theme has 4 */
/* Leaving standby the HAL takes its writes at once, but the amplifiers sound only about 0.45 s
 * later (measured 2026-11-15 with the microphone: the start of a beep train was missing, its end
 * on time); sounds shorter than that (dialog-information, audio-volume-change: 60 ms) were never
 * heard. So the first transfers after standby are silence, written before the graph is asked for
 * data: the sound comes that much later, but whole. */
#define OUT_WARMUP_MS 500
/* After the last sink stopped the output stays on this long, writing silence, so that short
 * sounds in a row (keys, a preview tapped again) do not each wait for the amplifiers */
#define OUT_LINGER_MS 3000
/* The output keeps the phone awake (see the top) until it has been silent for this long */
#define AWAKE_SILENCE_MS 30000
/* The sounds of a call (see the top): 16 bit PCM, stereo, RATE; a longer file is not taken. Call
 * mode ends this long after the last transfer of the sound at a call's end went to the HAL (it
 * buffers about 107 ms, measured), or at the latest CALL_END_SLACK_MS after the sound's length. */
#define CALL_END_SOUND "/usr/share/audio-hal-bridge/call-end.wav"
#define CALL_BUSY_SOUND "/usr/share/audio-hal-bridge/call-busy.wav"
#define CALL_CONNECTED_SOUND "/usr/share/audio-hal-bridge/call-connected.wav"
#define CALL_SOUND_MAX_S 3
#define CALL_BUSY_TIMES 2
#define CALL_END_TAIL_MS 200
/* As loud as the call: the slider spans this many dB. Not PipeWire's cube: at a slider of 0.15,
 * where the modem's voice is well heard, that is -49 dB, and nobody heard the busy tone. */
#define CALL_SOUND_RANGE_DB 24.0f
/* The ringback tone (ITU-T E.180, as most of Europe has it), about as loud as the other sounds */
#define RINGBACK_HZ 425
#define RINGBACK_ON_MS 1000
#define RINGBACK_PERIOD_MS 5000
#define RINGBACK_RAMP_MS 10 /* no click at its ends */
#define RINGBACK_PEAK 5000
#define CALL_END_SLACK_MS 2000
/* The speaker's enhancement: below this gain (-100 dB) nothing is heard and it gets silence; where
 * it joins a sound that plays already it first runs along unheard, longer than its delay; the
 * vendor's service may come up after the bridge, so loading it is tried again. */
#define ENHANCE_GAIN_MIN 0.00001f
#define ENHANCE_PRIME 2 /* times its delay */
#define ENHANCE_RETRY_MS 5000
#define ENHANCE_TRIES 60
#define SOUND_SCHEMA "org.pocketarch.sound"
#define SOUND_KEY_ENHANCE "enhance-speaker"
/* In the runtime directory while the bridge runs on a phone with an enhancement: Settings shows the
 * switch by it */
#define ENHANCE_SHOWN "audio-hal-bridge-enhances"
#define ROLE_SINK "input.loopback.sink.role." /* 55-plinius-media-roles.conf (pocketarch-base) */
#define ROLE_MAX 8

/* A sound of a call (load_jingle); no frames: none */
struct jingle {
	int16_t *pcm;
	size_t frames;
};

struct bridge;

/* A PipeWire node of the bridge */
struct port {
	struct bridge *bridge;
	bool playback;           /* PipeWire -> HAL (sink), else HAL -> PipeWire (source) */
	const char *name;        /* node.name */
	const char *description; /* the name the user sees */
	const char *icon;        /* device.icon-name */
	const char *priority;    /* priority.session: the speaker wins over the earpiece */
	uint32_t channels;
	uint32_t frame_size;
	bool f32;      /* float samples, else 16 bit */
	size_t chunk;  /* bytes per HAL transfer: the HAL's period */
	size_t period; /* bytes per graph cycle as last requested (capture) */
	struct pw_stream *stream;
	struct spa_ringbuffer ring;
	uint8_t data[RING_SIZE];
	/* Lock and condition of the node's direction: the sinks share the output's */
	pthread_mutex_t *lock;
	pthread_cond_t *cond;
	bool active; /* stream is streaming */
	/* Graph cycles completed (trigger_done): the next cycle may only be triggered after the
	 * last one completed, else the apps on the graph miss cycles and their data is lost */
	unsigned long cycles;
	/* Sinks: 1 / the node's volume. PipeWire applies the volume before the data reaches us and
	 * the amplifier is loud, so the echo canceller gets the mix with the volume undone: its
	 * reference stays in proportion to the sound, at a level it takes for playing */
	_Atomic float unvolume;
	float volume, channel_volume; /* the node's, as PipeWire applies them (PipeWire thread) */
	_Atomic float gain;           /* volume * channel_volume, for the call volume */
	_Atomic float channel;        /* channel_volume, to give the sink back its volume */
};

struct bridge {
	struct pw_thread_loop *loop;
	struct audio_hw_device *dev;
	/* Output: two sinks on one HAL stream */
	struct port speaker;
	struct port earpiece;
	struct port phones; /* "Headphones": stream only while something is in the jack */
	atomic_bool phones_scheduled; /* headphones_update() is queued in the main loop */
	bool phones_fresh; /* just created: takes the speaker's volume (PipeWire thread) */
	struct port display; /* "Monitor": stream only while a monitor is plugged */
	atomic_bool display_scheduled; /* display_update() is queued in the main loop */
	struct audio_stream_out *out;
	pthread_t out_thread;
	pthread_mutex_t out_lock;
	pthread_cond_t out_cond;
	/* Input: both microphones as a stereo stream, channel 0 the lower, 1 the upper (measured) */
	struct port microphone;
	/* A connected Bluetooth headset's microphone, under the headset's name: a source of its own
	 * while the headset can do hands-free (bt_update), fed from the HAL on SCO */
	struct port bt_mic;
	char headset_name[128];
	uint32_t headset_device; /* bt_device id behind bt_mic */
	struct audio_stream_in *in;
	uint32_t in_channels; /* 2, or 1 if the HAL has no stereo input */
	pthread_t in_thread;
	pthread_mutex_t in_lock;
	pthread_cond_t in_cond;
	/* FM radio (see the top): a source of its own on an HAL input of its own, only with a tuner */
	struct port fm;
	bool has_fm;
	struct audio_stream_in *fm_in; /* fm thread only; NULL while nothing records */
	pthread_t fm_thread;
	pthread_mutex_t fm_lock;
	pthread_cond_t fm_cond;
	bool quit; /* set under all three port locks */
	int jack_fd; /* input device of the headset jack, -1 if none */
	pthread_t jack_thread;
	int uevent_fd; /* the kernel's uevents for the monitor port, -1 if none */
	pthread_t display_thread;
	/* Routing state, under route_lock */
	pthread_mutex_t route_lock;
	bool headphones;    /* something in the jack */
	bool headset_mic;   /* ... with a microphone */
	audio_devices_t wired_out, wired_in; /* reported to the HAL as connected, 0: none */
	int display_reported; /* the monitor's controller + 1 reported to the HAL, 0: none */
	unsigned playing;   /* outside calls: the sinks that stream (SINK_*), as last routed */
	bool call;          /* voice call mode */
	bool call_speaker;  /* in a call: speaker instead of earpiece */
	bool mic_muted;
	/* The call volume (see apply_call_volume), main thread only */
	int call_step;                /* 1..CALL_STEPS, saved in the user's state directory */
	bool call_on;                 /* the call volume is in force */
	struct port *call_port;       /* the sink showing the call volume, NULL: none (headset) */
	float media_channel;          /* its channel volume before the call */
	/* The sink the volume keys change: the earpiece or the speaker if it is the default sink,
	 * else NULL (a headset sets its own volume). PipeWire thread writes, from the "default"
	 * metadata. */
	struct port *_Atomic volume_port;
	atomic_bool voice_scheduled;  /* call_volume_update() is queued in the main loop */
	/* With role based volumes (device-volla-ansuz 55-plinius-media-roles.conf) the call channel is
	 * the role sink input.loopback.sink.role.phone: its gain, < 0 while there is none. PipeWire
	 * thread writes. */
	_Atomic float role_phone_gain;
	float voice_applied;          /* the voice volume last handed to the HAL that way, main thread */
	/* The headset's hands-free volume as the call channel (hf_volume_update), main thread: the
	 * slider position both last agreed on (< 0: not in hands-free), both as last seen, and the
	 * moment after a change from one side in which what the other side reports is its echo */
	float hf_applied, hf_slider, hf_headset;
	guint hf_settle;
	bool hf_from_headset; /* that change came from the headset */
	audio_devices_t routed_out;   /* as last routed */
	bool streaming;               /* the output stream plays, not in standby */
	/* Routing through audio patches (Qualcomm's HAL, see top): their handles (NONE until made),
	 * the devices and the call mode they were made for */
	bool patches;
	audio_patch_handle_t out_patch, in_patch;
	audio_devices_t patched_out, patched_in;
	bool patched_call;
	atomic_bool speaker_routed;   /* routed_out is the speaker */
	atomic_bool speakerphone;     /* a conversation in an app over the speaker: see top */
	/* Echo cancellation, on while a voice stream records from the microphone */
	struct aec *aec; /* NULL: not available */
	atomic_bool aec_on;
	int aec_delay;                         /* ms from a HAL write to its sound in the mic */
	int16_t render_block[AEC_BLOCK * 2];   /* playback thread only */
	size_t render_fill;                    /* frames */
	/* Reference blocks on their way to the canceller: the playback thread queues what it hands
	 * to the HAL, the capture thread takes one block per microphone block. The canceller needs
	 * both sides at the same pace; fed from the playback thread they drifted apart by a second
	 * in half a minute (measured), at every start and stop of playback. The queue holds about
	 * what the HAL buffers (107 ms, measured), the delay the canceller should see. */
	pthread_mutex_t ref_lock;
	int16_t ref_queue[REF_BLOCKS][AEC_BLOCK * 2];
	size_t ref_head, ref_count;
	int16_t capture_block[AEC_BLOCK];      /* capture thread only */
	size_t capture_fill;                   /* frames */
	/* Registry watch for voice streams, in the PipeWire thread */
	struct pw_context *context;
	struct pw_core *core;
	struct pw_registry *registry;
	struct spa_hook registry_listener;
	/* App streams, bound for their full properties: the registry has the client only, and all
	 * apps of pipewire-pulse share its client process */
	struct stream_watch {
		struct bridge *bridge;
		bool used;
		uint32_t id, client;
		bool playback;  /* else capture */
		bool voice;     /* role of a call */
		bool ringtone;  /* feedbackd's ringtone of a ringing call */
		bool known;     /* its full properties are here (or never come) */
		bool meter;     /* a level meter or a loopback's inner stream, no recording */
		char pid[16];   /* application.process.id, "" until known */
		struct pw_proxy *proxy;
		struct spa_hook listener;
	} streams[VOICE_MAX];
	struct {
		uint32_t link, node;
	} mic_links[VOICE_MAX]; /* links from the microphone and the node they feed */
	size_t n_mic_links;
	struct {
		uint32_t link, node;
	} headset_links[VOICE_MAX]; /* links from the headset's source and the node they feed */
	size_t n_headset_links;
	/* Bluetooth audio devices and their nodes, and the default sink: written in the PipeWire
	 * thread (registry), read in the main thread with the loop locked */
	struct bt_device {
		struct bridge *bridge;
		bool used;
		uint32_t id;
		int hfp, hfp_cvsd, a2dp; /* profile indices, -1: not offered */
		int current;             /* active profile index, -1: not known yet */
		bool wearable;           /* a headset or headphones (device.form-factor), no car kit */
		/* Its output route (Route param) in the active profile: index and device, -1: not
		 * known; its gain (volume times the first channel volume), < 0: not known */
		int route, route_device;
		float route_gain;
		uint32_t route_channels;
		struct pw_proxy *proxy;
		struct spa_hook listener;
	} bt_devices[BT_MAX];
	struct bt_node {
		struct bridge *bridge;
		bool used;
		bool sink;
		uint32_t id, device; /* device: id of its bt_device, 0 until known */
		char name[128], description[128], profile[48], codec[16];
		struct pw_proxy *proxy;
		struct spa_hook listener;
	} bt_nodes[BT_MAX * 2];
	char default_sink[128]; /* node name, default.audio.sink of the "default" metadata */
	struct pw_proxy *metadata;
	struct spa_hook metadata_listener;
	struct pw_proxy *role_phone;  /* the call channel's role sink, NULL: none */
	uint32_t role_phone_id;
	float role_phone_volume;      /* its volume, the channel volumes come on top */
	uint32_t role_phone_channels; /* its number of channels, 0: not known */
	struct spa_hook role_phone_listener;
	atomic_bool bt_scheduled; /* bt_update() is queued in the main loop */
	/* Hands-free through the HAL (main thread, see the top) */
	enum { SCO_OFF, SCO_SWITCHING, SCO_ON } sco_state;
	uint32_t sco_device;   /* the headset in hands-free (bt_device id) */
	int sco_restore;       /* profile to go back to, -1: none */
	bool sco_blocked;      /* the headset refused: no new attempt until nothing needs it */
	char sco_codec[16];    /* codec the HAL was told */
	guint sco_timeout, sco_release;
	bool ringing;          /* feedbackd's ringtone plays, or did RINGTONE_GAP_MS ago */
	guint ring_gap;        /* the ringtone stopped: ringing ends unless another one comes */
	struct pw_stream *sco_hold; /* holds the SCO link */
	struct spa_hook sco_hold_listener;
	bool sco_hold_streaming;    /* PipeWire thread */
	atomic_bool sco;            /* HAL streams on Bluetooth SCO: route(), playback volume */
	atomic_int quiet_ms;        /* the speaker plays silence this much longer (PROFILE_QUIET_MS) */
	/* Around the HAL calls on b->out and b->in, which hal_sco() replaces. Lock order:
	 * route_lock, then the port locks, then these. */
	pthread_mutex_t hal_out_lock, hal_in_lock;
	bool sco_voice;             /* under hal_in_lock: the headset's voice arrives (sco_voice_arrives) */
	/* CallAudio D-Bus service, main loop */
	GMainLoop *main_loop;
	GDBusConnection *bus;
	/* What the calls' signals tell (on_call_signal) */
	GDBusConnection *system_bus;
	bool call_busy; /* under route_lock: the call now ending found the other side busy */
	bool ringback;  /* under route_lock: the other side's phone rings and the network sends no tone */
	/* logind's inhibitor while sound plays (keep_awake): the playback thread says whether, the
	 * main loop asks for it and holds its descriptor */
	atomic_bool awake, awake_scheduled;
	bool awake_asking, awake_refused; /* a request runs; its failure is logged (once) */
	GUnixFDList *inhibitor;           /* NULL: not held */
	struct jingle end_jingle, busy_jingle, connected_jingle, ringback_jingle;
	/* Under out_lock: the playback thread mixes it while jingle_playing */
	const struct jingle *jingle;
	bool jingle_playing;
	size_t jingle_frames; /* to play in all, the sound once, several times or until it is stopped */
	size_t jingle_pos; /* frames */
	float jingle_gain;
	unsigned jingle_gen;
	/* Under route_lock: the call ended, call mode stays until its jingle is through
	 * (call_end_start); call_end_gen tells a later call's end from this one's */
	bool call_ending;
	unsigned call_end_gen;
	guint call_end_timeout;
	/* qcril's call parameters for the HAL (Qualcomm), main loop; NULL without a binder */
	struct qcril_audio *qcril;
	/* The speaker's enhancement (see top). enhances: the phone brings one. The main loop loads it
	 * once, the playback thread uses it (enhance_mix). */
	bool enhances;
	struct enhance *_Atomic enhance; /* NULL: not loaded (yet), or it failed */
	struct enhance *enhance_loaded;  /* the same, also after it failed; main loop */
	atomic_bool enhance_on;          /* the switch in Settings */
	atomic_bool speaker_media;       /* routed_out is the speaker, outside a mobile call */
	GSettings *sound_settings;
	char *enhance_shown;             /* the path of ENHANCE_SHOWN */
	unsigned enhance_tries;
	bool enhance_waiting;            /* the next try is queued */
	atomic_bool enhance_heard, enhance_scheduled; /* for the delay the node reports */
	/* The sinks of the roles (PipeWire thread): what plays, and the media's volume */
	struct role_sink {
		struct bridge *bridge;
		bool used, media, running;
		uint32_t id;
		struct pw_proxy *proxy;
		struct spa_hook listener;
	} role_sinks[ROLE_MAX];
	atomic_bool media_only;    /* media plays and nothing else, as of the last sound */
	_Atomic float media_gain;
};

static void route(struct bridge *b);
static gboolean on_qcril_renew(gpointer data);

/* The playback thread hands the end of the jingle to the main loop */
struct jingle_played {
	struct bridge *bridge;
	unsigned gen;
};
static gboolean on_jingle_played(gpointer data);

/* The sinks that stream, for route() */
#define SINK_SPEAKER 1u
#define SINK_EARPIECE 2u
#define SINK_PHONES 4u
#define SINK_DISPLAY 8u

static uint32_t ring_fill(struct port *p)
{
	uint32_t index;
	int32_t fill = spa_ringbuffer_get_read_index(&p->ring, &index);
	return fill > 0 ? (uint32_t)fill : 0;
}

static void ring_write(struct port *p, const void *src, uint32_t size)
{
	uint32_t index;
	int32_t fill = spa_ringbuffer_get_write_index(&p->ring, &index);
	if (fill < 0 || size > RING_SIZE - (uint32_t)fill)
		return; /* overrun: the consumer stalled, drop this block */
	spa_ringbuffer_write_data(&p->ring, p->data, RING_SIZE, index & (RING_SIZE - 1), src, size);
	spa_ringbuffer_write_update(&p->ring, index + size);
}

static uint32_t ring_read(struct port *p, void *dst, uint32_t size)
{
	uint32_t index;
	int32_t fill = spa_ringbuffer_get_read_index(&p->ring, &index);
	if (fill <= 0)
		return 0;
	if (size > (uint32_t)fill)
		size = fill;
	spa_ringbuffer_read_data(&p->ring, p->data, RING_SIZE, index & (RING_SIZE - 1), dst, size);
	spa_ringbuffer_read_update(&p->ring, index + size);
	return size;
}

/* The time 50 ms from now, for pthread_cond_timedwait() */
static void deadline(struct timespec *until)
{
	clock_gettime(CLOCK_REALTIME, until);
	until->tv_nsec += 50 * 1000000;
	if (until->tv_nsec >= 1000000000) {
		until->tv_sec++;
		until->tv_nsec -= 1000000000;
	}
}

/* Runs one graph cycle and waits until it completed. Call with p->lock held. Returns false if
 * the cycle did not complete in time (the graph may not have run: try again later). */
static bool run_cycle(struct port *p)
{
	unsigned long cycles = p->cycles;
	pthread_mutex_unlock(p->lock);
	pw_thread_loop_lock(p->bridge->loop);
	if (!p->stream) { /* the headset's source went away (bt_update) */
		pw_thread_loop_unlock(p->bridge->loop);
		pthread_mutex_lock(p->lock);
		return false;
	}
	bool driving = pw_stream_is_driving(p->stream);
	if (driving)
		pw_stream_trigger_process(p->stream);
	pw_thread_loop_unlock(p->bridge->loop);
	pthread_mutex_lock(p->lock);
	struct timespec until;
	deadline(&until);
	if (!driving) /* another driver runs the graph: wait for its next cycle (process()) */
		return pthread_cond_timedwait(p->cond, p->lock, &until) != ETIMEDOUT;
	while (p->cycles == cycles && p->active && !p->bridge->quit)
		if (pthread_cond_timedwait(p->cond, p->lock, &until) == ETIMEDOUT)
			break;
	return p->cycles != cycles;
}

/* The echo canceller's reference: what goes to the HAL now (stereo), queued in 10 ms blocks */
static void echo_reference(struct bridge *b, const int16_t *data, size_t frames)
{
	while (frames) {
		size_t n = SPA_MIN(frames, AEC_BLOCK - b->render_fill);
		memcpy(b->render_block + b->render_fill * 2, data, n * 4);
		b->render_fill += n;
		data += n * 2;
		frames -= n;
		if (b->render_fill == AEC_BLOCK) {
			pthread_mutex_lock(&b->ref_lock);
			if (b->ref_count == REF_BLOCKS) { /* the capture side stalled: drop the oldest */
				b->ref_head = (b->ref_head + 1) % REF_BLOCKS;
				b->ref_count--;
			}
			memcpy(b->ref_queue[(b->ref_head + b->ref_count) % REF_BLOCKS], b->render_block,
			       sizeof(b->render_block));
			b->ref_count++;
			pthread_mutex_unlock(&b->ref_lock);
			b->render_fill = 0;
		}
	}
}

/* Empties the reference queue: what is left belongs to another conversation */
static void echo_reference_reset(struct bridge *b)
{
	pthread_mutex_lock(&b->ref_lock);
	b->ref_head = b->ref_count = 0;
	pthread_mutex_unlock(&b->ref_lock);
	b->render_fill = 0;
}

/* Cancels the echo in the microphone signal (mono) in 10 ms blocks. Returns the bytes of the
 * whole blocks done in out; the rest waits for the next read. */
static size_t echo_cancel(struct bridge *b, const int16_t *in, size_t frames, int16_t *out)
{
	size_t done = 0;
	while (frames) {
		size_t n = SPA_MIN(frames, AEC_BLOCK - b->capture_fill);
		memcpy(b->capture_block + b->capture_fill, in, n * 2);
		b->capture_fill += n;
		in += n;
		frames -= n;
		if (b->capture_fill == AEC_BLOCK) {
			/* One reference block per microphone block: silence while nothing plays */
			static int16_t ref[AEC_BLOCK * 2];
			pthread_mutex_lock(&b->ref_lock);
			if (b->ref_count) {
				memcpy(ref, b->ref_queue[b->ref_head], sizeof(ref));
				b->ref_head = (b->ref_head + 1) % REF_BLOCKS;
				b->ref_count--;
			} else {
				memset(ref, 0, sizeof(ref));
			}
			pthread_mutex_unlock(&b->ref_lock);
			aec_render(b->aec, ref);
			aec_capture(b->aec, b->capture_block, b->aec_delay);
			memcpy(out + done, b->capture_block, sizeof(b->capture_block));
			done += AEC_BLOCK;
			b->capture_fill = 0;
		}
	}
	return done * 2;
}

/* The earpiece's amplifier (aw87xxx #1): in the speaker path the HAL sets it to "Music", as the
 * upper of two speakers. Writes only if the value differs. Returns 0 if it is as asked. */
static int set_earpiece_amp(bool on)
{
	snd_ctl_t *ctl;
	if (snd_ctl_open(&ctl, "hw:0", 0) < 0)
		return -1;
	snd_ctl_elem_id_t *id;
	snd_ctl_elem_info_t *info;
	snd_ctl_elem_value_t *value;
	snd_ctl_elem_id_alloca(&id);
	snd_ctl_elem_info_alloca(&info);
	snd_ctl_elem_value_alloca(&value);
	snd_ctl_elem_id_set_interface(id, SND_CTL_ELEM_IFACE_MIXER);
	snd_ctl_elem_id_set_name(id, "aw87xxx_profile_switch_1");
	snd_ctl_elem_info_set_id(info, id);
	int r = snd_ctl_elem_info(ctl, info);
	unsigned items = r < 0 ? 0 : snd_ctl_elem_info_get_items(info), item = items;
	for (unsigned i = 0; i < items && item == items; i++) {
		snd_ctl_elem_info_set_item(info, i);
		if (snd_ctl_elem_info(ctl, info) >= 0 && !strcmp(snd_ctl_elem_info_get_item_name(info), on ? "Music" : "Off"))
			item = i;
	}
	if (r >= 0 && item == items)
		r = -ENOENT;
	if (r >= 0) {
		snd_ctl_elem_value_set_id(value, id);
		r = snd_ctl_elem_read(ctl, value);
		if (r >= 0 && snd_ctl_elem_value_get_enumerated(value, 0) != item) {
			snd_ctl_elem_value_set_enumerated(value, 0, item);
			r = snd_ctl_elem_write(ctl, value);
		}
	}
	snd_ctl_close(ctl);
	return r < 0 ? r : 0;
}

/* A streaming sink with less than one transfer queued. Call with out_lock held. */
static bool sink_short(struct port *p)
{
	return p->active && ring_fill(p) < p->chunk;
}

/* The earpiece is at the head: during a call routed to it, else while something plays on it. For
 * the transmit power (qcril-audio.c). Call with route_lock held. */
static void tell_earpiece(struct bridge *b)
{
	qcril_audio_earpiece(b->routed_out == AUDIO_DEVICE_OUT_EARPIECE && (b->call || b->streaming));
}

static void set_streaming(struct bridge *b, bool on)
{
	pthread_mutex_lock(&b->route_lock);
	b->streaming = on;
	if (b->routed_out == AUDIO_DEVICE_OUT_EARPIECE)
		tell_earpiece(b);
	pthread_mutex_unlock(&b->route_lock);
}

static void on_inhibitor(GObject *source, GAsyncResult *result, gpointer user_data)
{
	struct bridge *b = user_data;
	GUnixFDList *fds = NULL;
	GError *error = NULL;
	GVariant *reply =
		g_dbus_connection_call_with_unix_fd_list_finish(G_DBUS_CONNECTION(source), &fds, result, &error);
	b->awake_asking = false;
	if (!reply) {
		if (!b->awake_refused)
			fprintf(stderr, "audio-hal-bridge: the phone may suspend while sound plays: %s\n", error->message);
		b->awake_refused = true;
		g_error_free(error);
		return;
	}
	g_variant_unref(reply);
	b->awake_refused = false;
	if (atomic_load(&b->awake))
		b->inhibitor = g_steal_pointer(&fds);
	g_clear_object(&fds); /* the sound is over already: closed, which releases it */
}

/* Takes or releases the inhibitor. Main thread. */
static void awake_apply(struct bridge *b)
{
	if (!atomic_load(&b->awake)) {
		g_clear_object(&b->inhibitor); /* closes the descriptor */
	} else if (!b->inhibitor && !b->awake_asking && b->system_bus) {
		b->awake_asking = true;
		g_dbus_connection_call_with_unix_fd_list(
			b->system_bus, "org.freedesktop.login1", "/org/freedesktop/login1",
			"org.freedesktop.login1.Manager", "Inhibit",
			g_variant_new("(ssss)", "sleep", "audio-hal-bridge", "Sound plays", "block"),
			G_VARIANT_TYPE("(h)"), G_DBUS_CALL_FLAGS_NONE, -1, NULL, NULL, on_inhibitor, b);
	}
}

static gboolean awake_update(gpointer data)
{
	struct bridge *b = data;
	atomic_store(&b->awake_scheduled, false);
	awake_apply(b);
	return G_SOURCE_REMOVE;
}

/* Whether the output needs the phone awake. Playback thread, at every transfer. */
static void keep_awake(struct bridge *b, bool on)
{
	if (atomic_exchange(&b->awake, on) != on && !atomic_exchange(&b->awake_scheduled, true))
		g_idle_add(awake_update, b);
}

/* The speaker's enhancement in the playback thread */
struct enhanced {
	bool running;    /* the effect is on */
	bool silent;     /* nothing was heard before this transfer */
	float level;     /* its share of what is heard: 0 the plain sound, 1 the enhanced */
	size_t primed;   /* frames it ran along unheard */
	float gain;      /* the volume put on again, as of the last transfer */
};

/* The node tells its delay, so a video waits for its sound: ProcessLatency is what the node shows,
 * only Latency reaches its ports, where the apps read it */
static gboolean enhance_latency(gpointer data)
{
	struct bridge *b = data;
	atomic_store(&b->enhance_scheduled, false);
	uint8_t buffer[1024];
	struct spa_pod_builder builder = SPA_POD_BUILDER_INIT(buffer, sizeof(buffer));
	struct spa_process_latency_info info = {.rate = atomic_load(&b->enhance_heard) ? (int)enhance_delay(b->enhance_loaded) : 0};
	struct spa_latency_info total = SPA_LATENCY_INFO(SPA_DIRECTION_INPUT);
	spa_process_latency_info_add(&info, &total);
	const struct spa_pod *params[2] = {spa_process_latency_build(&builder, SPA_PARAM_ProcessLatency, &info),
					   spa_latency_build(&builder, SPA_PARAM_Latency, &total)};
	pw_thread_loop_lock(b->loop);
	pw_stream_update_params(b->speaker.stream, params, 2);
	pw_thread_loop_unlock(b->loop);
	return G_SOURCE_REMOVE;
}

static void enhance_end(struct bridge *b, struct enhanced *e, struct enhance *effect)
{
	if (!e->running)
		return;
	if (effect)
		enhance_stop(effect);
	e->running = false;
	e->level = 0;
	pw_log_info("speaker enhancement off");
	if (atomic_exchange(&b->enhance_heard, false) && !atomic_exchange(&b->enhance_scheduled, true))
		g_idle_add(enhance_latency, b);
}

/* One transfer of the speaker's sound through the enhancement: in is what the sink queued (float,
 * with the volumes), mix what goes to the HAL. want: it may be heard now. */
static void enhance_mix(struct bridge *b, struct enhanced *e, const float *in, int16_t *mix, size_t frames, bool want)
{
	float dry[CHUNK_MAX / 2], wet[CHUNK_MAX / 2];
	struct enhance *effect = atomic_load(&b->enhance);
	want = want && effect;
	if (!want && !e->running)
		return;
	float gain = atomic_load(&b->speaker.gain) * atomic_load(&b->media_gain);
	if (!e->running) {
		if (!enhance_start(effect))
			goto failed;
		pw_log_info("speaker enhancement on");
		*e = (struct enhanced){.running = true, .silent = e->silent, .gain = gain};
		if (!atomic_exchange(&b->enhance_heard, true) && !atomic_exchange(&b->enhance_scheduled, true))
			g_idle_add(enhance_latency, b);
	}
	float undo = gain > ENHANCE_GAIN_MIN ? 1.0f / gain : 0.0f;
	for (size_t s = 0; s < frames * 2; s++)
		dry[s] = in[s] * undo;
	if (!enhance_process(effect, dry, wet, frames))
		goto failed;
	/* A sound that starts is enhanced from its beginning; one that plays already goes on plain
	 * until the effect has caught up with its own delay */
	float target = want && (e->level > 0 || e->silent || e->primed >= ENHANCE_PRIME * enhance_delay(effect)) ? 1.0f : 0.0f;
	float from = e->silent && target > 0 ? 1.0f : e->level;
	e->primed += frames;
	for (size_t f = 0; f < frames; f++) {
		float t = (float)(f + 1) / frames;
		float level = from + (target - from) * t, volume = e->gain + (gain - e->gain) * t;
		for (size_t s = f * 2; s < f * 2 + 2; s++)
			mix[s] = SPA_CLAMP(lrintf(mix[s] * (1.0f - level) + wet[s] * volume * 32768.0f * level),
					   INT16_MIN, INT16_MAX);
	}
	e->level = target;
	e->gain = gain;
	if (!want)
		enhance_end(b, e, effect);
	return;
failed:
	fprintf(stderr, "audio-hal-bridge: the speaker's enhancement failed: off until the bridge restarts\n");
	/* Still loaded: main() frees it (enhance_loaded) */
	atomic_store(&b->enhance, NULL);
	e->running = true; /* whatever it was: the delay is told anew */
	enhance_end(b, e, NULL);
}

/* What a sink queued, as float in the range of 16 bit samples. Returns the samples. */
static uint32_t sink_read(struct port *p, float *out, size_t samples)
{
	if (p->f32) {
		uint32_t got = ring_read(p, out, samples * sizeof(float)) / sizeof(float);
		for (uint32_t s = 0; s < got; s++)
			out[s] *= 32768.0f;
		return got;
	}
	int16_t buf[CHUNK_MAX / 2];
	uint32_t got = ring_read(p, buf, samples * 2) / 2;
	for (uint32_t s = 0; s < got; s++)
		out[s] = buf[s];
	return got;
}

/* Outputs: ask the graph of each streaming sink for data whenever less than one transfer is
 * queued, mix what the sinks queued and hand it to the HAL as one transfer. write() blocks
 * until the device has room, which paces the graphs. */
static void *playback_thread(void *data)
{
	struct bridge *b = data;
	struct port *sinks[] = {&b->speaker, &b->earpiece, &b->phones, &b->display};
	size_t chunk = b->earpiece.chunk; /* 16 bit, as the HAL takes them */
	int16_t mix[CHUNK_MAX / 2], ref[CHUNK_MAX / 2];
	float buf[CHUNK_MAX / 2], speaker[CHUNK_MAX / 2]; /* what one sink, and the speaker's, queued */
	struct enhanced enhanced = {.silent = true};
	float unmixed[CHUNK_MAX / 2]; /* the mix with the volumes undone: echo reference */
	unsigned playing = 0; /* as last routed */
	bool earpiece_amp_off = false; /* turned off for a speakerphone conversation */
	bool referencing = false;      /* queued echo reference for the canceller */
	unsigned writes = 0;
	/* Transfers of silence: after standby (warm-up) and after the last sink stopped (linger) */
	size_t chunk_ms = SPA_MAX(chunk / 4 * 1000 / RATE, (size_t)1); /* stereo, 16 bit */
	unsigned warmup_chunks = (OUT_WARMUP_MS + chunk_ms - 1) / chunk_ms;
	unsigned linger_chunks = OUT_LINGER_MS / chunk_ms;
	bool standby = true;
	unsigned lingered = 0;
	size_t silent_ms = 0; /* zeros only for this long, up to AWAKE_SILENCE_MS */

	memset(mix, 0, sizeof mix);
	pthread_mutex_lock(&b->out_lock);
	while (!b->quit) {
		bool any = b->speaker.active || b->earpiece.active || b->phones.active || b->display.active ||
			   b->jingle_playing;
		if (!any && !standby && lingered < linger_chunks) {
			/* What a stopped sink left queued is not played after a pause */
			if (lingered++ == 0)
				for (size_t i = 0; i < SPA_N_ELEMENTS(sinks); i++)
					spa_ringbuffer_init(&sinks[i]->ring);
			pthread_mutex_unlock(&b->out_lock);
			memset(mix, 0, chunk);
			if (enhanced.running) { /* what it still holds of the sound, and then empty */
				memset(speaker, 0, sizeof(speaker));
				enhance_mix(b, &enhanced, speaker, mix, chunk / 4, atomic_load(&b->speaker_media));
			}
			enhanced.silent = true;
			pthread_mutex_lock(&b->hal_out_lock);
			b->out->write(b->out, mix, chunk);
			pthread_mutex_unlock(&b->hal_out_lock);
			pthread_mutex_lock(&b->out_lock);
			continue;
		}
		if (!any) {
			standby = true;
			earpiece_amp_off = false; /* standby turns the amplifiers off anyway */
			pthread_mutex_lock(&b->hal_out_lock);
			b->out->common.standby(&b->out->common);
			pthread_mutex_unlock(&b->hal_out_lock);
			for (size_t i = 0; i < SPA_N_ELEMENTS(sinks); i++)
				spa_ringbuffer_init(&sinks[i]->ring);
			pthread_mutex_unlock(&b->out_lock);
			enhance_end(b, &enhanced, atomic_load(&b->enhance));
			enhanced.silent = true;
			set_streaming(b, false);
			keep_awake(b, false);
			pthread_mutex_lock(&b->out_lock);
			/* Unless a sink has started meanwhile */
			if (!b->quit && !b->speaker.active && !b->earpiece.active && !b->phones.active &&
			    !b->display.active && !b->jingle_playing)
				pthread_cond_wait(&b->out_cond, &b->out_lock);
			continue;
		}
		lingered = 0;
		unsigned now = (b->speaker.active ? SINK_SPEAKER : 0) | (b->earpiece.active ? SINK_EARPIECE : 0) |
			       (b->phones.active ? SINK_PHONES : 0) | (b->display.active ? SINK_DISPLAY : 0);
		if (playing != now) {
			playing = now;
			pthread_mutex_unlock(&b->out_lock);
			pthread_mutex_lock(&b->route_lock);
			b->playing = playing;
			route(b);
			pthread_mutex_unlock(&b->route_lock);
			pthread_mutex_lock(&b->out_lock);
			continue; /* the sinks may have changed meanwhile */
		}
		/* Out of standby: silence first, the graphs wait meanwhile (route() above has set the
		 * path the warm-up plays on) */
		if (standby) {
			standby = false;
			pthread_mutex_unlock(&b->out_lock);
			set_streaming(b, true);
			silent_ms = 0;
			keep_awake(b, true);
			memset(mix, 0, chunk);
			for (unsigned i = 0; i < warmup_chunks && !b->quit; i++) {
				pthread_mutex_lock(&b->hal_out_lock);
				b->out->write(b->out, mix, chunk);
				pthread_mutex_unlock(&b->hal_out_lock);
			}
			pthread_mutex_lock(&b->out_lock);
			continue; /* the sinks may have changed meanwhile */
		}
		/* Graph cycles until each streaming sink has a transfer queued (the quantum may be
		 * smaller than the transfer) */
		for (size_t i = 0; i < SPA_N_ELEMENTS(sinks); i++)
			while (sink_short(sinks[i]) && !b->quit)
				if (!run_cycle(sinks[i]))
					break; /* underrun: what is missing stays silence */
		/* Underruns stay silence */
		bool aec_on = atomic_load(&b->aec_on);
		/* On a Bluetooth headset the headset sets the volume (hands-free volume, AT+VGS):
		 * the speaker's volume, which PipeWire applied, is undone */
		bool sco = atomic_load(&b->sco);
		memset(mix, 0, chunk);
		if (b->enhances)
			memset(speaker, 0, chunk * 2);
		if (aec_on)
			memset(unmixed, 0, chunk * 2);
		/* Nothing but the speaker's sink, and on it only media */
		bool enhance = playing == SINK_SPEAKER && !b->jingle_playing && !sco && !aec_on &&
			       atomic_load(&b->speaker_media) && atomic_load(&b->media_only) &&
			       atomic_load(&b->enhance_on);
		for (size_t i = 0; i < SPA_N_ELEMENTS(sinks); i++) {
			if (!sinks[i]->active)
				continue;
			uint32_t got = sink_read(sinks[i], buf, chunk / 2);
			float unvolume = atomic_load(&sinks[i]->unvolume);
			if (sco)
				for (uint32_t s = 0; s < got; s++)
					mix[s] = SPA_CLAMP(mix[s] + (int32_t)(buf[s] * unvolume), INT16_MIN, INT16_MAX);
			else
				for (uint32_t s = 0; s < got; s++)
					mix[s] = SPA_CLAMP(mix[s] + lrintf(buf[s]), INT16_MIN, INT16_MAX);
			for (uint32_t s = 0; aec_on && s < got; s++)
				unmixed[s] += buf[s] * unvolume;
			if (sinks[i] == &b->speaker && b->enhances)
				for (uint32_t s = 0; s < got; s++)
					speaker[s] = buf[s] / 32768.0f;
		}
		/* A sound of a call (jingle_start), on top of what the sinks play */
		struct jingle_played *played = NULL;
		if (b->jingle_playing) {
			size_t n = SPA_MIN(chunk / 4, b->jingle_frames - b->jingle_pos);
			for (size_t s = 0; s < n * 2; s++) {
				int16_t j = b->jingle->pcm[(b->jingle_pos * 2 + s) % (b->jingle->frames * 2)];
				mix[s] = SPA_CLAMP(mix[s] + (int32_t)(j * b->jingle_gain), INT16_MIN, INT16_MAX);
			}
			b->jingle_pos += n;
			if (b->jingle_pos == b->jingle_frames) {
				b->jingle_playing = false;
				played = g_new(struct jingle_played, 1);
				*played = (struct jingle_played){b, b->jingle_gen};
			}
		}
		pthread_mutex_unlock(&b->out_lock);
		/* The headset changes its profile: what comes to the speaker is meant for the headset */
		int quiet = atomic_load(&b->quiet_ms);
		if (quiet > 0 && !sco) {
			memset(mix, 0, chunk);
			if (aec_on)
				memset(unmixed, 0, chunk * 2);
			/* not over a new value set meanwhile */
			atomic_compare_exchange_strong(&b->quiet_ms, &quiet, SPA_MAX(quiet - (int)chunk_ms, 0));
			memset(speaker, 0, sizeof(speaker));
		}
		if (b->enhances)
			enhance_mix(b, &enhanced, speaker, mix, chunk / 4, enhance);
		if (aec_on) {
			for (size_t s = 0; s < chunk / 2; s++)
				ref[s] = SPA_CLAMP(unmixed[s], INT16_MIN, INT16_MAX);
			echo_reference(b, ref, chunk / 4);
			referencing = true;
		} else if (referencing) {
			echo_reference_reset(b);
			referencing = false;
		}
		pthread_mutex_lock(&b->hal_out_lock);
		/* hal_sco() held the lock and replaced the stream: this transfer was mixed for the other
		 * one. The headset's, with the volume undone, must not come out of the speaker (heard as
		 * a burst at full volume when hands-free ended, 2026-12-15). */
		if (sco != atomic_load(&b->sco))
			memset(mix, 0, chunk);
		b->out->write(b->out, mix, chunk);
		pthread_mutex_unlock(&b->hal_out_lock);
		bool silent = !mix[0] && !memcmp(mix, mix + 1, chunk - sizeof *mix);
		enhanced.silent = silent;
		silent_ms = silent ? SPA_MIN(silent_ms + chunk_ms, (size_t)AWAKE_SILENCE_MS) : 0;
		keep_awake(b, silent_ms < AWAKE_SILENCE_MS);
		if (played) /* its last transfer is with the HAL */
			g_idle_add(on_jingle_played, played);
		/* After the write: the HAL sets its path (both amplifiers on) when it leaves standby
		 * or changes the routing, so a speakerphone conversation checks about twice a second */
		writes++;
		if (atomic_load(&b->speakerphone)) {
			if ((!earpiece_amp_off || writes % 24 == 0) && !set_earpiece_amp(false))
				earpiece_amp_off = true;
		} else if (earpiece_amp_off) {
			/* Back to the HAL's speaker path; on another route the HAL has set it itself */
			if (atomic_load(&b->speaker_routed))
				set_earpiece_amp(true);
			earpiece_amp_off = false;
		}
		pthread_mutex_lock(&b->out_lock);
	}
	pthread_mutex_unlock(&b->out_lock);
	return NULL;
}

static void add_ms(struct timespec *t, long ms)
{
	t->tv_sec += ms / 1000;
	t->tv_nsec += (ms % 1000) * 1000000;
	if (t->tv_nsec >= 1000000000) {
		t->tv_sec++;
		t->tv_nsec -= 1000000000;
	}
}

/* A HAL input that gives no data: after this many failed reads in a row it goes to standby and
 * the next read comes after a pause, twice as long after each further failure up to the longest.
 * MediaTek's HAL keeps retrying a capture PCM that does not start in a read thread of its own,
 * without a pause (measured 2026-12-03, DSP_Capture_Raw refused by the kernel: 140 % CPU, and
 * tinyalsa's "start error" on stderr filled the journal at about 2.4 MB/s); standby ends that. */
#ifndef IN_FAILS_MAX
#define IN_FAILS_MAX 5
#endif
#ifndef IN_RETRY_MS
#define IN_RETRY_MS 1000
#endif
#ifndef IN_RETRY_MAX_MS
#define IN_RETRY_MAX_MS 16000
#endif

/* Whether the Bluetooth chip has handed over any of the headset's voice yet: the BTCVSD driver
 * says so (read only; its count starts anew when the HAL opens the PCM device, which the first
 * read after hal_sco() does, so ask after a read). Without that control: yes. */
static bool sco_voice_arrives(void)
{
	snd_ctl_t *ctl;
	if (snd_ctl_open(&ctl, "hw:0", SND_CTL_READONLY) < 0)
		return true;
	snd_ctl_elem_id_t *id;
	snd_ctl_elem_value_t *value;
	snd_ctl_elem_id_alloca(&id);
	snd_ctl_elem_value_alloca(&value);
	snd_ctl_elem_id_set_interface(id, SND_CTL_ELEM_IFACE_MIXER);
	snd_ctl_elem_id_set_name(id, "BTCVSD Rx Irq Received Switch");
	snd_ctl_elem_value_set_id(value, id);
	bool arrives = snd_ctl_elem_read(ctl, value) < 0 || snd_ctl_elem_value_get_boolean(value, 0);
	snd_ctl_close(ctl);
	return arrives;
}

/* A headset on SCO may send exact zeros while nobody speaks (its noise suppression), the same
 * as the headset's source gives before its voice arrives. Its zeros become the least noise there
 * is (±1, about -90 dBFS, inaudible): a recording can tell when the link stands (plinius-dictate
 * waits for that before the voice assistant asks to speak). Only once the voice arrives: that is
 * half a second to two seconds after the HAL went to SCO (measured), and who is asked to speak
 * before that loses the first words. */
static void headset_floor(int16_t *s, size_t samples)
{
	for (size_t i = 0; i < samples; i++)
		if (!s[i])
			s[i] = i & 1 ? 1 : -1;
}

/* Sources (the microphone, a Bluetooth headset's microphone): read() whole HAL periods (smaller
 * reads still wait a full period), then run as many graph cycles per streaming source as there
 * are graph periods queued, each after the last one took its data. Both share one HAL input. */
static void *capture_thread(void *data)
{
	struct bridge *b = data;
	struct port *sources[] = {&b->microphone, &b->bt_mic};
	size_t chunk = b->microphone.chunk; /* the headset's source has the same */
	int16_t hal[CHUNK_MAX], buf[CHUNK_MAX / 2], cancelled[CHUNK_MAX / 2 + AEC_BLOCK];
	static const int16_t quiet[CHUNK_MAX / 2];
	unsigned fails = 0;        /* failed reads in a row */
	long retry_ms = IN_RETRY_MS; /* the next pause after a failed read */

	pthread_mutex_lock(&b->in_lock);
	while (!b->quit) {
		bool mic = b->microphone.active, headset = b->bt_mic.active;
		if (!mic && !headset) {
			/* A new recording tries at once */
			fails = 0;
			retry_ms = IN_RETRY_MS;
			pthread_mutex_lock(&b->hal_in_lock);
			b->in->common.standby(&b->in->common);
			pthread_mutex_unlock(&b->hal_in_lock);
			for (size_t i = 0; i < SPA_N_ELEMENTS(sources); i++)
				spa_ringbuffer_init(&sources[i]->ring);
			pthread_cond_wait(&b->in_cond, &b->in_lock);
			continue;
		}
		pthread_mutex_unlock(&b->in_lock);
		/* The stream and its channels change with hal_sco() */
		pthread_mutex_lock(&b->hal_in_lock);
		uint32_t channels = b->in_channels;
		ssize_t n = b->in->read(b->in, hal, chunk * channels);
		/* As the HAL was during this read: what it read before hal_sco() is the phone's microphone */
		bool sco = atomic_load(&b->sco);
		if (n > 0 && headset && sco && !b->sco_voice)
			b->sco_voice = sco_voice_arrives();
		bool voice = b->sco_voice;
		pthread_mutex_unlock(&b->hal_in_lock);
		/* One microphone of the two: the upper one in a speakerphone conversation */
		if (n > 0) {
			uint32_t ch = channels == 2 && atomic_load(&b->speakerphone) ? 1 : 0;
			n /= channels;
			for (ssize_t s = 0; s < n / 2; s++)
				buf[s] = hal[s * channels + ch];
		}
		const void *data = buf;
		size_t size = n > 0 ? (size_t)n : 0;
		if (mic && size && atomic_load(&b->aec_on)) {
			size = echo_cancel(b, buf, size / 2, cancelled);
			data = cancelled;
		}
		if (n > 0 && headset && sco && voice)
			headset_floor(buf, (size_t)n / 2);
		/* The headset's source carries only the headset: silence until the HAL is on SCO, never
		 * the phone's microphone */
		const void *headset_data = sco ? (const void *)buf : (const void *)quiet;
		pthread_mutex_lock(&b->in_lock);
		if (n <= 0) {
			if (++fails < IN_FAILS_MAX) {
				/* No data from the HAL (path not available): do not spin */
				pthread_mutex_unlock(&b->in_lock);
				struct timespec pause = {0, 20 * 1000000};
				nanosleep(&pause, NULL);
				pthread_mutex_lock(&b->in_lock);
				continue;
			}
			/* Still none: the HAL's input rests until the pause is over (see IN_FAILS_MAX) */
			if (fails == IN_FAILS_MAX)
				fprintf(stderr, "audio-hal-bridge: the microphone gives no data (%zd), trying again "
					"after a pause\n", n);
			pthread_mutex_lock(&b->hal_in_lock);
			b->in->common.standby(&b->in->common);
			pthread_mutex_unlock(&b->hal_in_lock);
			struct timespec until;
			clock_gettime(CLOCK_REALTIME, &until);
			add_ms(&until, retry_ms);
			while (!b->quit && (b->microphone.active || b->bt_mic.active))
				if (pthread_cond_timedwait(&b->in_cond, &b->in_lock, &until) == ETIMEDOUT)
					break;
			retry_ms = retry_ms * 2 > IN_RETRY_MAX_MS ? IN_RETRY_MAX_MS : retry_ms * 2;
			continue;
		}
		if (fails >= IN_FAILS_MAX)
			fprintf(stderr, "audio-hal-bridge: the microphone gives data again\n");
		fails = 0;
		retry_ms = IN_RETRY_MS;
		if (b->microphone.active)
			ring_write(&b->microphone, data, size);
		if (b->bt_mic.active)
			ring_write(&b->bt_mic, headset_data, n);
		for (size_t i = 0; i < SPA_N_ELEMENTS(sources); i++) {
			struct port *p = sources[i];
			while (ring_fill(p) >= p->period && p->active && !b->quit)
				if (!run_cycle(p))
					break; /* the graph did not run: try again after the next read */
		}
	}
	pthread_mutex_unlock(&b->in_lock);
	return NULL;
}

/* The FM source's HAL stream stays open this long after the last recording stopped: the app
 * reconnects when it changes its pipeline, and the FM path takes a moment to start */
#define FM_LINGER_MS 2000
/* After the HAL refused the FM input, the next attempt comes this much later */
#define FM_RETRY_MS 1000

static struct audio_stream_in *open_fm(struct bridge *b)
{
	struct audio_config cfg = {.sample_rate = RATE, .channel_mask = AUDIO_CHANNEL_IN_STEREO,
				   .format = AUDIO_FORMAT_PCM_16_BIT};
	struct audio_stream_in *in = NULL;
	int err = b->dev->open_input_stream(b->dev, 3, AUDIO_DEVICE_IN_FM_TUNER, &cfg, &in, AUDIO_INPUT_FLAG_NONE,
					    NULL, AUDIO_SOURCE_FM_TUNER);
	if (err || !in) {
		fprintf(stderr, "audio-hal-bridge: no FM input (%d), the HAL suggests %u Hz, mask %#x, format %#x\n",
			err, cfg.sample_rate, cfg.channel_mask, cfg.format);
		return NULL;
	}
	if (cfg.sample_rate != RATE || cfg.channel_mask != AUDIO_CHANNEL_IN_STEREO || cfg.format != AUDIO_FORMAT_PCM_16_BIT) {
		fprintf(stderr, "audio-hal-bridge: FM input at %u Hz, mask %#x, format %#x: not taken\n",
			cfg.sample_rate, cfg.channel_mask, cfg.format);
		b->dev->close_input_stream(b->dev, in);
		return NULL;
	}
	pw_log_info("FM input open, HAL buffer %zu bytes", in->common.get_buffer_size(&in->common));
	return in;
}

/* The FM source: while it streams, read the HAL's FM input and run graph cycles as the capture
 * thread does. Without an FM path (the HAL refused it) it delivers silence in real time, so the
 * app's pipeline keeps running and the sound comes as soon as the path does. */
static void *fm_thread(void *data)
{
	struct bridge *b = data;
	struct port *p = &b->fm;
	static int16_t hal[CHUNK_MAX / 2];
	static const int16_t quiet[CHUNK_MAX / 2];
	struct timespec retry = {0, 0};

	pthread_mutex_lock(&b->fm_lock);
	while (!b->quit) {
		if (!p->active) {
			if (!b->fm_in) {
				spa_ringbuffer_init(&p->ring);
				pthread_cond_wait(&b->fm_cond, &b->fm_lock);
				continue;
			}
			struct timespec until;
			clock_gettime(CLOCK_REALTIME, &until);
			add_ms(&until, FM_LINGER_MS);
			while (!p->active && !b->quit)
				if (pthread_cond_timedwait(&b->fm_cond, &b->fm_lock, &until) == ETIMEDOUT)
					break;
			if (p->active || b->quit)
				continue;
			struct audio_stream_in *in = b->fm_in;
			b->fm_in = NULL;
			pthread_mutex_unlock(&b->fm_lock);
			b->dev->close_input_stream(b->dev, in);
			pw_log_info("FM input closed");
			pthread_mutex_lock(&b->fm_lock);
			continue;
		}
		pthread_mutex_unlock(&b->fm_lock);
		if (!b->fm_in) {
			struct timespec now;
			clock_gettime(CLOCK_MONOTONIC, &now);
			if (now.tv_sec > retry.tv_sec || (now.tv_sec == retry.tv_sec && now.tv_nsec >= retry.tv_nsec)) {
				b->fm_in = open_fm(b);
				if (!b->fm_in) {
					retry = now;
					add_ms(&retry, FM_RETRY_MS);
				}
			}
		}
		ssize_t n = b->fm_in ? b->fm_in->read(b->fm_in, hal, p->chunk) : -1;
		const void *data = hal;
		if (n <= 0) {
			struct timespec pause = {0, (long)(p->chunk / p->frame_size) * 1000000000L / RATE};
			nanosleep(&pause, NULL);
			data = quiet;
			n = (ssize_t)p->chunk;
		}
		pthread_mutex_lock(&b->fm_lock);
		if (p->active)
			ring_write(p, data, (uint32_t)n);
		while (ring_fill(p) >= p->period && p->active && !b->quit)
			if (!run_cycle(p))
				break;
	}
	struct audio_stream_in *in = b->fm_in;
	b->fm_in = NULL;
	pthread_mutex_unlock(&b->fm_lock);
	if (in)
		b->dev->close_input_stream(b->dev, in);
	return NULL;
}

static void on_process(void *data)
{
	struct port *p = data;
	struct pw_buffer *b = pw_stream_dequeue_buffer(p->stream);
	if (!b)
		return;
	struct spa_data *d = &b->buffer->datas[0];
	if (!d->data)
		goto done;

	pthread_mutex_lock(p->lock);
	if (p->playback) {
		uint32_t offset = SPA_MIN(d->chunk->offset, d->maxsize);
		uint32_t size = SPA_MIN(d->chunk->size, d->maxsize - offset);
		ring_write(p, SPA_PTROFF(d->data, offset, void), size);
		pthread_cond_signal(p->cond);
	} else {
		uint32_t want = d->maxsize;
		if (b->requested) {
			want = SPA_MIN((uint32_t)b->requested * p->frame_size, want);
			p->period = SPA_MIN(want, (uint32_t)CHUNK_MAX);
		}
		uint32_t got = ring_read(p, d->data, want);
		d->chunk->offset = 0;
		d->chunk->stride = p->frame_size;
		d->chunk->size = got;
		pthread_cond_signal(p->cond);
	}
	pthread_mutex_unlock(p->lock);
done:
	pw_stream_queue_buffer(p->stream, b);
}

static void on_state_changed(void *data, enum pw_stream_state old, enum pw_stream_state state, const char *error)
{
	struct port *p = data;
	pw_log_info("%s: %s -> %s%s%s", p->name, pw_stream_state_as_string(old), pw_stream_state_as_string(state),
		    error ? ": " : "", error ? error : "");
	pthread_mutex_lock(p->lock);
	p->active = state == PW_STREAM_STATE_STREAMING;
	pthread_cond_signal(p->cond);
	pthread_mutex_unlock(p->lock);
	/* The headphones start with the speaker's volume, every time they are plugged in (what
	 * WirePlumber restored for them is overwritten) */
	struct bridge *b = p->bridge;
	if (p == &b->phones && b->phones_fresh && state == PW_STREAM_STATE_PAUSED) {
		b->phones_fresh = false;
		float volume = b->speaker.volume, channel = atomic_load(&b->speaker.channel);
		float channels[2] = {channel, channel};
		pw_stream_set_control(p->stream, SPA_PROP_volume, 1, &volume,
				      SPA_PROP_channelVolumes, p->channels, channels, 0);
		pw_log_info("%s: the speaker's volume %.2f x %.2f", p->name, volume, channel);
	}
}

/* The call volume: in a mobile call the voice goes from the modem to the codec inside the device,
 * past PipeWire, and the HAL sets its level in the modem's speech path (MTK: setVoiceVolume →
 * SetDownlinkGain). Android's audio policy hands it the call volume index as index / max at the
 * start of every call and on each change; the HAL rounds volume * 7 to its 7 steps of
 * SpeechVol_AudioParam.xml (0.60 → step 3, 0.66 → step 4 of 0..6, measured 2026-11-02).
 * As on Android the call has a volume of its own, not the media's: during a call the sink the
 * volume keys change shows it (slider position = step / 7, as the cube root of the linear gain
 * PipeWire applies), each change moves one step at least, and afterwards the sink gets its media
 * volume back. Main thread. That is the way without role based volumes; with them the call is a
 * share of the output (apply_role_call_volume). */
#define CALL_STEPS 7
#define CALL_STEP_DEFAULT 6

static char *call_volume_path(void)
{
	return g_build_filename(g_get_user_state_dir(), "audio-hal-bridge", "call-volume", NULL);
}

static void load_call_volume(struct bridge *b)
{
	char *path = call_volume_path(), *text = NULL;
	b->call_step = CALL_STEP_DEFAULT;
	if (g_file_get_contents(path, &text, NULL, NULL)) {
		int step = atoi(text);
		if (step >= 1 && step <= CALL_STEPS)
			b->call_step = step;
	}
	g_free(text);
	g_free(path);
}

static void save_call_volume(struct bridge *b)
{
	char *path = call_volume_path(), *dir = g_path_get_dirname(path), text[16];
	snprintf(text, sizeof(text), "%d\n", b->call_step);
	if (g_mkdir_with_parents(dir, 0700) || !g_file_set_contents(path, text, -1, NULL))
		fprintf(stderr, "audio-hal-bridge: cannot save the call volume in %s\n", path);
	g_free(dir);
	g_free(path);
}

/* Sets a sink's channel volumes, as WirePlumber would */
static void set_sink_channel(struct bridge *b, struct port *p, float channel)
{
	float values[2] = {channel, channel};
	pw_thread_loop_lock(b->loop);
	if (p->stream) /* the headphones' sink goes away with the plug */
		pw_stream_set_control(p->stream, SPA_PROP_channelVolumes, p->channels, values, 0);
	pw_thread_loop_unlock(b->loop);
}

/* The gain of a call's sounds. A headset in hands-free sets its own volume. */
static float call_sound_gain(struct bridge *b)
{
	if (atomic_load(&b->sco))
		return 1.0f;
	float slider = atomic_load(&b->role_phone_gain) >= 0.0f ? b->voice_applied : (float)b->call_step / CALL_STEPS;
	slider = SPA_CLAMP(slider, 1.0f / CALL_STEPS, 1.0f);
	return powf(10.0f, (slider - 1.0f) * CALL_SOUND_RANGE_DB / 20.0f);
}

/* The call volume changed: a sound that plays follows it (the ringback tone lasts) */
static void call_sound_volume(struct bridge *b)
{
	float gain = call_sound_gain(b);
	pthread_mutex_lock(&b->out_lock);
	if (b->jingle_playing)
		b->jingle_gain = gain;
	pthread_mutex_unlock(&b->out_lock);
}

static void apply_call_volume(struct bridge *b, const char *why)
{
	float volume = (float)b->call_step / CALL_STEPS;
	pthread_mutex_lock(&b->route_lock);
	int ret = b->dev->set_voice_volume(b->dev, volume);
	pthread_mutex_unlock(&b->route_lock);
	fprintf(stderr, "audio-hal-bridge: call volume %d/%d (%s)%s\n", b->call_step, CALL_STEPS, why,
		ret ? " failed" : "");
	call_sound_volume(b);
}

/* With role based volumes the call is a share of the output like every role (the volume keys
 * change the output, the call channel sets the ratio): voice volume = output slider times call
 * channel slider. PipeWire shows a gain as its cube root, so the product of the sliders is the
 * slider of the product of the gains, which is what the role sink of a stream would give. The
 * keys' sink keeps its own volume through the call. Never below the first step: the keys cannot
 * silence the other side. A Bluetooth headset in hands-free takes the call channel as its own
 * volume (hf_volume_update): the modem's voice goes to it at full level, as Android's audio
 * policy does for SCO ("volume is managed by the headset"), or the slider counted twice. Without
 * SCO yet, a headset's call has the call channel alone. */
static void apply_role_call_volume(struct bridge *b, float role_gain, bool start)
{
	struct port *p = atomic_load(&b->volume_port);
	bool headset = !p && atomic_load(&b->sco);
	float volume = headset ? 1.0f : cbrtf(role_gain) * (p ? cbrtf(atomic_load(&p->gain)) : 1.0f);
	volume = SPA_CLAMP(volume, 1.0f / CALL_STEPS, 1.0f);
	if (!start && fabsf(volume - b->voice_applied) < 0.005f)
		return;
	b->voice_applied = volume;
	pthread_mutex_lock(&b->route_lock);
	int ret = b->dev->set_voice_volume(b->dev, volume);
	pthread_mutex_unlock(&b->route_lock);
	if (headset)
		fprintf(stderr, "audio-hal-bridge: call volume %.2f, the headset's own volume is the call channel %.2f (%s)%s\n",
			volume, cbrtf(role_gain), start ? "call start" : "change", ret ? " failed" : "");
	else
		fprintf(stderr, "audio-hal-bridge: call volume %.2f = output %s x call channel %.2f (%s)%s\n", volume,
			p ? p->name : "headset", cbrtf(role_gain), start ? "call start" : "change", ret ? " failed" : "");
	call_sound_volume(b);
}

static void hf_volume_update(struct bridge *b);

static gboolean call_volume_update(gpointer data)
{
	struct bridge *b = data;
	atomic_store(&b->voice_scheduled, false);
	hf_volume_update(b);
	pthread_mutex_lock(&b->route_lock);
	bool call = b->call;
	pthread_mutex_unlock(&b->route_lock);

	float role_gain = atomic_load(&b->role_phone_gain);
	if (role_gain >= 0.0f && (call || b->call_on)) {
		/* Role based: the call channel came up during a call that showed the call volume on
		 * the keys' sink: that sink gets its own volume back */
		if (b->call_port) {
			set_sink_channel(b, b->call_port, b->media_channel);
			b->call_port = NULL;
		}
		bool start = call && !b->call_on;
		b->call_on = call;
		if (call)
			apply_role_call_volume(b, role_gain, start);
		return G_SOURCE_REMOVE;
	}

	if (call && !b->call_on) {
		/* The call starts: the keys' sink shows the call volume, unless they change a headset */
		struct port *p = atomic_load(&b->volume_port);
		b->call_on = true;
		b->call_port = p;
		if (p) {
			b->media_channel = atomic_load(&p->channel);
			float step = (float)b->call_step / CALL_STEPS;
			set_sink_channel(b, p, step * step * step);
		}
		apply_call_volume(b, "call start");
	} else if (call && b->call_port) {
		/* A change of the slider: one step at least, in its direction */
		struct port *p = b->call_port;
		float slider = cbrtf(atomic_load(&p->gain)) * CALL_STEPS;
		int step = b->call_step;
		if (slider > step + 0.05f)
			step = SPA_MAX(step + 1, (int)lroundf(slider));
		else if (slider < step - 0.05f)
			step = SPA_MIN(step - 1, (int)lroundf(slider));
		step = SPA_CLAMP(step, 1, CALL_STEPS);
		float wanted = (float)step / CALL_STEPS;
		if (fabsf(slider / CALL_STEPS - wanted) > 0.005f)
			set_sink_channel(b, p, wanted * wanted * wanted); /* the slider on the step */
		if (step != b->call_step) {
			b->call_step = step;
			apply_call_volume(b, "keys");
			save_call_volume(b);
		}
	} else if (!call && b->call_on) {
		/* The call ended: the media volume back */
		if (b->call_port)
			set_sink_channel(b, b->call_port, b->media_channel);
		b->call_port = NULL;
		b->call_on = false;
	}
	return G_SOURCE_REMOVE;
}

/* From any thread: the volume of a sink changed */
static void call_volume_schedule(struct bridge *b)
{
	if (!atomic_exchange(&b->voice_scheduled, true))
		g_idle_add(call_volume_update, b);
}

/* Volume changes of the node: PipeWire applies volume times the channel volume (the first
 * channel stands for all, balance aside) */
static void on_control_info(void *data, uint32_t id, const struct pw_stream_control *control)
{
	struct port *p = data;
	if (!p->playback || !control->n_values)
		return;
	if (id == SPA_PROP_volume)
		p->volume = control->values[0];
	else if (id == SPA_PROP_channelVolumes)
		p->channel_volume = control->values[0];
	else
		return;
	float gain = p->volume * p->channel_volume;
	atomic_store(&p->unvolume, gain > 0.001f ? 1.0f / gain : 0.0f);
	atomic_store(&p->gain, gain);
	atomic_store(&p->channel, p->channel_volume);
	call_volume_schedule(p->bridge);
}

static void on_trigger_done(void *data)
{
	struct port *p = data;
	pthread_mutex_lock(p->lock);
	p->cycles++;
	pthread_cond_signal(p->cond);
	pthread_mutex_unlock(p->lock);
}

static const struct pw_stream_events stream_events = {
	PW_VERSION_STREAM_EVENTS,
	.state_changed = on_state_changed,
	.control_info = on_control_info,
	.process = on_process,
	.trigger_done = on_trigger_done,
};

/* What the user sees of the HAL. Node names: plinius-health checks for hal_output, and the
 * WirePlumber hook of this package keeps alerts out of hal_earpiece. */
static void describe_ports(struct bridge *b)
{
	b->speaker = (struct port){.playback = true, .name = "hal_output", .description = "Speaker",
				   .icon = "audio-speakers", .priority = "2000", .channels = 2,
				   .unvolume = 1.0f, .volume = 1.0f, .channel_volume = 1.0f, .gain = 1.0f, .channel = 1.0f};
	b->earpiece = (struct port){.playback = true, .name = "hal_earpiece", .description = "Earpiece",
				    .icon = "phone", .priority = "1000", .channels = 2,
				    .unvolume = 1.0f, .volume = 1.0f, .channel_volume = 1.0f, .gain = 1.0f,
				    .channel = 1.0f};
	/* Above the speaker; WirePlumber makes it the default when it appears (new-device-default.lua) */
	b->phones = (struct port){.playback = true, .name = "hal_headphones", .description = "Headphones",
				      .icon = "audio-headphones", .priority = "2500", .channels = 2,
				      .unvolume = 1.0f, .volume = 1.0f, .channel_volume = 1.0f, .gain = 1.0f,
				      .channel = 1.0f};
	/* Below the earpiece: never the default by itself, the desktop on the monitor picks it */
	b->display = (struct port){.playback = true, .name = "hal_display", .description = "Monitor",
				       .icon = "video-display", .priority = "900", .channels = 2,
				       .unvolume = 1.0f, .volume = 1.0f, .channel_volume = 1.0f, .gain = 1.0f,
				       .channel = 1.0f};
	b->microphone = (struct port){.name = "hal_input", .description = "Microphone",
				      .icon = "audio-input-microphone", .priority = "2000", .channels = 1};
	b->speaker.lock = b->earpiece.lock = b->phones.lock = b->display.lock = &b->out_lock;
	b->speaker.cond = b->earpiece.cond = b->phones.cond = b->display.cond = &b->out_cond;
	b->microphone.lock = &b->in_lock;
	b->microphone.cond = &b->in_cond;
	/* Below the microphone: it becomes the default only when its headset connects (WirePlumber
	 * hook plinius/new-device-default.lua), not by itself */
	b->bt_mic = (struct port){.name = "hal_headset_input", .description = b->headset_name,
				       .icon = "audio-headset", .priority = "1500", .channels = 1};
	b->bt_mic.lock = &b->in_lock;
	b->bt_mic.cond = &b->in_cond;
	/* Far below the microphones: an app picks it by name, it is never the default source */
	b->fm = (struct port){.name = "hal_fm_input", .description = "FM Radio",
			      .icon = "audio-input-line", .priority = "100", .channels = 2};
	b->fm.lock = &b->fm_lock;
	b->fm.cond = &b->fm_cond;
}

/* The I/O handles of the HAL streams: the HAL knows them by these, also in audio patches */
#define OUT_HANDLE 1
#define IN_HANDLE 2

/* The HAL's output on a device, 48 kHz stereo 16 bit; NULL if it offers something else */
static struct audio_stream_out *open_output(struct bridge *b, audio_devices_t device)
{
	struct audio_config cfg = {.sample_rate = RATE, .channel_mask = AUDIO_CHANNEL_OUT_STEREO,
				   .format = AUDIO_FORMAT_PCM_16_BIT};
	struct audio_stream_out *out = NULL;
	if (b->dev->open_output_stream(b->dev, OUT_HANDLE, device, AUDIO_OUTPUT_FLAG_PRIMARY, &cfg, &out, NULL) || !out)
		return NULL;
	if (cfg.sample_rate != RATE || cfg.channel_mask != AUDIO_CHANNEL_OUT_STEREO || cfg.format != AUDIO_FORMAT_PCM_16_BIT) {
		b->dev->close_output_stream(b->dev, out);
		return NULL;
	}
	return out;
}

/* The HAL's input on a device at 48 kHz: stereo gives both microphones; mono (the lower one, or a
 * headset's) if the HAL has no stereo input there. Sets *channels. */
static struct audio_stream_in *open_input(struct bridge *b, audio_devices_t device, uint32_t *channels)
{
	static const audio_channel_mask_t masks[] = {AUDIO_CHANNEL_IN_STEREO, AUDIO_CHANNEL_IN_MONO};
	for (size_t i = 0; i < SPA_N_ELEMENTS(masks); i++) {
		struct audio_config cfg = {.sample_rate = RATE, .channel_mask = masks[i],
					   .format = AUDIO_FORMAT_PCM_16_BIT};
		struct audio_stream_in *in = NULL;
		if (b->dev->open_input_stream(b->dev, IN_HANDLE, device, &cfg, &in, AUDIO_INPUT_FLAG_NONE, NULL, AUDIO_SOURCE_MIC) ||
		    !in)
			continue;
		if (cfg.sample_rate != RATE || cfg.channel_mask != masks[i] || cfg.format != AUDIO_FORMAT_PCM_16_BIT) {
			b->dev->close_input_stream(b->dev, in);
			continue;
		}
		*channels = audio_channel_count_from_in_mask(masks[i]);
		return in;
	}
	return NULL;
}

/* Qualcomm's HAL routes only through audio patches (see top) */
static bool routes_by_patch(const struct hw_module_t *mod, const struct audio_hw_device *dev)
{
	return mod->name && strstr(mod->name, "QTI") && dev->common.version >= AUDIO_DEVICE_API_VERSION_3_0 &&
	       dev->create_audio_patch;
}

static int open_hal(struct bridge *b)
{
	const hw_module_t *mod = NULL;
	if (hw_get_module_by_class(AUDIO_HARDWARE_MODULE_ID, AUDIO_HARDWARE_MODULE_ID_PRIMARY, &mod) || !mod) {
		fprintf(stderr, "audio-hal-bridge: no primary audio HAL\n");
		return -1;
	}
	if (mod->methods->open(mod, AUDIO_HARDWARE_INTERFACE, (struct hw_device_t **)&b->dev) || !b->dev ||
	    b->dev->init_check(b->dev)) {
		fprintf(stderr, "audio-hal-bridge: cannot open the audio HAL\n");
		return -1;
	}
	b->dev->set_mode(b->dev, AUDIO_MODE_NORMAL);
	b->patches = routes_by_patch(mod, b->dev);
	b->out_patch = b->in_patch = AUDIO_PATCH_HANDLE_NONE;
	b->patched_out = b->patched_in = AUDIO_DEVICE_NONE;
	b->patched_call = false;

	b->out = open_output(b, AUDIO_DEVICE_OUT_SPEAKER);
	if (!b->out) {
		fprintf(stderr, "audio-hal-bridge: no 48 kHz stereo output stream\n");
		return -1;
	}
	b->speaker.chunk = b->earpiece.chunk = b->phones.chunk = b->display.chunk =
		b->out->common.get_buffer_size(&b->out->common);

	b->in = open_input(b, AUDIO_DEVICE_IN_BUILTIN_MIC, &b->in_channels);
	if (!b->in) {
		fprintf(stderr, "audio-hal-bridge: no 48 kHz input stream\n");
		return -1;
	}
	/* The node is mono: bytes per HAL transfer of the channel it takes */
	b->microphone.chunk = b->in->common.get_buffer_size(&b->in->common) / b->in_channels;
	b->bt_mic.chunk = b->microphone.chunk; /* fed from the same HAL reads */

	/* The FM input opens only while it is recorded: its transfers are taken as 1024 frames, the
	 * default below (the HAL's read() waits until it has them) */
	b->has_fm = access("/dev/fm", F_OK) == 0;
	b->fm.chunk = 0;

	struct port *ports[] = {&b->speaker, &b->earpiece, &b->phones, &b->display, &b->microphone, &b->bt_mic, &b->fm};
	for (size_t i = 0; i < SPA_N_ELEMENTS(ports); i++) {
		struct port *p = ports[i];
		p->frame_size = p->channels * 2;
		if (p->chunk == 0 || p->chunk > CHUNK_MAX)
			p->chunk = 1024 * p->frame_size;
		p->chunk -= p->chunk % p->frame_size;
		p->period = p->chunk;
	}
	if (b->enhances) { /* as many frames, twice the bytes */
		b->speaker.f32 = true;
		b->speaker.frame_size *= 2;
		b->speaker.chunk *= 2;
		b->speaker.period = b->speaker.chunk;
	}
	return 0;
}

static int connect_port(struct bridge *b, struct port *p)
{
	p->bridge = b;
	char latency[32], quantum[16], rate[16], media_name[64];
	snprintf(latency, sizeof(latency), "%zu/%u", p->chunk / p->frame_size, RATE);
	snprintf(quantum, sizeof(quantum), "%zu", p->chunk / p->frame_size);
	snprintf(rate, sizeof(rate), "%u", RATE);
	/* WirePlumber keeps the volume under media.name: "audio-hal-bridge speaker" since 0.1 */
	int len = snprintf(media_name, sizeof(media_name), "audio-hal-bridge %s", p->description);
	for (int i = 0; i < len && i < (int)sizeof(media_name); i++)
		media_name[i] = g_ascii_tolower(media_name[i]);
	struct pw_properties *props = pw_properties_new(
		PW_KEY_MEDIA_CLASS, p->playback ? "Audio/Sink" : "Audio/Source",
		PW_KEY_NODE_NAME, p->name,
		PW_KEY_NODE_DESCRIPTION, p->description,
		PW_KEY_DEVICE_ICON_NAME, p->icon,
		PW_KEY_NODE_LATENCY, latency,
		/* One graph cycle per HAL transfer, paced by the hardware like a sound card driver.
		 * With a smaller quantum two cycles would run back to back per transfer, and the
		 * apps missed the second one (xruns, lost audio: measured with pw-top) */
		PW_KEY_NODE_FORCE_QUANTUM, quantum,
		PW_KEY_NODE_FORCE_RATE, rate,
		"priority.session", p->priority,
		"priority.driver", "2000",
		NULL);
	if (p == &b->bt_mic || p == &b->phones) /* plinius/new-device-default.lua: a device that just connected */
		pw_properties_set(props, "audio-hal-bridge.headset", "true");
	/* No input to choose: the gvc of Settings and Phosh skips it (their patches), the radio
	 * app opens it by name through Pulse, plinius-callfocus counts it as no recording */
	if (p == &b->fm)
		pw_properties_set(props, "plinius.hidden", "true");
	spa_ringbuffer_init(&p->ring);
	p->stream = pw_stream_new_simple(pw_thread_loop_get_loop(b->loop), media_name, props, &stream_events, p);
	if (!p->stream)
		return -1;

	uint8_t buffer[1024];
	struct spa_pod_builder builder = SPA_POD_BUILDER_INIT(buffer, sizeof(buffer));
	struct spa_audio_info_raw info = SPA_AUDIO_INFO_RAW_INIT(.format = p->f32 ? SPA_AUDIO_FORMAT_F32_LE
										: SPA_AUDIO_FORMAT_S16_LE,
								.channels = p->channels, .rate = RATE);
	if (p->channels == 2) {
		info.position[0] = SPA_AUDIO_CHANNEL_FL;
		info.position[1] = SPA_AUDIO_CHANNEL_FR;
	} else {
		info.position[0] = SPA_AUDIO_CHANNEL_MONO;
	}
	const struct spa_pod *params[1] = {spa_format_audio_raw_build(&builder, SPA_PARAM_EnumFormat, &info)};
	return pw_stream_connect(p->stream, p->playback ? PW_DIRECTION_INPUT : PW_DIRECTION_OUTPUT, PW_ID_ANY,
				 PW_STREAM_FLAG_MAP_BUFFERS | PW_STREAM_FLAG_DRIVER, params, 1);
}

/* A conversation in an app over the speaker: upper microphone, earpiece amplifier off. Not in a
 * mobile call, whose voice the modem's path handles. Call with route_lock held. */
static void update_speakerphone(struct bridge *b)
{
	bool on = atomic_load(&b->aec_on) && b->routed_out == AUDIO_DEVICE_OUT_SPEAKER && !b->call;
	if (on != atomic_load(&b->speakerphone)) {
		pw_log_info("speakerphone %s", on ? "on" : "off");
		atomic_store(&b->speakerphone, on);
	}
}

/* Routes a HAL stream with an audio patch, as Android's audio policy does: the output as source
 * to the device, or the device as source to the input. The patch made first is changed from then
 * on (the HAL keeps it while it runs, also across a new stream of the same handle). Returns 0 or
 * the HAL's error. Call with route_lock held. */
static int patch_stream(struct bridge *b, audio_patch_handle_t *handle, audio_devices_t device, bool output)
{
	struct audio_port_config mix = {
		.role = output ? AUDIO_PORT_ROLE_SOURCE : AUDIO_PORT_ROLE_SINK,
		.type = AUDIO_PORT_TYPE_MIX,
		.ext.mix = {.hw_module = AUDIO_MODULE_HANDLE_NONE, .handle = output ? OUT_HANDLE : IN_HANDLE},
	};
	struct audio_port_config port = {
		.role = output ? AUDIO_PORT_ROLE_SINK : AUDIO_PORT_ROLE_SOURCE,
		.type = AUDIO_PORT_TYPE_DEVICE,
		.ext.device = {.hw_module = AUDIO_MODULE_HANDLE_NONE, .type = device},
	};
	if (output)
		mix.ext.mix.usecase.stream = AUDIO_STREAM_DEFAULT;
	else
		mix.ext.mix.usecase.source = AUDIO_SOURCE_MIC;
	int err = b->dev->create_audio_patch(b->dev, 1, output ? &mix : &port, 1, output ? &port : &mix, handle);
	if (err)
		pw_log_warn("%s patch to %#x refused (%d)", output ? "output" : "input", device, err);
	return err;
}

/* The patches for out and in, as the audio policy makes them: only for a change, since in a call
 * each one switches the call's devices anew, and anew when call mode begins or ends: the output's
 * patch in call mode starts the call's voice path. A refused patch is tried again next time. */
static void patch_streams(struct bridge *b, audio_devices_t out, audio_devices_t in)
{
	bool mode = b->call != b->patched_call;
	bool out_ok = !mode && out == b->patched_out, in_ok = !mode && in == b->patched_in;
	if (!out_ok && !patch_stream(b, &b->out_patch, out, true))
		b->patched_out = out, out_ok = true;
	if (!in_ok && !patch_stream(b, &b->in_patch, in, false))
		b->patched_in = in, in_ok = true;
	if (!out_ok)
		b->patched_out = AUDIO_DEVICE_NONE;
	if (!in_ok)
		b->patched_in = AUDIO_DEVICE_NONE;
	b->patched_call = b->call;
}

/* Routes the HAL streams by jack, call state and the sinks in use. Call with route_lock held. */
static void route(struct bridge *b)
{
	char value[64];
	audio_devices_t out, in;
	if (atomic_load(&b->sco)) {
		out = AUDIO_DEVICE_OUT_BLUETOOTH_SCO;
		in = AUDIO_DEVICE_IN_BLUETOOTH_SCO_HEADSET;
	} else {
		if (b->headphones)
			out = b->headset_mic ? AUDIO_DEVICE_OUT_WIRED_HEADSET : AUDIO_DEVICE_OUT_WIRED_HEADPHONE;
		else if (!b->call && b->display_reported && (b->playing & SINK_DISPLAY))
			out = AUDIO_DEVICE_OUT_AUX_DIGITAL;
		else if (b->call ? !b->call_speaker : b->playing == SINK_EARPIECE)
			out = AUDIO_DEVICE_OUT_EARPIECE;
		else
			out = AUDIO_DEVICE_OUT_SPEAKER;
		in = b->headphones && b->headset_mic ? AUDIO_DEVICE_IN_WIRED_HEADSET : AUDIO_DEVICE_IN_BUILTIN_MIC;
	}
	if (b->patches) {
		patch_streams(b, out, in);
	} else {
		snprintf(value, sizeof(value), "%s=%u", AUDIO_PARAMETER_STREAM_ROUTING, out);
		b->out->common.set_parameters(&b->out->common, value);
		snprintf(value, sizeof(value), "%s=%u", AUDIO_PARAMETER_STREAM_ROUTING, in);
		b->in->common.set_parameters(&b->in->common, value);
	}
	b->routed_out = out;
	atomic_store(&b->speaker_routed, out == AUDIO_DEVICE_OUT_SPEAKER);
	atomic_store(&b->speaker_media, out == AUDIO_DEVICE_OUT_SPEAKER && !b->call);
	tell_earpiece(b);
	update_speakerphone(b);
	pw_log_info("mode %s, output %#x, input %#x", b->call ? "call" : "normal", out, in);
}

/* The first input device whose name ends in "Headset Jack" (ASoC jack of the sound card) */
static int open_jack(void)
{
	DIR *dir = opendir("/dev/input");
	struct dirent *e;
	int fd = -1;
	while (dir && fd < 0 && (e = readdir(dir))) {
		char path[300], name[256] = "";
		if (strncmp(e->d_name, "event", 5))
			continue;
		snprintf(path, sizeof(path), "/dev/input/%s", e->d_name);
		fd = open(path, O_RDONLY | O_CLOEXEC);
		if (fd < 0)
			continue;
		ioctl(fd, EVIOCGNAME(sizeof(name)), name);
		size_t len = strlen(name);
		if (len < 12 || strcmp(name + len - 12, "Headset Jack")) {
			close(fd);
			fd = -1;
		}
	}
	if (dir)
		closedir(dir);
	return fd;
}

/* Tells the HAL that a wired device came or went, as Android's audio policy does before routing
 * to it: the HAL routes only to devices in its list of connected ones (mAvailableOutputDevices)
 * and only then sets the codec's "Headphone Plugged In". Without it, a stream routed to the
 * headphones opens no PCM at all and its writes just sleep (measured 2026-11-17 with a passive
 * USB-C adapter). Call with route_lock held. */
#ifndef AUDIO_PARAMETER_DEVICE_CONNECT
#define AUDIO_PARAMETER_DEVICE_CONNECT "connect"
#endif
#ifndef AUDIO_PARAMETER_DEVICE_DISCONNECT
#define AUDIO_PARAMETER_DEVICE_DISCONNECT "disconnect"
#endif

static void report_wired(struct bridge *b, audio_devices_t *reported, audio_devices_t now)
{
	char value[64];
	if (*reported == now)
		return;
	pthread_mutex_lock(&b->hal_out_lock);
	pthread_mutex_lock(&b->hal_in_lock);
	if (*reported) {
		snprintf(value, sizeof(value), "%s=%u", AUDIO_PARAMETER_DEVICE_DISCONNECT, *reported);
		b->dev->set_parameters(b->dev, value);
	}
	if (now) {
		snprintf(value, sizeof(value), "%s=%u", AUDIO_PARAMETER_DEVICE_CONNECT, now);
		b->dev->set_parameters(b->dev, value);
	}
	pthread_mutex_unlock(&b->hal_in_lock);
	pthread_mutex_unlock(&b->hal_out_lock);
	pw_log_info("wired device %#x -> %#x", *reported, now);
	*reported = now;
}

/* The "Headphones" sink while something is in the jack. Main thread: the streams are made and
 * destroyed under the PipeWire loop's lock, which the jack thread must not take while it holds
 * route_lock (the playback thread takes route_lock under out_lock, the PipeWire thread out_lock
 * under the loop's lock). */
static void follow_plug(struct bridge *b, struct port *p, bool plugged, bool *fresh, const char *what)
{
	pw_thread_loop_lock(b->loop);
	if (plugged && !p->stream) {
		if (fresh)
			*fresh = true;
		if (connect_port(b, p) < 0) {
			fprintf(stderr, "audio-hal-bridge: no %s sink\n", what);
			if (p->stream)
				pw_stream_destroy(p->stream);
			p->stream = NULL;
		}
	} else if (!plugged && p->stream) {
		pw_stream_destroy(p->stream);
		p->stream = NULL;
		pthread_mutex_lock(&b->out_lock);
		p->active = false;
		pthread_cond_signal(&b->out_cond);
		pthread_mutex_unlock(&b->out_lock);
	}
	pw_thread_loop_unlock(b->loop);
}

static gboolean headphones_update(gpointer data)
{
	struct bridge *b = data;
	atomic_store(&b->phones_scheduled, false);
	pthread_mutex_lock(&b->route_lock);
	bool plugged = b->headphones;
	pthread_mutex_unlock(&b->route_lock);
	follow_plug(b, &b->phones, plugged, &b->phones_fresh, "headphones");
	return G_SOURCE_REMOVE;
}

static void jack_state(struct bridge *b)
{
	unsigned long sw[(SW_MAX + 8 * sizeof(long)) / (8 * sizeof(long))] = {0};
	ioctl(b->jack_fd, EVIOCGSW(sizeof(sw)), sw);
#define SW_BIT(n) ((sw[(n) / (8 * sizeof(long))] >> ((n) % (8 * sizeof(long)))) & 1)
	pthread_mutex_lock(&b->route_lock);
	b->headphones = SW_BIT(SW_HEADPHONE_INSERT) || SW_BIT(SW_LINEOUT_INSERT);
	b->headset_mic = SW_BIT(SW_MICROPHONE_INSERT);
	report_wired(b, &b->wired_out, !b->headphones ? 0
		: b->headset_mic ? AUDIO_DEVICE_OUT_WIRED_HEADSET : AUDIO_DEVICE_OUT_WIRED_HEADPHONE);
	report_wired(b, &b->wired_in, b->headphones && b->headset_mic ? AUDIO_DEVICE_IN_WIRED_HEADSET : 0);
	route(b);
	pthread_mutex_unlock(&b->route_lock);
	if (!atomic_exchange(&b->phones_scheduled, true))
		g_idle_add(headphones_update, b);
#undef SW_BIT
}

static void *jack_thread(void *data)
{
	struct bridge *b = data;
	struct input_event ev;
	jack_state(b);
	/* Re-read the whole state at each report (SYN_REPORT): plugs change several switches */
	while (read(b->jack_fd, &ev, sizeof(ev)) == sizeof(ev))
		if (ev.type == EV_SYN && ev.code == SYN_REPORT)
			jack_state(b);
	return NULL;
}

/* ---- A monitor at the USB-C port ---- */

#define EXTCON_DIR "/sys/class/extcon"

/* The display controllers' extcon devices (Qualcomm's msm-ext-disp, one per controller, in the
 * kernel's order), each with a "DP=" line in its state: the index of the first with a monitor
 * plugged, -1 if none has one, -2 if there is no such device (no monitor port). */
static int read_display(void)
{
	struct dirent **names;
	int n = scandir(EXTCON_DIR, &names, NULL, versionsort);
	int found = -2, controller = 0;
	for (int i = 0; i < n; i++) {
		char path[PATH_MAX], line[64];
		snprintf(path, sizeof(path), EXTCON_DIR "/%s/state", names[i]->d_name);
		free(names[i]);
		FILE *f = fopen(path, "re");
		if (!f)
			continue;
		bool dp = false, plugged = false;
		while (fgets(line, sizeof(line), f)) {
			if (!strncmp(line, "DP=", 3)) {
				dp = true;
				plugged = atoi(line + 3) > 0;
			}
		}
		fclose(f);
		if (!dp)
			continue;
		if (found == -2)
			found = -1;
		if (plugged && found < 0)
			found = controller;
		controller++;
	}
	if (n >= 0)
		free(names);
	return found;
}

/* Tells the HAL that the monitor came or went (controller + 1, 0: none), as Android's audio
 * policy does: Qualcomm's HAL connects its DisplayPort only with the controller and stream
 * ("failed to get stream and controller" without them). Call with route_lock held. */
static void report_display(struct bridge *b, int reported)
{
	char value[96];
	if (b->display_reported == reported)
		return;
	pthread_mutex_lock(&b->hal_out_lock);
	pthread_mutex_lock(&b->hal_in_lock);
	if (b->display_reported) {
		snprintf(value, sizeof(value), "%s=%u;controller=%d;stream=0", AUDIO_PARAMETER_DEVICE_DISCONNECT,
			 AUDIO_DEVICE_OUT_AUX_DIGITAL, b->display_reported - 1);
		b->dev->set_parameters(b->dev, value);
	}
	if (reported) {
		snprintf(value, sizeof(value), "%s=%u;controller=%d;stream=0", AUDIO_PARAMETER_DEVICE_CONNECT,
			 AUDIO_DEVICE_OUT_AUX_DIGITAL, reported - 1);
		b->dev->set_parameters(b->dev, value);
	}
	pthread_mutex_unlock(&b->hal_in_lock);
	pthread_mutex_unlock(&b->hal_out_lock);
	pw_log_info("monitor %d -> %d", b->display_reported, reported);
	b->display_reported = reported;
}

/* The "Monitor" sink while a monitor is plugged (main thread, see headphones_update()) */
static gboolean display_update(gpointer data)
{
	struct bridge *b = data;
	atomic_store(&b->display_scheduled, false);
	pthread_mutex_lock(&b->route_lock);
	bool plugged = b->display_reported > 0;
	pthread_mutex_unlock(&b->route_lock);
	follow_plug(b, &b->display, plugged, NULL, "monitor");
	return G_SOURCE_REMOVE;
}

static void display_state(struct bridge *b)
{
	int controller = read_display();
	pthread_mutex_lock(&b->route_lock);
	report_display(b, controller >= 0 ? controller + 1 : 0);
	route(b);
	pthread_mutex_unlock(&b->route_lock);
	if (!atomic_exchange(&b->display_scheduled, true))
		g_idle_add(display_update, b);
}

/* The kernel's uevents (NETLINK_KOBJECT_UEVENT): extcon reports each plug on the controller */
static int open_uevents(void)
{
	struct sockaddr_nl addr = {.nl_family = AF_NETLINK, .nl_groups = 1};
	int fd = socket(AF_NETLINK, SOCK_DGRAM | SOCK_CLOEXEC, NETLINK_KOBJECT_UEVENT);
	if (fd >= 0 && bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
		close(fd);
		fd = -1;
	}
	return fd;
}

static void *display_thread(void *data)
{
	struct bridge *b = data;
	char buf[4096];
	ssize_t n;
	display_state(b);
	/* "change@<path>", then the event's KEY=VALUE strings, each ending in a NUL */
	while ((n = recv(b->uevent_fd, buf, sizeof(buf), 0)) > 0 || (n < 0 && errno == EINTR))
		if (n > 0 && memmem(buf, (size_t)n, "SUBSYSTEM=extcon", 16))
			display_state(b);
	return NULL;
}

/* ---- Voice streams on the microphone: echo cancellation on or off ---- */

static void bt_schedule(struct bridge *b);

/* Roles of voice calls: "Communication" (PipeWire; pipewire-pulse maps PulseAudio's "phone",
 * e.g. GNOME Calls over SIP) and "Phone" */
static bool voice_role(const char *role)
{
	return role && (!strcasecmp(role, "Communication") || !strcasecmp(role, "Phone"));
}

/* Same app: the process if both are known, else the client */
static bool same_app(const struct stream_watch *a, const struct stream_watch *b)
{
	return *a->pid && *b->pid ? !strcmp(a->pid, b->pid) : a->client == b->client;
}

/* A conversation: the stream records with a call's role, or its app also plays */
static bool in_conversation(struct bridge *b, uint32_t node)
{
	for (size_t i = 0; i < VOICE_MAX; i++) {
		const struct stream_watch *s = &b->streams[i];
		if (!s->used || s->id != node || s->playback || s->meter)
			continue;
		if (s->voice)
			return true;
		for (size_t j = 0; j < VOICE_MAX; j++)
			if (b->streams[j].used && b->streams[j].playback && same_app(&b->streams[j], s))
				return true;
	}
	return false;
}

/* Runs in the PipeWire thread, like the registry events */
static void voice_update(struct bridge *b)
{
	bool on = false;
	for (size_t l = 0; l < b->n_mic_links && !on; l++)
		on = in_conversation(b, b->mic_links[l].node);
	on = on && b->aec;
	if (on != atomic_load(&b->aec_on)) {
		pw_log_info("echo cancellation %s", on ? "on" : "off");
		atomic_store(&b->aec_on, on);
		pthread_mutex_lock(&b->route_lock);
		update_speakerphone(b);
		pthread_mutex_unlock(&b->route_lock);
	}
}

/* Whether an object of feedbackd's theme below `it` gives a ringing call the sound `file` */
static bool theme_rings_with(struct spa_json *it, bool object, const char *file, int depth)
{
	bool found = false, call = false, same = false;
	char key[256] = "", value[PATH_MAX];
	const char *v;
	int len;
	while (!object || spa_json_get_string(it, key, sizeof(key)) > 0) {
		if ((len = spa_json_next(it, &v)) <= 0)
			break;
		if (spa_json_is_container(v, len)) {
			struct spa_json sub;
			if (depth >= THEME_DEPTH)
				return false;
			spa_json_enter(it, &sub);
			found = theme_rings_with(&sub, spa_json_is_object(v, len), file, depth + 1) || found;
		} else if (object && spa_json_parse_stringn(v, len, value, sizeof(value)) > 0) {
			call = call || (!strcmp(key, "event-name") && !strcmp(value, RINGTONE_EVENT));
			same = same || (!strcmp(key, "file-name") && !strcmp(value, file));
		}
	}
	return found || (call && same);
}

/* The ringtone picked in Settings (Sounds and Vibration). feedbackd plays a file of one's own
 * without the event id, so the file tells: the one Settings' theme has for a ringing call. A file
 * picked for messages as well counts as the ringtone then: hands-free for a moment does a message
 * no harm, a call that does not ring in the headset does. */
static bool own_ringtone(const char *file)
{
	char *path = g_build_filename(g_get_user_config_dir(), "feedbackd", "themes", "plinius.json", NULL);
	char *data = NULL;
	gsize size = 0;
	struct spa_json it;
	bool ret = g_file_get_contents(path, &data, &size, NULL) &&
		   spa_json_begin_object(&it, data, size) > 0 && theme_rings_with(&it, true, file, 0);
	g_free(data);
	g_free(path);
	return ret;
}

/* The full properties of an app stream: its process and role */
static void on_stream_info(void *data, const struct pw_node_info *info)
{
	struct stream_watch *s = data;
	if (!(info->change_mask & PW_NODE_CHANGE_MASK_PROPS) || !info->props)
		return;
	const char *pid = spa_dict_lookup(info->props, PW_KEY_APP_PROCESS_ID);
	snprintf(s->pid, sizeof(s->pid), "%s", pid ? pid : "");
	s->voice = s->voice || voice_role(spa_dict_lookup(info->props, PW_KEY_MEDIA_ROLE));
	/* Settings' Sound page shows the microphone's level: a stream that only wants peaks, which
	 * pipewire-pulse marks so (PA_STREAM_PEAK_DETECT). It must not put a headset into hands-free:
	 * the music fell to a call's quality while that page was open (2026-12-15) */
	const char *monitor = spa_dict_lookup(info->props, PW_KEY_STREAM_MONITOR);
	/* Nor the inner stream of a filter or loopback, which on_global cannot tell: the registry
	 * leaves the link group out. WirePlumber's loopback for a headset's offloaded source records
	 * from the default source, which is the bridge's headset input then: taken for an app, it kept
	 * the headset in hands-free after every call (Edge 50 Ultra, 2026-12-26) */
	bool inner = spa_dict_lookup(info->props, PW_KEY_NODE_LINK_GROUP) != NULL;
	bool meter = !s->playback && ((monitor && spa_atob(monitor)) || inner);
	if (!s->known || s->meter != meter) {
		s->known = true;
		s->meter = meter;
		bt_schedule(s->bridge); /* a recording, or none after all */
	}
	voice_update(s->bridge);
	/* Arch builds feedbackd without media roles: its ringtone has the role "event" of all its
	 * sounds, the event id tells it apart (pipewire-pulse has it as media.name, too) */
	const char *binary = spa_dict_lookup(info->props, PW_KEY_APP_PROCESS_BINARY);
	const char *event = spa_dict_lookup(info->props, "event.id");
	const char *media = spa_dict_lookup(info->props, PW_KEY_MEDIA_NAME);
	const char *file = spa_dict_lookup(info->props, PW_KEY_MEDIA_FILENAME);
	if (!s->ringtone && s->playback && binary && !strcmp(binary, "feedbackd") &&
	    ((event && !strcmp(event, RINGTONE_EVENT)) || (media && !strcmp(media, RINGTONE_EVENT)) ||
	     (!event && file && own_ringtone(file)))) {
		s->ringtone = true;
		bt_schedule(s->bridge);
	}
}

static const struct pw_node_events stream_watch_events = {
	PW_VERSION_NODE_EVENTS,
	.info = on_stream_info,
};

/* ---- Bluetooth headsets: hands-free through the HAL (see the top) ---- */

static gboolean bt_update(gpointer data);

/* Bluetooth hands-free events go to the journal: rare, and what one needs to know afterwards */
#define bt_log(...) fprintf(stderr, "audio-hal-bridge: " __VA_ARGS__)

/* Queues bt_update() in the main loop, once (any thread) */
static void bt_schedule(struct bridge *b)
{
	if (!atomic_exchange(&b->bt_scheduled, true))
		g_idle_add(bt_update, b);
}

/* A node's profile is a hands-free one */
static bool hfp_profile(const char *profile)
{
	return !strncmp(profile, "headset-head-unit", 17);
}

/* A device's profile index is a hands-free one */
static bool hfp_profile_index(const struct bt_device *d, int index)
{
	return index >= 0 && (index == d->hfp || index == d->hfp_cvsd);
}

static struct bt_device *bt_device_by_id(struct bridge *b, uint32_t id)
{
	for (size_t i = 0; i < BT_MAX; i++)
		if (b->bt_devices[i].used && b->bt_devices[i].id == id)
			return &b->bt_devices[i];
	return NULL;
}

/* The device's sink node (A2DP or hands-free, the name stays) */
static struct bt_node *bt_sink_of(struct bridge *b, uint32_t device)
{
	for (size_t i = 0; i < SPA_N_ELEMENTS(b->bt_nodes); i++)
		if (b->bt_nodes[i].used && b->bt_nodes[i].sink && b->bt_nodes[i].device == device)
			return &b->bt_nodes[i];
	return NULL;
}

/* Volume and channel volumes of a Props object (the first channel stands for all, balance
 * aside): false if it has neither */
static bool props_volumes(const struct spa_pod *props, float *volume, float *channel, uint32_t *n)
{
	float channels[SPA_AUDIO_MAX_CHANNELS];
	bool found = false;
	*volume = 1.0f;
	*n = 0;
	if (!props || !spa_pod_is_object(props))
		return false;
	const struct spa_pod_prop *prop;
	SPA_POD_OBJECT_FOREACH((const struct spa_pod_object *)props, prop) {
		if (prop->key == SPA_PROP_volume && spa_pod_get_float(&prop->value, volume) == 0)
			found = true;
		else if (prop->key == SPA_PROP_channelVolumes &&
			 (*n = spa_pod_copy_array(&prop->value, SPA_TYPE_Float, channels, SPA_N_ELEMENTS(channels))))
			found = true;
	}
	*channel = *n ? channels[0] : 1.0f;
	return found;
}

/* The device's output route in its active profile: where its volume is set (WirePlumber and
 * pipewire-pulse set a Bluetooth device's volume there; in hands-free PipeWire hands it to the
 * headset as AT+VGS) */
static void bt_route(struct bt_device *d, const struct spa_pod *param)
{
	int32_t index = -1, device = -1;
	uint32_t direction = SPA_ID_INVALID;
	struct spa_pod *props = NULL;
	float volume, channel;
	uint32_t n;
	if (!param ||
	    spa_pod_parse_object(param, SPA_TYPE_OBJECT_ParamRoute, NULL, SPA_PARAM_ROUTE_index, SPA_POD_Int(&index),
				 SPA_PARAM_ROUTE_direction, SPA_POD_Id(&direction), SPA_PARAM_ROUTE_device,
				 SPA_POD_OPT_Int(&device), SPA_PARAM_ROUTE_props, SPA_POD_OPT_Pod(&props)) < 0 ||
	    direction != SPA_DIRECTION_OUTPUT || device < 0 || !props_volumes(props, &volume, &channel, &n))
		return;
	d->route = index;
	d->route_device = device;
	d->route_gain = volume * channel;
	d->route_channels = n;
	call_volume_schedule(d->bridge);
}

/* Profiles of a Bluetooth device: what it offers (EnumProfile) and the active one (Profile), and
 * its output route (Route) */
static void on_bt_device_param(void *data, int seq, uint32_t id, uint32_t index, uint32_t next,
			       const struct spa_pod *param)
{
	struct bt_device *d = data;
	int32_t idx = -1;
	const char *name = NULL;
	if (id == SPA_PARAM_Route) {
		bt_route(d, param);
		return;
	}
	if (spa_pod_parse_object(param, SPA_TYPE_OBJECT_ParamProfile, NULL, SPA_PARAM_PROFILE_index, SPA_POD_Int(&idx),
				 SPA_PARAM_PROFILE_name, SPA_POD_String(&name)) < 0 || !name)
		return;
	if (id == SPA_PARAM_EnumProfile) {
		/* Indices stay valid while the device is connected; an enumeration comes in pieces, so
		 * known ones are not forgotten in between */
		if (!strcmp(name, "headset-head-unit"))
			d->hfp = idx;
		else if (!strcmp(name, "headset-head-unit-cvsd"))
			d->hfp_cvsd = idx;
		else if (!strcmp(name, "a2dp-sink"))
			d->a2dp = idx;
	} else if (id == SPA_PARAM_Profile) {
		/* Another profile has routes of its own: they follow this report */
		if (idx != d->current)
			d->route = d->route_device = -1;
		d->current = idx;
	}
	bt_schedule(d->bridge);
}

/* The device's profiles changed: ask for them again. A headset that just connected first offers
 * A2DP only, hands-free follows a few seconds later (measured: without this the headset's
 * source was missing after a reconnect). */
static void on_bt_device_info(void *data, const struct pw_device_info *info)
{
	struct bt_device *d = data;
	/* A ringing call goes to headsets and headphones in hands-free, never to a car kit: it rings
	 * itself (pipewire-audio-plinius tells only those two that the phone rings in-band) */
	if ((info->change_mask & PW_DEVICE_CHANGE_MASK_PROPS) && info->props) {
		const char *ff = spa_dict_lookup(info->props, PW_KEY_DEVICE_FORM_FACTOR);
		d->wearable = ff && (!strcmp(ff, "headset") || !strcmp(ff, "headphone"));
		bt_schedule(d->bridge);
	}
	if (!(info->change_mask & PW_DEVICE_CHANGE_MASK_PARAMS) || !d->proxy)
		return;
	for (uint32_t i = 0; i < info->n_params; i++) {
		uint32_t id = info->params[i].id;
		if ((id == SPA_PARAM_EnumProfile || id == SPA_PARAM_Profile || id == SPA_PARAM_Route) &&
		    (info->params[i].flags & SPA_PARAM_INFO_READ))
			pw_device_enum_params((struct pw_device *)d->proxy, 0, id, 0, UINT32_MAX, NULL);
	}
}

static const struct pw_device_events bt_device_events = {
	PW_VERSION_DEVICE_EVENTS,
	.info = on_bt_device_info,
	.param = on_bt_device_param,
};

/* Profile and codec of a Bluetooth node */
static void on_bt_node_info(void *data, const struct pw_node_info *info)
{
	struct bt_node *n = data;
	if (!(info->change_mask & PW_NODE_CHANGE_MASK_PROPS) || !info->props)
		return;
	const char *v;
	if ((v = spa_dict_lookup(info->props, PW_KEY_DEVICE_ID)))
		n->device = atoi(v);
	v = spa_dict_lookup(info->props, PW_KEY_NODE_DESCRIPTION);
	snprintf(n->description, sizeof(n->description), "%s", v ? v : "");
	v = spa_dict_lookup(info->props, "api.bluez5.profile");
	snprintf(n->profile, sizeof(n->profile), "%s", v ? v : "");
	v = spa_dict_lookup(info->props, "api.bluez5.codec");
	snprintf(n->codec, sizeof(n->codec), "%s", v ? v : "");
	bt_schedule(n->bridge);
}

static const struct pw_node_events bt_node_events = {
	PW_VERSION_NODE_EVENTS,
	.info = on_bt_node_info,
};

/* The default sink, as WirePlumber decided it */
static int on_metadata_property(void *data, uint32_t subject, const char *key, const char *type, const char *value)
{
	struct bridge *b = data;
	/* Only the global entries (subject 0): when PipeWire removes a node it clears that node's
	 * entries with key NULL, which once emptied the default sink here, so the next call went to
	 * the earpiece instead of the connected headset (2026-11-02) */
	if (subject != PW_ID_CORE || (key && strcmp(key, "default.audio.sink")))
		return 0;
	b->default_sink[0] = 0;
	if (value && spa_json_str_object_find(value, strlen(value), "name", b->default_sink, sizeof(b->default_sink)) <= 0)
		b->default_sink[0] = 0;
	atomic_store(&b->volume_port, !strcmp(b->default_sink, "hal_earpiece")     ? &b->earpiece
				      : !strcmp(b->default_sink, "hal_headphones") ? &b->phones
				      : !strcmp(b->default_sink, "hal_display") ? &b->display
				      : !strcmp(b->default_sink, "hal_output") || !*b->default_sink ? &b->speaker
				      : NULL);
	call_volume_schedule(b);
	bt_schedule(b);
	return 0;
}

static const struct pw_metadata_events metadata_events = {
	PW_VERSION_METADATA_EVENTS,
	.property = on_metadata_property,
};

/* The call channel's volume: its role sink's Props, volume times the channel volume (the first
 * channel stands for all, as for the HAL sinks) */
static void on_role_phone_param(void *data, int seq, uint32_t id, uint32_t index, uint32_t next,
				const struct spa_pod *param)
{
	struct bridge *b = data;
	float volume, channel;
	uint32_t n;
	if (id != SPA_PARAM_Props || !props_volumes(param, &volume, &channel, &n))
		return; /* Props of another kind, without volumes */
	b->role_phone_volume = volume;
	if (n)
		b->role_phone_channels = n;
	atomic_store(&b->role_phone_gain, volume * channel);
	call_volume_schedule(b);
}

static const struct pw_node_events role_phone_events = {
	PW_VERSION_NODE_EVENTS,
	.param = on_role_phone_param,
};

/* ---- The speaker's enhancement: what plays, and the switch ---- */

/* While nothing plays the last answer stands: a sound that ends keeps its processing */
static void media_update(struct bridge *b)
{
	bool media = false, other = false;
	for (size_t i = 0; i < ROLE_MAX; i++)
		if (b->role_sinks[i].used && b->role_sinks[i].running)
			*(b->role_sinks[i].media ? &media : &other) = true;
	if (media || other)
		atomic_store(&b->media_only, media && !other);
}

static void on_role_sink_info(void *data, const struct pw_node_info *info)
{
	struct role_sink *r = data;
	if (info->change_mask & PW_NODE_CHANGE_MASK_STATE) {
		r->running = info->state == PW_NODE_STATE_RUNNING;
		media_update(r->bridge);
	}
}

static void on_role_sink_param(void *data, int seq, uint32_t id, uint32_t index, uint32_t next,
			       const struct spa_pod *param)
{
	struct role_sink *r = data;
	float volume, channel;
	uint32_t n;
	if (r->media && id == SPA_PARAM_Props && props_volumes(param, &volume, &channel, &n))
		atomic_store(&r->bridge->media_gain, volume * channel);
}

static const struct pw_node_events role_sink_events = {
	PW_VERSION_NODE_EVENTS,
	.info = on_role_sink_info,
	.param = on_role_sink_param,
};

static void role_sink_add(struct bridge *b, uint32_t id, const char *type, const struct spa_dict *props)
{
	const char *name = spa_dict_lookup(props, PW_KEY_NODE_NAME);
	if (!b->enhances || strcmp(type, PW_TYPE_INTERFACE_Node) || !name || !spa_strstartswith(name, ROLE_SINK))
		return;
	struct role_sink *r = NULL;
	for (size_t i = 0; i < ROLE_MAX && !r; i++)
		if (!b->role_sinks[i].used)
			r = &b->role_sinks[i];
	struct pw_proxy *proxy = r ? pw_registry_bind(b->registry, id, type, PW_VERSION_NODE, 0) : NULL;
	if (!proxy)
		return;
	*r = (struct role_sink){.bridge = b, .used = true, .id = id, .proxy = proxy,
				.media = !strcmp(name, ROLE_SINK "multimedia")};
	uint32_t ids[] = {SPA_PARAM_Props};
	pw_node_add_listener((struct pw_node *)proxy, &r->listener, &role_sink_events, r);
	pw_node_subscribe_params((struct pw_node *)proxy, ids, SPA_N_ELEMENTS(ids));
}

static void role_sink_remove(struct bridge *b, uint32_t id)
{
	for (size_t i = 0; i < ROLE_MAX; i++) {
		struct role_sink *r = &b->role_sinks[i];
		if (!r->used || r->id != id)
			continue;
		spa_hook_remove(&r->listener);
		pw_proxy_destroy(r->proxy);
		r->used = false;
		if (r->media) { /* without the role sinks nobody can tell what plays */
			atomic_store(&b->media_gain, 1.0f);
			atomic_store(&b->media_only, false);
		}
		media_update(b);
	}
}

/* Loads the enhancement once it is wanted. Main thread. */
static gboolean enhance_load(gpointer data)
{
	struct bridge *b = data;
	b->enhance_waiting = false;
	if (!atomic_load(&b->enhance_on) || b->enhance_loaded)
		return G_SOURCE_REMOVE;
	bool again;
	b->enhance_loaded = enhance_new(b->speaker.chunk / b->speaker.frame_size, &again);
	if (b->enhance_loaded) {
		atomic_store(&b->enhance, b->enhance_loaded);
		fprintf(stderr, "audio-hal-bridge: the speaker's enhancement is ready\n");
	} else if (again && ++b->enhance_tries < ENHANCE_TRIES) {
		b->enhance_waiting = true;
		g_timeout_add(ENHANCE_RETRY_MS, enhance_load, b);
	} else if (again) {
		fprintf(stderr, "audio-hal-bridge: no speaker enhancement, its service does not come up\n");
	}
	return G_SOURCE_REMOVE;
}

static void on_enhance_setting(GSettings *settings, const char *key, gpointer data)
{
	struct bridge *b = data;
	bool on = g_settings_get_boolean(settings, SOUND_KEY_ENHANCE);
	if (atomic_exchange(&b->enhance_on, on) == on || !on || b->enhance_waiting)
		return;
	b->enhance_tries = 0;
	enhance_load(b);
}

static void enhance_setup(struct bridge *b)
{
	GSettingsSchemaSource *source = g_settings_schema_source_get_default();
	GSettingsSchema *schema = source ? g_settings_schema_source_lookup(source, SOUND_SCHEMA, TRUE) : NULL;
	if (!b->enhances || !schema) {
		g_clear_pointer(&schema, g_settings_schema_unref);
		return;
	}
	g_settings_schema_unref(schema);
	GError *error = NULL;
	b->enhance_shown = g_build_filename(g_get_user_runtime_dir(), ENHANCE_SHOWN, NULL);
	if (!g_file_set_contents(b->enhance_shown, "", 0, &error)) {
		fprintf(stderr, "audio-hal-bridge: Settings shows no switch for the speaker's enhancement: %s\n", error->message);
		g_clear_error(&error);
	}
	b->sound_settings = g_settings_new(SOUND_SCHEMA);
	g_signal_connect(b->sound_settings, "changed::" SOUND_KEY_ENHANCE, G_CALLBACK(on_enhance_setting), b);
	on_enhance_setting(b->sound_settings, SOUND_KEY_ENHANCE, b);
}

/* Registry: Bluetooth audio devices and nodes, the default metadata. Returns true if taken. */
static bool bt_global(struct bridge *b, uint32_t id, const char *type, const struct spa_dict *props)
{
	if (!strcmp(type, PW_TYPE_INTERFACE_Device)) {
		const char *api = spa_dict_lookup(props, PW_KEY_DEVICE_API);
		const char *class = spa_dict_lookup(props, PW_KEY_MEDIA_CLASS);
		if (!api || strcmp(api, "bluez5") || !class || strcmp(class, "Audio/Device"))
			return false;
		struct bt_device *d = NULL;
		for (size_t i = 0; i < BT_MAX && !d; i++)
			if (!b->bt_devices[i].used)
				d = &b->bt_devices[i];
		if (!d)
			return true;
		*d = (struct bt_device){.bridge = b, .used = true, .id = id, .hfp = -1, .hfp_cvsd = -1, .a2dp = -1,
					.current = -1, .route = -1, .route_device = -1, .route_gain = -1.0f};
		d->proxy = pw_registry_bind(b->registry, id, type, PW_VERSION_DEVICE, 0);
		if (d->proxy) {
			pw_device_add_listener((struct pw_device *)d->proxy, &d->listener, &bt_device_events, d);
			uint32_t ids[] = {SPA_PARAM_EnumProfile, SPA_PARAM_Profile, SPA_PARAM_Route};
			pw_device_subscribe_params((struct pw_device *)d->proxy, ids, SPA_N_ELEMENTS(ids));
		}
		return true;
	}
	if (!strcmp(type, PW_TYPE_INTERFACE_Node)) {
		const char *name = spa_dict_lookup(props, PW_KEY_NODE_NAME);
		const char *class = spa_dict_lookup(props, PW_KEY_MEDIA_CLASS);
		if (name && !strcmp(name, "input.loopback.sink.role.phone")) {
			if (!b->role_phone) {
				b->role_phone = pw_registry_bind(b->registry, id, type, PW_VERSION_NODE, 0);
				b->role_phone_id = id;
				if (b->role_phone) {
					uint32_t ids[] = {SPA_PARAM_Props};
					pw_node_add_listener((struct pw_node *)b->role_phone, &b->role_phone_listener,
							     &role_phone_events, b);
					pw_node_subscribe_params((struct pw_node *)b->role_phone, ids, SPA_N_ELEMENTS(ids));
				}
			}
			return true;
		}
		bool sink = name && !strncmp(name, "bluez_output.", 13);
		if (!sink && !(name && !strncmp(name, "bluez_input.", 12)))
			return false;
		if (!class || (strcmp(class, "Audio/Sink") && strcmp(class, "Audio/Source")))
			return true; /* the inner stream of the headset microphone's loopback */
		struct bt_node *n = NULL;
		for (size_t i = 0; i < SPA_N_ELEMENTS(b->bt_nodes) && !n; i++)
			if (!b->bt_nodes[i].used)
				n = &b->bt_nodes[i];
		if (!n)
			return true;
		*n = (struct bt_node){.bridge = b, .used = true, .sink = sink, .id = id};
		snprintf(n->name, sizeof(n->name), "%s", name);
		n->proxy = pw_registry_bind(b->registry, id, type, PW_VERSION_NODE, 0);
		if (n->proxy)
			pw_node_add_listener((struct pw_node *)n->proxy, &n->listener, &bt_node_events, n);
		return true;
	}
	if (!strcmp(type, PW_TYPE_INTERFACE_Metadata)) {
		const char *name = spa_dict_lookup(props, PW_KEY_METADATA_NAME);
		if (!name || strcmp(name, "default") || b->metadata)
			return true;
		b->metadata = pw_registry_bind(b->registry, id, type, PW_VERSION_METADATA, 0);
		if (b->metadata)
			pw_metadata_add_listener((struct pw_metadata *)b->metadata, &b->metadata_listener, &metadata_events, b);
		return true;
	}
	return false;
}

static void bt_global_remove(struct bridge *b, uint32_t id)
{
	for (size_t i = 0; i < BT_MAX; i++) {
		struct bt_device *d = &b->bt_devices[i];
		if (d->used && d->id == id) {
			if (d->proxy) {
				spa_hook_remove(&d->listener);
				pw_proxy_destroy(d->proxy);
			}
			d->used = false;
			atomic_store(&b->quiet_ms, 0); /* no change of its profile: it is gone */
			bt_schedule(b);
		}
	}
	for (size_t i = 0; i < SPA_N_ELEMENTS(b->bt_nodes); i++) {
		struct bt_node *n = &b->bt_nodes[i];
		if (n->used && n->id == id) {
			if (n->proxy) {
				spa_hook_remove(&n->listener);
				pw_proxy_destroy(n->proxy);
			}
			n->used = false;
			/* The headset that plays loses its sink but stays connected: its profile changes
			 * (again, if the speaker is silent already: the default may be the speaker then) */
			if (n->sink && bt_device_by_id(b, n->device) && !atomic_load(&b->sco) &&
			    (!strcmp(n->name, b->default_sink) || atomic_load(&b->quiet_ms) > 0))
				atomic_store(&b->quiet_ms, b->sco_state == SCO_SWITCHING ? SCO_SWITCH_MS
											 : PROFILE_QUIET_MS);
			bt_schedule(b);
		}
	}
	if (b->metadata && pw_proxy_get_bound_id(b->metadata) == id) {
		spa_hook_remove(&b->metadata_listener);
		pw_proxy_destroy(b->metadata);
		b->metadata = NULL;
		b->default_sink[0] = 0;
	}
	if (b->role_phone && b->role_phone_id == id) {
		/* WirePlumber went away with its role sinks: the call volume of its own again */
		spa_hook_remove(&b->role_phone_listener);
		pw_proxy_destroy(b->role_phone);
		b->role_phone = NULL;
		atomic_store(&b->role_phone_gain, -1.0f);
		call_volume_schedule(b);
	}
}

/* ---- The headset's hands-free volume is the call channel ----
 * A headset keeps a volume of its own for hands-free (AT+VGS), apart from its music volume, and
 * no slider showed it while it played music: one left at 3 of 15 steps made the assistant's
 * answers inaudible outdoors while the music before and after had its usual level (2026-12-22).
 * With role based volumes the call channel ("Calls" next to the volume keys) is that volume
 * while the bridge carries the headset's voice over SCO: the headset takes the slider when
 * hands-free starts and with every change of it, and a change on the headset (its buttons, or the
 * volume keys on its sink) moves the slider. Saved like a change in Settings, so WirePlumber
 * restores no older volume next time. */
#define HF_TOLERANCE 0.04f /* of a slider position: the headset has 16 steps, 1/15 apart */
#define HF_SETTLE_MS 1000  /* after a change from here, what the headset reports is its echo */

/* The headset's output route to this gain. Call with the loop locked. */
static void hf_set_headset(struct bt_device *d, float gain)
{
	uint8_t buffer[512];
	struct spa_pod_builder builder = SPA_POD_BUILDER_INIT(buffer, sizeof(buffer));
	struct spa_pod_frame f[2];
	float values[8];
	uint32_t n = SPA_CLAMP(d->route_channels, 1u, (uint32_t)SPA_N_ELEMENTS(values));
	for (uint32_t i = 0; i < n; i++)
		values[i] = gain;
	spa_pod_builder_push_object(&builder, &f[0], SPA_TYPE_OBJECT_ParamRoute, SPA_PARAM_Route);
	spa_pod_builder_add(&builder, SPA_PARAM_ROUTE_index, SPA_POD_Int(d->route), SPA_PARAM_ROUTE_device,
			    SPA_POD_Int(d->route_device), 0);
	spa_pod_builder_prop(&builder, SPA_PARAM_ROUTE_props, 0);
	spa_pod_builder_push_object(&builder, &f[1], SPA_TYPE_OBJECT_Props, SPA_PARAM_Route);
	spa_pod_builder_prop(&builder, SPA_PROP_channelVolumes, 0);
	spa_pod_builder_array(&builder, sizeof(float), SPA_TYPE_Float, n, values);
	spa_pod_builder_pop(&builder, &f[1]);
	spa_pod_builder_add(&builder, SPA_PARAM_ROUTE_save, SPA_POD_Bool(true), 0);
	const struct spa_pod *param = spa_pod_builder_pop(&builder, &f[0]);
	pw_device_set_param((struct pw_device *)d->proxy, SPA_PARAM_Route, 0, param);
}

/* The call channel's role sink to this gain, through its channel volumes. Call with the loop
 * locked. */
static void hf_set_call_channel(struct bridge *b, float gain)
{
	uint8_t buffer[512];
	struct spa_pod_builder builder = SPA_POD_BUILDER_INIT(buffer, sizeof(buffer));
	struct spa_pod_frame f;
	float values[8];
	uint32_t n = b->role_phone_channels ? SPA_MIN(b->role_phone_channels, (uint32_t)SPA_N_ELEMENTS(values)) : 2;
	float channel = SPA_MIN(b->role_phone_volume > 0.001f ? gain / b->role_phone_volume : gain, 1.0f);
	for (uint32_t i = 0; i < n; i++)
		values[i] = channel;
	spa_pod_builder_push_object(&builder, &f, SPA_TYPE_OBJECT_Props, SPA_PARAM_Props);
	spa_pod_builder_prop(&builder, SPA_PROP_channelVolumes, 0);
	spa_pod_builder_array(&builder, sizeof(float), SPA_TYPE_Float, n, values);
	const struct spa_pod *param = spa_pod_builder_pop(&builder, &f);
	pw_node_set_param((struct pw_node *)b->role_phone, SPA_PARAM_Props, 0, param);
}

static gboolean on_hf_settled(gpointer data)
{
	struct bridge *b = data;
	b->hf_settle = 0;
	return G_SOURCE_REMOVE;
}

/* A change from one side: the other side's reports are its echo for a moment */
static void hf_settle_start(struct bridge *b, bool from_headset)
{
	if (b->hf_settle)
		g_source_remove(b->hf_settle);
	b->hf_settle = g_timeout_add(HF_SETTLE_MS, on_hf_settled, b);
	b->hf_from_headset = from_headset;
}

/* After every change of the call channel, the headset's route or hands-free. Changes count, not
 * differences: a headset that never confirms the slider keeps the slider where it is. Main
 * thread. */
static void hf_volume_update(struct bridge *b)
{
	float role = atomic_load(&b->role_phone_gain);
	pw_thread_loop_lock(b->loop);
	struct bt_device *d = b->sco_state == SCO_ON && atomic_load(&b->sco) ? bt_device_by_id(b, b->sco_device) : NULL;
	if (!d || !d->proxy || role < 0.0f || !b->role_phone) {
		/* No hands-free (any more), or no call channel: the next hands-free starts anew */
		b->hf_applied = -1.0f;
		if (b->hf_settle)
			g_source_remove(b->hf_settle);
		b->hf_settle = 0;
		pw_thread_loop_unlock(b->loop);
		return;
	}
	if (d->route < 0 || d->route_gain < 0.0f) {
		pw_thread_loop_unlock(b->loop); /* its route follows */
		return;
	}
	float slider = cbrtf(role), headset = cbrtf(d->route_gain);
	if (b->hf_applied < 0.0f) {
		/* Hands-free starts: the headset takes the slider */
		b->hf_applied = b->hf_slider = slider;
		b->hf_headset = headset;
		if (fabsf(headset - slider) > HF_TOLERANCE) {
			bt_log("bluetooth hands-free volume %.2f -> %.2f, the call channel (hands-free starts)\n", headset,
			       slider);
			hf_set_headset(d, role);
		}
		hf_settle_start(b, false);
		pw_thread_loop_unlock(b->loop);
		return;
	}
	bool slider_moved = fabsf(slider - b->hf_slider) > HF_TOLERANCE;
	bool headset_moved = fabsf(headset - b->hf_headset) > HF_TOLERANCE;
	bool from_slider = b->hf_settle && !b->hf_from_headset, from_headset = b->hf_settle && b->hf_from_headset;
	b->hf_slider = slider;
	b->hf_headset = headset;
	if (slider_moved && !from_headset && fabsf(slider - b->hf_applied) > HF_TOLERANCE) {
		/* The slider moved: the headset follows */
		b->hf_applied = slider;
		if (fabsf(headset - slider) > HF_TOLERANCE) {
			bt_log("bluetooth hands-free volume %.2f -> %.2f, the call channel (moved)\n", headset, slider);
			hf_set_headset(d, role);
		}
		hf_settle_start(b, false);
	} else if (from_slider && fabsf(headset - b->hf_applied) > HF_TOLERANCE) {
		/* The headset reports another volume right after the slider's: WirePlumber restoring the
		 * one it had saved for the profile. The slider again. */
		bt_log("bluetooth hands-free volume %.2f -> %.2f, the call channel (again)\n", headset, b->hf_applied);
		hf_set_headset(d, b->hf_applied * b->hf_applied * b->hf_applied);
	} else if (headset_moved && !from_slider && fabsf(headset - b->hf_applied) > HF_TOLERANCE) {
		/* Changed on the headset (its buttons, or the volume keys on its sink): the slider follows */
		bt_log("bluetooth hands-free volume %.2f on the headset: the call channel follows\n", headset);
		b->hf_applied = headset;
		hf_set_call_channel(b, d->route_gain);
		hf_settle_start(b, true);
	}
	pw_thread_loop_unlock(b->loop);
}

/* Asks the device for a profile, not remembered by WirePlumber. Call with the loop locked. */
static void bt_set_profile(struct bt_device *d, int index)
{
	uint8_t buffer[256];
	struct spa_pod_builder builder = SPA_POD_BUILDER_INIT(buffer, sizeof(buffer));
	const struct spa_pod *param = spa_pod_builder_add_object(&builder, SPA_TYPE_OBJECT_ParamProfile, SPA_PARAM_Profile,
		SPA_PARAM_PROFILE_index, SPA_POD_Int(index), SPA_PARAM_PROFILE_save, SPA_POD_Bool(false));
	bt_log("bluetooth device %u: profile %d\n", d->id, index);
	pw_device_set_param((struct pw_device *)d->proxy, SPA_PARAM_Profile, 0, param);
}

/* The hold stream: silence to the headset's hands-free sink. While a stream is active on it,
 * PipeWire keeps the SCO link up; the audio itself goes through the HAL. */
static void on_sco_hold_process(void *data)
{
	struct bridge *b = data;
	struct pw_buffer *buf = pw_stream_dequeue_buffer(b->sco_hold);
	if (!buf)
		return;
	struct spa_data *d = &buf->buffer->datas[0];
	if (d->data) {
		uint32_t size = buf->requested ? SPA_MIN((uint32_t)buf->requested * 2, d->maxsize) : d->maxsize;
		memset(d->data, 0, size);
		d->chunk->offset = 0;
		d->chunk->stride = 2;
		d->chunk->size = size;
	}
	pw_stream_queue_buffer(b->sco_hold, buf);
}

static void on_sco_hold_state(void *data, enum pw_stream_state old, enum pw_stream_state state, const char *error)
{
	struct bridge *b = data;
	b->sco_hold_streaming = state == PW_STREAM_STATE_STREAMING;
	bt_schedule(b);
}

static const struct pw_stream_events sco_hold_events = {
	PW_VERSION_STREAM_EVENTS,
	.state_changed = on_sco_hold_state,
	.process = on_sco_hold_process,
};

/* Call with the loop locked */
static void sco_hold_start(struct bridge *b, const char *sink)
{
	struct pw_properties *props = pw_properties_new(
		PW_KEY_MEDIA_TYPE, "Audio",
		PW_KEY_MEDIA_CATEGORY, "Playback",
		PW_KEY_NODE_NAME, "audio-hal-bridge.sco-hold", /* sco-to-hal.lua leaves it on the headset */
		PW_KEY_TARGET_OBJECT, sink, /* the name stays when the profile changes */
		/* Only the headset holds the link. Without a role of its own the hold got the default
		 * role "Multimedia" (55-plinius-media-roles.conf), and a target WirePlumber had
		 * stored for it (target.node -1) sent it into the multimedia role sink and on to the
		 * HAL: the hands-free sink stayed idle, the SCO link went down within a second, and
		 * calls lost the headset's microphone after the first word (measured 2026-11-18). */
		PW_KEY_MEDIA_ROLE, "Hold",
		"node.dont-move", "true",
		NULL);
	b->sco_hold_streaming = false;
	b->sco_hold = pw_stream_new_simple(pw_thread_loop_get_loop(b->loop), "audio-hal-bridge SCO hold", props,
					   &sco_hold_events, b);
	if (!b->sco_hold)
		return;
	uint8_t buffer[512];
	struct spa_pod_builder builder = SPA_POD_BUILDER_INIT(buffer, sizeof(buffer));
	struct spa_audio_info_raw info = SPA_AUDIO_INFO_RAW_INIT(.format = SPA_AUDIO_FORMAT_S16_LE, .channels = 1,
								.rate = 16000, .position = {SPA_AUDIO_CHANNEL_MONO});
	const struct spa_pod *params[1] = {spa_format_audio_raw_build(&builder, SPA_PARAM_EnumFormat, &info)};
	pw_stream_connect(b->sco_hold, PW_DIRECTION_OUTPUT, PW_ID_ANY,
			  PW_STREAM_FLAG_AUTOCONNECT | PW_STREAM_FLAG_MAP_BUFFERS, params, 1);
}

/* Call with the loop locked */
static void sco_hold_stop(struct bridge *b)
{
	if (b->sco_hold)
		pw_stream_destroy(b->sco_hold);
	b->sco_hold = NULL;
	b->sco_hold_streaming = false;
}

/* Tells a HAL routed by patches (Qualcomm's, see top) that the SCO devices are there or gone, as
 * Android's audio policy does: the device as a signed number, the way it writes an int. */
static void hal_sco_connection(struct bridge *b, bool connected)
{
	static const audio_devices_t devices[] = {AUDIO_DEVICE_OUT_BLUETOOTH_SCO,
						   AUDIO_DEVICE_IN_BLUETOOTH_SCO_HEADSET};
	char kv[48];
	if (!b->patches)
		return;
	for (size_t i = 0; i < sizeof(devices) / sizeof(devices[0]); i++) {
		snprintf(kv, sizeof(kv), "%s=%d", connected ? AUDIO_PARAMETER_DEVICE_CONNECT
			 : AUDIO_PARAMETER_DEVICE_DISCONNECT, (int)devices[i]);
		b->dev->set_parameters(b->dev, kv);
	}
}

/* Puts both HAL streams on Bluetooth SCO, or back. The HAL picks its PCM device while opening a
 * stream (BTCVSD for Bluetooth), and BT_SCO and bt_wbs have to reach it before: a route set on
 * an open stream leaves the sound where it was (furios_audio, and here: the probe opened
 * pcmC0D74 = BTCVSD only that way). Main thread, loop unlocked. */
static void hal_sco(struct bridge *b, bool on, bool wbs)
{
	pthread_mutex_lock(&b->route_lock);
	pthread_mutex_lock(&b->hal_out_lock);
	pthread_mutex_lock(&b->hal_in_lock);
	b->dev->close_output_stream(b->dev, b->out);
	b->dev->close_input_stream(b->dev, b->in);
	b->out = NULL;
	b->in = NULL;
	if (on) {
		hal_sco_connection(b, true);
		b->dev->set_parameters(b->dev, wbs ? "bt_wbs=on" : "bt_wbs=off");
		b->dev->set_parameters(b->dev, "BT_SCO=on");
		b->out = open_output(b, AUDIO_DEVICE_OUT_BLUETOOTH_SCO);
		b->in = b->out ? open_input(b, AUDIO_DEVICE_IN_BLUETOOTH_SCO_HEADSET, &b->in_channels) : NULL;
		if (!b->in) {
			fprintf(stderr, "audio-hal-bridge: no HAL streams on Bluetooth SCO, staying on the phone\n");
			if (b->out)
				b->dev->close_output_stream(b->dev, b->out);
			b->out = NULL;
			on = false;
			atomic_store(&b->quiet_ms, 0); /* the phone's speaker it is */
		}
	}
	if (!on) {
		b->dev->set_parameters(b->dev, "BT_SCO=off");
		hal_sco_connection(b, false);
		b->out = open_output(b, AUDIO_DEVICE_OUT_SPEAKER);
		b->in = open_input(b, AUDIO_DEVICE_IN_BUILTIN_MIC, &b->in_channels);
		if (!b->out || !b->in) {
			/* Without streams the bridge cannot go on: the service restarts it */
			fprintf(stderr, "audio-hal-bridge: cannot reopen the HAL streams\n");
			abort();
		}
	}
	atomic_store(&b->sco, on);
	b->sco_voice = false;
	if (on)
		atomic_store(&b->quiet_ms, 0);
	bt_log("bluetooth sco %s%s, input %u channels\n", on ? "on" : "off", on ? (wbs ? " (wide band)" : " (narrow band)") : "",
		    b->in_channels);
	route(b); /* the routing of the new streams, and call mode as it is */
	pthread_mutex_unlock(&b->hal_in_lock);
	pthread_mutex_unlock(&b->hal_out_lock);
	pthread_mutex_unlock(&b->route_lock);
	call_volume_schedule(b); /* the headset's volume, and the modem's level for it */
}

/* Ends hands-free: phone streams, no hold, the headset back in its earlier profile. Main
 * thread, loop locked (unlocked around the HAL). */
static void sco_stop(struct bridge *b, const char *why)
{
	if (b->sco_timeout)
		g_source_remove(b->sco_timeout);
	if (b->sco_release)
		g_source_remove(b->sco_release);
	b->sco_timeout = b->sco_release = 0;
	bt_log("bluetooth hands-free off: %s\n", why);
	struct bt_device *d = bt_device_by_id(b, b->sco_device);
	bool restore = d && d->proxy && b->sco_restore >= 0;
	if (atomic_load(&b->sco)) {
		/* The headset goes back to music: its streams reach it only after a moment */
		if (restore)
			atomic_store(&b->quiet_ms, PROFILE_QUIET_MS);
		pw_thread_loop_unlock(b->loop);
		hal_sco(b, false, false);
		pw_thread_loop_lock(b->loop);
	} else if (atomic_load(&b->quiet_ms) > 0) {
		/* The switch is given up: silence only for the way back to music */
		atomic_store(&b->quiet_ms, restore ? PROFILE_QUIET_MS : 0);
	}
	sco_hold_stop(b);
	/* Back to where it was, unless it was in hands-free before (somebody chose that). Always
	 * asked: the device's report of its active profile may lag behind. */
	if (restore)
		bt_set_profile(d, b->sco_restore);
	b->sco_state = SCO_OFF;
	b->sco_codec[0] = 0;
}

static gboolean on_sco_timeout(gpointer data)
{
	struct bridge *b = data;
	b->sco_timeout = 0;
	pw_thread_loop_lock(b->loop);
	if (b->sco_state == SCO_SWITCHING) {
		sco_stop(b, "the headset did not take hands-free");
		b->sco_blocked = true;
	}
	pw_thread_loop_unlock(b->loop);
	return G_SOURCE_REMOVE;
}

static gboolean on_sco_release(gpointer data)
{
	struct bridge *b = data;
	b->sco_release = 0;
	pw_thread_loop_lock(b->loop);
	sco_stop(b, "no call or recording any more");
	pw_thread_loop_unlock(b->loop);
	return G_SOURCE_REMOVE;
}

/* No ringtone came for RINGTONE_GAP_MS: the call stopped ringing (answered, declined, silenced) */
static gboolean on_ring_gap(gpointer data)
{
	struct bridge *b = data;
	b->ring_gap = 0;
	b->ringing = false;
	bt_schedule(b);
	return G_SOURCE_REMOVE;
}

/* A device that can do hands-free */
static bool bt_can_hfp(const struct bt_device *d)
{
	return d && d->proxy && (d->hfp >= 0 || d->hfp_cvsd >= 0 || hfp_profile_index(d, d->current));
}

/* The headset's microphone as a source of the bridge, under the headset's name, while a headset
 * that can do hands-free is connected: the user sees one input per device, the profiles stay
 * behind it. Call with the loop locked. */
static void headset_source_update(struct bridge *b, struct bt_device *preferred)
{
	/* It stays while its device is connected: a profile change replaces the device's nodes for
	 * a moment, and the source going away with them would end the very recording that asked
	 * for hands-free */
	struct bt_device *d = b->bt_mic.stream ? bt_device_by_id(b, b->headset_device) : NULL;
	if (b->bt_mic.stream && !bt_can_hfp(d)) {
		bt_log("headset source %s removed\n", b->headset_name);
		pw_stream_destroy(b->bt_mic.stream);
		b->bt_mic.stream = NULL;
		pthread_mutex_lock(&b->in_lock);
		b->bt_mic.active = false;
		pthread_mutex_unlock(&b->in_lock);
		b->n_headset_links = 0;
	}
	if (b->bt_mic.stream)
		return;
	/* The headset of the default sink first, else any that can do hands-free */
	d = bt_can_hfp(preferred) ? preferred : NULL;
	for (size_t i = 0; i < BT_MAX && !d; i++)
		if (b->bt_devices[i].used && bt_can_hfp(&b->bt_devices[i]) && bt_sink_of(b, b->bt_devices[i].id))
			d = &b->bt_devices[i];
	struct bt_node *sink = d ? bt_sink_of(b, d->id) : NULL;
	if (!sink || !*sink->description)
		return;
	snprintf(b->headset_name, sizeof(b->headset_name), "%s", sink->description);
	b->headset_device = d->id;
	if (connect_port(b, &b->bt_mic) < 0) {
		if (b->bt_mic.stream)
			pw_stream_destroy(b->bt_mic.stream);
		b->bt_mic.stream = NULL;
		return;
	}
	bt_log("headset source %s for %s\n", b->headset_name, sink->name);
}

/* The hands-free state machine, after every change of the call, the headset source's users, the
 * headset's profiles or nodes, or the default sink. Main thread. */
static gboolean bt_update(gpointer data)
{
	struct bridge *b = data;
	atomic_store(&b->bt_scheduled, false);
	pthread_mutex_lock(&b->route_lock);
	bool call = b->call && !b->call_speaker;
	bool in_call = b->call;
	pthread_mutex_unlock(&b->route_lock);

	pw_thread_loop_lock(b->loop);
	/* A call rings (feedbackd's ringtone, see RINGTONE_GAP_MS) and no call runs: a headset or
	 * headphones take hands-free already, so that the ringtone and the caller's announcement
	 * (plinius-callannounce) reach them over SCO. Told the phone rings in-band, they play no ring
	 * tone of their own then; in A2DP they did, on top of the phone's (2026-11-27). */
	bool ringtone = false;
	for (size_t i = 0; i < VOICE_MAX && !ringtone; i++)
		ringtone = b->streams[i].used && b->streams[i].ringtone;
	if (ringtone) {
		if (b->ring_gap)
			g_source_remove(b->ring_gap);
		b->ring_gap = 0;
		if (!b->ringing && b->qcril)
			g_idle_add(on_qcril_renew, b);
		b->ringing = true;
		atomic_store(&b->quiet_ms, 0); /* the ringtone is heard */
	} else if (b->ringing && !b->ring_gap) {
		b->ring_gap = g_timeout_add(RINGTONE_GAP_MS, on_ring_gap, b);
	}
	bool ringing = b->ringing && !in_call;
	/* The headset of the default sink: a call goes there */
	struct bt_device *output = NULL;
	for (size_t i = 0; i < SPA_N_ELEMENTS(b->bt_nodes) && !output; i++) {
		struct bt_node *n = &b->bt_nodes[i];
		if (n->used && n->sink && n->device && !strcmp(n->name, b->default_sink))
			output = bt_device_by_id(b, n->device);
	}
	headset_source_update(b, output);
	bool ring = ringing && output && output->wearable;
	/* An app records from the headset's source: a stream of an app, not the inner stream of a
	 * filter or loopback (WirePlumber's own headset loopback links to it in hands-free) and no
	 * level meter, which only the full properties tell */
	bool recording = false;
	for (size_t l = 0; b->bt_mic.stream && l < b->n_headset_links && !recording; l++)
		for (size_t i = 0; i < VOICE_MAX && !recording; i++)
			recording = b->streams[i].used && !b->streams[i].playback &&
				    b->streams[i].known && !b->streams[i].meter &&
				    b->streams[i].id == b->headset_links[l].node;
	/* The headset: the one in hands-free already, else the one a call or a recording needs */
	struct bt_device *d = NULL;
	if (b->sco_state != SCO_OFF)
		d = bt_device_by_id(b, b->sco_device);
	else if ((call || ring) && bt_can_hfp(output))
		d = output;
	else if (recording)
		d = bt_device_by_id(b, b->headset_device);
	bool want = bt_can_hfp(d) && (((call || ring) && d == output) || (recording && d->id == b->headset_device));
	if (want) {
		/* for the log: what it is for */
		call = call && d == output;
		ring = ring && d == output;
	}
	if (!want)
		b->sco_blocked = false;
	struct bt_node *sink = d ? bt_sink_of(b, d->id) : NULL;
	{
		/* What the decision saw, logged when it changes */
		static char last[512];
		char now[512];
		snprintf(now, sizeof(now),
			 "bt state: call %d, default %s, output %d (hfp %d/%d current %d), recording %d, device %d, want %d, "
			 "blocked %d, sink %s (%s, %s), hold %d/%d, sco %d, ringing %d",
			 call, b->default_sink, output ? (int)output->id : -1, output ? output->hfp : -1,
			 output ? output->hfp_cvsd : -1, output ? output->current : -1, recording, d ? (int)d->id : -1, want,
			 b->sco_blocked, sink ? sink->name : "-", sink ? sink->profile : "-", sink ? sink->codec : "-",
			 b->sco_hold != NULL, b->sco_hold_streaming, b->sco_state, ringing);
		if (strcmp(now, last)) {
			bt_log("%s\n", now);
			snprintf(last, sizeof(last), "%s", now);
		}
	}

	switch (b->sco_state) {
	case SCO_OFF:
		if (!want || b->sco_blocked || !sink)
			break;
		bt_log("bluetooth hands-free on for %s (%s)\n", sink->name,
		       call ? "call" : ring ? "ringing" : "recording");
		b->sco_device = d->id;
		b->sco_restore = hfp_profile_index(d, d->current) ? -1 : d->current >= 0 ? d->current : d->a2dp;
		/* By the device's profile, not the node's: a node may still show hands-free while the
		 * device goes back to A2DP (measured 2026-11-02) */
		if (!hfp_profile_index(d, d->current) || !hfp_profile(sink->profile))
			bt_set_profile(d, d->hfp >= 0 ? d->hfp : d->hfp_cvsd);
		b->sco_state = SCO_SWITCHING;
		b->sco_timeout = g_timeout_add(SCO_SWITCH_MS, on_sco_timeout, b);
		/* A device in hands-free already (a car that connects with HFP only) changes nothing
		 * that would call bt_update() again: go on with the switch from here, or the call waited
		 * for the timeout and stayed on the phone (2026-11-03) */
		bt_schedule(b);
		break;
	case SCO_SWITCHING:
		/* While the profile changes PipeWire replaces the headset's nodes, and for a moment the
		 * default sink has no device: in a call that is no reason to give up (that ended every
		 * call on a headset, 2026-11-02); the timeout ends a switch that does not come */
		if (!want && (call || ringing) && d && !output)
			break;
		if (!want) {
			sco_stop(b, d ? "not needed any more" : "the headset went away");
			break;
		}
		/* The hold goes to the hands-free sink only: started on the A2DP sink it would stay
		 * behind when the profile changes */
		if (!sink || !hfp_profile(sink->profile))
			break;
		if (!b->sco_hold)
			sco_hold_start(b, sink->name);
		/* Ready when the codec is agreed and the hold runs */
		if (!*sink->codec || !b->sco_hold_streaming)
			break;
		if (strcmp(sink->codec, "msbc") && strcmp(sink->codec, "cvsd")) {
			/* A codec the HAL has no word for (LC3-SWB): narrow band is understood by all */
			if (d->hfp_cvsd >= 0 && d->current != d->hfp_cvsd)
				bt_set_profile(d, d->hfp_cvsd);
			else
				sco_stop(b, "no codec the HAL can code");
			break;
		}
		g_source_remove(b->sco_timeout);
		b->sco_timeout = 0;
		snprintf(b->sco_codec, sizeof(b->sco_codec), "%s", sink->codec);
		b->sco_state = SCO_ON;
		pw_thread_loop_unlock(b->loop);
		hal_sco(b, true, !strcmp(b->sco_codec, "msbc"));
		pw_thread_loop_lock(b->loop);
		break;
	case SCO_ON:
		if (!d) {
			sco_stop(b, "the headset went away");
			break;
		}
		if (!want) {
			if (!b->sco_release)
				b->sco_release = g_timeout_add(SCO_RELEASE_MS, on_sco_release, b);
			break;
		}
		if (b->sco_release) {
			g_source_remove(b->sco_release);
			b->sco_release = 0;
		}
		/* The codec is agreed again when the link comes back up: tell the HAL if it changed */
		if (sink && hfp_profile(sink->profile) && *sink->codec && strcmp(sink->codec, b->sco_codec) &&
		    (!strcmp(sink->codec, "msbc") || !strcmp(sink->codec, "cvsd"))) {
			snprintf(b->sco_codec, sizeof(b->sco_codec), "%s", sink->codec);
			pw_thread_loop_unlock(b->loop);
			hal_sco(b, true, !strcmp(b->sco_codec, "msbc"));
			pw_thread_loop_lock(b->loop);
		}
		break;
	}
	pw_thread_loop_unlock(b->loop);
	return G_SOURCE_REMOVE;
}

static void on_global(void *data, uint32_t id, uint32_t permissions, const char *type, uint32_t version,
		      const struct spa_dict *props)
{
	struct bridge *b = data;
	if (!props)
		return;
	role_sink_add(b, id, type, props);
	if (bt_global(b, id, type, props))
		return;
	if (!strcmp(type, PW_TYPE_INTERFACE_Node)) {
		const char *class = spa_dict_lookup(props, PW_KEY_MEDIA_CLASS);
		const char *client = spa_dict_lookup(props, PW_KEY_CLIENT_ID);
		bool playback = class && !strcmp(class, "Stream/Output/Audio");
		/* App streams only, not the inner streams of filters and loopbacks (a link group) */
		if (!client || spa_dict_lookup(props, PW_KEY_NODE_LINK_GROUP) ||
		    (!playback && (!class || strcmp(class, "Stream/Input/Audio"))))
			return;
		struct stream_watch *s = NULL;
		for (size_t i = 0; i < VOICE_MAX && !s; i++)
			if (!b->streams[i].used)
				s = &b->streams[i];
		if (!s)
			return;
		*s = (struct stream_watch){.bridge = b, .used = true, .id = id, .client = atoi(client),
					   .playback = playback,
					   .voice = voice_role(spa_dict_lookup(props, PW_KEY_MEDIA_ROLE))};
		s->proxy = pw_registry_bind(b->registry, id, type, PW_VERSION_NODE, 0);
		if (s->proxy)
			pw_node_add_listener((struct pw_node *)s->proxy, &s->listener, &stream_watch_events, s);
		else
			s->known = true;
	} else if (!strcmp(type, PW_TYPE_INTERFACE_Link)) {
		const char *out = spa_dict_lookup(props, PW_KEY_LINK_OUTPUT_NODE);
		const char *in = spa_dict_lookup(props, PW_KEY_LINK_INPUT_NODE);
		if (out && in && b->bt_mic.stream &&
		    (uint32_t)atoi(out) == pw_stream_get_node_id(b->bt_mic.stream)) {
			if (b->n_headset_links < VOICE_MAX) {
				b->headset_links[b->n_headset_links].link = id;
				b->headset_links[b->n_headset_links++].node = atoi(in);
			}
			bt_schedule(b); /* a recording from the headset starts */
			return;
		}
		if (!out || !in || (uint32_t)atoi(out) != pw_stream_get_node_id(b->microphone.stream) ||
		    b->n_mic_links == VOICE_MAX)
			return;
		b->mic_links[b->n_mic_links].link = id;
		b->mic_links[b->n_mic_links++].node = atoi(in);
	} else {
		return;
	}
	voice_update(b);
	bt_schedule(b); /* a recording may start */
}

static void on_global_remove(void *data, uint32_t id)
{
	struct bridge *b = data;
	/* Unordered lists: the last entry takes the place of a removed one */
	for (size_t i = 0; i < VOICE_MAX; i++) {
		struct stream_watch *s = &b->streams[i];
		if (!s->used || s->id != id)
			continue;
		if (s->proxy) {
			spa_hook_remove(&s->listener);
			pw_proxy_destroy(s->proxy);
		}
		s->used = false;
	}
	for (size_t i = 0; i < b->n_mic_links;)
		if (b->mic_links[i].link == id)
			b->mic_links[i] = b->mic_links[--b->n_mic_links];
		else
			i++;
	for (size_t i = 0; i < b->n_headset_links;)
		if (b->headset_links[i].link == id)
			b->headset_links[i] = b->headset_links[--b->n_headset_links];
		else
			i++;
	role_sink_remove(b, id);
	bt_global_remove(b, id);
	voice_update(b);
	bt_schedule(b); /* a recording may have ended */
}

static const struct pw_registry_events registry_events = {
	PW_VERSION_REGISTRY_EVENTS,
	.global = on_global,
	.global_remove = on_global_remove,
};

/* Follows the registry for voice streams on the microphone. Call with the loop locked. */
static void watch_voice(struct bridge *b)
{
	b->context = pw_context_new(pw_thread_loop_get_loop(b->loop), NULL, 0);
	b->core = b->context ? pw_context_connect(b->context, NULL, 0) : NULL;
	b->registry = b->core ? pw_core_get_registry(b->core, PW_VERSION_REGISTRY, 0) : NULL;
	if (!b->registry) {
		fprintf(stderr, "audio-hal-bridge: no registry, no echo cancellation\n");
		return;
	}
	pw_registry_add_listener(b->registry, &b->registry_listener, &registry_events, b);
}

/* ---- org.mobian_project.CallAudio (callaudiod's API) ---- */

/* The HAL leaves its input streams suspended after a call: MTK's AudioALSAStreamIn counts the
 * suspends of setMode() unevenly (mSuspendCount 2 after the call), and every read() then only
 * sleeps; the microphone gave silence until the bridge restarted (measured 2026-11-02). Android
 * opens a new input stream for each recording, the bridge keeps its own: it opens it anew after
 * each call. Call with route_lock held. */
static void reopen_input(struct bridge *b)
{
	pthread_mutex_lock(&b->hal_in_lock);
	b->dev->close_input_stream(b->dev, b->in);
	b->in = open_input(b, atomic_load(&b->sco) ? AUDIO_DEVICE_IN_BLUETOOTH_SCO_HEADSET : AUDIO_DEVICE_IN_BUILTIN_MIC,
			   &b->in_channels);
	if (!b->in) {
		/* Without the stream the bridge cannot go on: the service restarts it */
		fprintf(stderr, "audio-hal-bridge: cannot reopen the HAL input after the call\n");
		abort();
	}
	pthread_mutex_unlock(&b->hal_in_lock);
}

static const char call_audio_xml[] =
	"<node>"
	" <interface name='org.mobian_project.CallAudio'>"
	"  <method name='SelectMode'><arg direction='in' name='mode' type='u'/>"
	"   <arg direction='out' name='success' type='b'/></method>"
	"  <method name='EnableSpeaker'><arg direction='in' name='enable' type='b'/>"
	"   <arg direction='out' name='success' type='b'/></method>"
	"  <method name='MuteMic'><arg direction='in' name='mute' type='b'/>"
	"   <arg direction='out' name='success' type='b'/></method>"
	"  <property name='AudioMode' type='u' access='read'/>"
	"  <property name='SpeakerState' type='u' access='read'/>"
	"  <property name='MicState' type='u' access='read'/>"
	" </interface>"
	"</node>";

static GVariant *call_audio_property(struct bridge *b, const char *name)
{
	if (!strcmp(name, "AudioMode"))
		return g_variant_new_uint32(b->call);
	if (!strcmp(name, "SpeakerState"))
		return g_variant_new_uint32(b->call ? b->call_speaker : !b->headphones);
	if (!strcmp(name, "MicState"))
		return g_variant_new_uint32(!b->mic_muted);
	return NULL;
}

static void call_audio_changed(struct bridge *b)
{
	GVariantBuilder changed;
	g_variant_builder_init(&changed, G_VARIANT_TYPE("a{sv}"));
	const char *names[] = {"AudioMode", "SpeakerState", "MicState"};
	for (size_t i = 0; i < G_N_ELEMENTS(names); i++)
		g_variant_builder_add(&changed, "{sv}", names[i], call_audio_property(b, names[i]));
	g_dbus_connection_emit_signal(b->bus, NULL, "/org/mobian_project/CallAudio", "org.freedesktop.DBus.Properties",
				      "PropertiesChanged",
				      g_variant_new("(sa{sv}as)", "org.mobian_project.CallAudio", &changed, NULL), NULL);
}

/* qcril's call parameters (qcril-audio.c), such as vsid=...;call_state=2 when a call becomes
 * active: the HAL takes them as Android's AudioManager.setParameters() hands them on */
static int qcril_set_parameters(void *data, const char *kv_pairs)
{
	struct bridge *b = data;
	pthread_mutex_lock(&b->route_lock);
	int ret = b->dev->set_parameters(b->dev, kv_pairs);
	pthread_mutex_unlock(&b->route_lock);
	return ret;
}

static char *qcril_get_parameters(void *data, const char *keys)
{
	struct bridge *b = data;
	pthread_mutex_lock(&b->route_lock);
	char *values = b->dev->get_parameters ? b->dev->get_parameters(b->dev, keys) : NULL;
	pthread_mutex_unlock(&b->route_lock);
	return values;
}

/* A call starts: with qcril again, in the main loop and outside every lock (a binder call) */
static gboolean on_qcril_renew(gpointer data)
{
	struct bridge *b = data;
	qcril_audio_renew(b->qcril);
	return G_SOURCE_REMOVE;
}

/* Call mode on or off. Call with route_lock held. */
static void select_mode(struct bridge *b, bool call)
{
	bool was_call = b->call;
	b->call = call;
	b->call_speaker = false;
	if (call && !was_call && b->qcril)
		g_idle_add(on_qcril_renew, b);
	b->dev->set_mode(b->dev, b->call ? AUDIO_MODE_IN_CALL : AUDIO_MODE_NORMAL);
	if (was_call && !b->call)
		reopen_input(b);
	route(b);
	fprintf(stderr, "audio-hal-bridge: %s\n", b->call ? "call mode" : "normal mode");
	call_volume_schedule(b); /* the HAL gets it at every call's start, as on Android */
}

/* Reads a sound of a call: a RIFF/WAVE file, 16 bit PCM, two channels at RATE, at most
 * CALL_SOUND_MAX_S long. Without it the call goes on or ends without one. Returns its frames. */
static size_t load_jingle(struct jingle *jingle, const char *path)
{
	gchar *data = NULL;
	gsize size = 0;
	if (!g_file_get_contents(path, &data, &size, NULL)) {
		fprintf(stderr, "audio-hal-bridge: no call sound %s\n", path);
		return 0;
	}
	const uint8_t *p = (const uint8_t *)data;
	bool pcm = false;
	size_t frames = 0;
	for (size_t at = 12; size >= 12 && !memcmp(p, "RIFF", 4) && !memcmp(p + 8, "WAVE", 4) && at + 8 <= size;) {
		const uint8_t *c = p + at + 8;
		size_t len = p[at + 4] | p[at + 5] << 8 | p[at + 6] << 16 | (size_t)p[at + 7] << 24;
		if (len > size - at - 8)
			break;
		if (!memcmp(p + at, "fmt ", 4) && len >= 16) {
			unsigned tag = c[0] | c[1] << 8, channels = c[2] | c[3] << 8, bits = c[14] | c[15] << 8;
			unsigned long rate = c[4] | c[5] << 8 | c[6] << 16 | (unsigned long)c[7] << 24;
			pcm = tag == 1 && channels == 2 && bits == 16 && rate == RATE;
		} else if (!memcmp(p + at, "data", 4)) {
			if (pcm && len / 4 <= (size_t)CALL_SOUND_MAX_S * RATE) {
				frames = len / 4;
				jingle->pcm = g_memdup2(c, frames * 4); /* little endian, as the HAL takes it */
			}
			break;
		}
		at += 8 + len + (len & 1);
	}
	g_free(data);
	if (!frames)
		fprintf(stderr, "audio-hal-bridge: call sound %s is not 16 bit stereo PCM at %d Hz up to %d s\n", path,
			RATE, CALL_SOUND_MAX_S);
	jingle->frames = frames;
	return frames;
}

/* The ringback tone, one period of it */
static void make_ringback(struct jingle *jingle)
{
	const size_t on = (size_t)RATE * RINGBACK_ON_MS / 1000, ramp = (size_t)RATE * RINGBACK_RAMP_MS / 1000;
	jingle->frames = (size_t)RATE * RINGBACK_PERIOD_MS / 1000;
	jingle->pcm = g_new0(int16_t, jingle->frames * 2);
	for (size_t i = 0; i < on; i++) {
		float edge = SPA_MIN(1.0f, (float)SPA_MIN(i, on - 1 - i) / ramp);
		/* whole periods of the tone fit into a second: the phase needs no more than i % RATE */
		float s = sinf(2.0f * (float)M_PI * (float)(i * RINGBACK_HZ % RATE) / RATE);
		jingle->pcm[i * 2] = jingle->pcm[i * 2 + 1] = (int16_t)lroundf(RINGBACK_PEAK * edge * s);
	}
}

/* feedbackd's profile "silent": a call without the sounds at its start and end ("full" and "quiet"
 * play them). The busy and the ringback tone are part of the call and play always, as on Android.
 * Without feedbackd's schema: not silent. */
static bool feedback_silent(void)
{
	GSettingsSchemaSource *src = g_settings_schema_source_get_default();
	GSettingsSchema *schema = src ? g_settings_schema_source_lookup(src, "org.sigxcpu.feedbackd", TRUE) : NULL;
	bool silent = false;
	if (schema && g_settings_schema_has_key(schema, "profile")) {
		GSettings *settings = g_settings_new_full(schema, NULL, NULL);
		char *profile = g_settings_get_string(settings, "profile");
		silent = !g_strcmp0(profile, "silent");
		g_free(profile);
		g_object_unref(settings);
	}
	if (schema)
		g_settings_schema_unref(schema);
	return silent;
}

/* Normal mode after the jingle, as SelectMode(0) without it. Main thread. */
static void call_end_finish(struct bridge *b, const char *why)
{
	pthread_mutex_lock(&b->route_lock);
	if (b->call_ending) {
		b->call_ending = false;
		if (b->call_end_timeout)
			g_source_remove(b->call_end_timeout);
		b->call_end_timeout = 0;
		pthread_mutex_lock(&b->out_lock);
		b->jingle_playing = false;
		pthread_mutex_unlock(&b->out_lock);
		fprintf(stderr, "audio-hal-bridge: call end sound %s\n", why);
		select_mode(b, false);
		if (b->bus)
			call_audio_changed(b);
	}
	pthread_mutex_unlock(&b->route_lock);
	bt_schedule(b); /* a headset leaves hands-free now */
}

static gboolean on_call_end_timeout(gpointer data)
{
	struct bridge *b = data;
	pthread_mutex_lock(&b->route_lock);
	b->call_end_timeout = 0;
	pthread_mutex_unlock(&b->route_lock);
	call_end_finish(b, "not through in time");
	return G_SOURCE_REMOVE;
}

/* The jingle's last transfer is with the HAL: normal mode once it has sounded */
static gboolean on_jingle_tail(gpointer data)
{
	struct jingle_played *played = data;
	struct bridge *b = played->bridge;
	pthread_mutex_lock(&b->route_lock);
	bool current = b->call_ending && played->gen == b->call_end_gen;
	pthread_mutex_unlock(&b->route_lock);
	if (current)
		call_end_finish(b, "played");
	g_free(played);
	return G_SOURCE_REMOVE;
}

static gboolean on_jingle_played(gpointer data)
{
	g_timeout_add(CALL_END_TAIL_MS, on_jingle_tail, data);
	return G_SOURCE_REMOVE;
}

/* Plays a sound of a call, this many times in a row (0: until it is stopped), on the call's route
 * (earpiece, speaker, or the headset over SCO), as loud as the call. One that plays already ends
 * here. Call with route_lock held, main thread. Returns the gain. */
static float jingle_start(struct bridge *b, const struct jingle *jingle, unsigned times)
{
	float gain = call_sound_gain(b);
	pthread_mutex_lock(&b->out_lock);
	b->jingle = jingle;
	b->jingle_frames = times ? jingle->frames * times : SIZE_MAX;
	b->jingle_pos = 0;
	b->jingle_gain = gain;
	b->jingle_gen = b->call_end_gen;
	b->jingle_playing = true;
	pthread_cond_signal(&b->out_cond); /* out of standby */
	pthread_mutex_unlock(&b->out_lock);
	return gain;
}

/* The ringback tone starts or stops as b->ringback and the call mode say: GNOME Calls may ask for
 * call mode after the other side's phone started to ring. Another sound that took its place goes
 * on. Call with route_lock held, main thread. */
static void ringback_update(struct bridge *b)
{
	bool want = b->ringback && b->call && !b->call_ending;
	pthread_mutex_lock(&b->out_lock);
	bool playing = b->jingle_playing && b->jingle == &b->ringback_jingle;
	if (playing && !want)
		b->jingle_playing = false;
	pthread_mutex_unlock(&b->out_lock);
	if (want && !playing)
		fprintf(stderr, "audio-hal-bridge: ringback tone, gain %.2f\n", jingle_start(b, &b->ringback_jingle, 0));
	else if (playing && !want)
		fprintf(stderr, "audio-hal-bridge: ringback tone off\n");
}

/* A call ended: its sound plays, the busy tone if the other side was busy, and call mode (with it
 * a headset's hold) stays until it is through (call_end_finish). Call with route_lock held, main
 * thread. Returns false if no sound plays: then normal mode follows at once. */
static bool call_end_start(struct bridge *b)
{
	bool busy = b->call_busy && b->busy_jingle.frames;
	const struct jingle *jingle = busy ? &b->busy_jingle : &b->end_jingle;
	unsigned times = busy ? CALL_BUSY_TIMES : 1;
	b->call_busy = false;
	if (!jingle->frames || (!busy && feedback_silent()))
		return false;
	b->call_ending = true;
	b->call_end_gen++;
	float gain = jingle_start(b, jingle, times);
	b->call_end_timeout = g_timeout_add(jingle->frames * times * 1000 / RATE + OUT_WARMUP_MS + CALL_END_SLACK_MS,
					    on_call_end_timeout, b);
	fprintf(stderr, "audio-hal-bridge: call %s sound, gain %.2f\n", busy ? "busy" : "end", gain);
	return true;
}

/* The other side answered: the sound plays on top of the call. call_end_gen stays as it is, so
 * the sound's end changes nothing (on_jingle_tail). Call with route_lock held, main thread. */
static void call_connected(struct bridge *b)
{
	if (!b->call || b->call_ending || !b->connected_jingle.frames || feedback_silent())
		return;
	fprintf(stderr, "audio-hal-bridge: call connected sound, gain %.2f\n",
		jingle_start(b, &b->connected_jingle, 1));
}

/* ModemManager's MMCallState and MMCallStateReason */
#define MM_CALL_RINGING_OUT 2 /* below it: unknown, dialing */
#define MM_CALL_ACTIVE 4
#define MM_CALL_TERMINATED 7
#define MM_CALL_REFUSED_OR_BUSY 5

/* StateChanged of a mobile call. GNOME Calls gets the same signal and only then ends call mode:
 * the busy call is known here by then (otherwise it ends with the usual sound). */
static void on_call_signal(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			   const char *signal, GVariant *params, gpointer user_data)
{
	struct bridge *b = user_data;
	gint32 before, now;
	guint32 reason;
	if (!g_variant_is_of_type(params, G_VARIANT_TYPE("(iiu)")))
		return;
	g_variant_get(params, "(iiu)", &before, &now, &reason);
	pthread_mutex_lock(&b->route_lock);
	/* The other side answered, or the call ended without it: the modem may not say so itself */
	if ((now == MM_CALL_ACTIVE || now == MM_CALL_TERMINATED) && before <= MM_CALL_RINGING_OUT) {
		b->ringback = false;
		ringback_update(b);
	}
	if (now == MM_CALL_TERMINATED)
		b->call_busy = reason == MM_CALL_REFUSED_OR_BUSY;
	else if (now == MM_CALL_ACTIVE && before <= MM_CALL_RINGING_OUT)
		call_connected(b);
	pthread_mutex_unlock(&b->route_lock);
}

/* oFono: the network sends no ringback tone for the outgoing call (true), or the tone has to stop */
static void on_ringback_signal(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			       const char *signal, GVariant *params, gpointer user_data)
{
	struct bridge *b = user_data;
	gboolean play;
	if (!g_variant_is_of_type(params, G_VARIANT_TYPE("(b)")))
		return;
	g_variant_get(params, "(b)", &play);
	pthread_mutex_lock(&b->route_lock);
	b->ringback = play;
	ringback_update(b);
	pthread_mutex_unlock(&b->route_lock);
}

static void on_system_bus(GObject *source, GAsyncResult *result, gpointer user_data)
{
	struct bridge *b = user_data;
	GError *error = NULL;
	b->system_bus = g_bus_get_finish(result, &error);
	if (!b->system_bus) {
		fprintf(stderr, "audio-hal-bridge: no busy, ringback and connected sound: %s\n", error->message);
		g_error_free(error);
		return;
	}
	g_dbus_connection_set_exit_on_close(b->system_bus, FALSE);
	g_dbus_connection_signal_subscribe(b->system_bus, "org.freedesktop.ModemManager1",
					   "org.freedesktop.ModemManager1.Call", "StateChanged", NULL, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_call_signal, b, NULL);
	g_dbus_connection_signal_subscribe(b->system_bus, "org.ofono", "org.ofono.VoiceCallManager", "RingbackTone",
					   NULL, NULL, G_DBUS_SIGNAL_FLAGS_NONE, on_ringback_signal, b, NULL);
	awake_apply(b); /* sound that played before the bus was there */
}

/* A call again while the jingle plays: it stops, call mode stays. Call with route_lock held. */
static void call_end_cancel(struct bridge *b)
{
	b->call_ending = false;
	b->call_end_gen++; /* the jingle's end belongs to no call any more */
	if (b->call_end_timeout)
		g_source_remove(b->call_end_timeout);
	b->call_end_timeout = 0;
	pthread_mutex_lock(&b->out_lock);
	b->jingle_playing = false;
	pthread_mutex_unlock(&b->out_lock);
	fprintf(stderr, "audio-hal-bridge: call end sound cut short: a call again\n");
}

static void on_call_audio_method(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
				 const char *method, GVariant *params, GDBusMethodInvocation *invocation,
				 gpointer user_data)
{
	struct bridge *b = user_data;
	pthread_mutex_lock(&b->route_lock);
	if (!strcmp(method, "SelectMode")) {
		guint32 mode;
		g_variant_get(params, "(u)", &mode);
		if (mode > 1) {
			pthread_mutex_unlock(&b->route_lock);
			g_dbus_method_invocation_return_error(invocation, G_DBUS_ERROR, G_DBUS_ERROR_INVALID_ARGS,
							      "Unknown mode %u", mode);
			return;
		}
		if (mode == 1) {
			b->call_busy = false; /* an earlier call's */
			if (b->call_ending)
				call_end_cancel(b);
		} else {
			b->ringback = false;
			ringback_update(b);
		}
		/* After a call the jingle first, normal mode follows it (call_end_finish); the reply
		 * does not wait for it */
		if (!b->call_ending && !(mode == 0 && b->call && call_end_start(b)))
			select_mode(b, mode == 1);
		ringback_update(b); /* it may ring there already */
	} else if (!strcmp(method, "EnableSpeaker")) {
		gboolean enable;
		g_variant_get(params, "(b)", &enable);
		b->call_speaker = enable;
		route(b);
	} else if (!strcmp(method, "MuteMic")) {
		gboolean mute;
		g_variant_get(params, "(b)", &mute);
		b->mic_muted = mute;
		b->dev->set_mic_mute(b->dev, mute);
	}
	call_audio_changed(b);
	pthread_mutex_unlock(&b->route_lock);
	bt_schedule(b); /* a call on a Bluetooth headset goes there */
	g_dbus_method_invocation_return_value(invocation, g_variant_new("(b)", TRUE));
}

static GVariant *on_call_audio_get(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
				   const char *property, GError **error, gpointer user_data)
{
	struct bridge *b = user_data;
	pthread_mutex_lock(&b->route_lock);
	GVariant *value = call_audio_property(b, property);
	pthread_mutex_unlock(&b->route_lock);
	if (!value)
		g_set_error(error, G_DBUS_ERROR, G_DBUS_ERROR_UNKNOWN_PROPERTY, "Unknown property %s", property);
	return value;
}

static const GDBusInterfaceVTable call_audio_vtable = {on_call_audio_method, on_call_audio_get, NULL, {0}};

static void on_session_bus(GDBusConnection *bus, const char *name, gpointer user_data)
{
	struct bridge *b = user_data;
	GDBusNodeInfo *info = g_dbus_node_info_new_for_xml(call_audio_xml, NULL);
	b->bus = bus;
	g_dbus_connection_register_object(bus, "/org/mobian_project/CallAudio", info->interfaces[0],
					  &call_audio_vtable, b, NULL, NULL);
	g_dbus_node_info_unref(info);
}

static gboolean on_quit_signal(gpointer user_data)
{
	struct bridge *b = user_data;
	g_main_loop_quit(b->main_loop);
	return G_SOURCE_REMOVE;
}

int main(int argc, char *argv[])
{
	static struct bridge b = {
		.route_lock = PTHREAD_MUTEX_INITIALIZER,
		.ref_lock = PTHREAD_MUTEX_INITIALIZER,
		.routed_out = AUDIO_DEVICE_OUT_SPEAKER, /* as open_hal() opens the output */
		.speaker_routed = true,
		.speaker_media = true,
		.media_gain = 1.0f,
		.out_lock = PTHREAD_MUTEX_INITIALIZER,
		.out_cond = PTHREAD_COND_INITIALIZER,
		.in_lock = PTHREAD_MUTEX_INITIALIZER,
		.in_cond = PTHREAD_COND_INITIALIZER,
		.hal_out_lock = PTHREAD_MUTEX_INITIALIZER,
		.hal_in_lock = PTHREAD_MUTEX_INITIALIZER,
		.fm_lock = PTHREAD_MUTEX_INITIALIZER,
		.fm_cond = PTHREAD_COND_INITIALIZER,
		.sco_restore = -1,
		.role_phone_gain = -1.0f,
		.hf_applied = -1.0f,
	};

	describe_ports(&b);
	b.enhances = enhance_available();
	atomic_store(&b.volume_port, &b.speaker); /* until the "default" metadata says otherwise */
	load_call_volume(&b);
	load_jingle(&b.end_jingle, CALL_END_SOUND);
	load_jingle(&b.busy_jingle, CALL_BUSY_SOUND);
	load_jingle(&b.connected_jingle, CALL_CONNECTED_SOUND);
	make_ringback(&b.ringback_jingle);
	if (open_hal(&b))
		return 1;
	b.aec = aec_new(RATE, 2, 1);
	if (!b.aec)
		fprintf(stderr, "audio-hal-bridge: no echo canceller\n");
	/* A hint only, AEC3 finds the delay itself: output latency plus one capture transfer */
	b.aec_delay = b.out->get_latency(b.out) + b.microphone.chunk / b.microphone.frame_size * 1000 / RATE;

	pw_init(&argc, &argv);
	b.loop = pw_thread_loop_new("audio-hal-bridge", NULL);
	pw_thread_loop_lock(b.loop);
	if (pw_thread_loop_start(b.loop) || connect_port(&b, &b.speaker) || connect_port(&b, &b.earpiece) ||
	    connect_port(&b, &b.microphone)) {
		pw_thread_loop_unlock(b.loop);
		fprintf(stderr, "audio-hal-bridge: cannot connect to PipeWire\n");
		return 1;
	}
	if (b.has_fm && connect_port(&b, &b.fm) < 0) {
		fprintf(stderr, "audio-hal-bridge: no FM source\n");
		b.has_fm = false;
	}
	watch_voice(&b);
	pw_thread_loop_unlock(b.loop);
	pthread_create(&b.out_thread, NULL, playback_thread, &b);
	pthread_create(&b.in_thread, NULL, capture_thread, &b);
	if (b.has_fm)
		pthread_create(&b.fm_thread, NULL, fm_thread, &b);
	b.jack_fd = open_jack();
	if (b.jack_fd >= 0)
		pthread_create(&b.jack_thread, NULL, jack_thread, &b);
	b.uevent_fd = read_display() != -2 ? open_uevents() : -1;
	if (b.uevent_fd >= 0)
		pthread_create(&b.display_thread, NULL, display_thread, &b);

	/* callaudiod's name: the device package points its D-Bus activation at this service */
	b.main_loop = g_main_loop_new(NULL, FALSE);
	guint owner = g_bus_own_name(G_BUS_TYPE_SESSION, "org.mobian_project.CallAudio", G_BUS_NAME_OWNER_FLAGS_NONE,
				     on_session_bus, NULL, NULL, &b, NULL);
	g_bus_get(G_BUS_TYPE_SYSTEM, NULL, on_system_bus, &b);
	/* Qualcomm: the calls' state for the HAL, from qcril */
	b.qcril = qcril_audio_new("/dev/binder", qcril_set_parameters, qcril_get_parameters, &b);
	enhance_setup(&b);
	g_unix_signal_add(SIGINT, on_quit_signal, &b);
	g_unix_signal_add(SIGTERM, on_quit_signal, &b);
	g_main_loop_run(b.main_loop);
	qcril_audio_free(b.qcril);
	b.qcril = NULL;
	g_bus_unown_name(owner);
	g_clear_object(&b.inhibitor);
	g_clear_object(&b.sound_settings);
	if (b.enhance_shown)
		unlink(b.enhance_shown);
	g_clear_pointer(&b.enhance_shown, g_free);
	g_clear_object(&b.system_bus);
	/* The headset back in its profile, the HAL off Bluetooth */
	pw_thread_loop_lock(b.loop);
	if (b.sco_state != SCO_OFF)
		sco_stop(&b, "stopping");
	pw_thread_loop_unlock(b.loop);

	pthread_mutex_lock(&b.out_lock);
	pthread_mutex_lock(&b.in_lock);
	pthread_mutex_lock(&b.fm_lock);
	b.quit = true;
	pthread_cond_signal(&b.out_cond);
	pthread_cond_signal(&b.in_cond);
	pthread_cond_signal(&b.fm_cond);
	pthread_mutex_unlock(&b.fm_lock);
	pthread_mutex_unlock(&b.in_lock);
	pthread_mutex_unlock(&b.out_lock);
	/* A thread blocked in the HAL returns within one transfer */
	pthread_join(b.out_thread, NULL);
	pthread_join(b.in_thread, NULL);
	if (b.has_fm)
		pthread_join(b.fm_thread, NULL);
	if (b.jack_fd >= 0) {
		/* Blocked in read() on the input device: cancel instead of waiting for an event */
		pthread_cancel(b.jack_thread);
		pthread_join(b.jack_thread, NULL);
		close(b.jack_fd);
	}
	if (b.uevent_fd >= 0) {
		pthread_cancel(b.display_thread);
		pthread_join(b.display_thread, NULL);
		close(b.uevent_fd);
	}

	pw_thread_loop_lock(b.loop);
	if (b.registry) {
		spa_hook_remove(&b.registry_listener);
		pw_proxy_destroy((struct pw_proxy *)b.registry);
	}
	if (b.core)
		pw_core_disconnect(b.core);
	if (b.context)
		pw_context_destroy(b.context);
	pw_stream_destroy(b.speaker.stream);
	pw_stream_destroy(b.earpiece.stream);
	if (b.phones.stream)
		pw_stream_destroy(b.phones.stream);
	if (b.display.stream)
		pw_stream_destroy(b.display.stream);
	pw_stream_destroy(b.microphone.stream);
	if (b.bt_mic.stream)
		pw_stream_destroy(b.bt_mic.stream);
	if (b.fm.stream)
		pw_stream_destroy(b.fm.stream);
	pw_thread_loop_unlock(b.loop);
	pw_thread_loop_stop(b.loop);
	pw_thread_loop_destroy(b.loop);

	b.dev->close_output_stream(b.dev, b.out);
	b.dev->close_input_stream(b.dev, b.in);
	b.dev->common.close(&b.dev->common);
	if (b.aec)
		aec_free(b.aec);
	enhance_free(b.enhance_loaded);
	g_free(b.end_jingle.pcm);
	g_free(b.busy_jingle.pcm);
	g_free(b.connected_jingle.pcm);
	g_free(b.ringback_jingle.pcm);
	pw_deinit();
	return 0;
}

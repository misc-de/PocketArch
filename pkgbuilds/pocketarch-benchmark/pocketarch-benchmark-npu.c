// SPDX-License-Identifier: MIT
// pocketarch-benchmark-npu: EfficientNet-Lite0 (recognizes what a picture shows, 224x224) on the NPU,
// with int8 and with float16 numbers, and for comparison with int8 on the CPU. Prints pictures per
// second (bench-util.h). An NPU without float16 (Qualcomm's HTP of the Edge 50 Ultra: it takes the
// 8-bit model, not the float one) is reported as "info unsupported npu-float16", not as a failure.
//
// The NPU's device belongs to root, so this runs as a service behind a socket
// (pocketarch-benchmark-npu.socket), in a sandbox. Whoever connects gets the output and cannot send
// anything: models and input are fixed. When they hang up, the next line ends the program
// (SIGPIPE).
//
// Usage: pocketarch-benchmark-npu [-s seconds] [MODEL_DIRECTORY]
#include "bench-util.h"

#include <plinius-tflite.h>

#include <signal.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>

#ifndef MODELS
#define MODELS "/usr/share/pocketarch-benchmark"
#endif

typedef struct {
	const char *key;
	const char *model;
	const char *accelerator;  /* NULL: CPU */
} Run;

static const Run runs[] = {
	/* "npu": whichever the phone has (MediaTek's APU, Qualcomm's HTP) */
	{ "npu-int8", "efficientnet_lite0_int8.tflite", "npu" },
	{ "npu-float16", "efficientnet_lite0_float32.tflite", "npu" },
	{ "npu-cpu", "efficientnet_lite0_int8.tflite", NULL },
};

static void
fill_input (PlTfl *model)
{
	uint32_t seed = 1;

	for (int i = 0; i < pltfl_input_count (model); i++) {
		PlTflTensorInfo tensor;
		void *data = pltfl_input (model, i, &tensor);

		for (size_t j = 0; j < tensor.bytes / (tensor.type == PLTFL_FLOAT32 ? 4 : 1); j++) {
			seed = seed * 1664525 + 1013904223;
			if (tensor.type == PLTFL_FLOAT32)
				((float *) data)[j] = (seed >> 24) / 255.0f;
			else
				((uint8_t *) data)[j] = seed >> 24;
		}
	}
}

/* Pictures per second over the given time; negative when a run fails */
static double
speed (PlTfl *model, double seconds)
{
	double begin = now_s (), end;
	long pictures = 0;

	do {
		if (pltfl_invoke (model) != 0)
			return -1;
		pictures++;
		end = now_s ();
	} while (end - begin < seconds);
	return pictures / (end - begin);
}

/* The NPU ran the 8-bit model: a float model it does not take is a missing ability, no failure */
static int npu_works;

static int
measure (const Run *run, const char *directory, double seconds)
{
	PlTflOptions options;
	char path[4096], *error = NULL;
	PlTfl *model;
	double rate;

	pltfl_options_init (&options);
	options.accelerator = run->accelerator;
	options.threads = 4;
	options.allow_fp16 = 1;
	snprintf (path, sizeof path, "%s/%s", directory, run->model);
	model = pltfl_open (path, &options, &error);
	if (!model) {
		error_line ("%s", error ? error : path);
		free (error);
		return 1;
	}
	/* plinius-tflite falls back to the CPU; that would be no result for the NPU */
	if (run->accelerator && pltfl_npu_nodes (model) == 0) {
		pltfl_close (model);
		if (npu_works) {
			info ("unsupported", run->key);
			return 0;
		}
		error_line ("The NPU cannot be used");
		return 1;
	}
	fill_input (model);
	rate = speed (model, seconds / 4);
	if (rate > 0)
		rate = speed (model, seconds);
	if (rate > 0) {
		result (run->key, rate);
		npu_works |= run->accelerator != NULL;
	} else
		error_line ("The model does not run");
	pltfl_close (model);
	return rate > 0 ? 0 : 1;
}

int
main (int argc, char **argv)
{
	double seconds = 1.5;
	int opt, status = 0;

	signal (SIGPIPE, SIG_DFL);
	while ((opt = getopt (argc, argv, "s:")) != -1) {
		if (opt != 's')
			return 2;
		seconds = atof (optarg);
	}
	for (size_t i = 0; i < sizeof runs / sizeof *runs && status == 0; i++)
		status = measure (&runs[i], optind < argc ? argv[optind] : MODELS, seconds);
	fflush (stdout);
	/* Not return: the vendor's exit handlers crash after the NPU was used */
	pltfl_exit (status);
}

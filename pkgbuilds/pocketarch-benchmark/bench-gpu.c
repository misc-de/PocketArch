// SPDX-License-Identifier: MIT
// GPU: OpenGL ES 3.1 into a picture of 1080x1920 that never reaches the screen, so neither the
// compositor nor the refresh rate limits it.
//
//   geometry   100 lit rings of 9216 triangles each                        frames/s
//   shading    a landscape of noise computed for every pixel               frames/s
//   texture    a large ETC2 texture over the whole picture, blended in     gigapixels/s
//              layers (compressed, as games load their textures)
//   compute    multiply-add in float32 in a compute shader                 GFLOPS
#include "bench.h"
#include "bench-util.h"

#include <EGL/egl.h>
#include <GLES3/gl31.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#define WIDTH 1080
#define HEIGHT 1920

#define RINGS 100
#define RING_U 96
#define RING_V 48
#define LAYERS 16
#define TEXTURE_SIZE 2048
#define TEXTURE_LEVELS 12 /* 2048 down to 1 */
#define COMPUTE_ITEMS (256 * 256)
#define COMPUTE_STEPS 256

static const char geometry_vertex[] =
	"#version 310 es\n"
	"layout(location = 0) in vec3 position;\n"
	"layout(location = 1) in vec3 normal;\n"
	"uniform float time;\n"
	"out vec3 n;\n"
	"out vec3 color;\n"
	"void main() {\n"
	"  float i = float(gl_InstanceID);\n"
	"  float a = time + i, c = cos(a), s = sin(a);\n"
	"  mat3 turn = mat3(c, 0., -s, 0., 1., 0., s, 0., c) * mat3(1., 0., 0., 0., c, s, 0., -s, c);\n"
	"  vec3 p = turn * position * 0.16;\n"
	"  vec2 place = vec2(mod(i, 10.), floor(i / 10.)) * 0.2 - 0.9;\n"
	"  n = turn * normal;\n"
	"  color = 0.5 + 0.5 * cos(i + vec3(0., 2., 4.));\n"
	"  gl_Position = vec4(p.x * 1.6 + place.x, p.y + place.y, p.z, 1.);\n"
	"}\n";

static const char geometry_fragment[] =
	"#version 310 es\n"
	"precision highp float;\n"
	"in vec3 n;\n"
	"in vec3 color;\n"
	"out vec4 pixel;\n"
	"void main() {\n"
	"  vec3 m = normalize(n), l = normalize(vec3(0.4, 0.6, -0.7));\n"
	"  float light = max(dot(m, l), 0.), shine = pow(max(dot(reflect(-l, m), vec3(0., 0., -1.)), 0.), 32.);\n"
	"  pixel = vec4(color * (0.2 + 0.8 * light) + shine, 1.);\n"
	"}\n";

/* One triangle over the whole picture */
static const char screen_vertex[] =
	"#version 310 es\n"
	"out vec2 uv;\n"
	"void main() {\n"
	"  uv = vec2(gl_VertexID == 1 ? 2. : 0., gl_VertexID == 2 ? 2. : 0.);\n"
	"  gl_Position = vec4(uv * 2. - 1., 0., 1.);\n"
	"}\n";

static const char shading_fragment[] =
	"#version 310 es\n"
	"precision highp float;\n"
	"in vec2 uv;\n"
	"uniform float time;\n"
	"out vec4 pixel;\n"
	"float hash(vec2 p) {\n"
	"  p = fract(p * vec2(0.1031, 0.1030));\n"
	"  p += dot(p, p.yx + 33.33);\n"
	"  return fract((p.x + p.y) * p.x);\n"
	"}\n"
	"float noise(vec2 p) {\n"
	"  vec2 i = floor(p), f = fract(p);\n"
	"  f = f * f * (3. - 2. * f);\n"
	"  return mix(mix(hash(i), hash(i + vec2(1., 0.)), f.x),\n"
	"             mix(hash(i + vec2(0., 1.)), hash(i + 1.), f.x), f.y);\n"
	"}\n"
	"float land(vec2 p) {\n"
	"  float h = 0., a = 0.5;\n"
	"  for (int i = 0; i < 6; i++) {\n"
	"    h += a * noise(p);\n"
	"    p = mat2(1.6, 1.2, -1.2, 1.6) * p;\n"
	"    a *= 0.5;\n"
	"  }\n"
	"  return h;\n"
	"}\n"
	"void main() {\n"
	"  vec2 p = uv * vec2(4., 7.) + time;\n"
	"  vec2 q = vec2(land(p), land(p + 5.2));\n"
	"  vec2 r = vec2(land(p + 4. * q + 1.7), land(p + 4. * q + 8.3));\n"
	"  float h = land(p + 4. * r);\n"
	"  pixel = vec4(mix(vec3(0.1, 0.2, 0.4), vec3(0.9, 0.7, 0.4), h) + 0.2 * r.xyx, 1.);\n"
	"}\n";

static const char texture_fragment[] =
	"#version 310 es\n"
	"precision highp float;\n"
	"in vec2 uv;\n"
	"uniform float time;\n"
	"uniform sampler2D picture;\n"
	"out vec4 pixel;\n"
	"void main() { pixel = vec4(texture(picture, uv * 1.3 + time).rgb, 0.1); }\n";

/* Four vec4 per step, a multiplication and an addition each: 32 operations. The values stay near
 * 1 and depend on the buffer, so nothing can be computed beforehand. */
static const char compute_source[] =
	"#version 310 es\n"
	"precision highp float;\n"
	"layout(local_size_x = 64) in;\n"
	"layout(std430, binding = 0) buffer Data { vec4 data[]; };\n"
	"void main() {\n"
	"  vec4 a = data[gl_GlobalInvocationID.x], b = a + 0.1, c = a + 0.2, d = a + 0.3;\n"
	"  vec4 m = a * 0.0001 + 0.9998, k = a * 0.0001 + 0.0001;\n"
	"  for (int i = 0; i < 256; i++) {\n"
	"    a = a * m + k; b = b * m + k; c = c * m + k; d = d * m + k;\n"
	"  }\n"
	"  data[gl_GlobalInvocationID.x] = fract(a + b + c + d);\n"
	"}\n";

static GLuint
shader (GLuint program, GLenum type, const char *source)
{
	GLuint s = glCreateShader (type);
	GLint ok = 0;

	glShaderSource (s, 1, &source, NULL);
	glCompileShader (s);
	glGetShaderiv (s, GL_COMPILE_STATUS, &ok);
	if (!ok) {
		char log[512] = "";

		glGetShaderInfoLog (s, sizeof log, NULL, log);
		fprintf (stderr, "%s\n", log);
	}
	glAttachShader (program, s);
	glDeleteShader (s);
	return s;
}

/* A linked program in use, or 0; fragment NULL: vertex is a compute shader */
static GLuint
use_program (const char *vertex, const char *fragment)
{
	GLuint p = glCreateProgram ();
	GLint ok = 0;

	shader (p, fragment ? GL_VERTEX_SHADER : GL_COMPUTE_SHADER, vertex);
	if (fragment)
		shader (p, GL_FRAGMENT_SHADER, fragment);
	glLinkProgram (p);
	glGetProgramiv (p, GL_LINK_STATUS, &ok);
	if (!ok)
		return 0;
	glUseProgram (p);
	return p;
}

static void
make_ring (void)
{
	const int nv = (RING_U + 1) * (RING_V + 1), ni = RING_U * RING_V * 6;
	float *v = malloc (nv * 6 * sizeof *v), *pv = v;
	GLushort *e = malloc (ni * sizeof *e), *pe = e;
	GLuint buffers[2];

	if (!v || !e)
		abort ();
	for (int i = 0; i <= RING_U; i++)
		for (int j = 0; j <= RING_V; j++) {
			float a = 2 * (float) M_PI * i / RING_U, b = 2 * (float) M_PI * j / RING_V;
			float n[3] = { cosf (a) * cosf (b), sinf (a) * cosf (b), sinf (b) };

			*pv++ = 0.7f * cosf (a) + 0.3f * n[0];
			*pv++ = 0.7f * sinf (a) + 0.3f * n[1];
			*pv++ = 0.3f * n[2];
			memcpy (pv, n, sizeof n);
			pv += 3;
		}
	for (int i = 0; i < RING_U; i++)
		for (int j = 0; j < RING_V; j++) {
			int p = i * (RING_V + 1) + j, q = p + RING_V + 1;

			*pe++ = p; *pe++ = q; *pe++ = p + 1;
			*pe++ = p + 1; *pe++ = q; *pe++ = q + 1;
		}
	glGenBuffers (2, buffers);
	glBindBuffer (GL_ARRAY_BUFFER, buffers[0]);
	glBufferData (GL_ARRAY_BUFFER, nv * 6 * sizeof *v, v, GL_STATIC_DRAW);
	glBindBuffer (GL_ELEMENT_ARRAY_BUFFER, buffers[1]);
	glBufferData (GL_ELEMENT_ARRAY_BUFFER, ni * sizeof *e, e, GL_STATIC_DRAW);
	glVertexAttribPointer (0, 3, GL_FLOAT, GL_FALSE, 6 * sizeof *v, (void *) 0);
	glVertexAttribPointer (1, 3, GL_FLOAT, GL_FALSE, 6 * sizeof *v, (void *) (3 * sizeof *v));
	free (v);
	free (e);
}

/* ETC2, the compressed format every OpenGL ES 3 GPU reads: games ship their textures so, and an
 * uncompressed one would measure how fast the GPU fetches raw data instead. Any 8 bytes are a valid
 * block; every mipmap level gets noise of its own, as glGenerateMipmap cannot fill a compressed
 * texture. */
static void
make_texture (void)
{
	const int levels = TEXTURE_LEVELS, blocks = (TEXTURE_SIZE / 4) * (TEXTURE_SIZE / 4);
	uint32_t *data = malloc (blocks * 8), seed = 1;
	GLuint texture;

	if (!data)
		abort ();
	glGenTextures (1, &texture);
	glBindTexture (GL_TEXTURE_2D, texture);
	glTexStorage2D (GL_TEXTURE_2D, levels, GL_COMPRESSED_RGB8_ETC2, TEXTURE_SIZE, TEXTURE_SIZE);
	for (int level = 0, size = TEXTURE_SIZE; level < levels; level++, size /= 2) {
		int n = ((size + 3) / 4) * ((size + 3) / 4);

		for (int i = 0; i < n * 2; i++)
			data[i] = seed = seed * 1664525 + 1013904223;
		glCompressedTexSubImage2D (GL_TEXTURE_2D, level, 0, 0, size, size, GL_COMPRESSED_RGB8_ETC2, n * 8,
					   data);
	}
	glTexParameteri (GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR_MIPMAP_LINEAR);
	free (data);
}

static void
draw_geometry (void)
{
	glClear (GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT);
	glDrawElementsInstanced (GL_TRIANGLES, RING_U * RING_V * 6, GL_UNSIGNED_SHORT, 0, RINGS);
}

static void
draw_screen (void)
{
	glDrawArrays (GL_TRIANGLES, 0, 3);
}

static void
draw_layers (void)
{
	glClear (GL_COLOR_BUFFER_BIT);
	glDrawArraysInstanced (GL_TRIANGLES, 0, 3, LAYERS);
}

static void
dispatch (void)
{
	glDispatchCompute (COMPUTE_ITEMS / 64, 1, 1);
	glMemoryBarrier (GL_SHADER_STORAGE_BARRIER_BIT);
}

/* Draws for the given time and returns the frames per second. At most two frames wait in the GPU,
 * and the time ends when the last one is done. */
static double
draw_frames (GLint time, void (*draw) (void), double seconds)
{
	GLsync pending[2] = { NULL, NULL };
	double begin = now_s ();
	long frames = 0;

	do {
		GLsync *slot = &pending[frames & 1];

		if (*slot) {
			glClientWaitSync (*slot, GL_SYNC_FLUSH_COMMANDS_BIT, 5000000000ull);
			glDeleteSync (*slot);
		}
		if (time >= 0)
			glUniform1f (time, frames * 0.01f);
		draw ();
		*slot = glFenceSync (GL_SYNC_GPU_COMMANDS_COMPLETE, 0);
		glFlush ();
		frames++;
	} while (now_s () - begin < seconds);
	glFinish ();
	for (int i = 0; i < 2; i++)
		if (pending[i])
			glDeleteSync (pending[i]);
	return frames / (now_s () - begin);
}

/* The same after a warm-up in which the GPU reaches its clock; -1 without a program or on a GL
 * error */
static double
rate (GLuint program, void (*draw) (void), double seconds)
{
	GLint time;
	double frames;

	if (!program)
		return -1;
	time = glGetUniformLocation (program, "time");
	draw_frames (time, draw, seconds / 4);
	frames = draw_frames (time, draw, seconds);
	return glGetError () == GL_NO_ERROR ? frames : -1;
}

/* An OpenGL ES 3.1 context without a window; NULL or what failed */
static const char *
make_context (void)
{
	static const EGLint config_attributes[] = {
		EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT,
		EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_NONE,
	};
	static const EGLint context_attributes[] = {
		EGL_CONTEXT_MAJOR_VERSION, 3, EGL_CONTEXT_MINOR_VERSION, 1, EGL_NONE,
	};
	static const EGLint surface_attributes[] = { EGL_WIDTH, 16, EGL_HEIGHT, 16, EGL_NONE };
	EGLDisplay display = eglGetDisplay (EGL_DEFAULT_DISPLAY);
	EGLSurface surface;
	EGLContext context;
	EGLConfig config;
	EGLint n = 0;

	if (display == EGL_NO_DISPLAY || !eglInitialize (display, NULL, NULL))
		return "No GPU driver";
	if (!eglBindAPI (EGL_OPENGL_ES_API)
	    || !eglChooseConfig (display, config_attributes, &config, 1, &n) || n < 1)
		return "No OpenGL ES 3";
	surface = eglCreatePbufferSurface (display, config, surface_attributes);
	context = eglCreateContext (display, config, EGL_NO_CONTEXT, context_attributes);
	if (!context || !eglMakeCurrent (display, surface, surface, context))
		return "No OpenGL ES 3.1";
	return NULL;
}

int
bench_gpu (const BenchOptions *options)
{
	const char *failed = make_context ();
	GLuint target[2], frame, array, data;
	double values[4];
	float *items;

	if (failed) {
		error_line ("%s", failed);
		return 1;
	}
	info ("gpu-name", (const char *) glGetString (GL_RENDERER));
	info ("gpu-version", (const char *) glGetString (GL_VERSION));

	glGenRenderbuffers (2, target);
	glGenFramebuffers (1, &frame);
	glBindFramebuffer (GL_FRAMEBUFFER, frame);
	glBindRenderbuffer (GL_RENDERBUFFER, target[0]);
	glRenderbufferStorage (GL_RENDERBUFFER, GL_RGBA8, WIDTH, HEIGHT);
	glFramebufferRenderbuffer (GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_RENDERBUFFER, target[0]);
	glBindRenderbuffer (GL_RENDERBUFFER, target[1]);
	glRenderbufferStorage (GL_RENDERBUFFER, GL_DEPTH_COMPONENT24, WIDTH, HEIGHT);
	glFramebufferRenderbuffer (GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, target[1]);
	glViewport (0, 0, WIDTH, HEIGHT);
	glGenVertexArrays (1, &array);
	glBindVertexArray (array);

	make_ring ();
	glEnableVertexAttribArray (0);
	glEnableVertexAttribArray (1);
	glEnable (GL_DEPTH_TEST);
	values[0] = rate (use_program (geometry_vertex, geometry_fragment), draw_geometry, options->seconds);
	glDisableVertexAttribArray (0);
	glDisableVertexAttribArray (1);
	glDisable (GL_DEPTH_TEST);
	if (values[0] > 0)
		result ("gpu-geometry", values[0]);

	values[1] = rate (use_program (screen_vertex, shading_fragment), draw_screen, options->seconds);
	if (values[1] > 0)
		result ("gpu-shading", values[1]);

	make_texture ();
	glEnable (GL_BLEND);
	glBlendFunc (GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
	values[2] = rate (use_program (screen_vertex, texture_fragment), draw_layers, options->seconds)
		    * LAYERS * WIDTH * HEIGHT / 1e9;
	glDisable (GL_BLEND);
	if (values[2] > 0)
		result ("gpu-texture", values[2]);

	items = malloc (COMPUTE_ITEMS * 4 * sizeof *items);
	if (!items)
		abort ();
	for (int i = 0; i < COMPUTE_ITEMS * 4; i++)
		items[i] = (i % 1000) / 1000.0f;
	glGenBuffers (1, &data);
	glBindBuffer (GL_SHADER_STORAGE_BUFFER, data);
	glBufferData (GL_SHADER_STORAGE_BUFFER, COMPUTE_ITEMS * 4 * sizeof *items, items, GL_DYNAMIC_COPY);
	glBindBufferBase (GL_SHADER_STORAGE_BUFFER, 0, data);
	free (items);
	values[3] = rate (use_program (compute_source, NULL), dispatch, options->seconds)
		    * COMPUTE_ITEMS * COMPUTE_STEPS * 32 / 1e9;
	if (values[3] > 0)
		result ("gpu-compute", values[3]);

	for (int i = 0; i < 4; i++)
		if (values[i] <= 0) {
			error_line ("The GPU driver failed");
			return 1;
		}
	return 0;
}

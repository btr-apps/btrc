#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../Shim/ShimBuiltinNames.h"
#include "SharedFrameGles.h"
#include <dlfcn.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* A frame read through EGL: the planes become an EGLImage on an EGL device,
 * bound as an external texture, which the driver samples in whatever layout
 * it allocated, compressed or not. One draw copies it into an RGBA8
 * framebuffer that glReadPixels reads.
 *
 * YUV is converted here where the planes can be sampled one by one: each
 * plane is imported as an image of one 8- or 16-bit channel (R8 or R16, the
 * chroma plane twice as wide, Cb and Cr in turn), and the draw converts the
 * samples with the frame's encoding and range. That needs a layout in which
 * a plane's bytes sit where they would for any format of the same width in
 * bytes: linear, or Intel's and NVIDIA's tilings. Other layouts, and a
 * driver that does not import the planes so, leave the conversion to the
 * driver, given the encoding and range as hints; NVIDIA's takes the encoding
 * and ignores a full range.
 *
 * The device is the first EGL device (EGL_EXT_platform_device) that imports
 * the frame, and it stays open for the next. Its context is current only
 * while a frame is read; the thread's previous context is restored. The
 * EGL and GLES libraries are the system's, opened at the first read.
 * Application thread. */

typedef void *EGLDisplay, *EGLContext, *EGLSurface, *EGLConfig, *EGLImage, *EGLDeviceEXT, *EGLClientBuffer;
typedef int32_t EGLint;
typedef unsigned int EGLBoolean, EGLenum;
typedef unsigned int GLuint, GLenum, GLbitfield;
typedef int GLint, GLsizei;
typedef char GLchar;
typedef float GLfloat;
typedef unsigned char GLubyte, GLboolean;
typedef void (*Proc)(void);

enum {
    EGL_EXTENSIONS = 0x3055,
    EGL_OPENGL_ES_API = 0x30A0, EGL_CONTEXT_CLIENT_VERSION = 0x3098, EGL_DRAW = 0x3059, EGL_READ = 0x305A,
    EGL_PLATFORM_DEVICE_EXT = 0x313F, EGL_DRM_RENDER_NODE_FILE_EXT = 0x3377,
    EGL_LINUX_DMA_BUF_EXT = 0x3270,
    GL_TEXTURE_EXTERNAL_OES = 0x8D65, GL_TEXTURE_2D = 0x0DE1, GL_TEXTURE0 = 0x84C0,
    GL_TEXTURE_MIN_FILTER = 0x2801, GL_TEXTURE_MAG_FILTER = 0x2800, GL_NEAREST = 0x2600,
    GL_TEXTURE_WRAP_S = 0x2802, GL_TEXTURE_WRAP_T = 0x2803, GL_CLAMP_TO_EDGE = 0x812F,
    GL_RGBA = 0x1908, GL_UNSIGNED_BYTE = 0x1401, GL_FLOAT = 0x1406,
    GL_FRAMEBUFFER = 0x8D40, GL_COLOR_ATTACHMENT0 = 0x8CE0, GL_FRAMEBUFFER_COMPLETE = 0x8CD5,
    GL_VERTEX_SHADER = 0x8B31, GL_FRAGMENT_SHADER = 0x8B30, GL_COMPILE_STATUS = 0x8B81, GL_LINK_STATUS = 0x8B82,
    GL_TRIANGLE_STRIP = 0x0005, GL_EXTENSIONS = 0x1F03, GL_MAX_TEXTURE_SIZE = 0x0D33,
    GL_PACK_ALIGNMENT = 0x0D05, GL_BLEND = 0x0BE2, GL_SCISSOR_TEST = 0x0C11, GL_DITHER = 0x0BD0,
    GL_ARRAY_BUFFER = 0x8892, GL_NO_ERROR = 0
};

static struct {
    bool loaded, missing;
    void *egl, *gles;
    Proc (*GetProcAddress)(const char *);
    EGLBoolean (*QueryDevices)(EGLint, EGLDeviceEXT *, EGLint *);
    const char *(*QueryDeviceString)(EGLDeviceEXT, EGLint);
    EGLDisplay (*GetPlatformDisplay)(EGLenum, void *, const EGLint *);
    EGLBoolean (*Initialize)(EGLDisplay, EGLint *, EGLint *);
    EGLBoolean (*Terminate)(EGLDisplay);
    const char *(*QueryString)(EGLDisplay, EGLint);
    EGLBoolean (*BindAPI)(EGLenum);
    EGLContext (*CreateContext)(EGLDisplay, EGLConfig, EGLContext, const EGLint *);
    EGLBoolean (*DestroyContext)(EGLDisplay, EGLContext);
    EGLBoolean (*MakeCurrent)(EGLDisplay, EGLSurface, EGLSurface, EGLContext);
    EGLContext (*GetCurrentContext)(void);
    EGLDisplay (*GetCurrentDisplay)(void);
    EGLSurface (*GetCurrentSurface)(EGLint);
    EGLImage (*CreateImage)(EGLDisplay, EGLContext, EGLenum, EGLClientBuffer, const EGLint *);
    EGLBoolean (*DestroyImage)(EGLDisplay, EGLImage);
    void (*ImageTargetTexture)(GLenum, void *);
    void (*GenTextures)(GLsizei, GLuint *);
    void (*DeleteTextures)(GLsizei, const GLuint *);
    void (*BindTexture)(GLenum, GLuint);
    void (*ActiveTexture)(GLenum);
    void (*TexParameteri)(GLenum, GLenum, GLint);
    void (*TexImage2D)(GLenum, GLint, GLint, GLsizei, GLsizei, GLint, GLenum, GLenum, const void *);
    void (*GenFramebuffers)(GLsizei, GLuint *);
    void (*DeleteFramebuffers)(GLsizei, const GLuint *);
    void (*BindFramebuffer)(GLenum, GLuint);
    void (*FramebufferTexture2D)(GLenum, GLenum, GLenum, GLuint, GLint);
    GLenum (*CheckFramebufferStatus)(GLenum);
    void (*Viewport)(GLint, GLint, GLsizei, GLsizei);
    GLuint (*CreateShader)(GLenum);
    void (*ShaderSource)(GLuint, GLsizei, const GLchar *const *, const GLint *);
    void (*CompileShader)(GLuint);
    void (*GetShaderiv)(GLuint, GLenum, GLint *);
    void (*DeleteShader)(GLuint);
    GLuint (*CreateProgram)(void);
    void (*AttachShader)(GLuint, GLuint);
    void (*BindAttribLocation)(GLuint, GLuint, const GLchar *);
    void (*LinkProgram)(GLuint);
    void (*GetProgramiv)(GLuint, GLenum, GLint *);
    void (*UseProgram)(GLuint);
    GLint (*GetUniformLocation)(GLuint, const GLchar *);
    void (*Uniform1i)(GLint, GLint);
    void (*Uniform1f)(GLint, GLfloat);
    void (*Uniform2f)(GLint, GLfloat, GLfloat);
    void (*BindBuffer)(GLenum, GLuint);
    void (*VertexAttribPointer)(GLuint, GLint, GLenum, GLboolean, GLsizei, const void *);
    void (*EnableVertexAttribArray)(GLuint);
    void (*DrawArrays)(GLenum, GLint, GLsizei);
    void (*PixelStorei)(GLenum, GLint);
    void (*ReadPixels)(GLint, GLint, GLsizei, GLsizei, GLenum, GLenum, void *);
    void (*Disable)(GLenum);
    GLenum (*GetError)(void);
    const GLubyte *(*GetString)(GLenum);
    void (*GetIntegerv)(GLenum, GLint *);
} api;

static Proc symbol(void *library, const char *name) {
    void *found = library ? dlsym(library, name) : NULL;
    Proc proc = NULL;
    if (found) { memcpy(&proc, &found, sizeof proc); }
    if (!proc && api.GetProcAddress) { proc = api.GetProcAddress(name); }
    return proc;
}

#define LOAD(library, field, name) \
    do { Proc proc = symbol(library, name); if (!proc) { return false; } memcpy(&api.field, &proc, sizeof proc); } while (0)

static bool loadAll(void) {
    api.egl = dlopen("libEGL.so.1", RTLD_NOW | RTLD_LOCAL);
    api.gles = dlopen("libGLESv2.so.2", RTLD_NOW | RTLD_LOCAL);
    if (!api.egl || !api.gles) { return false; }
    LOAD(api.egl, GetProcAddress, "eglGetProcAddress");
    LOAD(api.egl, QueryDevices, "eglQueryDevicesEXT");
    LOAD(api.egl, QueryDeviceString, "eglQueryDeviceStringEXT");
    LOAD(api.egl, GetPlatformDisplay, "eglGetPlatformDisplayEXT");
    LOAD(api.egl, Initialize, "eglInitialize");
    LOAD(api.egl, Terminate, "eglTerminate");
    LOAD(api.egl, QueryString, "eglQueryString");
    LOAD(api.egl, BindAPI, "eglBindAPI");
    LOAD(api.egl, CreateContext, "eglCreateContext");
    LOAD(api.egl, DestroyContext, "eglDestroyContext");
    LOAD(api.egl, MakeCurrent, "eglMakeCurrent");
    LOAD(api.egl, GetCurrentContext, "eglGetCurrentContext");
    LOAD(api.egl, GetCurrentDisplay, "eglGetCurrentDisplay");
    LOAD(api.egl, GetCurrentSurface, "eglGetCurrentSurface");
    LOAD(api.egl, CreateImage, "eglCreateImageKHR");
    LOAD(api.egl, DestroyImage, "eglDestroyImageKHR");
    LOAD(NULL, ImageTargetTexture, "glEGLImageTargetTexture2DOES");
    LOAD(api.gles, GenTextures, "glGenTextures");
    LOAD(api.gles, DeleteTextures, "glDeleteTextures");
    LOAD(api.gles, BindTexture, "glBindTexture");
    LOAD(api.gles, ActiveTexture, "glActiveTexture");
    LOAD(api.gles, TexParameteri, "glTexParameteri");
    LOAD(api.gles, TexImage2D, "glTexImage2D");
    LOAD(api.gles, GenFramebuffers, "glGenFramebuffers");
    LOAD(api.gles, DeleteFramebuffers, "glDeleteFramebuffers");
    LOAD(api.gles, BindFramebuffer, "glBindFramebuffer");
    LOAD(api.gles, FramebufferTexture2D, "glFramebufferTexture2D");
    LOAD(api.gles, CheckFramebufferStatus, "glCheckFramebufferStatus");
    LOAD(api.gles, Viewport, "glViewport");
    LOAD(api.gles, CreateShader, "glCreateShader");
    LOAD(api.gles, ShaderSource, "glShaderSource");
    LOAD(api.gles, CompileShader, "glCompileShader");
    LOAD(api.gles, GetShaderiv, "glGetShaderiv");
    LOAD(api.gles, DeleteShader, "glDeleteShader");
    LOAD(api.gles, CreateProgram, "glCreateProgram");
    LOAD(api.gles, AttachShader, "glAttachShader");
    LOAD(api.gles, BindAttribLocation, "glBindAttribLocation");
    LOAD(api.gles, LinkProgram, "glLinkProgram");
    LOAD(api.gles, GetProgramiv, "glGetProgramiv");
    LOAD(api.gles, UseProgram, "glUseProgram");
    LOAD(api.gles, GetUniformLocation, "glGetUniformLocation");
    LOAD(api.gles, Uniform1i, "glUniform1i");
    LOAD(api.gles, Uniform1f, "glUniform1f");
    LOAD(api.gles, Uniform2f, "glUniform2f");
    LOAD(api.gles, BindBuffer, "glBindBuffer");
    LOAD(api.gles, VertexAttribPointer, "glVertexAttribPointer");
    LOAD(api.gles, EnableVertexAttribArray, "glEnableVertexAttribArray");
    LOAD(api.gles, DrawArrays, "glDrawArrays");
    LOAD(api.gles, PixelStorei, "glPixelStorei");
    LOAD(api.gles, ReadPixels, "glReadPixels");
    LOAD(api.gles, Disable, "glDisable");
    LOAD(api.gles, GetError, "glGetError");
    LOAD(api.gles, GetString, "glGetString");
    LOAD(api.gles, GetIntegerv, "glGetIntegerv");
    return true;
}

static bool load(void) {
    if (!api.loaded) {
        api.loaded = true;
        api.missing = !loadAll();
    }
    return !api.missing;
}

static int queryDevices(void **handles, int capacity) {
    EGLint count = 0;
    return api.QueryDevices(capacity, handles, &count) ? count : 0;
}

static void *createImage(void *display, const int32_t *attributes) {
    return api.CreateImage(display, NULL, EGL_LINUX_DMA_BUF_EXT, NULL, attributes);
}

static void destroyImage(void *display, void *image) { api.DestroyImage(display, image); }

typedef struct Device Device;
typedef struct FrameConversion FrameConversion;
typedef struct Previous Previous;
static Device *captureDevice(void);
static void *openDisplay(void *handle);
static const char *displayExtensions(void *display) { return api.QueryString(display, EGL_EXTENSIONS); }
static void *openContext(void *display);
static void closeContext(void *display, void *context) { api.DestroyContext(display, context); }
static void closeDisplay(void *display) { api.Terminate(display); }
static bool activate(const Device *device, Previous *previous);
static void restore(const Previous *previous, EGLDisplay ours);
static const char *textureExtensions(int *limit);
static GLuint buildProgram(bool conversion);
static void useProgram(GLuint program, uint32_t width, uint32_t height, const FrameConversion *conversion);
static bool draw(EGLImage *images, int count, uint32_t width, uint32_t height, unsigned char *rows);

#include "SharedFrameGlesPolicy.generated.h"

_Static_assert((int)FRAME_BT601 == (int)BTRC_DMABUF_BT601 &&
               (int)FRAME_BT2020 == (int)BTRC_DMABUF_BT2020 &&
               (int)FRAME_FULL == (int)BTRC_DMABUF_FULL, "DMA-BUF color codes");

static Device *captureDevice(void) {
    static Device device;
    return &device;
}

static bool activate(const Device *device, Previous *previous) {
    previous->display = api.GetCurrentDisplay();
    previous->draw = api.GetCurrentSurface(EGL_DRAW);
    previous->read = api.GetCurrentSurface(EGL_READ);
    previous->context = api.GetCurrentContext();
    return api.MakeCurrent(device->display, NULL, NULL, device->context);
}

static void restore(const Previous *previous, EGLDisplay ours) {
    if (previous->display) { api.MakeCurrent(previous->display, previous->draw, previous->read, previous->context); }
    else { api.MakeCurrent(ours, NULL, NULL, NULL); }
}

static GLuint compile(GLenum kind, const char *source) {
    GLuint shader = api.CreateShader(kind);
    GLint done = 0;
    api.ShaderSource(shader, 1, &source, NULL);
    api.CompileShader(shader);
    api.GetShaderiv(shader, GL_COMPILE_STATUS, &done);
    if (!done) { api.DeleteShader(shader); return 0; }
    return shader;
}

/* Both programs cover the framebuffer: framebuffer row 0, the first row
 * glReadPixels returns, samples the image's top row. */
static const char *VERTEX =
    "attribute vec2 position;\n"
    "varying vec2 coordinate;\n"
    "void main() { coordinate = position * 0.5 + 0.5; gl_Position = vec4(position, 0.0, 1.0); }\n";

/* Samples the external image. */
static const char *SAMPLE =
    "#extension GL_OES_EGL_image_external : require\n"
    "#ifdef GL_FRAGMENT_PRECISION_HIGH\nprecision highp float;\n#else\nprecision mediump float;\n#endif\n"
    "uniform samplerExternalOES image;\n"
    "varying vec2 coordinate;\n"
    "void main() { gl_FragColor = texture2D(image, coordinate); }\n";

/* Converts 4:2:0 samples to RGB: `luma` and `chroma` hold one channel each,
 * the chroma plane's texels alternating Cb and Cr. `scale` turns a sampled
 * value into a code value, `offsets` and `ranges` are Y's and C's black or
 * zero and their span, and `weights` are the encoding's Kr and Kb. Each
 * pixel takes the samples of its own texels, unfiltered. */
static const char *CONVERT =
    "#extension GL_OES_EGL_image_external : require\n"
    "precision highp float;\n"
    "uniform samplerExternalOES luma, chroma;\n"
    "uniform vec2 size, offsets, ranges, weights;\n"
    "uniform float scale;\n"
    "varying vec2 coordinate;\n"
    "void main() {\n"
    "  vec2 pixel = min(floor(coordinate * size), size - 1.0);\n"
    "  vec2 pairs = vec2(2.0 * ceil(size.x / 2.0), ceil(size.y / 2.0));\n"
    "  vec2 pair = vec2(2.0 * floor(pixel.x / 2.0), floor(pixel.y / 2.0));\n"
    "  float y = (texture2D(luma, (pixel + 0.5) / size).r * scale - offsets.x) / ranges.x;\n"
    "  float pb = (texture2D(chroma, (pair + vec2(0.5, 0.5)) / pairs).r * scale - offsets.y) / ranges.y;\n"
    "  float pr = (texture2D(chroma, (pair + vec2(1.5, 0.5)) / pairs).r * scale - offsets.y) / ranges.y;\n"
    "  float r = y + 2.0 * (1.0 - weights.x) * pr;\n"
    "  float b = y + 2.0 * (1.0 - weights.y) * pb;\n"
    "  float g = (y - weights.x * r - weights.y * b) / (1.0 - weights.x - weights.y);\n"
    "  gl_FragColor = vec4(clamp(vec3(r, g, b), 0.0, 1.0), 1.0);\n"
    "}\n";

static GLuint linkProgram(const char *fragment) {
    GLuint v = compile(GL_VERTEX_SHADER, VERTEX), f = compile(GL_FRAGMENT_SHADER, fragment);
    GLuint program = v && f ? api.CreateProgram() : 0;
    GLint linked = 0;
    if (program) {
        api.AttachShader(program, v);
        api.AttachShader(program, f);
        api.BindAttribLocation(program, 0, "position");
        api.LinkProgram(program);
        api.GetProgramiv(program, GL_LINK_STATUS, &linked);
    }
    if (v) { api.DeleteShader(v); }
    if (f) { api.DeleteShader(f); }
    if (program && !linked) { program = 0; }
    return program;
}

static void *openDisplay(void *handle) {
    if (!api.QueryDeviceString(handle, EGL_DRM_RENDER_NODE_FILE_EXT)) { return NULL; }
    EGLDisplay display = api.GetPlatformDisplay(EGL_PLATFORM_DEVICE_EXT, handle, NULL);
    EGLint major = 0, minor = 0;
    return display && api.Initialize(display, &major, &minor) ? display : NULL;
}

static void *openContext(void *display) {
    const EGLint attributes[] = {EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE};
    if (!api.BindAPI(EGL_OPENGL_ES_API)) { return NULL; }
    return api.CreateContext(display, NULL, NULL, attributes);
}

static const char *textureExtensions(int *limit) {
    const char *extensions = (const char *)api.GetString(GL_EXTENSIONS);
    api.GetIntegerv(GL_MAX_TEXTURE_SIZE, limit);
    return extensions;
}

static GLuint buildProgram(bool conversion) {
    GLuint program = linkProgram(conversion ? CONVERT : SAMPLE);
    if (program) {
        api.UseProgram(program);
        api.Uniform1i(api.GetUniformLocation(program, conversion ? "luma" : "image"), 0);
        if (conversion) { api.Uniform1i(api.GetUniformLocation(program, "chroma"), 1); }
    }
    return program;
}

/* Draws the images, bound to texture units 0 on, into an RGBA8 framebuffer
 * with the program in use, and reads it. The context is current. */
static bool draw(EGLImage *images, int count, uint32_t width, uint32_t height, unsigned char *rows) {
    static const GLfloat corners[] = {-1.0f, -1.0f, 1.0f, -1.0f, -1.0f, 1.0f, 1.0f, 1.0f};
    while (api.GetError() != GL_NO_ERROR) {}
    GLuint textures[3] = {0, 0, 0}, framebuffer = 0, target = 0;
    api.GenTextures(count + 1, textures);
    for (int i = 0; i < count; i++) {
        api.ActiveTexture(GL_TEXTURE0 + (GLenum)i);
        api.BindTexture(GL_TEXTURE_EXTERNAL_OES, textures[i]);
        api.TexParameteri(GL_TEXTURE_EXTERNAL_OES, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
        api.TexParameteri(GL_TEXTURE_EXTERNAL_OES, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
        api.TexParameteri(GL_TEXTURE_EXTERNAL_OES, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
        api.TexParameteri(GL_TEXTURE_EXTERNAL_OES, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
        api.ImageTargetTexture(GL_TEXTURE_EXTERNAL_OES, images[i]);
    }
    target = textures[count];
    api.ActiveTexture(GL_TEXTURE0 + (GLenum)count);
    api.BindTexture(GL_TEXTURE_2D, target);
    api.TexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, (GLsizei)width, (GLsizei)height, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
    api.GenFramebuffers(1, &framebuffer);
    api.BindFramebuffer(GL_FRAMEBUFFER, framebuffer);
    api.FramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, target, 0);
    bool ok = api.CheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE;
    if (ok) {
        api.Disable(GL_BLEND);
        api.Disable(GL_SCISSOR_TEST);
        api.Disable(GL_DITHER);
        api.BindBuffer(GL_ARRAY_BUFFER, 0);
        api.VertexAttribPointer(0, 2, GL_FLOAT, 0, 0, corners);
        api.EnableVertexAttribArray(0);
        api.Viewport(0, 0, (GLsizei)width, (GLsizei)height);
        api.DrawArrays(GL_TRIANGLE_STRIP, 0, 4);
        api.PixelStorei(GL_PACK_ALIGNMENT, 4);
        api.ReadPixels(0, 0, (GLsizei)width, (GLsizei)height, GL_RGBA, GL_UNSIGNED_BYTE, rows);
        ok = api.GetError() == GL_NO_ERROR;
    }
    api.BindFramebuffer(GL_FRAMEBUFFER, 0);
    api.DeleteFramebuffers(1, &framebuffer);
    api.DeleteTextures(count + 1, textures);
    api.ActiveTexture(GL_TEXTURE0);
    return ok;
}

static void useProgram(GLuint program, uint32_t width, uint32_t height, const FrameConversion *conversion) {
    api.UseProgram(program);
    if (conversion) {
        api.Uniform1f(api.GetUniformLocation(program, "scale"), conversion->scale);
        api.Uniform2f(api.GetUniformLocation(program, "size"), (GLfloat)width, (GLfloat)height);
        api.Uniform2f(api.GetUniformLocation(program, "offsets"), conversion->black, conversion->center);
        api.Uniform2f(api.GetUniformLocation(program, "ranges"), conversion->luma, conversion->chroma);
        api.Uniform2f(api.GetUniformLocation(program, "weights"), conversion->kr, conversion->kb);
    }
}

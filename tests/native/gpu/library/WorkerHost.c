/* Real offscreen CGL context. The worker makes the texture, the render
 * context attaches it to its own framebuffer, then requests a readback. */
#define GL_SILENCE_DEPRECATION
#include <stddef.h>
#include <OpenGL/OpenGL.h>
#include <OpenGL/gl3.h>

static CGLContextObj render;
static GLuint texture, framebuffer, pack;

int openWorkerHost(void) {
    CGLPixelFormatAttribute attrs[] = {
        kCGLPFAOpenGLProfile, (CGLPixelFormatAttribute)kCGLOGLPVersion_3_2_Core, 0
    };
    CGLPixelFormatObj format = NULL;
    GLint count = 0;
    if (CGLChoosePixelFormat(attrs, &format, &count) || !format) return 0;
    CGLError error = CGLCreateContext(format, NULL, &render);
    CGLReleasePixelFormat(format);
    return error == kCGLNoError && CGLSetCurrentContext(render) == kCGLNoError;
}

int uploadWorkerTexture(void) {
    if (!CGLGetCurrentContext() || CGLGetCurrentContext() == render) return 0;
    const unsigned char pixels[] = {1,2,3,4, 5,6,7,8, 9,10,11,12, 13,14,15,16};
    glGenTextures(1, &texture);
    glBindTexture(GL_TEXTURE_2D, texture);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, 2, 2, 0, GL_RGBA, GL_UNSIGNED_BYTE, pixels);
    return glGetError() == GL_NO_ERROR;
}

unsigned attachWorkerTexture(void) {
    if (CGLGetCurrentContext() != render || !glIsTexture(texture)) return 0;
    glGenFramebuffers(1, &framebuffer);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, framebuffer);
    glFramebufferTexture2D(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, texture, 0);
    if (glCheckFramebufferStatus(GL_READ_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) return 0;
    glReadBuffer(GL_NONE);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, 0);
    glGenBuffers(1, &pack);
    glBindBuffer(GL_PIXEL_PACK_BUFFER, pack);
    glPixelStorei(GL_PACK_SKIP_ROWS, 3);
    glPixelStorei(GL_PACK_ALIGNMENT, 8);
    return glGetError() == GL_NO_ERROR ? framebuffer : 0;
}

int workerStatePreserved(void) {
    GLint binding = -1, alignment = 0, rows = 0, bound = 0, selector = -1;
    glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &binding);
    glGetIntegerv(GL_PACK_ALIGNMENT, &alignment);
    glGetIntegerv(GL_PACK_SKIP_ROWS, &rows);
    glGetIntegerv(GL_PIXEL_PACK_BUFFER_BINDING, &bound);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, framebuffer);
    glGetIntegerv(GL_READ_BUFFER, &selector);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, 0);
    return CGLGetCurrentContext() == render && !binding && alignment == 8 && rows == 3 &&
           (unsigned)bound == pack && selector == GL_NONE && glGetError() == GL_NO_ERROR;
}

void closeWorkerHost(void) {
    glDeleteBuffers(1, &pack);
    glDeleteFramebuffers(1, &framebuffer);
    glDeleteTextures(1, &texture);
    CGLSetCurrentContext(NULL);
    CGLReleaseContext(render);
}

/* btrc-native-justification: abi — the owner of a shared GL context that Worker.SharedGL binds. */
/* The host keeps its desktop GL context. This owner holds a shared,
 * surfaceless sibling, an optional pixel pack buffer and one GL sync. */
#ifndef BTRC_GPU_SHARED_GL_H
#define BTRC_GPU_SHARED_GL_H

typedef struct BtrcSharedGL *BtrcSharedGLHandle;

BtrcSharedGLHandle btrcSharedGLCreate(int capacity);
void btrcSharedGLDestroy(BtrcSharedGLHandle owner);
int btrcSharedGLCurrent(BtrcSharedGLHandle owner);
int btrcSharedGLBind(BtrcSharedGLHandle owner);
int btrcSharedGLPublish(BtrcSharedGLHandle owner);
int btrcSharedGLPoll(BtrcSharedGLHandle owner);
int btrcSharedGLRead(BtrcSharedGLHandle owner, unsigned framebuffer, unsigned source, int width, int height);
int btrcSharedGLCopy(BtrcSharedGLHandle owner, unsigned char *bytes, int length);

#endif

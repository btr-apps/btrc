/* btrc-native-justification: abi — the C contract between the shared-frame view and the toolkit that owns the DMA-BUF surfaces. */
#ifndef BTRC_LINUX_SHARED_FRAME_H
#define BTRC_LINUX_SHARED_FRAME_H
#include "../Shim/ShimControls.h"

/* One shared frame view: its place in the window's scene, its endpoint, and
 * the frame it shows. A frame in system memory is sampled by the software
 * scene. Any other frame is handed to the compositor as it is, on a child
 * surface over the view's place, when the compositor imports its format. */
typedef struct BtrcLinuxFrameView BtrcLinuxFrameView;
/* Destroyed with btrcLinuxFrameDestroy by the view that made it, after its mirrors. */
typedef BtrcLinuxFrameView* BtrcLinuxFrameViewRef;
bool btrcLinuxSupportsSharedFrames(void);
BtrcLinuxFrameViewRef btrcLinuxFrameCreate(unsigned int id);
/* Creates a zero-copy mirror view tracking `source`'s live scanout frames. */
BtrcLinuxFrameViewRef btrcLinuxFrameCreateMirror(BtrcLinuxFrameViewRef source, unsigned int id);
void btrcLinuxFrameDestroy(BtrcLinuxFrameViewRef view);
/* What the scene places. The view keeps it. */
BtrcShimControlRef btrcLinuxFramePicture(BtrcLinuxFrameViewRef view);
/* The endpoint's address, or NULL. It replaces the view's earlier endpoint. */
const char* btrcLinuxFrameListen(BtrcLinuxFrameViewRef view, int producerPid);
void btrcLinuxFrameDisconnect(BtrcLinuxFrameViewRef view);
bool btrcLinuxFramePresent(BtrcLinuxFrameViewRef view);
/* As btrcShimFrameAnnounce and btrcShimFrameTakeAnnouncement. */
void btrcLinuxFrameAnnounce(BtrcLinuxFrameViewRef view, bool announcing, unsigned int window);
bool btrcLinuxFrameTakeAnnouncement(BtrcLinuxFrameViewRef view);
int btrcLinuxFrameWidth(BtrcLinuxFrameViewRef view);
int btrcLinuxFrameHeight(BtrcLinuxFrameViewRef view);
/* Stable 64-bit buffer identity for the currently shown DMA-BUF, or 0 before first frame. */
unsigned long long btrcLinuxFrameBufferId(BtrcLinuxFrameViewRef view);
/* True while the compositor reads the frame directly. */
bool btrcLinuxFrameDirect(BtrcLinuxFrameViewRef view);
/* Lets a capture of the window read a direct frame through a Vulkan device
 * (Linux/Wayland/SharedFrameCapture.c) instead of leaving it out. */
void btrcLinuxFrameCaptureWithGpu(BtrcLinuxFrameViewRef view);
/* The process's shared-frame telemetry as one JSON object: how acquire
 * points were waited for, release points signaled, whether the syncobj
 * render node is open, and the route each captured format and modifier was
 * read by. Valid until the next call; application thread. */
const char* btrcLinuxFrameTelemetry(void);
#endif

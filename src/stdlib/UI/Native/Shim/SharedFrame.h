/* btrc-native-justification: abi — the shim's C contract, which every platform toolkit implements and the BTRC providers bind. */
#ifndef BTRC_SHIM_SHARED_FRAME_H
#define BTRC_SHIM_SHARED_FRAME_H
#include "ShimControls.h"

const char* btrcShimFrameTransport(void);
BtrcShimControlRef btrcShimFrameCreate(unsigned int id);
const char* btrcShimFrameListen(BtrcShimControlRef control, int producerPid);
void btrcShimFrameDisconnect(BtrcShimControlRef control);
bool btrcShimFramePresent(BtrcShimControlRef control);
/* While announcing, the view counts each frame the producer publishes to the
 * current endpoint and holds it for btrcShimFramePresent. With a window (its
 * btrcShimWindowId, zero for none) each count also queues one
 * BTRC_SHIM_EVENT_CONTROL_ACTIVATED for the control in that window. The count
 * outlives a change of window. Turning announcing off returns the view to
 * being asked: nothing watches the transport between calls. */
void btrcShimFrameAnnounce(BtrcShimControlRef control, bool announcing, unsigned int window);
/* True once for each frame counted since the last call that returned false. */
bool btrcShimFrameTakeAnnouncement(BtrcShimControlRef control);
int btrcShimFrameWidth(BtrcShimControlRef control);
int btrcShimFrameHeight(BtrcShimControlRef control);
#endif

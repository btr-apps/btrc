/* btrc-native-justification: abi — the GTK toolkit module fills the shim's C function table and connects GObject signals through type-erased GCallback, and [[native.toolkits]] builds only native sources, so it stays a dlopen'd C library that hosts without GTK can skip. */
/* Shared frame views of the GTK toolkit (SharedFrame.h): frames another
 * process renders, received as dma-bufs over the BTF1 datagram socket
 * (Linux/DmaBufReceiver.h) and shown as GDK dma-buf textures in a picture
 * inside a GtkGraphicsOffload, which hands them to the compositor on a
 * subsurface of their own when it can and composes them with GTK's
 * renderer when it cannot. */
#include "Gtk.h"
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wpedantic"
#include <glib-unix.h>
#pragma GCC diagnostic pop
/* Hide the receiver declarations only. Its implementation also includes
 * system declarations, which must retain their normal visibility. */
#pragma GCC visibility push(hidden)
#include "../../Linux/DmaBufReceiver.h"
#pragma GCC visibility pop
#include "../../Linux/DmaBufReceiver.c"

static void feedWatch(void* owner, int descriptor, bool active);
static void feedNotify(void* owner, unsigned int window);
static bool feedShow(void* owner, BtrcDmaBufFrame* packet);
#include "../ToolkitFeed.generated.h"

typedef struct Frame {
	unsigned int id;
	BtrcShimControl* control;
	GtkWidget* picture;
	FrameFeed frames;
	guint watch;
	int width;
	int height;
} Frame;

static void feedNotify(void* owner, unsigned int window) {
	Frame* frame = owner;
	BtrcShimEvent event = {0};
	event.type = BTRC_SHIM_EVENT_CONTROL_ACTIVATED;
	event.window = window;
	event.control = frame->id;
	btrcGtkPush(&event, NULL);
}

static gboolean onReadable(gint descriptor, GIOCondition condition, gpointer data) {
	Frame* frame = data;
	(void)descriptor;
	(void)condition;
	frame->watch = 0;
	feedReadable(&frame->frames);
	return G_SOURCE_REMOVE;
}

static void feedWatch(void* owner, int descriptor, bool active) {
	Frame* frame = owner;
	if (active && frame->watch == 0) { frame->watch = g_unix_fd_add(descriptor, G_IO_IN, onReadable, frame); }
	else if (!active && frame->watch != 0) {
		g_source_remove(frame->watch);
		frame->watch = 0;
	}
}

static void releaseFrame(gpointer data) {
	BtrcDmaBufFrame* packet = data;
	btrcDmaBufRelease(packet);
	g_free(packet);
}

/* GDK borrows the descriptors until the last reference to the texture goes. */
static bool feedShow(void* data, BtrcDmaBufFrame* packet) {
	Frame* frame = data;
	const BtrcDmaBufHeader* header = &packet->header;
	GdkDisplay* display = gtk_widget_get_display(frame->picture);
	GdkDmabufTextureBuilder* builder = gdk_dmabuf_texture_builder_new();
	gdk_dmabuf_texture_builder_set_display(builder, display);
	gdk_dmabuf_texture_builder_set_width(builder, header->width);
	gdk_dmabuf_texture_builder_set_height(builder, header->height);
	gdk_dmabuf_texture_builder_set_fourcc(builder, header->fourcc);
	gdk_dmabuf_texture_builder_set_modifier(builder, header->modifier);
	gdk_dmabuf_texture_builder_set_n_planes(builder, header->planes);
	for (uint32_t plane = 0; plane < header->planes && plane < 4; plane++) {
		gdk_dmabuf_texture_builder_set_fd(builder, plane, packet->fd[plane]);
		gdk_dmabuf_texture_builder_set_stride(builder, plane, header->plane[plane].stride);
		gdk_dmabuf_texture_builder_set_offset(builder, plane, header->plane[plane].offset);
	}
	BtrcDmaBufFrame* owner = g_memdup2(packet, sizeof *packet);
	/* Transfer the release point with the descriptors to the texture. */
	packet->lease = NULL;
	for (int plane = 0; plane < 4; plane++) { packet->fd[plane] = -1; }
	GError* error = NULL;
	GdkTexture* texture = gdk_dmabuf_texture_builder_build(builder, releaseFrame, owner, &error);
	g_object_unref(builder);
	if (texture == NULL) {
		btrcGtkFail(error != NULL ? error->message : "GDK cannot import the frame");
		g_clear_error(&error);
		releaseFrame(owner);
		return false;
	}
	gtk_picture_set_paintable(GTK_PICTURE(frame->picture), GDK_PAINTABLE(texture));
	g_object_unref(texture);
	frame->width = (int)header->width;
	frame->height = (int)header->height;
	return true;
}

static void disconnect(Frame* frame) {
	disconnectFeed(&frame->frames);
	gtk_picture_set_paintable(GTK_PICTURE(frame->picture), NULL);
	frame->width = 0;
	frame->height = 0;
}

static void release(void* state) {
	Frame* frame = state;
	disconnect(frame);
	free(frame);
}

static const char* transport(void) { return "dmabuf"; }

static BtrcShimControl* create(unsigned int id) {
	Frame* frame = calloc(1, sizeof *frame);
	if (frame == NULL) { return NULL; }
	frame->id = id;
	frame->picture = gtk_picture_new();
	gtk_picture_set_content_fit(GTK_PICTURE(frame->picture), GTK_CONTENT_FIT_CONTAIN);
	gtk_picture_set_can_shrink(GTK_PICTURE(frame->picture), TRUE);
	gtk_widget_set_can_target(frame->picture, FALSE);
	GtkWidget* offload = gtk_graphics_offload_new(frame->picture);
	gtk_widget_set_can_target(offload, FALSE);
	frame->control = btrcGtkControlNew(id, offload);
	if (frame->control == NULL) {
		free(frame);
		return NULL;
	}
	btrcGtkControlOnDestroy(frame->control, release, frame);
	return frame->control;
}

static const char* listenFor(BtrcShimControl* control, int producerPid) {
	Frame* frame = btrcGtkControlState(control);
	if (frame == NULL) { return NULL; }
	disconnect(frame);
	return listenFeed(&frame->frames, frame, producerPid);
}

static void frameDisconnect(BtrcShimControl* control) {
	Frame* frame = btrcGtkControlState(control);
	if (frame != NULL) { disconnect(frame); }
}

static bool present(BtrcShimControl* control) {
	Frame* frame = btrcGtkControlState(control);
	return frame != NULL && presentFeed(&frame->frames);
}

static void announce(BtrcShimControl* control, bool announcing, unsigned int window) {
	Frame* frame = btrcGtkControlState(control);
	if (frame != NULL) { announceFeed(&frame->frames, announcing, window); }
}

static bool takeAnnouncement(BtrcShimControl* control) {
	Frame* frame = btrcGtkControlState(control);
	return frame != NULL && takeFeedAnnouncement(&frame->frames);
}

static int width(BtrcShimControl* control) {
	Frame* frame = btrcGtkControlState(control);
	return frame == NULL ? 0 : frame->width;
}

static int height(BtrcShimControl* control) {
	Frame* frame = btrcGtkControlState(control);
	return frame == NULL ? 0 : frame->height;
}

const BtrcShimSharedFrameFamily btrcGtkSharedFrameFamily = {
	.size = sizeof(BtrcShimSharedFrameFamily),
	.frameTransport = transport,
	.frameCreate = create,
	.frameListen = listenFor,
	.frameDisconnect = frameDisconnect,
	.framePresent = present,
	.frameAnnounce = announce,
	.frameTakeAnnouncement = takeAnnouncement,
	.frameWidth = width,
	.frameHeight = height,
};

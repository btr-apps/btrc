/* Shared frame views of the Qt toolkit (SharedFrame.h): frames another
 * process renders, received as dma-bufs over the BTF1 datagram socket
 * (Linux/DmaBufReceiver.h).
 *
 * On Wayland, where the compositor takes dma-bufs, each frame's buffer goes
 * to a subsurface of the view's own (Wayland.cpp): the compositor shows it
 * as it is, and Qt repaints nothing for it. Where a widget in front covers
 * the view, or the compositor declines a layout, that frame is copied and
 * painted instead.
 *
 * Elsewhere, where Qt draws with OpenGL on EGL and EGL imports dma-bufs, the view is a
 * QOpenGLWidget: each frame's planes become an EGLImage bound to a texture
 * that the GPU samples, and no pixel is read or copied here. A frame is
 * immutable once sent, so the image is kept until the next one replaces
 * it. Elsewhere, and for a frame EGL declines, a frame in a linear 32-bit
 * layout is mapped and copied into an image the widget paints, between the
 * kernel's read fences. A frame that neither path takes is refused.
 *
 * BTRC_QT_SHARED_FRAME=copy keeps every view on the copying path, and
 * =texture keeps views off layers. */
#include "Qt.h"
#include <QtCore/QSocketNotifier>
#include <QtGui/QOffscreenSurface>
#include <QtGui/QOpenGLContext>
#include <QtGui/QOpenGLFunctions>
#include <QtGui/QPainter>
#include <QtOpenGL/QOpenGLShaderProgram>
#include <QtOpenGLWidgets/QOpenGLWidget>
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <linux/dma-buf.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <endian.h>
#include <poll.h>
#include <stdio.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
/* The receiver's own code, compiled here so that it stays inside the module;
 * the system's headers come first, so their functions keep their visibility. */
#pragma GCC visibility push(hidden)
#include "../../Linux/DmaBufReceiver.c"
#pragma GCC visibility pop

namespace {

constexpr int heldLimit = 2;

/* DRM's four-character codes for the 32-bit layouts Qt has images for. */
constexpr uint32_t fourcc(char a, char b, char c, char d) { return (uint32_t)a | (uint32_t)b << 8 | (uint32_t)c << 16 | (uint32_t)d << 24; }

/* DRM_FORMAT_MOD_LINEAR and DRM_FORMAT_MOD_INVALID. */
constexpr uint64_t linearLayout = 0;
constexpr uint64_t unknownLayout = 0x00ffffffffffffffULL;

QImage::Format formatOf(uint32_t code) {
	if (code == fourcc('A', 'R', '2', '4')) { return QImage::Format_ARGB32_Premultiplied; }
	if (code == fourcc('X', 'R', '2', '4')) { return QImage::Format_RGB32; }
	if (code == fourcc('A', 'B', '2', '4')) { return QImage::Format_RGBA8888_Premultiplied; }
	if (code == fourcc('X', 'B', '2', '4')) { return QImage::Format_RGBX8888; }
	return QImage::Format_Invalid;
}

/* A copy of a linear 32-bit frame, read between the kernel's fences. */
bool copyFrame(const BtrcDmaBufFrame& packet, QImage& copy) {
	const BtrcDmaBufHeader& header = packet.header;
	QImage::Format format = formatOf(header.fourcc);
	if (format == QImage::Format_Invalid || header.modifier != linearLayout || header.planes != 1) {
		btrcQtFail("the Qt toolkit shows this shared frame's layout only where EGL imports it");
		return false;
	}
	size_t length = (size_t)header.plane[0].offset + (size_t)header.plane[0].stride * header.height;
	void* mapped = mmap(nullptr, length, PROT_READ, MAP_SHARED, packet.fd[0], 0);
	if (mapped == MAP_FAILED) {
		btrcQtFail("the shared frame cannot be mapped");
		return false;
	}
	struct dma_buf_sync sync = {DMA_BUF_SYNC_START | DMA_BUF_SYNC_READ};
	(void)ioctl(packet.fd[0], DMA_BUF_IOCTL_SYNC, &sync);
	const uchar* rows = static_cast<const uchar*>(mapped) + header.plane[0].offset;
	copy = QImage(rows, (int)header.width, (int)header.height, (qsizetype)header.plane[0].stride, format).copy();
	sync.flags = DMA_BUF_SYNC_END | DMA_BUF_SYNC_READ;
	(void)ioctl(packet.fd[0], DMA_BUF_IOCTL_SYNC, &sync);
	munmap(mapped, length);
	return true;
}

/* The place a frame of this size takes in the view, kept whole and centred. */
QRectF fitted(QSize frame, QSize view) {
	QSizeF size = QSizeF(frame).scaled(QSizeF(view), Qt::KeepAspectRatio);
	return QRectF(QPointF((view.width() - size.width()) / 2.0, (view.height() - size.height()) / 2.0), size);
}

/* What a view does with the socket: count each frame for the handler and
 * hold it until it is presented. Each kind of view shows a frame its way. */
class Feed {
public:
	virtual ~Feed() = default;

	unsigned int id = 0;
	BtrcDmaBufReceiver* receiver = nullptr;
	QSocketNotifier* notifier = nullptr;
	bool announcing = false;
	unsigned int window = 0;
	unsigned int announcements = 0;
	BtrcDmaBufFrame held[heldLimit] = {};
	int heldCount = 0;

	virtual QWidget* widget() = 0;
	/* Show the frame; false when it cannot be shown. */
	virtual bool show(const BtrcDmaBufFrame& packet) = 0;
	virtual void clear() = 0;
	virtual QSize shownSize() const = 0;

	void queueWake() {
		if (window == 0 || announcements == 0) { return; }
		BtrcShimEvent event = {};
		event.type = BTRC_SHIM_EVENT_CONTROL_ACTIVATED;
		event.window = window;
		event.control = id;
		btrcQtPush(event);
	}

	/* Read ahead for the handler: count each valid datagram once and hold
	 * its frame. With the hold full the socket is left alone, so the
	 * kernel's queue fills and the producer's send fails until a frame is
	 * presented. */
	void collect() {
		if (!announcing || receiver == nullptr) { return; }
		for (int refused = 0; heldCount < heldLimit && refused < 64;) {
			int taken = btrcDmaBufTake(receiver, &held[heldCount]);
			if (taken == 0) { break; }
			if (taken < 0) {
				refused++;
				continue;
			}
			heldCount++;
			announcements++;
		}
		if (notifier != nullptr) { notifier->setEnabled(heldCount < heldLimit); }
	}

	/* Each kind of view calls this from its own destructor, while it can
	 * still clear what it shows. */
	void disconnectFrames() {
		delete notifier;
		notifier = nullptr;
		if (receiver != nullptr) {
			btrcDmaBufDisconnect(receiver);
			receiver = nullptr;
		}
		while (heldCount > 0) { btrcDmaBufRelease(&held[--heldCount]); }
		announcements = 0;
		clear();
	}
};

/* The copying view: a widget that paints the last frame's copy. */
class CopyView : public QWidget, public Feed {
public:
	CopyView() {
		setAttribute(Qt::WA_TransparentForMouseEvents);
		setAttribute(Qt::WA_NoSystemBackground);
	}
	~CopyView() override { disconnectFrames(); }

	QImage shown;

	QWidget* widget() override { return this; }

	bool show(const BtrcDmaBufFrame& packet) override {
		if (!copyFrame(packet, shown)) { return false; }
		update();
		return true;
	}

	void clear() override {
		shown = QImage();
		update();
	}

	QSize shownSize() const override { return shown.size(); }

protected:
	void paintEvent(QPaintEvent* event) override {
		(void)event;
		if (shown.isNull() || width() <= 0 || height() <= 0) { return; }
		QPainter painter(this);
		painter.setRenderHint(QPainter::SmoothPixmapTransform);
		painter.drawImage(fitted(shown.size(), size()), shown);
	}
};

/* The layered view: the frames on a subsurface over the view. The widget
 * itself paints only a copied frame, when the layer cannot show one. */
class LayerView : public QWidget, public Feed {
public:
	explicit LayerView(BtrcQtFrameLayer* made) : layer(made) {
		setAttribute(Qt::WA_TransparentForMouseEvents);
		setAttribute(Qt::WA_NoSystemBackground);
	}
	~LayerView() override {
		disconnectFrames();
		btrcQtFrameLayerFree(layer);
	}

	BtrcQtFrameLayer* layer;
	/* The last frame's layout, its descriptors gone, for following moves. */
	BtrcQtDmaBuf frame = {};
	QSize frameSize = QSize(0, 0);
	QImage copy;

	QWidget* widget() override { return this; }

	bool show(const BtrcDmaBufFrame& packet) override {
		const BtrcDmaBufHeader& header = packet.header;
		BtrcQtDmaBuf buffer = {header.width, header.height, header.fourcc, header.modifier, (int)header.planes, {-1, -1, -1, -1}, {}, {}};
		for (uint32_t plane = 0; plane < header.planes && plane < 4; plane++) {
			buffer.fd[plane] = packet.fd[plane];
			buffer.offset[plane] = header.plane[plane].offset;
			buffer.stride[plane] = header.plane[plane].stride;
		}
		frameSize = QSize((int)header.width, (int)header.height);
		frame = buffer;
		if (isVisible() && btrcQtFrameLayerShow(layer, this, buffer, fitted(frameSize, size()))) {
			if (!copy.isNull()) {
				copy = QImage();
				update();
			}
			return true;
		}
		btrcQtFrameLayerHide(layer);
		QImage taken;
		if (!copyFrame(packet, taken)) { return false; }
		copy = taken;
		update();
		return true;
	}

	void clear() override {
		copy = QImage();
		frameSize = QSize(0, 0);
		btrcQtFrameLayerHide(layer);
		update();
	}

	QSize shownSize() const override { return frameSize; }

protected:
	/* Qt paints the view where it moved or what was over it changed: the layer follows. */
	void paintEvent(QPaintEvent* event) override {
		(void)event;
		if (copy.isNull()) {
			if (!frameSize.isEmpty()) { btrcQtFrameLayerPlace(layer, this, fitted(frameSize, size()), frame); }
			return;
		}
		QPainter painter(this);
		painter.setRenderHint(QPainter::SmoothPixmapTransform);
		painter.drawImage(fitted(copy.size(), size()), copy);
	}

	void hideEvent(QHideEvent* event) override {
		btrcQtFrameLayerHide(layer);
		QWidget::hideEvent(event);
	}
};

/* EGL's entry points for importing dma-bufs, found once. */
struct Importer {
	PFNEGLCREATEIMAGEKHRPROC createImage = nullptr;
	PFNEGLDESTROYIMAGEKHRPROC destroyImage = nullptr;
	/* glEGLImageTargetTexture2DOES(target, image). */
	void (*bindImage)(GLenum target, void* image) = nullptr;
	bool modifiers = false;
	bool available = false;
};

bool mentions(const char* list, const char* name) {
	if (list == nullptr) { return false; }
	size_t length = strlen(name);
	for (const char* at = strstr(list, name); at != nullptr; at = strstr(at + 1, name)) {
		if ((at == list || at[-1] == ' ') && (at[length] == ' ' || at[length] == '\0')) { return true; }
	}
	return false;
}

/* Whether Qt draws with OpenGL on EGL here, and EGL and the context take
 * dma-bufs: asked of a context made like the ones Qt's widgets get. */
const Importer& importer() {
	static Importer found;
	static bool asked = false;
	if (asked) { return found; }
	asked = true;
	const char* choice = getenv("BTRC_QT_SHARED_FRAME");
	if (choice != nullptr && strcmp(choice, "copy") == 0) { return found; }
	QOpenGLContext context;
	QOffscreenSurface surface;
	surface.setFormat(context.format());
	surface.create();
	if (!context.create() || !surface.isValid() || context.nativeInterface<QNativeInterface::QEGLContext>() == nullptr ||
		!context.makeCurrent(&surface)) {
		return found;
	}
	EGLDisplay display = context.nativeInterface<QNativeInterface::QEGLContext>()->display();
	const char* extensions = eglQueryString(display, EGL_EXTENSIONS);
	bool imports = mentions(extensions, "EGL_EXT_image_dma_buf_import") && mentions(extensions, "EGL_KHR_image_base") &&
		context.hasExtension("GL_OES_EGL_image");
	if (imports) {
		found.createImage = reinterpret_cast<PFNEGLCREATEIMAGEKHRPROC>(eglGetProcAddress("eglCreateImageKHR"));
		found.destroyImage = reinterpret_cast<PFNEGLDESTROYIMAGEKHRPROC>(eglGetProcAddress("eglDestroyImageKHR"));
		found.bindImage = reinterpret_cast<void (*)(GLenum, void*)>(context.getProcAddress("glEGLImageTargetTexture2DOES"));
		found.modifiers = mentions(extensions, "EGL_EXT_image_dma_buf_import_modifiers");
		found.available = found.createImage != nullptr && found.destroyImage != nullptr && found.bindImage != nullptr;
	}
	context.doneCurrent();
	return found;
}

const char* const vertexShader =
	"attribute vec2 position;\n"
	"attribute vec2 coordinate;\n"
	"varying vec2 texel;\n"
	"void main() { texel = coordinate; gl_Position = vec4(position, 0.0, 1.0); }\n";

const char* const fragmentShader =
	"varying highp vec2 texel;\n"
	"uniform sampler2D frame;\n"
	"uniform bool opaque;\n"
	"void main() {\n"
	"  lowp vec4 colour = texture2D(frame, texel);\n"
	"  gl_FragColor = opaque ? vec4(colour.rgb, 1.0) : colour;\n"
	"}\n";

/* The zero-copy view: the frame's planes are a texture the widget draws. */
class TextureView : public QOpenGLWidget, public Feed, protected QOpenGLFunctions {
public:
	/* Qt composes the texture in its place among the window's widgets, so
	 * controls placed over the view stay over it; the space beside a frame
	 * is black. */
	TextureView() { setAttribute(Qt::WA_TransparentForMouseEvents); }

	~TextureView() override {
		disconnectFrames();
		if (context() != nullptr) {
			makeCurrent();
			release();
			delete program;
			if (texture != 0) { glDeleteTextures(1, &texture); }
			doneCurrent();
		}
	}

	EGLImageKHR image = EGL_NO_IMAGE_KHR;
	GLuint texture = 0;
	QOpenGLShaderProgram* program = nullptr;
	bool opaque = false;
	QSize frameSize = QSize(0, 0);
	/* A frame EGL declined, copied. */
	QImage copy;

	QWidget* widget() override { return this; }

	bool show(const BtrcDmaBufFrame& packet) override {
		if (context() != nullptr) {
			makeCurrent();
			bool imported = import(packet);
			doneCurrent();
			if (imported) {
				copy = QImage();
				frameSize = QSize((int)packet.header.width, (int)packet.header.height);
				update();
				return true;
			}
		}
		QImage taken;
		if (!copyFrame(packet, taken)) { return false; }
		copy = taken;
		frameSize = copy.size();
		update();
		return true;
	}

	void clear() override {
		copy = QImage();
		frameSize = QSize(0, 0);
		if (context() != nullptr) {
			makeCurrent();
			release();
			doneCurrent();
		}
		update();
	}

	QSize shownSize() const override { return frameSize; }

protected:
	void initializeGL() override {
		initializeOpenGLFunctions();
		glGenTextures(1, &texture);
		glBindTexture(GL_TEXTURE_2D, texture);
		glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
		glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
		glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
		glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
		program = new QOpenGLShaderProgram;
		bool built = program->addShaderFromSourceCode(QOpenGLShader::Vertex, vertexShader) &&
			program->addShaderFromSourceCode(QOpenGLShader::Fragment, fragmentShader);
		program->bindAttributeLocation("position", 0);
		program->bindAttributeLocation("coordinate", 1);
		if (!built || !program->link()) {
			delete program;
			program = nullptr;
		}
	}

	void paintGL() override {
		glClearColor(0.0f, 0.0f, 0.0f, 0.0f);
		glClear(GL_COLOR_BUFFER_BIT);
		if (frameSize.isEmpty() || width() <= 0 || height() <= 0) { return; }
		QRectF place = fitted(frameSize, size());
		if (!copy.isNull()) {
			QPainter painter(this);
			painter.setRenderHint(QPainter::SmoothPixmapTransform);
			painter.drawImage(place, copy);
			return;
		}
		if (image == EGL_NO_IMAGE_KHR || program == nullptr) { return; }
		/* The place in clip space; row zero of the frame is its top. */
		float left = (float)(place.left() / width() * 2.0 - 1.0);
		float right = (float)(place.right() / width() * 2.0 - 1.0);
		float top = (float)(1.0 - place.top() / height() * 2.0);
		float bottom = (float)(1.0 - place.bottom() / height() * 2.0);
		const GLfloat positions[] = {left, top, right, top, left, bottom, right, bottom};
		const GLfloat coordinates[] = {0.0f, 0.0f, 1.0f, 0.0f, 0.0f, 1.0f, 1.0f, 1.0f};
		program->bind();
		program->setUniformValue("frame", 0);
		program->setUniformValue("opaque", (GLint)(opaque ? 1 : 0));
		glActiveTexture(GL_TEXTURE0);
		glBindTexture(GL_TEXTURE_2D, texture);
		glEnableVertexAttribArray(0);
		glEnableVertexAttribArray(1);
		glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, positions);
		glVertexAttribPointer(1, 2, GL_FLOAT, GL_FALSE, 0, coordinates);
		glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
		glDisableVertexAttribArray(0);
		glDisableVertexAttribArray(1);
		program->release();
	}

private:
	void release() {
		if (image != EGL_NO_IMAGE_KHR) { importer().destroyImage(eglGetCurrentDisplay(), image); }
		image = EGL_NO_IMAGE_KHR;
	}

	/* The frame's planes as an EGLImage bound to the texture. EGL keeps its
	 * own references, so the descriptors close once this returns. */
	bool import(const BtrcDmaBufFrame& packet) {
		const BtrcDmaBufHeader& header = packet.header;
		const Importer& egl = importer();
		bool described = header.modifier == linearLayout || header.modifier == unknownLayout || egl.modifiers;
		if (texture == 0 || header.planes < 1 || header.planes > 4 || !described) { return false; }
		static const EGLint planeKeys[4][5] = {
			{EGL_DMA_BUF_PLANE0_FD_EXT, EGL_DMA_BUF_PLANE0_OFFSET_EXT, EGL_DMA_BUF_PLANE0_PITCH_EXT, EGL_DMA_BUF_PLANE0_MODIFIER_LO_EXT, EGL_DMA_BUF_PLANE0_MODIFIER_HI_EXT},
			{EGL_DMA_BUF_PLANE1_FD_EXT, EGL_DMA_BUF_PLANE1_OFFSET_EXT, EGL_DMA_BUF_PLANE1_PITCH_EXT, EGL_DMA_BUF_PLANE1_MODIFIER_LO_EXT, EGL_DMA_BUF_PLANE1_MODIFIER_HI_EXT},
			{EGL_DMA_BUF_PLANE2_FD_EXT, EGL_DMA_BUF_PLANE2_OFFSET_EXT, EGL_DMA_BUF_PLANE2_PITCH_EXT, EGL_DMA_BUF_PLANE2_MODIFIER_LO_EXT, EGL_DMA_BUF_PLANE2_MODIFIER_HI_EXT},
			{EGL_DMA_BUF_PLANE3_FD_EXT, EGL_DMA_BUF_PLANE3_OFFSET_EXT, EGL_DMA_BUF_PLANE3_PITCH_EXT, EGL_DMA_BUF_PLANE3_MODIFIER_LO_EXT, EGL_DMA_BUF_PLANE3_MODIFIER_HI_EXT},
		};
		EGLint attributes[7 + 4 * 10] = {EGL_WIDTH, (EGLint)header.width, EGL_HEIGHT, (EGLint)header.height, EGL_LINUX_DRM_FOURCC_EXT, (EGLint)header.fourcc};
		int count = 6;
		for (uint32_t plane = 0; plane < header.planes; plane++) {
			if (packet.fd[plane] < 0) { return false; }
			attributes[count++] = planeKeys[plane][0];
			attributes[count++] = packet.fd[plane];
			attributes[count++] = planeKeys[plane][1];
			attributes[count++] = (EGLint)header.plane[plane].offset;
			attributes[count++] = planeKeys[plane][2];
			attributes[count++] = (EGLint)header.plane[plane].stride;
			if (egl.modifiers && header.modifier != unknownLayout) {
				attributes[count++] = planeKeys[plane][3];
				attributes[count++] = (EGLint)(header.modifier & 0xffffffffu);
				attributes[count++] = planeKeys[plane][4];
				attributes[count++] = (EGLint)(header.modifier >> 32);
			}
		}
		attributes[count] = EGL_NONE;
		EGLDisplay display = eglGetCurrentDisplay();
		EGLImageKHR imported = egl.createImage(display, EGL_NO_CONTEXT, EGL_LINUX_DMA_BUF_EXT, nullptr, attributes);
		if (imported == EGL_NO_IMAGE_KHR) { return false; }
		while (glGetError() != GL_NO_ERROR) {}
		glBindTexture(GL_TEXTURE_2D, texture);
		egl.bindImage(GL_TEXTURE_2D, imported);
		if (glGetError() != GL_NO_ERROR) {
			egl.destroyImage(display, imported);
			return false;
		}
		release();
		image = imported;
		/* An X layout's fourth byte is padding, not coverage. */
		opaque = header.fourcc == fourcc('X', 'R', '2', '4') || header.fourcc == fourcc('X', 'B', '2', '4');
		return true;
	}
};

Feed* feedOf(BtrcShimControl* control) { return static_cast<Feed*>(btrcQtControlState(control)); }

const char* transport() { return "dmabuf"; }

BtrcShimControl* create(unsigned int id) {
	const char* choice = getenv("BTRC_QT_SHARED_FRAME");
	bool layered = choice == nullptr || (strcmp(choice, "copy") != 0 && strcmp(choice, "texture") != 0);
	BtrcQtFrameLayer* layer = layered ? btrcQtFrameLayerNew() : nullptr;
	Feed* feed = nullptr;
	if (layer != nullptr) { feed = new LayerView(layer); }
	else if (importer().available) { feed = new TextureView; }
	else { feed = new CopyView; }
	feed->id = id;
	BtrcShimControl* control = btrcQtControlNew(id, feed->widget());
	btrcQtControlOnDestroy(control, nullptr, feed);
	return control;
}

const char* listenFor(BtrcShimControl* control, int producerPid) {
	Feed* feed = feedOf(control);
	feed->disconnectFrames();
	feed->receiver = btrcDmaBufListen(producerPid);
	if (feed->receiver == nullptr) { return nullptr; }
	QWidget* widget = feed->widget();
	feed->notifier = new QSocketNotifier((qintptr)btrcDmaBufDescriptor(feed->receiver), QSocketNotifier::Read, widget);
	QObject::connect(feed->notifier, &QSocketNotifier::activated, widget, [feed] {
		feed->collect();
		feed->queueWake();
	});
	feed->collect();
	return btrcDmaBufAddress(feed->receiver);
}

void frameDisconnect(BtrcShimControl* control) { feedOf(control)->disconnectFrames(); }

/* A frame the handler was told about is shown before a newer one. While
 * announcing, every frame passes through the hold so each is counted. */
bool present(BtrcShimControl* control) {
	Feed* feed = feedOf(control);
	if (feed->receiver == nullptr) { return false; }
	BtrcDmaBufFrame packet;
	feed->collect();
	if (feed->heldCount > 0) {
		packet = feed->held[0];
		feed->heldCount--;
		for (int index = 0; index < feed->heldCount; index++) { feed->held[index] = feed->held[index + 1]; }
		feed->collect();
	} else if (feed->announcing || btrcDmaBufTake(feed->receiver, &packet) != 1) {
		return false;
	}
	bool shown = feed->show(packet);
	btrcDmaBufRelease(&packet);
	feed->queueWake();
	return shown;
}

void announce(BtrcShimControl* control, bool announcing, unsigned int window) {
	Feed* feed = feedOf(control);
	feed->window = announcing ? window : 0;
	if (announcing != feed->announcing) {
		feed->announcing = announcing;
		if (!announcing) {
			feed->announcements = 0;
			return;
		}
	}
	feed->collect();
	feed->queueWake();
}

bool takeAnnouncement(BtrcShimControl* control) {
	Feed* feed = feedOf(control);
	feed->collect();
	if (feed->announcements == 0) { return false; }
	feed->announcements--;
	return true;
}

int width(BtrcShimControl* control) { return feedOf(control)->shownSize().width(); }

int height(BtrcShimControl* control) { return feedOf(control)->shownSize().height(); }

} // namespace

const BtrcShimSharedFrameFamily btrcQtSharedFrameFamily = {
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

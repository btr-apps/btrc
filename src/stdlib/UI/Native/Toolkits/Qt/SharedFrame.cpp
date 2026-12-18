/* btrc-native-justification: abi — Qt is C++: its classes, slots and signal connections cannot cross the opaque C++ owner projection, which has no callbacks, and [[native.toolkits]] builds only native sources. */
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
#include <math.h>
#include <linux/dma-buf.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
/* Hide the receiver declarations only. Its implementation also includes
 * system declarations, which must retain their normal visibility. */
#pragma GCC visibility push(hidden)
#include "../../Linux/DmaBufReceiver.h"
#pragma GCC visibility pop
#include "../../Linux/DmaBufReceiver.c"

#include "../ToolkitPicture.generated.h"

namespace {

void feedWatch(void* owner, int descriptor, bool active);
void feedNotify(void* owner, unsigned int window);
bool feedShow(void* owner, BtrcDmaBufFrame* packet);
#include "../ToolkitFeed.generated.h"
#include "QtSharedFramePolicy.generated.h"

QImage::Format formatOf(uint32_t code) {
	if (code == FRAME_ARGB) { return QImage::Format_ARGB32_Premultiplied; }
	if (code == FRAME_XRGB) { return QImage::Format_RGB32; }
	if (code == FRAME_ABGR) { return QImage::Format_RGBA8888_Premultiplied; }
	if (code == FRAME_XBGR) { return QImage::Format_RGBX8888; }
	return QImage::Format_Invalid;
}

/* A copy of a linear 32-bit frame, read between the kernel's fences. */
bool copyFrame(const BtrcDmaBufFrame& packet, QImage& copy) {
	const BtrcDmaBufHeader& header = packet.header;
	QImage::Format format = formatOf(header.fourcc);
	size_t length = copyLength(&header);
	if (format == QImage::Format_Invalid || length == 0) {
		btrcQtFail("the Qt toolkit shows this shared frame's layout only where EGL imports it");
		return false;
	}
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
	return !copy.isNull();
}

/* The place a frame of this size takes in the view, kept whole and centred. */
QRectF fitted(QSize frame, QSize view) {
	PictureCrop crop = {};
	PictureFit fit;
	if (!fitPicture(&fit, &crop, frame.width(), frame.height(), view.width(), view.height())) { return {}; }
	return QRectF(fit.x, fit.y, fit.width, fit.height);
}

/* What a view does with the socket: count each frame for the handler and
 * hold it until it is presented. Each kind of view shows a frame its way. */
class Feed {
public:
	virtual ~Feed() = default;

	unsigned int id = 0;
	FrameFeed frames = {};
	QSocketNotifier* notifier = nullptr;

	virtual QWidget* widget() = 0;
	/* Show the frame; false when it cannot be shown. */
	virtual bool show(const BtrcDmaBufFrame& packet) = 0;
	virtual void clear() = 0;
	virtual QSize shownSize() const = 0;

	void disconnectFrames() {
		disconnectFeed(&frames);
		clear();
	}
};

void feedWatch(void* owner, int descriptor, bool active) {
	auto* feed = static_cast<Feed*>(owner);
	if (descriptor < 0) {
		delete feed->notifier;
		feed->notifier = nullptr;
		return;
	}
	if (active && feed->notifier == nullptr) {
		QWidget* widget = feed->widget();
		feed->notifier = new QSocketNotifier((qintptr)descriptor, QSocketNotifier::Read, widget);
		QObject::connect(feed->notifier, &QSocketNotifier::activated, widget, [feed] { feedReadable(&feed->frames); });
	}
	if (feed->notifier != nullptr) { feed->notifier->setEnabled(active); }
}

void feedNotify(void* owner, unsigned int window) {
	BtrcShimEvent event = {};
	event.type = BTRC_SHIM_EVENT_CONTROL_ACTIVATED;
	event.window = window;
	event.control = static_cast<Feed*>(owner)->id;
	btrcQtPush(event);
}

bool feedShow(void* owner, BtrcDmaBufFrame* packet) { return static_cast<Feed*>(owner)->show(*packet); }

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

/* Whether Qt draws with OpenGL on EGL here, and EGL and the context take
 * dma-bufs: asked of a context made like the ones Qt's widgets get. */
const Importer& importer() {
	static Importer found;
	static bool asked = false;
	if (asked) { return found; }
	asked = true;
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
	bool imports = importsFrames(extensions) && context.hasExtension("GL_OES_EGL_image");
	if (imports) {
		found.createImage = reinterpret_cast<PFNEGLCREATEIMAGEKHRPROC>(eglGetProcAddress("eglCreateImageKHR"));
		found.destroyImage = reinterpret_cast<PFNEGLDESTROYIMAGEKHRPROC>(eglGetProcAddress("eglDestroyImageKHR"));
		found.bindImage = reinterpret_cast<void (*)(GLenum, void*)>(context.getProcAddress("glEGLImageTargetTexture2DOES"));
		found.modifiers = hasExtensionName(extensions, "EGL_EXT_image_dma_buf_import_modifiers");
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
		GLfloat positions[8];
		frameStrip(positions, place.left(), place.top(), place.right(), place.bottom(), width(), height());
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
		EGLint attributes[IMPORT_ATTRIBUTES];
		if (texture == 0 || !describeTexture(attributes, &packet, egl.modifiers)) { return false; }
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
		opaque = frameOpaque(header.fourcc);
		return true;
	}
};

Feed* feedOf(BtrcShimControl* control) { return static_cast<Feed*>(btrcQtControlState(control)); }

const char* transport() { return "dmabuf"; }

BtrcShimControl* create(unsigned int id) {
	int choice = framePreference(getenv("BTRC_QT_SHARED_FRAME"));
	BtrcQtFrameLayer* layer = choice == FRAME_LAYER ? btrcQtFrameLayerNew() : nullptr;
	Feed* feed = nullptr;
	if (layer != nullptr) { feed = new LayerView(layer); }
	else if (choice != FRAME_COPY && importer().available) { feed = new TextureView; }
	else { feed = new CopyView; }
	feed->id = id;
	BtrcShimControl* control = btrcQtControlNew(id, feed->widget());
	btrcQtControlOnDestroy(control, nullptr, feed);
	return control;
}

const char* listenFor(BtrcShimControl* control, int producerPid) {
	Feed* feed = feedOf(control);
	feed->disconnectFrames();
	return listenFeed(&feed->frames, feed, producerPid);
}

void frameDisconnect(BtrcShimControl* control) { feedOf(control)->disconnectFrames(); }

bool present(BtrcShimControl* control) { return presentFeed(&feedOf(control)->frames); }

void announce(BtrcShimControl* control, bool announcing, unsigned int window) {
	announceFeed(&feedOf(control)->frames, announcing, window);
}

bool takeAnnouncement(BtrcShimControl* control) { return takeFeedAnnouncement(&feedOf(control)->frames); }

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

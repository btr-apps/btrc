/* Inspect only this window's widget tree. The test never moves a pointer. */
#include "Toolkits/Qt/Qt.h"
#include <QtWidgets/QAbstractButton>

extern "C" int toolkitFrameTarget(BtrcShimWindow* window, int x, int y) {
	QWidget* canvas = window->content;
	if (!canvas->isVisible() || !canvas->rect().contains(x, y)) { return -1; }
	QWidget* target = canvas->childAt(x, y);
	if (target == nullptr) { return 0; }
	for (; target != nullptr && target != canvas; target = target->parentWidget()) {
		if (qobject_cast<QAbstractButton*>(target) != nullptr) { return 1; }
	}
	return -1;
}

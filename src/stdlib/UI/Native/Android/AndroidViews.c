/* The composite views of ../Shim/ShimViews.h on Android: hosts, the
 * toolbar, the split view, tables, popovers, content dialogs, tab views and
 * window backdrops, made by dev.btrc.shim.ShimViews (Java/ShimViews.java)
 * on the UI thread from the framework's own widgets.
 *
 * Every view is a BtrcShimControl whose handle is the Java side's. Hosts
 * belong to the view that made them: the view's extension keeps them and
 * lets them go with it. A host's placement crosses to Java whole, as a
 * window's does. A table's cells cross in one batch per turn of the
 * program's loop: they are gathered here and sent before the next event is
 * read, or before any other call on the table, so a screenful of cells is
 * one hop to the UI thread rather than one per cell. */
#include "AndroidShimPrivate.h"
#include "../Shim/Menu.h"
#include "../Shim/ShimViews.h"
#include "../SymbolDrawings.h"

#include <limits.h>
#include <stdio.h>

_Static_assert(BTRC_SHIM_EVENT_HOST_RESIZED == 53 && BTRC_SHIM_EVENT_TOOLBAR_ITEM == 54 && BTRC_SHIM_EVENT_TOOLBAR_TOGGLE == 55 && BTRC_SHIM_EVENT_TOOLBAR_SEARCH == 56, "ShimViews.java toolbar events");
_Static_assert(BTRC_SHIM_EVENT_SPLIT_RESIZED == 57 && BTRC_SHIM_EVENT_SPLIT_COLLAPSED == 58 && BTRC_SHIM_EVENT_SPLIT_ITEM == 59, "ShimViews.java split events");
_Static_assert(BTRC_SHIM_EVENT_TABLE_VISIBLE == 60 && BTRC_SHIM_EVENT_TABLE_SELECTION == 61 && BTRC_SHIM_EVENT_TABLE_ACTIVATED == 62 && BTRC_SHIM_EVENT_TABLE_SORT == 63, "ShimViews.java table events");
_Static_assert(BTRC_SHIM_EVENT_TABLE_EXPANDED == 64 && BTRC_SHIM_EVENT_TABLE_EDITED == 65 && BTRC_SHIM_EVENT_TABLE_TOGGLED == 66, "ShimViews.java table events");
_Static_assert(BTRC_SHIM_EVENT_POPOVER_CLOSED == 67 && BTRC_SHIM_EVENT_DIALOG_CLOSED == 68, "ShimViews.java popover and dialog events");
_Static_assert(BTRC_SHIM_EVENT_TAB_SELECTED == 69 && BTRC_SHIM_EVENT_TAB_CLOSE_REQUESTED == 70 && BTRC_SHIM_EVENT_TAB_MOVED == 71 && BTRC_SHIM_EVENT_TAB_ADD_REQUESTED == 72, "ShimViews.java tab events");
_Static_assert(BTRC_SHIM_TABLE_RESIZABLE == 1 && BTRC_SHIM_TABLE_SORTABLE == 2 && BTRC_SHIM_TABLE_EDITABLE == 4 && BTRC_SHIM_TABLE_CHECK_BOX == 8, "ShimTable.java column flags");
_Static_assert(BTRC_SHIM_EDGE_BOTTOM == 0 && BTRC_SHIM_EDGE_TOP == 1 && BTRC_SHIM_EDGE_LEADING == 2 && BTRC_SHIM_EDGE_TRAILING == 3, "ShimViews.java popover edges");
_Static_assert(BTRC_SHIM_DIALOG_CLOSE == 0 && BTRC_SHIM_DIALOG_PRIMARY == 1 && BTRC_SHIM_DIALOG_SECONDARY == 2, "ShimViews.java dialog buttons");
_Static_assert(BTRC_SHIM_TABS_DOCUMENTS == 0 && BTRC_SHIM_TABS_PAGES == 1, "ShimTabs.java styles");
_Static_assert(BTRC_SHIM_BACKDROP_NONE == 0 && BTRC_SHIM_BACKDROP_BASE == 1 && BTRC_SHIM_BACKDROP_ALTERNATE == 2 && BTRC_SHIM_BACKDROP_TRANSIENT == 3, "ShimViews.java backdrops");

/* Shim.Control kinds of ShimViews.java, after Shim.java's own. */
enum { BTRC_VIEWS_HOST = 15, BTRC_VIEWS_TOOLBAR, BTRC_VIEWS_SPLIT, BTRC_VIEWS_TABLE, BTRC_VIEWS_POPOVER, BTRC_VIEWS_DIALOG, BTRC_VIEWS_TABS };
/* ShimViews.java's toolbar item kinds and toolbarSet's `what`. */
enum { BTRC_VIEWS_ITEM_BUTTON = 0, BTRC_VIEWS_ITEM_TOGGLE, BTRC_VIEWS_ITEM_MENU, BTRC_VIEWS_ITEM_SEARCH, BTRC_VIEWS_ITEM_SPACE, BTRC_VIEWS_ITEM_SEPARATOR };
enum { BTRC_VIEWS_SET_ENABLED = 0, BTRC_VIEWS_SET_CHECKED, BTRC_VIEWS_SET_LABEL, BTRC_VIEWS_SET_SEARCH, BTRC_VIEWS_FOCUS_SEARCH };
/* The cells a table gathers before it sends them, whatever the loop does. */
enum { BTRC_VIEWS_BATCH = 4096 };

#define BTRC_VIEWS_CALL(env, name, signature, failed) \
	static jmethodID method; \
	JNIEnv* env = btrcAndroidEnv(); \
	jclass viewsClass = btrcAndroidViewsClass(); \
	if (env == NULL || viewsClass == NULL) { return failed; } \
	if (method == NULL) { method = btrcAndroidMethod(env, viewsClass, name, signature); } \
	(*env)->PushLocalFrame(env, 16)

#define BTRC_VIEWS_DONE(env) \
	btrcAndroidFailed(env); \
	(*env)->PopLocalFrame(env, NULL)

/* A host's placement in progress: a handle (zero for a hole) and eight numbers each. */
typedef struct BtrcViewsHost {
	jint* handles;
	jfloat* rectangles;
	int placed;
	int capacity;
} BtrcViewsHost;

/* What a composite view keeps: the hosts it made, by pane or tab, and a
 * table's cells and outlines on their way to Java. */
typedef struct BtrcViewsComposite {
	int kind;
	int handle;
	/* A popover is a host itself: its own placement. */
	BtrcViewsHost placement;
	BtrcShimControl** hosts;
	int* keys;
	int hostCount;
	int hostCapacity;
	/* (row, column) per cell; the cells' texts and symbols end to end, with
	 * where each ends; and (row, depth, expandable, expanded) per outline. */
	jint* cells;
	jint* ends;
	jboolean* checked;
	int cellCount;
	int cellCapacity;
	char* text;
	size_t textLength;
	size_t textCapacity;
	jint* outlines;
	int outlineCount;
	int outlineCapacity;
	bool dirty;
	struct BtrcViewsComposite* nextDirty;
} BtrcViewsComposite;

/* The tables with cells not yet sent. */
static BtrcViewsComposite* btrcViewsDirty;

/* A Java string of UTF-8 text, or null for null. NewStringUTF reads modified
 * UTF-8, which differs from UTF-8 only beyond the BMP: such text is decoded
 * by String's own UTF-8 decoder. */
static jstring btrcViewsOptional(JNIEnv* env, const char* text) {
	if (text == NULL) { return NULL; }
	size_t length = 0;
	bool plain = true;
	for (const unsigned char* at = (const unsigned char*)text; *at != 0u; at++, length++) {
		if (*at >= 0xF0u) { plain = false; }
	}
	if (plain) { return (*env)->NewStringUTF(env, text); }
	if (length > INT_MAX) { return NULL; }
	jclass strings = (*env)->FindClass(env, "java/lang/String");
	jmethodID make = strings == NULL ? NULL : (*env)->GetMethodID(env, strings, "<init>", "([BLjava/lang/String;)V");
	jstring charset = make == NULL ? NULL : (*env)->NewStringUTF(env, "UTF-8");
	jbyteArray bytes = charset == NULL ? NULL : (*env)->NewByteArray(env, (jsize)length);
	if (bytes == NULL) { return NULL; }
	(*env)->SetByteArrayRegion(env, bytes, 0, (jsize)length, (const jbyte*)text);
	jstring result = (*env)->NewObject(env, strings, make, bytes, charset);
	(*env)->DeleteLocalRef(env, bytes);
	(*env)->DeleteLocalRef(env, charset);
	(*env)->DeleteLocalRef(env, strings);
	return result;
}

static jstring btrcViewsText(JNIEnv* env, const char* text) { return btrcViewsOptional(env, text == NULL ? "" : text); }

/* ---- Controls and hosts ---------------------------------------------- */

static void btrcViewsHostRelease(void* extension) {
	BtrcViewsHost* host = extension;
	if (host == NULL) { return; }
	free(host->handles);
	free(host->rectangles);
	free(host);
}

static void btrcViewsUnlist(BtrcViewsComposite* composite) {
	for (BtrcViewsComposite** link = &btrcViewsDirty; *link != NULL; link = &(*link)->nextDirty) {
		if (*link == composite) {
			*link = composite->nextDirty;
			break;
		}
	}
	composite->dirty = false;
	composite->nextDirty = NULL;
}

static void btrcViewsFreeHost(BtrcShimControl* host) {
	if (host == NULL) { return; }
	if (host->release) { host->release(host->extension); }
	free(host);
}

static void btrcViewsCompositeRelease(void* extension) {
	BtrcViewsComposite* composite = extension;
	if (composite == NULL) { return; }
	if (composite->dirty) { btrcViewsUnlist(composite); }
	for (int index = 0; index < composite->hostCount; index++) { btrcViewsFreeHost(composite->hosts[index]); }
	free(composite->placement.handles);
	free(composite->placement.rectangles);
	free(composite->hosts);
	free(composite->keys);
	free(composite->cells);
	free(composite->ends);
	free(composite->checked);
	free(composite->text);
	free(composite->outlines);
	free(composite);
}

/* A control for the Java side's `handle`, with a composite view's extension. */
static BtrcShimControl* btrcViewsControl(int handle, int kind, unsigned int id) {
	if (handle == 0) { return NULL; }
	BtrcShimControl* control = calloc(1, sizeof *control);
	BtrcViewsComposite* composite = calloc(1, sizeof *composite);
	if (control == NULL || composite == NULL) {
		free(control);
		free(composite);
		return NULL;
	}
	composite->kind = kind;
	composite->handle = handle;
	control->handle = handle;
	control->id = id;
	control->kind = kind;
	control->extension = composite;
	control->release = btrcViewsCompositeRelease;
	return control;
}

static BtrcViewsComposite* btrcViewsOf(BtrcShimControl* control, int kind) {
	if (control == NULL || control->kind != kind || control->release != btrcViewsCompositeRelease) { return NULL; }
	return control->extension;
}

/* The host the view made for `key`, made here on first sight of its handle. */
static BtrcShimControl* btrcViewsHost(BtrcShimControl* owner, int key, int handle) {
	BtrcViewsComposite* composite = owner == NULL ? NULL : owner->extension;
	if (composite == NULL || handle == 0) { return NULL; }
	for (int index = 0; index < composite->hostCount; index++) {
		if (composite->keys[index] == key && composite->hosts[index]->handle == handle) { return composite->hosts[index]; }
	}
	if (composite->hostCount == composite->hostCapacity) {
		int capacity = composite->hostCapacity == 0 ? 4 : composite->hostCapacity * 2;
		BtrcShimControl** hosts = realloc(composite->hosts, (size_t)capacity * sizeof *hosts);
		if (hosts == NULL) { return NULL; }
		composite->hosts = hosts;
		int* keys = realloc(composite->keys, (size_t)capacity * sizeof *keys);
		if (keys == NULL) { return NULL; }
		composite->keys = keys;
		composite->hostCapacity = capacity;
	}
	BtrcShimControl* host = calloc(1, sizeof *host);
	BtrcViewsHost* placement = calloc(1, sizeof *placement);
	if (host == NULL || placement == NULL) {
		free(host);
		free(placement);
		return NULL;
	}
	host->handle = handle;
	host->id = owner->id;
	host->kind = BTRC_VIEWS_HOST;
	host->extension = placement;
	host->release = btrcViewsHostRelease;
	composite->hosts[composite->hostCount] = host;
	composite->keys[composite->hostCount] = key;
	composite->hostCount++;
	return host;
}

/* Lets go of the host for `key`, which the view let go of. */
static void btrcViewsDropHost(BtrcShimControl* owner, int key) {
	BtrcViewsComposite* composite = owner->extension;
	for (int index = 0; index < composite->hostCount; index++) {
		if (composite->keys[index] != key) { continue; }
		btrcViewsFreeHost(composite->hosts[index]);
		composite->hostCount--;
		composite->hosts[index] = composite->hosts[composite->hostCount];
		composite->keys[index] = composite->keys[composite->hostCount];
		return;
	}
}

/* The placement of a host: one a view made, or a popover, which is one. */
static BtrcViewsHost* btrcViewsPlacement(BtrcShimControl* host) {
	if (host != NULL && host->kind == BTRC_VIEWS_HOST && host->release == btrcViewsHostRelease) { return host->extension; }
	BtrcViewsComposite* popover = btrcViewsOf(host, BTRC_VIEWS_POPOVER);
	return popover == NULL ? NULL : &popover->placement;
}

void btrcShimHostBeginPlacement(BtrcShimControl* host) {
	BtrcViewsHost* placement = btrcViewsPlacement(host);
	if (placement != NULL) { placement->placed = 0; }
}

static void btrcViewsPlace(BtrcShimControl* host, BtrcShimControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	BtrcViewsHost* placement = btrcViewsPlacement(host);
	if (placement == NULL) { return; }
	if (placement->placed == placement->capacity) {
		int capacity = placement->capacity == 0 ? 16 : placement->capacity * 2;
		jint* handles = realloc(placement->handles, (size_t)capacity * sizeof *handles);
		if (handles == NULL) { return; }
		placement->handles = handles;
		jfloat* rectangles = realloc(placement->rectangles, (size_t)capacity * 8u * sizeof *rectangles);
		if (rectangles == NULL) { return; }
		placement->rectangles = rectangles;
		placement->capacity = capacity;
	}
	if (control != NULL) { btrcAndroidSettle(control); }
	placement->handles[placement->placed] = control == NULL ? 0 : control->handle;
	jfloat* rectangle = placement->rectangles + (size_t)placement->placed * 8u;
	rectangle[0] = (jfloat)x; rectangle[1] = (jfloat)y; rectangle[2] = (jfloat)width; rectangle[3] = (jfloat)height;
	rectangle[4] = (jfloat)clipX; rectangle[5] = (jfloat)clipY; rectangle[6] = (jfloat)clipWidth; rectangle[7] = (jfloat)clipHeight;
	placement->placed++;
}

void btrcShimHostPlace(BtrcShimControl* host, BtrcShimControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	if (control == NULL) { return; }
	btrcViewsPlace(host, control, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

void btrcShimHostPlaceHole(BtrcShimControl* host, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	btrcViewsPlace(host, NULL, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

void btrcShimHostEndPlacement(BtrcShimControl* host) {
	BtrcViewsHost* placement = btrcViewsPlacement(host);
	if (placement == NULL) { return; }
	BTRC_VIEWS_CALL(env, "hostPlace", "(I[I[F)V", );
	jintArray handles = (*env)->NewIntArray(env, placement->placed);
	jfloatArray rectangles = (*env)->NewFloatArray(env, placement->placed * 8);
	if (handles != NULL && rectangles != NULL) {
		if (placement->placed > 0) {
			(*env)->SetIntArrayRegion(env, handles, 0, placement->placed, placement->handles);
			(*env)->SetFloatArrayRegion(env, rectangles, 0, placement->placed * 8, placement->rectangles);
		}
		(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)host->handle, handles, rectangles);
	}
	BTRC_VIEWS_DONE(env);
}

static double btrcViewsHostSize(BtrcShimControl* host, int which) {
	if (btrcViewsPlacement(host) == NULL) { return 0.0; }
	BTRC_VIEWS_CALL(env, "hostSize", "(I)[D", 0.0);
	jdouble size[2] = {0.0, 0.0};
	jdoubleArray answer = (*env)->CallStaticObjectMethod(env, viewsClass, method, (jint)host->handle);
	if (!btrcAndroidFailed(env) && answer != NULL) { (*env)->GetDoubleArrayRegion(env, answer, 0, 2, size); }
	BTRC_VIEWS_DONE(env);
	return size[which];
}

double btrcShimHostWidth(BtrcShimControl* host) { return btrcViewsHostSize(host, 0); }

double btrcShimHostHeight(BtrcShimControl* host) { return btrcViewsHostSize(host, 1); }

/* ---- Toolbar --------------------------------------------------------- */

BtrcShimControl* btrcShimToolbarCreate(BtrcShimWindow* window, unsigned int id) {
	if (window == NULL) { return NULL; }
	BTRC_VIEWS_CALL(env, "toolbarCreate", "(II)I", NULL);
	jint handle = (*env)->CallStaticIntMethod(env, viewsClass, method, (jint)window->id, (jint)id);
	if (btrcAndroidFailed(env)) { handle = 0; }
	BTRC_VIEWS_DONE(env);
	return btrcViewsControl(handle, BTRC_VIEWS_TOOLBAR, id);
}

/* The menu as ShimMenus.java reads it: six numbers an item, and its three texts. */
static bool btrcViewsMenu(JNIEnv* env, BtrcShimMenu* menu, jintArray* fieldsOut, jobjectArray* labelsOut) {
	*fieldsOut = NULL;
	*labelsOut = NULL;
	if (menu == NULL) { return true; }
	if (menu->count < 0 || menu->count > INT_MAX / 6) { return false; }
	jclass strings = (*env)->FindClass(env, "java/lang/String");
	jintArray fields = strings == NULL ? NULL : (*env)->NewIntArray(env, menu->count * 6);
	jobjectArray labels = fields == NULL ? NULL : (*env)->NewObjectArray(env, menu->count * 3, strings, NULL);
	if (labels == NULL) { return false; }
	for (int index = 0; index < menu->count; index++) {
		const BtrcShimMenuItem* item = &menu->items[index];
		jint values[6] = {item->parent, item->kind, item->id, item->enabled, item->checked, (jint)item->modifiers};
		(*env)->SetIntArrayRegion(env, fields, index * 6, 6, values);
		const char* texts[3] = {item->title, item->key, item->shortcut};
		for (int part = 0; part < 3; part++) {
			jstring label = btrcViewsText(env, texts[part]);
			if (label == NULL) { return false; }
			(*env)->SetObjectArrayElement(env, labels, index * 3 + part, label);
			(*env)->DeleteLocalRef(env, label);
		}
		if ((*env)->ExceptionCheck(env)) { return false; }
	}
	*fieldsOut = fields;
	*labelsOut = labels;
	return true;
}

static void btrcViewsToolbarAdd(BtrcShimControl* toolbar, int kind, int item, const char* label, const char* symbol, const char* extra, bool flag, BtrcShimMenu* menu) {
	if (btrcViewsOf(toolbar, BTRC_VIEWS_TOOLBAR) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "toolbarAdd", "(IIILjava/lang/String;Ljava/lang/String;Ljava/lang/String;ZI[I[Ljava/lang/String;)V", );
	jintArray fields = NULL;
	jobjectArray labels = NULL;
	if (btrcViewsMenu(env, menu, &fields, &labels)) {
		(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)toolbar->handle, (jint)kind, (jint)item, btrcViewsText(env, label), btrcViewsOptional(env, symbol), btrcViewsOptional(env, extra), (jboolean)flag, (jint)(menu == NULL ? 0 : menu->token), fields, labels);
	}
	BTRC_VIEWS_DONE(env);
}

void btrcShimToolbarAddButton(BtrcShimControl* toolbar, int item, const char* label, const char* symbol, const char* toolTip) {
	btrcViewsToolbarAdd(toolbar, BTRC_VIEWS_ITEM_BUTTON, item, label, symbol, toolTip, false, NULL);
}

void btrcShimToolbarAddToggle(BtrcShimControl* toolbar, int item, const char* label, const char* symbol, bool checked) {
	btrcViewsToolbarAdd(toolbar, BTRC_VIEWS_ITEM_TOGGLE, item, label, symbol, NULL, checked, NULL);
}

/* The menu's items as they are now become the item's submenu. */
void btrcShimToolbarAddMenu(BtrcShimControl* toolbar, int item, const char* label, const char* symbol, BtrcShimMenu* menu) {
	btrcViewsToolbarAdd(toolbar, BTRC_VIEWS_ITEM_MENU, item, label, symbol, NULL, false, menu);
}

void btrcShimToolbarAddSearch(BtrcShimControl* toolbar, int item, const char* placeholder) {
	btrcViewsToolbarAdd(toolbar, BTRC_VIEWS_ITEM_SEARCH, item, placeholder, "search", placeholder, false, NULL);
}

void btrcShimToolbarAddSpace(BtrcShimControl* toolbar, bool flexible) {
	btrcViewsToolbarAdd(toolbar, BTRC_VIEWS_ITEM_SPACE, -1, "", NULL, NULL, flexible, NULL);
}

void btrcShimToolbarAddSeparator(BtrcShimControl* toolbar) {
	btrcViewsToolbarAdd(toolbar, BTRC_VIEWS_ITEM_SEPARATOR, -1, "", NULL, NULL, false, NULL);
}

static void btrcViewsToolbarSet(BtrcShimControl* toolbar, int item, int what, bool flag, const char* label) {
	if (btrcViewsOf(toolbar, BTRC_VIEWS_TOOLBAR) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "toolbarSet", "(IIIZLjava/lang/String;)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)toolbar->handle, (jint)item, (jint)what, (jboolean)flag, btrcViewsText(env, label));
	BTRC_VIEWS_DONE(env);
}

void btrcShimToolbarSetItemEnabled(BtrcShimControl* toolbar, int item, bool enabled) { btrcViewsToolbarSet(toolbar, item, BTRC_VIEWS_SET_ENABLED, enabled, NULL); }

void btrcShimToolbarSetItemChecked(BtrcShimControl* toolbar, int item, bool checked) { btrcViewsToolbarSet(toolbar, item, BTRC_VIEWS_SET_CHECKED, checked, NULL); }

void btrcShimToolbarFocusSearch(BtrcShimControl* toolbar, int item) { btrcViewsToolbarSet(toolbar, item, BTRC_VIEWS_FOCUS_SEARCH, false, NULL); }

void btrcShimToolbarSetSearchText(BtrcShimControl* toolbar, int item, const char* text) { btrcViewsToolbarSet(toolbar, item, BTRC_VIEWS_SET_SEARCH, false, text); }

void btrcShimToolbarSetItemLabel(BtrcShimControl* toolbar, int item, const char* label) { btrcViewsToolbarSet(toolbar, item, BTRC_VIEWS_SET_LABEL, false, label); }

double btrcShimToolbarContentInset(BtrcShimControl* toolbar) {
	if (btrcViewsOf(toolbar, BTRC_VIEWS_TOOLBAR) == NULL) { return 0.0; }
	BTRC_VIEWS_CALL(env, "toolbarInset", "(I)D", 0.0);
	jdouble inset = (*env)->CallStaticDoubleMethod(env, viewsClass, method, (jint)toolbar->handle);
	if (btrcAndroidFailed(env)) { inset = 0.0; }
	BTRC_VIEWS_DONE(env);
	return inset;
}

/* ---- Split ----------------------------------------------------------- */

BtrcShimControl* btrcShimSplitCreate(BtrcShimWindow* window, unsigned int id, int panes) {
	if (window == NULL || panes < 2 || panes > 3) { return NULL; }
	BTRC_VIEWS_CALL(env, "splitCreate", "(III)I", NULL);
	jint handle = (*env)->CallStaticIntMethod(env, viewsClass, method, (jint)window->id, (jint)id, (jint)panes);
	if (btrcAndroidFailed(env)) { handle = 0; }
	BTRC_VIEWS_DONE(env);
	return btrcViewsControl(handle, BTRC_VIEWS_SPLIT, id);
}

BtrcShimControl* btrcShimSplitPane(BtrcShimControl* split, int pane) {
	if (btrcViewsOf(split, BTRC_VIEWS_SPLIT) == NULL) { return NULL; }
	BTRC_VIEWS_CALL(env, "splitPane", "(II)I", NULL);
	jint handle = (*env)->CallStaticIntMethod(env, viewsClass, method, (jint)split->handle, (jint)pane);
	if (btrcAndroidFailed(env)) { handle = 0; }
	BTRC_VIEWS_DONE(env);
	return btrcViewsHost(split, pane, handle);
}

void btrcShimSplitSetWidths(BtrcShimControl* split, int pane, double minimum, double preferred, double maximum) {
	if (btrcViewsOf(split, BTRC_VIEWS_SPLIT) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "splitSetWidths", "(IIDDD)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)split->handle, (jint)pane, (jdouble)minimum, (jdouble)preferred, (jdouble)maximum);
	BTRC_VIEWS_DONE(env);
}

void btrcShimSplitSetCollapsed(BtrcShimControl* split, int pane, bool collapsed) {
	if (btrcViewsOf(split, BTRC_VIEWS_SPLIT) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "splitSetCollapsed", "(IIZ)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)split->handle, (jint)pane, (jboolean)collapsed);
	BTRC_VIEWS_DONE(env);
}

bool btrcShimSplitCollapsed(BtrcShimControl* split, int pane) {
	if (btrcViewsOf(split, BTRC_VIEWS_SPLIT) == NULL) { return false; }
	BTRC_VIEWS_CALL(env, "splitCollapsed", "(II)Z", false);
	bool collapsed = (*env)->CallStaticBooleanMethod(env, viewsClass, method, (jint)split->handle, (jint)pane) == JNI_TRUE;
	if (btrcAndroidFailed(env)) { collapsed = false; }
	BTRC_VIEWS_DONE(env);
	return collapsed;
}

double btrcShimSplitWidth(BtrcShimControl* split, int pane) {
	if (btrcViewsOf(split, BTRC_VIEWS_SPLIT) == NULL) { return 0.0; }
	BTRC_VIEWS_CALL(env, "splitWidth", "(II)D", 0.0);
	jdouble width = (*env)->CallStaticDoubleMethod(env, viewsClass, method, (jint)split->handle, (jint)pane);
	if (btrcAndroidFailed(env)) { width = 0.0; }
	BTRC_VIEWS_DONE(env);
	return width;
}

void btrcShimSplitAddItem(BtrcShimControl* split, int item, int parent, const char* label, const char* symbol) {
	if (btrcViewsOf(split, BTRC_VIEWS_SPLIT) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "splitAddItem", "(IIILjava/lang/String;Ljava/lang/String;)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)split->handle, (jint)item, (jint)parent, btrcViewsText(env, label), btrcViewsOptional(env, symbol));
	BTRC_VIEWS_DONE(env);
}

void btrcShimSplitSelectItem(BtrcShimControl* split, int item) {
	if (btrcViewsOf(split, BTRC_VIEWS_SPLIT) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "splitSelectItem", "(II)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)split->handle, (jint)item);
	BTRC_VIEWS_DONE(env);
}

/* ---- Table ----------------------------------------------------------- */

BtrcShimControl* btrcShimTableCreate(unsigned int id, bool outline) {
	BTRC_VIEWS_CALL(env, "tableCreate", "(IZ)I", NULL);
	jint handle = (*env)->CallStaticIntMethod(env, viewsClass, method, (jint)id, (jboolean)outline);
	if (btrcAndroidFailed(env)) { handle = 0; }
	BTRC_VIEWS_DONE(env);
	return btrcViewsControl(handle, BTRC_VIEWS_TABLE, id);
}

/* Sends the table's gathered cells and outlines in one call. */
static void btrcViewsTableSend(BtrcViewsComposite* table) {
	if (table->dirty) { btrcViewsUnlist(table); }
	if (table->cellCount == 0 && table->outlineCount == 0) { return; }
	int cells = table->cellCount;
	int outlines = table->outlineCount;
	size_t length = table->textLength;
	table->cellCount = 0;
	table->outlineCount = 0;
	table->textLength = 0;
	if (length > INT_MAX) { return; }
	BTRC_VIEWS_CALL(env, "tableUpdate", "(I[I[B[I[Z[I)V", );
	jintArray cellArray = (*env)->NewIntArray(env, cells * 2);
	jbyteArray textArray = (*env)->NewByteArray(env, (jsize)length);
	jintArray endArray = (*env)->NewIntArray(env, cells * 2);
	jbooleanArray checkedArray = (*env)->NewBooleanArray(env, cells);
	jintArray outlineArray = (*env)->NewIntArray(env, outlines * 4);
	if (cellArray != NULL && textArray != NULL && endArray != NULL && checkedArray != NULL && outlineArray != NULL) {
		if (cells > 0) {
			(*env)->SetIntArrayRegion(env, cellArray, 0, cells * 2, table->cells);
			(*env)->SetIntArrayRegion(env, endArray, 0, cells * 2, table->ends);
			(*env)->SetBooleanArrayRegion(env, checkedArray, 0, cells, table->checked);
		}
		if (length > 0u) { (*env)->SetByteArrayRegion(env, textArray, 0, (jsize)length, (const jbyte*)table->text); }
		if (outlines > 0) { (*env)->SetIntArrayRegion(env, outlineArray, 0, outlines * 4, table->outlines); }
		(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)table->handle, cellArray, textArray, endArray, checkedArray, outlineArray);
	}
	BTRC_VIEWS_DONE(env);
}

void btrcAndroidViewsFlush(void) {
	while (btrcViewsDirty != NULL) { btrcViewsTableSend(btrcViewsDirty); }
}

/* The table, its cells sent: what follows sees them in order. */
static BtrcViewsComposite* btrcViewsTable(BtrcShimControl* control) {
	BtrcViewsComposite* table = btrcViewsOf(control, BTRC_VIEWS_TABLE);
	if (table != NULL && table->dirty) { btrcViewsTableSend(table); }
	return table;
}

static void btrcViewsMarkDirty(BtrcViewsComposite* table) {
	if (!table->dirty) {
		table->dirty = true;
		table->nextDirty = btrcViewsDirty;
		btrcViewsDirty = table;
	}
}

static bool btrcViewsAppendText(BtrcViewsComposite* table, const char* text) {
	size_t length = text == NULL ? 0u : strlen(text);
	if (table->textLength + length > (size_t)INT_MAX) { return false; }
	if (table->textLength + length > table->textCapacity) {
		size_t capacity = table->textCapacity == 0u ? 4096u : table->textCapacity;
		while (capacity < table->textLength + length) { capacity *= 2u; }
		char* grown = realloc(table->text, capacity);
		if (grown == NULL) { return false; }
		table->text = grown;
		table->textCapacity = capacity;
	}
	if (length > 0u) { memcpy(table->text + table->textLength, text, length); }
	table->textLength += length;
	return true;
}

void btrcShimTableSetCell(BtrcShimControl* table, int row, int column, const char* text, const char* symbol, bool checked) {
	BtrcViewsComposite* composite = btrcViewsOf(table, BTRC_VIEWS_TABLE);
	if (composite == NULL || row < 0) { return; }
	if (composite->cellCount == composite->cellCapacity) {
		if (composite->cellCapacity >= BTRC_VIEWS_BATCH) {
			btrcViewsTableSend(composite);
		} else {
			int capacity = composite->cellCapacity == 0 ? 256 : composite->cellCapacity * 2;
			jint* cells = realloc(composite->cells, (size_t)capacity * 2u * sizeof *cells);
			if (cells == NULL) { return; }
			composite->cells = cells;
			jint* ends = realloc(composite->ends, (size_t)capacity * 2u * sizeof *ends);
			if (ends == NULL) { return; }
			composite->ends = ends;
			jboolean* flags = realloc(composite->checked, (size_t)capacity * sizeof *flags);
			if (flags == NULL) { return; }
			composite->checked = flags;
			composite->cellCapacity = capacity;
		}
	}
	size_t start = composite->textLength;
	if (!btrcViewsAppendText(composite, text)) { return; }
	size_t textEnd = composite->textLength;
	if (!btrcViewsAppendText(composite, symbol)) {
		composite->textLength = start;
		return;
	}
	int at = composite->cellCount++;
	composite->cells[at * 2] = (jint)row;
	composite->cells[at * 2 + 1] = (jint)column;
	composite->ends[at * 2] = (jint)textEnd;
	composite->ends[at * 2 + 1] = (jint)composite->textLength;
	composite->checked[at] = checked ? JNI_TRUE : JNI_FALSE;
	btrcViewsMarkDirty(composite);
}

void btrcShimTableSetOutline(BtrcShimControl* table, int row, int depth, bool expandable, bool expanded) {
	BtrcViewsComposite* composite = btrcViewsOf(table, BTRC_VIEWS_TABLE);
	if (composite == NULL || row < 0) { return; }
	if (composite->outlineCount == composite->outlineCapacity) {
		if (composite->outlineCapacity >= BTRC_VIEWS_BATCH) {
			btrcViewsTableSend(composite);
		} else {
			int capacity = composite->outlineCapacity == 0 ? 256 : composite->outlineCapacity * 2;
			jint* outlines = realloc(composite->outlines, (size_t)capacity * 4u * sizeof *outlines);
			if (outlines == NULL) { return; }
			composite->outlines = outlines;
			composite->outlineCapacity = capacity;
		}
	}
	jint* outline = composite->outlines + (size_t)composite->outlineCount * 4u;
	outline[0] = (jint)row;
	outline[1] = (jint)(depth < 0 ? 0 : depth);
	outline[2] = expandable ? 1 : 0;
	outline[3] = expanded ? 1 : 0;
	composite->outlineCount++;
	btrcViewsMarkDirty(composite);
}

void btrcShimTableAddColumn(BtrcShimControl* table, int column, const char* title, double width, unsigned int flags) {
	if (btrcViewsTable(table) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "tableAddColumn", "(IILjava/lang/String;DI)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)table->handle, (jint)column, btrcViewsText(env, title), (jdouble)width, (jint)flags);
	BTRC_VIEWS_DONE(env);
}

static void btrcViewsTableInts(BtrcShimControl* table, const char* name, jmethodID* method, int a, int b, bool flag) {
	if (btrcViewsTable(table) == NULL) { return; }
	JNIEnv* env = btrcAndroidEnv();
	jclass viewsClass = btrcAndroidViewsClass();
	if (env == NULL || viewsClass == NULL) { return; }
	if (*method == NULL) { *method = btrcAndroidMethod(env, viewsClass, name, "(IIIZ)V"); }
	(*env)->CallStaticVoidMethod(env, viewsClass, *method, (jint)table->handle, (jint)a, (jint)b, (jboolean)flag);
	btrcAndroidFailed(env);
}

void btrcShimTableSetRowCount(BtrcShimControl* table, int rows) {
	static jmethodID method;
	btrcViewsTableInts(table, "tableSetRowCount", &method, rows < 0 ? 0 : rows, 0, false);
}

void btrcShimTableReloadRows(BtrcShimControl* table, int first, int count) {
	static jmethodID method;
	btrcViewsTableInts(table, "tableReloadRows", &method, first, count, false);
}

void btrcShimTableSetSelection(BtrcShimControl* table, int first, int count, bool extend) {
	static jmethodID method;
	btrcViewsTableInts(table, "tableSetSelection", &method, first, count, extend);
}

void btrcShimTableScrollToRow(BtrcShimControl* table, int row) {
	static jmethodID method;
	btrcViewsTableInts(table, "tableScrollToRow", &method, row, 0, false);
}

void btrcShimTableSetSort(BtrcShimControl* table, int column, bool ascending) {
	static jmethodID method;
	btrcViewsTableInts(table, "tableSetSort", &method, column, 0, ascending);
}

int btrcShimTableSelectedCount(BtrcShimControl* table) {
	if (btrcViewsTable(table) == NULL) { return 0; }
	BTRC_VIEWS_CALL(env, "tableSelectedCount", "(I)I", 0);
	jint count = (*env)->CallStaticIntMethod(env, viewsClass, method, (jint)table->handle);
	if (btrcAndroidFailed(env)) { count = 0; }
	BTRC_VIEWS_DONE(env);
	return count;
}

int btrcShimTableSelected(BtrcShimControl* table, int index) {
	if (btrcViewsTable(table) == NULL || index < 0) { return -1; }
	BTRC_VIEWS_CALL(env, "tableSelected", "(II)I", -1);
	jint row = (*env)->CallStaticIntMethod(env, viewsClass, method, (jint)table->handle, (jint)index);
	if (btrcAndroidFailed(env)) { row = -1; }
	BTRC_VIEWS_DONE(env);
	return row;
}

/* ---- Popover --------------------------------------------------------- */

BtrcShimControl* btrcShimPopoverCreate(unsigned int id) {
	BTRC_VIEWS_CALL(env, "popoverCreate", "(I)I", NULL);
	jint handle = (*env)->CallStaticIntMethod(env, viewsClass, method, (jint)id);
	if (btrcAndroidFailed(env)) { handle = 0; }
	BTRC_VIEWS_DONE(env);
	return btrcViewsControl(handle, BTRC_VIEWS_POPOVER, id);
}

void btrcShimPopoverSetSize(BtrcShimControl* popover, double width, double height) {
	if (btrcViewsOf(popover, BTRC_VIEWS_POPOVER) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "popoverSetSize", "(IDD)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)popover->handle, (jdouble)width, (jdouble)height);
	BTRC_VIEWS_DONE(env);
}

bool btrcShimPopoverShow(BtrcShimControl* popover, BtrcShimControl* anchor, BtrcShimWindow* window, double x, double y, double width, double height, int edge) {
	if (btrcViewsOf(popover, BTRC_VIEWS_POPOVER) == NULL || (anchor == NULL && window == NULL)) { return false; }
	if (edge < BTRC_SHIM_EDGE_BOTTOM || edge > BTRC_SHIM_EDGE_TRAILING) { edge = BTRC_SHIM_EDGE_BOTTOM; }
	BTRC_VIEWS_CALL(env, "popoverShow", "(IIIDDDDI)Z", false);
	bool shown = (*env)->CallStaticBooleanMethod(env, viewsClass, method, (jint)popover->handle, (jint)(anchor == NULL ? 0 : anchor->handle), (jint)(window == NULL ? 0 : window->id), (jdouble)x, (jdouble)y, (jdouble)width, (jdouble)height, (jint)edge) == JNI_TRUE;
	if (btrcAndroidFailed(env)) { shown = false; }
	BTRC_VIEWS_DONE(env);
	return shown;
}

void btrcShimPopoverClose(BtrcShimControl* popover) {
	if (btrcViewsOf(popover, BTRC_VIEWS_POPOVER) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "popoverClose", "(I)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)popover->handle);
	BTRC_VIEWS_DONE(env);
}

/* ---- Dialog ---------------------------------------------------------- */

BtrcShimControl* btrcShimDialogCreate(BtrcShimWindow* window, unsigned int id, const char* title) {
	if (window == NULL) { return NULL; }
	BTRC_VIEWS_CALL(env, "dialogCreate", "(IILjava/lang/String;)I", NULL);
	jint handle = (*env)->CallStaticIntMethod(env, viewsClass, method, (jint)window->id, (jint)id, btrcViewsText(env, title));
	if (btrcAndroidFailed(env)) { handle = 0; }
	BTRC_VIEWS_DONE(env);
	return btrcViewsControl(handle, BTRC_VIEWS_DIALOG, id);
}

void btrcShimDialogSetButtons(BtrcShimControl* dialog, const char* primary, const char* secondary, const char* close, int defaultButton) {
	if (btrcViewsOf(dialog, BTRC_VIEWS_DIALOG) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "dialogSetButtons", "(ILjava/lang/String;Ljava/lang/String;Ljava/lang/String;I)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)dialog->handle, btrcViewsOptional(env, primary), btrcViewsOptional(env, secondary), btrcViewsOptional(env, close), (jint)defaultButton);
	BTRC_VIEWS_DONE(env);
}

BtrcShimControl* btrcShimDialogContent(BtrcShimControl* dialog) {
	if (btrcViewsOf(dialog, BTRC_VIEWS_DIALOG) == NULL) { return NULL; }
	BTRC_VIEWS_CALL(env, "dialogHost", "(I)I", NULL);
	jint handle = (*env)->CallStaticIntMethod(env, viewsClass, method, (jint)dialog->handle);
	if (btrcAndroidFailed(env)) { handle = 0; }
	BTRC_VIEWS_DONE(env);
	return btrcViewsHost(dialog, 0, handle);
}

bool btrcShimDialogShow(BtrcShimControl* dialog) {
	if (btrcViewsOf(dialog, BTRC_VIEWS_DIALOG) == NULL) { return false; }
	BTRC_VIEWS_CALL(env, "dialogShow", "(I)Z", false);
	bool shown = (*env)->CallStaticBooleanMethod(env, viewsClass, method, (jint)dialog->handle) == JNI_TRUE;
	if (btrcAndroidFailed(env)) { shown = false; }
	BTRC_VIEWS_DONE(env);
	return shown;
}

void btrcShimDialogClose(BtrcShimControl* dialog) {
	if (btrcViewsOf(dialog, BTRC_VIEWS_DIALOG) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "dialogClose", "(I)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)dialog->handle);
	BTRC_VIEWS_DONE(env);
}

/* ---- Tabs ------------------------------------------------------------ */

BtrcShimControl* btrcShimTabsCreate(unsigned int id, int style) {
	if (style != BTRC_SHIM_TABS_DOCUMENTS && style != BTRC_SHIM_TABS_PAGES) { style = BTRC_SHIM_TABS_DOCUMENTS; }
	BTRC_VIEWS_CALL(env, "tabsCreate", "(II)I", NULL);
	jint handle = (*env)->CallStaticIntMethod(env, viewsClass, method, (jint)id, (jint)style);
	if (btrcAndroidFailed(env)) { handle = 0; }
	BTRC_VIEWS_DONE(env);
	return btrcViewsControl(handle, BTRC_VIEWS_TABS, id);
}

BtrcShimControl* btrcShimTabsInsert(BtrcShimControl* tabs, int index, int tab, const char* label, const char* symbol, bool closable) {
	if (btrcViewsOf(tabs, BTRC_VIEWS_TABS) == NULL) { return NULL; }
	BTRC_VIEWS_CALL(env, "tabsInsert", "(IIILjava/lang/String;Ljava/lang/String;Z)I", NULL);
	jint handle = (*env)->CallStaticIntMethod(env, viewsClass, method, (jint)tabs->handle, (jint)index, (jint)tab, btrcViewsText(env, label), btrcViewsOptional(env, symbol), (jboolean)closable);
	if (btrcAndroidFailed(env)) { handle = 0; }
	BTRC_VIEWS_DONE(env);
	return btrcViewsHost(tabs, tab, handle);
}

void btrcShimTabsRemove(BtrcShimControl* tabs, int tab) {
	if (btrcViewsOf(tabs, BTRC_VIEWS_TABS) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "tabsRemove", "(II)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)tabs->handle, (jint)tab);
	BTRC_VIEWS_DONE(env);
	btrcViewsDropHost(tabs, tab);
}

void btrcShimTabsSelect(BtrcShimControl* tabs, int tab) {
	if (btrcViewsOf(tabs, BTRC_VIEWS_TABS) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "tabsSelect", "(II)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)tabs->handle, (jint)tab);
	BTRC_VIEWS_DONE(env);
}

void btrcShimTabsSetLabel(BtrcShimControl* tabs, int tab, const char* label) {
	if (btrcViewsOf(tabs, BTRC_VIEWS_TABS) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "tabsSetLabel", "(IILjava/lang/String;)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)tabs->handle, (jint)tab, btrcViewsText(env, label));
	BTRC_VIEWS_DONE(env);
}

void btrcShimTabsSetAddButton(BtrcShimControl* tabs, bool shown) {
	if (btrcViewsOf(tabs, BTRC_VIEWS_TABS) == NULL) { return; }
	BTRC_VIEWS_CALL(env, "tabsSetAddButton", "(IZ)V", );
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)tabs->handle, (jboolean)shown);
	BTRC_VIEWS_DONE(env);
}

/* ---- Backdrop -------------------------------------------------------- */

static char btrcViewsLimitation[256];

bool btrcShimWindowSetBackdrop(BtrcShimWindow* window, int kind) {
	btrcViewsLimitation[0] = '\0';
	if (window == NULL) {
		snprintf(btrcViewsLimitation, sizeof btrcViewsLimitation, "no window");
		return false;
	}
	bool done = false;
	{
		BTRC_VIEWS_CALL(env, "windowSetBackdrop", "(II)Z", false);
		done = (*env)->CallStaticBooleanMethod(env, viewsClass, method, (jint)window->id, (jint)kind) == JNI_TRUE;
		if (btrcAndroidFailed(env)) { done = false; }
		BTRC_VIEWS_DONE(env);
	}
	if (!done) {
		BTRC_VIEWS_CALL(env, "backdropLimitation", "()Ljava/lang/String;", false);
		jstring why = (*env)->CallStaticObjectMethod(env, viewsClass, method);
		const char* text = why == NULL || btrcAndroidFailed(env) ? NULL : (*env)->GetStringUTFChars(env, why, NULL);
		snprintf(btrcViewsLimitation, sizeof btrcViewsLimitation, "%s", text == NULL ? "the backdrop is not available" : text);
		if (text != NULL) { (*env)->ReleaseStringUTFChars(env, why, text); }
		BTRC_VIEWS_DONE(env);
	}
	return done;
}

const char* btrcShimBackdropLimitation(void) { return btrcViewsLimitation; }

/* ---- Symbols --------------------------------------------------------- */

/* ShimSymbol.drawing: the SVG of a symbol of Library.UI.Icons, by any of its names. */
JNIEXPORT jstring JNICALL Java_dev_btrc_shim_ShimSymbol_drawing(JNIEnv* env, jclass class, jstring name) {
	(void)class;
	if (name == NULL) { return NULL; }
	const char* text = (*env)->GetStringUTFChars(env, name, NULL);
	if (text == NULL) { return NULL; }
	const char* svg = btrcSymbolDrawing(text);
	(*env)->ReleaseStringUTFChars(env, name, text);
	return svg == NULL ? NULL : (*env)->NewStringUTF(env, svg);
}

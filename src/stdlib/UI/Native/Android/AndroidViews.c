/* btrc-native-justification: abi — implements the shared Shim C ABI (../Shim) over Android views through JNI; a btrc provider needs the Shim API split into per-OS btrc providers plus Java projection support for class hierarchy, nested listener interfaces and running btrc on the main Looper thread, none of which exist yet (btrc#420). */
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

void btrcAndroidSendPlacement(JNIEnv* env, jclass target, jmethodID method, jint id,
		int count, const int* controls, const float* bounds);
void btrcAndroidPlaceRect(int** handles, float** rectangles, int* placed, int* capacity, int handle,
		double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
#define BTRC_VIEWS_CALL(env, name, signature, failed) \
	static jmethodID method; \
	JNIEnv* env = btrcAndroidEnv(); \
	jclass viewsClass = btrcAndroidViewsClass(); \
	if (env == NULL || viewsClass == NULL) { return failed; } \
	if (method == NULL) { method = btrcAndroidMethod(env, viewsClass, name, signature); } \
	if ((*env)->PushLocalFrame(env, 16) < 0) { btrcAndroidFailed(env); return failed; }

#define BTRC_VIEWS_DONE(env) \
	btrcAndroidFailed(env); \
	(*env)->PopLocalFrame(env, NULL)

#define BTRC_VIEWS_RESULT(type, call, name, signature, failed, ...) \
	BTRC_VIEWS_CALL(env, name, signature, failed); \
	type result = (*env)->call(env, viewsClass, method, __VA_ARGS__); \
	if (btrcAndroidFailed(env)) { result = failed; } \
	(*env)->PopLocalFrame(env, NULL); \
	return result

#define BTRC_VIEWS_VOID(name, signature, ...) \
	BTRC_VIEWS_CALL(env, name, signature, ); \
	(*env)->CallStaticVoidMethod(env, viewsClass, method, __VA_ARGS__); \
	BTRC_VIEWS_DONE(env)

#include "AndroidViewsPolicy.generated.h"

/* The tables with cells not yet sent. */
static BtrcViewsComposite** androidDirtyTables(void) {
	static BtrcViewsComposite* head;
	return &head;
}

static jstring btrcViewsOptional(JNIEnv* env, const char* text) {
	return text == NULL ? NULL : btrcAndroidString(env, text);
}

/* ---- Controls and hosts ---------------------------------------------- */

static void btrcViewsCompositeRelease(void* extension) {
	androidFreeComposite(androidDirtyTables(), extension);
}

static void androidAttachRelease(BtrcShimControl* control, bool host) {
	control->release = host ? androidFreePlacement : btrcViewsCompositeRelease;
}

static bool androidHasRelease(BtrcShimControl* control, bool host) {
	return control->release == (host ? androidFreePlacement : btrcViewsCompositeRelease);
}

static void androidHostPlace(int handle, const BtrcViewsHost* placement) {
	BTRC_VIEWS_CALL(env, "hostPlace", "(I[I[F)V", );
	btrcAndroidSendPlacement(env, viewsClass, method, handle, placement->placed, placement->handles, placement->rectangles);
	BTRC_VIEWS_DONE(env);
}

static double androidHostSize(int handle, int which) {
	BTRC_VIEWS_CALL(env, "hostSize", "(I)[D", 0.0);
	jdouble size[2] = {0.0, 0.0};
	jdoubleArray answer = (*env)->CallStaticObjectMethod(env, viewsClass, method, (jint)handle);
	if (!btrcAndroidFailed(env) && answer != NULL) { (*env)->GetDoubleArrayRegion(env, answer, 0, 2, size); }
	BTRC_VIEWS_DONE(env);
	return size[which];
}

/* ---- Toolbar --------------------------------------------------------- */

static int androidToolbarCreate(int windowId, unsigned int id) {
	BTRC_VIEWS_RESULT(jint, CallStaticIntMethod, "toolbarCreate", "(II)I", 0, (jint)windowId, (jint)id);
}

static bool androidMenuLabel(void* context, void* labels, int index, const char* text) {
	JNIEnv* env = context;
	jstring label = btrcAndroidString(env, text);
	if (!label) { return false; }
	(*env)->SetObjectArrayElement(env, labels, index, label);
	(*env)->DeleteLocalRef(env, label);
	return !(*env)->ExceptionCheck(env);
}

bool btrcAndroidPackMenu(JNIEnv* env, BtrcShimMenu* menu, jintArray* fields, jobjectArray* labels) {
	*fields = NULL;
	*labels = NULL;
	if (menu == NULL) { return true; }
	if (!androidMenuValid(menu)) { return false; }
	jclass strings = (*env)->FindClass(env, "java/lang/String");
	if (!strings) { return false; }
	*fields = (*env)->NewIntArray(env, menu->count * ANDROID_MENU_FIELDS);
	if (!*fields) { return false; }
	*labels = (*env)->NewObjectArray(env, menu->count * ANDROID_MENU_LABELS, strings, NULL);
	if (!*labels) { return false; }
	if (menu->count == 0) { return true; }
	jint* values = (*env)->GetIntArrayElements(env, *fields, NULL);
	if (!values) { return false; }
	bool encoded = androidMenuEncode(menu, values, env, *labels);
	(*env)->ReleaseIntArrayElements(env, *fields, values, encoded ? 0 : JNI_ABORT);
	return encoded && !(*env)->ExceptionCheck(env);
}

static void androidToolbarAdd(int toolbarId, int kind, int item, const char* label, const char* symbol, const char* extra, bool flag, BtrcShimMenu* menu) {
	BTRC_VIEWS_CALL(env, "toolbarAdd", "(IIILjava/lang/String;Ljava/lang/String;Ljava/lang/String;ZI[I[Ljava/lang/String;)V", );
	jintArray fields = NULL;
	jobjectArray labels = NULL;
	if (btrcAndroidPackMenu(env, menu, &fields, &labels)) {
		(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)toolbarId, (jint)kind, (jint)item, btrcAndroidString(env, label), btrcViewsOptional(env, symbol), btrcViewsOptional(env, extra), (jboolean)flag, (jint)(menu == NULL ? 0 : menu->token), fields, labels);
	}
	BTRC_VIEWS_DONE(env);
}

static void androidToolbarSet(int toolbarId, int item, int what, bool flag, const char* label) {
	BTRC_VIEWS_VOID("toolbarSet", "(IIIZLjava/lang/String;)V", (jint)toolbarId, (jint)item, (jint)what, (jboolean)flag, btrcAndroidString(env, label));
}

static double androidToolbarContentInset(int toolbarId) {
	BTRC_VIEWS_RESULT(jdouble, CallStaticDoubleMethod, "toolbarInset", "(I)D", 0.0, (jint)toolbarId);
}

/* ---- Split ----------------------------------------------------------- */

static int androidSplitCreate(int windowId, unsigned int id, int panes) {
	BTRC_VIEWS_RESULT(jint, CallStaticIntMethod, "splitCreate", "(III)I", 0, (jint)windowId, (jint)id, (jint)panes);
}

static int androidSplitPane(int splitId, int pane) {
	BTRC_VIEWS_RESULT(jint, CallStaticIntMethod, "splitPane", "(II)I", 0, (jint)splitId, (jint)pane);
}

static void androidSplitSetWidths(int splitId, int pane, double minimum, double preferred, double maximum) {
	BTRC_VIEWS_VOID("splitSetWidths", "(IIDDD)V", (jint)splitId, (jint)pane, (jdouble)minimum, (jdouble)preferred, (jdouble)maximum);
}

static void androidSplitSetCollapsed(int splitId, int pane, bool collapsed) {
	BTRC_VIEWS_VOID("splitSetCollapsed", "(IIZ)V", (jint)splitId, (jint)pane, (jboolean)collapsed);
}

static bool androidSplitCollapsed(int splitId, int pane) {
	BTRC_VIEWS_RESULT(bool, CallStaticBooleanMethod, "splitCollapsed", "(II)Z", false, (jint)splitId, (jint)pane);
}

static double androidSplitWidth(int splitId, int pane) {
	BTRC_VIEWS_RESULT(jdouble, CallStaticDoubleMethod, "splitWidth", "(II)D", 0.0, (jint)splitId, (jint)pane);
}

static void androidSplitAddItem(int splitId, int item, int parent, const char* label, const char* symbol) {
	BTRC_VIEWS_VOID("splitAddItem", "(IIILjava/lang/String;Ljava/lang/String;)V", (jint)splitId, (jint)item, (jint)parent, btrcAndroidString(env, label), btrcViewsOptional(env, symbol));
}

static void androidSplitSelectItem(int splitId, int item) {
	BTRC_VIEWS_VOID("splitSelectItem", "(II)V", (jint)splitId, (jint)item);
}

/* ---- Table ----------------------------------------------------------- */

static int androidTableCreate(unsigned int id, bool outline) {
	BTRC_VIEWS_RESULT(jint, CallStaticIntMethod, "tableCreate", "(IZ)I", 0, (jint)id, (jboolean)outline);
}

static bool androidSendTableBatch(const BtrcViewsComposite* table) {
	BTRC_VIEWS_CALL(env, "tableUpdate", "(I[I[B[I[Z[I)V", false);
	bool sent = androidUploadTable(env, method, table);
	BTRC_VIEWS_DONE(env);
	return sent;
}

static void* androidInts(void* context, const int* values, int count) {
	JNIEnv* env = context;
	jintArray array = (*env)->NewIntArray(env, count);
	if (array && count) { (*env)->SetIntArrayRegion(env, array, 0, count, values); }
	return (*env)->ExceptionCheck(env) ? NULL : array;
}

static void* androidTextBytes(void* context, const char* values, int count) {
	JNIEnv* env = context;
	jbyteArray array = (*env)->NewByteArray(env, count);
	if (array && count) { (*env)->SetByteArrayRegion(env, array, 0, count, (const jbyte*)values); }
	return (*env)->ExceptionCheck(env) ? NULL : array;
}

static void* androidFlags(void* context, const unsigned char* values, int count) {
	JNIEnv* env = context;
	jbooleanArray array = (*env)->NewBooleanArray(env, count);
	if (array && count) { (*env)->SetBooleanArrayRegion(env, array, 0, count, values); }
	return (*env)->ExceptionCheck(env) ? NULL : array;
}

static bool androidTableUpdate(void* context, void* method, int handle, void* cells, void* text, void* ends, void* checked, void* outlines) {
	JNIEnv* env = context;
	(*env)->CallStaticVoidMethod(env, btrcAndroidViewsClass(), method, (jint)handle, cells, text, ends, checked, outlines);
	return !(*env)->ExceptionCheck(env);
}

static void androidTableChange(int operation, int handle, int first, int count, bool flag) {
	static const char* const names[TABLE_OPERATIONS] = {
		[TABLE_SET_COUNT] = "tableSetRowCount", [TABLE_RELOAD] = "tableReloadRows",
		[TABLE_SELECT] = "tableSetSelection", [TABLE_SCROLL] = "tableScrollToRow", [TABLE_SORT] = "tableSetSort"
	};
	static jmethodID methods[TABLE_OPERATIONS];
	JNIEnv* env = btrcAndroidEnv();
	jclass views = btrcAndroidViewsClass();
	if (!env || !views) { return; }
	if (!methods[operation]) { methods[operation] = btrcAndroidMethod(env, views, names[operation], "(IIIZ)V"); }
	(*env)->CallStaticVoidMethod(env, views, methods[operation], (jint)handle, (jint)first, (jint)count, (jboolean)flag);
	btrcAndroidFailed(env);
}

static void androidTableAddColumn(int tableId, int column, const char* title, double width, unsigned int flags) {
	BTRC_VIEWS_VOID("tableAddColumn", "(IILjava/lang/String;DI)V", (jint)tableId, (jint)column, btrcAndroidString(env, title), (jdouble)width, (jint)flags);
}

static int androidTableSelectedCount(int tableId) {
	BTRC_VIEWS_RESULT(jint, CallStaticIntMethod, "tableSelectedCount", "(I)I", 0, (jint)tableId);
}

static int androidTableSelected(int tableId, int index) {
	BTRC_VIEWS_RESULT(jint, CallStaticIntMethod, "tableSelected", "(II)I", -1, (jint)tableId, (jint)index);
}

/* ---- Popover --------------------------------------------------------- */

static int androidPopoverCreate(unsigned int id) {
	BTRC_VIEWS_RESULT(jint, CallStaticIntMethod, "popoverCreate", "(I)I", 0, (jint)id);
}

static void androidPopoverSetSize(int popoverId, double width, double height) {
	BTRC_VIEWS_VOID("popoverSetSize", "(IDD)V", (jint)popoverId, (jdouble)width, (jdouble)height);
}

static bool androidPopoverShow(int popoverId, int anchorId, int windowId, double x, double y, double width, double height, int edge) {
	BTRC_VIEWS_RESULT(bool, CallStaticBooleanMethod, "popoverShow", "(IIIDDDDI)Z", false, (jint)popoverId, (jint)anchorId, (jint)windowId, (jdouble)x, (jdouble)y, (jdouble)width, (jdouble)height, (jint)edge);
}

static void androidPopoverClose(int popoverId) {
	BTRC_VIEWS_VOID("popoverClose", "(I)V", (jint)popoverId);
}

/* ---- Dialog ---------------------------------------------------------- */

static int androidDialogCreate(int windowId, unsigned int id, const char* title) {
	BTRC_VIEWS_RESULT(jint, CallStaticIntMethod, "dialogCreate", "(IILjava/lang/String;)I", 0, (jint)windowId, (jint)id, btrcAndroidString(env, title));
}

static void androidDialogSetButtons(int dialogId, const char* primary, const char* secondary, const char* close, int defaultButton) {
	BTRC_VIEWS_VOID("dialogSetButtons", "(ILjava/lang/String;Ljava/lang/String;Ljava/lang/String;I)V", (jint)dialogId, btrcViewsOptional(env, primary), btrcViewsOptional(env, secondary), btrcViewsOptional(env, close), (jint)defaultButton);
}

static int androidDialogContent(int dialogId) {
	BTRC_VIEWS_RESULT(jint, CallStaticIntMethod, "dialogHost", "(I)I", 0, (jint)dialogId);
}

static bool androidDialogShow(int dialogId) {
	BTRC_VIEWS_RESULT(bool, CallStaticBooleanMethod, "dialogShow", "(I)Z", false, (jint)dialogId);
}

static void androidDialogClose(int dialogId) {
	BTRC_VIEWS_VOID("dialogClose", "(I)V", (jint)dialogId);
}

/* ---- Tabs ------------------------------------------------------------ */

static int androidTabsCreate(unsigned int id, int style) {
	BTRC_VIEWS_RESULT(jint, CallStaticIntMethod, "tabsCreate", "(II)I", 0, (jint)id, (jint)style);
}

static int androidTabsInsert(int tabsId, int index, int tab, const char* label, const char* symbol, bool closable) {
	BTRC_VIEWS_RESULT(jint, CallStaticIntMethod, "tabsInsert", "(IIILjava/lang/String;Ljava/lang/String;Z)I", 0, (jint)tabsId, (jint)index, (jint)tab, btrcAndroidString(env, label), btrcViewsOptional(env, symbol), (jboolean)closable);
}

static bool androidTabsRemove(int tabsId, int tab) {
	BTRC_VIEWS_CALL(env, "tabsRemove", "(II)V", false);
	(*env)->CallStaticVoidMethod(env, viewsClass, method, (jint)tabsId, (jint)tab);
	BTRC_VIEWS_DONE(env);
	return true;
}

static void androidTabsSelect(int tabsId, int tab) {
	BTRC_VIEWS_VOID("tabsSelect", "(II)V", (jint)tabsId, (jint)tab);
}

static void androidTabsSetLabel(int tabsId, int tab, const char* label) {
	BTRC_VIEWS_VOID("tabsSetLabel", "(IILjava/lang/String;)V", (jint)tabsId, (jint)tab, btrcAndroidString(env, label));
}

static void androidTabsSetAddButton(int tabsId, bool shown) {
	BTRC_VIEWS_VOID("tabsSetAddButton", "(IZ)V", (jint)tabsId, (jboolean)shown);
}

/* ---- Backdrop -------------------------------------------------------- */

static char btrcViewsLimitation[256];

static void androidSetLimitation(const char* text) {
	snprintf(btrcViewsLimitation, sizeof btrcViewsLimitation, "%s", text);
}

static bool androidWindowBackdrop(int windowId, int kind) {
	BTRC_VIEWS_RESULT(bool, CallStaticBooleanMethod, "windowSetBackdrop", "(II)Z", false, (jint)windowId, (jint)kind);
}

static void androidReadLimitation(const char* fallback) {
	BTRC_VIEWS_CALL(env, "backdropLimitation", "()Ljava/lang/String;", );
	jstring why = (*env)->CallStaticObjectMethod(env, viewsClass, method);
	const char* text = why == NULL || btrcAndroidFailed(env) ? NULL : (*env)->GetStringUTFChars(env, why, NULL);
	androidSetLimitation(text == NULL ? fallback : text);
	if (text != NULL) { (*env)->ReleaseStringUTFChars(env, why, text); }
	BTRC_VIEWS_DONE(env);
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

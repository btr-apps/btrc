/* btrc-native-justification: abi — the shim's C contract, which every platform toolkit implements and the BTRC providers bind. */
#ifndef BTRC_SHIM_CONTROLS_H
#define BTRC_SHIM_CONTROLS_H
/* The provider's native controls: GTK widgets the shim owns, placed over a
 * window's content at the frames the provider's own layout computed. BTRC
 * holds each as an opaque handle. What a person does to one arrives as a
 * BTRC_SHIM_EVENT_CONTROL_* event carrying the control's id; no callback
 * enters BTRC. A control that can have the keyboard also reports gaining and
 * losing it (BTRC_SHIM_EVENT_CONTROL_FOCUS_GAINED, _LOST).
 *
 * As in GtkShim.h, every function belongs to the thread that started GTK,
 * and coordinates are the window content's logical points. */
#include "Shim.h"

typedef struct BtrcShimControl BtrcShimControl;
/* The opaque handle of a control. A control a creator returned is destroyed
 * with btrcShimControlDestroy; one a view hands out (a split pane, a dialog's
 * content, a tab's page) belongs to that view. */
typedef BtrcShimControl* BtrcShimControlRef;

/* A control is made with the id its events will carry: the provider's own
 * name for the view it belongs to. */
void btrcShimControlDestroy(BtrcShimControlRef control);
void btrcShimControlSetEnabled(BtrcShimControlRef control, bool enabled);
/* Hover help; an empty text removes it. */
void btrcShimControlSetToolTip(BtrcShimControlRef control, const char* text);
/* Accessibility label spoken by assistive technology; empty clears it. */
void btrcShimControlSetAccessibilityLabel(BtrcShimControlRef control, const char* label);
/* Requests native keyboard focus for the control when placed in an open window. */
void btrcShimControlFocus(BtrcShimControlRef control);
void btrcShimControlSetFont(BtrcShimControlRef control, double size, bool bold);
/* The size the control takes when nothing constrains it. */
int btrcShimControlNaturalWidth(BtrcShimControlRef control);
int btrcShimControlNaturalHeight(BtrcShimControlRef control);
/* Its height when it is `width` wide: what wrapped text needs. */
int btrcShimControlNaturalHeightFor(BtrcShimControlRef control, int width);

/* One placement names, back to front, every control a window shows, each
 * with its frame and the rectangle its ancestors clip it to. A control the
 * placement does not name leaves the window. */
void btrcShimWindowBeginPlacement(BtrcShimWindowRef window);
void btrcShimWindowPlace(BtrcShimWindowRef window, BtrcShimControlRef control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
/* A hole in the placement: a rectangle where the provider's drawn content
 * (a GPU view) shows through every control placed before it, and under
 * every control placed after. */
void btrcShimWindowPlaceHole(BtrcShimWindowRef window, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
void btrcShimWindowEndPlacement(BtrcShimWindowRef window);

/* Draw the window's controls, as GTK draws them, over a picture of its
 * content: `pixels` is `pixelWidth` by `pixelHeight` RGBA, row after row. */
bool btrcShimWindowDrawControls(BtrcShimWindowRef window, unsigned char* pixels, int pixelWidth, int pixelHeight);

/* A push button: BTRC_SHIM_EVENT_CONTROL_ACTIVATED when it is clicked. */
BtrcShimControlRef btrcShimButtonCreate(unsigned int id, const char* title);
void btrcShimButtonSetTitle(BtrcShimControlRef button, const char* title);
void btrcShimButtonSetCentered(BtrcShimControlRef button, bool centered);
/* A symbol beside the title: a square `size` points wide, drawn in the
 * title's colour from the shapes added after Begin, each in points from the
 * square's top left. A stroke of zero fills the shape. */
void btrcShimButtonBeginSymbol(BtrcShimControlRef button, double size);
void btrcShimButtonSymbolLine(BtrcShimControlRef button, double x0, double y0, double x1, double y1, double width);
void btrcShimButtonSymbolTriangle(BtrcShimControlRef button, double x0, double y0, double x1, double y1, double x2, double y2);
void btrcShimButtonSymbolRectangle(BtrcShimControlRef button, double x, double y, double width, double height, double radius, double stroke);
void btrcShimButtonSymbolCircle(BtrcShimControlRef button, double centerX, double centerY, double radius, double stroke);
void btrcShimButtonSetBordered(BtrcShimControlRef button, bool bordered);
void btrcShimButtonSetSelected(BtrcShimControlRef button, bool selected);
/* A transparent button draws nothing and still takes clicks. */
void btrcShimButtonSetTransparent(BtrcShimControlRef button, bool transparent);
/* Semantic button role: 0 default, 1 primary, 2 destructive, 3 subtle. */
void btrcShimButtonSetRole(BtrcShimControlRef button, int role);

/* Text. It takes no input. */
BtrcShimControlRef btrcShimLabelCreate(unsigned int id, const char* text);
void btrcShimLabelSetText(BtrcShimControlRef label, const char* text);
/* Secondary text is dimmer, as the theme has it. */
void btrcShimLabelSetSecondary(BtrcShimControlRef label, bool secondary);
void btrcShimLabelSetCentered(BtrcShimControlRef label, bool centered);
void btrcShimLabelSetWrapping(BtrcShimControlRef label, bool wrapping);
void btrcShimLabelSetMonospacedDigits(BtrcShimControlRef label, bool enabled);
void btrcShimLabelSetColor(BtrcShimControlRef label, bool custom, int red, int green, int blue, int alpha);
/* Horizontal alignment: 0 leading, 1 center, 2 trailing. */
void btrcShimLabelSetAlignment(BtrcShimControlRef label, int alignment);

/* A spinner: work in progress with no known end. It takes no input. */
BtrcShimControlRef btrcShimSpinnerCreate(unsigned int id);
void btrcShimSpinnerSetRunning(BtrcShimControlRef spinner, bool running);
void btrcShimSpinnerSetColor(BtrcShimControlRef spinner, bool custom, int red, int green, int blue, int alpha);

/* A capacity bar from zero to one: green below `warning`, amber from it,
 * red from `critical`. It takes no input. */
BtrcShimControlRef btrcShimLevelCreate(unsigned int id, double warning, double critical);
void btrcShimLevelSetValue(BtrcShimControlRef level, double value);

/* A horizontal slider. It shows the value it is given and never changes it
 * itself: BTRC_SHIM_EVENT_CONTROL_SLIDER_PRESSED and _RELEASED bracket a
 * drag, _CHANGED says how the person asked for another value, and
 * _CANCELLED that Escape gave a drag up. */
BtrcShimControlRef btrcShimSliderCreate(unsigned int id);
void btrcShimSliderSet(BtrcShimControlRef slider, double minimum, double maximum, double step, double value);
void btrcShimSliderSetAccentColor(BtrcShimControlRef slider, bool custom, int red, int green, int blue, int alpha);
void btrcShimSliderSetTrackColor(BtrcShimControlRef slider, bool custom, int red, int green, int blue, int alpha);

/* A select: a button showing one text that opens a list of items. It never
 * changes what it shows itself. BTRC_SHIM_EVENT_CONTROL_SELECT_OPENED says a
 * person opened the list, _CANDIDATE which item a choice would now take,
 * _CHOSEN which item was chosen, and _DISMISSED that the list closed
 * without a choice. Dismiss closes an open list. */
BtrcShimControlRef btrcShimSelectCreate(unsigned int id);
void btrcShimSelectClear(BtrcShimControlRef select);
void btrcShimSelectAppend(BtrcShimControlRef select, const char* title, bool enabled);
/* The item marked in the list (-1 for none), the text on the button, and
 * whether the list can be opened. */
void btrcShimSelectShow(BtrcShimControlRef select, int selected, const char* shown, bool available);
void btrcShimSelectDismiss(BtrcShimControlRef select);
/* Wide enough for the longest item, not only the one shown. */
int btrcShimSelectNaturalWidth(BtrcShimControlRef select);

/* A one-line text field. GTK owns the editing.
 * BTRC_SHIM_EVENT_CONTROL_TEXT_CHANGED carries the text as a person's edit
 * left it, _ACTIVATED says Return was pressed, _ESCAPED that Escape was.
 * Set is the program's own text and is not reported back. */
BtrcShimControlRef btrcShimTextCreate(unsigned int id, const char* text, const char* placeholder);
void btrcShimTextSet(BtrcShimControlRef field, const char* text);
void btrcShimTextSetPlaceholder(BtrcShimControlRef field, const char* placeholder);
/* Horizontal alignment: 0 leading, 1 center, 2 trailing. */
void btrcShimTextSetAlignment(BtrcShimControlRef field, int alignment);
void btrcShimTextSetBorderless(BtrcShimControlRef field, bool borderless);

/* A picture, shown whole and undistorted in whatever frame it is given.
 * `pixels` is `width` by `height` RGBA, copied; NULL shows nothing. It takes
 * no input. */
BtrcShimControlRef btrcShimPictureCreate(unsigned int id);
void btrcShimPictureSet(BtrcShimControlRef picture, const unsigned char* pixels, int width, int height);

/* A fill: one colour (each part 0 to 255) in the control's frame, with
 * rounded corners. It takes no input. */
BtrcShimControlRef btrcShimFillCreate(unsigned int id);
void btrcShimFillSet(BtrcShimControlRef fill, int red, int green, int blue, int alpha, double radius);
void btrcShimFillSetBorder(BtrcShimControlRef fill, int red, int green, int blue, int alpha, double width);

/* A scroll bar for a view the provider scrolls itself. Set says where the
 * view is: `offset` into a document `content` long, of which `viewport`
 * shows. BTRC_SHIM_EVENT_CONTROL_SCROLLBAR_CHANGED says where a person moved
 * it to. */
BtrcShimControlRef btrcShimScrollbarCreate(unsigned int id, bool vertical);
void btrcShimScrollbarSet(BtrcShimControlRef bar, double offset, double viewport, double content);

/* A two-state on/off switch (NSSwitch, UISwitch, GtkSwitch, Android Switch,
 * WinUI ToggleSwitch, or switch-role toggle). User toggles push
 * BTRC_SHIM_EVENT_CONTROL_ACTIVATED with data1 = 1 (on) or 0 (off);
 * programmatic Set updates visual state without queuing an event. */
BtrcShimControlRef btrcShimSwitchCreate(unsigned int id, bool on);
void btrcShimSwitchSet(BtrcShimControlRef control, bool on);

/* Optional sub-rectangle crop for a picture in top-left normalized coordinates
 * [0, 1]. When active is false, full-image presentation is restored. */
void btrcShimPictureSetSourceRect(BtrcShimControlRef picture, bool active, double x, double y, double width, double height);

/* A single-selection segmented control (UISegmentedControl, linked toggle/button
 * group on GTK/Qt/WinUI/Android, or native segmented pill bar on Wayland/Win32).
 * User selection pushes BTRC_SHIM_EVENT_CONTROL_ACTIVATED with data1 = selected
 * zero-based index; programmatic Set/Clear/Append never queue an event. */
BtrcShimControlRef btrcShimSegmentedCreate(unsigned int id);
void btrcShimSegmentedClear(BtrcShimControlRef control);
void btrcShimSegmentedAppend(BtrcShimControlRef control, const char* label, const char* symbol, bool enabled);
void btrcShimSegmentedSetSelected(BtrcShimControlRef control, int index);
void btrcShimSegmentedSetSegmentIcon(BtrcShimControlRef control, int index, const char* symbol);
void btrcShimSegmentedSetSegmentEnabled(BtrcShimControlRef control, int index, bool enabled);
#endif

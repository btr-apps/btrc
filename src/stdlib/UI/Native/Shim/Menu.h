/* btrc-native-justification: abi — the shim's C contract, which every platform toolkit implements and the BTRC providers bind. */
#ifndef BTRC_SHIM_MENU_H
#define BTRC_SHIM_MENU_H
#include "Shim.h"

/* Nodes are in display order, depth first. Their one-based index names the
 * parent of a child; zero is the root. key is KeyChord.keyName (for example
 * "PageDown"), shortcut its display text and modifiers the BtrcShimModifier mask.
 * Each row owns a single allocation beginning at title. The key and
 * shortcut borrow storage within that allocation until dismissal. */
enum { BTRC_MENU_ACTION, BTRC_MENU_SEPARATOR, BTRC_MENU_SUBMENU, BTRC_MENU_STANDARD_EDIT };
typedef struct BtrcShimMenuItem {
    int parent, kind, id;
    bool enabled;
    bool checked;
    char *title, *key, *shortcut;
    unsigned int modifiers;
} BtrcShimMenuItem;

struct BtrcShimMenu {
    int token, count, capacity;
    bool bar;
    struct BtrcShimMenuItem *items;
    void *platform;
};

/* Two-way platform boundary. Present may retain the tree until Dismiss.
 * A bar belongs to the application (window=NULL). Popup coordinates are
 * content points in its window. Queue MENU_CHOSEN with (data1=token,
 * data2=id), followed by MENU_DISMISSED when a popup closes. On Dismiss
 * release all native references to the tree before returning. */
void btrcShimMenuDismiss(BtrcShimMenu *menu);
#endif

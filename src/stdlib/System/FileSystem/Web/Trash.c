/* btrc-native-justification: abi - implements btrcMoveToTrash, the C entry the runtime helper __btrc_trash_move calls for FileSystem.trash on every platform.
 *
 * FileSystem.trash on the Web: a browser has no trash, so every call fails
 * with a reason and leaves the path where it is. */
#include "../Trash.h"

BtrcTrashResult btrcMoveToTrash(const char *path) {
    (void)path;
    BtrcTrashResult result = (BtrcTrashResult)calloc(1, sizeof(*result));
    if (result == NULL) return NULL;
    result->fallback = "a browser has no trash; delete the path instead";
    return result;
}

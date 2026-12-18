/* btrc-native-justification: abi — the GPU driver ABI record BtrcGpuSurfaceSource carries the canvas selector as an untyped pointer that must outlive the caller's string, which safe btrc cannot write. */
#include "WebCanvasSurface.h"

#include <stdlib.h>
#include <string.h>

/* One copy of each distinct selector, kept for the page's lifetime. */
typedef struct WebCanvasSelector {
    struct WebCanvasSelector* next;
} WebCanvasSelector;

static WebCanvasSelector* web_canvas_selectors;

static const char* web_canvas_keep(const char* selector) {
    for (WebCanvasSelector* entry = web_canvas_selectors; entry != NULL; entry = entry->next) {
        const char* text = (const char*)(entry + 1);
        if (strcmp(text, selector) == 0) { return text; }
    }
    size_t length = strlen(selector);
    if (length >= (size_t)-1 - sizeof(WebCanvasSelector)) { return NULL; }
    WebCanvasSelector* entry = (WebCanvasSelector*)malloc(sizeof(WebCanvasSelector) + length + (size_t)1);
    if (entry == NULL) { return NULL; }
    char* text = (char*)(entry + 1);
    memcpy(text, selector, length + (size_t)1);
    entry->next = web_canvas_selectors;
    web_canvas_selectors = entry;
    return text;
}

BtrcGpuSurfaceSource btrcGpuWebCanvasSurfaceSource(const char* selector) {
    BtrcGpuSurfaceSource source;
    memset(&source, 0, sizeof source);
    if (selector == NULL || selector[0] == 0) { return source; }
    source.first = (void*)web_canvas_keep(selector);
    if (source.first != NULL) { source.kind = BTRC_GPU_SURFACE_WEB_CANVAS; }
    return source;
}

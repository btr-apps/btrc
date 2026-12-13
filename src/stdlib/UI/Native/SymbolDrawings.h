#ifndef BTRC_SYMBOL_DRAWINGS_H
#define BTRC_SYMBOL_DRAWINGS_H
/* The bundled symbol drawings of Library.UI.Icons (IconSymbols.btrc), for
 * native views that draw a symbol by name and have no system symbol set an
 * application can read: Android's and the web's composite views. Each is an
 * SVG document on a 24 unit grid that draws in `currentColor`. */

/* The drawing for a symbol's logical name ("search"), its SF Symbols name
 * ("magnifyingglass") or its Material name; null when no symbol has that
 * name. The text is static. */
const char* btrcSymbolDrawing(const char* name);
#endif

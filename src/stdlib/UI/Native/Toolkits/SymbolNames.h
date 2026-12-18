/* btrc-native-justification: abi — shared by the GTK and Qt toolkit modules, which build only native sources. */
#ifndef BTRC_TOOLKIT_SYMBOL_NAMES_H
#define BTRC_TOOLKIT_SYMBOL_NAMES_H
/* BTRC's symbol set (src/stdlib/UI/Icons/IconSymbols.btrc) as the Linux
 * toolkit modules look it up: each glyph by its logical name and its Apple
 * name, with the freedesktop icon names that draw it, best first and
 * separated by spaces. test_native_toolkits.py holds this table to that
 * file. Builds as C11 and C++20. */
#include <string.h>

typedef struct BtrcToolkitSymbol {
	const char* name;
	const char* apple;
	const char* freedesktop;
} BtrcToolkitSymbol;

static const BtrcToolkitSymbol btrcToolkitSymbols[] = {
	{"search", "magnifyingglass", "edit-find system-search"},
	{"close", "xmark", "window-close"},
	{"add", "plus", "list-add"},
	{"remove", "minus", "list-remove"},
	{"check", "checkmark", "object-select emblem-ok"},
	{"play", "play.fill", "media-playback-start"},
	{"pause", "pause.fill", "media-playback-pause"},
	{"stop", "stop.fill", "media-playback-stop"},
	{"record", "record.circle", "media-record"},
	{"chevron-left", "chevron.left", "go-previous"},
	{"chevron-right", "chevron.right", "go-next"},
	{"chevron-up", "chevron.up", "go-up"},
	{"chevron-down", "chevron.down", "go-down"},
	{"folder", "folder", "folder"},
	{"document", "doc", "text-x-generic"},
	{"settings", "gearshape", "preferences-system configure"},
	{"lock", "lock", "changes-prevent system-lock-screen"},
	{"shield", "shield", "security-high"},
	{"globe", "globe", "web-browser applications-internet"},
	{"refresh", "arrow.clockwise", "view-refresh"},
	{"volume", "speaker.wave.2", "audio-volume-high"},
	{"mute", "speaker.slash", "audio-volume-muted"},
	{"sliders", "slider.horizontal.3", "preferences-other"},
	{"sun", "sun.max", "weather-clear"},
	{"moon", "moon", "weather-clear-night"},
	{"info", "info.circle", "dialog-information"},
	{"warning", "exclamationmark.triangle", "dialog-warning"},
	{"error", "xmark.circle", "dialog-error"},
	{"help", "questionmark.circle", "help-browser help-about"},
	{"terminal", "terminal", "utilities-terminal"},
	{"computer", "desktopcomputer", "computer"},
	{"display", "display", "video-display"},
	{"more", "ellipsis", "view-more-horizontal view-more"},
	{"trash", "trash", "edit-delete user-trash"},
	{"undo", "arrow.uturn.backward", "edit-undo"},
	{"redo", "arrow.uturn.forward", "edit-redo"},
	{"share", "square.and.arrow.up", "document-share emblem-shared"},
	{"edit", "pencil", "document-edit"},
	{"home", "house", "go-home"},
	{"star", "star.fill", "starred"},
	{"heart", "heart", "emblem-favorite"},
	{"copy", "doc.on.doc", "edit-copy"},
	{"download", "arrow.down.to.line", "download folder-download"},
	{"upload", "arrow.up.to.line", "upload"},
	{"menu", "line.3.horizontal", "open-menu application-menu"},
	{"filter", "line.3.horizontal.decrease", "view-filter"},
	{"link", "link", "insert-link"},
	{"eye", "eye", "view-visible view-reveal"},
	{"person", "person", "avatar-default user-identity"},
	{"bell", "bell", "notifications preferences-desktop-notification"},
	{"calendar", "calendar", "x-office-calendar"},
	{"clock", "clock", "clock appointment-soon"},
	{"image", "photo", "image-x-generic"},
	{"music", "music.note", "audio-x-generic"},
	{"microphone", "mic", "audio-input-microphone"},
	{"sidebar", "sidebar.left", "sidebar-show sidebar-expand"},
	{"skip-back", "backward.end.fill", "media-skip-backward"},
	{"skip-forward", "forward.end.fill", "media-skip-forward"},
	{"repeat", "repeat", "media-playlist-repeat"},
	{"zoom-in", "plus.magnifyingglass", "zoom-in"},
	{"zoom-out", "minus.magnifyingglass", "zoom-out"},
	{"fullscreen", "arrow.up.left.and.arrow.down.right", "view-fullscreen"},
};

/* The freedesktop names for `symbol`, a logical or an Apple name, or null. */
static inline const char* btrcToolkitSymbolNames(const char* symbol) {
	if (symbol == NULL || symbol[0] == '\0') { return NULL; }
	for (size_t index = 0; index < sizeof btrcToolkitSymbols / sizeof btrcToolkitSymbols[0]; index++) {
		if (strcmp(btrcToolkitSymbols[index].name, symbol) == 0 || strcmp(btrcToolkitSymbols[index].apple, symbol) == 0) { return btrcToolkitSymbols[index].freedesktop; }
	}
	return NULL;
}
#endif

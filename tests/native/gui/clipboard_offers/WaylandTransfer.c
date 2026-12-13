/* Exercise only private socket pairs and a synthetic clipboard. No display,
 * compositor connection or machine clipboard is used by this fixture. */
#include "../../../../src/stdlib/UI/Native/Linux/Wayland/Clipboard.c"

static BtrcWaylandClipboard testClip;

static BtrcWaylandClipboard *currentTestClipboard(void) { return &testClip; }

long long btrcWaylandMilliseconds(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (long long)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static int readBytes(const char *data, int length, int capacity, int expected) {
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair)) { return 0; }
    if (write(pair[1], data, (size_t)length) != length) { return 0; }
    close(pair[1]);
    char output[6] = {0, 0, 0, 0, 0, 91};
    BtrcClipboardRead request = {NULL, pair[0], capacity};
    int copied = btrcClipboardConsume(&request, output, capacity);
    close(pair[0]);
    return copied == expected && output[5] == 91 && (copied <= 0 || !memcmp(data, output, (size_t)copied));
}

int main(void) {
    btrcWaylandSetCurrentClipboardProvider(currentTestClipboard);
    if (!readBytes("", 0, 0, 0)) { return 1; }
    if (!readBytes("a", 1, 0, -1)) { return 2; }
    if (!readBytes("a\0bcd", 5, 5, 5)) { return 3; }
    if (!readBytes("abcdef", 6, 5, -1)) { return 4; }
    testClip.device = 1;
    BtrcClipboardOffer offer = {.mime = "text/plain", .png = true};
    testClip.selection = &offer;
    btrcWaylandClipboardChanged(&testClip);
    long long first = btrcClipboardRevision();
    if (first < 0 || btrcClipboardFormats() != 3) { return 5; }
    testClip.lostFocus = true;
    if (btrcClipboardRevision() >= 0 || btrcClipboardFormats()) { return 6; }
    testClip.lostFocus = false;
    btrcWaylandClipboardChanged(&testClip);
    if (first == btrcClipboardRevision()) { return 7; }
    return 0;
}

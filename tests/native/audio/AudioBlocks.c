#include "AudioBlocks.h"

#include <assert.h>
#include <limits.h>
#include <stdio.h>

static void checkLimits(void) {
    int channels[256];
    float input[1024];
    float dense[513];
    float output[1025];
    for (int i = 0; i < 256; i++) { channels[i] = 256 + i; }
    for (int i = 0; i < 1024; i++) { input[i] = (float)(i + 1); }
    btrcAudioClear(dense, sizeof dense);
    btrcAudioClear(output, sizeof output);
    assert(btrcAudioCopyFrames(input, 1024, dense, 513, 512, channels, 256, 2, 1) == 2);
    assert(btrcAudioCopyFrames(dense, 513, output, 1025, 512, channels, 256, 2, 0) == 2);
    for (int i = 0; i < 1024; i++) {
        assert(output[i] == (i % 512 < 256 ? 0.0f : input[i]));
    }
    assert(dense[512] == 0 && output[1024] == 0);
    /* Bad counts must fail before the first out-of-bounds route read. */
    int one = 0;
    float guard = -4.0f;
    for (int capture = 0; capture <= 1; capture++) {
        assert(btrcAudioCopyFrames(input, 1024, &guard, 1, 1, &one, 2, 1, capture) == 0);
        assert(btrcAudioCopyFrames(input, 1024, output, 1025, 512, channels, 257, 1, capture) == 0);
        assert(btrcAudioCopyFrames(input, 1024, output, 1025, 513, &one, 1, 1, capture) == 0);
        assert(btrcAudioCopyFrames(input, 1024, &guard, 1, INT_MAX, &one, INT_MAX, 1, capture) == 0);
        assert(btrcAudioCopyFrames(input, 1024, &guard, 1, 1, &one, 1, 65537, capture) == 0);
        assert(btrcAudioCopyFrames(input, 1024, &guard, 1, 1, &one, 1, 65536, capture) == 1);
        assert(guard == 1.0f);
        guard = -4.0f;
    }
    assert(btrcAudioCopyFrames(input, 1, &guard, 1, 1, &one, 1, 1, -1) == 0);
    assert(btrcAudioCopyFrames(input, 1, &guard, 1, 1, &one, 1, 1, 2) == 0);
    assert(guard == -4.0f);
}

int main(void) {
    checkLimits();
    const float input[9] = {1, 2, 3, 4, 5, 6, 7, 8, 9};
    const int routes[][3] = {{0, 1, 2}, {1, 2, 0}, {2, 0, 1}, {1, 0, 2}};
    for (int route = 0; route < 4; route++) {
        const int *channels = routes[route];
        int selected = route == 0 ? 3 : 2;
        float dense[10] = {0};
        float output[10] = {0};
        assert(btrcAudioCopyFrames(input, 9, dense, 10, 3, channels, selected, 3, 1) == 3);
        assert(btrcAudioCopyFrames(dense, 10, output, 10, 3, channels, selected, 3, 0) == 3);
        for (int i = 0; i < 3; i++) {
            for (int c = 0; c < selected; c++) {
                int offset = 3 * i + channels[c];
                assert(dense[i * selected + c] == input[offset]);
                assert(output[offset] == input[offset]);
            }
            if (selected == 2) { assert(output[3 * i + channels[2]] == 0); }
        }
        assert(output[9] == 0 && dense[9] == 0);
        btrcAudioClear(dense, sizeof dense);
        btrcAudioClear(output, sizeof output);
        assert(btrcAudioCopyFrames(input, 8, dense, 10, 3, channels, selected, 3, 1) == 2);
        assert(dense[2 * selected] == 0);
        assert(btrcAudioCopyFrames(dense, 10, output, 5, 3, channels, selected, 3, 0) == 1);
        assert(output[3] == 0 && output[4] == 0 && output[5] == 0);
    }
    const int bad[2] = {1, 3};
    float shortBuffer[2] = {11, 12};
    assert(btrcAudioCopyFrames(input, 9, shortBuffer, 2, 3, bad, 2, 1, 1) == 0);
    assert(shortBuffer[0] == 11 && shortBuffer[1] == 12);
    unsigned char odd[5] = {1, 2, 3, 4, 5};
    btrcAudioClear(odd, 3);
    assert(odd[0] == 0 && odd[2] == 0 && odd[3] == 4 && odd[4] == 5);
    puts("PASS");
    return 0;
}

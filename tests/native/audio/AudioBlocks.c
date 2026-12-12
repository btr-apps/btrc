#include "AudioBlocks.h"

#include <assert.h>
#include <stdio.h>

int main(void) {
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

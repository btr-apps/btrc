#ifndef BTRC_WEB_AUDIO_H
#define BTRC_WEB_AUDIO_H

typedef struct BtrcWebAudioSession *BtrcWebAudioSessionRef;

typedef struct BtrcWebAudioPeriod {
    const float *input;
    float *output;
    int frames;
    int inputChannels;
    int outputChannels;
    unsigned flags;
    unsigned long long inputFrame;
    unsigned long long outputFrame;
    unsigned long long hostNanoseconds;
} BtrcWebAudioPeriod;

typedef struct BtrcWebAudioCallback {
    int (*process)(void *context, const BtrcWebAudioPeriod *period);
    void *context;
} BtrcWebAudioCallback;

int btrcWebAudioSampleRate(void);
double btrcWebAudioBaseLatencySeconds(void);
double btrcWebAudioOutputLatencySeconds(void);
int btrcWebAudioInputSupported(void);
void btrcWebAudioTestSetLatency(double baseSeconds, double outputSeconds);
void btrcWebAudioTestResetLatency(void);

int btrcWebAudioOpen(int inputs, int outputs, int rate, int frames, int exclusive,
                     unsigned long long *epoch, BtrcWebAudioSessionRef *session);
int btrcWebAudioSetCallback(BtrcWebAudioSessionRef session, const void *data, unsigned size);
int btrcWebAudioStart(BtrcWebAudioSessionRef session);
int btrcWebAudioStop(BtrcWebAudioSessionRef session);
int btrcWebAudioFault(BtrcWebAudioSessionRef session);
unsigned long long btrcWebAudioEpoch(BtrcWebAudioSessionRef session);
int btrcWebAudioInputLatencyFrames(BtrcWebAudioSessionRef session);
int btrcWebAudioOutputLatencyFrames(BtrcWebAudioSessionRef session);
int btrcWebAudioClose(BtrcWebAudioSessionRef session);

int btrcWebAudioDriveQuantum(BtrcWebAudioSessionRef session, const float *input, float *output,
                             int frames, double currentTimeSeconds, unsigned flags);
const char *btrcWebAudioWorkletSource(void);

#endif

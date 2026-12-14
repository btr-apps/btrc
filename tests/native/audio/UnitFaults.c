/* SDK-shaped fault injection only. Production ownership/render code is BTRC. */
#include "UnitFaults.h"
#include <CoreAudio/HostTime.h>
#include <assert.h>
#include <stdbool.h>
#include <string.h>

static int token, active, failure, property_calls, uninitializations, disposals, registrations, stops, renders;
static int input_channels = 3, output_channels = 3;
static bool initialized, running, input_enabled;
static int input_failure;
static AURenderCallbackStruct callback;
static float output[65536 * 3 + 2];
static UInt64 host;
static AudioUnitRenderActionFlags output_flags;

void unitReset(int requested) {
    assert(active == 0);
    failure = requested;
    input_channels = 3;
    output_channels = 3;
    property_calls = uninitializations = disposals = registrations = stops = renders = 0;
    initialized = running = input_enabled = false;
    memset(&callback, 0, sizeof(callback));
}
void unitConfigureChannels(int in_ch, int out_ch) {
    assert(active == 0 && in_ch >= 0 && in_ch <= 512 && out_ch > 0 && out_ch <= 512);
    input_channels = in_ch;
    output_channels = out_ch;
}
void unitFail(int requested) { failure = requested; }
int pendingSessions(void) { return active; }
void allowSessionCleanup(void) { failure = 0; }
int unitUninitializations(void) { return uninitializations; }
int unitDisposals(void) { return disposals; }
int unitRegistrations(void) { return registrations; }
int unitStops(void) { return stops; }
int unitRenders(void) { return renders; }
static void valid(AudioUnit unit) { assert(active == 1 && unit == (AudioUnit)&token); }
static OSStatus fail(int point) { return failure == point ? kAudioHardwareIllegalOperationError : noErr; }

AudioComponent unitFind(AudioComponent previous, const AudioComponentDescription* description) {
    assert(!previous && description->componentType == kAudioUnitType_Output && description->componentSubType == kAudioUnitSubType_HALOutput);
    return failure == 1 ? NULL : (AudioComponent)&token;
}
OSStatus unitNew(AudioComponent component, AudioComponentInstance* result) {
    assert(component == (AudioComponent)&token && result && active == 0);
    if (failure == 2) { *result = NULL; return kAudioUnitErr_FailedInitialization; }
    active = 1;
    *result = (AudioUnit)&token;
    return failure == 3 ? kAudioUnitErr_FailedInitialization : noErr;
}
OSStatus unitSet(AudioUnit unit, AudioUnitPropertyID property, AudioUnitScope scope, AudioUnitElement element, const void* value, UInt32 size) {
    valid(unit);
    property_calls++;
    if (failure == 100 + property_calls) { return kAudioUnitErr_FormatNotSupported; }
    if (property == kAudioUnitProperty_SetRenderCallback) {
        assert(initialized && !running);
        assert(scope == kAudioUnitScope_Input && element == 0 && size == sizeof(callback));
        callback = *(const AURenderCallbackStruct*)value;
        assert(callback.inputProc && callback.inputProcRefCon);
        registrations++;
    } else if (property == kAudioOutputUnitProperty_EnableIO && scope == kAudioUnitScope_Input) {
        assert(element == 1 && size == sizeof(UInt32));
        input_enabled = *(const UInt32*)value != 0;
    } else if (property == kAudioUnitProperty_StreamFormat) {
        assert(size == sizeof(AudioStreamBasicDescription));
        const AudioStreamBasicDescription* format = value;
        UInt32 expected = (scope == kAudioUnitScope_Output && element == 1) ? (UInt32)input_channels : (UInt32)output_channels;
        assert(format->mSampleRate == 48000.0 && format->mChannelsPerFrame == expected && format->mBytesPerFrame == expected * sizeof(float));
    }
    return noErr;
}
OSStatus unitGet(AudioUnit unit, AudioUnitPropertyID property, AudioUnitScope scope, AudioUnitElement element, void* value, UInt32* size) {
    valid(unit);
    assert(property == kAudioUnitProperty_MaximumFramesPerSlice && scope == kAudioUnitScope_Global && element == 0 && *size == sizeof(UInt32));
    if (failure == 4) { return kAudioUnitErr_FormatNotSupported; }
    *(UInt32*)value = failure == 5 ? 65537 : 65536;
    *size = failure == 6 ? 0 : sizeof(UInt32);
    return noErr;
}
OSStatus unitInitialize(AudioUnit unit) {
    valid(unit);
    assert(!callback.inputProc && !initialized);
    if (failure == 7 || failure == 10) { return kAudioUnitErr_FailedInitialization; }
    initialized = true;
    return noErr;
}
OSStatus unitUninitialize(AudioUnit unit) {
    valid(unit);
    uninitializations++;
    assert(initialized && !running);
    if (fail(9)) { return fail(9); }
    initialized = false;
    return noErr;
}
OSStatus unitDispose(AudioComponentInstance unit) {
    valid(unit);
    disposals++;
    assert(!initialized && !running);
    if (fail(10)) { return fail(10); }
    active = 0;
    memset(&callback, 0, sizeof(callback));
    if (failure == 12) { return kAudioHardwareIllegalOperationError; }
    return noErr;
}
OSStatus unitStart(AudioUnit unit) {
    valid(unit);
    assert(initialized && !running);
    if (fail(8)) { return fail(8); }
    running = true;
    return noErr;
}
OSStatus unitStop(AudioUnit unit) {
    valid(unit);
    assert(initialized);
    stops++;
    if (fail(11)) { return fail(11); }
    running = false;
    /* Successful Stop is the selected entry barrier. Failed Stop deliberately
       keeps delivery possible so tests exercise denied-entry silence. */
    memset(&callback, 0, sizeof(callback));
    return noErr;
}
OSStatus unitRender(AudioUnit unit, AudioUnitRenderActionFlags* flags, const AudioTimeStamp* timestamp, UInt32 bus, UInt32 frames, AudioBufferList* buffers) {
    valid(unit);
    renders++;
    assert(flags && timestamp && bus == 1 && input_enabled && buffers->mNumberBuffers == 1);
    assert(buffers->mBuffers[0].mNumberChannels == (UInt32)input_channels && buffers->mBuffers[0].mDataByteSize == frames * (UInt32)input_channels * sizeof(float));
    float* samples = buffers->mBuffers[0].mData;
    for (UInt32 i = 0; i < frames * (UInt32)input_channels; i++) { samples[i] = (float)i + 0.25f; }
    /* Every fault follows a write. A pre-cleared buffer alone cannot
       protect the receiver from partial data or a silence indication. */
    switch (input_failure) {
        case 1: return kAudioUnitErr_CannotDoInCurrentContext;
        case 2: buffers->mBuffers[0].mDataByteSize--; break;
        case 3: buffers->mBuffers[0].mNumberChannels = 2; break;
        case 4: buffers->mBuffers[0].mData = samples + 1; break;
        case 5: buffers->mNumberBuffers = 0; break;
        case 6: *flags |= kAudioUnitRenderAction_OutputIsSilence; break;
        case 7: buffers->mBuffers[0].mDataByteSize++; break;
        default: break;
    }
    return noErr;
}
void unitDeliver(int frames, int timestamps, int fail_input) {
    assert(active && frames > 0 && frames <= 65536 && frames * output_channels <= 65536 * 3);
    input_failure = fail_input;
    int total = frames * output_channels;
    for (int i = 0; i < total + 2; i++) { output[i] = -12345.0f; }
    AudioBufferList buffers = {1, {{(UInt32)output_channels, (UInt32)((size_t)total * sizeof(float)), output + 1}}};
    AudioTimeStamp timestamp = {0};
    timestamp.mSampleTime = 12000.0 + (timestamps > 1 ? (double)(timestamps - 1) * frames : 0.0);
    timestamp.mHostTime = AudioGetCurrentHostTime();
    timestamp.mFlags = timestamps ? kAudioTimeStampSampleTimeValid | kAudioTimeStampHostTimeValid : 0;
    host = timestamps ? AudioConvertHostTimeToNanos(timestamp.mHostTime) : 0;
    output_flags = 0;
    if (callback.inputProc) {
        assert(callback.inputProc(callback.inputProcRefCon, &output_flags, &timestamp, 0, (UInt32)frames, &buffers) == noErr);
    } else {
        memset(buffers.mBuffers[0].mData, 0, buffers.mBuffers[0].mDataByteSize);
        output_flags = kAudioUnitRenderAction_OutputIsSilence;
    }
    assert(output[0] == -12345.0f && output[total + 1] == -12345.0f);
}
float unitOutput(int sample) { assert(sample >= 0 && sample < 65536 * 3); return output[sample + 1]; }
unsigned long long unitHost(void) { return host; }
unsigned int unitProbeFlags(void) { return output_flags; }

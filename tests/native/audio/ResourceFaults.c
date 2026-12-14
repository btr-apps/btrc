#include "ResourceFaults.h"
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <string.h>
#include <unistd.h>

static int scenario, writes, aggregates;
static pid_t hog = -1;
static pid_t output_hog = -1;
static Float64 rate = 48000.0;
static UInt32 frames = 128;
static Float64 output_rate = 48000.0;
static UInt32 output_frames = 512;
static Float64 agg_rate = 48000.0;
static UInt32 agg_frames = 512;
static bool agg_destroyed = false;
static int destroyed_agg_reads = 0;
static int in_in_ch = 8, in_out_ch = 8, out_in_ch = 0, out_out_ch = 2, agg_in_ch = 8, agg_out_ch = 10;
static Float64 pending_rate;
static UInt32 pending_frames;
static int rate_delay, frame_delay;

void resourceScenario(int value) { scenario = value; }
int resourceWrites(void) { return writes; }
int resourceAggregates(void) { return aggregates; }
int resourceOriginal(void) { return rate == 48000.0 && frames == 128; }
int resourceOutputOriginal(void) { return output_rate == 48000.0 && output_frames == 512; }
int resourceDestroyedAggregateReads(void) { return destroyed_agg_reads; }
void resourceExternalChange(void) { rate = 96000.0; frames = 512; }
void resourceReleasePending(void) { rate_delay = 1; frame_delay = 1; }
void resourceSetCrossDeviceChannels(int in_in, int in_out, int out_in, int out_out, int agg_in, int agg_out) {
    in_in_ch = in_in;
    in_out_ch = in_out;
    out_in_ch = out_in;
    out_out_ch = out_out;
    agg_in_ch = agg_in;
    agg_out_ch = agg_out;
    destroyed_agg_reads = 0;
}

static OSStatus copy_value(const void* source, UInt32 length, UInt32* capacity, void* output) {
    assert(*capacity >= length);
    memcpy(output, source, length);
    *capacity = length;
    return noErr;
}

static int device_channels(AudioObjectID object, AudioObjectPropertyScope scope) {
    bool is_input = scope == kAudioDevicePropertyScopeInput;
    if (object == 11) { return is_input ? in_in_ch : in_out_ch; }
    if (object == 22) { return is_input ? out_in_ch : out_out_ch; }
    if (object == 42) { return is_input ? agg_in_ch : agg_out_ch; }
    return -1;
}

OSStatus resourceReadSize(AudioObjectID object, const AudioObjectPropertyAddress* address, UInt32 qualifier_size, const void* qualifier, UInt32* size) {
    (void)qualifier_size; (void)qualifier;
    assert(object == 11 || object == 22 || object == 42);
    if (object == 42 && agg_destroyed) {
        destroyed_agg_reads++;
        return kAudioHardwareUnknownPropertyError;
    }
    if (address->mSelector == kAudioDevicePropertyStreamConfiguration) {
        int ch = device_channels(object, address->mScope);
        assert(ch >= 0);
        *size = (UInt32)(offsetof(AudioBufferList, mBuffers) + (ch > 0 ? sizeof(AudioBuffer) : 0));
        return noErr;
    }
    return kAudioHardwareUnknownPropertyError;
}

static OSStatus copy_stream_config(AudioObjectID object, AudioObjectPropertyScope scope, UInt32* size, void* output) {
    int ch = device_channels(object, scope);
    assert(ch >= 0);
    UInt32 needed = (UInt32)(offsetof(AudioBufferList, mBuffers) + (ch > 0 ? sizeof(AudioBuffer) : 0));
    assert(*size >= needed);
    memset(output, 0, needed);
    AudioBufferList* list = output;
    list->mNumberBuffers = ch > 0 ? 1u : 0u;
    if (ch > 0) {
        AudioBuffer buffer = {(UInt32)ch, 0, NULL};
        memcpy((unsigned char*)output + offsetof(AudioBufferList, mBuffers), &buffer, sizeof(buffer));
    }
    *size = needed;
    return noErr;
}

OSStatus resourceRead(AudioObjectID object, const AudioObjectPropertyAddress* address, UInt32 qualifier_size, const void* qualifier, UInt32* size, void* output) {
    (void)qualifier_size; (void)qualifier;
    assert(object == 11 || object == 22 || object == 42);
    if (object == 42) {
        if (address->mSelector == kAudioDevicePropertyDeviceUID) {
            CFStringRef value = CFStringCreateWithCString(NULL, "org.btrc.private.coreaudio.test", kCFStringEncodingUTF8);
            assert(value);
            return copy_value(&value, (UInt32)sizeof(value), size, output);
        }
        if (agg_destroyed) {
            /* Simulates CoreAudio's async HAL teardown where cached UID still reads OK
             * while property reads on the destroyed aggregate fail with 'who?'. */
            destroyed_agg_reads++;
            return kAudioHardwareUnknownPropertyError;
        }
        switch (address->mSelector) {
            case kAudioDevicePropertyStreamConfiguration: return copy_stream_config(object, address->mScope, size, output);
            case kAudioDevicePropertyNominalSampleRate: return copy_value(&agg_rate, (UInt32)sizeof(agg_rate), size, output);
            case kAudioDevicePropertyBufferFrameSize: return copy_value(&agg_frames, (UInt32)sizeof(agg_frames), size, output);
            default: return kAudioHardwareUnknownPropertyError;
        }
    }
    if (object == 22) {
        switch (address->mSelector) {
            case kAudioDevicePropertyHogMode: return copy_value(&output_hog, (UInt32)sizeof(output_hog), size, output);
            case kAudioDevicePropertyDeviceUID: {
                CFStringRef value = CFStringCreateWithCString(NULL, "device-b", kCFStringEncodingUTF8);
                assert(value);
                return copy_value(&value, (UInt32)sizeof(value), size, output);
            }
            case kAudioDevicePropertyStreamConfiguration: return copy_stream_config(object, address->mScope, size, output);
            case kAudioDevicePropertyNominalSampleRate: return copy_value(&output_rate, (UInt32)sizeof(output_rate), size, output);
            case kAudioDevicePropertyBufferFrameSize: return copy_value(&output_frames, (UInt32)sizeof(output_frames), size, output);
            default: return kAudioHardwareUnknownPropertyError;
        }
    }
    if (scenario == 5) { return kAudioHardwareBadDeviceError; }
    if (scenario == 14) { return kAudioHardwareBadObjectError; }
    switch (address->mSelector) {
        case kAudioDevicePropertyHogMode: return copy_value(&hog, (UInt32)sizeof(hog), size, output);
        case kAudioDevicePropertyDeviceUID: {
            CFStringRef value = CFStringCreateWithCString(NULL, scenario == 6 ? "replaced" : "device-a", kCFStringEncodingUTF8);
            assert(value);
            return copy_value(&value, (UInt32)sizeof(value), size, output);
        }
        case kAudioDevicePropertyStreamConfiguration: return copy_stream_config(object, address->mScope, size, output);
        case kAudioDevicePropertyNominalSampleRate:
            if (scenario == 15) { return kAudioHardwareBadObjectError; }
            if (pending_rate && rate_delay > 0 && --rate_delay == 0) { rate = pending_rate; pending_rate = 0.0; }
            return copy_value(&rate, (UInt32)sizeof(rate), size, output);
        case kAudioDevicePropertyBufferFrameSize:
            if (pending_frames && frame_delay > 0 && --frame_delay == 0) { frames = pending_frames; pending_frames = 0; }
            return copy_value(&frames, (UInt32)sizeof(frames), size, output);
        default: return kAudioHardwareUnknownPropertyError;
    }
}

OSStatus resourceWrite(AudioObjectID object, const AudioObjectPropertyAddress* address, UInt32 qualifier_size, const void* qualifier, UInt32 size, const void* value) {
    (void)qualifier_size; (void)qualifier;
    assert((object == 11 || object == 22 || object == 42) && address->mScope == kAudioObjectPropertyScopeGlobal);
    writes++;
    if (object == 42) {
        if (agg_destroyed) {
            destroyed_agg_reads++;
            return kAudioHardwareUnknownPropertyError;
        }
        if (address->mSelector == kAudioDevicePropertyNominalSampleRate) {
            assert(size == sizeof(agg_rate));
            memcpy(&agg_rate, value, size);
            return noErr;
        }
        assert(address->mSelector == kAudioDevicePropertyBufferFrameSize && size == sizeof(agg_frames));
        memcpy(&agg_frames, value, size);
        return noErr;
    }
    if (object == 22) {
        if (address->mSelector == kAudioDevicePropertyHogMode) {
            output_hog = output_hog == -1 ? getpid() : -1;
            memcpy((void *)value, &output_hog, sizeof(output_hog));
            return noErr;
        }
        if (address->mSelector == kAudioDevicePropertyNominalSampleRate) {
            assert(size == sizeof(output_rate));
            memcpy(&output_rate, value, size);
            return noErr;
        }
        assert(address->mSelector == kAudioDevicePropertyBufferFrameSize && size == sizeof(output_frames));
        memcpy(&output_frames, value, size);
        return noErr;
    }
    if (address->mSelector == kAudioDevicePropertyHogMode) {
        hog = hog == -1 ? getpid() : -1;
        memcpy((void *)value, &hog, sizeof(hog));
        return noErr;
    }
    if (address->mSelector == kAudioDevicePropertyNominalSampleRate) {
        assert(size == sizeof(rate));
        if (scenario == 1) { return kAudioDevicePermissionsError; }
        if (((scenario == 10 || scenario == 11) && *(const Float64*)value != 48000.0) || ((scenario == 12 || scenario == 13) && *(const Float64*)value == 48000.0)) {
            pending_rate = *(const Float64*)value;
            rate_delay = scenario == 10 || scenario == 13 ? 3 : -1;
            return noErr;
        }
        memcpy(&rate, value, size);
        return noErr;
    }
    assert(address->mSelector == kAudioDevicePropertyBufferFrameSize && size == sizeof(frames));
    if (((scenario == 10 || scenario == 11) && *(const UInt32*)value != 128) || ((scenario == 12 || scenario == 13) && *(const UInt32*)value == 128)) {
        pending_frames = *(const UInt32*)value;
        frame_delay = scenario == 10 || scenario == 13 ? 3 : -1;
        return noErr;
    }
    if (scenario == 3 && *(const UInt32*)value == 128) {
        scenario = 0;
        return kAudioHardwareIllegalOperationError;
    }
    memcpy(&frames, value, size);
    if (scenario == 2) {
        scenario = 0;
        return kAudioHardwareIllegalOperationError;
    }
    return noErr;
}

static void assert_number(CFDictionaryRef dictionary, CFStringRef key, int expected) {
    CFNumberRef number = CFDictionaryGetValue(dictionary, key);
    int value = -1;
    assert(number && CFNumberGetValue(number, kCFNumberIntType, &value) && value == expected);
}

OSStatus resourceCreate(CFDictionaryRef description, AudioObjectID* output) {
    assert(description && output && *output == kAudioObjectUnknown);
    CFArrayRef devices = CFDictionaryGetValue(description, CFSTR(kAudioAggregateDeviceSubDeviceListKey));
    assert(devices && CFArrayGetCount(devices) == 2);
    CFDictionaryRef input = CFArrayGetValueAtIndex(devices, 0);
    CFDictionaryRef destination = CFArrayGetValueAtIndex(devices, 1);
    assert(CFEqual(CFDictionaryGetValue(input, CFSTR(kAudioSubDeviceUIDKey)), CFSTR("device-a")));
    assert(CFEqual(CFDictionaryGetValue(destination, CFSTR(kAudioSubDeviceUIDKey)), CFSTR("device-b")));
    assert_number(input, CFSTR(kAudioSubDeviceDriftCompensationKey), 1);
    assert_number(destination, CFSTR(kAudioSubDeviceDriftCompensationKey), 0);
    assert_number(description, CFSTR(kAudioAggregateDeviceIsPrivateKey), 1);
    assert_number(description, CFSTR(kAudioAggregateDeviceIsStackedKey), 0);
    assert(CFEqual(CFDictionaryGetValue(description, CFSTR(kAudioAggregateDeviceMainSubDeviceKey)), CFSTR("device-b")));
    CFStringRef uid = CFDictionaryGetValue(description, CFSTR(kAudioAggregateDeviceUIDKey));
    assert(uid && CFStringHasPrefix(uid, CFSTR("org.btrc.private.coreaudio.")));
    assert(aggregates == 0);
    aggregates++;
    agg_rate = 48000.0;
    agg_frames = 512;
    agg_destroyed = false;
    *output = 42;
    return scenario == 9 ? kAudioHardwareIllegalOperationError : noErr;
}

OSStatus resourceDestroy(AudioObjectID object) {
    assert(object == 42 && aggregates == 1);
    if (scenario == 8) { scenario = 0; return kAudioHardwareIllegalOperationError; }
    aggregates--;
    agg_destroyed = true;
    return noErr;
}

#import <AVFAudio/AVFAudio.h>
#import <AudioToolbox/AudioToolbox.h>
#import <mach/mach_time.h>
#include "../Native/DevicePrivate.h"
#include <stdbool.h>

static atomic_flag sessionLease = ATOMIC_FLAG_INIT;

/* Notifications can already be delivering when removeObserver returns. The
   observer has its own storage and never borrows the stream or the AudioUnit. */
@interface BtrcAudioRouteObserver : NSObject {
  @public
    atomic_int fault;
}
@property(copy, nonatomic) NSString *input;
@property(copy, nonatomic) NSString *output;
- (void)routeChanged:(NSNotification *)note;
- (void)interrupted:(NSNotification *)note;
- (void)mediaLost:(NSNotification *)note;
@end
static int sessionError(NSError *error) {
    switch (error.code) {
    case AVAudioSessionErrorCodeInsufficientPriority:
    case AVAudioSessionErrorCodeIsBusy:
        return AudioBusy;
    case AVAudioSessionErrorCodeCannotStartRecording:
        return AudioDenied;
    case AVAudioSessionErrorCodeBadParam:
        return AudioFormat;
    default:
        return AudioUnavailable;
    }
}

static int rioRows(BtrcAudioInventory inventory) { return inventory->count; }
static BtrcAudioDeviceRow *rioRow(BtrcAudioInventory inventory, int index) { return &inventory->rows[index]; }
static bool rioAcquire(void) { return !atomic_flag_test_and_set(&sessionLease); }
static void rioRelinquish(void) { atomic_flag_clear(&sessionLease); }
static bool rioGranted(void) {
    return AVAudioApplication.sharedInstance.recordPermission == AVAudioApplicationRecordPermissionGranted;
}
struct RioSettings;
static void rioSave(AVAudioSession *, struct RioSettings *);
static void rioRelease(struct RioSettings *);
static bool rioRecordCategory(const struct RioSettings *);
static int rioRestoreCategory(AVAudioSession *, const struct RioSettings *);
static int rioCategory(AVAudioSession *s, bool record, bool speaker) {
    NSError *error = nil;
    AVAudioSessionCategory category = record ? AVAudioSessionCategoryPlayAndRecord : AVAudioSessionCategoryPlayback;
    AVAudioSessionCategoryOptions options = speaker ? AVAudioSessionCategoryOptionDefaultToSpeaker : 0;
    return [s setCategory:category mode:AVAudioSessionModeDefault options:options error:&error]
               ? AudioOK : sessionError(error);
}
static int rioPreferRate(AVAudioSession *s, double rate) {
    NSError *error = nil;
    return [s setPreferredSampleRate:rate error:&error] ? AudioOK : sessionError(error);
}
static int rioPreferDuration(AVAudioSession *s, double duration) {
    NSError *error = nil;
    return [s setPreferredIOBufferDuration:duration error:&error] ? AudioOK : sessionError(error);
}
static int rioPreferInput(AVAudioSession *s, AVAudioSessionPortDescription *port) {
    NSError *error = nil;
    return [s setPreferredInput:port error:&error] ? AudioOK : sessionError(error);
}
static int rioActivate(AVAudioSession *s) {
    NSError *error = nil;
    return [s setActive:YES error:&error] ? AudioOK : sessionError(error);
}
static bool rioDeactivate(AVAudioSession *s) {
    return [s setActive:NO withOptions:AVAudioSessionSetActiveOptionNotifyOthersOnDeactivation error:NULL];
}
static void *rioRoute(AVAudioSession *s) { return [[s.currentRoute retain] autorelease]; }
static void *rioPorts(AVAudioSessionRouteDescription *route, bool input) {
    return input ? route.inputs : route.outputs;
}
static void *rioAvailable(AVAudioSession *s) { return s.availableInputs; }
static int rioCount(NSArray *ports) { return (int)ports.count; }
static void *rioPort(NSArray *ports, int index) { return [ports objectAtIndex:(NSUInteger)index]; }
static void *rioUid(AVAudioSessionPortDescription *port) { return port.UID; }
static bool rioMatches(AVAudioSessionPortDescription *port, NSString *uid) { return [port.UID isEqualToString:uid]; }
static bool rioSpeaker(AVAudioSessionPortDescription *port) {
    return [port.portType isEqualToString:AVAudioSessionPortBuiltInSpeaker];
}
static const char *rioText(AVAudioSessionPortDescription *port, bool name) {
    return name ? port.portName.UTF8String : port.UID.UTF8String;
}
static int rioPortChannels(AVAudioSessionPortDescription *port) { return (int)port.channels.count; }
static int rioChannels(AVAudioSession *s, bool input) {
    return (int)(input ? s.inputNumberOfChannels : s.outputNumberOfChannels);
}
static double rioRate(AVAudioSession *s) { return s.sampleRate; }
static double rioDuration(AVAudioSession *s) { return s.IOBufferDuration; }
static double rioLatency(AVAudioSession *s, bool input) { return input ? s.inputLatency : s.outputLatency; }
static void rioReportTiming(BtrcAudioSession owner, int input, int output, int safety) {
    owner->inputLatencyFrames = input;
    owner->outputLatencyFrames = output;
    owner->safetyOffsetFrames = safety;
}

static bool rioCreate(void **result) {
    AudioComponentDescription desc = {kAudioUnitType_Output, kAudioUnitSubType_RemoteIO,
                                      kAudioUnitManufacturer_Apple, 0, 0};
    AudioComponent component = AudioComponentFindNext(NULL, &desc);
    AudioUnit unit = NULL;
    if (!component || AudioComponentInstanceNew(component, &unit) != noErr) return false;
    *result = unit;
    return true;
}
static bool rioEnable(AudioUnit unit, bool input) {
    UInt32 enabled = input;
    return AudioUnitSetProperty(unit, kAudioOutputUnitProperty_EnableIO, kAudioUnitScope_Input, 1,
                                &enabled, sizeof(enabled)) == noErr;
}
static bool rioSetFormat(AudioUnit unit, bool input, int rate, int channels) {
    UInt32 bytes = (UInt32)channels * sizeof(float);
    AudioStreamBasicDescription format = {
        rate, kAudioFormatLinearPCM, kAudioFormatFlagsNativeFloatPacked, bytes, 1, bytes, (UInt32)channels, 32, 0};
    return AudioUnitSetProperty(unit, kAudioUnitProperty_StreamFormat, input ? kAudioUnitScope_Output : kAudioUnitScope_Input,
                                input ? 1 : 0, &format, sizeof(format)) == noErr;
}
static bool rioMaximum(AudioUnit unit, unsigned *maximum) {
    UInt32 bytes = sizeof(*maximum);
    return AudioUnitGetProperty(unit, kAudioUnitProperty_MaximumFramesPerSlice, kAudioUnitScope_Global,
                                0, maximum, &bytes) == noErr;
}
static bool rioTimebase(uint32_t *numer, uint32_t *denom) {
    mach_timebase_info_data_t timebase;
    if (mach_timebase_info(&timebase)) return false;
    *numer = timebase.numer;
    *denom = timebase.denom;
    return true;
}
static OSStatus render(void *, AudioUnitRenderActionFlags *, const AudioTimeStamp *, UInt32, UInt32, AudioBufferList *);
static bool rioInitialize(AudioUnit unit, void *owner) {
    AURenderCallbackStruct callback = {render, owner};
    return AudioUnitSetProperty(unit, kAudioUnitProperty_SetRenderCallback, kAudioUnitScope_Input, 0,
                                &callback, sizeof(callback)) == noErr && AudioUnitInitialize(unit) == noErr;
}
static bool rioBegin(AudioUnit unit) { return AudioOutputUnitStart(unit) == noErr; }
static bool rioEnd(AudioUnit unit) { return AudioOutputUnitStop(unit) == noErr; }
static bool rioUninitialize(AudioUnit unit) { return AudioUnitUninitialize(unit) == noErr; }
static bool rioDispose(AudioUnit unit) { return AudioComponentInstanceDispose(unit) == noErr; }

static void *rioObserve(AVAudioSession *session, NSString *input, NSString *output) {
    BtrcAudioRouteObserver *observer = [BtrcAudioRouteObserver new];
    if (!observer) return NULL;
    atomic_init(&observer->fault, 0);
    observer.input = input;
    observer.output = output;
    NSNotificationCenter *center = NSNotificationCenter.defaultCenter;
    [center addObserver:observer selector:@selector(routeChanged:) name:AVAudioSessionRouteChangeNotification object:session];
    [center addObserver:observer selector:@selector(interrupted:) name:AVAudioSessionInterruptionNotification object:session];
    [center addObserver:observer selector:@selector(mediaLost:) name:AVAudioSessionMediaServicesWereLostNotification object:session];
    return observer;
}
static void rioUnobserve(BtrcAudioRouteObserver *observer) {
    [NSNotificationCenter.defaultCenter removeObserver:observer];
    [observer release];
}
static int rioFault(BtrcAudioRouteObserver *observer) { return atomic_load(&observer->fault); }
static void rioFail(BtrcAudioSession owner, int fault) { atomic_store(&owner->fault, fault); }

static unsigned rioBuffers(AudioBufferList *list) { return list->mNumberBuffers; }
static unsigned rioBufferChannels(AudioBufferList *list) { return list->mBuffers[0].mNumberChannels; }
static unsigned rioBytes(AudioBufferList *list, unsigned index) { return list->mBuffers[index].mDataByteSize; }
static void *rioData(AudioBufferList *list, unsigned index) { return list->mBuffers[index].mData; }
static void rioSilence(AudioUnitRenderActionFlags *flags) { *flags |= kAudioUnitRenderAction_OutputIsSilence; }
static double rioSample(const AudioTimeStamp *time) {
    return time && (time->mFlags & kAudioTimeStampSampleTimeValid) ? time->mSampleTime : -1.0;
}
static uint64_t rioHost(const AudioTimeStamp *time) {
    return time && (time->mFlags & kAudioTimeStampHostTimeValid) ? time->mHostTime : mach_absolute_time();
}
static bool rioCapture(AudioUnit unit, const AudioTimeStamp *time, unsigned frames, unsigned channels,
                       float *target, unsigned bytes) {
    AudioUnitRenderActionFlags action = 0;
    AudioBufferList input = {1, {{channels, bytes, target}}};
    return AudioUnitRender(unit, &action, time, 1, frames, &input) == noErr &&
           input.mBuffers[0].mData == target && input.mBuffers[0].mDataByteSize >= bytes;
}
static void rioSubmit(BtrcAudioSession owner, const float *input, float *output, int frames, unsigned gaps,
                      unsigned long long position, unsigned long long host) {
    BtrcAudioPeriod period = {input, output, frames, owner->inputs, owner->outputs, gaps, position, position, host};
    btrcAudioRender(owner, &period);
}

#include "RemoteIOPolicy.generated.h"

_Static_assert((int)RIO_OK == AudioOK && (int)RIO_MISSING == AudioMissing && (int)RIO_FORMAT == AudioFormat &&
               (int)RIO_DENIED == AudioDenied && (int)RIO_UNAVAILABLE == AudioUnavailable &&
               (int)RIO_WRONG_STATE == AudioWrongState && (int)RIO_BUSY == AudioBusy &&
               (int)RIO_FAILED == AudioFailed && (int)RIO_INDETERMINATE == AudioIndeterminate &&
               (int)RIO_INPUT_GAP == AudioInputGap && (int)RIO_OUTPUT_GAP == AudioOutputGap, "RemoteIO status ABI");

static void rioSave(AVAudioSession *s, RioSettings *settings) {
    settings->category = [s.category copy];
    settings->mode = [s.mode copy];
    settings->preferredInput = [s.preferredInput retain];
    settings->options = s.categoryOptions;
    settings->rate = s.preferredSampleRate;
    settings->duration = s.preferredIOBufferDuration;
}
static void rioRelease(RioSettings *settings) {
    [(NSString *)settings->category release];
    [(NSString *)settings->mode release];
    [(AVAudioSessionPortDescription *)settings->preferredInput release];
}
static bool rioRecordCategory(const RioSettings *settings) {
    NSString *category = settings->category;
    return [category isEqualToString:AVAudioSessionCategoryPlayAndRecord] ||
           [category isEqualToString:AVAudioSessionCategoryRecord] ||
           [category isEqualToString:AVAudioSessionCategoryMultiRoute];
}
static int rioRestoreCategory(AVAudioSession *s, const RioSettings *settings) {
    NSError *error = nil;
    return [s setCategory:settings->category mode:settings->mode
                  options:(AVAudioSessionCategoryOptions)settings->options error:&error]
               ? AudioOK : sessionError(error);
}

@implementation BtrcAudioRouteObserver
- (void)routeChanged:(NSNotification *)note {
    AVAudioSession *session = note.object;
    if (rioRouteChanged(session.currentRoute, self.input, self.output)) atomic_store(&fault, AudioMissing);
}
- (void)interrupted:(NSNotification *)note {
    if ([note.userInfo[AVAudioSessionInterruptionTypeKey] unsignedIntegerValue] == AVAudioSessionInterruptionTypeBegan)
        atomic_store(&fault, AudioUnavailable);
}
- (void)mediaLost:(NSNotification *)note {
    (void)note;
    atomic_store(&fault, AudioUnavailable);
}
- (void)dealloc {
    [_input release];
    [_output release];
    [super dealloc];
}
@end

static OSStatus render(void *context, AudioUnitRenderActionFlags *flags, const AudioTimeStamp *time, UInt32 bus,
                       UInt32 frames, AudioBufferList *output) {
    (void)bus;
    rioRender(((BtrcAudioSession)context)->platform, flags, time, frames, output);
    return noErr;
}
int btrcPlatformAudioEnumerate(BtrcAudioInventory devices) {
    @autoreleasepool {
        return rioEnumerate(AVAudioSession.sharedInstance, devices);
    }
}
int btrcPlatformAudioOpen(BtrcAudioSession stream, const char *inputId, const char *outputId, int exclusive) {
    @autoreleasepool {
        return rioOpen(&stream->platform, stream, AVAudioSession.sharedInstance,
                       [NSString stringWithUTF8String:inputId], [NSString stringWithUTF8String:outputId],
                       stream->inputs, stream->outputs, stream->rate, stream->frames, exclusive != 0);
    }
}
int btrcPlatformAudioStart(BtrcAudioSession stream) { return rioStart(stream->platform); }
int btrcPlatformAudioStop(BtrcAudioSession stream) { return rioStop(stream->platform); }
int btrcPlatformAudioClose(BtrcAudioSession stream) {
    @autoreleasepool {
        return rioClose(AVAudioSession.sharedInstance, &stream->platform);
    }
}

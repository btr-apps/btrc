// What `Library.Audio.Devices` calls in a browser: a part of Web Audio, Media Capture and Streams, Permissions and HTML, in their own
// names. `Page` has what every script sees without naming an object. The jobs of a program with a page run on the page's thread too, so
// nothing here says that it belongs to the window's functions.

callback PageListener = undefined (PageNews event);
callback PromiseCallback = undefined (Result value);

namespace Page {
  readonly attribute PageScope globalThis;
  readonly attribute PageNavigator navigator;
  long setInterval(PageListener callback, long milliseconds);
  undefined clearInterval(long id);
};

interface PageScope {
  undefined addEventListener(DOMString type, PageListener callback, boolean capture);
};

// Whether an object has something, and how one is made whose class a binding can't name.
namespace Reflect {
  boolean has(PageScope target, DOMString name);
  PageClass get(PageScope target, DOMString name);
  SoundMessage construct(PageClass made, SoundParts parts);
};

interface PageClass {
  readonly attribute PageScope prototype;
};

// Makes a list or the options of a call from their text.
namespace JSON {
  PageOptions parse(DOMString text);
};

interface Array {
  static SoundParts of(Float32Array samples);
};

interface Blob {
  constructor(PageOptions parts, PageOptions options);
};

interface URL {
  static DOMString createObjectURL(Blob blob);
};

// A result that comes later: `Promise` in the standards, whose binding would wait for it.
interface Promised {
  Promised catch(PromiseCallback failed);
  Promised then(PromiseCallback done);
};

// What such a result is: an error, which has a name, the state of a permission, a list of devices or tracks, or the sound of a microphone.
interface Result {
  DOMString toString();
  readonly attribute DOMString? name;
  readonly attribute DOMString? state;
  PageItem? at(long index);
  Result getTracks();
  undefined addEventListener(DOMString type, PageListener callback, boolean capture);
};

// A device or a track.
interface PageItem {
  readonly attribute DOMString? deviceId;
  readonly attribute DOMString? kind;
  readonly attribute DOMString? label;
  undefined stop();
};

interface PageNavigator {
  readonly attribute MediaDevices? mediaDevices;
  readonly attribute Permissions? permissions;
  readonly attribute UserActivation? userActivation;
};

interface MediaDevices {
  Promised enumerateDevices();
  Promised getUserMedia(PageOptions wanted);
  undefined addEventListener(DOMString type, PageListener callback, boolean capture);
};

interface Permissions {
  Promised query(PageOptions wanted);
};

interface UserActivation {
  readonly attribute boolean hasBeenActive;
};

interface AudioContext {
  constructor(PageOptions options);
  readonly attribute double sampleRate;
  readonly attribute double baseLatency;
  readonly attribute double outputLatency;
  readonly attribute DOMString state;
  readonly attribute AudioDestinationNode destination;
  readonly attribute AudioWorklet audioWorklet;
  Promised resume();
  Promised suspend();
  Promised close();
  AudioTimestamp getOutputTimestamp();
  MediaStreamAudioSourceNode createMediaStreamSource(Result stream);
  undefined addEventListener(DOMString type, PageListener callback, boolean capture);
};

interface AudioTimestamp {
  readonly attribute double contextTime;
  readonly attribute double performanceTime;
};

interface AudioDestinationNode {
  readonly attribute unsigned long maxChannelCount;
  attribute unsigned long channelCount;
};

interface AudioWorklet {
  Promised addModule(DOMString url);
};

interface AudioWorkletNode {
  constructor(AudioContext context, DOMString name, PageOptions options);
  readonly attribute MessagePort port;
  undefined connect(AudioDestinationNode to);
  undefined disconnect();
};

interface MediaStreamAudioSourceNode {
  undefined connect(AudioWorkletNode to);
  undefined disconnect();
};

interface MessagePort {
  undefined start();
  undefined addEventListener(DOMString type, PageListener callback, boolean capture);
  undefined postMessage(SoundMessage message);
};

// An event, of which only a message is read. A browser gives an `ArrayBuffer`, which a program takes as the bytes of a text.
interface PageNews {
  readonly attribute ByteString data;
};

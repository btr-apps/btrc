// What `Library.Audio.MIDIDevices` calls in a browser: the Web MIDI API, in its own names. `Page` has what every script sees without naming an
// object.

callback MIDIListener = undefined (MIDINews event);
callback PromiseCallback = undefined (Result value);

namespace Page {
  readonly attribute PageScope globalThis;
  readonly attribute PageNavigator navigator;
};

interface PageNavigator {
  Promised requestMIDIAccess(PageOptions wanted);
};

// Whether an object has something.
namespace Reflect {
  boolean has(PageScope target, DOMString name);
  PageClass get(PageScope target, DOMString name);
};

interface PageClass {
  readonly attribute PageScope prototype;
};

// Makes the options of a call from their text.
namespace JSON {
  PageOptions parse(DOMString text);
};

// A result that comes later: `Promise` in the standards, whose binding would wait for it.
interface Promised {
  Promised catch(PromiseCallback failed);
  Promised then(PromiseCallback done);
};

// What such a result is: an error, which has a name, or `MIDIAccess`.
interface Result {
  readonly attribute DOMString? name;
  readonly attribute PortMap inputs;
  readonly attribute PortMap outputs;
  undefined addEventListener(DOMString type, MIDIListener callback, boolean capture);
};

// `MIDIInputMap` or `MIDIOutputMap`: the ports by their ids.
interface PortMap {
  MIDIPort? get(DOMString id);
  PortValues values();
};

interface Array {
  static PortList from(PortValues values);
};

interface PortList {
  MIDIPort? at(long index);
};

// A `MIDIInput` or a `MIDIOutput`. Only the second one has `send` and `clear`.
interface MIDIPort {
  readonly attribute DOMString id;
  readonly attribute DOMString? name;
  readonly attribute DOMString? manufacturer;
  readonly attribute DOMString state;
  Promised open();
  Promised close();
  undefined send(Uint8Array data, double timestamp);
  undefined clear();
  undefined addEventListener(DOMString type, MIDIListener callback, boolean capture);
};

// `MIDIMessageEvent`: the bytes of one message, and when it came, in milliseconds since the page began.
interface MIDINews {
  readonly attribute ByteString data;
  readonly attribute double timeStamp;
};

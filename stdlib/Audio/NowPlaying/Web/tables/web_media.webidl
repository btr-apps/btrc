// What `Library.Audio.NowPlaying` calls in a browser: the Media Session API, in its own names. `Page` has what every script sees without naming
// an object.

callback MediaKeyHandler = undefined (MediaKeyPress press);

namespace Page {
  readonly attribute PageNavigator navigator;
};

interface PageNavigator {
  readonly attribute MediaSession mediaSession;
};

// Whether an object has something, and the same object as `PageNavigator.mediaSession` for taking a handler away.
namespace Reflect {
  boolean has(PageNavigator target, DOMString name);
  MediaKeys get(PageNavigator target, DOMString name);
};

// Makes the options of a call from their text.
namespace JSON {
  PageOptions parse(DOMString text);
};

interface MediaMetadata {
  constructor(PageOptions options);
};

interface MediaSession {
  attribute MediaMetadata? metadata;
  attribute DOMString playbackState;
  undefined setPositionState(PageOptions state);
  undefined setActionHandler(DOMString action, MediaKeyHandler handler);
};

interface MediaKeys {
  undefined setActionHandler(DOMString action, PageOptions? nothing);
};

// What the browser tells of a key. A number that this key hasn't comes as one that isn't a number.
interface MediaKeyPress {
  readonly attribute DOMString action;
  readonly attribute double seekOffset;
  readonly attribute double seekTime;
};

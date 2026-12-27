// What the backend for the web calls in a browser: a part of the DOM, CSSOM View, Pointer Events, Canvas 2D, Clipboard and File
// standards, in their own names. `Window` has what every script sees without naming an object.

callback EventListener = undefined (Event event);
callback PlainListener = undefined ();
callback FrameRequestCallback = undefined (double time);
callback PromiseCallback = undefined (Result value);

[Exposed=Window]
namespace Window {
  readonly attribute EventTarget window;
  readonly attribute Document document;
  readonly attribute double devicePixelRatio;
  readonly attribute double innerWidth;
  readonly attribute double innerHeight;
  readonly attribute VisualViewport visualViewport;
  unsigned long requestAnimationFrame(FrameRequestCallback callback);
  MediaQueryList matchMedia(DOMString query);
  CSSStyleDeclaration getComputedStyle(Element element);
  Selection? getSelection();
};

[Exposed=Window]
namespace Navigator {
  readonly attribute DOMString platform;
  readonly attribute DOMString userAgent;
  readonly attribute Clipboard? clipboard;
};

[Exposed=Window]
interface Selection {
  readonly attribute boolean isCollapsed;
  undefined removeAllRanges();
};

[Exposed=Window]
interface Clipboard {
  Promised writeText(DOMString text);
  Promised readText();
};

// A result that comes later: `Promise` in the standards, whose binding would wait for it.
[Exposed=*]
interface Promised {
  Promised catch(PromiseCallback failed);
  Promised then(PromiseCallback done);
};

// What such a result is: a text, bytes, or an error. Each object of JavaScript has these two functions.
[Exposed=*]
interface Result {
  DOMString toString();
  ByteString valueOf();
};

[Exposed=*]
interface Array {
  constructor();
  static Array of(Uint8Array bytes);
  unsigned long push(Blob part);
};

[Exposed=*]
interface Blob {
  constructor(Array parts);
  // A `File` is a `Blob` with a name.
  readonly attribute DOMString? name;
  readonly attribute double size;
  Blob slice(double start, double end);
  Promised arrayBuffer();
};

[Exposed=*]
interface FileList {
  readonly attribute unsigned long length;
  Blob? item(unsigned long index);
};

[Exposed=*]
interface URL {
  static DOMString createObjectURL(Blob blob);
  static undefined revokeObjectURL(DOMString url);
};

[Exposed=Window]
interface VisualViewport {
  readonly attribute double height;
  readonly attribute double offsetTop;
  readonly attribute double scale;
  undefined addEventListener(DOMString type, EventListener callback, boolean capture);
  undefined removeEventListener(DOMString type, EventListener callback, boolean capture);
};

[Exposed=Window]
interface MediaQueryList {
  readonly attribute boolean matches;
  undefined addEventListener(DOMString type, EventListener callback, boolean capture);
  undefined removeEventListener(DOMString type, EventListener callback, boolean capture);
};

[Exposed=Window]
interface CSSStyleDeclaration {
  DOMString getPropertyValue(DOMString property);
  undefined setProperty(DOMString property, double value);
};

[Exposed=*]
interface MessageChannel {
  constructor();
  readonly attribute MessagePort port1;
  readonly attribute MessagePort port2;
};

[Exposed=*]
interface MessagePort {
  undefined start();
  undefined addEventListener(DOMString type, PlainListener callback, boolean capture);
  undefined postMessage(long message);
};

[Exposed=*]
interface EventTarget {
  constructor();
  boolean dispatchEvent(Event event);
  undefined addEventListener(DOMString type, EventListener callback, boolean capture);
  undefined removeEventListener(DOMString type, EventListener callback, boolean capture);
};

// The same targets for a listener that only has to hear that something has happened. The program makes no object for such an event.
[Exposed=*]
interface PlainEventTarget {
  undefined addEventListener(DOMString type, PlainListener callback, boolean capture);
};

[Exposed=Window]
interface Event {
  constructor(DOMString type);
  readonly attribute DOMString type;
  readonly attribute Element? target;
  readonly attribute double timeStamp;
  undefined preventDefault();
};

[Exposed=Window]
interface ErrorEvent {
  readonly attribute DOMString message;
};

[Exposed=Window]
interface PointerEvent {
  readonly attribute double clientX;
  readonly attribute double clientY;
  readonly attribute long button;
  readonly attribute long pointerId;
  readonly attribute DOMString pointerType;
  readonly attribute boolean isPrimary;
  readonly attribute boolean shiftKey;
  readonly attribute boolean ctrlKey;
  readonly attribute boolean altKey;
  readonly attribute boolean metaKey;
};

[Exposed=Window]
interface WheelEvent {
  readonly attribute double deltaY;
  readonly attribute long deltaMode;
};

[Exposed=Window]
interface KeyboardEvent {
  readonly attribute DOMString? key;
  readonly attribute DOMString? code;
  readonly attribute boolean repeat;
};

[Exposed=Window]
interface ClipboardEvent {
  readonly attribute DataTransfer? clipboardData;
};

[Exposed=Window]
interface DataTransfer {
  DOMString getData(DOMString format);
};

[Exposed=Window]
interface Document {
  readonly attribute Element documentElement;
  readonly attribute Element head;
  readonly attribute Element body;
  readonly attribute Element? activeElement;
  attribute DOMString title;
  readonly attribute boolean hidden;
  Element createElement(DOMString localName);
  Element? getElementById(DOMString elementId);
  boolean hasFocus();
};

[Exposed=Window]
interface Node {
  attribute DOMString? textContent;
  Element appendChild(Element node);
  Element insertBefore(Element node, Element? child);
  Element cloneNode(boolean subtree);
  Element replaceChild(Element node, Element child);
};

[Exposed=*]
interface DOMRect {
  readonly attribute double width;
};

[Exposed=Window]
interface Element {
  attribute DOMString id;
  attribute DOMString className;
  attribute DOMString innerHTML;
  attribute double scrollTop;
  attribute double scrollLeft;
  undefined setAttribute(DOMString name, DOMString value);
  undefined removeAttribute(DOMString name);
  Element? closest(DOMString selectors);
  Element? querySelector(DOMString selectors);
  boolean matches(DOMString selectors);
  DOMRect getBoundingClientRect();
  readonly attribute Element? firstElementChild;
  readonly attribute Element? lastElementChild;
  readonly attribute Element? nextElementSibling;
  readonly attribute Element? previousElementSibling;
  undefined append(DOMString text);
  undefined remove();
  undefined setPointerCapture(long pointerId);
};

// The same elements for the numbers that change with each new row of a list. A browser makes the text of a number itself, so the
// program makes none.
[Exposed=Window]
interface HTMLNumberedElement {
  readonly attribute CSSStyleDeclaration style;
  undefined setAttribute(DOMString name, double value);
};

// The options of a call, such as `focus`. They are an object without a class, and its text in JSON makes one.
[Exposed=*]
interface Options {
};

[Exposed=*]
namespace JSON {
  Options parse(DOMString text);
};

[Exposed=Window]
interface HTMLElement {
  attribute DOMString style;
  attribute long tabIndex;
  readonly attribute long offsetWidth;
  readonly attribute long offsetHeight;
  undefined focus(Options options);
  undefined blur();
  undefined click();
  undefined showPopover();
  undefined hidePopover();
};

[Exposed=Window]
interface HTMLInputElement {
  attribute DOMString type;
  attribute DOMString name;
  attribute DOMString value;
  attribute DOMString placeholder;
  attribute DOMString min;
  attribute DOMString max;
  attribute DOMString step;
  attribute boolean checked;
  attribute boolean disabled;
  attribute boolean multiple;
  attribute DOMString accept;
  readonly attribute double valueAsNumber;
  readonly attribute FileList? files;
};

[Exposed=Window]
interface HTMLAnchorElement {
  attribute DOMString href;
  attribute DOMString download;
};

[Exposed=Window]
interface HTMLLabelElement {
  attribute DOMString htmlFor;
};

[Exposed=Window]
interface HTMLSelectElement {
  attribute long selectedIndex;
};

[Exposed=Window]
interface HTMLProgressElement {
  attribute double max;
  attribute double value;
};

[Exposed=Window]
interface HTMLMeterElement {
  attribute double min;
  attribute double max;
  attribute double low;
  attribute double high;
  attribute double value;
};

[Exposed=Window]
interface HTMLDialogElement {
  readonly attribute boolean open;
  undefined showModal();
  undefined close();
};

[Exposed=Window]
interface HTMLCanvasElement {
  attribute unsigned long width;
  attribute unsigned long height;
  CanvasRenderingContext2D? getContext(DOMString contextId);
};

[Exposed=Window]
interface CanvasRenderingContext2D {
  attribute DOMString font;
  attribute DOMString fillStyle;
  attribute DOMString strokeStyle;
  attribute double lineWidth;
  undefined save();
  undefined restore();
  undefined setTransform(double a, double b, double c, double d, double e, double f);
  undefined clearRect(double x, double y, double w, double h);
  undefined fillRect(double x, double y, double w, double h);
  undefined beginPath();
  undefined closePath();
  undefined moveTo(double x, double y);
  undefined lineTo(double x, double y);
  undefined rect(double x, double y, double w, double h);
  undefined roundRect(double x, double y, double w, double h, double radius);
  undefined fill();
  undefined stroke();
  undefined clip();
  undefined fillText(DOMString text, double x, double y);
  TextMetrics measureText(DOMString text);
  undefined drawImage(HTMLCanvasElement image, double dx, double dy, double dw, double dh);
  undefined putImageData(ImageData data, long dx, long dy);
};

[Exposed=Window]
interface TextMetrics {
  readonly attribute double width;
  readonly attribute double fontBoundingBoxAscent;
  readonly attribute double fontBoundingBoxDescent;
};

[Exposed=Window]
interface ImageData {
  constructor(Uint8ClampedArray data, unsigned long width);
};

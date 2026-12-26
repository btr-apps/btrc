// What the backend for the web calls in a browser: a part of the DOM, CSSOM View, Pointer Events, Canvas 2D, Clipboard and File
// standards, in their own names. `Window` has what every script sees without naming an object.

callback EventListener = undefined (Event event);
callback FrameRequestCallback = undefined (double time);
callback JobListener = undefined (Event event);
callback TextCallback = undefined (DOMString text);

[Exposed=Window]
namespace Window {
  readonly attribute Document document;
  readonly attribute double devicePixelRatio;
  readonly attribute double innerWidth;
  readonly attribute double innerHeight;
  readonly attribute VisualViewport visualViewport;
  unsigned long requestAnimationFrame(FrameRequestCallback callback);
  MediaQueryList matchMedia(DOMString query);
  CSSStyleDeclaration getComputedStyle(Element element);
  undefined addEventListener(DOMString type, EventListener callback, boolean capture);
  undefined removeEventListener(DOMString type, EventListener callback, boolean capture);
};

[Exposed=Window]
namespace Navigator {
  readonly attribute DOMString platform;
  readonly attribute Clipboard? clipboard;
};

[Exposed=Window]
interface Clipboard {
  undefined writeText(DOMString text);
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
};

[Exposed=Window]
interface MessageChannel {
  constructor();
  readonly attribute MessagePort port1;
  readonly attribute MessagePort port2;
};

[Exposed=Window]
interface MessagePort {
  attribute JobListener onmessage;
  undefined postMessage(long message);
};

[Exposed=Window]
interface EventTarget {
  undefined addEventListener(DOMString type, EventListener callback, boolean capture);
  undefined removeEventListener(DOMString type, EventListener callback, boolean capture);
};

[Exposed=Window]
interface Event {
  readonly attribute DOMString type;
  readonly attribute Element? target;
  readonly attribute double timeStamp;
  undefined preventDefault();
};

[Exposed=Window]
interface PageTransitionEvent {
  readonly attribute boolean persisted;
};

[Exposed=Window]
interface FocusEvent {
  readonly attribute Element? relatedTarget;
};

[Exposed=Window]
interface InputEvent {
  readonly attribute boolean isComposing;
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
  readonly attribute DOMString key;
  readonly attribute DOMString code;
  readonly attribute boolean isComposing;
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
  Element createElement(DOMString localName);
  boolean hasFocus();
};

[Exposed=Window]
interface Node {
  attribute DOMString? textContent;
  Element appendChild(Element node);
  Element insertBefore(Element node, Element? child);
};

[Exposed=Window]
interface Element {
  attribute DOMString id;
  attribute DOMString className;
  attribute DOMString innerHTML;
  attribute DOMString? ariaLabel;
  attribute DOMString? role;
  attribute double scrollTop;
  attribute double scrollLeft;
  undefined setAttribute(DOMString name, DOMString value);
  undefined removeAttribute(DOMString name);
  Element? closest(DOMString selectors);
  undefined append(DOMString text);
  undefined remove();
  undefined setPointerCapture(long pointerId);
};

[Exposed=Window]
interface HTMLElement {
  attribute DOMString style;
  attribute long tabIndex;
  readonly attribute long offsetWidth;
  readonly attribute long offsetHeight;
  undefined focus();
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
  undefined select();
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

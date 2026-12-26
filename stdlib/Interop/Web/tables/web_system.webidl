interface BatteryManager {
  readonly attribute boolean charging;
  readonly attribute double level;
};

interface Storage {
  readonly attribute unsigned long length;
  DOMString? key(unsigned long index);
  DOMString? getItem(DOMString keyName);
  undefined setItem(DOMString keyName, DOMString keyValue);
  undefined removeItem(DOMString keyName);
};

namespace Navigator {
  readonly attribute DOMString? userAgent;
  readonly attribute DOMString? language;
  // Optional synchronous host bridge for cached BatteryManager telemetry; returns null when unavailable
  // (W3C Navigator.getBattery() is Promise-based and absent in Firefox/Safari).
  BatteryManager? battery();
};

namespace WebStorage {
  Storage? localStorage();
  Storage? sessionStorage();
};

// A canvas in memory (https://html.spec.whatwg.org/multipage/canvas.html). Unlike an element of the page, a thread beside it can have one too.
// `ImageData.data` is an array of bytes, which a program takes as the bytes of a text.
interface OffscreenCanvas {
  constructor(unsigned long width, unsigned long height);
  OffscreenCanvasRenderingContext2D? getContext(DOMString kind);
};

interface OffscreenCanvasRenderingContext2D {
  attribute DOMString font;
  undefined fillText(DOMString text, double x, double y);
  TextMetrics measureText(DOMString text);
  ImageData getImageData(long x, long y, long width, long height);
};

interface TextMetrics {
  readonly attribute double width;
  readonly attribute double actualBoundingBoxLeft;
  readonly attribute double actualBoundingBoxRight;
  readonly attribute double actualBoundingBoxAscent;
  readonly attribute double actualBoundingBoxDescent;
};

interface ImageData {
  readonly attribute ByteString data;
};

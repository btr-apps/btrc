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

namespace Performance {
  double now();
  readonly attribute double timeOrigin;
};

namespace Date {
  double now();
};

interface BatteryManager {
  readonly attribute boolean charging;
  readonly attribute double level;
  readonly attribute double chargingTime;
  readonly attribute double dischargingTime;
};

interface Storage {
  readonly attribute unsigned long length;
  DOMString? key(unsigned long index);
  DOMString? getItem(DOMString keyName);
  undefined setItem(DOMString keyName, DOMString keyValue);
  undefined removeItem(DOMString keyName);
  undefined clear();
};

namespace Navigator {
  readonly attribute unsigned long hardwareConcurrency;
  readonly attribute DOMString? userAgent;
  readonly attribute DOMString? language;
  BatteryManager? battery();
};

namespace WebStorage {
  Storage? localStorage();
  Storage? sessionStorage();
};

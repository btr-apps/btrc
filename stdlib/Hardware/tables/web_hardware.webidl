// W3C WebHID and W3C WebUSB Web IDL bindings for `Library.Hardware.Backends`.

interface HIDDevice {
  readonly attribute boolean opened;
  readonly attribute unsigned short vendorId;
  readonly attribute unsigned short productId;
  readonly attribute DOMString productName;
  Promise<undefined> open();
  Promise<undefined> close();
  Promise<undefined> sendReport(octet reportId, Uint8Array data);
  Promise<undefined> sendFeatureReport(octet reportId, Uint8Array data);
  Promise<Uint8Array> receiveFeatureReport(octet reportId);
  Uint8Array? pollInputReport();
};

namespace WebHidHost {
  Promise<sequence<HIDDevice>> getDevices();
};

interface USBInTransferResult {
  readonly attribute DOMString status;
  readonly attribute Uint8Array? data;
};

interface USBOutTransferResult {
  readonly attribute DOMString status;
  readonly attribute unsigned long bytesWritten;
};

interface USBDevice {
  readonly attribute octet usbVersionMajor;
  readonly attribute octet usbVersionMinor;
  readonly attribute octet deviceClass;
  readonly attribute octet deviceSubclass;
  readonly attribute octet deviceProtocol;
  readonly attribute unsigned short vendorId;
  readonly attribute unsigned short productId;
  readonly attribute DOMString manufacturerName;
  readonly attribute DOMString productName;
  readonly attribute DOMString serialNumber;
  readonly attribute boolean opened;
  Promise<undefined> open();
  Promise<undefined> close();
  Promise<undefined> selectConfiguration(octet configurationValue);
  Promise<undefined> claimInterface(octet interfaceNumber);
  Promise<undefined> releaseInterface(octet interfaceNumber);
  Promise<USBInTransferResult> transferIn(octet endpointNumber, unsigned long length);
  Promise<USBOutTransferResult> transferOut(octet endpointNumber, Uint8Array data);
};

namespace WebUsbHost {
  Promise<sequence<USBDevice>> getDevices();
};

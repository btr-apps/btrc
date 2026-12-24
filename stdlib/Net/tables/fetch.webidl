//! Minimal WHATWG Fetch API Web IDL surface for `Library.Net.RawWebFetch` (`target = "web"`).

interface FetchHeaders {
  undefined append(ByteString name, ByteString value);
  ByteString? get(ByteString name);
  sequence<ByteString> entriesFlat();
};

interface FetchResponse {
  readonly attribute unsigned short status;
  readonly attribute ByteString statusText;
  readonly attribute ByteString? type;
  readonly attribute boolean redirected;
  readonly attribute USVString url;
  readonly attribute FetchHeaders headers;
  Promise<Uint8Array> bytes();
};

namespace FetchApi {
  FetchHeaders createHeaders();
  Promise<FetchResponse> fetch(
    USVString url,
    ByteString method,
    FetchHeaders headers,
    Uint8Array? body,
    boolean followRedirects,
    long timeoutMs
  );
};

// The request of a browser that a thread beside the page can wait for (https://xhr.spec.whatwg.org), with its answer as bytes: a
// browser gives an `ArrayBuffer`, which a program takes as the bytes of a text. `send` gives nothing. A result that can be null says here
// that an error in it doesn't end the program: the status is 0 then.
callback AnswerListener = undefined ();
interface XMLHttpRequest {
  constructor();
  attribute unsigned long timeout;
  attribute DOMString responseType;
  readonly attribute unsigned short status;
  readonly attribute ByteString statusText;
  readonly attribute ByteString response;
  // Without a third word the answer always comes later, so `send` never waits.
  undefined open(ByteString method, USVString url);
  undefined setRequestHeader(ByteString name, ByteString value);
  DOMString? send(Uint8Array body);
  ByteString getAllResponseHeaders();
  undefined abort();
  undefined addEventListener(DOMString type, AnswerListener callback, boolean capture);
  // The request itself, which each object of JavaScript gives so.
  WaitingRequest valueOf();
};
// The same request for a thread that wants to wait: with false for `async`, `send` waits for the answer.
interface WaitingRequest {
  undefined open(ByteString method, USVString url, boolean async);
  DOMString? send(Uint8Array body);
};

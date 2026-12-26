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
  undefined open(ByteString method, USVString url, boolean async);
  undefined setRequestHeader(ByteString name, ByteString value);
  DOMString? send(Uint8Array body);
  ByteString getAllResponseHeaders();
  undefined abort();
  undefined addEventListener(DOMString type, AnswerListener callback, boolean capture);
};

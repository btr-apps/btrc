// What the tests of windows read in the page in which they run, and how they press and scroll there. The backend has a binding of its
// own, so what a test finds here is what any other program would find.

callback FrameRequestCallback = undefined (double time);

[Exposed=Window]
namespace Window {
  readonly attribute Document document;
  readonly attribute double innerWidth;
  readonly attribute double innerHeight;
  unsigned long requestAnimationFrame(FrameRequestCallback callback);
  CSSStyleDeclaration getComputedStyle(Element element);
};

[Exposed=Window]
interface Document {
  readonly attribute DOMString title;
  NodeList querySelectorAll(DOMString selectors);
  Range createRange();
};

[Exposed=Window]
interface NodeList {
  readonly attribute unsigned long length;
  Element? item(unsigned long index);
};

[Exposed=Window]
interface Element {
  readonly attribute DOMString innerText;
  attribute double scrollTop;
  readonly attribute double scrollWidth;
  readonly attribute double clientWidth;
  DOMString? getAttribute(DOMString name);
  DOMRect getBoundingClientRect();
  undefined click();
};

[Exposed=Window]
interface CSSStyleDeclaration {
  DOMString getPropertyValue(DOMString property);
};

[Exposed=Window]
interface Range {
  undefined selectNodeContents(Element node);
  DOMRect getBoundingClientRect();
};

[Exposed=*]
interface DOMRect {
  readonly attribute double x;
  readonly attribute double y;
  readonly attribute double width;
  readonly attribute double height;
};

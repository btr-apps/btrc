// What the page has more for a program with threads, whose script spec/targets/web.btrd makes. Each function answers, or is called on the
// page's thread, so the browser runs it at once.

callback WorkCallback = undefined ();

interface ProgramPage {
  // Gives the page the function that it calls on its thread. Only the first one counts. False without memory for a stack there.
  static boolean take(WorkCallback work);
  // Has the page call it.
  static boolean wake();
  // Memory for the stack and the thread variables of whatever else of the browser runs the program: the address between the two, or 0.
  static double place();
  static undefined drop(double place);
};

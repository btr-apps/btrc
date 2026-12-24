// W3C Web Audio API (`AudioContext`, `AudioWorklet`, `AudioWorkletNode`, `MessagePort`) Web IDL bindings.

interface AudioDestinationNode {
  readonly attribute unsigned long maxChannelCount;
};

interface MessagePort {
  undefined postMessage(Float32Array samples);
};

interface AudioWorklet {
  Promise<undefined> addModule(USVString moduleURL);
};

interface AudioWorkletNode {
  readonly attribute MessagePort port;
  undefined connect(AudioDestinationNode destination);
  undefined disconnect();
};

interface AudioContext {
  readonly attribute double sampleRate;
  readonly attribute double baseLatency;
  readonly attribute double outputLatency;
  readonly attribute AudioDestinationNode destination;
  readonly attribute AudioWorklet audioWorklet;
  readonly attribute DOMString state;
  Promise<undefined> resume();
  Promise<undefined> suspend();
  Promise<undefined> close();
};

namespace WebAudioHost {
  AudioContext createContext(double requestedSampleRate, boolean lowLatency);
  AudioWorkletNode createWorkletNode(AudioContext context, DOMString processorName, unsigned long outputChannels);
};

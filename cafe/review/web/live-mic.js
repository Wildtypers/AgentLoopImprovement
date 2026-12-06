class CafeMicProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.frame = new Int16Array(320);
    this.length = this.phase = this.sum = this.samples = 0;
  }

  process(inputs) {
    const channel = inputs[0][0];
    if (!channel) return true;
    for (const sample of channel) {
      this.sum += sample;
      this.samples++;
      if (++this.phase < this.ratio) continue;
      this.phase -= this.ratio;
      const averaged = Math.max(-1, Math.min(1, this.sum / this.samples));
      this.sum = this.samples = 0;
      this.frame[this.length++] = averaged < 0 ? averaged * 32768 : averaged * 32767;
      if (this.length === this.frame.length) {
        this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
        this.frame = new Int16Array(320);
        this.length = 0;
      }
    }
    return true;
  }
}

registerProcessor('cafe-mic', CafeMicProcessor);

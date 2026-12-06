// The render thread provides mono Float32 samples at the hardware rate. Integrate
// fractional source intervals so adjacent 20 ms PCM16 frames have no gaps.
class Capture16k extends AudioWorkletProcessor {
  constructor() {
    super()
    this.ratio = sampleRate / 16000
    this.remaining = this.ratio
    this.sum = 0
    this.frame = new Int16Array(320)
    this.index = 0
  }
  process(inputs) {
    const channel = inputs[0][0]
    if (!channel) return true
    for (const sample of channel) {
      let available = 1
      while (available > 0.000001) {
        const n = Math.min(available, this.remaining)
        this.sum += sample * n
        this.remaining -= n
        available -= n
        if (this.remaining < 0.000001) {
          const value = this.sum / this.ratio
          this.frame[this.index++] = Math.round(Math.max(-1, Math.min(1, value)) * 32767)
          this.sum = 0
          this.remaining = this.ratio
          if (this.index === this.frame.length) {
            this.port.postMessage(this.frame.buffer, [this.frame.buffer])
            this.frame = new Int16Array(320)
            this.index = 0
          }
        }
      }
    }
    return true
  }
}
registerProcessor('vylkor-capture-16k', Capture16k)

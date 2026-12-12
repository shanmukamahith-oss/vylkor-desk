// Integrate fractional input intervals into contiguous mono 20 ms PCM16 frames.
class Capture16k extends AudioWorkletProcessor {
  constructor() {
    super()
    this.ratio = sampleRate / 16000
    this.remaining = this.ratio
    this.sum = 0
    this.frame = new Int16Array(320)
    this.index = 0
    this.noise = false
    this.randomState = 51197
    this.road = 0
    // A second-order 160 Hz high-pass removes motor rumble before near-end
    // speech detection and uplink. Its coefficients use the resampled 16 kHz rate.
    const w = 2 * Math.PI * 160 / 16000
    const c = Math.cos(w), a = Math.sin(w) / Math.SQRT2
    this.hpGain = (1 + c) / (2 * (1 + a))
    this.hpA1 = -2 * c / (1 + a)
    this.hpA2 = (1 - a) / (1 + a)
    this.x1 = this.x2 = this.y1 = this.y2 = 0
    this.port.onmessage = ({data}) => { this.noise = data?.stress === true }
  }
  process(inputs) {
    const channel = inputs[0][0]
    if (!channel) return true
    for (let i = 0; i < channel.length; i++) {
      let sample = channel[i]
      if (this.noise) {
        // Original, generated diagnostics signal. It enters capture after device AEC.
        const stamp = (currentFrame + i) / sampleRate
        this.randomState = (Math.imul(this.randomState, 1664525) + 1013904223) >>> 0
        const white = this.randomState / 2147483648 - 1
        this.road = .973 * this.road + .027 * white
        sample += .13 * this.road + .014 * white + .018 * Math.sin(2 * Math.PI * 104 * stamp)
      }
      let available = 1
      while (available > .000001) {
        const n = Math.min(available, this.remaining)
        this.sum += sample * n
        this.remaining -= n
        available -= n
        if (this.remaining < .000001) {
          const x = this.sum / this.ratio
          const y = this.hpGain * (x - 2 * this.x1 + this.x2) - this.hpA1 * this.y1 - this.hpA2 * this.y2
          this.x2 = this.x1; this.x1 = x
          this.y2 = this.y1; this.y1 = y
          this.frame[this.index++] = Math.round(Math.max(-1, Math.min(1, y)) * 32767)
          this.sum = 0
          this.remaining = this.ratio
          if (this.index === this.frame.length) {
            const pcm = this.frame.buffer
            this.port.postMessage({pcm, end: (currentFrame + i + 1) / sampleRate}, [pcm])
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

// Pass samples through unchanged. Confirm actual silence at the render graph after a local interruption.
class CutoffMeter extends AudioWorkletProcessor {
  constructor() {
    super()
    this.lastAudible = -Infinity
    this.probe = null
    this.renderReady = false
    this.reportLevel = false
    this.peak = 0
    this.nextLevel = 0
    this.port.onmessage = ({data}) => {
      if (typeof data?.reportLevel === 'boolean') this.reportLevel = data.reportLevel
      if (Number.isFinite(data?.onset) && Number.isFinite(data?.cut)) {
        this.probe = {...data, recent: this.lastAudible >= data.onset - .12}
      }
    }
  }
  process(inputs, outputs) {
    const input = inputs[0][0], output = outputs[0][0]
    if (!output) return true
    if (!this.renderReady) {
      this.renderReady = true
      this.port.postMessage({renderReady: true})
    }
    if (input) output.set(input)
    for (let i = 0; i < output.length; i++) {
      const amplitude = Math.abs(output[i])
      if (this.reportLevel && amplitude > this.peak) this.peak = amplitude
      if (amplitude > .0005) {
        this.lastAudible = (currentFrame + i) / sampleRate
        if (this.probe) this.probe.recent = true
      }
    }
    if (this.reportLevel && currentTime >= this.nextLevel) {
      this.port.postMessage({renderPeak: this.peak})
      this.nextLevel = currentTime + .125
      this.peak = 0
    }
    const p = this.probe
    if (p && currentTime >= p.cut + .008 && currentTime - this.lastAudible >= .008) {
      if (p.recent) {
        const quietAt = Math.max(p.onset, this.lastAudible + 1 / sampleRate)
        this.port.postMessage({cutoffMs: Math.round((quietAt - p.onset) * 1000), quietAt})
      }
      this.probe = null
    } else if (p && currentTime - p.cut > .4) {
      this.probe = null
    }
    return true
  }
}
registerProcessor('vylkor-cutoff-meter', CutoffMeter)

// A single playout clock for all provider packets. The ring holds source-rate PCM;
// interpolation advances it at the physical speaker's sample rate.
class PcmPlayback extends AudioWorkletProcessor {
  constructor() {
    super()
    this.ring = new Int16Array(24000 * 32)
    this.rate = 24000
    this.reset()
    this.port.onmessage = ({data}) => {
      if (data.flush) {
        this.reset()
        this.flushed = data.flush
        return
      }
      if (!(data.pcm instanceof ArrayBuffer)) return
      const incoming = new Int16Array(data.pcm)
      const rate = data.rate === 16000 ? 16000 : 24000
      if (rate !== this.rate) this.reset()
      this.rate = rate
      if (!incoming.length) return
      if (this.available + incoming.length > this.ring.length) this.reset()
      const packet = incoming.subarray(Math.max(0, incoming.length - this.ring.length))
      const tail = (this.head + this.available) % this.ring.length
      const first = Math.min(packet.length, this.ring.length - tail)
      this.ring.set(packet.subarray(0, first), tail)
      this.ring.set(packet.subarray(first), 0)
      if (!this.available) this.firstFrame = currentFrame
      this.available += packet.length
    }
  }
  reset() {
    this.head = 0
    this.available = 0
    this.fraction = 0
    this.playing = false
    this.firstFrame = 0
  }
  process(_inputs, outputs) {
    const out = outputs[0][0]
    if (!out) return true
    if (this.flushed) {
      this.port.postMessage({flushed: this.flushed})
      this.flushed = 0
      return true
    }
    if (!this.playing && this.available &&
        (this.available >= this.rate * .070 || currentFrame - this.firstFrame >= sampleRate * .080)) {
      this.playing = true
    }
    if (!this.playing) return true
    for (let i = 0; i < out.length; i++) {
      if (!this.available) {
        this.playing = false
        this.port.postMessage({idle: true})
        break
      }
      const a = this.ring[this.head]
      const b = this.available > 1 ? this.ring[(this.head + 1) % this.ring.length] : a
      out[i] = (a + (b - a) * this.fraction) / 32768
      this.fraction += this.rate / sampleRate
      const step = Math.min(this.available, Math.floor(this.fraction))
      this.fraction -= step
      this.head = (this.head + step) % this.ring.length
      this.available -= step
    }
    return true
  }
}
registerProcessor('vylkor-pcm-playback', PcmPlayback)

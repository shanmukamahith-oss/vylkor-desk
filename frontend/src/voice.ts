export type VoiceState = 'connecting' | 'listening' | 'speaking' | 'interrupted' | 'standby' | 'closed'
export interface VoiceToolEvent {
  type: 'tool_started' | 'tool_completed'
  name: string
  callId: string
  status?: string
  externalId?: string | null
  proofUrl?: string | null
  timestamp?: string
}
export type CallInput =
  | { type: 'menu_select'; option: string; appliance?: string }
  | { type: 'handoff_select'; target: 'specialist' | 'supervisor' | 'continue' }
  | { type: 'customer_text'; text: string }
export interface VoiceOptions {
  onCallerTurn?: () => void
  sessionId: string
  token: string
  dialect?: string
  stressNoise?: boolean
  onAcoustics?: (ambientDbfs: number) => void
  onCaptureSettings?: (settings: MediaTrackSettings) => void
  onCutoff?: (ms: number) => void
  onFirstAudio?: (ms: number) => void
  onState?: (state: VoiceState) => void
  onLevel?: (level: number) => void
  onLatency?: (ms: number) => void
  onModelLatency?: (ms: number) => void
  onToolLatency?: (ms: number) => void
  onError?: (message: string) => void
  onNotice?: (message: string) => void
  onToolEvent?: (event: VoiceToolEvent) => void
}
export interface VoiceConnection {
  stop(): void
  setMuted(muted: boolean): void
  setStressNoise(enabled: boolean): void
  interrupt(): void
  select(input: CallInput): boolean
}

export function unlockCallAudio() {
  // Invoke from the click handler before any fetch; Safari consumes transient activation.
  const context = new AudioContext({ latencyHint: 'interactive' })
  return { context, resumed: context.resume() }
}

type PlayingChunk = { start: number; end: number; samples: Float32Array }
export async function connectVoice(options: VoiceOptions, unlocked: ReturnType<typeof unlockCallAudio>): Promise<VoiceConnection> {
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) {
    throw new Error('Microphone streaming requires HTTPS or localhost and Web Audio support.')
  }
  options.onState?.('connecting')
  const { context } = unlocked
  const playback = new Set<AudioBufferSourceNode>()
  const output = context.createGain()
  let outputMeter: AudioWorkletNode | undefined
  let history: PlayingChunk[] = []
  let echoTailUntil = 0
  const candidates: ArrayBuffer[] = []
  const preRoll: ArrayBuffer[] = []
  const quietWindow: number[] = []
  let nextNoiseEstimate = 0
  let noiseFloor = .003
  let candidateOnset = 0
  let lastNearSpeech = -Infinity
  const silence = new Int16Array(320)
  let scheduledUntil = 0
  let blocked = false
  let muted = false
  let stopped = false
  let ready = false
  let providerReady = false
  let captureReady = false
  let outputReady = false
  let acknowledged = false
  let socket: WebSocket | undefined
  let stream: MediaStream | undefined
  let capture: AudioWorkletNode | undefined
  let reportedError = false
  let standby = false
  let lastServerFrame = performance.now()
  let openingTimeout: number | undefined
  let heartbeat: number | undefined
  const acknowledgeAudio = () => {
    if (!acknowledged && providerReady && captureReady && outputReady && context.state === 'running'
        && socket?.readyState === WebSocket.OPEN) {
      acknowledged = true
      socket.send(JSON.stringify({type: 'audio_ready'}))
    }
  }
  const clear = (onset?: number) => {
    const cut = context.currentTime + 0.003
    if (onset !== undefined && playback.size) outputMeter?.port.postMessage({onset, cut})
    output.gain.cancelScheduledValues(context.currentTime)
    output.gain.setValueAtTime(output.gain.value, context.currentTime)
    output.gain.linearRampToValueAtTime(0, cut)
    for (const source of playback) {
      source.onended = () => source.disconnect()
      source.stop(cut)
    }
    playback.clear()
    candidates.length = 0
    preRoll.length = 0
    echoTailUntil = context.currentTime + 0.09
    scheduledUntil = context.currentTime
  }
  const stop = () => {
    if (stopped) return
    stopped = true
    window.clearInterval(heartbeat)
    window.clearTimeout(openingTimeout)
    clear()
    if (capture) {
      capture.port.onmessage = null
      capture.disconnect()
      capture.port.close()
    }
    stream?.getTracks().forEach(track => track.stop())
    output.disconnect()
    if (outputMeter) {
      outputMeter.port.onmessage = null
      outputMeter.port.close()
      outputMeter.disconnect()
    }
    history = []
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'stop' }))
    if (socket && socket.readyState < WebSocket.CLOSING) socket.close(1000)
    if (context.state !== 'closed') void context.close().catch(() => {})
    options.onLevel?.(0)
    options.onState?.('closed')
  }
  const fail = (message: string) => {
    if (!reportedError) options.onError?.(message)
    reportedError = true
    stop()
  }
  const interrupt = (onset?: number) => {
    clear(onset)
    blocked = true
    options.onState?.(standby ? 'standby' : 'interrupted')
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'interrupt' }))
  }
  const play = (bytes: ArrayBuffer) => {
    if (stopped || blocked || bytes.byteLength === 0 || bytes.byteLength % 2) return
    const pcm = new Int16Array(bytes)
    const buffer = context.createBuffer(1, pcm.length, 24000)
    const channel = buffer.getChannelData(0)
    for (let i = 0; i < pcm.length; i++) channel[i] = pcm[i] / 32768
    const source = context.createBufferSource()
    source.buffer = buffer
    source.connect(output)
    playback.add(source)
    source.onended = () => {
      playback.delete(source)
      source.disconnect()
      if (!stopped && !playback.size) options.onState?.(standby ? 'standby' : 'listening')
    }
    // Initial playout headroom absorbs packet jitter. Consecutive frames share exact sample boundaries.
    const fresh = scheduledUntil <= context.currentTime
    const start = fresh ? context.currentTime + 0.025 : scheduledUntil
    if (fresh) {
      output.gain.setValueAtTime(0, start)
      output.gain.linearRampToValueAtTime(1, start + 0.003)
    }
    history = history.filter(chunk => chunk.end > context.currentTime - 0.60)
    history.push({start, end: start + buffer.duration, samples: channel})
    source.start(start)
    scheduledUntil = start + buffer.duration
    options.onState?.(standby ? 'standby' : 'speaking')
  }
  // Compare residual microphone energy with recently scheduled speaker audio after browser AEC.
  // Ignore delayed, highly correlated leakage; near-end speech survives even during playback.
  function speakerEcho(pcm: Int16Array, rms: number): boolean {
    if (!rms) return false
    const now = context.currentTime
    history = history.filter(chunk => chunk.end > now - 0.60)
    // Real speaker-to-mic paths add an unknown delay which varies with the device.
    // Average four samples before matching so sub-millisecond phase shifts do not
    // turn the same speech into an apparent near-end interruption.
    const mic = new Float32Array(80)
    let micPower = 0
    for (let j = 0; j < mic.length; j++) {
      const i = 4 * j
      mic[j] = (pcm[i] + pcm[i + 1] + pcm[i + 2] + pcm[i + 3]) / (4 * 32768)
      micPower += mic[j] ** 2
    }
    for (let delay = 0; delay <= 0.48; delay += 0.00075) {
      const t = now - 0.020 - delay
      const chunk = history.find(item => item.start <= t && item.end >= t + 0.020)
      if (!chunk) continue
      const start = Math.round((t - chunk.start) * 24000)
      let dot = 0, referencePower = 0
      for (let j = 0; j < mic.length; j++) {
        const i = start + j * 6
        const a = chunk.samples
        const reference = (a[i] + a[i + 2] + a[i + 4]) / 3
        dot += reference * mic[j]
        referencePower += reference * reference
      }
      if (referencePower > 0.001 && micPower <= 1.8 * referencePower &&
          dot * dot > 0.32 * referencePower * micPower) return true
    }
    return false
  }
  try {
    await unlocked.resumed
    // Request access before opening a metered connection.
    stream = await navigator.mediaDevices.getUserMedia({ audio: {
      channelCount: 1, noiseSuppression: true,
      echoCancellation: true, autoGainControl: true,
    } })
    options.onCaptureSettings?.(stream.getAudioTracks()[0]?.getSettings() ?? {})
    await context.audioWorklet.addModule('/vylkor-audio.js')
    outputMeter = new AudioWorkletNode(context, 'vylkor-cutoff-meter')
    outputMeter.port.onmessage = ({data}) => {
      if (data.renderReady) {
        outputReady = true
        acknowledgeAudio()
      }
      if (!stopped && Number.isFinite(data.cutoffMs)) options.onCutoff?.(data.cutoffMs)
    }
    output.connect(outputMeter).connect(context.destination)
    capture = new AudioWorkletNode(context, 'vylkor-capture-16k')
    capture.port.postMessage({stress: options.stressNoise === true})
    context.createMediaStreamSource(stream).connect(capture)
    // The capture worklet outputs silence while forwarding microphone frames.
    capture.connect(context.destination)
    const address = new URL('/ws/voice', location.href)
    address.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const ws = new WebSocket(address)
    socket = ws
    ws.binaryType = 'arraybuffer'
    let nextMeter = 0
    capture.port.onmessage = ({ data: frame }: MessageEvent<{pcm: ArrayBuffer; end: number}>) => {
      const data = frame.pcm
      if (!captureReady && data.byteLength) {
        captureReady = true
        acknowledgeAudio()
      }
      if (stopped || muted) return
      const pcm = new Int16Array(data)
      let squares = 0
      for (const sample of pcm) squares += (sample / 32768) ** 2
      const rms = Math.sqrt(squares / Math.max(1, pcm.length))
      const duringPlayback = playback.size > 0 || context.currentTime < echoTailUntil
      // Estimate ambient level using low-energy, non-echo windows. Once a caller
      // is active, freeze the floor so a sustained vowel does not become "noise".
      const frameTime = frame.end
      if ((!duringPlayback && frameTime - lastNearSpeech > .20) || rms < 1.5 * noiseFloor || quietWindow.length < 5) {
        quietWindow.push(rms)
        if (quietWindow.length > 80) quietWindow.shift()
      }
      if (frameTime >= nextNoiseEstimate && quietWindow.length >= 5) {
        const levels = [...quietWindow].sort((a,b) => a-b)
        noiseFloor = levels[Math.floor(levels.length * .20)]
        options.onAcoustics?.(Math.max(-96, Math.round(20 * Math.log10(Math.max(1e-6, noiseFloor)))))
        nextNoiseEstimate = frameTime + .25
      }
      const now = performance.now()
      if (now >= nextMeter) {
        options.onLevel?.(Math.min(1, rms * 8))
        nextMeter = now + 60
      }
      // Record the floor during the setup handshake when the microphone is already open.
      // The microphone is calibrated while connecting. A caller can choose by voice immediately after setup.
      if (!ready || ws.readyState !== WebSocket.OPEN) return
      if (ws.bufferedAmount > 64000) { fail('Voice connection is too slow to stream in real time.'); return }
      if (duringPlayback && !blocked) {
        const quiet = rms < Math.max(.016, 1.85 * noiseFloor)
        const echo = !quiet && speakerEcho(pcm, rms)
        if (quiet || echo) {
          // Preserve capture time for the server VAD, including buffered candidates
          // that subsequently proved to be speaker leakage.
          for (let i = 0; i <= candidates.length; i++) ws.send(silence.buffer)
          preRoll.push(...candidates, echo ? silence.buffer : data)
          if (preRoll.length > 25) preRoll.splice(0, preRoll.length - 25)
          candidates.length = 0
          return
        }
        if (!candidates.length) candidateOnset = frameTime - .020
        candidates.push(data)
        if (candidates.length < 3) return
        // Recover weak opening consonants that preceded sustained foreground
        // frames. Replay at most 500 ms, and exclude identified speaker leakage.
        const onset = [...preRoll.splice(0), ...candidates.splice(0)]
        lastNearSpeech = frameTime
        interrupt(candidateOnset)
        for (const frame of onset) ws.send(frame)
      } else {
        preRoll.length = 0
        for (const frame of candidates.splice(0)) ws.send(frame)
        const foreground = rms >= Math.max(.006, 1.85 * noiseFloor)
        if (foreground) lastNearSpeech = frameTime
        // Leave the onset, its trailing consonants, and Gemini's cadence intact.
        // Stationary background alone must not hold a VAD endpoint open indefinitely.
        ws.send(foreground || frameTime - lastNearSpeech < .12 ? data : silence.buffer)
      }
    }
    await new Promise<void>((resolve, reject) => {
      const timeout = window.setTimeout(() => reject(new Error('Voice connection timed out.')), 15000)
      ws.onopen = () => ws.send(JSON.stringify({ type: 'auth', sessionId: options.sessionId, token: options.token, audioHandshake: 1 }))
      ws.onmessage = ({ data }: MessageEvent<string | ArrayBuffer>) => {
        lastServerFrame = performance.now()
        if (typeof data !== 'string') { play(data); return }
        let event: Partial<Omit<VoiceToolEvent, 'type'>> & { type?: string; message?: string; ms?: number; turn?: number }
        try { event = JSON.parse(data) } catch { return }
        if (event.type === 'setup_complete') {
          providerReady = true
          acknowledgeAudio()
        } else if (event.type === 'ready') {
          ready = true
          openingTimeout = window.setTimeout(() => fail('The opening audio did not arrive. Please reconnect from the voice panel.'), 35000)
          heartbeat = window.setInterval(() => {
            if (ws.readyState !== WebSocket.OPEN || stopped) return
            if (performance.now() - lastServerFrame > 35000) {
              fail('Voice connection lost. Reconnect from the voice panel. Your saved session is available.')
              return
            }
            ws.send(JSON.stringify({ type: 'ping' }))
          }, 12000)
          window.clearTimeout(timeout)
          resolve()
        } else if (event.type === 'clear') {
          clear()
          blocked = true
          options.onState?.(standby ? 'standby' : 'interrupted')
        } else if (event.type === 'audio_start') {
          window.clearTimeout(openingTimeout)
          blocked = false
        } else if (event.type === 'model_latency' && typeof event.ms === 'number') {
          options.onModelLatency?.(event.ms)
        } else if (event.type === 'model_audio_latency' && typeof event.ms === 'number' && (event.turn ?? 0) > 0) {
          options.onFirstAudio?.(event.ms)
        } else if (event.type === 'workspace_latency' && typeof event.ms === 'number') {
          options.onToolLatency?.(event.ms)
        } else if (event.type === 'latency' && typeof event.ms === 'number') {
          options.onLatency?.(event.ms)
        } else if (event.type === 'caller_turn') {
          options.onCallerTurn?.()
        } else if (event.type === 'handoff') {
          // The server explicitly sends clear when a transition must interrupt playout.
          standby = true
          options.onState?.('standby')
          options.onNotice?.(event.message ?? 'Waiting for a supervisor. Your microphone remains connected.')
        } else if ((event.type === 'tool_started' || event.type === 'tool_completed') &&
                   typeof event.name === 'string' && typeof event.callId === 'string') {
          options.onToolEvent?.({ ...event, type: event.type, name: event.name, callId: event.callId })
        } else if (event.type === 'notice') {
          if (event.message) options.onNotice?.(event.message)
        } else if (event.type === 'taken_over' || event.type === 'ended') {
          options.onNotice?.(event.message ?? 'Call ended.')
          stop()
        } else if (event.type === 'error') {
          const message = event.message ?? 'Voice session ended.'
          if (!ready) reject(new Error(message))
          fail(message)
        }
      }
      ws.onerror = () => {
        const message = 'The voice server could not be reached.'
        if (!ready) reject(new Error(message))
        fail(message)
      }
      ws.onclose = ev => {
        window.clearTimeout(timeout)
        if (!ready) reject(new Error(ev.reason || 'Voice session could not start.'))
        if (ready && !stopped) fail(ev.reason || 'Voice connection closed. Reconnect from the voice panel. Your saved session is available.')
        else stop()
      }
    })
    return {
      stop, interrupt,
      select(input) {
        if (stopped || ws.readyState !== WebSocket.OPEN) return false
        interrupt()
        ws.send(JSON.stringify(input))
        return true
      },
      setStressNoise(enabled) {
        capture?.port.postMessage({stress: enabled})
        quietWindow.length = 0
        nextNoiseEstimate = 0
        lastNearSpeech = -Infinity
      },
      setMuted(value) {
        muted = value
        if (value) {
          candidates.length = 0
          options.onLevel?.(0)
          if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'end_input' }))
        }
      },
    }
  } catch (err) {
    stop()
    throw err
  }
}

export type VoiceState = 'connecting' | 'listening' | 'speaking' | 'interrupted' | 'closed'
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
  signal?: AbortSignal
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
  select(input: CallInput): boolean
}

export function unlockCallAudio() {
  // Invoke from the click handler before any fetch; Safari consumes transient activation.
  const context = new AudioContext({ latencyHint: 'interactive' })
  return { context, resumed: context.resume() }
}

const activeAudio = new Set<() => void>()
export function stopAllVoice() {
  for (const stop of [...activeAudio]) stop()
}

export async function connectVoice(options: VoiceOptions, unlocked: ReturnType<typeof unlockCallAudio>): Promise<VoiceConnection> {
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) {
    throw new Error('Microphone streaming requires HTTPS or localhost and Web Audio support.')
  }
  options.onState?.('connecting')
  const { context } = unlocked
  let playback: AudioWorkletNode | undefined
  let playing = false
  let flushId = 0
  const output = context.createGain()
  let outputMeter: AudioWorkletNode | undefined
  const quietWindow: number[] = []
  let nextNoiseEstimate = 0
  let noiseFloor = .003
  let blocked = false
  let muted = false
  const clientId = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
  let retryTimer: number | undefined
  let firstHandshakeCancel: (() => void) | undefined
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
    if (onset !== undefined && playing) outputMeter?.port.postMessage({onset, cut})
    output.gain.cancelScheduledValues(context.currentTime)
    output.gain.setValueAtTime(output.gain.value, context.currentTime)
    output.gain.linearRampToValueAtTime(0, cut)
    playback?.port.postMessage({flush: ++flushId})
    playing = false
  }
  const stop = () => {
    if (stopped) return
    stopped = true
    window.clearTimeout(retryTimer)
    firstHandshakeCancel?.()
    activeAudio.delete(stop)
    options.signal?.removeEventListener('abort', stop)
    window.clearInterval(heartbeat)
    window.clearTimeout(openingTimeout)
    clear()
    if (capture) {
      capture.port.onmessage = null
      capture.disconnect()
      capture.port.close()
    }
    stream?.getTracks().forEach(track => track.stop())
    playback?.disconnect()
    playback?.port.close()
    output.disconnect()
    if (outputMeter) {
      outputMeter.port.onmessage = null
      outputMeter.port.close()
      outputMeter.disconnect()
    }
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
  const play = (bytes: ArrayBuffer) => {
    if (stopped || blocked || bytes.byteLength === 0 || bytes.byteLength % 2) return
    if (!playing) {
      output.gain.cancelScheduledValues(context.currentTime)
      output.gain.setValueAtTime(1, context.currentTime)
    }
    playing = true
    playback?.port.postMessage({pcm: bytes, rate: 24000}, [bytes])
    options.onState?.('speaking')
  }
  try {
    activeAudio.add(stop)
    options.signal?.addEventListener('abort', stop, {once: true})
    if (options.signal?.aborted) { stop(); throw new DOMException('Call cancelled.', 'AbortError') }
    await unlocked.resumed
    // Request access before opening a metered connection.
    stream = await navigator.mediaDevices.getUserMedia({ audio: {
      channelCount: 1, noiseSuppression: true,
      echoCancellation: true, autoGainControl: true,
    } })
    if (stopped) {
      stream.getTracks().forEach(track => track.stop())
      throw new DOMException('Call cancelled.', 'AbortError')
    }
    options.onCaptureSettings?.(stream.getAudioTracks()[0]?.getSettings() ?? {})
    await context.audioWorklet.addModule('/vylkor-audio.js')
    if (stopped) throw new DOMException('Call cancelled.', 'AbortError')
    playback = new AudioWorkletNode(context, 'vylkor-pcm-playback', {numberOfInputs: 0, outputChannelCount: [1]})
    playback.connect(output)
    playback.port.onmessage = ({data}) => {
      if (data.idle) {
        playing = false
        if (!stopped) options.onState?.('listening')
      }
    }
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
    let ws: WebSocket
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
      // Level metering is observational. Every captured 20ms frame reaches Gemini;
      // only the provider's speech detector decides whether the caller interrupted.
      const frameTime = frame.end
      quietWindow.push(rms)
      if (quietWindow.length > 80) quietWindow.shift()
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
      // Capture and hardware playback must both be ready before metered admission.
      if (!ready || !ws || ws.readyState !== WebSocket.OPEN) return
      if (ws.bufferedAmount > 64000) { ws.close(4000, 'Slow transport'); return }
      ws.send(data)
    }
    await new Promise<void>((resolve, reject) => {
      let failures = 0
      let settled = false
      firstHandshakeCancel = () => reject(new DOMException('Call cancelled.', 'AbortError'))
      function accept() {
        settled = true
        firstHandshakeCancel = undefined
        failures = 0
        resolve()
      }
      function attach() {
        if (stopped) return
        ws = new WebSocket(address)
        socket = ws
        ws.binaryType = 'arraybuffer'
        acknowledged = false
        providerReady = false
        ready = false
        const timeout = window.setTimeout(() => { if (ws.readyState < WebSocket.CLOSING) ws.close(4000) }, 35000)
        ws.onopen = () => ws.send(JSON.stringify(
          {type: 'auth', sessionId: options.sessionId, token: options.token, audioHandshake: 1, clientId}))
        ws.onmessage = ({ data }: MessageEvent<string | ArrayBuffer>) => {
          lastServerFrame = performance.now()
          if (typeof data !== 'string') { play(data); return }
          let event: Partial<Omit<VoiceToolEvent, 'type'>> & { type?: string; source?: string; message?: string; resumed?: boolean; ms?: number; turn?: number }
          try { event = JSON.parse(data) } catch { return }
          if (event.type === 'setup_complete') {
            providerReady = true
            acknowledgeAudio()
          } else if (event.type === 'ready') {
            ready = true
            if (!event.resumed) openingTimeout = window.setTimeout(() => { if (ws.readyState === WebSocket.OPEN) ws.close(4000, 'Restarting audio') }, 35000)
            heartbeat = window.setInterval(() => {
              if (ws.readyState !== WebSocket.OPEN || stopped) return
              if (performance.now() - lastServerFrame > 35000) {
                ws.close(4000)
                return
              }
              ws.send(JSON.stringify({ type: 'ping' }))
            }, 15000)
            window.clearTimeout(timeout)
            options.onState?.('listening')
            accept()
          } else if (event.type === 'clear' && event.source === 'gemini-interrupted') {
            clear(context.currentTime)
            blocked = true
            options.onState?.('interrupted')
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
          } else if ((event.type === 'tool_started' || event.type === 'tool_completed') &&
                     typeof event.name === 'string' && typeof event.callId === 'string') {
            options.onToolEvent?.({ ...event, type: event.type, name: event.name, callId: event.callId })
          } else if (event.type === 'notice') {
            if (event.message) options.onNotice?.(event.message)
          } else if (event.type === 'ended') {
            options.onNotice?.(event.message ?? 'Call ended.')
            stop()
          } else if (event.type === 'error') {
            const message = event.message ?? 'Voice session ended.'
            if (!ready) reject(new Error(message))
            fail(message)
          }
        }
        ws.onerror = () => { /* onclose supplies the final transport status */ }
        ws.onclose = ev => {
          window.clearTimeout(timeout)
          window.clearTimeout(openingTimeout)
          window.clearInterval(heartbeat)
          ready = false
          if (stopped) return
          clear()
          if (ev.code !== 1008 && ev.code !== 1000 && failures < 6) {
            failures++
            options.onState?.('connecting')
            options.onNotice?.('Reconnecting to your saved call…')
            retryTimer = window.setTimeout(attach, Math.min(6000, 350 * 2 ** (failures - 1)))
            return
          }
          if (!settled) reject(new Error(ev.reason || 'Voice session could not start.'))
          if (ev.code !== 1000) fail(ev.reason || 'Voice connection ended. Your service record is saved.')
          else stop()
        }
      }
      attach()
    })
    return {
      stop,
      select(input) {
        if (stopped || ws.readyState !== WebSocket.OPEN) return false
        ws.send(JSON.stringify(input))
        return true
      },
      setStressNoise(enabled) {
        capture?.port.postMessage({stress: enabled})
        quietWindow.length = 0
        nextNoiseEstimate = 0
      },
      setMuted(value) {
        muted = value
        if (value) {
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

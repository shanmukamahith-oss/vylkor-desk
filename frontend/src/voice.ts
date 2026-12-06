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
export interface VoiceOptions {
  sessionId: string
  token: string
  dialect?: string
  noiseFilter: boolean
  onState?: (state: VoiceState) => void
  onLevel?: (level: number) => void
  onLatency?: (ms: number) => void
  onError?: (message: string) => void
  onNotice?: (message: string) => void
  onToolEvent?: (event: VoiceToolEvent) => void
}
export interface VoiceConnection {
  stop(): void
  setMuted(muted: boolean): void
  setNoiseFilter(enabled: boolean): Promise<void>
  setAmbientNoise(enabled: boolean): void
  interrupt(): void
}

export async function connectVoice(options: VoiceOptions): Promise<VoiceConnection> {
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) {
    throw new Error('Microphone streaming requires HTTPS or localhost and Web Audio support.')
  }
  options.onState?.('connecting')
  const context = new AudioContext()
  const playback = new Set<AudioBufferSourceNode>()
  let scheduledUntil = 0
  let blocked = false
  let muted = false
  let stopped = false
  let ready = false
  let socket: WebSocket | undefined
  let stream: MediaStream | undefined
  let capture: AudioWorkletNode | undefined
  let reportedError = false
  let standby = false
  let lastServerFrame = performance.now()
  let heartbeat: number | undefined
  const clear = () => {
    for (const source of playback) {
      source.onended = null
      source.stop()
      source.disconnect()
    }
    playback.clear()
    scheduledUntil = context.currentTime
  }
  const stop = () => {
    if (stopped) return
    stopped = true
    window.clearInterval(heartbeat)
    clear()
    if (capture) {
      capture.port.onmessage = null
      capture.disconnect()
      capture.port.close()
    }
    stream?.getTracks().forEach(track => track.stop())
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
  const interrupt = () => {
    clear()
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
    source.connect(context.destination)
    playback.add(source)
    source.onended = () => {
      playback.delete(source)
      source.disconnect()
      if (!stopped && !playback.size) options.onState?.(standby ? 'standby' : 'listening')
    }
    const start = Math.max(context.currentTime, scheduledUntil)
    source.start(start)
    scheduledUntil = start + buffer.duration
    options.onState?.(standby ? 'standby' : 'speaking')
  }
  try {
    await context.resume()
    // Request access before opening a metered connection.
    stream = await navigator.mediaDevices.getUserMedia({ audio: {
      channelCount: 1, noiseSuppression: options.noiseFilter,
      echoCancellation: true, autoGainControl: true,
    } })
    await context.audioWorklet.addModule('/vylkor-audio.js')
    capture = new AudioWorkletNode(context, 'vylkor-capture-16k')
    context.createMediaStreamSource(stream).connect(capture)
    // The capture worklet outputs silence while forwarding microphone frames.
    capture.connect(context.destination)
    const address = new URL('/ws/voice', location.href)
    address.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const ws = new WebSocket(address)
    socket = ws
    ws.binaryType = 'arraybuffer'
    let nextMeter = 0
    let voiceFrames = 0
    capture.port.onmessage = ({ data }: MessageEvent<ArrayBuffer>) => {
      if (stopped || !ready || muted || ws.readyState !== WebSocket.OPEN) return
      const pcm = new Int16Array(data)
      let squares = 0
      for (const sample of pcm) squares += (sample / 32768) ** 2
      const rms = Math.sqrt(squares / Math.max(1, pcm.length))
      voiceFrames = rms > 0.022 ? voiceFrames + 1 : 0
      if (voiceFrames >= 2 && playback.size && !blocked) interrupt()
      const now = performance.now()
      if (now >= nextMeter) {
        options.onLevel?.(Math.min(1, rms * 8))
        nextMeter = now + 60
      }
      if (ws.bufferedAmount > 64000) { fail('Voice connection is too slow to stream in real time.'); return }
      ws.send(data)
    }
    await new Promise<void>((resolve, reject) => {
      const timeout = window.setTimeout(() => reject(new Error('Voice connection timed out.')), 15000)
      ws.onopen = () => ws.send(JSON.stringify({ type: 'auth', sessionId: options.sessionId, token: options.token }))
      ws.onmessage = ({ data }: MessageEvent<string | ArrayBuffer>) => {
        lastServerFrame = performance.now()
        if (typeof data !== 'string') { play(data); return }
        let event: Partial<Omit<VoiceToolEvent, 'type'>> & { type?: string; message?: string; ms?: number }
        try { event = JSON.parse(data) } catch { return }
        if (event.type === 'ready') {
          ready = true
          heartbeat = window.setInterval(() => {
            if (ws.readyState !== WebSocket.OPEN || stopped) return
            if (performance.now() - lastServerFrame > 35000) {
              fail('Voice connection lost. Reconnect from the voice panel. Your saved session is available.')
              return
            }
            ws.send(JSON.stringify({ type: 'ping' }))
          }, 12000)
          window.clearTimeout(timeout)
          options.onState?.(standby ? 'standby' : 'listening')
          resolve()
        } else if (event.type === 'clear') {
          clear()
          blocked = true
          options.onState?.(standby ? 'standby' : 'interrupted')
        } else if (event.type === 'audio_start') {
          blocked = false
        } else if (event.type === 'latency' && typeof event.ms === 'number') {
          options.onLatency?.(event.ms)
        } else if (event.type === 'handoff') {
          standby = true
          clear()
          blocked = true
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
      setMuted(value) {
        muted = value
        if (value) {
          options.onLevel?.(0)
          if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'end_input' }))
        }
      },
      async setNoiseFilter(value) {
        await stream?.getAudioTracks()[0]?.applyConstraints({ noiseSuppression: value, echoCancellation: true })
      },
      setAmbientNoise(value) { capture?.port.postMessage({ ambient: value }) },
    }
  } catch (err) {
    stop()
    throw err
  }
}

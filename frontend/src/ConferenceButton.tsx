import { useEffect, useRef, useState } from 'react'
import { connectVoice, unlockCallAudio, type VoiceConnection } from './voice'

export function ConferenceButton({sessionId, onError}: {sessionId: string; onError?: (message: string) => void}) {
  const controller = useRef<AbortController | null>(null)
  const connection = useRef<VoiceConnection | null>(null)
  const [status, setStatus] = useState<'idle' | 'joining' | 'live'>('idle')
  const [error, setError] = useState('')
  const [muted, setMuted] = useState(false)
  const [received, setReceived] = useState({current: -96, peak: -96})
  useEffect(() => {
    setError('')
    setStatus('idle')
    return () => {
      controller.current?.abort()
      connection.current?.stop()
      controller.current = null
      connection.current = null
    }
  }, [sessionId])
  async function join() {
    if (controller.current) return
    const current = new AbortController()
    controller.current = current
    setError('')
    setStatus('joining')
    setMuted(false)
    setReceived({current: -96, peak: -96})
    try {
      const voice = await connectVoice({
        sessionId, token: '', humanOperator: true, signal: current.signal,
        onReceivedAudio: amplitude => {
          if (current.signal.aborted) return
          const level = Math.max(-96, Math.round(20 * Math.log10(Math.max(amplitude, .000015))))
          setReceived(previous => previous.current === level ? previous : {current: level, peak: Math.max(previous.peak, level)})
        },
        onConference: active => { if (!current.signal.aborted && active) setStatus('live') },
        onState: state => {
          if (!current.signal.aborted && state === 'closed') {
            controller.current = null
            setStatus('idle')
          }
        },
        onError: message => { if (!current.signal.aborted) { setError(message); onError?.(message) } },
      }, unlockCallAudio())
      if (current.signal.aborted) voice.stop()
      else connection.current = voice
    } catch {
      if (current.signal.aborted) return
      controller.current = null
      setStatus('idle')
      const message = 'Could not join the customer audio. Check microphone access and whether the caller is connected.'
      setError(message)
      onError?.(message)
    }
  }
  function leave() {
    controller.current?.abort()
    connection.current?.stop()
    controller.current = null
    connection.current = null
    setStatus('idle')
  }
  return <div className="conference-control">
    {status === 'live' && <p role="status"><strong>Live with Supervisor / Technical Specialist · AI Muted</strong></p>}
    {status === 'live' && <div className="operator-receive-level">
      <label>Caller audio <meter min={-96} max={0} low={-55} high={-12} optimum={-20} value={received.current} /></label>
      <small>{received.peak <= -96 ? 'Waiting for caller audio' : `Peak ${received.peak} dBFS`}</small>
    </div>}
    {status === 'live' && <button type="button" aria-pressed={muted} onClick={() => {
      connection.current?.setMuted(!muted)
      setMuted(!muted)
    }}>{muted ? 'Unmute operator microphone' : 'Mute operator microphone'}</button>}
    {error && <p role="alert">{error}</p>}
    {status === 'idle' ? <button type="button" onClick={join}>Join Live Voice Call</button> :
      <button type="button" onClick={leave}>{status === 'joining' ? 'Cancel voice connection' : 'Leave voice call'}</button>}
  </div>
}

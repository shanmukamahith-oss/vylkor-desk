import { useEffect, useRef, useState } from 'react'
import { connectVoice, unlockCallAudio, type VoiceConnection } from './voice'

export function ConferenceButton({sessionId, onError}: {sessionId: string; onError?: (message: string) => void}) {
  const controller = useRef<AbortController | null>(null)
  const connection = useRef<VoiceConnection | null>(null)
  const [status, setStatus] = useState<'idle' | 'joining' | 'live'>('idle')
  const [error, setError] = useState('')
  const [muted, setMuted] = useState(false)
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
    try {
      const voice = await connectVoice({
        sessionId, token: '', humanOperator: true, signal: current.signal,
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
    {status === 'live' && <button type="button" aria-pressed={muted} onClick={() => {
      connection.current?.setMuted(!muted)
      setMuted(!muted)
    }}>{muted ? 'Unmute operator microphone' : 'Mute operator microphone'}</button>}
    {error && <p role="alert">{error}</p>}
    {status === 'idle' ? <button type="button" onClick={join}>Join Live Voice Call</button> :
      <button type="button" onClick={leave}>{status === 'joining' ? 'Cancel voice connection' : 'Leave voice call'}</button>}
  </div>
}

import { useEffect, useRef, useState } from "react";
import { Phone, AudioLines } from "lucide-react";
import { errorMessage, request } from "./session";

import type { PhoneChannels } from "./session";

type Code = { code: string; expiresInSeconds: number; phoneEnding: string };
const label = "US Hotline · Google Telephony Platform";

export default function Hotline({
  channels,
  onBrowserCall,
  card = false,
  canVerify = false,
}: {
  channels: PhoneChannels;
  onBrowserCall?: () => void;
  card?: boolean;
  canVerify?: boolean;
}) {
  const [code, setCode] = useState<Code | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (!code) return;
    const timer = window.setTimeout(() => {
      setCode(null);
      setError("This code expired. Request a new one.");
    }, code.expiresInSeconds * 1000);
    return () => window.clearTimeout(timer);
  }, [code]);

  async function verify() {
    setBusy(true);
    setError("");
    try {
      const result = await request<Code>("/api/me/phone-code", { data: {} });
      if (dialog.current?.open) setCode(result);
    } catch (e) {
      if (dialog.current?.open) setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  const number = channels.hotline && /^\+1[2-9][0-9]{9}$/.test(channels.hotline) ? channels.hotline : null;
  const india = channels.indiaHotline && /^\+91[1-9][0-9]{9}$/.test(channels.indiaHotline) ? channels.indiaHotline : null;
  const dialLink = number && (
    <a className="hotline-link" href={"tel:" + number}>
      <Phone size={17} aria-hidden="true" />
      <span>
        <span className="hotline-label">{label}</span>
        <strong>{number.replace(/^(\+1)(\d{3})(\d{3})(\d{4})$/, "$1 ($2) $3-$4")}</strong>
      </span>
    </a>
  );

  const browserButton = <button type="button" className="india-call-btn" onClick={onBrowserCall}>
    <AudioLines size={17}/><span><small>India calling · Zero ISD charges</small>
    <strong>Start Instant Browser Voice Call</strong>
    {!card && <small className="header-routing">{channels.indiaTransferAvailable && "+91 specialist/supervisor transfer · "}
      {channels.indiaSipUri ? "Virtual SIP configured" : "Virtual SIP-ready"}</small>}</span></button>;
  const options = <div className="hotline-options">{dialLink}{india && <a className="hotline-link" href={"tel:" + india}>
    <Phone size={17}/><span><small>India Hotline</small><strong>{india}</strong></span></a>}{browserButton}</div>;

  if (card) return <section className="card hotline-card" aria-label="Phone support">
    {options}
    <p>The US hotline is open 24/7 to callers in the US and India. Your telephone carrier’s rates apply. Browser calls use your internet connection.</p>
    <div className="channel-notes">
      {channels.indiaTransferAvailable && <span>+91 specialist and supervisor transfer</span>}
      <span>{channels.indiaSipUri ? "India Virtual SIP configured" : "India Virtual SIP-ready"}</span>
    </div>
  </section>;

  return (
    <div className="hotline">
      {options}
      {canVerify && (
        <>
          <button className="text-link" onClick={() => dialog.current?.showModal()}>Verify phone call</button>
          <dialog className="call-verification" ref={dialog} aria-labelledby="verify-phone-title"
            onClose={() => { setCode(null); setError(""); }}>
            <h2 id="verify-phone-title">Verify your phone call</h2>
            <p>Call the hotline from your saved phone number. When Vylkor asks, give it the one-time code.</p>
            {code && <p role="status">For your number ending in {code.phoneEnding}
              <strong className="phone-code">{code.code}</strong>Valid for five minutes.</p>}
            {error && <p role="alert">{error}</p>}
            <button className="primary-btn" onClick={() => void verify()} disabled={busy}>
              {busy ? "Requesting…" : code ? "Replace code" : "Get code"}
            </button>
            <button className="neutral-btn" onClick={() => dialog.current?.close()}>Close</button>
          </dialog>
        </>
      )}
    </div>
  );
}

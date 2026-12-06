import { useEffect, useRef, useState } from "react";
import { Phone } from "lucide-react";
import { errorMessage, request } from "./session";

type Code = {code: string; expiresInSeconds: number; phoneEnding: string};

export default function Hotline({ canVerify = false }: { canVerify?: boolean }) {
  const [number, setNumber] = useState("");
  const [code, setCode] = useState<Code | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    void request<{hotline: string | null}>("/api/phone", {signal: controller.signal})
      .then(({hotline}) => setNumber(hotline || "")).catch(() => {});
    return () => controller.abort();
  }, []);
  useEffect(() => {
    if (!code) return;
    const timer = window.setTimeout(() => {setCode(null); setError("This code expired. Request a new one.");}, code.expiresInSeconds * 1000);
    return () => window.clearTimeout(timer);
  }, [code]);
  async function verify() {
    setBusy(true);
    setError("");
    try { setCode(await request<Code>("/api/me/phone-code", {method:"POST",data:{}})); }
    catch (e) { setError(errorMessage(e)); }
    finally {setBusy(false);}
  }
  if (!number) return null;
  return <div className="hotline">
    <a className="text-link" href={"tel:"+number} aria-label={"Google-hosted US support hotline "+number}>
      <Phone size={16}/> {number.replace(/^(\+1)(\d{3})(\d{3})(\d{4})$/, "$1 ($2) $3-$4")}
    </a>
    {canVerify && <><button className="text-link" onClick={() => dialog.current?.showModal()}>Verify phone call</button>
      <dialog className="call-verification" ref={dialog} onClose={() => {setCode(null);setError("");}}>
        <h2>Verify your phone call</h2>
        <p>Call the hotline from your saved phone number. When Vylkor asks, give it the one-time code.</p>
        {code && <p role="status">For your number ending in {code.phoneEnding} <strong className="phone-code">{code.code}</strong>Valid for five minutes.</p>}
        {error && <p role="alert">{error}</p>}
        <button className="primary-btn" onClick={() => void verify()} disabled={busy}>{busy?"Requesting…":code?"Replace code":"Get code"}</button>
        <button className="neutral-btn" onClick={() => dialog.current?.close()}>Close</button>
      </dialog></>}
  </div>;
}

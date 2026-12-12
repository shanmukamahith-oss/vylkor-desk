import { useCallback, useEffect, useRef, useState } from "react";
import {
  AudioLines,
  CalendarClock,
  Settings2,
  Wrench,
  ChevronRight,
  CircleAlert,
  Cpu,
  Headphones,
  LogOut,
  Menu,
  Ticket,
  UserRound,
  X,
} from "lucide-react";
import { Brand, Footer, Welcome } from "./Identity";
import { ProfileForm, profileComplete } from "./Profile";
import Hotline from "./Hotline";
import AdminCenter from "./AdminCenter";
import { CustomerJobs, Technician } from "./Jobs";
import { CallbackDialog, CallbackList, ScheduleCall, useRingAlerts } from "./Callbacks";
import { useDeskData } from "./operations";
import type { Callback, Items } from "./operations";
import { stopAllVoice, type unlockCallAudio } from "./voice";
import "./operations.css";
import History from "./History";
import DeviceNode from "./DeviceNode";
import { VoicePanel } from "./VoicePanel";
import type { VoicePanelControls } from "./VoicePanel";
import Supervisor from "./Supervisor";
import { ApiError, errorMessage, readAccount, rememberCsrf, request } from "./session";
import type { Account, PhoneChannels } from "./session";

type Page = "desk" | "tickets" | "profile" | "inbox" | "device-node" | "schedule" | "admin" | "technician";
const links = [
  { key: "desk", title: "Service desk", Icon: AudioLines },
  { key: "schedule", title: "Schedule a call", Icon: CalendarClock },
  { key: "tickets", title: "My tickets & bookings", Icon: Ticket },
  { key: "profile", title: "My profile", Icon: UserRound },
  { key: "inbox", title: "Supervisor inbox", Icon: Headphones },
  { key: "technician", title: "Technician portal", Icon: Wrench },
  { key: "admin", title: "Admin Control Center", Icon: Settings2 },
  { key: "device-node", title: "Connected device node", Icon: Cpu },
] as const;
function selectedPage(): Page {
  const hash = location.hash.slice(1);
  if (links.some((link) => link.key === hash)) return hash as Page;
  const path = location.pathname.split("/")[1];
  if (links.some(link => link.key === path)) return path as Page;
  const p = new URLSearchParams(location.search);
  return p.has("escalation") || p.get("view") === "inbox" ? "inbox" : "desk";
}
function resetBrowser() {
  stopAllVoice();
  try { window.google?.accounts.id.disableAutoSelect(); } catch { /* Identity may already be unloaded. */ }
  for (const name of ["localStorage", "sessionStorage"] as const) {
    try { window[name].clear(); } catch { /* Storage is optional. */ }
  }
}
function Portal({
  account,
  hotline,
  refresh,
}: {
  account: Account;
  hotline: PhoneChannels;
  refresh: () => Promise<void>;
}) {
  const user = account.user!,
    role = user.role || (user.isSupervisor || account.isSupervisor ? "supervisor" : "customer"),
    supervisor = role === "supervisor" || role === "admin",
    technician = role === "technician" || supervisor,
    complete = profileComplete(account.profile);
  const [signingOut, setSigningOut] = useState(false);
  const [requested, setRequested] = useState<Page>(selectedPage),
    [nav, setNav] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [flash, setFlash] = useState("");
  const allowed = (key: Page) => key === "inbox" || key === "admin" ? supervisor : key === "technician" ? technician : true;
  const canOpen = (key: Page) => complete || ["profile", "device-node", "admin", "technician", "inbox"].includes(key);
  const page = role === "technician" && requested === "inbox" ? "technician" : allowed(requested) && canOpen(requested) ? requested : complete ? "desk" : "profile";
  const callPanel = useRef<VoicePanelControls>(null);
  const callbacks = useDeskData<Items<Callback>>("/api/callbacks", "stream", !signingOut);
  const [editing, setEditing] = useState<Callback | null>(null);
  const [dismissed, setDismissed] = useState<string[]>([]);
  const deepId = new URLSearchParams(location.search).get("callback");
  const rows = callbacks.data?.items;
  const linked = rows?.find(c => c.id === deepId);
  const ringing = complete && !signingOut ? rows?.find(c => c.id === deepId && c.status === "ringing" && !dismissed.includes(c.id + c.slot))
    ?? rows?.find(c => c.status === "ringing" && !dismissed.includes(c.id + c.slot)) : undefined;
  const alerts = useRingAlerts(!editing && ringing ? ringing.id : undefined, signingOut);
  function clearLink() {
    if (!deepId) return;
    const url = new URL(location.href); url.searchParams.delete("callback"); url.searchParams.delete("answer");
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  }
  function dismiss() {
    if (ringing) setDismissed(prev => [...prev, ringing.id + ringing.slot]);
    setEditing(null); clearLink();
  }
  function answer(item: Callback, audio?: ReturnType<typeof unlockCallAudio>) {
    dismiss(); go("desk"); callPanel.current?.answer(item.id, audio);
  }
  function instantCall() {
    if (!complete) { go("profile"); return; }
    go("desk"); callPanel.current?.start();
  }
  const go = useCallback((next: Page) => {
    setRequested(next);
    setNav(false);
    setFlash("");
    location.hash = next;
    window.scrollTo({ top: 0, behavior: "instant" });
  }, []);
  useEffect(() => {
    const change = () => {
      setRequested(selectedPage());
      setNav(false);
    };
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  useEffect(() => {
    if (!nav) return;
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape") setNav(false);
    };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [nav]);
  async function signedOut() {
    if (busy) return;
    callPanel.current?.stop();
    resetBrowser(); setSigningOut(true); setError(""); setBusy(true);
    try {
      try { await request("/api/auth/logout", { data: {} }); }
      catch (e) {
        if (!(e instanceof ApiError && [401, 403].includes(e.status))) throw e;
        const auth = await readAccount();
        if (auth.user) await request("/api/auth/logout", { data: {} });
      }
      rememberCsrf("");
      try { const c = new BroadcastChannel("vylkor-auth"); c.postMessage("signed-out"); c.close(); } catch { /* Older browsers */ }
      try { localStorage.setItem("vylkor.signed-out", crypto.randomUUID()); localStorage.removeItem("vylkor.signed-out"); } catch { /* Optional storage fallback */ }
      window.location.replace("/");
    } catch (e) { setError("Voice is disconnected. " + errorMessage(e)); setBusy(false); }
  }
  const active = links.find(l => l.key === page)!;
  const modalItem = editing ?? ringing;
  if (signingOut) return <main className="load-screen" aria-live="polite"><h1>Signing out</h1>
    {error && <><p role="alert">{error}</p><button className="neutral-btn" onClick={() => void signedOut()}>Retry sign out</button></>}</main>;
  return (
    <div className="portal">
      <header className="portal-header">
        <Brand />
        <Hotline channels={hotline} canVerify={complete} onBrowserCall={instantCall} />
        <div className="portal-head-actions">
          <span className="user-name">{user.name || user.email}</span>
          <button
            className="icon-btn"
            title="Sign out"
            aria-label="Sign out"
            disabled={busy}
            onClick={signedOut}
          >
            <LogOut size={17} />
          </button>
          <button
            className="icon-btn mobile-toggle"
            aria-label={
              nav ? "Close account navigation" : "Open account navigation"
            }
            aria-expanded={nav}
            onClick={() => setNav((v) => !v)}
          >
            {nav ? <X size={19} /> : <Menu size={19} />}
          </button>
        </div>
      </header>
      <div className="portal-body">
        <aside className={"side-nav" + (nav ? " opened" : "")}>
          <span className="side-label">{role === "customer" ? "Your account" : role + " workspace"}</span>
          <nav aria-label="Account navigation">
            {links
              .filter(l => allowed(l.key))
              .map(({ key, title, Icon }) => key === "device-node" ? (
                <a key={key} className="node-nav-link" href="/device-node" target={page === key ? "_self" : "_blank"}
                  rel="noopener noreferrer" aria-current={page === key ? "page" : undefined}>
                  <Icon size={18} />{title}
                </a>
              ) : (
                <button
                  key={key}
                  onClick={() => go(key)}
                  disabled={!canOpen(key)}
                  aria-current={page === key ? "page" : undefined}
                >
                  <Icon size={18} />
                  {title}
                  {page === key && <ChevronRight size={14} />}
                </button>
              ))}
          </nav>
          <button className="sidebar-logout text-btn" onClick={() => void signedOut()}><LogOut size={15}/>Sign out</button>
        </aside>
        <main
          id="main-content"
          className="portal-main"
          aria-label={active.title}
        >
          {error && (
            <p className="error-text" role="alert">
              {error}
            </p>
          )}
          {alerts.error && <p className="error-text" role="alert">{alerts.error}</p>}
          {deepId && rows && !ringing && !editing && <p className="note" role="status">
            {linked?.status === "scheduled" ? "Your callback is scheduled. The Answer button will appear when the call is ready." :
              linked?.status === "answered" && linked.answerChannel === "web" ? <button className="text-btn" onClick={() => answer(linked)}>Resume callback</button> :
              "There is no incoming call for this link on your signed-in account."}</p>}
          {flash && (
            <p className="success-note" role="status">
              {flash}
            </p>
          )}
          {complete && account.profile && (
            <div hidden={page !== "desk"}>
              <VoicePanel
                ref={callPanel}
                uid={user.uid}
                supervisor={supervisor}
                hotline={hotline}
                onSchedule={() => go("schedule")}
                profile={account.profile}
                onProfile={() => go("profile")}
              />
            </div>
          )}
          {page === "profile" && (
            <ProfileForm
              user={user}
              profile={account.profile}
              onSaved={async () => {
                await refresh();
                go("desk");
                setFlash("Your service profile has been saved.");
              }}
            />
          )}
          {page === "schedule" && account.profile && <ScheduleCall email={user.email} phone={account.profile.phone}
            onAlerts={() => void alerts.enable()} alertsEnabled={alerts.enabled} onSaved={callbacks.refresh}/>}
          {page === "admin" && supervisor && <AdminCenter admin={role === "admin"}/>}
          {page === "technician" && technician && <Technician initialRef={new URLSearchParams(location.search).get("escalation") || ""}/>}
          {page === "device-node" && <DeviceNode />}
          {page === "tickets" && (<>
            <History
              onService={() => go("desk")}
              onRejoin={(reference) => {
                go("desk");
                callPanel.current?.rejoin(reference);
              }}
            />
            <CustomerJobs/>
            <CallbackList items={rows} error={callbacks.error} onReschedule={setEditing} onAnswer={answer}/>
          </>)}
          {page === "inbox" && supervisor && (
            <Supervisor
              initialRef={
                new URLSearchParams(location.search)
                  .get("escalation")
                  ?.slice(0, 150) || ""
              }
            />
          )}
        </main>
      </div>
      {modalItem && <CallbackDialog key={modalItem.id + String(!!editing)} item={modalItem}
        reschedule={!!editing} autoAnswer={!editing && modalItem.id === deepId && new URLSearchParams(location.search).get("answer") === "1"}
        onClose={dismiss} onAnswer={audio => { if (ringing) answer(ringing, audio); }} onSaved={callbacks.refresh}/>}
      <Footer />
    </div>
  );
}
export default function App() {
  const [account, setAccount] = useState<Account | null>(null),
    [error, setError] = useState(""),
    [retry, setRetry] = useState(0);
  const [hotline, setHotline] = useState<PhoneChannels>({ hotline: null });
  useEffect(() => {
    const ctl = new AbortController();
    void request<PhoneChannels>("/api/phone", { signal: ctl.signal })
      .then(data => { if (!ctl.signal.aborted) setHotline(data); })
      .catch(() => {});
    return () => ctl.abort();
  }, []);
  useEffect(() => {
    function logout() { resetBrowser(); rememberCsrf(""); window.location.replace("/"); }
    let channel: BroadcastChannel | undefined;
    try { channel = new BroadcastChannel("vylkor-auth"); channel.onmessage = e => { if (e.data === "signed-out") logout(); }; } catch { /* Optional */ }
    const storage = (e: StorageEvent) => { if (e.key === "vylkor.signed-out" && e.newValue) logout(); };
    window.addEventListener("storage", storage);
    return () => { window.removeEventListener("storage", storage); channel?.close(); };
  }, []);
  const refresh = useCallback(async () => {
    const next = await readAccount();
    setAccount(next);
    setError("");
  }, []);
  useEffect(() => {
    const ctl = new AbortController();
    void readAccount(ctl.signal)
      .then((data) => {
        if (!ctl.signal.aborted) {
          setAccount(data);
          setError("");
        }
      })
      .catch((e) => {
        if (!ctl.signal.aborted) setError(errorMessage(e));
      });
    return () => ctl.abort();
  }, [retry]);
  useEffect(() => {
    const expired = () => {
      resetBrowser(); setAccount(null);
      setRetry((v) => v + 1);
    };
    window.addEventListener("vylkor-session-expired", expired);
    return () => window.removeEventListener("vylkor-session-expired", expired);
  }, []);
  return (
    <>
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      {account?.user ? (
        <Portal
          key={account.user.uid}
          account={account}
          hotline={hotline}
          refresh={refresh}
        />
      ) : account ? (
        <Welcome account={account} hotline={hotline} onSignedIn={refresh} />
      ) : (
        <div className="public-site">
          <header className="public-header">
            <Brand />
          </header>
          <main id="main-content" className="load-screen">
            {error ? (
              <>
                <CircleAlert size={24} />
                <h1>Connection unavailable</h1>
                <p role="alert">{error}</p>
                <button
                  className="primary-btn"
                  onClick={() => {
                    setError("");
                    setRetry((v) => v + 1);
                  }}
                >
                  Try again
                </button>
              </>
            ) : (
              <p role="status">Opening service desk…</p>
            )}
          </main>
        </div>
      )}
    </>
  );
}

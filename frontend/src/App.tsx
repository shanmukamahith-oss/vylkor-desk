import { useCallback, useEffect, useRef, useState } from "react";
import {
  AudioLines,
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
import History from "./History";
import DeviceNode from "./DeviceNode";
import { VoicePanel } from "./VoicePanel";
import type { VoicePanelControls } from "./VoicePanel";
import Supervisor from "./Supervisor";
import { errorMessage, readAccount, request } from "./session";
import type { Account } from "./session";

type Page = "desk" | "tickets" | "profile" | "inbox" | "device-node";
const links = [
  { key: "desk", title: "Service desk", Icon: AudioLines },
  { key: "tickets", title: "My tickets & bookings", Icon: Ticket },
  { key: "profile", title: "My profile", Icon: UserRound },
  { key: "inbox", title: "Supervisor inbox", Icon: Headphones },
  { key: "device-node", title: "Connected device node", Icon: Cpu },
] as const;
function selectedPage(): Page {
  const hash = location.hash.slice(1);
  if (links.some((link) => link.key === hash)) return hash as Page;
  if (location.pathname.replace(/\/$/, "") === "/device-node") return "device-node";
  const p = new URLSearchParams(location.search);
  return p.has("escalation") || p.get("view") === "inbox" ? "inbox" : "desk";
}
function Portal({
  account,
  hotline,
  refresh,
  onSignedOut,
}: {
  account: Account;
  hotline: string | null;
  refresh: () => Promise<void>;
  onSignedOut: () => Promise<void>;
}) {
  const user = account.user!,
    supervisor = Boolean(user.isSupervisor || account.isSupervisor),
    complete = profileComplete(account.profile);
  const [requested, setRequested] = useState<Page>(selectedPage),
    [nav, setNav] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [flash, setFlash] = useState("");
  const page =
    requested === "inbox" && supervisor
      ? "inbox"
      : !complete && requested !== "device-node"
        ? "profile"
        : requested === "inbox"
          ? "desk"
          : requested;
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
    setError("");
    setBusy(true);
    try {
      await request("/api/auth/logout", { method: "POST", data: {} });
      try {
        sessionStorage.removeItem("vylkor.call." + user.uid);
      } catch {
        /* Tab storage may be disabled. */
      }
      window.google?.accounts.id.disableAutoSelect();
      await onSignedOut();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  const active = links.find((l) => l.key === page)!;
  const callPanel = useRef<VoicePanelControls>(null);
  return (
    <div className="portal">
      <header className="portal-header">
        <Brand />
        <Hotline number={hotline} canVerify={complete} />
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
          <span className="side-label">Your account</span>
          <nav aria-label="Account navigation">
            {links
              .filter((l) => l.key !== "inbox" || supervisor)
              .map(({ key, title, Icon }) => key === "device-node" ? (
                <a key={key} className="node-nav-link" href="/device-node" target={page === key ? "_self" : "_blank"}
                  rel="noopener noreferrer" aria-current={page === key ? "page" : undefined}>
                  <Icon size={18} />{title}
                </a>
              ) : (
                <button
                  key={key}
                  onClick={() => go(key)}
                  disabled={!complete && key !== "profile" && key !== "inbox"}
                  aria-current={page === key ? "page" : undefined}
                >
                  <Icon size={18} />
                  {title}
                  {page === key && <ChevronRight size={14} />}
                </button>
              ))}
          </nav>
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
          {page === "device-node" && <DeviceNode />}
          {page === "tickets" && (
            <History
              onService={() => go("desk")}
              onRejoin={(reference) => {
                go("desk");
                callPanel.current?.rejoin(reference);
              }}
            />
          )}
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
      <Footer />
    </div>
  );
}
export default function App() {
  const [account, setAccount] = useState<Account | null>(null),
    [error, setError] = useState(""),
    [retry, setRetry] = useState(0);
  const [hotline, setHotline] = useState<string | null>(null);
  useEffect(() => {
    const ctl = new AbortController();
    void request<{ hotline: string | null }>("/api/phone", { signal: ctl.signal })
      .then(({ hotline: value }) => {
        if (!ctl.signal.aborted && typeof value === "string" && /^\+1[2-9][0-9]{9}$/.test(value)) setHotline(value);
      })
      .catch(() => {});
    return () => ctl.abort();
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
      setAccount(null);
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
          onSignedOut={async () => {
            location.hash = "";
            await refresh();
          }}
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

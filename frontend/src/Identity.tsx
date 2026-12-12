import { useEffect, useRef, useState } from "react";
import {
  AirVent,
  ArrowDownRight,
  AudioLines,
  CalendarCheck2,
  Cpu,
  Droplets,
  Fan,
  Microwave,
  Refrigerator,
  Tv,
  WashingMachine,
  Wrench,
  BatteryCharging,
  Heater,
  CookingPot,
  Waves,
} from "lucide-react";
import Hotline from "./Hotline";
import { ApiError, errorMessage, request } from "./session";
import type { Account, PhoneChannels } from "./session";

type IdentityApi = {
  initialize(options: {
    client_id: string;
    nonce: string;
    ux_mode: "popup";
    auto_select: false;
    callback: (result: { credential?: string }) => void;
  }): void;
  renderButton(
    node: HTMLElement,
    options: {
      theme: "filled_black";
      text: "signin_with";
      size: "large";
      shape: "rectangular";
      width: number;
    },
  ): void;
  disableAutoSelect(): void;
};
declare global {
  interface Window {
    google?: { accounts: { id: IdentityApi } };
  }
}
let googleLoad: Promise<IdentityApi> | undefined;
function loadGoogle() {
  if (window.google?.accounts.id)
    return Promise.resolve(window.google.accounts.id);
  if (googleLoad) return googleLoad;
  googleLoad = new Promise<IdentityApi>((resolve, reject) => {
    const js = document.createElement("script");
    js.src = "https://accounts.google.com/gsi/client";
    js.async = true;
    js.referrerPolicy = "strict-origin-when-cross-origin";
    const fail = () => {
      js.remove();
      googleLoad = undefined;
      reject(
        new Error(
          "Google sign-in could not load. Check your connection and try again.",
        ),
      );
    };
    js.onload = () =>
      window.google?.accounts.id ? resolve(window.google.accounts.id) : fail();
    js.onerror = fail;
    document.head.append(js);
  });
  return googleLoad;
}
export const categories = [
  { name: "Air conditioners", detail: "Split and window units", Icon: AirVent },
  { name: "Refrigerators", detail: "Fridges and freezers", Icon: Refrigerator },
  { name: "Televisions", detail: "LED, OLED and smart TVs", Icon: Tv },
  {
    name: "Washing machines",
    detail: "Front and top load",
    Icon: WashingMachine,
  },
  {
    name: "Microwaves & ovens",
    detail: "Microwave and convection",
    Icon: Microwave,
  },
  { name: "Water purifiers", detail: "RO and UV systems", Icon: Droplets },
  { name: "Water heaters", detail: "Geysers and heaters", Icon: Heater },
  {
    name: "Chimneys & hobs",
    detail: "Kitchen ventilation and cooking",
    Icon: CookingPot,
  },
  { name: "Dishwashers", detail: "Built-in and freestanding", Icon: Waves },
  { name: "Coolers & fans", detail: "Air, exhaust and ceiling", Icon: Fan },
  {
    name: "Power systems",
    detail: "Inverters, UPS and stabilizers",
    Icon: BatteryCharging,
  },
  { name: "Motors & pumps", detail: "Home mechanical repairs", Icon: Cpu },
];
export function Brand() {
  return (
    <a className="brand" href="/" aria-label="Vylkor Desk home">
      <img src="/vylkor-mark.svg" width="36" height="36" alt="" />
      <span>
        Vylkor <b>Desk</b>
      </span>
    </a>
  );
}
export function Footer() {
  return (
    <footer className="site-footer">
      <span>Vylkor Desk</span>
      <nav aria-label="Service information">
        <a href="/privacy/">Privacy</a>
        <a href="/terms/">Service information</a>
      </nav>
    </footer>
  );
}
export function Categories() {
  return (
    <section className="services" id="services">
      <div className="section-top">
        <h2>Appliances we service</h2>
      </div>
      <ul className="category-grid">
        {categories.map(({ name, detail, Icon }) => (
          <li key={name}>
            <Icon size={20} strokeWidth={1.7} />
            <div>
              <strong>{name}</strong>
              <small>{detail}</small>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
function GoogleSignIn({
  account,
  onSignedIn,
}: {
  account: Account;
  onSignedIn: () => Promise<void>;
}) {
  const target = useRef<HTMLDivElement>(null);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    let resize: ResizeObserver | undefined;
    const node = target.current;
    if (!node || !account.clientId || !account.nonce) return;
    node.replaceChildren();
    void loadGoogle()
      .then((api) => {
        if (!active) return;
        api.initialize({
          client_id: account.clientId,
          nonce: account.nonce,
          ux_mode: "popup",
          auto_select: false,
          callback: async (result) => {
            if (!active) return;
            if (!result.credential) {
              setError(
                "Google did not return a sign-in credential. Please try again.",
              );
              return;
            }
            setBusy(true);
            setError("");
            try {
              await request("/api/auth/google", {
                data: { credential: result.credential, nonce: account.nonce },
              });
              await onSignedIn();
            } catch (e) {
              if (active) {
                setError(errorMessage(e));
                setBusy(false);
                if (e instanceof ApiError && [401, 403].includes(e.status)) {
                  // A consent popup can outlive the anonymous sign-in challenge.
                  void onSignedIn().catch(() => {});
                }
              }
            }
          },
        });
        // Signed-in pages can be restored before Google's script has been loaded.
        // Apply the account-choice preference again when the public button initializes.
        api.disableAutoSelect();
        let previousWidth = 0;
        const render = () => {
          const width = Math.min(
            306,
            Math.floor(node.getBoundingClientRect().width),
          );
          if (!active || width === previousWidth || !width) return;
          previousWidth = width;
          node.replaceChildren();
          api.renderButton(node, {
            theme: "filled_black",
            text: "signin_with",
            size: "large",
            shape: "rectangular",
            width,
          });
        };
        render();
        resize = new ResizeObserver(render);
        resize.observe(node);
      })
      .catch((e) => {
        if (active) setError(errorMessage(e));
      });
    return () => {
      active = false;
      resize?.disconnect();
      node.replaceChildren();
    };
  }, [account.clientId, account.nonce, onSignedIn, attempt]);
  return (
    <div className="sign-in">
      <div
        className="google-button"
        ref={target}
        aria-label="Sign in with Google"
        inert={busy}
      />
      {busy && <p role="status">Signing in…</p>}
      {(!account.clientId || !account.nonce) && (
        <p role="status">
          Google sign-in is temporarily unavailable. Please reload and try
          again.
        </p>
      )}
      {error && (
        <div role="alert" className="error-text">
          {error}{" "}
          <button
            className="text-btn"
            onClick={() => {
              setError("");
              setAttempt((n) => n + 1);
            }}
          >
            Retry
          </button>
        </div>
      )}
    </div>
  );
}
export function Welcome({
  account,
  hotline,
  onSignedIn,
}: {
  account: Account;
  hotline: PhoneChannels;
  onSignedIn: () => Promise<void>;
}) {
  const signIn = useRef<HTMLDivElement>(null);
  function focusSignIn() { signIn.current?.focus(); signIn.current?.scrollIntoView({ behavior: "smooth", block: "center" }); }
  return (
    <div className="public-site">
      <header className="public-header">
        <Brand />
        <Hotline channels={hotline} onBrowserCall={focusSignIn} />
        <a className="text-link" href="#services">
          Our services <ArrowDownRight size={16} />
        </a>
      </header>
      <main id="main-content">
        <section className="welcome">
          <div className="welcome-copy">
            <h1>Home appliance support.</h1>
            <p>
              Talk through an appliance problem, arrange a specialist visit, or
              check an existing repair.
            </p>
            <div ref={signIn} tabIndex={-1} aria-label="Sign in for a browser voice call"><GoogleSignIn account={account} onSignedIn={onSignedIn} /></div>
            <p className="signin-note">
              Sign in to access your service profile and bookings.
            </p>
          </div>
          <div className="welcome-image">
            <img
              src="/service-kitchen.jpg"
              width="970"
              height="647"
              fetchPriority="high"
              alt="A home kitchen with integrated appliances"
            />
          </div>
        </section>
        <section
          className="service-steps"
          aria-label="Customer support options"
        >
          {[
            {
              Icon: AudioLines,
              name: "Voice troubleshooting",
              detail: "Describe the issue in your own words.",
            },
            {
              Icon: Wrench,
              name: "Specialist visits",
              detail: "Book a repair at your service address.",
            },
            {
              Icon: CalendarCheck2,
              name: "Booking updates",
              detail: "Track your ticket and visit time.",
            },
          ].map(({ Icon, name, detail }) => (
            <div key={name}>
              <Icon size={23} />
              <div>
                <strong>{name}</strong>
                <small>{detail}</small>
              </div>
            </div>
          ))}
        </section>
        <Hotline channels={hotline} onBrowserCall={focusSignIn} card />
        <Categories />
      </main>
      <Footer />
    </div>
  );
}

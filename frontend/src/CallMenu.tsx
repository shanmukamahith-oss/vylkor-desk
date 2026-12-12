import { useId } from "react";
import { ArrowUpRight, ChevronDown, Headphones, List, PhoneCall, X } from "lucide-react";
import type { Session } from "./session";
import type { CallInput } from "./voice";
import "./call-menu.css";

const choices = [
  ["1", "Home Appliances Issue"],
  ["2", "Track Already Registered Complaint"],
  ["3", "Book a Technical Visit"],
  ["4", "Smart Diagnosis & Soft Reset"],
  ["5", "Connect with a Technical Specialist"],
  ["6", "Connect with a Supervisor"],
  ["7", "Repeat the Options Menu"],
] as const;
const appliances = [
  ["AC", "AC"], ["refrigerator", "Fridge"], ["television", "TV"],
  ["washing machine", "Washing machine"], ["microwave", "Microwave"],
  ["water purifier", "Water purifier"], ["water heater", "Geyser"],
  ["kitchen chimney and hob", "Chimney / hob"], ["dishwasher", "Dishwasher"],
  ["air cooler and fans", "Cooler / fan"], ["inverter and UPS", "Inverter / UPS"],
  ["motors and water pumps", "Motor / pump"],
];

export function CallMenu({ open, setOpen, onSelect }: {
  open: boolean; setOpen: (value: boolean) => void; onSelect: (input: CallInput) => void;
}) {
  const id = useId();
  return <div className="service-menu" onKeyDown={e => {
    if (e.key === "Escape" && open) {
      setOpen(false);
      e.currentTarget.querySelector<HTMLButtonElement>(".menu-toggle")?.focus();
    }
  }}>
    <button className="menu-toggle" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
      <List size={16}/> Menu <ChevronDown size={15}/>
    </button>
    <section id={id} className="menu-drawer" aria-label="Interactive service menu" hidden={!open}>
      <header><div><h3>Service menu</h3><p>Tap a service or tell us what you need.</p></div>
        <button aria-label="Close service menu" onClick={() => setOpen(false)}><X size={18}/></button></header>
      <div className="menu-choices">{choices.map(([option, label]) =>
        <button key={option} onClick={() => onSelect({ type: "menu_select", option })}>
          <span>{option}</span>{label}
        </button>
      )}</div>
      <details><summary>Choose an appliance</summary><div className="appliance-picks">
        {appliances.map(([value, label]) => <button key={value}
          onClick={() => onSelect({ type: "menu_select", option: "1", appliance: value })}>{label}</button>)}
      </div></details>
    </section>
  </div>;
}

export function HandoffCard({ session, active, onSelect }: {
  session: Session | null; active: boolean; onSelect: (input: CallInput) => void;
}) {
  const offer = session?.handoffOffer;
  const forward = session?.forwarding;
  if (!offer?.active && !forward) return null;
  const role = forward?.target === "specialist" ? "Technical Specialist" : "Supervisor";
  const tel = forward?.phone && /^\+[1-9]\d{7,14}$/.test(forward.phone)
      && forward.telUrl === "tel:" + forward.phone ? forward.telUrl : undefined;
  return <section className="handoff-choice" aria-label="Call forwarding">
    <Headphones size={22}/><div>
      <h2>{forward ? role + " handoff" : "Would you like to speak with someone?"}</h2>
      {forward && <p>{[forward.queue, forward.ticketId, forward.zendeskTicketId && "#ZD-" + String(forward.zendeskTicketId).replace(/^(?:#?ZD-?|#)/i, "")].filter(Boolean).join(" · ")}</p>}
      {forward && tel && <a className="dial-forward" href={tel}><PhoneCall size={16}/>
        Call {role} Now ({forward.phone}) <ArrowUpRight size={15}/></a>}
      {forward && !tel && <p role="status">{forward.status === "callback_requested" ? "A callback has been requested." : "Preparing your handoff…"}</p>}
      {offer?.active && active && <div className="handoff-choices">
        <button onClick={() => onSelect({type: "handoff_select", target: "specialist"})}>Forward to Technical Specialist</button>
        <button onClick={() => onSelect({type: "handoff_select", target: "supervisor"})}>Forward to Supervisor</button>
        <button onClick={() => onSelect({type: "handoff_select", target: "continue"})}>Continue with Vylkor Desk</button>
      </div>}
    </div>
  </section>;
}

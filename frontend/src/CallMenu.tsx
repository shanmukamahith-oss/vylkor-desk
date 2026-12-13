import { useId } from "react";
import { ChevronDown, Headphones, List, X } from "lucide-react";
import type { Session } from "./session";
import type { CallInput } from "./voice";
import "./call-menu.css";

const choices = [
  ["1", "Home Appliances Issue"],
  ["2", "Track Already Registered Complaint"],
  ["3", "Book a Technical Visit"],
  ["4", "Smart Diagnosis & Soft Reset"],
  ["5", "Urgent technical specialist follow-up"],
  ["6", "Urgent supervisor follow-up"],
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
  const contact = session?.priorityContact?.priority === "urgent" ? session.priorityContact : null;
  if (!offer?.active && !contact) return null;
  return <section className="handoff-choice" aria-label="Priority contact">
    <Headphones size={22}/><div>
      <h2>{contact ? contact.queue || "Urgent follow-up" : "Request staff follow-up"}</h2>
      {contact && <>
        <span className="priority-badge">HIGH PRIORITY · URGENT</span>
        <p>{[contact.reference, contact.zendeskTicketId && "#ZD-" + String(contact.zendeskTicketId).replace(/^(?:#?ZD-?|#)/i, "")].filter(Boolean).join(" · ")}</p>
        <p>{contact.alertAccepted ? "Staff have received your request for direct follow-up by phone or email." : "Your request is in the priority queue."}
          {contact.customerAlertAccepted && " A confirmation has been emailed to you."}</p>
      </>}
      {offer?.active && active && <div className="handoff-choices">
        <button onClick={() => onSelect({type: "handoff_select", target: "specialist"})}>Request a technical specialist</button>
        <button onClick={() => onSelect({type: "handoff_select", target: "supervisor"})}>Request a supervisor</button>
        <button onClick={() => onSelect({type: "handoff_select", target: "continue"})}>Continue with Vylkor Desk</button>
      </div>}
    </div>
  </section>;
}

import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  ArrowUpRight,
  Check,
  LocateFixed,
  MapPin,
  ShieldCheck,
  UserRound,
  X,
} from "lucide-react";
import { errorMessage, request } from "./session";
import type { Address, Coordinates, Profile, User } from "./session";

const emptyAddress: Address = {
  line1: "",
  street: "",
  landmark: "",
  city: "",
  state: "",
  pincode: "",
};
const addressFields: { key: keyof Address; label: string; ac?: string }[] = [
  { key: "line1", label: "House or flat number", ac: "address-line1" },
  { key: "street", label: "Street and locality", ac: "address-line2" },
  { key: "landmark", label: "Landmark (optional)", ac: "address-line3" },
  { key: "city", label: "City", ac: "address-level2" },
  { key: "state", label: "State", ac: "address-level1" },
  { key: "pincode", label: "Pincode", ac: "postal-code" },
];
export function profileComplete(profile: Profile | null) {
  return Boolean(
    profile?.name &&
      profile?.phone &&
      profile.address?.line1 &&
      profile.address?.street &&
      profile.address?.city &&
      profile.address?.state &&
      profile.address?.pincode,
  );
}
export function ProfileForm({
  user,
  profile,
  onSaved,
}: {
  user: User;
  profile: Profile | null;
  onSaved: () => Promise<void>;
}) {
  const [name, setName] = useState(profile?.name || user.name);
  const savedPhone = profile?.phone || "";
  const initialCode = !savedPhone || savedPhone.startsWith("+91") ? "+91" : savedPhone.startsWith("+1") ? "+1" : "";
  const [code, setCode] = useState(initialCode);
  const [phone, setPhone] = useState(savedPhone.slice(initialCode.length));
  const [address, setAddress] = useState<Address>({
    ...emptyAddress,
    ...profile?.address,
  });
  const [location, setLocation] = useState<Coordinates | null>(
    profile?.location || null,
  );
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [locating, setLocating] = useState(false),
    [gpsMessage, setGpsMessage] = useState("");
  const mounted = useRef(true);
  const lookup = useRef(0);
  const edits = useRef<Partial<Record<keyof Address, number>>>({});
  const [source, setSource] = useState("");
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      lookup.current += 1;
    };
  }, []);
  const query = location
    ? location.lat + "," + location.lng
    : [
        address.line1,
        address.street,
        address.landmark,
        address.city,
        address.state,
        address.pincode,
      ]
        .filter(Boolean)
        .join(", ");
  function locate() {
    setSource("");
    if (!navigator.geolocation) {
      setGpsMessage(
        "Location is unavailable on this browser. Enter the service address below.",
      );
      return;
    }
    setLocating(true);
    setGpsMessage("Finding your device location…");
    const attempt = ++lookup.current;
    const initialEdits = { ...edits.current };
    const active = () => mounted.current && lookup.current === attempt;
    async function captured(pos: GeolocationPosition) {
      if (!active()) return;
      const pin = { lat: pos.coords.latitude, lng: pos.coords.longitude };
      setLocation(pin);
      setGpsMessage("Pin captured. Looking up the street and locality…");
      try {
        const result = await request<{ address: Partial<Address>; source: string }>(
          "/api/profile/reverse-geocode", { data: pin },
        );
        if (!active()) return;
        setAddress((previous) => {
          const updated = { ...previous };
          for (const { key } of addressFields) {
            const value = result.address[key];
            if (value && edits.current[key] === initialEdits[key]) updated[key] = value;
          }
          return updated;
        });
        setSource(result.source);
        setGpsMessage("Check the suggested address and house or flat number before saving.");
      } catch (error) {
        if (active()) setGpsMessage("Pin captured. " + errorMessage(error));
      } finally {
        if (active()) setLocating(false);
      }
    }
    function position(highAccuracy: boolean) {
      navigator.geolocation.getCurrentPosition(captured, (err) => {
        if (!active()) return;
        if (highAccuracy && (err.code === 2 || err.code === 3)) {
          setGpsMessage("Looking for a location using your network…");
          position(false);
          return;
        }
        setLocating(false);
        setLocation(null);
        setGpsMessage(err.code === 1
          ? "Location permission was declined. Type your address below to preview it in Maps and save."
          : "Your device could not find a location. Type your service address to use it in Maps.");
      }, { enableHighAccuracy: highAccuracy, timeout: 12000, maximumAge: 60000 });
    }
    position(true);
  }
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const raw = phone.trim().replace(/[\s().-]/g, "");
    const prefix = code.slice(1);
    const national = raw.startsWith(code) ? raw.slice(code.length)
      : raw.length === 10 + prefix.length && raw.startsWith(prefix) ? raw.slice(prefix.length) : raw;
    const cleaned = code ? code + national : raw;
    if (!/^\+[1-9]\d{7,14}$/.test(cleaned) || (code && !/^\d{10}$/.test(national))) {
      setError(
        code ? "Enter ten digits for the selected country." : "Include the country code using international E.164 format.",
      );
      return;
    }
    setBusy(true);
    lookup.current += 1;
    setLocating(false);
    setError("");
    try {
      await request("/api/profile", {
        method: "PUT",
        data: {
          name: name.trim(),
          phone: cleaned,
          address: Object.fromEntries(
            Object.entries(address).map(([k, v]) => [k, v.trim()]),
          ),
          location,
        },
      });
      await onSaved();
    } catch (e) {
      if (mounted.current) setError(errorMessage(e));
    } finally {
      if (mounted.current) setBusy(false);
    }
  }
  return (
    <form className="profile-form" onSubmit={save}>
      <div className="page-intro">
        <h1>
          {profileComplete(profile)
            ? "My profile"
            : "Complete your Vylkor profile"}
        </h1>
        <p>
          Your specialist uses these details to reach you and find the service
          address.
        </p>
      </div>
      <fieldset className="card form-card">
        <legend>
          <UserRound size={19} />
          Contact details
        </legend>
        <div className="fields">
          <label>
            Full name
            <input
              required
              maxLength={100}
              autoComplete="name"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <label>
            Verified email
            <input
              readOnly
              type="email"
              autoComplete="email"
              value={user.email}
            />
          </label>
          <label>
            Country calling code
            <select value={code} onChange={event => setCode(event.target.value)}>
              <option value="+91">+91 India</option>
              <option value="+1">+1 US</option>
              <option value="">International E.164</option>
            </select>
          </label>
          <label>
            Mobile phone number
            <input
              required
              type="tel"
              inputMode="tel"
              autoComplete={code ? "tel-national" : "tel"}
              placeholder={code ? "10-digit number" : "+ country code and number"}
              maxLength={24}
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              aria-describedby="phone-help"
            />
            <small id="phone-help">
              {code ? "Your selected country code is added automatically." : "Enter a plus sign, country code and full phone number."}
            </small>
          </label>
        </div>
      </fieldset>
      <fieldset className="card form-card">
        <legend>
          <MapPin size={19} />
          Service address
        </legend>
        <div className="fields">
          {addressFields.map((field) => (
            <label key={field.key}>
              {field.label}
              <input
                value={address[field.key]}
                maxLength={
                  field.key === "pincode"
                    ? 6
                    : field.key === "landmark"
                      ? 120
                      : ["city", "state"].includes(field.key)
                        ? 80
                        : 150
                }
                autoComplete={field.ac}
                required={field.key !== "landmark"}
                inputMode={field.key === "pincode" ? "numeric" : undefined}
                pattern={field.key === "pincode" ? "[1-9][0-9]{5}" : undefined}
                title={
                  field.key === "pincode"
                    ? "Six-digit Indian pincode"
                    : undefined
                }
                onChange={(e) => {
                  const value = e.target.value;
                  edits.current[field.key] = (edits.current[field.key] || 0) + 1;
                  setAddress((prev) => ({
                    ...prev,
                    [field.key]: value,
                  }));
                }}
              />
            </label>
          ))}
        </div>
        <div className="pin-panel">
          <div>
            <strong>
              Navigation pin <span>(optional)</span>
            </strong>
            <small>
              {location
                ? location.lat.toFixed(5) + ", " + location.lng.toFixed(5)
                : "Detect your location to look up the address with Google Maps or OpenStreetMap."}
            </small>
          </div>
          <div className="button-line">
            <button
              type="button"
              className="neutral-btn"
              onClick={locate}
              disabled={locating || busy}
            >
              <LocateFixed size={16} />
              {locating ? "Locating…" : "Detect my location"}
            </button>
            {location && (
              <button
                type="button"
                className="icon-btn"
                aria-label="Remove location pin"
                onClick={() => {
                  lookup.current += 1;
                  setLocating(false);
                  setSource("");
                  setLocation(null);
                  setGpsMessage("Location pin removed.");
                }}
              >
                <X size={16} />
              </button>
            )}
          </div>
          {query.trim() && (
            <a
              href={
                "https://www.google.com/maps/search/?api=1&query=" +
                encodeURIComponent(query)
              }
              target="_blank"
              rel="noopener noreferrer"
            >
              Preview in Google Maps <ArrowUpRight size={14} />
            </a>
          )}
          {gpsMessage && <p role="status">{gpsMessage}</p>}
          {source === "OpenStreetMap" && (
            <small>Nearby address © <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">OpenStreetMap contributors</a></small>
          )}
          {source === "Google Maps" && <small>Address from Google Maps</small>}
        </div>
      </fieldset>
      <div className="profile-actions">
        <p>
          <ShieldCheck size={17} />
          Your contact details are shared with the assigned service team.
        </p>
        <button className="primary-btn" disabled={busy}>
          <Check size={17} />
          {busy ? "Saving…" : "Save profile"}
        </button>
      </div>
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
    </form>
  );
}

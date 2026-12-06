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
  const [phone, setPhone] = useState(profile?.phone || "");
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
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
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
    if (!navigator.geolocation) {
      setGpsMessage(
        "Location is unavailable on this browser. Enter the service address below.",
      );
      return;
    }
    setLocating(true);
    setGpsMessage("");
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        if (!mounted.current) return;
        setLocation({ lat: pos.coords.latitude, lng: pos.coords.longitude });
        setLocating(false);
        setGpsMessage("Location pin captured. Check it in Maps before saving.");
      },
      (err) => {
        if (!mounted.current) return;
        setLocating(false);
        setGpsMessage(
          err.code === 1
            ? "Location permission was declined. You can save your address using the fields below."
            : "Your location could not be detected. Enter your address or try again.",
        );
      },
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 60000 },
    );
  }
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const cleaned = phone.trim().replace(/[\s().-]/g, "");
    if (!/^\+[1-9]\d{7,14}$/.test(cleaned)) {
      setError(
        "Enter your mobile number with its country code, for example +91 followed by ten digits.",
      );
      return;
    }
    setBusy(true);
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
            Mobile phone number
            <input
              required
              type="tel"
              inputMode="tel"
              autoComplete="tel"
              placeholder="+91 98765 43210"
              maxLength={24}
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              aria-describedby="phone-help"
            />
            <small id="phone-help">
              Include your country code so the specialist can call you directly.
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
                onChange={(e) =>
                  setAddress((prev) => ({
                    ...prev,
                    [field.key]: e.target.value,
                  }))
                }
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
                : "Add your device location to help the specialist navigate."}
            </small>
          </div>
          <div className="button-line">
            <button
              type="button"
              className="neutral-btn"
              onClick={locate}
              disabled={locating}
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
                  setLocation(null);
                  setGpsMessage("Location pin removed.");
                }}
              >
                <X size={16} />
              </button>
            )}
          </div>
          {(location || (address.city && address.street)) && (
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

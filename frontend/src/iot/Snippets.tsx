import { useState } from "react";
import { Code2, Copy } from "lucide-react";
import type { Device } from "./model";
// Vite bundles this as text so setup and the downloadable sketch stay identical.
import sketch from "./esp32-bridge.ino?raw";
import androidAdapter from "./VylkorIrBridge.java?raw";

const origin = "https://vylkor-desk-491565698054.asia-south1.run.app";
export function Snippets({device}: {device: Device}) {
  const [tab,setTab] = useState<"esp"|"curl"|"android"|"adapter">("esp");
  const [copy,setCopy] = useState("");
  const id = device.id;
  const esp = String(sketch).replaceAll("__ORIGIN__", origin).replaceAll("__DEVICE_ID__", id);
  const lines = [
    "# Bash · Python 3 · curl. This packet reports elapsed time of this test process.",
    "read -rsp 'Device key: ' VYLKOR_DEVICE_KEY; printf '\\n'",
    "python3 - <<'PY' | curl --fail-with-body -sS -X POST " + origin + "/api/iot/telemetry \\",
    '  -H "X-Vylkor-Device-Key: $VYLKOR_DEVICE_KEY" -H "Content-Type: application/json" --data-binary @-',
    "import json, time, uuid", "start = time.monotonic()", "uid = lambda: uuid.uuid4().hex",
    "print(json.dumps(dict(deviceId='" + id + "', eventId=uid(), bootId=uid(),",
    "    measuredAtMs=time.time_ns() // 1000000, readings=dict(",
    "        uptime_s=round(time.monotonic() - start, 3), firmware_version='curl-probe-3'))))", "PY", "unset VYLKOR_DEVICE_KEY",
  ];
  const android = JSON.stringify({
    deviceId: id, brand: device.brand, appliance: device.appliance, assignedCapabilities: device.capabilities,
    authentication: {"X-Vylkor-Device-Key": "<read from Android Keystore-backed storage>"},
    commandStream: origin.replace("https:", "wss:") + "/ws/iot/" + id,
    poll: origin + "/api/iot/devices/" + id + "/commands/pending",
    deliveredExample: {commands: [{id:"<command ID>", type:"IR_SET_TEMP", parameters:{temperature_c:24}, status:"DELIVERED"}]},
    commands: {IR_POWER_TOGGLE:{}, IR_SET_TEMP:{temperature_c:"16–30"}, IR_SET_MODE:{mode:["cool","dry","fan","auto"]}, IR_SET_FAN_SPEED:{fan_speed:["low","medium","high","auto"]}},
    acknowledge: {method:"POST", url: origin + "/api/iot/devices/" + id + "/commands/<command ID>/ack",
      body:{bootId:"<current bridge boot ID>", executionId:"<unique execution ID retained for retries>", measuredAtMs:"<current epoch milliseconds, integer>", readings:{setpoint_c:24}}},
  },null,2);
  const java = String(androidAdapter).replace(/"__(ORIGIN|DEVICE_ID|BRAND|MODEL|CATEGORY)__"/g, (_,name: string) =>
    JSON.stringify(({ORIGIN:origin, DEVICE_ID:id, BRAND:device.brand, MODEL:device.model, CATEGORY:device.appliance} as Record<string,string>)[name]));
  const content = tab === "esp" ? esp : tab === "curl" ? lines.join("\n") : tab === "adapter" ? java : android;
  return <details className="iot-card iot-snippets"><summary><Code2 size={19}/> Hardware connection snippets</summary>
    <div className="iot-segment" aria-label="Connection examples">{(["esp","curl","android","adapter"] as const).map((x,i) => <button key={x} aria-pressed={tab === x} onClick={() => {setTab(x); setCopy("");}}>{["ESP32 / Arduino","cURL","IR schema","Android bridge"][i]}</button>)}</div>
    <p className="iot-hint">{tab === "esp" ? "Install ArduinoJson 7 and the ESP32 board package. Add secrets.h beside the sketch with WIFI_SSID, WIFI_PASSWORD, VYLKOR_DEVICE_KEY and VYLKOR_ROOT_CA (a trusted PEM CA for the HTTPS endpoint). The sketch measures Wi-Fi and uptime, and confirms a controller reboot with a new boot ID." : tab === "curl" ? "Run locally in Bash. The hidden prompt reads the key for this request." : tab === "adapter" ? "Add this Java class to an Android project with INTERNET and TRANSMIT_IR permissions. Provide the paired key from secure storage and implement Hardware with the exact model’s verified IR frames and independent sensor readback, including measured uptime and boot generation. Enable soft reset only if your collector supports a real restart. Run tick() every four seconds on a single background executor while the user has enabled the bridge." : "Use a compatible Android IR emitter and the manufacturer’s verified model-specific remote codes. Check the appliance’s local interlock before transmitting. Acknowledge only an observed execution. An IR transmission alone does not confirm an appliance state change."}</p>
    <div className="iot-codebar"><span>{tab === "esp" ? "vylkor-bridge.ino" : tab === "curl" ? "Terminal · Bash" : tab === "adapter" ? "VylkorIrBridge.java" : "Companion contract · JSON"}</span><button onClick={async () => {try {await navigator.clipboard.writeText(content); setCopy("Copied");} catch {setCopy("Select the code to copy");}}}><Copy size={13}/>{copy || "Copy code"}</button></div>
    <pre tabIndex={0} aria-label="Connection snippet"><code>{content}</code></pre></details>;
}

import { useCallback, useState } from "react";
import { ArrowUpRight, Cable, Cpu, Plus, Radio, Router } from "lucide-react";
import DeviceNode from "../DeviceNode";
import { Pairing, KeyDelivery } from "./Pairing";
import { Probe } from "./Probe";
import { AlertBanner, StatePill, Twin } from "./Twin";
import { bridgeName, deviceName, pathFor, registryPath, useTwinFeed, type Detail, type Device, type Registration } from "./model";
import "./iot.css";

export function ConnectedBadge({start, visible}: {start: (deviceId: string) => void; visible: boolean}) {
  const {data,error} = useTwinFeed<{devices: Device[]}>(visible ? registryPath : "", 10000);
  const linked = new URLSearchParams(location.search).get("deviceAlert");
  const alerts = (data?.devices || []).filter(d => d.activeAlert && (!linked || linked === d.id));
  return <div className="iot-home"><a className="iot-connected-badge" href="/device-node"><Radio size={14}/><strong>Connected Devices</strong>
    {data && <span>{data.devices.filter(d => d.online).length} online</span>}<ArrowUpRight size={14}/></a>
    {alerts.map(d => <AlertBanner key={d.id} device={d} talk={() => start(d.id)}/>)}
    {linked && data && !alerts.length && <p className="iot-hint" role="status">This alert is no longer active for the signed-in account.</p>}
    {linked && error && <p className="iot-hint" role="status">Unable to load this device alert. Open Connected Devices to check again.</p>}</div>;
}
export function Workspace() {
  const [tab,setTab] = useState<"paired"|"existing">("paired");
  const [selected,setSelected] = useState("");
  const [pair,setPair] = useState<"device"|"probe"|null>(null);
  const [key,setKey] = useState<Registration|null>(null);
  const devices = useTwinFeed<{devices:Device[]}>(tab === "paired" ? registryPath : "");
  const roster = devices.data?.devices || [];
  const current = roster.find(d => d.id === selected) || roster[0];
  const feed = useTwinFeed<Detail>(current && tab === "paired" ? pathFor(current.id) : "");
  const {refresh: refreshDevices} = devices;
  const {refresh: refreshFeed} = feed;
  const refresh = useCallback(() => {refreshDevices(); refreshFeed();}, [refreshDevices,refreshFeed]);
  function paired(result: Registration) {
    setPair(null); setSelected(result.device.id); setKey(result); refresh();
  }
  return <div className="iot-workspace"><header className="iot-hero"><div className="iot-hero-emblem"><Router size={32}/></div>
    <div><h1>Connected device node</h1><p>Pair appliances, inspect their latest readings and send bridge commands.</p></div>
    <button className="iot-primary" onClick={() => {setTab("paired"); setPair("device");}}><Plus size={17}/>Pair appliance</button></header>
    <div className="iot-segment iot-tabs"><button aria-pressed={tab === "paired"} onClick={() => setTab("paired")}><Cpu size={15}/>Paired appliances</button>
    <button aria-pressed={tab === "existing"} onClick={() => setTab("existing")}><Cable size={15}/>Existing connections</button></div>
    {tab === "existing" ? <DeviceNode/> : <><section className="iot-registry" aria-label="Appliance registry">
      <div className="iot-registry-heading"><h2>My appliances</h2><span>{roster.length} paired</span></div>
      {devices.error && <p className="iot-error" role="alert">{devices.error} <button className="iot-inline" onClick={refresh}>Retry</button></p>}
      {!devices.data && !devices.error && <p className="iot-hint" role="status">Loading appliances…</p>}
      {devices.data && !roster.length && <div className="iot-empty"><Radio size={23}/><div><strong>Pair your first appliance</strong><p>Connect a physical bridge, share browser telemetry or try a dedicated test probe.</p></div></div>}
      {!!roster.length && <div className="iot-devices">{roster.map(d => <button key={d.id} aria-pressed={current?.id === d.id} onClick={() => setSelected(d.id)}>
        <div><span className="iot-room">{d.room}</span><StatePill device={d}/></div><strong>{deviceName(d)}</strong><small>{bridgeName(d)}</small></button>)}</div>}
    </section>
    {feed.error && <p className="iot-error" role="alert">{feed.error} <button className="iot-inline" onClick={refresh}>Retry</button></p>}
    {feed.data && <Twin key={feed.data.device.id} detail={feed.data} refresh={refreshFeed} registryChanged={refreshDevices} keyDelivery={setKey}/>}
    <Probe key={"probe-" + (current?.id || "empty")} device={feed.data?.device} refresh={refresh} pair={() => setPair("probe")}/></>}
    {pair && <Pairing initialProbe={pair === "probe"} complete={paired} close={() => setPair(null)}/>}
    {key && <KeyDelivery result={key} close={() => setKey(null)}/>}</div>;
}

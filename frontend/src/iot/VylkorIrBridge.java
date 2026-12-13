import android.content.Context;
import android.content.SharedPreferences;
import android.hardware.ConsumerIrManager;
import android.os.SystemClock;
import org.json.JSONArray;
import org.json.JSONObject;
import javax.net.ssl.HttpsURLConnection;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Locale;
import java.util.UUID;

// Invoke tick() every 4 seconds on one background executor while the owner has enabled the bridge.
// AndroidManifest: android.permission.INTERNET and android.permission.TRANSMIT_IR.
public final class VylkorIrBridge {
  private static final String ORIGIN = "__ORIGIN__";
  private static final String DEVICE = "__DEVICE_ID__";
  private static final String BRAND = "__BRAND__";
  private static final String MODEL = "__MODEL__";
  private static final String CATEGORY = "__CATEGORY__";
  private final ConsumerIrManager ir;
  private final SharedPreferences journal;
  private final Hardware hardware;
  private final String key;

  public static final class Frame {
    public final int frequencyHz;
    public final int[] pulseMicros;
    public Frame(int hz, int[] pattern) {frequencyHz = hz; pulseMicros = pattern.clone();}
  }
  public interface Hardware {
    // Map the exact commissioned brand/model/operation to the manufacturer's verified frame.
    Frame resolve(String brand, String model, String kind, JSONObject params) throws Exception;
    // Return observed readings from a connected sensor or manufacturer's device API.
    JSONObject read() throws Exception;
    // Return the active collector generation and its measured uptime_s in read().
    String collectorBootId() throws Exception;
    // Restart the real local collector service/driver; return false if unsupported.
    boolean restartCollector() throws Exception;
  }
  public VylkorIrBridge(Context context, String deviceKey, Hardware hardware) {
    this.ir = (ConsumerIrManager)context.getSystemService(Context.CONSUMER_IR_SERVICE);
    this.journal = context.getSharedPreferences("vylkor-ir-" + DEVICE, Context.MODE_PRIVATE);
    this.hardware = hardware;
    this.key = deviceKey; // Supply from Android Keystore-backed storage.
  }
  private JSONObject http(String path, JSONObject body) throws Exception {
    HttpsURLConnection c = (HttpsURLConnection)new URL(ORIGIN + path).openConnection();
    try {
      c.setConnectTimeout(4000); c.setReadTimeout(4000); c.setInstanceFollowRedirects(false);
      c.setRequestProperty("X-Vylkor-Device-Key", key);
      if (body != null) {
        c.setRequestMethod("POST"); c.setDoOutput(true); c.setRequestProperty("Content-Type","application/json");
        try (OutputStream out = c.getOutputStream()) {out.write(body.toString().getBytes(StandardCharsets.UTF_8));}
      }
      int code = c.getResponseCode();
      if (code < 200 || code >= 300) throw new java.io.IOException("Vylkor HTTP " + code);
      try (InputStream in = c.getInputStream(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
        byte[] buf = new byte[2048]; int n;
        while ((n = in.read(buf)) >= 0) {if (out.size() + n > 131072) throw new java.io.IOException("Reply too large"); out.write(buf,0,n);}
        return new JSONObject(out.toString("UTF-8"));
      }
    } finally {c.disconnect();}
  }
  private JSONObject measured() throws Exception {
    JSONObject r = hardware.read();
    if (r.optDouble("uptime_s", -1) < 0) throw new IllegalStateException("Collector uptime unavailable");
    r.put("firmware_version", "android-ir-bridge-3"); return r;
  }
  private boolean safe(JSONObject s) {
    double volts = s.optDouble("voltage_v", 0);
    JSONArray faults = s.optJSONArray("fault_codes");
    return s.optBoolean("local_interlock_ok", false) && volts >= 180 && volts <= 260 && faults != null && faults.length() == 0;
  }
  private boolean allowed(String kind) {
    if (!Arrays.asList("AC", "television", "air cooler and fans").contains(CATEGORY)) return false;
    if (kind.equals("IR_POWER_TOGGLE")) return true;
    if (kind.equals("IR_SET_FAN_SPEED")) return !CATEGORY.equals("television");
    return CATEGORY.equals("AC") && (kind.equals("IR_SET_TEMP") || kind.equals("IR_SET_MODE"));
  }
  private boolean validFrame(Frame f) {
    if (ir == null || !ir.hasIrEmitter() || f == null || f.pulseMicros.length < 2 || f.pulseMicros.length > 1024) return false;
    long total = 0; for (int v : f.pulseMicros) {if (v <= 0) return false; total += v;}
    if (total > 1900000) return false;
    ConsumerIrManager.CarrierFrequencyRange[] ranges = ir.getCarrierFrequencies();
    if (ranges != null) for (ConsumerIrManager.CarrierFrequencyRange range : ranges) {
      if (f.frequencyHz >= range.getMinFrequency() && f.frequencyHz <= range.getMaxFrequency()) return true;
    }
    return false;
  }
  private boolean matches(String kind, JSONObject p, JSONObject before, JSONObject after) {
    if (kind.equals("IR_SET_TEMP")) return after.optInt("setpoint_c",-1) == p.optInt("temperature_c",-2);
    if (kind.equals("IR_SET_MODE")) return p.optString("mode").equals(after.optString("mode","?"));
    if (kind.equals("IR_SET_FAN_SPEED")) return p.optString("fan_speed").equals(after.optString("fan_speed","?"));
    if (kind.equals("IR_POWER_TOGGLE")) {
      String a = before.optString("power_state"), b = after.optString("power_state");
      return Arrays.asList("on","off","standby").contains(a) && Arrays.asList("on","off","standby").contains(b) && a.equals("on") != b.equals("on");
    }
    return true;
  }
  private void ack(String path, String id, JSONObject body) throws Exception {
    JSONObject result = http(path + "/" + id + "/ack", body).getJSONObject("command");
    if (Arrays.asList("EXECUTED","TIMEOUT").contains(result.optString("status"))) journal.edit().clear().commit();
  }
  public synchronized void tick() throws Exception {
    String queue = "/api/iot/devices/" + DEVICE + "/commands";
    String retry = journal.getString("ack", "");
    if (!retry.isEmpty()) {ack(queue, journal.getString("id",""), new JSONObject(retry)); return;}
    String boot = hardware.collectorBootId();
    if (boot == null || !boot.matches("[A-Za-z0-9_-]{8,120}")) return;
    JSONObject before = measured();
    http("/api/iot/telemetry", new JSONObject().put("deviceId",DEVICE).put("eventId",UUID.randomUUID().toString())
      .put("bootId",boot).put("measuredAtMs",System.currentTimeMillis()).put("readings",before));
    JSONArray pending = http(queue + "/pending", null).getJSONArray("commands");
    if (pending.length() == 0) return;
    JSONObject cmd = pending.getJSONObject(0), p = cmd.getJSONObject("parameters");
    String id = cmd.getString("id"), kind = cmd.getString("type").toUpperCase(Locale.ROOT);
    if (id.equals(journal.getString("id",""))) return;
    if (!journal.edit().clear().putString("id",id).commit()) return;
    if (kind.equals("SOFT_RESET")) {
      if (!hardware.restartCollector()) return;
      String restarted = hardware.collectorBootId();
      if (restarted == null || !restarted.matches("[A-Za-z0-9_-]{8,120}") || restarted.equals(boot)) return;
      boot = restarted;
    }
    else if (!kind.equals("RUN_DIAGNOSTICS")) {
      if (!allowed(kind) || !safe(before)) return;
      Frame frame = hardware.resolve(BRAND, MODEL, kind, p);
      if (!validFrame(frame)) return;
      ir.transmit(frame.frequencyHz, frame.pulseMicros);
    }
    JSONObject after = measured();
    for (int attempt = 0; attempt < 5 && !matches(kind,p,before,after); attempt++) {
      SystemClock.sleep(300); after = measured();
    }
    if (!matches(kind,p,before,after)) return;
    JSONObject body = new JSONObject().put("bootId",boot).put("executionId",UUID.randomUUID().toString())
      .put("measuredAtMs",System.currentTimeMillis()).put("readings",after);
    if (journal.edit().putString("ack",body.toString()).commit()) ack(queue,id,body);
  }
}

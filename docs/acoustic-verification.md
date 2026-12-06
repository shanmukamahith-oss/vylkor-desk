# Acoustic verification

## How an active web call handles a caller turn

The browser waits for Gemini setup, a running audio context, the first capture frame and the first output render quantum before requesting speech. It plays one verified greeting. While the agent speaks, sustained near-end microphone activity can interrupt local playback immediately.

Gemini’s nonempty input transcription starts a new customer turn. Microphone levels alone do not clear the previous transcript, cancel a tool or discard a pending receipt. English uses a longer provider silence window to accommodate addresses and visit times. The bridge checks the caller’s transcript against service policy and verifies tool results before releasing speech about a business action.

The bridge tracks PCM sent to the browser separately from incoming model frames. The browser acceptance test measures rendered output independently. While a checked turn is unanswered it waits for an active generation or service transaction, then requests a native spoken reply again if output stalls. For a completed operation it reuses the original receipt without executing the tool again. After two playback retries the browser displays a reconnect notice. Cloud Run emits `voice_reply` events with the logical turn, a hashed session reference and a delivery, retry or stall outcome.

During the December 6 hosted incident, four recognized caller utterances received local audio turn IDs 5, 35, 44 and 49. Intermediate microphone activity had been invalidating answers while Firestore was persisting the correctly recognized speech. The regression fixture injects 48 acoustic spikes while persistence is pending and verifies that the original case turn and verified receipt survive.

## Previous acoustic benchmarks

On December 6, 2026, Chrome streamed prerecorded Hinglish and Tanglish interruptions through the application’s microphone capture, WebSocket bridge and a real Vertex AI `gemini-3.8-live` session in `us-central1`. The agent used its configured native Kore voice throughout. The controlled runs used a localhost application, an in-memory caller profile and isolated business connectors. Vertex inference used the authorized GCP project. The runs consumed zero hosted daily call reservations.

**Both direct requests passed during sustained menu speech.** At 6 dB Hinglish and 9 dB Tanglish, the browser stopped rendering Kore audio 69 ms after the fixture speech began in both trials. The detector measured 45 ms and 44 ms. First Gemini audio took 2,084 ms and 2,041 ms, and the first rendered answers arrived at 2,946 ms and 2,888 ms, respectively.

## Measurements

- **Detector cutoff** measures the interval from the first qualifying near-end microphone frame to the last audible sample in the browser’s output worklet. The detector requires two consecutive 20 ms foreground frames. The output worklet confirms at least 8 ms of subsequent silence.
- **Injected cutoff** starts at the first active sample window of the scheduled fixture. It includes the virtual microphone path and time before detection. Both cutoff measurements stop at the browser render graph. Physical speaker, Bluetooth and PSTN delay require a hardware test.
- **First PCM** measures the backend speech endpoint to the first incoming Gemini audio bytes attributed to the caller turn. The endpoint uses the last voiced frame received by the bridge. Tool calls and the opening greeting are excluded. **Rendered** starts at the fixture’s last active speech window and ends at the first detected output above the render threshold. A rendered fragment alone cannot confirm the completed answer.
- The browser HUD reports a twentieth-percentile estimate of ambient digital level in dBFS, plus each microphone track’s reported AEC, NS and AGC settings. A virtual track can return “unreported”. The optional supervisor stress mixer adds generated noise to outgoing microphone samples after browser capture processing.
- Every latency below is in milliseconds. A dash indicates a missing measurement. Each pass requires one actual interruption, measured cutoff, native Kore output, recognition of AC, no cooling, tomorrow and 10 AM, and a relevant localized diagnostic response. The in-memory harness blocked external business mutations. The test stops before booking consent.

## Speech and noise

The source sentences used the requested mixed-language wording. macOS 27.0.1 generated caller audio locally with the Lekha and Vani voices at 164 words per minute. Chrome 158.0.8127.108 streamed the decoded fixture into the normal capture worklet. The customer audio fixture and Gemini’s responding audio are separate streams. The SDK version was `google-genai 3.7.0`.

| Language | Caller request | Optional natural interruption before the same request |
|---|---|---|
| Hinglish | मेरा एसी कूलिंग नहीं कर रहा, कल सुबह दस बजे भेज दो। | सुनिए, एक मिनट। |
| Tanglish | என் ஏசி கூல் ஆகல, நாளைக்கு காலைல பத்து மணிக்கு டெக்னீஷியன் அனுப்புங்க. | ஒரு நிமிஷம், கேளுங்க. |

The generator adds seeded broadband road noise, low-frequency traffic rumble, and compressor tones at 104 and 208 Hz. It measures SNR after PCM16 encoding across 20 ms source windows above −38 dBFS. The noisy inputs measured **6.00 dB Hinglish** and **9.00 dB Tanglish**. Clean controls used the identical source with a silent background. The public repository contains the generator and verifier. Audio and authenticated browser state stay local.

## Release candidate

The first check waited until native speech was audible and the server had started the service menu. An additional check verifies that a sustained section of the menu itself has already reached the client’s playback queue. It measures the scheduled second-generation PCM over 600 ms before injection. Rows marked **sustained** use the additional check.

| Start UTC | Input | Detector cutoff | Injected cutoff | First PCM | Rendered | Result |
|---|---|---:|---:|---:|---:|---|
| 11:30:30 | Hinglish · direct | 44 | 313 | 1237 | 2708 | Pass |
| 11:30:48 | Tanglish · direct | — | — | 1670 | 2685 | Appliance missing, clarification or incomplete diagnostic |
| 11:30:30 | Hinglish · lead-in | — | — | 2051 | 2967 | Cutoff missing |
| 11:31:21 | Tanglish · lead-in | 48 | 104 | 1956 | 2793 | Pass |
| 11:31:47 | Hinglish · sustained direct | 45 | 69 | 2084 | 2946 | Pass |
| 11:32:06 | Tanglish · sustained direct | 44 | 69 | 2041 | 2888 | Pass |
| 11:31:50 | Hinglish · sustained lead-in | 45 | 126 | 1311 | 2880 | Pass |
| 11:32:10 | Tanglish · sustained lead-in | 45 | 81 | 1238 | 2631 | Pass |

The passing turns returned a localized AC power-light and display-error question. Both languages also produced runs that missed the initial appliance word or lacked a verifiable cutoff. The observed timings vary across calls. Field success rates, physical microphone performance and PSTN latency still require separate measurements.

## Earlier runs on the same date

These development observations cover the original onset failures, clean controls and reruns on successive implementation changes. The earliest opening failures occurred before injection, so there is no caller latency to report. The first package captured successful noisy lead-in and clean direct controls for both languages. The intentionally incomplete Tamil request checks whether Kore asks which machine needs attention while keeping dispatch idle.

| Start UTC | Input and build | Detector cutoff | Injected cutoff | First PCM | Rendered | Result |
|---|---|---:|---:|---:|---:|---|
| 11:17:27 | Hinglish · Initial · direct | — | — | — | — | Opening check timed out |
| 11:18:14 | Tanglish · Initial · direct | — | — | — | — | Opening check timed out |
| 11:18:41 | Hinglish · Calibrated · direct | 48 | — | 276 | 4450 | Appliance missing, clarification or incomplete diagnostic |
| 11:20:58 | Hinglish · Calibrated repeat · direct | 48 | — | 1259 | 2964 | Appliance missing, clarification or incomplete diagnostic |
| 11:21:18 | Tanglish · Calibrated repeat · direct | 48 | — | 1153 | 2836 | Appliance missing, clarification or incomplete diagnostic |
| 11:22:05 | Hinglish · Continuous VAD · direct | 48 | 307 | 6043 | 22312 | No verified caller transcript |
| 11:22:54 | Tanglish · Continuous VAD · direct | — | — | 1169 | 4235 | Appliance missing, clarification or incomplete diagnostic |
| 11:23:36 | Hinglish · Rumble filter · direct | 45 | 295 | 1865 | 2946 | Pass |
| 11:23:56 | Tanglish · Rumble filter · direct | 13 | 493 | 1237 | 2859 | Appliance missing, clarification or incomplete diagnostic |
| 11:25:28 | Hinglish · First package · direct | 48 | 301 | 1120 | 2772 | Appliance missing, clarification or incomplete diagnostic |
| 11:25:48 | Tanglish · First package · direct | — | — | 1831 | 2685 | Appliance missing, no completed reply |
| 11:27:16 | Hinglish · First package · lead-in | 48 | 303 | 1383 | 2857 | Pass |
| 11:27:37 | Tanglish · First package · lead-in | 44 | 75 | 1911 | 2817 | Pass |
| 11:27:16 | Hinglish · First package · clean | 37 | 74 | 1897 | 2726 | Pass |
| 11:27:37 | Tanglish · First package · clean | 44 | 429 | 1947 | 2784 | Pass |
| 11:28:50 | Hinglish · Shorter Tamil question · lead-in | — | — | 1861 | 2718 | Cutoff missing |
| 11:29:40 | Tanglish · Shorter Tamil question · lead-in | — | — | 1189 | 7530 | Appliance missing, clarification or incomplete diagnostic |
| 11:28:50 | Tanglish · Shorter Tamil question · no appliance supplied | 48 | 81 | 1883 | 2802 | Correct clarification for intentionally omitted appliance |

The direct speech source WAV SHA-256 values were `022713fdf5f9d6fa67c4aec7f6d6c94e4a624e1a679ff1b3436dc835cb46964d` for Hinglish and `5a39d3c734fa7208e332a32b2bfa7ef9dabd020cc18a1f18035916a44fc84eb3` for Tanglish. Generation on another OS release or with another voice can change the source waveform.

## Reproduce

From the repository root, use Python 3 with the two macOS voices installed, or provide your own mono 16 kHz PCM16 WAVs named `hinglish.wav` and `tanglish.wav` via `--speech-dir`. The Playwright test requires Chrome, the Playwright Node package, a new results directory for each run and a previously signed-in acceptance profile for the exact origin. Store its browser state with mode 0600. Each language run against the deployed application uses one of its normal daily call starts.

```sh
npm install --prefix .local/acoustic/tools playwright
export NODE_PATH="$PWD/.local/acoustic/tools/node_modules"
python3 infra/make_acoustic_fixtures.py --output .local/acoustic/direct
python3 infra/make_acoustic_fixtures.py --output .local/acoustic/lead --with-lead-in
python3 infra/make_acoustic_fixtures.py --output .local/acoustic/clean \
  --speech-dir .local/acoustic/direct --clean-control
node infra/verify_acoustics.cjs "$VYLKOR_TEST_ORIGIN" "$VYLKOR_TEST_STATE" \
  .local/acoustic/direct .local/acoustic/results-direct
```

Use `.local/acoustic/lead` or `.local/acoustic/clean` as the fixture directory to run the other conditions. A final `hinglish` or `tanglish` argument limits a run to one language. The verifier saves private per-call timings, transcripts and the evidence for each pass or failure. Quiet output can legitimately leave the cutoff unset.

The automated endpoint uses continuous 16 kHz mono input, high start and end sensitivity, 120 ms prefix padding and 280 ms silence for automatic and bilingual call modes. Dedicated English and resumed supervisor-hold sessions use the existing explicit turn signals. The language hints are sent only to the compatible Gemini 3.8 path. [Google Cloud Live API best practices](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/live-api/best-practices) · [Google Cloud session configuration](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/live-api/start-manage-session)

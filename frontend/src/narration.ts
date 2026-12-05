import { useEffect, useRef, useState } from "react";
import type { Session, TranscriptLine } from "./session";

type SpokenLine = TranscriptLine & { cutShort: boolean };

class ReplayNarrator {
  private queued: SpokenLine[] = [];
  private seen = new Set<string>();
  private current: SpokenLine | null = null;
  private timer = 0;
  private stopped = false;
  private utterance: SpeechSynthesisUtterance | null = null;
  constructor(
    private voice: SpeechSynthesisVoice,
    private setPlaying: (value: boolean) => void,
  ) {}

  update(session: Session) {
    const spoken = session.transcript.filter(
      (line) => line.speaker === "caller" || line.speaker === "agent",
    );
    const interruption = session.interruptions
      ? spoken.findIndex(
          (line, index) =>
            index > 0 &&
            line.speaker === "caller" &&
            spoken[index - 1].speaker === "agent",
        )
      : -1;
    const cutId = interruption > 0 ? spoken[interruption - 1].id : undefined;
    for (const line of spoken) {
      if (this.seen.has(line.id)) continue;
      this.seen.add(line.id);
      this.queued.push({ ...line, cutShort: line.id === cutId });
    }
    const previous = this.queued.find((line) => line.id === cutId);
    if (previous) previous.cutShort = true;
    if (this.current && this.current.id === cutId && !this.current.cutShort) {
      this.current.cutShort = true;
      this.cut();
    }
    this.play();
  }

  private play() {
    if (this.stopped || this.current || this.timer) return;
    this.current = this.queued.shift() ?? null;
    this.setPlaying(Boolean(this.current));
    if (!this.current) return;
    const utterance = new SpeechSynthesisUtterance(this.current.text);
    this.utterance = utterance;
    utterance.voice = this.voice;
    utterance.lang = this.voice.lang;
    utterance.rate = 1.04;
    utterance.pitch = this.current.speaker === "caller" ? 1.08 : 0.92;
    const finish = () => {
      if (this.utterance !== utterance) return;
      window.clearTimeout(this.timer);
      this.timer = 0;
      this.current = null;
      this.utterance = null;
      this.play();
    };
    utterance.onend = finish;
    utterance.onerror = finish;
    utterance.onstart = () => {
      if (this.current?.cutShort)
        this.timer = window.setTimeout(() => this.cut(), 950);
    };
    speechSynthesis.speak(utterance);
  }

  private cut() {
    if (!this.current) return;
    this.clear();
    // A new utterance in the same task as cancel() is dropped by some browsers.
    this.timer = window.setTimeout(() => {
      this.timer = 0;
      this.play();
    }, 40);
  }
  private clear() {
    clearTimeout(this.timer);
    this.timer = 0;
    if (this.utterance) {
      this.utterance.onend =
        this.utterance.onerror =
        this.utterance.onstart =
          null;
      speechSynthesis.cancel();
    }
    this.utterance = null;
    this.current = null;
  }
  stop() {
    this.stopped = true;
    this.clear();
    this.setPlaying(false);
  }
}

export function useReplayNarration(session: Session | null, enabled: boolean) {
  const [voice, setVoice] = useState<SpeechSynthesisVoice | null>(null);
  const [playing, setPlaying] = useState(false);
  const narrator = useRef<ReplayNarrator | null>(null);
  useEffect(() => {
    if (
      !("speechSynthesis" in window) ||
      !("SpeechSynthesisUtterance" in window)
    )
      return;
    const refresh = () => {
      const local = speechSynthesis
        .getVoices()
        .filter((candidate) => candidate.localService);
      setVoice(
        local.find((v) => /^en[-_]IN/i.test(v.lang)) ??
          local.find((v) => /^en/i.test(v.lang)) ??
          local.find((v) => /^hi/i.test(v.lang)) ??
          null,
      );
    };
    refresh();
    speechSynthesis.addEventListener("voiceschanged", refresh);
    return () => speechSynthesis.removeEventListener("voiceschanged", refresh);
  }, []);
  const id = session?.id;
  const scenario = session?.scenario;
  useEffect(() => {
    if (!enabled || !voice || !id || !scenario) return;
    const instance = new ReplayNarrator(voice, setPlaying);
    narrator.current = instance;
    return () => {
      instance.stop();
      narrator.current = null;
    };
  }, [id, scenario, enabled, voice]);
  useEffect(() => {
    if (session) narrator.current?.update(session);
  }, [session, enabled, voice]);
  return { available: Boolean(voice), playing };
}

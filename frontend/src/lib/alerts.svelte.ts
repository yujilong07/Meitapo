// Telling the user that a task ended or waits for them (decision 71): a short tune (unless
// turned off in the settings), a popup in the window, and the system's own notification
// while the window is not in front. Only what the user did not do themselves: their own
// stop is silent, and so is an interrupted task.

import { post } from "./api";
import { tx } from "./i18n";
import type { PullWatch, Task } from "./types";

export type AlertKind = "approval" | "done" | "question" | "report" | "error" | "pull_merged" | "pull_stopped";

export interface Alert {
  id: number;
  kind: AlertKind;
  chatId: string; // the task's chat; "" for a pull request's
  pullId: string; // the watched pull request's id; "" for a task's
  task: string; // the task's name, as the list shows it (a pull request's: its number and title, and why it stopped)
  sticky: boolean; // an approval stays while the task waits for it
}

/** The popups shown now, oldest first. */
export const alerts: Alert[] = $state([]);

const MAX_SHOWN = 4; // older popups give way
const SHOWN_FOR = 8000; // ms a popup stays once the user can see it

const ENDS: Partial<Record<Task["outcome"], AlertKind>> = {
  answered: "done",
  asked: "question",
  reported: "report",
  rejected: "report",
  error: "error",
};

/** What happened to the user's tasks between two lists of them: a task that began to wait
 * for an approval, or ended by itself. A task not in the earlier list was queued then. */
export function changes(before: Task[], after: Task[]): { task: Task; kind: AlertKind }[] {
  const was = new Map(before.map((task) => [task.id, task.stage]));
  const found: { task: Task; kind: AlertKind }[] = [];
  for (const task of after) {
    const stage = was.get(task.id) ?? "queued";
    if (task.stage === "waiting" && stage !== "waiting") found.push({ task, kind: "approval" });
    else if (task.stage === "done" && stage !== "done") {
      const kind = ENDS[task.outcome];
      if (kind) found.push({ task, kind });
    }
  }
  return found;
}

/** Whether the user can see the window now. */
export function inFront(): boolean {
  return document.visibilityState === "visible" && document.hasFocus();
}

let next = 0;
const timers = new Map<number, ReturnType<typeof setTimeout>>();

/** How the user wants to hear it: `tune` when `sound` is on (the settings). */
export interface Hearing {
  sound: boolean;
  tune: Tune;
}

/** Tell the user about what changed in their tasks; an approval popup leaves once its task
 * no longer waits (answered here or elsewhere). */
export function alertTasks(before: Task[], after: Task[], hearing: Hearing): void {
  const found = changes(before, after).sort((a, b) => URGENCY.indexOf(NEWS[a.kind]) - URGENCY.indexOf(NEWS[b.kind]));
  for (const { task, kind } of found) raise(task, kind);
  for (const alert of alerts.filter((a) => a.sticky)) {
    if (!after.some((task) => task.chat_id === alert.chatId && task.stage === "waiting")) dismiss(alert.id);
  }
  if (found.length) void say(found.slice(0, MAX_SHOWN).map(({ task, kind }) => news(task, kind)), hearing);
}

/** What happened to the pull requests Meitapo watches between two lists of them: one that was watched
 * and is over now (merged, or stopped for a reason). The user's own stop is silent. */
export function alertPulls(before: PullWatch[], after: PullWatch[], hearing: Hearing): void {
  const was = new Map(before.map((pull) => [pull.id, pull.state]));
  const over = after.filter((pull) => was.get(pull.id) === "watching" && pull.state !== "watching" && pull.state !== "stopped");
  for (const pull of over) raisePull(pull);
  if (over.length) {
    const items = over.slice(0, MAX_SHOWN).map((pull) => {
      const kind: AlertKind = pull.state === "merged" ? "pull_merged" : "pull_stopped";
      return { title: tx(`alert.${kind}`), body: pullName(pull), key: `pull:${pull.id}`, kind };
    });
    void say(items, hearing);
  }
}

const pullName = (pull: PullWatch): string =>
  pull.state === "merged" ? `#${pull.number} ${pull.title}` : `#${pull.number} ${pull.title} · ${tx(`pullwatch.short.${pull.state}`)}`;

function raisePull(pull: PullWatch): void {
  for (const old of alerts.filter((a) => a.pullId === pull.id)) dismiss(old.id);
  const kind: AlertKind = pull.state === "merged" ? "pull_merged" : "pull_stopped";
  const alert: Alert = { id: ++next, kind, chatId: "", pullId: pull.id, task: pullName(pull), sticky: false };
  alerts.push(alert);
  while (alerts.length > MAX_SHOWN) dismiss(alerts[0].id);
  if (inFront()) timers.set(alert.id, setTimeout(() => dismiss(alert.id), SHOWN_FOR));
}

// The most urgent first: the user is wanted, then not all went well, then done.
const URGENCY: Style[] = ["wanted", "problem", "done"];

const nameOf = (task: Task): string => (task.title || task.request).split("\n")[0].trim();

function raise(task: Task, kind: AlertKind): void {
  for (const old of alerts.filter((a) => a.chatId === task.chat_id)) dismiss(old.id); // one per task
  const alert: Alert = { id: ++next, kind, chatId: task.chat_id, pullId: "", task: nameOf(task), sticky: kind === "approval" };
  alerts.push(alert);
  while (alerts.length > MAX_SHOWN) dismiss(alerts[0].id);
  if (!alert.sticky && inFront()) timers.set(alert.id, setTimeout(() => dismiss(alert.id), SHOWN_FOR));
}

/** One thing the user is told, in their language: its popup is raised apart, this is the tune and the system's notification. */
interface News {
  title: string;
  body: string;
  key: string; // the system's notification is replaced by a later one with the same key; a click shows it
  kind: AlertKind;
}

const news = (task: Task, kind: AlertKind): News => ({ title: tx(`alert.${kind}`), body: nameOf(task), key: task.chat_id, kind });

// The system's own notification has the kinds it has sounds for.
const SYSTEM: Record<AlertKind, "approval" | "done" | "question" | "report" | "error"> = {
  approval: "approval",
  done: "done",
  question: "question",
  report: "report",
  error: "error",
  pull_merged: "done",
  pull_stopped: "report",
};

/** Heard: one tune for what changed at once, the most urgent (several would play over each
 * other), wherever the window is (it plays minimised too). Seen while the window is not in
 * front: the system's notifications, the first with the system's sound when the tune did
 * not play (no click or key of the user's yet, a sound card that is gone). */
async function say(found: News[], { sound, tune }: Hearing): Promise<void> {
  const away = !inFront();
  const ordered = [...found].sort((a, b) => URGENCY.indexOf(NEWS[a.kind]) - URGENCY.indexOf(NEWS[b.kind]));
  const ours = sound && canPlay() && (await chime(ordered[0].kind, tune));
  if (!away) return;
  ordered.forEach(({ title, body, key, kind }, i) => {
    // A desktop without notifications keeps the popup.
    const said = { title, body, key, kind: SYSTEM[kind], sound: sound && !ours && i === 0 };
    post("/notify", said).catch(() => {});
  });
}

export function dismiss(id: number): void {
  clearTimeout(timers.get(id));
  timers.delete(id);
  const at = alerts.findIndex((a) => a.id === id);
  if (at >= 0) alerts.splice(at, 1);
}

// A popup raised while the user was away stays until they are back, then for its time.
function backInFront(): void {
  for (const alert of alerts) {
    if (!alert.sticky && !timers.has(alert.id)) timers.set(alert.id, setTimeout(() => dismiss(alert.id), SHOWN_FOR));
  }
}
window.addEventListener("focus", backInFront);
// A window shown again keeps its focus from before without a "focus" event.
document.addEventListener("visibilitychange", () => inFront() && backInFront());

// -- the tunes -------------------------------------------------------------------------
// Made here, not played from files: nothing to bundle, the same on every system. Short
// tunes of our own, in three styles the user picks: 8-bit, a music box, a small bell.
// Each says the news: rising when done, a call when the user is wanted, falling (a little
// sad trombone in 8-bit) when not all went well.

export type Tune = "chiptune" | "music_box" | "bell";
type Style = "done" | "wanted" | "problem";

const NEWS: Record<AlertKind, Style> = {
  done: "done",
  approval: "wanted",
  question: "wanted",
  report: "problem",
  error: "problem",
  pull_merged: "done",
  pull_stopped: "problem",
};

interface Voice {
  wave: OscillatorType | "pulse"; // "pulse": a narrow pulse, the sound of old game consoles
  volume: number;
  attack: number; // s to full volume
  release: number; // s from full volume to silence
  held: boolean; // a note sounds for its length (8-bit), or rings out at once (a bell)
  overtone?: number; // the level of an octave above: a bell, a music box
  vibrato?: boolean; // on long notes
  echo?: boolean; // a soft echo: the music box's room
}

// A note: its name, start and length in beats; "bass" plays it with the score's bass.
type Note = [name: string, start: number, length: number, bass?: "bass"];

interface Score {
  beat: number; // s
  voice: Voice;
  bass?: Voice;
  notes: Note[];
}

const CHIP: Voice = { wave: "pulse", volume: 0.07, attack: 0.004, release: 0.06, held: true, vibrato: true };
const CHIP_BASS: Voice = { wave: "triangle", volume: 0.1, attack: 0.004, release: 0.05, held: true };
const BOX: Voice = { wave: "sine", volume: 0.12, attack: 0.005, release: 1.2, held: false, overtone: 0.3, echo: true };
const BELL: Voice = { wave: "sine", volume: 0.12, attack: 0.012, release: 0.6, held: false, overtone: 0.18 };

const SCORES: Record<Tune, Record<Style, Score>> = {
  chiptune: {
    done: {
      beat: 0.07,
      voice: CHIP,
      bass: CHIP_BASS,
      notes: [
        ["G5", 0, 1], ["C6", 1, 1], ["E6", 2, 1], ["G6", 3, 1.2], ["E6", 4.4, 0.8], ["G6", 5.2, 4],
        ["C4", 0, 3, "bass"], ["G3", 3, 2, "bass"], ["C4", 5.2, 4, "bass"],
      ],
    },
    wanted: {
      beat: 0.075,
      voice: { ...CHIP, volume: 0.11 }, // louder alone: no bass carries it (high notes, heard well)
      notes: [["E6", 0, 1], ["B5", 1.2, 1], ["E6", 3, 1], ["A6", 4.2, 3]], // light: a call, no bass
    },
    problem: {
      beat: 0.16,
      voice: CHIP,
      bass: CHIP_BASS,
      notes: [["G5", 0, 0.9], ["F#5", 1, 0.9], ["F5", 2, 0.9], ["E5", 3, 3.5], ["C4", 3, 3.5, "bass"]],
    },
  },
  music_box: {
    done: { beat: 0.16, voice: BOX, notes: [["D5", 0, 1], ["A5", 1, 1], ["F#5", 2, 1], ["C#6", 3, 3]] },
    wanted: { beat: 0.16, voice: BOX, notes: [["E6", 0, 1], ["B5", 1, 1], ["E6", 2, 2]] },
    problem: { beat: 0.18, voice: BOX, notes: [["A5", 0, 1], ["F5", 1, 1], ["D5", 2, 3]] },
  },
  bell: {
    done: { beat: 0.11, voice: BELL, notes: [["E5", 0, 5], ["B5", 1, 5]] },
    wanted: { beat: 0.16, voice: BELL, notes: [["A5", 0, 4], ["A5", 1, 4]] },
    problem: { beat: 0.13, voice: BELL, notes: [["G5", 0, 4], ["D5", 1, 4]] },
  },
};

const STEPS: Record<string, number> = { C: 0, D: 2, E: 4, F: 5, G: 7, A: 9, B: 11 };

/** The frequency of a note named like "F#5" (A4 = 440 Hz). */
function frequency(name: string): number {
  const [, letter, sharp, octave] = /^([A-G])(#?)(\d)$/.exec(name) ?? ["", "A", "", "4"];
  const midi = 12 * (Number(octave) + 1) + STEPS[letter] + (sharp ? 1 : 0);
  return 440 * 2 ** ((midi - 69) / 12);
}

let audio: AudioContext | null = null;
let pulse: PeriodicWave | null = null;
let unlocked = false; // started once by the user's click or key: it may start again by itself
let resting: ReturnType<typeof setTimeout> | undefined;
let suspending: Promise<void> | null = null;
let starting = 0; // tunes waiting for the sound to start
const STARTS_IN = 1000; // ms the sound has to start again, else the tune is not played

/** Whether a tune can be heard now: the sound was started once by the user. */
export function canPlay(): boolean {
  return unlocked;
}

// A page may start sound only after the user's own click or key (WebKit, Chromium). The
// first one starts it and lets it rest at once: the tune of a task that ends later, with
// no click of the user's (the window minimised, even), is heard.
function unlock(): void {
  if (unlocked || typeof AudioContext === "undefined") return;
  const ctx = (audio ??= new AudioContext());
  ctx
    .resume()
    .then(() => {
      unlocked = true;
      if (resting === undefined && !starting) rest(ctx, 0); // not playing now
    })
    .catch(() => {});
}
window.addEventListener("pointerdown", unlock, { capture: true });
window.addEventListener("keydown", unlock, { capture: true });

/** Let the sound rest once the notes have ended: a running one keeps the sound card busy
 * and costs a weak laptop power. */
function rest(ctx: AudioContext, after: number): void {
  clearTimeout(resting);
  resting = setTimeout(() => {
    resting = undefined;
    if (ctx.state === "running") suspending = ctx.suspend().catch(() => {}).finally(() => (suspending = null));
  }, after);
}

/** Whether the sound runs now, started again if it rests. It may not start: before the
 * user's first click or key, or with the sound card gone after a sleep. */
async function running(ctx: AudioContext): Promise<boolean> {
  await suspending; // a tune scheduled while it goes to rest would wait there, and come late
  if (ctx.state !== "running") {
    await Promise.race([ctx.resume().catch(() => {}), new Promise((done) => setTimeout(done, STARTS_IN))]);
  }
  return ctx.state === "running";
}

/** A pulse a quarter of a period wide, as the old consoles' sound chips made. */
function pulseWave(ctx: AudioContext): PeriodicWave {
  if (pulse) return pulse;
  const size = 32;
  const real = new Float32Array(size);
  const imag = new Float32Array(size);
  for (let n = 1; n < size; n++) {
    real[n] = Math.sin(2 * Math.PI * n * 0.25) / (n * Math.PI);
    imag[n] = (1 - Math.cos(2 * Math.PI * n * 0.25)) / (n * Math.PI);
  }
  return (pulse = ctx.createPeriodicWave(real, imag));
}

function play(ctx: AudioContext, voice: Voice, hz: number, at: number, length: number, out: AudioNode): number {
  const envelope = ctx.createGain();
  const peak = at + voice.attack;
  const fall = voice.held ? Math.max(peak, at + length) : peak;
  envelope.gain.setValueAtTime(0.0001, at);
  envelope.gain.exponentialRampToValueAtTime(voice.volume, peak);
  envelope.gain.setValueAtTime(voice.volume, fall);
  envelope.gain.exponentialRampToValueAtTime(0.0001, fall + voice.release);
  envelope.connect(out);
  const end = fall + voice.release + 0.02;
  for (const [multiple, level] of [[1, 1], [2, voice.overtone ?? 0]]) {
    if (!level) continue;
    const oscillator = ctx.createOscillator();
    if (voice.wave === "pulse") oscillator.setPeriodicWave(pulseWave(ctx));
    else oscillator.type = voice.wave;
    oscillator.frequency.value = hz * multiple;
    if (voice.vibrato && length > 0.2) {
      // a wobble that sets in after the note starts: the "waah" of a long note
      const lfo = ctx.createOscillator();
      const depth = ctx.createGain();
      lfo.frequency.value = 6;
      depth.gain.setValueAtTime(0, at);
      depth.gain.linearRampToValueAtTime(hz * multiple * 0.015, at + Math.min(0.25, length));
      lfo.connect(depth).connect(oscillator.frequency);
      lfo.start(at);
      lfo.stop(end);
    }
    const gain = ctx.createGain();
    gain.gain.value = level;
    oscillator.connect(gain).connect(envelope);
    oscillator.start(at);
    oscillator.stop(end);
  }
  return end;
}

/** Play the tune of this kind of news, in this style (also the settings' "listen");
 * whether it plays. */
export async function chime(kind: AlertKind, tune: Tune = "chiptune"): Promise<boolean> {
  if (typeof AudioContext === "undefined") return false;
  const ctx = (audio ??= new AudioContext());
  starting++;
  const runs = await running(ctx).finally(() => starting--);
  if (!runs) return false; // nothing scheduled: it would play late, when started
  const score = SCORES[tune][NEWS[kind]];
  const start = ctx.currentTime + 0.03;
  const out = ctx.createGain();
  out.connect(ctx.destination);
  let echo: AudioNode[] = [];
  if (score.voice.echo) {
    const delay = ctx.createDelay(1);
    const feedback = ctx.createGain();
    const wet = ctx.createGain();
    delay.delayTime.value = 0.19;
    feedback.gain.value = 0.3;
    wet.gain.value = 0.35;
    out.connect(delay).connect(feedback).connect(delay);
    delay.connect(wet).connect(ctx.destination);
    echo = [delay, feedback, wet];
  }
  let end = start;
  for (const [name, at, length, bass] of score.notes) {
    const voice = bass && score.bass ? score.bass : score.voice;
    end = Math.max(end, play(ctx, voice, frequency(name), start + at * score.beat, length * score.beat, out));
  }
  const tail = (end - ctx.currentTime + (echo.length ? 1.2 : 0.1)) * 1000;
  setTimeout(() => [out, ...echo].forEach((node) => node.disconnect()), tail);
  rest(ctx, tail + 200);
  return true;
}

// Telling the user that a task ended or waits for them (decision 71): a short chime (unless
// turned off in the settings), a popup in the window, and the system's own notification
// while the window is not in front. Only what the user did not do themselves: their own
// stop is silent, and so is an interrupted task.

import { post } from "./api";
import { tx } from "./i18n";
import type { Task } from "./types";

export type AlertKind = "approval" | "done" | "question" | "report" | "error";

export interface Alert {
  id: number;
  kind: AlertKind;
  chatId: string;
  task: string; // the task's name, as the list shows it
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

/** Tell the user about what changed in their tasks; an approval popup leaves once its task
 * no longer waits (answered here or elsewhere). */
export function alertTasks(before: Task[], after: Task[], sound: boolean): void {
  for (const { task, kind } of changes(before, after)) raise(task, kind, sound);
  for (const alert of alerts.filter((a) => a.sticky)) {
    if (!after.some((task) => task.chat_id === alert.chatId && task.stage === "waiting")) dismiss(alert.id);
  }
}

function raise(task: Task, kind: AlertKind, sound: boolean): void {
  for (const old of alerts.filter((a) => a.chatId === task.chat_id)) dismiss(old.id); // one per task
  const name = (task.title || task.request).split("\n")[0].trim();
  const alert: Alert = { id: ++next, kind, chatId: task.chat_id, task: name, sticky: kind === "approval" };
  alerts.push(alert);
  while (alerts.length > MAX_SHOWN) dismiss(alerts[0].id);
  if (inFront()) {
    if (sound) chime(kind);
  } else {
    // The system says it, with its own sound: a window behind others, or minimised, may not
    // play one. A desktop without notifications keeps the popup, and the chime is ours.
    post<{ shown: boolean }>("/notify", { title: tx(`alert.${kind}`), body: name, key: task.chat_id, kind, sound })
      .then((said) => !said.shown && sound && chime(kind))
      .catch(() => sound && chime(kind));
  }
  if (!alert.sticky && inFront()) timers.set(alert.id, setTimeout(() => dismiss(alert.id), SHOWN_FOR));
}

export function dismiss(id: number): void {
  clearTimeout(timers.get(id));
  timers.delete(id);
  const at = alerts.findIndex((a) => a.id === id);
  if (at >= 0) alerts.splice(at, 1);
}

// A popup raised while the user was away stays until they are back, then for its time.
window.addEventListener("focus", () => {
  for (const alert of alerts) {
    if (!alert.sticky && !timers.has(alert.id)) timers.set(alert.id, setTimeout(() => dismiss(alert.id), SHOWN_FOR));
  }
});

// -- the chime -------------------------------------------------------------------------
// Made here, not played from a file: nothing to bundle, the same on every system. Two soft
// notes: rising when done, the same note twice when the user is wanted, falling when not
// all went well.

const NOTES: Record<"done" | "wanted" | "problem", [number, number][]> = {
  done: [
    [659.25, 0], // E5
    [987.77, 0.11], // B5
  ],
  wanted: [
    [880, 0], // A5
    [880, 0.16],
  ],
  problem: [
    [783.99, 0], // G5
    [587.33, 0.13], // D5
  ],
};
const SOUNDS: Record<AlertKind, keyof typeof NOTES> = {
  done: "done",
  approval: "wanted",
  question: "wanted",
  report: "problem",
  error: "problem",
};
const VOLUME = 0.12;

let audio: AudioContext | null = null;
let unlocked = false; // started once by the user's click or key: it may start again by itself
let resting: ReturnType<typeof setTimeout> | undefined;

// A page may start sound only after the user's own click or key (WebKit, Chromium). The
// first one starts it and lets it rest at once: the chime of a task that ends later, with
// no click of the user's, is heard.
function unlock(): void {
  if (unlocked || typeof AudioContext === "undefined") return;
  const ctx = (audio ??= new AudioContext());
  ctx
    .resume()
    .then(() => {
      unlocked = true;
      if (resting === undefined) rest(ctx, 0); // not playing a chime now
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
    if (ctx.state === "running") ctx.suspend().catch(() => {});
  }, after);
}

function tone(ctx: AudioContext, frequency: number, at: number): void {
  const envelope = ctx.createGain();
  envelope.gain.setValueAtTime(0.0001, at);
  envelope.gain.exponentialRampToValueAtTime(VOLUME, at + 0.012);
  envelope.gain.exponentialRampToValueAtTime(0.0001, at + 0.6);
  envelope.connect(ctx.destination);
  // A quiet overtone an octave up: a small bell, not a beep.
  for (const [multiple, level] of [
    [1, 1],
    [2, 0.18],
  ]) {
    const oscillator = ctx.createOscillator();
    const gain = ctx.createGain();
    oscillator.frequency.value = frequency * multiple;
    gain.gain.value = level;
    oscillator.connect(gain).connect(envelope);
    oscillator.start(at);
    oscillator.stop(at + 0.65);
  }
}

/** Play the chime of this kind of news (also the settings' "listen"). */
export function chime(kind: AlertKind): void {
  if (typeof AudioContext === "undefined") return;
  const ctx = (audio ??= new AudioContext());
  ctx.resume().catch(() => {}); // silent until the user's first click or key (see unlock)
  const start = ctx.currentTime + 0.02;
  for (const [frequency, delay] of NOTES[SOUNDS[kind]]) tone(ctx, frequency, start + delay);
  rest(ctx, 1500);
}

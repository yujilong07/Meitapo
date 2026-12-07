// The conversation as the window shows it (decision 46): the chat's messages turned into
// blocks in the order things happened. Everything the model or Meitapo does is a row of a
// timeline (a tool call, reasoning, a push, a diagnosis, how a step ended); rows that
// follow each other form one timeline. Words, plans, the supervisor's verdict and the
// summary of a request are blocks of their own.

import type { Chat, Message, PlanStep, Task, ToolCall } from "./types";

export type Row =
  | { kind: "call"; key: string; call: ToolCall }
  | { kind: "think"; key: string; message: Message } // the model's reasoning in a step
  | { kind: "note"; key: string; message: Message } // Meitapo's own step: push, stuck, diagnosis...
  | { kind: "end"; key: string; message: Message }; // a step that ended badly: cut, stopped, error...

export type Block =
  | { kind: "user"; key: string; text: string }
  | { kind: "text"; key: string; message: Message } // the model's words (a question too)
  | { kind: "rows"; key: string; rows: Row[] }
  | { kind: "plan"; key: string; steps: PlanStep[]; carried: boolean }
  | { kind: "supervisor"; key: string; message: Message }
  | { kind: "hint"; key: string; message: Message } // how to run the program
  | { kind: "changes"; key: string; calls: ToolCall[] } // the files a request changed
  | { kind: "sources"; key: string; urls: string[] } // the pages a request read
  | { kind: "meta"; key: string; message: Message } // speed, tokens, copy
  | { kind: "queued"; key: string; task: Task };

/** A plan as the app kept it (update_plan's detail, or a plan carried over); null if none. */
export function planOf(text: string | undefined): PlanStep[] | null {
  try {
    const steps = JSON.parse(text ?? "");
    if (!Array.isArray(steps)) return null;
    const known = ["pending", "in_progress", "done"];
    const kept = steps
      .filter((s) => s && typeof s.step === "string" && s.step.trim())
      .map((s) => ({ step: s.step.trim(), status: known.includes(s.status) ? s.status : "pending" }));
    return kept.length ? kept : null;
  } catch {
    return null;
  }
}

/** A step that ended in a way the user should see. */
export function endOf(message: Message): boolean {
  return (
    message.status === "error" ||
    message.status === "stopped" ||
    message.repeat ||
    message.kind === "cut" ||
    message.kind === "no_answer"
  );
}

/** `chat`'s blocks; `queued`: its requests waiting their turn; `busy`: its latest request
 * is still under way (no summary for it yet). */
export function blocks(chat: Chat, queued: Task[], busy: boolean): Block[] {
  const out: Block[] = [];
  let rows: Row[] | null = null;
  let request: Message[] = []; // the messages after the latest request

  const row = (r: Row) => {
    if (!rows) {
      rows = [];
      out.push({ kind: "rows", key: `rows:${r.key}`, rows });
    }
    rows.push(r);
  };
  const block = (b: Block) => {
    rows = null;
    out.push(b);
  };
  // After a request's work: the files it changed, the pages it read, how fast it was.
  const summary = (last: boolean) => {
    if (last && busy) return;
    const calls = request.flatMap((m) => m.tool_calls);
    const changed = calls.filter((c) => c.change && (c.change.status === "applied" || c.change.status === "undone"));
    const first = request[0]?.id ?? "start";
    if (changed.length >= 2) block({ kind: "changes", key: `changes:${first}`, calls: changed });
    const urls = [...new Set(calls.filter((c) => c.name === "read_page" && c.status === "done").map((c) => c.web?.target ?? ""))];
    if (urls.filter(Boolean).length) block({ kind: "sources", key: `sources:${first}`, urls: urls.filter(Boolean) });
    const final = request.findLast((m) => m.role === "assistant");
    if (final?.stats && final.status !== "streaming" && final.content.trim() && !final.repeat)
      block({ kind: "meta", key: `meta:${final.id}`, message: final });
  };

  for (const m of chat.messages) {
    if (m.role === "user") {
      summary(false);
      request = [];
      block({ kind: "user", key: m.id, text: m.content });
      continue;
    }
    request.push(m);
    if (m.role === "note") {
      const steps = m.kind === "plan" ? planOf(m.detail?.plan) : null;
      if (m.kind === "supervisor") block({ kind: "supervisor", key: m.id, message: m });
      else if (m.kind === "run_hint") block({ kind: "hint", key: m.id, message: m });
      else if (steps) block({ kind: "plan", key: m.id, steps, carried: true });
      else if (m.kind !== "plan") row({ kind: "note", key: m.id, message: m });
      continue;
    }
    const streaming = m.status === "streaming";
    if (m.reasoning) row({ kind: "think", key: `think:${m.id}`, message: m });
    // a call's id comes from the model server and may repeat across steps: keyed by its message
    // the words, or the dots while nothing has come yet
    if (m.content.trim() || m.kind === "question" || (streaming && !m.reasoning && !m.tool_calls.length))
      block({ kind: "text", key: m.id, message: m });
    for (const call of m.tool_calls) {
      const steps = call.name === "update_plan" && call.status === "done" ? planOf(call.detail?.plan) : null;
      if (steps) block({ kind: "plan", key: `${m.id}:${call.id}`, steps, carried: false });
      else row({ kind: "call", key: `${m.id}:${call.id}`, call });
    }
    if (endOf(m)) row({ kind: "end", key: `end:${m.id}`, message: m });
  }
  summary(true);
  for (const task of queued) {
    // a task waiting to go on where it stopped has its request in the chat already
    if (!task.message_id) block({ kind: "user", key: `queued-text:${task.id}`, text: task.request });
    block({ kind: "queued", key: `queued:${task.id}`, task });
  }
  return out;
}

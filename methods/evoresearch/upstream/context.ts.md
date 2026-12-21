```typescript
import type { SessionSummary } from "./summary.js";
import type { AgentMessage } from "@earendil-works/pi-agent-core";
import { readRecordedSession } from "./session-records.js";
export {
  reference,
  readRecordedSession,
  openRecordedSession,
} from "./session-records.js";
import { contentText } from "@earendil-works/pi-ai";
import {
  SessionManager,
  sessionEntryToContextMessages,
  convertToLlm,
  findCutPoint,
  estimateTokens,
  serializeConversation,
  type SessionEntry,
  type SessionBeforeCompactEvent,
  type ExtensionFactory,
} from "@earendil-works/pi-coding-agent";
import type { Role, SessionRef } from "../protocol/index.js";
import { modelContextEntries } from "./context-entries.js";

export interface SummaryRequest {
  role: Role;
  messages: AgentMessage[];
  previousSummary?: string;
  instructions: string;
  signal?: AbortSignal;
}
export type Summarize = (request: SummaryRequest) => Promise<string>;
const researchSummaryInstructions =
  "This summary lets the Researcher continue directing the research. Preserve hypotheses, uncertainty, decisions, experiment identities, commits, measured values and unfinished work. Distinguish observations from suggested next steps and historical states from current facts. Condense bulky tool JSON and repeated logs into relevant findings and references; omit obsolete state dumps and full task/handoff file contents.";
const reviewerSummaryInstructions =
  "This summary provides historical Researcher background for a Reviewer that will receive a separate review task. Preserve research goals, explicit constraints, proposal rationale, measured findings, references and unresolved questions relevant to checking the implementation. Distinguish measured facts from hypotheses. Treat the Researcher's goals and next steps as background, not the Reviewer's assignment or a review decision. Omit population listings, notification delivery and scheduling details.";

/** Immutable launch background shared in Supervisor memory for one Worker. */
export interface ReviewerBackground {
  summary: string;
  recentConversation: string;
}
export function assertClosedBranch(
  manager: SessionManager,
  leaf: string,
): void {
  const pending = new Set<string>();
  // modelContextEntries validates the branch before applying Pi's context edits.
  for (const entry of modelContextEntries(manager.getEntries(), leaf)) {
    if (entry.type !== "message") continue;
    const message = entry.message;
    if (message.role === "assistant")
      for (const content of message.content) {
        if (content.type === "toolCall") {
          if (pending.has(content.id))
            throw new Error(
              "The source branch contains duplicate pending tool identities.",
            );
          pending.add(content.id);
        }
      }
    if (message.role === "toolResult") {
      if (!pending.has(message.toolCallId))
        throw new Error("The fixed source has a tool result without its call.");
      pending.delete(message.toolCallId);
    }
  }
  if (pending.size)
    throw new Error(
      "The fixed source leaf ends inside an unfinished tool interaction.",
    );
}
export {
  completeLaunchSnapshot,
  recordedLaunchResult,
} from "./launch-context.js";
/** Native per-message estimates also account for images and tool calls. */
function estimatedContextTokens(entries: SessionEntry[]): number {
  return entries
    .flatMap(sessionEntryToContextMessages)
    .reduce((tokens, message) => tokens + estimateTokens(message), 0);
}
/** Pi's summary serializer caps tool results at 2,000 characters. Retained
 * reference text must keep those results intact; other messages use Pi's format.
 * This operates on native message objects, never parses formatted transcripts.
 */
function renderRecentConversation(entries: SessionEntry[]): string {
  return convertToLlm(entries.flatMap(sessionEntryToContextMessages))
    .map((message) => {
      if (message.role !== "toolResult")
        return serializeConversation([message]);
      const text = contentText(message.content, "");
      return text ? `[Tool result]: ${text}` : "";
    })
    .filter(Boolean)
    .join("\n\n");
}
/** A fresh Reviewer receives quoted reference material, not the Researcher's messages. */
export async function prepareReviewerBackground(options: {
  source: SessionRef;
  cwd: string;
  summarize: Summarize;
  keepRecentTokens: number;
}): Promise<ReviewerBackground> {
  const { source: ref, cwd } = options;
  if (!ref.leaf_id)
    throw new Error("The fixed source session leaf is missing.");
  const { manager: source } = readRecordedSession(ref, cwd);
  const entries = modelContextEntries(source.getEntries(), ref.leaf_id);
  const lastCompact = entries.findLastIndex(
    (entry) => entry.type === "compaction",
  );
  const tail = entries.length
    ? findCutPoint(
        entries,
        lastCompact + 1,
        entries.length,
        options.keepRecentTokens,
      ).firstKeptEntryIndex
    : 0;
  // Role handoff summarizes the whole snapshot; the recent excerpt supplements it.
  const messages = entries.flatMap(sessionEntryToContextMessages);
  const summary = serializeConversation(convertToLlm(messages)).trim()
    ? await options.summarize({
        role: "reviewer",
        messages,
        instructions: reviewerSummaryInstructions,
      })
    : "No Researcher discussion is available to summarize.";
  return {
    summary,
    recentConversation: renderRecentConversation(entries.slice(tail)),
  };
}

/** Read the parent's fixed context, then seed only its summary in the new Worker. */
export async function initializeWorkerContext(options: {
  manager: SessionManager;
  source: SessionRef;
  cwd: string;
  summarize: Summarize;
}): Promise<void> {
  const { manager, source: ref } = options;
  if (!ref.leaf_id)
    throw new Error("The fixed source session leaf is missing.");
  const { manager: parent } = readRecordedSession(ref, options.cwd);
  assertClosedBranch(parent, ref.leaf_id);
  const entries = modelContextEntries(parent.getEntries(), ref.leaf_id);
  const summary = await options.summarize({
    role: "worker",
    messages: entries.flatMap(sessionEntryToContextMessages),
    instructions:
      "This summary provides implementation and experiment background for a child Worker that will receive a separate assignment. Treat the parent Worker's goals, progress and next steps as historical context. Preserve measured results, relevant commits, code and run output paths, debug findings and uncertainty; distinguish measured facts from follow-up ideas. Omit population listings, unrelated Workers and research inbox messages.",
  });
  manager.appendCompaction(
    summary,
    null,
    estimatedContextTokens(entries),
    { role: "worker", purpose: "initial-inheritance" },
    true,
  );
}
/** Summarize historical discussion; runtime context belongs in separate messages. */
export function researcherSummary(
  request: Omit<SummaryRequest, "role" | "instructions"> & {
    instructions?: string;
  },
  summarize: Summarize,
): Promise<string> {
  return summarize({
    ...request,
    role: "researcher",
    instructions:
      researchSummaryInstructions +
      (request.instructions ? "\n" + request.instructions : ""),
  });
}

/** Replace model context with a summary while retaining the session's full history. */
export async function initializeRefreshedContext(options: {
  manager: SessionManager;
  source: SessionRef;
  cwd: string;
  summarize: Summarize;
  allowInterruptedSource?: boolean;
  prepareContinuation?: () => string | Promise<string>;
  signal?: AbortSignal;
}): Promise<string> {
  if (!options.source.leaf_id)
    throw new Error("Refresh source session has no conversation.");
  const { manager: source } = readRecordedSession(options.source, options.cwd);
  // On an explicit reload, an incomplete tool interaction is historical input
  // to the summarizer, never replayed as native tool calls or fabricated results.
  if (!options.allowInterruptedSource)
    assertClosedBranch(source, options.source.leaf_id);
  const entries = modelContextEntries(
    source.getEntries(),
    options.source.leaf_id,
  );
  const summary = await researcherSummary(
    {
      messages: entries.flatMap(sessionEntryToContextMessages),
      signal: options.signal,
    },
    options.summarize,
  );
  // Compose the next input before committing the reset, so a cancelled or
  // failed preparation leaves the original context available.
  const continuation = (await options.prepareContinuation?.()) ?? "";
  options.signal?.throwIfAborted();
  // Keep source provenance as metadata; Pi's retain-none compaction projects
  // only the summary into context, retaining earlier entries in Full History.
  options.manager.appendCustomEntry(
    "evoresearch-refresh-source",
    options.source,
  );
  options.manager.appendCompaction(
    summary,
    null,
    estimatedContextTokens(entries),
    { role: "researcher", purpose: "refresh" },
    true,
  );
  return continuation;
}

/** Only Researcher overrides later compaction. Worker and Reviewer retain Pi's default. */
export function researcherCompaction(options: {
  prepareSummary: (signal?: AbortSignal) => Promise<SessionSummary>;
  prepareContinuation?: () => string | Promise<string>;
  appendContext: (content: string) => void;
  onError: (error: unknown, signal: AbortSignal) => void;
}): ExtensionFactory {
  return (pi) => {
    let continuation = "";
    pi.on(
      "session_before_compact",
      async (event: SessionBeforeCompactEvent) => {
        try {
          continuation = "";
          const prepared = await options.prepareSummary(event.signal);
          const p = event.preparation;
          const summary = await researcherSummary(
            {
              messages: [...p.messagesToSummarize, ...p.turnPrefixMessages],
              previousSummary: p.previousSummary,
              instructions: event.customInstructions,
              signal: event.signal,
            },
            prepared.summarize,
          );
          const context = (await options.prepareContinuation?.()) ?? "";
          event.signal.throwIfAborted();
          continuation = context;
          return {
            compaction: {
              summary,
              firstKeptEntryId: p.firstKeptEntryId,
              tokensBefore: p.tokensBefore,
              details: { role: "researcher", purpose: "research-memory" },
            },
          };
        } catch (error) {
          options.onError(error, event.signal);
          // Pi reports thrown hook errors and then falls back to its generic summary.
          // Explicit cancellation prevents a second, unprotected summary request.
          return { cancel: true };
        }
      },
    );
    pi.on("session_compact", (event) => {
      const details = event.compactionEntry.details as
        { purpose?: string } | undefined;
      if (continuation && details?.purpose === "research-memory")
        options.appendContext(continuation);
      continuation = "";
    });
    pi.on("session_compact_failed", () => {
      continuation = "";
    });
  };
}
```

"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUp, Check, History, Plus, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import * as React from "react";
import { Button } from "@/components/ui/button";
import { EffortPicker, ModelPicker } from "@/components/assistant/model-controls";
import { RuleHomePicker, useRuleHomes, type RuleHome } from "@/components/rules/rule-home-picker";
import { Textarea } from "@/components/ui/textarea";
import { aegisApi, streamChatMessage } from "@/lib/api-client";
import { cn } from "@/lib/utils";
import type { ChatAction, ChatMessage, ChatProvider } from "@/types/domain";

type PendingAction = Pick<ChatAction, "id" | "kind" | "status" | "publicSummary" | "editsRule">;
const suggestions = [
  { title: "Draft a rule", detail: "Turn an instruction into a rule for review.", prompt: "Draft a rule that blocks calls to delete_inventory." },
  { title: "Investigate blocked actions", detail: "Find the agents and rules involved.", prompt: "Summarize recent blocked actions and show their activity records." },
  { title: "Understand my setup", detail: "See the agents and rules in this organization.", prompt: "Which agents and rules are currently configured in my organization?" },
  { title: "Connect an agent", detail: "Get guidance for connecting a new integration.", prompt: "Help me connect a new agent to my Finance team." }
];

export default function AssistantPage() {
  return <React.Suspense fallback={<p>Loading assistant…</p>}><AssistantWorkspace /></React.Suspense>;
}
function AssistantWorkspace() {
  const searchParams = useSearchParams(); const cache = useQueryClient();
  const conversations = useQuery({ queryKey: ["chat-conversations"], queryFn: aegisApi.listChatConversations });
  const models = useQuery({ queryKey: ["chat-model-options"], queryFn: aegisApi.listChatModelOptions });
  const [id, setId] = React.useState<string | null>(null);
  const [draft, setDraft] = React.useState(searchParams.get("prompt") ?? "");
  const [provider, setProvider] = React.useState<ChatProvider>("anthropic"); const [model, setModel] = React.useState("");
  const [effort, setEffort] = React.useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = React.useState(false);
  const [streaming, setStreaming] = React.useState(false); const [reply, setReply] = React.useState("");
  const [thinking, setThinking] = React.useState("");
  const [activity, setActivity] = React.useState(""); const [error, setError] = React.useState("");
  const [optimistic, setOptimistic] = React.useState<ChatMessage | null>(null);
  const [pending, setPending] = React.useState<PendingAction[]>([]);
  const log = React.useRef<HTMLDivElement>(null);
  const end = React.useRef<HTMLDivElement>(null); const composer = React.useRef<HTMLTextAreaElement>(null);
  const [inputHeight, setInputHeight] = React.useState(24);
  React.useLayoutEffect(() => {
    const input = composer.current;
    if (!input) return;
    input.style.height = "24px";
    const height = Math.min(144, Math.max(24, input.scrollHeight));
    input.style.height = `${height}px`;
    setInputHeight(height);
  }, [draft]);
  const selected = React.useRef(false);
  const beforeSendCount = React.useRef(0);
  React.useEffect(() => { if (!selected.current && conversations.data) { selected.current = true; if (!searchParams.get("prompt")) setId(conversations.data[0]?.id ?? null); } }, [conversations.data, searchParams]);
  const option = models.data?.find(m => m.provider === provider && m.model === model);
  // Fall back to the first offered model, and to the model's default effort when the chosen
  // effort isn't one it supports.
  React.useEffect(() => { if (models.data?.length && !option) { setProvider(models.data[0].provider); setModel(models.data[0].model); } }, [models.data, option]);
  React.useEffect(() => { if (option && (effort === null || !option.reasoningEfforts.includes(effort))) setEffort(option.defaultReasoningEffort); }, [option, effort]);
  const reasoningEffort = effort ?? undefined;
  const detail = useQuery({ queryKey: ["chat-conversation", id], queryFn: () => aegisApi.getChatConversation(id ?? ""), enabled: Boolean(id) });
  const messages = detail.data?.messages ?? [];
  React.useEffect(() => { if (messages.length || reply || optimistic || pending.length) end.current?.scrollIntoView({ block: "nearest" }); else log.current?.scrollTo({ top: 0 }); }, [messages.length, reply, optimistic, pending]);
  const actions = new Map<string, PendingAction>();
  for (const a of detail.data?.actions ?? []) if (a.status === "pending") actions.set(a.id, a);
  for (const a of pending) if (a.status === "pending") actions.set(a.id, a);
  function newChat() { if (streaming) return; selected.current = true; setId(null); setDraft(""); setReply(""); setThinking(""); setOptimistic(null); setPending([]); setError(""); setActivity(""); composer.current?.focus(); }
  const approval = useMutation({ mutationFn: ({ actionId, approved, home }: { actionId: string; approved: boolean; home?: RuleHome }) => aegisApi.approveChatAction(actionId, approved, home), onSuccess: async (_result, variables) => { setPending(current => current.filter(a => a.id !== variables.actionId)); await cache.invalidateQueries({ queryKey: ["chat-conversation", id] }); await cache.invalidateQueries({ queryKey: ["rules"] }); await cache.invalidateQueries({ queryKey: ["governance"] }); }, onError: e => setError(e instanceof Error ? e.message : "Unable to apply this change") });
  const deletion = useMutation({ mutationFn: aegisApi.deleteChatConversation, onSuccess: async (_result, deleted) => { if (id === deleted) newChat(); await cache.invalidateQueries({ queryKey: ["chat-conversations"] }); cache.removeQueries({ queryKey: ["chat-conversation", deleted] }); }, onError: e => setError(e instanceof Error ? e.message : "Unable to delete chat") });
  async function send(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); const content = draft.trim(); if (!content || streaming) return;
    beforeSendCount.current = messages.length;
    setStreaming(true); setError(""); setReply(""); setThinking(""); setActivity("Working…"); setDraft("");
    setOptimistic({ id: "sending", conversationId: id ?? "", role: "user", content, createdAt: null });
    try {
      let active = id;
      if (!active) { const created = await aegisApi.createChatConversation({ provider, model, reasoningEffort, title: content.slice(0, 72) }); active = created.id; setId(active); await cache.invalidateQueries({ queryKey: ["chat-conversations"] }); }
      let failed = false; let done = false;
      await streamChatMessage(active, { content, provider, model, reasoningEffort }, {
        onDelta: delta => setReply(current => current + delta),
        onThinking: delta => setThinking(current => current + delta),
        onStatus: status => setActivity(status),
        onAction: action => setPending(current => [...current.filter(a => a.id !== action.id), action]),
        onError: message => { failed = true; setError(message); },
        onDone: () => { done = true; },
      });
      await cache.invalidateQueries({ queryKey: ["chat-conversation", active] });
      await cache.invalidateQueries({ queryKey: ["chat-conversations"] });
      if (!done && !failed) { failed = true; setError("The response ended early. Your message is saved; try again."); }
      if (!failed) { setReply(""); setOptimistic(null); }
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to send message"); setDraft(content); setOptimistic(null); }
    finally { setStreaming(false); setActivity(""); setThinking(""); }
  }
  const loadError = conversations.error ?? models.error ?? detail.error;
  const visibleOptimistic = optimistic && !messages.slice(beforeSendCount.current).some(m => m.role === "user" && m.content === optimistic.content);
  return <div className="flex h-[calc(100dvh-8rem)] min-h-[420px] min-w-0 gap-5">
    {historyOpen && <aside aria-label="Chat history" className="flex w-56 shrink-0 flex-col overflow-hidden rounded-lg border bg-card max-md:absolute max-md:inset-x-4 max-md:top-28 max-md:z-30 max-md:w-auto max-md:shadow-xl"><div className="flex items-center justify-between border-b p-4"><h2 className="text-sm font-semibold">History</h2><Button size="icon" variant="ghost" aria-label="Close history" onClick={() => setHistoryOpen(false)}><X /></Button></div><div className="flex-1 space-y-1 overflow-auto p-2">{!conversations.data?.length && <p className="p-3 text-sm text-muted-foreground">Your chats will appear here.</p>}{conversations.data?.map(c => <div key={c.id} className={cn("group flex items-center rounded-lg", id === c.id && "bg-secondary")}><button disabled={streaming} className="min-w-0 flex-1 truncate p-3 text-left text-sm hover:bg-secondary/50" onClick={() => { setId(c.id); setPending([]); setOptimistic(null); setReply(""); setError(""); setHistoryOpen(false); setProvider(c.provider); setModel(c.model); setEffort(c.reasoningEffort); }}>{c.title === "AEGIS Agent" ? "Untitled chat" : c.title}</button><Button variant="ghost" size="icon" aria-label={`Delete ${c.title}`} disabled={streaming || deletion.isPending} onClick={() => { if (window.confirm(`Delete “${c.title}” and its chat history?`)) deletion.mutate(c.id); }}><Trash2 className="h-3.5 w-3.5" /></Button></div>)}</div></aside>}
    <section className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-xl border bg-card">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b px-5 py-4"><div className="min-w-0"><h1 className="text-lg font-semibold">Assistant</h1><p className="mt-1 text-xs text-muted-foreground">Rules, activity, and agent setup</p></div><div className="flex items-center gap-2"><Button variant="ghost" size="sm" onClick={() => setHistoryOpen(!historyOpen)} aria-expanded={historyOpen}><History />History</Button><Button variant="outline" size="sm" onClick={newChat} disabled={streaming}><Plus />New chat</Button></div></header>
      <div ref={log} style={{ paddingBottom: inputHeight + 100, scrollPaddingBottom: inputHeight + 100 }} className="min-h-0 flex-1 overflow-y-auto px-5 py-6 md:px-8" role="log" aria-label="Conversation" aria-live="polite">
        <div className="mx-auto max-w-3xl space-y-6">
          {loadError && <p role="alert" className="rounded-lg border border-destructive/30 p-4 text-sm text-destructive">{loadError instanceof Error ? loadError.message : "Unable to load assistant"}</p>}
          {detail.isLoading && id && <p className="text-sm text-muted-foreground">Loading chat…</p>}
          {!id && !streaming && <div className="py-8 md:py-12"><h2 className="text-2xl font-semibold">What would you like to protect?</h2><p className="mt-3 max-w-xl text-sm leading-6 text-muted-foreground">Draft a rule, investigate an agent decision, or understand your organization’s setup. Review proposed changes before applying them.</p><div className="mt-7 grid gap-3 sm:grid-cols-2">{suggestions.map(s => <button key={s.title} className="rounded-xl border p-4 text-left transition-colors hover:border-primary/50 hover:bg-secondary/40" onClick={() => { setDraft(s.prompt); composer.current?.focus(); }}><span className="block text-sm font-medium">{s.title}</span><span className="mt-2 block text-xs leading-5 text-muted-foreground">{s.detail}</span></button>)}</div></div>}
          {messages.map(m => <Message key={m.id} message={m} />)}
          {visibleOptimistic && optimistic && <Message message={optimistic} />}
          {thinking && <Thinking text={thinking} active={streaming && !reply} />}
          {reply && <Message message={{ id: "stream", conversationId: id ?? "", role: "assistant", content: reply, createdAt: null }} />}
          {streaming && <p role="status" className="text-xs text-muted-foreground">{activity || "Working…"}</p>}
          {[...actions.values()].map(action => <ActionCard key={action.id} action={action} busy={approval.isPending} onApprove={(approved, home) => approval.mutate({ actionId: action.id, approved, home })} />)}
          {error && <p role="alert" className="rounded-lg border border-destructive/30 p-4 text-sm text-destructive">{error}</p>}
          <div ref={end} />
        </div>
      </div>
      <form onSubmit={send} className="pointer-events-none absolute inset-x-0 bottom-0 bg-gradient-to-t from-card via-card/95 to-transparent px-4 pb-5 pt-8 md:px-8"><div className="mx-auto max-w-3xl"><div className="pointer-events-auto flex items-end gap-3 rounded-[28px] border border-border/70 bg-secondary p-3 pl-5 shadow-lg focus-within:ring-1 focus-within:ring-ring"><label htmlFor="assistant-message" className="sr-only">Message the assistant</label><Textarea ref={composer} id="assistant-message" rows={1} className="my-1.5 h-6 min-h-0 max-h-36 min-w-0 flex-1 resize-none rounded-none border-0 bg-transparent p-0 leading-6 shadow-none focus-visible:ring-0" placeholder="Ask about rules or agent activity…" value={draft} onChange={e => setDraft(e.target.value)} onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); e.currentTarget.form?.requestSubmit(); } }} /><div className="flex shrink-0 items-center gap-1"><ModelPicker options={models.data ?? []} provider={provider} model={model} disabled={streaming} onChange={m => { setProvider(m.provider); setModel(m.model); }} />{option && <EffortPicker efforts={option.reasoningEfforts} value={effort} defaultEffort={option.defaultReasoningEffort} disabled={streaming} onChange={setEffort} />}{models.data && models.data.length === 0 && <span className="text-xs text-muted-foreground">Assistant unavailable</span>}<Button type="submit" size="icon" className="rounded-full" aria-label="Send message" disabled={streaming || !draft.trim() || Boolean(loadError)}><ArrowUp /></Button></div></div></div></form>
    </section>
  </div>;
}
function Thinking({ text, active }: { text: string; active: boolean }) {
  return <details open={active} className="group rounded-lg border border-border/60 px-4 py-2 text-xs text-muted-foreground"><summary className="cursor-pointer select-none font-medium">{active ? "Thinking…" : "Thought process"}</summary><div className="mt-2 max-h-48 overflow-y-auto whitespace-pre-wrap leading-5">{text}</div></details>;
}
function Message({ message }: { message: ChatMessage }) {
  const user = message.role === "user";
  return <div className={cn("flex", user && "justify-end")}><div className={cn("min-w-0 text-sm leading-7", user ? "max-w-[85%] rounded-2xl bg-secondary px-4 py-3" : "w-full")}><p className="mb-1 text-xs font-medium text-muted-foreground">{user ? "You" : "Assistant"}</p><div className="whitespace-pre-wrap break-words">{message.content.split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(\/[^)]+\))/g).map((part, i) => { if (part.startsWith("**")) return <strong key={i}>{part.slice(2, -2)}</strong>; if (part.startsWith("`")) return <code key={i} className="rounded bg-secondary px-1 py-0.5 text-xs">{part.slice(1, -1)}</code>; const link = part.match(/^\[([^\]]+)\]\((\/(?:audit|agents|settings|rules|administration)(?:\/[^)]*)?)\)$/); return link ? <Link key={i} className="text-primary underline underline-offset-4" href={link[2]}>{link[1]}</Link> : <React.Fragment key={i}>{part}</React.Fragment>; })}</div></div></div>;
}
function ActionCard({ action, busy, onApprove }: { action: PendingAction; busy: boolean; onApprove: (approved: boolean, home?: RuleHome) => void }) {
  // A new rule lives where its author may create rules; an edit keeps the rule's home.
  const homes = useRuleHomes(); const [homeKey, setHomeKey] = React.useState("");
  const home = homes.find(h => h.key === homeKey) ?? homes[0];
  const choosesHome = action.kind === "rule_draft" && !action.editsRule && homes.length > 1;
  return <section className="space-y-3 rounded-xl border border-primary/30 bg-primary/5 p-5"><p className="text-sm font-semibold">{action.kind === "rule_draft" ? "Review this rule" : "Next step"}</p><p className="whitespace-pre-wrap text-sm leading-6 text-muted-foreground">{action.publicSummary}</p>{choosesHome && home && <RuleHomePicker id={`home-${action.id}`} choices={homes} value={home.key} onChange={setHomeKey} />}{action.kind === "rule_draft" ? <div className="flex gap-2"><Button size="sm" disabled={busy} onClick={() => onApprove(true, action.editsRule || !home ? undefined : { scope: home.scope, unitId: home.unitId })}><Check />{busy ? "Saving…" : "Save rule"}</Button><Button size="sm" variant="outline" disabled={busy} onClick={() => onApprove(false)}>Discard draft</Button></div> : <Button asChild variant="outline" size="sm"><Link href="/agents/new">Open agent setup</Link></Button>}</section>;
}

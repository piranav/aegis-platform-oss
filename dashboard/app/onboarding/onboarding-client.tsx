"use client";

import { AlertTriangle, Check, Copy, KeyRound, RotateCw } from "lucide-react";
import { useRouter } from "next/navigation";
import * as React from "react";

import { AuthPanel } from "@/components/auth/auth-panel";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { agentSetupSnippetTitle, buildAgentSetupSnippet } from "@/lib/agent-setup-snippets";
import { aegisApi, getAegisApiUrl } from "@/lib/api-client";
import type { AgentCreatedKey, AgentFramework, DashboardUser } from "@/types/domain";

export function OnboardingClient({ user }: { user: DashboardUser }) {
  const router = useRouter();
  const [agentName, setAgentName] = React.useState("production-agent");
  const [agentFramework, setAgentFramework] = React.useState<AgentFramework>("custom");
  const [createdKey, setCreatedKey] = React.useState<AgentCreatedKey | null>(null);
  const [copied, setCopied] = React.useState(false);
  const [savedConfirmed, setSavedConfirmed] = React.useState(false);
  const [error, setError] = React.useState("");
  const [pending, setPending] = React.useState(false);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setPending(true);
    try {
      const result = await aegisApi.completeOnboarding({ agentName, agentFramework });
      setCreatedKey(result.key);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to complete onboarding");
    } finally {
      setPending(false);
    }
  }

  async function skip() {
    setError("");
    setPending(true);
    try {
      await aegisApi.completeOnboarding({});
      router.push("/settings/directory");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to complete onboarding");
      setPending(false);
    }
  }

  async function copyKey() {
    if (!createdKey) return;
    await navigator.clipboard.writeText(createdKey.apiKey);
    setCopied(true);
  }

  const setupSnippet =
    createdKey &&
    buildAgentSetupSnippet({
      framework: agentFramework,
      apiUrl: getAegisApiUrl(),
      apiKey: createdKey.apiKey,
      agentName
    });

  return (
    <AuthPanel
      title="Set up Aegis"
      detail={`Connect ${user.organizationName}'s first agent, or invite your team first. Models are included, so there are no API keys to set up.`}
    >
      <form className="space-y-4" onSubmit={submit}>
        <div>
          <h2 className="text-lg font-semibold tracking-normal">Connect your first agent</h2>
          <p className="mt-1 text-sm text-muted-foreground">You&apos;ll get a key for it. You can add more agents later.</p>
        </div>
        {error ? <p className="rounded-sm border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">{error}</p> : null}
        <div className="grid gap-2">
          <Label htmlFor="agent-name">Agent name</Label>
          <Input id="agent-name" value={agentName} onChange={(event) => setAgentName(event.target.value)} required />
        </div>
        <div className="grid gap-2">
          <Label htmlFor="framework">How is your agent built?</Label>
          <Select id="framework" value={agentFramework} onChange={(event) => setAgentFramework(event.target.value as AgentFramework)}>
            <option value="custom">Custom</option>
            <option value="openai-agents">OpenAI Agents</option>
            <option value="claude">Claude Agent SDK</option>
            <option value="openclaw">OpenClaw</option>
          </Select>
        </div>
        <Button type="submit" className="w-full" disabled={pending}>
          {pending ? <RotateCw className="animate-spin" /> : <KeyRound />}
          Create connection key
        </Button>
        <Button type="button" variant="ghost" className="w-full" disabled={pending} onClick={skip}>
          Skip and invite my team
        </Button>
      </form>

      <Dialog
        open={Boolean(createdKey)}
        onOpenChange={() => undefined}
        title="API key generated"
        description="This key is shown once. Store it in the agent runtime environment before entering the dashboard."
      >
        <div className="space-y-5">
          <div className="flex gap-3 rounded-sm border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-100">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <p>You will not see this API key again.</p>
          </div>
          <div className="rounded-sm border bg-background p-3 font-mono text-sm break-all">{createdKey?.apiKey}</div>
          {setupSnippet ? (
            <div className="space-y-2">
              <div className="text-sm font-medium">{agentSetupSnippetTitle(agentFramework)}</div>
              <pre className="max-h-72 overflow-auto rounded-sm border bg-background p-3 text-xs text-muted-foreground">{setupSnippet}</pre>
            </div>
          ) : null}
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={savedConfirmed} onChange={(event) => setSavedConfirmed(event.target.checked)} />
            I have copied and stored this key.
          </label>
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={copyKey}>
              {copied ? <Check /> : <Copy />}
              {copied ? "Copied" : "Copy"}
            </Button>
            <Button onClick={() => router.push("/dashboard")} disabled={!savedConfirmed}>
              Enter dashboard
            </Button>
          </div>
        </div>
      </Dialog>
    </AuthPanel>
  );
}

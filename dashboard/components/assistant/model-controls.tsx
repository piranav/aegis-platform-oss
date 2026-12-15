"use client";

import { Brain, Check, ChevronDown } from "lucide-react";
import * as React from "react";
import { cn } from "@/lib/utils";
import type { ChatModelOption, ChatProvider } from "@/types/domain";

const PROVIDER_NAMES: Record<ChatProvider, string> = { anthropic: "Anthropic", openai: "OpenAI" };
const EFFORT_NAMES: Record<string, string> = {
  none: "None",
  minimal: "Minimal",
  low: "Low",
  medium: "Medium",
  high: "High",
  xhigh: "Extra high",
  max: "Max"
};

export function effortName(effort: string | null | undefined) {
  return effort ? (EFFORT_NAMES[effort] ?? effort) : "Default";
}

function usePopover() {
  const [open, setOpen] = React.useState(false);
  const root = React.useRef<HTMLDivElement>(null);
  const trigger = React.useRef<HTMLButtonElement>(null);
  React.useEffect(() => {
    if (!open) return;
    function onPointer(event: MouseEvent) {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setOpen(false);
        trigger.current?.focus();
      }
    }
    document.addEventListener("mousedown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);
  return { open, setOpen, root, trigger };
}

const triggerClass =
  "flex h-9 items-center gap-1.5 rounded-full px-2.5 text-xs text-muted-foreground transition-colors hover:bg-background/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50";
const panelClass = "absolute bottom-12 right-0 z-20 rounded-xl border bg-card p-2 text-sm shadow-lg";

export function ModelPicker({
  options,
  provider,
  model,
  disabled,
  onChange
}: {
  options: ChatModelOption[];
  provider: ChatProvider;
  model: string;
  disabled?: boolean;
  onChange: (option: ChatModelOption) => void;
}) {
  const { open, setOpen, root, trigger } = usePopover();
  const current = options.find((o) => o.provider === provider && o.model === model);
  const groups = (["anthropic", "openai"] as ChatProvider[])
    .map((p) => ({ provider: p, models: options.filter((o) => o.provider === p) }))
    .filter((group) => group.models.length);
  return (
    <div ref={root} className="relative">
      <button
        ref={trigger}
        type="button"
        className={triggerClass}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Model: ${current?.label ?? "choose a model"}`}
        disabled={disabled || options.length === 0}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="max-w-32 truncate">{current?.label ?? "Choose model"}</span>
        <ChevronDown className="h-3 w-3" aria-hidden />
      </button>
      {open && (
        <div role="menu" aria-label="Choose a model" className={cn(panelClass, "w-64")}>
          {groups.map((group) => (
            <div key={group.provider} role="group" aria-label={PROVIDER_NAMES[group.provider]} className="py-1">
              <p className="px-2.5 pb-1 pt-1.5 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                {PROVIDER_NAMES[group.provider]}
              </p>
              {group.models.map((option) => {
                const selected = option === current;
                return (
                  <button
                    key={option.model}
                    type="button"
                    role="menuitemradio"
                    aria-checked={selected}
                    autoFocus={selected}
                    className={cn(
                      "flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left hover:bg-secondary focus-visible:bg-secondary focus-visible:outline-none",
                      selected && "bg-secondary/60"
                    )}
                    onClick={() => {
                      onChange(option);
                      setOpen(false);
                      trigger.current?.focus();
                    }}
                  >
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-medium">{option.label}</span>
                      {option.tier && <span className="block text-xs text-muted-foreground">{option.tier}</span>}
                    </span>
                    {selected && <Check className="h-4 w-4 shrink-0 text-primary" aria-hidden />}
                  </button>
                );
              })}
            </div>
          ))}
          <p className="border-t px-2.5 pb-1 pt-2 text-xs text-muted-foreground">Models are provided by AEGIS.</p>
        </div>
      )}
    </div>
  );
}

export function EffortPicker({
  efforts,
  value,
  defaultEffort,
  disabled,
  onChange
}: {
  efforts: string[];
  value: string | null;
  defaultEffort: string | null;
  disabled?: boolean;
  onChange: (effort: string) => void;
}) {
  const { open, setOpen, root, trigger } = usePopover();
  const current = value ?? defaultEffort;
  const index = current ? efforts.indexOf(current) : -1;
  const radios = React.useRef<(HTMLButtonElement | null)[]>([]);

  function choose(next: number) {
    const bounded = Math.max(0, Math.min(efforts.length - 1, next));
    onChange(efforts[bounded]);
    radios.current[bounded]?.focus();
  }

  if (!efforts.length) return null;
  return (
    <div ref={root} className="relative">
      <button
        ref={trigger}
        type="button"
        className={triggerClass}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={`Reasoning effort: ${effortName(current)}`}
        title="Reasoning effort"
        disabled={disabled}
        onClick={() => setOpen((open) => !open)}
      >
        <Brain className="h-3.5 w-3.5" aria-hidden />
        <span className="hidden sm:inline">{effortName(current)}</span>
      </button>
      {open && (
        <div role="dialog" aria-label="Reasoning effort" className={cn(panelClass, "w-72 p-4")}>
          <div className="flex items-baseline justify-between">
            <span className="text-muted-foreground">Reasoning</span>
            <span className="font-medium">{effortName(current)}</span>
          </div>
          <div className="mt-4 flex justify-between text-xs text-muted-foreground" aria-hidden>
            <span>Faster</span>
            <span>Smarter</span>
          </div>
          <div
            role="radiogroup"
            aria-label="Reasoning effort, from faster to smarter"
            className="relative mt-2 flex h-9 items-center justify-between rounded-full bg-secondary px-1"
            onKeyDown={(event) => {
              if (event.key === "ArrowRight" || event.key === "ArrowUp") {
                event.preventDefault();
                choose(index + 1);
              } else if (event.key === "ArrowLeft" || event.key === "ArrowDown") {
                event.preventDefault();
                choose(index - 1);
              }
            }}
          >
            <div
              aria-hidden
              className="pointer-events-none absolute inset-y-1 left-1 rounded-full bg-muted-foreground/20 transition-all"
              // Covers the track from the left edge to the selected stop (stops are 1.75rem wide
              // inside 0.25rem padding).
              style={{
                width: index < 0 ? 0 : `calc(1.75rem + (100% - 2.25rem) * ${index / Math.max(1, efforts.length - 1)})`
              }}
            />
            {efforts.map((effort, i) => {
              const selected = i === index;
              return (
                <button
                  key={effort}
                  ref={(node) => {
                    radios.current[i] = node;
                  }}
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  aria-label={`${effortName(effort)}${effort === defaultEffort ? " (default)" : ""}`}
                  tabIndex={selected || (index < 0 && i === 0) ? 0 : -1}
                  autoFocus={selected}
                  className="relative z-10 flex h-7 w-7 items-center justify-center rounded-full focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                  onClick={() => choose(i)}
                >
                  <span
                    className={cn(
                      "block rounded-full transition-all",
                      selected ? "h-6 w-6 bg-foreground shadow" : "h-1.5 w-1.5 bg-muted-foreground/60"
                    )}
                  />
                </button>
              );
            })}
          </div>
          <p className="mt-3 text-center text-xs text-muted-foreground">
            {current === defaultEffort ? "Default for this model" : `Default: ${effortName(defaultEffort)}`}
          </p>
        </div>
      )}
    </div>
  );
}

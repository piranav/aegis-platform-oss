"use client";

import dynamic from "next/dynamic";
import * as React from "react";
import type { BeforeMount, Monaco, OnMount } from "@monaco-editor/react";
import type { editor as MonacoEditorTypes, IPosition } from "monaco-editor";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import {
  AEGIS_DSL_LANGUAGE_ID,
  DSL_KEYWORDS,
  DSL_PROPERTIES,
  DSL_TEMPLATE_KEYS,
  DSL_TEMPLATES,
  getDslTemplate,
  ONTOLOGY_CLASSES,
  type DslTemplateKey
} from "@/lib/dsl/catalog";
import type { DslCompileResult, DslDiagnostic } from "@/lib/dsl/compiler";
import { cn } from "@/lib/utils";

const MonacoEditor = dynamic(() => import("@monaco-editor/react").then((mod) => mod.default), {
  ssr: false,
  loading: () => <div className="flex h-full items-center justify-center text-sm text-muted-foreground">Loading editor...</div>
});

interface DslEditorProps {
  value: string;
  onChange: (value: string) => void;
  onCompileResult?: (result: DslCompileResult) => void;
  className?: string;
}

type EditorInstance = Parameters<OnMount>[0];

let monacoConfigured = false;

export function DslEditor({ value, onChange, onCompileResult, className }: DslEditorProps) {
  const editorRef = React.useRef<EditorInstance | null>(null);
  const monacoRef = React.useRef<Monaco | null>(null);
  const [turtle, setTurtle] = React.useState("");
  const [diagnostics, setDiagnostics] = React.useState<DslDiagnostic[]>([]);
  const [status, setStatus] = React.useState<"idle" | "compiling" | "ready" | "error">("idle");

  const applyMarkers = React.useCallback((nextDiagnostics: DslDiagnostic[]) => {
    const editor = editorRef.current;
    const monaco = monacoRef.current;
    const model = editor?.getModel();
    if (!editor || !monaco || !model) {
      return;
    }

    const lineCount = model.getLineCount();
    monaco.editor.setModelMarkers(
      model,
      AEGIS_DSL_LANGUAGE_ID,
      nextDiagnostics.map((diagnostic) => {
        const line = Math.min(Math.max(1, diagnostic.line), lineCount);
        return {
          severity: monaco.MarkerSeverity.Error,
          message: diagnostic.message,
          startLineNumber: line,
          startColumn: 1,
          endLineNumber: line,
          endColumn: Math.max(2, model.getLineMaxColumn(line))
        };
      })
    );
  }, []);

  React.useEffect(() => {
    const controller = new AbortController();
    const handle = window.setTimeout(async () => {
      setStatus("compiling");
      try {
        const response = await fetch("/api/rules/compile", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ dsl: value }),
          signal: controller.signal
        });
        const result = (await response.json()) as DslCompileResult;
        setDiagnostics(result.diagnostics);
        applyMarkers(result.diagnostics);
        if (result.ok) {
          setTurtle(result.turtle);
          setStatus("ready");
        } else {
          setStatus("error");
        }
        onCompileResult?.(result);
      } catch (error) {
        if ((error as Error).name === "AbortError") {
          return;
        }
        const result: DslCompileResult = {
          ok: false,
          turtle: "",
          diagnostics: [{ line: 1, message: "Could not reach the DSL compiler preview endpoint" }]
        };
        setDiagnostics(result.diagnostics);
        applyMarkers(result.diagnostics);
        setStatus("error");
        onCompileResult?.(result);
      }
    }, 500);

    return () => {
      window.clearTimeout(handle);
      controller.abort();
    };
  }, [applyMarkers, onCompileResult, value]);

  const beforeMount = React.useCallback<BeforeMount>((monaco) => {
    configureMonaco(monaco);
  }, []);

  const onMount = React.useCallback<OnMount>(
    (editor, monaco) => {
      editorRef.current = editor;
      monacoRef.current = monaco;
      applyMarkers(diagnostics);
      editor.focus();
    },
    [applyMarkers, diagnostics]
  );

  function insertTemplate(key: string) {
    const templateKey = DSL_TEMPLATE_KEYS.includes(key as DslTemplateKey) ? (key as DslTemplateKey) : "financial";
    onChange(getDslTemplate(templateKey).source);
  }

  return (
    <div className={cn("grid min-h-[620px] gap-4 xl:grid-cols-2", className)}>
      <Card className="overflow-hidden">
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>DSL Editor</CardTitle>
            <p className="mt-1 text-sm text-muted-foreground">.aegis policy source</p>
          </div>
          <div className="flex w-full items-center gap-2 sm:w-auto">
            <Select className="min-w-44" aria-label="Insert template" defaultValue="" onChange={(event) => insertTemplate(event.target.value)}>
              <option value="" disabled>
                Insert template
              </option>
              {DSL_TEMPLATES.map((template) => (
                <option key={template.key} value={template.key}>
                  {template.label}
                </option>
              ))}
            </Select>
          </div>
        </CardHeader>
        <CardContent className="h-[520px] p-0">
          <MonacoEditor
            height="100%"
            language={AEGIS_DSL_LANGUAGE_ID}
            path="policy.aegis"
            theme="aegis-dark"
            value={value}
            beforeMount={beforeMount}
            onMount={onMount}
            onChange={(nextValue) => onChange(nextValue ?? "")}
            options={{
              automaticLayout: true,
              fontSize: 14,
              fontLigatures: true,
              lineNumbersMinChars: 3,
              minimap: { enabled: false },
              padding: { top: 16, bottom: 16 },
              quickSuggestions: true,
              scrollBeyondLastLine: false,
              smoothScrolling: true,
              tabSize: 2,
              wordWrap: "on"
            }}
          />
        </CardContent>
      </Card>

      <Card className="overflow-hidden">
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>SHACL Preview</CardTitle>
            <p className="mt-1 text-sm text-muted-foreground">{previewStatus(status, diagnostics)}</p>
          </div>
          <Button variant={diagnostics.length ? "destructive" : "secondary"} size="sm" disabled>
            {diagnostics.length ? `${diagnostics.length} error${diagnostics.length === 1 ? "" : "s"}` : "Valid"}
          </Button>
        </CardHeader>
        <CardContent className="h-[520px] overflow-auto bg-background p-0">
          <pre className="min-h-full whitespace-pre-wrap p-4 font-mono text-sm leading-6 text-muted-foreground">
            {turtle || "@prefix aegis:  <http://aegis.dev/ontology#> .\n@prefix sh:     <http://www.w3.org/ns/shacl#> .\n@prefix xsd:    <http://www.w3.org/2001/XMLSchema#> .\n"}
          </pre>
        </CardContent>
      </Card>
    </div>
  );
}

function previewStatus(status: "idle" | "compiling" | "ready" | "error", diagnostics: DslDiagnostic[]) {
  if (status === "compiling") {
    return "Compiling...";
  }
  if (status === "error") {
    return diagnostics[0]?.message ?? "Compiler error";
  }
  if (status === "ready") {
    return "Compiled Turtle output";
  }
  return "Waiting for DSL input";
}

function configureMonaco(monaco: Monaco) {
  if (monacoConfigured) {
    return;
  }
  monacoConfigured = true;

  monaco.languages.register({ id: AEGIS_DSL_LANGUAGE_ID, extensions: [".aegis"], aliases: ["Aegis DSL", "aegis"] });
  monaco.languages.setLanguageConfiguration(AEGIS_DSL_LANGUAGE_ID, {
    comments: { lineComment: "#" },
    brackets: [["\"", "\""]],
    autoClosingPairs: [{ open: "\"", close: "\"" }],
    surroundingPairs: [{ open: "\"", close: "\"" }]
  });
  monaco.languages.setMonarchTokensProvider(AEGIS_DSL_LANGUAGE_ID, {
    keywords: [...DSL_KEYWORDS],
    properties: [...DSL_PROPERTIES],
    classes: [...ONTOLOGY_CLASSES],
    actions: ["deny", "escalate"],
    units: ["second", "seconds", "minute", "minutes", "hour", "hours", "day", "days", "per"],
    tokenizer: {
      root: [
        [/#.*$/, "comment"],
        [/"([^"\\]|\\.)*$/, "string.invalid"],
        [/"([^"\\]|\\.)*"/, "string"],
        [/\b\d+(\.\d+)?\b/, "number"],
        [
          /[A-Za-z_][A-Za-z0-9_]*/,
          {
            cases: {
              "@keywords": "keyword",
              "@properties": "attribute.name",
              "@classes": "type.identifier",
              "@actions": "keyword.control",
              "@units": "number.unit",
              "@default": "identifier"
            }
          }
        ],
        [/[>=]/, "operator"]
      ]
    }
  });
  monaco.editor.defineTheme("aegis-dark", {
    base: "vs-dark",
    inherit: true,
    rules: [
      { token: "keyword", foreground: "5eead4", fontStyle: "bold" },
      { token: "keyword.control", foreground: "fbbf24", fontStyle: "bold" },
      { token: "type.identifier", foreground: "93c5fd" },
      { token: "attribute.name", foreground: "c4b5fd" },
      { token: "string", foreground: "86efac" },
      { token: "number", foreground: "fdba74" },
      { token: "comment", foreground: "64748b" }
    ],
    colors: {
      "editor.background": "#111827",
      "editor.foreground": "#e5e7eb",
      "editorLineNumber.foreground": "#64748b",
      "editorCursor.foreground": "#5eead4",
      "editor.selectionBackground": "#134e4a"
    }
  });
  monaco.languages.registerCompletionItemProvider(AEGIS_DSL_LANGUAGE_ID, {
    triggerCharacters: [" ", "\n", "_"],
    provideCompletionItems: (model: MonacoEditorTypes.ITextModel, position: IPosition) => {
      const word = model.getWordUntilPosition(position);
      const range = {
        startLineNumber: position.lineNumber,
        endLineNumber: position.lineNumber,
        startColumn: word.startColumn,
        endColumn: word.endColumn
      };

      return {
        suggestions: [
          ...DSL_KEYWORDS.map((keyword) => ({
            label: keyword,
            kind: monaco.languages.CompletionItemKind.Keyword,
            insertText: keyword,
            range
          })),
          ...ONTOLOGY_CLASSES.map((className) => ({
            label: className,
            kind: monaco.languages.CompletionItemKind.Class,
            insertText: className,
            detail: "Aegis ontology class",
            range
          })),
          ...DSL_PROPERTIES.map((property) => ({
            label: property,
            kind: monaco.languages.CompletionItemKind.Property,
            insertText: property,
            detail: "DSL property",
            range
          })),
          ...["deny", "escalate"].map((action) => ({
            label: action,
            kind: monaco.languages.CompletionItemKind.EnumMember,
            insertText: action,
            range
          })),
          ...["second", "minute", "hour", "day"].map((unit) => ({
            label: unit,
            kind: monaco.languages.CompletionItemKind.Unit,
            insertText: unit,
            range
          })),
          ...DSL_TEMPLATES.map((template) => ({
            label: template.label,
            kind: monaco.languages.CompletionItemKind.Snippet,
            insertText: template.source,
            insertTextRules: monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet,
            detail: "Aegis policy template",
            range
          }))
        ]
      };
    }
  });
  monaco.languages.registerHoverProvider(AEGIS_DSL_LANGUAGE_ID, {
    provideHover: (model: MonacoEditorTypes.ITextModel, position: IPosition) => {
      const word = model.getWordAtPosition(position);
      if (!word) {
        return null;
      }
      const contents = hoverContents(word.word);
      if (!contents) {
        return null;
      }
      return {
        range: {
          startLineNumber: position.lineNumber,
          endLineNumber: position.lineNumber,
          startColumn: word.startColumn,
          endColumn: word.endColumn
        },
        contents
      };
    }
  });
}

function hoverContents(word: string) {
  if ((DSL_KEYWORDS as readonly string[]).includes(word)) {
    return [{ value: `**${word}**` }, { value: "Aegis strict-v1 DSL keyword." }];
  }
  if ((DSL_PROPERTIES as readonly string[]).includes(word)) {
    return [{ value: `**${word}**` }, { value: "Aegis DSL property that compiles to a SHACL path." }];
  }
  if ((ONTOLOGY_CLASSES as readonly string[]).includes(word)) {
    return [{ value: `**${word}**` }, { value: "Aegis ontology action class." }];
  }
  if (word === "deny" || word === "escalate") {
    return [{ value: `**${word}**` }, { value: "Rule action emitted into the SHACL preview." }];
  }
  return null;
}

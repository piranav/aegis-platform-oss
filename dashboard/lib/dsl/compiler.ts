import { DSL_PROPERTIES } from "@/lib/dsl/catalog";

export interface DslDiagnostic {
  line: number;
  message: string;
}

export interface DslCompileSuccess {
  ok: true;
  turtle: string;
  diagnostics: [];
}

export interface DslCompileFailure {
  ok: false;
  turtle: "";
  diagnostics: DslDiagnostic[];
}

export type DslCompileResult = DslCompileSuccess | DslCompileFailure;

type WhereOp = ">" | "=" | "matches";
type ThenAction = "deny" | "escalate";
type WindowUnit = "second" | "minute" | "hour" | "day";

interface Line {
  number: number;
  keyword: string;
  body: string;
}

interface WhereClause {
  prop: string;
  op: WhereOp;
  value: string | number | boolean;
}

interface RateLimitClause {
  limit: number;
  windowValue: number;
  windowUnit: WindowUnit;
}

interface PolicyAst {
  name: string;
  when: string[];
  where: WhereClause[];
  require: string[];
  rateLimit: RateLimitClause | null;
  then: ThenAction | null;
  reason: string | null;
}

const DSL_PROPERTY_MAP: Record<(typeof DSL_PROPERTIES)[number], string> = {
  amount: "aegis:involvesAmount",
  user_context: "aegis:hasUserContext",
  human_approval: "aegis:requiresHumanApproval",
  risk_level: "aegis:hasRiskLevel",
  path: "aegis:targetPath",
  target_branch: "aegis:targetBranch",
  command: "aegis:commandString",
  recipients: "aegis:recipientCount"
};

const WINDOW_SECONDS: Record<WindowUnit, number> = {
  second: 1,
  minute: 60,
  hour: 3600,
  day: 86400
};

class DslParseError extends Error {
  constructor(
    readonly line: number,
    message: string
  ) {
    super(message);
    this.name = "DslParseError";
  }
}

export function compileDslForPreview(dsl: string): DslCompileResult {
  try {
    return {
      ok: true,
      turtle: compileDsl(dsl),
      diagnostics: []
    };
  } catch (error) {
    if (error instanceof DslParseError) {
      return {
        ok: false,
        turtle: "",
        diagnostics: [{ line: error.line, message: error.message }]
      };
    }
    return {
      ok: false,
      turtle: "",
      diagnostics: [{ line: 1, message: "Unable to compile DSL preview" }]
    };
  }
}

function compileDsl(dsl: string) {
  const policies = parseDsl(dsl);
  if (policies.length === 0) {
    return prefixes();
  }
  return `${prefixes()}\n${policies.map(emitPolicy).join("\n\n")}\n`;
}

function parseDsl(dsl: string) {
  const lines = tokenizeLines(dsl);
  const policies: PolicyAst[] = [];
  let index = 0;

  while (index < lines.length) {
    const start = lines[index];
    if (start.keyword !== "policy") {
      throw new DslParseError(start.number, `Expected 'policy', got '${start.keyword}'`);
    }

    const policy: PolicyAst = {
      name: parseQuoted(start.body, start.number),
      when: [],
      where: [],
      require: [],
      rateLimit: null,
      then: null,
      reason: null
    };
    index += 1;

    while (index < lines.length && lines[index].keyword !== "policy") {
      const line = lines[index];
      index += 1;

      if (line.keyword === "when") {
        policy.when.push(parseName(line.body, line.number));
      } else if (line.keyword === "where") {
        policy.where.push(parseWhere(line.body, line.number));
      } else if (line.keyword === "require") {
        policy.require.push(parseProperty(line.body, line.number));
      } else if (line.keyword === "limit") {
        if (policy.rateLimit) {
          throw new DslParseError(line.number, "policy can only define one limit");
        }
        policy.rateLimit = parseRateLimit(line.body, line.number);
      } else if (line.keyword === "then") {
        policy.then = parseThen(line.body, line.number);
      } else if (line.keyword === "reason") {
        policy.reason = parseQuoted(line.body, line.number);
      } else if (line.keyword === "to") {
        throw new DslParseError(line.number, "'to' is not supported in strict v1");
      } else {
        throw new DslParseError(line.number, `unknown keyword '${line.keyword}'`);
      }
    }

    if (policy.when.length === 0) {
      throw new DslParseError(start.number, "policy requires at least one 'when' clause");
    }
    policies.push(policy);
  }

  return policies;
}

function tokenizeLines(dsl: string) {
  const lines: Line[] = [];
  dsl.split(/\r?\n/).forEach((raw, index) => {
    const stripped = raw.trim();
    if (!stripped || stripped.startsWith("#")) {
      return;
    }
    const [keyword = "", ...bodyParts] = stripped.split(/\s+/);
    const body = bodyParts.join(" ");
    if (!body) {
      throw new DslParseError(index + 1, `missing body for '${keyword}'`);
    }
    lines.push({ number: index + 1, keyword, body });
  });
  return lines;
}

function parseQuoted(text: string, line: number) {
  if (text.length < 2 || !text.startsWith('"') || !text.endsWith('"')) {
    throw new DslParseError(line, "expected quoted string");
  }
  try {
    const parsed: unknown = JSON.parse(text);
    if (typeof parsed === "string") {
      return parsed;
    }
  } catch {
    // Fall through to the standard compiler-style diagnostic.
  }
  throw new DslParseError(line, "expected quoted string");
}

function parseName(text: string, line: number) {
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(text)) {
    throw new DslParseError(line, "expected ontology class name");
  }
  return text;
}

function parseProperty(text: string, line: number) {
  const prop = parseName(text, line);
  if (!isDslProperty(prop)) {
    throw new DslParseError(line, `unknown DSL property '${prop}'`);
  }
  return prop;
}

function parseWhere(text: string, line: number): WhereClause {
  const patternMatch = text.match(/^([A-Za-z_][A-Za-z0-9_]*)\s+(matches)\s+(.+)$/);
  if (patternMatch) {
    return {
      prop: parseProperty(patternMatch[1], line),
      op: "matches",
      value: parseQuoted(patternMatch[3], line)
    };
  }

  const comparisonMatch = text.match(/^([A-Za-z_][A-Za-z0-9_]*)\s*([>=])\s*(.+)$/);
  if (!comparisonMatch) {
    throw new DslParseError(line, "expected where clause");
  }

  const prop = parseProperty(comparisonMatch[1], line);
  if (comparisonMatch[2] === ">") {
    return { prop, op: ">", value: parseNumber(comparisonMatch[3], line) };
  }
  return { prop, op: "=", value: parseValue(comparisonMatch[3], line) };
}

function parseThen(text: string, line: number): ThenAction {
  if (text !== "deny" && text !== "escalate") {
    throw new DslParseError(line, "then must be 'deny' or 'escalate'");
  }
  return text;
}

function parseRateLimit(text: string, line: number): RateLimitClause {
  const match = text.match(/^(\d+)\s+per\s+(\d+)\s+(second|seconds|minute|minutes|hour|hours|day|days)$/);
  if (!match) {
    throw new DslParseError(line, "expected limit clause like 'limit 10 per 1 hour'");
  }

  const limit = Number(match[1]);
  const windowValue = Number(match[2]);
  const windowUnit = match[3].replace(/s$/, "") as WindowUnit;
  if (limit <= 0) {
    throw new DslParseError(line, "rate limit must be positive");
  }
  if (windowValue <= 0) {
    throw new DslParseError(line, "rate limit window must be positive");
  }
  return { limit, windowValue, windowUnit };
}

function parseNumber(text: string, line: number) {
  const trimmed = text.trim();
  if (!/^-?\d+(\.\d+)?$/.test(trimmed)) {
    throw new DslParseError(line, "expected numeric value");
  }
  return Number(trimmed);
}

function parseValue(text: string, line: number): string | number | boolean {
  const trimmed = text.trim();
  if (trimmed.startsWith('"') || trimmed.endsWith('"')) {
    return parseQuoted(trimmed, line);
  }
  if (trimmed.toLowerCase() === "true") {
    return true;
  }
  if (trimmed.toLowerCase() === "false") {
    return false;
  }
  if (/^-?\d+(\.\d+)?$/.test(trimmed)) {
    return parseNumber(trimmed, line);
  }
  return trimmed;
}

function emitPolicy(policy: PolicyAst) {
  const triples = [`aegis:${pascalCase(policy.name)}Shape a sh:NodeShape`];
  triples.push(...policy.when.map((cls) => `    sh:targetClass aegis:${cls}`));
  triples.push(`    sh:name "${escapeText(policy.name)}"`);
  if (policy.reason) {
    triples.push(`    sh:message "${escapeText(policy.reason)}"`);
  }
  if (policy.then) {
    triples.push(`    aegis:ruleAction "${policy.then}"`);
  }
  if (policy.rateLimit) {
    triples.push(emitRateLimit(policy.rateLimit));
  }
  triples.push(...policy.where.map((clause) => emitPropertyShape(policy, emitWhereBody(clause))));
  triples.push(...policy.require.map((prop) => emitPropertyShape(policy, emitRequireBody(prop))));
  return `${triples.join(" ;\n")} .`;
}

function emitRateLimit(rateLimit: RateLimitClause) {
  return (
    "    aegis:rateLimit [\n" +
    `        aegis:limitCount ${rateLimit.limit} ;\n` +
    `        aegis:windowSeconds ${rateLimit.windowValue * WINDOW_SECONDS[rateLimit.windowUnit]} ;\n` +
    `        aegis:windowValue ${rateLimit.windowValue} ;\n` +
    `        aegis:windowUnit "${rateLimit.windowUnit}"\n` +
    "    ]"
  );
}

function emitPropertyShape(policy: PolicyAst, body: string[]) {
  const parts = ["    sh:property ["];
  const lines = [...body];
  if (lines.length > 0 && !lines[lines.length - 1].endsWith(";") && (policy.reason || policy.then)) {
    lines[lines.length - 1] = `${lines[lines.length - 1]} ;`;
  }
  parts.push(...lines.map((line) => `        ${line}`));
  if (policy.reason) {
    parts.push(`        sh:message "${escapeText(policy.reason)}"${policy.then ? " ;" : ""}`);
  }
  if (policy.then) {
    parts.push(`        aegis:ruleAction "${policy.then}"`);
  }
  parts.push("    ]");
  return parts.join("\n");
}

function emitWhereBody(clause: WhereClause) {
  const prop = DSL_PROPERTY_MAP[clause.prop as keyof typeof DSL_PROPERTY_MAP];
  if (clause.op === ">") {
    return [`sh:path ${prop} ;`, `sh:maxExclusive ${clause.value}`];
  }
  if (clause.op === "matches") {
    return [`sh:path ${prop} ;`, `sh:pattern "${escapeText(String(clause.value))}"`];
  }
  return [`sh:path ${prop} ;`, `sh:hasValue ${turtleValue(clause.value)}`];
}

function emitRequireBody(prop: string) {
  return [`sh:path ${DSL_PROPERTY_MAP[prop as keyof typeof DSL_PROPERTY_MAP]} ;`, "sh:hasValue true ;", "sh:minCount 1"];
}

function turtleValue(value: string | number | boolean) {
  if (value === true) {
    return "true";
  }
  if (value === false) {
    return "false";
  }
  if (typeof value === "number") {
    return String(value);
  }
  if (value.startsWith("aegis:")) {
    return value;
  }
  return `"${escapeText(value)}"`;
}

function prefixes() {
  return (
    "@prefix aegis:  <http://aegis.dev/ontology#> .\n" +
    "@prefix sh:     <http://www.w3.org/ns/shacl#> .\n" +
    "@prefix xsd:    <http://www.w3.org/2001/XMLSchema#> .\n"
  );
}

function pascalCase(text: string) {
  const parts = text.match(/[A-Za-z0-9]+/g);
  if (!parts) {
    throw new DslParseError(1, `Cannot create shape name from policy name ${JSON.stringify(text)}`);
  }
  return parts.map((part) => `${part.slice(0, 1).toUpperCase()}${part.slice(1)}`).join("");
}

function escapeText(text: string) {
  return text.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
}

function isDslProperty(value: string): value is (typeof DSL_PROPERTIES)[number] {
  return (DSL_PROPERTIES as readonly string[]).includes(value);
}

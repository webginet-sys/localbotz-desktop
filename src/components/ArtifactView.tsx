import { useState } from "react";
import Markdown from "./Markdown";
import type { Artifact } from "../lib/sidecar";

/**
 * Renders one artifact by kind:
 *  - code: monospace block with a tiny keyword highlighter + Copy button
 *  - document: rendered Markdown
 *  - table: a real table (Markdown table or JSON)
 *  - chart: a simple SVG bar chart from JSON {labels, values}
 * Content is rendered as React elements from escaped text — artifact
 * content can never inject markup.
 */

const KEYWORDS = new Set([
  "import", "from", "def", "class", "return", "if", "elif", "else", "for",
  "while", "try", "except", "finally", "with", "as", "pass", "raise",
  "None", "True", "False", "and", "or", "not", "in", "is", "lambda",
  "function", "const", "let", "var", "new", "await", "async", "export",
  "default", "extends", "type", "interface", "string", "number", "boolean",
  "void", "public", "private", "static", "this", "switch", "case",
  "break", "continue", "do", "typeof", "require", "print",
]);

function highlightCode(code: string): React.ReactNode[] {
  // Tokenize: comments, strings, keywords, everything else.
  const pattern =
    /(\/\/[^\n]*|#[^\n]*|\/\*[\s\S]*?\*\/|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`|\b[A-Za-z_][A-Za-z0-9_]*\b)/g;
  const out: React.ReactNode[] = [];
  let last = 0;
  let k = 0;
  for (const m of code.matchAll(pattern)) {
    const idx = m.index ?? 0;
    if (idx > last) out.push(code.slice(last, idx));
    const tok = m[0];
    if (tok.startsWith("//") || tok.startsWith("#") || tok.startsWith("/*")) {
      out.push(<span key={k++} className="text-gray-500">{tok}</span>);
    } else if (
      tok.startsWith('"') || tok.startsWith("'") || tok.startsWith("`")
    ) {
      out.push(<span key={k++} className="text-amber-300">{tok}</span>);
    } else if (KEYWORDS.has(tok)) {
      out.push(<span key={k++} className="text-teal-300">{tok}</span>);
    } else {
      out.push(tok);
    }
    last = idx + tok.length;
  }
  if (last < code.length) out.push(code.slice(last));
  return out;
}

function Chart({ content }: { content: string }) {
  let data: { title?: string; labels: string[]; values: number[] } | null = null;
  try {
    const parsed = JSON.parse(content) as {
      title?: string;
      labels: unknown[];
      values: unknown[];
    };
    if (
      Array.isArray(parsed.labels) &&
      Array.isArray(parsed.values) &&
      parsed.labels.length === parsed.values.length &&
      parsed.labels.length > 0
    ) {
      data = {
        title: parsed.title,
        labels: parsed.labels.map(String),
        values: parsed.values.map(Number),
      };
    }
  } catch {
    /* falls through to the plain-text fallback */
  }
  if (!data) {
    return (
      <pre className="whitespace-pre-wrap font-mono text-xs">{content}</pre>
    );
  }
  const max = Math.max(...data.values, 1);
  const width = 560;
  const barHeight = 26;
  const gap = 8;
  const height = data.labels.length * (barHeight + gap) + 8;
  const labelWidth = 110;
  return (
    <div>
      {data.title && <div className="mb-2 font-medium">{data.title}</div>}
      <svg
        width="100%"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={data.title ?? "Bar chart"}
        className="max-w-full"
      >
        {data.labels.map((label, i) => {
          const value = data.values[i];
          const barWidth = Math.max(
            2,
            ((width - labelWidth - 50) * value) / max,
          );
          const y = 4 + i * (barHeight + gap);
          return (
            <g key={i}>
              <text
                x={labelWidth - 8}
                y={y + barHeight / 2 + 4}
                textAnchor="end"
                fontSize="12"
                fill="currentColor"
              >
                {label}
              </text>
              <rect
                x={labelWidth}
                y={y}
                width={barWidth}
                height={barHeight}
                rx="3"
                fill="#0f766e"
              />
              <text
                x={labelWidth + barWidth + 6}
                y={y + barHeight / 2 + 4}
                fontSize="12"
                fill="currentColor"
              >
                {value}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

export default function ArtifactView({
  artifact,
  onDownload,
}: {
  artifact: Artifact;
  onDownload?: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const content = artifact.content ?? "";
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard unavailable — the text is still on screen */
    }
  };
  return (
    <div className="overflow-hidden rounded-lg border border-gray-200 dark:border-slate-700">
      <div className="flex items-center justify-between gap-2 bg-gray-50 px-3 py-2 dark:bg-slate-800">
        <div className="min-w-0">
          <span className="mr-2 rounded bg-teal-100 px-1.5 py-0.5 text-xs font-semibold uppercase tracking-wide text-teal-800 dark:bg-teal-900 dark:text-teal-200">
            {artifact.kind}
          </span>
          <span className="truncate text-sm font-medium">{artifact.title}</span>
          <span className="ml-2 text-xs text-gray-500">{artifact.filename}</span>
        </div>
        <div className="flex shrink-0 gap-1">
          {artifact.kind === "code" && (
            <button className="btn-ghost !py-1 text-xs" onClick={() => void copy()}>
              {copied ? "✓ Copied" : "Copy"}
            </button>
          )}
          {onDownload && (
            <button className="btn-ghost !py-1 text-xs" onClick={onDownload}>
              ⬇ Download
            </button>
          )}
        </div>
      </div>
      <div className="max-h-96 overflow-auto p-3">
        {artifact.kind === "code" ? (
          <pre className="overflow-x-auto rounded-md bg-gray-900 p-3 font-mono text-xs leading-relaxed text-gray-100">
            {highlightCode(content)}
          </pre>
        ) : artifact.kind === "chart" ? (
          <Chart content={content} />
        ) : (
          <Markdown text={content} />
        )}
      </div>
    </div>
  );
}

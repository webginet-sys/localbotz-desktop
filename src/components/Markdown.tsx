import type { ReactNode } from "react";

/**
 * A tiny Markdown renderer — headings, bold, italic, inline code,
 * code blocks, lists, links, blockquotes, rules and tables. No
 * external dependency, and no dangerouslySetInnerHTML: everything is
 * built as React elements from escaped text, so artifact content can
 * never inject markup.
 */

function inline(text: string, keyPrefix: string): ReactNode[] {
  // Split on **bold**, *italic*, `code`, [text](url) — in that order.
  const pattern =
    /(\*\*[^*]+\*\*|\*[^*\n]+\*|`[^`]+`|\[[^\]]+\]\([^)\s]+\))/g;
  const parts = text.split(pattern);
  return parts.map((part, i) => {
    const key = `${keyPrefix}-${i}`;
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return <strong key={key}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith("*") && part.endsWith("*") && part.length > 2) {
      return <em key={key}>{part.slice(1, -1)}</em>;
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code
          key={key}
          className="rounded bg-gray-100 px-1 py-0.5 font-mono text-[0.85em] dark:bg-slate-800"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    const link = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(part);
    if (link) {
      const href = link[2];
      if (/^(https?:|mailto:)/.test(href)) {
        return (
          <a
            key={key}
            href={href}
            target="_blank"
            rel="noreferrer"
            className="text-teal-700 underline dark:text-teal-300"
          >
            {link[1]}
          </a>
        );
      }
      return <span key={key}>{link[1]}</span>;
    }
    return <span key={key}>{part}</span>;
  });
}

function isTableRow(line: string): boolean {
  return line.trim().startsWith("|") && line.trim().endsWith("|");
}

function isTableDivider(line: string): boolean {
  return /^\|[\s:|-]+\|$/.test(line.trim());
}

function tableCells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((c) => c.trim());
}

export default function Markdown({ text }: { text: string }) {
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  let key = 0;
  while (i < lines.length) {
    const line = lines[i];
    const nextKey = () => `md-${key++}`;
    if (line.trim() === "") {
      i++;
      continue;
    }
    if (line.startsWith("```")) {
      const lang = line.slice(3).trim();
      const buf: string[] = [];
      i++;
      while (i < lines.length && !lines[i].startsWith("```")) {
        buf.push(lines[i]);
        i++;
      }
      i++;
      blocks.push(
        <pre
          key={nextKey()}
          className="overflow-x-auto rounded-md bg-gray-900 p-3 font-mono text-xs text-gray-100"
        >
          {lang && (
            <div className="mb-2 text-[0.85em] uppercase tracking-wide text-gray-400">
              {lang}
            </div>
          )}
          {buf.join("\n")}
        </pre>,
      );
      continue;
    }
    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    if (heading) {
      const level = heading[1].length;
      const Tag = `h${level}` as "h1" | "h2" | "h3" | "h4";
      const cls =
        level === 1
          ? "text-xl font-bold"
          : level === 2
            ? "text-lg font-bold"
            : "text-base font-semibold";
      blocks.push(
        <Tag key={nextKey()} className={`mt-4 first:mt-0 ${cls}`}>
          {inline(heading[2], nextKey())}
        </Tag>,
      );
      i++;
      continue;
    }
    if (/^---+$/.test(line.trim())) {
      blocks.push(<hr key={nextKey()} className="my-4 border-gray-200 dark:border-slate-700" />);
      i++;
      continue;
    }
    if (line.trim().startsWith(">")) {
      blocks.push(
        <blockquote
          key={nextKey()}
          className="border-l-4 border-teal-600 pl-3 text-gray-600 dark:text-gray-300"
        >
          {inline(line.trim().replace(/^>\s?/, ""), nextKey())}
        </blockquote>,
      );
      i++;
      continue;
    }
    if (isTableRow(line) && i + 1 < lines.length && isTableDivider(lines[i + 1])) {
      const header = tableCells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && isTableRow(lines[i])) {
        rows.push(tableCells(lines[i]));
        i++;
      }
      blocks.push(
        <div key={nextKey()} className="overflow-x-auto">
          <table className="w-full border-collapse text-sm">
            <thead>
              <tr>
                {header.map((cell, ci) => (
                  <th
                    key={ci}
                    className="border border-gray-300 bg-gray-50 px-2 py-1 text-left font-semibold dark:border-slate-700 dark:bg-slate-800"
                  >
                    {cell}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, ri) => (
                <tr key={ri}>
                  {row.map((cell, ci) => (
                    <td
                      key={ci}
                      className="border border-gray-300 px-2 py-1 dark:border-slate-700"
                    >
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }
    if (/^[-*]\s+/.test(line) || /^\d+\.\s+/.test(line)) {
      const items: string[] = [];
      const ordered = /^\d+\.\s+/.test(line);
      while (
        i < lines.length &&
        (/^[-*]\s+/.test(lines[i]) || /^\d+\.\s+/.test(lines[i]))
      ) {
        items.push(lines[i].replace(/^([-*]|\d+\.)\s+/, ""));
        i++;
      }
      const ListTag = ordered ? "ol" : "ul";
      blocks.push(
        <ListTag
          key={nextKey()}
          className={ordered ? "list-decimal pl-5" : "list-disc pl-5"}
        >
          {items.map((item, ii) => (
            <li key={ii}>{inline(item, `${nextKey()}-${ii}`)}</li>
          ))}
        </ListTag>,
      );
      continue;
    }
    // Plain paragraph: gather consecutive non-blank, non-block lines.
    const buf: string[] = [line];
    i++;
    while (
      i < lines.length &&
      lines[i].trim() !== "" &&
      !lines[i].startsWith("#") &&
      !lines[i].startsWith("```") &&
      !/^[-*]\s+/.test(lines[i]) &&
      !/^\d+\.\s+/.test(lines[i]) &&
      !isTableRow(lines[i])
    ) {
      buf.push(lines[i]);
      i++;
    }
    blocks.push(
      <p key={nextKey()} className="whitespace-pre-wrap">
        {inline(buf.join("\n"), nextKey())}
      </p>,
    );
  }
  return <div className="space-y-2 text-sm leading-relaxed">{blocks}</div>;
}

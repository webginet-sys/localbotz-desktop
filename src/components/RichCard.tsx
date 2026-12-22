import type { RichCard as RichCardData } from "../lib/builtinTools";

/** Rich chat card rendered by the Cards built-in tool.
 * Original Webginet Team implementation. */
export default function RichCard(
  { card, onAction }: {
    card: RichCardData;
    onAction?: (value: string) => void;
  }) {
  const fields = Object.entries(card.fields || {});
  const rows = (card.rows || []) as unknown[];
  return (
    <div className="card space-y-2">
      <div className="font-semibold">{card.title}</div>
      {card.body && (
        <p className="whitespace-pre-wrap text-sm">{card.body}</p>
      )}
      {fields.length > 0 && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
          {fields.map(([key, value]) => (
            <div key={key} className="contents">
              <dt className="text-neutral-500">{key}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {rows.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <tbody>
              {rows.map((row, i) => (
                <tr key={i} className="border-t border-neutral-200">
                  {(Array.isArray(row) ? row : Object.values(
                    row as Record<string, unknown>)).map(
                    (cell, j) => (
                      <td key={j} className="py-1 pr-3">
                        {String(cell ?? "")}
                      </td>
                    ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {(card.actions || []).length > 0 && (
        <div className="flex flex-wrap gap-2 pt-1">
          {card.actions.map((action) => (
            <button key={action.label} className="btn-ghost !py-1.5 text-sm"
              onClick={() => onAction?.(action.value)}>
              {action.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

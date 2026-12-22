import { flagTexts } from "../flags";
import { tr } from "../i18n";

/** Flags as separate, readable items (Chinese), the raw codes folded away for reference. */
export function FlagList({ flags }: { flags: readonly string[] }) {
  if (flags.length === 0) return <span>—</span>;
  const items = flagTexts(flags);
  return (
    <div className="flag-list">
      <ul>
        {items.map((f) => (
          <li
            key={f.code}
            className={`flag-item tone-${f.tone}`}
            title={f.code}
          >
            {f.text}
          </li>
        ))}
      </ul>
      <details className="small muted">
        <summary>{tr("原始代码", "Raw codes")}</summary>
        {items.map((f) => (
          <code key={f.code} className="flag">
            {f.code}
          </code>
        ))}
      </details>
    </div>
  );
}

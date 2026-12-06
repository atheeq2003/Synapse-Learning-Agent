import type { StateCounts } from "@/lib/api";

// The order and colors of the segments: Learned, Fading, Learning, Unknown.
const SEGMENTS = [
  { key: "learned", label: "Learned", color: "bg-state-learned" },
  { key: "fading", label: "Fading", color: "bg-state-fading" },
  { key: "learning", label: "Learning", color: "bg-state-learning" },
  { key: "unknown", label: "Unknown", color: "bg-state-unknown" },
] as const;

/** "Learned 3, Fading 0, Learning 1, Unknown 5": what a screen reader says for the bar. */
export function countsText(counts: StateCounts): string {
  return SEGMENTS.map(({ key, label }) => `${label} ${counts[key]}`).join(", ");
}

/**
 * A segmented bar of a topic's concepts by state, with the counts below. The counts come from the
 * API; segment widths only show them. Each segment has a tooltip with its count.
 */
export function ProgressBar({ counts }: { counts: StateCounts }) {
  return (
    <div>
      <div
        role="img"
        aria-label={countsText(counts)}
        className="flex h-2 overflow-hidden rounded-full bg-muted"
      >
        {SEGMENTS.map(({ key, label, color }) =>
          counts[key] > 0 ? (
            <span
              key={key}
              title={`${label}: ${counts[key]}`}
              className={color}
              style={{ flexGrow: counts[key], flexBasis: 0 }}
            />
          ) : null,
        )}
      </div>
      <ul
        aria-hidden="true"
        className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground"
      >
        {SEGMENTS.map(({ key, label, color }) => (
          <li key={key} className="flex items-center gap-1.5">
            <span className={`size-2 rounded-full ${color}`} />
            {counts[key]} {label}
          </li>
        ))}
      </ul>
    </div>
  );
}

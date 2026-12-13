// The small ring on a node while its "More depth" children are being written. It spins, and stops
// spinning when the learner asks for reduced motion; the node's label says the same in words.
export function ProgressRing() {
  return (
    <svg
      role="progressbar"
      aria-label="Adding depth"
      data-testid="depth-ring"
      viewBox="0 0 20 20"
      className="pointer-events-none absolute -right-2 -top-2 size-5 animate-spin text-primary motion-reduce:animate-none"
    >
      <circle cx="10" cy="10" r="7.5" fill="none" stroke="currentColor" strokeOpacity="0.25" strokeWidth="2.5" />
      <path d="M10 2.5a7.5 7.5 0 0 1 7.5 7.5" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" />
    </svg>
  );
}

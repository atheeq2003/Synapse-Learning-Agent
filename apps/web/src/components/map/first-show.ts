import { useEffect, useState } from "react";

/**
 * True only the first time a map node or edge is drawn. A large map unmounts the parts scrolled
 * out of view, so panning draws them again; they must not replay their entrance animation then.
 * `seen` is shared by the canvas, and the id is added after the first draw.
 */
export function useFirstShow(seen: Set<string> | undefined, id: string): boolean {
  const [first] = useState(() => seen === undefined || !seen.has(id));
  useEffect(() => {
    seen?.add(id);
  }, [seen, id]);
  return first;
}

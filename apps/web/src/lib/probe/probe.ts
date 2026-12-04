// What the probe screens show. The API decides everything here (which concepts are asked, which a
// pass proved, which a fail opened); these helpers only turn its answer into words and into the
// node refs the canvas animates.
import type { ProbeOffer, ProbeOut } from "@/lib/api";
import type { MapEdgeView, MapState } from "@/lib/map/reducer";

type Item = ProbeOut["items"][number];

/** A pruned node shrinks toward its dependent in this long, ms. */
export const PRUNE_MS = 250;
/** Concepts that open after a failed answer unfold one after another, this far apart, ms. */
export const UNFOLD_STAGGER_MS = 60;
/** How often the offer asks again while the questions are being made, ms. */
export const OFFER_POLL_MS = 3000;

export const OFFER_PREPARING = "Preparing your 60-second check…";
export const OFFER_READY = "Take a 60-second check to skip what you already know?";

/** The words on the offer card for what the API says. */
export function offerText(status: ProbeOffer["status"]): string | null {
  if (status === "preparing") return OFFER_PREPARING;
  if (status === "ready") return OFFER_READY;
  return null; // `active` is the panel's business; `taken` shows nothing
}

/** The question being asked: the first one still waiting. */
export function currentItem(probe: ProbeOut): Item | undefined {
  return probe.items.find((item) => item.outcome === "pending" && item.question !== null);
}

/** What changed between two views of one probe, as concept ids the API named. */
export type Settled = { proved: readonly string[]; opened: readonly string[] };

export function settledBetween(before: ProbeOut, after: ProbeOut): Settled {
  const wasPending = new Set(before.items.filter((i) => i.outcome === "pending").map((i) => i.concept_id));
  const proved: string[] = [];
  const opened: string[] = [];
  for (const item of after.items) {
    if (!wasPending.has(item.concept_id)) continue;
    if (item.outcome === "passed") proved.push(item.concept_id, ...item.inferred_concept_ids);
    if (item.outcome === "failed") opened.push(...item.opened_concept_ids);
  }
  return { proved: [...new Set(proved)], opened: [...new Set(opened)] };
}

/** The refs of the nodes standing for these concepts (the API sends each node's concept id). */
export function refsOf(state: MapState, conceptIds: readonly string[]): string[] {
  const wanted = new Set(conceptIds);
  return Object.entries(state.knowledge)
    .filter(([, known]) => wanted.has(known.conceptId) && known.visible)
    .map(([ref]) => ref);
}

/**
 * Where each leaving node shrinks to: the first node it is a prerequisite of that is not leaving
 * itself (following the map's own edges). A node with no such dependent is left out and simply
 * fades.
 */
export function shrinkTargets(
  leaving: readonly string[],
  edges: readonly MapEdgeView[],
): Readonly<Record<string, string>> {
  const going = new Set(leaving);
  const dependents = new Map<string, string[]>();
  for (const edge of edges) dependents.set(edge.src, [...(dependents.get(edge.src) ?? []), edge.dst]);
  const targets: Record<string, string> = {};
  for (const ref of leaving) {
    const seen = new Set<string>([ref]);
    let queue = dependents.get(ref) ?? [];
    let found: string | undefined;
    while (found === undefined && queue.length > 0) {
      const next: string[] = [];
      for (const candidate of queue) {
        if (seen.has(candidate)) continue;
        seen.add(candidate);
        if (!going.has(candidate)) {
          found = candidate;
          break;
        }
        next.push(...(dependents.get(candidate) ?? []));
      }
      queue = next;
    }
    if (found !== undefined) targets[ref] = found;
  }
  return targets;
}

/** The stagger index of each opening node, in the order given. */
export function unfoldOrder(refs: readonly string[]): Readonly<Record<string, number>> {
  return Object.fromEntries(refs.map((ref, index) => [ref, index]));
}

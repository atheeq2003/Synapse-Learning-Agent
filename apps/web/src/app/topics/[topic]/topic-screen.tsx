"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ConceptPanel } from "@/components/check/concept-panel";
import { type Focus, MapCanvas } from "@/components/map/map-canvas";
import { MapToolbar } from "@/components/map/map-toolbar";
import { EverythingKnown, PathRail } from "@/components/map/path-rail";
import { TopicSummary } from "@/components/map/topic-summary";
import { SignedInPage } from "@/components/signed-in-page";
import { api } from "@/lib/api";
import { ANNOUNCE_EVERY_MS, announcement } from "@/lib/map/announce";
import { pathRefs, shownState } from "@/lib/map/personal";
import { rootRef } from "@/lib/map/reducer";
import { useMapStream } from "@/lib/map/stream";
import { useReducedMotion } from "@/lib/map/use-motion";
import { useReveal } from "@/lib/map/use-reveal";
import { failureText } from "@/lib/messages";

/** `/topics/{topic}`: the map, growing as the stream arrives. It only renders what the API sends. */
export function TopicScreen() {
  const params = useParams<{ topic: string }>();
  return (
    <SignedInPage>
      <TopicMap topicId={params.topic} />
    </SignedInPage>
  );
}

function TopicMap({ topicId }: { topicId: string }) {
  const { state, connection, restart } = useMapStream(topicId);
  const reducedMotion = useReducedMotion();
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);
  const live = useLiveRegion(state.nodes.length, state.status);
  const root = state.nodes.find((node) => node.ref === rootRef(state));
  const [reveal, setReveal] = useReveal(topicId);
  const [summaryOpen, setSummaryOpen] = useState(false);
  const openRoot = useCallback(() => setSummaryOpen(true), []);
  const [focus, setFocus] = useState<Focus | null>(null);
  const shown = useMemo(() => shownState(state, reveal), [state, reveal]);
  const path = pathRefs(state);
  const [selected, setSelected] = useState<string | null>(null);
  const [chips, setChips] = useState<Readonly<Record<string, string>>>({});
  const setChip = useCallback((ref: string, chip: string | null) => {
    setChips((current) => {
      const next = { ...current };
      if (chip === null) delete next[ref];
      else next[ref] = chip;
      return next;
    });
  }, []);
  const chosen = selected === null ? undefined : state.nodes.find((node) => node.ref === selected);
  const chosenKnowledge = selected === null ? undefined : state.knowledge[selected];
  const panTo = (ref: string) => setFocus((current) => ({ ref, seq: (current?.seq ?? 0) + 1 }));

  async function retry() {
    setRetrying(true);
    setRetryError(null);
    const result = await api().retryMap(topicId);
    setRetrying(false);
    if (result.ok) restart();
    else setRetryError(failureText(result));
  }

  if (connection === "unavailable") {
    return (
      <div className="space-y-3">
        <h1 className="font-display text-display-sm">Map</h1>
        <p role="alert">This map could not be opened. It may not exist, or it belongs to another account.</p>
        <Link href="/" className="text-primary underline-offset-4 hover:underline">
          Back to the dashboard
        </Link>
      </div>
    );
  }

  return (
    <div className="flex h-[calc(100dvh-7rem)] min-h-[420px] flex-col gap-3 md:h-[calc(100dvh-3rem)]">
      <h1 className="font-display text-display-sm">{root?.name ?? "Map"}</h1>
      <MapToolbar
        state={state}
        connection={connection}
        retrying={retrying}
        retryError={retryError}
        onRetry={() => void retry()}
        reveal={reveal}
        onToggleReveal={() => setReveal(!reveal)}
      />
      {state.status === "building" && (
        // The path arrives with the stored map; until then it is a placeholder.
        <div aria-hidden data-testid="path-skeleton" className="h-9 animate-pulse rounded-lg bg-muted" />
      )}
      {path !== null && path.length > 0 && <PathRail state={state} path={path} onFocus={panTo} />}
      {path !== null && path.length === 0 && root !== undefined && (
        <EverythingKnown
          topic={root.name}
          canReveal={state.knownHidden > 0 && !reveal}
          onStart={() => panTo(root.ref)}
          onReveal={() => setReveal(true)}
        />
      )}
      <div className="min-h-0 flex-1" aria-busy={state.status === "building"}>
        <MapCanvas
          state={shown}
          reducedMotion={reducedMotion}
          reveal={reveal}
          focus={focus}
          onOpenRoot={openRoot}
          onSelect={setSelected}
          selected={selected}
          chips={chips}
        />
      </div>
      {state.status === "done" && chosen !== undefined && chosenKnowledge !== undefined && selected !== rootRef(state) && (
        // Actions stay off until the map is stored (the API sends each node's concept then).
        <ConceptPanel
          key={chosen.ref}
          concept={{ ref: chosen.ref, name: chosen.name, conceptId: chosenKnowledge.conceptId, state: chosenKnowledge.state }}
          onChip={setChip}
          onChanged={restart}
          onClose={() => setSelected(null)}
        />
      )}
      <TopicSummary
        open={summaryOpen}
        onOpenChange={setSummaryOpen}
        state={state}
        reveal={reveal}
        onToggleReveal={() => setReveal(!reveal)}
      />
      <p role="status" aria-live="polite" className="sr-only" data-testid="map-live">
        {live}
      </p>
    </div>
  );
}

/** The text of the polite live region: new concepts in batches, then "Map ready.". */
function useLiveRegion(shown: number, status: "building" | "done" | "failed"): string {
  const [text, setText] = useState("");
  const announced = useRef(0);
  const latest = useRef({ shown, status });

  useEffect(() => {
    latest.current = { shown, status };
  });

  useEffect(() => {
    const speak = () => {
      const next = announcement(announced.current, latest.current.shown, latest.current.status);
      announced.current = next.announced;
      if (next.text !== null) setText(next.text);
    };
    if (status !== "building") speak();
    const timer = setInterval(speak, ANNOUNCE_EVERY_MS);
    return () => clearInterval(timer);
  }, [status]);

  useEffect(() => {
    // A restart empties the map: announce from zero again.
    if (shown === 0) announced.current = 0;
  }, [shown]);

  return text;
}

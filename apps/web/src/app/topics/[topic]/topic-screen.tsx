"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ConceptPanel, type PanelAction } from "@/components/check/concept-panel";
import { ProbeOfferCard } from "@/components/probe/probe-offer";
import { ProbePanel } from "@/components/probe/probe-panel";
import { type Focus, MapCanvas } from "@/components/map/map-canvas";
import { MapList } from "@/components/map/map-list";
import { MapToolbar, type MapView } from "@/components/map/map-toolbar";
import { EverythingKnown, PathRail } from "@/components/map/path-rail";
import { type TutorDraft, TutorPanel } from "@/components/tutor/tutor-panel";
import { TopicSummary } from "@/components/map/topic-summary";
import { SignedInPage } from "@/components/signed-in-page";
import { type ProbeOut, api } from "@/lib/api";
import type { ConceptState } from "@/lib/states";
import { ANNOUNCE_EVERY_MS, announcement } from "@/lib/map/announce";
import { type NodeActionKind } from "@/lib/map/actions";
import { NARROW_QUERY } from "@/lib/map/list";
import { pathRefs, shownState } from "@/lib/map/personal";
import { rootRef } from "@/lib/map/reducer";
import { useMapStream } from "@/lib/map/stream";
import { useMoreDepth } from "@/lib/map/use-more-depth";
import { useReducedMotion } from "@/lib/map/use-motion";
import { useReveal } from "@/lib/map/use-reveal";
import { cn } from "@/lib/utils";
import { failureText } from "@/lib/messages";
import {
  PRUNE_MS,
  type Settled,
  UNFOLD_STAGGER_MS,
  refsOf,
  shrinkTargets,
  unfoldOrder,
} from "@/lib/probe/probe";
import { useProbeOffer } from "@/lib/probe/use-probe-offer";
import { ARRIVAL_MS, type Arrival, arrivalFor } from "@/lib/quick-check/quick-check";

/** The view a map opens in: the list on a narrow screen, the canvas otherwise. */
function startingView(): MapView {
  return typeof window.matchMedia === "function" && window.matchMedia(NARROW_QUERY).matches ? "list" : "map";
}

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
  const { state, connection, restart, add } = useMapStream(topicId);
  // "More depth" streams its children onto this map; when it ends the map is read again.
  const moreDepth = useMoreDepth(topicId, add, restart);
  const { start: startDepth, extending, failure: depthFailure } = moreDepth;
  const reducedMotion = useReducedMotion();
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);
  const live = useLiveRegion(state.nodes.length, state.status);
  const root = state.nodes.find((node) => node.ref === rootRef(state));
  const [reveal, setReveal] = useReveal(topicId);
  const [summaryOpen, setSummaryOpen] = useState(false);
  const openRoot = useCallback(() => setSummaryOpen(true), []);
  // The canvas or the list. Narrow screens start on the list (checked once, when the map opens).
  // The page renders only after the client has the account, so the window is there to ask.
  const [view, setView] = useState<MapView>(startingView);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.key.toLowerCase() !== "l" || event.ctrlKey || event.metaKey || event.altKey) return;
      if (target && (/^(input|textarea|select)$/i.test(target.tagName) || target.isContentEditable)) return;
      const next: MapView = view === "map" ? "list" : "map";
      setView(next);
      // The view it leaves may have held the focus; the toggle for the new view takes it.
      document.querySelector<HTMLElement>(`[data-testid="map-view-${next}"]`)?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [view]);
  // A menu pick or key press asks the panel for know / don't know; the panel clears the request.
  const [pending, setPending] = useState<PanelAction | null>(null);
  const [focus, setFocus] = useState<Focus | null>(null);
  const shown = useMemo(() => shownState(state, reveal), [state, reveal]);
  const path = pathRefs(state);
  const [selected, setSelected] = useState<string | null>(null);
  // What had focus when the tutor opened, so closing gives focus back to it.
  const opener = useRef<HTMLElement | null>(null);
  const returnTo = useRef<{ ref: string; opener: HTMLElement | null } | null>(null);
  // The node whose score is being explained, and a tutor message to bring into view.
  const [explaining, setExplaining] = useState<string | null>(null);
  const [focusMessage, setFocusMessage] = useState<string | null>(null);
  // A question sent from the explain-back feedback: the tutor's message box takes it once.
  const [tutorDraft, setTutorDraft] = useState<TutorDraft | null>(null);
  const select = useCallback((ref: string | null) => {
    setExplaining(null);
    setFocusMessage(null);
    setSelected((current) => {
      if (ref !== null && current === null) opener.current = document.activeElement as HTMLElement | null;
      return ref;
    });
  }, []);
  const openScore = useCallback(
    (ref: string) => {
      select(ref);
      setExplaining(ref);
    },
    [select],
  );
  // A link to a concept (`?concept=…`) opens that concept once the map is stored.
  const [link, setLink] = useState(readConceptLink);
  if (link !== null && state.status === "done") {
    const ref = Object.keys(state.knowledge).find((key) => state.knowledge[key]?.conceptId === link.conceptId);
    setLink(null);
    if (ref !== undefined) {
      if (link.explain) openScore(ref);
      else setSelected(ref);
      if (link.messageId !== null) setFocusMessage(link.messageId);
    }
  }
  const [chips, setChips] = useState<Readonly<Record<string, string>>>({});
  // Nodes a quick check moved to Learned or Fading: they play their arrival for a moment.
  const [arrivals, setArrivals] = useState<Readonly<Record<string, Arrival>>>({});
  // One timer per node: a second arrival replaces the first, and leaving the page clears them all.
  const arrivalTimers = useRef(new Map<string, number>());
  useEffect(() => {
    const timers = arrivalTimers.current;
    return () => {
      timers.forEach((timer) => window.clearTimeout(timer));
      timers.clear();
    };
  }, []);
  const onArrive = useCallback((ref: string, state: ConceptState) => {
    const arrival = arrivalFor(state);
    if (arrival === null) return;
    setArrivals((current) => ({ ...current, [ref]: arrival }));
    const timers = arrivalTimers.current;
    window.clearTimeout(timers.get(ref));
    timers.set(
      ref,
      window.setTimeout(() => {
        timers.delete(ref);
        setArrivals((current) => {
          const next = { ...current };
          delete next[ref];
          return next;
        });
      }, ARRIVAL_MS),
    );
  }, []);
  const setChip = useCallback((ref: string, chip: string | null) => {
    setChips((current) => {
      const next = { ...current };
      if (chip === null) delete next[ref];
      else next[ref] = chip;
      return next;
    });
  }, []);
  const latest = useRef(state);
  useEffect(() => {
    latest.current = state;
  });
  const { offer, refresh: refreshOffer } = useProbeOffer(topicId, state.status === "done");
  const [started, setProbe] = useState<ProbeOut | null>(null);
  const [offerDismissed, setOfferDismissed] = useState(false);
  const [starting, setStarting] = useState(false);
  const [offerError, setOfferError] = useState<string | null>(null);
  const [leaving, setLeaving] = useState<Readonly<Record<string, string>> | undefined>(undefined);
  const [unfold, setUnfold] = useState<Readonly<Record<string, number>> | undefined>(undefined);
  // A probe left open (the page was reloaded) resumes where it was.
  const resumed = offer?.status === "active" && !offerDismissed ? offer.probe : null;
  const probe = started ?? resumed;

  async function startProbe() {
    setStarting(true);
    setOfferError(null);
    const result = await api().startProbe(topicId);
    setStarting(false);
    if (result.ok) {
      setProbe(result.data);
      return;
    }
    setOfferError(failureText(result));
    void refreshOffer();
  }

  // The API said what an answer proved or opened: show it. Nodes it proved shrink toward their
  // dependent, then the map is loaded again from the API (which now hides them); nodes it opened
  // unfold one by one. With reduced motion the map is simply updated.
  const onSettled = useCallback(
    ({ proved, opened }: Settled) => {
      const current = latest.current;
      if (proved.length > 0) {
        const refs = refsOf(current, proved);
        if (reducedMotion || refs.length === 0) {
          restart();
        } else {
          setLeaving(shrinkTargets(refs, current.edges));
          setTimeout(() => {
            setLeaving(undefined);
            restart();
          }, PRUNE_MS);
        }
      }
      if (opened.length > 0 && !reducedMotion) {
        const refs = refsOf(current, opened);
        setUnfold(unfoldOrder(refs));
        setTimeout(() => setUnfold(undefined), refs.length * UNFOLD_STAGGER_MS + 400);
      }
    },
    [reducedMotion, restart],
  );
  const offerShown =
    state.status === "done" && !offerDismissed && probe === null && (path?.length ?? 0) > 0 && offer !== null;
  const chosen = selected === null ? undefined : state.nodes.find((node) => node.ref === selected);
  const chosenKnowledge = selected === null ? undefined : state.knowledge[selected];
  const panTo = (ref: string) => setFocus((current) => ({ ref, seq: (current?.seq ?? 0) + 1 }));
  const tutorShown =
    state.status === "done" &&
    chosen !== undefined &&
    chosenKnowledge !== undefined &&
    selected !== rootRef(state);
  // A path chip pans to its node and opens the tutor; the chip gets focus back on close.
  const openFromChip = (ref: string, chip: HTMLElement) => {
    panTo(ref);
    if (selected === null) opener.current = chip;
    setExplaining(null);
    setFocusMessage(null);
    setSelected(ref);
  };
  // What a node's menu, the list or a key asks for. The tutor opens on the node for the actions
  // that need it; the summary and the score explainer have their own surfaces.
  const runAction = useCallback(
    (ref: string, kind: NodeActionKind) => {
      if (kind === "summary") {
        setSummaryOpen(true);
        return;
      }
      if (kind === "score") {
        openScore(ref);
        return;
      }
      if (kind === "deeper") {
        const conceptId = state.knowledge[ref]?.conceptId;
        if (conceptId !== undefined) startDepth(ref, conceptId);
        return;
      }
      select(ref);
      if (kind === "know" || kind === "dontKnow") setPending({ ref, kind });
    },
    [select, openScore, startDepth, state.knowledge],
  );
  // Esc with no panel open leaves the canvas: focus goes to the toggle of the view shown.
  const leaveCanvas = useCallback(() => {
    document.querySelector<HTMLElement>('[data-testid^="map-view-"][aria-pressed="true"]')?.focus();
  }, []);
  const closeTutor = useCallback(() => {
    returnTo.current = selected === null ? null : { ref: selected, opener: opener.current };
    setExplaining(null);
    setFocusMessage(null);
    setSelected(null);
  }, [selected]);
  // After the panel is gone, focus goes back to the node (or chip) that opened it.
  useEffect(() => {
    if (selected !== null || returnTo.current === null) return;
    const { ref, opener: from } = returnTo.current;
    returnTo.current = null;
    const node = document.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(ref)}"]`);
    const target = from !== null && document.contains(from) ? from : node;
    target?.focus();
  }, [selected]);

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
    <div className="relative flex h-[calc(100dvh-7rem)] min-h-[420px] gap-3 md:h-[calc(100dvh-3rem)]">
    <div
      className={cn(
        "flex min-w-0 flex-1 flex-col gap-3",
        // From 768 px to 1023 px the tutor overlays the map's right 60%, so the map dims behind it.
        tutorShown && "transition-opacity md:max-lg:opacity-40",
      )}
    >
      <h1 className="font-display text-display-sm">{root?.name ?? "Map"}</h1>
      <MapToolbar
        state={state}
        connection={connection}
        retrying={retrying}
        retryError={retryError}
        onRetry={() => void retry()}
        reveal={reveal}
        onToggleReveal={() => setReveal(!reveal)}
        view={view}
        onViewChange={setView}
      />
      {depthFailure !== null && (
        <p role="alert" className="text-sm text-destructive">
          {depthFailure}
        </p>
      )}
      {state.status === "building" && (
        // The path arrives with the stored map; until then it is a placeholder.
        <div aria-hidden data-testid="path-skeleton" className="h-9 animate-pulse rounded-lg bg-muted" />
      )}
      {path !== null && path.length > 0 && <PathRail state={state} path={path} onFocus={openFromChip} />}
      {path !== null && path.length === 0 && root !== undefined && (
        <EverythingKnown
          topic={root.name}
          canReveal={state.knownHidden > 0 && !reveal}
          onStart={() => panTo(root.ref)}
          onReveal={() => setReveal(true)}
        />
      )}
      <div className="relative min-h-0 flex-1 overflow-hidden" aria-busy={state.status === "building"}>
        {view === "list" ? (
          <MapList
            state={shown}
            path={path}
            chips={chips}
            extending={extending}
            selected={selected}
            onAction={runAction}
            onOpenRoot={state.status === "done" ? openRoot : undefined}
          />
        ) : (
          <MapCanvas
            extending={extending}
            state={shown}
            reducedMotion={reducedMotion}
            reveal={reveal}
            focus={focus}
            onOpenRoot={openRoot}
            onSelect={select}
            onOpenScore={state.status === "done" ? openScore : undefined}
            selected={selected}
            chips={chips}
            leaving={leaving}
            unfold={unfold}
            arrivals={arrivals}
            onAction={runAction}
            onLeave={leaveCanvas}
          />
        )}
        {offerShown && (
          <ProbeOfferCard
            status={offer.status}
            starting={starting}
            error={offerError}
            onStart={() => void startProbe()}
            onDismiss={() => setOfferDismissed(true)}
          />
        )}
      </div>
      {probe !== null && (
        <ProbePanel
          key={probe.id}
          initial={probe}
          onSettled={onSettled}
          onFinished={() => {
            setProbe(null);
            setOfferDismissed(true);
            void refreshOffer();
          }}
        />
      )}
      {state.status === "done" && chosen !== undefined && chosenKnowledge !== undefined && selected !== rootRef(state) && (
        // Actions stay off until the map is stored (the API sends each node's concept then).
        <ConceptPanel
          key={chosen.ref}
          concept={{ ref: chosen.ref, name: chosen.name, conceptId: chosenKnowledge.conceptId, state: chosenKnowledge.state, misconception: chosenKnowledge.misconception, score: chosenKnowledge.score }}
          onChip={setChip}
          onChanged={restart}
          onArrive={onArrive}
          action={pending}
          onActionDone={() => setPending(null)}
          onClose={closeTutor}
          onOpenScore={() => setExplaining(chosen.ref)}
          onMoreDepth={() => startDepth(chosen.ref, chosenKnowledge.conceptId)}
          onAskTutor={(question) =>
            setTutorDraft((draft) => ({ text: question, seq: (draft?.seq ?? 0) + 1, conceptId: chosenKnowledge.conceptId }))
          }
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
      {tutorShown && (
        <TutorPanel
          conceptId={chosenKnowledge.conceptId}
          name={chosen.name}
          onClose={closeTutor}
          state={chosenKnowledge.state}
          misconception={chosenKnowledge.misconception}
          score={chosenKnowledge.score}
          explaining={explaining === chosen.ref}
          onExplain={(open, messageId) => {
            setExplaining(open ? chosen.ref : null);
            setFocusMessage(messageId ?? null);
          }}
          focusMessage={focusMessage}
          draft={tutorDraft}
          topicId={topicId}
          onRefreshed={restart}
        />
      )}
    </div>
  );
}

/** `?concept=…` opens that concept's tutor; `&explain=1` opens its score explainer instead;
 *  `&message=…` also points at one message in the thread. */
function readConceptLink(): { conceptId: string; messageId: string | null; explain: boolean } | null {
  if (typeof window === "undefined") return null;
  const query = new URLSearchParams(window.location.search);
  const conceptId = query.get("concept");
  if (conceptId === null) return null;
  return { conceptId, messageId: query.get("message"), explain: query.get("explain") === "1" };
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

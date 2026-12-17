"use client";

import { type FormEvent, useEffect, useState } from "react";

import { SignedInPage } from "@/components/signed-in-page";
import { DemoHint, useIsDemo } from "@/components/demo-context";
import { Button } from "@/components/ui/button";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useInstance } from "@/hooks/use-instance";
import { api, type LearnerKey } from "@/lib/api";
import { failureText } from "@/lib/messages";

/** The one provider a learner can bring a key for in v1. */
export const PROVIDER = "anthropic";
export const PROVIDER_NAME = "Anthropic";
export const UNAVAILABLE_TEXT =
  "This instance does not let you add your own LLM key.";

/** `/settings/llm-key`: save, see and delete the learner's own provider key. The key goes to the
 *  API once and is cleared from the page after saving; the API returns only the last four
 *  characters and the date, so the key is never shown again. */
export function LlmKeyScreen() {
  const instance = useInstance();
  const enabled = instance?.flags.byo_keys === true;
  const demo = useIsDemo();
  const [saved, setSaved] = useState<LearnerKey | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let live = true;
    void api()
      .llmKeys()
      .then((result) => {
        if (!live) return;
        if (result.ok) setSaved(result.data.find((key) => key.provider === PROVIDER) ?? null);
        else setError(failureText(result));
      });
    return () => {
      live = false;
    };
  }, [enabled]);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (draft.trim() === "" || busy) return;
    setBusy(true);
    setError(null);
    const result = await api().saveLlmKey(PROVIDER, draft, crypto.randomUUID());
    setBusy(false);
    // Cleared whatever the outcome: the key is not kept on the page.
    setDraft("");
    if (result.ok) setSaved(result.data);
    else setError(failureText(result));
  }

  async function remove() {
    if (busy) return;
    setBusy(true);
    setError(null);
    const result = await api().deleteLlmKey(PROVIDER);
    setBusy(false);
    if (result.ok) setSaved(null);
    else setError(failureText(result));
  }

  return (
    <SignedInPage>
      <h1 className="font-display text-display">LLM key</h1>
      {instance !== null && !enabled ? (
        <p className="mt-6 text-muted-foreground">{UNAVAILABLE_TEXT}</p>
      ) : null}
      {enabled ? (
        <section aria-labelledby="llm-key-title" className="mt-6 space-y-6">
          <p className="text-sm text-muted-foreground">
            Add your own key to keep learning past the free budget. It is stored
            encrypted and used only for your calls. Synapse never shows it again.
          </p>

          <div aria-live="polite" className="text-sm">
            {saved ? (
              <p>
                Saved: {PROVIDER_NAME} key ending in •••• {saved.last_four}, added on{" "}
                {saved.added_on}.
              </p>
            ) : (
              <p>No key saved.</p>
            )}
          </div>

          <form onSubmit={(event) => void save(event)} className="space-y-4">
            <h2 id="llm-key-title" className="font-display text-lg">
              {saved ? "Replace your key" : "Add your key"}
            </h2>
            <div className="space-y-2">
              <Label htmlFor="llm-provider">Provider</Label>
              <select
                id="llm-provider"
                value={PROVIDER}
                disabled
                className="block h-9 rounded-md border border-input bg-background px-3 text-sm"
                onChange={() => undefined}
              >
                <option value={PROVIDER}>{PROVIDER_NAME}</option>
              </select>
            </div>
            <div className="space-y-2">
              <Label htmlFor="llm-key">API key</Label>
              <Input
                id="llm-key"
                disabled={demo}
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                aria-describedby={error ? "llm-key-error" : undefined}
              />
            </div>
            {error ? (
              <p id="llm-key-error" role="alert" className="text-sm text-destructive">
                {error}
              </p>
            ) : null}
            <DemoHint />
            <Button
              type="submit"
              disabled={busy || demo || draft.trim() === ""}
              title={demo ? DEMO_WRITE_TOOLTIP : undefined}
            >
              Save key
            </Button>
          </form>

          {saved ? (
            <Button
              variant="destructive"
              disabled={busy || demo}
              title={demo ? DEMO_WRITE_TOOLTIP : undefined}
              onClick={() => void remove()}
            >
              Delete key
            </Button>
          ) : null}
        </section>
      ) : null}
    </SignedInPage>
  );
}

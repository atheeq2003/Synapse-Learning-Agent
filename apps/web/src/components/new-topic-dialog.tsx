"use client";

import { type FormEvent, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { api, type TopicResolved } from "@/lib/api";
import { failureText } from "@/lib/messages";
import {
  CONTENT_POLICY_PATH,
  LIMIT_MESSAGE,
  OTHER_OPTION,
  QUESTIONS,
  REFUSED_MESSAGE,
  UNCONFIRMED_MESSAGE,
  lookupFailure,
  stepCounter,
} from "@/lib/new-topic";

type Stage =
  | { kind: "entry"; error?: string }
  | { kind: "looking"; topic: string }
  | { kind: "senses"; topic: TopicResolved; error?: string; busy?: boolean }
  | { kind: "refused" }
  | { kind: "limit" }
  | {
      kind: "calibrate";
      topicId: string;
      step: number;
      answers: Record<string, string>;
      error?: string;
      busy?: boolean;
    };

const ENTRY: Stage = { kind: "entry" };

/** Type a topic, pick its meaning, answer the calibration questions. Renders what the API says;
 *  the depth the answers give is worked out by the API. */
type Props = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  email: string;
  emailConfirmed: boolean;
  /** The topic is ready to open (calibrated or skipped). */
  onMap: (topicId: string) => void;
  /** Text to start with (the home page passes the topic the learner typed there). */
  initialText?: string;
  /** Look the initial text up as soon as the dialog opens, without a second click. */
  autoStart?: boolean;
};

export function NewTopicDialog({ open, onOpenChange, ...flow }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-describedby={undefined}>
        <DialogTitle className="font-display text-xl">New topic</DialogTitle>
        {/* Mounted only while the dialog is open, so every opening starts at the entry step. */}
        <NewTopicFlow onOpenChange={onOpenChange} {...flow} />
      </DialogContent>
    </Dialog>
  );
}

function NewTopicFlow({
  onOpenChange,
  email,
  emailConfirmed,
  onMap,
  initialText = "",
  autoStart = false,
}: Omit<Props, "open">) {
  const [stage, setStage] = useState<Stage>(ENTRY);
  const [text, setText] = useState(initialText);
  const started = useRef(false);

  function resolved(topic: TopicResolved) {
    if (topic.status === "needs_sense") setStage({ kind: "senses", topic });
    else
      setStage({
        kind: "calibrate",
        topicId: topic.topic_id,
        step: 0,
        answers: {},
      });
  }

  async function lookUp(event?: FormEvent) {
    event?.preventDefault();
    const topic = text.trim();
    if (!topic || !emailConfirmed) return;
    setStage({ kind: "looking", topic });
    const result = await api().createTopic(topic);
    if (result.ok) return resolved(result.data);
    const failure = lookupFailure(result);
    if (failure.kind === "error")
      setStage({ kind: "entry", error: failure.message });
    else setStage({ kind: failure.kind });
  }

  useEffect(() => {
    if (!autoStart || started.current || text.trim() === "") return;
    started.current = true;
    void lookUp();
  });

  return (
    <>
      {stage.kind === "entry" ? (
        <EntryStep
          text={text}
          onText={setText}
          onSubmit={lookUp}
          email={email}
          disabled={!emailConfirmed}
          error={stage.error}
        />
      ) : null}
      {stage.kind === "looking" ? (
        <p role="status" aria-live="polite">
          Looking up {stage.topic}…
        </p>
      ) : null}
      {stage.kind === "senses" ? (
        <SenseStep
          topic={stage.topic}
          error={stage.error}
          busy={stage.busy}
          onChoose={async (index) => {
            setStage({ ...stage, busy: true, error: undefined });
            const result = await api().chooseSense(stage.topic.topic_id, index);
            if (result.ok) return resolved(result.data);
            const failure = lookupFailure(result);
            if (failure.kind === "limit") setStage({ kind: "limit" });
            else
              setStage({
                ...stage,
                busy: false,
                error:
                  failure.kind === "error"
                    ? failure.message
                    : failureText(result),
              });
          }}
        />
      ) : null}
      {stage.kind === "refused" ? (
        <div className="space-y-3">
          <p role="alert">{REFUSED_MESSAGE}</p>
          <a
            className="text-primary underline underline-offset-4"
            href={CONTENT_POLICY_PATH}
          >
            Read the content policy
          </a>
          <div>
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              Close
            </Button>
          </div>
        </div>
      ) : null}
      {stage.kind === "limit" ? (
        <div className="space-y-3">
          <p role="alert">{LIMIT_MESSAGE}</p>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Close
          </Button>
        </div>
      ) : null}
      {stage.kind === "calibrate" ? (
        <CalibrateStep
          stage={stage}
          onChange={(next) => setStage(next)}
          onSave={async (answers) => {
            setStage({ ...stage, busy: true, error: undefined });
            const result = await api().saveCalibration(stage.topicId, answers);
            if (result.ok) {
              onOpenChange(false);
              onMap(stage.topicId);
            } else
              setStage({ ...stage, busy: false, error: failureText(result) });
          }}
        />
      ) : null}
    </>
  );
}

function EntryStep({
  text,
  onText,
  onSubmit,
  email,
  disabled,
  error,
}: {
  text: string;
  onText: (value: string) => void;
  onSubmit: (event: FormEvent) => void;
  email: string;
  disabled: boolean;
  error?: string;
}) {
  const [resent, setResent] = useState<"idle" | "sent" | "failed">("idle");
  return (
    <form onSubmit={onSubmit} className="space-y-3" noValidate>
      <DialogDescription>What do you want to learn?</DialogDescription>
      <label htmlFor="new-topic-input" className="sr-only">
        Topic
      </label>
      <Input
        id="new-topic-input"
        value={text}
        onChange={(event) => onText(event.target.value)}
        disabled={disabled}
        maxLength={200}
        autoFocus
        autoComplete="off"
        placeholder="For example: RNN"
      />
      {disabled ? (
        <p className="text-sm">
          {UNCONFIRMED_MESSAGE}{" "}
          <button
            type="button"
            className="text-primary underline underline-offset-4"
            onClick={async () => {
              const result = await api().resendConfirmation(email);
              setResent(result.ok ? "sent" : "failed");
            }}
          >
            Resend link
          </button>
          {resent === "sent" ? <span role="status"> Link sent.</span> : null}
          {resent === "failed" ? (
            <span role="alert"> Couldn&apos;t send it. Try again.</span>
          ) : null}
        </p>
      ) : null}
      {error ? <p role="alert">{error}</p> : null}
      <Button type="submit" disabled={disabled || !text.trim()}>
        Look up
      </Button>
    </form>
  );
}

function SenseStep({
  topic,
  error,
  busy,
  onChoose,
}: {
  topic: TopicResolved;
  error?: string;
  busy?: boolean;
  onChoose: (index: number) => void;
}) {
  const [picked, setPicked] = useState<number | null>(null);
  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (picked !== null) onChoose(picked);
      }}
    >
      <fieldset className="space-y-2">
        <legend className="mb-2">Which one do you mean?</legend>
        {topic.senses.map((sense) => (
          <label
            key={sense.index}
            className="flex cursor-pointer gap-3 rounded-md border border-border p-3 has-[:checked]:border-primary"
          >
            <input
              type="radio"
              name="sense"
              className="mt-1"
              checked={picked === sense.index}
              onChange={() => setPicked(sense.index)}
            />
            <span>
              <span className="block font-medium">{sense.name}</span>
              <span className="block text-sm text-muted-foreground">
                {sense.description}
              </span>
            </span>
          </label>
        ))}
      </fieldset>
      {error ? <p role="alert">{error}</p> : null}
      <Button type="submit" disabled={picked === null || busy}>
        Continue
      </Button>
    </form>
  );
}

function CalibrateStep({
  stage,
  onChange,
  onSave,
}: {
  stage: Extract<Stage, { kind: "calibrate" }>;
  onChange: (stage: Stage) => void;
  onSave: (answers: Record<string, string>) => void;
}) {
  const question = QUESTIONS[stage.step];
  if (!question) return null;
  const picked = stage.answers[question.id];
  const last = stage.step === QUESTIONS.length - 1;
  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (!picked) return;
        if (last) onSave(stage.answers);
        else onChange({ ...stage, step: stage.step + 1, error: undefined });
      }}
    >
      <p className="text-sm text-muted-foreground">
        {stepCounter(stage.step, QUESTIONS.length)}
      </p>
      <fieldset className="space-y-2">
        <legend className="mb-2">{question.title}</legend>
        {[...question.options, OTHER_OPTION].map((option) => (
          <label
            key={option.id}
            className="flex cursor-pointer items-center gap-3 rounded-md border border-border p-3 has-[:checked]:border-primary"
          >
            <input
              type="radio"
              name={question.id}
              checked={picked === option.id}
              onChange={() =>
                onChange({
                  ...stage,
                  answers: { ...stage.answers, [question.id]: option.id },
                })
              }
            />
            {option.label}
          </label>
        ))}
      </fieldset>
      {stage.error ? <p role="alert">{stage.error}</p> : null}
      <div className="flex gap-3">
        <Button type="submit" disabled={!picked || stage.busy}>
          {last ? "Finish" : "Next"}
        </Button>
        <Button
          type="button"
          variant="ghost"
          disabled={stage.busy}
          onClick={() => onSave({})}
        >
          Skip
        </Button>
      </div>
    </form>
  );
}

"use client";

import { type FormEvent, useState } from "react";

import { useNewTopic } from "@/components/new-topic-provider";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { EXAMPLE_TOPICS } from "@/lib/dashboard/dashboard";

/**
 * The first visit, with no topics yet: a topic input and three examples. No graph is drawn. A
 * topic opens the New topic flow already started on it.
 */
export function FirstVisit() {
  const { openNewTopicWith } = useNewTopic();
  const [text, setText] = useState("");

  function start(topic: string) {
    const trimmed = topic.trim();
    if (trimmed !== "") openNewTopicWith(trimmed);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    start(text);
  }

  return (
    <section aria-labelledby="first-visit-title" className="max-w-xl space-y-6">
      <h1 id="first-visit-title" className="font-display text-display">
        What do you want to learn?
      </h1>
      <form onSubmit={submit} className="flex gap-3">
        <label htmlFor="first-topic" className="sr-only">
          Topic
        </label>
        <Input
          id="first-topic"
          value={text}
          onChange={(event) => setText(event.target.value)}
          placeholder="A topic, for example Transformers"
          autoComplete="off"
        />
        <Button type="submit" disabled={text.trim() === ""}>
          Start
        </Button>
      </form>
      <div className="space-y-2">
        <p className="text-sm text-muted-foreground">Or try one of these</p>
        <ul className="flex flex-wrap gap-2">
          {EXAMPLE_TOPICS.map((topic) => (
            <li key={topic}>
              <Button variant="outline" size="sm" onClick={() => start(topic)}>
                {topic}
              </Button>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

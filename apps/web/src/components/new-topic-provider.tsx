"use client";

import { useRouter } from "next/navigation";
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";

import { useIsDemo } from "@/components/demo-context";
import { NewTopicDialog } from "@/components/new-topic-dialog";
import { isNewTopicShortcut } from "@/lib/new-topic";
import { anyDialogOpen } from "@/lib/shortcuts";

const NewTopicContext = createContext<{
  openNewTopic: () => void;
  openNewTopicWith: (topic: string) => void;
}>({
  openNewTopic: () => {},
  openNewTopicWith: () => {},
});

/** What a button inside the app shell calls to open the New topic dialog. */
export function useNewTopic() {
  return useContext(NewTopicContext);
}

/** Owns the dialog and the `N` shortcut for everything inside the app shell. */
export function NewTopicProvider({
  email,
  emailConfirmed,
  children,
}: {
  email: string;
  emailConfirmed: boolean;
  children: ReactNode;
}) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  // A visitor of the demo cannot start a topic: the dialog and the shortcut stay shut.
  const demo = useIsDemo();
  // A topic typed on the home page: the dialog starts on it at once.
  const [seed, setSeed] = useState<string | null>(null);
  const openNewTopic = useCallback(() => {
    if (demo) return;
    setSeed(null);
    setOpen(true);
  }, [demo]);
  const openNewTopicWith = useCallback(
    (topic: string) => {
      if (demo) return;
      setSeed(topic);
      setOpen(true);
    },
    [demo],
  );

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (demo || open || anyDialogOpen() || !isNewTopicShortcut(event)) return;
      event.preventDefault();
      setSeed(null);
      setOpen(true);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [demo, open]);

  const value = useMemo(
    () => ({ openNewTopic, openNewTopicWith }),
    [openNewTopic, openNewTopicWith],
  );
  return (
    <NewTopicContext.Provider value={value}>
      {children}
      <NewTopicDialog
        open={open}
        onOpenChange={setOpen}
        initialText={seed ?? undefined}
        autoStart={seed !== null}
        email={email}
        emailConfirmed={emailConfirmed}
        onMap={(topicId) => router.push(`/topics/${topicId}`)}
      />
    </NewTopicContext.Provider>
  );
}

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

import { NewTopicDialog } from "@/components/new-topic-dialog";
import { isNewTopicShortcut } from "@/lib/new-topic";

const NewTopicContext = createContext<{ openNewTopic: () => void }>({
  openNewTopic: () => {},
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
  const openNewTopic = useCallback(() => setOpen(true), []);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (open || !isNewTopicShortcut(event)) return;
      event.preventDefault();
      setOpen(true);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  const value = useMemo(() => ({ openNewTopic }), [openNewTopic]);
  return (
    <NewTopicContext.Provider value={value}>
      {children}
      <NewTopicDialog
        open={open}
        onOpenChange={setOpen}
        email={email}
        emailConfirmed={emailConfirmed}
        onMap={(topicId) => router.push(`/topics/${topicId}`)}
      />
    </NewTopicContext.Provider>
  );
}
